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
        self.store=Store(Path(directory.name)/"state.sqlite")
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

    def test_paging_rejects_stale_cursor_after_lead_approves(self):
        first=self.inbox(self.lead,{"limit":1})
        self.assertEqual(first["requests"],[{"requestId":"A","goalPreview":"first"}])
        self.assertEqual(first["nextAfter"],"A")
        following=self.inbox(self.lead,{"after":"A","sequence":first["sequence"]})
        self.assertEqual(following["requests"],[{"requestId":"B","goalPreview":"second"}])
        self.send(self.lead,"ApproveTaskRequest",3,{"requestId":"A","taskId":"TA"})
        with self.assertRaisesRegex(Rejected,"STALE_INBOX"):
            self.inbox(self.lead,{"after":"A","sequence":first["sequence"]})
        self.assertEqual(self.inbox(self.lead,{"requestId":"A"})["request"]["status"],"ACCEPTED_BY_LEAD")
        self.assertEqual(self.inbox(self.lead,{})["requests"],[{"requestId":"B","goalPreview":"second"}])
