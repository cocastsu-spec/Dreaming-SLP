from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import probe_codex_peer_stop_fixture as proof


class CodexPeerStopFixtureTest(unittest.TestCase):
    def test_two_peers_dispatch_stop_through_real_worker_and_reject_missing_interrupt_proof(self):
        for terminal_status, expected, exit_after_stop in (("interrupted",True,True),("completed",False,False)):
            with self.subTest(status=terminal_status), TemporaryDirectory() as tmp:
                models, handles, calls, exits = [], [], [], []

                @contextmanager
                def fake_model():
                    model = SimpleNamespace(server_address=("127.0.0.1",1),fixture_calls=0,fixture_rejected=False)
                    models.append(model)
                    yield model

                @contextmanager
                def fake_session(_exe, _digest, root, _env, *, workspace):
                    index = len(handles)
                    handle = SimpleNamespace(thread={"id":f"thread-{index}","sessionId":f"session-{index}",
                        "ephemeral":False,"cwd":str(workspace),"status":{"type":"idle"},"turns":[]}, index=index)
                    handles.append(handle)
                    yield handle
                    exits.append((index,models[1].first_reply_gate[1].is_set()))

                def fake_result(rpc, method, params):
                    if method == "thread/start":
                        return {"thread":rpc.thread}
                    if method == "turn/start":
                        rpc.thread["status"] = {"type":"active"}
                        models[rpc.index].fixture_calls += 1
                        models[rpc.index].first_reply_gate[0].set()
                        return {"turn":{"id":f"turn-{rpc.index}"}}
                    if method == "thread/read":
                        self.assertEqual(params["threadId"],rpc.thread["id"])
                        return {"thread":rpc.thread}
                    if method == "turn/interrupt":
                        calls.append((rpc.index,params,models[0].first_reply_gate[1].is_set(),
                                      models[1].first_reply_gate[1].is_set()))
                        rpc.thread["turns"] = [{"id":"turn-0","status":terminal_status}]
                        rpc.thread["status"] = {"type":"idle"}
                        return {}
                    self.fail(method)

                def fake_observe(rpc, path, scope, turn):
                    return (rpc is handles[1] and scope["thread_id"]=="thread-1" and turn=="turn-1"
                            and models[1].first_reply_gate[1].is_set())

                with (patch.object(proof,"loopback",fake_model), patch.object(proof,"session",fake_session),
                      patch.object(proof,"result",fake_result), patch.object(proof,"observe",fake_observe),
                      patch.object(proof,"until",side_effect=lambda check,_time:check())):
                    report = {}
                    self.assertEqual(proof.exercise(Path("unused"),None,Path(tmp).resolve(),report),expected,report)
                self.assertEqual(calls,[(0,{"threadId":"thread-0","turnId":"turn-0"},False,False)])
                self.assertEqual(exits[0],(0,not exit_after_stop))
                self.assertEqual(report["stage"],"fixture-receipts" if expected else "target-interrupt-and-process-exit")

    def test_interrupt_readback_rejects_wrong_duplicate_or_completed_turn(self):
        root = Path.cwd()
        scope = {"thread_id":"thread","session_id":"session"}
        for turns in (
            [{"id":"other","status":"interrupted"}],
            [{"id":"wanted","status":"completed"}],
            [{"id":"wanted","status":"interrupted"},{"id":"wanted","status":"interrupted"}],
        ):
            with self.subTest(turns=turns), patch.object(proof,"result",return_value={"thread":{
                "id":"thread","sessionId":"session","ephemeral":False,"cwd":str(root),
                "status":{"type":"idle"},"turns":turns}}):
                self.assertFalse(proof.interrupted(object(),root,scope,"wanted"))
