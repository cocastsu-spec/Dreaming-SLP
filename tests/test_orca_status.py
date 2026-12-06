import json
import unittest

from scripts.check_orca_status import status_receipt


class OrcaStatusTests(unittest.TestCase):
    def check(self, message, exit_code=0):
        return status_receipt(json.dumps(message).encode(), exit_code)

    def test_access_denial_is_not_not_running_and_does_not_echo_error(self):
        reply = {"ok": False, "error": {"code": "runtime_access_denied", "message":"private path",
                                        "data":{"systemCode":"EPERM","nextSteps":["private instructions"]}}}
        summary = self.check(reply, 1)
        self.assertEqual(summary, {"classification":"CALLER_ACCESS_DENIED","systemCode":"EPERM",
                                   "desktopGui":"NOT_RUN","worktreeReadback":"NOT_RUN",
                                   "workerProfileCorrelation":"NOT_RUN","workerLaunch":"NOT_RUN"})
        self.assertEqual(self.check(reply)["classification"], "INVALID_STATUS")
        reply["error"]["code"] = "runtime_unavailable"
        self.assertEqual(self.check(reply, 1)["classification"], "RUNTIME_UNREACHABLE")

    def test_only_explicit_local_runtime_observation_can_be_reachable(self):
        body = {"target":{"kind":"local"}, "runtime":{"reachable":True,"runtimeId":"private"},
                "app":{"running":True,"pid":4201}}
        observation = {"ok":True,"result":body}
        self.assertEqual(self.check(observation), {"classification":"RUNTIME_REACHABLE",
                                                    "desktopGui":"NOT_RUN","worktreeReadback":"NOT_RUN",
                                   "workerProfileCorrelation":"NOT_RUN","workerLaunch":"NOT_RUN"})
        body["target"]["kind"] = "remote"
        self.assertEqual(self.check(observation)["classification"], "TARGET_NOT_LOCAL")
        body["target"]["kind"] = "local"
        body["runtime"] = {"reachable": False,"state":"not_running"}
        self.assertEqual(self.check(observation)["reportedState"], "not_running")

    def test_spoofed_or_conflicting_receipts_are_not_evidence(self):
        for raw in (b'{"ok":false,"ok":true}', b'{"ok":NaN}', b'x'*65537):
            self.assertEqual(status_receipt(raw, 0)["classification"], "INVALID_STATUS")
        proof = {"ok":True,"result":{"target":{"kind":"local"},"runtime":{"reachable":1,"runtimeId":"id"}}}
        self.assertEqual(self.check(proof)["classification"], "INVALID_STATUS")

    def test_local_status_never_corroborates_worker_profile_or_launch(self):
        status = {"ok":True,"result":{"target":{"kind":"local","workerProfileCorrelation":"PASS"},
                   "runtime":{"reachable":True,"runtimeId":"private-runtime"},
                   "workerLaunch":"PASS","workerProfileCorrelation":"PASS","desktopGui":"PASS"}}
        receipt = self.check(status)
        self.assertEqual(receipt["classification"], "RUNTIME_REACHABLE")
        self.assertEqual(receipt["workerProfileCorrelation"], "NOT_RUN")
        self.assertEqual(receipt["workerLaunch"], "NOT_RUN")
        self.assertNotIn("private-runtime", json.dumps(receipt))
