from hashlib import file_digest
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from scripts.export_orca_preview import export
from scripts.stage_orca import stage
from scripts.verify_worker_install import StageVerificationError, _snapshot


class ExportOrcaPreviewTests(unittest.TestCase):
    def test_same_stage_produces_identical_bytes_and_leaves_private_data_out(self):
        with TemporaryDirectory(prefix="Phiên bản thử ") as temp:
            root = Path(temp).resolve()
            plugin, private = root/"gói", root/"private"
            private.mkdir()
            (private/"private.sqlite").write_bytes(b"never include private data")
            stage(plugin,private,Path(sys.executable))
            files, stage_sha = _snapshot(plugin)
            first, second = root/"Thử A.zip", root/"Thử B.zip"
            a,b = export(plugin,first),export(plugin,second)
            self.assertEqual(a,b)
            self.assertEqual(first.read_bytes(),second.read_bytes())
            with ZipFile(first) as bundle, first.open("rb") as binary:
                self.assertEqual(bundle.namelist(),sorted(files))
                self.assertEqual({name:bundle.read(name) for name in bundle.namelist()},files)
                self.assertEqual(a,{"classification":"STAGED_PREVIEW_ONLY","files":len(files),
                                    "stageSha256":stage_sha,"zipSha256":file_digest(binary,"sha256").hexdigest(),
                                    "installedAcceptance":"NOT_RUN"})
            with self.assertRaises(FileExistsError):
                export(plugin,first)
            self.assertEqual(first.read_bytes(),second.read_bytes())
            self.assertEqual((private/"private.sqlite").read_bytes(),b"never include private data")
            with self.assertRaisesRegex(ValueError,"PREVIEW_PATH_UNCONFIRMED"):
                export(plugin,plugin/"inside.zip")

    def test_unknown_and_changed_files_prevent_export_without_creating_archive(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            plugin, private = root/"plugin", root/"data"
            private.mkdir()
            stage(plugin,private,Path(sys.executable))
            out, extra = root/"preview.zip",plugin/"extra.txt"
            extra.write_text("unexpected")
            with self.assertRaises(StageVerificationError):
                export(plugin,out)
            extra.unlink()
            (plugin/"worker"/"main.mjs").write_text("changed after staging")
            with self.assertRaises(StageVerificationError):
                export(plugin,out)
            self.assertFalse(out.exists())
