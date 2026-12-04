"""Provider capability and continuity receipts; transport ACK is not provider proof."""
from dataclasses import dataclass
import hmac
import re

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


class Leases:
    """Transactional single-slot account allocation; no credential storage or auth switching."""
    def __init__(self, store):
        self.store = store
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS provider_leases(
                provider TEXT NOT NULL, account TEXT NOT NULL, run TEXT NOT NULL,
                task TEXT NOT NULL, peer TEXT NOT NULL, generation INTEGER NOT NULL,
                expires INTEGER NOT NULL, PRIMARY KEY(provider,account))""")

    @staticmethod
    def _tuple(binding):
        return (binding.provider, binding.account, binding.run, binding.task, binding.peer, binding.generation)

    def acquire(self, actor, binding, *, now, expires):
        if not isinstance(binding, Binding) or type(now) is not int or type(expires) is not int or not 0 <= now < expires <= now + 3600:
            raise Rejected("VALIDATION")
        self.store._authorize(actor, "account.lease", "run/" + binding.run)
        with self.store.transaction() as db:
            aggregate = db.execute("SELECT generation,state FROM aggregates WHERE stream=?", ("run/" + binding.run,)).fetchone()
            if aggregate is None or aggregate["generation"] != binding.generation:
                raise Rejected("STALE_GENERATION")
            import json
            if json.loads(aggregate["state"]).get("stopped"):
                raise Rejected("STOPPED")
            current = db.execute("SELECT * FROM provider_leases WHERE provider=? AND account=?",
                                 (binding.provider, binding.account)).fetchone()
            if current and current["expires"] > now:
                if self._tuple(binding)[2:] != (current["run"], current["task"], current["peer"], current["generation"]):
                    raise Rejected("LEASE_UNAVAILABLE")
                return current["expires"]
            db.execute("INSERT INTO provider_leases VALUES(?,?,?,?,?,?,?) ON CONFLICT(provider,account) DO UPDATE SET "
                       "run=excluded.run,task=excluded.task,peer=excluded.peer,generation=excluded.generation,expires=excluded.expires",
                       (*self._tuple(binding), expires))
            return expires

    def release(self, actor, binding):
        if not isinstance(binding, Binding):
            raise Rejected("VALIDATION")
        self.store._authorize(actor, "account.lease", "run/" + binding.run)
        with self.store.transaction() as db:
            return bool(db.execute("DELETE FROM provider_leases WHERE provider=? AND account=? AND run=? AND task=? "
                                   "AND peer=? AND generation=?", self._tuple(binding)).rowcount)
