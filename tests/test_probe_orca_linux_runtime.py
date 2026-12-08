import json
from pathlib import Path
from subprocess import CompletedProcess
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
