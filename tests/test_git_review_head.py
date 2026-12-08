"""Real Git and SQLite, without installed GUI or native provider claims."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dreaming_slp.bridge import dispatch
from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox
from dreaming_slp.store import Principal, Rejected, Store
from dreaming_slp.worktree_changes import git_review_digest, preview_git_review_head


@unittest.skipUnless(shutil.which("git"), "Git required")
class GitReviewHeadTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.data = root / "data"
        self.data.mkdir()
        self.repo = root / "base"
        self.repo.mkdir()
        self.hooks = root / "no-hooks"
        self.hooks.mkdir()
        self.git(self.repo, "init", "-q")
        (self.repo / "result").write_bytes(b"original\n")
        self.commit(self.repo, "original")
        self.base = self.git(self.repo, "rev-parse", "HEAD")
        self.box = Runbox(self.repo, root / "boxes")
        self.work = self.box.allocate("target-box", self.base)
        self.neighbor = self.box.allocate("neighbor-box", self.base)
        (self.work / "result").write_bytes(b"reviewed\n")
        self.commit(self.work, "candidate")
        self.commit_id = self.git(self.work, "rev-parse", "HEAD")
        self.reviewed = git_review_digest(self.commit_id)
        self.store = Store(self.data / "dreaming-slp.sqlite")
        self.kernel = Kernel(self.store)
        self.reader = Principal("lead", frozenset({"GitReviewHead@run/R", "read@run/R", "AcceptTask@run/R"}))
        self.issue("human","CreateRun",0,lead="lead",supervisor="sup",objective="fixture")
        self.issue("lead","AddTask",1,taskId="T",criteria=["test"],
                   contract={"goal":"review","scope":"fixture","output":"commit"})
        self.issue("lead","Assign",2,taskId="T",peer="peer",reviewer="reviewer",worktree="target-box")
        self.issue("adapter","ConfirmNativeBinding",3,taskId="T",attempt=1,peer="peer",
                   worktree="target-box",provider="fixture",thread="fixture-thread")
        with self.assertRaisesRegex(Rejected, "^GIT_HANDBACK_DIGEST_MISMATCH$"):
            self.issue("peer","Handback",4,taskId="T",attempt=1,digest="1"*64,
                       gitCommit=self.commit_id,evidence=["fixture"])
        self.issue("peer","Handback",4,taskId="T",attempt=1,digest=self.reviewed,
                   gitCommit=self.commit_id,evidence=["fixture"])

    def git(self, path, *args):
        return subprocess.check_output(["git", "-c", "core.autocrlf=false", "-c",
            f"core.hooksPath={self.hooks.as_posix()}", "-C", str(path), *args], timeout=15).decode().strip()

    def commit(self, path, label):
        self.git(path, "add", "--", "result")
        self.git(path, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", label)

    def issue(self, subject, action, version, **payload):
        return self.kernel.command(Principal(subject, frozenset({action+"@run/R"})), "R", action,
                   {"version":version,"generation":1,"key":action,"payload":payload})

    def pass_review(self):
        self.issue("reviewer","Review",5,taskId="T",attempt=1,digest=self.reviewed,checks={"test":True})

    def selector(self):
        snap = self.store.snapshot(self.reader, "run/R")
        with self.store.read_snapshot() as db:
            instance = self.store.instance(db)
        return {"generation":snap["generation"],"sequence":snap["sequence"],"attempt":1,"storeInstance":instance}

    def preview(self, selection=None, actor=None):
        return preview_git_review_head(self.store, actor or self.reader, "R", "T", self.box,
                   selection=selection if selection is not None else self.selector(), reviewed_digest=self.reviewed)

    def test_readback_never_accepts_and_rejects_new_head_or_dirty_checkout(self):
        with self.assertRaisesRegex(Rejected,"^GIT_REVIEW_NOT_CURRENT$"):
            self.preview()
        self.pass_review()
        (self.neighbor / "result").write_bytes(b"neighbor only\n")
        self.assertEqual(self.preview(), {"status":"MATCHED_AT_READBACK","sequence":6,"attempt":1})
        task = self.store.snapshot(self.reader,"run/R")["state"]["tasks"]["T"]
        self.assertEqual(task["status"],"REVIEWING")
        (self.work / "result").write_bytes(b"changed\n")
        with self.assertRaisesRegex(Rejected,"^GIT_REVIEW_CHECKOUT_DIRTY$"):
            self.preview()
        self.commit(self.work, "new")
        with self.assertRaisesRegex(Rejected,"^GIT_REVIEW_HEAD_CHANGED$"):
            self.preview()
        self.assertEqual(self.git(self.repo,"rev-parse","HEAD"),self.base)

    def test_scope_restore_and_attempt_are_validated_before_git_and_stop_after_read(self):
        self.pass_review()
        selection = self.selector()
        foreign = Principal("human", frozenset({"GitReviewHead@run/R"}))
        with patch.object(self.box,"changes",wraps=self.box.changes) as observe:
            for actor, selected, error in (
                (foreign,selection,"SCOPE_DENIED"),
                (self.reader,{**selection,"storeInstance":"0"*32},"STORE_INSTANCE_CHANGED"),
                (self.reader,{**selection,"attempt":2},"GIT_REVIEW_NOT_CURRENT"),
                (self.reader,{**selection,"sequence":5},"STALE_WORKTREE_READ"),
            ):
                with self.subTest(error=error), self.assertRaisesRegex(Rejected,"^"+error+"$"):
                    self.preview(selection=selected, actor=actor)
            observe.assert_not_called()
        observe = self.box.changes
        def stop_during_read(ref):
            result = observe(ref)
            self.issue("lead","StopRun",6)
            return result
        with patch.object(self.box,"changes",side_effect=stop_during_read):
            with self.assertRaisesRegex(Rejected,"^STALE_WORKTREE_READ$"):
                self.preview(selection=selection)

    def acceptance(self):
        return {"version":6,"generation":1,"key":"lead-accept",
                "payload":{"taskId":"T","attempt":1,"digest":self.reviewed}}

    def test_only_trusted_current_git_acceptance_writes_once(self):
        self.pass_review()
        request = self.acceptance()
        instance = self.selector()["storeInstance"]
        with self.assertRaisesRegex(Rejected,"^TRUSTED_GIT_RECHECK_REQUIRED$"):
            self.kernel.command(self.reader,"R","AcceptTask",request)
        (self.work / "result").write_bytes(b"unreviewed head\n")
        self.commit(self.work, "different")
        with self.assertRaisesRegex(Rejected,"^GIT_REVIEW_HEAD_CHANGED$"):
            self.kernel.accept_git_task(self.reader,"R",request,runbox=self.box,store_instance=instance)
        self.git(self.work,"-c","advice.detachedHead=false","checkout","--quiet","--detach",self.commit_id)
        restarted = Kernel(Store(self.store.path))
        response = restarted.accept_git_task(self.reader,"R",request,runbox=self.box,store_instance=instance)
        self.assertEqual((response["sequence"],response["data"]["status"],response["data"]["digest"]),
                         (7,"ACCEPTED",self.reviewed))
        self.assertEqual(restarted.accept_git_task(self.reader,"R",request,runbox=self.box,store_instance=instance),
                         response)
        different = {**request,"payload":{**request["payload"],"digest":"2"*64}}
        with self.assertRaisesRegex(Rejected,"^IDEMPOTENCY_CONFLICT$"):
            restarted.accept_git_task(self.reader,"R",different,runbox=self.box,store_instance=instance)
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            restarted.accept_git_task(self.reader,"R",request,runbox=self.box,store_instance="0"*32)
        self.assertEqual([e["type"] for e in self.store.events(self.reader,"run/R")].count("AcceptTask"),1)

    def test_bridge_needs_host_runbox_and_does_not_accept_a_request_selected_path(self):
        self.pass_review()
        body = {**self.acceptance(),"storeInstance":self.selector()["storeInstance"]}
        message = {"schemaVersion":1,"stream":"run/R","operation":"AcceptGitTask","body":body}
        with self.assertRaisesRegex(Rejected,"^TRUSTED_GIT_RECHECK_REQUIRED$"):
            dispatch(self.store,self.reader,message)
        spoof = {**message,"body":{**body,"worktreeRef":"neighbor-box"}}
        with self.assertRaisesRegex(Rejected,"^VALIDATION$"):
            dispatch(self.store,self.reader,spoof,runbox_host=self.box)
        self.assertEqual(dispatch(self.store,self.reader,message,runbox_host=self.box)["data"]["status"],"ACCEPTED")

    def run_stdio(self, message, *, grants=("AcceptTask@run/R","GitReviewHead@run/R"),
                  opt_in="R", subject="lead", data=None, pair=True):
        argv = [sys.executable,"-B","-m","dreaming_slp.bridge","--data",str(data or self.data),
                "--subject",subject]
        if opt_in is not None:
            argv += ["--git-review-run",opt_in]
        if pair:
            argv += ["--runbox-repo",str(self.repo),"--runbox-root",str(self.box.root)]
        for grant in grants:
            argv += ["--grant",grant]
        child = subprocess.run(argv,input=(json.dumps(message)+"\n").encode("utf-8"),capture_output=True,
                               cwd=Path(__file__).resolve().parents[1],timeout=15,check=True)
        self.assertEqual(child.stderr,b"")
        return json.loads(child.stdout)

    def test_stdio_opt_in_binds_exact_run_actor_and_existing_store(self):
        self.pass_review()
        request = {"schemaVersion":1,"stream":"run/R","operation":"AcceptGitTask",
                   "body":{**self.acceptance(),"storeInstance":self.selector()["storeInstance"]}}
        empty = self.data.parent / "empty existing directory"
        empty.mkdir()
        for msg,opts,error in (
            (request,{"opt_in":None},"TRUSTED_GIT_RECHECK_REQUIRED"),
            (request,{"pair":False},"TRUSTED_GIT_RECHECK_REQUIRED"),
            ({**request,"stream":"run/B"},
                {"grants":("AcceptTask@run/B","GitReviewHead@run/B")},"SCOPE_DENIED"),
            (request,{"grants":("AcceptTask@run/R",)},"SCOPE_DENIED"),
            (request,{"subject":"human"},"SCOPE_DENIED"),
            (request,{"data":empty},"GIT_REVIEW_STORE_UNAVAILABLE"),
            ({**request,"body":{**request["body"],"worktreeRef":"neighbor-box"}},
                {},"VALIDATION"),
        ):
            with self.subTest(opts=opts,error=error):
                response = self.run_stdio(msg,**opts)
                self.assertEqual(response,{"ok":False,"error":error})
        self.assertEqual(list(empty.iterdir()),[])
        self.assertEqual(self.selector()["sequence"],6)
        after = self.run_stdio(request)
        self.assertTrue(after["ok"])
        self.assertEqual(after["result"]["data"]["status"],"ACCEPTED")
        self.assertEqual(self.run_stdio(request),after)

    def test_stop_after_git_observation_fences_acceptance(self):
        self.pass_review()
        instance = self.selector()["storeInstance"]
        def stop_after(*args, **kwargs):
            observation = preview_git_review_head(*args,**kwargs)
            self.issue("lead","StopRun",6)
            return observation
        with patch("dreaming_slp.worktree_changes.preview_git_review_head",side_effect=stop_after):
            with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
                self.kernel.accept_git_task(self.reader,"R",self.acceptance(),runbox=self.box,store_instance=instance)
        self.assertNotIn("AcceptTask",[e["type"] for e in self.store.events(self.reader,"run/R")])

    def test_git_task_cannot_switch_to_generic_artifact_in_revision(self):
        self.issue("reviewer","Review",5,taskId="T",attempt=1,digest=self.reviewed,
                   checks={"test":False},findings=["fix"])
        self.issue("lead","RequestRevision",6,taskId="T",attempt=1,digest=self.reviewed)
        request = {"version":7,"generation":1,"key":"rebind",
                   "payload":{"taskId":"T","attempt":2,"peer":"peer","worktree":"target-box",
                              "provider":"fixture","thread":"fixture-thread"}}
        self.kernel.command(Principal("adapter",frozenset({"ConfirmNativeBinding@run/R"})),
                            "R","ConfirmNativeBinding",request)
        request = {"version":8,"generation":1,"key":"second-handback",
                   "payload":{"taskId":"T","attempt":2,"digest":"2"*64,"evidence":["fixture"]}}
        with self.assertRaisesRegex(Rejected,"^GIT_HANDBACK_REQUIRED$"):
            self.kernel.command(Principal("peer",frozenset({"Handback@run/R"})),"R","Handback",request)

    def test_final_git_review_accounts_for_all_prior_failed_attempts(self):
        version = 5

        def run(actor, action, **payload):
            nonlocal version
            response = self.kernel.command(Principal(actor,frozenset({action+"@run/R"})),"R",action,
                    {"version":version,"generation":1,"key":f"seq-{version}","payload":payload})
            version = response["sequence"]
            return response

        candidate = self.reviewed
        for attempt, finding in ((1,"older"),(2,"newer")):
            run("reviewer","Review",taskId="T",attempt=attempt,digest=candidate,checks={"test":False},
                findings=[finding])
            revision = run("lead","RequestRevision",taskId="T",attempt=attempt,digest=candidate)
            with self.store.read_snapshot() as db:
                body = json.loads(db.execute("SELECT body FROM effects WHERE id=?",
                                             (revision["effectId"],)).fetchone()[0])
            self.assertEqual(body["findings"],["older"] if attempt==1 else ["newer","older"])
            run("adapter","ConfirmNativeBinding",taskId="T",attempt=attempt+1,peer="peer",
                worktree="target-box",provider="fixture",thread="fixture-thread")
            (self.work/"result").write_text(f"attempt {attempt+1}",encoding="utf-8")
            self.commit(self.work,f"revision {attempt}")
            commit = self.git(self.work,"rev-parse","HEAD")
            candidate = git_review_digest(commit)
            run("peer","Handback",taskId="T",attempt=attempt+1,digest=candidate,
                gitCommit=commit,evidence=["fix-older","fix-newer"])
        args = {"taskId":"T","attempt":3,"digest":candidate,"checks":{"test":True}}
        with self.assertRaisesRegex(Rejected,"^GIT_FINDING_CLOSURE_REQUIRED$"):
            run("reviewer","Review",**args,closures={"newer":"fix-newer"})
        good = {"older":"fix-older","newer":"fix-newer"}
        run("reviewer","Review",**args,closures=good)
        task = self.store.snapshot(self.reader,"run/R")["state"]["tasks"]["T"]
        self.assertEqual(task["review"]["closures"],good)

    def test_digest_is_defined_for_full_ids_only(self):
        for value in ("HEAD", "main", "e5a1f", "A"*40, "a"*41):
            with self.subTest(value=value), self.assertRaisesRegex(Rejected,"^GIT_REVIEW_COMMIT_INVALID$"):
                git_review_digest(value)
        self.assertNotEqual(git_review_digest("0"*40),git_review_digest("0"*64))
