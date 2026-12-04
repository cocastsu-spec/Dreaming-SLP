from pathlib import Path
import tempfile
import unittest

from dreaming_slp.automation import Daily
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "runtime.sqlite"
        self.runtime = LocalRuntime(self.path)
        self.actor = Principal("owner", frozenset({"bot.read@bot/B", "bot.manage@bot/B", "bot.wake@bot/B",
            "wake@bot/B", "manage@trigger/wake", "collect@trigger/wake", "claim@trigger/wake", "dispatch@trigger/wake"}))
        self.runtime.bots.create(self.actor, "B", "benign integration", budget=1)
        self.now = self.runtime.automation.save_schedule(
            self.actor, "wake", "B", Daily("UTC", 12, 0, "catch-up"), now=1700000000)[0].instant

    def claim(self, at=None):
        now = self.now if at is None else at
        self.runtime.automation.collect_due(self.actor, "wake", now=now)
        return self.runtime.automation.claim(self.actor, "wake", now=now)

    def test_durable_scheduler_bot_kernel_roundtrip(self):
        claim = self.claim()
        result = self.runtime.deliver_wake(self.actor, claim, now=self.now)
        run = result["runId"]
        self.runtime = LocalRuntime(self.path)
        self.assertEqual(self.runtime.deliver_wake(self.actor, claim, now=self.now + 100), result)
        view = self.runtime.bots.history(self.actor, "B")
        self.assertEqual(view["consumed"], 1)
        self.assertEqual(view["runs"][0]["run"], run)
        reader = Principal("owner", frozenset({"read@run/" + run}))
        self.assertEqual(self.runtime.store.snapshot(reader, "run/" + run)["state"]["objective"], "benign integration")

    def test_pause_consumes_no_budget_from_already_claimed_schedule(self):
        claim = self.claim()
        self.runtime.bots.set_enabled(self.actor, "B", False, expected_epoch=1)
        receipt = self.runtime.deliver_wake(self.actor, claim, now=self.now)
        self.assertEqual(receipt["status"], "suppressed")
        self.assertEqual(self.runtime.deliver_wake(self.actor, claim, now=self.now + 100), receipt)
        self.assertEqual(self.runtime.bots.history(self.actor, "B")["consumed"], 0)
