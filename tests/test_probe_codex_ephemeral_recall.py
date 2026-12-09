from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock

from scripts import probe_codex_ephemeral_recall as proof


class EphemeralRecallFixtureTest(unittest.TestCase):
    def test_recall_requires_original_context_but_not_marker_in_second_user_input(self):
        marker = "synthetic-calibration-token"
        def message(text, role="user"):
            return {"role":role,"content":[{"text":text}]}
        remembered = message(proof.FIXTURE_INPUTS[0]+" Synthetic value: "+marker)
        recall = message(proof.FIXTURE_INPUTS[1])
        self.assertTrue(proof.matches_model_input([remembered],0,marker))
        self.assertTrue(proof.matches_model_input([remembered,message("ack","assistant"),recall],1,marker))
        self.assertFalse(proof.matches_model_input([recall],1,marker))
        self.assertFalse(proof.matches_model_input([remembered,message(proof.FIXTURE_INPUTS[1]+" "+marker)],1,marker))
        self.assertFalse(proof.matches_model_input([message(marker,"assistant"),recall],1,marker))

    def test_file_detector_calibrates_on_other_synthetic_token(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            marker = "disposable-detector-calibration"
            file = path/"events.bin"
            for encoding in ("utf-8","utf-16-le","utf-16-be"):
                file.write_bytes(("before "+marker+" after").encode(encoding))
                self.assertFalse(proof.clean_sinks(path,marker))
            file.write_text("ordinary output",encoding="utf-8")
            self.assertTrue(proof.clean_sinks(path,marker))

    def test_live_completion_is_pinned_to_exact_thread_turn_and_output(self):
        for thread, turn, reply, expected in (("thread","turn","match",True),("other","turn","match",False),
                                             ("thread","wrong","match",False),("thread","turn","wrong",False)):
            with self.subTest(expected=expected,thread=thread,turn=turn):
                rpc = object.__new__(proof.ProbeRpc)
                rpc.turn_events = Queue()
                rpc.overflow = Event()
                rpc.turn_events.put({"method":"item/completed","params":{"threadId":thread,"turnId":turn,
                    "item":{"type":"agentMessage","text":reply}}})
                rpc.turn_events.put({"method":"turn/completed","params":{"threadId":thread,
                    "turn":{"id":turn,"status":"completed"}}})
                self.assertEqual(rpc.complete("thread","turn","match"),expected)

    def test_cold_denial_must_identify_exact_thread_and_no_rollout(self):
        for result, expected in (
            ({"error":{"code":-32600,"message":"no rollout found for thread id ephemeral-id"}},True),
            ({"error":{"code":-32600,"message":"no rollout found for thread id different-id"}},False),
            ({"error":{"code":-32600,"message":"could not load configuration for ephemeral-id"}},False),
            ({"error":{"code":-32600,"message":"no rollout found for thread id ephemeral-id-other"}},False),
            ({"result":{"thread":{"id":"ephemeral-id"}}},False),
        ):
            with self.subTest(expected=expected,result=result):
                rpc=Mock()
                rpc.request.return_value=result
                self.assertEqual(proof.cold_resume_without_history(rpc,"ephemeral-id"),expected)
                rpc.request.assert_called_once_with("thread/resume",{"threadId":"ephemeral-id","excludeTurns":True})
