from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from dreaming_slp.automation import Automation, Daily
from dreaming_slp.bots import Bots
from dreaming_slp.bridge import dispatch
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

    def test_create_replay_is_exact_and_does_not_update_existing_profile(self):
        self.bots.set_enabled(self.owner,"A",False,expected_epoch=1)
        original=self.bots.create(self.owner,"A","Local fixture A",tools=["read"],budget=2)
        self.assertEqual(original,{"botId":"A","epoch":1,"state":"SLEEPING"})
        self.assertFalse(self.bots.history(self.owner,"A")["enabled"])
        other=Principal("other",self.owner.grants)
        for actor,goal,tools,budget in (
            (other,"Local fixture A",["read"],2),(self.owner,"Changed",["read"],2),
            (self.owner,"Local fixture A",[],2),(self.owner,"Local fixture A",["read"],3),
        ):
            with self.assertRaisesRegex(Rejected,"ALREADY_EXISTS"):
                self.bots.create(actor,"A",goal,tools=tools,budget=budget)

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

    def test_panel_history_bounds_rows_and_keeps_budget_distinct(self):
        owner = Principal("owner", frozenset(f"bot.{verb}@bot/C" for verb in ("read","manage","wake")))
        self.bots.create(owner, "C", "Many fixture Runs", budget=50)
        runs = [self.bots.wake(owner, "C", f"event-{i}", epoch=1, now=1, expires=10)["runId"]
                for i in range(42)]
        with self.store.transaction() as db:
            db.execute("INSERT INTO bot_run_results VALUES(?,?,?)", (runs[-1], "C", '["private-proof"]'))
            db.execute("UPDATE bot_profiles SET spent=45 WHERE id='C'")
        request = {"schemaVersion":1,"stream":"bot/C","operation":"BotHistory","body":{}}
        view = dispatch(self.store, owner, request)
        self.assertEqual([row["run"] for row in view["runs"]], runs[-40:])
        self.assertEqual((view["runCount"],view["consumed"],view["budget"],view["remaining"]), (42,45,50,5))
        self.assertNotIn("private-proof", str(view))
        self.assertNotIn("evidence", view["runs"][-1])
        self.assertNotIn("evidence",self.bots.history(owner,"C")["runs"][-1])
        reader=Principal("owner",owner.grants | {"read@run/"+runs[-1]})
        self.assertEqual(self.bots.history(reader,"C")["runs"][-1]["evidence"], ["private-proof"])
        wrong=Principal("owner",owner.grants | {"read@run/"+runs[-2]})
        self.assertNotIn("private-proof",str(self.bots.history(wrong,"C")))
        with self.store.transaction() as db:
            db.execute("UPDATE bot_run_results SET bot='A' WHERE run=?",(runs[-1],))
        self.assertEqual(self.bots.history(reader,"C")["runs"][-1]["evidence"],[])
        newer = self.bots.wake(owner, "C", "newer-event", epoch=1, now=2, expires=10)["runId"]
        self.assertNotIn(newer, runs)
        older = dispatch(self.store, owner, {**request,"body":{"before":view["nextBefore"],"storeInstance":view["storeInstance"]}})
        self.assertEqual([row["run"] for row in older["runs"]], runs[:2])
        self.assertIsNone(older["nextBefore"])
        foreign = self.wake()["runId"]
        with self.assertRaisesRegex(Rejected, "^HISTORY_CURSOR_NOT_FOUND$"):
            dispatch(self.store, owner, {**request,"body":{"before":foreign,"storeInstance":view["storeInstance"]}})

        self.store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
        with self.assertRaisesRegex(Rejected, "^STORE_INSTANCE_CHANGED$"):
            dispatch(self.store,owner,{**request,"body":{"before":view["nextBefore"],
                                                       "storeInstance":view["storeInstance"]}})

    def test_bot_history_keeps_schedule_and_budget_in_one_committed_snapshot(self):
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
        self.addCleanup(db.close)
        scheduler = Automation(self.store)
        rule = Daily("UTC",12,0)
        plan = scheduler.plan_bot_schedule(self.owner,"A","daily",rule,now=0)
        scheduler.plan_bot_schedule(self.owner,"A","daily",rule,now=0,expected_plan=plan["plan"])
        original = Bots.history

        def read_then_update(bots, *args, **kwargs):
            result = original(bots,*args,**kwargs)
            with self.store.transaction() as writer:
                writer.execute("UPDATE bot_profiles SET budget=9 WHERE id='A'")
                writer.execute("UPDATE automation_triggers SET enabled=0,generation=2 WHERE id='daily'")
            return result

        request = {"schemaVersion":1,"stream":"bot/A","operation":"BotHistory","body":{}}
        with patch.object(Bots,"history",read_then_update):
            before = dispatch(self.store,self.owner,request)
        after = dispatch(self.store,self.owner,request)
        self.assertEqual((before["budget"], before["schedules"][0]["status"]), (2,"SCHEDULED"))
        self.assertEqual((after["budget"], after["schedules"][0]["status"]), (9,"PAUSED"))
        for report in (before,after):
            self.assertEqual(report["schedules"][0]["storeInstance"],report["storeInstance"])

    def test_pause_reports_existing_run_states_without_stopping_or_counting_a_neighbor(self):
        run_open = self.wake("open")["runId"]
        run_stop = self.wake("stopping")["runId"]
        other = self.bots.wake(self.owner, "B", "different-bot", epoch=1, now=1, expires=10)["runId"]
        lead = Principal("lead-" + run_stop, frozenset({"StopRun@run/" + run_stop}))
        self.bots.kernel.command(lead, run_stop, "StopRun",
                                 {"version": 1, "generation": 1, "key": "stop", "payload": {}})
        receipt = self.bots.set_enabled(self.owner, "A", False, expected_epoch=1)
        self.assertEqual([receipt[k] for k in ("state", "openRunCount", "stoppingRunCount", "unverifiedRunCount")],
                         ["PAUSED", 1, 1, 0])
        reopened = Bots(Store(self.path))
        history = reopened.history(self.owner, "A", panel_summary=True)
        self.assertFalse(history["enabled"])
        self.assertEqual({row["run"]: row["phase"] for row in history["runs"]},
                         {run_open: "OPEN", run_stop: "STOPPING"})
        self.assertNotIn(other, str(history))
        with self.assertRaisesRegex(Rejected, "BOT_PAUSED"):
            reopened.wake(self.owner, "A", "should-not-run", epoch=2, now=1, expires=10)
        self.assertEqual(reopened.history(self.owner, "B", panel_summary=True)["openRunCount"], 1)

    def test_message_cannot_inherit_sender_tool_or_cycle(self):
        link=self.bots.connect(self.owner, "A", "B")
        reverse=self.bots.connect(self.owner, "B", "A")
        source = self.wake()["runId"]
        sender = Principal("A", frozenset({"bot.wake@bot/B", "bot.send@bot/A", "read@run/"+source}))
        message = {"epoch":1,"now":1,"expires":10,"sender":"A","sender_epoch":1,"link_incarnation":link,"parent_run":source,"payload_ref":"fixture-ref"}
        with self.assertRaisesRegex(Rejected, "^POLICY_DENIED$"):
            self.bots.wake(sender, "B", "outside-policy", **message, requested_tools=["read"])
        with self.assertRaisesRegex(Rejected, "^CAUSE_CHAIN_MISMATCH$"):
            self.bots.wake(sender, "B", "wrong-chain", **message, ancestors=["other","A"])
        result = self.bots.wake(sender, "B", "message", **message)
        self.bots = Bots(Store(self.path))
        self.assertEqual(self.bots.wake(sender, "B", "message", **message), result)
        with self.assertRaisesRegex(Rejected, "^IDEMPOTENCY_CONFLICT$"):
            self.bots.wake(sender, "B", "message", **{**message,"payload_ref":"different"})
        run_b = result["runId"]
        replying = Principal("B", frozenset({"bot.wake@bot/A", "bot.send@bot/B", "read@run/"+run_b}))
        with self.assertRaisesRegex(Rejected, "^CAUSE_CHAIN_LIMIT$"):
            self.bots.wake(replying, "A", "reply", **{**message,"sender":"B","link_incarnation":reverse,"parent_run":run_b}, ancestors=["B"])
        self.assertEqual(self.bots.history(self.owner, "A")["consumed"], 1)
        self.assertEqual(self.bots.history(self.owner, "B")["consumed"], 1)
        result_row, = self.bots.history(self.owner, "B")["runs"]
        self.assertEqual(result_row["wakeOrigin"], "handoff")
        self.assertNotIn("parentRun", result_row)
        self.assertNotIn("fixture-ref", str(result_row))
        grant = Principal(self.owner.subject, self.owner.grants | {"read@run/"+source})
        self.assertEqual(self.bots.history(grant, "B")["runs"][0]["parentRun"], source)
        self.assertEqual(self.bots.history(self.owner, "A")["runs"][0]["wakeOrigin"], "local")

    def test_bot_message_requires_exact_parent_run_and_cannot_claim_other_bots_run(self):
        link=self.bots.connect(self.owner, "A", "B")
        source = self.bots.wake(self.owner, "B", "start", epoch=1, now=1, expires=10)["runId"]
        sender = Principal("A", frozenset({"bot.wake@bot/B", "bot.send@bot/A", "read@run/"+source}))
        controls = {"epoch":1,"now":1,"expires":10,"sender":"A","sender_epoch":1,"link_incarnation":link,"payload_ref":"fixture-ref"}
        with self.assertRaisesRegex(Rejected, "^MESSAGE_PROVENANCE_REQUIRED$"):
            self.bots.wake(sender, "B", "missing", **controls)
        with self.assertRaisesRegex(Rejected, "^MESSAGE_PARENT_UNAVAILABLE$"):
            self.bots.wake(sender, "B", "foreign", **controls, parent_run=source)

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

    def test_trigger_like_event_and_missing_legacy_lineage_are_not_automation_proof(self):
        local = self.wake("automation:synthetic")["runId"]
        legacy = self.wake("old")["runId"]
        with self.store.transaction() as db:
            db.execute("DELETE FROM bot_wake_causes WHERE run=?", (legacy,))
        rows = self.bots.history(self.owner, "A")["runs"]
        self.assertEqual([(row["run"],row["wakeOrigin"]) for row in rows], [(local,"local"),(legacy,"unknown")])

    def test_sender_generation_fences_pending_handoff_through_restart(self):
        link=self.bots.connect(self.owner,"A","B")
        parent=self.wake()["runId"]
        actor=Principal("A",frozenset({"bot.send@bot/A","bot.wake@bot/B","read@run/"+parent}))
        packet={"epoch":1,"now":1,"expires":10,"sender":"A","link_incarnation":link,"parent_run":parent,"payload_ref":"fixture-ref"}
        with self.assertRaisesRegex(Rejected,"^MESSAGE_PROVENANCE_REQUIRED$"):
            self.bots.wake(actor,"B","queued",**packet)
        self.bots.set_enabled(self.owner,"A",False,expected_epoch=1)
        self.bots=Bots(Store(self.path))
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.bots.wake(actor,"B","queued",**packet,sender_epoch=1)
        self.bots.set_enabled(self.owner,"A",True,expected_epoch=2)
        with self.assertRaisesRegex(Rejected,"^STALE_SENDER_GENERATION$"):
            self.bots.wake(actor,"B","queued",**packet,sender_epoch=1)
        self.assertEqual(self.bots.history(self.owner,"B")["consumed"],0)
        fresh=self.bots.wake(actor,"B","fresh",**packet,sender_epoch=3)
        self.assertEqual(self.bots.wake(actor,"B","fresh",**packet,sender_epoch=3),fresh)
        self.assertEqual(self.bots.history(self.owner,"B")["consumed"],1)

    def test_legacy_link_requires_explicit_owner_reissue(self):
        with self.store.transaction() as db:
            db.execute("DROP TABLE bot_links")
            db.execute("CREATE TABLE bot_links(sender TEXT, recipient TEXT, PRIMARY KEY(sender,recipient))")
            db.execute("INSERT INTO bot_links VALUES('A','B')")
        self.bots=Bots(Store(self.path))
        parent=self.wake()["runId"]
        actor=Principal("A",frozenset({"bot.send@bot/A","bot.wake@bot/B","read@run/"+parent}))
        packet={"epoch":1,"now":1,"expires":10,"sender":"A","sender_epoch":1,
                "parent_run":parent,"payload_ref":"fixture-ref"}
        with self.assertRaisesRegex(Rejected,"^STALE_BOT_LINK$"):
            self.bots.wake(actor,"B","old",**packet,link_incarnation="0"*32)
        self.assertEqual(self.bots.history(self.owner,"B")["consumed"],0)
        link=self.bots.connect(self.owner,"A","B")
        self.assertEqual(self.bots.connect(self.owner,"A","B"),link)
        self.bots.wake(actor,"B","fresh",**packet,link_incarnation=link)
        self.assertEqual(self.bots.history(self.owner,"B")["consumed"],1)

    def test_owner_budget_edit_fences_pending_wakes_and_never_refunds_spent(self):
        op=Principal(self.owner.subject,self.owner.grants | {"bot.budget@bot/A"})
        foreign=Principal("other",op.grants)
        first=self.wake()
        with self.store.read_snapshot() as db:
            instance = self.store.instance(db)
        request={"schemaVersion":1,"operation":"BotSetBudget","stream":"bot/A",
                 "body":{"epoch":1,"budget":0,"storeInstance":instance}}
        for actor in (self.owner,foreign):
            with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
                dispatch(self.store,actor,request)
        self.assertEqual(dispatch(self.store,op,request),
                         {"botId":"A","epoch":2,"budget":0,"consumed":1,"remaining":0,"storeInstance":instance})
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            self.wake("next")
        with self.assertRaisesRegex(Rejected,"^BUDGET_EXHAUSTED$"):
            self.wake("next",epoch=2)
        self.assertEqual(self.wake(),first)  # exact old receipt, no new debit
        self.bots=Bots(Store(self.path))
        self.assertEqual(self.bots.set_budget(op,"A",1,expected_epoch=2)["remaining"],0)
        self.assertEqual(self.bots.set_budget(op,"A",2,expected_epoch=3)["remaining"],1)
        self.assertEqual(self.bots.set_budget(op,"A",2,expected_epoch=4)["epoch"],4)
        self.assertEqual(self.bots.create(self.owner,"A","Local fixture A",tools=["read"],budget=2)["epoch"],1)
        self.assertEqual(self.bots.history(self.owner,"A")["epoch"],4)
        self.wake("next",epoch=4)
        self.assertEqual(self.bots.history(self.owner,"A")["consumed"],2)
        with self.store.transaction() as db:
            actual=[tuple(row) for row in db.execute(
                "SELECT epoch,prior,current,spent FROM bot_budget_changes WHERE bot='A' ORDER BY epoch")]
        self.assertEqual(actual,[(2,2,0,1),(3,0,1,1),(4,1,2,1)])

    def test_two_budget_edits_cannot_overwrite_each_other_at_the_same_epoch(self):
        op=Principal(self.owner.subject,frozenset({"bot.budget@bot/A"}))

        def edit(budget):
            try:
                return Bots(Store(self.path)).set_budget(op,"A",budget,expected_epoch=1)
            except Rejected as exc:
                return str(exc)

        with ThreadPoolExecutor(2) as pool:
            replies=list(pool.map(edit,(3,4)))
        self.assertEqual(replies.count("STALE_GENERATION"),1)
        winner=next(item for item in replies if isinstance(item,dict))
        self.assertEqual(winner["epoch"],2)
        self.assertEqual(self.bots.history(self.owner,"A")["budget"],winner["budget"])
