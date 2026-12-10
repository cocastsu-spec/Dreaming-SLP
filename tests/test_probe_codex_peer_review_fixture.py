from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import probe_codex_peer_review_fixture as proof


class CodexPeerReviewFixtureTests(unittest.TestCase):
    def test_real_dispatcher_pins_peer_and_rejects_replaced_provider_thread(self):
        for replacement, git_backed in ((False, False), (True, True), (False, True)):
            with self.subTest(replacement=replacement, git_backed=git_backed), TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                env = proof.configure(root, 41200)
                workspace, base, git = proof.worktree(root, env)
                started, ended, turns = [], [], []
                report = {}

                @contextmanager
                def local_session(_path, _pin, _root, _env, *, workspace):
                    self.assertEqual(started, ended)
                    self.assertEqual(workspace, root / "worktrees" / proof.BOX / "work")
                    index = len(started)
                    started.append(index)
                    yield index
                    ended.append(index)

                def local_metadata(rpc, method, params):
                    first = method == "thread/start"
                    self.assertEqual(rpc, 0 if first else 1)
                    if not first:
                        self.assertEqual(params, {"threadId":"fixture-thread","excludeTurns":True})
                    return {"thread":{"ephemeral":False,"cwd":str(workspace),"sessionId":"fixture-session",
                                      "id":"replacement" if replacement and not first else "fixture-thread"}}

                def local_turn(rpc, _workspace, scope, index):
                    self.assertEqual(scope["thread_id"], "fixture-thread")
                    self.assertEqual(rpc, index)
                    turns.append(index)
                    return f"fixture-turn-{index}"

                def prior_readback(rpc, _workspace, scope, prior):
                    self.assertEqual((rpc,scope["thread_id"],prior),(1,"fixture-thread","fixture-turn-0"))
                    return True

                with patch.object(proof,"session",local_session), patch.object(proof,"result",local_metadata),                      patch.object(proof,"turn",local_turn), patch.object(proof,"observe",prior_readback):
                    fixture = proof.GitReviewFixture(git, workspace) if git_backed else None
                    self.assertEqual(proof.execute_review(root/"codex",None,root,env,workspace,report,
                                     **({"git_fixture":fixture} if fixture else {})), not replacement)
                self.assertEqual(git("rev-parse","HEAD"), base)
                self.assertEqual(git("status","--porcelain"), "")
                row = proof.snapshot(proof.Store(root/"dreaming-slp.sqlite"))["state"]["tasks"][proof.TASK]
                self.assertEqual(row["peer"], proof.PEER)
                self.assertEqual(row["worktree"], proof.BOX)
                if replacement:
                    self.assertEqual(report["stage"],"cold-peer-correction")
                    self.assertEqual(turns,[0])
                    self.assertEqual(row["status"],"ASSIGNED")
                else:
                    self.assertEqual(report["stage"],"second-peer-process-exit")
                    self.assertEqual(turns,[0,1])
                    self.assertEqual((row["status"],row["attempt"],row["binding"]["thread"]),
                                     ("ACCEPTED",2,"fixture-thread"))
                    if git_backed:
                        self.assertEqual(row["gitCommit"], git("-C",str(workspace),"rev-parse","HEAD"))
                        self.assertEqual(row["gitCommit"], fixture.corrected_commit)
                        self.assertEqual(row["review"]["closures"], {proof.FINDING:"fixture-correction"})
                        store = proof.Store(root/"dreaming-slp.sqlite")
                        self.assertTrue(proof.verify_and_close(store,env,report,task_digest=row["digest"]),report)
                        reader = proof.Principal("human", frozenset({"read@run/"+proof.RUN}))
                        with store.read_snapshot() as db:
                            instance = store.instance(db)
                        def timeline(attempt, owner_only=True):
                            options = {"taskId":proof.TASK,"attempt":attempt}
                            if owner_only:
                                options["storeInstance"] = instance
                            return proof.Kernel(store).attempt_timeline(reader,proof.RUN,options,owner_only=owner_only)
                        self.assertNotEqual(timeline(1)["candidateGitCommit"], timeline(2)["candidateGitCommit"])
                        self.assertEqual(timeline(2)["candidateGitCommit"], fixture.corrected_commit)
                        self.assertNotIn("candidateGitCommit", timeline(2,owner_only=False))
                        with store.transaction() as db:
                            db.execute("UPDATE aggregates SET state=json_set(state,?,?) WHERE stream=?",
                                       ('$.tasks."'+proof.TASK+'".history[1].gitCommit','e'*40,"run/"+proof.RUN))
                        self.assertEqual(timeline(2)["candidateEvidence"], "CONFLICT")
                        self.assertIsNone(timeline(2)["candidateGitCommit"])
                        self.assertEqual(timeline(1)["candidateEvidence"], "REVIEW_BOUND")


    def test_accepted_peer_output_cannot_close_run_without_independent_verification(self):
        with TemporaryDirectory(prefix="Vòng kiểm ") as tmp:
            root = Path(tmp).resolve()
            env = proof.configure(root,41200)
            store = proof.Store(root/"dreaming-slp.sqlite")
            proof.prepare(store,owner="human")
            proof.send(store,"worker","ConfirmNativeBinding",{"taskId":proof.TASK,"peer":proof.PEER,
                "worktree":proof.BOX,"provider":"codex","thread":"private-first-thread","attempt":1})
            proof.request_correction(store)
            proof.send(store,"worker","ConfirmNativeBinding",{"taskId":proof.TASK,"peer":proof.PEER,
                "worktree":proof.BOX,"provider":"codex","thread":"private-first-thread","attempt":2})
            proof.finish_correction(store)
            result = proof.owner_goal(store,env)
            self.assertEqual(result["status"],"NEEDS_VERIFICATION")
            self.assertNotIn("private-first-thread",str(result))
            report = {}
            self.assertTrue(proof.verify_and_close(store,env,report),report)
            self.assertEqual(proof.owner_goal(proof.Store(store.path),env)["status"],"COMPLETED")
