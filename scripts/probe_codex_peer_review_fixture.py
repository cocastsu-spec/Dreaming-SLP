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
from dreaming_slp.kernel import Kernel, git_review_digest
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


class GitReviewFixture:
    def __init__(self, git, workspace):
        self.git, self.workspace = git, workspace
        self.runbox = Runbox(workspace.parents[2] / "repo", workspace.parents[1])

    def _git(self, *args):
        return self.git("-C",str(self.workspace),*args)

    def _commit(self, lines, label):
        (self.workspace/"fixture.txt").write_bytes(lines)
        self._git("add","--","fixture.txt")
        self._git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
                  "-c","commit.gpgsign=false","commit","-qm",label)
        return self._git("rev-parse","HEAD")

    def _review_from_commit(self, commit, *, corrected):
        # Read immutable, parent-owned fixture data through a separate Git process.
        expected = ["ordinary=2","blank=0"] if corrected else ["ordinary=2"]
        if self.git("show",commit+":fixture.txt").splitlines() != expected:
            raise FixtureBlocked("git_review_input_unconfirmed")

    @staticmethod
    def _denied(store, call, reason):
        prior = snapshot(store)
        try:
            call()
        except Rejected as error:
            if str(error) == reason and snapshot(store) == prior:
                return
        raise FixtureBlocked("git_review_negative_control_unconfirmed")

    def request(self, store):
        first = self._commit(b"ordinary=2\n", "fixture boundary missing")
        self.first_digest = git_review_digest(first)
        target = {"taskId":TASK,"attempt":1,"digest":self.first_digest}
        send(store,PEER,"Handback",{**target,"gitCommit":first,"evidence":["fixture-first"]})
        self._review_from_commit(first, corrected=False)
        send(store,"reviewer","Review",{**target,"checks":{"check":False},"findings":[FINDING]})
        send(store,"lead","RequestRevision",target)

    def finish(self, store):
        corrected = self.corrected_commit = self._commit(b"ordinary=2\nblank=0\n", "fixture boundary fixed")
        self.corrected_digest = git_review_digest(corrected)
        target = {"taskId":TASK,"attempt":2,"digest":self.corrected_digest}
        send(store,PEER,"Handback",{**target,"gitCommit":corrected,"evidence":["fixture-correction"]})
        self._review_from_commit(corrected, corrected=True)
        self._denied(store,lambda:send(store,"reviewer","Review",
            {**target,"attempt":1,"digest":self.first_digest,"checks":{"check":True}}),"REJECT_STALE_REVIEW")
        self._denied(store,lambda:send(store,"reviewer","Review",
            {**target,"checks":{"check":True},"closures":{FINDING:"fixture-first"}}),"GIT_FINDING_EVIDENCE_MISMATCH")
        send(store,"reviewer","Review",{**target,"checks":{"check":True},"closures":{FINDING:"fixture-correction"}})
        self._denied(store,lambda:send(store,PEER,"AcceptTask",target),"SCOPE_DENIED")

        lead = Principal("lead",frozenset({"AcceptTask@run/"+RUN,"GitReviewHead@run/"+RUN}))
        with store.read_snapshot() as db:
            instance = store.instance(db)
        state = snapshot(store)
        request = {"version":state["sequence"],"generation":state["generation"],
                   "key":"accept-reviewed-commit","payload":target}
        accept = lambda: Kernel(store).accept_git_task(lead,RUN,request,runbox=self.runbox,store_instance=instance)
        self._commit(b"ordinary=2\nblank=9\n","fixture unreviewed head")
        self._denied(store,accept,"GIT_REVIEW_HEAD_CHANGED")
        self._git("checkout","--quiet","--detach",corrected)
        if accept()["data"]["status"] != "ACCEPTED" or self._git("status","--porcelain"):
            raise FixtureBlocked("git_review_acceptance_unconfirmed")


def worktree(root, env):
    repo = root/"repo"
    repo.mkdir()
    git_env = {**env, "GIT_CONFIG_NOSYSTEM":"1", "GIT_CONFIG_GLOBAL":str(root/"no-git-global")}

    def git(*args):
        return subprocess.run(["git","-c","core.autocrlf=false","-C",str(repo),*args], env=git_env, capture_output=True,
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


def execute_review(path, signature, root, env, workspace, report, *, git_fixture=None):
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
        (git_fixture.request if git_fixture else request_correction)(store)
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
        (git_fixture.finish if git_fixture else finish_correction)(store)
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


def verify_and_close(store, env, report, *, task_digest=SECOND):
    """A provider turn and Task acceptance still do not complete a Run."""
    candidate = sha256(canonical({TASK:{"attempt":2,"digest":task_digest}}).encode()).hexdigest()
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
            review = GitReviewFixture(git,workspace)
            if not execute_review(path,signature,root,env,workspace,report,git_fixture=review):
                return report
            report["stage"] = "fixture-receipts"
            if server.fixture_calls != 2 or server.fixture_rejected or git("rev-parse","HEAD") != base or git("status","--porcelain"):
                return report
            if not verify_and_close(Store(root/"dreaming-slp.sqlite"),env,report,task_digest=review.corrected_digest):
                return report
    except (OSError, ValueError, ProbeError, FixtureBlocked, Rejected, RunboxError, subprocess.SubprocessError):
        return report
    return {**report,"classification":"CODEX_SAME_PEER_REVIEW_LOOPBACK_FIXTURE_ONLY","stage":"verified",
            "samePeer":True,"sameThread":True,"sameWorktree":True,"acceptedAttempt":2,"fixtureTurns":2,
            "goalProgress":["NEEDS_VERIFICATION","VERIFICATION_FAILED","READY_FOR_LEAD","COMPLETED"],
            "ownerGoalStatus":"ACTUAL_WORKER_ROUTE","independentRunVerification":True,
            "gitReview":"EXACT_REVIEWED_COMMIT_CLOSURES_AND_STALE_HEAD_DENIED",
            "gitChanges":"HARNESS_FIXTURE_WRITES"}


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
