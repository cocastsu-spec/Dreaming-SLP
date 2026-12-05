from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from scripts.native_preflight import _probe_socket, inspect, resolved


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
            with mock.patch("scripts.native_preflight.subprocess.run",return_value=mock.Mock(returncode=2)):
                report=inspect(orca=binary,lookup=lambda _:None)
            self.assertEqual(report["executables"]["orca"],"present")
            self.assertEqual(report["orca_manifest"],"rejected")
            self.assertNotIn(tmp,str(report))
