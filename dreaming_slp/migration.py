"""Durable migration intents and Stop fencing; an adapter must supply native readback."""
from dataclasses import asdict, dataclass, replace
import json
import time
from uuid import UUID, uuid4

from .evaluation import Trace
from .kernel import identifier
from .providers import Binding, LeaseReceipt, Leases, continuity
from .store import Rejected, canonical


def attempt_move_summary(db, run, task, attempt):
    """Summarize stored migration outcomes without exposing provider or account IDs."""
    result = dict(native=0, logical=0, pendingUnconfirmed=0, fenced=0,
                  reconciledUnchanged=0, unknown=0, legacyUnattributed=0)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(provider_moves)")}
    if not columns:
        return result
    if "attempt" not in columns:
        result["legacyUnattributed"] = db.execute(
            "SELECT COUNT(*) FROM provider_moves WHERE run=? AND task=?", (run,task)).fetchone()[0]
        return result
    classes = {("completed","native_verified"):"native", ("completed","logical_only"):"logical",
               ("pending",None):"pendingUnconfirmed", ("fenced",None):"fenced",
               ("reconciled","native_unchanged"):"reconciledUnchanged"}
    for row in db.execute("""SELECT attempt,state,verdict,COUNT(*) AS count FROM provider_moves
        WHERE run=? AND task=? AND (attempt=? OR attempt IS NULL) GROUP BY attempt,state,verdict""", (run,task,attempt)):
        key = "legacyUnattributed" if row["attempt"] is None else classes.get((row["state"],row["verdict"]),"unknown")
        result[key] += row["count"]
    return result


def leased_move_holds_account(db, provider, account):
    """Fail closed for a target with a pending, fenced or forked native move."""
    columns = {column["name"] for column in db.execute("PRAGMA table_info(provider_moves)")}
    if "lease_id" not in columns:
        return False
    return db.execute("""SELECT 1 FROM provider_moves WHERE account=? AND lease_id IS NOT NULL
        AND json_extract(original,'$.provider')=?
        AND (state IN ('pending','fenced') OR (state='completed' AND verdict='logical_only')) LIMIT 1""",
        (account,provider)).fetchone() is not None


def leased_move_unsettled(db, run, *, task=None):
    """Closing a Task/Run must not strand an unconfirmed native account move."""
    if "lease_id" not in {column["name"] for column in db.execute("PRAGMA table_info(provider_moves)")}:
        return False
    sql = """SELECT 1 FROM provider_moves WHERE run=? AND lease_id IS NOT NULL
             AND state IN ('pending','fenced')"""
    if task is None:
        return db.execute(sql + " LIMIT 1",(run,)).fetchone() is not None
    return db.execute(sql + " AND task=? LIMIT 1",(run,task)).fetchone() is not None


