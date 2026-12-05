"""Provider capability and continuity receipts; transport ACK is not provider proof."""
from contextlib import nullcontext
from dataclasses import dataclass
import hmac
import json
import re
from uuid import uuid4

from .store import Rejected

_SUPPORTED = frozenset({"codex", "claude", "gemini", "pi", "omp", "acp"})
_ID = re.compile(r"[A-Za-z0-9._-]{1,120}\Z")


def _id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


@dataclass(frozen=True)
class Binding:
    run: str
    task: str
    peer: str
    worktree: str
    provider: str
    thread: str
    account: str
    generation: int

    def __post_init__(self):
        for value in (self.run, self.task, self.peer, self.worktree, self.thread, self.account):
            _id(value)
        if not isinstance(self.provider, str) or self.provider not in _SUPPORTED or type(self.generation) is not int or self.generation < 1:
            raise Rejected("VALIDATION")


def continuity(before, after, *, expected_account, expected_generation, challenge_match, native_readback):
    """Caller supplies a trusted in-memory verdict; the marker itself is never accepted or stored."""
    if not isinstance(before, Binding) or not isinstance(after, Binding):
        raise Rejected("VALIDATION")
    _id(expected_account)
    if type(expected_generation) is not int or type(challenge_match) is not bool or type(native_readback) is not bool:
        raise Rejected("VALIDATION")
    if after.generation != expected_generation or after.generation <= before.generation:
        raise Rejected("STALE_GENERATION")
    if (before.run, before.task, before.peer, before.worktree, before.provider) != (
        after.run, after.task, after.peer, after.worktree, after.provider
    ):
        raise Rejected("OWNERSHIP_MISMATCH")
    if after.account != expected_account or before.account == after.account or not native_readback:
        return "unverified"
    if not hmac.compare_digest(before.thread, after.thread):
        return "logical_only"
    return "native_verified" if challenge_match else "unverified"


@dataclass(frozen=True)
class LeaseReceipt:
    lease_id: str
    expires: int


