"""Run the staged scheduler with a synthetic clock and verify the durable ledger."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dreaming_slp.automation import Automation, Daily
from dreaming_slp.bots import Bots
from dreaming_slp.store import Principal, Store
from scripts.stage_orca import stage


def epoch(value):
    return int(datetime.fromisoformat(value).timestamp())


class PackagedScheduleTimelineTests(unittest.TestCase):
    def test_packaged_bot_history_reads_committed_schedule_without_writer_lock(self):
        with tempfile.TemporaryDirectory(prefix="Lịch đọc ") as folder:
            root = Path(folder).resolve()
            data, plugin = root / "Dữ liệu", root / "Gói thử"
            data.mkdir()
            stage(plugin,data,Path(sys.executable))
            db_path = data / "dreaming-slp.sqlite"
            command = [sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.bridge",
                       "--data",str(data),"--subject","human","--grant","bot.read@bot/A"]
            request = {"schemaVersion":1,"stream":"bot/A","operation":"BotHistory","body":{}}

            def history():
                done = subprocess.run(command,cwd=plugin/"runtime",input=json.dumps(request).encode(),
                                      capture_output=True,timeout=7,check=True)
                self.assertEqual(done.stderr,b"")
                return json.loads(done.stdout)

            self.assertEqual(history(),{"ok":False,"error":"BOT_STORE_UNAVAILABLE"})
            self.assertFalse(db_path.exists())
            store = Store(db_path)
            owner = Principal("human",frozenset({"bot.manage@bot/A"}))
            Bots(store).create(owner,"A","synthetic",budget=2)
            self.assertEqual(history()["result"]["schedules"],[])
            with store.read_snapshot() as db:
                self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='automation_triggers'").fetchone())

            schedule = Automation(store)
            rule = Daily("UTC",12,0)
            plan = schedule.plan_bot_schedule(owner,"A","daily",rule,now=0)
            schedule.plan_bot_schedule(owner,"A","daily",rule,now=0,expected_plan=plan["plan"])
            with store.transaction() as db:
                db.execute("UPDATE bot_profiles SET budget=9 WHERE id='A'")
                db.execute("UPDATE automation_triggers SET enabled=0,generation=2 WHERE id='daily'")
                old = history()["result"]
                self.assertEqual((old["budget"],old["schedules"][0]["status"]),(2,"SCHEDULED"))
            new = history()["result"]
            self.assertEqual((new["budget"],new["schedules"][0]["status"]),(9,"PAUSED"))
            with store.transaction() as db:
                db.execute("DROP TABLE automation_sweeps")
            self.assertEqual(history(),{"ok":False,"error":"SCHEDULE_STORE_UNAVAILABLE"})
            with store.read_snapshot() as db:
                self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='automation_sweeps'").fetchone())

    def test_packaged_due_preview_matches_collector_without_writing_or_bootstrapping(self):
        with tempfile.TemporaryDirectory(prefix="Lịch dự kiến ") as folder:
            root=Path(folder).resolve()
            data,plugin=root/"Dữ liệu",root/"Gói thử"
            data.mkdir()
            stage(plugin,data,Path(sys.executable))
            db_path=data/"dreaming-slp.sqlite"
            script=plugin/"runtime"/"scripts"/"run_local_schedule.py"
            noon=12*3600
            as_of=2*86400+noon
            prior=[noon,noon+86400,as_of]
            def cli(trigger,bot="fixture",action="due",code=0):
                process=subprocess.run([sys.executable,"-B","-E","-s","-X","utf8",str(script),
                    "--data",str(data),"--trigger",trigger,"--bot",bot,"--at",str(as_of),action],
                    capture_output=True,timeout=15)
                self.assertEqual(process.returncode,code,process.stderr)
                self.assertEqual(process.stderr,b"")
                return json.loads(process.stdout)

            self.assertEqual(cli("hourly",code=2),{"ok":False,"error":"SCHEDULE_STORE_UNAVAILABLE"})
            self.assertFalse(db_path.exists())
            store=Store(db_path)
            actor=Principal("human",frozenset({"bot.manage@bot/fixture"}))
            Bots(store).create(actor,"fixture","synthetic fixture")
            self.assertEqual(cli("hourly",action="status",code=2),
                             {"ok":False,"error":"SCHEDULE_STORE_UNAVAILABLE"})
            with store.read_snapshot() as db:
                self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='automation_triggers'").fetchone())
            schedules=Automation(store)
            for missed, expected in (("coalesce",prior[-1:]),("catch-up",prior[-2:]),("skip",prior[-1:])):
                with self.subTest(missed=missed):
                    blueprint=Daily("UTC",12,0,missed,catch_up_limit=2)
                    plan=schedules.plan_bot_schedule(actor,"fixture",missed,blueprint,now=0)
                    schedules.plan_bot_schedule(actor,"fixture",missed,blueprint,now=0,expected_plan=plan["plan"])
                    with store.transaction() as writer:
                        # This uncommitted change is not part of the preview.
                        writer.execute("UPDATE automation_triggers SET cursor=? WHERE id=?",(as_of,missed))
                        read=cli(missed)["result"]
                        self.assertEqual(cli(missed,action="status")["result"]["cursor"],0)
                        self.assertEqual((read["mode"],read["status"],read["asOf"]),
                                         ("COLLECTION_PREVIEW_ONLY","DUE",as_of))
                        self.assertEqual([tick["instant"] for tick in read["selected"]],expected)
                        self.assertEqual(read["latestSkipped"],[tick for tick in prior if tick not in expected])
                        self.assertEqual(writer.execute("SELECT COUNT(*) FROM bot_wakes").fetchone()[0],0)
                        self.assertEqual(writer.execute("SELECT COUNT(*) FROM automation_occurrences WHERE trigger_id=?",
                                                        (missed,)).fetchone()[0],0)
                        writer.execute("UPDATE automation_triggers SET cursor=0 WHERE id=?",(missed,))
                    self.assertEqual(cli(missed,"another",code=2),{"ok":False,"error":"SCHEDULE_TARGET_MISMATCH"})
                    collector=Principal("fixture-host",frozenset({"collect@trigger/"+missed}))
                    collected=schedules.collect_due(collector,missed,now=as_of)
                    self.assertEqual([tick["instant"] for tick in collected["occurrences"]],expected)
                    self.assertEqual(len(collected["skipped"]),read["skippedCount"])
                    self.assertEqual(cli(missed)["result"]["status"],"NO_COLLECTION")
            schedules.set_bot_schedule_enabled(actor,"fixture","coalesce",False,now=as_of,expected_generation=1)
            self.assertEqual(cli("coalesce")["result"]["status"],"PAUSED")

    def test_saved_timeline_matches_preview_and_creates_no_duplicate_runs(self):
        try:
            for zone in ("America/New_York", "Asia/Ho_Chi_Minh"):
                ZoneInfo(zone)
        except ZoneInfoNotFoundError:
            self.skipTest("IANA timezone data unavailable")

        cases = [
            ("spring", "America/New_York", 2, 30, "2026-03-07T00:00:00+00:00",
             ("2026-03-07T02:30:00-05:00", "2026-03-09T02:30:00-04:00"),
             ("2026-03-08T07:30:00+00:00",)),
            ("fall", "America/New_York", 1, 30, "2026-10-31T00:00:00+00:00",
             ("2026-10-31T01:30:00-04:00", "2026-11-01T01:30:00-04:00"),
             ("2026-11-01T06:30:00+00:00",)),
            ("vietnam", "Asia/Ho_Chi_Minh", 7, 0, "2026-03-07T00:00:00+00:00",
             ("2026-03-08T07:00:00+07:00", "2026-03-09T07:00:00+07:00"), ()),
        ]
        with tempfile.TemporaryDirectory(prefix="Lịch thử ") as folder:
            root = Path(folder).resolve()
            plugin, data = root / "Gói thử", root / "state"
            data.mkdir()
            stage(plugin, data, Path(sys.executable))
            script = plugin / "runtime" / "scripts" / "run_local_schedule.py"
            store = Store(data / "dreaming-slp.sqlite")
            for bot, zone, hour, minute, start, expected, denied in cases:
                with self.subTest(calendar=bot):
                    trigger = "timeline." + bot
                    owner = Principal("human", frozenset({"bot.manage@bot/" + bot}))
                    Bots(store).create(owner, bot, "synthetic schedule timeline", budget=2)

                    def cli(at, *args):
                        process = subprocess.run(
                            [sys.executable, "-B", "-E", "-s", "-X", "utf8", str(script),
                             "--data", str(data), "--trigger", trigger, "--bot", bot,
                             "--at", str(at), *args],
                            capture_output=True, timeout=15,
                        )
                        self.assertEqual((process.returncode, process.stderr), (0, b""))
                        report = json.loads(process.stdout)
                        self.assertTrue(report["ok"])
                        return report["result"]

                    rule = ("--timezone", zone, "--hour", str(hour), "--minute", str(minute))
                    points = [{"instant": epoch(value), "local": value} for value in expected]
                    self.assertEqual(cli(epoch(start), "preview", *rule, "--count", "2")["next"], points)
                    self.assertEqual(cli(epoch(start), "daily", *rule)["next"][:2], points)
                    instants = {point["instant"] for point in points}
                    run_ids = set()
                    for at in sorted(instants | {epoch(value) for value in denied}):
                        receipts = cli(at, "tick")["receipts"]
                        self.assertEqual([receipt["status"] for receipt in receipts], ["woken"] if at in instants else [])
                        run_ids.update(receipt["runId"] for receipt in receipts)
                        self.assertEqual(cli(at, "tick")["receipts"], [])

                    self.assertEqual(len(run_ids), 2)
                    with store.read_snapshot() as db:
                        rows = db.execute(
                            "SELECT instant,intended_local,run_id FROM automation_occurrences "
                            "WHERE trigger_id=? ORDER BY instant", (trigger,),
                        ).fetchall()
                        self.assertEqual([(r["instant"], r["intended_local"]) for r in rows],
                                         [(p["instant"], p["local"]) for p in points])
                        self.assertEqual({r["run_id"] for r in rows}, run_ids)
                        self.assertEqual({r["run"] for r in db.execute(
                            "SELECT run FROM bot_wakes WHERE bot=?", (bot,))}, run_ids)

            with store.read_snapshot() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM bot_wakes").fetchone()[0], 6)
                self.assertEqual(db.execute("SELECT count(*) FROM aggregates WHERE stream LIKE 'run/%'").fetchone()[0], 6)

    def test_two_packaged_scheduler_processes_share_one_due_occurrence(self):
        with tempfile.TemporaryDirectory(prefix="Lịch đồng thời ") as folder:
            root = Path(folder).resolve()
            data = root / "Dữ liệu"
            data.mkdir()
            package = root / "Gói thử"
            stage(package,data,Path(sys.executable))
            store = Store(data/"dreaming-slp.sqlite")
            bots = Bots(store)
            owner = Principal("human",frozenset({"bot.manage@bot/target","bot.read@bot/target",
                                                 "bot.manage@bot/neighbor","bot.read@bot/neighbor"}))
            for bot in ("target","neighbor"):
                bots.create(owner,bot,"Synthetic scheduled Bot",budget=2)
            automation = Automation(store)
            for bot in ("target","neighbor"):
                trigger = "daily-" + bot
                rule = Daily("UTC",12,0)
                plan = automation.plan_bot_schedule(owner,bot,trigger,rule,now=0)
                automation.plan_bot_schedule(owner,bot,trigger,rule,now=0,expected_plan=plan["plan"])
            instant = str(12*3600)
            script = package/"runtime"/"scripts"/"run_local_schedule.py"
            cmd = [sys.executable,"-B","-E","-s","-X","utf8",str(script),"--data",str(data),
                   "--trigger","daily-target","--bot","target","--at",instant,"tick"]
            gate = Barrier(2)

            def tick(peer):
                if peer is not None:
                    gate.wait(timeout=5)
                result = subprocess.run(cmd,cwd=root,capture_output=True,timeout=20)
                self.assertEqual((result.returncode,result.stderr),(0,b""))
                result = json.loads(result.stdout)
                self.assertTrue(result["ok"])
                return result["result"]

            with ThreadPoolExecutor(max_workers=2) as pool:
                first, second = pool.map(tick,range(2))
            self.assertEqual(first["collected"]+second["collected"],1)
            receipt, = first["receipts"]+second["receipts"]
            self.assertEqual(receipt["status"],"woken")
            self.assertEqual(tick(None),{"triggerId":"daily-target","collected":0,"receipts":[]})
            with store.read_snapshot() as db:
                traces = [tuple(row) for row in db.execute(
                    "SELECT trigger_id,instant,state,run_id FROM automation_occurrences")]
                self.assertEqual(traces,[("daily-target",int(instant),"woken",receipt["runId"])])
                self.assertEqual(db.execute("SELECT count(*) FROM bot_wakes").fetchone()[0],1)
                self.assertEqual(db.execute("SELECT count(*) FROM aggregates").fetchone()[0],1)
            self.assertEqual(bots.history(owner,"target")["consumed"],1)
            self.assertEqual(bots.history(owner,"neighbor")["runs"],[])
