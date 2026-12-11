"""Durable, local multi-MCP policy/catalog and invocation contracts.

Connections are trusted-host adapters. Tool output and catalog strings cannot
grant new permissions; argument values and worker tokens never enter receipts.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import subprocess
from threading import Event, Lock, Thread
import time
from uuid import uuid4

from .store import Rejected, canonical

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ARGUMENT_LIMIT = 16 * 1024
_RESULT_LIMIT = 64 * 1024
_ARTIFACT_LIMIT = 80 * 1024
_ARTIFACT_SCOPE_BYTES = 1024 * 1024
_ARTIFACT_SCOPE_COUNT = 64
_ARTIFACT_TTL = 24 * 60 * 60
_JSON_TYPES = {"object", "array", "string", "boolean", "integer", "number", "null"}


def _name(value):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


def _json_value(value, depth=0):
    if depth > 24:
        return False
    if type(value) is dict:
        return all(isinstance(k, str) and _json_value(v, depth + 1) for k, v in value.items())
    if type(value) is list:
        return all(_json_value(item, depth + 1) for item in value)
    return type(value) in (str, int, float, bool) or value is None


def _blob(value, limit=_ARGUMENT_LIMIT):
    if not _json_value(value):
        raise Rejected("INVALID_JSON")
    try:
        encoded = canonical(value).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
        raise Rejected("INVALID_JSON") from None
    if len(encoded) > limit:
        raise Rejected("TOO_LARGE")
    return encoded


def _digest(value):
    return sha256(_blob(value)).hexdigest()


def _schema(rule, depth=0):
    """Explicit JSON Schema subset. Fail closed on unsupported keywords."""
    if depth > 12 or not isinstance(rule, dict) or not isinstance(rule.get("type"), str) or rule["type"] not in _JSON_TYPES:
        raise Rejected("UNSUPPORTED_SCHEMA")
    annotation = {"type", "description", "title", "$schema", "enum", "default"}
    typ = rule["type"]
    fields = {
        "object": {"properties", "required", "additionalProperties"},
        "array": {"items", "minItems", "maxItems"},
        "string": {"minLength", "maxLength"},
        "integer": {"minimum", "maximum"},
        "number": {"minimum", "maximum"},
    }.get(typ, set())
    if set(rule) - annotation - fields:
        raise Rejected("UNSUPPORTED_SCHEMA")
    if "enum" in rule and (not isinstance(rule["enum"], list) or not rule["enum"]):
        raise Rejected("UNSUPPORTED_SCHEMA")
    for key in ("minItems", "maxItems", "minLength", "maxLength"):
        if key in rule and (type(rule[key]) is not int or rule[key] < 0):
            raise Rejected("UNSUPPORTED_SCHEMA")
    for key in ("minimum", "maximum"):
        if key in rule and (type(rule[key]) not in (int, float) or
                            (type(rule[key]) is float and not math.isfinite(rule[key]))):
            raise Rejected("UNSUPPORTED_SCHEMA")
    for lo, hi in (("minItems", "maxItems"), ("minLength", "maxLength"), ("minimum", "maximum")):
        if lo in rule and hi in rule and rule[lo] > rule[hi]:
            raise Rejected("UNSUPPORTED_SCHEMA")
    if typ == "object":
        props, required = rule.get("properties", {}), rule.get("required", [])
        if (not isinstance(props, dict) or not isinstance(required, list)
                or any(not isinstance(k, str) or k not in props for k in required)
                or len(set(required)) != len(required)):
            raise Rejected("UNSUPPORTED_SCHEMA")
        additional = rule.get("additionalProperties", True)
        if type(additional) is not bool:
            _schema(additional, depth + 1)
        for child in props.values():
            _schema(child, depth + 1)
    elif typ == "array" and "items" in rule:
        _schema(rule["items"], depth + 1)
    return rule


def _matches(value, rule):
    typ = rule["type"]
    typecheck = {
        "object": lambda x: isinstance(x, dict), "array": lambda x: isinstance(x, list),
        "string": lambda x: isinstance(x, str), "boolean": lambda x: type(x) is bool,
        "integer": lambda x: type(x) is int,
        "number": lambda x: type(x) in (float, int), "null": lambda x: x is None,
    }
    if not typecheck[typ](value):
        return False
    if "enum" in rule and all(canonical(item) != canonical(value) for item in rule["enum"]):
        return False
    if typ == "object":
        props, additional = rule.get("properties", {}), rule.get("additionalProperties", True)
        if not set(rule.get("required", [])) <= value.keys():
            return False
        for key, child in value.items():
            if key in props:
                child_rule = props[key]
            else:
                if additional is False:
                    return False
                if additional is True:
                    continue
                child_rule = additional
            if not _matches(child, child_rule):
                return False
    elif typ == "array":
        if len(value) < rule.get("minItems", 0) or len(value) > rule.get("maxItems", math.inf):
            return False
        if "items" in rule and any(not _matches(item, rule["items"]) for item in value):
            return False
    elif typ == "string":
        if not rule.get("minLength", 0) <= len(value) <= rule.get("maxLength", math.inf):
            return False
    elif typ in ("integer", "number") and not rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf):
        return False
    return True


@dataclass(frozen=True)
class ToolRef:
    server: str
    name: str
    schema: str

    def __post_init__(self):
        _name(self.server)
        _name(self.name)
        if not isinstance(self.schema, str) or not _DIGEST.fullmatch(self.schema):
            raise Rejected("VALIDATION")


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict
    effect: str
    result_limit: int = _RESULT_LIMIT

    def advertisement(self):
        _name(self.name)
        if (not isinstance(self.description, str) or len(self.description) > 500 or
                self.effect not in ("read", "write") or type(self.result_limit) is not int or
                not 32 <= self.result_limit <= _RESULT_LIMIT):
            raise Rejected("VALIDATION")
        schema = json.loads(_blob(self.input_schema))
        _schema(schema)
        if schema["type"] != "object":
            raise Rejected("UNSUPPORTED_SCHEMA")
        return {"description": self.description, "input": schema, "effect": self.effect, "resultLimit": self.result_limit}


def _legacy_unverified_write_cancel(row):
    return row["status"] == "cancelled" and row["effect"] == "write" and row["claim"] is not None


def mcp_write_summary(db, scope, *, peer=None):
    """Coarse counts from the caller's SQLite snapshot, never call metadata."""
    result = {"inFlight":0,"unresolved":0}
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mcp_calls'").fetchone():
        return result
    query = """SELECT status,COUNT(*) FROM mcp_calls WHERE scope=? AND effect='write'
               AND (status IN ('in_flight','uncertain','cancel_pending')
                    OR (status='cancelled' AND claim IS NOT NULL))"""
    args = (scope,)
    if peer is not None:
        query += " AND actor=?"
        args += (peer,)
    for status,count in db.execute(query+" GROUP BY status",args):
        result["inFlight" if status=="in_flight" else "unresolved"] += count
    return result


