from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import probe_orca_win11_install as proof


class InstalledWindowsProbeTests(unittest.TestCase):
    def test_only_dedicated_public_branch_windows11_native_runner_is_admitted(self):
        windows11 = SimpleNamespace(major=10, product_type=1, build=26100)
        self.assertTrue(proof.admitted_host(proof.CI, windows11, 0, 0xAA64))
        self.assertFalse(proof.admitted_host(proof.CI, windows11, 0x8664, 0xAA64))
        self.assertFalse(proof.admitted_host(proof.CI, windows11, 0, 0x8664))
        for key in proof.CI:
            self.assertFalse(proof.admitted_host({**proof.CI,key:"other"}, windows11, 0, 0xAA64), key)
        self.assertFalse(proof.admitted_host(proof.CI, SimpleNamespace(major=10, product_type=3, build=26100), 0, 0xAA64))
        self.assertFalse(proof.admitted_host(proof.CI, SimpleNamespace(major=10, product_type=1, build=19044), 0, 0xAA64))

    def test_server_guard_requires_native_server_2025_and_disposable_host(self):
        server = SimpleNamespace(major=10, product_type=3, build=26100)
        env = {**proof.CI, "RUNNER_ARCH":"X64"}
        self.assertTrue(proof.admitted_server(env, server, 0, 0x8664))
        self.assertFalse(proof.admitted_server(env, server, 0x8664, 0xAA64))
        self.assertFalse(proof.admitted_server(env, SimpleNamespace(major=10, product_type=1, build=26100),
                                                0, 0x8664))
        self.assertFalse(proof.admitted_server(env, SimpleNamespace(major=10, product_type=3, build=20348),
                                                0, 0x8664))
        for key in env:
            self.assertFalse(proof.admitted_server({**env,key:"other"}, server, 0, 0x8664), key)

    def test_server_rejects_wrong_architecture_setup_before_launch(self):
        with TemporaryDirectory() as folder, patch.object(proof.subprocess, "run") as launch:
            temp = Path(folder).resolve()
            setup = temp / "orca-install-input" / "orca-windows-setup-arm64.exe"
            setup.parent.mkdir()
            setup.write_bytes(b"not an x64 fixture")
            self.assertEqual(proof.probe(setup, temp, {}, server_x64=True),
                             ("WINDOWS_SERVER_2025_X64_SETUP_MISMATCH", False))
            with self.assertRaises(ValueError):
                proof.probe(setup, temp, {}, server_x64=True, task_form=True)
            launch.assert_not_called()

    def test_task_actions_require_the_owned_desktop_and_live_task_receipt(self):
        with patch.object(proof, "inspect_desktop_panel") as panel, \
                patch.object(proof, "local_status", return_value=("RUNTIME_REACHABLE", ("fixture", 25))) as status:
            self.assertEqual(proof.task_desktop("cli", {}, None, desktop_pid=22, candidate="a"*40),
                             "LIVE_TASK_DESKTOP_IDENTITY_UNCONFIRMED")
            panel.assert_not_called()
            status.return_value = ("RUNTIME_REACHABLE", ("fixture", 22))
            panel.return_value = proof.TASK_PASS
            self.assertEqual(proof.task_desktop("cli", {}, None, desktop_pid=22, candidate="a"*40), proof.TASK_PASS)
            self.assertEqual(panel.call_args.kwargs["worker_success"], "CI_LIVE_PANEL_TASK_HANDOFF_OBSERVED")
            self.assertTrue(panel.call_args.kwargs["worker_probe"].keywords["configured"])

    def test_nsis_destination_is_absolute_last_and_unquoted(self):
        exe = PureWindowsPath(r"C:\Fixture Source\Orca Setup.exe")
        destination = PureWindowsPath(r"C:\Fixture Temp\Orca Install")
        self.assertEqual(proof.installer_command(exe, destination),
                         r'"C:\Fixture Source\Orca Setup.exe" /S /D=C:\Fixture Temp\Orca Install')
        for bad in (PureWindowsPath("relative"), PureWindowsPath('C:/unexpected"/folder')):
            with self.assertRaises(ValueError):
                proof.installer_command(exe, bad)
        self.assertNotIn("/NCRC", proof.installer_command(exe, destination))

    def test_setup_digest_mismatch_stops_before_process_creation(self):
        with TemporaryDirectory() as folder, patch.object(proof.subprocess, "run") as launch:
            temporary = Path(folder).resolve()
            setup = temporary / "orca-install-input" / "orca-windows-setup-arm64.exe"
            setup.parent.mkdir()
            setup.write_bytes(b"not the official setup")
            self.assertEqual(proof.probe(setup, temporary, {}), ("WINDOWS_11_ARM64_SETUP_MISMATCH", False))
            launch.assert_not_called()
