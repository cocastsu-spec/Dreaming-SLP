from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.bots import Bots
from dreaming_slp.store import Principal, Rejected, Store


class BotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "store.sqlite"
        self.store = Store(self.path)
        self.bots = Bots(self.store)
        self.owner = Principal("owner", frozenset(f"bot.{op}@bot/{bot}" for op in ("read", "manage", "wake") for bot in ("A", "B")))
        self.bots.create(self.owner, "A", "Local fixture A", tools=["read"], budget=2)
        self.bots.create(self.owner, "B", "Local fixture B", budget=1)

    def wake(self, event="e", **kwargs):
        settings = {"epoch": 1, "now": 1, "expires": 10, **kwargs}
        return self.bots.wake(self.owner, "A", event, **settings)

    def test_sleeping_does_not_create_run_and_duplicate_creates_one(self):
        self.assertEqual(self.bots.history(self.owner, "A")["runs"], [])
        with ThreadPoolExecutor(2) as pool:
            first, second = list(pool.map(lambda _: self.wake(), range(2)))
        self.assertEqual(first, second)
        self.assertEqual(self.bots.history(self.owner, "A")["consumed"], 1)
        with self.store.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM aggregates").fetchone()[0], 1)

    def test_transaction_rolls_back_run_if_wake_cannot_record(self):
        with self.store.transaction() as db:
            db.execute("CREATE TRIGGER fail_wake BEFORE INSERT ON bot_wakes BEGIN SELECT RAISE(ABORT,'fixture'); END")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.wake()
        self.assertEqual(self.bots.history(self.owner, "A")["consumed"], 0)
        with self.store.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM aggregates").fetchone()[0], 0)

    def test_message_cannot_inherit_sender_tool_or_cycle(self):
        self.bots.connect(self.owner, "A", "B")
        sender = Principal("A", frozenset({"bot.wake@bot/B", "bot.send@bot/A"}))
        with self.assertRaisesRegex(Rejected, "POLICY_DENIED"):
            self.bots.wake(sender, "B", "message", epoch=1, now=1, expires=10, sender="A", ancestors=["A"], requested_tools=["read"])
        with self.assertRaisesRegex(Rejected, "CAUSE_CHAIN_LIMIT"):
            self.bots.wake(sender, "B", "cycle", epoch=1, now=1, expires=10, sender="A", ancestors=["B", "A"])
        self.assertEqual(self.bots.history(self.owner, "B")["runs"], [])

    def test_pause_and_history_persist_without_restarting_bot(self):
        first = self.wake()
        second = self.wake("second")
        self.assertNotEqual(first["runId"], second["runId"])
        self.bots.set_enabled(self.owner, "A", False, expected_epoch=1)
        self.bots = Bots(Store(self.path))
        with self.assertRaisesRegex(Rejected, "BOT_PAUSED"):
            self.wake("third")
        history = self.bots.history(self.owner, "A")
        self.assertEqual([row["run"] for row in history["runs"]], [first["runId"], second["runId"]])
        self.assertFalse(history["enabled"])
