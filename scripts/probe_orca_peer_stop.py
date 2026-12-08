"""Observe unsent or claimed synthetic launches through the Orca Stop Peer route."""
import subprocess

from dreaming_slp.effects import Effects
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store

from .probe_orca_run_snapshot import _owner_snapshot,_result,_RUN,worker_denied

ACTION = "dreaming.stopPeer"
TASK = "fixture-target"
NEIGHBOR = "fixture-neighbor"
PASS = "LOCAL_TEST_UNSENT_PEER_STOP_OBSERVED"
CLAIMED_PASS = "LOCAL_TEST_CLAIMED_PEER_STOP_OBSERVED"


def _assign(kernel,run,task,peer,key,version):
    contract={"goal":"Local fixture","scope":"Synthetic launch only","output":"Receipt"}
    for index,operation,body in (
        (0,"AddTask",{"taskId":task,"contract":contract,"criteria":["Stay isolated"]}),
        (1,"Assign",{"taskId":task,"peer":peer,"reviewer":"reviewer","worktree":key}),
    ):
        actor=Principal("lead-"+run,frozenset({operation+"@run/"+run}))
        kernel.command(actor,run,operation,{"key":key+"-"+operation,"version":version+index,
                                          "generation":1,"payload":body})


def inspect_peer_stop(call,directory,temp,env,_repository=None,*,python=None,claimed=False):
    data=temp/"primary"/"profile"/"dreaming-slp-runtime-v1"
    phase="SETUP"
    try:
        runs=[]
        for _ in range(2):
            run=_result(call("dreaming.create",{"objective":"Synthetic scoped Stop"}),"dreaming.create")
            if (not isinstance(run,str) or not _RUN.fullmatch(run) or run in runs or
                    _result(call("dreaming.ackCreate",{"run":run}),"dreaming.ackCreate") is not True):
                return "PEER_STOP_FIXTURE_RUN_UNCONFIRMED"
            runs.append(run)
        left,right=runs
        store=Store(data/"dreaming-slp.sqlite",initialize=False)
        kernel=Kernel(store)
        _assign(kernel,left,TASK,"left-peer","target-box",1)
        _assign(kernel,left,NEIGHBOR,"sibling-peer","sibling-box",3)
        _assign(kernel,right,TASK,"right-peer","other-box",1)
        if claimed:
            phase="CLAIM"
            dispatcher=Principal("fixture-dispatcher",frozenset({"dispatch@run/"+left}))
            effects=Effects(store)
            claim=effects.claim(dispatcher,"run/"+left,kinds=("launch",))
            if claim is None or claim.payload.get("taskId")!=TASK or claim.payload.get("peer")!="left-peer":
                return "PEER_STOP_SYNTHETIC_CLAIM_UNCONFIRMED"
        def snapshot(run):
            return _owner_snapshot(directory,data,env,run,python=python)
        phase="PREFLIGHT"
        before,other=snapshot(left),snapshot(right)
        selected={"run":left,"taskId":TASK,"peer":"left-peer","attempt":1,
                  "generation":before["generation"],"storeInstance":before["storeInstance"]}
        for bad in ({**selected,"attempt":2},{**selected,"run":right}):
            if not worker_denied(call(ACTION,bad),ACTION,"STALE_PEER_TARGET"):
                return "PEER_STOP_STALE_NOT_DENIED"
        if snapshot(left)!=before or snapshot(right)!=other:
            return "PEER_STOP_DENIAL_CHANGED_STATE"
        phase="REQUEST"
        result={"status":"STOPPING"} if claimed else {"status":"STOPPED","proof":"UNSENT_LAUNCH"}
        if _result(call(ACTION,selected),ACTION)!={**result,"taskId":TASK,"peer":"left-peer","attempt":1}:
            return "PEER_STOP_CLAIM_NOT_UNCERTAIN" if claimed else "PEER_STOP_UNSENT_PROOF_UNCONFIRMED"
        phase="READBACK"
        after=snapshot(left)
        state={**before["state"],"tasks":{**before["state"]["tasks"]}}
        target=state["tasks"][TASK]
        if state["stopped"] is not False or target["status"]!="ASSIGNED":
            return "PEER_STOP_FIXTURE_STATE_UNCONFIRMED"
        state["tasks"][TASK]={**target,"stateBeforeStop":"ASSIGNED",**result}
        if not claimed:
            state["tasks"][TASK]["stopProof"]=state["tasks"][TASK].pop("proof")
        if after!={**before,"state":state,"sequence":before["sequence"]+1} or snapshot(right)!=other:
            return "PEER_STOP_CROSSED_SCOPE"
        phase="REPLAY"
        if _result(call(ACTION,selected),ACTION)!=result or snapshot(left)!=after or snapshot(right)!=other:
            return "PEER_STOP_REPLAY_CHANGED_STATE"
        phase="RECONCILIATION"
        if claimed:
            try:
                effects.confirm(dispatcher,claim,"applied")
            except Rejected as error:
                if str(error)!="NEEDS_RECONCILIATION":
                    return "PEER_STOP_LATE_ACK_WRONG_DENIAL"
            else:
                return "PEER_STOP_LATE_ACK_ACCEPTED"
        with store.read_snapshot() as db:
            rows=db.execute("SELECT stream,json_extract(body,'$.taskId') AS task,state,json_extract(body,'$.kind') "
                            "FROM effects WHERE stream IN (?,?) AND json_extract(body,'$.kind') IN ('launch','stop-peer')",
                            ("run/"+left,"run/"+right)).fetchall()
        expected=[("run/"+left,TASK,"uncertain" if claimed else "fenced","launch"),
                  ("run/"+left,NEIGHBOR,"pending","launch"),("run/"+right,TASK,"pending","launch")]
        if claimed:
            expected.append(("run/"+left,TASK,"pending","stop-peer"))
        if sorted(map(tuple,rows)) != sorted(expected):
            return "PEER_STOP_EFFECT_CROSSED_SCOPE"
        return CLAIMED_PASS if claimed else PASS
    except (OSError,ValueError,TypeError,KeyError,AttributeError,Rejected,subprocess.SubprocessError):
        return "PEER_STOP_"+phase+"_FAILED"
