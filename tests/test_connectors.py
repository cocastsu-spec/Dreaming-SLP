from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from dreaming_slp.checkpoints import Checkpoints
from dreaming_slp.connectors import Connectors, Credential
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "store.sqlite"
        self.connectors = Connectors(Store(self.path))
        self.owner = Principal("owner",frozenset(f"{action}@run/R" for action in
                               ("CreateRun","StopRun","connector.manage")))
        Kernel(self.connectors.store).command(self.owner,"R","CreateRun",{
            "version":0,"generation":1,"key":"create",
            "payload":{"lead":"lead","supervisor":"supervisor","objective":"Local synthetic connector fixture"},
        })
        self.worker = Principal("worker", frozenset({"connector.invoke.service@run/R"}))
        self.connectors.configure(self.owner, "service", "R", "vault:fixture")

    def stop_run(self):
        Kernel(self.connectors.store).command(self.owner,"R","StopRun",{
            "version":1,"generation":1,"key":"stop","payload":{},
        })

    def test_stopped_run_prevents_queue_and_previously_queued_permit_cannot_load_credentials(self):
        permit = self.connectors.queue(self.worker,"service","R")
        self.stop_run()
        restored_process = Connectors(Store(self.path))
        vault, refresh, send = Mock(),Mock(),Mock()
        with self.assertRaisesRegex(Rejected,"^CONNECTOR_RUN_NOT_OPEN$"):
            restored_process.queue(self.worker,"service","R")
        with self.assertRaisesRegex(Rejected,"^CONNECTOR_RUN_NOT_OPEN$"):
            restored_process.call(self.worker,permit,now=1,load=vault,refresh=refresh,send=send)
        for callback in (vault,refresh,send):
            callback.assert_not_called()

    def test_grant_epoch_cannot_substitute_for_the_exact_run_generation(self):
        queued = self.connectors.queue(self.worker,"service","R")
        ahead = replace(queued,run_generation=queued.run_generation+1)
        load = Mock()
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            self.connectors.call(self.worker,ahead,now=1,load=load,refresh=None,send=None)
        load.assert_not_called()

    def test_stop_during_vault_load_blocks_refresh_and_send(self):
        permit = self.connectors.queue(self.worker,"service","R")
        refresh, send = Mock(),Mock()
        def load(_):
            self.stop_run()
            return Credential(0,"synthetic")
        with self.assertRaisesRegex(Rejected,"^CONNECTOR_RUN_NOT_OPEN$"):
            self.connectors.call(self.worker,permit,now=1,load=load,refresh=refresh,send=send)
        refresh.assert_not_called()
        send.assert_not_called()

    def test_stop_during_vault_refresh_blocks_send(self):
        permit = self.connectors.queue(self.worker,"service","R")
        send = Mock()
        def refresh(_):
            self.stop_run()
            return Credential(10,"synthetic")
        with self.assertRaisesRegex(Rejected,"^CONNECTOR_RUN_NOT_OPEN$"):
            self.connectors.call(self.worker,permit,now=1,load=lambda _:Credential(0,"synthetic"),
                                 refresh=refresh,send=send)
        send.assert_not_called()

    def test_connector_configuration_does_not_create_or_authorize_a_run(self):
        owner = Principal("owner",frozenset({"connector.manage@run/missing"}))
        worker = Principal("worker",frozenset({"connector.invoke.service@run/missing"}))
        self.connectors.configure(owner,"service","missing","vault:unused")
        with self.assertRaisesRegex(Rejected,"^CONNECTOR_RUN_NOT_OPEN$"):
            self.connectors.queue(worker,"service","missing")

    def test_revocation_during_refresh_denies_send_and_later_worker(self):
        job = self.connectors.queue(self.worker, "service", "R")
        sends = []
        def refresh(reference):
            self.connectors.revoke(self.owner, "service", "R", epoch=1)
            return Credential(100, "fixture-secret")
        with self.assertRaisesRegex(Rejected, "CREDENTIAL_REVOKED"):
            self.connectors.call(self.worker, job, now=10, load=lambda r: Credential(0,"expired"),
                                 refresh=refresh, send=lambda *a: sends.append(a))
        self.assertEqual(sends, [])
        with self.assertRaisesRegex(Rejected, "CREDENTIAL_REVOKED"):
            Connectors(Store(self.path)).queue(self.worker, "service", "R")

    def test_refreshed_token_only_passes_to_scoped_adapter_and_is_not_saved(self):
        sends = []
        job = self.connectors.queue(self.worker, "service", "R")
        result = self.connectors.call(self.worker, job, now=10, load=lambda r: Credential(0,"expired"),
                        refresh=lambda r: Credential(11, "fixture-secret"),
                        send=lambda token, epoch: (sends.append((token, epoch)) is None))
        self.assertEqual(result, {"status": "dispatched", "epoch": 1})
        self.assertEqual(sends, [("fixture-secret", 1)])
        self.assertNotIn(b"fixture-secret", self.path.read_bytes())
        self.assertNotIn("fixture-secret", repr(Credential(11, "fixture-secret")))
        other = Principal("other", self.worker.grants)
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.connectors.call(other, job, now=10, load=None, refresh=None, send=None)

    def test_restored_connector_never_resolves_old_vault_or_reuses_permits(self):
        curator = Principal("curator",frozenset({"checkpoint.capture@system","checkpoint.restore@system","memory.backup@system"}))
        cp = Checkpoints(self.connectors.store,self.path.parent/"backups")
        before = self.connectors.queue(self.worker,"service","R")
        cp.capture(curator,"before-revoke")
        self.connectors.revoke(self.owner,"service","R",epoch=1)
        self.connectors.configure(self.owner,"service","R","vault:original",expected_epoch=2)
        source = self.connectors.queue(self.worker,"service","R")
        restored_path = self.path.parent/"isolated.sqlite"
        receipt = cp.restore(curator,"before-revoke",destination=restored_path)
        self.assertEqual(receipt["connectorsNeedingAuthorization"],1)
        restored = Connectors(Store(restored_path))
        with restored.store.transaction() as db:
            row = db.execute("SELECT enabled,reference FROM connector_grants").fetchone()
            self.assertEqual(tuple(row),(0,""))
        load = Mock(return_value=Credential(50,"synthetic"))
        refresh = Mock()
        send = Mock(return_value=True)
        def call(service,permit):
            return service.call(self.worker,permit,now=10,load=load,refresh=refresh,send=send)
        with self.assertRaisesRegex(Rejected,"^CREDENTIAL_REVOKED$"):
            call(restored,before)
        with self.assertRaisesRegex(Rejected,"^CREDENTIAL_REVOKED$"):
            restored.queue(self.worker,"service","R")
        restored.configure(self.owner,"service","R","vault:isolated",expected_epoch=2)
        fresh = restored.queue(self.worker,"service","R")
        self.assertEqual(fresh.epoch,source.epoch)  # Same epoch, different store identities.
        for service,permit in ((restored,source),(self.connectors,fresh)):
            with self.assertRaisesRegex(Rejected,"^CREDENTIAL_REVOKED$"):
                call(service,permit)
        for callback in (load,refresh,send):
            callback.assert_not_called()
        self.assertEqual(call(restored,fresh)["status"],"dispatched")
        self.assertEqual(call(self.connectors,source)["status"],"dispatched")
        self.assertEqual([entry.args for entry in load.call_args_list],[("vault:isolated",),("vault:original",)])
        refresh.assert_not_called()
