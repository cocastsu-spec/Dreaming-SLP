from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.orca_launches import OrcaLaunchRegistry, OrcaLeadLaunch, OrcaLaunchIntent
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

    def intent(self):
        return OrcaLaunchIntent(self.a.run,self.a.generation,self.a.lead,self.a.launch_id,
                                self.a.runtime_id,"project",self.a.workspace_id,"codex")

    def test_intent_is_single_send_after_crash_or_two_simultaneous_workers(self):
        intent = self.intent()
        ready = Barrier(2)
        def begin(_):
            worker = OrcaLaunchRegistry(Store(self.store.path))
            ready.wait(timeout=5)
            return worker.begin(self.host,intent)
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(begin,range(2))),["SEND_ONCE","SEND_UNCERTAIN"])
        restarted = OrcaLaunchRegistry(Store(self.store.path))
        self.assertEqual(restarted.begin(self.host,intent),"SEND_UNCERTAIN")
        self.assertIsNone(restarted.launch_ack(self.host,intent))
        self.assertIsNone(restarted.resolve(self.owner,"A","runtime"))
        with self.assertRaisesRegex(Rejected,"^ORCA_LAUNCH_ALREADY_CLAIMED$"):
            restarted.begin(self.host,replace(intent,launch_id="second",runtime_id="another"))
        with self.assertRaisesRegex(Rejected,"^ORCA_LAUNCH_ACK_MISMATCH$"):
            restarted.register(self.host,self.a)

    def test_acknowledged_launch_is_exact_and_retired_once(self):
        intent = self.intent()
        self.assertEqual(self.registry.begin(self.host,intent),"SEND_ONCE")
        with self.assertRaisesRegex(Rejected,"^ORCA_LAUNCH_CHANGED$"):
            self.registry.acknowledge(self.host,replace(intent,project_id="neighbor"),self.a.terminal_id)
        for _ in range(2):
            self.registry.acknowledge(self.host,intent,self.a.terminal_id)
        with self.assertRaisesRegex(Rejected,"^ORCA_LAUNCH_CHANGED$"):
            self.registry.acknowledge(self.host,intent,"other-terminal")
        self.assertEqual(self.registry.begin(self.host,intent),"ACKNOWLEDGED")
        got = self.registry.launch_ack(self.host,intent)
        self.assertEqual((got["workspaceId"],got["terminalId"]),(self.a.workspace_id,self.a.terminal_id))
        with self.assertRaisesRegex(Rejected,"^ORCA_LAUNCH_ACK_MISMATCH$"):
            self.registry.register(self.host,replace(self.a,terminal_id="other-terminal"))
        self.registry.register(self.host,self.a)
        self.assertEqual(self.registry.resolve(self.owner,"A","runtime"),self.a)
        self.registry.retire(self.host,self.a)
        self.assertIsNone(self.registry.launch_ack(self.host,intent))
        self.assertEqual(self.registry.begin(self.host,replace(intent,launch_id="new-launch")),"SEND_ONCE")

    def test_restored_same_runtime_stays_fenced_and_late_stop_ack_is_not_actionable(self):
        intent = self.intent()
        self.registry.begin(self.host,intent)
        self.store.rotate_restored_instance(Principal("restore",frozenset({"checkpoint.restore@system"})))
        with self.assertRaisesRegex(Rejected,"^ORCA_LAUNCH_ALREADY_CLAIMED$"):
            self.registry.begin(self.host,replace(intent,launch_id="restore-same-runtime"))
        with self.assertRaisesRegex(Rejected,"^ORCA_LAUNCH_CHANGED$"):
            self.registry.acknowledge(self.host,intent,self.a.terminal_id)
        fresh = replace(intent,launch_id="fresh-runtime",runtime_id="new-host-runtime")
        self.assertEqual(self.registry.begin(self.host,fresh),"SEND_ONCE")
        Kernel(self.store).command(self.owner,"A","StopRun",{"version":1,"generation":1,"key":"stop","payload":{}})
        self.registry.acknowledge(self.host,fresh,"terminal-after-stop")
        with self.assertRaisesRegex(Rejected,"^ORCA_LEAD_CHANGED$"):
            self.registry.launch_ack(self.host,fresh)
        self.assertIsNone(self.registry.resolve(self.owner,"A","new-host-runtime"))

    def test_concurrent_acknowledgments_cannot_claim_the_same_terminal(self):
        a = self.intent()
        b = replace(a,run=self.b.run,launch_id=self.b.launch_id,workspace_id=self.b.workspace_id)
        for intent in (a,b):
            self.assertEqual(self.registry.begin(self.host,intent),"SEND_ONCE")

        ready = Barrier(2)
        def acknowledge(intent):
            worker = OrcaLaunchRegistry(Store(self.store.path))
            ready.wait(timeout=5)
            try:
                worker.acknowledge(self.host,intent,"shared-terminal")
            except Rejected as exc:
                return str(exc)
            return intent.run

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(acknowledge,(a,b)))
        self.assertEqual(results.count("ORCA_PANE_ALREADY_BOUND"),1)
        reopened = OrcaLaunchRegistry(Store(self.store.path))
        winner, loser = (a,b) if results[0] == a.run else (b,a)
        self.assertEqual(reopened.launch_ack(self.host,winner)["terminalId"],"shared-terminal")
        self.assertIsNone(reopened.launch_ack(self.host,loser))
        self.assertEqual(reopened.begin(self.host,loser),"SEND_UNCERTAIN")
        won_launch = self.a if winner == a else self.b
        won_launch = replace(won_launch,terminal_id="shared-terminal")
        reopened.register(self.host,won_launch)
        reopened.retire(self.host,won_launch)
        with self.assertRaisesRegex(Rejected,"^ORCA_PANE_ALREADY_BOUND$"):
            reopened.acknowledge(self.host,loser,"shared-terminal")
        reopened.acknowledge(self.host,loser,"different-terminal")
        self.assertEqual(reopened.launch_ack(self.host,loser)["terminalId"],"different-terminal")

    def test_direct_registration_cannot_take_an_acknowledged_terminal(self):
        planned = self.intent()
        self.registry.begin(self.host,planned)
        self.registry.acknowledge(self.host,planned,self.a.terminal_id)
        candidate = replace(self.b,terminal_id=self.a.terminal_id)
        with self.assertRaisesRegex(Rejected,"^ORCA_PANE_ALREADY_BOUND$"):
            self.registry.register(self.host,candidate)
        other_runtime = replace(candidate,runtime_id="different-runtime")
        self.registry.register(self.host,other_runtime)
        self.assertEqual(self.registry.resolve(self.neighbor,"B","different-runtime"),other_runtime)

    def test_acknowledgment_cannot_take_existing_direct_registration(self):
        self.registry.register(self.host,self.b)
        planned = self.intent()
        self.registry.begin(self.host,planned)
        with self.assertRaisesRegex(Rejected,"^ORCA_PANE_ALREADY_BOUND$"):
            self.registry.acknowledge(self.host,planned,self.b.terminal_id)
        self.assertIsNone(self.registry.launch_ack(self.host,planned))
