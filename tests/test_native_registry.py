from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.native_registry import NativeRegistry, NativeTarget
from dreaming_slp.store import Principal, Rejected, Store


class NativeRegistryTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/"state.sqlite")
        self.kernel=Kernel(self.store)
        self.registry=NativeRegistry(self.store)
        self.host=Principal("worker",frozenset({"native.bind@run/R","native.resolve@run/R","native.host@host/local"}))
        self.seq=0
        self.send("user","CreateRun",lead="lead",supervisor="supervisor",objective="fixture")
        self.send("lead","AddTask",taskId="T",criteria=["check"],contract={"goal":"do","scope":"local","output":"fixture"})
        self.send("lead","Assign",taskId="T",peer="peer",reviewer="reviewer",worktree="worktree")
        self.send("worker","ConfirmNativeBinding",taskId="T",peer="peer",worktree="worktree",provider="codex",thread="thread",attempt=1)
        self.target=NativeTarget(
            run="R",task="T",peer="peer",worktree="worktree",host="local",adapter="paseo",provider="codex",
            agent="agent",thread="thread",attempt=1,run_epoch=1
        )

    def send(self,who,action,**payload):
        result=self.kernel.command(Principal(who,frozenset({action+"@run/R"})),"R",action,
            {"version":self.seq,"generation":1,"key":str(self.seq),"payload":payload})
        self.seq=result["sequence"]
        return result

    def test_persistence_and_host_scope_before_native_resolution(self):
        self.registry.bind(self.host,self.target)
        second=NativeRegistry(Store(self.store.path))
        self.assertEqual(second.target(self.host,"R","T"),self.target)
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            second.target(Principal("other",frozenset({"native.resolve@run/R"})),"R","T")

    def test_rejects_retargeted_agent_and_wrong_thread(self):
        self.registry.bind(self.host,self.target)
        for wrong in (replace(self.target,agent="other"),replace(self.target,thread="wrong")):
            with self.assertRaisesRegex(Rejected,"NATIVE_BINDING_MISMATCH"):
                self.registry.bind(self.host,wrong)

    def test_stopped_peer_can_only_be_resolved_for_explicit_stop_readback(self):
        self.registry.bind(self.host,self.target)
        self.send("lead","StopPeer",taskId="T",peer="peer",attempt=1)
        with self.assertRaisesRegex(Rejected,"NATIVE_BINDING_MISMATCH"):
            self.registry.target(self.host,"R","T")
        self.assertEqual(self.registry.target(self.host,"R","T",allow_stopping=True),self.target)

    def test_run_stop_has_separate_authority_and_resolves_only_original_binding(self):
        self.registry.bind(self.host,self.target)
        self.send("lead","StopRun")
        with self.assertRaisesRegex(Rejected,"STALE_GENERATION"):
            self.registry.target(self.host,"R","T")
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.registry.targets_for_run_stop(self.host,"R",2)
        stopper=Principal("worker",self.host.grants | {"native.stop@run/R"})
        self.assertEqual(self.registry.targets_for_run_stop(stopper,"R",2),((self.target,),()))

    def test_run_stop_with_two_assignments_to_one_peer_does_not_hide_missing_target(self):
        self.registry.bind(self.host,self.target)
        self.send("lead","AddTask",taskId="T2",criteria=["check"],contract={"goal":"do","scope":"local","output":"fixture"})
        self.send("lead","Assign",taskId="T2",peer="peer",reviewer="reviewer",worktree="other")
        self.send("lead","StopRun")
        stopper=Principal("worker",self.host.grants | {"native.stop@run/R"})
        self.assertEqual(self.registry.targets_for_run_stop(stopper,"R",2),((self.target,),("peer",)))

    def prepare_revision(self, *, claim=False):
        from dreaming_slp.effects import Effects
        self.registry.bind(self.host,self.target)
        digest="b"*64
        self.send("peer","Handback",taskId="T",attempt=1,digest=digest,evidence=["receipt"])
        self.send("reviewer","Review",taskId="T",attempt=1,digest=digest,checks={"check":False},findings=["issue"])
        self.send("lead","RequestRevision",taskId="T",attempt=1,digest=digest)
        if claim:
            actor=Principal("worker",frozenset({"dispatch@run/R"}))
            self.assertIsNotNone(Effects(self.store).claim(actor,"run/R",kinds=("revise",)))

    def test_run_stop_resolves_original_target_for_fenced_unsent_revision(self):
        self.prepare_revision()
        self.send("lead","StopRun")
        stopper=Principal("worker",self.host.grants | {"native.stop@run/R"})
        self.assertEqual(self.registry.targets_for_run_stop(stopper,"R",2),((self.target,),()))

    def test_run_stop_cannot_assume_claimed_revision_never_sent(self):
        self.prepare_revision(claim=True)
        self.send("lead","StopRun")
        stopper=Principal("worker",self.host.grants | {"native.stop@run/R"})
        self.assertEqual(self.registry.targets_for_run_stop(stopper,"R",2),((),("peer",)))
