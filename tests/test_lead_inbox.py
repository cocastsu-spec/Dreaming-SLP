from pathlib import Path
import tempfile
import unittest

from dreaming_slp.bridge import dispatch
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


class LeadInboxTest(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path_db=Path(directory.name)/"state.sqlite"
        self.store=Store(self.path_db)
        self.kernel=Kernel(self.store)
        self.human=Principal("human",frozenset({"CreateRun@run/R","RequestTask@run/R","read@run/R"}))
        self.lead=Principal("lead",frozenset({"LeadRequests@run/R","ApproveTaskRequest@run/R"}))
        self.send(self.human,"CreateRun",0,{"lead":"lead","supervisor":"supervisor","objective":"fixture"})
        self.path="C:\\Dữ liệu\\Báo cáo.md"
        self.send(self.human,"RequestTask",1,{"requestId":"A","goal":"first","scope":"local","output":"report",
                                             "criteria":["fixture"],"paths":[self.path]})
        self.send(self.human,"RequestTask",2,{"requestId":"B","goal":"second","scope":"local","output":"report",
                                             "criteria":["fixture"],"paths":[]})

    def send(self, actor, action, version, payload):
        return self.kernel.command(actor,"R",action,{"key":f"step-{version}","version":version,
                                                      "generation":1,"payload":payload})

    def inbox(self, actor, body, run="R"):
        return dispatch(self.store,actor,{"schemaVersion":1,"stream":"run/"+run,"operation":"LeadRequests","body":body})

    def test_human_and_wrong_run_are_denied_even_if_a_grant_is_misconfigured(self):
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.inbox(self.human,{})
        spoof=Principal("human",frozenset({"LeadRequests@run/R"}))
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.inbox(spoof,{"requestId":"A"})
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.inbox(self.lead,{},run="Other")

    def test_detail_preserves_literal_file_reference_without_adding_a_task(self):
        view=self.inbox(self.lead,{"requestId":"A"})
        self.assertEqual(view["request"]["paths"],[self.path])
        self.assertEqual(view["request"]["status"],"PENDING_LEAD")
        self.assertEqual(self.store.snapshot(self.human,"run/R")["state"]["tasks"],{})

    def test_proof_detail_is_bound_to_the_same_store_even_with_identical_run_sequence(self):
        first = self.store.snapshot(self.human,"run/R",include_instance=True)
        old = first["storeInstance"]
        detail = self.inbox(self.lead,{"requestId":"A","storeInstance":old})
        self.assertEqual(detail["storeInstance"],old)
        self.assertEqual(detail["request"]["paths"],[self.path])
        self.assertNotIn("storeInstance",self.inbox(self.lead,{"requestId":"A"}))
        with self.assertRaisesRegex(Rejected,"^VALIDATION$"):
            self.inbox(self.lead,{"requestId":"A","storeInstance":None})
        impersonator = Principal("human", frozenset({"LeadRequests@run/R"}))
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.inbox(impersonator,{"requestId":"A","storeInstance":old})
        self.store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
        after = self.store.snapshot(self.human,"run/R",include_instance=True)
        self.assertEqual((after["sequence"],after["generation"]),(first["sequence"],first["generation"]))
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            self.inbox(self.lead,{"requestId":"A","storeInstance":old})
        self.assertEqual(self.inbox(self.lead,{"requestId":"A","storeInstance":after["storeInstance"]})["request"],
                         detail["request"])

    def test_paging_rejects_stale_cursor_after_lead_approves(self):
        first=self.inbox(self.lead,{"limit":1})
        self.assertEqual(first["requests"],[{"requestId":"A","goalPreview":"first"}])
        self.assertEqual(first["pendingCount"],2)
        cursor=first["nextCursor"]
        self.assertEqual(cursor["after"],"A")
        following=self.inbox(self.lead,{"cursor":cursor})
        self.assertIsNone(following["nextCursor"])
        self.assertEqual(following["requests"],[{"requestId":"B","goalPreview":"second"}])
        self.send(self.lead,"ApproveTaskRequest",3,{"requestId":"A","taskId":"TA"})
        with self.assertRaisesRegex(Rejected,"STALE_INBOX"):
            self.inbox(self.lead,{"cursor":cursor})
        self.assertEqual(self.inbox(self.lead,{"requestId":"A"})["request"]["status"],"ACCEPTED_BY_LEAD")
        self.assertEqual(self.inbox(self.lead,{})["requests"],[{"requestId":"B","goalPreview":"second"}])

    def test_cursor_survives_reopen_but_not_cross_run_or_restored_store(self):
        cursor=self.inbox(self.lead,{"limit":1})["nextCursor"]
        reopened=Store(self.path_db)
        self.assertEqual(Kernel(reopened).lead_requests(self.lead,"R",{"cursor":cursor})["requests"][0]["requestId"],"B")
        human=Principal("human",frozenset({"CreateRun@run/R2","RequestTask@run/R2"}))
        lead=Principal("lead",frozenset({"LeadRequests@run/R","LeadRequests@run/R2"}))
        self.kernel.command(human,"R2","CreateRun",{"key":"create","version":0,"generation":1,
            "payload":{"lead":"lead","supervisor":"supervisor","objective":"different fixture"}})
        for sequence,key in enumerate(("A","B"),1):
            self.kernel.command(human,"R2","RequestTask",{"key":key,"version":sequence,"generation":1,
                "payload":{"requestId":key,"goal":"other","scope":"local","output":"report",
                           "criteria":["fixture"],"paths":[]}})
        self.assertEqual(self.inbox(lead,{},run="R2")["sequence"],self.inbox(lead,{})["sequence"])
        with self.assertRaisesRegex(Rejected,"^STALE_INBOX$"):
            self.inbox(lead,{"cursor":cursor},run="R2")
        self.store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
        with self.assertRaisesRegex(Rejected,"^STALE_INBOX$"):
            self.inbox(lead,{"cursor":cursor})
        self.assertEqual(self.inbox(lead,{"requestId":"A"})["request"]["paths"],[self.path])

    def test_cursor_does_not_grant_access_and_legacy_paging_cannot_bypass_fence(self):
        cursor=self.inbox(self.lead,{"limit":1})["nextCursor"]
        impostor=Principal("human",frozenset({"LeadRequests@run/R"}))
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.inbox(impostor,{"cursor":cursor})
        for invalid in ({"after":"A","sequence":3},{"cursor":None},{"cursor":cursor,"requestId":"A"}):
            with self.assertRaisesRegex(Rejected,"^VALIDATION$"):
                self.inbox(self.lead,invalid)
        with self.assertRaisesRegex(Rejected,"^STALE_INBOX$"):
            self.inbox(self.lead,{"cursor":{**cursor,"after":"missing"}})

    def test_bound_inbox_pages_refuse_a_replaced_store_before_returning_contents(self):
        before=self.store.snapshot(self.human,"run/R",include_instance=True)
        old=before["storeInstance"]
        body={"limit":1,"storeInstance":old}
        first=self.inbox(self.lead,body)
        self.assertEqual(first["storeInstance"],old)
        self.assertNotIn("storeInstance",self.inbox(self.lead,{}))
        self.assertEqual(self.inbox(self.lead,{"storeInstance":old,"cursor":first["nextCursor"]})["requests"],
                         [{"requestId":"B","goalPreview":"second"}])
        self.store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
        after=self.store.snapshot(self.human,"run/R",include_instance=True)
        self.assertEqual((after["sequence"],after["generation"]),(before["sequence"],before["generation"]))
        for selection in (body,{"storeInstance":old,"cursor":first["nextCursor"]}):
            with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
                self.inbox(self.lead,selection)
        with self.assertRaisesRegex(Rejected,"^STALE_INBOX$"):
            self.inbox(self.lead,{"storeInstance":after["storeInstance"],"cursor":first["nextCursor"]})
        self.assertEqual(self.inbox(self.lead,{**body,"storeInstance":after["storeInstance"]})["requests"],
                         first["requests"])

    def test_bound_approval_rejects_old_store_before_transition_or_receipt_replay(self):
        restorer=Principal("restorer",frozenset({"checkpoint.restore@system"}))
        old=self.store.snapshot(self.human,"run/R",include_instance=True)
        body={"key":"receipt","version":old["sequence"],"generation":old["generation"],
              "payload":{"requestId":"A","taskId":"TA","storeInstance":old["storeInstance"]}}
        def approve(body):
            return dispatch(self.store,self.lead,{"schemaVersion":1,"stream":"run/R",
                "operation":"ApproveTaskRequest","body":body})
        self.store.rotate_restored_instance(restorer)
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            approve(body)
        current=self.store.snapshot(self.human,"run/R",include_instance=True)
        self.assertEqual(current["sequence"],old["sequence"])
        self.assertEqual(current["state"]["tasks"],{})
        fresh={**body,"payload":{**body["payload"],"storeInstance":current["storeInstance"]}}
        result=approve(fresh)
        self.assertEqual(result["data"]["status"],"READY")
        self.assertEqual(approve(fresh),result)
        self.store.rotate_restored_instance(restorer)
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            approve(fresh)
        self.assertEqual(list(self.store.snapshot(self.human,"run/R")["state"]["tasks"]),["TA"])
