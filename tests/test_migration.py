from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.migration import Migrations
from dreaming_slp.providers import Binding
from dreaming_slp.store import Principal, Store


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

    def test_stop_before_late_provider_callback_fences_migration(self):
        Kernel(self.store).command(self.actor,"R","StopRun",{"version":4,"generation":1,"key":"stop","payload":{}})
        self.api = Migrations(Store(self.path))
        self.assertEqual(self.check(self.target), {"state":"fenced","verdict":None})
