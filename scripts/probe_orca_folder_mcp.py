"""Disposable stored MCP grant probe; no tool process or network is dispatched."""
from dreaming_slp.kernel import Kernel
from dreaming_slp.mcp import Tool, ToolFabric
from dreaming_slp.store import Principal

from .probe_orca_folder_goal import _inspect_history_scope

TASK, PEER = "fixture-mcp-task", "fixture-mcp-peer"
PRIMARY, NEIGHBOR = "fixture-primary", "fixture-neighbor"
PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_SCOPED_MCP_REVOKE"
CANCEL, CONFIRM = "MCP_REVOKE_CANCEL", "MCP_REVOKE_CONFIRM"


def exercise(store, run, other, ui):
    scope = "run/" + run
    owner = Principal("human", frozenset({"read@"+scope, "read@run/"+other, "mcp.inspect_assignment@"+scope,
                                           "mcp.manage@"+scope}))
    kernel, fabric = Kernel(store), ToolFabric(store)

    def read(key):
        return store.snapshot(owner, "run/"+key, owner_only=True, include_instance=True)

    start, untouched = read(run), read(other)
    if any(row["generation"] != 1 or row["sequence"] != 1 or row["state"]["stopped"] or row["state"]["tasks"]
           for row in (start, untouched)):
        return "MCP_FIXTURE_BASELINE_UNCONFIRMED"
    lead = start["state"]["lead"]
    for version, operation, payload in (
            (1,"AddTask",{"taskId":TASK,"criteria":["local fixture"],
                          "contract":{"goal":"read fixture","scope":"local","output":"receipt"}}),
            (2,"Assign",{"taskId":TASK,"peer":PEER,"reviewer":"reviewer","worktree":"mcp-fixture-work"})):
        kernel.command(Principal(lead, frozenset({operation+"@"+scope})),run,operation,
                       {"key":operation,"version":version,"generation":1,"payload":payload})
    baseline = read(run)
    if baseline["sequence"] != 3 or read(other) != untouched:
        return "MCP_FIXTURE_ASSIGNMENT_UNCONFIRMED"

    ad = [Tool("read", "Read only a synthetic fixture", {"type":"object","properties":{}}, "read")]
    primary, = fabric.register(owner, scope, PRIMARY, ad, version="1")
    neighbor, = fabric.register(owner, scope, NEIGHBOR, ad, version="1")
    if any(fabric.grant(owner,scope,PEER,ref,invoke=True) != 1 for ref in (primary,neighbor)):
        return "MCP_FIXTURE_GRANTS_UNCONFIRMED"
    peer = Principal(PEER, frozenset({"mcp.invoke@"+scope}))
    queued = fabric.enqueue(peer,scope,primary,"waiting",{})["callId"]
    neighbor_call = fabric.enqueue(peer,scope,neighbor,"same-name-neighbor",{})["callId"]
    claimed = fabric.enqueue(peer,scope,primary,"already-claimed",{})["callId"]
    _, lease = fabric.claim(peer,scope,claimed,{})
    if lease is None:
        return "MCP_FIXTURE_CLAIM_UNCONFIRMED"

    def matching(revoked):
        report = fabric.task_grant_summary(owner,run,TASK,storeInstance=baseline["storeInstance"])
        expected = ("REVOKED",2) if revoked else ("INVOKE_GRANTED",1)
        return (report["peer"]==PEER and report["attempt"]==1 and report["sequence"]==3 and
                {row["server"]+"/"+row["name"]:(row["status"],row["revision"]) for row in report["tools"]}
                 == {PRIMARY+"/read":expected, NEIGHBOR+"/read":("INVOKE_GRANTED",1)} and
                [fabric.status(peer,scope,call)["status"] for call in (queued,neighbor_call,claimed)]
                 == (["denied" if revoked else "queued","queued","in_flight"]) and
                read(run)==baseline and read(other)==untouched)

    if not matching(False):
        return "MCP_FIXTURE_STATE_UNCONFIRMED"
    issue = ui(run, other, CANCEL, 3)
    if issue is not None:
        return CANCEL+"_"+issue
    if not matching(False):
        return "MCP_CANCEL_CHANGED_GRANT_OR_CALL"
    issue = ui(run, other, CONFIRM, 3)
    if issue is not None:
        # An accessibility error can follow the Confirm. Read both possible
        # durable outcomes once and never reissue the action or claim a UI pass.
        if matching(True):
            return "MCP_REVOKE_DURABLE_CHANGE_UI_UNCONFIRMED_"+issue
        if matching(False):
            return "MCP_REVOKE_NO_CHANGE_OBSERVED_"+issue
        return "MCP_REVOKE_SCOPE_UNKNOWN_"+issue
    return PASS if matching(True) else "MCP_REVOKE_SCOPE_UNCONFIRMED"


def inspect_installed_mcp(temp, env, handoff, *, ui):
    return _inspect_history_scope(temp, env, handoff, ui, exercise, "INSTALLED_MCP", PASS)
