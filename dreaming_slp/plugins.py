"""Contribution lifecycle. A registered manifest alone never exposes capabilities."""
from contextlib import nullcontext
import json
import re

from .mcp import ToolFabric, _name as _mcp_name
from .store import Rejected, canonical


_NAME = re.compile(r"[a-z][a-z0-9.-]{0,79}\Z")
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_REMOVED_SCHEMA = "CREATE TABLE IF NOT EXISTS plugin_removed(plugin TEXT PRIMARY KEY NOT NULL)"


def _match(value, rule):
    if not isinstance(value, str) or not rule.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


def _reserved(name):
    return name.split(".", 1)[0] in {"kernel", "system"}


def _manifest(value):
    fields = {"id", "version", "api", "depends", "owns", "grants", "commands", "schema"}
    if not isinstance(value, dict) or set(value) != fields or type(value["api"]) is not int or value["api"] != 1:
        raise Rejected("INCOMPATIBLE_MANIFEST")
    _match(value["id"], _NAME)
    _match(value["version"], _VERSION)
    if type(value["schema"]) is not int or not 1 <= value["schema"] <= 1000:
        raise Rejected("VALIDATION")
    for key in ("depends", "owns", "grants", "commands"):
        if not isinstance(value[key], list) or len(value[key]) > 100:
            raise Rejected("VALIDATION")
        if len({_match(v, _NAME) for v in value[key]}) != len(value[key]):
            raise Rejected("VALIDATION")
    # Kernel and platform namespace bindings are reserved to the host—not declared by third-party manifests.
    if any(_reserved(v) for key in ("owns", "commands", "grants") for v in value[key]):
        raise Rejected("RESERVED_NAMESPACE")
    return value


