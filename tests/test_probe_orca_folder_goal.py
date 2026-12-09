from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import probe_orca_folder_goal as proof

RUN = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


class InstalledGoalFixtureTests(unittest.TestCase):
    def test_fixture_requires_all_four_exact_states_and_leaves_neighbor_untouched(self):
        for failed in (None,"VERIFICATION_FAILED",proof.JUMP):
            with self.subTest(failed=failed), TemporaryDirectory() as tmp:
                store = proof.Store(Path(tmp)/"fixture.sqlite")
                for run in (RUN,OTHER):
                    owner = proof.Principal("human",frozenset({"CreateRun@run/"+run}))
                    proof.Kernel(store).command(owner,run,"CreateRun",{"key":"create","version":0,"generation":1,
                        "payload":{"lead":"lead","supervisor":"sup","objective":"read-only scope fixture"}})
                read = proof.Principal("human",frozenset({"read@run/"+key for key in (RUN,OTHER)}))
                before = store.snapshot(read,"run/"+OTHER)
                calls = []
                def ui(run,neighbor,status,sequence):
                    self.assertEqual((run,neighbor),(RUN,OTHER))
                    self.assertEqual(store.snapshot(read,"run/"+RUN)["sequence"],sequence)
                    self.assertEqual(store.snapshot(read,"run/"+OTHER),before)
                    calls.append((status,sequence))
                    return "UIA_TEST_MISSING" if status==failed else None
                outcome = proof.exercise(store,RUN,OTHER,ui)
                self.assertEqual(store.snapshot(read,"run/"+OTHER),before)
                goal_states = () if failed==proof.JUMP else proof.STATUSES if failed is None else proof.STATUSES[:2]
                self.assertEqual(calls,[(proof.JUMP,1)]+[(stage,index+7) for index,stage in enumerate(goal_states)])
                self.assertEqual(outcome,proof.PASS if failed is None else failed+"_UIA_TEST_MISSING")
                self.assertEqual(store.snapshot(read,"run/"+RUN)["state"]["completed"],failed is None)
