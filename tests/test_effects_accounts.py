from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.accounts import Observation, select
from dreaming_slp.effects import Effects
from dreaming_slp.store import Principal, Rejected, Store


class EffectsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.sqlite"
        self.store = Store(self.path)
        self.effects = Effects(self.store)
        self.actor = Principal("worker", frozenset(f"{x}@run/R" for x in ("dispatch", "recover", "make", "stop")))
        self.store.execute(self.actor, stream="run/R", action="make", key="a", expected_version=0,
                           generation=1, payload={}, apply=lambda db, s, p: ({}, {}, {"kind": "launch"}, False))

    def test_only_one_claim_and_no_blind_replay_after_restart(self):
        with ThreadPoolExecutor(2) as pool:
            outputs = list(pool.map(lambda _: self.effects.claim(self.actor, "run/R"), range(2)))
        active, = [claim for claim in outputs if claim]
        recovered = Effects(Store(self.path))
        self.assertIsNone(recovered.claim(self.actor, "run/R"))
        self.assertEqual(recovered.quarantine_orphan(self.actor, active), "uncertain")
        self.assertIsNone(recovered.claim(self.actor, "run/R"))

    def test_claim_cannot_be_confirmed_after_stop(self):
        claim = self.effects.claim(self.actor, "run/R")
        self.store.execute(self.actor, stream="run/R", action="stop", key="s", expected_version=1,
                           generation=1, payload={}, apply=lambda db, s, p: ({}, {}, None, True))
        with self.assertRaisesRegex(Rejected, "NEEDS_RECONCILIATION"):
            self.effects.confirm(self.actor, claim, "applied")

    def test_confirmation_requires_grant(self):
        claim = self.effects.claim(self.actor, "run/R")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.effects.confirm(Principal("other", frozenset()), claim, "applied")
        self.assertEqual(self.effects.confirm(self.actor, claim, "applied"), "applied")


class AccountTests(unittest.TestCase):
    def account(self, name, priority, allowance, observed_at=100, **flags):
        return Observation(name, "codex", frozenset({"model"}), priority, allowance, observed_at, **flags)

    def choose(self, *accounts, **kw):
        return select(accounts, provider="codex", model="model", now=110, maximum_age=15, **kw)

    def test_priority_exclusion_and_leased_account(self):
        a = self.account("A", 1, 0)
        b = self.account("B", 2, 3)
        c = self.account("C", 0, 9, excluded=True)
        self.assertEqual(self.choose(a, b, c).account, "B")
        self.assertEqual(self.choose(a, b, c, reserved={"B"}).state, "WAITING_FOR_ACCOUNT")

    def test_waits_for_fresh_positive_observation(self):
        stale = self.account("A", 1, 3, 90)
        empty = self.account("A", 1, 0, 110)
        fresh = self.account("A", 1, 3, 110)
        self.assertIsNone(self.choose(stale).account)
        self.assertIsNone(self.choose(empty).account)
        self.assertEqual(self.choose(fresh).account, "A")
