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
