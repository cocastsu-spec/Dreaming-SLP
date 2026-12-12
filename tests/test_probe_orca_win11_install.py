from contextlib import redirect_stdout
import io
import json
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

    def test_task_actions_require_exact_owned_identity_and_live_task_receipt(self):
        owned = ("fixture",22)
        ready = ("RUNTIME_REACHABLE",owned)
        offline = ("RUNTIME_UNREACHABLE",None)
        for observations, success in (
            ([ready], True),
            ([offline,ready], True),
            ([offline,offline], False),
            ([("RUNTIME_REACHABLE",("different-runtime",22))], False),
            ([("RUNTIME_REACHABLE",("fixture",25))], False),
        ):
            with self.subTest(observations=observations), patch.object(proof,"inspect_desktop_panel") as panel, \
                 patch.object(proof,"local_status",side_effect=observations) as status, \
                 patch("scripts.probe_orca_windows_runtime.time.sleep") as pause:
                panel.return_value=proof.TASK_PASS
                result=proof.task_desktop("cli",{},None,desktop_identity=owned,candidate="a"*40)
                self.assertEqual(result,proof.TASK_PASS if success else "LIVE_TASK_DESKTOP_IDENTITY_UNCONFIRMED")
                self.assertEqual(panel.call_count,int(success))
                self.assertEqual(status.call_count,len(observations))
                self.assertEqual(pause.call_count,int(len(observations)==2))
                if success:
                    self.assertEqual(panel.call_args.kwargs["worker_success"],"CI_LIVE_PANEL_TASK_HANDOFF_OBSERVED")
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

    def test_server_two_run_task_uses_server_installer_and_owned_reopen(self):
        with TemporaryDirectory() as folder:
            temp = Path(folder).resolve()
            setup = temp / "orca-install-input" / proof.SERVER_PINS[0]
            setup.parent.mkdir()
            setup.touch()

            def install(_command, **kwargs):
                destination = kwargs["cwd"] / "Orca Install"
                cli = destination / "resources" / "bin" / "orca.exe"
                cli.parent.mkdir(parents=True)
                for path in (cli, destination / "Orca.exe", destination / "Uninstall Orca.exe"):
                    path.touch()
                return SimpleNamespace(returncode=0)

            with patch.object(proof, "digest", side_effect=proof.SERVER_PINS[1:]) as pin, \
                    patch.object(proof.subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True), \
                    patch.object(proof.subprocess, "run", side_effect=install), \
                    patch.object(proof, "inspect_runtime", return_value=proof.FOLDER_TWO_TASK_PASS) as runtime:
                result = proof.probe(setup, temp, {"GITHUB_SHA": "a"*40}, server_x64=True, two_runs=True)
        self.assertEqual(result, (proof.SERVER_TWO_TASK_PASS, True))
        self.assertEqual(pin.call_count, 3)
        first = runtime.call_args.kwargs["worker"]
        second = runtime.call_args.kwargs["reopen_worker"]
        self.assertTrue(first.keywords["two_runs"])
        self.assertTrue(first.keywords["folder_task"])
        self.assertTrue(second.keywords["reopened"])
        self.assertIs(first.keywords["handoff"], second.keywords["handoff"])
        self.assertTrue(runtime.call_args.kwargs["bind_desktop_identity"])

    def test_memory_delete_does_not_claim_workstation_acceptance(self):
        outcomes = [(proof.SERVER_MEMORY_DELETE_PASS,True),("MEMORY_DELETE_OPEN_UIA_UNCONFIRMED",False)]
        for outcome, success in outcomes:
            with self.subTest(outcome=outcome), \
                    patch("sys.argv",["fixture","--server-x64-folder-bot-memory-delete","setup.exe"]), \
                    patch.object(proof.sys,"platform","win32"), \
                    patch.object(proof.sys,"getwindowsversion",return_value=SimpleNamespace(),create=True), \
                    patch.object(proof,"machine_pair",return_value=(0,0x8664)), \
                    patch.object(proof,"admitted_server",return_value=True), \
                    patch.dict(proof.os.environ,{"RUNNER_TEMP":"fixture","GITHUB_SHA":"a"*40}), \
                    patch.object(proof,"probe",return_value=(outcome,True)) as inspect, \
                    redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(proof.main(),0 if success else 2)
            self.assertTrue(inspect.call_args.kwargs["bot_memory_delete"])
            self.assertTrue(inspect.call_args.kwargs["server_x64"])
            report = json.loads(stdout.getvalue())
            self.assertEqual(report["botMemoryDelete"],
                "STALE_CONFIRMATION_REJECTED_FRESH_TARGET_TOMBSTONED_NEIGHBOR_RETAINED" if success else "NOT_RUN")
            self.assertEqual(report["botMemoryDeleteRecovery"],
                "OLDER_CHECKPOINT_RESTORED_WITH_EXACT_TOMBSTONE_AFTER_REINDEX" if success else "NOT_RUN")
            self.assertEqual(report["windows11X64Workstation"],"NOT_RUN")
            self.assertEqual(report["windowsAcceptance"],"NOT_RUN")

    def test_retention_fixture_is_separate_from_any_workstation_acceptance(self):
        with patch("sys.argv",["fixture","--server-x64-task-retention","setup.exe"]), \
                patch.object(proof.sys,"platform","win32"), \
                patch.object(proof.sys,"getwindowsversion",return_value=SimpleNamespace(),create=True), \
                patch.object(proof,"machine_pair",return_value=(0,0x8664)), \
                patch.object(proof,"admitted_server",return_value=True), \
                patch.dict(proof.os.environ,{"RUNNER_TEMP":"fixture","GITHUB_SHA":"a"*40}), \
                patch.object(proof,"probe",return_value=(proof.SERVER_RETENTION_PASS,True)) as inspect, \
                redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(proof.main(),0)
        self.assertTrue(inspect.call_args.kwargs["retention"])
        self.assertTrue(inspect.call_args.kwargs["server_x64"])
        self.assertFalse(inspect.call_args.kwargs["file_view"])
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["worktreeRetention"],"STOPPED_DIRTY_RUN_RETAINED_CLEAN_NEIGHBOR_RELEASED")
        self.assertEqual(report["worktreeRetainedArtifacts"],"BOTH_PRIVATE_FIXTURE_ARTIFACT_DIGESTS_UNCHANGED_NO_EXPORT")
        self.assertEqual(report["worktreeSnapshotRecovery"],"STOPPED_RUN_CHECKOUT_RESTORED_TO_FRESH_UNBOUND_ALLOCATION")
        self.assertEqual(report["worktreeRecoveryChanges"],"TRACKED_EDIT_AND_DELETION_PLUS_UNTRACKED_FILE")
        self.assertEqual(report["installedX64"],"WINDOWS_SERVER_ONLY")
        self.assertEqual(report["windowsAcceptance"],"NOT_RUN")
        self.assertEqual(report["provider"],"NOT_RUN")

    def test_scripted_quota_cannot_be_reported_as_native_or_workstation(self):
        with patch("sys.argv",["fixture","--server-x64-folder-quota-scripted","setup.exe"]), \
                patch.object(proof.sys,"platform","win32"), \
                patch.object(proof.sys,"getwindowsversion",return_value=SimpleNamespace(),create=True), \
                patch.object(proof,"machine_pair",return_value=(0,0x8664)), \
                patch.object(proof,"admitted_server",return_value=True), \
                patch.dict(proof.os.environ,{"RUNNER_TEMP":"fixture","GITHUB_SHA":"a"*40}), \
                patch.object(proof,"probe",return_value=(proof.SERVER_QUOTA_SCRIPTED_PASS,True)) as inspect, \
                redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(proof.main(),0)
        self.assertTrue(inspect.call_args.kwargs["server_x64"])
        self.assertTrue(inspect.call_args.kwargs["quota_scripted"])
        self.assertFalse(inspect.call_args.kwargs["quota_model"])
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["scriptedQuotaModel"],"TWO_EXACT_RESULT_ROWS_NO_CACHE_OR_ACCOUNT_CHANGE")
        self.assertEqual(report["cachedQuotaModel"],"NOT_RUN")
        self.assertEqual(report["windowsAcceptance"],"NOT_RUN")
        self.assertEqual(report["humanPhysicalInput"],"NOT_RUN")

    def test_installer_does_not_remove_fixture_while_owned_exit_is_unconfirmed(self):
        with TemporaryDirectory() as folder:
            temp = Path(folder).resolve()
            setup = temp / "orca-install-input" / proof.SERVER_PINS[0]
            setup.parent.mkdir()
            setup.touch()

            def install(_command, **kwargs):
                destination = kwargs["cwd"] / "Orca Install"
                cli = destination / "resources" / "bin" / "orca.exe"
                cli.parent.mkdir(parents=True)
                for path in (cli, destination / "Orca.exe", destination / "Uninstall Orca.exe"):
                    path.touch()
                return SimpleNamespace(returncode=0)

            preserved = []
            def uncertain(_cli, runtime_root, _env, **_kwargs):
                marker = runtime_root / "fixture-still-owned"
                marker.touch()
                preserved.append(marker)
                raise proof.OwnedProcessNotStopped()

            with patch.object(proof,"digest",side_effect=proof.SERVER_PINS[1:]), \
                 patch.object(proof.subprocess,"CREATE_NEW_PROCESS_GROUP",512,create=True), \
                 patch.object(proof.subprocess,"run",side_effect=install), \
                 patch.object(proof,"inspect_runtime",side_effect=uncertain), \
                 patch.object(proof,"_cleanup",wraps=proof._cleanup) as cleanup:
                self.assertEqual(proof.probe(setup,temp,{},server_x64=True),
                                 ("WINDOWS_SERVER_2025_X64_OWNED_PROCESS_STOP_UNCONFIRMED",True))
                cleanup.assert_not_called()
                self.assertTrue(preserved[0].is_file())

    def test_server_two_run_stop_uses_owned_reopen_and_server_only_receipt(self):
        outcome = "WINDOWS_SERVER_2025_X64_INSTALLED_FOLDER_PLUGIN_TWO_RUN_STOP_OBSERVED"
        with TemporaryDirectory() as folder:
            temp = Path(folder).resolve()
            setup = temp / "orca-install-input" / proof.SERVER_PINS[0]
            setup.parent.mkdir()
            setup.touch()

            def install(_command, **kwargs):
                destination = kwargs["cwd"] / "Orca Install"
                cli = destination / "resources" / "bin" / "orca.exe"
                cli.parent.mkdir(parents=True)
                for path in (cli, destination / "Orca.exe", destination / "Uninstall Orca.exe"):
                    path.touch()
                return SimpleNamespace(returncode=0)

            with patch.object(proof,"digest",side_effect=proof.SERVER_PINS[1:]), \
                    patch.object(proof.subprocess,"CREATE_NEW_PROCESS_GROUP",512,create=True), \
                    patch.object(proof.subprocess,"run",side_effect=install), \
                    patch.object(proof,"inspect_runtime",return_value=proof.FOLDER_TWO_STOP_PASS) as runtime:
                self.assertEqual(proof.probe(setup,temp,{"GITHUB_SHA":"a"*40},server_x64=True,stop=True),
                                 (outcome,True))
            self.assertTrue(runtime.call_args.kwargs["worker"].keywords["two_runs"])
            self.assertTrue(runtime.call_args.kwargs["reopen_worker"].keywords["stop"])
            self.assertTrue(runtime.call_args.kwargs["bind_desktop_identity"])
        with patch("sys.argv",["fixture","--server-x64-folder-two-run-stop","setup.exe"]), \
                patch.object(proof.sys,"platform","win32"), \
                patch.object(proof.sys,"getwindowsversion",return_value=SimpleNamespace(),create=True), \
                patch.object(proof,"machine_pair",return_value=(0,0x8664)), \
                patch.object(proof,"admitted_server",return_value=True), \
                patch.dict(proof.os.environ,{"RUNNER_TEMP":"fixture","GITHUB_SHA":"a"*40}), \
                patch.object(proof,"probe",return_value=(outcome,True)) as probe, \
                redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(proof.main(),0)
        row=json.loads(stdout.getvalue())
        self.assertTrue(probe.call_args.kwargs["server_x64"])
        self.assertTrue(probe.call_args.kwargs["stop"])
        self.assertEqual(row["runStop"],"CANCEL_NO_CHANGE_CONFIRM_NO_NATIVE_LAUNCH")
        for key,value in (("installedX64","WINDOWS_SERVER_ONLY"),("provider","NOT_RUN"),
                          ("windows11X64Workstation","NOT_RUN"),("windowsAcceptance","NOT_RUN")):
            self.assertEqual(row[key],value)

    def test_server_file_view_uses_server_installer_and_all_three_owned_reopens(self):
        from scripts.probe_orca_folder_file_view import A_READY, B_COMMIT_READY, REOPEN_READY

        with TemporaryDirectory() as folder:
            temp = Path(folder).resolve()
            setup = temp / "orca-install-input" / proof.SERVER_PINS[0]
            setup.parent.mkdir()
            setup.touch()

            def install(_command, **kwargs):
                destination = kwargs["cwd"] / "Orca Install"
                cli = destination / "resources" / "bin" / "orca.exe"
                cli.parent.mkdir(parents=True)
                for path in (cli, destination / "Orca.exe", destination / "Uninstall Orca.exe"):
                    path.touch()
                return SimpleNamespace(returncode=0)

            with patch.object(proof, "digest", side_effect=proof.SERVER_PINS[1:]) as pin, \
                    patch.object(proof.subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True), \
                    patch.object(proof.subprocess, "run", side_effect=install), \
                    patch.object(proof, "inspect_runtime", return_value=proof.FILE_VIEW_PASS) as runtime:
                result = proof.probe(setup, temp, {"GITHUB_SHA": "a"*40}, server_x64=True, file_view=True)
        self.assertEqual(result, (proof.SERVER_FILE_VIEW_PASS, True))
        self.assertEqual(pin.call_count, 3)
        args = runtime.call_args.kwargs
        self.assertTrue(args["bind_desktop_identity"])
        self.assertIs(args["worker"].func, proof.task_desktop)
        self.assertTrue(args["worker"].keywords["file_view"])
        self.assertEqual(args["reopen_after"], REOPEN_READY)
        self.assertEqual([phase for phase, _ in args["additional_reopens"]], [A_READY, B_COMMIT_READY])
        for worker in [args["reopen_worker"], *(worker for _, worker in args["additional_reopens"])]:
            self.assertTrue(worker.keywords["reopened"])
            self.assertIs(worker.keywords["handoff"], args["worker"].keywords["handoff"])

    def test_server_file_receipt_never_accepts_arm_or_unverified_install(self):
        cases = (
            (proof.SERVER_FILE_VIEW_PASS, True, "TWO_RUN_FILE_LIST_ACCESSIBILITY"),
            (proof.SERVER_FILE_TREE_PASS, True, "TWO_RUN_FILE_LIST_TREE_NOT_VIEWPORT"),
            (proof.FILE_VIEW_PASS, True, "NOT_RUN"),
            (proof.SERVER_FILE_VIEW_PASS, False, "NOT_RUN"),
        )
        for observed, installed, expected in cases:
            with self.subTest(observed=observed, installed=installed), \
                    patch("sys.argv", ["fixture", "--server-x64-folder-file-view", "setup.exe"]), \
                    patch.object(proof.sys, "platform", "win32"), \
                    patch.object(proof.sys, "getwindowsversion", return_value=SimpleNamespace(
                        major=10, product_type=3, build=26100), create=True), \
                    patch.dict(proof.os.environ, {**proof.CI, "RUNNER_ARCH": "X64",
                                                "RUNNER_TEMP": ".", "GITHUB_SHA": "a"*40}), \
                    patch.object(proof, "machine_pair", return_value=(0, 0x8664)), \
                    patch.object(proof, "probe", return_value=(observed, installed)) as candidate, \
                    redirect_stdout(io.StringIO()) as output:
                success = expected != "NOT_RUN"
                self.assertEqual(proof.main(), 0 if success else 2)
                self.assertTrue(candidate.call_args.kwargs["server_x64"])
                self.assertTrue(candidate.call_args.kwargs["file_view"])
            receipt = json.loads(output.getvalue())
            self.assertEqual(receipt["architecture"], "X64")
            self.assertEqual(receipt["fileChanges"], expected)
            for key, label in (("installedX64", "WINDOWS_SERVER_ONLY"),
                               ("desktopReopen", "EXACT_PROFILE_REOPENED"),
                               ("runboxSetup", "EXACT_REPOSITORY_BOUND_AFTER_RESTART")):
                self.assertEqual(receipt[key], label if success else "NOT_RUN")
            for label in ("humanPhysicalInput", "provider", "windows11X64Workstation", "windowsAcceptance"):
                self.assertEqual(receipt[label], "NOT_RUN")

    def test_file_tree_receipt_does_not_claim_viewport_or_windows_acceptance(self):
        with patch("sys.argv", ["fixture", "--folder-file-view", "setup.exe"]), \
             patch.object(proof.sys, "platform", "win32"), \
             patch.object(proof.sys, "getwindowsversion", return_value=SimpleNamespace(
                 major=10, product_type=1, build=26100), create=True), \
             patch.dict(proof.os.environ, {**proof.CI, "RUNNER_TEMP": ".", "GITHUB_SHA": "a"*40}), \
             patch.object(proof, "machine_pair", return_value=(0, 0xAA64)), \
             patch.object(proof, "probe", return_value=(proof.FILE_TREE_PASS, True)), \
             redirect_stdout(io.StringIO()) as output:
            self.assertEqual(proof.main(), 0)
        receipt = json.loads(output.getvalue())
        self.assertEqual(receipt["nativeGui"], "OS_ACCESSIBILITY_TREE_NOT_VIEWPORT")
        self.assertEqual(receipt["fileChanges"], "TWO_RUN_FILE_LIST_TREE_NOT_VIEWPORT")
        self.assertEqual(receipt["peerRuntimeFallback"], "DISPLAYED_UNAVAILABLE_NO_OBSERVER")
        self.assertEqual(receipt["windowsAcceptance"], "NOT_RUN")

    def test_server_task_receipt_cannot_be_used_as_windows_11_acceptance(self):
        cases = ((proof.SERVER_TWO_TASK_PASS, 0), (proof.FOLDER_TWO_TASK_PASS, 2))
        for observed, expected in cases:
            with self.subTest(observed=observed), \
                    patch("sys.argv", ["fixture", "--server-x64-two-run-task", "setup.exe"]), \
                    patch.object(proof.sys, "platform", "win32"), \
                    patch.object(proof.sys, "getwindowsversion", return_value=SimpleNamespace(
                        major=10, product_type=3, build=26100), create=True), \
                    patch.dict(proof.os.environ, {**proof.CI, "RUNNER_ARCH": "X64",
                                                "RUNNER_TEMP": ".", "GITHUB_SHA": "a"*40}), \
                    patch.object(proof, "machine_pair", return_value=(0, 0x8664)), \
                    patch.object(proof, "probe", return_value=(observed, True)) as candidate, \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(proof.main(), expected)
                self.assertTrue(candidate.call_args.kwargs["server_x64"])
                self.assertTrue(candidate.call_args.kwargs["two_runs"])
            receipt = json.loads(output.getvalue())
            self.assertEqual(receipt["architecture"], "X64")
            for label in ("humanPhysicalInput", "provider", "windows11X64Workstation", "windowsAcceptance"):
                self.assertEqual(receipt[label], "NOT_RUN")
            if expected == 0:
                self.assertEqual(receipt["installedX64"], "WINDOWS_SERVER_ONLY")
                self.assertEqual(receipt["taskHandoff"], "SCOPED_FORM_TO_LEAD_INBOX")
                self.assertEqual(receipt["runRouting"], "TWO_RUN_NEIGHBOR_UNCHANGED")
