"""Local authority core for A2A. Network transports must authenticate callers.

An external endpoint never supplies a Kernel principal, action, run, or attempt
when returning a result. The only kernel write is a verified Handback under the
already-assigned Peer and is committed atomically with its artifacts and receipt.
This module does not send any external requests or acknowledge remote delivery.
"""
from hashlib import sha256
import json
import re
from uuid import uuid4

from .kernel import Kernel, digest, identifier
from .store import Principal, Rejected, canonical


MAX_ARTIFACTS = 16
MAX_ARTIFACT_BYTES = 4 * 1024 * 1024
MAX_INSTRUCTIONS_BYTES = 8192
_ARTIFACT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z")


def _hash(value):
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def _positive(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise Rejected("VALIDATION")
    return value


def _bounded_text(value, bound):
    if not isinstance(value, str) or not value.strip() or len(value) > bound:
        raise Rejected("VALIDATION")
    try:
        if len(value.encode("utf-8")) > bound or any(c in value for c in ("\x00", "\r")):
            raise Rejected("VALIDATION")
    except UnicodeError:
        raise Rejected("VALIDATION") from None
    return value


def _work(payload):
    if not isinstance(payload, dict) or payload.keys() != {"goal", "scope", "output"}:
        raise Rejected("A2A_INVALID_TASK")
    payload = {k: _bounded_text(v, MAX_INSTRUCTIONS_BYTES) for k, v in payload.items()}
    if len(canonical(payload).encode("utf-8")) > MAX_INSTRUCTIONS_BYTES:
        raise Rejected("A2A_TASK_LIMIT")
    return payload


def _artifacts(payload):
    if not isinstance(payload, (tuple, list)) or not 0 < len(payload) <= MAX_ARTIFACTS:
        raise Rejected("A2A_INVALID_ARTIFACT")
    out, names, total = [], set(), 0
    for row in payload:
        if not isinstance(row, dict) or row.keys() != {"name", "sha256", "content"}:
            raise Rejected("A2A_INVALID_ARTIFACT")
        # Names are labels, never file paths, URLs, or executable instructions.
        name, checksum, content = row["name"], digest(row["sha256"]), row["content"]
        if (not isinstance(name, str) or not _ARTIFACT_NAME.fullmatch(name) or name.endswith(".")
                or name.casefold() in names or not isinstance(content, bytes)):
            raise Rejected("A2A_INVALID_ARTIFACT")
        total += len(content)
        if total > MAX_ARTIFACT_BYTES:
            raise Rejected("A2A_ARTIFACT_LIMIT")
        if sha256(content).hexdigest() != checksum:
            raise Rejected("A2A_ARTIFACT_INTEGRITY")
        names.add(name.casefold())
        out.append({"name": name, "sha256": checksum, "size": len(content), "content": content})
    return sorted(out, key=lambda x: x["name"])


def audit_stored_artifacts(db):
    """Validate embedded A2A deliverables in a private database before publishing it."""
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('a2a_dispatches','a2a_artifacts')")}
    if not tables:
        return 0
    if len(tables) != 2 or db.execute(
        "SELECT 1 FROM a2a_artifacts a LEFT JOIN a2a_dispatches d ON d.id=a.dispatch "
        "WHERE d.id IS NULL OR d.state!='handback' LIMIT 1"
    ).fetchone():
        raise Rejected("CHECKPOINT_ARTIFACT_INTEGRITY")

    checked = 0
    for dispatch, raw in db.execute("SELECT id,receipt FROM a2a_dispatches WHERE state='handback'"):
        try:
            receipt = json.loads(raw) if isinstance(raw, str) and len(raw) <= 4096 else None
        except (ValueError, RecursionError):
            receipt = None
        evidence = receipt.get("evidence") if isinstance(receipt, dict) else None
        if (not isinstance(evidence, list) or not 1 <= len(evidence) <= MAX_ARTIFACTS or
                not all(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) for value in evidence) or
                len(set(evidence)) != len(evidence) or receipt.get("dispatch") != dispatch or
                receipt.get("state") != "awaiting_slp_review"):
            raise Rejected("CHECKPOINT_ARTIFACT_INTEGRITY")
        metadata = db.execute(
            "SELECT id,name,digest,size,length(content) FROM a2a_artifacts WHERE dispatch=? ORDER BY name LIMIT ?",
            (dispatch, MAX_ARTIFACTS + 1)
        ).fetchall()
        if len(evidence) != len(metadata) or set(evidence) != {row[0] for row in metadata}:
            raise Rejected("CHECKPOINT_ARTIFACT_MISSING")
        if any(type(size) is not int or size < 0 or size != length for _,_,_,size,length in metadata):
            raise Rejected("CHECKPOINT_ARTIFACT_INTEGRITY")
        if sum(row[3] for row in metadata) > MAX_ARTIFACT_BYTES:
            raise Rejected("CHECKPOINT_ARTIFACT_INTEGRITY")
        rows = []
        for artifact_id, name, checksum, _, _ in metadata:
            content = db.execute("SELECT content FROM a2a_artifacts WHERE id=?", (artifact_id,)).fetchone()[0]
            rows.append({"name":name,"sha256":checksum,"content":content})
        try:
            manifest = [{k: item[k] for k in ("name","sha256","size")} for item in _artifacts(rows)]
        except Rejected as exc:
            raise Rejected("CHECKPOINT_ARTIFACT_INTEGRITY") from exc
        if _hash({"artifactManifest":manifest}) != receipt.get("digest"):
            raise Rejected("CHECKPOINT_ARTIFACT_INTEGRITY")
        checked += len(manifest)
    return checked


