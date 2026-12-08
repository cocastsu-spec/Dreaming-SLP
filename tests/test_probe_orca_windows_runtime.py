import errno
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
