from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import probe_orca_dev_worker as probe


def ok(result):
    return 0,{"ok":True,"result":result}


def error(code,status,data,message=""):
    return code,{"ok":False,"error":{"code":status,"data":data,"message":message}}


def package(directory, *, capabilities=probe.CAPABILITIES):
    return {"valid":True,"path":str(directory),"contentHash":probe.CONTENT_SHA,
            "plugin":{"pluginKey":probe.KEY,"version":"0.1.0","needsApproval":True,
                      "grants":{"execution":"trusted-worker",
                                "capabilities":[{"kind":x} for x in sorted(capabilities)]}}}


def proof():
    return {"pluginKey":probe.KEY,"name":probe.METHOD,
            "result":{"scope":"DECLARATIONS_ONLY","desktop":"NOT_VERIFIED","runtimeIdentity":"NOT_VERIFIED",
                      "leadLaunch":"NOT_WIRED","leadFocus":"NOT_WIRED",
                      "methods":dict.fromkeys(("workspaceList","agentList","agentLaunch",
                                               "terminalFocus","workspaceContext"),"EXPOSED")}}


class OrcaWorkerProbeTests(unittest.TestCase):
    def test_worker_read_uses_only_pinned_dev_folder_and_matches_validation_denial(self):
        for rejection, expected in (("action_failed","LOCAL_DEV_WORKER_OBSERVED"),
                                    ("wrong-error","WORKER_DENIAL_NOT_OBSERVED")):
            with TemporaryDirectory() as folder:
                temp=Path(folder)
                directory=temp/"staged-plugin"
                fingerprint="v1:"+"5"*64
                sequence=[ok(package(directory)),ok({"plugins":[]}),ok({"enabled":True,"plugins":[]}),
                          error(3,"approval_required",{"approvalFingerprint":fingerprint,"command":"never execute"}),
                          ok(package(directory)),
                          ok({"pluginKey":probe.KEY,"path":str(directory),"approval":"approve-flag"}),
                          ok({**package(directory),"contentHash":probe.GENERATED_TYPES_CONTENT_SHA}),
                          ok(proof()),error(1,"plugin_request_failed",{"requestCode":rejection},
                                            f"{probe.KEY} answered {probe.METHOD} with action_failed: VALIDATION"),
                          ok({**package(directory),"contentHash":probe.GENERATED_TYPES_CONTENT_SHA})]
                with patch.object(probe,"stage"), patch.object(probe,"_snapshot",return_value=(None,probe.STAGE_SHA)), \
                     patch.object(probe,"_rpc",side_effect=sequence) as rpc:
                    self.assertEqual(probe.inspect_worker("verified-cli",{},temp),expected)
                calls=[call.args[2:] for call in rpc.call_args_list]
                self.assertEqual(calls[5],("plugin","dev","load",str(directory),"--approve",fingerprint))
                self.assertEqual(calls[7][:5],("plugin","dev","request",probe.KEY,probe.METHOD))
                self.assertTrue(all("never execute" not in call for call in calls))

    def test_new_grant_or_existing_plugin_stops_before_enabling(self):
        with TemporaryDirectory() as folder:
            temp=Path(folder)
            directory=temp/"staged-plugin"
            extra=probe.CAPABILITIES|{"agent:launch"}
            with patch.object(probe,"stage"), patch.object(probe,"_snapshot",return_value=(None,probe.STAGE_SHA)), \
                 patch.object(probe,"_rpc",return_value=ok(package(directory,capabilities=extra))) as rpc:
                self.assertEqual(probe.inspect_worker("fixture",{},temp),"PLUGIN_CONTENT_MISMATCH")
                self.assertEqual(rpc.call_count,1)
        with TemporaryDirectory() as folder:
            temp=Path(folder)
            directory=temp/"staged-plugin"
            with patch.object(probe,"stage"), patch.object(probe,"_snapshot",return_value=(None,probe.STAGE_SHA)), \
                 patch.object(probe,"_rpc",side_effect=[ok(package(directory)),ok({"plugins":[{"pluginKey":probe.KEY}]})]) as rpc:
                self.assertEqual(probe.inspect_worker("fixture",{},temp),"UNRECOGNIZED_PROFILE_PLUGIN")
                self.assertEqual(rpc.call_count,2)


    def test_unavailable_inventory_is_not_mistaken_for_a_nonempty_profile(self):
        with TemporaryDirectory() as folder:
            temp=Path(folder)
            directory=temp/"staged-plugin"
            sequence=[ok(package(directory)),error(1,"runtime_unsupported",{})]
            with patch.object(probe,"stage"), patch.object(probe,"_snapshot",return_value=(None,probe.STAGE_SHA)), \
                 patch.object(probe,"_rpc",side_effect=sequence) as rpc:
                self.assertEqual(probe.inspect_worker("fixture",{},temp),"PLUGIN_SERVICE_UNAVAILABLE")
                self.assertEqual(rpc.call_count,2)


    def test_only_exact_workerless_bundles_are_admitted_and_recipes_stay_unapproved(self):
        def row(key,status):
            execution, checksum=probe._BUNDLED[key]
            return {"pluginKey":key,"version":"1.0.0","bundled":True,"isDev":False,"hasWorker":False,
                    "execution":execution,"capabilities":[],"commands":[],"panels":[],"status":status,
                    "source":{"kind":"bundled","contentHash":checksum}}
        theme=row("stablyai.orca-vscode-default-themes","running")
        recipe=row("stablyai.orca-multipass-recipes","pending")
        self.assertTrue(probe._bundled_inventory([theme,recipe]))
        for rows in ([theme,theme],[{**theme,"hasWorker":True}],[{**recipe,"status":"idle"}],
                     [{**theme,"source":{**theme["source"],"contentHash":"0"*64}}],
                     [{**theme,"pluginKey":probe.KEY}],[{**theme,"commands":[{"id":"unsafe"}]}]):
            self.assertFalse(probe._bundled_inventory(rows))
