from contextlib import contextmanager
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

                with patch.object(proof, "_pinned_binary", return_value=("matched", object())),                      patch.object(proof, "loopback", return_value=proof.contextmanager(lambda: iter((server,)))()),                      patch.object(proof, "session", fake_session), patch.object(proof, "result", metadata),                      patch.object(proof, "turn", fixture_turn), patch.object(proof, "observe", return_value=True):
                    report = proof.inspect(str(home / "codex.exe"), "a"*64)
                self.assertEqual(report["stage"], expected)
                self.assertEqual(report["providerAuth"], "NOT_TESTED")
                self.assertEqual(report["productionResume"], "NOT_RUN")
                self.assertNotIn("fixture-thread", json.dumps(report))
                self.assertEqual(server.fixture_calls, 1 if replacement else 2)
