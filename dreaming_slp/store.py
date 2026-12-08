"""Transactional command receipts, events, and effect intents."""
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
import re
from pathlib import Path
import sqlite3
from dataclasses import dataclass
from uuid import uuid4


class Rejected(Exception):
    """Stable machine-readable rejection code."""


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class Principal:
    # Created by a trusted in-process adapter, never decoded from command JSON.
    subject: str
    grants: frozenset[str]


class Store:
    def __init__(self, path, *, initialize=True, expected_instance=None):
        if expected_instance is not None and (initialize or not isinstance(expected_instance,str) or
                                               not re.fullmatch(r"[0-9a-f]{32}",expected_instance)):
            raise Rejected("VALIDATION")
        self.path = path
        self._expected_instance = expected_instance
        self._existing_only = not initialize
        if not initialize:
            return
        with self.transaction() as db:
            schema = db.execute("PRAGMA user_version").fetchone()[0]
            if schema not in (0, 1, 2):
                raise Rejected("UNSUPPORTED_SCHEMA")
            for sql in (
                "CREATE TABLE IF NOT EXISTS store_identity (slot INTEGER PRIMARY KEY CHECK(slot=1), nonce TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS task_submission_intents (stream TEXT PRIMARY KEY, generation INTEGER NOT NULL, payload TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS task_submission_cancellations (stream TEXT NOT NULL, request_id TEXT NOT NULL, PRIMARY KEY(stream,request_id))",
                "CREATE TABLE IF NOT EXISTS aggregates (stream TEXT PRIMARY KEY, version INTEGER NOT NULL, generation INTEGER NOT NULL, state TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS receipts (actor TEXT, stream TEXT, action TEXT, key TEXT, fingerprint TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(actor, stream, action, key))",
                "CREATE TABLE IF NOT EXISTS events (stream TEXT, seq INTEGER, event TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(stream, seq))",
                "CREATE TABLE IF NOT EXISTS kernel_worktree_refs (worktree TEXT PRIMARY KEY, stream TEXT NOT NULL, task TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS effects (id TEXT PRIMARY KEY, stream TEXT NOT NULL, generation INTEGER NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL, claim TEXT)",
            ):
                db.execute(sql)
            if not db.execute("SELECT 1 FROM store_identity WHERE slot=1").fetchone():
                db.execute("INSERT INTO store_identity VALUES(1,?)", (uuid4().hex,))
            if schema == 1:
                for row in db.execute("SELECT stream,state FROM aggregates WHERE stream LIKE 'run/%'"):
                    state = json.loads(row["state"])
                    tasks = state.get("tasks", {}) if isinstance(state, dict) else {}
                    if not isinstance(tasks, dict):
                        raise Rejected("INCOMPATIBLE_SCHEMA")
                    for task_id, task in tasks.items():
                        worktree = task.get("worktree") if isinstance(task, dict) else None
                        if not isinstance(worktree, str):
                            continue
                        owner = db.execute("SELECT stream,task FROM kernel_worktree_refs WHERE worktree=?", (worktree,)).fetchone()
                        if owner and (owner["stream"], owner["task"]) != (row["stream"], task_id):
                            raise Rejected("LEGACY_WORKTREE_CONFLICT")
                        db.execute("INSERT OR IGNORE INTO kernel_worktree_refs VALUES(?,?,?)", (worktree,row["stream"],task_id))
            db.execute("PRAGMA user_version=2")

    @contextmanager
    def transaction(self):
        source = Path(self.path).absolute().as_uri() + "?mode=rw" if self._existing_only else self.path
        db = sqlite3.connect(source, timeout=10, isolation_level=None, uri=self._existing_only)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            self._require_instance(db)
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @contextmanager
    def read_snapshot(self):
        """Open an existing database without creating a file or acquiring a writer lock."""
        source = Path(self.path).absolute().as_uri() + "?mode=ro"
        db = sqlite3.connect(source, timeout=5, isolation_level=None, uri=True)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN")
            self._require_instance(db)
            yield db
        finally:
            db.close()

    def _require_instance(self, db):
        if self._expected_instance is None:
            return
        present = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='store_identity'").fetchone()
        row = db.execute("SELECT nonce FROM store_identity WHERE slot=1").fetchone() if present else None
        if not row or row["nonce"] != self._expected_instance:
            raise Rejected("STORE_INSTANCE_CHANGED")

    @staticmethod
    def _authorize(actor, action, stream):
        if not isinstance(actor, Principal) or f"{action}@{stream}" not in actor.grants:
            raise Rejected("SCOPE_DENIED")

    def execute(self, actor, *, stream, action, key, expected_version, generation, payload, apply, connection=None):
        self._authorize(actor, action, stream)
        if not isinstance(key, str) or not key or type(expected_version) is not int or type(generation) is not int:
            raise Rejected("VALIDATION")
        fingerprint = sha256(canonical({"targetGeneration": generation, "payload": payload}).encode()).hexdigest()
        with (self.transaction() if connection is None else nullcontext(connection)) as db:
            receipt = db.execute("SELECT * FROM receipts WHERE actor=? AND stream=? AND action=? AND key=?",
                                 (actor.subject, stream, action, key)).fetchone()
            if receipt:
                if receipt["fingerprint"] != fingerprint:
                    raise Rejected("IDEMPOTENCY_CONFLICT")
                return json.loads(receipt["result"])
            current = db.execute("SELECT * FROM aggregates WHERE stream=?", (stream,)).fetchone()
            version, active, state = (current["version"], current["generation"], json.loads(current["state"])) if current else (0, 1, {})
            if generation != active:
                raise Rejected("STALE_GENERATION")
            if expected_version != version:
                raise Rejected("VERSION_CONFLICT")
            state, public, intent, fence = apply(db, state, payload)
            next_gen = active + int(fence)
            seq = version + 1
            db.execute("INSERT INTO aggregates VALUES(?,?,?,?) ON CONFLICT(stream) DO UPDATE SET version=excluded.version, generation=excluded.generation, state=excluded.state",
                       (stream, seq, next_gen, canonical(state)))
            if fence:
                db.execute("UPDATE effects SET state=CASE WHEN state='pending' THEN 'fenced' ELSE 'uncertain' END WHERE stream=? AND generation<? AND state IN ('pending','claimed')",
                           (stream, next_gen))
            effect_id = None
            if intent is not None:
                effect_id = str(uuid4())
                db.execute("INSERT INTO effects VALUES(?,?,?,?,'pending',NULL)", (effect_id, stream, next_gen, canonical(intent)))
            result = {"stream": stream, "sequence": seq, "generation": next_gen, "effectId": effect_id, "data": public}
            body = canonical(result)
            db.execute("INSERT INTO events VALUES(?,?,?,?)", (stream, seq, action, body))
            db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)", (actor.subject, stream, action, key, fingerprint, body))
            return result

    def events(self, actor, stream, after=0, limit=200, *, owner_only=False, expected_instance=None):
        self._authorize(actor, "read", stream)
        if type(after) is not int or after < 0 or type(limit) is not int or not 0 < limit <= 200:
            raise Rejected("VALIDATION")
        with self.read_snapshot() as db:
            if owner_only:
                self.snapshot(actor, stream, connection=db, owner_only=True)
            if expected_instance is not None and self.instance(db) != expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            rows = db.execute("SELECT event,body FROM events WHERE stream=? AND seq>? ORDER BY seq LIMIT ?", (stream, after, limit))
            if owner_only:
                result = []
                for row in rows:
                    record = json.loads(row["body"])
                    result.append({"type":row["event"],"sequence":record["sequence"],
                                   "generation":record["generation"]})
                return result
            return [{"type": row["event"], **json.loads(row["body"])} for row in rows]

    @staticmethod
    def instance(db):
        row = db.execute("SELECT nonce FROM store_identity WHERE slot=1").fetchone()
        if not row or not isinstance(row[0],str) or not re.fullmatch(r"[0-9a-f]{32}",row[0]):
            raise Rejected("STORE_INSTANCE_UNVERIFIED")
        return row[0]

    def rotate_restored_instance(self, actor):
        self._authorize(actor,"checkpoint.restore","system")
        with self.transaction() as db:
            db.execute("UPDATE store_identity SET nonce=? WHERE slot=1", (uuid4().hex,))
            db.execute("DELETE FROM task_submission_intents")

    def snapshot(self, actor, stream, *, include_instance=False, connection=None, owner_only=False):
        self._authorize(actor, "read", stream)
        with (self.read_snapshot() if connection is None else nullcontext(connection)) as db:
            row = db.execute("SELECT * FROM aggregates WHERE stream=?", (stream,)).fetchone()
            if row is None:
                raise Rejected("NOT_FOUND")
            state = json.loads(row["state"])
            if owner_only and state.get("createdBy") != actor.subject:
                raise Rejected("SCOPE_DENIED")
            result = {"stream": stream, "sequence": row["version"], "generation": row["generation"], "state": state}
            if include_instance:
                result["storeInstance"] = self.instance(db)
            return result
