from pathlib import Path
import tempfile
import unittest

from dreaming_slp.bridge import dispatch
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


class KernelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "state.sqlite")
        self.kernel = Kernel(self.store)
        self.version = 0
        self.actions = {
            "user": {"CreateRun", "StopRun", "RequestTask"}, "lead": {"AddTask", "Assign", "RequestRevision", "AcceptTask", "ApproveTaskRequest", "SetTaskDependencies"},
            "worker": {"ConfirmNativeBinding"}, "engineer": {"Handback"}, "reviewer": {"Review"},
        }
        self.send("user", "CreateRun", lead="lead", supervisor="supervisor", objective="isolated test")
        self.add("job")

    def send(self, actor, name, **payload):
        principal = Principal(actor, frozenset(f"{x}@run/R" for x in self.actions[actor]))
        result = self.kernel.command(principal, "R", name, {"version": self.version,
                                     "generation": 1, "key": f"k{self.version}", "payload": payload})
        self.version = result["sequence"]
        return result

    def add(self, name, deps=()):
        return self.send("lead", "AddTask", taskId=name, dependencies=list(deps), criteria=["correct"],
                         contract={"goal": "repair fixture", "scope": "worktree", "output": "patch"})

    def assign(self):
        self.send("lead", "Assign", taskId="job", peer="engineer", reviewer="reviewer", worktree="wt")

    def bind(self, attempt=1, thread="native"):
        self.send("worker", "ConfirmNativeBinding", taskId="job", peer="engineer", worktree="wt",
                  provider="codex", thread=thread, attempt=attempt)

    def handback(self, checksum, attempt):
        self.send("engineer", "Handback", taskId="job", digest=checksum, attempt=attempt, evidence=["test"])

    def test_same_engineer_and_native_thread_with_negative_control(self):
        self.assign()
        self.bind()
        self.handback("a" * 64, 1)
        self.send("reviewer", "Review", taskId="job", attempt=1, digest="a" * 64,
                  checks={"correct": False}, findings=["finding"])
        revision = self.send("lead", "RequestRevision", taskId="job", attempt=1, digest="a" * 64)
        self.assertEqual(revision["data"], {"taskId": "job", "attempt": 2, "peer": "engineer", "worktree": "wt"})
        with self.assertRaisesRegex(Rejected, "NATIVE_THREAD_MISMATCH"):
            self.bind(2, "forked")
        self.bind(2)
        self.handback("b" * 64, 2)
        with self.assertRaisesRegex(Rejected, "REJECT_STALE_REVIEW"):
            self.send("reviewer", "Review", taskId="job", attempt=1, digest="a" * 64, checks={"correct": True})
        self.send("reviewer", "Review", taskId="job", attempt=2, digest="b" * 64, checks={"correct": True})
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.send("engineer", "AcceptTask", taskId="job", attempt=2, digest="b" * 64)
        self.assertEqual(self.send("lead", "AcceptTask", taskId="job", attempt=2, digest="b" * 64)["data"]["status"], "ACCEPTED")

    def test_durable_attempt_timeline_has_no_cross_attempt_review_or_private_payload(self):
        self.assign()
        self.bind(thread="private-provider-thread")
        self.handback("a"*64,1)
        self.send("reviewer","Review",taskId="job",attempt=1,digest="a"*64,
                  checks={"correct":False},findings=["private-finding"])
        self.send("lead","RequestRevision",taskId="job",attempt=1,digest="a"*64)
        self.bind(2,thread="private-provider-thread")
        self.handback("b"*64,2)
        self.send("reviewer","Review",taskId="job",attempt=2,digest="b"*64,checks={"correct":True})
        self.send("lead","AcceptTask",taskId="job",attempt=2,digest="b"*64)
        def query(attempt, *, run="R", **filters):
            return dispatch(Store(self.store.path),Principal("reader",frozenset({"read@run/R"})),
                            {"schemaVersion":1,"stream":"run/"+run,"operation":"AttemptTimeline",
                             "body":{"taskId":"job","attempt":attempt,**filters}})
        first,second = query(1),query(2)
        self.assertEqual([r["event"] for r in first["events"]],["Assign","ConfirmNativeBinding","Handback","Review"])
        self.assertFalse(first["events"][-1]["passed"])
        self.assertEqual([r["event"] for r in second["events"]],
                         ["RequestRevision","ConfirmNativeBinding","Handback","Review","AcceptTask"])
        self.assertTrue(second["events"][-2]["passed"])
        for private in ("private-finding","b"*64,"private-provider-thread"):
            self.assertNotIn(private,repr(second))
        page=query(2,limit=2)
        self.assertEqual(page["events"]+query(2,after=page["nextAfter"])["events"],second["events"])
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            query(2,run="other")
        # Simulate an older stored Review receipt with no explicit attempt.
        with self.store.transaction() as db:
            db.execute("UPDATE events SET body=json_remove(body,'$.data.attempt') WHERE stream='run/R' AND seq=?",
                       (first["events"][-1]["sequence"],))
        self.assertEqual(query(1)["legacyUnattributed"],1)
        self.assertNotIn("Review",[r["event"] for r in query(1)["events"]])
        self.assertEqual(query(2)["events"],second["events"])

    def test_dependency_requires_acceptance(self):
        self.add("downstream", ["job"])
        with self.assertRaisesRegex(Rejected, "INVALID_GRAPH"):
            self.add("self", ["self"])
        with self.assertRaisesRegex(Rejected, "WAITING_FOR_DEPENDENCIES"):
            self.send("lead", "Assign", taskId="downstream", peer="engineer", reviewer="reviewer", worktree="wt")

    def test_lead_edits_ready_graph_without_cycle_or_cross_run_dependency(self):
        self.add("next",["job"])
        self.add("last",["next"])
        self.add("parallel")
        reader = Principal("reader",frozenset({"read@run/R"}))
        lead = Principal("lead",frozenset({"SetTaskDependencies@run/R"}))
        impostor = Principal("supervisor",lead.grants)

        def edit(principal, task, deps, key="edit"):
            return dispatch(Store(self.store.path),principal,{
                "schemaVersion":1,"stream":"run/R","operation":"SetTaskDependencies",
                "body":{"version":self.version,"generation":1,"key":key,
                        "payload":{"taskId":task,"dependencies":deps}},
            })

        base = self.store.snapshot(reader,"run/R")
        for args in [("job",["last"]),("next",["next"]),("last",["other-run-task"]),("last",["job","job"])]:
            with self.subTest(args=args),self.assertRaisesRegex(Rejected,"^INVALID_GRAPH$"):
                edit(lead,*args)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            edit(impostor,"last",["parallel"])
        self.assertEqual(self.store.snapshot(reader,"run/R"),base)
        changed = edit(lead,"last",["parallel","next"])
        self.assertEqual(changed["data"],{"taskId":"last","dependencies":["parallel","next"]})
        self.assertEqual(edit(lead,"last",["parallel","next"]),changed)
        self.assertIsNone(changed["effectId"])
        with self.assertRaisesRegex(Rejected,"^VERSION_CONFLICT$"):
            edit(lead,"parallel",[],key="different")
        self.version=changed["sequence"]
        self.assign()
        with self.assertRaisesRegex(Rejected,"^INVALID_TRANSITION$"):
            edit(lead,"job",["parallel"],key="post-assign")
        with self.assertRaisesRegex(Rejected,"^WAITING_FOR_DEPENDENCIES$"):
            self.send("lead","Assign",taskId="last",peer="second",reviewer="reviewer",worktree="separate")
        stored = self.store.snapshot(reader,"run/R")
        self.assertEqual(stored["state"]["tasks"]["last"]["dependencies"],["parallel","next"])
        self.assertEqual(stored["state"]["tasks"]["job"]["dependencies"],[])

    def test_stop_fences_already_enqueued_launch(self):
        self.assign()
        stopped = self.send("user", "StopRun")
        with self.store.transaction() as db:
            effects = [tuple(x) for x in db.execute("SELECT generation,state FROM effects ORDER BY generation")]
        self.assertEqual(effects, [(1, "fenced"), (2, "pending")])
        self.assertEqual(stopped["data"]["status"], "STOPPING")


    def test_human_task_request_stays_pending_until_lead_accepts(self):
        paths = [r"D:\Dự án thử\đầu vào.md"]
        request = self.send("user", "RequestTask", requestId="req", goal="literal", scope="local",
                            output="reviewed doc", criteria=["visible"], paths=paths)
        self.assertEqual(request["data"]["status"], "PENDING_LEAD")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.send("user", "ApproveTaskRequest", requestId="req", taskId="new-task")
        receipt = self.send("lead", "ApproveTaskRequest", requestId="req", taskId="new-task")
        self.assertEqual(receipt["data"]["status"], "READY")
        reader = Principal("reader", frozenset({"read@run/R"}))
        state = self.store.snapshot(reader, "run/R")["state"]
        self.assertEqual(state["tasks"]["new-task"]["contract"]["paths"], paths)
        self.assertEqual(state["taskRequests"]["req"]["status"], "ACCEPTED_BY_LEAD")
