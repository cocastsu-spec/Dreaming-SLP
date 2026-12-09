from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from scripts import probe_orca_file_accessibility as probe
from scripts.probe_orca_owned_window import set_exact_window_state


class FileAccessibilityTests(TestCase):
    def test_window_handle_is_returned_only_while_same_unique_owner(self):
        change = Mock(return_value=True)
        def state(handle):
            self.assertEqual(handle, 91)
            return change.called
        self.assertEqual(set_exact_window_state(45, lambda: [90, 91], {90: 33, 91: 45}.get, state, change), 91)
        change.assert_called_once_with(91)
        owner = Mock(side_effect=[45, 45, 33])
        self.assertIsNone(set_exact_window_state(45, lambda: [91], owner, lambda _: True, change))

    def test_exact_marker_and_identity_are_required_without_forwarding_stdout(self):
        with TemporaryDirectory() as directory:
            path = Path(directory).resolve()
            exe = path / "System32/WindowsPowerShell/v1.0/powershell.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            rpc = (0, {"ok": True, "result": {"pluginKey": probe.KEY, "kind": "panel", "panelId": "slp-control"}})
            with patch.object(probe, "_rpc", return_value=rpc), \
                 patch.object(probe, "restore_fixture_window", return_value=91), \
                 patch.object(probe.subprocess, "run") as run:
                identity = Mock(side_effect=[True, True, False])
                run.return_value = subprocess.CompletedProcess([], 0, b"FILE_VIEW_UIA_MATCHED\n", b"")
                run_id = "a" * 8 + "-aaaa-aaaa-aaaa-" + "a" * 12
                neighbor_id = "b" * 8 + "-bbbb-bbbb-bbbb-" + "b" * 12
                args = ("orca", {"SystemRoot": str(path)}, 45, 1, run_id, neighbor_id, True)
                self.assertEqual(probe.observe_file_view(*args, identity=identity), "UIA_SCOPE_UNCONFIRMED")
                self.assertIsNone(probe.observe_file_view(*args, identity=lambda: True))
                self.assertEqual(run.call_args.args[0][-9:], ["91", "45", run_id, neighbor_id, "BRAVOFILE", "ALPHAFILE", "2",
                                                               "Xem file thay đổi", "Files"])
                run.return_value = subprocess.CompletedProcess([], 0, b"FILE_VIEW_UIA_TREE_ONLY\n", b"")
                self.assertEqual(probe.observe_file_view(*args, identity=lambda: True), probe.TREE_ONLY)
                run.return_value = subprocess.CompletedProcess([], 0, b"unverified receipt", b"")
                self.assertEqual(probe.observe_file_view(*args, identity=lambda: True), "UIA_FAILED")
                run.return_value = subprocess.CompletedProcess([], 10, b"unverified receipt", b"")
                self.assertEqual(probe.observe_file_view(*args, identity=lambda: True), "UIA_NEIGHBOR_VISIBLE")
                for rc, issue in [(7, "UIA_FILE_HEADING_UNCONFIRMED"), (12, "UIA_FILE_HEADING_OFFSCREEN"),
                                  (13, "UIA_RESULT_SCROLL_FAILED")]:
                    run.return_value = subprocess.CompletedProcess([], rc, b"unverified receipt", b"")
                    self.assertEqual(probe.observe_file_view(*args, identity=lambda: True), issue)
                run.return_value = subprocess.CompletedProcess([], 0, b"PEER_FALLBACK_UIA_MATCHED\n", b"")
                self.assertIsNone(probe.observe_file_view(*args, identity=lambda: True, peer_fallback=True))
                self.assertEqual(run.call_args.args[0][-2:], ["Kiểm tra Peer đang chạy", "PeerFallback"])
                self.assertEqual(probe.observe_file_view(*args, identity=lambda: True), "UIA_FAILED")
                run.return_value = subprocess.CompletedProcess([], 0, b"FILE_VIEW_UIA_MATCHED\n", b"")
                self.assertEqual(probe.observe_file_view(*args, identity=lambda: True, peer_fallback=True),
                                 "UIA_PEER_FALLBACK_UNCONFIRMED")
                run.return_value = subprocess.CompletedProcess([], 15)
                self.assertEqual(probe.observe_file_view(*args, identity=lambda: True, peer_fallback=True),
                                 "UIA_PEER_FALLBACK_STALE")
                run.return_value = subprocess.CompletedProcess([],0,b"FILE_STAGE_FILE_READBACK\nFILE_VIEW_UIA_MATCHED\n",b"")
                self.assertIsNone(probe.observe_file_view(*args,identity=lambda:True))
                run.return_value = subprocess.CompletedProcess([],0,b"arbitrary path\nFILE_VIEW_UIA_MATCHED\n",b"")
                self.assertEqual(probe.observe_file_view(*args,identity=lambda:True),"UIA_FAILED")
                run.side_effect = subprocess.TimeoutExpired([],50,output=b"FILE_STAGE_FILE_READBACK\nprivate output")
                self.assertEqual(probe.observe_file_view(*args,identity=lambda:True),"UIA_READ_TIMED_OUT_FILE_READBACK")
                run.side_effect = None
                run.reset_mock()
                self.assertEqual(probe.observe_file_view(*args, identity=lambda: False), "UIA_SCOPE_UNCONFIRMED")
                run.assert_not_called()
