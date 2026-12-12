import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import probe_orca_folder_file_view as probe
from scripts.probe_orca_worktree_changes import create_repo


def fixture(i, committed=False):
    count = "2  CHUA COMMIT: 0" if committed else "0  CHUA COMMIT: 2"
    return f"{probe.OBJECTIVES[i]}\nFile Changes\nDA COMMIT: {count}\nSHAREDFILE.md\n{probe.MARKERS[i]}.md\n"


class InstalledFileViewPixelTests(unittest.TestCase):
    def test_pixel_reader_preserves_separate_operation_and_process_deadlines(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            exe = root/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            env = {"SystemRoot":str(root)}
            image = root/"fixture.png"
            for code, reason in ((10,"FILE_OPEN"), (11,"STREAM_OPEN"), (12,"DECODER"),
                                 (13,"BITMAP"), (14,"RECOGNITION")):
                with self.subTest(code=code), patch.object(probe.subprocess,"run",return_value=SimpleNamespace(
                        returncode=code, stdout=b"private child details")) as launch:
                    self.assertEqual(probe._pixels(image,env,mode="Quota"),("OCR_"+reason+"_TIMED_OUT",None))
                    launch.assert_called_once()
                    self.assertEqual(launch.call_args.args[0][-1],"Quota")
                    self.assertEqual(launch.call_args.kwargs["timeout"],45)
            with patch.object(probe.subprocess,"run",side_effect=subprocess.TimeoutExpired("fixture",45)) as launch:
                self.assertEqual(probe._pixels(image,env),("OCR_PROCESS_TIMED_OUT",None))
                launch.assert_called_once()

    def test_requires_positive_scope_shared_row_count_and_own_row(self):
        for i in range(2):
            with self.subTest(i=i):
                text = fixture(i)
                self.assertTrue(probe.pixel_matches(text, i))
                self.assertFalse(probe.pixel_matches(text, 1 - i))
                self.assertEqual(probe.pixel_result("", i), "NO_FIXTURE_TOKENS")
                self.assertEqual(probe.pixel_result("DREAMING SLP", i), "RUN_HEADING_UNVERIFIED_SHELL_SEEN")
                self.assertEqual(probe.pixel_result("FILE CHANGES", i), "RUN_HEADING_UNVERIFIED_LIST_SEEN")
                self.assertEqual(probe.pixel_result(text.replace("File Changes", ""), i), "LIST_HEADING_UNVERIFIED")
                self.assertEqual(probe.pixel_result(text.replace("COMMIT: 2", ""), i), "COUNTS_UNVERIFIED")
                self.assertEqual(probe.pixel_result(text + probe.MARKERS[1-i], i), "NEIGHBOR_MARKER_VISIBLE")
                for token in (probe.OBJECTIVES[i], "SHAREDFILE.md", "COMMIT: 2", probe.MARKERS[i]):
                    self.assertFalse(probe.pixel_matches(text.replace(token, ""), i))
                self.assertFalse(probe.pixel_matches(text.replace("\nSHAREDFILE.md\n", "\nSHAREDFILE.md "), i))
                self.assertFalse(probe.pixel_matches(text + probe.MARKERS[1-i] + ".md\n", i))
                self.assertFalse(probe.pixel_matches(text + probe.MARKERS[i] + ".md\n", i))
                self.assertFalse(probe.pixel_matches(text, i, committed=True))
                self.assertTrue(probe.pixel_matches(fixture(i, True), i, committed=True))
                self.assertFalse(probe.pixel_matches(fixture(i, True), i))


    def test_compact_raster_requires_exact_run_task_attempt_and_no_neighbor_result(self):
        run = "abcdef01-2345-4678-aaaa-123456abcdef"
        neighbor = "abcdef01-2345-4678-aaaa-654321abcdef"
        scope = f"Run {run} · Task same-task · Lần giao 1"
        text = fixture(0).replace(probe.OBJECTIVES[0], scope)
        self.assertIsNone(probe.pixel_result(text, 0, run=run, neighbor_run=neighbor))
        self.assertIsNone(probe.pixel_result(text.replace("-aaaa-", "-\naaaa-"), 0, run=run, neighbor_run=neighbor))
        for wrong in (text.replace(run, neighbor), text.replace("same-task", "other-task"),
                      text.replace("giao 1", "giao 2"), text + scope.replace(run, neighbor)):
            self.assertEqual(probe.pixel_result(wrong, 0, run=run, neighbor_run=neighbor), "RUN_SCOPE_UNCONFIRMED")
        self.assertEqual(probe.pixel_result(text + probe.MARKERS[1], 0, run=run, neighbor_run=neighbor),
                         "NEIGHBOR_MARKER_VISIBLE")


    def test_durably_selected_compact_raster_requires_exact_task_and_witness_files(self):
        run = "abcdef01-2345-4678-aaaa-123456abcdef"
        neighbor = "abcdef01-2345-4678-aaaa-654321abcdef"
        other = "abcdef01-2345-4678-aaaa-010101010101"
        scope = "Run [unreadable] · Task same-task · Lần giao 1"
        text = fixture(0).replace(probe.OBJECTIVES[0], scope)
        def observed(value):
            return probe.pixel_result(value, 0, run=run, neighbor_run=neighbor, selection_bound=True)
        self.assertIsNone(observed(text))
        for wrong in (neighbor, other):
            self.assertEqual(observed(text.replace("[unreadable]", wrong)), "CONFLICTING_RUN_SCOPE")
        self.assertEqual(observed(text.replace("giao 1", "giao 2")), "TASK_ATTEMPT_UNCONFIRMED")
        self.assertEqual(observed(text + scope), "TASK_ATTEMPT_UNCONFIRMED")
        self.assertEqual(observed(text.replace("ALPHAFILE.md", "")), "ROWS_UNVERIFIED")
        self.assertEqual(observed(text + probe.MARKERS[1]), "NEIGHBOR_MARKER_VISIBLE")

    def test_calibration_preserves_the_failed_positive_check(self):
        for text, outcome in [(fixture(1), None), ("", "OCR_CALIBRATION_NO_FIXTURE_TOKENS"),
                              (fixture(1).replace("COMMIT: 2", ""), "OCR_CALIBRATION_COUNTS_UNVERIFIED")]:
            with self.subTest(outcome=outcome), TemporaryDirectory() as folder:
                with patch.object(probe, "_pixels", return_value=(None, text)):
                    self.assertEqual(probe.calibrate_file_ocr(Path(folder), {}), outcome)

    def test_reopen_checks_fixture_and_does_not_refresh_inside_live_actions(self):
        with TemporaryDirectory() as folder:
            temp = Path(folder).resolve()
            fixture_path = temp / "Kho Git thử"
            fixture_path.mkdir()
            profile = temp / "primary" / "profile"
            root = profile / "dreaming-slp-runtime-v1" / "runbox"
            root.mkdir(parents=True)
            env = {**os.environ, "ORCA_USER_DATA_PATH": str(profile)}
            repo = create_repo(fixture_path, env)
            base = probe._git(repo, env, "rev-parse", "HEAD").decode().strip()
            box = probe.Runbox(repo, root)
            paths = [box.allocate("pixels-" + str(i), base) for i in range(2)]
            for i, path in enumerate(paths):
                (path / probe.SHARED).write_bytes(str(i).encode())
            ids = ["run-a", "run-b"]
            seeded = [{"storeInstance": "a" * 32, "sequence": 3, "stream": "run/" + run} for run in ids]
            handoff = {"repo": repo, "root": root, "runs": ids, "paths": paths, "base": base, "seeded": seeded,
                       "statuses": [probe._git(path, env, "status", "--porcelain") for path in paths],
                       "heads": [probe._git(path, env, "rev-parse", "HEAD") for path in paths]}
            captures = []
            selected_run = [ids[1]]
            def capture(image, actions):
                captures.append((image.stem, actions))
                if actions and actions[0]["press"]["text"] in ids:
                    selected_run[0] = actions[0]["press"]["text"]
            states = iter([(1, False), (0, False), (0, True), (1, False)])
            def pixels(image, _env):
                target, committed = next(states)
                return None, fixture(target, committed)
            # Keep fixture landmarks private, but use real independent Git worktrees and commit.
            with patch.object(probe, "runs_at", return_value=ids), \
                    patch.object(probe, "plugin_data", side_effect=lambda *_: {
                        "portable.runs.v1": ids, "portable.last-open-run.v1": {
                            "run": selected_run[0], "storeInstance": "a" * 32}}), \
                    patch.object(probe, "_owner_snapshot", side_effect=lambda _d, _data, _env, run, **_: seeded[ids.index(run)]), \
                    patch.object(probe, "_panel_result", return_value=True), \
                    patch.object(probe, "shot_issue", return_value=None):
                before_read = unittest.mock.Mock(return_value="AT_SPI_PEER_FALLBACK_UNCONFIRMED")
                self.assertEqual(probe.inspect_reopened_file_view(
                    temp, env, prepare=lambda: True, capture=capture, handoff=handoff, stage="b",
                    before_read=before_read), "FILE_VIEW_AT_SPI_PEER_FALLBACK_UNCONFIRMED")
                before_read.assert_called_once_with(1,ids[1],ids[0],False)
                self.assertTrue(all(actions is None for _, actions in captures))
                captures.clear()
                forged = {**handoff, "base": "0" * 40}
                self.assertEqual(probe.inspect_reopened_file_view(temp,env,prepare=lambda: True,
                                 capture=capture, handoff=forged, stage="b", pixels=pixels, calibrate=lambda *_: None), "FILE_VIEW_REOPEN_FIXTURE_CHANGED")
                self.assertEqual(captures, [])
                expected_diagnostic = "FILE_VIEW_OCR_CALIBRATION_COUNTS_UNVERIFIED__B_COUNTS_UNVERIFIED"
                self.assertEqual(probe.inspect_reopened_file_view(temp,env,prepare=lambda: True,
                                 capture=capture, handoff=handoff, stage="b",
                                 pixels=lambda *_: (None, fixture(1).replace("COMMIT: 2", "")),
                                 calibrate=lambda *_: "OCR_CALIBRATION_COUNTS_UNVERIFIED"), expected_diagnostic)
                self.assertEqual(selected_run[0], ids[1])
                self.assertEqual([actions[0]["press"]["text"] for _, actions in captures if actions],
                                 ["Xem file thay đổi"])
                captures.clear()
                accessible = unittest.mock.Mock(return_value="UIA_NEIGHBOR_VISIBLE")
                self.assertEqual(probe.inspect_reopened_file_view(temp,env,prepare=lambda: True,
                                 capture=capture, handoff=handoff, stage="b", pixels=pixels,
                                 calibrate=lambda *_: self.fail("not an OCR test"), accessible=accessible),
                                 "FILE_VIEW_B_UIA_NEIGHBOR_VISIBLE")
                accessible.assert_called_once_with(1, ids[1], ids[0], False)
                self.assertEqual(selected_run[0], ids[1])
                def changed_selection(*_):
                    selected_run[0] = ids[0]
                self.assertEqual(probe.inspect_reopened_file_view(
                    temp, env, prepare=lambda: True, capture=capture, handoff=handoff,
                    stage="b", accessible=changed_selection), "FILE_VIEW_B_SELECTION_CHANGED")
                selected_run[0] = ids[1]
                self.assertTrue(all(actions is None for _, actions in captures))
                captures.clear()
                for stage, outcome in [("b", probe.A_READY), ("a", probe.B_COMMIT_READY), ("b-after", probe.PASS)]:
                    self.assertEqual(probe.inspect_reopened_file_view(temp,env,prepare=lambda: True,
                                     capture=capture, handoff=handoff, stage=stage, pixels=pixels, calibrate=lambda *_: None), outcome)
                for observed, outcome in [(probe.TREE_ONLY, probe.TREE_PASS), (None, probe.TREE_PASS),
                                          ("UIA_NEIGHBOR_VISIBLE", "FILE_VIEW_B_AFTER_UIA_NEIGHBOR_VISIBLE")]:
                    self.assertEqual(probe.inspect_reopened_file_view(temp,env,prepare=lambda: True,
                                     capture=capture, handoff=handoff, stage="b-after",
                                     accessible=lambda *_: observed), outcome)
            self.assertIsNone(captures[0][1])
            self.assertEqual([actions[0]["press"]["text"] for _, actions in captures if actions], [
                "Xem file thay đổi", "run-a", "Xem file thay đổi", "Xem file thay đổi", "run-b", "Xem file thay đổi"])
            self.assertTrue(all(len(actions) == 1 for _, actions in captures if actions))
            self.assertEqual(probe._git(paths[1],env,"status","--porcelain"), handoff["statuses"][1])
