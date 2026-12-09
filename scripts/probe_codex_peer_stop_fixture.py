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
from dreaming_slp.native_probe import ProbeError, _pinned_binary
from dreaming_slp.runbox import Runbox, RunboxError
from dreaming_slp.store import Principal, Rejected, Store
from scripts.probe_codex_cold_fixture import (
    FIXTURE_INPUTS, FixtureBlocked, configure, loopback, observe, result, scope_from, session,
)
from scripts.probe_codex_peer_review_fixture import ADAPTER, BOX, HOST, PEER, RUN, TASK, host_principal, prepare, send, worktree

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


def stop_exact_peer(target, effect, generation, rpc, workspace, scope, turn_id, close_application):
    if (target.run,target.task,target.peer,target.worktree,target.thread,target.attempt,
        target.host,target.adapter,target.provider,target.agent) != (
            RUN,TASK,PEER,BOX,scope["thread_id"],1,HOST,ADAPTER,"codex",PEER):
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


def exercise(exe, digest, root, report):
    store = Store(root/"dreaming-slp.sqlite")
    prepare(store,owner="human")
    task_b, peer_b, box_b = SIBLING
    send(store,"lead","AddTask",{"taskId":task_b,"criteria":["check"],
                                "contract":{"goal":"fixture","scope":"local","output":"fixture"}})
    send(store,"lead","Assign",{"taskId":task_b,"peer":peer_b,"reviewer":"reviewer","worktree":box_b})
    dispatcher = Dispatcher(store)
    host = host_principal()
    host = Principal(host.subject,host.grants | {"native.stop@run/"+RUN,"ConfirmPeerStop@run/"+RUN})
    with loopback() as model_a, loopback() as model_b, ExitStack() as sibling, ExitStack() as primary:
        arrived_a, release_a, arrived_b, release_b = Event(),Event(),Event(),Event()
        model_a.first_reply_gate = (arrived_a,release_a)
        model_a.drop_released_fixture = True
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
        binds = {TASK:(PEER,BOX,rpc_a,path_a),task_b:(peer_b,box_b,rpc_b,path_b)}
        scopes = {}

        def launch(req):
            task = req["taskId"]
            peer, box, rpc, path = binds[task]
            if (req["operation"],req["run"],req["peer"],req["worktree"],req["attempt"]) != (
                    "launch",RUN,peer,box,1) or task in scopes:
                raise FixtureBlocked("launch_target")
            scopes[task] = scope_from(result(rpc,"thread/start",{
                "cwd":str(path),"ephemeral":False,"sandbox":"read-only","approvalPolicy":"never"}),path)
            return NativeLaunch(req["effectId"],peer,box,"codex",scopes[task]["thread_id"],True,HOST,ADAPTER,peer)

        try:
            report["stage"] = "two-peer-bindings"
            for _ in binds:
                if dispatcher.launch_once(host,RUN,launch)["status"]!="applied":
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
            if stop_peer_route(store,env_a,TASK,PEER).get("status")!="STOPPING":
                return False
            before = store.snapshot(host,"run/"+RUN)["state"]["tasks"][task_b]
            report["stage"] = "target-interrupt-and-process-exit"
            def stop(target,effect,generation):
                return stop_exact_peer(target,effect,generation,rpc_a,path_a,a,turn_a,primary.close)
            if dispatcher.stop_registered_peer_once(host,RUN,stop)["status"]!="applied":
                return False
            report["stage"] = "sibling-remains-active"
            state = store.snapshot(host,"run/"+RUN)["state"]
            if (state["tasks"][TASK]["status"]!="STOPPED" or state["tasks"][task_b]!=before or state["stopped"]
                    or not match_phase(rpc_b,path_b,b,"active")):
                return False
            report["stage"] = "sibling-completes-original-turn"
            release_b.set()
            if not until(lambda: observe(rpc_b,path_b,b,turn_b),10):
                return False
            report["stage"] = "repeat-stop-no-op"
            if (stop_peer_route(store,env_b,TASK,PEER).get("status")!="STOPPED"
                    or dispatcher.stop_registered_peer_once(host,RUN,lambda *_: None)["status"]!="idle"):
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
