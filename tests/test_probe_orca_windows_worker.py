import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import probe_orca_windows_worker as probe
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