class Plugins:
    def __init__(self, store, *, initialize=True):
        self.store = store
        if not initialize:
            return
        with store.transaction() as db:
            for sql in (
                "CREATE TABLE IF NOT EXISTS plugin_artifact(plugin TEXT,digest TEXT,manifest TEXT NOT NULL,"
                " PRIMARY KEY(plugin,digest))",
                "CREATE TABLE IF NOT EXISTS plugin_routes(plugin TEXT PRIMARY KEY,active TEXT,previous TEXT,epoch INTEGER NOT NULL,"
                " candidate TEXT,dirty INTEGER NOT NULL DEFAULT 0)",
                "CREATE TABLE IF NOT EXISTS plugin_permissions(plugin TEXT NOT NULL,cap TEXT NOT NULL,PRIMARY KEY(plugin,cap))",
                "CREATE TABLE IF NOT EXISTS plugin_namespace(namespace TEXT PRIMARY KEY,plugin TEXT NOT NULL)",
                _REMOVED_SCHEMA,
                "CREATE TABLE IF NOT EXISTS plugin_mcp_binding(scope TEXT NOT NULL,server TEXT NOT NULL,"
                " plugin TEXT NOT NULL,PRIMARY KEY(scope,server))",
                "CREATE INDEX IF NOT EXISTS plugin_mcp_owner ON plugin_mcp_binding(plugin)",
            ):
                db.execute(sql)

    def _authorize(self, actor, action, plugin):
        self.store._authorize(actor, "plugin." + action, "plugin/" + _match(plugin, _NAME))

    @staticmethod
    def _version(db, plugin, digest):
        row = db.execute("SELECT manifest FROM plugin_artifact WHERE plugin=? AND digest=?", (plugin, digest)).fetchone()
        if not row:
            raise Rejected("NOT_FOUND")
        return json.loads(row[0])

    @staticmethod
    def _route(db, plugin):
        row = db.execute("SELECT * FROM plugin_routes WHERE plugin=?", (plugin,)).fetchone()
        if row is None:
            raise Rejected("NOT_FOUND")
        return row

    def prepare(self, actor, manifest, digest):
        manifest = _manifest(manifest)
        digest = _match(digest, _HASH)
        plugin = manifest["id"]
        self._authorize(actor, "manage", plugin)
        with self.store.transaction() as db:
            old = db.execute("SELECT manifest FROM plugin_artifact WHERE plugin=? AND digest=?", (plugin, digest)).fetchone()
            encoded = canonical(manifest)
            if old and old[0] != encoded:
                raise Rejected("DIGEST_CONFLICT")
            # Allow staging with missing dependencies but detect cycles among staged/active declarations.
            routes = db.execute("SELECT plugin,coalesce(candidate,active) AS digest FROM plugin_routes").fetchall()
            graph = {r["plugin"]: self._version(db, r["plugin"], r["digest"])["depends"] for r in routes if r["digest"]}
            graph[plugin] = manifest["depends"]
            visiting, done = set(), set()

            def visit(node):
                if node in visiting:
                    raise Rejected("DEPENDENCY_CYCLE")
                if node in done or node not in graph:
                    return
                visiting.add(node)
                for dep in graph[node]:
                    visit(dep)
                visiting.remove(node)
                done.add(node)

            for node in graph:
                visit(node)
            db.execute("INSERT OR IGNORE INTO plugin_artifact VALUES(?,?,?)", (plugin, digest, encoded))
            db.execute("INSERT INTO plugin_routes(plugin,epoch,candidate) VALUES(?,0,?)"
                       " ON CONFLICT(plugin) DO UPDATE SET candidate=excluded.candidate", (plugin, digest))
            db.execute("DELETE FROM plugin_removed WHERE plugin=?", (plugin,))
            return {"candidate": digest, "epoch": self._route(db, plugin)["epoch"]}

    @staticmethod
    def _verify_dependencies(db, plugin, manifest):
        # Availability is transitive. A disabled leaf fences every dependent
        # even if intermediate registrations have not yet been refreshed.
        pending = list(manifest["depends"])
        visited = set()
        while pending:
            dep = pending.pop()
            if dep == plugin:
                raise Rejected("DEPENDENCY_CYCLE")
            if dep in visited:
                continue
            visited.add(dep)
            if len(visited) > 1000:
                raise Rejected("DEPENDENCY_GRAPH_LIMIT")
            binding = db.execute("SELECT active FROM plugin_routes WHERE plugin=?", (dep,)).fetchone()
            if not binding or not binding[0]:
                raise Rejected("DEPENDENCY_UNAVAILABLE")
            pending.extend(Plugins._version(db, dep, binding[0])["depends"])

    def activate(self, actor, plugin, digest, *, epoch, proven_digest, granted=(), migrated_from=None):
        self._authorize(actor, "manage", plugin)
        self._authorize(actor, "attest", plugin)
        _match(digest, _HASH)
        if type(epoch) is not int or digest != proven_digest:
            raise Rejected("NOT_READY")
        with self.store.transaction() as db:
            route = self._route(db, plugin)
            if route["epoch"] != epoch or route["candidate"] != digest:
                raise Rejected("STALE_GENERATION")
            if route["active"] and route["active"] != digest and route["previous"] == digest:
                raise Rejected("ROLLBACK_REQUIRED")
            manifest = self._version(db, plugin, digest)
            if not set(manifest["grants"]) <= set(granted):
                raise Rejected("GRANT_REQUIRED")
            self._verify_dependencies(db, plugin, manifest)
            # Disabling fences invocation, not the version of retained data.
            prior = route["active"] or route["previous"]
            if prior and prior != digest:
                old = self._version(db, plugin, prior)
                returning = not route["active"]
                if (old["schema"] != manifest["schema"] or (returning and route["dirty"])) and migrated_from != prior:
                    raise Rejected("MIGRATION_NOT_VERIFIED")
            same_artifact = prior == digest
            previous = (route["previous"] if route["active"] else None) if same_artifact else prior
            if route["active"] and route["active"] != digest:
                self._fence_mcp(db, actor, plugin)
            self._install(db, plugin, manifest, digest, previous=previous, epoch=epoch + 1,
                          dirty=bool(same_artifact and route["dirty"]))
            return {"active": digest, "epoch": epoch + 1}

    @staticmethod
    def _install(db, plugin, manifest, digest, *, previous, epoch, dirty=False):
        # Recheck saved manifests prepared by an older runtime before publishing.
        _manifest(manifest)
        db.execute("DELETE FROM plugin_namespace WHERE plugin=?", (plugin,))
        for ns in manifest["owns"] + ["command." + c for c in manifest["commands"]]:
            for current in db.execute("SELECT namespace FROM plugin_namespace"):
                name = current["namespace"]
                if name == ns or name.startswith(ns + ".") or ns.startswith(name + "."):
                    raise Rejected("NAMESPACE_CONFLICT")
            db.execute("INSERT INTO plugin_namespace VALUES(?,?)", (ns, plugin))
        db.execute("DELETE FROM plugin_permissions WHERE plugin=?", (plugin,))
        db.executemany("INSERT INTO plugin_permissions VALUES(?,?)", [(plugin, cap) for cap in manifest["grants"]])
        db.execute("UPDATE plugin_routes SET active=?,previous=?,epoch=?,candidate=NULL,dirty=? WHERE plugin=?",
                   (digest, previous, epoch, int(dirty), plugin))

    @staticmethod
    def _require_mcp_permission(db, plugin):
        route = Plugins._route(db, plugin)
        if not route["active"] or not db.execute(
                "SELECT 1 FROM plugin_permissions WHERE plugin=? AND cap='mcp.contribute'", (plugin,)).fetchone():
            raise Rejected("PLUGIN_MCP_INACTIVE")
        Plugins._verify_dependencies(db, plugin, Plugins._version(db, plugin, route["active"]))

    def bind_mcp_server(self, actor, plugin, scope, server, *, epoch, server_revision):
        """Record an explicit host admin binding, never an ownership claim from a manifest."""
        self._authorize(actor, "manage", plugin)
        self._authorize(actor, "attest", plugin)
        fabric = ToolFabric(self.store, initialize=False)
        fabric._scope(actor, "manage", scope)
        _mcp_name(server)
        if type(epoch) is not int or type(server_revision) is not int:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            if self._route(db, plugin)["epoch"] != epoch:
                raise Rejected("STALE_GENERATION")
            self._require_mcp_permission(db, plugin)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mcp_servers'").fetchone():
                raise Rejected("NOT_FOUND")
            row = db.execute("SELECT revision FROM mcp_servers WHERE scope=? AND server=?",
                             (scope, server)).fetchone()
            if not row or row["revision"] != server_revision:
                raise Rejected("STALE_CATALOG_REVISION")
            db.execute("INSERT OR IGNORE INTO plugin_mcp_binding VALUES(?,?,?)", (scope, server, plugin))
            if db.execute("SELECT plugin FROM plugin_mcp_binding WHERE scope=? AND server=?",
                          (scope, server)).fetchone()[0] != plugin:
                raise Rejected("MCP_OWNER_CONFLICT")

    def _fence_mcp(self, db, actor, plugin):
        fabric = ToolFabric(self.store, initialize=False)
        for scope, server in db.execute("SELECT scope,server FROM plugin_mcp_binding WHERE plugin=?"
                                        " ORDER BY scope,server", (plugin,)):
            fabric._scope(actor, "manage", scope)
            fabric._set_enabled(db, actor, scope, server, False)

    def disable(self, actor, plugin, *, epoch):
        self._authorize(actor, "manage", plugin)
        if type(epoch) is not int:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            route = self._route(db, plugin)
            if route["epoch"] != epoch:
                raise Rejected("STALE_GENERATION")
            self._fence_mcp(db, actor, plugin)
            db.execute("DELETE FROM plugin_permissions WHERE plugin=?", (plugin,))
            db.execute("UPDATE plugin_routes SET active=NULL,previous=coalesce(active,previous),epoch=epoch+1 WHERE plugin=?", (plugin,))
            affected = db.execute(
                "SELECT DISTINCT r.plugin,r.active FROM plugin_routes r JOIN plugin_mcp_binding b ON r.plugin=b.plugin"
                " JOIN mcp_servers s ON s.scope=b.scope AND s.server=b.server WHERE r.active IS NOT NULL AND s.enabled=1"
            ).fetchall() if db.execute("SELECT 1 FROM plugin_mcp_binding LIMIT 1").fetchone() else ()
            for dependent, digest in affected:
                try:
                    self._verify_dependencies(db, dependent, self._version(db, dependent, digest))
                except Rejected as exc:
                    if str(exc) != "DEPENDENCY_UNAVAILABLE":
                        raise
                    self._fence_mcp(db, actor, dependent)
            return {"epoch": epoch + 1, "dataRetained": True}

    def remove(self, actor, plugin, *, epoch, retention):
        """Remove the inactive registration, not its owned data or authority history."""
        self._authorize(actor, "manage", plugin)
        if type(epoch) is not int or retention != "retain":
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            route = self._route(db, plugin)
            if route["epoch"] != epoch:
                raise Rejected("STALE_GENERATION")
            if route["active"]:
                raise Rejected("PLUGIN_MUST_BE_DISABLED")
            db.execute(_REMOVED_SCHEMA)
            if db.execute("SELECT 1 FROM plugin_removed WHERE plugin=?", (plugin,)).fetchone():
                raise Rejected("PLUGIN_ALREADY_REMOVED")
            self._fence_mcp(db, actor, plugin)
            db.execute("DELETE FROM plugin_permissions WHERE plugin=?", (plugin,))
            db.execute("UPDATE plugin_routes SET candidate=NULL,epoch=epoch+1 WHERE plugin=?", (plugin,))
            db.execute("INSERT INTO plugin_removed VALUES(?)", (plugin,))
            # Keep migration lineage and namespaces reserved to the retained data owner.
            return {"epoch": epoch + 1, "registered": False, "dataRetained": True}

    def authorize(self, actor, plugin, cap, *, epoch, mutates=False):
        self._authorize(actor, "invoke", plugin)
        _match(cap, _NAME)
        if _reserved(cap):
            raise Rejected("RESERVED_NAMESPACE")
        with self.store.transaction() as db:
            route = self._route(db, plugin)
            if route["epoch"] != epoch:
                raise Rejected("STALE_GENERATION")
            manifest = self._version(db, plugin, route["active"]) if route["active"] else None
            if manifest is None or not db.execute("SELECT 1 FROM plugin_permissions WHERE plugin=? AND cap=?", (plugin, cap)).fetchone():
                raise Rejected("GRANT_REQUIRED")
            self._verify_dependencies(db, plugin, manifest)
            if mutates:
                db.execute("UPDATE plugin_routes SET dirty=1 WHERE plugin=?", (plugin,))
            return route["active"]

    def rollback(self, actor, plugin, *, epoch, proven_digest, data_compatible=False):
        self._authorize(actor, "manage", plugin)
        self._authorize(actor, "attest", plugin)
        if type(epoch) is not int or data_compatible is not False:
            # A boolean is not evidence about the current data or rollback target.
            raise Rejected("ROLLBACK_DATA_UNVERIFIED")
        with self.store.transaction() as db:
            route = self._route(db, plugin)
            if route["epoch"] != epoch or route["previous"] != proven_digest or not route["active"] or not route["previous"]:
                raise Rejected("STALE_GENERATION")
            active = self._version(db, plugin, route["active"])
            previous = self._version(db, plugin, route["previous"])
            if route["dirty"] or active["schema"] != previous["schema"]:
                raise Rejected("ROLLBACK_DATA_UNVERIFIED")
            self._verify_dependencies(db, plugin, previous)
            # Rollback cannot silently restore a revoked permission.
            active_grants = {row[0] for row in db.execute("SELECT cap FROM plugin_permissions WHERE plugin=?", (plugin,))}
            if not set(previous["grants"]) <= active_grants:
                raise Rejected("GRANT_REQUIRED")
            self._fence_mcp(db, actor, plugin)
            self._install(db, plugin, previous, route["previous"], previous=route["active"], epoch=epoch + 1)
            return {"active": route["previous"], "epoch": epoch + 1}

    def fence_restored(self, actor, active):
        self.store._authorize(actor, "checkpoint.restore", "system")
        live = {}
        if active.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='plugin_routes'").fetchone():
            live = dict(active.execute("SELECT plugin,epoch FROM plugin_routes").fetchall())
        with self.store.transaction() as db:
            review = db.execute(
                "SELECT count(*) FROM plugin_routes WHERE active IS NOT NULL OR candidate IS NOT NULL"
            ).fetchone()[0]
            db.execute("DELETE FROM plugin_permissions")
            for plugin, epoch in db.execute("SELECT plugin,epoch FROM plugin_routes").fetchall():
                db.execute("UPDATE plugin_routes SET previous=coalesce(active,previous),"
                           "active=NULL,candidate=NULL,epoch=? WHERE plugin=?",
                           (max(epoch, live.get(plugin, epoch)) + 1, plugin))
            return review

    def readiness(self, actor, plugin, *, connection=None):
        """Read registry dependencies without executing a worker or claiming backend health."""
        self._authorize(actor, "read", plugin)
        with (self.store.read_snapshot() if connection is None else nullcontext(connection)) as db:
            route = self._route(db, plugin)

            def observe(digest):
                if not digest:
                    return None
                manifest = self._version(db, plugin, digest)
                try:
                    self._verify_dependencies(db, plugin, manifest)
                    return {"registry": "DEPENDENCIES_READY", "blockedDependencies": []}
                except Rejected as exc:
                    if str(exc) != "DEPENDENCY_UNAVAILABLE":
                        raise
                blocked = []
                for dep in manifest["depends"]:
                    try:
                        self._verify_dependencies(db, plugin, {"depends": [dep]})
                    except Rejected as exc:
                        if str(exc) != "DEPENDENCY_UNAVAILABLE":
                            raise
                        # Report only names declared by this plugin. An
                        # indirect unavailable dependency belongs to its owner.
                        blocked.append(dep)
                return {"registry": "DEPENDENCIES_UNAVAILABLE", "blockedDependencies": blocked}

            return {"epoch": route["epoch"], "active": observe(route["active"]),
                    "candidate": observe(route["candidate"]), "backend": "NOT_PROBED"}

    def status(self, actor, plugin):
        self._authorize(actor, "read", plugin)
        with self.store.transaction() as db:
            row = self._route(db, plugin)
            has_removal = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='plugin_removed'").fetchone()
            removed = has_removal and db.execute("SELECT 1 FROM plugin_removed WHERE plugin=?", (plugin,)).fetchone()
            return {"epoch": row["epoch"], "registered": not bool(removed), "active": row["active"],
                    "candidate": row["candidate"]}
