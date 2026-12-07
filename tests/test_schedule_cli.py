from datetime import datetime, timezone
from hashlib import sha256
import hmac
from pathlib import Path
import json
import subprocess
from queue import Queue
from threading import Thread
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dreaming_slp.bots import Bots
from dreaming_slp.automation import Automation, Daily, OwnedTarget
from dreaming_slp.store import Principal, Rejected, Store
from dreaming_slp.runtime import LocalRuntime
from scripts.stage_orca import stage
from scripts import run_local_schedule as schedule_cli


class ScheduleCLITest(unittest.TestCase):
    def test_scheduler_refuses_invalid_database_file_set_before_opening_store(self):
        with tempfile.TemporaryDirectory(prefix="Lịch thử ") as folder:
            root = Path(folder).resolve()
            data = root / "state"
            data.mkdir()
            db = data / "dreaming-slp.sqlite"
            with patch.object(schedule_cli, "Store") as open_store:
                with self.assertRaises(schedule_cli.UnsafeSQLiteFiles):
                    schedule_cli.pin_runtime(db)
                open_store.assert_not_called()
                db.touch()
                sidecar = db.with_name(db.name + "-journal")
                sidecar.mkdir()
                with self.assertRaises(schedule_cli.UnsafeSQLiteFiles):
                    schedule_cli.pin_runtime(db)
                open_store.assert_not_called()

            stage_path = root / "Gói thử"
            stage(stage_path, data, Path(sys.executable))
            command = [sys.executable, "-B", "-E", "-s", "-X", "utf8",
                       str(stage_path / "runtime" / "scripts" / "run_local_schedule.py"),
                       "--data", str(data), "watch", "--target", "test.daily", "fixture", "--cycles", "1"]
            result = subprocess.run(command, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stdout), {"ok":False,"error":"SCHEDULE_STORE_UNAVAILABLE"})
            self.assertEqual(result.stderr, b"")
            self.assertEqual(db.read_bytes(), b"")
            self.assertEqual(list(sidecar.iterdir()), [])

    def test_staged_preview_uses_selected_timezone_without_falling_back_to_utc(self):
        with tempfile.TemporaryDirectory(prefix="Lịch xem trước ") as folder:
            root = Path(folder).resolve()
            data = root / "state"
            data.mkdir()
            staged = root / "Gói kiểm thử"
            stage(staged, data, Path(sys.executable))
            script = staged / "runtime" / "scripts" / "run_local_schedule.py"
            anchor = int(datetime(2026, 3, 7, tzinfo=timezone.utc).timestamp())
            def preview(zone, hour, minute):
                result = subprocess.run(
                    [sys.executable, "-B", "-E", "-s", "-X", "utf8", str(script), "--at", str(anchor),
                     "preview", "--timezone", zone, "--hour", str(hour), "--minute", str(minute), "--count", "2"],
                    capture_output=True, timeout=10,
                )
                self.assertEqual(result.stderr, b"")
                return result.returncode, json.loads(result.stdout)

            cases = [
                ("UTC", 7, 0, ["2026-03-07T07:00:00+00:00", "2026-03-08T07:00:00+00:00"]),
                ("Asia/Ho_Chi_Minh", 7, 0, ["2026-03-08T07:00:00+07:00", "2026-03-09T07:00:00+07:00"]),
                ("America/New_York", 2, 30, ["2026-03-07T02:30:00-05:00", "2026-03-09T02:30:00-04:00"]),
            ]
            for zone, hour, minute, expected in cases:
                with self.subTest(timezone=zone):
                    if zone != "UTC":
                        try:
                            ZoneInfo(zone)
                        except ZoneInfoNotFoundError:
                            self.assertEqual(preview(zone, hour, minute), (2, {"ok":False,"error":"TIMEZONE_UNAVAILABLE"}))
                            continue
                    code, response = preview(zone, hour, minute)
                    self.assertEqual(code, 0)
                    self.assertTrue(response["ok"])
                    self.assertEqual(response["result"]["timezone"], zone)
                    rows = response["result"]["next"]
                    self.assertEqual([r["local"] for r in rows], expected)
                    self.assertEqual([r["instant"] for r in rows], [
                        int(datetime.fromisoformat(value).timestamp()) for value in expected
                    ])
            self.assertEqual(preview("Invalid/DreamingSLP-Test", 7, 0), (2, {"ok":False,"error":"TIMEZONE_UNAVAILABLE"}))
            self.assertEqual(list(data.iterdir()), [])

    def test_batch_exact_targets_isolate_failure_and_do_not_duplicate_wakes(self):
        with tempfile.TemporaryDirectory() as folder:
            data=Path(folder).absolute()
            store=Store(data/"dreaming-slp.sqlite")
            registry=Bots(store)
            automation=Automation(store)
            start=int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp())
            for bot,key in (("A","fixture.a"),("B","fixture:b"),("C","foreign")):
                subject="human" if bot!="C" else "other"
                owner=Principal(subject,frozenset({"bot.manage@bot/"+bot}))
                registry.create(owner,bot,"local fixture",budget=2)
                rule=Daily("UTC",12,0)
                preview=automation.plan_bot_schedule(owner,bot,key,rule,now=start)
                automation.plan_bot_schedule(owner,bot,key,rule,now=start,expected_plan=preview["plan"])
            point=start+12*3600
            entry=[sys.executable,"scripts/run_local_schedule.py","--data",str(data),"--at",str(point),"tick-many"]
            def run(*args,code):
                completed=subprocess.run([*entry,*args],capture_output=True,timeout=10)
                self.assertEqual(completed.returncode,code,completed.stderr)
                return json.loads(completed.stdout)
            report=run("--target","fixture.a","B","--target","foreign","C","--target","fixture:b","B",code=2)
            wrong,foreign,good=report["result"]["targets"]
            self.assertEqual(wrong["error"],"SCHEDULE_TARGET_MISMATCH")
            self.assertEqual(foreign["error"],"SCOPE_DENIED")
            self.assertEqual(good["statuses"],["woken"])
            self.assertEqual(len(good["runIds"]),1)
            self.assertEqual(run("--target","fixture.a","A","--target","fixture.a","B",code=2)["error"],"DUPLICATE_TARGET")
            report=run("--target","fixture.a","A","--target","fixture:b","B",code=0)
            a,b=report["result"]["targets"]
            self.assertEqual(a["statuses"],["woken"])
            self.assertEqual(b["runIds"],[])
            with store.transaction() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM bot_wakes").fetchone()[0],2)
                self.assertEqual(db.execute("SELECT cursor FROM automation_triggers WHERE id='foreign'").fetchone()[0],start)

    def test_foreground_worker_restart_reports_local_catchup_once(self):
        with tempfile.TemporaryDirectory(prefix="Lịch thử ") as folder:
            data = Path(folder).absolute()
            store = Store(data/"dreaming-slp.sqlite")
            automation = Automation(store)
            owner = Principal("human",frozenset({"bot.manage@bot/fixture"}))
            Bots(store).create(owner,"fixture","private objective",budget=2)
            start = int(time.time()) - 2 * 86400
            rule = Daily("UTC",12,0,"coalesce")
            preview = automation.plan_bot_schedule(owner,"fixture","private-trigger",rule,now=start)
            automation.plan_bot_schedule(owner,"fixture","private-trigger",rule,now=start,expected_plan=preview["plan"])
            stage_path = data / "Staged mặt"
            private_data = data / "Private state"
            private_data.mkdir()
            # The production package keeps owner state outside the plugin.
            (data/"dreaming-slp.sqlite").rename(private_data/"dreaming-slp.sqlite")
            store = Store(private_data/"dreaming-slp.sqlite")
            stage(stage_path, private_data, Path(sys.executable))
            entry = [sys.executable,"-B","-E","-s","-X","utf8",
                     str(stage_path/"runtime"/"scripts"/"run_local_schedule.py"),"--data",str(private_data),
                     "watch","--target","private-trigger","fixture","--interval","1"]
            def watch(cycles):
                result = subprocess.run([*entry,"--cycles",str(cycles)],check=True,capture_output=True,timeout=10)
                self.assertNotIn(b"private",result.stdout)
                self.assertNotIn(b"runIds",result.stdout)
                return [json.loads(line) for line in result.stdout.splitlines()]
            first = watch(2)
            self.assertEqual([row["cycle"] for row in first],[1,2])
            self.assertEqual([r["result"]["targets"][0]["wokenCount"] for r in first],[1,0])
            restarted = watch(1)
            self.assertEqual(restarted[0]["result"]["targets"][0]["wokenCount"],0)
            split = entry.index("watch")
            denied = subprocess.run([*entry[:split],"--at",str(start),*entry[split:],"--cycles","1"],
                                    capture_output=True,timeout=10)
            self.assertEqual(json.loads(denied.stdout),{"ok":False,"error":"VALIDATION"})
            self.assertEqual(denied.returncode,2)
            with store.transaction() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM bot_wakes").fetchone()[0],1)
                self.assertEqual(db.execute("SELECT count(*) FROM aggregates WHERE stream LIKE 'run/%'").fetchone()[0],1)

    def test_foreground_worker_stops_on_restored_identity_and_requires_fresh_start(self):
        with tempfile.TemporaryDirectory(prefix="Khôi phục lịch ") as folder:
            data = Path(folder).resolve()
            store = Store(data/"dreaming-slp.sqlite")
            automation = Automation(store)
            owner = Principal("human",frozenset({"bot.manage@bot/fixture"}))
            Bots(store).create(owner,"fixture","private objective",budget=2)
            start = int(time.time())-2*86400
            rule = Daily("UTC",12,0,"coalesce")
            plan = automation.plan_bot_schedule(owner,"fixture","fixture.daily",rule,now=start)
            automation.plan_bot_schedule(owner,"fixture","fixture.daily",rule,now=start,expected_plan=plan["plan"])
            entry = [sys.executable,"scripts/run_local_schedule.py","--data",str(data),"watch",
                     "--target","fixture.daily","fixture","--interval","2"]
            proc = subprocess.Popen([*entry,"--cycles","3"],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            try:
                output = Queue()
                reader = Thread(target=lambda: [output.put(line) for line in proc.stdout],daemon=True)
                reader.start()
                first = json.loads(output.get(timeout=8))
                self.assertEqual(first["cycle"],1)
                self.assertEqual(first["result"]["targets"][0]["wokenCount"],1)
                store.rotate_restored_instance(Principal("fixture",frozenset({"checkpoint.restore@system"})))
                self.assertEqual(proc.wait(timeout=8),2)
                reader.join(timeout=2)
                self.assertEqual(json.loads(output.get_nowait()),{"ok":False,"error":"STORE_INSTANCE_CHANGED"})
                self.assertTrue(output.empty())
                self.assertEqual(proc.stderr.read(),"")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
                proc.stdout.close()
                proc.stderr.close()
            restarted = subprocess.run([*entry,"--cycles","1"],check=True,capture_output=True,timeout=10)
            self.assertEqual(json.loads(restarted.stdout)["result"]["targets"][0]["wokenCount"],0)
            with store.transaction() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM bot_wakes").fetchone()[0],1)

    def test_owned_target_is_rechecked_before_cursor_claim_and_wake_mutations(self):
        with tempfile.TemporaryDirectory() as folder:
            runtime = LocalRuntime(Path(folder)/"dreaming-slp.sqlite")
            automation = runtime.automation
            owner = Principal("human",frozenset({"bot.manage@bot/A","bot.manage@bot/B"}))
            worker = Principal("fixture-worker",frozenset({
                "collect@trigger/timer","claim@trigger/timer","dispatch@trigger/timer",
                "wake@bot/A","bot.wake@bot/A","wake@bot/B","bot.wake@bot/B"}))
            start = int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp())
            for bot in ("A","B"):
                runtime.bots.create(owner,bot,"fixture",budget=2)
            rule=Daily("UTC",12,0)
            plan=automation.plan_bot_schedule(owner,"A","timer",rule,now=start)
            automation.plan_bot_schedule(owner,"A","timer",rule,now=start,expected_plan=plan["plan"])
            now=plan["ticks"][0]["instant"]
            expected=OwnedTarget("human","A","schedule",1)
            with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
                runtime.tick(worker,"timer",now=now,expected_target=OwnedTarget("human","A","schedule",2))
            with runtime.store.transaction() as db:
                self.assertEqual(db.execute("SELECT cursor FROM automation_triggers WHERE id='timer'").fetchone()[0],start)
                db.execute("UPDATE automation_triggers SET target_bot='B' WHERE id='timer'")
            with self.assertRaisesRegex(Rejected,"^SCHEDULE_TARGET_MISMATCH$"):
                runtime.tick(worker,"timer",now=now,expected_target=expected)
            with runtime.store.transaction() as db:
                self.assertEqual(db.execute("SELECT cursor FROM automation_triggers WHERE id='timer'").fetchone()[0],start)
                db.execute("UPDATE automation_triggers SET target_bot='A' WHERE id='timer'")
            automation.collect_due(worker,"timer",now=now,expected_target=expected)
            with runtime.store.transaction() as db:
                db.execute("UPDATE bot_profiles SET owner='other' WHERE id='A'")
            with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
                automation.claim(worker,"timer",now=now,expected_target=expected)
            with runtime.store.transaction() as db:
                self.assertEqual(db.execute("SELECT state FROM automation_occurrences").fetchone()[0],"pending")
                db.execute("UPDATE bot_profiles SET owner='human' WHERE id='A'")
            claim=automation.claim(worker,"timer",now=now,expected_target=expected)
            with runtime.store.transaction() as db:
                db.execute("UPDATE automation_triggers SET target_bot='B' WHERE id='timer'")
            with self.assertRaisesRegex(Rejected,"^SCHEDULE_TARGET_MISMATCH$"):
                runtime.deliver_wake(worker,claim,now=now,expected_target=expected)
            with runtime.store.transaction() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM bot_wakes").fetchone()[0],0)
                self.assertEqual(db.execute("SELECT state FROM automation_occurrences").fetchone()[0],"claimed")
                db.execute("UPDATE automation_triggers SET target_bot='A' WHERE id='timer'")
            receipt=runtime.deliver_wake(worker,claim,now=now,expected_target=expected)
            self.assertEqual(receipt["status"],"woken")
            self.assertEqual(runtime.deliver_wake(worker,claim,now=now,expected_target=expected),receipt)

    def test_toggle_rechecks_store_and_exact_bot_after_owner_lookup(self):
        for change, error in (("restore", "STORE_INSTANCE_CHANGED"), ("retarget", "SCOPE_DENIED")):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as folder:
                path = Path(folder).resolve() / "dreaming-slp.sqlite"
                live = LocalRuntime(path)
                owner = Principal("human",frozenset({"bot.manage@bot/A","bot.manage@bot/B"}))
                for bot in ("A","B"):
                    live.bots.create(owner,bot,"fixture",budget=2)
                start = int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp())
                rule = Daily("UTC",12,0)
                plan = live.automation.plan_bot_schedule(owner,"A","timer",rule,now=start)
                live.automation.plan_bot_schedule(owner,"A","timer",rule,now=start,expected_plan=plan["plan"])
                pinned = schedule_cli.pin_runtime(path)
                lookup = schedule_cli.exact_trigger

                def change_after_lookup(*args, **kwargs):
                    found = lookup(*args, **kwargs)
                    if change == "restore":
                        admin = Principal("fixture",frozenset({"checkpoint.restore@system"}))
                        live.store.rotate_restored_instance(admin)
                    else:
                        with live.store.transaction() as db:
                            db.execute("UPDATE automation_triggers SET target_bot='B' WHERE id='timer'")
                    return found

                with patch.object(schedule_cli,"exact_trigger",side_effect=change_after_lookup):
                    with self.assertRaisesRegex(Rejected,f"^{error}$"):
                        schedule_cli.toggle_exact(pinned.automation,"timer","A",False,now=start+1,generation=1)
                with live.store.read_snapshot() as db:
                    row = db.execute("SELECT enabled,generation,cursor FROM automation_triggers").fetchone()
                    self.assertEqual(tuple(row),(1,1,start))
                    self.assertEqual(db.execute("SELECT count(*) FROM automation_state_changes WHERE generation>1").fetchone()[0],0)
                fresh = schedule_cli.pin_runtime(path)
                bot = "A" if change == "restore" else "B"
                self.assertEqual(schedule_cli.toggle_exact(fresh.automation,"timer",bot,False,
                                                          now=start+1,generation=1)["generation"],2)

    def test_staged_webhook_drain_needs_no_secret_and_keeps_receipt_private(self):
        with tempfile.TemporaryDirectory(prefix="Lịch thử ") as folder:
            root = Path(folder).absolute()
            data, plugin = root/"Local data", root/"Staged thử"
            data.mkdir()
            secret = b"synthetic fixture signing secret"
            app = LocalRuntime(data/"dreaming-slp.sqlite",resolve_webhook_secret=lambda _: secret)
            now = int(time.time())
            trigger, bot = "private-hook", "private-bot"
            owner = Principal("human",frozenset({"bot.manage@bot/"+bot,"wake@bot/"+bot,"manage@trigger/"+trigger}))
            app.bots.create(owner,bot,"private objective",budget=2)
            app.automation.save_webhook(owner,trigger,bot,"fixture","private-secret-ref",now=now)
            ingress = Principal("ingress",frozenset({"ingress@trigger/"+trigger}))
            body = b'{"id":"private-event","type":"fixture","version":1}'
            message = f"dreaming-slp-webhook-v1\n{trigger}\n{now}\n".encode() + body
            signature = "v1="+hmac.new(secret,message,sha256).hexdigest()
            self.assertEqual(app.automation.receive_webhook(ingress,trigger,body,signed_at=now,
                             signature=signature,now=now)["status"],"pending")
            stage(plugin,data,Path(sys.executable))
            entry = [sys.executable,"-B","-E","-s","-X","utf8",
                     str(plugin/"runtime"/"scripts"/"run_local_schedule.py"),"--data",str(data),"--trigger",trigger]
            def drain(bot, *, code=0, options=()):
                result = subprocess.run([*entry,"--bot",bot,*options,"drain-webhook"],
                                        capture_output=True,timeout=10)
                self.assertEqual(result.returncode,code,result.stderr)
                self.assertNotIn(b"private-",result.stdout)
                self.assertNotIn(b"runId",result.stdout)
                self.assertNotIn(b"wakeId",result.stdout)
                return json.loads(result.stdout)
            self.assertEqual(drain("other",code=2)["error"],"WEBHOOK_TARGET_MISMATCH")
            self.assertEqual(drain(bot,code=2,options=("--at",str(now)))["error"],"VALIDATION")
            self.assertEqual(drain(bot)["result"],{"processed":1,"statuses":{"woken":1}})
            self.assertEqual(drain(bot)["result"],{"processed":0,"statuses":{}})
            with app.store.transaction() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM bot_wakes").fetchone()[0],1)
                self.assertEqual(conn.execute("SELECT spent FROM bot_profiles WHERE id=?",(bot,)).fetchone()[0],1)

    def test_clean_process_schedule_and_tick_use_same_persistent_bot(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = Path(tmp.name).absolute()
        owner = Principal("human",frozenset({"bot.manage@bot/fixture","bot.read@bot/fixture"}))
        store = Store(data/"dreaming-slp.sqlite")
        Bots(store).create(owner,"fixture","local coding objective",budget=1)
        start = int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp())
        def cli(at,*args):
            result = subprocess.run([sys.executable,"scripts/run_local_schedule.py","--data",str(data),
                                    "--trigger","daily","--bot","fixture","--at",str(at),*args],
                                    check=True,capture_output=True,timeout=10)
            return json.loads(result.stdout)["result"]
        next_tick = cli(start,"daily","--hour","12")["next"][0]["instant"]
        first = cli(next_tick,"tick")
        second = cli(next_tick,"tick")
        self.assertEqual(len(first["receipts"]),1)
        self.assertEqual(second["receipts"],[])
        run_id = first["receipts"][0]["runId"]
        self.assertEqual(Bots(store).history(owner,"fixture")["runs"][0]["run"],run_id)

    def test_preview_does_not_touch_data_and_matches_saved_tick(self):
        with tempfile.TemporaryDirectory() as folder:
            data=Path(folder).absolute()
            start=int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp())
            entry=[sys.executable,"scripts/run_local_schedule.py","--data",str(data),"--at",str(start)]
            preview=subprocess.run([*entry,"preview","--hour","12","--count","1"],check=True,capture_output=True,timeout=10)
            self.assertEqual(list(data.iterdir()),[])
            owner=Principal("human",frozenset({"bot.manage@bot/fixture"}))
            Bots(Store(data/"dreaming-slp.sqlite")).create(owner,"fixture","objective",budget=1)
            save=subprocess.run([*entry,"--trigger","schedule","--bot","fixture","daily","--hour","12"],
                                check=True,capture_output=True,timeout=10)
            self.assertEqual(json.loads(preview.stdout)["result"]["next"][0],
                             json.loads(save.stdout)["result"]["next"][0])

    def test_wrong_bot_does_not_advance_cursor_and_stale_toggle_cannot_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            data=Path(folder).absolute()
            owner=Principal("human",frozenset({"bot.manage@bot/fixture","bot.read@bot/fixture"}))
            store=Store(data/"dreaming-slp.sqlite")
            Bots(store).create(owner,"fixture","objective",budget=1)
            start=int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp())

            def cli(at,*args,bot="fixture",code=0):
                run=subprocess.run([sys.executable,"scripts/run_local_schedule.py","--data",str(data),
                                    "--trigger","schedule","--bot",bot,"--at",str(at),*args],
                                    capture_output=True,timeout=10)
                self.assertEqual(run.returncode,code,run.stderr)
                return json.loads(run.stdout)

            first=cli(start,"daily","--hour","12")["result"]["next"][0]["instant"]
            self.assertEqual(cli(first,"tick",bot="wrong",code=2)["error"],"SCHEDULE_TARGET_MISMATCH")
            self.assertEqual(cli(first,"status")["result"]["cursor"],start)
            self.assertEqual(cli(start+1,"pause","--generation","1")["result"]["generation"],2)
            self.assertEqual(cli(first,"resume","--generation","1",code=2)["error"],"STALE_GENERATION")
            self.assertEqual(cli(first,"tick")["result"]["receipts"],[])
            self.assertEqual(cli(first,"resume","--generation","2")["result"]["generation"],3)
            self.assertEqual(cli(first,"tick")["result"]["receipts"],[])
            self.assertEqual(len(cli(first+86400,"tick")["result"]["receipts"]),1)
            self.assertEqual(len(Bots(store).history(owner,"fixture")["runs"]),1)
