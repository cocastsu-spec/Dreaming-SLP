from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.checkpoints import Checkpoints
from dreaming_slp.memory import Memory
from dreaming_slp.store import Principal, Rejected, Store


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root/"primary.sqlite")
        self.memory = Memory(self.store)
        self.checkpoints = Checkpoints(self.store,self.root/"backups")
        self.actor = Principal("curator",frozenset({
            "checkpoint.capture@system","checkpoint.restore@system","memory.backup@system","memory.manage@bot/B",
            "memory.read@bot/B","memory.write@bot/B","memory.source.read@source/seed","memory.source.manage@source/seed"
        }))
        self.memory.source(self.actor,source_id="seed",scope="bot/B",reference="synthetic",
                           digest=sha256(b"source").hexdigest())

    def test_restore_applies_independent_deletion_before_exposing_db(self):
        row = self.memory.ingest(self.actor,scope="bot/B",source_id="seed",content="synthetic note",subject="note",kind="semantic")
        self.checkpoints.capture(self.actor,"old")
        self.memory.delete(self.actor,record_id=row["record_id"],scope="bot/B")
        dest = self.root/"restore.sqlite"
        result = self.checkpoints.restore(self.actor,"old",destination=dest)
        self.assertTrue(result["sourceUnchanged"])
        self.assertEqual(Memory(Store(dest)).search(self.actor,query="synthetic",scopes=["bot/B"])["count"],0)
        with self.assertRaisesRegex(Rejected,"RESTORE_DESTINATION_NOT_FRESH"):
            self.checkpoints.restore(self.actor,"old",destination=dest)

    def test_bad_hash_does_not_install_a_database(self):
        self.checkpoints.capture(self.actor,"old")
        source = self.root/"backups"/"old"/"state.sqlite"
        with source.open("ab") as handle:
            handle.write(b"corrupt")
        dest = self.root/"restore.sqlite"
        with self.assertRaisesRegex(Rejected,"CHECKPOINT_CHECKSUM"):
            self.checkpoints.restore(self.actor,"old",destination=dest)
        self.assertFalse(dest.exists())

    def test_restore_keeps_current_source_revocation_without_mutating_original(self):
        item = self.memory.ingest(self.actor,scope="bot/B",source_id="seed",content="protected report",
                                  subject="note",kind="semantic")
        self.checkpoints.capture(self.actor,"old")
        self.memory.source(self.actor,source_id="seed",scope="bot/B",reference="revoked source",
                           digest=sha256(b"source").hexdigest(),enabled=False)
        original = self.store.path.read_bytes()
        dest = self.root/"new.sqlite"
        self.checkpoints.restore(self.actor,"old",destination=dest)
        recovered = Memory(Store(dest))
        self.assertEqual(recovered.search(self.actor,scopes=["bot/B"],query="protected")["count"],0)
        with self.assertRaisesRegex(Rejected,"NOT_FOUND"):
            recovered.fetch(self.actor,record_id=item["record_id"],scopes=["bot/B"])
        with recovered.store.transaction() as db:
            self.assertEqual(tuple(db.execute("SELECT revision,enabled FROM memory_sources").fetchone()),(2,0))
        self.assertEqual(self.store.path.read_bytes(),original)

    def test_restore_stays_private_when_current_source_is_unknown(self):
        self.memory.ingest(self.actor,scope="bot/B",source_id="seed",content="historical report",
                           subject="note",kind="semantic")
        self.checkpoints.capture(self.actor,"old")
        fresh = Store(self.root/"independent.sqlite")
        before = fresh.path.read_bytes()
        snapshot = Checkpoints(fresh,self.root/"backups")
        dest = self.root/"new.sqlite"
        snapshot.restore(self.actor,"old",destination=dest)
        recovered = Memory(Store(dest))
        self.assertEqual(recovered.search(self.actor,scopes=["bot/B"],query="historical")["count"],0)
        self.assertEqual(fresh.path.read_bytes(),before)

    def test_restore_refuses_source_scope_conflict(self):
        self.checkpoints.capture(self.actor,"old")
        with self.store.transaction() as db:
            db.execute("UPDATE memory_sources SET scope='bot/other' WHERE source_id='seed'")
        dest = self.root/"new.sqlite"
        with self.assertRaisesRegex(Rejected,"MEMORY_RECOVERY_AUTHORITY_CONFLICT"):
            self.checkpoints.restore(self.actor,"old",destination=dest)
        self.assertFalse(dest.exists())
