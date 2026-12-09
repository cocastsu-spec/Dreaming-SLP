import json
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

    def test_installed_motion_requires_exact_profile_persistence_before_goal_checks(self):
        for scenario, expected in (("ok",proof.PASS),("wrong-type","MOTION_TOGGLE_STORAGE_UNCONFIRMED"),
                                   ("quota-write","INSTALLED_QUOTA_READ_MUTATED_STATE")):
            with self.subTest(scenario=scenario), TemporaryDirectory() as tmp:
                temp = Path(tmp).resolve()
                profile = temp/"primary"/"profile"
                runtime = profile/"dreaming-slp-runtime-v1"
                runtime.mkdir(parents=True)
                store = proof.Store(runtime/"dreaming-slp.sqlite")
                for run in (RUN,OTHER):
                    owner = proof.Principal("human",frozenset({"CreateRun@run/"+run}))
                    proof.Kernel(store).command(owner,run,"CreateRun",{"key":"create","version":0,"generation":1,
                        "payload":{"lead":"lead","supervisor":"sup","objective":"fixture"}})
                read = proof.Principal("human",frozenset({"read@run/"+key for key in (RUN,OTHER)}))
                snapshots = [store.snapshot(read,"run/"+key,owner_only=True,include_instance=True)
                             for key in (RUN,OTHER)]
                storage = profile/"plugins-data"/proof.KEY/"storage.json"
                storage.parent.mkdir(parents=True)
                data = {"portable.runs.v1":[OTHER,RUN],
                        "portable.last-open-run.v1":{"run":RUN,"storeInstance":snapshots[0]["storeInstance"]}}
                storage.write_text(json.dumps(data),encoding="utf-8")
                calls = []
                def ui(run,neighbor,status,sequence):
                    self.assertEqual((run,neighbor),(RUN,OTHER))
                    calls.append(status)
                    if status==proof.MOTION[0]:
                        value = "false" if scenario=="wrong-type" else False
                        storage.write_text(json.dumps({**data,proof.MOTION_KEY:value}),encoding="utf-8")
                    if scenario=="quota-write" and status==proof.QUOTA:
                        with store.transaction() as db:
                            db.execute("UPDATE cockpit_quota_view SET observed_at=observed_at+1")
                    return None
                outcome = proof.inspect_installed_goal(temp,{"ORCA_USER_DATA_PATH":str(profile)},
                    {"run":RUN,"neighbor":OTHER,"baseline":snapshots[0],"neighbor_baseline":snapshots[1]},ui=ui)
                self.assertEqual(outcome,expected)
                required = list(proof.MOTION) if scenario=="quota-write" else list(proof.MOTION[:1])
                if scenario=="quota-write":
                    required.append(proof.QUOTA)
                if scenario=="ok":
                    required = [*proof.MOTION,proof.QUOTA,proof.JUMP,*proof.STATUSES]
                self.assertEqual(calls,required)
