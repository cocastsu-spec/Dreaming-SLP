import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import probe_orca_windows_worker as probe
from scripts.probe_orca_run_snapshot import configure_probe_stage
from scripts.stage_orca import stage
from scripts.probe_orca_dev_worker import CAPABILITIES, KEY


def ok(result):
    return 0,{"ok":True,"result":result}


def inspect(directory,digest):
    return {"valid":True,"path":str(directory),"contentHash":digest,
            "plugin":{"pluginKey":KEY,"version":"0.1.0","needsApproval":True,
                      "grants":{"execution":"trusted-worker",
                                "capabilities":[{"kind":v} for v in sorted(CAPABILITIES)]}}}


class WindowsOrcaWorkerReferenceTests(unittest.TestCase):
    def test_native_fingerprints_come_from_separate_reference_before_and_after_types(self):
        directory=Path("reference").resolve()
        bare,typed="1"*64,"2"*64
        with patch.object(probe,"_rpc",side_effect=[ok(inspect(directory,bare)),ok({"typeFiles":["fixture"]}),
                                                   ok(inspect(directory,typed))]) as rpc:
            self.assertEqual(probe._reference("pinned",{},directory),(bare,typed))
        self.assertEqual([c.args[2:4] for c in rpc.call_args_list],
                         [("plugin","inspect"),("plugin","types"),("plugin","inspect")])
        bad=inspect(directory,bare)
        bad["plugin"]["grants"]["capabilities"].append({"kind":"agent:launch"})
        with patch.object(probe,"_rpc",return_value=ok(bad)) as rpc:
            self.assertIsNone(probe._reference("pinned",{},directory))
            self.assertEqual(rpc.call_count,1)

    def test_reference_for_stock_uses_pinned_payload_and_rejects_worker(self):
        with TemporaryDirectory() as folder:
            resources=Path(folder).resolve()/"resources"
            cli=resources/"bin"/"orca.exe"
            key="stablyai.orca-github-vscode-theme"
            directory=resources/"plugins"/"launch"/key
            directory.mkdir(parents=True)
            manifest=directory/"orca-plugin.json"
            manifest.write_text("{}",encoding="utf-8")
            row={"valid":True,"path":str(directory),"contentHash":"3"*64,
                 "plugin":{"pluginKey":key,"version":"1.0.0","grants":{"execution":"data","capabilities":[]}}}
            with patch.object(probe,"_rpc",return_value=ok(row)) as rpc:
                self.assertEqual(probe._stock_reference(cli,{}),{key:("data","3"*64)})
                self.assertEqual(rpc.call_args.args[4],str(directory))
            manifest.write_text(json.dumps({"main":"unsafe.mjs"}),encoding="utf-8")
            with patch.object(probe,"_rpc") as rpc:
                self.assertIsNone(probe._stock_reference(cli,{}))
                rpc.assert_not_called()


    def test_configured_trial_reuses_only_the_exact_independent_python_and_stage_pin(self):
        with TemporaryDirectory() as folder:
            temp=Path(folder).resolve()
            cli=temp/"resources"/"bin"/"orca.exe"
            data=temp/"other-data"
            data.mkdir()
            expected=temp/"other-stage"
            python=Path(sys.executable).resolve()
            stage(expected,data,python)
            configured_stage=configure_probe_stage(expected,python)
            observed=("4"*64,"5"*64)
            with patch.object(probe,"_reference",return_value=observed) as read, \
                 patch.object(probe,"_stock_reference",return_value={}), \
                 patch.object(probe,"inspect_worker",return_value="LOCAL_TEST_RUN_SNAPSHOT_OBSERVED") as worker:
                self.assertEqual(probe.inspect_windows_worker(cli,{},temp,configured=True),
                                 "WINDOWS_TEST_RUN_SNAPSHOT_OBSERVED")
            self.assertTrue(read.call_args.kwargs["configured"])
            self.assertEqual(worker.call_args.kwargs,{"reference":observed,"expected_bundles":{},
                                                     "configured":True,"configured_python":python,
                                                     "configured_stage":configured_stage})


    def test_windows_task_mode_is_explicitly_scoped_to_configured_probe(self):
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            cli=root/"resources"/"bin"/"orca.exe"
            observed=("4"*64,"5"*64)
            with patch.object(probe,"_reference",return_value=observed), \
                 patch.object(probe,"_stock_reference",return_value={}), \
                 patch.object(probe,"inspect_worker",return_value="LOCAL_TEST_TASK_INBOX_OBSERVED") as worker:
                self.assertEqual(probe.inspect_windows_worker(cli,{},root,configured=True,task_inbox=True),
                                 "WINDOWS_TEST_TASK_INBOX_OBSERVED")
            self.assertTrue(worker.call_args.kwargs["task_inbox"])
            with TemporaryDirectory() as second, \
                 patch.object(probe,"_reference",return_value=observed), \
                 patch.object(probe,"_stock_reference",return_value={}), \
                 patch.object(probe,"inspect_worker") as worker:
                self.assertEqual(probe.inspect_windows_worker(cli,{},Path(second).resolve(),task_inbox=True),
                                 "WINDOWS_TASK_PROFILE_NOT_CONFIGURED")
                worker.assert_not_called()


    def test_file_changes_uses_only_synthetic_repository_and_exact_python(self):
        from scripts import probe_orca_worktree_changes as scope
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            cli=root/"resources"/"bin"/"orca.exe"
            python=Path(sys.executable).resolve()
            repo=root/"repo"
            repo.mkdir()
            data=root/"fixture-data"
            data.mkdir()
            plugin=root/"fixture"
            stage(plugin,data,python)
            expected=configure_probe_stage(plugin,python,repository=repo)
            with patch.object(probe,"_reference",return_value=("4"*64,"5"*64)), \
                 patch.object(probe,"_stock_reference",return_value={}), \
                 patch.object(scope,"create_repo",return_value=repo), \
                 patch.object(probe,"inspect_worker",return_value=scope.PASS) as worker:
                self.assertEqual(probe.inspect_windows_worker(cli,{},root,file_changes=True),
                                 "WINDOWS_FILE_CHANGES_PROFILE_NOT_CONFIGURED")
                worker.assert_not_called()
                self.assertEqual(probe.inspect_windows_worker(cli,{},root,configured=True,file_changes=True),
                                 "WINDOWS_TEST_ISOLATED_FILE_CHANGES_OBSERVED")
            options=worker.call_args.kwargs
            self.assertEqual(options["configured_stage"],expected)
            self.assertEqual(options["repository"],repo)
            self.assertEqual(options["observer"].keywords,{"python":python})


    def test_peer_stop_requires_configured_probe_and_pinned_interpreter(self):
        from scripts import probe_orca_peer_stop as stop
        with TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            cli=root/"resources"/"bin"/"orca.exe"
            with patch.object(probe,"_reference",return_value=("4"*64,"5"*64)), \
                 patch.object(probe,"_stock_reference",return_value={}), \
                 patch.object(probe,"inspect_worker",return_value=stop.PASS) as worker:
                self.assertEqual(probe.inspect_windows_worker(cli,{},root,peer_stop=True),
                                 "WINDOWS_PEER_STOP_PROFILE_NOT_CONFIGURED")
                worker.assert_not_called()
                self.assertEqual(probe.inspect_windows_worker(cli,{},root,configured=True,peer_stop=True),
                                 "WINDOWS_TEST_UNSENT_PEER_STOP_OBSERVED")
            observer=worker.call_args.kwargs["observer"]
            self.assertIs(observer.func,stop.inspect_peer_stop)
            self.assertEqual(observer.keywords,{"python":Path(sys.executable).resolve()})
