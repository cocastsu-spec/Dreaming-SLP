from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dreaming_slp.native_probe import MAX_MESSAGE, Probe, ProbeError, Rpc, _probe_rpc, codex_probe
from scripts.verify_codex_persistent_fixture import fixture_persistent_readback


class Wire:
    def __init__(self, *messages):
        self.stdout = io.BytesIO(b"".join((json.dumps(x) + "\n").encode() for x in messages))
        self.stdin = io.BytesIO()


PROFILE = Path.cwd() / "empty fixture"
HELLO = {"id":1, "result":{"userAgent":"dreaming_slp_probe/0.172.0-alpha.2 (private synthetic)",
                          "codexHome":str(PROFILE)}}
EMPTY = {"id":2, "result":{"account":None, "requiresOpenaiAuth":True}}


class NativeProbeTests(unittest.TestCase):
    def test_persistent_fixture_matches_exact_session_and_prior_turn_without_items(self):
        scope = {"thread_id":"known-thread", "session_id":"known-session", "prior_turn_id":"prior-turn"}
        metadata = {"id":1, "result":{"thread":{
            "id":"known-thread", "sessionId":"known-session", "cwd":str(PROFILE),
            "ephemeral":False, "turns":[], "name":"shared label",
        }}}
        prior = {"id":"prior-turn", "status":"completed", "itemsView":"notLoaded", "items":[], "error":None}
        new = {**prior, "id":"later-turn"}
        def observe(turns, expected, thread=None, **override):
            wire = Wire(metadata if thread is None else {"id":1, "result":{"thread":thread}},
                        {"id":2, "result":{"data":turns, "nextCursor":None}})
            result = fixture_persistent_readback(Rpc(wire, 1), PROFILE, **{**scope, **override})
            self.assertEqual(result, expected)
            self.assertNotIn("known-", result)
            return [json.loads(line) for line in wire.stdin.getvalue().splitlines()]
        for turns in ([prior], [new, prior]):
            requests = observe(turns, "fixture_history_matched")
            self.assertEqual(requests, [
                {"id":1, "method":"thread/read", "params":{"threadId":"known-thread", "includeTurns":False}},
                {"id":2, "method":"thread/turns/list", "params":{
                    "threadId":"known-thread", "limit":8, "sortDirection":"desc", "itemsView":"notLoaded"}},
            ])
        for updates in ({"id":"neighbor-thread"}, {"sessionId":"other-session"},
                        {"ephemeral":True}, {"cwd":str(PROFILE.parent)}, {"turns":[prior]}):
            self.assertEqual(len(observe([prior], "fixture_thread_unconfirmed",
                                         thread={**metadata["result"]["thread"], **updates})), 1)
        for turns in ([new], [prior, prior], [{**prior, "status":"interrupted"}],
                      [{**prior, "itemsView":"full", "items":[{"text":"private fixture"}]}],
                      [{**prior, "error":{"message":"private fixture"}}], []):
            self.assertEqual(len(observe(turns, "fixture_prior_turn_unconfirmed")), 2)
        self.assertEqual(observe([prior], "fixture_scope_unconfirmed", thread_id=""), [])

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


    @staticmethod
    def thread_result(sequence, identity, **overrides):
        return {"id":sequence,"result":{"thread":{"id":identity,"ephemeral":True,
                "cwd":str(PROFILE),"turns":[],**overrides}}}

    def test_metadata_only_readback_matches_two_no_turn_ephemeral_threads(self):
        a, b = "fixture-thread-a", "fixture-thread-b"
        wire = Wire(HELLO, EMPTY, self.thread_result(3,a), self.thread_result(4,b),
                    self.thread_result(5,a), self.thread_result(6,b))
        probe = _probe_rpc(Rpc(wire,1),PROFILE,"0.172.0-alpha.2",PROFILE,thread_readback=True)
        self.assertEqual((probe.ephemeral_start,probe.ephemeral_readback),("verified","verified"))
        self.assertEqual((probe.provider_auth,probe.native_turn,probe.cross_account_continuity),("not_tested",)*3)
        messages = [json.loads(line) for line in wire.stdin.getvalue().splitlines()]
        self.assertEqual([msg["method"] for msg in messages],
                         ["initialize","initialized","account/read","thread/start","thread/start","thread/read","thread/read"])
        self.assertEqual(messages[3]["params"], {"cwd":str(PROFILE),"ephemeral":True,
                         "sandbox":"read-only","approvalPolicy":"never"})
        self.assertEqual([msg["params"] for msg in messages[-2:]],
                         [{"threadId":identity,"includeTurns":False} for identity in (a,b)])
        self.assertNotIn(a,repr(probe))
        self.assertNotIn(str(PROFILE),repr(probe))

    def test_readback_refuses_reused_thread_wrong_root_wrong_target_or_turns(self):
        a, b = "left-fixture", "right-fixture"
        for second, observed, requests in (
            (self.thread_result(4,a),None,5),
            (self.thread_result(4,b,cwd=str(PROFILE.parent)),None,5),
            (self.thread_result(4,b),self.thread_result(5,b),6),
            (self.thread_result(4,b),self.thread_result(5,a,turns=[{"fixture":"private"}]),6),
            (self.thread_result(4,b),self.thread_result(5,a,ephemeral=False),6),
        ):
            with self.subTest(second=second,observed=observed):
                wire = Wire(HELLO,EMPTY,self.thread_result(3,a),second,*([observed] if observed else []))
                result = _probe_rpc(Rpc(wire,1),PROFILE,"0.172.0-alpha.2",PROFILE,thread_readback=True)
                self.assertEqual(result.ephemeral_readback,"unconfirmed")
                self.assertEqual(len(wire.stdin.getvalue().splitlines()),requests)
                self.assertNotIn("private",repr(result))

    def test_readback_requires_both_pins_and_never_sends_after_sandbox_error(self):
        for kwargs in ({},{"expected_version":"0.172.0"},{"expected_sha":"0"*64},
                       {"expected_version":"0.172.0","expected_sha":"0"*64,"catalog_only":True}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError,"pins"):
                codex_probe(Path("codex"),thread_readback=True,**kwargs)
        wire = Wire(HELLO,EMPTY,{"id":3,"error":{"code":-1,"message":"sandbox helper unavailable"}})
        probe = _probe_rpc(Rpc(wire,1),PROFILE,"0.172.0-alpha.2",PROFILE,thread_readback=True)
        self.assertEqual((probe.ephemeral_start,probe.ephemeral_readback),("sandbox_unavailable","not_tested"))
        self.assertEqual(len(wire.stdin.getvalue().splitlines()),4)

    def test_executable_digest_mismatch_does_not_launch_any_process(self):
        with TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "codex-fixture"
            path.write_bytes(b"fixture")
            with patch("dreaming_slp.native_probe.subprocess.Popen") as launch:
                report = codex_probe(path,expected_sha="0"*64)
            launch.assert_not_called()
            self.assertEqual((report.transport,report.executable_pin,report.ephemeral_start),
                             ("unavailable","mismatch","not_tested"))
            self.assertNotIn(str(path),repr(report))

    def test_matched_digest_is_rechecked_before_and_after_probe(self):
        with TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "codex-fixture"
            path.write_bytes(b"fixture")
            digest = sha256(b"fixture").hexdigest()
            for checks, reason, launches in (([False],"unverifiable",0),
                                              ([True,False],"unverifiable",1),
                                              ([True,True],"matched",1)):
                with self.subTest(checks=checks), patch("dreaming_slp.native_probe._binary_still_selected",
                     side_effect=checks), patch("dreaming_slp.native_probe.subprocess.Popen") as launch, patch(
                     "dreaming_slp.native_probe.Rpc"), patch("dreaming_slp.native_probe._probe_rpc",
                     return_value=Probe("initialized","not_tested")):
                    launch.return_value.poll.return_value=0
                    report = codex_probe(path,expected_sha=digest)
                self.assertEqual(launch.call_count,launches)
                self.assertEqual(report.executable_pin,reason)
                self.assertEqual(report.transport,"initialized" if reason=="matched" else "unavailable")


    def test_windows_executable_inference_is_not_a_file_identity_change(self):
        from dreaming_slp.file_identity import same_path_and_handle

        common = dict(st_dev=1,st_ino=2,st_nlink=1,st_size=30,st_mtime_ns=4,st_birthtime_ns=5)
        path = SimpleNamespace(**common,st_mode=0o100777,st_ctime_ns=5,st_file_attributes=0)
        live = SimpleNamespace(**common,st_mode=0o100666,st_ctime_ns=6)
        self.assertFalse(same_path_and_handle(path,live))
        self.assertTrue(same_path_and_handle(path,live,windows_executable=True))
        live.st_ino=99
        self.assertFalse(same_path_and_handle(path,live,windows_executable=True))
        live.st_ino=2
        live.st_mode=0o100444
        self.assertFalse(same_path_and_handle(path,live,windows_executable=True))
