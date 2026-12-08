"""E02 Git revision using a separate detached reviewer checkout and process."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.bridge import dispatch
from dreaming_slp.kernel import Kernel, git_review_digest
from dreaming_slp.runbox import Runbox
from dreaming_slp.store import Principal, Rejected, Store


_CHECK_BOUNDARY = """import runpy, sys
normalize = runpy.run_path(sys.argv[1])['normalize']
assert normalize(' two ') == 'two'
raise SystemExit(0 if normalize('   ') == 'empty' else 8)
"""


@unittest.skipUnless(shutil.which("git"), "Git required")
class GitReviewRevisionTests(unittest.TestCase):
    def test_independent_review_of_two_commits_retains_one_engineer_and_rejects_moved_head(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "base"
            base.mkdir()
            hooks = root / "no-hooks"
            hooks.mkdir()

            def git(path, *args):
                return subprocess.check_output(["git","-c","core.autocrlf=false",
                    "-c",f"core.hooksPath={hooks.as_posix()}","-C",str(path),*args],
                    timeout=15).decode("utf-8").strip()

            def commit(path, body, label):
                source = path / "answer.py"
                source.write_bytes(body)
                git(path,"add","--","answer.py")
                git(path,"-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
                    "-c","commit.gpgsign=false","commit","-qm",label)
                return git(path,"rev-parse","HEAD")

            git(base,"init","-q")
            initial = b"def normalize(text):\n    return text\n"
            base_id = commit(base,initial,"start")
            runbox = Runbox(base,root/"boxes")
            engineer_worktree = runbox.allocate("work-engineer",base_id)
            neighbor = runbox.allocate("work-neighbor",base_id)
            (neighbor / "answer.py").write_bytes(b"# outside this task\n")
            first_code = b"def normalize(text):\n    return text.strip()\n"
            second_code = b"def normalize(text):\n    return text.strip() or 'empty'\n"
            h1 = commit(engineer_worktree,first_code,"first handback")
            d1 = git_review_digest(h1)

            store = Store(root/"run.sqlite")
            kernel = Kernel(store)
            sequence = 0
            stream = "run/R"
            owner = Principal("owner",frozenset({"read@run/R"}))
            lead = Principal("lead",frozenset({"AcceptTask@run/R","GitReviewHead@run/R"}))
            def send(actor, op, **payload):
                nonlocal sequence
                result = kernel.command(Principal(actor,frozenset({op+"@"+stream})), "R", op,
                    {"version":sequence,"generation":1,"key":f"{op}-{sequence}","payload":payload})
                sequence = result["sequence"]
                return result

            def reviewer_read(commit_id, label):
                review = root / ("review-"+label)
                git(base,"worktree","add","--quiet","--detach",str(review),commit_id)
                self.assertEqual(git(review,"rev-parse","HEAD"),commit_id)
                self.assertNotEqual(review,engineer_worktree)
                candidate = review / "answer.py"
                code = subprocess.run([sys.executable,"-I","-B","-c",_CHECK_BOUNDARY,str(candidate)],
                                      cwd=review,stdin=subprocess.DEVNULL,capture_output=True,timeout=10)
                self.assertEqual(code.stderr,b"")
                return code.returncode,sha256(candidate.read_bytes()).hexdigest()

            def binding(attempt, thread="same-thread"):
                return send("adapter","ConfirmNativeBinding",taskId="T",attempt=attempt,peer="engineer",
                            worktree="work-engineer",provider="fixture",thread=thread)

            send("owner","CreateRun",lead="lead",supervisor="sup",objective="fixture")
            send("lead","AddTask",taskId="T",criteria=["blank-input"],
                 contract={"goal":"check harmless normalization","scope":"fixture","output":"commit"})
            send("lead","Assign",taskId="T",peer="engineer",reviewer="reviewer",worktree="work-engineer")
            binding(1)
            send("engineer","Handback",taskId="T",attempt=1,digest=d1,gitCommit=h1,evidence=["first"])
            self.assertEqual(reviewer_read(h1,"first"),(8,sha256(first_code).hexdigest()))
            send("reviewer","Review",taskId="T",attempt=1,digest=d1,
                 checks={"blank-input":False},findings=["F1"])
            revision = send("lead","RequestRevision",taskId="T",attempt=1,digest=d1)
            with store.read_snapshot() as conn:
                effect = conn.execute("SELECT body FROM effects WHERE id=?",(revision["effectId"],)).fetchone()
                payload = json.loads(effect["body"])
            self.assertEqual((payload["kind"],payload["attempt"],payload["findings"]),("revise",2,["F1"]))
            self.assertEqual((payload["peer"],payload["worktree"],payload["binding"]["thread"]),
                             ("engineer","work-engineer","same-thread"))

            store = Store(store.path)
            kernel = Kernel(store)
            with self.assertRaisesRegex(Rejected,"^NATIVE_THREAD_MISMATCH$"):
                binding(2,"different-thread")
            binding(2)
            h2 = commit(engineer_worktree,second_code,"fix F1")
            d2 = git_review_digest(h2)
            send("engineer","Handback",taskId="T",attempt=2,digest=d2,gitCommit=h2,
                 evidence=["F1-closure","second"])
            with self.assertRaisesRegex(Rejected,"^REJECT_STALE_REVIEW$"):
                send("reviewer","Review",taskId="T",attempt=1,digest=d1,checks={"blank-input":True})
            self.assertEqual(reviewer_read(h2,"second"),(0,sha256(second_code).hexdigest()))
            for closures, expected in (
                (None,"GIT_FINDING_CLOSURE_REQUIRED"),
                ({"unrecognized":"F1-closure"},"GIT_FINDING_CLOSURE_REQUIRED"),
                ({"F1":"first"},"GIT_FINDING_EVIDENCE_MISMATCH"),
            ):
                with self.subTest(closures=closures), self.assertRaisesRegex(Rejected,"^"+expected+"$"):
                    send("reviewer","Review",taskId="T",attempt=2,digest=d2,checks={"blank-input":True},
                         **({"closures":closures} if closures is not None else {}))
            send("reviewer","Review",taskId="T",attempt=2,digest=d2,checks={"blank-input":True},
                 closures={"F1":"F1-closure"})
            with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
                send("engineer","AcceptTask",taskId="T",attempt=2,digest=d2)

            with store.read_snapshot() as conn:
                instance = store.instance(conn)
            request = {"schemaVersion":1,"stream":stream,"operation":"AcceptGitTask",
                "body":{"version":sequence,"generation":1,"key":"exact-accepted","storeInstance":instance,
                       "payload":{"taskId":"T","attempt":2,"digest":d2}}}
            h3 = commit(engineer_worktree,second_code+b"# unrelated follow-up\n","unreviewed follow-up")
            self.assertNotEqual(h3,h2)
            with self.assertRaisesRegex(Rejected,"^GIT_REVIEW_HEAD_CHANGED$"):
                dispatch(store,lead,request,runbox_host=runbox)
            git(engineer_worktree,"checkout","--quiet","--detach",h2)
            accepted = dispatch(store,lead,request,runbox_host=runbox)
            self.assertEqual((accepted["sequence"],accepted["data"]["digest"]),(sequence+1,d2))

            task = Store(store.path).snapshot(owner,stream)["state"]["tasks"]["T"]
            self.assertEqual((task["peer"],task["worktree"],task["binding"]["thread"]),
                             ("engineer","work-engineer","same-thread"))
            self.assertEqual([(item["attempt"],item["gitCommit"],item["digest"],item["review"]["passed"])
                             for item in task["history"]],[(1,h1,d1,False),(2,h2,d2,True)])
            self.assertEqual(task["history"][1]["review"]["closures"],{"F1":"F1-closure"})
            self.assertIn("F1-closure",task["history"][1]["evidence"])
            self.assertEqual(git(base,"rev-parse","HEAD"),base_id)
            self.assertEqual((base/"answer.py").read_bytes(),initial)
            self.assertEqual((neighbor/"answer.py").read_bytes(),b"# outside this task\n")
