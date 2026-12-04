from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.migration import Migrations
from dreaming_slp.providers import Binding
from dreaming_slp.store import Principal, Rejected, Store


class MigrationTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name) / "db.sqlite"
        self.store = Store(self.path)
        self.api = Migrations(self.store)
        self.actor = Principal("user",frozenset(f"{x}@run/R" for x in ("CreateRun","StopRun","migration.manage","migration.attest")))
        Kernel(self.store).command(self.actor,"R","CreateRun",{"version":0,"generation":1,"key":"create",
            "payload":{"lead":"L","supervisor":"S","objective":"Local migration fixture"}})
        kernel = Kernel(self.store)
        lead = Principal("L",frozenset({"AddTask@run/R","Assign@run/R"}))
        worker = Principal("worker",frozenset({"ConfirmNativeBinding@run/R"}))
        def command(actor, action, version, payload):
            kernel.command(actor,"R",action,{"version":version,"generation":1,"key":action,"payload":payload})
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

    def test_attempt_change_fences_late_readback_but_does_not_retry_uncertain_native_move(self):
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
        self.assertEqual(self.api.reconcile(self.actor,"R",self.mid)["state"],"fenced")
        self.assertEqual(self.check(self.target),{"state":"fenced","verdict":None})
        with self.assertRaisesRegex(Rejected,"MIGRATION_RECONCILIATION_REQUIRED"):
            self.api.begin(self.actor,self.current,target_account="third",session_epoch=3,operation_key="replay-new")
