import io
import json
from pathlib import Path
import unittest

from dreaming_slp.native_probe import MAX_MESSAGE, ProbeError, Rpc, codex_probe


class Wire:
    def __init__(self, *messages):
        self.stdout = io.BytesIO(b"".join((json.dumps(x) + "\n").encode() for x in messages))
        self.stdin = io.BytesIO()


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

    def test_relative_provider_executable_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "absolute"):
            codex_probe(Path("codex"))

    def test_exact_reported_version_pin_controls_ephemeral_probe(self):
        from dreaming_slp.native_probe import _probe_rpc
        greeting = {"id":1, "result":{"userAgent":"dreaming_slp_probe/0.172.0-alpha.2 (private synthetic)",
                                      "codexHome":"private"}}
        ready = {"id":2, "result":{"thread":{"id":"fixture","ephemeral":True}}}
        for expected, version_pin, count in (("0.172.0-alpha.2","matched",3),("0.172.0","mismatch",1)):
            with self.subTest(expected=expected):
                wire = Wire(greeting,ready)
                report = _probe_rpc(Rpc(wire,1),Path("fixture"),expected)
                self.assertEqual(report.version_pin,version_pin)
                self.assertEqual(report.observed_version,"0.172.0-alpha.2")
                self.assertEqual(report.ephemeral_start,"verified" if count==3 else "not_tested")
                self.assertEqual(len(wire.stdin.getvalue().splitlines()),count)
                self.assertNotIn("private",str(report))

    def test_unknown_greeting_version_never_bypasses_a_pin(self):
        from dreaming_slp.native_probe import _probe_rpc
        wire = Wire({"id":1,"result":{"userAgent":"unknown/0.172.0"}})
        result = _probe_rpc(Rpc(wire,1),Path("fixture"),"0.172.0")
        self.assertEqual(result.version_pin,"unverifiable")
        self.assertIsNone(result.observed_version)
        self.assertEqual(result.ephemeral_start,"not_tested")
        self.assertEqual(len(wire.stdin.getvalue().splitlines()),1)
