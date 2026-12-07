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

    def test_owner_can_replace_only_the_current_supervisor_without_moving_tasks(self):
        owner = Principal("human",frozenset({"ReplaceSupervisor@run/A","read@run/A"}))
        intruder = Principal("another-human",owner.grants)
        before = self.store.snapshot(owner,"run/A",include_instance=True)
        payload = {"previous":"supervisor","supervisor":"new-supervisor",
                   "reason":"Bàn giao ca trực","storeInstance":before["storeInstance"]}
        body = {"version":before["sequence"],"generation":1,"key":"replace","payload":payload}
        def submit(actor=owner, **changes):
            return dispatch(self.store,actor,{"schemaVersion":1,"stream":"run/A","operation":"ReplaceSupervisor",
                                            "body":{**body,"payload":{**payload,**changes}}})
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            submit(intruder)
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            submit(storeInstance="0"*32)
        with self.assertRaisesRegex(Rejected,"^SUPERVISOR_CHANGED$"):
            submit(previous="no-longer-current")
        for conflict in ("lead","peer","reviewer"):
            with self.subTest(conflict=conflict), self.assertRaisesRegex(Rejected,"^ROLE_CONFLICT$"):
                submit(supervisor=conflict)
        result = submit()
        self.assertEqual(submit(),result)
        self.assertEqual((result["sequence"],result["generation"],result["effectId"]),(5,1,None))
        data = result["data"]
        self.assertEqual((data["previous"],data["supervisor"],data["changedBy"],data["reason"]),
                         ("supervisor","new-supervisor","human","Bàn giao ca trực"))
        self.assertGreater(data["recordedAt"],0)
        self.assertEqual(self.store.events(owner,"run/A",after=4),[{"type":"ReplaceSupervisor",**result}])
        after = self.store.snapshot(owner,"run/A",include_instance=True)
        self.assertEqual(after["state"],{**before["state"],"supervisor":"new-supervisor"})
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.read(self.observer,taskId="T")
        replacement=Principal("new-supervisor",self.observer.grants)
        self.assertEqual(self.read(replacement,taskId="T")["tasks"][0]["attempt"],1)
        self.store.rotate_restored_instance(Principal("fixture-restorer",frozenset({"checkpoint.restore@system"})))
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            submit()

    def test_owner_history_is_bounded_ordered_and_snapshot_scoped(self):
        owner=Principal("human",frozenset({"ReplaceSupervisor@run/A","read@run/A"}))
        first=self.store.snapshot(owner,"run/A",include_instance=True)
        def selection(snapshot):
            return {key:snapshot[key] for key in ("sequence","generation","storeInstance")}
        def history(actor,snapshot):
            return dispatch(self.store,actor,{"schemaVersion":1,"stream":"run/A",
                                              "operation":"OwnerSupervisorHistory","body":selection(snapshot)})
        self.assertEqual(history(owner,first)["events"],[])
        old="supervisor"
        for index in range(11):
            new=f"shift-{index}"
            self.kernel.command(owner,"A","ReplaceSupervisor",{
                "version":4+index,"generation":1,"key":f"handoff-{index}",
                "payload":{"previous":old,"supervisor":new,"storeInstance":first["storeInstance"],"reason":"fixture"},
            })
            old=new
        current=self.store.snapshot(owner,"run/A",include_instance=True)
        result=history(owner,current)
        self.assertEqual(result["currentSupervisor"],"shift-10")
        self.assertEqual([row["sequence"] for row in result["events"]],list(range(15,5,-1)))
        self.assertTrue(result["more"])
        self.assertNotIn("private",repr(result))
        with self.assertRaisesRegex(Rejected,"^STALE_SUPERVISOR_HISTORY$"):
            history(owner,first)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            history(Principal("shift-10",frozenset({"read@run/A"})),current)
        self.store.rotate_restored_instance(Principal("fixture-restorer",frozenset({"checkpoint.restore@system"})))
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            history(owner,current)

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

    def test_pages_never_mix_runs_snapshots_or_restored_instance(self):
        for version, task_id in enumerate(("A1","A2","A3"),4):
            self.send("A","lead","AddTask",version,taskId=task_id,criteria=["check"],
                      contract={"goal":"private-new","scope":"fixture","output":"receipt"})
        first=self.read(self.observer,limit=2)
        self.assertEqual(first["taskCount"],4)
        self.assertEqual([row["taskId"] for row in first["tasks"]],["A1","A2"])
        cursor=first["nextCursor"]
        second=self.read(self.observer,limit=2,cursor=cursor)
        self.assertEqual([row["taskId"] for row in second["tasks"]],["A3","T"])
        self.assertIsNone(second["nextCursor"])
        self.assertEqual(second["sequence"],first["sequence"])
        self.assertNotIn("private",json.dumps(second))
        other=Principal("supervisorB",frozenset({"SupervisorOverview@run/B"}))
        with self.assertRaisesRegex(Rejected,"^STALE_SUPERVISOR_OVERVIEW$"):
            self.read(other,"B",cursor=cursor)
        with self.assertRaisesRegex(Rejected,"^VALIDATION$"):
            self.read(self.observer,taskId="T",cursor=cursor)
        with self.assertRaisesRegex(Rejected,"^VALIDATION$"):
            self.read(self.observer,limit=81)
        self.send("A","lead","SetTaskDependencies",7,taskId="A2",dependencies=["A1"])
        with self.assertRaisesRegex(Rejected,"^STALE_SUPERVISOR_OVERVIEW$"):
            self.read(self.observer,cursor=cursor)
        newest=self.read(self.observer,limit=1)["nextCursor"]
        self.store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
        with self.assertRaisesRegex(Rejected,"^STALE_SUPERVISOR_OVERVIEW$"):
            self.read(self.observer,cursor=newest)
        self.assertEqual(self.read(self.observer,taskId="T")["tasks"][0]["taskId"],"T")
