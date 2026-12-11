from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import hmac
import json
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dreaming_slp.automation import Automation, Daily, OwnedTarget, preview_schedule
from dreaming_slp.store import Principal, Rejected, Store


def stamp(value):
    return int(dt.datetime.fromisoformat(value + "+00:00").timestamp())


def has_zone(name):
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return False
    return True


class AutomationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "automation.sqlite"
        self.store = Store(self.path)
        self.secret = bytes(range(32))
        self.automation = Automation(self.store, secret_resolver=lambda key: self.secret if key == "vault:test" else None)
        self.owner = Principal("owner", frozenset({"manage@trigger/schedule", "manage@trigger/hook", "wake@bot/B"}))
        self.scheduler = Principal("scheduler", frozenset({"collect@trigger/schedule", "ingress@trigger/hook"}))
        self.worker = Principal("worker", frozenset({"wake@bot/B"} | {
            f"{action}@trigger/{trigger}" for action in ("claim", "dispatch", "read")
            for trigger in ("schedule", "hook")
        }))
        self.base = stamp("2026-11-01T00:00:00")
        with self.store.transaction() as db:
            db.execute("CREATE TABLE fixture_runs (id TEXT PRIMARY KEY, wake_id TEXT NOT NULL UNIQUE)")

    def schedule(self, mode="coalesce", **kwargs):
        return self.automation.save_schedule(self.owner, "schedule", "B", Daily("UTC", 12, 0, mode, **kwargs), now=self.base)

    def local_run(self, db, wake):
        self.assertEqual(wake.target_bot, "B")
        run_id = "R-" + wake.wake_id[:16]
        db.execute("INSERT INTO fixture_runs VALUES (?,?)", (run_id, wake.wake_id))
        return run_id

    def count_runs(self):
        with self.store.transaction() as db:
            return db.execute("SELECT count(*) FROM fixture_runs").fetchone()[0]

    def signed(self, event, now, trigger_id="hook"):
        body = json.dumps(event).encode()
        message = f"dreaming-slp-webhook-v1\n{trigger_id}\n{now}\n".encode() + body
        return body, "v1=" + hmac.new(self.secret, message, hashlib.sha256).hexdigest()

    def test_concurrent_tick_idempotence_and_transactional_wake(self):
        now = self.schedule()[0].instant
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.automation.collect_due(self.scheduler, "schedule", now=now), range(2)))
        self.assertEqual(sum(len(item["occurrences"]) for item in results), 1)
        with ThreadPoolExecutor(2) as pool:
            claims = list(pool.map(lambda _: self.automation.claim(self.worker, "schedule", now=now), range(2)))
        claim, = [item for item in claims if item]
        def crash(db, wake):
            self.local_run(db, wake)
            raise RuntimeError("crash after internal Wake write")
        with self.assertRaises(RuntimeError):
            self.automation.wake(self.worker, claim, now=now, create_run=crash)
        self.assertEqual(self.count_runs(), 0)
        reopened = Automation(Store(self.path))
        result = reopened.wake(self.worker, claim, now=now + 1, create_run=self.local_run)
        self.assertEqual(reopened.wake(self.worker, claim, now=now + 60, create_run=self.local_run), result)
        self.assertEqual(self.count_runs(), 1)

    def test_missed_rules_and_monotonic_cursor(self):
        for mode, expected in (("skip", (0, 3)), ("coalesce", (1, 2)), ("catch-up", (2, 1))):
            with self.subTest(mode=mode):
                trigger = mode
                owner = Principal("owner", frozenset({f"manage@trigger/{trigger}", "wake@bot/B"}))
                scheduler = Principal("scheduler", frozenset({f"collect@trigger/{trigger}"}))
                self.automation.save_schedule(owner, trigger, "B", Daily("UTC", 12, 0, mode, 2), now=self.base)
                future = stamp("2026-11-03T20:00:00")
                results = self.automation.collect_due(scheduler, trigger, now=future)
                self.assertEqual((len(results["occurrences"]), len(results["skipped"])), expected)
                self.assertEqual(self.automation.collect_due(scheduler, trigger, now=self.base)["cursor"], future)
                self.assertEqual(self.automation.collect_due(scheduler, trigger, now=future)["occurrences"], [])
                reader = Principal("auditor", frozenset({f"read@trigger/{trigger}"}))
                reopened = Automation(Store(self.path))
                self.assertEqual(reopened.skipped_batches(reader, trigger)[0]["skipped"], results["skipped"])

    @unittest.skipUnless(has_zone("America/New_York") and has_zone("Asia/Ho_Chi_Minh"), "IANA data unavailable")
    def test_dst_calendar_rule_and_vietnam_preview(self):
        spring = stamp("2026-03-07T00:00:00")
        self.assertEqual([tick.local[:10] for tick in preview_schedule(Daily("America/New_York", 2, 30), spring, 2)],
                         ["2026-03-07", "2026-03-09"])
        fall = stamp("2026-10-31T00:00:00")
        trigger = Daily("America/New_York", 1, 30, "catch-up")
        preview = self.automation.save_schedule(self.owner, "schedule", "B", trigger, now=fall)
        self.assertEqual(preview[1].instant, stamp("2026-11-01T05:30:00"))
        actual = self.automation.collect_due(self.scheduler, "schedule", now=stamp("2026-11-01T07:00:00"))
        self.assertEqual([row["instant"] for row in actual["occurrences"]], [tick.instant for tick in preview[:2]])
        vietnam = preview_schedule(Daily("Asia/Ho_Chi_Minh", 7, 0), self.base - 1, 1)[0]
        self.assertEqual((vietnam.instant, vietnam.local), (self.base, "2026-11-01T07:00:00+07:00"))

    def test_signature_endpoint_and_time_and_idempotency(self):
        self.automation.save_webhook(self.owner, "hook", "B", "note.created", "vault:test", now=self.base)
        event = {"id": "event-1", "type": "note.created", "version": 1}
        body, signature = self.signed(event, self.base)
        with self.assertRaisesRegex(Rejected, "AUTH_DENIED"):
            self.automation.receive_webhook(self.scheduler, "hook", body, signed_at=self.base,
                                            signature="v1=" + "0" * 64, now=self.base)
        with self.assertRaisesRegex(Rejected, "AUTH_DENIED"):
            self.automation.receive_webhook(self.scheduler, "hook", body, signed_at=self.base,
                                            signature=signature, now=self.base + 301)
        wrong_body, wrong = self.signed(event, self.base, trigger_id="hook-2")
        with self.assertRaisesRegex(Rejected, "AUTH_DENIED"):
            self.automation.receive_webhook(self.scheduler, "hook", wrong_body, signed_at=self.base,
                                            signature=wrong, now=self.base)
        self.assertIsNone(self.automation.claim(self.worker, "hook", now=self.base))
        received = self.automation.receive_webhook(self.scheduler, "hook", body, signed_at=self.base,
                                                    signature=signature, now=self.base)
        claim = self.automation.claim(self.worker, "hook", now=self.base)
        result = self.automation.wake(self.worker, claim, now=self.base, create_run=self.local_run)
        replay_body, replay_signature = self.signed(dict(reversed(list(event.items()))), self.base + 10)
        replay = self.automation.receive_webhook(self.scheduler, "hook", replay_body, signed_at=self.base + 10,
                                                  signature=replay_signature, now=self.base + 10)
        self.assertEqual(replay, result)
        self.assertEqual(replay["wakeId"], received["wakeId"])
        self.assertEqual(self.count_runs(), 1)
        with self.store.transaction() as db:
            saved = db.execute("SELECT * FROM automation_occurrences").fetchone()
            self.assertNotIn(signature, str(dict(saved)))
            self.assertNotIn(body.decode(), str(dict(saved)))

    def test_webhook_vault_callback_cannot_carry_old_policy_past_pause_and_reenable(self):
        self.automation.save_webhook(self.owner,"hook","B","note.created","vault:test",now=self.base)
        body, signature = self.signed({"id":"racing","type":"note.created","version":1},self.base)
        observed = []
        def during_lookup(reference):
            observed.append(reference)
            # Both writes succeed while the verifier has no writer or reader lock.
            writer = Automation(Store(self.path))
            writer.set_enabled(self.owner,"hook",False,now=self.base,expected_generation=1)
            writer.set_enabled(self.owner,"hook",True,now=self.base+1,expected_generation=2)
            return self.secret
        receiving = Automation(self.store,secret_resolver=during_lookup)
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            receiving.receive_webhook(self.scheduler,"hook",body,signed_at=self.base,
                                      signature=signature,now=self.base+1)
        self.assertEqual(observed,["vault:test"])
        self.assertIsNone(self.automation.claim(self.worker,"hook",now=self.base+1))
        body, signature = self.signed({"id":"new","type":"note.created","version":1},self.base+2)
        self.assertEqual(self.automation.receive_webhook(self.scheduler,"hook",body,signed_at=self.base+2,
                         signature=signature,now=self.base+2)["generation"],3)

    def test_configured_webhook_target_is_checked_before_credentials(self):
        from dreaming_slp.bots import Bots
        bot_owner = Principal(self.owner.subject,frozenset({"bot.manage@bot/B"}))
        Bots(self.store).create(bot_owner,"B","fixture",budget=2)
        self.automation.save_webhook(self.owner,"hook","B","note.created","vault:test",now=self.base)
        body, signature = self.signed({"id":"bound","type":"note.created","version":1},self.base)
        calls = []
        def vault(ref):
            calls.append(ref)
            return self.secret
        receiving = Automation(self.store,secret_resolver=vault)
        def deliver(target):
            return receiving.receive_webhook(self.scheduler,"hook",body,signed_at=self.base,
                       signature=signature,now=self.base,expected_target=target)
        with self.assertRaisesRegex(Rejected,"^WEBHOOK_TARGET_MISMATCH$"):
            deliver(OwnedTarget(self.owner.subject,"OTHER","webhook",1))
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            deliver(OwnedTarget(self.owner.subject,"B","webhook",2))
        self.assertEqual(calls,[])
        self.assertEqual(deliver(OwnedTarget(self.owner.subject,"B","webhook",1))["status"],"pending")
        self.assertEqual(calls,["vault:test"])

    def test_webhook_vault_error_is_sanitized_and_store_replacement_fences_receipt(self):
        self.automation.save_webhook(self.owner,"hook","B","note.created","vault:test",now=self.base)
        body, signature = self.signed({"id":"racing","type":"note.created","version":1},self.base)
        def fails(_):
            raise RuntimeError("private vault detail")
        def restored(_):
            Store(self.path).rotate_restored_instance(Principal("recovery",frozenset({"checkpoint.restore@system"})))
            return self.secret
        for resolver,error in ((fails,"AUTH_UNAVAILABLE"),(restored,"STORE_INSTANCE_CHANGED")):
            with self.subTest(error=error), self.assertRaisesRegex(Rejected,"^"+error+"$"):
                Automation(self.store,secret_resolver=resolver).receive_webhook(self.scheduler,"hook",body,
                    signed_at=self.base,signature=signature,now=self.base)
        self.assertIsNone(self.automation.claim(self.worker,"hook",now=self.base))

    def test_webhook_reference_rotation_fences_claims_without_replaying_an_existing_run(self):
        from dreaming_slp.bots import Bots
        bot_owner=Principal(self.owner.subject,self.owner.grants | {"bot.manage@bot/B"})
        Bots(self.store).create(bot_owner,"B","fixture",budget=5)
        self.automation.save_webhook(bot_owner,"hook","B","fixture","vault:test",now=self.base)
        secrets = {"vault:test":self.secret,"vault:new":b"N"*32}
        app=Automation(self.store,secret_resolver=secrets.get)
        with self.store.read_snapshot() as db:
            instance=self.store.instance(db)
        def rotate(actor=bot_owner, secret="vault:new", incarnation=instance, generation=1):
            return app.rotate_webhook_reference(actor,"hook","B",secret,now=self.base+4,
                    expected_generation=generation,expected_instance=incarnation)
        def receive(key, now, *, secret="vault:test", signed=None):
            signed_at = now if signed is None else signed
            body=json.dumps({"id":key,"type":"fixture","version":1}).encode()
            data=app._signature_input("hook",signed_at,body)
            signature="v1="+hmac.new(secrets[secret],data,hashlib.sha256).hexdigest()
            return app.receive_webhook(self.scheduler,"hook",body,signed_at=signed_at,
                       signature=signature,now=now)
        first=receive("already",self.base)
        a=app.claim(self.worker,"hook",now=self.base)
        finished=app.wake(self.worker,a,now=self.base,create_run=self.local_run)
        receive("claimed",self.base+1)
        old=app.claim(self.worker,"hook",now=self.base+1)
        receive("queued",self.base+2)
        foreign=Principal("foreign",bot_owner.grants)
        for options,error in (({"actor":foreign},"SCOPE_DENIED"),
                              ({"incarnation":"0"*32},"STORE_INSTANCE_CHANGED"),
                              ({"secret":"vault:test"},"WEBHOOK_REFERENCE_UNCHANGED")):
            with self.subTest(options=options), self.assertRaisesRegex(Rejected,"^"+error+"$"):
                rotate(**options)
        receipt=rotate()
        self.assertEqual(receipt,{"generation":2,"suppressedCount":2,"enabled":True})
        for secret,signed_at in (("vault:test",self.base+5),("vault:new",self.base+3)):
            with self.assertRaisesRegex(Rejected,"^AUTH_DENIED$"):
                receive("undelivered",self.base+5,secret=secret,signed=signed_at)
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            rotate()
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            app.wake(self.worker,old,now=self.base+5,create_run=self.local_run)
        self.assertIsNone(app.claim(self.worker,"hook",now=self.base+5))
        existing=receive("already",self.base+5,secret="vault:new")
        self.assertEqual((existing["runId"],existing["wakeId"]),(finished["runId"],first["wakeId"]))
        self.assertEqual(self.count_runs(),1)
        fresh=receive("fresh",self.base+5,secret="vault:new")
        self.assertEqual(fresh["generation"],2)
        b=app.claim(self.worker,"hook",now=self.base+5)
        app.wake(self.worker,b,now=self.base+5,create_run=self.local_run)
        self.assertEqual(self.count_runs(),2)
        with self.store.read_snapshot() as db:
            audit=dict(db.execute("SELECT * FROM automation_webhook_rotations").fetchone())
        self.assertEqual(audit,{"trigger_id":"hook","generation":2,"actor":self.owner.subject,
                                "observed_at":self.base+4,"suppressed":2})

    def test_pause_fences_claim_across_restart_and_reenable(self):
        first, later, *_ = self.schedule()
        self.automation.collect_due(self.scheduler, "schedule", now=first.instant)
        claim = self.automation.claim(self.worker, "schedule", now=first.instant)
        self.automation.set_enabled(self.owner, "schedule", False, now=first.instant)
        reopened = Automation(Store(self.path))
        self.assertFalse(reopened.collect_due(self.scheduler, "schedule", now=first.instant + 3)["occurrences"])
        reopened.set_enabled(self.owner, "schedule", True, now=first.instant + 3)
        with self.assertRaisesRegex(Rejected, "STALE_GENERATION"):
            reopened.wake(self.worker, claim, now=first.instant + 4, create_run=self.local_run)
        self.assertEqual(reopened.occurrence(self.worker, "schedule", claim.event_key)["status"], "suppressed")
        self.assertEqual(self.count_runs(), 0)
        self.assertEqual(len(reopened.collect_due(self.scheduler, "schedule", now=later.instant)["occurrences"]), 1)
        new = reopened.claim(self.worker, "schedule", now=later.instant)
        self.assertEqual(new.generation, 3)
        reopened.wake(self.worker, new, now=later.instant, create_run=self.local_run)
        self.assertEqual(self.count_runs(), 1)

    def test_clock_rollback_cannot_dispatch_or_retry_before_claim_issuance(self):
        tick = self.schedule()[0].instant
        issued = tick + 7
        self.automation.collect_due(self.scheduler, "schedule", now=tick)
        claim = self.automation.claim(self.worker, "schedule", now=issued, lease_seconds=2)
        reopened = Automation(Store(self.path))
        with self.assertRaisesRegex(Rejected, "^STALE_CLAIM$"):
            reopened.wake(self.worker, claim, now=issued - 1, create_run=self.local_run)
        with self.assertRaisesRegex(Rejected, "^STALE_CLAIM$"):
            reopened.retry(self.worker, claim, now=issued - 1)
        self.assertIsNone(reopened.claim(self.worker, "schedule", now=issued - 1))
        self.assertEqual(self.count_runs(), 0)
        receipt = reopened.wake(self.worker, claim, now=issued, create_run=self.local_run)
        self.assertEqual(reopened.wake(self.worker, claim, now=issued - 1,
                                      create_run=lambda *_: self.fail("receipt replay sent twice")), receipt)
        self.assertEqual(self.count_runs(), 1)

    def test_observed_claim_expiry_cannot_be_undone_by_clock_rollback(self):
        first = self.schedule()[0].instant
        for day, observed_by in enumerate(("wake", "retry")):
            now = first + day * 86400
            with self.subTest(observed_by=observed_by):
                self.automation.collect_due(self.scheduler, "schedule", now=now)
                claim = self.automation.claim(self.worker, "schedule", now=now, lease_seconds=2)
                with self.assertRaisesRegex(Rejected, "^STALE_CLAIM$"):
                    getattr(self.automation, observed_by)(self.worker, claim, now=now + 2)
                reopened = Automation(Store(self.path))
                with self.assertRaisesRegex(Rejected, "^STALE_CLAIM$"):
                    reopened.wake(self.worker, claim, now=now + 1, create_run=self.local_run)
                with self.assertRaisesRegex(Rejected, "^STALE_CLAIM$"):
                    reopened.retry(self.worker, claim, now=now + 1)
                self.assertIsNone(reopened.claim(self.worker, "schedule", now=now + 1))
                current = reopened.claim(self.worker, "schedule", now=now + 2)
                self.assertNotEqual(current.token, claim.token)
                self.assertEqual(current.wake_id, claim.wake_id)
                self.assertEqual(reopened.wake(self.worker, current, now=now + 2,
                                               create_run=self.local_run)["status"], "woken")
        self.assertEqual(self.count_runs(), 2)

    def test_legacy_claim_has_no_dispatch_authority_until_reclaimed_at_expiry(self):
        now = self.schedule()[0].instant
        self.automation.collect_due(self.scheduler, "schedule", now=now)
        legacy = self.automation.claim(self.worker, "schedule", now=now, lease_seconds=2)
        with self.store.transaction() as db:
            db.execute("ALTER TABLE automation_occurrences DROP COLUMN lease_issued_at")
        reopened = Automation(Store(self.path))
        with self.assertRaisesRegex(Rejected, "^STALE_CLAIM$"):
            reopened.wake(self.worker, legacy, now=now + 1, create_run=self.local_run)
        self.assertIsNone(reopened.claim(self.worker, "schedule", now=now + 1))
        current = reopened.claim(self.worker, "schedule", now=now + 2)
        self.assertNotEqual(current.token, legacy.token)
        self.assertEqual(current.wake_id, legacy.wake_id)
        reopened.wake(self.worker, current, now=now + 2, create_run=self.local_run)
        self.assertEqual(self.count_runs(), 1)

    def test_retry_and_expired_token_are_fenced(self):
        now = self.schedule()[0].instant
        self.automation.collect_due(self.scheduler, "schedule", now=now)
        first = self.automation.claim(self.worker, "schedule", now=now, lease_seconds=1)
        with self.assertRaisesRegex(Rejected, "STALE_CLAIM"):
            self.automation.wake(self.worker, first, now=now + 1, create_run=self.local_run)
        second = self.automation.claim(self.worker, "schedule", now=now + 1)
        self.assertNotEqual(first.token, second.token)
        self.automation.retry(self.worker, second, now=now + 1)
        self.assertIsNone(self.automation.claim(self.worker, "schedule", now=now + 4))
        self.assertIsNotNone(self.automation.claim(self.worker, "schedule", now=now + 5))

    def test_bot_scoped_schedule_control_fences_claimed_occurrence(self):
        from dreaming_slp.bots import Bots
        actor=Principal("owner",frozenset({"bot.manage@bot/B"}))
        Bots(self.store).create(actor,"B","Schedule fixture")
        first,later,*_=self.schedule()
        self.automation.collect_due(self.scheduler,"schedule",now=first.instant)
        stale=self.automation.claim(self.worker,"schedule",now=first.instant)
        pause=self.automation.set_bot_schedule_enabled(actor,"B","schedule",False,now=first.instant,
                                                       expected_generation=1)
        self.assertEqual(pause["generation"],2)
        reopened=Automation(Store(self.path))
        resumed=reopened.set_bot_schedule_enabled(actor,"B","schedule",True,now=first.instant+1,
                                                   expected_generation=2)
        self.assertEqual(resumed["generation"],3)
        with self.assertRaisesRegex(Rejected,"STALE_GENERATION"):
            reopened.wake(self.worker,stale,now=first.instant+2,create_run=self.local_run)
        self.assertEqual(reopened.occurrence(self.worker,"schedule",stale.event_key)["status"],"suppressed")
        self.assertEqual(self.count_runs(),0)
        self.assertEqual(len(reopened.collect_due(self.scheduler,"schedule",now=later.instant)["occurrences"]),1)

    def test_bot_local_schedule_preview_must_survive_time_boundary_before_save(self):
        from dreaming_slp.bots import Bots
        actor=Principal("owner",frozenset({"bot.manage@bot/B","bot.read@bot/B"}))
        Bots(self.store).create(actor,"B","Schedule fixture")
        rule=Daily("UTC",12,0)
        just_before=self.base+12*3600-1
        preview=self.automation.plan_bot_schedule(actor,"B","schedule",rule,now=just_before)
        self.assertEqual(preview["ticks"][0]["instant"],just_before+1)
        with self.assertRaisesRegex(Rejected,"SCHEDULE_PREVIEW_CHANGED"):
            self.automation.plan_bot_schedule(actor,"B","schedule",rule,now=just_before+1,
                                              expected_plan=preview["plan"])
        self.assertEqual(self.automation.bot_schedules(actor,"B",now=just_before+1),[])
        current=self.automation.plan_bot_schedule(actor,"B","schedule",rule,now=just_before+1)
        saved=self.automation.plan_bot_schedule(actor,"B","schedule",rule,now=just_before+1,
                                               expected_plan=current["plan"])
        self.assertEqual(saved,{"status":"SAVED","triggerId":"schedule"})
        occurrence=self.automation.collect_due(self.scheduler,"schedule",now=current["ticks"][0]["instant"])
        self.assertEqual(occurrence["occurrences"][0]["instant"],current["ticks"][0]["instant"])

    def test_schedule_save_confirmation_is_bound_to_bot_epoch_even_on_retry(self):
        from dreaming_slp.bots import Bots
        actor = Principal("owner", frozenset({"bot.manage@bot/B", "bot.read@bot/B"}))
        bots = Bots(self.store)
        bots.create(actor, "B", "Schedule fixture")
        rule = Daily("UTC", 12, 0)

        def plan(token=None):
            return self.automation.plan_bot_schedule(actor, "B", "schedule", rule,
                                                     now=self.base, expected_plan=token)

        initial = plan()
        bots.set_enabled(actor, "B", False, expected_epoch=1)
        with self.assertRaisesRegex(Rejected, "SCHEDULE_PREVIEW_CHANGED"):
            plan(initial["plan"])
        self.assertEqual(self.automation.bot_schedules(actor, "B", now=self.base), [])
        current = plan()
        self.assertEqual(initial["ticks"], current["ticks"])
        self.assertEqual(plan(current["plan"])["status"], "SAVED")
        self.assertEqual(plan(current["plan"])["status"], "ALREADY_SAVED")
        with self.assertRaisesRegex(Rejected, "SCHEDULE_PREVIEW_CHANGED"):
            plan(initial["plan"])
        bots.set_enabled(actor, "B", True, expected_epoch=2)
        with self.assertRaisesRegex(Rejected, "SCHEDULE_PREVIEW_CHANGED"):
            plan(current["plan"])
        self.assertEqual(plan(plan()["plan"])["status"], "ALREADY_SAVED")
        self.assertEqual([s["generation"] for s in
                          self.automation.bot_schedules(actor, "B", now=self.base)], [1])

    def test_schedule_ui_confirmation_cannot_be_reused_after_store_rotation(self):
        from dreaming_slp.bots import Bots
        actor=Principal("owner",frozenset({"bot.manage@bot/B","bot.read@bot/B"}))
        Bots(self.store).create(actor,"B","Stable profile in the restored database")
        rule=Daily("UTC",12,0)
        plan=lambda key,expected=None:self.automation.plan_bot_schedule(actor,"B",key,rule,now=self.base,
                                                                         expected_plan=expected)
        self.assertEqual(plan("schedule",plan("schedule")["plan"])["status"],"SAVED")
        old = self.automation.bot_schedules(actor,"B",now=self.base,include_instance=True)[0]
        preview=plan("new-schedule")
        self.store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
        current=self.automation.bot_schedules(actor,"B",now=self.base,include_instance=True)[0]
        self.assertNotEqual(current["storeInstance"],old["storeInstance"])
        self.assertEqual({**current,"storeInstance":old["storeInstance"]},old)
        with self.assertRaisesRegex(Rejected,"^SCHEDULE_PREVIEW_CHANGED$"):
            plan("new-schedule",preview["plan"])
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            self.automation.set_bot_schedule_enabled(actor,"B","schedule",False,now=self.base,
                expected_generation=old["generation"],expected_instance=old["storeInstance"])
        self.assertEqual(self.automation.bot_schedules(actor,"B",now=self.base,include_instance=True),[current])
        new=plan("new-schedule")
        self.assertEqual(new["ticks"],preview["ticks"])
        self.assertEqual(plan("new-schedule",new["plan"])["status"],"SAVED")
        outcome=self.automation.set_bot_schedule_enabled(actor,"B","schedule",False,now=self.base,
            expected_generation=current["generation"],expected_instance=current["storeInstance"])
        self.assertEqual(outcome,{"triggerId":"schedule","enabled":False,"generation":2})

    def test_owner_and_runtime_target_grants(self):
        unauthorized = Principal("blocked", frozenset({"manage@trigger/schedule"}))
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.automation.save_schedule(unauthorized, "schedule", "B", Daily("UTC", 12, 0), now=self.base)
        now = self.schedule()[0].instant
        other_owner = Principal("other", self.owner.grants)
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.automation.set_enabled(other_owner, "schedule", False, now=now)
        self.automation.collect_due(self.scheduler, "schedule", now=now)
        claim = self.automation.claim(self.worker, "schedule", now=now)
        no_target = Principal(self.worker.subject, frozenset({"dispatch@trigger/schedule"}))
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.automation.wake(no_target, claim, now=now, create_run=self.local_run)
        self.assertEqual(self.count_runs(), 0)

    def test_bot_schedule_view_reports_bounded_missed_ticks_and_pending_work_by_generation(self):
        from dreaming_slp.bots import Bots

        owner = Principal("owner", self.owner.grants | {"bot.manage@bot/B", "bot.read@bot/B"})
        Bots(self.store).create(owner, "B", "Schedule fixture")
        first = self.schedule("catch-up", catch_up_limit=2)[0].instant
        self.automation.save_webhook(owner, "hook", "B", "build.finished", "vault:test", now=self.base)
        after_sleep = first + 5 * 86400
        collected = self.automation.collect_due(self.scheduler, "schedule", now=after_sleep)
        self.assertEqual(len(collected["skipped"]), 4)
        claim = self.automation.claim(self.worker, "schedule", now=after_sleep)
        self.assertIsNotNone(claim)
        reopened = Automation(Store(self.path))
        view, = reopened.bot_schedules(owner, "B", now=after_sleep)
        self.assertEqual((view["triggerId"], view["pendingCount"], view["claimedCount"]), ("schedule", 1, 1))
        self.assertEqual((view["missed"],view["catchUpLimit"],view["graceSeconds"]),("catch-up",2,60))
        self.assertEqual(view["lastSkipped"],
                         {"count": 4, "latestInstants": collected["skipped"][-3:]})
        self.assertNotIn(claim.token, str(view))
        neighbor = Principal("other", frozenset({"bot.read@bot/B"}))
        self.assertEqual(reopened.bot_schedules(neighbor, "B", now=after_sleep), [])
        reopened.set_bot_schedule_enabled(owner, "B", "schedule", False, now=after_sleep,
                                          expected_generation=1)
        paused, = reopened.bot_schedules(owner, "B", now=after_sleep)
        self.assertEqual((paused["status"], paused["pendingCount"], paused["claimedCount"]), ("PAUSED", 0, 0))
        self.assertEqual(paused["lastSkipped"], view["lastSkipped"])
        self.assertEqual(paused["recentSuppressions"], [
            {"instant":item["instant"], "reason":"SCHEDULE_CHANGED"}
            for item in reversed(collected["occurrences"])
        ])
        reopened.set_bot_schedule_enabled(owner, "B", "schedule", True, now=after_sleep,
                                          expected_generation=2)
        active, = Automation(Store(self.path)).bot_schedules(owner, "B", now=after_sleep)
        self.assertEqual(active["recentSuppressions"], paused["recentSuppressions"])
        self.assertEqual((active["pendingCount"], active["claimedCount"]), (0, 0))
        self.assertEqual(self.count_runs(), 0)

    def test_paused_schedule_projects_only_its_own_open_or_stopping_runs(self):
        from dreaming_slp.bridge import dispatch
        from dreaming_slp.runtime import LocalRuntime

        runtime = LocalRuntime(self.path)
        scopes = {"bot.manage@bot/B", "bot.read@bot/B", "bot.wake@bot/B", "wake@bot/B"}
        for trigger in ("main", "other"):
            scopes |= {f"{operation}@trigger/{trigger}"
                       for operation in ("manage","collect","claim","dispatch")}
        owner = Principal("owner",frozenset(scopes))
        runtime.bots.create(owner,"B","Schedule-scoped fixture",budget=10)
        for trigger in ("main", "other"):
            runtime.automation.save_schedule(owner,trigger,"B",Daily("UTC",12,0),now=self.base)
        tick = self.base + 12 * 3600
        runs = [runtime.tick(owner,"main",now=tick + i*86400)["receipts"][0]["runId"] for i in range(6)]
        other = runtime.tick(owner,"other",now=tick)["receipts"][0]["runId"]
        local = runtime.bots.wake(owner,"B","manual",epoch=1,now=tick,expires=tick+60)["runId"]
        run = runs[-1]
        lead = Principal("lead-"+run,frozenset({"StopRun@run/"+run}))
        runtime.bots.kernel.command(lead,run,"StopRun",
                                    {"version":1,"generation":1,"key":"stop","payload":{}})
        runtime.automation.set_bot_schedule_enabled(owner,"B","main",False,now=tick+5*86400,expected_generation=1)
        reopened = Store(self.path)
        request = {"schemaVersion":1,"operation":"BotHistory","stream":"bot/B","body":{}}
        summaries = {item["triggerId"]:item for item in dispatch(reopened,owner,request)["schedules"]}
        main = summaries["main"]
        self.assertEqual((main["status"],main["generation"],main["activeRunCount"]),("PAUSED",2,6))
        self.assertEqual(main["activeRuns"],[{"run":run,"phase":"STOPPING"}] +
                         [{"run":item,"phase":"OPEN"} for item in reversed(runs[1:-1])])
        self.assertIn(local,[row["run"] for row in dispatch(reopened,owner,request)["runs"]])
        self.assertEqual(summaries["other"]["activeRuns"],[{"run":other,"phase":"OPEN"}])
        read_only_neighbor = Principal("neighbor",frozenset({"bot.read@bot/B"}))
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            dispatch(reopened,read_only_neighbor,request)

    def test_signed_webhook_expiry_fences_queued_and_already_claimed_deliveries(self):
        self.automation.save_webhook(self.owner, "hook", "B", "fixture", "vault:test", now=self.base)

        def deliver(app, key, now):
            body, signature = self.signed({"id": key, "type": "fixture", "version": 1}, now)
            return app.receive_webhook(self.scheduler, "hook", body, signed_at=now, signature=signature, now=now)

        for key in ("a-claimed", "b-pending"):
            self.assertEqual(deliver(self.automation, key, self.base)["status"], "pending")
        last_valid = self.base + 300
        claimed = self.automation.claim(self.worker, "hook", now=last_valid)
        self.assertEqual(claimed.event_key, "event:a-claimed")
        # Lease still active after restart, but the signed delivery will have expired.
        reopened = Automation(Store(self.path), secret_resolver=lambda _: self.secret)
        later = last_valid + 1
        receipt = reopened.wake(self.worker, claimed, now=later, create_run=self.local_run)
        self.assertEqual((receipt["status"], receipt["suppressReason"], receipt["runId"]),
                         ("suppressed", "delivery-expired", None))
        self.assertIsNone(reopened.claim(self.worker, "hook", now=later))
        pending = deliver(reopened, "b-pending", later)
        self.assertEqual((pending["suppressReason"], pending["attempts"]), ("delivery-expired", 0))
        self.assertEqual(deliver(reopened, "a-claimed", later), receipt)
        self.assertEqual(reopened.retry(self.worker, claimed, now=later), receipt)
        self.assertEqual(self.count_runs(), 0)
        deliver(reopened, "different-event", later)
        current = reopened.claim(self.worker, "hook", now=later)
        self.assertEqual(reopened.wake(self.worker, current, now=later, create_run=self.local_run)["status"], "woken")
        self.assertEqual(self.count_runs(), 1)

    def test_accepted_bot_wake_keeps_epoch_through_claim_and_reopen(self):
        from dreaming_slp.runtime import LocalRuntime
        runtime=LocalRuntime(self.path)
        owner=Principal("owner",frozenset({"bot.manage@bot/B","bot.budget@bot/B","bot.read@bot/B"}))
        worker=Principal(self.worker.subject,self.worker.grants | {"bot.wake@bot/B"})
        runtime.bots.create(owner,"B","schedule fixture",budget=1)
        first=self.schedule()[0].instant
        a=self.automation
        a.collect_due(self.scheduler,"schedule",now=first)
        claim=a.claim(worker,"schedule",now=first)
        runtime.bots.set_budget(owner,"B",2,expected_epoch=1)
        runtime=LocalRuntime(self.path)
        blocked=runtime.deliver_wake(worker,claim,now=first+1)
        self.assertEqual((blocked["status"],blocked["suppressReason"],blocked["runId"]),
                         ("suppressed","wake_target_epoch_changed",None))
        self.assertEqual(runtime.deliver_wake(worker,claim,now=first+60),blocked)
        self.assertEqual(runtime.bots.history(owner,"B")["consumed"],0)
        view,=runtime.automation.bot_schedules(owner,"B",now=first+1)
        self.assertEqual(view["recentSuppressions"],[{"instant":first,"reason":"BOT_POLICY_CHANGED"}])
        self.assertNotIn(claim.token,str(view))
        self.assertNotIn(claim.wake_id,str(view))
        second=first+86400
        a.collect_due(self.scheduler,"schedule",now=second)
        claim2=a.claim(worker,"schedule",now=second)
        wake=runtime.deliver_wake(worker,claim2,now=second)
        self.assertEqual(wake["status"],"woken")
        self.assertEqual(runtime.bots.history(owner,"B")["consumed"],1)

    def test_preexisting_unbound_occurrence_cannot_dispatch_to_new_bot(self):
        from dreaming_slp.runtime import LocalRuntime
        first=self.schedule()[0].instant
        self.automation.collect_due(self.scheduler,"schedule",now=first)
        runtime=LocalRuntime(self.path)
        owner=Principal("owner",frozenset({"bot.manage@bot/B","bot.read@bot/B"}))
        worker=Principal(self.worker.subject,self.worker.grants | {"bot.wake@bot/B"})
        runtime.bots.create(owner,"B","new fixture",budget=1)
        claim=runtime.automation.claim(worker,"schedule",now=first)
        result=runtime.deliver_wake(worker,claim,now=first)
        self.assertEqual((result["status"],result["suppressReason"]),("suppressed","wake_target_epoch_unknown"))
        self.assertEqual(runtime.bots.history(owner,"B")["runCount"],0)

    def test_schedule_suppression_summary_is_bounded_and_owner_scoped(self):
        from dreaming_slp.runtime import LocalRuntime
        runtime=LocalRuntime(self.path)
        owner=Principal("owner",self.owner.grants | {"bot.manage@bot/B","bot.read@bot/B"})
        worker=Principal(self.worker.subject,self.worker.grants | {"bot.wake@bot/B"})
        runtime.bots.create(owner,"B","no budget fixture",budget=0)
        first=self.schedule()[0].instant
        for instant in (first+i*86400 for i in range(5)):
            self.automation.collect_due(self.scheduler,"schedule",now=instant)
            claim=self.automation.claim(worker,"schedule",now=instant)
            self.assertEqual(runtime.deliver_wake(worker,claim,now=instant)["suppressReason"],"budget_exhausted")
        view,=runtime.automation.bot_schedules(owner,"B",now=instant)
        self.assertEqual(view["recentSuppressions"],
            [{"instant":instant-i*86400,"reason":"BUDGET_EXHAUSTED"} for i in range(3)])
        stranger=Principal("stranger",owner.grants)
        self.assertEqual(runtime.automation.bot_schedules(stranger,"B",now=instant),[])
        runtime.automation.set_bot_schedule_enabled(owner,"B","schedule",False,now=instant,expected_generation=1)
        paused,=runtime.automation.bot_schedules(owner,"B",now=instant)
        self.assertEqual(paused["recentSuppressions"],[])
        self.assertEqual(runtime.bots.history(owner,"B")["runCount"],0)
