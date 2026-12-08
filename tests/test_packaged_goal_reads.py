"""The built Goal Status entry point observes only committed Run state."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Store
from scripts.stage_orca import stage


class PackagedGoalReadTests(unittest.TestCase):
    def test_goal_reader_leaves_absent_store_untouched_and_reads_while_writer_held(self):
        with TemporaryDirectory(prefix="Mục tiêu thử ") as folder:
            root = Path(folder).resolve()
            data, plugin = root / "Dữ liệu", root / "Gói thử"
            data.mkdir()
            stage(plugin, data, Path(sys.executable))
            db_path = data / "dreaming-slp.sqlite"

            def goal(operation, body, subject="human"):
                request = {"schemaVersion": 1, "stream": "run/A", "operation": operation, "body": body}
                done = subprocess.run([sys.executable, "-B", "-E", "-s", "-X", "utf8", "-m", "dreaming_slp.bridge",
                                       "--data", str(data), "--subject", subject, "--grant", "read@run/A"],
                                      cwd=plugin / "runtime", input=json.dumps(request).encode() + b"\n",
                                      capture_output=True, timeout=5, check=True)
                self.assertEqual(done.stderr, b"")
                self.assertNotIn(b"private neighboring goal", done.stdout)
                return json.loads(done.stdout)

            selection = {"sequence": 1, "generation": 1, "storeInstance": "a" * 32}
            absent = {"ok": False, "error": "RUN_STORE_UNAVAILABLE"}
            self.assertEqual(goal("GoalStatus", {}), absent)
            self.assertEqual(goal("OwnerGoalStatus", selection), absent)
            self.assertEqual(list(data.iterdir()), [])

            store = Store(db_path)
            kernel = Kernel(store)
            owner = Principal("human", frozenset({"CreateRun@run/A", "CreateRun@run/B", "read@run/A", "RequestTask@run/A"}))
            for run, objective in (("A", "fixture goal"), ("B", "private neighboring goal")):
                kernel.command(owner, run, "CreateRun", {
                    "key": "create", "version": 0, "generation": 1,
                    "payload": {"lead": "lead", "supervisor": "supervisor", "objective": objective}})
            snap = store.snapshot(owner, "run/A", include_instance=True)
            selection = {key: snap[key] for key in selection}
            self.assertEqual(goal("OwnerGoalStatus", selection, "outsider"),
                             {"ok": False, "error": "SCOPE_DENIED"})

            with store.transaction() as writer:
                kernel.command(owner, "A", "RequestTask", {
                    "key": "request", "version": 1, "generation": 1,
                    "payload": {"requestId": "r", "goal": "test", "scope": "fixture",
                                "output": "report", "criteria": ["verify"], "paths": []}},
                    connection=writer)
                committed = goal("OwnerGoalStatus", selection)["result"]
                self.assertEqual((committed["sequence"], committed["status"]), (1, "WAITING_TASKS"))
                self.assertEqual(goal("GoalStatus", {})["result"]["status"], "WAITING_TASKS")

            self.assertEqual(goal("OwnerGoalStatus", selection), {"ok": False, "error": "STALE_GOAL_STATUS"})
            selection["sequence"] = 2
            self.assertEqual(goal("OwnerGoalStatus", selection)["result"]["status"], "WAITING_LEAD_REQUESTS")
            store.rotate_restored_instance(Principal("restore", frozenset({"checkpoint.restore@system"})))
            self.assertEqual(goal("OwnerGoalStatus", selection), {"ok": False, "error": "STORE_INSTANCE_CHANGED"})
