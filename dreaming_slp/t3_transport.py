"""Read-only interoperability with owner-provided local T3 CLI receipts.

Supported inputs are stdout from the documented local `t3 status --json`
and `t3 thread list --project <id> --json` commands, pinned to the upstream
schema below. This adapter never invokes those commands, opens a socket, reads
T3 storage, obtains auth, or changes pairing, routes or processes. T3 settings
do not test connections, and a T3 thread id is not a native provider thread id.

First-party schema references at SOURCE_REVISION:
- https://t3.codes/docs/cli
- apps/server/src/cli/up.ts (setupJson)
- apps/server/src/cli/thread.ts (threadListCommand)
- packages/contracts/src/{orchestratorMcp,orchestrationV2}.ts
"""
from dataclasses import dataclass
import json

from .remote import Target, _fingerprint, _id, _int
from .store import Principal, Rejected, Store


SOURCE_REVISION = "eddb1474e9fbd72e92f410dcecb0c09311e60cc8"
MAX_SETTINGS_BYTES = 32 * 1024
MAX_THREAD_LIST_BYTES = 512 * 1024
MAX_THREADS = 1024
_T3_THREAD_STATES = frozenset({"idle", "preparing", "queued", "starting", "running", "waiting",
                               "completed", "interrupted", "failed", "cancelled", "rolled_back"})
_ACQUISITIONS = frozenset({"owner_local_export", "synthetic_fixture"})


@dataclass(frozen=True)
class PinnedT3Session:
    """Expected local profile and exact T3 thread associated with a native Target."""
    host: str
    fingerprint: str
    profile: str
    project: str
    t3_thread: str
    target: Target

    def validate(self):
        for name in (self.host, self.profile, self.project, self.t3_thread):
            _id(name)
        _fingerprint(self.fingerprint)
        if type(self.target) is not Target:
            raise Rejected("VALIDATION")
        self.target.encoded()


@dataclass(frozen=True)
class LocalSource:
    """Trusted host-acquisition context, never deserialized from vendor JSON."""
    host: str
    fingerprint: str
    profile: str
    acquired_by: str
    source_revision: str
    evidence_kind: str


@dataclass(frozen=True)
class NativeReadback:
    """Separate trusted local native observation, not supplied by T3 metadata."""
    source: LocalSource
    target: Target
    orca_cursor: int


@dataclass(frozen=True)
class T3Receipt:
    evidence_kind: str
    source_revision: str
    service: str
    lan_configured: bool
    lan_inherited_default: bool
    connect_config: str
    thread_status: str
    t3_item_count: int
    native_binding: str
    orca_cursor: int | None
    public_route_changes: bool = False
    route_health: str = "not_tested"
    product_gate: str = "NOT_RUN"


def _unique(pairs):
    result = {}
    for name, item in pairs:
        if name in result:
            raise Rejected("INVALID_T3_RECEIPT")
        result[name] = item
    return result


def _unknown_constant(_):
    raise Rejected("INVALID_T3_RECEIPT")


def _decode(payload, maximum):
    if not isinstance(payload, bytes) or len(payload) > maximum:
        raise Rejected("INVALID_T3_RECEIPT")
    try:
        return json.loads(payload.decode("utf-8"), object_pairs_hook=_unique,
                          parse_constant=_unknown_constant)
    except (ValueError, RecursionError):
        # Fixed error: no addresses, filenames, credentials, or other strings
        # from T3 output may appear in failures or evidence receipts.
        raise Rejected("INVALID_T3_RECEIPT") from None


def _keys(obj, expected):
    if not isinstance(obj, dict) or obj.keys() != expected:
        raise Rejected("UNSUPPORTED_T3_RECEIPT")


def _flag(value):
    if type(value) is not bool:
        raise Rejected("INVALID_T3_RECEIPT")
    return value


def _optional_setting(value):
    if value is None:
        return None
    if not isinstance(value, str) or not 0 < len(value) <= 4096:
        raise Rejected("INVALID_T3_RECEIPT")
    return True


