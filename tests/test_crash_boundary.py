"""Kill real child processes at the three outbox/side-effect boundaries."""
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from dreaming_slp.effects import Claim, Effects
from dreaming_slp.store import Principal, Store

CHILD = r"""
from contextlib import closing
import os, sqlite3, sys
from dreaming_slp.effects import Effects
from dreaming_slp.store import Principal, Store
path, fixture, stage = sys.argv[1:]
a = Principal("worker", frozenset({"dispatch@run/R"}))
db = Store(path)
effects = Effects(db)
if stage == "before-claim":
    os._exit(42)
claim = effects.claim(a, "run/R")
if not claim:
    sys.exit(4)
if stage == "after-claim":
    os._exit(42)
with closing(sqlite3.connect(fixture)) as target, target:
    target.execute("INSERT INTO received VALUES(?)", (claim.effect_id,))
if stage == "after-effect":
    os._exit(42)
effects.confirm(a, claim, "applied")
os._exit(42)
"""


class CrashTests(unittest.TestCase):
    def test_process_exit_does_not_blindly_replay_unknown_writes(self):
        for point, expected_before, expected_after in [
            ("before-claim", 0, 1), ("after-claim", 0, 0), ("after-effect", 1, 1), ("after-confirm", 1, 1)
        ]:
            with self.subTest(point=point), tempfile.TemporaryDirectory() as tmp:
                path, fixture = [Path(tmp) / name for name in ("store.sqlite", "effects.sqlite")]
                with closing(sqlite3.connect(fixture)) as target, target:
                    target.execute("CREATE TABLE received(op TEXT PRIMARY KEY)")
                store = Store(path)
                actor = Principal("worker", frozenset({"create@run/R","dispatch@run/R","recover@run/R"}))
                store.execute(actor, stream="run/R", action="create", key="fixture", expected_version=0,
                              generation=1, payload={}, apply=lambda db, s, p: ({}, {}, {"operation": "fixture-insert"}, False))
                run = lambda stage: subprocess.run([sys.executable,"-c",CHILD,str(path),str(fixture),stage],
                                                   timeout=8, capture_output=True).returncode
                self.assertEqual(run(point), 42)
                with closing(sqlite3.connect(fixture)) as target, target:
                    self.assertEqual(target.execute("SELECT count(*) FROM received").fetchone()[0], expected_before)
                if point == "before-claim":
                    self.assertEqual(run("after-confirm"), 42)
                else:
                    self.assertEqual(run("after-confirm"), 4)
                    with store.transaction() as db:
                        entry = db.execute("SELECT * FROM effects").fetchone()
                    if entry["state"] == "claimed":
                        claim = Claim(entry["id"],entry["stream"],entry["generation"],entry["claim"],{})
                        self.assertEqual(Effects(Store(path)).quarantine_orphan(actor,claim), "uncertain")
                with closing(sqlite3.connect(fixture)) as target, target:
                    self.assertEqual(target.execute("SELECT count(*) FROM received").fetchone()[0], expected_after)