class ToolFabric:
    def __init__(self, store, *, now=time.time, retain_large_results=False, initialize=True):
        if type(retain_large_results) is not bool:
            raise Rejected("VALIDATION")
        self.store, self.now = store, now
        self.retain_large_results = retain_large_results
        if not initialize:
            return
        with store.transaction() as db:
            for sql in (
                "CREATE TABLE IF NOT EXISTS mcp_servers (scope TEXT, server TEXT, revision INTEGER NOT NULL,"
                " enabled INTEGER NOT NULL, version TEXT NOT NULL, transport TEXT NOT NULL, PRIMARY KEY(scope,server))",
                "CREATE TABLE IF NOT EXISTS mcp_tools (scope TEXT, server TEXT, name TEXT, schema TEXT NOT NULL,"
                " advertisement TEXT NOT NULL, PRIMARY KEY(scope,server,name))",
                "CREATE TABLE IF NOT EXISTS mcp_grants (scope TEXT, subject TEXT, server TEXT, name TEXT,"
                " schema TEXT NOT NULL, revision INTEGER NOT NULL, enabled INTEGER NOT NULL, invokable INTEGER NOT NULL,"
                " expires REAL, PRIMARY KEY(scope,subject,server,name))",
                "CREATE TABLE IF NOT EXISTS mcp_calls (id TEXT PRIMARY KEY, scope TEXT NOT NULL, actor TEXT NOT NULL,"
                " opkey TEXT NOT NULL, server TEXT NOT NULL, name TEXT NOT NULL, schema TEXT NOT NULL, args_hash TEXT NOT NULL,"
                " grant_revision INTEGER NOT NULL, server_revision INTEGER NOT NULL, effect TEXT NOT NULL,"
                " result_limit INTEGER NOT NULL, status TEXT NOT NULL, claim TEXT, result TEXT, receipt TEXT,"
                " UNIQUE(scope,actor,opkey))",
                "CREATE TABLE IF NOT EXISTS mcp_result_artifacts (call TEXT PRIMARY KEY, scope TEXT NOT NULL,"
                " size INTEGER NOT NULL, digest TEXT NOT NULL, expires REAL NOT NULL, content BLOB NOT NULL)",
                "CREATE INDEX IF NOT EXISTS mcp_result_artifacts_scope ON mcp_result_artifacts(scope,expires)",
                "CREATE TABLE IF NOT EXISTS mcp_audit (seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, subject TEXT NOT NULL,"
                " operation TEXT NOT NULL, resource TEXT NOT NULL, revision INTEGER, observed REAL NOT NULL)",
            ):
                db.execute(sql)

    def _scope(self, actor, operation, scope):
        if not isinstance(scope, str) or not scope or len(scope) > 160:
            raise Rejected("VALIDATION")
        self.store._authorize(actor, "mcp." + operation, scope)

    def _audit(self, db, scope, actor, operation, resource, revision=None):
        db.execute("INSERT INTO mcp_audit(scope,subject,operation,resource,revision,observed) VALUES(?,?,?,?,?,?)",
                   (scope, actor.subject, operation, resource, revision, self.now()))

    def register(self, actor, scope, server, tools, *, version, transport="stdio", expected_revision=None):
        self._scope(actor, "manage", scope)
        _name(server)
        _name(version)
        if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 0):
            raise Rejected("VALIDATION")
        if transport != "stdio" or len(tools) > 128:
            raise Rejected("UNSUPPORTED_TRANSPORT")
        ads = {}
        for tool in tools:
            if not isinstance(tool, Tool) or tool.name in ads:
                raise Rejected("VALIDATION")
            ad = tool.advertisement()
            ads[tool.name] = (_digest({k: ad[k] for k in ("input", "effect", "resultLimit")}), canonical(ad))
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM mcp_servers WHERE scope=? AND server=?", (scope, server)).fetchone()
            if expected_revision is not None and (row["revision"] if row else 0) != expected_revision:
                raise Rejected("STALE_CATALOG_REVISION")
            original = {x["name"]: (x["schema"], x["advertisement"]) for x in
                        db.execute("SELECT * FROM mcp_tools WHERE scope=? AND server=?", (scope, server))}
            if row and (row["version"], row["transport"], original) == (version, transport, ads):
                return tuple(ToolRef(server, n, ad[0]) for n, ad in sorted(ads.items()))
            revision, enabled = (row["revision"] + 1, row["enabled"]) if row else (1, 1)
            db.execute("INSERT INTO mcp_servers VALUES(?,?,?,?,?,?) ON CONFLICT(scope,server) DO UPDATE SET "
                       "revision=excluded.revision, version=excluded.version, transport=excluded.transport",
                       (scope, server, revision, enabled, version, transport))
            db.execute("DELETE FROM mcp_tools WHERE scope=? AND server=?", (scope, server))
            for name, (digest, advertisement) in ads.items():
                db.execute("INSERT INTO mcp_tools VALUES(?,?,?,?,?)", (scope, server, name, digest, advertisement))
            runtime_changed = row is not None and (row["version"], row["transport"]) != (version, transport)
            db.execute("UPDATE mcp_grants SET enabled=0, revision=revision+1 WHERE scope=? AND server=? AND enabled=1"
                       " AND (? OR NOT EXISTS (SELECT 1 FROM mcp_tools t WHERE t.scope=mcp_grants.scope"
                       " AND t.server=mcp_grants.server AND t.name=mcp_grants.name AND t.schema=mcp_grants.schema))",
                       (scope, server, runtime_changed))
            # Every queued call was bound to its old server revision. Do not
            # leave it looking runnable or replay it after an explicit regrant.
            db.execute("UPDATE mcp_calls SET status='denied' WHERE scope=? AND server=? "
                       "AND status='queued' AND server_revision<>?",
                       (scope, server, revision))
            self._audit(db, scope, actor, "catalog", server, revision)
        return tuple(ToolRef(server, n, ad[0]) for n, ad in sorted(ads.items()))

    def refresh_local(self, actor, scope, connection, *, expected_version):
        """Read a pinned stdio catalog without overwriting a newer admin decision."""
        self._scope(actor, "manage", scope)
        _name(expected_version)
        if not isinstance(connection, LocalMcp):
            raise Rejected("UNSUPPORTED_TRANSPORT")
        if connection.server_version != expected_version:
            raise Rejected("SERVER_VERSION_MISMATCH")
        with self.store.transaction() as db:
            row = db.execute("SELECT revision FROM mcp_servers WHERE scope=? AND server=?",
                             (scope,connection.server)).fetchone()
            revision = row["revision"] if row else 0
        observed = connection.catalog()
        return self.register(actor, scope, connection.server, observed, version=expected_version,
                             expected_revision=revision)

    def set_enabled(self, actor, scope, server, enabled):
        self._scope(actor, "manage", scope)
        _name(server)
        if type(enabled) is not bool:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            if enabled and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='plugin_mcp_binding'").fetchone():
                binding = db.execute("SELECT plugin FROM plugin_mcp_binding WHERE scope=? AND server=?",
                                     (scope, server)).fetchone()
                if binding:
                    from .plugins import Plugins
                    self.store._authorize(actor, "plugin.manage", "plugin/" + binding["plugin"])
                    Plugins._require_mcp_permission(db, binding["plugin"])
            return self._set_enabled(db, actor, scope, server, enabled)

    def _set_enabled(self, db, actor, scope, server, enabled):
        row = db.execute("SELECT enabled,revision FROM mcp_servers WHERE scope=? AND server=?", (scope, server)).fetchone()
        if row is None:
            raise Rejected("NOT_FOUND")
        revision = row["revision"] + int(bool(row["enabled"]) is not enabled)
        db.execute("UPDATE mcp_servers SET enabled=?,revision=? WHERE scope=? AND server=?",
                   (enabled, revision, scope, server))
        if not enabled or not row["enabled"]:
            # Re-enable must not restore old authority, including grants
            # retained by an older runtime while the server was disabled.
            db.execute("UPDATE mcp_grants SET enabled=0,revision=revision+1 "
                       "WHERE scope=? AND server=? AND enabled=1", (scope, server))
            db.execute("UPDATE mcp_calls SET status='denied' WHERE scope=? AND server=? AND status='queued'",
                       (scope, server))
        self._audit(db, scope, actor, "enable" if enabled else "disable", server, revision)
        return revision

    def _tool(self, db, scope, ref):
        if not isinstance(ref, ToolRef):
            raise Rejected("VALIDATION")
        row = db.execute("SELECT t.*,s.revision AS server_revision,s.enabled FROM mcp_tools t JOIN mcp_servers s"
                         " ON t.scope=s.scope AND t.server=s.server WHERE t.scope=? AND t.server=? AND t.name=?",
                         (scope, ref.server, ref.name)).fetchone()
        if row is None or row["schema"] != ref.schema:
            raise Rejected("STALE_TOOL_REF")
        if not row["enabled"]:
            raise Rejected("SERVER_DISABLED")
        return row

    def grant(self, actor, scope, subject, ref, *, invoke=False, expires=None):
        self._scope(actor, "manage", scope)
        _name(subject)
        if type(invoke) is not bool or (expires is not None and
                (type(expires) not in (int, float) or expires <= self.now() or expires > 1e15 or not math.isfinite(expires))):
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            self._tool(db, scope, ref)
            old = db.execute("SELECT revision FROM mcp_grants WHERE scope=? AND subject=? AND server=? AND name=?",
                             (scope, subject, ref.server, ref.name)).fetchone()
            revision = old["revision"] + 1 if old else 1
            db.execute("INSERT INTO mcp_grants VALUES(?,?,?,?,?,?,1,?,?) ON CONFLICT(scope,subject,server,name)"
                       " DO UPDATE SET schema=excluded.schema,revision=excluded.revision,enabled=1,"
                       " invokable=excluded.invokable,expires=excluded.expires",
                       (scope, subject, ref.server, ref.name, ref.schema, revision, invoke, expires))
            self._audit(db, scope, actor, "grant", subject + "/" + ref.server + "/" + ref.name, revision)
            return revision

    def revoke(self, actor, scope, subject, server, name):
        self._scope(actor, "manage", scope)
        for field in (subject, server, name):
            _name(field)
        with self.store.transaction() as db:
            row = db.execute("UPDATE mcp_grants SET enabled=0,revision=revision+1 WHERE scope=? AND subject=? AND"
                             " server=? AND name=? RETURNING revision", (scope, subject, server, name)).fetchone()
            if row is None:
                raise Rejected("NOT_FOUND")
            self._audit(db, scope, actor, "revoke", subject + "/" + server + "/" + name, row["revision"])
            return row["revision"]

    def _grant(self, db, actor, scope, ref, *, invoke):
        row = db.execute("SELECT * FROM mcp_grants WHERE scope=? AND subject=? AND server=? AND name=?",
                         (scope, actor.subject, ref.server, ref.name)).fetchone()
        if (row is None or not row["enabled"] or (invoke and not row["invokable"])
                or (row["expires"] is not None and row["expires"] <= self.now()) or row["schema"] != ref.schema):
            raise Rejected("GRANT_DENIED")
        return row

    def discover(self, actor, scope, query=""):
        self._scope(actor, "discover", scope)
        if not isinstance(query, str) or len(query) > 200:
            raise Rejected("VALIDATION")
        q = query.casefold()
        with self.store.read_snapshot() as db:
            db.create_function("mcp_casefold", 1, str.casefold, deterministic=True)
            rows = db.execute(
                "SELECT t.*,g.invokable FROM mcp_tools t JOIN mcp_servers s ON t.scope=s.scope AND t.server=s.server"
                " JOIN mcp_grants g ON t.scope=g.scope AND t.server=g.server AND t.name=g.name AND t.schema=g.schema"
                " WHERE t.scope=? AND g.subject=? AND s.enabled=1 AND g.enabled=1 AND (g.expires IS NULL OR g.expires>?)"
                " AND (?='' OR instr(mcp_casefold(t.server || ' ' || t.name || ' ' || "
                " coalesce(json_extract(t.advertisement,'$.description'),'')),?)>0)"
                " ORDER BY t.server,t.name LIMIT 500", (scope, actor.subject, self.now(), q, q))
            items = []
            for row in rows:
                ad = json.loads(row["advertisement"])
                items.append({"ref": ToolRef(row["server"], row["name"], row["schema"]),
                              "description": ad["description"], "effect": ad["effect"],
                              "invoke": bool(row["invokable"]) and f"mcp.invoke@{scope}" in actor.grants})
            return items

    def task_grant_summary(self, actor, run, task_id, *, storeInstance):
        """Read stored grants for one current assignment, never runtime permissions."""
        from .kernel import identifier

        scope = "run/" + identifier(run)
        task_id = identifier(task_id)
        self._scope(actor, "inspect_assignment", scope)
        with self.store.read_snapshot() as db:
            aggregate = db.execute("SELECT state,version,generation FROM aggregates WHERE stream=?",
                                   (scope,)).fetchone()
            if aggregate is None:
                raise Rejected("NOT_FOUND")
            state = json.loads(aggregate["state"])
            if actor.subject not in {state["createdBy"],state["lead"]}:
                raise Rejected("SCOPE_DENIED")
            instance = self._assignment_instance(db,storeInstance)
            task = state["tasks"].get(task_id)
            if not task or not task.get("peer"):
                raise Rejected("MCP_TASK_UNASSIGNED")
            now = self.now()
            tables = db.execute("""SELECT COUNT(*) FROM sqlite_master WHERE type='table'
                AND name IN ('mcp_grants','mcp_servers','mcp_tools')""").fetchone()[0]
            if tables not in {0,3}:
                raise Rejected("MCP_STORE_UNAVAILABLE")
            rows = [] if tables==0 else db.execute("""
                SELECT g.server,g.name,g.schema,g.revision,g.enabled,g.invokable,g.expires,
                       s.enabled AS server_enabled,t.schema AS current_schema
                FROM mcp_grants g
                LEFT JOIN mcp_servers s ON g.scope=s.scope AND g.server=s.server
                LEFT JOIN mcp_tools t ON g.scope=t.scope AND g.server=t.server AND g.name=t.name
                WHERE g.scope=? AND g.subject=?
                ORDER BY g.server,g.name LIMIT 51
                """,(scope,task["peer"])).fetchall()
            def status(row):
                if not row["enabled"]:
                    return "REVOKED"
                if row["expires"] is not None and row["expires"] <= now:
                    return "EXPIRED"
                if row["schema"] != row["current_schema"]:
                    return "SCHEMA_CHANGED"
                if not row["server_enabled"]:
                    return "SERVER_DISABLED"
                return "INVOKE_GRANTED" if row["invokable"] else "DISCOVERY_ONLY"
            return {"run":run,"taskId":task_id,"peer":task["peer"],"attempt":task["attempt"],
                    "sequence":aggregate["version"],"generation":aggregate["generation"],"storeInstance":instance,
                    "more":len(rows)>50,"tools":[{"server":row["server"],"name":row["name"],
                    "revision":row["revision"],"status":status(row)} for row in rows[:50]]}

    def _assignment_instance(self, db, expected):
        if not isinstance(expected,str) or not re.fullmatch(r"[a-f0-9]{32}",expected):
            raise Rejected("VALIDATION")
        current = self.store.instance(db)
        if current != expected:
            raise Rejected("STORE_INSTANCE_CHANGED")
        return current

    def revoke_task_grant(self, actor, run, *, taskId, peer, attempt, generation, sequence, server, name, revision, storeInstance):
        """Revoke only the observed grant for the exact current Run/Peer assignment."""
        from .kernel import identifier

        scope = "run/" + identifier(run)
        task_id = identifier(taskId)
        self._scope(actor, "revoke_assignment", scope)
        for value in (peer,server,name):
            _name(value)
        if any(type(value) is not int or not 1 <= value < 2**63
               for value in (attempt,generation,sequence,revision)):
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            aggregate = db.execute("SELECT state,version,generation FROM aggregates WHERE stream=?",
                                   (scope,)).fetchone()
            if aggregate is None:
                raise Rejected("NOT_FOUND")
            state = json.loads(aggregate["state"])
            if actor.subject not in {state["createdBy"],state["lead"]}:
                raise Rejected("SCOPE_DENIED")
            self._assignment_instance(db,storeInstance)
            task = state["tasks"].get(task_id)
            if (aggregate["version"] != sequence or aggregate["generation"] != generation
                or state.get("completed") or state.get("stopped") or not task or task.get("peer") != peer
                or task.get("attempt") != attempt
                or task.get("status") not in {"ASSIGNED","IN_PROGRESS","REVIEWING","REVISION_REQUIRED"}):
                raise Rejected("STALE_MCP_ASSIGNMENT")
            result = db.execute("""
                UPDATE mcp_grants SET enabled=0,revision=revision+1
                 WHERE scope=? AND subject=? AND server=? AND name=? AND enabled=1 AND revision=?
                 RETURNING revision
                """,(scope,peer,server,name,revision)).fetchone()
            if result is None:
                raise Rejected("STALE_MCP_GRANT")
            # Calls not yet claimed are safe to close now. An in-flight or
            # uncertain call may already have had an effect; leave it alone.
            denied = db.execute("""
                UPDATE mcp_calls SET status='denied'
                 WHERE scope=? AND actor=? AND server=? AND name=? AND status='queued'
                """,(scope,peer,server,name)).rowcount
            self._audit(db,scope,actor,"revoke",peer+"/"+server+"/"+name,result["revision"])
            return {"run":run,"taskId":task_id,"peer":peer,"server":server,"name":name,
                    "revision":result["revision"],"status":"REVOKED","queuedDenied":denied}

    def schema(self, actor, scope, ref):
        self._scope(actor, "discover", scope)
        with self.store.transaction() as db:
            tool = self._tool(db, scope, ref)
            self._grant(db, actor, scope, ref, invoke=False)
            return json.loads(tool["advertisement"])["input"]

    def status(self, actor, scope, call_id):
        self._scope(actor, "invoke", scope)
        with self.store.transaction() as db:
            row = self._call(db, scope, call_id, actor)
            # A revoked grant still allows its owner to see whether an earlier
            # operation had taken effect, but never its output.
            return self._receipt(row)

    @staticmethod
    def _allows_dispatch(db, scope):
        if not scope.startswith("run/"):
            return True
        row = db.execute("SELECT state FROM aggregates WHERE stream=?", (scope,)).fetchone()
        if row is None:
            return False
        try:
            state = json.loads(row["state"])
        except (ValueError, RecursionError):
            return False
        return (isinstance(state,dict) and state.get("stopped") is False and
                state.get("completed") is False)

    def dispatch_local(self, actor, worker, scope, call_id, args, connection):
        """Run one claimed call using a connection already bound by the trusted host."""
        self._scope(worker, "worker", scope)
        if not isinstance(connection, LocalMcp):
            raise Rejected("UNSUPPORTED_TRANSPORT")
        prior = self.status(actor, scope, call_id)
        ref = prior["ref"]
        if ref.server != connection.server:
            raise Rejected("SERVER_BINDING_MISMATCH")
        if prior["status"] != "queued":
            return self.claim(actor, scope, call_id, args)[0]
        # Authenticate local connection identity and schema before claiming the
        # effect, so rejected setup/health checks never become write uncertainty.
        with self.store.transaction() as db:
            server = db.execute("SELECT version FROM mcp_servers WHERE scope=? AND server=?",
                                (scope,ref.server)).fetchone()
            if not server or connection.server_version != server["version"]:
                raise Rejected("SERVER_VERSION_MISMATCH")
            can_dispatch = self._allows_dispatch(db,scope)
        if not can_dispatch:
            return self.claim(actor,scope,call_id,args)[0]
        observed = connection.catalog()
        if not any(_bound_ref(connection.server, tool) == ref for tool in observed):
            raise Rejected("STALE_TOOL_REF")
        claimed, token = self.claim(actor, scope, call_id, args)
        if token is None:
            return claimed
        try:
            response = connection.call(ref.name, args)
        except McpTransportError:
            return self.finish(worker, scope, call_id, token, outcome="transport_lost")
        except (McpRemoteError, Rejected):
            # A server tool error never proves the operation had no side effect.
            return self.finish(worker, scope, call_id, token, outcome="failed")
        return self.finish(worker, scope, call_id, token, outcome="completed", result=response)

    @staticmethod
    def _receipt(row):
        legacy_cancel = _legacy_unverified_write_cancel(row)
        return {"callId": row["id"], "status": "uncertain" if legacy_cancel else row["status"],
                "ref": ToolRef(row["server"], row["name"], row["schema"]),
                "grantRevision": row["grant_revision"], "effectReceipt": None if legacy_cancel else row["receipt"]}

    def _call(self, db, scope, call_id, actor=None):
        row = db.execute("SELECT * FROM mcp_calls WHERE scope=? AND id=?", (scope, call_id)).fetchone()
        if row is None or (actor is not None and row["actor"] != actor.subject):
            raise Rejected("NOT_FOUND")
        return row

    def enqueue(self, actor, scope, ref, operation_key, args):
        self._scope(actor, "invoke", scope)
        _name(operation_key)
        args_fingerprint = _digest(args)
        with self.store.transaction() as db:
            tool = self._tool(db, scope, ref)
            grant = self._grant(db, actor, scope, ref, invoke=True)
            ad = json.loads(tool["advertisement"])
            if not _matches(args, ad["input"]):
                raise Rejected("INPUT_SCHEMA_MISMATCH")
            old = db.execute("SELECT * FROM mcp_calls WHERE scope=? AND actor=? AND opkey=?",
                             (scope, actor.subject, operation_key)).fetchone()
            if old:
                if ((old["server"], old["name"], old["schema"], old["args_hash"]) !=
                        (ref.server, ref.name, ref.schema, args_fingerprint)):
                    raise Rejected("IDEMPOTENCY_CONFLICT")
                return self._receipt(old)
            if not self._allows_dispatch(db,scope):
                raise Rejected("MCP_RUN_NOT_OPEN")
            call_id = str(uuid4())
            db.execute("INSERT INTO mcp_calls VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'queued',NULL,NULL,NULL)",
                       (call_id, scope, actor.subject, operation_key, ref.server, ref.name, ref.schema, args_fingerprint,
                        grant["revision"], tool["server_revision"], ad["effect"], ad["resultLimit"]))
            self._audit(db, scope, actor, "queue", call_id, grant["revision"])
            return self._receipt(self._call(db, scope, call_id, actor))

    def claim(self, actor, scope, call_id, args):
        self._scope(actor, "invoke", scope)
        fingerprint = _digest(args)
        with self.store.transaction() as db:
            row = self._call(db, scope, call_id, actor)
            if row["args_hash"] != fingerprint:
                raise Rejected("IDEMPOTENCY_CONFLICT")
            if row["status"] != "queued":
                return self._receipt(row), None
            ref = ToolRef(row["server"], row["name"], row["schema"])
            try:
                if not self._allows_dispatch(db,scope):
                    raise Rejected("MCP_RUN_NOT_OPEN")
                tool = self._tool(db, scope, ref)
                grant = self._grant(db, actor, scope, ref, invoke=True)
                if (tool["server_revision"] != row["server_revision"] or grant["revision"] != row["grant_revision"]):
                    raise Rejected("STALE_POLICY")
                if not _matches(args, json.loads(tool["advertisement"])["input"]):
                    raise Rejected("INPUT_SCHEMA_MISMATCH")
            except Rejected:
                db.execute("UPDATE mcp_calls SET status='denied' WHERE id=?", (call_id,))
                self._audit(db, scope, actor, "dispatch-denied", call_id, row["grant_revision"])
                return self._receipt(self._call(db, scope, call_id, actor)), None
            if row["effect"] == "write" and scope.startswith("run/"):
                from .migration import leased_move_holds_mcp_write
                if leased_move_holds_mcp_write(db,scope.removeprefix("run/"),actor.subject):
                    return {**self._receipt(row),"heldReason":"MIGRATION_RECONCILIATION_REQUIRED"}, None
            token = str(uuid4())
            db.execute("UPDATE mcp_calls SET status='in_flight',claim=? WHERE id=?", (token, call_id))
            self._audit(db, scope, actor, "dispatch", call_id, row["grant_revision"])
            return self._receipt(self._call(db, scope, call_id, actor)), token

    def cancel(self, actor, scope, call_id):
        self._scope(actor, "invoke", scope)
        with self.store.transaction() as db:
            row = self._call(db, scope, call_id, actor)
            next_state = {"queued": "cancelled", "in_flight": "cancel_pending"}.get(row["status"])
            if next_state:
                db.execute("UPDATE mcp_calls SET status=? WHERE id=?", (next_state, call_id))
                self._audit(db, scope, actor, "cancel", call_id, row["grant_revision"])
            return self._receipt(self._call(db, scope, call_id, actor))

    def finish(self, worker, scope, call_id, token, *, outcome, result=None, effect_receipt=None):
        self._scope(worker, "worker", scope)
        if outcome not in ("completed", "cancelled", "transport_lost", "failed") or not isinstance(token, str):
            raise Rejected("VALIDATION")
        if effect_receipt is not None:
            _name(effect_receipt)
        with self.store.transaction() as db:
            row = self._call(db, scope, call_id)
            if row["claim"] != token or row["status"] not in ("in_flight", "cancel_pending"):
                raise Rejected("STALE_CLAIM")
            status = outcome
            if row["effect"] == "write" and outcome != "completed":
                status = "uncertain"
                if outcome == "cancelled":
                    # A cancel acknowledgement does not say whether the write
                    # took effect before it arrived. Require reconciliation.
                    effect_receipt = None
            elif outcome == "transport_lost":
                status = "unavailable"
            data = None
            if outcome == "completed":
                # Successful completion is durable even when the payload must
                # be dropped. Never retain a late reply after policy changed
                # or the caller requested cancellation.
                now = self.now()
                if (row["status"] != "in_flight" or not self._allows_dispatch(db,scope)
                        or not self._result_policy_current(db,row,now)):
                    status = "result_omitted"
                else:
                    try:
                        data = _blob(result, row["result_limit"]).decode("utf-8")
                    except Rejected:
                        status = "result_omitted"
                        if self.retain_large_results and self._retain_result(db,row,result,now):
                            status = "result_stored"
            db.execute("UPDATE mcp_calls SET status=?,result=?,receipt=? WHERE id=?",
                       (status, data, effect_receipt, call_id))
            self._audit(db, scope, worker, status, call_id, row["grant_revision"])
            return self._receipt(self._call(db, scope, call_id))

    @staticmethod
    def _result_policy_current(db, row, now):
        return db.execute("""SELECT 1 FROM mcp_grants g JOIN mcp_servers s ON s.scope=g.scope AND s.server=g.server
                             JOIN mcp_tools t ON t.scope=g.scope AND t.server=g.server AND t.name=g.name AND t.schema=g.schema
                             WHERE g.scope=? AND g.subject=? AND g.server=? AND g.name=? AND g.schema=?
                             AND g.revision=? AND s.revision=? AND g.enabled=1 AND g.invokable=1 AND s.enabled=1
                             AND (g.expires IS NULL OR g.expires>?)""",
                          (row["scope"],row["actor"],row["server"],row["name"],row["schema"],
                           row["grant_revision"],row["server_revision"],now)).fetchone() is not None

    def _retain_result(self, db, row, result, now):
        try:
            data = _blob(result,_ARTIFACT_LIMIT)
        except Rejected:
            return False
        db.execute("DELETE FROM mcp_result_artifacts WHERE scope=? AND expires<=?",(row["scope"],now))
        stored, total = db.execute(
            "SELECT COUNT(*),COALESCE(SUM(size),0) FROM mcp_result_artifacts WHERE scope=?",(row["scope"],)
        ).fetchone()
        if stored >= _ARTIFACT_SCOPE_COUNT or total + len(data) > _ARTIFACT_SCOPE_BYTES:
            return False
        db.execute("INSERT INTO mcp_result_artifacts VALUES(?,?,?,?,?,?)",
                   (row["id"],row["scope"],len(data),sha256(data).hexdigest(),now+_ARTIFACT_TTL,data))
        return True

    @staticmethod
    def _require_reconcilable_write(row):
        if row["effect"] != "write" or (row["status"] not in ("uncertain", "in_flight", "cancel_pending")
                                        and not _legacy_unverified_write_cancel(row)):
            raise Rejected("INVALID_TRANSITION")

    def reconciliation_store(self, worker, scope, call_id):
        """Pin the exact store before an authorized worker reads target evidence."""
        self._scope(worker, "worker", scope)
        with self.store.read_snapshot() as db:
            self._require_reconcilable_write(self._call(db, scope, call_id))
            return self.store.instance(db)

    def reconcile(self, worker, scope, call_id, *, applied, effect_receipt, expected_instance):
        self._scope(worker, "worker", scope)
        _name(effect_receipt)
        if (type(applied) is not bool or not isinstance(expected_instance, str)
                or not re.fullmatch(r"[a-f0-9]{32}", expected_instance)):
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            if self.store.instance(db) != expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            row = self._call(db, scope, call_id)
            self._require_reconcilable_write(row)
            status = "reconciled_applied" if applied else "reconciled_no_effect"
            db.execute("UPDATE mcp_calls SET status=?,receipt=? WHERE id=?", (status, effect_receipt, call_id))
            self._audit(db, scope, worker, status, call_id, row["grant_revision"])
            return self._receipt(self._call(db, scope, call_id))

    def _authorize_result(self, db, actor, scope, call_id):
        row = self._call(db, scope, call_id, actor)
        ref = ToolRef(row["server"],row["name"],row["schema"])
        tool = self._tool(db,scope,ref)
        grant = self._grant(db,actor,scope,ref,invoke=True)
        if tool["server_revision"] != row["server_revision"] or grant["revision"] != row["grant_revision"]:
            raise Rejected("STALE_POLICY")
        return row

    def result(self, actor, scope, call_id):
        self._scope(actor, "invoke", scope)
        with self.store.transaction() as db:
            row = self._authorize_result(db,actor,scope,call_id)
            result = {**self._receipt(row), "output":json.loads(row["result"]) if row["result"] is not None else None}
            if row["status"] == "result_stored" and f"mcp.artifact@{scope}" in actor.grants:
                artifact = db.execute("SELECT size,digest FROM mcp_result_artifacts WHERE call=? AND scope=? AND expires>?",
                                      (call_id,scope,self.now())).fetchone()
                if artifact:
                    result["artifact"] = {"callId":call_id,"size":artifact["size"],"sha256":artifact["digest"]}
            return result

    def read_result_artifact(self, actor, scope, call_id):
        self._scope(actor, "invoke", scope)
        self._scope(actor, "artifact", scope)
        with self.store.transaction() as db:
            row = self._authorize_result(db,actor,scope,call_id)
            artifact = db.execute("""SELECT size,digest,CASE WHEN length(content)<=? THEN content END AS content
                                     FROM mcp_result_artifacts WHERE call=? AND scope=? AND expires>?""",
                                  (_ARTIFACT_LIMIT,call_id,scope,self.now())).fetchone()
            if row["status"] != "result_stored" or artifact is None:
                raise Rejected("MCP_ARTIFACT_UNAVAILABLE")
            raw = artifact["content"]
            if (not isinstance(raw,bytes) or len(raw) != artifact["size"] or
                    sha256(raw).hexdigest() != artifact["digest"]):
                raise Rejected("MCP_ARTIFACT_INTEGRITY")
            try:
                return {"callId":call_id,"sha256":artifact["digest"],"output":json.loads(raw)}
            except (ValueError,RecursionError):
                raise Rejected("MCP_ARTIFACT_INTEGRITY") from None

    def fence_restored_authority(self, actor):
        """Quarantine copied MCP authority and unsettled calls, without transport."""
        self.store._authorize(actor, "checkpoint.restore", "system")
        with self.store.transaction() as db:
            if (db.execute("SELECT 1 FROM mcp_servers WHERE revision>=?", (2**63-1,)).fetchone()
                    or db.execute("SELECT 1 FROM mcp_grants WHERE revision>=?", (2**63-1,)).fetchone()):
                raise Rejected("MCP_RECOVERY_REVISION_EXHAUSTED")
            db.execute("UPDATE mcp_servers SET enabled=0,revision=revision+1")
            db.execute("UPDATE mcp_grants SET enabled=0,revision=revision+1")
            db.execute("""UPDATE mcp_calls SET claim=NULL,status=CASE
                          WHEN status='queued' THEN 'denied'
                          WHEN effect='write' THEN 'uncertain'
                          ELSE 'unavailable' END
                          WHERE status IN ('queued','in_flight','cancel_pending')""")

    def audit(self, actor, scope):
        self._scope(actor, "manage", scope)
        with self.store.transaction() as db:
            return [dict(row) for row in db.execute("SELECT * FROM mcp_audit WHERE scope=? ORDER BY seq DESC LIMIT 200", (scope,))]


