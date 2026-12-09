"""Observe idle/active/idle through a scoped Supervisor and real Codex fixture."""
import argparse
import json
from pathlib import Path
import re
from queue import Empty, Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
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


def native_read(rpc, workspace, scope, *, held_turn=False):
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

    return native


def read_activity(dispatcher, rpc, workspace, scope, *, held_turn=False):
    native = native_read(rpc, workspace, scope, held_turn=held_turn)
    supervisor = Principal("supervisor",frozenset({"SupervisorOverview@run/"+RUN}))
    return dispatcher.native.supervisor_activity(supervisor,host_principal(),RUN,TASK,native)["nativeActivity"]


def read_worker_activity(dispatcher, rpc, workspace, scope, env, *, held_turn=False):
    """Use the real worker route while holding the trusted observer outside the panel."""
    owner = Principal("human", frozenset({"read@run/"+RUN}))
    store = dispatcher.store
    snapshot = store.snapshot(owner, "run/"+RUN, include_instance=True, owner_only=True)
    request = {"run":RUN, "taskId":TASK, "peer":PEER, "attempt":1,
               **{key:snapshot[key] for key in ("sequence","generation","storeInstance")}}
    native = native_read(rpc, workspace, scope, held_turn=held_turn)
    root = Path(__file__).resolve().parents[1]
    script = root/"scripts"/"probe_codex_peer_worker.mjs"
    with subprocess.Popen(["node",str(script),sys.executable,str(store.path.parent)],
                          cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8") as worker:
        frames = Queue(maxsize=2)

        def read():
            for _ in range(2):
                frames.put(worker.stdout.readline(4097))

        reader = Thread(target=read, daemon=True)
        reader.start()

        def send(frame):
            worker.stdin.write(json.dumps(frame)+"\n")
            worker.stdin.flush()

        def receive():
            line = frames.get(timeout=9)
            if not line or len(line) > 4096:
                raise FixtureBlocked("worker_protocol")
            return json.loads(line)

        try:
            send(request)
            if receive() != {"request":request}:
                raise FixtureBlocked("worker_scope")
            observation = dispatcher.native.owner_activity(
                owner, RUN, {key:value for key,value in request.items() if key!="run"},
                host=(host_principal(),native))
            send({"observation":observation})
            frame = receive()
            if worker.wait(timeout=4) != 0 or frame != {"reply":observation}:
                raise FixtureBlocked("worker_readback")
        except Empty:
            raise FixtureBlocked("worker_timeout") from None
        finally:
            if worker.poll() is None:
                worker.kill()
            worker.wait()
            reader.join(2)
    return observation["nativeActivity"]


def confirm_activity(dispatcher, rpc, workspace, scope, *, held_turn=False, worker_env=None):
    expected = ("running","reported_active") if held_turn else ("idle","reported_none")
    deadline = time.monotonic()+8
    while time.monotonic() < deadline:
        row = read_activity(dispatcher,rpc,workspace,scope,held_turn=held_turn)
        if row == {"status":expected[0],"activeTurn":expected[1],
                   "source":"TRUSTED_HOST_OBSERVATION","stopProof":"NOT_TESTED"}:
            if worker_env is not None:
                return read_worker_activity(dispatcher,rpc,workspace,scope,worker_env,held_turn=held_turn) == row
            return True
        time.sleep(.15)
    return False


def exercise(executable, signature, root, env, workspace, server, report):
    store = Store(root/"dreaming-slp.sqlite")
    prepare(store, owner="human")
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
        if not confirm_activity(dispatcher,rpc,workspace,scope,worker_env=env):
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
            if not confirm_activity(dispatcher,rpc,workspace,scope,held_turn=True,worker_env=env):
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
        if not confirm_activity(dispatcher,rpc,workspace,scope,worker_env=env):
            return False
    report["stage"] = "fixture-receipts"
    return server.fixture_calls == 1 and not server.fixture_rejected


def inspect(executable, sha):
    report = {"classification":"CODEX_PEER_ACTIVITY_UNCONFIRMED","stage":"executable-pin",
              "providerAuth":"NOT_TESTED","model":"LOOPBACK_FIXTURE_ONLY","orcaGui":"NOT_RUN",
              "orcaWorkerRoute":"NOT_CONFIRMED",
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
            "observedStages":["idle","running","idle"],"fixtureTurns":1,"supervisorScoped":True,
            "orcaWorkerRoute":"TRUSTED_OBSERVER_FIXTURE_ONLY","packagedObserver":"NOT_CONFIGURED"}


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
