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
