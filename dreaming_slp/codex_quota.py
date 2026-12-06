"""Bounded M04 recovery gate for the pinned full Codex App Server reply.

The trusted driver records the verified account and exact request context before
sending a full read. Sparse notifications can prompt a read but cannot satisfy
this gate. This module does not initiate an RPC, resume a Peer, or claim native
thread continuity.
"""
from dataclasses import dataclass, field
import json

from .native_probe import _reject_constant, _unique_fields
from .providers import Binding, LeaseReceipt, Leases
from .store import Rejected


CODEX_VERSION = "0.172.0-alpha.2"
QUOTA_RPC_METHOD = "account/rateLimits/read"
_MAX_REPLY = 64 * 1024


@dataclass(frozen=True)
class QuotaRead:
    binding: Binding = field(repr=False)
    lease: LeaseReceipt = field(repr=False)
    verified_account_id: str = field(repr=False)
    request_id: int
    requested_at: int
    runtime_version: str
    attempt: int
    rpc_session: object = field(repr=False)
    rpc_method: str


def recovery_gate(leases, actor, *, current, reservation, read, raw, response_session, wait_started_at, received_at, now,
                  connection):
    """Check under the caller's current transaction, before authorizing a wake.

    Receipt, account ID and timestamps come from the trusted host, never page,
    model or panel input. The RPC transport holds a fresh opaque object per
    started process and uses monotonically increasing IDs within that process.
    Neither the object nor the raw reply can come from an imported receipt. A
    caller must recheck in the transaction that claims a continuation; this
    verdict is not a portable permission/token.
    """
    if (not isinstance(leases, Leases) or not isinstance(current, Binding) or current.provider != "codex"
            or type(read) is not QuotaRead or type(read.request_id) is not int or read.request_id < 1
            or type(read.attempt) is not int or read.attempt < 1
            or type(read.verified_account_id) is not str or not 1 <= len(read.verified_account_id) <= 256
            or any(type(x) is not int for x in (wait_started_at, read.requested_at, received_at, now))):
        raise Rejected("VALIDATION")
    leases.assert_active(actor, current, reservation, now=now, connection=connection)
    if (read.binding != current or read.lease != reservation or read.rpc_session is None
            or read.rpc_session is not response_session or read.rpc_method != QUOTA_RPC_METHOD):
        return "WAIT_CONTEXT_CHANGED"
    snapshot = connection.execute("SELECT state FROM aggregates WHERE stream=?", ("run/" + current.run,)).fetchone()
    task = json.loads(snapshot["state"]).get("tasks", {}).get(current.task, {})
    if task.get("status") != "IN_PROGRESS":
        return "WAIT_TASK_NOT_ACTIVE"
    identity = {key: getattr(current, key) for key in ("provider", "peer", "thread", "worktree")}
    if task.get("attempt") != read.attempt or task.get("binding") != identity:
        return "WAIT_CONTEXT_CHANGED"
    if read.runtime_version != CODEX_VERSION:
        return "WAIT_UNSUPPORTED_VERSION"
    if not (0 <= wait_started_at <= read.requested_at <= received_at <= now <= read.requested_at + 30):
        return "WAIT_STALE"
    if not isinstance(raw, bytes) or not 0 < len(raw) <= _MAX_REPLY:
        return "WAIT_NO_FULL_REPLY"
    try:
        reply = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return "WAIT_NO_FULL_REPLY"
    if (not isinstance(reply, dict) or type(reply.get("id")) is not int or reply["id"] != read.request_id
            or reply.get("jsonrpc", "2.0") != "2.0" or "method" in reply or "error" in reply
            or not isinstance(reply.get("result"), dict)):
        return "WAIT_NO_FULL_REPLY"
    result = reply["result"]
    if result.get("accountId") != read.verified_account_id:
        return "WAIT_ACCOUNT_UNVERIFIED"
    if not isinstance(result.get("rateLimits"), dict):
        return "WAIT_NO_FULL_REPLY"
    allowed = result.get("ordinaryUsageAllowed")
    return "USAGE_CONFIRMED" if allowed is True else "WAIT_DEPLETED" if allowed is False else "WAIT_UNKNOWN_USAGE"
