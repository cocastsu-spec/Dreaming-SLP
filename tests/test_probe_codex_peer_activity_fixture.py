from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dreaming_slp.dispatch import Dispatcher, NativeLaunch
from dreaming_slp.store import Store
from scripts import probe_codex_peer_activity_fixture as proof


class CodexPeerActivityFixtureTests(unittest.TestCase):
    def test_scoped_activity_distinguishes_runtime_turn_from_durable_task_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            store = Store(root/"fixture.sqlite")
            proof.prepare(store)
            dispatcher = Dispatcher(store)
            scope = {"thread_id":"fixture-thread","session_id":"fixture-session"}
            host = proof.host_principal()
            self.assertEqual(dispatcher.launch_once(host,proof.RUN,lambda req: NativeLaunch(
                req["effectId"],proof.PEER,proof.BOX,"codex",scope["thread_id"],True,proof.HOST,
                proof.ADAPTER,proof.PEER))["status"],"applied")
            before = store.snapshot(host,"run/"+proof.RUN)

            for kind, held, expected in [
                ("idle",False,("idle","reported_none")),
                ("active",True,("running","reported_active")),
                ("active",False,("unknown","unknown")),
                ("idle",False,("idle","reported_none")),
            ]:
                with self.subTest(kind=kind, held=held), patch.object(proof,"result",return_value={"thread":{
                    "id":scope["thread_id"],"sessionId":scope["session_id"],"ephemeral":False,
                    "cwd":str(root),"status":{"type":kind}}}) as method:
                    activity = proof.read_activity(dispatcher,object(),root,scope,held_turn=held)
                    self.assertEqual((activity["status"],activity["activeTurn"]),expected)
                    self.assertEqual(activity["stopProof"],"NOT_TESTED")
                    self.assertNotIn("fixture-thread",str(activity))
                    self.assertEqual(method.call_args.args[1:],("thread/read",{
                        "threadId":"fixture-thread","includeTurns":False}))
            with patch.object(proof,"result",return_value={"thread":{
                "id":"wrong-thread","sessionId":scope["session_id"],"ephemeral":False,
                "cwd":str(root),"status":{"type":"active"}}}):
                self.assertEqual(proof.read_activity(dispatcher,object(),root,scope,held_turn=True)["status"],
                                 "UNAVAILABLE")
            self.assertEqual(store.snapshot(host,"run/"+proof.RUN),before)
            self.assertEqual(before["state"]["tasks"][proof.TASK]["status"],"IN_PROGRESS")

    def test_orca_worker_route_reads_scoped_activity_through_trusted_fixture(self):
        with TemporaryDirectory(prefix="Dreaming SLP worker ") as tmp:
            root = Path(tmp).resolve()
            env = proof.configure(root, 1)
            store = Store(root / "dreaming-slp.sqlite")
            proof.prepare(store, owner="human")
            dispatcher = Dispatcher(store)
            scope = {"thread_id":"private-fixture-thread","session_id":"private-fixture-session"}
            host = proof.host_principal()
            self.assertEqual(dispatcher.launch_once(host,proof.RUN,lambda req: NativeLaunch(
                req["effectId"],proof.PEER,proof.BOX,"codex",scope["thread_id"],True,proof.HOST,
                proof.ADAPTER,proof.PEER))["status"],"applied")
            before = store.snapshot(host,"run/"+proof.RUN)
            for raw, held, expected in (("idle",False,"idle"),("active",True,"running"),("idle",False,"idle")):
                with self.subTest(raw=raw), patch.object(proof,"result",return_value={"thread":{
                    "id":scope["thread_id"],"sessionId":scope["session_id"],
                    "ephemeral":False,"cwd":str(root),"status":{"type":raw}}}) as read:
                    observation = proof.read_worker_activity(dispatcher,object(),root,scope,env,held_turn=held)
                    self.assertEqual(observation["status"],expected)
                    self.assertEqual(observation["source"],"TRUSTED_HOST_OBSERVATION")
                    self.assertEqual(observation["stopProof"],"NOT_TESTED")
                    self.assertNotIn("private-fixture",str(observation))
                    read.assert_called_once()
            self.assertEqual(store.snapshot(host,"run/"+proof.RUN),before)
