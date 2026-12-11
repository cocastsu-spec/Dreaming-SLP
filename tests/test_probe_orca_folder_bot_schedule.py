import base64
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from scripts import probe_orca_folder_bot_schedule as proof
from scripts.stage_orca import stage

BOTS = ("11111111-1111-1111-1111-111111111111","22222222-2222-2222-2222-222222222222")


class InstalledBotScheduleFixtureTest(unittest.TestCase):
    def test_memory_search_types_once_only_after_passive_readiness(self):
        for issues, readiness_issue, expected in (
                ([None,None],None,None),
                (["REQUESTS_PENDING","REQUESTS_PENDING"],None,None),
                (["REQUESTS_PENDING"],"UIA_MEMORY_KEYWORD_UNCONFIRMED","READY_UIA_MEMORY_KEYWORD_UNCONFIRMED"),
                (["CONTROL_NOT_FOUND"],None,"SELECT_CONTROL_NOT_FOUND"),
                ([None,"ACTION_1_CONTROL_NOT_FOUND"],None,"SEARCH_ACTION_1_CONTROL_NOT_FOUND")):
            with self.subTest(expected=expected):
                seen=[]
                def capture(_png,actions):
                    seen.append(actions)
                def readiness(bot,run,phase):
                    self.assertEqual((bot,run,phase),(BOTS[0],"none","memory-ready"))
                    self.assertEqual(seen,[[{"press":{"text":bot}}]])
                    return readiness_issue
                with mock.patch.object(proof,"shot_issue",side_effect=issues):
                    self.assertEqual(proof.submit_memory_search(Path.cwd(),BOTS[0],prepare=lambda:True,
                                     capture=capture,readiness=readiness),expected)
                self.assertEqual(seen[0],[{"press":{"text":BOTS[0]}}])
                self.assertEqual(len(seen),len(issues))
                if len(seen)==2:
                    self.assertEqual(seen[1],[{"type":{"label":"Từ khóa"},"text":proof.MEMORY_QUERY},
                                              {"press":{"text":"Tìm trong bộ nhớ"}}])

    def test_memory_fixture_checks_exact_readback_and_removes_only_its_opt_in(self):
        import json
        from dreaming_slp.bots import Bots

        for reject in (None,"memory-positive","memory-revoked"):
            with self.subTest(reject=reject), TemporaryDirectory() as directory:
                root=Path(directory).resolve()
                db=proof.Store(root/"dreaming-slp.sqlite")
                policy=root/"bot-memory-read-sources.json"
                for bot in BOTS:
                    actor=proof.Principal("human",frozenset({"bot.manage@bot/"+bot}))
                    Bots(db).create(actor,bot,"Synthetic fixture")
                observed=[]
                def ui(bot,run,phase):
                    observed.append((bot,run,phase))
                    if phase=="memory-positive":
                        self.assertEqual(json.loads(policy.read_bytes()),[[BOTS[0],["slp-ci-chosen"]]])
                        with db.read_snapshot() as conn:
                            self.assertEqual([tuple(row) for row in conn.execute(
                                "SELECT scope,source_id FROM memory_records ORDER BY scope,source_id")],
                                [("bot/"+BOTS[0],"slp-ci-chosen"),("bot/"+BOTS[0],"slp-ci-excluded"),
                                 ("bot/"+BOTS[1],"slp-ci-neighbor")])
                    else:
                        self.assertFalse(policy.exists())
                    return "OBSERVATION_UNCONFIRMED" if phase==reject else None
                result=proof.exercise_memory(db,BOTS,policy,ui=ui)
                expected=proof.MEMORY_PASS if reject is None else (
                    "BOT_MEMORY_READ_OBSERVATION_UNCONFIRMED" if reject=="memory-positive"
                    else "BOT_MEMORY_REVOKE_OBSERVATION_UNCONFIRMED")
                self.assertEqual(result,expected)
                self.assertFalse(policy.exists())
                phases=proof.MEMORY_STAGES[:1] if reject=="memory-positive" else proof.MEMORY_STAGES
                self.assertEqual(observed,[(BOTS[0],"none",phase) for phase in phases])

    def test_native_probe_binds_exact_utc_fenced_tick_and_requires_ui_receipt(self):
        with TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            powershell=root/"System32/WindowsPowerShell/v1.0/powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.touch()
            env={"SystemRoot":str(root)}
            with (mock.patch.object(proof,"_rpc",return_value={}),
                  mock.patch.object(proof,"_ok",return_value={"pluginKey":proof.KEY,"kind":"panel","panelId":"slp-control"}),
                  mock.patch.object(proof,"restore_fixture_window",return_value=22),
                  mock.patch.object(proof.subprocess,"run",
                                    return_value=proof.subprocess.CompletedProcess([],0,b"BOT_UIA_MATCHED",b"")) as run):
                def observe(stage, instant):
                    return proof.observe_bot_ui("fixture",env,12,BOTS[0],"fixture-run",stage,
                                                identity=lambda:True,fenced_tick=instant)
                self.assertEqual(observe("pause",None),"UIA_SCOPE_UNCONFIRMED")
                self.assertEqual(observe("resume",1700125201),"UIA_SCOPE_UNCONFIRMED")
                self.assertEqual(observe("neighbor",1700125200),"UIA_SCOPE_UNCONFIRMED")
                run.assert_not_called()
                self.assertIsNone(observe("resumed",1700125200))
                argv=run.call_args.args[0]
                self.assertEqual(argv[-2],"resumed")
                self.assertEqual(base64.b64decode(argv[-1]).decode(),"2023-11-16T09:00:00.000Z")
                run.return_value=proof.subprocess.CompletedProcess([],16,b"",b"")
                self.assertEqual(observe("pause",1700125200),"UIA_SCHEDULE_FENCE_LABEL_UNCONFIRMED")

    def test_real_staged_scheduler_wakes_exact_bot_once_and_checks_both_panel_targets(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            data, package = root/"data",root/"package"
            data.mkdir()
            stage(package,data,Path(sys.executable))
            store=proof.Store(data/"dreaming-slp.sqlite")
            runtime=proof.LocalRuntime(store.path)
            for bot, name in zip(BOTS,proof.NAMES):
                runtime.bots.create(proof.Principal("human",frozenset({"bot.manage@bot/"+bot})),bot,name,budget=1)
            observed=[]
            preview_ticks=[]
            clock=lambda: 1_700_000_000
            def configure(bot,plan,now):
                preview_ticks.extend(tick["instant"] for tick in plan["ticks"])
                result=runtime.automation.plan_bot_schedule(
                    proof.Principal("human",frozenset({"bot.manage@bot/"+bot})),
                    bot,proof.TRIGGER,proof.DAILY,now=now,expected_plan=plan["plan"])
                self.assertEqual(result,{"status":"SAVED","triggerId":proof.TRIGGER})
            declined=proof.exercise(store,BOTS,package,data,os.environ,clock=clock,
                                    configure=lambda *_:"UIA_PREVIEW_UNCONFIRMED",
                                    observe=lambda *_:self.fail("unverified schedule"))
            self.assertEqual(declined,"BOT_SCHEDULE_UIA_PREVIEW_UNCONFIRMED")
            def observe(bot,run,stage,*,fenced_tick=None):
                observed.append((bot,run,stage))
                if stage in ("pause","resume","resumed"):
                    self.assertEqual(fenced_tick,preview_ticks[1])
                else:
                    self.assertIsNone(fenced_tick)
                if stage=="pause":
                    self.assertEqual(bot,BOTS[0])
                    human=proof.Principal("human",frozenset({"bot.manage@bot/"+bot}))
                    result=runtime.automation.set_bot_schedule_enabled(
                        human,bot,proof.TRIGGER,False,now=clock(),expected_generation=1)
                    self.assertEqual(result,{"triggerId":proof.TRIGGER,"generation":2,"enabled":False})
                if stage=="resume":
                    self.assertEqual(bot,BOTS[0])
                    human=proof.Principal("human",frozenset({"bot.manage@bot/"+bot,"bot.budget@bot/"+bot}))
                    self.assertEqual(runtime.bots.set_budget(human,bot,2,expected_epoch=1)["epoch"],2)
                    result=runtime.automation.set_bot_schedule_enabled(
                        human,bot,proof.TRIGGER,True,now=clock(),expected_generation=2)
                    self.assertEqual(result,{"triggerId":proof.TRIGGER,"generation":3,"enabled":True})
            result=proof.exercise(store,BOTS,package,data,os.environ,configure=configure,clock=clock,observe=observe)
            self.assertEqual(result,proof.PASS)
            self.assertEqual([(bot,phase) for bot,_,phase in observed],
                             [(BOTS[1],"neighbor"),(BOTS[0],"scheduled"),(BOTS[0],"pause"),(BOTS[0],"resume"),
                              (BOTS[1],"neighbor"),(BOTS[0],"resumed")])
            self.assertEqual(observed[0][1],observed[1][1])
            self.assertNotIn(observed[0][1],BOTS)
            self.assertEqual(observed[4][1],observed[5][1])
            self.assertNotEqual(observed[0][1],observed[5][1])
            self.assertEqual(proof.exercise(store,BOTS[::-1],package,data,os.environ,configure=configure,clock=clock,
                                            observe=lambda *_:self.fail("wrong Bot order")),
                             "BOT_PROFILE_OBJECTIVE_UNCONFIRMED")
            with store.transaction() as db:
                db.execute("UPDATE bot_profiles SET budget=2 WHERE id=?", (BOTS[1],))
            self.assertEqual(proof.exercise(store,BOTS,package,data,os.environ,configure=configure,clock=clock,
                                            observe=lambda *_:self.fail("wrong budget")),
                             "BOT_PROFILE_BUDGET_UNCONFIRMED")
