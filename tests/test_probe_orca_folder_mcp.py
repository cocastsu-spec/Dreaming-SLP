from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.mcp import ToolFabric
from dreaming_slp.store import Principal, Store
from scripts import probe_orca_folder_mcp as fixture

RUN, OTHER = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


class InstalledMcpFixtureTests(unittest.TestCase):
    def test_exact_cancel_and_same_name_peer_revoke(self):
        for mode, expected in (("confirm",fixture.PASS),("cancel","MCP_CANCEL_CHANGED_GRANT_OR_CALL"),
                               ("wrong-server","MCP_REVOKE_SCOPE_UNCONFIRMED")):
            with self.subTest(mode=mode), TemporaryDirectory() as temp:
                store=Store(Path(temp)/"fixture.sqlite")
                scope="run/"+RUN
                for run in (RUN, OTHER):
                    Kernel(store).command(Principal("human",frozenset({"CreateRun@run/"+run})),run,"CreateRun",
                        {"key":"start","version":0,"generation":1,"payload":{
                            "lead":"lead","supervisor":"sup","objective":"fixture"}})
                with store.read_snapshot() as db:
                    instance=store.instance(db)
                phases=[]

                def ui(run, other, phase, version):
                    self.assertEqual((run,other,version),(RUN,OTHER,3))
                    phases.append(phase)
                    if (phase==fixture.CANCEL)==(mode=="cancel"):
                        owner=Principal("human",frozenset({"mcp.revoke_assignment@"+scope}))
                        reply=ToolFabric(store).revoke_task_grant(owner,run,taskId=fixture.TASK,
                            peer=fixture.PEER,attempt=1,generation=1,sequence=3,revision=1,
                            server=fixture.NEIGHBOR if mode=="wrong-server" else fixture.PRIMARY,
                            name="read",storeInstance=instance)
                        self.assertEqual(reply["queuedDenied"],1)
                    return None

                self.assertEqual(fixture.exercise(store,RUN,OTHER,ui),expected)
                self.assertEqual(phases,[fixture.CANCEL] if mode=="cancel" else [fixture.CANCEL,fixture.CONFIRM])

    def test_mcp_observer_rejects_wrong_sequence_before_any_window_action(self):
        from unittest.mock import patch
        from scripts import probe_orca_folder_goal as goal
        for stage in (fixture.CANCEL, fixture.CONFIRM):
            with self.subTest(stage=stage), patch.object(goal, "_observe_goal_window") as capture:
                self.assertEqual(goal.observe_goal_ui(None, {}, 42, RUN, OTHER, stage, 4,
                    identity=lambda: True), "UIA_SCOPE_UNCONFIRMED")
                capture.assert_not_called()
