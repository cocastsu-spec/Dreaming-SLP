"""Run a review correction through Dreaming-SLP and a pinned Codex with fake local model replies."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from dreaming_slp.dispatch import Dispatcher, NativeLaunch
from dreaming_slp.kernel import Kernel
from dreaming_slp.native_probe import ProbeError, _pinned_binary
from dreaming_slp.runbox import Runbox, RunboxError
from dreaming_slp.store import Principal, Rejected, Store, canonical
from scripts.probe_codex_cold_fixture import FixtureBlocked, configure, loopback, observe, result, scope_from, session, turn

RUN, TASK, PEER, BOX = "fixture-run", "fixture-task", "fixture-peer", "fixture-box"
HOST, ADAPTER = "fixture-local", "fixture-stdio"
FIRST, SECOND = "1"*64, "2"*64
FINDING = "one-fixture-correction"


def host_principal():
    return Principal("fixture-host", frozenset({"native.host@host/"+HOST} |
        {action+"@run/"+RUN for action in ("dispatch", "ConfirmNativeBinding", "native.bind", "native.resolve", "read")}))


def snapshot(store):
    return store.snapshot(host_principal(), "run/"+RUN)


def send(store, actor, action, payload, *, create=False):
    sequence = 0 if create else snapshot(store)["sequence"]
    return Kernel(store).command(Principal(actor, frozenset({action+"@run/"+RUN})), RUN, action,
                                 {"version":sequence, "generation":1, "key":str(sequence), "payload":payload})


def prepare(store, *, owner="owner"):
    send(store, owner, "CreateRun", {"lead":"lead", "supervisor":"supervisor", "objective":"local review fixture"},
         create=True)
    send(store, "lead", "AddTask", {"taskId":TASK, "criteria":["check"],
                                    "contract":{"goal":"fixture","scope":"local","output":"fixture"}})
    send(store, "lead", "Assign", {"taskId":TASK, "peer":PEER, "reviewer":"reviewer", "worktree":BOX})


def request_correction(store):
    send(store, PEER, "Handback", {"taskId":TASK,"attempt":1,"digest":FIRST,"evidence":["fixture-first"]})
    send(store, "reviewer", "Review", {"taskId":TASK,"attempt":1,"digest":FIRST,
                                       "checks":{"check":False},"findings":[FINDING]})
    send(store, "lead", "RequestRevision", {"taskId":TASK,"attempt":1,"digest":FIRST})


def finish_correction(store):
    send(store, PEER, "Handback", {"taskId":TASK,"attempt":2,"digest":SECOND,"evidence":["fixture-correction"]})
    send(store, "reviewer", "Review", {"taskId":TASK,"attempt":2,"digest":SECOND,"checks":{"check":True}})
    send(store, "lead", "AcceptTask", {"taskId":TASK,"attempt":2,"digest":SECOND})


def worktree(root, env):
    repo = root/"repo"
    repo.mkdir()
    git_env = {**env, "GIT_CONFIG_NOSYSTEM":"1", "GIT_CONFIG_GLOBAL":str(root/"no-git-global")}

    def git(*args):
        return subprocess.run(["git","-C",str(repo),*args], env=git_env, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=10, check=True).stdout.decode("ascii").strip()

    git("init","-q","--template=")
    (repo/"fixture.txt").write_text("test fixture\n", encoding="utf-8")
    git("add","fixture.txt")
    git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","-c","commit.gpgsign=false",
        "commit","-qm","fixture")
    base = git("rev-parse","HEAD")
    box = Runbox(repo, root/"worktrees")
    path = box.allocate(BOX, base)
    return path, base, git


def execute_review(path, signature, root, env, workspace, report):
    store = Store(root/"dreaming-slp.sqlite")
    prepare(store,owner="human")
    scope, prior = {}, ""
    host = host_principal()
    report["stage"] = "initial-peer-launch"
    with session(path, signature, root, env, workspace=workspace) as rpc:
        def initial(req):
            nonlocal scope, prior
            if (req["operation"],req["run"],req["peer"],req["taskId"],req["worktree"],req["attempt"]) != (
                    "launch",RUN,PEER,TASK,BOX,1):
                raise FixtureBlocked("unexpected_launch")
            scope = scope_from(result(rpc, "thread/start", {"cwd":str(workspace),"ephemeral":False,
                                                             "sandbox":"read-only","approvalPolicy":"never"}), workspace)
            prior = turn(rpc, workspace, scope, 0)
            return NativeLaunch(req["effectId"],PEER,BOX,"codex",scope["thread_id"],True,HOST,ADAPTER,PEER)
        if Dispatcher(store).launch_once(host, RUN, initial)["status"] != "applied":
            return False
        report["stage"] = "review-revision-request"
        request_correction(store)
        report["stage"] = "first-peer-process-exit"

    store = Store(store.path)
    dispatcher = Dispatcher(store)
    report["stage"] = "cold-peer-correction"
    with session(path, signature, root, env, workspace=workspace) as rpc:
        def revise(req):
            previous = req["previousTarget"]
            if (req["operation"],req["run"],req["peer"],req["taskId"],req["worktree"],req["attempt"],req["findings"]) != (
                    "revise",RUN,PEER,TASK,BOX,2,[FINDING]) or previous is None or (
                    previous["thread"],previous["agent"],previous["attempt"],previous["worktree"]) != (
                    scope["thread_id"],PEER,1,BOX):
                raise FixtureBlocked("previous_binding_unconfirmed")
            if not observe(rpc, workspace, scope, prior):
                raise FixtureBlocked("prior_turn_unconfirmed")
            resumed = result(rpc, "thread/resume", {"threadId":scope["thread_id"],"excludeTurns":True})
            if scope_from(resumed, workspace) != scope or turn(rpc, workspace, scope, 1) == prior:
                raise FixtureBlocked("continuation_unconfirmed")
            if not observe(rpc, workspace, scope, prior):
                raise FixtureBlocked("prior_turn_missing")
            return NativeLaunch(req["effectId"],PEER,BOX,"codex",scope["thread_id"],True,HOST,ADAPTER,PEER)
        if dispatcher.launch_once(host,RUN,revise)["status"] != "applied":
            return False
        target = dispatcher.native.target(host,RUN,TASK)
        if (target.peer,target.agent,target.thread,target.worktree,target.attempt) != (PEER,PEER,scope["thread_id"],BOX,2):
            return False
        report["stage"] = "review-correction-acceptance"
        finish_correction(store)
        if snapshot(store)["state"]["tasks"][TASK]["status"] != "ACCEPTED":
            return False
        if dispatcher.launch_once(host,RUN,lambda _req: None)["status"] != "idle":
            return False
        report["stage"] = "second-peer-process-exit"
    return True


def owner_goal(store, env):
    root = Path(__file__).resolve().parents[1]
    worker = root/"scripts"/"probe_codex_peer_worker.mjs"
    owner = Principal("human",frozenset({"read@run/"+RUN}))
    state = store.snapshot(owner,"run/"+RUN,include_instance=True,owner_only=True)
    exact = {"run":RUN,**{k:state[k] for k in ("sequence","generation","storeInstance")}}
    receipt = subprocess.run(["node",str(worker),sys.executable,str(store.path.parent),"goal"],
        cwd=root,env=env,input=canonical(exact)+"\n",capture_output=True,encoding="utf-8",timeout=10,check=True)
    envelope = json.loads(receipt.stdout)
    row = envelope.get("reply") if type(envelope) is dict else None
    if (type(row) is not dict or any(row.get(k)!=v for k,v in exact.items())
            or (row.get("taskCount"),row.get("acceptedTaskCount"),row.get("uncertainEffectCount"))!=(1,1,0)):
        raise FixtureBlocked("goal_scope")
    return row


def verify_and_close(store, env, report):
    """A provider turn and Task acceptance still do not complete a Run."""
    candidate = sha256(canonical({TASK:{"attempt":2,"digest":SECOND}}).encode()).hexdigest()
    proof = {"candidate":candidate,"checks":{"integration":True},"evidence":["fixture-native-history-and-clean-base"]}

    def goal(status, gate):
        row = owner_goal(store,env)
        return row.get("status")==status and row.get("gates")==[{"id":"integration","status":gate}]

    def reject(actor, operation, payload, reason):
        before = snapshot(store)
        try:
            send(store,actor,operation,payload)
        except Rejected as error:
            return str(error)==reason and snapshot(store)==before
        return False

    report["stage"] = "accepted-task-not-completed"
    if (not goal("NEEDS_VERIFICATION","NOT_VERIFIED") or
            not reject("lead","CompleteRun",{"candidate":candidate},"RUN_VERIFICATION_REQUIRED") or
            not reject("lead","VerifyRun",proof,"INDEPENDENT_VERIFIER_REQUIRED") or
            not reject("reviewer","VerifyRun",{**proof,"candidate":"0"*64},"CANDIDATE_MISMATCH")):
        return False
    report["stage"] = "failing-integration-gate"
    send(store,"reviewer","VerifyRun",{**proof,"checks":{"integration":False},"evidence":["fixture-negative-control"]})
    if not goal("VERIFICATION_FAILED","FAIL") or not reject(
            "lead","CompleteRun",{"candidate":candidate},"RUN_VERIFICATION_REQUIRED"):
        return False
    report["stage"] = "independent-verification"
    send(store,"reviewer","VerifyRun",proof)
    if not goal("READY_FOR_LEAD","PASS"):
        return False
    if not reject("reviewer","CompleteRun",{"candidate":candidate},"SCOPE_DENIED"):
        return False
    report["stage"] = "completed-owner-readback"
    send(store,"lead","CompleteRun",{"candidate":candidate})
    store = Store(store.path)
    return goal("COMPLETED","PASS") and snapshot(store)["state"]["completed"] is True



def inspect(executable, sha):
    report = {"classification":"CODEX_SAME_PEER_REVIEW_UNCONFIRMED", "stage":"executable-pin",
              "model":"LOOPBACK_FIXTURE_ONLY", "installedAcceptance":"NOT_RUN", "productionProvider":"NOT_RUN",
              "accountSwitch":"NOT_RUN", "orcaGui":"NOT_RUN"}
    path = Path(executable)
    if not path.is_absolute() or not isinstance(sha,str) or not re.fullmatch(r"[a-f0-9]{64}",sha):
        return report
    pin, signature = _pinned_binary(path,sha)
    if pin != "matched":
        return report
    report["stage"] = "private-fixture"
    try:
        with loopback() as server, TemporaryDirectory(prefix="dslp-codex-peer-") as temp:
            root = Path(temp).resolve(strict=True)
            env = configure(root,server.server_address[1])
            workspace, base, git = worktree(root,env)
            if not execute_review(path,signature,root,env,workspace,report):
                return report
            report["stage"] = "fixture-receipts"
            if server.fixture_calls != 2 or server.fixture_rejected or git("rev-parse","HEAD") != base or git("status","--porcelain"):
                return report
            if not verify_and_close(Store(root/"dreaming-slp.sqlite"),env,report):
                return report
    except (OSError, ValueError, ProbeError, FixtureBlocked, Rejected, RunboxError, subprocess.SubprocessError):
        return report
    return {**report,"classification":"CODEX_SAME_PEER_REVIEW_LOOPBACK_FIXTURE_ONLY","stage":"verified",
            "samePeer":True,"sameThread":True,"sameWorktree":True,"acceptedAttempt":2,"fixtureTurns":2,
            "goalProgress":["NEEDS_VERIFICATION","VERIFICATION_FAILED","READY_FOR_LEAD","COMPLETED"],
            "ownerGoalStatus":"ACTUAL_WORKER_ROUTE","independentRunVerification":True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    report = inspect(args.executable,args.sha256)
    print(json.dumps(report,sort_keys=True))
    return 0 if report["classification"] == "CODEX_SAME_PEER_REVIEW_LOOPBACK_FIXTURE_ONLY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
