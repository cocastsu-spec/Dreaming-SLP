from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.providers import Binding, Leases, continuity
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
        winner, = [b for b, result in results if result == 20]
        loser, = [b for b, result in results if result == "LEASE_UNAVAILABLE"]
        self.assertFalse(leases.release(actor, loser))
        self.assertTrue(leases.release(actor, winner))
