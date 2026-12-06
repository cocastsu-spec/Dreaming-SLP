"""Portable M12 integration with real SQLite restarts, no external ingress."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import hmac
import unittest

from dreaming_slp.automation import Daily
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal, Rejected


class WebhookRuntimeTests(unittest.TestCase):
    def test_signed_ingress_and_independent_workers_survive_a_lost_ack(self):
        with TemporaryDirectory() as temp:
            db = Path(temp) / "fixture.sqlite"
            secret = b"synthetic-key-for-local-test-only!"
            now = 2_000_000_000
            owner = Principal("owner", frozenset({"wake@bot/B", "bot.manage@bot/B",
                                                  "manage@trigger/hook", "manage@trigger/timer"}))
            ingress = Principal("ingress-test", frozenset({"ingress@trigger/hook"}))
            worker_grants = frozenset({"wake@bot/B", "bot.wake@bot/B", "wake@bot/C",
                                       "bot.wake@bot/C", "claim@trigger/hook", "dispatch@trigger/hook",
                                       "claim@trigger/timer", "dispatch@trigger/timer"})
            worker = Principal("worker", worker_grants)

            def gateway():
                return LocalRuntime(db, resolve_webhook_secret=lambda ref: secret if ref == "fixture-key" else None)

            runtime = gateway()
            runtime.bots.create(owner, "B", "Local fixture", budget=2)
            runtime.automation.save_webhook(owner, "hook", "B", "fixture", "fixture-key", now=now)
            runtime.automation.save_schedule(owner, "timer", "B", Daily("UTC", 8, 0), now=now)

            def receive(app, instant, body, *, valid=True):
                message = f"dreaming-slp-webhook-v1\nhook\n{instant}\n".encode() + body
                signature = hmac.new(secret, message, sha256).hexdigest() if valid else "0" * 64
                return app.automation.receive_webhook(ingress, "hook", body, now=instant,
                                                       signed_at=instant, signature="v1="+signature)

            body = b'{"id":"event1","type":"fixture","version":1}'
            with self.assertRaisesRegex(Rejected, "^AUTH_DENIED$"):
                receive(runtime, now, body, valid=False)
            self.assertEqual(runtime.drain_webhook(worker, "hook", "B", now=now), [])
            accepted = receive(runtime, now, body)
            self.assertEqual((accepted["status"], accepted["runId"], accepted["attempts"]), ("pending", None, 0))
            del runtime

            # A reopened worker needs no secret and cannot drain a schedule or neighboring Bot.
            worker_runtime = LocalRuntime(db)
            for trigger, bot in (("timer", "B"), ("hook", "C")):
                with self.subTest(trigger=trigger, bot=bot):
                    with self.assertRaisesRegex(Rejected, "^WEBHOOK_TARGET_MISMATCH$"):
                        worker_runtime.drain_webhook(worker, trigger, bot, now=now)
            for missing in ("dispatch@trigger/hook", "wake@bot/B", "bot.wake@bot/B"):
                with self.subTest(missing=missing):
                    with self.assertRaisesRegex(Rejected, "^SCOPE_DENIED$"):
                        worker_runtime.drain_webhook(Principal("no-grant", worker_grants - {missing}),
                                                      "hook", "B", now=now)
            self.assertEqual(receive(gateway(), now, body), accepted)

            workers = [worker_runtime, LocalRuntime(db)]
            ready = Barrier(2)

            def drain(index):
                ready.wait(timeout=5)
                return workers[index].drain_webhook(Principal(f"worker{index}", worker_grants),
                                                     "hook", "B", now=now)

            with ThreadPoolExecutor(2) as pool:
                receipts = sum(pool.map(drain, (0, 1)), [])
            receipt, = receipts
            self.assertEqual((receipt["wakeId"], receipt["status"], receipt["attempts"]),
                             (accepted["wakeId"], "woken", 1))
            self.assertIsNotNone(receipt["runId"])

            # Sender retries after losing the original response; format and signed time can differ.
            restarted = gateway()
            replay = b'{ "version": 1, "type": "fixture", "id": "event1" }'
            self.assertEqual(receive(restarted, now+1, replay), receipt)
            self.assertEqual(restarted.drain_webhook(worker, "hook", "B", now=now+1), [])
            history = restarted.bots.history(Principal("owner", frozenset({"bot.read@bot/B"})), "B")
            self.assertEqual([(r["run"], r["wakeOrigin"]) for r in history["runs"]],
                             [(receipt["runId"], "webhook")])
            with restarted.store.transaction() as conn:
                self.assertEqual(conn.execute("SELECT spent FROM bot_profiles WHERE id='B'").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT count(*) FROM automation_occurrences").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT count(*) FROM aggregates WHERE stream LIKE 'run/%'").fetchone()[0], 1)

    def test_budget_edit_fences_pending_signed_events_without_reviving_replays(self):
        with TemporaryDirectory() as temp:
            db = Path(temp) / "fixture.sqlite"
            secret = b"synthetic-epoch-fixture-key-only!"
            now = 2_000_000_000
            owner = Principal("owner", frozenset({"wake@bot/B", "bot.manage@bot/B", "bot.budget@bot/B",
                                                  "bot.read@bot/B", "manage@trigger/hook"}))
            ingress = Principal("ingress", frozenset({"ingress@trigger/hook"}))
            worker = Principal("worker", frozenset({"wake@bot/B", "bot.wake@bot/B",
                                                    "claim@trigger/hook", "dispatch@trigger/hook"}))

            def gateway():
                return LocalRuntime(db, resolve_webhook_secret=lambda ref: secret if ref == "key" else None)

            def accept(app, event, instant):
                body = ('{"id":"%s","type":"fixture","version":1}' % event).encode("ascii")
                signed = f"dreaming-slp-webhook-v1\nhook\n{instant}\n".encode("ascii") + body
                sig = "v1=" + hmac.new(secret, signed, sha256).hexdigest()
                return app.automation.receive_webhook(ingress, "hook", body, now=instant,
                                                       signed_at=instant, signature=sig)

            app = gateway()
            app.bots.create(owner, "B", "Local fixture", budget=1)
            app.automation.save_webhook(owner, "hook", "B", "fixture", "key", now=now)
            pending = accept(app, "before-policy", now)
            self.assertEqual(pending["status"], "pending")
            app.bots.set_budget(owner, "B", 2, expected_epoch=1)

            receiver = gateway()
            self.assertEqual(accept(receiver, "before-policy", now+1), pending)
            runner = LocalRuntime(db)
            fenced, = runner.drain_webhook(worker, "hook", "B", now=now+1)
            self.assertEqual((fenced["wakeId"], fenced["status"], fenced["suppressReason"], fenced["runId"]),
                             (pending["wakeId"], "suppressed", "wake_target_epoch_changed", None))
            self.assertEqual(accept(receiver, "before-policy", now+2), fenced)
            self.assertEqual(runner.drain_webhook(worker, "hook", "B", now=now+2), [])
            self.assertEqual(runner.bots.history(owner, "B")["consumed"], 0)

            current = accept(receiver, "after-policy", now+2)
            self.assertNotEqual(current["wakeId"], fenced["wakeId"])
            allowed, = runner.drain_webhook(worker, "hook", "B", now=now+2)
            self.assertEqual((allowed["wakeId"], allowed["status"]), (current["wakeId"], "woken"))
            self.assertEqual(accept(receiver, "after-policy", now+3), allowed)
            history = runner.bots.history(owner, "B")
            self.assertEqual((history["consumed"], history["runCount"]), (1, 1))
            self.assertEqual([r["run"] for r in history["runs"]], [allowed["runId"]])

    def test_terminal_wake_denial_rolls_back_partial_bot_and_run_writes(self):
        from unittest.mock import patch

        with TemporaryDirectory() as temp:
            db = Path(temp) / "fixture.sqlite"
            runtime = LocalRuntime(db)
            owner = Principal("owner", frozenset({"bot.manage@bot/B", "wake@bot/B", "manage@trigger/timer"}))
            worker = Principal("worker", frozenset({"bot.wake@bot/B", "wake@bot/B", "collect@trigger/timer",
                                                    "claim@trigger/timer", "dispatch@trigger/timer"}))
            runtime.bots.create(owner, "B", "Local fixture", budget=2)
            first, second, *_ = runtime.automation.save_schedule(owner, "timer", "B", Daily("UTC", 8, 0),
                                                                 now=2_000_000_000)
            real_wake = runtime.bots.wake

            def late_denial(*args, **kwargs):
                self.assertTrue(real_wake(*args, **kwargs)["runId"])
                raise Rejected("BOT_PAUSED")

            with patch.object(runtime.bots, "wake", side_effect=late_denial):
                denied, = runtime.tick(worker, "timer", now=first.instant)["receipts"]

            self.assertEqual((denied["status"], denied["suppressReason"], denied["runId"]),
                             ("suppressed", "bot_paused", None))
            reopened = LocalRuntime(db)
            self.assertEqual(reopened.tick(worker, "timer", now=first.instant)["receipts"], [])
            with reopened.store.transaction() as conn:
                self.assertEqual(conn.execute("SELECT spent FROM bot_profiles WHERE id='B'").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT count(*) FROM bot_wakes").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT count(*) FROM aggregates WHERE stream LIKE 'run/%'").fetchone()[0], 0)
            allowed, = reopened.tick(worker, "timer", now=second.instant)["receipts"]
            self.assertEqual(allowed["status"], "woken")
            self.assertIsNotNone(allowed["runId"])
            with reopened.store.transaction() as conn:
                self.assertEqual(conn.execute("SELECT spent FROM bot_profiles WHERE id='B'").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT count(*) FROM bot_wakes").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT count(*) FROM aggregates WHERE stream LIKE 'run/%'").fetchone()[0], 1)
