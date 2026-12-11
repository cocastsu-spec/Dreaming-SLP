from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from dreaming_slp.legacy import inspect_legacy_workspace
from dreaming_slp.store import Rejected


_TS = "2026-11-30T00:00:00+00:00"


class LegacyInspectorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve() / "copied-project"
        self.state = self.workspace / ".slp"
        self.contract = self.state / "contracts" / "one.md"
        self.contract.parent.mkdir(parents=True)
        self.contract.write_text("# Secret fixture contents are intentionally never read", encoding="utf-8")
        for name in ("project-model.md", "decisions.md", "alerts.jsonl"):
            (self.state / name).write_text("unread support fixture", encoding="utf-8")
        (self.state / "auth.json").write_text("never inspect this input", encoding="utf-8")
        self.task = {
            "task_id": "T1", "title": "private task", "contract_path": ".slp/contracts/one.md",
            "status": "READY", "attempt": 1, "rework_count": 0, "created_at": _TS, "updated_at": _TS,
            "owner_role": "Engineer", "scope": [], "dependencies": [], "evidence": [], "handbacks": [],
            "events": [], "attachments": [], "required_skills": [], "private_context_required": False,
            "native": {}, "peer_launch": {"status": "idle", "stage": None},
        }
        self.tasks = {
            "schema_version": 2, "project_id": "fixture-project", "project_root": r"X:\PrivateName\test",
            "created_at": _TS, "updated_at": _TS, "tasks": {"T1": self.task}, "audit_events": [],
        }
        self.run = {
            "schema_version": 1, "project_id": "fixture-project", "objective": "private objective",
            "run_id": None, "lead": None, "supervisor": None, "monitor": None,
            "next_action": "private next action", "last_action": _TS, "source_documents": [],
        }

    def write(self):
        for name, doc in (("tasks.json", self.tasks), ("run-state.json", self.run)):
            (self.state / name).write_text(json.dumps(doc), encoding="utf-8")

    def test_valid_version_two_receipt_is_deterministic_redacted_and_nonmutating(self):
        from dreaming_slp import legacy
        self.write()
        before = {p.relative_to(self.workspace): p.read_bytes() for p in self.state.rglob("*") if p.is_file()}
        with patch.object(legacy, "_read", wraps=legacy._read) as read:
            receipt = inspect_legacy_workspace(self.workspace)
        self.assertEqual([call.args[1] for call in read.call_args_list], ["tasks.json", "run-state.json"])
        after = {p.relative_to(self.workspace): p.read_bytes() for p in self.state.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        self.assertFalse((self.state / ".state.lock").exists())
        self.assertEqual(receipt["tasks_schema_version"], 2)
        self.assertFalse(receipt["migration_executed"])
        self.assertTrue(receipt["artifact_presence_only"])
        self.assertEqual(receipt["counts"]["tasks"], 1)
        self.assertEqual(receipt["task_statuses"], {"READY": 1})
        self.assertEqual(receipt["sha256"]["tasks.json"], sha256(before[Path(".slp/tasks.json")]).hexdigest())
        encoded = json.dumps(receipt)
        for unpublishable in ("private objective", "PrivateName", "fixture-project", "T1", "private task", "one.md"):
            self.assertNotIn(unpublishable, encoded)

    def test_old_schema_only_understood_without_normalizing_original(self):
        self.tasks["schema_version"] = 1
        del self.tasks["audit_events"]
        for omission in ("evidence", "events", "native", "peer_launch", "private_context_required"):
            del self.task[omission]
        self.write()
        original = (self.state / "tasks.json").read_bytes()
        receipt = inspect_legacy_workspace(self.workspace)
        self.assertEqual(receipt["tasks_schema_version"], 1)
        self.assertEqual(original, (self.state / "tasks.json").read_bytes())

    def test_package_examples_are_not_a_native_snapshot(self):
        self.tasks = {"schemaVersion": 1, "tasks": []}
        self.run = {"schemaVersion": 1, "objective": "synthetic sample"}
        self.write()
        with self.assertRaisesRegex(Rejected, "^LEGACY_UNSUPPORTED_EXAMPLE_SCHEMA$"):
            inspect_legacy_workspace(self.workspace)

    def test_unknown_schema_or_wrong_project_denied(self):
        self.tasks["schema_version"] = 3
        self.write()
        with self.assertRaisesRegex(Rejected, "^LEGACY_UNSUPPORTED_SCHEMA$"):
            inspect_legacy_workspace(self.workspace)
        self.tasks["schema_version"] = 2
        self.run["project_id"] = "another"
        self.write()
        with self.assertRaisesRegex(Rejected, "^LEGACY_PROJECT_MISMATCH$"):
            inspect_legacy_workspace(self.workspace)

    def test_missing_file_or_contract_blocks_and_artifact_content_is_not_read(self):
        self.write()
        self.contract.unlink()
        with self.assertRaisesRegex(Rejected, "^LEGACY_MISSING_ARTIFACT$"):
            inspect_legacy_workspace(self.workspace)
        (self.state / "run-state.json").unlink()
        with self.assertRaisesRegex(Rejected, "^LEGACY_MISSING_STATE$"):
            inspect_legacy_workspace(self.workspace)

    def test_forged_history_and_dangling_dependency_fail_closed(self):
        self.task["status"] = "IN_PROGRESS"
        self.task["events"] = [{"type": "transition", "from": "READY", "to": "ASSIGNED",
                                "actor": "Lead", "recorded_at": _TS}]
        self.write()
        with self.assertRaisesRegex(Rejected, "^LEGACY_INCOMPLETE_HISTORY$"):
            inspect_legacy_workspace(self.workspace)
        self.task["events"].append({"type": "transition", "from": "ASSIGNED", "to": "IN_PROGRESS",
                                    "actor": "Lead", "recorded_at": _TS})
        self.write()
        self.assertEqual(inspect_legacy_workspace(self.workspace)["counts"]["transitions"], 2)
        self.task["dependencies"] = ["T1"]
        self.write()
        with self.assertRaisesRegex(Rejected, "^LEGACY_INVALID_DEPENDENCY_GRAPH$"):
            inspect_legacy_workspace(self.workspace)

    def test_oversize_and_duplicate_json_are_rejected_without_echo(self):
        self.write()
        with (self.state / "tasks.json").open("wb") as out:
            out.truncate(8 * 1024 * 1024 + 1)
        with self.assertRaisesRegex(Rejected, "^LEGACY_STATE_TOO_LARGE$"):
            inspect_legacy_workspace(self.workspace)
        (self.state / "tasks.json").write_text('{"schema_version":2,"schema_version":1}', encoding="utf-8")
        with self.assertRaisesRegex(Rejected, "^LEGACY_INVALID_JSON$"):
            inspect_legacy_workspace(self.workspace)

    def test_traversal_and_linked_json_are_not_read(self):
        self.task["contract_path"] = "../private"
        self.write()
        with self.assertRaisesRegex(Rejected, "^LEGACY_INVALID_ARTIFACT_REFERENCE$"):
            inspect_legacy_workspace(self.workspace)
        fixture = self.state / "tasks.json"
        fixture.unlink()
        try:
            fixture.symlink_to(self.state / "auth.json")
        except (NotImplementedError, OSError):
            self.skipTest("symlinks unavailable in this environment")
        with self.assertRaisesRegex(Rejected, "^LEGACY_UNSAFE_PATH$"):
            inspect_legacy_workspace(self.workspace)


    def invoke_copy_cli(self, *flags):
        return subprocess.run(
            [sys.executable, "-E", "-s", "-B", "-m", "scripts.inspect_legacy_copy",
             "--workspace", str(self.workspace), *flags],
            cwd=Path(__file__).resolve().parents[1], capture_output=True,
            text=True, encoding="utf-8", timeout=15,
        )

    def test_copy_cli_finishes_read_only_without_publishing_fingerprints(self):
        self.write()
        before = {p.relative_to(self.workspace): p.read_bytes()
                  for p in self.state.rglob("*") if p.is_file()}
        result = self.invoke_copy_cli("--isolated-copy")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        receipt = json.loads(result.stdout)
        self.assertEqual((receipt["outcome"], receipt["tasks_schema_version"],
                          receipt["counts"]["tasks"], receipt["migration_executed"]),
                         ("OBSERVED", 2, 1, False))
        for rejected in ("sha256", "private", "fixture-project", "auth.json", "T1"):
            self.assertNotIn(rejected, result.stdout)
        self.assertEqual(before, {p.relative_to(self.workspace): p.read_bytes()
                                  for p in self.state.rglob("*") if p.is_file()})

    def test_copy_cli_reports_consent_and_missing_artifact_distinctly(self):
        # Missing files cannot be probed until isolated-copy scope is affirmed.
        for flags, expected in (((), "ISOLATED_COPY_REQUIRED"),
                                (("--isolated-copy",), "LEGACY_MISSING_ARTIFACT")):
            self.write()
            self.contract.unlink(missing_ok=True)
            result = self.invoke_copy_cli(*flags)
            self.assertEqual((result.returncode, result.stderr), (1, ""))
            receipt = json.loads(result.stdout)
            self.assertEqual(receipt, {"outcome": "DENIED", "reason": expected,
                                      "validation": "read_only_preflight",
                                      "migration_executed": False})


if __name__ == "__main__":
    unittest.main()
