import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from scripts import probe_orca_folder_bot_schedule as proof
from scripts.stage_orca import stage

BOTS = ("11111111-1111-1111-1111-111111111111","22222222-2222-2222-2222-222222222222")


class InstalledBotScheduleFixtureTest(unittest.TestCase):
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
            result=proof.exercise(store,BOTS,package,data,os.environ,observe=lambda *args:observed.append(args))
            self.assertEqual(result,proof.PASS)
            self.assertEqual([(bot,phase) for bot,_,phase in observed],
                             [(BOTS[0],"scheduled"),(BOTS[1],"neighbor")])
            self.assertEqual(observed[0][1],observed[1][1])
            self.assertNotIn(observed[0][1],BOTS)
            self.assertEqual(proof.exercise(store,BOTS[::-1],package,data,os.environ,
                                            observe=lambda *_:self.fail("wrong Bot order")),
                             "BOT_PROFILE_OBJECTIVE_UNCONFIRMED")
            with store.transaction() as db:
                db.execute("UPDATE bot_profiles SET budget=2 WHERE id=?", (BOTS[1],))
            self.assertEqual(proof.exercise(store,BOTS,package,data,os.environ,
                                            observe=lambda *_:self.fail("wrong budget")),
                             "BOT_PROFILE_BUDGET_UNCONFIRMED")
