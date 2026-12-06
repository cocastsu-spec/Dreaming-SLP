from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from dreaming_slp.checkpoints import Checkpoints
from dreaming_slp.connectors import Connectors, Credential
from dreaming_slp.store import Principal, Rejected, Store


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "store.sqlite"
        self.connectors = Connectors(Store(self.path))
        self.owner = Principal("owner", frozenset({"connector.manage@run/R"}))
        self.worker = Principal("worker", frozenset({"connector.invoke.service@run/R"}))
        self.connectors.configure(self.owner, "service", "R", "vault:fixture")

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
