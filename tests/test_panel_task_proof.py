import copy
import subprocess
import sys
import unittest

from scripts.check_panel_task_proof import check, ProofError


def packet():
    run = "12345678-1234-1234-1234-123456789abc"
    task = "abcdef01-2345-6789-abcd-ef0123456789"
    state = {"lead": "lead-" + run, "objective": "fixture run", "tasks": {}, "taskRequests": {}}
    expected = {"goal": "Kiểm tra", "scope": "fixture", "output": "receipt",
                "criteria": ["Đúng yêu cầu"], "paths": [r"D:\Dự án thử\đầu vào.md"]}
    return {"candidate": "a" * 40, "run": run, "expected": expected,
            "shot": {"settled": True, "restored": True, "errors": [], "pendingRequests": 0,
                     "actions": [{"ok": True}] * 7, "path": "/private/Sensitive.png"},
            "before": {"stream": "run/" + run, "sequence": 1, "generation": 1, "state": state},
            "after": {"stream": "run/" + run, "sequence": 2, "generation": 1,
                      "state": {**state, "taskRequests": {task: {**expected, "requestedBy": "human",
                                                                "status": "PENDING_LEAD"}}}},
            "lead": {"run": run, "sequence": 2, "generation": 1,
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

    def test_multiple_criteria_and_attachments_require_exact_order_and_action_budget(self):
        data = packet()
        data["expected"]["criteria"] = ["Giữ dấu", "Kiểm tra đầu ra", "Giữ bản gốc"]
        data["expected"]["paths"] = [r"D:\Dự án thử\đầu vào.md", "/tmp/đầu ra.md"]
        for row in (next(iter(data["after"]["state"]["taskRequests"].values())), data["lead"]["request"]):
            row.update(data["expected"])
        data["shot"]["actions"] = [{"ok":True}] * 13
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
        data["shot"]["actions"].pop()
        self.assertEqual(check(data)["status"], "CONSISTENT")

    def test_cli_rejects_duplicate_fields_without_returning_private_data(self):
        out = subprocess.run([sys.executable, "scripts/check_panel_task_proof.py"],
                             input=b'{"path": "private-token", "path": null}', capture_output=True)
        self.assertEqual(out.returncode, 2)
        self.assertIn(b"DUPLICATE_KEY", out.stdout)
        self.assertNotIn(b"private-token", out.stdout)
