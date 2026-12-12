from contextlib import redirect_stdout
import errno
import io
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import probe_orca_windows_runtime as probe


class WindowsPortableRuntimeProbeTests(unittest.TestCase):
    def test_unpinned_payload_does_not_run_a_binary(self):
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            cli=root/"resources"/"bin"/"orca.exe"
            cli.parent.mkdir(parents=True)
            cli.write_bytes(b"not the pinned binary")
            (root/"Orca.exe").write_bytes(b"not the desktop")
            with patch.object(probe.platform,"system",return_value="Windows"), \
                 patch.object(probe.platform,"machine",return_value="AMD64"), \
                 patch.object(probe.subprocess,"Popen") as start:
                self.assertEqual(probe.probe(root),"WINDOWS_BINARY_DIGEST_MISMATCH")
                start.assert_not_called()

    def test_isolated_windows_local_profiles_and_pid_only_cleanup(self):
        no=("RUNTIME_UNREACHABLE",None)
        yes=("RUNTIME_REACHABLE",("fixture",42))
        for foreign,expected in [(no,"WINDOWS_PORTABLE_RUNTIME_OBSERVED"),
                                 (yes,"OTHER_PROFILE_NOT_ISOLATED")]:
            with TemporaryDirectory() as folder:
                root=Path(folder).resolve()
                system=root/"Windows"
                helper=system/"System32"/"taskkill.exe"
                helper.parent.mkdir(parents=True)
                helper.touch()
                parent={"SystemRoot":str(system),"PATH":"trusted","GITHUB_TOKEN":"not forwarded",
                        "USERPROFILE":str(root/"wrong"),"ORCA_USER_DATA_PATH":str(root/"wrong")}
                with patch.object(probe,"local_status",side_effect=[no,yes,foreign,yes]) as read, \
                     patch.object(probe.subprocess,"Popen") as start, \
                     patch.object(probe.subprocess,"run",return_value=subprocess.CompletedProcess([],0)) as cleanup:
                    starter=Mock(pid=321,poll=Mock(return_value=None))
                    start.return_value=starter
                    self.assertEqual(probe.inspect_runtime("verified-cli",root,parent,group_flag=512),expected)
                argv=start.call_args.args[0]
                self.assertEqual(argv,["verified-cli","serve","--bind","127.0.0.1","--port",probe.PORT,
                                       "--refuse-public","--no-pairing","--json"])
                env=start.call_args.kwargs["env"]
                self.assertEqual(env["ORCA_SERVE_RUNTIME"],"electron")
                self.assertEqual(env["ORCA_USER_DATA_PATH"],str(root/"primary"/"profile"))
                self.assertEqual(env["USERPROFILE"],str(root/"primary"/"home"))
                self.assertNotIn("GITHUB_TOKEN",env)
                self.assertEqual(read.call_args_list[2].args[1]["ORCA_USER_DATA_PATH"],str(root/"negative"/"profile"))
                self.assertEqual(cleanup.call_args.args[0],[helper,"/PID","321","/T","/F"])
                starter.wait.assert_called_once_with(timeout=8)


    def test_portable_desktop_checks_owned_top_level_pid_before_panel_probe(self):
        no=("RUNTIME_UNREACHABLE",None)
        for pid, expected in ((321,"WINDOWS_PORTABLE_DESKTOP_PANEL_OBSERVED"),
                              (322,"WINDOWS_DESKTOP_PID_UNCONFIRMED")):
            with self.subTest(pid=pid), TemporaryDirectory() as folder:
                root=Path(folder).resolve()
                system=root/"Windows"
                helper=system/"System32"/"taskkill.exe"
                helper.parent.mkdir(parents=True)
                helper.touch()
                yes=("RUNTIME_REACHABLE",("fixture",pid))
                panel=Mock(return_value="WINDOWS_PORTABLE_DESKTOP_PANEL_OBSERVED")
                with patch.object(probe,"local_status",side_effect=[no,yes,no,yes,yes]) as read, \
                     patch.object(probe.subprocess,"Popen",return_value=Mock(pid=321,poll=Mock(return_value=None))) as start, \
                     patch.object(probe.subprocess,"run") as cleanup:
                    verdict=probe.inspect_runtime("pinned-cli",root,{"SystemRoot":str(system)},
                                                  group_flag=512,worker=panel,desktop="pinned-Orca.exe")
                self.assertEqual(verdict,expected)
                self.assertEqual(start.call_args.args[0],["pinned-Orca.exe",
                    "--user-data-dir="+str(root/"primary"/"profile")])
                self.assertNotIn("ORCA_SERVE_RUNTIME",start.call_args.kwargs["env"])
                self.assertEqual(panel.call_count, int(pid==321))
                self.assertEqual(read.call_count,5 if pid==321 else 2)
                self.assertEqual(cleanup.call_args.args[0],[helper,"/PID","321","/T","/F"])

    def test_second_owned_desktop_reuses_only_exact_fixture_profile(self):
        no = ("RUNTIME_UNREACHABLE", None)
        first = ("RUNTIME_REACHABLE", ("first", 321))
        second = ("RUNTIME_REACHABLE", ("second", 654))
        for between, expected in ((no, "TASK_PROBE"), (first, "WINDOWS_REOPEN_NOT_ISOLATED")):
            with self.subTest(between=between), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                system = root / "Windows"
                helper = system / "System32" / "taskkill.exe"
                helper.parent.mkdir(parents=True)
                helper.touch()
                opened = [Mock(pid=pid, poll=Mock(return_value=None)) for pid in (321, 654)]
                seed, observe = Mock(return_value="SEEDED"), Mock(return_value="TASK_PROBE")
                states = [no, first, no, first, first, between, second, no, second, second]
                with patch.object(probe, "local_status", side_effect=states), \
                     patch.object(probe.subprocess, "Popen", side_effect=opened) as start, \
                     patch.object(probe.subprocess, "run") as stop:
                    actual = probe.inspect_runtime("cli", root, {"SystemRoot":str(system)},
                        group_flag=512, worker=seed, desktop="Orca", bind_desktop_identity=True,
                        reopen_worker=observe, reopen_after="SEEDED")
                self.assertEqual(actual, expected)
                self.assertEqual(seed.call_args.kwargs["desktop_identity"], first[1])
                if between == no:
                    self.assertEqual(observe.call_args.kwargs["desktop_identity"], second[1])
                    self.assertEqual(start.call_args_list[0].kwargs["env"], start.call_args_list[1].kwargs["env"])
                    self.assertEqual([x.args[0][2] for x in stop.call_args_list], ["321", "654"])
                else:
                    observe.assert_not_called()
                    start.assert_called_once()

    def test_offline_preparation_is_fenced_before_reopen(self):
        no = ("RUNTIME_UNREACHABLE", None)
        yes = ("RUNTIME_REACHABLE", ("first", 321))
        new = ("RUNTIME_REACHABLE", ("second", 654))
        for before, prepared, after, expected in (
            (yes, True, no, "WINDOWS_REOPEN_NOT_ISOLATED"),
            (no, False, no, "WINDOWS_REOPEN_PREPARATION_UNCONFIRMED"),
            (no, True, yes, "WINDOWS_REOPEN_NOT_ISOLATED"),
            (no, True, no, "OBSERVED"),
        ):
            with self.subTest(before=before, prepared=prepared, after=after), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                helper = root/"Windows"/"System32"/"taskkill.exe"
                helper.parent.mkdir(parents=True)
                helper.touch()
                first, second = (Mock(pid=pid, poll=Mock(return_value=None)) for pid in (321,654))
                observer = Mock(return_value="OBSERVED")

                def configure(temp, env):
                    first.wait.assert_called_once_with(timeout=8)
                    self.assertEqual(temp,root)
                    self.assertEqual(env["ORCA_USER_DATA_PATH"],str(root/"primary"/"profile"))
                    return prepared

                hook = Mock(side_effect=configure)
                with patch.object(probe,"local_status",side_effect=[no,yes,no,yes,yes,before,after,new,no,new,new]), \
                     patch.object(probe.subprocess,"Popen",side_effect=[first,second]), \
                     patch.object(probe.subprocess,"run"):
                    outcome = probe.inspect_runtime("cli",root,{"SystemRoot":str(helper.parent.parent)},
                        group_flag=512,worker=Mock(return_value="SEEDED"),desktop="Orca",
                        bind_desktop_identity=True,reopen_worker=observer,reopen_after="SEEDED",before_reopen=hook)
                self.assertEqual(outcome,expected)
                self.assertEqual(hook.call_count,int(before==no))
                self.assertEqual(observer.call_count,int(outcome=="OBSERVED"))

    def test_bounded_reopens_stop_after_unexpected_phase(self):
        no = ("RUNTIME_UNREACHABLE", None)
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            helper = root / "Windows" / "System32" / "taskkill.exe"
            helper.parent.mkdir(parents=True)
            helper.touch()
            pids = (321, 654, 987)
            opened = [Mock(pid=pid, poll=Mock(return_value=None)) for pid in pids]
            states = [no]
            for pid in pids:
                yes = ("RUNTIME_REACHABLE", ("runtime-" + str(pid), pid))
                states.extend([yes, no, yes, yes, no])
            seed, observe, next_stage, never = (Mock(return_value=value) for value in
                                                 ("SEEDED", "B_VERIFIED", "UNVERIFIED", "COMPLETE"))
            with patch.object(probe, "local_status", side_effect=states), \
                 patch.object(probe.subprocess, "Popen", side_effect=opened) as start, \
                 patch.object(probe.subprocess, "run") as stop:
                verdict = probe.inspect_runtime("cli", root, {"SystemRoot":str(helper.parent.parent)},
                    group_flag=512, worker=seed, desktop="Orca", bind_desktop_identity=True,
                    reopen_worker=observe, reopen_after="SEEDED",
                    additional_reopens=(("B_VERIFIED", next_stage), ("A_VERIFIED", never)))
            self.assertEqual(verdict, "UNVERIFIED")
            never.assert_not_called()
            self.assertEqual(start.call_count, 3)
            self.assertEqual([operation.args[0][2] for operation in stop.call_args_list], list(map(str,pids)))

    def test_desktop_receipt_is_never_installed_acceptance(self):
        for verdict,rc in (("WINDOWS_PORTABLE_DESKTOP_PANEL_OBSERVED",0),
                           ("WINDOWS_DESKTOP_PANEL_OBSERVED_CLEANUP_BLOCKED",2),
                           ("WINDOWS_DESKTOP_PID_UNCONFIRMED",2)):
            with self.subTest(verdict=verdict), patch("sys.argv",["fixture","--desktop-panel","."]), \
                 patch.object(probe,"probe",return_value=verdict) as check, redirect_stdout(io.StringIO()) as out:
                self.assertEqual(probe.main(),rc)
            dto=json.loads(out.getvalue())
            self.assertTrue(check.call_args.kwargs["live_desktop"])
            self.assertEqual(dto["runtimeMode"],"PORTABLE_DESKTOP")
            self.assertEqual(dto["nativeGui"],"NOT_RUN" if verdict.endswith("UNCONFIRMED") else "LIVE_PANEL_RENDER_ONLY")
            for key in ("provider","installedGui","windowsAcceptance","runSnapshot","taskInbox"):
                self.assertEqual(dto[key],"NOT_RUN")

    def test_file_changes_receipt_does_not_promote_portable_evidence(self):
        for verdict,code in (("WINDOWS_TEST_ISOLATED_FILE_CHANGES_OBSERVED",0),
                             ("WINDOWS_FILE_CHANGES_OBSERVED_CLEANUP_BLOCKED",2),
                             ("FILE_CHANGES_OBSERVATION_FAILED",2)):
            with self.subTest(verdict=verdict), patch("sys.argv",["fixture","--file-changes","."]), \
                 patch.object(probe,"probe",return_value=verdict) as check, redirect_stdout(io.StringIO()) as out:
                self.assertEqual(probe.main(),code)
            self.assertEqual(check.call_args.kwargs["worker"].keywords,{"configured":True,"file_changes":True})
            self.assertFalse(check.call_args.kwargs["live_desktop"])
            receipt=json.loads(out.getvalue())
            self.assertEqual(receipt["fileChanges"],"NOT_RUN" if verdict.startswith("FILE_CHANGES_")
                             else "DISPOSABLE_CONFIGURED_PROBE")
            for name in ("provider","nativeGui","installedGui","windowsAcceptance","runSnapshot","taskInbox"):
                self.assertEqual(receipt[name],"NOT_RUN")

    def test_peer_stop_receipt_cannot_claim_provider_cancellation(self):
        for verdict,code in (("WINDOWS_TEST_UNSENT_PEER_STOP_OBSERVED",0),
                             ("WINDOWS_PEER_STOP_OBSERVED_CLEANUP_BLOCKED",2),
                             ("PEER_STOP_STALE_NOT_DENIED",2)):
            with self.subTest(verdict=verdict), patch("sys.argv",["fixture","--peer-stop","."]), \
                 patch.object(probe,"probe",return_value=verdict) as check, redirect_stdout(io.StringIO()) as out:
                self.assertEqual(probe.main(),code)
            self.assertEqual(check.call_args.kwargs["worker"].keywords,{"configured":True,"peer_stop":True})
            self.assertFalse(check.call_args.kwargs["live_desktop"])
            receipt=json.loads(out.getvalue())
            self.assertEqual(receipt["peerStop"],"NOT_RUN" if verdict.startswith("PEER_STOP_") else "UNSENT_LAUNCH_ONLY")
            for key in ("providerCancellation","provider","nativeGui","installedGui","windowsAcceptance","fileChanges"):
                self.assertEqual(receipt[key],"NOT_RUN")

    def test_claimed_peer_stop_receipt_keeps_uncertainty_separate(self):
        with patch("sys.argv",["fixture","--peer-stop-claimed","."]), \
             patch.object(probe,"probe",return_value="WINDOWS_TEST_CLAIMED_PEER_STOP_OBSERVED") as check, \
             redirect_stdout(io.StringIO()) as out:
            self.assertEqual(probe.main(),0)
        self.assertTrue(check.call_args.kwargs["worker"].keywords["claimed"])
        receipt=json.loads(out.getvalue())
        self.assertEqual(receipt["peerStop"],"CLAIMED_LAUNCH_UNCERTAIN")
        self.assertEqual(receipt["providerCancellation"],"NOT_RUN")
        self.assertEqual(receipt["windowsAcceptance"],"NOT_RUN")

    def test_owned_process_timeout_is_reported_without_searching_by_name(self):
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            system=root/"Windows"
            helper=system/"System32"/"taskkill.exe"
            helper.parent.mkdir(parents=True)
            helper.touch()
            no=("RUNTIME_UNREACHABLE",None)
            yes=("RUNTIME_REACHABLE",("fixture",42))
            with patch.object(probe,"local_status",side_effect=[no,yes,no,yes]), \
                 patch.object(probe.subprocess,"Popen") as start, \
                 patch.object(probe.subprocess,"run",side_effect=subprocess.TimeoutExpired("taskkill",8)) as cleanup:
                start.return_value=Mock(pid=321,poll=Mock(return_value=None))
                with self.assertRaises(probe.OwnedProcessNotStopped):
                    probe.inspect_runtime("verified-cli",root,{"SystemRoot":str(system)},group_flag=512)
                self.assertEqual(cleanup.call_args.args[0],[helper,"/PID","321","/T","/F"])


    def test_portable_probe_does_not_remove_fixture_while_owned_exit_is_unconfirmed(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            executable = root / "resources" / "bin" / "orca.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            (root / "Orca.exe").touch()

            preserved = []
            def uncertain(_cli, runtime_root, _env, **_kwargs):
                marker = runtime_root / "fixture-still-owned"
                marker.touch()
                preserved.append(marker)
                raise probe.OwnedProcessNotStopped()

            def fixture_temp(**kwargs):
                return TemporaryDirectory(dir=root, **kwargs)

            with patch.object(probe.platform,"system",return_value="Windows"), \
                 patch.object(probe.platform,"machine",return_value="AMD64"), \
                 patch.object(probe,"digest",side_effect=(probe.CLI_SHA,probe.DESKTOP_SHA)), \
                 patch.object(probe.subprocess,"CREATE_NEW_PROCESS_GROUP",512,create=True), \
                 patch.object(probe,"inspect_runtime",side_effect=uncertain), \
                 patch.object(probe,"TemporaryDirectory",side_effect=fixture_temp), \
                 patch.object(probe,"_cleanup",wraps=probe._cleanup) as cleanup:
                self.assertEqual(probe.probe(root), "WINDOWS_OWNED_PROCESS_STOP_UNCONFIRMED")
                cleanup.assert_not_called()
                self.assertTrue(preserved[0].is_file())

    def test_profile_cleanup_retries_only_owned_temporary_on_transient_errors(self):
        temp=Mock()
        temp.cleanup.side_effect=[PermissionError(errno.EACCES,"fixture"),None]
        with patch.object(probe.time,"sleep") as wait:
            self.assertTrue(probe._cleanup(temp))
        self.assertEqual(temp.cleanup.call_count,2)
        wait.assert_called_once_with(0.25)
        temp=Mock()
        temp.cleanup.side_effect=OSError(errno.EIO,"fixture")
        with patch.object(probe.time,"sleep") as wait:
            self.assertFalse(probe._cleanup(temp))
        temp.cleanup.assert_called_once_with()
        wait.assert_not_called()

    def test_owned_status_recheck_distinguishes_unreachable_from_replacement(self):
        no = ("RUNTIME_UNREACHABLE", None)
        yes = ("RUNTIME_REACHABLE", ("owned", 321))
        replaced = ("RUNTIME_REACHABLE", ("different", 321))
        for tail, verdict, calls, waits in (
            ([no, yes, no, yes], "PANEL", 1, 2),
            ([no, no], "WINDOWS_PRE_WORKER_STATUS_UNCONFIRMED", 0, 1),
            ([replaced], "WINDOWS_PRE_WORKER_RUNTIME_CHANGED", 0, 0),
            ([yes, no, no], "WINDOWS_POST_WORKER_STATUS_UNCONFIRMED", 1, 1),
            ([yes, replaced], "WINDOWS_POST_WORKER_RUNTIME_CHANGED", 1, 0),
        ):
            with self.subTest(verdict=verdict), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                system = root / "Windows"
                helper = system / "System32" / "taskkill.exe"
                helper.parent.mkdir(parents=True)
                helper.touch()
                worker=Mock(return_value="PANEL")
                with patch.object(probe,"local_status",side_effect=[no,yes,no,*tail]) as check, \
                     patch.object(probe.subprocess,"Popen",return_value=Mock(pid=321,poll=Mock(return_value=None))) as start, \
                     patch.object(probe.subprocess,"run"),patch.object(probe.time,"sleep") as wait:
                    self.assertEqual(probe.inspect_runtime("cli",root,{"SystemRoot":str(system)},
                        group_flag=512,worker=worker,desktop="Orca",bind_desktop_identity=True),verdict)
                self.assertEqual(worker.call_count,calls)
                start.assert_called_once()
                self.assertEqual(check.call_count,3+len(tail))
                self.assertEqual(wait.call_count,waits)

    def test_startup_status_retry_never_restarts_or_repeats_the_worker(self):
        no = ("RUNTIME_UNREACHABLE", None)
        yes = ("RUNTIME_REACHABLE", ("owned", 321))
        timeout = subprocess.TimeoutExpired("status", 5)
        for startup, verdict, calls in (
            ([timeout, yes, no, yes, yes], "PANEL", 1),
            ([timeout, timeout], "WINDOWS_PRIMARY_STATUS_TIMEOUT", 0),
            ([yes, no, yes, timeout], "WINDOWS_POST_WORKER_STATUS_TIMEOUT", 1),
        ):
            with self.subTest(verdict=verdict), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                system = root / "Windows"
                helper = system / "System32" / "taskkill.exe"
                helper.parent.mkdir(parents=True)
                helper.touch()
                worker = Mock(return_value="PANEL")
                owned = Mock(pid=321, poll=Mock(return_value=None))
                with patch.object(probe, "local_status", side_effect=[no, *startup]) as status, \
                        patch.object(probe.subprocess, "Popen", return_value=owned) as start, \
                        patch.object(probe.subprocess, "run") as stop, patch.object(probe.time, "sleep") as wait:
                    result = probe.inspect_runtime("cli", root, {"SystemRoot": str(system)},
                        group_flag=512, worker=worker, desktop="Orca", bind_desktop_identity=True)
                self.assertEqual(result, verdict)
                self.assertEqual(status.call_count, len(startup) + 1)
                self.assertEqual(worker.call_count, calls)
                self.assertEqual(wait.call_count, int(startup[0] is timeout))
                if calls:
                    self.assertEqual(worker.call_args.kwargs["desktop_identity"], yes[1])
                start.assert_called_once()
                self.assertEqual(stop.call_args.args[0], [helper, "/PID", "321", "/T", "/F"])

    def test_reopen_startup_timeout_is_distinct_and_does_not_replay_setup(self):
        no = ("RUNTIME_UNREACHABLE", None)
        first = ("RUNTIME_REACHABLE", ("first", 321))
        timeout = subprocess.TimeoutExpired("status", 5)
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            system = root / "Windows"
            helper = system / "System32" / "taskkill.exe"
            helper.parent.mkdir(parents=True)
            helper.touch()
            owned = [Mock(pid=pid, poll=Mock(return_value=None)) for pid in (321, 654)]
            seed, observe = Mock(return_value="SEEDED"), Mock()
            with patch.object(probe, "local_status", side_effect=[no, first, no, first, first, no, timeout, timeout]), \
                    patch.object(probe.subprocess, "Popen", side_effect=owned) as start, \
                    patch.object(probe.subprocess, "run") as stop, patch.object(probe.time, "sleep"):
                result = probe.inspect_runtime("cli", root, {"SystemRoot": str(system)},
                    group_flag=512, worker=seed, desktop="Orca", bind_desktop_identity=True,
                    reopen_worker=observe, reopen_after="SEEDED")
            self.assertEqual(result, "WINDOWS_REOPEN_STATUS_TIMEOUT")
            seed.assert_called_once()
            observe.assert_not_called()
            self.assertEqual(start.call_count, 2)
            self.assertEqual([call.args[0][2] for call in stop.call_args_list], ["321", "654"])
