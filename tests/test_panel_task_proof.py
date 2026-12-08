import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from dreaming_slp.store import Principal, Store
from scripts.check_panel_task_proof import check, ProofError, task_actions
from scripts.stage_orca import stage


def packet():
    run = "12345678-1234-1234-1234-123456789abc"
    task = "abcdef01-2345-6789-abcd-ef0123456789"
    state = {"lead": "lead-" + run, "objective": "fixture run", "tasks": {}, "taskRequests": {}}
    expected = {"goal": "Kiểm tra", "scope": "fixture", "output": "receipt",
                "criteria": ["Đúng yêu cầu"], "paths": [r"D:\Dự án thử\đầu vào.md"]}
    marker = "b"*32
    return {"candidate": "a" * 40, "run": run, "expected": expected,
            "submittedActions": task_actions(run,expected),
            "shot": {"settled": True, "restored": True, "errors": [], "pendingRequests": 0,
                     "actions": [{"ok": True}] * 7, "path": "/private/Sensitive.png"},
            "before": {"stream": "run/" + run, "sequence": 1, "generation": 1, "storeInstance":marker, "state": state},
            "after": {"stream": "run/" + run, "sequence": 2, "generation": 1, "storeInstance":marker,
                      "state": {**state, "taskRequests": {task: {**expected, "requestedBy": "human",
                                                                "status": "PENDING_LEAD"}}}},
            "lead": {"run": run, "sequence": 2, "generation": 1,"storeInstance":marker,
                     "request": {**expected, "requestId": task, "status": "PENDING_LEAD"}}}


