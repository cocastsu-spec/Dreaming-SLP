"""E02–E04 independent Linux fixture; no real provider/auth or desktop evidence."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.migration import Migrations
from dreaming_slp.providers import Binding
from dreaming_slp.store import Principal, Rejected, Store


class ReviewFailoverIntegration(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "state.sqlite")
        self.kernel = Kernel(self.store)
        self.migration = Migrations(self.store)
        self.subjects = {
            "human": {"CreateRun", "StopRun", "read"},
            "lead": {"AddTask", "Assign", "RequestRevision", "AcceptTask"},
            "peer": {"Handback"}, "reviewer": {"Review"},
            "adapter": {"ConfirmNativeBinding", "migration.manage", "migration.attest"},
        }
        self.seq = 0
        self.send("human","CreateRun",lead="lead",supervisor="supervisor",objective="Fixture: revise a benign text artifact")
        self.send("lead","AddTask",taskId="task",criteria=["exact"],
                  contract={"goal":"revise","scope":"isolated","output":"text"})
        self.send("lead","Assign",taskId="task",peer="peer",reviewer="reviewer",worktree="test-tree")
        self.native = Binding("R","task","peer","test-tree","codex","test-thread","source",1)
        self.bind(1)

    def actor(self, name):
        return Principal(name, frozenset(f"{op}@run/R" for op in self.subjects[name]))

    def send(self, actor, command, **payload):
        result = self.kernel.command(self.actor(actor),"R",command,
                     {"version":self.seq,"generation":1,"key":f"command-{self.seq}","payload":payload})
        self.seq = result["sequence"]
        return result

    def bind(self, attempt, thread="test-thread"):
        return self.send("adapter","ConfirmNativeBinding",taskId="task",peer="peer",worktree="test-tree",
                         provider="codex",thread=thread,attempt=attempt)

    def reject_and_revise(self):
        self.send("peer","Handback",taskId="task",attempt=1,digest="1"*64,evidence=["before"])
        self.send("reviewer","Review",taskId="task",attempt=1,digest="1"*64,checks={"exact":False},findings=["fixture"])
        self.send("lead","RequestRevision",taskId="task",attempt=1,digest="1"*64)
        self.bind(2)

    def attempt_history(self, attempt):
        return Kernel(Store(self.store.path)).attempt_timeline(self.actor("human"),"R",
                                                              {"taskId":"task","attempt":attempt})

    def test_reviewer_rework_and_migration_keep_binding_through_final_review(self):
        self.reject_and_revise()
        adapter = self.actor("adapter")
        move = self.migration.begin(adapter,self.native,target_account="target",session_epoch=2,operation_key="one")
        observed = replace(self.native,account="target",generation=2)
        # Readback is synthetic. Never treat this as live evidence of provider auth or retained context.
        self.assertEqual(self.migration.commit(adapter,move["migrationId"],observed,
                         marker_equal=True,native_readback=True)["verdict"],"native_verified")
        self.send("peer","Handback",taskId="task",attempt=2,digest="2"*64,evidence=["after"])
        with self.assertRaisesRegex(Rejected, "REJECT_STALE_REVIEW"):
            self.send("reviewer","Review",taskId="task",attempt=1,digest="1"*64,checks={"exact":True})
        self.send("reviewer","Review",taskId="task",attempt=2,digest="2"*64,checks={"exact":True})
        self.send("lead","AcceptTask",taskId="task",attempt=2,digest="2"*64)
        task = self.store.snapshot(self.actor("human"),"run/R")["state"]["tasks"]["task"]
        self.assertEqual(task["status"],"ACCEPTED")
        self.assertEqual(task["binding"]["thread"],self.native.thread)
        self.assertEqual([item["digest"] for item in task["history"]],["1"*64,"2"*64])
        first,second = self.attempt_history(1),self.attempt_history(2)
        self.assertEqual(first["migrationOutcomes"]["native"],0)
        self.assertEqual(second["migrationOutcomes"]["native"],1)
        self.assertEqual(second["migrationOutcomes"]["pendingUnconfirmed"],0)
        for value in (move["migrationId"],self.native.account,self.native.thread,"target"):
            self.assertNotIn(value,repr(second))

    def test_old_attempt_callback_cannot_be_installed_in_rework(self):
        adapter = self.actor("adapter")
        move = self.migration.begin(adapter,self.native,target_account="target",session_epoch=2,operation_key="one")
        self.reject_and_revise()
        observed = replace(self.native,account="target",generation=2)
        self.assertEqual(self.migration.commit(adapter,move["migrationId"],observed,
                         marker_equal=True,native_readback=True),{"state":"fenced","verdict":None})
        self.assertEqual(self.attempt_history(1)["migrationOutcomes"]["fenced"],1)
        self.assertEqual(self.attempt_history(2)["migrationOutcomes"]["fenced"],0)
        with self.store.transaction() as db:
            db.execute("UPDATE provider_moves SET attempt=NULL WHERE id=?", (move["migrationId"],))
        self.assertEqual(self.attempt_history(1)["migrationOutcomes"]["legacyUnattributed"],1)
        self.assertEqual(self.attempt_history(2)["migrationOutcomes"]["fenced"],0)
