from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import probe_orca_linux_runtime as probe


class LinuxOrcaProbeTests(unittest.TestCase):
    def test_rejects_wrong_archive_without_unpacking_or_running(self):
        with TemporaryDirectory() as folder:
            package = Path(folder)/"wrong.deb"
            package.write_bytes(b"not Orca")
            with patch.object(probe.platform,"system",return_value="Linux"), \
                 patch.object(probe.platform,"machine",return_value="x86_64"), \
                 patch.object(probe.subprocess,"run") as command:
                self.assertEqual(probe.probe(package),"PACKAGE_DIGEST_MISMATCH")
                command.assert_not_called()

    def test_status_requires_matching_local_graph_and_declared_version(self):
        result = {"id":"local-status","ok":True,"_meta":{"runtimeId":"local-test"},
                  "result":{"target":{"kind":"local"},"app":{"running":True,"pid":12},
                            "graph":{"state":"ready"},
                            "runtime":{"reachable":True,"state":"ready","runtimeId":"local-test",
                                       "appVersion":probe.VERSION,"connectionState":"connected"}}}
        def outcome(value):
            return CompletedProcess([],0,stdout=json.dumps(value).encode())
        with patch.object(probe.subprocess,"run",return_value=outcome(result)) as command:
            self.assertEqual(probe.local_status("fixture",{}),("RUNTIME_REACHABLE",("local-test",12)))
            self.assertEqual(command.call_args.args[0],["fixture","status","--environment","local","--json"])
            result["_meta"]["runtimeId"]="mismatch"
            command.return_value=outcome(result)
            self.assertEqual(probe.local_status("fixture",{}),("RUNTIME_UNCONFIRMED",None))

    def test_no_pairing_profile_control_and_private_process_group(self):
        reachable=("RUNTIME_REACHABLE",("fixture",12))
        missing=("RUNTIME_UNREACHABLE",None)
        for negative, followup, expected in [
            (missing,reachable,"LOCAL_HEADLESS_RUNTIME_OBSERVED"),
            (reachable,reachable,"OTHER_PROFILE_NOT_ISOLATED"),
            (missing,("RUNTIME_REACHABLE",("replacement",13)),"RUNTIME_CHANGED"),
        ]:
            with TemporaryDirectory() as folder, \
                 patch.object(probe,"local_status",side_effect=[missing,reachable,negative,followup]) as status, \
                 patch.object(probe.subprocess,"Popen") as start, \
                 patch.object(probe.os,"killpg",create=True) as stop, \
                 patch.object(probe.signal,"SIGKILL",9,create=True):
                start.return_value=Mock(pid=123,poll=Mock(return_value=None))
                self.assertEqual(probe.inspect_runtime("fixture",Path(folder),"/fixture/node"),expected)
                self.assertEqual(start.call_args.args[0],
                    ["fixture","serve","--bind","127.0.0.1","--port",probe.PORT,"--refuse-public","--no-pairing","--json"])
                self.assertTrue(start.call_args.kwargs["start_new_session"])
                self.assertNotEqual(status.call_args_list[0].args[1]["HOME"],status.call_args_list[2].args[1]["HOME"])
                self.assertEqual(set(start.call_args.kwargs["env"]),
                    {"HOME","PATH","LANG","XDG_CONFIG_HOME","XDG_CACHE_HOME","XDG_DATA_HOME","XDG_RUNTIME_DIR"})
                stop.assert_called_once_with(123,probe.signal.SIGTERM)


    def test_lifecycle_failures_report_safe_phase_without_action_replay(self):
        absent = ("RUNTIME_UNREACHABLE",None)
        running = ("RUNTIME_REACHABLE",("fixture",12))
        def private_error():
            return OSError(probe.errno.EIO,"private fixture text")
        cases = (
            ([private_error()], "PROFILE_BASELINE_IO_UNCONFIRMED", 0, 0),
            ([absent,running,private_error()], "SIBLING_STATUS_IO_UNCONFIRMED", 1, 0),
            ([absent,running,absent,private_error()], "PRIMARY_STATUS_IO_UNCONFIRMED", 1, 0),
            ([absent,running,absent,running,private_error()], "POST_WORKER_STATUS_IO_UNCONFIRMED", 1, 1),
        )
        for sequence, result, launches, calls in cases:
            with self.subTest(result=result), TemporaryDirectory() as folder, (
                 patch.object(probe,"local_status",side_effect=sequence)) as status, (
                 patch.object(probe.subprocess,"Popen")) as start, (
                 patch.object(probe.os,"killpg",create=True)) as stop, (
                 patch.object(probe.signal,"SIGKILL",9,create=True)):
                start.return_value = Mock(pid=12,poll=Mock(return_value=None))
                worker = Mock(return_value="FIXTURE_COMPLETED")
                self.assertEqual(probe.inspect_runtime("fixture",Path(folder),"/fixture/node",worker),result)
                self.assertEqual((start.call_count,stop.call_count,worker.call_count),(launches,launches,calls))
                self.assertEqual(status.call_count,len(sequence))

    def test_launch_and_worker_failures_remain_bounded_and_never_replay(self):
        absent = ("RUNTIME_UNREACHABLE",None)
        running = ("RUNTIME_REACHABLE",("fixture",12))
        worker_error = ValueError("private fixture exception")
        cases = (
            (OSError("private launch details"),[absent],None,"LOCAL_RUNTIME_LAUNCH_IO_UNCONFIRMED",0,0),
            (None,[absent,OSError("private startup details")],None,"LOCAL_RUNTIME_STARTUP_IO_UNCONFIRMED",0,1),
            (None,[absent,ValueError("private startup details")],None,"LOCAL_RUNTIME_STARTUP_PROTOCOL_UNCONFIRMED",0,1),
            (None,[absent,running,absent,running,running],worker_error,"LOCAL_WORKER_PROTOCOL_UNCONFIRMED",1,1),
            (None,[absent,running,absent,running,running],OSError("private fixture"),"LOCAL_WORKER_IO_UNCONFIRMED",1,1),
            (None,[absent,running,absent,running,running],TimeoutExpired("private",2),"LOCAL_WORKER_TIMEOUT",1,1),
            (None,[absent,running,absent,running,absent],worker_error,"RUNTIME_CHANGED",1,1),
        )
        for failure, reads, raised, outcome, worker_calls, cleanups in cases:
            with self.subTest(outcome=outcome), TemporaryDirectory() as folder, \
                    patch.object(probe,"local_status",side_effect=reads), \
                    patch.object(probe.subprocess,"Popen",side_effect=failure) as launch, \
                    patch.object(probe,"_stop_owned_runtime") as stop:
                launch.return_value = Mock(pid=12,poll=Mock(return_value=None))
                worker = Mock(side_effect=raised)
                self.assertEqual(probe.inspect_runtime("fixture",Path(folder),"/fixture/node",worker),outcome)
                launch.assert_called_once()
                self.assertEqual(worker.call_count,worker_calls)
                self.assertEqual(stop.call_count,cleanups)

    def test_runtime_never_passes_when_its_owned_process_cannot_be_reaped(self):
        absent = ("RUNTIME_UNREACHABLE", None)
        running = ("RUNTIME_REACHABLE", ("fixture", 12))
        deadline = TimeoutExpired("private fixture process", 4)
        for waits, reaped in (([deadline, 0], True), ([deadline, deadline], False)):
            with self.subTest(reaped=reaped), TemporaryDirectory() as folder, (
                    patch.object(probe,"local_status",side_effect=[absent,running,absent,running,running])), (
                    patch.object(probe.subprocess,"Popen")) as start, (
                    patch.object(probe.os,"killpg",create=True)) as kill, (
                    patch.object(probe.signal,"SIGKILL",9,create=True)):
                process = Mock(pid=12,poll=Mock(return_value=None),wait=Mock(side_effect=waits))
                start.return_value = process
                worker = Mock(return_value="FIXTURE_COMPLETED")

                def inspect():
                    return probe.inspect_runtime("fixture",Path(folder),"/fixture/node",worker)

                if reaped:
                    self.assertEqual(inspect(),"FIXTURE_COMPLETED")
                else:
                    with self.assertRaises(probe.RuntimeCleanupUnconfirmed):
                        inspect()
                self.assertEqual([args.args for args in kill.call_args_list],
                                 [(12,probe.signal.SIGTERM),(12,probe.signal.SIGKILL)])
                self.assertEqual(process.wait.call_count,2)
                worker.assert_called_once()
                start.assert_called_once()

    def test_startup_observation_timeout_can_recover_without_relaunch(self):
        absent = ("RUNTIME_UNREACHABLE", None)
        running = ("RUNTIME_REACHABLE", ("fixture", 12))
        timeout = TimeoutExpired("synthetic status probe", 5)
        with TemporaryDirectory() as folder, \
             patch.object(probe,"local_status",side_effect=[absent,timeout,running,absent,running,running]), \
             patch.object(probe.time,"sleep"), \
             patch.object(probe.subprocess,"Popen") as start, \
             patch.object(probe.os,"killpg",create=True), \
             patch.object(probe.signal,"SIGKILL",9,create=True):
            start.return_value=Mock(pid=12,poll=Mock(return_value=None))
            worker=Mock(return_value="FIXTURE_COMPLETED")
            self.assertEqual(probe.inspect_runtime("fixture",Path(folder),"/fixture/node",worker),
                             "FIXTURE_COMPLETED")
            start.assert_called_once()
            worker.assert_called_once()

    def test_electron_display_is_local_and_forwards_no_parent_environment(self):
        with TemporaryDirectory() as folder:
            temp=Path(folder).resolve()
            auth=temp/"private-cookie"
            auth.write_bytes(b"fixture-only")
            with patch.dict(probe.os.environ,{"DISPLAY":"network-host:0","XAUTHORITY":str(auth)},clear=True):
                self.assertIsNone(probe._display())
            with patch.dict(probe.os.environ,{"DISPLAY":":99","XAUTHORITY":str(auth),"PRIVATE":"not forwarded"},clear=True):
                display=probe._display()
            self.assertEqual(display,{"DISPLAY":":99","XAUTHORITY":str(auth)})
            absent=("RUNTIME_UNREACHABLE",None)
            same=("RUNTIME_REACHABLE",("local",9))
            with patch.object(probe,"local_status",side_effect=[absent,same,absent,same]), \
                 patch.object(probe.subprocess,"Popen") as start, \
                 patch.object(probe.os,"killpg",create=True), \
                 patch.object(probe.signal,"SIGKILL",9,create=True):
                start.return_value=Mock(pid=123,poll=Mock(return_value=None))
                self.assertEqual(probe.inspect_runtime("fixture",temp,"/fixture/node",display=display),
                                 "LOCAL_HEADLESS_RUNTIME_OBSERVED")
                argv=start.call_args.args[0]
                self.assertNotIn("--no-sandbox",argv)
                self.assertEqual(start.call_args.kwargs["env"]["ORCA_SERVE_RUNTIME"],"electron")
                self.assertNotIn("PRIVATE",start.call_args.kwargs["env"])


    def test_configured_electron_uses_the_exact_packaged_cli_profile_switch(self):
        absent=("RUNTIME_UNREACHABLE",None)
        same=("RUNTIME_REACHABLE",("local",9))
        with TemporaryDirectory() as folder:
            temp=Path(folder).resolve()
            worker=Mock(return_value="LOCAL_TEST_RUN_SNAPSHOT_OBSERVED")
            with patch.object(probe,"local_status",side_effect=[absent,same,absent,same,same]) as read, \
                 patch.object(probe.subprocess,"Popen") as start, \
                 patch.object(probe.os,"killpg",create=True), \
                 patch.object(probe.signal,"SIGKILL",9,create=True):
                start.return_value=Mock(pid=123,poll=Mock(return_value=None))
                self.assertEqual(probe.inspect_runtime("fixture",temp,"/fixture/node",worker,
                    {"DISPLAY":":99","XAUTHORITY":"fixture"},configured=True),"LOCAL_TEST_RUN_SNAPSHOT_OBSERVED")
            launched = start.call_args.kwargs["env"]
            self.assertEqual(launched["ORCA_USER_DATA_PATH"],str(temp/"primary"/"profile"))
            self.assertNotIn("ORCA_USER_DATA",launched)
            self.assertEqual(worker.call_args.args[1]["ORCA_USER_DATA_PATH"],launched["ORCA_USER_DATA_PATH"])
            self.assertEqual(read.call_args_list[2].args[1]["ORCA_USER_DATA_PATH"],str(temp/"negative"/"profile"))

    def test_normal_folder_probe_requires_disposable_linux_ci_and_separate_receipt(self):
        arg = ["fixture", "fixture.deb", "--electron", "--folder-plugin"]
        admitted = {**probe.FOLDER_CI, "GITHUB_SHA": "a"*40}
        for allowed in (False, True):
            with self.subTest(allowed=allowed), patch("sys.argv", arg), \
                    patch.dict(probe.os.environ, admitted if allowed else {}, clear=True), \
                    patch.object(probe, "probe", return_value=probe.FOLDER_PASS) as observe, \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(probe.main(), 0 if allowed else 2)
            receipt = json.loads(output.getvalue())
            self.assertEqual(observe.call_count, int(allowed))
            if allowed:
                self.assertTrue(observe.call_args.kwargs["desktop"])
                self.assertTrue(observe.call_args.kwargs["electron"])
                self.assertEqual(observe.call_args.kwargs["worker"].keywords["success"], probe.FOLDER_PASS)
                self.assertEqual(receipt["candidate"], "a"*40)
                self.assertEqual(receipt["pluginMode"], "INSTALLED_LOCAL_FOLDER")
                self.assertEqual(receipt["pluginApproval"], "MISSING_AND_STALE_DENIED")
            else:
                self.assertIsNone(receipt["candidate"])
                self.assertEqual(receipt["classification"], "LINUX_FOLDER_CI_UNCONFIRMED")
            for field in ("taskInbox", "provider", "windowsAcceptance"):
                self.assertEqual(receipt[field], "NOT_RUN")
        for key in admitted:
            self.assertFalse(probe.admitted_folder_ci({**admitted, key: "other"}), key)

    def test_reopen_uses_same_profile_and_waits_for_old_ipc_to_disappear(self):
        absent = ("RUNTIME_UNREACHABLE", None)
        first = ("RUNTIME_REACHABLE", ("local-first", 9))
        second = ("RUNTIME_REACHABLE", ("local-second", 10))
        displayed = {"DISPLAY": ":99", "XAUTHORITY": "fixture"}
        for old_after_close, expected in [(absent, probe.FOLDER_TASK_PASS),
                                          (first, "DESKTOP_REOPEN_BASELINE_UNCONFIRMED")]:
            with self.subTest(expected=expected), TemporaryDirectory() as folder, \
                 patch.object(probe, "local_status", side_effect=[
                     absent, first, absent, first, first, old_after_close, second, absent, second, second]), \
                 patch.object(probe.subprocess, "Popen", side_effect=[
                     Mock(pid=9, poll=Mock(return_value=None)), Mock(pid=10, poll=Mock(return_value=None))]) as launch, \
                 patch.object(probe.os, "killpg", create=True) as stop, \
                 patch.object(probe.signal, "SIGKILL", 9, create=True):
                worker = Mock(return_value="FIRST_OBSERVED")
                after = Mock(return_value=probe.FOLDER_TASK_PASS)
                self.assertEqual(probe.inspect_runtime("fixture", Path(folder), "/fixture/node", worker, displayed,
                                                       desktop="Orca", reopen=("FIRST_OBSERVED", after)), expected)
                if expected == probe.FOLDER_TASK_PASS:
                    self.assertEqual(worker.call_args.args, after.call_args.args)
                    self.assertEqual(launch.call_args_list[0].args, launch.call_args_list[1].args)
                    self.assertEqual([call.args[0] for call in stop.call_args_list], [9, 10])
                else:
                    after.assert_not_called()
                    launch.assert_called_once()

    def test_file_view_requires_three_same_profile_reopens_and_a_tree_receipt(self):
        from scripts.probe_orca_folder_file_view import A_READY, B_COMMIT_READY, REOPEN_READY
        absent = ("RUNTIME_UNREACHABLE", None)
        with TemporaryDirectory() as folder, patch.object(probe, "local_status", return_value=absent), \
             patch.object(probe, "_run_once") as launch:
            verdicts = iter((REOPEN_READY, A_READY, B_COMMIT_READY, probe.FOLDER_FILES_PASS))
            previous_pids = []
            def simulated(*args, **kwargs):
                previous_pids.append(kwargs.get("previous_pid"))
                kwargs["observed_pid"][:] = [99 + len(previous_pids)]
                return next(verdicts)
            launch.side_effect = simulated
            initial, reopen, additional = probe.installed_file_view("a"*40)
            self.assertEqual(probe.inspect_runtime("fixture", Path(folder), "/fixture/node", initial,
                                                   desktop="Orca", reopen=reopen, additional_reopens=additional),
                             probe.FOLDER_FILES_PASS)
        self.assertEqual(previous_pids, [None, 100, 101, 102])
        self.assertTrue(all(call.args[2] == launch.call_args_list[0].args[2] for call in launch.call_args_list))
        with patch("sys.argv", ["fixture", "fixture.deb", "--electron", "--folder-file-view"]), \
             patch.dict(probe.os.environ, {**probe.FOLDER_CI, "GITHUB_SHA": "a"*40}, clear=True), \
             patch.object(probe, "probe", return_value=probe.FOLDER_FILES_PASS), \
             redirect_stdout(io.StringIO()) as output:
            self.assertEqual(probe.main(), 0)
        row = json.loads(output.getvalue())
        self.assertEqual(row["peerRuntimeFallback"], "DISPLAYED_UNAVAILABLE_NO_OBSERVER")
        self.assertEqual(row["fileChanges"], "TWO_RUN_FILE_LIST_TREE_NOT_VIEWPORT")
        self.assertEqual(row["nativeGui"], "OS_ACCESSIBILITY_TREE_NOT_VIEWPORT")
        self.assertEqual(row["windowsAcceptance"], "NOT_RUN")
        self.assertEqual(row["provider"], "NOT_RUN")

    def test_task_receipt_keeps_native_provider_and_windows_unverified(self):
        args = ["fixture", "fixture.deb", "--electron", "--folder-two-run-task"]
        admitted = {**probe.FOLDER_CI, "GITHUB_SHA": "a"*40}
        with patch("sys.argv", args), patch.dict(probe.os.environ, admitted, clear=True), \
             patch.object(probe, "probe", return_value=probe.FOLDER_TASK_PASS) as observe, \
             redirect_stdout(io.StringIO()) as output:
            self.assertEqual(probe.main(), 0)
        self.assertTrue(observe.call_args.kwargs["desktop"])
        self.assertIsNotNone(observe.call_args.kwargs["reopen"])
        row = json.loads(output.getvalue())
        self.assertEqual(row["desktopReopen"], "EXACT_PROFILE_REOPENED")
        self.assertEqual(row["runRouting"], "TWO_RUN_NEIGHBOR_UNCHANGED")
        self.assertEqual(row["provider"], "NOT_RUN")
        self.assertEqual(row["windowsAcceptance"], "NOT_RUN")

    def test_installed_stop_recognizes_only_the_cancel_and_confirm_proof(self):
        from scripts import probe_orca_folder_task as fixture
        for observed, expected in [(fixture.STOP_PASS, probe.FOLDER_STOP_PASS),
                                   (fixture.PASS, fixture.PASS),
                                   ("FOLDER_STOP_NEIGHBOR_CHANGED_AFTER", "FOLDER_STOP_NEIGHBOR_CHANGED_AFTER")]:
            with self.subTest(observed=observed), patch.object(fixture, "inspect_reopened_task", return_value=observed) as inspect, \
                 patch.object(probe, "local_status", return_value=("RUNTIME_REACHABLE", ("local", 42))):
                _, (_, follow_up) = probe.installed_task_check("a"*40, stop=True)
                self.assertEqual(follow_up("orca", {}, Path("/fixture")), expected)
                self.assertTrue(inspect.call_args.kwargs["stop"])

    def test_stop_receipt_never_claims_native_cancellation(self):
        args = ["fixture", "fixture.deb", "--electron", "--folder-two-run-stop"]
        admitted = {**probe.FOLDER_CI, "GITHUB_SHA": "a"*40}
        with patch("sys.argv", args), patch.dict(probe.os.environ, admitted, clear=True), \
             patch.object(probe, "probe", return_value=probe.FOLDER_STOP_PASS), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(probe.main(), 0)
        row = json.loads(output.getvalue())
        self.assertEqual(row["runStop"], "CANCEL_NO_CHANGE_CONFIRM_NO_NATIVE_LAUNCH")
        self.assertEqual(row["runRouting"], "TWO_RUN_NEIGHBOR_UNCHANGED")
        self.assertEqual(row["taskInbox"], "NOT_RUN")
        self.assertEqual(row["providerCancellation"], "NOT_RUN")
        self.assertEqual(row["windowsAcceptance"], "NOT_RUN")

    def test_runbox_stays_distinct_from_desktop_reopen_or_native_provider(self):
        args = ["fixture", "fixture.deb", "--electron", "--folder-runbox"]
        admitted = {**probe.FOLDER_CI, "GITHUB_SHA": "a"*40}
        with patch("sys.argv", args), patch.dict(probe.os.environ, admitted, clear=True), \
             patch.object(probe, "probe", return_value=probe.FOLDER_RUNBOX_PASS) as inspect, \
             redirect_stdout(io.StringIO()) as output:
            self.assertEqual(probe.main(), 0)
        receipt = json.loads(output.getvalue())
        self.assertEqual(receipt["runboxSetup"], "EXACT_REPOSITORY_BOUND_AFTER_WORKER_RESTART")
        for key in ("desktopReopen", "provider", "windowsAcceptance"):
            self.assertEqual(receipt[key], "NOT_RUN")
        self.assertTrue(inspect.call_args.kwargs["desktop"])
        self.assertIsNone(inspect.call_args.kwargs["reopen"])

    def test_folder_probe_does_not_enable_dev_worker_or_accept_headless(self):
        for extra in (["--worker"], ["--desktop-panel"], ["--file-changes"], ["--peer-stop"], ["--reopen-run"], []):
            args = ["fixture", "fixture.deb", "--folder-plugin", *extra, *(["--electron"] if extra else [])]
            with self.subTest(extra=extra), patch("sys.argv", args), patch.object(probe, "probe") as check:
                with self.assertRaises(SystemExit) as raised:
                    probe.main()
                self.assertEqual(raised.exception.code, 2)
                check.assert_not_called()
