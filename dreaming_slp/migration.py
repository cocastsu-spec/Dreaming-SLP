"""Durable migration intents and Stop fencing; an adapter must supply native readback."""
from dataclasses import asdict
import json
from uuid import uuid4

from .providers import Binding, continuity
from .store import Rejected, canonical


class Migrations:
    def __init__(self, store):
        self.store = store
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS provider_moves(
                id TEXT PRIMARY KEY,run TEXT NOT NULL,task TEXT NOT NULL,peer TEXT NOT NULL,
                account TEXT NOT NULL,run_epoch INTEGER NOT NULL,session_epoch INTEGER NOT NULL,
                original TEXT NOT NULL,state TEXT NOT NULL,verdict TEXT,
                operation_key TEXT NOT NULL,attempt INTEGER,observed TEXT,UNIQUE(run,task,peer,operation_key))""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(provider_moves)")}
            if "attempt" not in columns:
                db.execute("ALTER TABLE provider_moves ADD COLUMN attempt INTEGER")
            if "observed" not in columns:
                db.execute("ALTER TABLE provider_moves ADD COLUMN observed TEXT")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS provider_move_active
                ON provider_moves(run,task,peer) WHERE state='pending'""")

    @staticmethod
    def _state(db, run):
        row = db.execute("SELECT generation,state FROM aggregates WHERE stream=?", ("run/" + run,)).fetchone()
        if not row:
            raise Rejected("NOT_FOUND")
        state = json.loads(row["state"])
        if state.get("stopped") or state.get("completed"):
            raise Rejected("STOPPED")
        return row["generation"], state

    def begin(self, actor, current, *, target_account, session_epoch, operation_key):
        if (not isinstance(current, Binding) or not isinstance(target_account, str) or target_account == current.account or
            type(session_epoch) is not int or session_epoch <= current.generation or not isinstance(operation_key,str) or
            not 0 < len(operation_key) <= 128 or any(ord(c)<32 for c in operation_key)):
            raise Rejected("VALIDATION")
        # Use the same strict identity validation as readback.
        Binding(current.run,current.task,current.peer,current.worktree,current.provider,current.thread,target_account,session_epoch)
        self.store._authorize(actor, "migration.manage", "run/" + current.run)
        original = canonical(asdict(current))
        with self.store.transaction() as db:
            run_epoch, state = self._state(db, current.run)
            task = state.get("tasks", {}).get(current.task, {})
            expected = {key: getattr(current, key) for key in ("provider", "thread", "worktree", "peer")}
            if task.get("binding") != expected or task.get("status") not in {"IN_PROGRESS", "REVIEWING"} or type(task.get("attempt")) is not int:
                raise Rejected("BINDING_MISMATCH")
            existing = db.execute("SELECT * FROM provider_moves WHERE run=? AND task=? AND peer=? AND operation_key=?",
                                  (current.run,current.task,current.peer,operation_key)).fetchone()
            if existing:
                if (existing["original"],existing["account"],existing["session_epoch"],existing["attempt"]) != (original,target_account,session_epoch,task["attempt"]):
                    raise Rejected("IDEMPOTENCY_CONFLICT")
                return {"migrationId":existing["id"],"state":existing["state"],"verdict":existing["verdict"]}
            live = db.execute("SELECT 1 FROM provider_moves WHERE run=? AND task=? AND peer=? AND state='pending'",
                              (current.run,current.task,current.peer)).fetchone()
            if live:
                raise Rejected("MIGRATION_BUSY")
            recent = db.execute("SELECT observed,verdict FROM provider_moves WHERE run=? AND task=? AND peer=? "
                                "AND run_epoch=? AND json_extract(original,'$.provider')=? AND json_extract(original,'$.thread')=? "
                                "AND json_extract(original,'$.worktree')=? AND state='completed' "
                                "ORDER BY session_epoch DESC LIMIT 1",
                                (current.run,current.task,current.peer,run_epoch,current.provider,current.thread,current.worktree)).fetchone()
            if recent:
                if recent["verdict"] != "native_verified" or recent["observed"] is None:
                    raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")
                if recent["observed"] != original:
                    raise Rejected("STALE_MIGRATION_SOURCE")
            mid = str(uuid4())
            db.execute("INSERT INTO provider_moves(id,run,task,peer,account,run_epoch,session_epoch,original,state,verdict,operation_key,attempt) "
                       "VALUES(?,?,?,?,?,?,?,?,'pending',NULL,?,?)",
                       (mid,current.run,current.task,current.peer,target_account,run_epoch,session_epoch,original,operation_key,task["attempt"]))
            return {"migrationId":mid,"state":"pending","verdict":None}

    def commit(self, actor, migration_id, observed, *, marker_equal, native_readback):
        if not isinstance(observed, Binding):
            raise Rejected("VALIDATION")
        self.store._authorize(actor, "migration.attest", "run/" + observed.run)
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM provider_moves WHERE id=? AND run=?", (migration_id,observed.run)).fetchone()
            if not row:
                raise Rejected("NOT_FOUND")
            if row["state"] == "fenced":
                return {"state":"fenced","verdict":None}
            try:
                version, state = self._state(db, observed.run)
            except Rejected as err:
                if str(err) != "STOPPED":
                    raise
                version, state = None, {}
            original = Binding(**json.loads(row["original"]))
            task = state.get("tasks", {}).get(row["task"], {})
            identity = {key: getattr(original, key) for key in ("provider", "thread", "worktree", "peer")}
            if (version != row["run_epoch"] or task.get("attempt") != row["attempt"] or
                task.get("binding") != identity or task.get("status") not in {"IN_PROGRESS", "REVIEWING"}):
                if row["state"] == "pending":
                    db.execute("UPDATE provider_moves SET state='fenced' WHERE id=?", (migration_id,))
                return {"state":"fenced","verdict":None}
            verdict = continuity(original, observed, expected_account=row["account"], expected_generation=row["session_epoch"],
                                 challenge_match=marker_equal,native_readback=native_readback)
            readback = canonical(asdict(observed))
            if row["state"] == "completed":
                if row["verdict"] != verdict or (row["observed"] is not None and row["observed"] != readback):
                    raise Rejected("READBACK_CONFLICT")
                return {"state":"completed","verdict":verdict}
            if verdict == "unverified":
                return {"state":"pending","verdict":verdict}
            db.execute("UPDATE provider_moves SET state='completed',verdict=?,observed=? WHERE id=?", (verdict,readback,migration_id))
            return {"state":"completed","verdict":verdict}
