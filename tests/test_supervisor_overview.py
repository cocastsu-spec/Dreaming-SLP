import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.bridge import dispatch
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


class SupervisorOverviewTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/"state.sqlite")
        self.kernel=Kernel(self.store)
        self.observer=Principal("supervisor",frozenset({"SupervisorOverview@run/A"}))
        self.send("A","human","CreateRun",0,lead="lead",supervisor="supervisor",objective="private-objective")
        self.send("A","lead","AddTask",1,taskId="T",criteria=["check"],
                  contract={"goal":"private-goal","scope":"fixture","output":"receipt","paths":["C:\\private"]})
        self.send("A","lead","Assign",2,taskId="T",peer="peer",reviewer="reviewer",worktree="private-tree")
        self.send("A","worker","ConfirmNativeBinding",3,taskId="T",peer="peer",worktree="private-tree",
                  provider="codex",thread="private-thread",attempt=1)
        self.send("B","human","CreateRun",0,lead="leadB",supervisor="supervisorB",objective="different")

    def send(self, run, subject, action, version, **payload):
        return self.kernel.command(Principal(subject,frozenset({f"{action}@run/{run}"})),run,action,
                                   {"key":str(version),"version":version,"generation":1,"payload":payload})

    def read(self, actor, run="A", **body):
        return dispatch(self.store,actor,{"schemaVersion":1,"stream":"run/"+run,
                                          "operation":"SupervisorOverview","body":body})

    def test_status_projection_does_not_expose_private_contract_or_infer_connectivity(self):
        view=self.read(self.observer,taskId="T")
        self.assertEqual(view["tasks"],[{"taskId":"T","peer":"peer","attempt":1,"status":"IN_PROGRESS",
                                         "bindingRecorded":True,"reviewPassed":None}])
        self.assertEqual(view["providerConnectivity"],"UNKNOWN")
        self.assertEqual(view["providerTranscript"],"NOT_CONNECTED")
        self.assertNotIn("private",json.dumps(view))

    def test_foreign_run_and_wrong_supervisor_are_blocked_even_with_misconfigured_grants(self):
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.read(self.observer,"B")
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.read(Principal("supervisor",frozenset({"SupervisorOverview@run/B"})),"B")
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.read(Principal("lead",self.observer.grants))
        with self.assertRaisesRegex(Rejected,"NOT_FOUND"):
            self.read(self.observer,taskId="other")

    def test_late_stop_is_never_displayed_as_provider_confirmation(self):
        self.send("A","human","StopRun",4)
        view=self.read(self.observer)
        self.assertEqual((view["generation"],view["stopStatus"]),(2,"STOPPING"))
        self.assertFalse(view["completed"])

    def test_old_review_does_not_become_the_verdict_for_new_attempt(self):
        contents="a"*64
        self.send("A","peer","Handback",4,taskId="T",attempt=1,digest=contents,evidence=["test"])
        self.send("A","reviewer","Review",5,taskId="T",attempt=1,digest=contents,
                  checks={"check":False},findings=["fix"])
        self.assertIs(self.read(self.observer,taskId="T")["tasks"][0]["reviewPassed"],False)
        self.send("A","lead","RequestRevision",6,taskId="T",attempt=1,digest=contents)
        row=self.read(self.observer,taskId="T")["tasks"][0]
        self.assertEqual(row["attempt"],2)
        self.assertIsNone(row["reviewPassed"])
