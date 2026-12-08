"""Observe one unsent launch fenced through the actual Orca Stop Peer route."""
import subprocess

from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store

from .probe_orca_run_snapshot import _owner_snapshot,_result,_RUN,worker_denied

ACTION = "dreaming.stopPeer"
TASK = "fixture-target"
NEIGHBOR = "fixture-neighbor"
PASS = "LOCAL_TEST_UNSENT_PEER_STOP_OBSERVED"


def _assign(kernel,run,task,peer,key,version):
    contract={"goal":"Local fixture","scope":"Unsent launch only","output":"Receipt"}
    for index,operation,body in (
        (0,"AddTask",{"taskId":task,"contract":contract,"criteria":["Stay isolated"]}),
        (1,"Assign",{"taskId":task,"peer":peer,"reviewer":"reviewer","worktree":key}),
    ):
        actor=Principal("lead-"+run,frozenset({operation+"@run/"+run}))
        kernel.command(actor,run,operation,{"key":key+"-"+operation,"version":version+index,
                                          "generation":1,"payload":body})


def inspect_peer_stop(call,directory,temp,env,_repository=None,*,python=None):
    data=temp/"primary"/"profile"/"dreaming-slp-runtime-v1"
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
        def snapshot(run):
            return _owner_snapshot(directory,data,env,run,python=python)
        before,other=snapshot(left),snapshot(right)
        selected={"run":left,"taskId":TASK,"peer":"left-peer","attempt":1,
                  "generation":before["generation"],"storeInstance":before["storeInstance"]}
        for bad in ({**selected,"attempt":2},{**selected,"run":right}):
            if not worker_denied(call(ACTION,bad),ACTION,"STALE_PEER_TARGET"):
                return "PEER_STOP_STALE_NOT_DENIED"
        if snapshot(left)!=before or snapshot(right)!=other:
            return "PEER_STOP_DENIAL_CHANGED_STATE"
        result={"status":"STOPPED","proof":"UNSENT_LAUNCH"}
        if _result(call(ACTION,selected),ACTION)!={**result,"taskId":TASK,"peer":"left-peer","attempt":1}:
            return "PEER_STOP_UNSENT_PROOF_UNCONFIRMED"
        after=snapshot(left)
        state={**before["state"],"tasks":{**before["state"]["tasks"]}}
        target=state["tasks"][TASK]
        if state["stopped"] is not False or target["status"]!="ASSIGNED":
            return "PEER_STOP_FIXTURE_STATE_UNCONFIRMED"
        state["tasks"][TASK]={**target,"status":"STOPPED","stateBeforeStop":"ASSIGNED","stopProof":"UNSENT_LAUNCH"}
        if after!={**before,"state":state,"sequence":before["sequence"]+1} or snapshot(right)!=other:
            return "PEER_STOP_CROSSED_SCOPE"
        if _result(call(ACTION,selected),ACTION)!=result or snapshot(left)!=after or snapshot(right)!=other:
            return "PEER_STOP_REPLAY_CHANGED_STATE"
        with store.read_snapshot() as db:
            rows=db.execute("SELECT stream,json_extract(body,'$.taskId') AS task,state "
                            "FROM effects WHERE stream IN (?,?) AND json_extract(body,'$.kind')='launch'",
                            ("run/"+left,"run/"+right)).fetchall()
        if sorted(map(tuple,rows)) != sorted((("run/"+left,TASK,"fenced"),("run/"+left,NEIGHBOR,"pending"),
                                             ("run/"+right,TASK,"pending"))):
            return "PEER_STOP_EFFECT_CROSSED_SCOPE"
        return PASS
    except (OSError,ValueError,TypeError,KeyError,AttributeError,Rejected,subprocess.SubprocessError):
        return "PEER_STOP_PROBE_FAILED"
