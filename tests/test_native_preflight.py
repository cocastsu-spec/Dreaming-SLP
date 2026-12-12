import ctypes
from hashlib import sha256
from pathlib import Path
import platform
import socket
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from scripts.native_preflight import _probe_socket, _probe_windows_pipe, _windows_display, inspect, resolved


class NativePreflightTests(TestCase):
    def test_manifest_unavailable_is_not_a_pass(self):
        none = lambda _: None
        report = inspect(lookup=none)
        self.assertEqual(report["executables"]["orca"],"missing")
        self.assertEqual(report["orca_manifest"],"not_run")
        self.assertEqual(report["release"],"not_verified")
        self.assertIsNone(resolved("orca",".",none))

    def test_denied_socket_retains_errno_as_distinct_blocker(self):
        with mock.patch("scripts.native_preflight.socket.socket",side_effect=PermissionError(1,"fixture")):
            self.assertEqual(_probe_socket(socket.AF_INET), {"status":"blocked","errno":1,"stage":"create"})

    def test_socket_creation_does_not_count_when_listen_is_denied(self):
        with mock.patch("scripts.native_preflight.socket.socket") as socket_factory:
            listener = socket_factory.return_value.__enter__.return_value
            listener.listen.side_effect = PermissionError(1, "discard local-only detail")
            report = _probe_socket(socket.AF_INET, bind=("127.0.0.1", 0))
        self.assertEqual(report, {"status":"blocked","errno":1,"stage":"listen"})
        listener.bind.assert_called_once_with(("127.0.0.1", 0))

    def test_configured_path_and_manifest_rejection_do_not_leak_path(self):
        with TemporaryDirectory() as tmp:
            binary = Path(tmp)/"not-executable"
            binary.write_text("fixture",encoding="utf-8")
            with (mock.patch("scripts.native_preflight._probe_windows_pipe",return_value={"status":"not_applicable"}),
                  mock.patch("scripts.native_preflight.subprocess.run",return_value=mock.Mock(returncode=2))):
                report=inspect(orca=binary.resolve(),orca_sha256=sha256(b"fixture").hexdigest(),lookup=lambda _:None)
            self.assertEqual(report["executables"]["orca"],"present")
            self.assertEqual(report["orca_identity"],"matched")
            self.assertEqual(report["orca_manifest"],"rejected")
            self.assertNotIn(tmp,str(report))

    def test_path_discovery_and_unpinned_or_wrong_pin_never_execute(self):
        with TemporaryDirectory() as tmp:
            binary = Path(tmp).resolve()/"orca-fixture"
            binary.write_bytes(b"fixture")
            lookup = lambda name: str(binary) if name=="orca-ide" else None
            with (mock.patch("scripts.native_preflight._probe_windows_pipe",return_value={"status":"not_applicable"}),
                  mock.patch("scripts.native_preflight.subprocess.run") as execute):
                for fields,expected in (({},"not_checked"),({"orca":binary},"not_pinned"),
                                        ({"orca":binary,"orca_sha256":"0"*64},"mismatch"),
                                        ({"orca":binary,"orca_sha256":"invalid"},"invalid_pin")):
                    with self.subTest(identity=expected):
                        report = inspect(lookup=lookup,**fields)
                        self.assertEqual(report["executables"]["orca"],"present")
                        self.assertEqual(report["orca_identity"],expected)
                        self.assertEqual(report["orca_manifest"],"not_run")
                execute.assert_not_called()

    def test_windows_pipe_probe_bounds_child_and_sanitizes_failures(self):
        with mock.patch("scripts.native_preflight.subprocess.run") as run:
            self.assertEqual(_probe_windows_pipe("linux"),{"status":"not_applicable"})
            run.assert_not_called()
            run.return_value = mock.Mock(stdout=b'{"status":"available"}')
            self.assertEqual(_probe_windows_pipe("windows"),{"status":"available"})
            self.assertEqual(run.call_args.args[0][-1],"--pipe-child")
            self.assertEqual(run.call_args.kwargs["timeout"],5)
            run.return_value.stdout = b'{"status":"blocked","stage":"create","errno":13}'
            self.assertEqual(_probe_windows_pipe("windows"),{"status":"blocked","stage":"create","errno":13})
            run.return_value.stdout = b'{"status":"available","path":"private pipe address"}'
            self.assertEqual(_probe_windows_pipe("windows")["stage"],"probe_unavailable")
            run.side_effect = subprocess.TimeoutExpired("private command",5)
            self.assertEqual(_probe_windows_pipe("windows"),{"status":"blocked","stage":"timeout","errno":None})

    def test_windows_pipe_probe_only_runs_on_windows(self):
        native = platform.system().lower()
        report = _probe_windows_pipe(native)
        if native == "windows":
            self.assertIn(report["status"],("available","blocked"))
            if report["status"]=="blocked":
                self.assertIn(report["stage"],("create","roundtrip","timeout","probe_unavailable"))
        else:
            self.assertEqual(report,{"status":"not_applicable"})

    def test_windows_station_visibility_is_not_assumed(self):
        user32 = mock.Mock()
        user32.GetProcessWindowStation.return_value = 123

        def visible(handle, index, output, size, needed):
            self.assertEqual((handle, index, size), (123, 1, 12))
            ctypes.cast(output, ctypes.POINTER(ctypes.c_uint32))[2] = 1
            return 1

        load = lambda _: user32
        user32.GetUserObjectInformationW.side_effect = visible
        self.assertEqual(_windows_display(load), "possible")
        user32.GetUserObjectInformationW.side_effect = None
        user32.GetUserObjectInformationW.return_value = 1
        self.assertEqual(_windows_display(load), "missing")
        user32.GetUserObjectInformationW.return_value = 0
        self.assertEqual(_windows_display(load), "unknown")
        user32.GetUserObjectInformationW.reset_mock()
        user32.GetProcessWindowStation.return_value = None
        self.assertEqual(_windows_display(load), "unknown")
        user32.GetUserObjectInformationW.assert_not_called()

    def test_windows_inspection_reports_inaccessible_station_as_unknown(self):
        with mock.patch("scripts.native_preflight.platform.system",return_value="Windows"), \
             mock.patch("scripts.native_preflight._windows_display",return_value="unknown"), \
             mock.patch.dict("scripts.native_preflight.os.environ",{"DISPLAY":"local-fixture"}):
            report = inspect(lookup=lambda _: None)
        self.assertEqual(report["display"],"unknown")
        self.assertEqual(report["transport"]["unix"]["status"],"not_applicable")
        self.assertEqual(report["release"],"not_verified")

    def test_only_native_windows_11_x64_workstation_is_candidate_host(self):
        def version(build, product_type):
            return mock.Mock(major=10, build=build, product_type=product_type)

        cases = [
            (version(26100, 1), (0, 0x8664), "native_x64_workstation"),
            (version(26100, 3), (0, 0x8664), "not_workstation"),
            (version(26100, 2), (0, 0x8664), "not_workstation"),
            (version(19045, 1), (0, 0x8664), "not_windows_11"),
            (version(26100, 1), (0, 0xAA64), "not_x64_host"),
            (version(26100, 1), (0x8664, 0xAA64), "not_x64_host"),
            (version(26100, 1), (0x014C, 0x8664), "not_native_process"),
            (version(26100, 1), OSError("sensitive outcome"), "unknown"),
        ]
        for release, machines, expected in cases:
            with self.subTest(expected=expected):
                with (mock.patch("scripts.native_preflight.platform.system",return_value="Windows"),
                      mock.patch("scripts.native_preflight.sys.getwindowsversion",return_value=release,create=True),
                      mock.patch("scripts.native_preflight.machine_pair",
                                 return_value=machines,side_effect=machines if isinstance(machines,Exception) else None),
                      mock.patch("scripts.native_preflight._windows_display",return_value="missing"),
                      mock.patch("scripts.native_preflight._probe_windows_pipe",return_value={"status":"available"})):
                    report = inspect(lookup=lambda _:None)
                self.assertEqual(report["windows11X64Host"],expected)
                self.assertEqual(report["display"],"missing")
                self.assertEqual(report["release"],"not_verified")
                self.assertNotIn("sensitive outcome",str(report))

    def test_input_desktop_reads_only_the_borrowed_thread_handle(self):
        from scripts.native_preflight import _windows_thread_desktop_input
        user32, kernel32 = mock.Mock(), mock.Mock()
        kernel32.GetCurrentThreadId.return_value = 42
        user32.GetThreadDesktop.return_value = 91
        load = {"user32":user32, "kernel32":kernel32}.get

        def respond(handle, index, output, size, needed):
            self.assertEqual((handle,index,size),(91,6,4))
            ctypes.cast(output,ctypes.POINTER(ctypes.c_int32))[0] = 1
            ctypes.cast(needed,ctypes.POINTER(ctypes.c_uint32))[0] = 4
            return 1

        user32.GetUserObjectInformationW.side_effect = respond
        self.assertEqual(_windows_thread_desktop_input(load), "receiving_input")
        user32.GetThreadDesktop.assert_called_once_with(42)
        user32.CloseDesktop.assert_not_called()
        user32.SetThreadDesktop.assert_not_called()
        user32.SendInput.assert_not_called()

        user32.GetUserObjectInformationW.side_effect = lambda *_: 1
        self.assertEqual(_windows_thread_desktop_input(load), "unconfirmed")
        user32.GetUserObjectInformationW.side_effect = OSError("private desktop detail")
        self.assertEqual(_windows_thread_desktop_input(load), "unconfirmed")

    def test_gui_preflight_candidate_requires_input_and_native_workstation(self):
        values = (("native_x64_workstation","receiving_input","available","candidate"),
                  ("native_x64_workstation","not_receiving_input","available","blocked"),
                  ("not_workstation","receiving_input","available","blocked"),
                  ("native_x64_workstation","receiving_input","blocked","blocked"))
        for host, desktop, pipe, expected in values:
            with (self.subTest(host=host, desktop=desktop, pipe=pipe),
                mock.patch("scripts.native_preflight.platform.system",return_value="Windows"),
                mock.patch("scripts.native_preflight._windows_display",return_value="possible"),
                mock.patch("scripts.native_preflight._windows_11_x64_host",return_value=host),
                mock.patch("scripts.native_preflight._windows_thread_desktop_input",return_value=desktop),
                mock.patch("scripts.native_preflight._probe_windows_pipe",return_value={"status":pipe}),
            ):
                result = inspect(lookup=lambda _: None)
            self.assertEqual(result["windows11X64GuiPreflight"],expected)
            self.assertEqual(result["release"],"not_verified")
