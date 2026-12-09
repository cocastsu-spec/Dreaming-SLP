import json
from pathlib import Path
import sys
import tempfile
import unittest

from scripts import probe_orca_folder_rollback as proof
from scripts.stage_orca import stage


class ReplacementAssetsTests(unittest.TestCase):
    def test_variants_change_only_manifest_version_and_its_checksum(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            data, old = root/"data",root/"original"
            data.mkdir()
            stage(old,data,Path(sys.executable))
            originals,_ = proof._snapshot(old)
            for index,version in enumerate((proof.NEW,proof.BAD)):
                files = proof.stage_variant(old,root/str(index),version)
                revised = json.loads(files[proof.MANIFEST])
                self.assertEqual(revised.pop("version"),version)
                previous = json.loads(originals[proof.MANIFEST])
                self.assertEqual(previous.pop("version"),proof.OLD)
                self.assertEqual(revised,previous)
            self.assertEqual(proof._snapshot(old)[0],originals)
            with self.assertRaises(ValueError):
                proof.stage_variant(old,root/"unknown","9.9.9")
            self.assertFalse((root/"unknown").exists())
