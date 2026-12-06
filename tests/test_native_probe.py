import io
import json
from pathlib import Path
import unittest

from dreaming_slp.native_probe import MAX_MESSAGE, ProbeError, Rpc, _probe_rpc, codex_probe


class Wire:
    def __init__(self, *messages):
        self.stdout = io.BytesIO(b"".join((json.dumps(x) + "\n").encode() for x in messages))
        self.stdin = io.BytesIO()


PROFILE = Path.cwd() / "empty fixture"
HELLO = {"id":1, "result":{"userAgent":"dreaming_slp_probe/0.172.0-alpha.2 (private synthetic)",
                          "codexHome":str(PROFILE)}}
EMPTY = {"id":2, "result":{"account":None, "requiresOpenaiAuth":True}}


class NativeProbeTests(unittest.TestCase):
    def test_interleaved_event_cannot_satisfy_request(self):
        wire = Wire({"id": 1, "method": "permission/request"}, {"method": "thread/started"},
                    {"id": 1, "result": {"ok": True}})
        rpc = Rpc(wire, 1)
        self.assertEqual(rpc.request("initialize", {})["result"], {"ok": True})
        self.assertEqual(json.loads(wire.stdin.getvalue())["method"], "initialize")

    def test_oversized_frame_fails_closed(self):
        wire = Wire({"id": 1, "result": "x" * MAX_MESSAGE})
        with self.assertRaisesRegex(ProbeError, "invalid_transport"):
            Rpc(wire, 1).request("initialize", {})

    def test_only_exact_integer_id_matches_response(self):
        wire = Wire({"id": True, "result": {}}, {"id": 1.0, "result": {}},
                    {"id": "1", "result": {}}, {"id": 1, "result": {"exact": True}})
        self.assertEqual(Rpc(wire, 1).request("initialize", {})["result"], {"exact": True})

    def test_invalid_matching_greeting_never_starts_thread(self):
        for message in ({"id": 1}, {"id": 1, "result": {}, "error": {"code": -1, "message": "bad"}},
                        {"id": 1, "error": {"code": False, "message": "bad"}},
                        {"id": 1, "result": {}, "jsonrpc": "1.0"}):
            with self.subTest(message=message):
                wire = Wire(message)
                with self.assertRaisesRegex(ProbeError, "invalid_transport"):
                    _probe_rpc(Rpc(wire, 1), Path("fixture"), None, PROFILE)
                self.assertEqual(len(wire.stdin.getvalue().splitlines()), 1)

    def test_ambiguous_or_nonstandard_json_is_not_evidence(self):
        for frame in (b'{"id":2,"id":1,"result":{}}\n',
                      b'{"id":1,"result":{"x":NaN}}\n'):
            with self.subTest(frame=frame):
                wire = Wire()
                wire.stdout = io.BytesIO(frame)
                with self.assertRaisesRegex(ProbeError, "invalid_transport"):
                    Rpc(wire, 1).request("initialize", {})

    def test_invalid_thread_identity_cannot_prove_ephemeral_start(self):
        for identity in (True, 123, ["fixture"], " ", "fixture\n"):
            with self.subTest(identity=identity):
                wire = Wire(HELLO, EMPTY,
                            {"id": 3, "result": {"thread": {"id": identity, "ephemeral": True}}})
                report = _probe_rpc(Rpc(wire, 1), Path("fixture"), None, PROFILE)
                self.assertEqual(report.ephemeral_start, "unconfirmed")

    def test_relative_provider_executable_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "absolute"):
            codex_probe(Path("codex"))

    def test_exact_reported_version_pin_controls_ephemeral_probe(self):
        from dreaming_slp.native_probe import _probe_rpc
        ready = {"id":3, "result":{"thread":{"id":"fixture","ephemeral":True}}}
        for expected, version_pin, count in (("0.172.0-alpha.2","matched",4),("0.172.0","mismatch",1)):
            with self.subTest(expected=expected):
                wire = Wire(HELLO,EMPTY,ready)
                report = _probe_rpc(Rpc(wire,1),Path("fixture"),expected,PROFILE)
                self.assertEqual(report.version_pin,version_pin)
                self.assertEqual(report.observed_version,"0.172.0-alpha.2")
                self.assertEqual(report.ephemeral_start,"verified" if count==4 else "not_tested")
                self.assertEqual(len(wire.stdin.getvalue().splitlines()),count)
                self.assertNotIn("private",str(report))

    def test_unknown_greeting_version_never_bypasses_a_pin(self):
        from dreaming_slp.native_probe import _probe_rpc
        wire = Wire({"id":1,"result":{"userAgent":"unknown/0.172.0"}})
        result = _probe_rpc(Rpc(wire,1),Path("fixture"),"0.172.0",PROFILE)
        self.assertEqual(result.version_pin,"unverifiable")
        self.assertIsNone(result.observed_version)
        self.assertEqual(result.ephemeral_start,"not_tested")
        self.assertEqual(len(wire.stdin.getvalue().splitlines()),1)

    def test_unconfirmed_profile_prevents_account_read_and_thread_start(self):
        for home in (None, str(PROFILE.parent), "empty fixture"):
            with self.subTest(home=home):
                wire = Wire({"id":1,"result":{**HELLO["result"],"codexHome":home}})
                result = _probe_rpc(Rpc(wire,1),Path("fixture"),None,PROFILE)
                self.assertEqual(result.isolated_profile,"home_unconfirmed")
                self.assertEqual(result.ephemeral_start,"not_tested")
                self.assertEqual(len(wire.stdin.getvalue().splitlines()),1)

    def test_empty_profile_never_refreshes_and_any_account_evidence_stops_probe(self):
        for data in ({}, {"account":None}, {"account":None,"requiresOpenaiAuth":False},
                     {"account":None,"requiresOpenaiAuth":True,"userId":"private-id"},
                     {"account":{"type":"chatgpt","email":"private-mail"},"requiresOpenaiAuth":True}):
            with self.subTest(data=data):
                wire = Wire(HELLO, {"id":2,"result":data})
                result = _probe_rpc(Rpc(wire,1),Path("fixture"),None,PROFILE)
                written = [json.loads(line) for line in wire.stdin.getvalue().splitlines()]
                self.assertEqual(written[-1],{"id":2,"method":"account/read","params":{"refreshToken":False}})
                self.assertEqual(len(written),3)
                self.assertEqual(result.isolated_profile,"account_unconfirmed")
                self.assertEqual(result.ephemeral_start,"not_tested")
                self.assertEqual(result.provider_auth,"not_tested")
                self.assertNotIn("private",str(result))

    def test_catalog_mode_has_no_thread_start_and_requires_pinned_empty_profile(self):
        row = {"id":"fixture","model":"fixture","hidden":False,"defaultReasoningEffort":"medium",
               "supportedReasoningEfforts":[{"reasoningEffort":"medium"}]}
        wire = Wire(HELLO,EMPTY,{"id":3,"result":{"data":[row]}})
        report = _probe_rpc(Rpc(wire,1),Path("fixture"),"0.172.0-alpha.2",PROFILE,catalog_only=True)
        self.assertEqual(report.model_catalog,[{"id":"fixture","model":"fixture","efforts":["medium"],
                                                "defaultEffort":"medium"}])
        self.assertEqual(report.ephemeral_start,"not_tested")
        written = [json.loads(line) for line in wire.stdin.getvalue().splitlines()]
        self.assertEqual(written[-1],{"id":3,"method":"model/list","params":{"includeHidden":False,"limit":100}})
        self.assertEqual(len(written),4)
        mismatch = Wire(HELLO,EMPTY)
        report = _probe_rpc(Rpc(mismatch,1),Path("fixture"),"0.172.0",PROFILE,catalog_only=True)
        self.assertIsNone(report.model_catalog)
        self.assertEqual(len(mismatch.stdin.getvalue().splitlines()),1)
        with self.assertRaisesRegex(ValueError,"exact Codex version pin"):
            codex_probe(Path("codex"),catalog_only=True)
