from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.providers import Binding, LeaseReceipt, Leases, continuity
from dreaming_slp.store import Principal, Rejected, Store


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.initial = Binding("R", "T", "E", "W", "codex", "thread-a", "account-a", 1)
        self.next = replace(self.initial, account="account-b", generation=2)

    def check(self, binding, private=True, verified=True):
        return continuity(self.initial, binding, expected_account="account-b", expected_generation=2,
                          challenge_match=private, native_readback=verified)

    def test_switch_gates_on_same_owner_account_thread_and_memory(self):
        self.assertEqual(self.check(self.next), "native_verified")
        self.assertEqual(self.check(replace(self.next, thread="thread-b")), "logical_only")
        self.assertEqual(self.check(self.next, private=False), "unverified")
        self.assertEqual(self.check(self.next, verified=False), "unverified")
        self.assertEqual(self.check(replace(self.next, account="wrong")), "unverified")

    def test_stale_generation_and_reassignment_fail(self):
        with self.assertRaisesRegex(Rejected, "STALE_GENERATION"):
            self.check(self.initial)
        with self.assertRaisesRegex(Rejected, "OWNERSHIP_MISMATCH"):
            self.check(replace(self.next, worktree="different"))

    def test_single_slot_and_exact_release(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store = Store(Path(folder.name) / "db.sqlite")
        actor = Principal("worker", frozenset(f"{verb}@run/{run}" for verb in ("create", "account.lease") for run in ("R", "S")))
        leases = Leases(store)
        competitor = replace(self.initial, run="S")
        for binding in (self.initial, competitor):
            store.execute(actor, stream="run/" + binding.run, action="create", key="a", expected_version=0,
                          generation=1, payload={}, apply=lambda db, s, p: ({}, {}, None, False))
        def claim(binding):
            try:
                return (binding, leases.acquire(actor, binding, now=1, expires=20))
            except Rejected as exc:
                return (binding, str(exc))
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(claim, (self.initial, competitor)))
        (winner, receipt), = [(b, result) for b, result in results if isinstance(result, LeaseReceipt)]
        loser, = [b for b, result in results if result == "LEASE_UNAVAILABLE"]
        self.assertEqual(receipt.expires,20)
        self.assertFalse(leases.release(actor, loser, receipt))
        self.assertTrue(leases.release(actor, winner, receipt))

    def test_expired_release_cannot_remove_reacquired_slot_with_identical_binding(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "db.sqlite"
            store = Store(path)
            actor = Principal("holder", frozenset({"create@run/R", "account.lease@run/R"}))
            other = Principal("other", actor.grants)
            store.execute(actor,stream="run/R",action="create",key="a",expected_version=0,generation=1,payload={},
                          apply=lambda db,s,p: ({},{},None,False))
            leases=Leases(store)
            old=leases.acquire(actor,self.initial,now=1,expires=3)
            self.assertEqual(leases.acquire(actor,self.initial,now=2,expires=7),old)
            with self.assertRaisesRegex(Rejected,"LEASE_UNAVAILABLE"):
                leases.acquire(other,self.initial,now=2,expires=7)
            with self.assertRaisesRegex(Rejected,"LEASE_UNAVAILABLE"):
                leases.acquire(actor,replace(self.initial,thread="foreign"),now=2,expires=7)
            reopened=Leases(Store(path))
            current=reopened.acquire(actor,self.initial,now=3,expires=9)
            self.assertNotEqual(current.lease_id,old.lease_id)
            self.assertFalse(leases.release(actor,self.initial,old))
            self.assertFalse(leases.release(other,self.initial,current))
            self.assertEqual(leases.acquire(actor,self.initial,now=4,expires=10),current)
            self.assertTrue(reopened.release(actor,self.initial,current))

    def test_active_legacy_lease_remains_exclusive_until_original_expiry(self):
        with tempfile.TemporaryDirectory() as folder:
            store=Store(Path(folder)/"legacy.sqlite")
            actor=Principal("holder",frozenset({"create@run/R","account.lease@run/R"}))
            store.execute(actor,stream="run/R",action="create",key="a",expected_version=0,generation=1,payload={},
                          apply=lambda db,s,p: ({},{},None,False))
            with store.transaction() as db:
                db.execute("CREATE TABLE provider_leases(provider TEXT, account TEXT, run TEXT, task TEXT, peer TEXT, "
                           "generation INTEGER, expires INTEGER, PRIMARY KEY(provider,account))")
                db.execute("INSERT INTO provider_leases VALUES('codex','account-a','R','T','E',1,3)")
            leases=Leases(store)
            with self.assertRaisesRegex(Rejected,"LEASE_UNAVAILABLE"):
                leases.acquire(actor,self.initial,now=2,expires=10)
            current=leases.acquire(actor,self.initial,now=3,expires=10)
            self.assertTrue(leases.release(actor,self.initial,current))

    def test_renewal_is_single_winner_and_terminal_run_cannot_extend_a_lease(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"db.sqlite"
            store=Store(path)
            actor=Principal("holder",frozenset({"create@run/R","stop@run/R","account.lease@run/R"}))
            store.execute(actor,stream="run/R",action="create",key="a",expected_version=0,generation=1,payload={},
                          apply=lambda db,s,p: ({},{},None,False))
            leases=Leases(store)
            old=leases.acquire(actor,self.initial,now=1,expires=8)
            with self.assertRaisesRegex(Rejected,"LEASE_RENEWAL_WINDOW"):
                leases.renew(actor,self.initial,old,now=8,expires=20)

            def renew(expires):
                try:
                    return Leases(Store(path)).renew(actor,self.initial,old,now=2,expires=expires)
                except Rejected as exc:
                    return str(exc)

            with ThreadPoolExecutor(2) as pool:
                results=list(pool.map(renew,(10,12)))
            latest,=[item for item in results if type(item) is LeaseReceipt]
            self.assertIn("STALE_LEASE_RECEIPT",results)
            self.assertFalse(leases.release(actor,self.initial,old))
            self.assertEqual(leases.acquire(actor,self.initial,now=3,expires=99),latest)
            store.execute(actor,stream="run/R",action="stop",key="b",expected_version=1,generation=1,payload={},
                          apply=lambda db,s,p: ({"stopped":True},{},None,True))
            with self.assertRaisesRegex(Rejected,"STALE_GENERATION"):
                leases.renew(actor,self.initial,latest,now=3,expires=20)
            # Release is allowed after stop only for cleanup of the exact old slot.
            self.assertTrue(leases.release(actor,self.initial,latest))

    def test_acquisition_and_rotation_are_not_valid_before_their_persisted_issue_time(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "db.sqlite"
            store = Store(path)
            actor = Principal("holder", frozenset({"create@run/R", "account.lease@run/R"}))
            store.execute(actor, stream="run/R", action="create", key="a", expected_version=0,
                          generation=1, payload={}, apply=lambda db, s, p: ({}, {}, None, False))
            leases = Leases(store)
            original = leases.acquire(actor, self.initial, now=20, expires=40)
            with self.assertRaisesRegex(Rejected, "LEASE_UNAVAILABLE"):
                leases.acquire(actor, self.initial, now=19, expires=40)
            with self.assertRaisesRegex(Rejected, "STALE_LEASE_RECEIPT"):
                leases.renew(actor, self.initial, original, now=19, expires=50)
            rotated = leases.renew(actor, self.initial, original, now=25, expires=50)
            reopened = Leases(Store(path))
            for invalid, time in ((original, 25), (rotated, 24), (rotated, 50)):
                with self.assertRaisesRegex(Rejected, "MIGRATION_LEASE_UNAVAILABLE"), store.transaction() as db:
                    reopened.assert_active(actor, self.initial, invalid, now=time, connection=db)
            with store.transaction() as db:
                reopened.assert_active(actor, self.initial, rotated, now=25, connection=db)

    def test_live_lease_without_a_known_issue_time_is_not_automatically_reactivated(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "db.sqlite")
            actor = Principal("holder", frozenset({"create@run/R", "account.lease@run/R"}))
            store.execute(actor, stream="run/R", action="create", key="a", expected_version=0,
                          generation=1, payload={}, apply=lambda db, s, p: ({}, {}, None, False))
            leases = Leases(store)
            old = leases.acquire(actor, self.initial, now=20, expires=40)
            with store.transaction() as db:
                db.execute("UPDATE provider_leases SET issued_at=NULL")
            with self.assertRaisesRegex(Rejected, "MIGRATION_LEASE_UNAVAILABLE"), store.transaction() as db:
                leases.assert_active(actor, self.initial, old, now=30, connection=db)
            with self.assertRaisesRegex(Rejected, "LEASE_UNAVAILABLE"):
                leases.acquire(actor, self.initial, now=30, expires=50)
            fresh = leases.acquire(actor, self.initial, now=40, expires=50)
            self.assertNotEqual(fresh.lease_id, old.lease_id)
