from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import probe_orca_folder_native_stop as proof

RUN = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


class OrcaInstalledPeerStopTest(unittest.TestCase):
    def test_installed_stop_routes_cancel_confirm_and_exact_reopened_run(self):
        for cancel_mutates in (False,True):
            with self.subTest(cancel_mutates=cancel_mutates), TemporaryDirectory() as directory:
                temp = Path(directory).resolve()
                profile = temp/"primary"/"profile"
                profile.mkdir(parents=True)
                rows = {key:{"storeInstance":"0"*32,"state":{"tasks":{}}} for key in (RUN,OTHER)}
                handoff = {"run":RUN,"neighbor":OTHER,"baseline":deepcopy(rows[RUN]),
                           "neighbor_baseline":deepcopy(rows[OTHER])}
                calls = []

                def capture(_path, actions):
                    calls.append(actions)
                    if len(calls)==1 and cancel_mutates:
                        rows[RUN]["state"]["unexpected"] = True
                    if len(calls)==2:
                        rows[RUN]["state"]["tasks"][proof.TASK]["status"] = "STOPPING"
                    return "ACTION_2_CONTROL_NOT_FOUND" if len(calls)==3 else None

                def exercise(_exe,_digest,_root,report,*,installed):
                    _, run, neighbor, request_stop, read_stopped = installed
                    self.assertEqual((run,neighbor),(RUN,OTHER))
                    rows[RUN]["state"]["tasks"][proof.TASK] = {"status":"IN_PROGRESS"}
                    if not request_stop():
                        return False
                    self.assertEqual(rows[RUN]["state"]["tasks"][proof.TASK]["status"],"STOPPING")
                    rows[RUN]["state"]["tasks"][proof.TASK]["status"] = "STOPPED"
                    return read_stopped()

                with (patch.object(proof,"_pinned_binary",return_value=("matched",None)),
                      patch.object(proof,"selection_readback",return_value="RUN_PREFERENCE_MATCHED"),
                      patch.object(proof,"_owner_snapshot",side_effect=lambda _d,_s,_e,key,**kw:deepcopy(rows[key])),
                      patch.object(proof,"Store"), patch.object(proof,"exercise",side_effect=exercise),
                      patch.object(proof,"shot_issue",side_effect=lambda reply,*_:reply)):
                    outcome = proof.inspect_installed_peer_stop(temp/"codex.exe",temp,
                        {"ORCA_USER_DATA_PATH":str(profile)},handoff,prepare=lambda:True,
                        capture=capture,python=Path("python"))
                self.assertEqual(outcome,"INSTALLED_PEER_STOP_CANCEL_MUTATED_SCOPE" if cancel_mutates else proof.PASS)
                self.assertEqual(len(calls),1 if cancel_mutates else 3)
                for actions in calls:
                    self.assertEqual(actions[0],{"press":{"text":f"{RUN} (đang xem)"}})
                    self.assertEqual(actions[1],{"press":{"text":"Stop Peer"}})
                self.assertEqual(calls[0][-1],{"press":{"text":"Hủy"}})
                if not cancel_mutates:
                    self.assertEqual(calls[1][-1],{"press":{"text":"Xác nhận dừng Peer"}})
