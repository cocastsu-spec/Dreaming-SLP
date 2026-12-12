from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.migration import Migrations, NativeUnchangedMove
from dreaming_slp.providers import Binding
from dreaming_slp.store import Principal, Rejected, Store


class MigrationTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name) / "db.sqlite"
        self.store = Store(self.path)
        self.api = Migrations(self.store)
        self.actor = Principal("user",frozenset(f"{x}@run/R" for x in (
            "CreateRun","StopRun","migration.manage","migration.attest","account.lease")))
        Kernel(self.store).command(self.actor,"R","CreateRun",{"version":0,"generation":1,"key":"create",
            "payload":{"lead":"L","supervisor":"S","objective":"Local migration fixture"}})
        kernel = Kernel(self.store)
        lead = Principal("L",frozenset({"AddTask@run/R","Assign@run/R"}))
        worker = Principal("worker",frozenset({"ConfirmNativeBinding@run/R"}))
        def command(actor, action, version, payload):
            kernel.command(actor,"R",action,{"version":version,"generation":1,"key":f"{action}-{version}","payload":payload})
        command(lead, "AddTask", 1, {"taskId":"T","criteria":["fixture"],
                 "contract":{"goal":"target","scope":"local","output":"receipt"}})
        command(lead, "Assign", 2, {"taskId":"T","peer":"E","reviewer":"reviewer","worktree":"W"})
        command(worker, "ConfirmNativeBinding", 3, {"taskId":"T","provider":"codex","peer":"E","thread":"native-thread","worktree":"W","attempt":1})
        self.current = Binding("R","T","E","W","codex","native-thread","source",1)
        self.target = replace(self.current,account="target",generation=2)
        self.mid = self.api.begin(self.actor,self.current,target_account="target",session_epoch=2,
                                  operation_key="retry-key")["migrationId"]

    def check(self, after):
        return self.api.commit(self.actor,self.mid,after,marker_equal=True,native_readback=True)

    def test_restore_fences_native_moves_and_copied_lease_before_publication(self):
        from dreaming_slp.checkpoints import Checkpoints
        from dreaming_slp.providers import Leases

        backup = Principal("owner", frozenset({"checkpoint.capture@system","checkpoint.restore@system",
                                               "memory.backup@system"}))
        checkpoints = Checkpoints(self.store, self.path.parent / "backups")
        reservation_binding = replace(self.current, account="target")
        receipt = self.api.leases.acquire(self.actor, reservation_binding, now=10, expires=30)
        checkpoints.capture(backup, "pending")
        before = self.path.read_bytes()
        dest = self.path.with_name("restored.sqlite")
        result = checkpoints.restore(backup, "pending", destination=dest)
        clone = Migrations(Store(dest))
        self.assertEqual(clone.reconcile(self.actor, "R", self.mid),
                         {"migrationId":self.mid,"state":"fenced","verdict":None})
        self.assertEqual(clone.commit(self.actor,self.mid,self.target,marker_equal=True,native_readback=True),
                         {"state":"fenced","verdict":None})
        with self.assertRaisesRegex(Rejected,"^MIGRATION_RESTORE_RECONCILIATION_REQUIRED$"):
            clone.reconcile_unchanged(self.actor, "R", self.mid,
                                       lambda *_: self.fail("restored database must not contact provider"))
        with self.assertRaisesRegex(Rejected,"^MIGRATION_RESTORE_RECONCILIATION_REQUIRED$"):
            clone.begin(self.actor,self.current,target_account="third",session_epoch=3,operation_key="new")
        copied_leases = Leases(Store(dest))
        with self.assertRaisesRegex(Rejected, "^LEASE_UNAVAILABLE$"):
            copied_leases.acquire(self.actor, reservation_binding, now=10, expires=30)
        self.assertFalse(copied_leases.release(self.actor, reservation_binding, receipt))
        self.assertEqual(result["providerMovesNeedingReview"], 1)
        self.assertEqual(result["providerLeasesFenced"], 1)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.api.reconcile(self.actor,"R",self.mid)["state"],"pending")
        self.assertEqual(self.api.leases.acquire(self.actor, reservation_binding, now=10, expires=30),receipt)

    def test_legacy_discovery_cannot_attest_migration_even_at_matching_workspace_and_thread(self):
        # A scoped provider discovery row can legitimately lack creator
        # identity. Matching a displayed workspace and thread is not a bind.
        legacy = {"id":self.current.thread,"cwd":self.current.worktree,"ephemeral":False}
        with self.assertRaisesRegex(Rejected,"^VALIDATION$"):
            self.api.commit(self.actor,self.mid,legacy,marker_equal=False,native_readback=False)
        metadata_only = Principal("observer",frozenset({"migration.manage@run/R"}))
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.api.commit(metadata_only,self.mid,self.target,marker_equal=True,native_readback=True)
        self.assertEqual(self.api.commit(self.actor,self.mid,self.target,marker_equal=True,native_readback=False),
                         {"state":"pending","verdict":"unverified"})
        self.assertEqual(self.api.commit(self.actor,self.mid,self.target,marker_equal=False,native_readback=True),
                         {"state":"pending","verdict":"unverified"})
        self.assertEqual(self.api.reconcile(self.actor,"R",self.mid)["state"],"pending")
        self.assertEqual(self.check(self.target),{"state":"completed","verdict":"native_verified"})

    def test_new_thread_never_claims_native_and_durable_duplicate(self):
        fork = replace(self.target,thread="fork")
        expected = {"state":"completed","verdict":"logical_only"}
        self.assertEqual(self.check(fork), expected)
        self.api = Migrations(Store(self.path))
        self.assertEqual(self.check(fork), expected)
        with self.assertRaisesRegex(Rejected,"READBACK_CONFLICT"):
            self.check(replace(fork,thread="different-peer-thread"))
        with self.assertRaisesRegex(Rejected,"MIGRATION_RECONCILIATION_REQUIRED"):
            self.api.begin(self.actor,self.current,target_account="third",session_epoch=3,operation_key="next")

    def test_failback_requires_exact_last_verified_account_and_epoch_after_restart(self):
        self.assertEqual(self.check(self.target),{"state":"completed","verdict":"native_verified"})
        self.api = Migrations(Store(self.path))
        with self.assertRaisesRegex(Rejected,"STALE_MIGRATION_SOURCE"):
            self.api.begin(self.actor,self.current,target_account="third",session_epoch=3,operation_key="old-source")
        with self.assertRaisesRegex(Rejected,"STALE_MIGRATION_SOURCE"):
            self.api.begin(self.actor,replace(self.target,generation=1),target_account="source",session_epoch=3,
                           operation_key="old-epoch")
        rollback=self.api.begin(self.actor,self.target,target_account="source",session_epoch=3,operation_key="failback")
        next_source=replace(self.current,generation=3)
        self.assertEqual(self.api.commit(self.actor,rollback["migrationId"],next_source,marker_equal=True,native_readback=True),
                         {"state":"completed","verdict":"native_verified"})
        with self.assertRaisesRegex(Rejected,"STALE_MIGRATION_SOURCE"):
            self.api.begin(self.actor,self.target,target_account="third",session_epoch=4,operation_key="old-target")

    def test_stop_before_late_provider_callback_fences_migration(self):
        self.assertEqual(self.api.reconcile(self.actor,"R",self.mid)["state"],"pending")
        Kernel(self.store).command(self.actor,"R","StopRun",{"version":4,"generation":1,"key":"stop","payload":{}})
        self.api = Migrations(Store(self.path))
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.api.reconcile(self.actor,"foreign",self.mid)
        self.assertEqual(self.api.reconcile(self.actor,"R",self.mid),
                         {"migrationId":self.mid,"state":"fenced","verdict":None})
        self.assertEqual(self.check(self.target), {"state":"fenced","verdict":None})
        self.assertEqual(Migrations(Store(self.path)).reconcile(self.actor,"R",self.mid)["state"],"fenced")
        with self.assertRaisesRegex(Rejected,"STOPPED"):
            self.api.reconcile_unchanged(self.actor,"R",self.mid,
                                         lambda *_:self.fail("must not call provider after Stop"))

    def advance_attempt(self):
        kernel=Kernel(self.store)

        def send(subject, action, version, **payload):
            principal=Principal(subject,frozenset({f"{action}@run/R"}))
            return kernel.command(principal,"R",action,{
                "version":version,"generation":1,"key":str(version),"payload":payload})

        proof="a"*64
        send("E","Handback",4,taskId="T",attempt=1,digest=proof,evidence=["candidate"])
        send("reviewer","Review",5,taskId="T",attempt=1,digest=proof,checks={"fixture":False},findings=["fix"])
        send("L","RequestRevision",6,taskId="T",attempt=1,digest=proof)
        send("worker","ConfirmNativeBinding",7,taskId="T",attempt=2,peer="E",worktree="W",provider="codex",thread="native-thread")

    def test_attempt_change_fences_late_readback_but_does_not_retry_uncertain_native_move(self):
        self.advance_attempt()
        self.assertEqual(self.api.reconcile(self.actor,"R",self.mid)["state"],"fenced")
        self.assertEqual(self.check(self.target),{"state":"fenced","verdict":None})
        with self.assertRaisesRegex(Rejected,"MIGRATION_RECONCILIATION_REQUIRED"):
            self.api.begin(self.actor,self.current,target_account="third",session_epoch=3,operation_key="replay-new")
        for proof_row in (
            NativeUnchangedMove("other-move",self.current,False,False),
            NativeUnchangedMove(self.mid,self.target,False,False),
            NativeUnchangedMove(self.mid,self.current,True,False),
            NativeUnchangedMove(self.mid,self.current,False,True),
        ):
            with self.assertRaisesRegex(Rejected,"NATIVE_RECONCILIATION_UNVERIFIED"):
                self.api.reconcile_unchanged(self.actor,"R",self.mid,lambda *_:proof_row)
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.api.reconcile_unchanged(Principal("observer",frozenset({"migration.manage@run/R"})),"R",self.mid,
                                         lambda *_:self.fail("must authenticate attestation first"))
        unchanged=self.api.reconcile_unchanged(self.actor,"R",self.mid,
                                              lambda mid,binding:NativeUnchangedMove(mid,binding,False,False))
        self.assertEqual(unchanged,{"migrationId":self.mid,"state":"reconciled","verdict":"native_unchanged"})
        self.api=Migrations(Store(self.path))
        self.assertEqual(self.api.reconcile(self.actor,"R",self.mid),unchanged)
        self.assertEqual(self.check(self.target),{"state":"fenced","verdict":None})
        next_move=self.api.begin(self.actor,self.current,target_account="third",session_epoch=3,operation_key="new-intent")
        self.assertEqual(next_move["state"],"pending")
        self.assertNotEqual(next_move["migrationId"],self.mid)

    def test_stop_during_readback_cannot_clear_a_fence(self):
        self.advance_attempt()
        self.api.reconcile(self.actor,"R",self.mid)

        def stop_during_readback(mid,binding):
            Kernel(self.store).command(self.actor,"R","StopRun",{
                "version":8,"generation":1,"key":"during-proof","payload":{}})
            return NativeUnchangedMove(mid,binding,False,False)

        with self.assertRaisesRegex(Rejected,"STOPPED"):
            self.api.reconcile_unchanged(self.actor,"R",self.mid,stop_during_readback)
        self.assertEqual(self.api.reconcile(self.actor,"R",self.mid)["state"],"fenced")

    def test_restored_store_cannot_consume_inflight_reconciliation_readback(self):
        self.advance_attempt()
        self.api.reconcile(self.actor,"R",self.mid)
        calls = []

        def restore_during_readback(mid,binding):
            calls.append(mid)
            restorer = Principal("restorer",frozenset({"checkpoint.restore@system"}))
            self.store.rotate_restored_instance(restorer)
            return NativeUnchangedMove(mid,binding,False,False)

        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            self.api.reconcile_unchanged(self.actor,"R",self.mid,restore_during_readback)
        self.assertEqual(calls,[self.mid])
        self.assertEqual(self.api.reconcile(self.actor,"R",self.mid)["state"],"fenced")
        reopened = Migrations(Store(self.path))
        fresh = reopened.reconcile_unchanged(self.actor,"R",self.mid,
                    lambda mid,binding:NativeUnchangedMove(mid,binding,False,False))
        self.assertEqual(fresh["state"],"reconciled")

    def test_reconciliation_cannot_clear_a_changed_request_with_same_source(self):
        self.advance_attempt()
        self.api.reconcile(self.actor,"R",self.mid)

        def replace_move_during_readback(mid,binding):
            with self.store.transaction() as db:
                db.execute("UPDATE provider_moves SET account='different-target' WHERE id=?",(mid,))
            return NativeUnchangedMove(mid,binding,False,False)

        with self.assertRaisesRegex(Rejected,"^STALE_RECONCILIATION$"):
            self.api.reconcile_unchanged(self.actor,"R",self.mid,replace_move_during_readback)
        self.assertEqual(self.api.reconcile(self.actor,"R",self.mid)["state"],"fenced")

    def test_reserved_move_checks_same_active_target_receipt_inside_commit(self):
        self.check(self.target)
        lease=self.api.leases.acquire(self.actor,self.current,now=1,expires=5)
        move=self.api.begin(self.actor,self.target,target_account="source",session_epoch=3,
                            operation_key="reserved",reservation=lease,now=2)
        observed=replace(self.current,generation=3)
        with self.assertRaisesRegex(Rejected,"VALIDATION"):
            self.api.commit(self.actor,move["migrationId"],observed,marker_equal=True,native_readback=True)
        with self.assertRaisesRegex(Rejected,"MIGRATION_LEASE_UNAVAILABLE"):
            self.api.commit(self.actor,move["migrationId"],observed,marker_equal=True,native_readback=True,now=5)
        self.assertEqual(self.api.reconcile(self.actor,"R",move["migrationId"])["state"],"pending")

    def test_expired_move_keeps_target_exclusive_until_native_unchanged_readback(self):
        self.check(self.target)
        lease = self.api.leases.acquire(self.actor,self.current,now=1,expires=5)
        mid = self.api.begin(self.actor,self.target,target_account="source",session_epoch=3,
                             operation_key="expire",reservation=lease,now=2)["migrationId"]
        other = Principal("other",frozenset({"CreateRun@run/Second","account.lease@run/Second"}))
        Kernel(self.store).command(other,"Second","CreateRun",{"version":0,"generation":1,"key":"create",
            "payload":{"lead":"L","supervisor":"S","objective":"Isolated capacity test"}})
        target = replace(self.current,run="Second")
        self.api = Migrations(Store(self.path))
        self.assertEqual(self.api.reconcile(self.actor,"R",mid,now=4)["state"],"pending")
        with self.assertRaisesRegex(Rejected,"^LEASE_UNAVAILABLE$"):
            self.api.leases.acquire(other,target,now=5,expires=9)
        self.assertEqual(self.api.reconcile(self.actor,"R",mid,now=5)["state"],"fenced")
        # Clock expiry and provider fencing are not as strong as native unchanged proof.
        with self.assertRaisesRegex(Rejected,"^LEASE_UNAVAILABLE$"):
            self.api.leases.acquire(other,target,now=6,expires=9)
        self.api.leases.acquire(other,replace(target,account="unrelated"),now=6,expires=9)
        self.assertEqual(self.api.commit(self.actor,mid,replace(self.current,generation=3),
                                       marker_equal=True,native_readback=True,now=6)["state"],"fenced")
        self.api.reconcile_unchanged(self.actor,"R",mid,
            lambda request, original: NativeUnchangedMove(request, original, False, False))
        self.assertEqual(self.api.leases.acquire(other,target,now=6,expires=9).expires,9)

    def test_active_reserved_move_can_commit_after_restart(self):
        self.check(self.target)
        lease=self.api.leases.acquire(self.actor,self.current,now=1,expires=8)
        move=self.api.begin(self.actor,self.target,target_account="source",session_epoch=3,
                            operation_key="reserved",reservation=lease,now=2)
        self.api=Migrations(Store(self.path))
        self.assertEqual(self.api.commit(self.actor,move["migrationId"],replace(self.current,generation=3),
                                        marker_equal=True,native_readback=True,now=4),
                         {"state":"completed","verdict":"native_verified"})

    def test_replacement_lease_cannot_authorize_a_move_that_used_an_older_receipt(self):
        self.check(self.target)
        lease=self.api.leases.acquire(self.actor,self.current,now=1,expires=5)
        move=self.api.begin(self.actor,self.target,target_account="source",session_epoch=3,
                            operation_key="reserved",reservation=lease,now=2)
        updated=self.api.leases.renew(self.actor,self.current,lease,now=3,expires=7)
        observed=replace(self.current,generation=3)
        with self.assertRaisesRegex(Rejected,"MIGRATION_LEASE_UNAVAILABLE"):
            self.api.commit(self.actor,move["migrationId"],observed,marker_equal=True,native_readback=True,now=4)
        with self.assertRaisesRegex(Rejected,"IDEMPOTENCY_CONFLICT"):
            self.api.begin(self.actor,self.target,target_account="source",session_epoch=3,
                           operation_key="reserved",reservation=updated,now=4)

    def test_leased_move_holds_same_task_revision_but_not_neighbor_or_stop(self):
        from dreaming_slp.dispatch import Dispatcher, NativeLaunch, NativePeerStop

        self.check(self.target)
        lease = self.api.leases.acquire(self.actor,self.current,now=1,expires=8)
        move = self.api.begin(self.actor,self.target,target_account="source",session_epoch=3,
                              operation_key="hold",reservation=lease,now=2)
        kernel = Kernel(self.store)
        def send(subject, action, version, **payload):
            principal = Principal(subject,frozenset({action+"@run/R"}))
            return kernel.command(principal,"R",action,{"version":version,"generation":1,"key":f"{action}-{version}","payload":payload})
        proof = "b"*64
        send("E","Handback",4,taskId="T",attempt=1,digest=proof,evidence=["candidate"])
        send("reviewer","Review",5,taskId="T",attempt=1,digest=proof,checks={"fixture":False},findings=["fix"])
        with self.assertRaisesRegex(Rejected,"^MIGRATION_DISPATCH_HELD$"):
            send("L","RequestRevision",6,taskId="T",attempt=1,digest=proof)
        send("L","AddTask",6,taskId="T2",criteria=["test"],
             contract={"goal":"independent","scope":"local","output":"report"})
        send("L","Assign",7,taskId="T2",peer="neighbor",reviewer="reviewer",worktree="W2")
        host = Principal("host",frozenset({"dispatch@run/R","ConfirmNativeBinding@run/R","ConfirmPeerStop@run/R"}))
        called = []
        def start(req):
            called.append(req["taskId"])
            return NativeLaunch(req["effectId"],req["peer"],req["worktree"],"codex","neighbor-thread",True)
        dispatcher = Dispatcher(Store(self.path))
        self.assertEqual(dispatcher.launch_once(host,"R",start)["status"],"applied")
        self.assertEqual(called,["T2"])
        send("L","StopPeer",9,taskId="T",peer="E",attempt=1)
        stopped = []
        def stop(req):
            stopped.append(req["peer"])
            return NativePeerStop(req["effectId"],req["peer"],req["worktree"],req["attempt"],req["binding"],True)
        self.assertEqual(dispatcher.stop_peer_once(host,"R",stop)["status"],"applied")
        self.assertEqual(stopped,["E"])
        observed = replace(self.current,generation=3)
        reopened = Store(self.path)
        api = Migrations(reopened)
        self.assertEqual(api.commit(self.actor,move["migrationId"],observed,marker_equal=True,native_readback=True,now=4),
                         {"state":"fenced","verdict":None})
        self.assertEqual(api.reconcile(self.actor,"R",move["migrationId"])["state"],"fenced")
        # A late synthetic ACK after restart may not dispatch a revision or
        # send a second Stop. The unrelated peer was already serviced once.
        restarted = Dispatcher(reopened)
        self.assertEqual(restarted.launch_once(host,"R",start),{"status":"idle"})
        self.assertEqual(restarted.stop_peer_once(host,"R",stop),{"status":"idle"})
        self.assertEqual((called,stopped),(["T2"],["E"]))

    def test_leased_move_cannot_start_during_an_unresolved_native_effect(self):
        from dreaming_slp.effects import Effects

        self.check(self.target)
        host = Principal("host",frozenset({"dispatch@run/R"}))
        active = Effects(self.store).claim(host,"run/R")
        self.assertIsNotNone(active)
        lease = self.api.leases.acquire(self.actor,self.current,now=1,expires=8)
        with self.assertRaisesRegex(Rejected,"^MIGRATION_RECONCILIATION_REQUIRED$"):
            self.api.begin(self.actor,self.target,target_account="source",session_epoch=3,
                           operation_key="blocked",reservation=lease,now=2)
        Effects(self.store).confirm(host,active,"not_applied")
        self.assertEqual(self.api.begin(self.actor,self.target,target_account="source",session_epoch=3,
                                       operation_key="blocked",reservation=lease,now=3)["state"],"pending")

    def test_runtime_records_exact_continuity_once_with_no_native_subject_data(self):
        from dreaming_slp.runtime import LocalRuntime

        runtime = LocalRuntime(self.path)
        api = runtime.migrations
        view = Principal("reviewer", frozenset({"trace.read@run/R"}))
        self.assertEqual(api.commit(self.actor,self.mid,self.target,marker_equal=False,native_readback=True),
                         {"state":"pending","verdict":"unverified"})
        self.assertEqual(runtime.telemetry.query(view,"R"),[])
        exact = {"state":"completed","verdict":"native_verified"}
        for _ in range(2):
            self.assertEqual(api.commit(self.actor,self.mid,self.target,marker_equal=True,native_readback=True),exact)
        move = api.begin(self.actor,self.target,target_account="third",session_epoch=3,operation_key="logical")
        fork = replace(self.target,account="third",thread="different-provider-thread",generation=3)
        self.assertEqual(api.commit(self.actor,move["migrationId"],fork,marker_equal=False,native_readback=True),
                         {"state":"completed","verdict":"logical_only"})
        traces = runtime.telemetry.query(view,"R",task="T",attempt=1,generation=1)
        self.assertEqual([(row["kind"],row["mode"],row["operation"]) for row in traces],
                         [("migration","native",self.mid),("migration","logical",move["migrationId"])])
        self.assertEqual(runtime.telemetry.query(view,"R",task="T",attempt=1,generation=3),[])
        for secret in ("different-provider-thread", "native-thread", "third", "target"):
            self.assertNotIn(secret,repr(traces))
        metrics = runtime.telemetry.metrics(view,"R")
        self.assertEqual(metrics["continuity"],{"native":1,"logical":1,"unknown":0,"observations":2})
        self.assertIsNone(metrics["usage"]["total"])
        self.assertIsNone(metrics["cost"]["total"])

    def test_migration_telemetry_runs_after_commit_and_failure_never_replays(self):
        class BrokenSink:
            calls = 0

            def emit(inner, observation):
                inner.calls += 1
                # A second connection must see committed state before exporter.
                with self.store.read_snapshot() as reader:
                    saved = reader.execute("SELECT state FROM provider_moves WHERE id=?",
                                           (observation.operation,)).fetchone()
                    inner.durable = saved["state"]
                raise OSError("fixture collector unavailable")

        sink = BrokenSink()
        api = Migrations(self.store,telemetry=sink)
        exact = {"state":"completed","verdict":"native_verified"}
        for _ in range(2):
            self.assertEqual(api.commit(self.actor,self.mid,self.target,marker_equal=True,native_readback=True),exact)
        self.assertEqual((sink.calls,sink.durable),(1,"completed"))
