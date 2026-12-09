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
        for installed, shot_ok, role_denied, verdict in (
            (False, True, True, probe.PASS),
            (True, True, True, probe.PASS),
            (False, False, True, "LIVE_TASK_SHOT_CLI_NONZERO_REQUEST_OBSERVED"),
            (False, True, False, "LIVE_TASK_LEAD_SCOPE_UNCONFIRMED"),
        ):
            with self.subTest(installed=installed, shot_ok=shot_ok, role_denied=role_denied), TemporaryDirectory() as folder:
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
                    out.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + struct.pack(">II", 630, 480))
                    if acts is None:
                        return 0, {"ok":True,"result":{"path":str(out),"width":630,"height":480,
                                                      "settled":True,"errors":[],"pendingRequests":0}}
                    self.assertEqual(acts, probe.task_actions(run, expected, restored=True, refresh=installed))
                    return (0 if shot_ok else 1), {"ok":shot_ok,"result":{
                        **readback["shot"],"actions":[{"ok":True} for _ in acts],
                        "path":str(out),"width":630,"height":480}}

                hint={"run":run,"storeInstance":readback["before"]["storeInstance"]}
                route = Mock(side_effect=[result("dreaming.runs", []),result("dreaming.lastOpenRun",None),
                    result("dreaming.create",run),result("dreaming.ackCreate",True),result("dreaming.runs",[run]),
                    result("dreaming.rememberOpenRun",hint),result("dreaming.lastOpenRun",hint)])
                shoot = Mock(side_effect=capture)
                with patch.object(probe, "_owner_snapshot", side_effect=[readback["before"], readback["before"], readback["after"]]) as snap, \
                    patch.object(probe, "_bridge_read", side_effect=[{"ok":True,"result":readback["lead"]},
                        {"ok":False,"error":"SCOPE_DENIED"} if role_denied else {"ok":True}]) as inbox:
                    self.assertEqual(probe.inspect_task_form(None if installed else route, root, root,
                        {"ORCA_USER_DATA_PATH":str(profile)}, candidate=readback["candidate"],
                        prepare_window=lambda:True,capture=shoot,existing_run=run if installed else None),verdict)
                    self.assertEqual(snap.call_count,3)
                    self.assertEqual(inbox.call_count,2 if shot_ok else 0)
                self.assertEqual(route.call_count,0 if installed else 7)
                self.assertEqual(shoot.call_count,2)
                self.assertIsNone(shoot.call_args_list[0].args[1])
                self.assertIsNotNone(shoot.call_args_list[1].args[1])

    def test_known_renderer_action_errors_do_not_publish_query_text(self):
        out = Path("/fixture/out.png")
        for error, expected in (
            ('press: nothing in the panel matches { testId="private-key" }', "CONTROL_NOT_FOUND"),
            ("press: the Button is disabled", "CONTROL_DISABLED"),
            ("type: the Input is not on screen", "CONTROL_OFFSCREEN"),
            ("press: the Button has no onPress", "CONTROL_NO_HANDLER"),
            ("private Windows path", "REJECTED"),
        ):
            with self.subTest(error=error):
                reply = (1, {"ok":False,"result":{"actions":[{"ok":True},{"ok":False,"error":error}]}})
                self.assertEqual(probe.shot_issue(reply,out,2),f"ACTION_2_{expected}")

    def test_diagnostics_record_only_bounded_reasons_and_action_numbers(self):
        out = Path("/fixture/out.png")
        error = {"ok":False,"error":{"data":{"reason":"window_shown"},"message":"private filepath"}}
        self.assertEqual(probe.shot_issue((1,error),out,7),"WINDOW_SHOWN")
        reply = {"ok":True,"result":{"actions":[{"ok":True},{"ok":False,"error":"private run"}]}}
        self.assertEqual(probe.shot_issue((1,reply),out,7),"ACTION_2_REJECTED")
        reply["result"]["actions"] = [{"ok":True}]*3
        self.assertEqual(probe.shot_issue((1,reply),out,7),"ACTION_RECEIPTS_INCOMPLETE")
        self.assertEqual(probe.request_observation(packet()["before"],packet()["before"]),"REQUEST_ABSENT")
        unrelated = {**packet()["after"],"storeInstance":"a"*32}
        self.assertEqual(probe.request_observation(packet()["before"],unrelated),"REQUEST_UNKNOWN")

    def test_pending_creation_is_reported_only_for_otherwise_valid_live_action_receipt(self):
        with TemporaryDirectory() as folder:
            out = Path(folder) / "fixture.png"
            out.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + struct.pack(">II", 630, 480))
            base = {"actions": [{"ok": True}, {"ok": True}], "pendingRequests": 1,
                    "settled": True, "errors": [], "restored": True,
                    "path": str(out), "width": 630, "height": 480}
            for change, expected in (({}, "REQUESTS_PENDING"), ({"pendingRequests": 0}, None),
                    ({"pendingRequests": True}, "PNG_OR_DIMENSIONS_UNCONFIRMED"),
                    ({"errors": ["synthetic error"]}, "PANEL_ERRORS"),
                    ({"restored": False}, "PANEL_STATE_NOT_RESTORED"),
                    ({"width": 631}, "PNG_OR_DIMENSIONS_UNCONFIRMED")):
                with self.subTest(change=change):
                    self.assertEqual(probe.shot_issue((0, {"ok": True, "result": {**base, **change}}),
                                                     out, 2), expected)
