from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.orca_launches import OrcaLaunchRegistry, OrcaLeadLaunch
from dreaming_slp.store import Principal, Rejected, Store


class OrcaLaunchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name)/"fixture.sqlite")
        self.registry = OrcaLaunchRegistry(self.store)
        self.owner = Principal("owner",frozenset({"CreateRun@run/A","orca.launch.focus@run/A","StopRun@run/A"}))
        self.neighbor = Principal("neighbor",frozenset({"CreateRun@run/B","orca.launch.focus@run/B"}))
        self.host = Principal("host",frozenset({"orca.launch.record@host/local",
                                               "orca.launch.record@run/A","orca.launch.record@run/B"}))
        for run, owner in (("A",self.owner),("B",self.neighbor)):
            Kernel(self.store).command(owner,run,"CreateRun",{"version":0,"generation":1,"key":"create",
                "payload":{"lead":"same-lead-profile","supervisor":"supervisor","objective":"fixture"}})
        self.a = OrcaLeadLaunch("A",1,"same-lead-profile","launch-a","runtime",
                                "worktree:a","terminal-a","session-a")
        self.b = OrcaLeadLaunch("B",1,"same-lead-profile","launch-b","runtime",
                                "worktree:b","terminal-b","session-b")

    def test_reopen_and_select_two_runs_with_the_same_profile(self):
        for target in (self.a,self.b,self.a):
            self.registry.register(self.host,target)
        reopened = OrcaLaunchRegistry(Store(self.store.path))
        self.assertEqual(reopened.resolve(self.owner,"A","runtime"),self.a)
        self.assertEqual(reopened.resolve(self.neighbor,"B","runtime").focus_binding(),{
            "run":"B","generation":1,"lead":"same-lead-profile","launchId":"launch-b",
            "hostId":"local","runtimeId":"runtime","workspaceId":"worktree:b",
            "terminalId":"terminal-b","sessionId":"session-b"})
        self.assertIsNone(reopened.resolve(self.owner,"A","different-runtime"))
        same_grants = Principal("neighbor",self.owner.grants)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            reopened.resolve(same_grants,"A","runtime")
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            reopened.register(self.owner,self.a)

    def test_stop_restore_and_exact_retirement_fence_old_controls(self):
        self.registry.register(self.host,self.a)
        with self.assertRaisesRegex(Rejected,"^ORCA_LAUNCH_CHANGED$"):
            self.registry.retire(self.host,replace(self.a,workspace_id="other"))
        self.registry.retire(self.host,self.a)
        self.assertIsNone(self.registry.resolve(self.owner,"A","runtime"))
        with self.assertRaisesRegex(Rejected,"^ORCA_PANE_ALREADY_BOUND$"):
            self.registry.register(self.host,self.a)
        second = replace(self.a,launch_id="launch-next",terminal_id="terminal-next",session_id="session-next")
        self.registry.register(self.host,second)
        self.registry.retire(self.host,self.a)  # Replayed retirement cannot affect the new launch.
        self.assertEqual(self.registry.resolve(self.owner,"A","runtime"),second)
        self.store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
        self.assertIsNone(self.registry.resolve(self.owner,"A","runtime"))
        with self.assertRaisesRegex(Rejected,"^ORCA_PANE_ALREADY_BOUND$"):
            self.registry.register(self.host,second)
        third = replace(second,launch_id="launch-fresh",runtime_id="runtime-fresh")
        self.registry.register(self.host,third)
        Kernel(self.store).command(self.owner,"A","StopRun",{"version":1,"generation":1,"key":"stop","payload":{}})
        self.assertIsNone(self.registry.resolve(self.owner,"A","runtime-fresh"))
        with self.assertRaisesRegex(Rejected,"^ORCA_LEAD_CHANGED$"):
            self.registry.register(self.host,third)

    def test_concurrent_runs_cannot_both_register_the_same_native_pane(self):
        ready = Barrier(2)
        def register(target):
            registry = OrcaLaunchRegistry(Store(self.store.path))
            ready.wait(timeout=5)
            try:
                registry.register(self.host,target)
                return target.run
            except Rejected as exc:
                return str(exc)
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(register,(self.a,replace(self.b,terminal_id=self.a.terminal_id))))
        self.assertEqual(result.count("ORCA_PANE_ALREADY_BOUND"),1)
        self.assertEqual(sum(item in ("A","B") for item in result),1)
