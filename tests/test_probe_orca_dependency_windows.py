import base64
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import probe_orca_folder_goal as goal
from scripts.probe_orca_dependency_labels import BACKEND_UNVERIFIED, BLOCKED, READ, READY


class WindowsDependencyObservationTests(TestCase):
    run_id = "947c2b19-44d1-4939-a226-656a7bd0242c"

    def test_dependency_read_requires_exact_single_fixture_selection(self):
        for neighbor, sequence in (("NO_NEIGHBOR", 0), ("NO_NEIGHBOR", 2),
                                   ("22b70946-e77a-4c93-aefb-cb24b998edea", 1)):
            with self.subTest(neighbor=neighbor, sequence=sequence), patch.object(goal, "_observe_goal_window") as call:
                self.assertEqual(goal.observe_goal_ui(None, {}, 24, self.run_id, neighbor,
                    goal.BROWSER_DEPENDENCY_UI[0], sequence, identity=lambda: True), "UIA_SCOPE_UNCONFIRMED")
                call.assert_not_called()

    def test_dependency_read_accepts_only_its_phase_marker(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            exe = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            env = {"SystemRoot": str(root)}
            opened = {"pluginKey": goal.KEY, "kind": "panel", "panelId": "slp-control"}
            for phase in goal.BROWSER_DEPENDENCY_UI:
                with self.subTest(phase=phase), patch.object(goal, "restore_fixture_window", return_value=7), \
                        patch.object(goal, "_ok", return_value=opened), patch.object(goal, "_rpc"), \
                        patch.object(goal.subprocess, "run") as execute:
                    execute.return_value.returncode = 0
                    identity = lambda: True
                    execute.return_value.stdout = (phase + "_UIA_MATCHED\n").encode("ascii")
                    operation = lambda: goal.observe_goal_ui(None, env, 24, self.run_id,
                                                             "NO_NEIGHBOR", phase, 1, identity=identity)
                    self.assertIsNone(operation())
                    execute.assert_called_once()
                    self.assertEqual(execute.call_args.args[0][-6:], ["7", "24", self.run_id, "NO_NEIGHBOR", phase, "1"])
                    execute.return_value.stdout = b"GOAL_UIA_MATCHED\n"
                    self.assertIsNotNone(operation())

    def test_windows_labels_match_linux_exact_strings(self):
        windows = Path(goal.__file__).with_suffix(".ps1").read_text(encoding="utf-8")
        for label in (BACKEND_UNVERIFIED, BLOCKED, READ, READY):
            self.assertIn("Decode '" + base64.b64encode(label.encode()).decode() + "'", windows)

    def test_reopened_installer_maps_only_exact_dependency_observation(self):
        from scripts import probe_orca_folder_dependency as fixture
        from scripts import probe_orca_win11_install as win

        identity = ("owned", 24)
        handoff = {"run": self.run_id}
        cases = ((None, win.SERVER_DEPENDENCY_PASS), ("UIA_READ_TIMED_OUT", "UIA_READ_TIMED_OUT"))
        for issue, expected in cases:
            with self.subTest(issue=issue), patch.object(win, "local_status", return_value=("RUNTIME_REACHABLE", identity)), \
                    patch.object(goal, "observe_goal_ui", return_value=issue) as observe, \
                    patch.object(fixture, "inspect_installed_dependency") as inspect:
                def exercise(temp, env, saved, *, ui, identity):
                    self.assertIs(saved, handoff)
                    self.assertTrue(identity())
                    first = ui(self.run_id, "BLOCKED")
                    if first != "BROWSER_DEPENDENCY_BLOCKED_OBSERVED":
                        return first
                    return fixture.PASS if ui(self.run_id, "READY") == "BROWSER_DEPENDENCY_READY_OBSERVED" else "WRONG_PHASE"

                inspect.side_effect = exercise
                result = win.task_desktop("cli", {}, Path("temp"), desktop_identity=identity, candidate="a"*40,
                                           folder_task=True, handoff=handoff, reopened=True, browser_dependency=True)
                self.assertEqual(result, expected)
                calls = [call.args[-4:] for call in observe.call_args_list]
                self.assertEqual(calls, [(self.run_id, "NO_NEIGHBOR", goal.BROWSER_DEPENDENCY_UI[0], 1)] +
                    ([(self.run_id, "NO_NEIGHBOR", goal.BROWSER_DEPENDENCY_UI[1], 1)] if issue is None else []))

    def test_fixture_flag_cannot_use_workstation_or_share_another_probe(self):
        from scripts import probe_orca_win11_install as win
        with self.assertRaises(ValueError):
            win.probe(Path("setup"), Path("temp"), {}, browser_dependency=True)
        with self.assertRaises(ValueError):
            win.probe(Path("setup"), Path("temp"), {}, server_x64=True, browser_dependency=True, quota_model=True)
