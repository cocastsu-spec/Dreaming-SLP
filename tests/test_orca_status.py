import json
import unittest

from scripts.check_orca_status import correlate_ready_local_runtime, status_receipt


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

class OrcaStatusCorrelationTests(unittest.TestCase):
    @staticmethod
    def receipt(identity="private-runtime"):
        return {"id":"local-status","ok":True,"_meta":{"runtimeId":identity},
                "result":{"target":{"kind":"local"},"app":{"running":True,"pid":1234},
                          "graph":{"state":"ready"},"runtime":{"runtimeId":identity,"reachable":True,
                          "state":"ready","connectionState":"connected","appVersion":"1.4.290"}}}

    def compare(self, after, *, expected_pid=1234, expected_version="1.4.290", exit_code=0):
        pack = lambda obj, code: (json.dumps(obj).encode(), code)
        return correlate_ready_local_runtime(pack(self.receipt(),0),pack(after,exit_code),
                                             expected_version=expected_version,expected_pid=expected_pid)

    def test_exact_local_live_reads_match_without_printing_native_identity(self):
        self.assertEqual(self.compare(self.receipt()),"MATCHED_READS")
        self.assertEqual(self.compare(self.receipt("new-runtime")),"RUNTIME_CHANGED")
        self.assertEqual(self.compare(self.receipt(),expected_pid=True),"INVALID_EXPECTATION")
        self.assertEqual(self.compare(self.receipt(),expected_pid=5678),"UNCONFIRMED")
        self.assertEqual(self.compare(self.receipt(),expected_version="1.4.291"),"UNCONFIRMED")

    def test_stale_incomplete_or_other_target_does_not_verify_runtime(self):
        for section, field, value in (
                ("target","kind","remote"),("runtime","state","graph_not_ready"),
                ("runtime","connectionState","disconnected"),("runtime","reachable",False),
                ("app","pid",1234.0),("app","running",False),("graph","state","reloading")):
            reply=self.receipt()
            reply["result"][section][field]=value
            with self.subTest(section=section, field=field):
                self.assertEqual(self.compare(reply),"UNCONFIRMED")
        for field,value in (("_meta",{"runtimeId":"neighbor"}),("id","remote-status")):
            reply=self.receipt()
            reply[field]=value
            self.assertEqual(self.compare(reply),"UNCONFIRMED")
        self.assertEqual(self.compare(self.receipt(),exit_code=1),"UNCONFIRMED")