class PanelProofTests(unittest.TestCase):
    def test_consistency_never_implies_installed_acceptance(self):
        result = check(packet())
        self.assertEqual(result["status"], "CONSISTENT")
        self.assertEqual(result["sourceAuthenticity"], "NOT_ASSESSED")
        self.assertEqual(result["leadWindowJump"], "NOT_ASSESSED")
        self.assertFalse(result["releaseReady"])
        self.assertNotIn("Sensitive", repr(result))
        self.assertNotIn("Dự án", repr(result))

    def test_rejects_replay_pending_actions_other_runs_and_changed_literal_paths(self):
        for mapping, field, value, reason in [
            ("shot", "replay", True, "SHOT_NOT_SETTLED"),
            ("shot", "pendingRequests", 1, "SHOT_NOT_SETTLED"),
            ("shot", "actions", [{"ok": True}] * 6, "SHOT_ACTIONS"),
            ("lead", "run", "wrong", "LEAD_MISMATCH"),
            ("after", "sequence", 3, "UNEXPECTED_STATE_CHANGE"),
        ]:
            with self.subTest(mapping=mapping, field=field):
                data = packet()
                data[mapping][field] = value
                with self.assertRaisesRegex(ProofError, reason):
                    check(data)
        data = copy.deepcopy(packet())
        next(iter(data["after"]["state"]["taskRequests"].values()))["paths"] = ["D:/wrong"]
        with self.assertRaisesRegex(ProofError, "REQUEST_MISMATCH"):
            check(data)

    def test_restored_selection_is_exact_and_does_not_claim_picker_input(self):
        data=packet()
        data["restoredSelection"]={"run":data["run"],"storeInstance":data["before"]["storeInstance"]}
        data["submittedActions"]=task_actions(data["run"],data["expected"],restored=True)
        data["shot"]["actions"]=[{"ok":True} for _ in data["submittedActions"]]
        self.assertEqual(len(data["submittedActions"]),6)
        self.assertEqual(check(data)["status"],"CONSISTENT")
        data["restoredSelection"]["storeInstance"]="a"*32
        with self.assertRaisesRegex(ProofError,"RESTORED_SELECTION_MISMATCH"):
            check(data)

    def test_installed_capture_requires_exact_refresh_and_selection_in_the_same_batch(self):
        data = packet()
        run = data["run"]
        data["restoredSelection"] = {"run": run, "storeInstance": data["before"]["storeInstance"]}
        data["selectionRefresh"] = True
        data["submittedActions"] = task_actions(run, data["expected"], restored=True, refresh=True)
        self.assertEqual(data["submittedActions"][:2], [
            {"press": {"text": "Tải lại"}}, {"press": {"testId": run}},
        ])
        data["shot"]["actions"] = [{"ok": True} for _ in data["submittedActions"]]
        self.assertEqual(check(data)["status"], "CONSISTENT")
        canonical = data["submittedActions"]
        data["submittedActions"] = [canonical[0], {"press": {"testId": "neighbor"}}, *canonical[2:]]
        with self.assertRaisesRegex(ProofError, "SHOT_INPUT_MISMATCH"):
            check(data)
        data["submittedActions"] = canonical
        data["selectionRefresh"] = 1
        with self.assertRaisesRegex(ProofError, "SELECTION_REFRESH"):
            check(data)

    def test_packet_cannot_join_restored_state_or_hide_other_state_mutations(self):
        for side, reason in (("before","STORE_MISMATCH"),("after","STORE_MISMATCH"),
                             ("lead","LEAD_MISMATCH")):
            with self.subTest(side=side):
                data = packet()
                data[side]["storeInstance"] = "c"*32
                with self.assertRaisesRegex(ProofError,reason):
                    check(data)
        altered = packet()
        altered["after"]["state"]["supervisor"] = "unexpected"
        with self.assertRaisesRegex(ProofError,"UNEXPECTED_STATE_CHANGE"):
            check(altered)
        altered = packet()
        next(iter(altered["after"]["state"]["taskRequests"].values()))["unexpected"] = True
        with self.assertRaisesRegex(ProofError,"REQUEST_MISMATCH"):
            check(altered)
        self.assertNotIn("b"*32,repr(check(packet())))

    def test_multiple_criteria_and_attachments_require_exact_order_and_action_budget(self):
        data = packet()
        data["expected"]["criteria"] = ["Giữ dấu", "Kiểm tra đầu ra", "Giữ bản gốc"]
        data["expected"]["paths"] = [r"D:\Dự án thử\đầu vào.md", "/tmp/đầu ra.md"]
        for row in (next(iter(data["after"]["state"]["taskRequests"].values())), data["lead"]["request"]):
            row.update(data["expected"])
        data["shot"]["actions"] = [{"ok":True}] * 13
        data["submittedActions"] = task_actions(data["run"],data["expected"])
        receipt = check(data)
        self.assertEqual(receipt["status"], "CONSISTENT")
        self.assertNotIn("Giữ dấu", repr(receipt))
        self.assertFalse(receipt["releaseReady"])
        data["shot"]["actions"].pop()
        with self.assertRaisesRegex(ProofError, "SHOT_ACTIONS"):
            check(data)
        data["shot"]["actions"].append({"ok":True})
        data["lead"]["request"]["criteria"] = list(reversed(data["expected"]["criteria"]))
        with self.assertRaisesRegex(ProofError, "LEAD_MISMATCH"):
            check(data)
        data["expected"]["criteria"] = ["duplicate", "duplicate"]
        with self.assertRaisesRegex(ProofError, "EXPECTED_PAYLOAD"):
            check(data)

    def test_optional_attachments_can_be_omitted(self):
        data = packet()
        data["expected"]["paths"] = []
        next(iter(data["after"]["state"]["taskRequests"].values()))["paths"] = []
        data["lead"]["request"]["paths"] = []
        data["submittedActions"] = task_actions(data["run"],data["expected"])
        data["shot"]["actions"].pop()
        self.assertEqual(check(data)["status"], "CONSISTENT")

    def test_positional_success_cannot_substitute_for_the_exact_action_input(self):
        for wrong in ({"press":{"text":"neighbor"}},{"type":{"label":"Phạm vi"},"text":"placeholder"}):
            with self.subTest(wrong=wrong):
                data=packet()
                data["submittedActions"][0]=wrong
                with self.assertRaisesRegex(ProofError,"^SHOT_INPUT_MISMATCH$"):
                    check(data)
        data=packet()
        data["submittedActions"][4]["submit"]=True
        with self.assertRaisesRegex(ProofError,"^SHOT_INPUT_MISMATCH$"):
            check(data)
        data=packet()
        data["submittedActions"][1],data["submittedActions"][2]=data["submittedActions"][2],data["submittedActions"][1]
        with self.assertRaisesRegex(ProofError,"^SHOT_INPUT_MISMATCH$"):
            check(data)

    def test_orca_limit_accepts_twenty_actions_but_not_an_impossible_single_shot(self):
        data=packet()
        data["expected"]["criteria"]=[f"criterion {i}" for i in range(8)]
        data["expected"]["paths"]=[]
        for row in (next(iter(data["after"]["state"]["taskRequests"].values())),data["lead"]["request"]):
            row.update(data["expected"])
        data["submittedActions"]=task_actions(data["run"],data["expected"])
        self.assertEqual(len(data["submittedActions"]),20)
        data["shot"]["actions"]=[{"ok":True} for _ in data["submittedActions"]]
        self.assertEqual(check(data)["status"],"CONSISTENT")
        data["expected"]["paths"]=["D:/fixture.md"]
        data["submittedActions"]=task_actions(data["run"],data["expected"])
        self.assertEqual(len(data["submittedActions"]),21)
        data["shot"]["actions"]=[{"ok":True} for _ in data["submittedActions"]]
        with self.assertRaisesRegex(ProofError,"^SHOT_ACTION_BUDGET$"):
            check(data)

    def test_staged_human_submit_and_lead_readback_are_consistent_until_restore(self):
        data = packet()
        run, expected = data["run"], data["expected"]
        request_id = data["lead"]["request"]["requestId"]
        lead = "lead-" + run
        with tempfile.TemporaryDirectory(prefix="Nghiệm thu biểu mẫu ") as folder:
            root = Path(folder).resolve()
            storage, plugin = root/"Dữ liệu", root/"Gói thử"
            storage.mkdir()
            stage(plugin,storage,Path(sys.executable))
            def invoke(subject, operation, body, grant):
                command = [sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.bridge","--data",str(storage),
                           "--subject",subject,"--grant",grant+"@run/"+run]
                payload = {"schemaVersion":1,"stream":"run/"+run,"operation":operation,"body":body}
                outcome = subprocess.run(command,cwd=plugin/"runtime",input=json.dumps(payload).encode(),
                                         capture_output=True,timeout=15,check=True)
                self.assertEqual(outcome.stderr,b"")
                return json.loads(outcome.stdout)
            def seen():
                return invoke("human","Snapshot",{"taskSubmission":True},"read")["result"]
            def detail(instance):
                return invoke(lead,"LeadRequests",{"requestId":request_id,"storeInstance":instance},"LeadRequests")
            self.assertTrue(invoke("human","CreateRun",{"version":0,"generation":1,"key":"new",
                "payload":{"lead":lead,"supervisor":"fixture-supervisor","objective":"fixture"}},"CreateRun")["ok"])
            data["before"] = seen()
            instance = data["before"]["storeInstance"]
            self.assertEqual(detail(instance),{"ok":False,"error":"NOT_FOUND"})
            self.assertTrue(invoke("human","ReserveTaskSubmission",{"storeInstance":instance,
                            "payload":{**expected,"requestId":request_id}},"RequestTask")["ok"])
            self.assertTrue(invoke("human","CommitTaskSubmission",{"storeInstance":instance,
                            "requestId":request_id},"RequestTask")["ok"])
            data["after"], data["lead"] = seen(), detail(instance)["result"]
            self.assertEqual(check(data)["status"],"CONSISTENT")

            store = Store(storage/"dreaming-slp.sqlite",initialize=False)
            store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
            self.assertEqual(detail(instance),{"ok":False,"error":"STORE_INSTANCE_CHANGED"})
            current = seen()
            self.assertEqual(current["sequence"],data["after"]["sequence"])
            with self.assertRaisesRegex(ProofError,"STORE_MISMATCH"):
                check({**data,"after":current,"lead":detail(current["storeInstance"])["result"]})

    def test_cli_rejects_duplicate_fields_without_returning_private_data(self):
        out = subprocess.run([sys.executable, "scripts/check_panel_task_proof.py"],
                             input=b'{"path": "private-token", "path": null}', capture_output=True)
        self.assertEqual(out.returncode, 2)
        self.assertIn(b"DUPLICATE_KEY", out.stdout)
        self.assertNotIn(b"private-token", out.stdout)