class A2AGateway:
    """Trusted domain service. Principals come from an authenticated host adapter."""
    def __init__(self, store):
        self.store = store
        self.kernel = Kernel(store)
        with store.transaction() as db:
            for statement in (
                """CREATE TABLE IF NOT EXISTS a2a_endpoints (
                    id TEXT PRIMARY KEY, scope TEXT NOT NULL, subject TEXT NOT NULL, label TEXT NOT NULL,
                    generation INTEGER NOT NULL, enabled INTEGER NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS a2a_dispatches (
                    id TEXT PRIMARY KEY, correlation TEXT UNIQUE NOT NULL,
                    scope TEXT NOT NULL, endpoint TEXT NOT NULL, endpoint_generation INTEGER NOT NULL,
                    run TEXT NOT NULL, task TEXT NOT NULL, attempt INTEGER NOT NULL, generation INTEGER NOT NULL,
                    peer TEXT NOT NULL, binding TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    work TEXT NOT NULL, state TEXT NOT NULL, remote_seq INTEGER NOT NULL DEFAULT 0,
                    result_fingerprint TEXT, receipt TEXT,
                    UNIQUE(run,peer,key))""",
                """CREATE INDEX IF NOT EXISTS a2a_dispatch_task
                   ON a2a_dispatches(run,task,attempt,state)""",
                """CREATE TABLE IF NOT EXISTS a2a_messages (
                    dispatch TEXT NOT NULL, id TEXT NOT NULL, fingerprint TEXT NOT NULL, receipt TEXT NOT NULL,
                    PRIMARY KEY(dispatch,id))""",
                """CREATE TABLE IF NOT EXISTS a2a_artifacts (
                    id TEXT PRIMARY KEY, dispatch TEXT NOT NULL, name TEXT NOT NULL,
                    digest TEXT NOT NULL, size INTEGER NOT NULL, content BLOB NOT NULL,
                    UNIQUE(dispatch,name))""",
            ):
                db.execute(statement)

    def _scope(self, actor, action, scope):
        self.store._authorize(actor, action, "a2a/" + identifier(scope))

    def _run(self, actor, action, run):
        self.store._authorize(actor, action, "run/" + identifier(run))

    @staticmethod
    def _endpoint(db, endpoint):
        row = db.execute("SELECT * FROM a2a_endpoints WHERE id=?", (identifier(endpoint),)).fetchone()
        if row is None:
            raise Rejected("A2A_ENDPOINT_UNAVAILABLE")
        return row

    def register_endpoint(self, actor, scope, endpoint, *, subject, label):
        self._scope(actor, "a2a.admin", scope)
        endpoint, subject = identifier(endpoint), identifier(subject)
        label = _bounded_text(label, 160)
        with self.store.transaction() as db:
            if db.execute("SELECT 1 FROM a2a_endpoints WHERE id=?", (endpoint,)).fetchone():
                raise Rejected("A2A_ENDPOINT_EXISTS")
            db.execute("INSERT INTO a2a_endpoints VALUES(?,?,?,?,1,1)", (endpoint, scope, subject, label))
        return {"id": endpoint, "generation": 1}

    def set_enabled(self, actor, scope, endpoint, *, enabled, expected_generation):
        self._scope(actor, "a2a.admin", scope)
        _positive(expected_generation)
        if type(enabled) is not bool:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            row = self._endpoint(db, endpoint)
            if row["scope"] != scope:
                raise Rejected("SCOPE_DENIED")
            if row["generation"] != expected_generation:
                raise Rejected("A2A_STALE_ENDPOINT")
            if bool(row["enabled"]) == enabled:
                return expected_generation
            # Fence old dispatches durably. No remote cancel is inferred.
            db.execute("UPDATE a2a_endpoints SET generation=generation+1, enabled=? WHERE id=?",
                       (int(enabled), endpoint))
            db.execute("""UPDATE a2a_dispatches SET state='fenced'
                          WHERE endpoint=? AND state IN ('dispatched','running')""", (endpoint,))
        return expected_generation + 1

    def discover(self, actor, scope):
        self._scope(actor, "a2a.discover", scope)
        with self.store.transaction() as db:
            return [dict(row) for row in db.execute(
                """SELECT id,label,generation FROM a2a_endpoints
                   WHERE scope=? AND enabled=1 ORDER BY id LIMIT 200""", (scope,))]

    @staticmethod
    def _target(db, run, task_id):
        row = db.execute("SELECT version,generation,state FROM aggregates WHERE stream=?", ("run/" + run,)).fetchone()
        if row is None:
            raise Rejected("A2A_TASK_UNAVAILABLE")
        state = json.loads(row["state"])
        task = state.get("tasks", {}).get(task_id)
        if task is None or state.get("stopped"):
            raise Rejected("A2A_TASK_UNAVAILABLE")
        return row, state, task

    @staticmethod
    def _dispatch(db, dispatch):
        row = db.execute("SELECT * FROM a2a_dispatches WHERE id=?", (identifier(dispatch),)).fetchone()
        if row is None:
            raise Rejected("A2A_DISPATCH_UNAVAILABLE")
        return row

    @staticmethod
    def _dispatch_receipt(row):
        # Stable initial receipt even when the dispatch later changes state.
        return {"dispatch": row["id"], "correlation": row["correlation"],
                "endpoint": row["endpoint"], "transport": "not_sent"}

    def dispatch(self, actor, scope, run, task, endpoint, *, key, work):
        self._scope(actor, "a2a.use", scope)
        self._run(actor, "a2a.dispatch", run)
        self._run(actor, "Handback", run)
        task, key = identifier(task), identifier(key)
        work = _work(work)
        fingerprint = _hash({"scope": scope, "task": task, "endpoint": identifier(endpoint), "work": work})
        with self.store.transaction() as db:
            target = self._endpoint(db, endpoint)
            if target["scope"] != scope or not target["enabled"]:
                raise Rejected("A2A_ENDPOINT_UNAVAILABLE")
            aggregate, _, slp_task = self._target(db, run, task)
            if actor.subject != slp_task.get("peer"):
                raise Rejected("SCOPE_DENIED")
            existing = db.execute("SELECT * FROM a2a_dispatches WHERE run=? AND peer=? AND key=?",
                                  (run, actor.subject, key)).fetchone()
            if existing:
                if existing["fingerprint"] != fingerprint:
                    raise Rejected("IDEMPOTENCY_CONFLICT")
                if (existing["generation"] != aggregate["generation"] or existing["attempt"] != slp_task["attempt"]
                        or existing["endpoint_generation"] != target["generation"]
                        or existing["binding"] != _hash(slp_task.get("binding"))):
                    raise Rejected("A2A_STALE_DISPATCH")
                return self._dispatch_receipt(existing)
            if slp_task["status"] != "IN_PROGRESS" or not isinstance(slp_task.get("binding"), dict):
                raise Rejected("A2A_TASK_NOT_RUNNING")
            if db.execute("""SELECT 1 FROM a2a_dispatches WHERE run=? AND task=? AND attempt=?
                             AND state IN ('dispatched','running')""", (run, task, slp_task["attempt"])).fetchone():
                raise Rejected("A2A_ALREADY_DISPATCHED")
            dispatch, correlation = uuid4().hex, uuid4().hex
            db.execute("""INSERT INTO a2a_dispatches(id,correlation,scope,endpoint,endpoint_generation,run,task,
                       attempt,generation,peer,binding,key,fingerprint,work,state)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'dispatched')""",
                       (dispatch, correlation, scope, endpoint, target["generation"], run, task,
                        slp_task["attempt"], aggregate["generation"], actor.subject, _hash(slp_task["binding"]),
                        key, fingerprint, canonical(work)))
            return self._dispatch_receipt(self._dispatch(db, dispatch))

    def _remote(self, db, actor, endpoint, dispatch, correlation, action="a2a.reply"):
        self.store._authorize(actor, action, "endpoint/" + identifier(endpoint))
        target = self._endpoint(db, endpoint)
        if target["subject"] != actor.subject or not target["enabled"]:
            raise Rejected("SCOPE_DENIED")
        row = self._dispatch(db, dispatch)
        if row["endpoint"] != endpoint or row["scope"] != target["scope"] or row["correlation"] != identifier(correlation):
            raise Rejected("A2A_BINDING_MISMATCH")
        if row["endpoint_generation"] != target["generation"] or row["state"] in {"cancelled", "fenced"}:
            raise Rejected("A2A_STALE_DISPATCH")
        aggregate, _, task = self._target(db, row["run"], row["task"])
        if (aggregate["generation"] != row["generation"] or task.get("attempt") != row["attempt"]
                or task.get("peer") != row["peer"] or _hash(task.get("binding")) != row["binding"]):
            raise Rejected("A2A_STALE_DISPATCH")
        return row, aggregate, task

    def task_for_endpoint(self, actor, endpoint, dispatch, *, correlation):
        with self.store.transaction() as db:
            row, _, task = self._remote(db, actor, endpoint, dispatch, correlation, "a2a.read_task")
            if task["status"] != "IN_PROGRESS" or row["state"] not in {"dispatched", "running"}:
                raise Rejected("A2A_STALE_DISPATCH")
            # The outbound projection never includes the underlying SLP binding or capabilities.
            return {"dispatch": dispatch, "correlation": row["correlation"], "work": json.loads(row["work"])}

    @staticmethod
    def _message(db, dispatch, message, fingerprint):
        row = db.execute("SELECT fingerprint,receipt FROM a2a_messages WHERE dispatch=? AND id=?",
                         (dispatch, message)).fetchone()
        if row:
            if row["fingerprint"] != fingerprint:
                raise Rejected("IDEMPOTENCY_CONFLICT")
            return json.loads(row["receipt"])
        return None

    def status(self, actor, endpoint, dispatch, *, correlation, message, sequence, state):
        message, sequence = identifier(message), _positive(sequence)
        if state not in ("running", "failed"):
            raise Rejected("A2A_STATUS_UNSUPPORTED")
        fingerprint = _hash({"kind": "status", "state": state, "sequence": sequence})
        with self.store.transaction() as db:
            row, _, task = self._remote(db, actor, endpoint, dispatch, correlation)
            replay = self._message(db, dispatch, message, fingerprint)
            if replay:
                return replay
            if (task["status"] != "IN_PROGRESS" or row["state"] not in {"dispatched", "running"}
                    or row["remote_seq"] >= sequence):
                raise Rejected("A2A_STALE_STATUS")
            if sequence > 128:
                # Bound stored remote status receipts per dispatch.
                raise Rejected("A2A_STATUS_LIMIT")
            receipt = {"dispatch": dispatch, "state": state, "sequence": sequence}
            db.execute("UPDATE a2a_dispatches SET state=?,remote_seq=? WHERE id=?", (state, sequence, dispatch))
            db.execute("INSERT INTO a2a_messages VALUES(?,?,?,?)", (dispatch, message, fingerprint, canonical(receipt)))
            return receipt

    def handback(self, actor, endpoint, dispatch, *, correlation, message, artifacts):
        message = identifier(message)
        with self.store.transaction() as db:
            row, aggregate, task = self._remote(db, actor, endpoint, dispatch, correlation)
            supplied = _artifacts(artifacts)
            manifest = [{k: artifact[k] for k in ("name", "sha256", "size")} for artifact in supplied]
            deliverable = _hash({"artifactManifest": manifest})
            fingerprint = _hash({"kind": "handback", "digest": deliverable})
            replay = self._message(db, dispatch, message, fingerprint)
            if replay:
                return replay
            if row["result_fingerprint"] is not None:
                if row["result_fingerprint"] != fingerprint:
                    raise Rejected("IDEMPOTENCY_CONFLICT")
                return json.loads(row["receipt"])
            if task["status"] != "IN_PROGRESS" or row["state"] not in {"dispatched", "running"}:
                raise Rejected("A2A_STALE_DISPATCH")
            evidence = []
            for artifact in supplied:
                artifact_id = uuid4().hex
                evidence.append(artifact_id)
                db.execute("INSERT INTO a2a_artifacts VALUES(?,?,?,?,?,?)",
                           (artifact_id, dispatch, artifact["name"], artifact["sha256"], artifact["size"], artifact["content"]))
            peer = Principal(row["peer"], frozenset({"Handback@run/" + row["run"]}))
            kernel_receipt = self.kernel.command(
                peer, row["run"], "Handback",
                {"version": aggregate["version"], "generation": row["generation"], "key": "a2a-" + dispatch,
                 "payload": {"taskId": row["task"], "attempt": row["attempt"],
                             "digest": deliverable, "evidence": evidence}}, connection=db)
            receipt = {"dispatch": dispatch, "state": "awaiting_slp_review", "digest": deliverable,
                       "evidence": evidence, "kernelSequence": kernel_receipt["sequence"]}
            db.execute("""UPDATE a2a_dispatches SET state='handback',result_fingerprint=?,receipt=?
                          WHERE id=?""", (fingerprint, canonical(receipt), dispatch))
            db.execute("INSERT INTO a2a_messages VALUES(?,?,?,?)", (dispatch, message, fingerprint, canonical(receipt)))
            return receipt

    def cancel(self, actor, run, dispatch):
        self._run(actor, "a2a.cancel", run)
        with self.store.transaction() as db:
            row = self._dispatch(db, dispatch)
            if row["run"] != run:
                raise Rejected("SCOPE_DENIED")
            if row["state"] in {"dispatched", "running"}:
                db.execute("UPDATE a2a_dispatches SET state='cancelled' WHERE id=?", (dispatch,))
            elif row["state"] != "cancelled":
                raise Rejected("A2A_DISPATCH_TERMINAL")
            return {"dispatch": dispatch, "state": "cancelled", "remoteAck": False}

    def inspect(self, actor, run, dispatch):
        self._run(actor, "a2a.inspect", run)
        with self.store.transaction() as db:
            row = self._dispatch(db, dispatch)
            if row["run"] != run:
                raise Rejected("SCOPE_DENIED")
            return {**self._dispatch_receipt(row), "state": row["state"],
                    "receipt": json.loads(row["receipt"]) if row["receipt"] else None}

    def read_artifact(self, actor, run, artifact):
        self._run(actor, "a2a.artifact", run)
        with self.store.transaction() as db:
            row = db.execute("""SELECT a.*,d.endpoint,d.correlation,d.task,d.attempt
                                FROM a2a_artifacts a JOIN a2a_dispatches d ON d.id=a.dispatch
                                WHERE a.id=? AND d.run=?""", (identifier(artifact), run)).fetchone()
            if not row:
                raise Rejected("A2A_ARTIFACT_NOT_FOUND")
            content = row["content"]
            if (not isinstance(content, bytes) or len(content) != row["size"]
                    or sha256(content).hexdigest() != row["digest"]):
                raise Rejected("A2A_ARTIFACT_INTEGRITY")
            return {"id": row["id"], "name": row["name"], "sha256": row["digest"], "content": content,
                    "provenance": {k: row[k] for k in ("dispatch", "endpoint", "correlation", "task", "attempt")}}