def _bound_ref(server, tool):
    ad = tool.advertisement()
    return ToolRef(server, tool.name, _digest({k: ad[k] for k in ("input", "effect", "resultLimit")}))


class McpTransportError(Exception):
    """No reliable response; a dispatched write must not be replayed."""


class McpRemoteError(Exception):
    """The server did respond with a protocol/tool error."""


def _unique_rpc_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _reject_rpc_constant(_):
    raise ValueError("non-JSON number")


def _rpc_float(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("nonfinite JSON number")
    return value


class LocalMcp:
    """Explicitly host-configured local MCP JSON-RPC stdio client.

    The executable, arguments, work directory, and side-effect overrides are
    trusted deployment settings, not discovered or supplied through a tool
    call. This transport does not claim to sandbox a subprocess.
    """

    PROTOCOL = "2025-06-18"
    FRAME_LIMIT = 96 * 1024

    def __init__(self, server, argv, *, directory, read_tools=(), timeout=2.0):
        self.server = _name(server)
        if (not isinstance(argv, (list, tuple)) or not argv or
                any(not isinstance(arg, str) or "\x00" in arg for arg in argv)):
            raise Rejected("VALIDATION")
        exe = Path(argv[0])
        cwd = Path(directory)
        if not exe.is_absolute() or not exe.is_file() or not cwd.is_absolute() or not cwd.is_dir():
            raise Rejected("VALIDATION")
        if type(timeout) not in (int, float) or not 0.01 <= timeout <= 30:
            raise Rejected("VALIDATION")
        self.read_tools = frozenset(_name(s) for s in read_tools)
        self.argv, self.cwd, self.timeout = tuple(argv), cwd, timeout
        self.process = None
        self.request_id = 0
        self.output = Queue(maxsize=64)
        self.broken = Event()
        self.lock = Lock()
        self.used = False
        self.server_version = None

    def __enter__(self):
        if self.used:
            raise McpTransportError("client_is_single_session")
        self.used = True
        # Withhold process environment secrets and shell expansion.
        env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "WINDIR", "LANG")}
        try:
            self.process = subprocess.Popen(self.argv, cwd=self.cwd, env=env, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0, shell=False)
            Thread(target=self._reader, daemon=True).start()
            reply = self._request("initialize", {"protocolVersion": self.PROTOCOL, "capabilities": {},
                                                "clientInfo": {"name": "dreaming-slp", "version": "0.1"}})
            caps = reply.get("capabilities") if isinstance(reply, dict) else None
            if not isinstance(caps, dict) or "tools" not in caps or reply.get("protocolVersion") != self.PROTOCOL:
                raise McpRemoteError("unsupported_protocol")
            info = reply.get("serverInfo")
            if not isinstance(info, dict):
                raise McpRemoteError("invalid_server_info")
            try:
                version = _name(info.get("version"))
            except Rejected:
                raise McpRemoteError("invalid_server_info") from None
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"}, time.monotonic() + self.timeout)
            self.server_version = version
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.server_version = None
        p = self.process
        if p is None:
            return
        self.broken.set()
        if p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=min(1.0, self.timeout))
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=2.0)
        p.stdin.close()
        p.stdout.close()
        self.process = None

    def _reader(self):
        # os.read chunks avoid unbounded readline allocation and make framing
        # independent of the Windows/POSIX pipe atomic-write sizes.
        p = self.process
        buf = bytearray()
        try:
            while chunk := os.read(p.stdout.fileno(), 4096):
                buf.extend(chunk)
                while (end := buf.find(b"\n")) >= 0:
                    if end > self.FRAME_LIMIT:
                        raise McpTransportError("frame_limit")
                    self.output.put_nowait(bytes(buf[:end]))
                    del buf[:end + 1]
                if len(buf) > self.FRAME_LIMIT:
                    raise McpTransportError("frame_limit")
        except (OSError, Full, McpTransportError):
            pass
        finally:
            try:
                self.output.put_nowait(None)
            except Full:
                self.broken.set()

    def _send(self, message, deadline):
        p = self.process
        if not p or self.broken.is_set() or p.poll() is not None:
            raise McpTransportError("connection_closed")
        payload = _blob(message, _ARGUMENT_LIMIT + 512) + b"\n"
        ack = Queue(maxsize=1)

        def write():
            data = memoryview(payload)
            try:
                while data:
                    written = os.write(p.stdin.fileno(), data)
                    if written < 1:
                        raise OSError
                    data = data[written:]
                ack.put_nowait(True)
            except (ValueError, OSError):
                ack.put_nowait(False)

        Thread(target=write, daemon=True).start()
        try:
            ok = ack.get(timeout=max(0, deadline - time.monotonic()))
        except Empty:
            ok = False
        if not ok:
            self.broken.set()
            raise McpTransportError("write_failed")

    def _request(self, method, params):
        with self.lock:
            self.request_id += 1
            wanted = self.request_id
            deadline = time.monotonic() + self.timeout
            self._send({"jsonrpc": "2.0", "id": wanted, "method": method, "params": params}, deadline)
            while time.monotonic() < deadline and not self.broken.is_set():
                try:
                    raw = self.output.get(timeout=max(0, deadline - time.monotonic()))
                except Empty:
                    self.broken.set()
                    raise McpTransportError("read_timeout") from None
                if raw is None:
                    self.broken.set()
                    raise McpTransportError("read_failed")
                try:
                    message = json.loads(raw.decode("utf-8"),object_pairs_hook=_unique_rpc_fields,
                                         parse_constant=_reject_rpc_constant,parse_float=_rpc_float)
                except (ValueError, RecursionError):
                    self.broken.set()
                    raise McpTransportError("invalid_json") from None
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    self.broken.set()
                    raise McpTransportError("invalid_rpc")
                msg_id = message.get("id")
                if "method" in message:
                    if (not isinstance(message["method"],str) or
                            not set(message) <= {"jsonrpc","id","method","params"}):
                        self.broken.set()
                        raise McpTransportError("invalid_rpc")
                    if type(msg_id) in (int, str) and (type(msg_id) is int or len(msg_id) < 160):
                        self._send({"jsonrpc": "2.0", "id": msg_id,
                                    "error": {"code": -32601, "message": "Method not enabled"}}, deadline)
                    continue
                if type(msg_id) is not int or msg_id != wanted:
                    continue
                if set(message) == {"jsonrpc","id","result"}:
                    return message["result"]
                error = message.get("error")
                if (set(message) == {"jsonrpc","id","error"} and type(error) is dict and
                        {"code","message"} <= set(error) <= {"code","message","data"} and
                        type(error["code"]) is int and isinstance(error["message"],str)):
                    raise McpRemoteError("rpc_error")
                self.broken.set()
                raise McpTransportError("invalid_rpc")
            self.broken.set()
            raise McpTransportError("read_timeout")

    def catalog(self):
        tools, cursor = [], None
        seen = set()
        for _ in range(8):
            reply = self._request("tools/list", {"cursor": cursor} if cursor else {})
            if not isinstance(reply, dict) or not isinstance(reply.get("tools"), list):
                raise McpRemoteError("invalid_catalog")
            for item in reply["tools"]:
                if not isinstance(item, dict):
                    raise McpRemoteError("invalid_catalog")
                name = _name(item.get("name"))
                if name in seen or len(tools) >= 128:
                    raise McpRemoteError("invalid_catalog")
                seen.add(name)
                tool = Tool(name, item.get("description", ""), item.get("inputSchema"),
                            "read" if name in self.read_tools else "write")
                tool.advertisement()
                tools.append(tool)
            next_cursor = reply.get("nextCursor")
            if next_cursor is None:
                return tools
            if not isinstance(next_cursor, str) or not next_cursor or len(next_cursor) > 256 or next_cursor == cursor:
                raise McpRemoteError("invalid_cursor")
            cursor = next_cursor
        raise McpRemoteError("catalog_limit")

    def call(self, name, arguments):
        result = self._request("tools/call", {"name": _name(name), "arguments": arguments})
        if not isinstance(result, dict) or result.get("isError", False) is not False:
            raise McpRemoteError("tool_error")
        return result
