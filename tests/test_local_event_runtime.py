from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dreaming_slp.automation import OwnedTarget
from dreaming_slp.checkpoints import Checkpoints
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal, Rejected


class LocalEventRuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "fixture.sqlite"
        self.now = 2_000_000_000
        self.owner = Principal("owner", frozenset({
            "manage@trigger/listener","subscribe@source/fixture-source",
            "bot.manage@bot/B","wake@bot/B","bot.manage@bot/other","wake@bot/other",
        }))
        self.producer = Principal("fixture-source", frozenset({"ingress@trigger/listener"}))
        self.worker = Principal("worker", frozenset({
            "claim@trigger/listener","dispatch@trigger/listener","read@trigger/listener","wake@bot/B","bot.wake@bot/B",
        }))
        self.runtime = LocalRuntime(self.path)
        self.runtime.bots.create(self.owner,"B","synthetic local event",budget=2)
        self.runtime.bots.create(Principal("neighbor",frozenset({"bot.manage@bot/other"})),
                                 "other","synthetic neighbor",budget=2)
        self.target = OwnedTarget("owner","B","local_event",1)

    def subscribe(self, actor=None, bot="B"):
        self.runtime.automation.save_local_subscription(actor or self.owner,"listener",bot,
            "fixture-source","fixture.completed",now=self.now)

    def receive(self, event="event-1", generation=1, *, actor=None, kind="fixture.completed", app=None):
        return (app or self.runtime).automation.receive_local_event(actor or self.producer,"listener",
            event,kind,now=self.now+1,generation=generation)

    def test_bound_ingress_persists_before_dispatch_and_replay_survives_worker_race(self):
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.subscribe(Principal("owner",self.owner.grants - {"subscribe@source/fixture-source"}))
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.subscribe(bot="other")
        self.subscribe()
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.receive(actor=Principal("different-source",self.producer.grants))
        with self.assertRaisesRegex(Rejected,"^INVALID_DELIVERY$"):
            self.receive(kind="fixture.unexpected")
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            self.receive(generation=2)
        accepted = self.receive()
        self.assertEqual((accepted["authVerdict"],accepted["status"],accepted["runId"]),("internal","pending",None))
        self.assertNotIn("event-1",accepted["eventKey"])
        reopened = LocalRuntime(self.path)
        self.assertEqual(self.receive(app=reopened),accepted)
        with self.assertRaisesRegex(Rejected,"^LOCAL_EVENT_TARGET_REQUIRED$"):
            reopened.automation.claim(self.worker,"listener",now=self.now+1)
        with self.assertRaisesRegex(Rejected,"^LOCAL_EVENT_TARGET_MISMATCH$"):
            reopened.drain_local_events(self.worker,"listener",OwnedTarget("owner","other","local_event",1),now=self.now+1)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            reopened.drain_local_events(Principal("worker",self.worker.grants-{"bot.wake@bot/B"}),
                                        "listener",self.target,now=self.now+1)

        barrier = Barrier(2)
        workers = [reopened,LocalRuntime(self.path)]
        def drain(app):
            barrier.wait(timeout=5)
            return app.drain_local_events(self.worker,"listener",self.target,now=self.now+1)

        with ThreadPoolExecutor(2) as pool:
            receipts = [row for result in pool.map(drain,workers) for row in result]
        receipt, = receipts
        self.assertEqual(receipt["wakeId"],accepted["wakeId"])
        self.assertEqual(self.receive(app=LocalRuntime(self.path)),receipt)
        self.assertEqual(receipt["status"],"woken")
        with self.runtime.store.read_snapshot() as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT bot,run FROM bot_wakes")],[("B",receipt["runId"])])

    def test_pause_and_restore_fence_the_prior_generation(self):
        self.subscribe()
        self.receive()
        claim = self.runtime.automation.claim(self.worker,"listener",now=self.now+1,expected_target=self.target)
        actor = Principal("owner",frozenset({"checkpoint.capture@system","checkpoint.restore@system","memory.backup@system"}))
        checkpoints = Checkpoints(self.runtime.store,self.root/"backups")
        checkpoints.capture(actor,"event")

        disabled = self.runtime.automation.set_enabled(self.owner,"listener",False,now=self.now+2,expected_generation=1)
        self.assertEqual(disabled["generation"],2)
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            self.runtime.deliver_wake(self.worker,claim,now=self.now+2,expected_target=self.target)
        with self.assertRaisesRegex(Rejected,"^TRIGGER_PAUSED$"):
            self.receive(generation=2)

        with patch("dreaming_slp.checkpoints.time.time",return_value=self.now+3):
            proof = checkpoints.restore(actor,"event",destination=self.root/"restored.sqlite")
        self.assertEqual(proof["localSubscriptionsPaused"],1)
        restored = LocalRuntime(self.root/"restored.sqlite")
        state = restored.automation.trigger_status(self.worker,"listener")
        self.assertFalse(state["enabled"])
        self.assertGreater(state["generation"],2)
        resumed = restored.automation.set_enabled(self.owner,"listener",True,now=self.now+4,
                                                  expected_generation=state["generation"])
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            self.receive(app=restored)
        with restored.store.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bot_wakes").fetchone()[0],0)
            self.assertEqual(tuple(db.execute("SELECT state,suppress_reason FROM automation_occurrences").fetchone()),
                             ("suppressed","restore-fenced"))
            epoch = db.execute("SELECT epoch FROM bot_profiles WHERE id='B'").fetchone()[0]
        restored.bots.set_enabled(self.owner,"B",True,expected_epoch=epoch)
        generation = resumed["generation"]
        self.assertEqual(self.receive(generation=generation,app=restored)["status"],"suppressed")
        self.assertEqual(self.receive("fresh",generation,app=restored)["status"],"pending")
        receipt, = restored.drain_local_events(self.worker,"listener",OwnedTarget("owner","B","local_event",generation),
                                               now=self.now+5)
        self.assertEqual(receipt["status"],"woken")