class Leases:
    """Transactional single-slot account allocation; no credential storage or auth switching."""
    def __init__(self, store):
        self.store = store
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS provider_leases(
                provider TEXT NOT NULL, account TEXT NOT NULL, run TEXT NOT NULL,
                task TEXT NOT NULL, peer TEXT NOT NULL, generation INTEGER NOT NULL,
                expires INTEGER NOT NULL, lease_id TEXT, holder TEXT, worktree TEXT, thread TEXT, issued_at INTEGER,
                PRIMARY KEY(provider,account))""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(provider_leases)")}
            for name, kind in (("lease_id", "TEXT"), ("holder", "TEXT"), ("worktree", "TEXT"),
                               ("thread", "TEXT"), ("issued_at", "INTEGER")):
                if name not in columns:
                    db.execute(f"ALTER TABLE provider_leases ADD COLUMN {name} {kind}")

    @staticmethod
    def _tuple(binding):
        return (binding.provider, binding.account, binding.run, binding.task, binding.peer, binding.generation)

    @staticmethod
    def _check_window(binding, now, expires):
        if not isinstance(binding, Binding) or type(now) is not int or type(expires) is not int or not 0 <= now < expires <= now + 3600:
            raise Rejected("VALIDATION")

    @staticmethod
    def _check_receipt(binding, receipt):
        if (not isinstance(binding, Binding) or type(receipt) is not LeaseReceipt or
            not isinstance(receipt.lease_id, str) or not re.fullmatch(r"[0-9a-f]{32}",receipt.lease_id) or
            type(receipt.expires) is not int or receipt.expires <= 0):
            raise Rejected("VALIDATION")

    @staticmethod
    def _check_run(db, binding):
        aggregate = db.execute("SELECT generation,state FROM aggregates WHERE stream=?", ("run/" + binding.run,)).fetchone()
        if aggregate is None or aggregate["generation"] != binding.generation:
            raise Rejected("STALE_GENERATION")
        state = json.loads(aggregate["state"])
        if state.get("stopped"):
            raise Rejected("STOPPED")
        if state.get("completed"):
            raise Rejected("RUN_COMPLETED")

    _MATCH = ("provider=? AND account=? AND run=? AND task=? AND peer=? AND generation=? "
              "AND lease_id=? AND expires=? AND holder=? AND worktree=? AND thread=?")

    def _claim_args(self, actor, binding, receipt):
        return (*self._tuple(binding), receipt.lease_id, receipt.expires, actor.subject, binding.worktree, binding.thread)

    def assert_active(self, actor, binding, receipt, *, now, connection):
        """Check an exact reservation in the caller's current SQLite transaction."""
        self._check_receipt(binding, receipt)
        if type(now) is not int or now < 0:
            raise Rejected("VALIDATION")
        self.store._authorize(actor, "account.lease", "run/" + binding.run)
        self._check_run(connection, binding)
        if now >= receipt.expires or not connection.execute(
            "SELECT 1 FROM provider_leases WHERE " + self._MATCH + " AND issued_at<=?",
            (*self._claim_args(actor, binding, receipt), now)
        ).fetchone():
            raise Rejected("MIGRATION_LEASE_UNAVAILABLE")

    def acquire(self, actor, binding, *, now, expires, connection=None):
        self._check_window(binding, now, expires)
        self.store._authorize(actor, "account.lease", "run/" + binding.run)
        with (self.store.transaction() if connection is None else nullcontext(connection)) as db:
            self._check_run(db, binding)
            current = db.execute("SELECT * FROM provider_leases WHERE provider=? AND account=?",
                                 (binding.provider, binding.account)).fetchone()
            if current and current["expires"] > now:
                # A legacy live slot is still exclusive, but cannot authorize
                # a continuation before its issuance time is known.
                if (not current["lease_id"] or current["issued_at"] is None or now < current["issued_at"]
                    or self._tuple(binding)[2:] !=
                    (current["run"], current["task"], current["peer"], current["generation"]) or
                    (actor.subject, binding.worktree, binding.thread) !=
                    (current["holder"], current["worktree"], current["thread"])):
                    raise Rejected("LEASE_UNAVAILABLE")
                return LeaseReceipt(current["lease_id"], current["expires"])
            # Lease expiry is not proof that an in-flight account switch
            # never took effect. Do not allocate the target to a second Run
            # until the migration ledger has resolved that exact effect.
            from .migration import leased_move_holds_account
            if leased_move_holds_account(db, binding.provider, binding.account):
                raise Rejected("LEASE_UNAVAILABLE")
            receipt = LeaseReceipt(uuid4().hex, expires)
            db.execute("INSERT INTO provider_leases(provider,account,run,task,peer,generation,expires,"
                       "lease_id,holder,worktree,thread,issued_at) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(provider,account) DO UPDATE SET "
                       "run=excluded.run,task=excluded.task,peer=excluded.peer,generation=excluded.generation,expires=excluded.expires,"
                       "lease_id=excluded.lease_id,holder=excluded.holder,worktree=excluded.worktree,"
                       "thread=excluded.thread,issued_at=excluded.issued_at",
                       (*self._tuple(binding), expires, receipt.lease_id, actor.subject, binding.worktree, binding.thread, now))
            return receipt

    def renew(self, actor, binding, receipt, *, now, expires):
        self._check_window(binding, now, expires)
        self._check_receipt(binding, receipt)
        self.store._authorize(actor, "account.lease", "run/" + binding.run)
        if not now < receipt.expires < expires:
            raise Rejected("LEASE_RENEWAL_WINDOW")
        with self.store.transaction() as db:
            self._check_run(db, binding)
            updated = LeaseReceipt(uuid4().hex, expires)
            changed = db.execute("UPDATE provider_leases SET lease_id=?,expires=?,issued_at=? WHERE " +
                                 self._MATCH + " AND issued_at<=?",
                                 (updated.lease_id, updated.expires, now,
                                  *self._claim_args(actor, binding, receipt), now))
            if changed.rowcount != 1:
                raise Rejected("STALE_LEASE_RECEIPT")
            return updated

    def release(self, actor, binding, receipt):
        self._check_receipt(binding, receipt)
        self.store._authorize(actor, "account.lease", "run/" + binding.run)
        with self.store.transaction() as db:
            return bool(db.execute("DELETE FROM provider_leases WHERE " + self._MATCH,
                                   self._claim_args(actor, binding, receipt)).rowcount)
