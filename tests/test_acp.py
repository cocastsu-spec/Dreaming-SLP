import json
from pathlib import Path
import sys
import tempfile
import unittest

from dreaming_slp.acp import AcpAdapter, AcpError, SessionBinding, TurnTicket


# No SDK/model runtime, tools, or networking: a deterministic child speaks
# ACP v1 with newline-delimited JSON-RPC over real subprocess pipes only.
_AGENT = r"""
import json
from pathlib import Path
import sys

behavior, profile, logfile = sys.argv[1:]
log = Path(logfile)
sid = "fixture_session_1"
pending = None
callback_cancel = False
file_denied = False


def outgoing(msg):
    print(json.dumps({"jsonrpc": "2.0", **msg}), flush=True)


def note(text, session=None):
    outgoing({"method": "session/update", "params": {
        "sessionId": session or sid, "update": {"sessionUpdate": "agent_message_chunk",
        "content": {"type": "text", "text": text}}}})


for line in sys.stdin:
    msg = json.loads(line)
    assert msg["jsonrpc"] == "2.0"
    method = msg.get("method")
    params = msg.get("params", {})
    rpc_id = msg.get("id")
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"method": method, "id": rpc_id, "session": params.get("sessionId"),
                          "outcome": msg.get("result"), "error": msg.get("error")}) + "\n")
    if method == "initialize":
        assert params["protocolVersion"] == 1
        assert params["clientCapabilities"] == {}
        caps = {"loadSession": True, "sessionCapabilities": {"resume": {}}} if profile != "limited" else {}
        outgoing({"id": rpc_id, "result": {"protocolVersion": 2 if behavior == "v2" else 1,
                                            "agentCapabilities": caps, "authMethods": []}})
    elif method == "session/new":
        assert params["mcpServers"] == []
        assert Path(params["cwd"]).is_absolute()
        outgoing({"id": rpc_id, "result": {"sessionId": sid}})
    elif method in ("session/load", "session/resume"):
        assert params["sessionId"] == sid and params["mcpServers"] == []
        if method == "session/load":
            note("replay", "FOREIGN" if behavior == "foreign_replay" else sid)
        result = {"sessionId": "FORKED"} if behavior == "fork" else {}
        outgoing({"id": rpc_id, "result": result})
    elif method == "session/prompt":
        assert params["sessionId"] == sid
        assert params["prompt"] == [{"type": "text", "text": "benign fixture"}]
        pending = rpc_id
        note("fixture streamed", "FOREIGN" if behavior == "foreign" else sid)
        if behavior == "callbacks":
            outgoing({"id": "permission", "method": "session/request_permission", "params": {
                "sessionId": sid, "toolCall": {"toolCallId":"not-real"}, "options": []}})
            outgoing({"id": "file", "method": "fs/read_text_file", "params": {
                "sessionId": sid, "path": "/no-such-file"}})
    elif method == "session/cancel":
        assert "id" not in msg and params["sessionId"] == sid and pending is not None
        # Unrelated response must never satisfy the original prompt request.
        outgoing({"id": 9999, "result": {"stopReason": "cancelled"}})
        if behavior == "silent":
            continue
        if behavior == "callbacks" and not file_denied:
            callback_cancel = True
            continue
        note("terminal stream")
        reason = "end_turn" if behavior == "naturally_done" else "cancelled"
        outgoing({"id": pending, "result": {"stopReason": reason}})
        pending = None
    elif method is None and rpc_id == "file" and behavior == "callbacks":
        file_denied = True
        if callback_cancel and pending is not None:
            note("terminal stream")
            outgoing({"id": pending, "result": {"stopReason": "cancelled"}})
            pending = None
"""


class AcpAdapterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ACP fixture ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.p = 0

    def fixture(self, behavior="normal", profile="full", runtime="fixture"):
        self.p += 1
        log = self.root / f"protocol-{self.p}.jsonl"
        adapter = AcpAdapter(runtime, [str(Path(sys.executable).resolve()), "-I", "-u", "-B", "-c", _AGENT,
                                       behavior, profile, str(log)], directory=self.root)
        return adapter, log

    @staticmethod
    def exchange(log):
        return [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()]

    def test_cancellation_waits_for_original_prompt_with_same_binding(self):
        adapter, log = self.fixture()
        with adapter as acp:
            binding = acp.open()
            first = acp.start_turn(binding, "benign fixture")
            self.assertEqual(acp.request_cancel(first), "pending_terminal")
            self.assertEqual(acp.request_cancel(first), "pending_terminal")
            result = acp.wait_turn(first)
            self.assertEqual(result.stop_reason, "cancelled")
            self.assertTrue(result.cancel_acknowledged)
            self.assertEqual(result.binding, binding)
            self.assertEqual(result.request_id, first.request_id)
            self.assertEqual(result.chunks, ("fixture streamed", "terminal stream"))
            second = acp.start_turn(binding, "benign fixture")
            self.assertTrue(acp.cancel_and_wait(second).cancel_acknowledged)
            self.assertEqual(acp.binding, binding)
        records = self.exchange(log)
        self.assertEqual([r["method"] for r in records].count("session/new"), 1)
        self.assertEqual([r["method"] for r in records].count("session/cancel"), 2)
        self.assertTrue(all(r["id"] is None and r["session"] == binding.native_id
                            for r in records if r["method"] == "session/cancel"))

    def test_cancel_without_native_terminal_ack_fences_session(self):
        adapter, _ = self.fixture("silent")
        with adapter as acp:
            binding = acp.open()
            ticket = acp.start_turn(binding, "benign fixture")
            with self.assertRaisesRegex(AcpError, "OUTCOME_UNCERTAIN"):
                acp.cancel_and_wait(ticket, timeout=0.15)
            with self.assertRaisesRegex(AcpError, "OUTCOME_UNCERTAIN"):
                acp.start_turn(binding, "benign fixture")

    def test_naturally_completed_turn_does_not_claim_cancel_ack(self):
        adapter, _ = self.fixture("naturally_done")
        with adapter as acp:
            ticket = acp.start_turn(acp.open(), "benign fixture")
            outcome = acp.cancel_and_wait(ticket)
            self.assertTrue(outcome.cancel_requested)
            self.assertFalse(outcome.cancel_acknowledged)
            self.assertEqual(outcome.stop_reason, "end_turn")

    def test_attach_exact_binding_requires_negotiated_feature(self):
        first, _ = self.fixture()
        with first as acp:
            binding = acp.open()
        for replay in (True, False):
            attached, log = self.fixture()
            with attached as acp:
                self.assertEqual(acp.attach(binding, replay=replay), binding)
                ticket = acp.start_turn(binding, "benign fixture")
                self.assertTrue(acp.cancel_and_wait(ticket).cancel_acknowledged)
            methods = [r["method"] for r in self.exchange(log)]
            self.assertIn("session/load" if replay else "session/resume", methods)
            self.assertNotIn("session/new", methods)
        limited, limited_log = self.fixture(profile="limited")
        with limited as acp:
            self.assertFalse(acp.supports("load"))
            for replay in (True, False):
                with self.assertRaisesRegex(AcpError, "UNSUPPORTED_FEATURE"):
                    acp.attach(binding, replay=replay)
            with self.assertRaisesRegex(AcpError, "UNSUPPORTED_FEATURE"):
                acp.require("terminal")
        self.assertEqual([r["method"] for r in self.exchange(limited_log)], ["initialize"])

    def test_rejects_forked_id_and_wrong_replay_session(self):
        for behavior, replay in (("fork", False), ("foreign_replay", True)):
            adapter, _ = self.fixture(behavior)
            with adapter as acp:
                binding = SessionBinding(acp.runtime, "fixture_session_1", acp.cwd)
                with self.assertRaisesRegex(AcpError, "SESSION_MISMATCH"):
                    acp.attach(binding, replay=replay)
                self.assertIsNone(acp.binding)
                with self.assertRaisesRegex(AcpError, "OUTCOME_UNCERTAIN"):
                    acp.open()

    def test_refuses_agent_active_requests_without_granting_tools(self):
        adapter, log = self.fixture("callbacks")
        with adapter as acp:
            ticket = acp.start_turn(acp.open(), "benign fixture")
            result = acp.cancel_and_wait(ticket)
            self.assertTrue(result.cancel_acknowledged)
        entries = {r["id"]: r for r in self.exchange(log)}
        self.assertEqual(entries["permission"]["outcome"], {"outcome": {"outcome": "cancelled"}})
        self.assertEqual(entries["file"]["error"]["code"], -32601)

    def test_foreign_update_and_ticket_cannot_cross_sessions(self):
        adapter, _ = self.fixture("foreign")
        with adapter as acp:
            binding = acp.open()
            ticket = acp.start_turn(binding, "benign fixture")
            with self.assertRaisesRegex(AcpError, "TURN_MISMATCH"):
                acp.request_cancel(TurnTicket(binding, ticket.request_id, "different-connection"))
            with self.assertRaisesRegex(AcpError, "SESSION_MISMATCH"):
                acp.cancel_and_wait(ticket)

    def test_wrong_major_version_rejected_at_handshake(self):
        adapter, log = self.fixture("v2")
        with self.assertRaisesRegex(AcpError, "UNSUPPORTED_PROTOCOL"):
            with adapter:
                self.fail("incorrect major version accepted")
        self.assertEqual([x["method"] for x in self.exchange(log)], ["initialize"])
