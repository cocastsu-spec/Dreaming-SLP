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
        from dreaming_slp.effects import Effects
        self.registry.bind(self.host,self.target)
        self.send("lead","AddTask",taskId="T2",criteria=["check"],contract={"goal":"do","scope":"local","output":"fixture"})
        self.send("lead","Assign",taskId="T2",peer="peer",reviewer="reviewer",worktree="other")
        actor=Principal("worker",frozenset({"dispatch@run/R"}))
        self.assertIsNotNone(Effects(self.store).claim(actor,"run/R",kinds=("launch",),
                                                     eligible=lambda _, payload:payload["taskId"]=="T2"))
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

    def supervisor_request(self, auto_observe, *, subject="supervisor", host=None, body=None):
        from dreaming_slp.bridge import dispatch
        return dispatch(self.store, Principal(subject,frozenset({"SupervisorOverview@run/R"})),
                        {"schemaVersion":1,"stream":"run/R","operation":"SupervisorOverview",
                         "body":{"taskId":"T"} if body is None else body},
                        native_activity_host=(self.host if host is None else host, auto_observe))

    def test_supervisor_sees_activity_but_not_raw_native_identity(self):
        from dreaming_slp.native_registry import NativeActivity
        self.registry.bind(self.host,self.target)

        def observe(target):
            self.assertEqual(self.target,target)
            return NativeActivity(target,"running","reported_active")

        with self.store.read_snapshot() as db:
            instance=self.store.instance(db)
        result=self.supervisor_request(observe,body={"taskId":"T","storeInstance":instance})
        self.assertEqual(result["storeInstance"],instance)
        self.assertEqual(result["nativeActivity"], {"status":"running","activeTurn":"reported_active",
            "source":"TRUSTED_HOST_OBSERVATION","stopProof":"NOT_TESTED"})
        for field in ("agent","thread","worktree"):
            self.assertNotIn(field,str(result))
        self.assertEqual(result["providerTranscript"],"NOT_CONNECTED")

    def test_supervisor_does_not_invoke_host_for_foreign_role_scope_or_unselected_task(self):
        self.registry.bind(self.host,self.target)

        def no_read(_target):
            self.fail("Must not look up provider")

        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.supervisor_request(no_read,subject="lead")
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.supervisor_request(no_read,host=Principal("worker",frozenset({"native.resolve@run/R"})))
        self.assertNotIn("nativeActivity",self.supervisor_request(no_read,body={}))

    def test_supervisor_discards_observation_if_stop_changes_generation_mid_read(self):
        from dreaming_slp.native_registry import NativeActivity
        self.registry.bind(self.host,self.target)

        def stop_then_observe(target):
            self.send("lead","StopRun")
            return NativeActivity(target,"idle","reported_none")

        result=self.supervisor_request(stop_then_observe)
        self.assertEqual(result["generation"],2)
        self.assertEqual(result["stopStatus"],"STOPPING")
        self.assertEqual(result["nativeActivity"],{"status":"UNAVAILABLE","stopProof":"NOT_TESTED"})

    def test_supervisor_drops_provider_failure_or_wrong_target_without_raw_error(self):
        from dreaming_slp.native_registry import NativeActivity
        self.registry.bind(self.host,self.target)

        def broken(_target):
            raise RuntimeError("private provider error")

        foreign=lambda target: NativeActivity(replace(target,thread="replacement"),"idle","reported_none")
        for observe in (broken, foreign, lambda _target:{"status":"idle","raw":"secret"}):
            activity=self.supervisor_request(observe)["nativeActivity"]
            self.assertEqual(activity,{"status":"UNAVAILABLE","stopProof":"NOT_TESTED"})

    def owner_activity_request(self, observer=None, *, subject="user", **changes):
        from dreaming_slp.bridge import dispatch
        view = Principal(subject,frozenset({"read@run/R"}))
        query = self.store.snapshot(view,"run/R",include_instance=True)
        body = {"taskId":"T","peer":"peer","attempt":1,**{key:query[key]
                for key in ("generation","sequence","storeInstance")},**changes}
        return dispatch(self.store, view, {"schemaVersion":1,"stream":"run/R",
                        "operation":"OwnerPeerActivity","body":body},
                        native_activity_host=None if observer is None else (self.host,observer))

    def test_owner_observation_read_is_scoped_and_never_exports_native_identity(self):
        from dreaming_slp.native_registry import NativeActivity
        self.registry.bind(self.host,self.target)
        no_observer = self.owner_activity_request()
        self.assertEqual(no_observer["nativeActivity"], {"status":"UNAVAILABLE","stopProof":"NOT_TESTED"})
        result = self.owner_activity_request(lambda target: NativeActivity(target,"running","reported_active"))
        self.assertEqual(set(result),{"run","taskId","peer","attempt","generation","sequence","storeInstance",
                                      "nativeActivity"})
        self.assertEqual((result["run"],result["taskId"],result["peer"],result["attempt"]),("R","T","peer",1))
        self.assertEqual(result["nativeActivity"], {"status":"running","activeTurn":"reported_active",
                          "source":"TRUSTED_HOST_OBSERVATION","stopProof":"NOT_TESTED"})
        for raw in ("'thread'", "'agent'", "'worktree'", "'codex'"):
            self.assertNotIn(raw,str(result))
        unknown = self.owner_activity_request(lambda target: NativeActivity(replace(target,thread="wrong"),
                                                                           "idle","reported_none"))
        self.assertEqual(unknown["nativeActivity"], no_observer["nativeActivity"])

    def test_owner_activity_does_not_query_privileged_host_for_unverified_scope(self):
        self.registry.bind(self.host,self.target)
        def forbidden(_target):
            self.fail("must not contact host")
        for knobs, cause in (({"subject":"supervisor"},"SCOPE_DENIED"), ({"sequence":1},"STALE_ACTIVITY_TARGET"),
                            ({"attempt":2},"STALE_ACTIVITY_TARGET"), ({"storeInstance":"0"*32},"STORE_INSTANCE_CHANGED"),
                            ({"thread":"user-thread"},"VALIDATION")):
            with self.subTest(knobs=knobs), self.assertRaisesRegex(Rejected,"^"+cause+"$"):
                self.owner_activity_request(forbidden,**knobs)

    def test_owner_activity_refuses_old_observation_after_run_changes(self):
        from dreaming_slp.native_registry import NativeActivity
        self.registry.bind(self.host,self.target)
        def stop_while_reading(target):
            self.send("lead","StopRun")
            return NativeActivity(target,"running","reported_active")
        with self.assertRaisesRegex(Rejected,"^STALE_ACTIVITY_TARGET$"):
            self.owner_activity_request(stop_while_reading)

    def another_run(self):
        run="Neighbor"
        seq=0
        for who,action,payload in (
            ("user","CreateRun",dict(lead="lead",supervisor="supervisor",objective="second fixture")),
            ("lead","AddTask",dict(taskId="T",criteria=["check"],contract={"goal":"do","scope":"local","output":"fixture"})),
            ("lead","Assign",dict(taskId="T",peer="peer",reviewer="reviewer",worktree="neighbor-tree")),
            ("worker","ConfirmNativeBinding",dict(taskId="T",peer="peer",worktree="neighbor-tree",
                                                 provider="codex",thread="thread",attempt=1)),
        ):
            seq=self.kernel.command(Principal(who,frozenset({action+"@run/"+run})),run,action,
                {"version":seq,"generation":1,"key":str(seq),"payload":payload})["sequence"]
        return replace(self.target,run=run,worktree="neighbor-tree",agent="another-wrapper",adapter="other-adapter")

    def test_distinct_wrapper_identity_cannot_adopt_the_same_native_thread(self):
        alternate=self.another_run()
        self.registry.bind(self.host,self.target)
        foreign_host=Principal("worker",self.host.grants | {"native.bind@run/Neighbor","native.host@host/other"})
        reopened=NativeRegistry(Store(self.store.path))
        with self.assertRaisesRegex(Rejected,"^NATIVE_THREAD_ALREADY_BOUND$"):
            reopened.bind(foreign_host,alternate)
        self.assertEqual(reopened.target(self.host,"R","T"),self.target)
        self.assertEqual(reopened.bind(foreign_host,replace(alternate,host="other"))["run"],"Neighbor")

    def test_legacy_thread_collision_disables_activity_and_exact_stop(self):
        from dataclasses import asdict
        from dreaming_slp.store import canonical

        alternate=self.another_run()
        self.registry.bind(self.host,self.target)
        with self.store.transaction() as db:
            db.execute("INSERT INTO native_targets VALUES(?,?,?,?,?,?,'active')",
                (alternate.run,alternate.task,alternate.host,alternate.adapter,alternate.agent,canonical(asdict(alternate))))
        reopened=NativeRegistry(Store(self.store.path))
        with self.assertRaisesRegex(Rejected,"^NATIVE_THREAD_AMBIGUOUS$"):
            reopened.target(self.host,"R","T")
        self.assertEqual(self.supervisor_request(lambda _:self.fail("must not read"))["nativeActivity"]["status"],"UNAVAILABLE")
        self.send("lead","StopPeer",taskId="T",peer="peer",attempt=1)
        stopper=Principal("worker",self.host.grants | {"native.stop@run/R"})
        with self.assertRaisesRegex(Rejected,"^STOP_TARGET_UNVERIFIED$"):
            reopened.target_for_peer_stop(stopper,"R","T",1)
