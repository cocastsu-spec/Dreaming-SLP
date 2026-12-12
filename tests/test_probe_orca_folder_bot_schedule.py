import base64
import os
import re
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from scripts import probe_orca_folder_bot_schedule as proof
from scripts.stage_orca import stage

BOTS = ("11111111-1111-1111-1111-111111111111","22222222-2222-2222-2222-222222222222")


class InstalledBotScheduleFixtureTest(unittest.TestCase):
    def test_configure_requires_the_new_saved_policy_and_utc_receipt(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            powershell = root/"System32/WindowsPowerShell/v1.0/powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.touch()
            ticks = [{"utc":f"2023-11-{day}T09:00:00+00:00", "local":f"2023-11-{day}T09:00:00+00:00"}
                     for day in (16,17,18)]
            with (mock.patch.object(proof,"_rpc",return_value={}),
                  mock.patch.object(proof,"_ok",return_value={"pluginKey":proof.KEY,"kind":"panel","panelId":"slp-control"}),
                  mock.patch.object(proof,"restore_fixture_window",return_value=22),
                  mock.patch.object(proof.subprocess,"run") as launched):
                def observe(code, marker):
                    launched.return_value = proof.subprocess.CompletedProcess([],code,marker,b"")
                    return proof.observe_bot_ui(
                        "fixture",{"SystemRoot":str(root)},12,BOTS[0],"fixture-run","configure",
                        identity=lambda:True,ticks=ticks)
                self.assertEqual(observe(0,b"BOT_UIA_MATCHED"),"UIA_UNCONFIRMED")
                self.assertEqual(observe(25,b""),"UIA_SAVED_POLICY_OR_UTC_UNCONFIRMED")
                self.assertIsNone(observe(0,b"BOT_UIA_SAVED_POLICY_UTC_MATCHED"))
        source=Path(proof.__file__).with_suffix(".ps1").read_text()
        guard=source[source.index("    Invoke-Button $save 11"):source.index("    exit 0",source.index("    Invoke-Button $save 11"))]
        self.assertIn("(Text-Count $savedPolicy) -ne 1",guard)
        self.assertIn("(Text-Count $savedUtc) -ne 1",guard)
        self.assertLess(guard.index("exit 25"),guard.index("BOT_UIA_SAVED_POLICY_UTC_MATCHED"))

    def test_configure_timeout_reports_only_the_last_ordered_safe_phase(self):
        ps1 = Path(proof.__file__).with_suffix(".ps1").read_bytes()
        self.assertEqual(tuple(re.findall(rb"'SLP_BOT_CONFIGURE_PHASE ([A-Z_]+)'", ps1)),proof._CONFIGURE_PHASES)
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            powershell = root/"System32/WindowsPowerShell/v1.0/powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.touch()
            env = {"SystemRoot":str(root)}
            ticks = [{"utc":f"2023-11-{day}T09:00:00+00:00", "local":f"2023-11-{day}T09:00:00+00:00"}
                     for day in (16,17,18)]
            first = b"SLP_BOT_CONFIGURE_PHASE LOAD_UIA"
            second = b"SLP_BOT_CONFIGURE_PHASE FIND_BOT"
            with (mock.patch.object(proof,"_rpc",return_value={}),
                  mock.patch.object(proof,"_ok",return_value={"pluginKey":proof.KEY,"kind":"panel","panelId":"slp-control"}),
                  mock.patch.object(proof,"restore_fixture_window",return_value=22),
                  mock.patch.object(proof.subprocess,"run") as launched):
                def observe(stage, raw, stdout=b""):
                    launched.side_effect = proof.subprocess.TimeoutExpired([],50,output=stdout,stderr=raw)
                    return proof.observe_bot_ui("fixture",env,12,BOTS[0],"fixture-run",stage,identity=lambda:True,
                                                ticks=ticks if stage=="configure" else ())
                self.assertEqual(observe("configure",first+b"\r\n"+second+b"\r\nPRIVATE"),"UIA_TIMEOUT_CONFIGURE_FIND_BOT")
                self.assertEqual(observe("configure",second+b"\n"+first+b"\n"),"UIA_TIMEOUT")
                self.assertEqual(observe("configure",first+b"\nSLP_BOT_CONFIGURE_PHASE PRIVATE\n"),"UIA_TIMEOUT")
                self.assertEqual(observe("configure",b"",stdout=first),"UIA_TIMEOUT")
                self.assertEqual(observe("scheduled",first),"UIA_TIMEOUT")
                self.assertEqual(launched.call_args.kwargs["timeout"],50)

    def test_memory_timeout_labels_only_fixed_phases_for_the_requested_stage(self):
        ps1 = Path(proof.__file__).with_suffix(".ps1").read_bytes()
        self.assertEqual(tuple(re.findall(rb"'SLP_BOT_MEMORY_PHASE ([A-Z_]+)'", ps1)),
                         proof._MEMORY_PHASES["memory-positive"])
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            powershell = root/"System32/WindowsPowerShell/v1.0/powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.touch()
            with (mock.patch.object(proof,"_rpc",return_value={}),
                  mock.patch.object(proof,"_ok",return_value={"pluginKey":proof.KEY,"kind":"panel","panelId":"slp-control"}),
                  mock.patch.object(proof,"restore_fixture_window",return_value=22),
                  mock.patch.object(proof.subprocess,"run") as launched):
                def report(stage, *phases, suffix=b""):
                    stderr = b"".join(b"SLP_BOT_MEMORY_PHASE " + phase + b"\r\n" for phase in phases)
                    launched.side_effect = proof.subprocess.TimeoutExpired([],50,stderr=stderr + suffix)
                    return proof.observe_bot_ui("fixture",{"SystemRoot":str(root)},12,BOTS[0],"none",stage,
                                                identity=lambda:True)
                self.assertEqual(report("memory-positive",b"LOAD_UIA",b"FIND_BOT"),"UIA_TIMEOUT_MEMORY_FIND_BOT")
                self.assertEqual(report("memory-revoked",b"LOAD_UIA",b"FIND_FIELD",suffix=b"unrelated"),
                                 "UIA_TIMEOUT_MEMORY_FIND_FIELD")
                self.assertEqual(report("memory-revoked",b"LOAD_UIA",b"FIND_BOT"),"UIA_TIMEOUT")
                self.assertEqual(report("memory-positive",b"LOAD_UIA",b"UNRECOGNIZED"),"UIA_TIMEOUT")
                self.assertEqual(report("memory-positive",b"LOAD_UIA",suffix=b"x"*4096),"UIA_TIMEOUT")
                self.assertEqual(launched.call_args.kwargs["timeout"],50)

    def test_memory_distinguishes_unavailable_bot_control_from_unconfirmed_invocation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            powershell = root/"System32/WindowsPowerShell/v1.0/powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.touch()
            with (mock.patch.object(proof,"_rpc",return_value={}),
                  mock.patch.object(proof,"_ok",return_value={"pluginKey":proof.KEY,"kind":"panel","panelId":"slp-control"}),
                  mock.patch.object(proof,"restore_fixture_window",return_value=22),
                  mock.patch.object(proof.subprocess,"run") as launched):
                def report(code):
                    launched.return_value = proof.subprocess.CompletedProcess([],code,b"",b"")
                    return proof.observe_bot_ui("fixture",{"SystemRoot":str(root)},12,BOTS[0],"none",
                                                "memory-positive",identity=lambda:True)
                self.assertEqual(report(26),"UIA_MEMORY_BOT_CONTROL_UNCONFIRMED")
                self.assertEqual(report(27),"UIA_MEMORY_BOT_INVOKE_UNCONFIRMED")
                self.assertEqual(report(22),"UIA_MEMORY_BOT_SELECTION_UNCONFIRMED")
                self.assertEqual(launched.call_args.kwargs["timeout"],50)
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        section = source[source.index("$query='slp-ci-memory'"):source.index("$value = $null",source.index("$query='slp-ci-memory'"))]
        self.assertEqual(section.count("Invoke-Button $candidateButtons[0] 27"),1)
        self.assertLess(section.index("if (!$botControlReady) { exit 26 }"),section.index("Invoke-Button $candidateButtons[0] 27"))
        self.assertEqual(section.count("$selectionBudget = 24"),1)
        self.assertEqual(section.count("$selectionBudget--"),2)

    def test_memory_search_uses_one_native_path_with_exact_query_readback(self):
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        start = source.index("if ($Stage -cin @('memory-positive','memory-revoked')) {\n")
        snippet = source[start:source.index("if ($Stage -ceq 'pause')",start)]
        self.assertEqual(snippet.count("Invoke-Button $candidateButtons[0] 27"),1)
        self.assertEqual(snippet.count("$value.SetValue($query)"),1)
        self.assertEqual(snippet.count("Invoke-Button $submit 23"),1)
        self.assertIn("$query='"+proof.MEMORY_QUERY+"'",snippet)
        self.assertLess(snippet.index("$value.Current.Value -cne $query"),snippet.index("Invoke-Button $submit 23"))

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
