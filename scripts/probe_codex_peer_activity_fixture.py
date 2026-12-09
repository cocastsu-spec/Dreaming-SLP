"""Observe idle/active/idle through a scoped Supervisor and real Codex fixture."""
import argparse
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
import time

from dreaming_slp.dispatch import Dispatcher, NativeLaunch
from dreaming_slp.native_probe import ProbeError, _pinned_binary
from dreaming_slp.native_registry import NativeActivity
from dreaming_slp.runbox import RunboxError
from dreaming_slp.store import Principal, Rejected, Store
from scripts.probe_codex_cold_fixture import (
    FIXTURE_INPUTS, FixtureBlocked, configure, loopback, observe, result, scope_from, session,
)
from scripts.probe_codex_peer_review_fixture import ADAPTER, BOX, HOST, PEER, RUN, TASK, host_principal, prepare, worktree


def read_activity(dispatcher, rpc, workspace, scope, *, held_turn=False):
    def native(target):
        if (target.run,target.task,target.peer,target.worktree,target.thread) != (RUN,TASK,PEER,BOX,scope["thread_id"]):
            raise FixtureBlocked("wrong_scoped_target")
        observed = result(rpc, "thread/read", {"threadId":target.thread,"includeTurns":False})
        if scope_from(observed,workspace) != scope:
            raise FixtureBlocked("wrong_runtime_identity")
        status = observed["thread"].get("status")
        phase = status.get("type") if type(status) is dict else None
        if phase == "active" and held_turn:
            return NativeActivity(target,"running","reported_active")
        if phase == "idle" and not held_turn:
            return NativeActivity(target,"idle","reported_none")
        return NativeActivity(target,"unknown","unknown")

    supervisor = Principal("supervisor",frozenset({"SupervisorOverview@run/"+RUN}))
    return dispatcher.native.supervisor_activity(supervisor,host_principal(),RUN,TASK,native)["nativeActivity"]


def confirm_activity(dispatcher, rpc, workspace, scope, *, held_turn=False):
    expected = ("running","reported_active") if held_turn else ("idle","reported_none")
    deadline = time.monotonic()+8
    while time.monotonic() < deadline:
        row = read_activity(dispatcher,rpc,workspace,scope,held_turn=held_turn)
        if row == {"status":expected[0],"activeTurn":expected[1],
                   "source":"TRUSTED_HOST_OBSERVATION","stopProof":"NOT_TESTED"}:
            return True
        time.sleep(.15)
    return False


def exercise(executable, signature, root, env, workspace, server, report):
    store = Store(root/"activity.sqlite")
    prepare(store)
    dispatcher, scope = Dispatcher(store), {}
    arrived, release = Event(), Event()
    server.first_reply_gate = (arrived,release)
    with session(executable,signature,root,env,workspace=workspace) as rpc:
        def start(req):
            nonlocal scope
            if (req["operation"],req["peer"],req["worktree"]) != ("launch",PEER,BOX):
                raise FixtureBlocked("scope")
            scope = scope_from(result(rpc,"thread/start",{"cwd":str(workspace),"ephemeral":False,
                                                            "sandbox":"read-only","approvalPolicy":"never"}),workspace)
            return NativeLaunch(req["effectId"],PEER,BOX,"codex",scope["thread_id"],True,HOST,ADAPTER,PEER)
        report["stage"] = "registered-peer"
        if dispatcher.launch_once(host_principal(),RUN,start)["status"] != "applied":
            return False
        report["stage"] = "initial-idle"
        if not confirm_activity(dispatcher,rpc,workspace,scope):
            return False
        report["stage"] = "held-model-request"
        try:
            payload = result(rpc,"turn/start",{"threadId":scope["thread_id"], "input":[
                {"type":"text","text":FIXTURE_INPUTS[0],"text_elements":[]} ]})
            row = payload.get("turn")
            turn_id = row.get("id") if type(row) is dict else None
            if type(turn_id) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}",turn_id) or not arrived.wait(7):
                return False
            report["stage"] = "active-observation"
            if not confirm_activity(dispatcher,rpc,workspace,scope,held_turn=True):
                return False
        finally:
            release.set()
        report["stage"] = "completed-idle"
        deadline = time.monotonic()+12
        while time.monotonic() < deadline:
            if observe(rpc,workspace,scope,turn_id):
                break
            time.sleep(.2)
        else:
            return False
        if not confirm_activity(dispatcher,rpc,workspace,scope):
            return False
    report["stage"] = "fixture-receipts"
    return server.fixture_calls == 1 and not server.fixture_rejected


def inspect(executable, sha):
    report = {"classification":"CODEX_PEER_ACTIVITY_UNCONFIRMED","stage":"executable-pin",
              "providerAuth":"NOT_TESTED","model":"LOOPBACK_FIXTURE_ONLY","orcaGui":"NOT_RUN",
              "installedAcceptance":"NOT_RUN","stopProof":"NOT_TESTED"}
    path = Path(executable)
    if not path.is_absolute() or type(sha) is not str or not re.fullmatch(r"[a-f0-9]{64}",sha):
        return report
    pin, signature = _pinned_binary(path,sha)
    if pin != "matched":
        return report
    report["stage"] = "private-fixture"
    try:
        with loopback() as server, TemporaryDirectory(prefix="dslp-codex-activity-") as temp:
            root = Path(temp).resolve(strict=True)
            env = configure(root,server.server_address[1])
            workspace, base, git = worktree(root,env)
            if not exercise(path,signature,root,env,workspace,server,report):
                return report
            if git("rev-parse","HEAD") != base or git("status","--porcelain"):
                return report
    except (OSError, ValueError, ProbeError, FixtureBlocked, Rejected, RunboxError, subprocess.SubprocessError):
        return report
    return {**report,"classification":"CODEX_SCOPED_PEER_ACTIVITY_LOOPBACK_ONLY","stage":"verified",
            "observedStages":["idle","running","idle"],"fixtureTurns":1,"supervisorScoped":True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    report = inspect(args.executable,args.sha256)
    print(json.dumps(report,sort_keys=True))
    return 0 if report["classification"] == "CODEX_SCOPED_PEER_ACTIVITY_LOOPBACK_ONLY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
