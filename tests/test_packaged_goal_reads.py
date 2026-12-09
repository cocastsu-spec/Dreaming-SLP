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

    def test_packaged_stop_and_goal_keep_scope_after_restoring_a_checkpoint(self):
        with TemporaryDirectory(prefix="Dừng và phục hồi ") as folder:
            root = Path(folder).resolve()
            data, backups, dest, plugin = (root / name for name in ("Gốc", "Sao lưu", "Bản phục hồi", "Gói thử"))
            for directory in (data, backups, dest):
                directory.mkdir()
            stage(plugin, data, Path(sys.executable))

            def entry(module, *args, request=None):
                result = subprocess.run([sys.executable, "-B", "-E", "-s", "-X", "utf8", "-m",
                                         "dreaming_slp." + module, *args], cwd=plugin / "runtime",
                                        input=json.dumps(request).encode() + b"\n" if request is not None else None,
                                        capture_output=True, timeout=15)
                self.assertEqual(result.stderr, b"")
                return result.returncode, json.loads(result.stdout)

            def bridge(directory, run, operation, body, grant="read"):
                code, reply = entry("bridge", "--data", str(directory), "--subject", "owner",
                                    "--grant", f"{grant}@run/{run}",
                                    request={"schemaVersion": 1, "stream": f"run/{run}",
                                             "operation": operation, "body": body})
                self.assertEqual(code, 0)
                return reply

            def selection(directory, run):
                reply = bridge(directory, run, "OwnerSnapshot", {"stopPreflight": True})["result"]
                return {key: reply[key] for key in ("sequence", "generation", "storeInstance")}

            def stop(directory, run, selected):
                return bridge(directory, run, "OwnerStopRun",
                              {"version": selected["sequence"], "generation": selected["generation"],
                               "storeInstance": selected["storeInstance"], "key": "fixture-stop", "payload": {}},
                              grant="StopRun")

            absent_selection = {"sequence": 1, "generation": 1, "storeInstance": "a" * 32}
            self.assertEqual(stop(data, "A", absent_selection),
                             {"ok": False, "error": "RUN_STORE_UNAVAILABLE"})
            self.assertEqual(bridge(
                data, "A", "OwnerStopPeer",
                {"version": 1, "generation": 1, "storeInstance": "a" * 32, "key": "missing-peer",
                 "payload": {"taskId": "job", "peer": "fixture", "attempt": 1}}, grant="StopPeer"),
                {"ok": False, "error": "RUN_STORE_UNAVAILABLE"})
            self.assertEqual(list(data.iterdir()), [])

            db = data / "dreaming-slp.sqlite"
            kernel = Kernel(Store(db))
            for run in ("A", "B"):
                owner = Principal("owner", frozenset({f"CreateRun@run/{run}"}))
                kernel.command(owner, run, "CreateRun", {
                    "key": "create", "version": 0, "generation": 1,
                    "payload": {"lead": "lead", "supervisor": "supervisor", "objective": "disposable fixture"}})
            self.assertEqual(stop(data, "A", selection(data, "A"))["result"]["data"]["proof"], "NO_NATIVE_LAUNCH")
            before = {run: selection(data, run) for run in ("A", "B")}
            original = db.read_bytes()
            args = ("--data", str(data), "--backups", str(backups))
            code, receipt = entry("checkpoint_admin", *args, "capture", "stopped")
            self.assertEqual((code, receipt["ok"]), (0, True))
            code, receipt = entry("checkpoint_admin", *args, "restore", "stopped", "--destination-data", str(dest))
            self.assertEqual((code, receipt["nativeResume"], receipt["installedAcceptance"]),
                             (0, "NOT_RUN", "NOT_RUN"))

            self.assertEqual(stop(dest, "B", before["B"]), {"ok": False, "error": "STORE_INSTANCE_CHANGED"})
            for run, state in (("A", "STOPPED"), ("B", "WAITING_TASKS")):
                self.assertEqual(bridge(dest, run, "OwnerGoalStatus", before[run]),
                                 {"ok": False, "error": "STORE_INSTANCE_CHANGED"})
                fresh = selection(dest, run)
                self.assertNotEqual(fresh["storeInstance"], before[run]["storeInstance"])
                self.assertEqual((fresh["sequence"], fresh["generation"]),
                                 (before[run]["sequence"], before[run]["generation"]))
                self.assertEqual(bridge(dest, run, "OwnerGoalStatus", fresh)["result"]["status"], state)
                self.assertEqual(bridge(data, run, "OwnerGoalStatus", before[run])["result"]["status"], state)
            self.assertEqual(db.read_bytes(), original)
