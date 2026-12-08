import copy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from scripts.check_orca_candidate_inventory import check
from scripts.stage_orca import stage
from scripts.verify_worker_install import _snapshot


def observed(result):
    return {"ok":True,"result":result}


def status(pid=1234, runtime="private-runtime"):
    return {"ok":True,"id":"local-status","_meta":{"runtimeId":runtime},
            "result":{"target":{"kind":"local"},"app":{"running":True,"pid":pid},
                      "graph":{"state":"ready"},"runtime":{"reachable":True,"runtimeId":runtime,
                      "state":"ready","connectionState":"connected","appVersion":"1.4.290"}}}


class CandidateInventoryTests(unittest.TestCase):
    def setUp(self):
        scratch=TemporaryDirectory(prefix="Orca thử nghiệm ")
        self.addCleanup(scratch.cleanup)
        base=Path(scratch.name).resolve()
        self.stage=base/"staged plug-in"
        data=base/"data"
        data.mkdir()
        stage(self.stage,data,Path(sys.executable).resolve())
        _,self.digest=_snapshot(self.stage)
        self.vendor="a"*64
        self.key="local.slp-control"
        self.inspect=observed({"path":str(self.stage),"file":str(self.stage/"orca-plugin.json"),
           "kind":"plugin","valid":True,"contentHash":self.vendor,"plugin":{"pluginKey":self.key,
           "version":"0.1.0","name":"Dreaming-SLP"}})
        self.row={"pluginKey":self.key,"name":"Dreaming-SLP","version":"0.1.0",
                  "execution":"trusted-worker","status":"idle","isDev":True}
        self.before={"before":status(),"after":status(),"inventory":observed({"plugins":[]}),
                     "inspect":self.inspect}

    def verdict(self, packet, phase="before", digest=None):
        answer=check(self.stage,expected_stage=digest or self.digest,expected_orca_content=self.vendor,
                     expected_pid=1234,expected_version="1.4.290",phase=phase,packet=packet)
        self.assertEqual(set(answer),{"classification","nativeGui","nativeProvider"})
        self.assertEqual(answer["nativeGui"],"NOT_RUN")
        self.assertEqual(answer["nativeProvider"],"NOT_RUN")
        return answer["classification"]

    def test_preflight_denies_preexisting_even_disabled_or_dev_and_requires_exact_fingerprints(self):
        self.assertEqual(self.verdict(self.before),"MATCHED_PRELOAD_READS")
        for entry in ({"pluginKey":self.key,"status":"disabled","version":"1.3.0"},
                      {**self.row,"pluginKey":"LOCAL.SLP-CONTROL"},self.row):
            packet={**self.before,"inventory":observed({"plugins":[entry]})}
            self.assertEqual(self.verdict(packet),"KEY_COLLISION")
        self.assertEqual(self.verdict(self.before,digest="f"*64),"STAGE_DIGEST_MISMATCH")
        tampered=copy.deepcopy(self.before)
        tampered["inspect"]["result"]["contentHash"]="e"*64
        self.assertEqual(self.verdict(tampered),"INSPECT_MISMATCH")
        self.assertEqual(self.verdict({**self.before,"after":status(pid=4444)}),"RUNTIME_UNCONFIRMED")
        self.assertEqual(self.verdict({**self.before,"after":status(runtime="another")}),"RUNTIME_UNCONFIRMED")

    def test_postload_check_rejects_other_path_duplicate_row_or_hidden_preexisting_key(self):
        packet={**self.before,"preloadInventory":self.before["inventory"],
             "load":observed({"pluginKey":self.key,"path":str(self.stage),"plugin":self.row}),
             "inventory":observed({"plugins":[self.row]})}
        self.assertEqual(self.verdict(packet,"after"),"MATCHED_POSTLOAD_READS")
        self.assertEqual(self.verdict({**packet,"preloadInventory":packet["inventory"]},"after"),
                         "KEY_COLLISION")
        self.assertEqual(self.verdict({**packet,"inventory":observed({"plugins":[self.row,self.row]})},
                                      "after"),"INVENTORY_MISMATCH")
        wrong={**packet,"load":observed({"pluginKey":self.key,"path":"/neighbor","plugin":self.row})}
        self.assertEqual(self.verdict(wrong,"after"),"LOAD_MISMATCH")
        installed={**self.row,"isDev":False}
        self.assertEqual(self.verdict({**packet,"inventory":observed({"plugins":[installed]})},
                                      "after"),"LOAD_MISMATCH")
