"""Interrupt one pinned Codex fixture Peer without interrupting its running sibling."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time

from dreaming_slp.dispatch import Dispatcher, NativeLaunch, NativeTargetStop
from dreaming_slp.kernel import Kernel
from dreaming_slp.native_probe import ProbeError, _pinned_binary
from dreaming_slp.runbox import Runbox, RunboxError
from dreaming_slp.store import Principal, Rejected, Store
from scripts.probe_codex_cold_fixture import (
    FIXTURE_INPUTS, FixtureBlocked, configure, loopback, observe, result, scope_from, session,
)
from scripts.probe_codex_peer_review_fixture import ADAPTER, BOX, HOST, PEER, RUN, TASK, host_principal, prepare, worktree

SIBLING = ("fixture-other-task", "fixture-other-peer", "fixture-other-box")


def start_turn(rpc, scope):
    payload = result(rpc, "turn/start", {"threadId":scope["thread_id"], "input":[
        {"type":"text", "text":FIXTURE_INPUTS[0], "text_elements":[]}]})
    row = payload.get("turn")
    turn_id = row.get("id") if type(row) is dict else None
    if type(turn_id) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}",turn_id):
        raise FixtureBlocked("turn_identity")
    return turn_id


def thread(rpc, workspace, scope, *, turns):
    row = result(rpc,"thread/read",{"threadId":scope["thread_id"],"includeTurns":turns})
    if scope_from(row,workspace) != scope:
        raise FixtureBlocked("thread_identity")
    return row["thread"]


def match_phase(rpc, workspace, scope, phase):
    row = thread(rpc,workspace,scope,turns=False).get("status")
    return type(row) is dict and row.get("type")==phase


def interrupted(rpc, workspace, scope, turn_id):
    row = thread(rpc,workspace,scope,turns=True)
    turns, status = row.get("turns"), row.get("status")
    if type(turns) is not list or type(status) is not dict or status.get("type")!="idle":
        return False
    matching = [item for item in turns if type(item) is dict and item.get("id")==turn_id]
    return len(matching)==1 and matching[0].get("status")=="interrupted"


def until(predicate, seconds):
    deadline = time.monotonic()+seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(.15)
    return False


def stop_peer_route(store, env, task, peer):
    owner = Principal("human",frozenset({"read@run/"+RUN}))
    row = store.snapshot(owner,"run/"+RUN,include_instance=True,owner_only=True)
    request = {"run":RUN,"taskId":task,"peer":peer,"attempt":1,
               "generation":row["generation"],"storeInstance":row["storeInstance"]}
    source = Path(__file__).resolve().parents[1]
    reply = subprocess.run(["node",str(source/"scripts"/"probe_codex_peer_worker.mjs"),sys.executable,
                            str(store.path.parent),"stop"],cwd=source,env=env,input=json.dumps(request)+"\n",
                           capture_output=True,encoding="utf-8",timeout=10,check=True)
    frame = json.loads(reply.stdout)
    receipt = frame.get("reply") if type(frame) is dict else None
    if type(receipt) is not dict:
        raise FixtureBlocked("stop_route")
    return receipt


def stop_exact_peer(target, effect, generation, rpc, workspace, scope, turn_id, close_application, *, run=RUN):
    if (target.run,target.task,target.peer,target.worktree,target.thread,target.attempt,
        target.host,target.adapter,target.provider,target.agent) != (
            run,TASK,PEER,BOX,scope["thread_id"],1,HOST,ADAPTER,"codex",PEER):
        raise FixtureBlocked("stop_target")
    if not match_phase(rpc,workspace,scope,"active"):
        raise FixtureBlocked("stop_target_not_active")
    result(rpc,"turn/interrupt",{"threadId":target.thread,"turnId":turn_id})
    if not until(lambda: interrupted(rpc,workspace,scope,turn_id),7):
        raise FixtureBlocked("interruption_not_proven")
    # An ACK or idle status alone does not prove a Peer was stopped. This
    # only owns a dedicated disposable App Server; require graceful exit.
    close_application()
    return NativeTargetStop(effect,generation,target,True)


def exercise(exe, digest, root, report, *, installed=None):
    runner, neighbor, request_stop, read_stopped = RUN, RUN, None, None
    if installed is None:
        store = Store(root/"dreaming-slp.sqlite")
        prepare(store,owner="human")
    else:
        store, runner, neighbor, request_stop, read_stopped = installed
        if runner == neighbor:
            raise FixtureBlocked("run_identity")
    task_b, peer_b, box_b = SIBLING
    host = host_principal()
    run_grants = {grant.split("@",1)[0] for grant in host.grants if grant.endswith("@run/"+RUN)}
    grants = {f"{action}@run/{run}" for run in (runner,neighbor)
              for action in run_grants | {"native.stop","ConfirmPeerStop"}}
    host = Principal(host.subject,frozenset(grants | {"native.host@host/"+HOST}))
    dispatcher = Dispatcher(store)

    def assign(run, task, peer, box):
        for action, payload in (
            ("AddTask",{"taskId":task,"criteria":["check"],
                        "contract":{"goal":"fixture","scope":"local","output":"fixture"}}),
            ("Assign",{"taskId":task,"peer":peer,"reviewer":"reviewer","worktree":box}),
        ):
            snap = store.snapshot(host,"run/"+run)
            lead = Principal(snap["state"]["lead"],frozenset({action+"@run/"+run}))
            Kernel(store).command(lead,run,action,{"key":str(snap["sequence"]),"version":snap["sequence"],
                                                 "generation":snap["generation"],"payload":payload})

    if installed is not None:
        for run in (runner,neighbor):
            snap = store.snapshot(host,"run/"+run)
            if (snap["sequence"]!=1 or snap["generation"]!=1 or snap["state"]["createdBy"]!="human" or
                    snap["state"]["tasks"] or snap["state"]["stopped"] or snap["state"]["completed"]):
                raise FixtureBlocked("installed_run_baseline")
        assign(runner,TASK,PEER,BOX)
    assign(neighbor,task_b,peer_b,box_b)
    with loopback() as model_a, loopback() as model_b, ExitStack() as sibling, ExitStack() as primary:
        arrived_a, release_a, arrived_b, release_b = Event(),Event(),Event(),Event()
        model_a.first_reply_gate = (arrived_a,release_a)
        model_a.drop_released_fixture = True
        if installed is not None:
            model_a.fixture_gate_timeout = model_b.fixture_gate_timeout = 150
        model_b.first_reply_gate = (arrived_b,release_b)
        root_a, root_b = root/"a", root/"b"
        root_a.mkdir()
        root_b.mkdir()
        env_a, env_b = configure(root_a,model_a.server_address[1]),configure(root_b,model_b.server_address[1])
        path_a, base, git = worktree(root_a,env_a)
        path_b = Runbox(root_a/"repo",root_a/"worktrees").allocate(box_b,base)
        report["stage"] = "fixture-app-servers"
        rpc_a = primary.enter_context(session(exe,digest,root_a,env_a,workspace=path_a))
        rpc_b = sibling.enter_context(session(exe,digest,root_b,env_b,workspace=path_b))
        binds = {TASK:(runner,PEER,BOX,rpc_a,path_a),task_b:(neighbor,peer_b,box_b,rpc_b,path_b)}
        scopes = {}

        def launch(req):
            task = req["taskId"]
            run, peer, box, rpc, path = binds[task]
            if (req["operation"],req["run"],req["peer"],req["worktree"],req["attempt"]) != (
                    "launch",run,peer,box,1) or task in scopes:
                raise FixtureBlocked("launch_target")
            scopes[task] = scope_from(result(rpc,"thread/start",{
                "cwd":str(path),"ephemeral":False,"sandbox":"read-only","approvalPolicy":"never"}),path)
            return NativeLaunch(req["effectId"],peer,box,"codex",scopes[task]["thread_id"],True,HOST,ADAPTER,peer)

        try:
            report["stage"] = "two-peer-bindings"
            for run in (runner,neighbor):
                if dispatcher.launch_once(host,run,launch)["status"]!="applied":
                    return False
            a, b = scopes[TASK], scopes[task_b]
            if a["thread_id"]==b["thread_id"] or path_a==path_b:
                return False
            report["stage"] = "both-turns-active"
            turn_a, turn_b = start_turn(rpc_a,a),start_turn(rpc_b,b)
            if not arrived_a.wait(6) or not arrived_b.wait(6):
                return False
            if not match_phase(rpc_a,path_a,a,"active") or not match_phase(rpc_b,path_b,b,"active"):
                return False
            report["stage"] = "owner-stop-intent"
            target_before = store.snapshot(host,"run/"+runner)
            neighbor_before = store.snapshot(host,"run/"+neighbor)
            if request_stop is None:
                if stop_peer_route(store,env_a,TASK,PEER).get("status")!="STOPPING":
                    return False
            elif not request_stop():
                return False
            requested = store.snapshot(host,"run/"+runner)
            if (requested["sequence"]!=target_before["sequence"]+1 or requested["generation"]!=target_before["generation"]
                    or requested["state"]["tasks"][TASK]["status"]!="STOPPING" or requested["state"]["stopped"]):
                return False
            report["stage"] = "target-interrupt-and-process-exit"
            def stop(target,effect,generation):
                return stop_exact_peer(target,effect,generation,rpc_a,path_a,a,turn_a,primary.close,run=runner)
            if dispatcher.stop_registered_peer_once(host,runner,stop)["status"]!="applied":
                return False
            report["stage"] = "sibling-remains-active"
            state = store.snapshot(host,"run/"+runner)["state"]
            sibling_now = store.snapshot(host,"run/"+neighbor)
            sibling_unchanged = (sibling_now==neighbor_before if neighbor!=runner else
                                 sibling_now["state"]["tasks"][task_b]==neighbor_before["state"]["tasks"][task_b])
            if (state["tasks"][TASK]["status"]!="STOPPED" or not sibling_unchanged or state["stopped"]
                    or not match_phase(rpc_b,path_b,b,"active")):
                return False
            report["stage"] = "sibling-completes-original-turn"
            release_b.set()
            if not until(lambda: observe(rpc_b,path_b,b,turn_b),10):
                return False
            report["stage"] = "repeat-stop-no-op"
            if read_stopped is None:
                if stop_peer_route(store,env_b,TASK,PEER).get("status")!="STOPPED":
                    return False
            elif not read_stopped():
                return False
            if dispatcher.stop_registered_peer_once(host,runner,lambda *_: None)["status"]!="idle":
                return False
        finally:
            release_a.set()
            release_b.set()
        report["stage"] = "fixture-receipts"
        return (git("rev-parse","HEAD")==base and not git("status","--porcelain") and
                all(m.fixture_calls==1 and not m.fixture_rejected for m in (model_a,model_b)))


def inspect(executable, sha):
    report = {"classification":"CODEX_SCOPED_PEER_STOP_UNCONFIRMED","stage":"executable-pin",
              "model":"LOOPBACK_FIXTURE_ONLY","providerAuth":"NOT_TESTED","orcaGui":"NOT_RUN",
              "installedAcceptance":"NOT_RUN","packagedStopAdapter":"NOT_CONFIGURED"}
    path = Path(executable)
    if not path.is_absolute() or type(sha) is not str or not re.fullmatch(r"[a-f0-9]{64}",sha):
        return report
    pin, digest = _pinned_binary(path,sha)
    if pin != "matched":
        return report
    report["stage"] = "private-fixture"
    try:
        with TemporaryDirectory(prefix="dslp-codex-stop-") as directory:
            if not exercise(path,digest,Path(directory).resolve(strict=True),report):
                return report
    except (OSError, ValueError, ProbeError, FixtureBlocked, Rejected, RunboxError, subprocess.SubprocessError):
        return report
    return {**report,"classification":"CODEX_SCOPED_PEER_STOP_LOOPBACK_ONLY","stage":"verified",
            "targetTurn":"INTERRUPTED","targetProcess":"EXITED_GRACEFULLY","siblingTurn":"COMPLETED_UNINTERRUPTED",
            "orcaWorkerStopRoute":"DURABLE_INTENT_OBSERVED","secondStop":"NO_NATIVE_EFFECT"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    parser.add_argument("--sha256",required=True)
    args = parser.parse_args()
    report = inspect(args.executable,args.sha256)
    print(json.dumps(report,sort_keys=True))
    return 0 if report["classification"]=="CODEX_SCOPED_PEER_STOP_LOOPBACK_ONLY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