def leased_move_holds_dispatch(db, run, task, peer):
    """Block only native work for the exact assignment; Stop is never held."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_moves'").fetchone():
        return False
    # Old schemas and legacy fixture-only moves did not carry lease identity.
    if "lease_id" not in {column["name"] for column in db.execute("PRAGMA table_info(provider_moves)")}:
        return False
    return db.execute("""SELECT 1 FROM provider_moves WHERE run=? AND task=? AND peer=? AND lease_id IS NOT NULL
        AND (state IN ('pending','fenced') OR (state='completed' AND verdict='logical_only')) LIMIT 1""",
        (run,task,peer)).fetchone() is not None


def leased_move_holds_mcp_write(db, run, peer):
    """MCP records carry Run/actor, not a trustworthy task attribution."""
    if "lease_id" not in {col["name"] for col in db.execute("PRAGMA table_info(provider_moves)")}:
        return False
    return db.execute("""SELECT 1 FROM provider_moves WHERE run=? AND peer=? AND lease_id IS NOT NULL
        AND (state IN ('pending','fenced') OR (state='completed' AND verdict='logical_only')) LIMIT 1""",
        (run,peer)).fetchone() is not None


def require_migration_effects_clear(db, binding, run_epoch):
    """A lease cannot advance a Peer past an unresolved side effect."""
    stream = "run/" + binding.run
    if db.execute("""SELECT 1 FROM effects WHERE stream=? AND generation=?
            AND state IN ('claimed','uncertain') AND
            (json_extract(body,'$.taskId') IS NULL OR json_extract(body,'$.taskId')=?) LIMIT 1""",
            (stream,run_epoch,binding.task)).fetchone():
        raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")
    from .mcp import mcp_write_summary
    if any(mcp_write_summary(db,stream,peer=binding.peer).values()):
        raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")


def require_current_migration_source(db, current, run_epoch):
    """Compare native session identity independently of the Kernel generation."""
    columns = {column["name"] for column in db.execute("PRAGMA table_info(provider_moves)")}
    if not columns:
        return
    if "observed" not in columns:
        raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")
    recent = db.execute("""SELECT observed,verdict FROM provider_moves WHERE run=? AND task=? AND peer=?
        AND run_epoch=? AND json_extract(original,'$.provider')=? AND json_extract(original,'$.thread')=?
        AND json_extract(original,'$.worktree')=? AND state='completed'
        ORDER BY session_epoch DESC LIMIT 1""",
        (current.run,current.task,current.peer,run_epoch,current.provider,current.thread,current.worktree)).fetchone()
    if recent:
        if recent["verdict"] != "native_verified" or recent["observed"] is None:
            raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")
        if recent["observed"] != canonical(asdict(current)):
            raise Rejected("STALE_MIGRATION_SOURCE")


@dataclass(frozen=True)
class NativeUnchangedMove:
    migration_id: str
    current: Binding
    pending: bool
    applied: bool


class Migrations:
    def __init__(self, store, *, telemetry=None):
        self.store = store
        self.telemetry = telemetry
        self.leases = Leases(store)
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS provider_moves(
                id TEXT PRIMARY KEY,run TEXT NOT NULL,task TEXT NOT NULL,peer TEXT NOT NULL,
                account TEXT NOT NULL,run_epoch INTEGER NOT NULL,session_epoch INTEGER NOT NULL,
                original TEXT NOT NULL,state TEXT NOT NULL,verdict TEXT,
                operation_key TEXT NOT NULL,attempt INTEGER,observed TEXT,lease_id TEXT,lease_expiry INTEGER,
                UNIQUE(run,task,peer,operation_key))""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(provider_moves)")}
            if "attempt" not in columns:
                db.execute("ALTER TABLE provider_moves ADD COLUMN attempt INTEGER")
            if "observed" not in columns:
                db.execute("ALTER TABLE provider_moves ADD COLUMN observed TEXT")
            if "lease_id" not in columns:
                db.execute("ALTER TABLE provider_moves ADD COLUMN lease_id TEXT")
            if "lease_expiry" not in columns:
                db.execute("ALTER TABLE provider_moves ADD COLUMN lease_expiry INTEGER")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS provider_move_active
                ON provider_moves(run,task,peer) WHERE state='pending'""")

            db.execute("""CREATE TABLE IF NOT EXISTS provider_restore_fence(run TEXT PRIMARY KEY)""")

    def fence_restored(self, actor):
        """Provider state copied from a backup does not grant live authority."""
        self.store._authorize(actor, "checkpoint.restore", "system")
        with self.store.transaction() as db:
            db.execute("""INSERT OR IGNORE INTO provider_restore_fence(run)
                          SELECT substr(stream,5) FROM aggregates WHERE stream LIKE 'run/%'""")
            db.execute("UPDATE provider_moves SET state='fenced',verdict=NULL WHERE state='pending'")
            # Keep copied reservations exclusive until their recorded expiry but
            # make the old receipt unusable for lease read, release or renewal.
            db.execute("UPDATE provider_leases SET lease_id=NULL,issued_at=NULL,holder=NULL WHERE lease_id IS NOT NULL")
            return {
                "providerMovesNeedingReview": db.execute(
                    "SELECT count(*) FROM provider_moves WHERE state='fenced'").fetchone()[0],
                "providerLeasesFenced": db.execute("SELECT count(*) FROM provider_leases").fetchone()[0],
            }

    @staticmethod
    def _require_live_run(db, run):
        if db.execute("SELECT 1 FROM provider_restore_fence WHERE run=?", (run,)).fetchone():
            raise Rejected("MIGRATION_RESTORE_RECONCILIATION_REQUIRED")

    @staticmethod
    def _state(db, run):
        row = db.execute("SELECT generation,state FROM aggregates WHERE stream=?", ("run/" + run,)).fetchone()
        if not row:
            raise Rejected("NOT_FOUND")
        state = json.loads(row["state"])
        if state.get("stopped") or state.get("completed"):
            raise Rejected("STOPPED")
        return row["generation"], state

    @staticmethod
    def _matches(row, generation, state):
        original = Binding(**json.loads(row["original"]))
        task = state.get("tasks",{}).get(row["task"],{})
        identity = {key:getattr(original,key) for key in ("provider","thread","worktree","peer")}
        return (generation==row["run_epoch"] and task.get("attempt")==row["attempt"] and
                task.get("binding")==identity and task.get("status") in {"IN_PROGRESS","REVIEWING"})

    @staticmethod
    def _view(row):
        return {"migrationId":row["id"],"state":row["state"],"verdict":row["verdict"]}

    def reconcile(self, actor, run, migration_id, *, now=None):
        """Inspect a known request and persist the fence, without contacting the provider."""
        identifier(run)
        try:
            valid_id = isinstance(migration_id,str) and str(UUID(migration_id)) == migration_id
        except ValueError:
            valid_id = False
        if not valid_id or (now is not None and (type(now) is not int or now < 0)):
            raise Rejected("VALIDATION")
        self.store._authorize(actor,"migration.manage","run/"+run)
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM provider_moves WHERE id=? AND run=?",(migration_id,run)).fetchone()
            if row is None:
                raise Rejected("NOT_FOUND")
            if row["state"] != "pending":
                return self._view(row)
            try:
                generation, state = self._state(db,run)
            except Rejected as err:
                if str(err) not in {"STOPPED","NOT_FOUND"}:
                    raise
                generation, state = None,{}
            expired = row["lease_id"] is not None and now is not None and now >= row["lease_expiry"]
            if self._matches(row,generation,state) and not expired:
                return self._view(row)
            db.execute("UPDATE provider_moves SET state='fenced' WHERE id=? AND state='pending'",(migration_id,))
            return {"migrationId":migration_id,"state":"fenced","verdict":None}

    def reconcile_unchanged(self, actor, run, migration_id, readback):
        """A trusted adapter may clear a fence only on exact, idle, unchanged proof.

        The readback must be read-only and attest the specific provider move;
        a session/account snapshot alone cannot rule out a queued switch.
        """
        identifier(run)
        if not isinstance(migration_id,str) or not callable(readback):
            raise Rejected("VALIDATION")
        self.store._authorize(actor,"migration.attest","run/"+run)

        def snapshot(db):
            self._require_live_run(db, run)
            row = db.execute("SELECT * FROM provider_moves WHERE id=? AND run=?",(migration_id,run)).fetchone()
            if row is None:
                raise Rejected("NOT_FOUND")
            if row["state"] not in {"fenced","reconciled"}:
                raise Rejected("INVALID_TRANSITION")
            if row["state"] == "reconciled":
                return row,None,None
            generation,state = self._state(db,run)
            original = Binding(**json.loads(row["original"]))
            task = state.get("tasks",{}).get(row["task"],{})
            identity = {key:getattr(original,key) for key in ("provider","thread","worktree","peer")}
            if (generation!=row["run_epoch"] or task.get("binding")!=identity or
                task.get("status") not in {"IN_PROGRESS","REVIEWING"} or type(task.get("attempt")) is not int):
                raise Rejected("NATIVE_RECONCILIATION_UNAVAILABLE")
            return row,original,task["attempt"]

        with self.store.read_snapshot() as db:
            row,original,attempt = snapshot(db)
            if original is None:
                return self._view(row)
            instance = self.store.instance(db)
            requested = tuple(row)
        try:
            native = readback(migration_id,original)
        except Exception:
            raise Rejected("NATIVE_RECONCILIATION_UNAVAILABLE") from None
        if (type(native) is not NativeUnchangedMove or native.migration_id!=migration_id or
            native.current!=original or native.pending is not False or native.applied is not False):
            raise Rejected("NATIVE_RECONCILIATION_UNVERIFIED")
        with self.store.transaction() as db:
            if self.store.instance(db) != instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            row,current,current_attempt = snapshot(db)
            if current is None:
                return self._view(row)
            if tuple(row)!=requested or current!=original or current_attempt!=attempt:
                raise Rejected("STALE_RECONCILIATION")
            db.execute("UPDATE provider_moves SET state='reconciled',verdict='native_unchanged' WHERE id=? AND state='fenced'",
                       (migration_id,))
            return {"migrationId":migration_id,"state":"reconciled","verdict":"native_unchanged"}

    def begin(self, actor, current, *, target_account, session_epoch, operation_key, reservation=None, now=None):
        if (not isinstance(current, Binding) or not isinstance(target_account, str) or target_account == current.account or
            type(session_epoch) is not int or session_epoch <= current.generation or not isinstance(operation_key,str) or
            not 0 < len(operation_key) <= 128 or any(ord(c)<32 for c in operation_key)):
            raise Rejected("VALIDATION")
        if ((reservation is None) != (now is None)) or (reservation is not None and type(reservation) is not LeaseReceipt):
            raise Rejected("VALIDATION")
        # Use the same strict identity validation as readback.
        Binding(current.run,current.task,current.peer,current.worktree,current.provider,current.thread,target_account,session_epoch)
        self.store._authorize(actor, "migration.manage", "run/" + current.run)
        original = canonical(asdict(current))
        with self.store.transaction() as db:
            self._require_live_run(db, current.run)
            run_epoch, state = self._state(db, current.run)
            task = state.get("tasks", {}).get(current.task, {})
            expected = {key: getattr(current, key) for key in ("provider", "thread", "worktree", "peer")}
            if task.get("binding") != expected or task.get("status") not in {"IN_PROGRESS", "REVIEWING"} or type(task.get("attempt")) is not int:
                raise Rejected("BINDING_MISMATCH")
            existing = db.execute("SELECT * FROM provider_moves WHERE run=? AND task=? AND peer=? AND operation_key=?",
                                  (current.run,current.task,current.peer,operation_key)).fetchone()
            ticket_id = reservation.lease_id if reservation is not None else None
            ticket_expiry = reservation.expires if reservation is not None else None
            if existing:
                if (existing["original"],existing["account"],existing["session_epoch"],existing["attempt"],
                    existing["lease_id"],existing["lease_expiry"]) != (original,target_account,session_epoch,task["attempt"],
                                                                       ticket_id,ticket_expiry):
                    raise Rejected("IDEMPOTENCY_CONFLICT")
                if reservation is not None and existing["state"] == "pending":
                    lease_binding = replace(current,account=target_account,generation=run_epoch)
                    self.leases.assert_active(actor,lease_binding,reservation,now=now,connection=db)
                return self._view(existing)
            if reservation is not None:
                require_migration_effects_clear(db,current,run_epoch)
            live = db.execute("SELECT 1 FROM provider_moves WHERE run=? AND task=? AND peer=? AND state='pending'",
                              (current.run,current.task,current.peer)).fetchone()
            if live:
                raise Rejected("MIGRATION_BUSY")
            # Fencing proves that this request cannot update the Kernel; it
            # does not prove whether the native side changed accounts already.
            doubtful = db.execute("SELECT 1 FROM provider_moves WHERE run=? AND task=? AND peer=? AND state='fenced' "
                                  "AND json_extract(original,'$.provider')=? AND json_extract(original,'$.thread')=? "
                                  "AND json_extract(original,'$.worktree')=? LIMIT 1",
                                  (current.run,current.task,current.peer,current.provider,current.thread,current.worktree)).fetchone()
            if doubtful:
                raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")
            require_current_migration_source(db,current,run_epoch)
            if reservation is not None:
                lease_binding = replace(current,account=target_account,generation=run_epoch)
                self.leases.assert_active(actor,lease_binding,reservation,now=now,connection=db)
            mid = str(uuid4())
            db.execute("INSERT INTO provider_moves(id,run,task,peer,account,run_epoch,session_epoch,original,state,verdict,"
                       "operation_key,attempt,lease_id,lease_expiry) VALUES(?,?,?,?,?,?,?,?,'pending',NULL,?,?,?,?)",
                       (mid,current.run,current.task,current.peer,target_account,run_epoch,session_epoch,original,
                        operation_key,task["attempt"],ticket_id,ticket_expiry))
            return {"migrationId":mid,"state":"pending","verdict":None}

    def commit(self, actor, migration_id, observed, *, marker_equal, native_readback, now=None):
        if not isinstance(observed, Binding):
            raise Rejected("VALIDATION")
        self.store._authorize(actor, "migration.attest", "run/" + observed.run)
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM provider_moves WHERE id=? AND run=?", (migration_id,observed.run)).fetchone()
            if not row:
                raise Rejected("NOT_FOUND")
            if row["state"] in {"fenced","reconciled"}:
                return {"state":"fenced","verdict":None}
            self._require_live_run(db, observed.run)
            try:
                version, state = self._state(db, observed.run)
            except Rejected as err:
                if str(err) != "STOPPED":
                    raise
                version, state = None, {}
            if not self._matches(row,version,state):
                if row["state"] == "pending":
                    db.execute("UPDATE provider_moves SET state='fenced' WHERE id=?", (migration_id,))
                return {"state":"fenced","verdict":None}
            original = Binding(**json.loads(row["original"]))
            verdict = continuity(original, observed, expected_account=row["account"], expected_generation=row["session_epoch"],
                                 challenge_match=marker_equal,native_readback=native_readback)
            readback = canonical(asdict(observed))
            if row["state"] == "completed":
                if row["verdict"] != verdict or (row["observed"] is not None and row["observed"] != readback):
                    raise Rejected("READBACK_CONFLICT")
                return {"state":"completed","verdict":verdict}
            if row["lease_id"] is not None:
                lease_binding = replace(original,account=row["account"],generation=row["run_epoch"])
                self.leases.assert_active(actor,lease_binding,LeaseReceipt(row["lease_id"],row["lease_expiry"]),
                                          now=now,connection=db)
                require_migration_effects_clear(db,original,row["run_epoch"])
            if verdict == "unverified":
                return {"state":"pending","verdict":verdict}
            db.execute("UPDATE provider_moves SET state='completed',verdict=?,observed=? WHERE id=?", (verdict,readback,migration_id))

        # Only the transaction that first completes a verified move emits.
        # A failed or offline collector cannot affect the durable receipt, and
        # an exact replay must not synthesize a second observation.
        if self.telemetry is not None:
            try:
                self.telemetry.emit(Trace(
                    row["run"], row["task"], row["attempt"], row["run_epoch"],
                    row["id"], row["id"], "migration", "confirmed", time.time_ns() // 1_000_000,
                    mode="native" if verdict == "native_verified" else "logical",
                ))
            except Exception:
                pass
        return {"state":"completed","verdict":verdict}
