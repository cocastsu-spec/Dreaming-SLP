import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from dreaming_slp.bridge import dispatch
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal,Store
from scripts import probe_orca_peer_stop as probe
from scripts.stage_orca import stage


def success(action,data):
    return 0,{"ok":True,"result":{"pluginKey":"local.slp-control","name":action,"result":data}}


def denied(action,reason):
    return 1,{"ok":False,"error":{"code":"plugin_request_failed","data":{"requestCode":"action_failed"},
              "message":f"local.slp-control answered {action} with action_failed: {reason}"}}


class PeerStopProofTest(unittest.TestCase):
    def test_real_bridge_stops_unsent_launch_only_and_probe_rejects_wrong_proof(self):
        self._exercise(False)

    def test_claimed_launch_and_late_ack_stay_uncertain(self):
        self._exercise(True)

    def _exercise(self,claimed):
        for wrong in (False,True):
            with self.subTest(wrong=wrong), TemporaryDirectory() as path:
                root=Path(path).resolve()
                data=root/"primary"/"profile"/"dreaming-slp-runtime-v1"
                data.mkdir(parents=True)
                stage_data=root/"stage-data"
                stage_data.mkdir()
                stage(root/"stage",stage_data,Path(sys.executable))
                store=Store(data/"dreaming-slp.sqlite")
                kernel=Kernel(store)
                def call(action,body):
                    if action=="dreaming.create":
                        run=str(uuid4())
                        actor=Principal("human",frozenset({"CreateRun@run/"+run}))
                        kernel.command(actor,run,"CreateRun",{"key":"create","version":0,"generation":1,
                            "payload":{"lead":"lead-"+run,"supervisor":"sup-"+run,"objective":body["objective"]}})
                        return success(action,run)
                    if action=="dreaming.ackCreate":
                        return success(action,True)
                    run=body["run"]
                    stream="run/"+run
                    actor=Principal("human",frozenset({"StopPeer@"+stream,"read@"+stream}))
                    snap=store.snapshot(actor,stream,include_instance=True)
                    task=snap["state"]["tasks"][body["taskId"]]
                    if (task["peer"],task["attempt"])!=(body["peer"],body["attempt"]):
                        return denied(action,"STALE_PEER_TARGET")
                    if task["status"] in {"STOPPED","STOPPING"}:
                        return success(action,{"status":task["status"],**({"proof":task["stopProof"]} if "stopProof" in task else {})})
                    response=dispatch(store,actor,{"schemaVersion":1,"stream":stream,"operation":"OwnerStopPeer",
                        "body":{"key":"stop","version":snap["sequence"],"generation":snap["generation"],
                                "storeInstance":body["storeInstance"],
                                "payload":{k:body[k] for k in ("taskId","peer","attempt")}}})
                    return success(action,{**response["data"],"proof":"WRONG_PROOF"} if wrong else response["data"])
                outcome=probe.inspect_peer_stop(call,root/"stage",root,os.environ,python=sys.executable,claimed=claimed)
                expected=("PEER_STOP_CLAIM_NOT_UNCERTAIN",probe.CLAIMED_PASS) if claimed else ("PEER_STOP_UNSENT_PROOF_UNCONFIRMED",probe.PASS)
                self.assertEqual(outcome,expected[0 if wrong else 1])
