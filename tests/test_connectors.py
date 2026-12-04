from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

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
