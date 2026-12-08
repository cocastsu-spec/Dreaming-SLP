from copy import deepcopy
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import probe_orca_panel_task as probe
from tests.test_panel_task_proof import packet
from tests.test_probe_orca_reopen import result


class LiveTaskProbeTests(unittest.TestCase):
    def test_exact_capture_is_compared_to_durable_request_and_wrong_role(self):
        for shot_ok, role_denied, verdict in (
            (True, True, probe.PASS),
            (False, True, "LIVE_TASK_SHOT_UNCONFIRMED"),
            (True, False, "LIVE_TASK_LEAD_SCOPE_UNCONFIRMED"),
        ):
            with self.subTest(shot_ok=shot_ok, role_denied=role_denied), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                profile = root / "primary" / "profile"
                profile.mkdir(parents=True)
                readback = packet()
                expected = deepcopy(probe.EXPECTED)
                run = readback["run"]
                request = next(iter(readback["after"]["state"]["taskRequests"]))
                readback["after"]["state"]["taskRequests"][request] = {
                    **expected, "requestedBy": "human", "status": "PENDING_LEAD"}
                readback["lead"]["request"] = {**expected, "requestId": request, "status": "PENDING_LEAD"}

                def capture(out, acts):
                    self.assertEqual(acts, probe.task_actions(run, expected))
                    out.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + struct.pack(">II", 630, 480))
                    return (0 if shot_ok else 1), {"ok": shot_ok, "result": {
                        **readback["shot"], "path": str(out), "width": 630, "height": 480}}

                route = Mock(side_effect=[result("dreaming.runs", []),result("dreaming.lastOpenRun",None),
                                          result("dreaming.create",run),result("dreaming.ackCreate",True)])
                shoot = Mock(side_effect=capture)
                with patch.object(probe, "_owner_snapshot", side_effect=[readback["before"], readback["after"]]) as snap, \
                    patch.object(probe, "_bridge_read", side_effect=[{"ok":True,"result":readback["lead"]},
                        {"ok":False,"error":"SCOPE_DENIED"} if role_denied else {"ok":True}]) as inbox:
                    self.assertEqual(probe.inspect_task_form(route, root, root, {"ORCA_USER_DATA_PATH":str(profile)},
                        candidate=readback["candidate"],prepare_window=lambda:True,capture=shoot),verdict)
                    self.assertEqual(snap.call_count,2 if shot_ok else 1)
                    self.assertEqual(inbox.call_count,2 if shot_ok else 0)
                self.assertEqual(route.call_count,4)
                self.assertEqual(shoot.call_count,1)
