"""Exercise selection across the actual Orca worker restart and a fixture store fence."""
import subprocess

from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store

from .probe_orca_dev_worker import KEY,_ok,_rpc
from .probe_orca_run_snapshot import _bridge_read,_owner_snapshot,_result,_RUN,worker_denied

PASS = "LOCAL_TEST_REOPEN_RUN_OBSERVED"
LAST = "dreaming.lastOpenRun"
REMEMBER = "dreaming.rememberOpenRun"
SNAPSHOT = "dreaming.snapshot"
EVENTS = "dreaming.events"
GOAL = "dreaming.goalStatus"


def restart_worker(cli,env):
    dto=_ok(_rpc(cli,env,"plugin","restart",KEY))
    plugin=dto.get("plugin") or {}
    return (dto.get("pluginKey")==KEY and plugin.get("pluginKey")==KEY and
            plugin.get("isDev") is True and plugin.get("hasWorker") is True)


def inspect_reopen(call,directory,temp,env,_repository=None,*,restart,python=None,local_schedule=False):
    phase="SETUP"
    data=temp/"primary"/"profile"/"dreaming-slp-runtime-v1"
    try:
        if _result(call(LAST,{}),LAST) is not None:
            return "REOPEN_PROFILE_NOT_EMPTY"
        def create(objective):
            run=_result(call("dreaming.create",{"objective":objective}),"dreaming.create")
            if (not isinstance(run,str) or not _RUN.fullmatch(run) or
                    _result(call("dreaming.ackCreate",{"run":run}),"dreaming.ackCreate") is not True):
                raise ValueError("Unconfirmed fixture Run")
            return run
        a,b=create("Synthetic Run A"),create("Synthetic Run B")
        if a==b:
            return "REOPEN_RUNS_NOT_DISTINCT"
        def own(run):
            return _owner_snapshot(directory,data,env,run,python=python)
        first,second=own(a),own(b)
        def selection(s):
            return {"run":s["stream"].removeprefix("run/"),"storeInstance":s["storeInstance"]}
        first_selection,remembered=selection(first),selection(second)
        if any(_result(call(REMEMBER,x),REMEMBER)!=x for x in (first_selection,remembered)):
            return "REOPEN_SELECTION_WRITE_UNCONFIRMED"
        phase="RESTART"
        if restart() is not True:
            return "REOPEN_RESTART_UNCONFIRMED"
        phase="READBACK"
        if (_result(call(LAST,{}),LAST)!=remembered or
                _result(call(SNAPSHOT,remembered),SNAPSHOT)!=second or own(a)!=first or own(b)!=second):
            return "REOPEN_AFTER_RESTART_DIVERGED"
        store=Store(data/"dreaming-slp.sqlite",initialize=False)
        phase="GOAL_STATUS"
        def goal_scope(s):
            return {**selection(s),**{key:s[key] for key in ("sequence","generation")}}
        def scoped_goal(s,status,pending):
            scope=goal_scope(s)
            run=scope.pop("run")
            direct=_bridge_read(directory,data,env,run,"human","read","OwnerGoalStatus",scope,python=python)
            observed=_result(call(GOAL,{**scope,"run":run}),GOAL)
            return (direct=={"ok":True,"result":observed} and
                    all(observed.get(key)==value for key,value in {**scope,"run":run,"status":status,
                        "pendingLeadRequests":pending,"taskCount":0,"acceptedTaskCount":0,
                        "gates":[{"id":"integration","status":"NOT_VERIFIED"}]}.items()))
        if not all(scoped_goal(s,"WAITING_TASKS",0) for s in (first,second)):
            return "REOPEN_GOAL_BASELINE_DIVERGED"
        # Seed just one durable request, without a Lead or provider process.
        before_request=second
        Kernel(store).command(Principal("human",frozenset({"RequestTask@run/"+b})),b,"RequestTask",{
            "key":"goal-fixture-request","generation":1,"version":1,"payload":{"requestId":"fixture-request",
                "goal":"Synthetic task","scope":"Fixture only","output":"Receipt","criteria":["Read back"],"paths":[]}})
        second=own(b)
        if (second["sequence"]!=2 or not worker_denied(call(GOAL,goal_scope(before_request)),GOAL,"STALE_GOAL_STATUS")
                or not scoped_goal(second,"WAITING_LEAD_REQUESTS",1) or not scoped_goal(first,"WAITING_TASKS",0)
                or own(a)!=first or own(b)!=second):
            return "REOPEN_GOAL_PROGRESS_DIVERGED"
        phase="STORE_FENCE"
        store.rotate_restored_instance(Principal("fixture-restorer",frozenset({"checkpoint.restore@system"})))
        # The old hint is not authority to resume a Run against a replacement store.
        if _result(call(LAST,{}),LAST)!=remembered or any(
            not worker_denied(call(action,old),action,"STORE_INSTANCE_CHANGED") for action,old in
            ((SNAPSHOT,remembered),(REMEMBER,remembered),(EVENTS,{**remembered,"after":0}),(GOAL,goal_scope(second)))
        ):
            return "REOPEN_STALE_SELECTION_NOT_FENCED"
        phase="RESELECT"
        observed=_result(call(SNAPSHOT,{"run":b}),SNAPSHOT)
        fresh=selection(observed)
        if (fresh["storeInstance"]==remembered["storeInstance"] or
                observed!={**second,"storeInstance":fresh["storeInstance"]} or own(b)!=observed or
                _result(call(REMEMBER,fresh),REMEMBER)!=fresh or _result(call(LAST,{}),LAST)!=fresh or
                _result(call(EVENTS,{**fresh,"after":0}),EVENTS)!=
                [{"type":"CreateRun","generation":1,"sequence":1},{"type":"RequestTask","generation":1,"sequence":2}] or
                not scoped_goal(observed,"WAITING_LEAD_REQUESTS",1) or
                own(a)!={**first,"storeInstance":fresh["storeInstance"]} or own(b)!=observed):
            return "REOPEN_RESELECTION_DIVERGED"
        if local_schedule:
            from .probe_orca_schedule import PASS as SCHEDULE_PASS, inspect_schedule
            outcome=inspect_schedule(call,directory,data,env,python=python)
            if outcome!=SCHEDULE_PASS:
                return outcome
        return PASS
    except (OSError,ValueError,TypeError,KeyError,AttributeError,Rejected,subprocess.SubprocessError):
        return "REOPEN_"+phase+"_FAILED"