def _parse_setup(payload):
    setup = _decode(payload, MAX_SETTINGS_BYTES)
    _keys(setup, {"service", "connect", "lan"})
    svc, con, lan_data = setup["service"], setup["connect"], setup["lan"]
    _keys(svc, {"supported", "installed", "installedVersion", "otherBaseDir"})
    _keys(lan_data, {"enabled", "inheritedDefault", "hostOverride"})
    supported, installed = _flag(svc["supported"]), _flag(svc["installed"])
    _optional_setting(svc["installedVersion"])
    different = _optional_setting(svc["otherBaseDir"])
    lan, inherited = _flag(lan_data["enabled"]), _flag(lan_data["inheritedDefault"])
    _optional_setting(lan_data["hostOverride"])
    if different:
        raise Rejected("T3_PROFILE_MISMATCH")
    if not supported:
        service = "unsupported"
    elif installed:
        service = "configured"
    else:
        service = "not_installed"

    if con is None:
        connect = "unsupported"
    else:
        _keys(con, {"enabled", "revoked"})
        enabled, revoked = _flag(con["enabled"]), _flag(con["revoked"])
        if enabled and revoked:
            raise Rejected("INVALID_T3_RECEIPT")
        connect = "revoked" if revoked else "configured" if enabled else "disabled"
    return service, lan, inherited, connect


def _matching_thread(payload, *, project, thread):
    rows = _decode(payload, MAX_THREAD_LIST_BYTES)
    if not isinstance(rows, list) or len(rows) > MAX_THREADS:
        raise Rejected("INVALID_T3_RECEIPT")
    match = None
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not {"projectId", "threadId", "status", "itemCount"} <= row.keys():
            raise Rejected("UNSUPPORTED_T3_RECEIPT")
        if row["projectId"] != project:
            raise Rejected("T3_PROJECT_MISMATCH")
        key = _id(row["threadId"])
        if key in seen:
            raise Rejected("INVALID_T3_RECEIPT")
        seen.add(key)
        if key != thread:
            continue
        if row.get("delegatedFrom") is not None:
            raise Rejected("T3_NOT_LOCAL")
        state = row["status"]
        if not isinstance(state, str) or state not in _T3_THREAD_STATES:
            raise Rejected("UNSUPPORTED_T3_RECEIPT")
        match = (state, _int(row["itemCount"]))
    if match is None:
        raise Rejected("T3_THREAD_MISMATCH")
    return match


def _source(actor, pin, origin):
    if type(pin) is not PinnedT3Session or type(origin) is not LocalSource:
        raise Rejected("VALIDATION")
    pin.validate()
    Store._authorize(actor, "remote.inspect-t3", "host/" + pin.host)
    if not isinstance(actor, Principal) or not isinstance(origin.acquired_by, str) or origin.acquired_by != actor.subject:
        raise Rejected("SCOPE_DENIED")
    if (origin.host, origin.fingerprint, origin.profile) != (pin.host, pin.fingerprint, pin.profile):
        raise Rejected("T3_LOCAL_SOURCE_MISMATCH")
    if not isinstance(origin.evidence_kind, str) or origin.evidence_kind not in _ACQUISITIONS:
        raise Rejected("T3_NOT_LOCAL")
    if origin.source_revision != SOURCE_REVISION:
        raise Rejected("UNSUPPORTED_T3_REVISION")


def inspect_local_receipts(actor, pin, origin, *, setup_json, thread_list_json, native=None):
    """Inspect safe local receipts without creating routes or granting authority.

    Status settings and the thread listing may be stale. Even when an
    independent NativeReadback matches the exact current host binding, this
    report does not establish route health, same-process continuity, a live
    remote display, or native Stop. Run those proof cases at the actual
    authenticated host/handset/runtime boundary.
    """
    _source(actor, pin, origin)
    service, lan, inherited, connect = _parse_setup(setup_json)
    state, items = _matching_thread(thread_list_json, project=pin.project, thread=pin.t3_thread)
    relation, cursor = "not_proven", None
    if native is not None:
        if type(native) is not NativeReadback or native.source != origin or type(native.target) is not Target:
            raise Rejected("NATIVE_BINDING_MISMATCH")
        if native.target.encoded() != pin.target.encoded():
            raise Rejected("NATIVE_BINDING_MISMATCH")
        relation, cursor = "independent_exact_readback", _int(native.orca_cursor)
    return T3Receipt(origin.evidence_kind, SOURCE_REVISION, service, lan, inherited, connect,
                     state, items, relation, cursor)
