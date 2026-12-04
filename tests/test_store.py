import concurrent.futures
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.store import Principal, Rejected, Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "store.sqlite"
        self.store = Store(self.path)
        self.actor = Principal("lead", frozenset(f"{a}@task/T" for a in ["assign", "stop", "read"]))

    def command(self, key="a", payload=None, action="assign", version=0, generation=1, apply=None, actor=None):
        return self.store.execute(actor or self.actor, stream="task/T", action=action, key=key,
                                  expected_version=version, generation=generation,
                                  payload={"owner": "peer"} if payload is None else payload,
                                  apply=apply or (lambda db, s, p: (p, p, {"kind": "launch"}, False)))

    def test_retry_after_restart_and_no_duplicate_event(self):
        first = self.command()
        self.store = Store(self.path)
        self.assertEqual(self.command(), first)
        self.assertEqual(len(self.store.events(self.actor, "task/T")), 1)
        self.assertEqual(self.store.snapshot(self.actor, "task/T")["state"], {"owner": "peer"})

    def test_replay_with_different_payload_fails(self):
        self.command()
        with self.assertRaisesRegex(Rejected, "IDEMPOTENCY_CONFLICT"):
            self.command(payload={"owner": "other"})

    def test_competing_writers_get_one_winner(self):
        def submit(key):
            try:
                return self.command(key)["sequence"]
            except Rejected as exc:
                return str(exc)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(submit, ("a", "b")))
        self.assertCountEqual(outcomes, [1, "VERSION_CONFLICT"])

    def test_replay_checks_current_grants(self):
        self.command()
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.command(actor=Principal("lead", frozenset()))
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.store.events(self.actor, "task/OTHER")

    def test_transaction_rollback_after_fault(self):
        def fault(db, state, payload):
            db.execute("INSERT INTO effects VALUES ('x','task/T',1,'{}','pending',NULL)")
            raise RuntimeError("injected")
        with self.assertRaises(RuntimeError):
            self.command(apply=fault)
        self.assertEqual(self.store.events(self.actor, "task/T"), [])
        with self.store.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM effects").fetchone()[0], 0)
        self.assertEqual(self.command()["sequence"], 1)

    def test_stop_reopens_with_fence(self):
        first = self.command()
        stop = self.command(action="stop", version=1, apply=lambda db, s, p: (s, {}, None, True))
        self.assertEqual(stop["generation"], 2)
        self.store = Store(self.path)
        with self.assertRaisesRegex(Rejected, "STALE_GENERATION"):
            self.command(key="stale", version=2)
        with self.store.transaction() as db:
            self.assertEqual(db.execute("SELECT state FROM effects WHERE id=?", (first["effectId"],)).fetchone()[0], "fenced")
