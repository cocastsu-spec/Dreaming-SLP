from contextlib import contextmanager, nullcontext
from http.client import HTTPConnection
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import probe_codex_cold_fixture as proof


class NativeColdFixtureTests(unittest.TestCase):
    def test_private_profile_points_only_to_loopback_and_keeps_read_only_sandbox(self):
        with TemporaryDirectory() as temp, patch.dict(proof.os.environ, {"OPENAI_API_KEY":"private", "HTTPS_PROXY":"private"}):
            root = Path(temp)
            env = proof.configure(root, 43123)
            config = (root / "codex" / "config.toml").read_text(encoding="utf-8")
            self.assertEqual(env["OPENAI_BASE_URL"], "http://127.0.0.1:43123/v1")
            self.assertEqual(env["CODEX_HOME"], str(root/"codex"))
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertNotIn("HTTPS_PROXY", env)
            self.assertIn('sandbox_mode = "read-only"', config)
            self.assertIn('approval_policy = "never"', config)
            self.assertIn('base_url = "http://127.0.0.1:43123/v1"', config)

    def test_model_responses_contain_only_text_and_accounting(self):
        events = [json.loads(line[6:]) for line in proof.fixture_sse(1).decode().splitlines() if line.startswith("data: ")]
        self.assertEqual([event["type"] for event in events],
                         ["response.created", "response.output_item.done", "response.completed"])
        self.assertEqual(events[1]["item"]["type"], "message")
        self.assertEqual(events[1]["item"]["content"][0]["type"], "output_text")

    def test_cold_probe_refuses_replacement_thread_or_duplicate_turn(self):
        for replacement, duplicate, expected in (
            (False, False, "verified"), (True, False, "cold-resume"), (False, True, "second-fixture-turn"),
        ):
            with self.subTest(expected=expected), TemporaryDirectory() as temp:
                home = Path(temp).resolve()
                started = []
                ended = []
                server = SimpleNamespace(server_address=("127.0.0.1", 0), fixture_calls=0, fixture_rejected=False)

                @contextmanager
                def fake_session(_path, _pin, root, _env):
                    self.assertEqual(started, ended)
                    index = len(started)
                    started.append(index)
                    yield (index, str(root / "workspace"))
                    ended.append(index)

                def metadata(rpc, method, params):
                    first = method == "thread/start"
                    self.assertEqual(rpc[0], 0 if first else 1)
                    if not first:
                        self.assertEqual(params, {"threadId":"fixture-thread","excludeTurns":True})
                    return {"thread":{"id":"replacement" if replacement and not first else "fixture-thread",
                                      "sessionId":"fixture-session","cwd":rpc[1],"ephemeral":False}}

                def fixture_turn(rpc, _cwd, scope, index):
                    self.assertEqual(rpc[0], index)
                    self.assertEqual(scope["thread_id"], "fixture-thread")
                    server.fixture_calls += 1
                    return f"turn-{0 if duplicate else index}"

                with patch.object(proof, "_pinned_binary", return_value=("matched", object())),                      patch.object(proof, "loopback", return_value=nullcontext(server)),                      patch.object(proof, "session", fake_session), patch.object(proof, "result", metadata),                      patch.object(proof, "turn", fixture_turn), patch.object(proof, "observe", return_value=True):
                    report = proof.inspect(str(home / "codex.exe"), "a"*64)
                self.assertEqual(report["stage"], expected)
                self.assertEqual(report["providerAuth"], "NOT_TESTED")
                self.assertEqual(report["productionResume"], "NOT_RUN")
                self.assertNotIn("fixture-thread", json.dumps(report))
                self.assertEqual(server.fixture_calls, 1 if replacement else 2)


    def test_terminal_quota_uses_only_the_exact_failed_completion(self):
        exact = {"id":"failed-turn", "status":"failed", "error":{"codexErrorInfo":"usageLimitExceeded"},
                 "items":[{"type":"private-fixture"}]}
        for thread, turn, expected in (
            ("orig-thread", exact, "FAILED_USAGE_LIMIT_EXCEEDED"),
            ("unrelated", exact, "UNCONFIRMED_COMPLETION_SCOPE"),
            ("orig-thread", {**exact, "id":"wrong"}, "UNCONFIRMED_COMPLETION_SCOPE"),
            ("orig-thread", {**exact, "status":"completed", "error":None}, "COMPLETED"),
            ("orig-thread", {**exact, "error":{"codexErrorInfo":"rateLimitExceeded"}}, "FAILED_OTHER_ERROR_KIND"),
            ("orig-thread", {**exact, "error":None}, "FAILED_NO_ERROR_KIND"),
        ):
            with self.subTest(thread=thread, expected=expected):
                frame = {"jsonrpc":"2.0", "method":"turn/completed", "params":{"threadId":thread, "turn":turn}}
                process = SimpleNamespace(stdout=BytesIO((json.dumps(frame)+"\n").encode()))
                rpc = proof.QuotaRpc(process, 1)
                self.assertEqual(rpc.terminal("orig-thread", "failed-turn"), expected)
                self.assertEqual(rpc.messages.get(timeout=1), None)

    def test_cold_quota_failure_never_reopens_when_quota_or_source_exit_is_unconfirmed(self):
        for confirmed, clean_exit in ((False, True), (True, False)):
            with self.subTest(confirmed=confirmed, clean_exit=clean_exit), TemporaryDirectory() as temp:
                home = Path(temp).resolve()
                sessions = []
                server = SimpleNamespace(server_address=("127.0.0.1", 0), fixture_calls=2, fixture_rejected=False)

                @contextmanager
                def fake_session(_path, _pin, root, _env, *, rpc_type):
                    self.assertIs(rpc_type, proof.QuotaRpc)
                    sessions.append(root)
                    def terminal(thread, turn):
                        self.assertEqual(thread, "fixture-thread")
                        if turn == "prior-turn":
                            return "COMPLETED"
                        self.assertEqual(turn, "failed-turn")
                        return "FAILED_USAGE_LIMIT_EXCEEDED" if confirmed else "FAILED_OTHER_ERROR_KIND"
                    yield SimpleNamespace(root=root, terminal=terminal)
                    if not clean_exit:
                        raise proof.FixtureBlocked("cold_process_not_verified")

                def metadata(rpc, method, _params):
                    self.assertEqual(method, "thread/start")
                    return {"thread":{"id":"fixture-thread", "sessionId":"fixture-session",
                                      "cwd":str(rpc.root/"workspace"), "ephemeral":False}}

                with patch.object(proof, "_pinned_binary", return_value=("matched", object())), \
                        patch.object(proof, "loopback", return_value=nullcontext(server)), \
                        patch.object(proof, "session", fake_session), patch.object(proof, "result", metadata), \
                        patch.object(proof, "turn", return_value="prior-turn") as turn, \
                        patch.object(proof, "start_turn", return_value="failed-turn") as start:
                    report = proof.inspect(str(home/"codex.exe"), "a"*64, quota_recovery=True)
                self.assertEqual(report["stage"], "first-process-exit" if confirmed else "terminal-fixture-quota")
                self.assertEqual(report["classification"], "COLD_CODEX_FIXTURE_UNCONFIRMED")
                self.assertEqual(report["accountSwitch"], "NOT_RUN")
                self.assertEqual(len(sessions), 1)
                self.assertEqual(turn.call_count, 1)
                self.assertEqual(start.call_count, 1)


    def test_quota_http_fixture_requires_one_exact_sequence(self):
        prompts = (proof.FIXTURE_INPUTS[0], proof.QUOTA_INPUT, proof.FIXTURE_INPUTS[1])
        with proof.loopback() as server:
            server.fixture_inputs = prompts
            for prompt, status in zip(prompts, (200, 429, 200), strict=True):
                client = HTTPConnection(*server.server_address, timeout=3)
                try:
                    client.request("POST", "/v1/responses",
                                   json.dumps({"model":"fixture-model", "input":[{"content":prompt}]}))
                    reply = client.getresponse()
                    data = reply.read()
                    self.assertEqual(reply.status, status)
                    if status == 429:
                        self.assertEqual(json.loads(data)["error"]["type"], "usage_limit_reached")
                finally:
                    client.close()
            self.assertEqual(server.fixture_calls, 3)
            self.assertFalse(server.fixture_rejected)
