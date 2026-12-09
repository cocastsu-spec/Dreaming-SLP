from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from scripts.export_orca_preview import export
from scripts.stage_orca import stage
from scripts.verify_orca_preview import StageVerificationError, verify


class VerifyOrcaPreviewTests(unittest.TestCase):
    def test_exact_round_trip_uses_expected_digest_without_extracting(self):
        with TemporaryDirectory(prefix="Gói xác minh ") as temp:
            root = Path(temp).resolve()
            private = root/"private"
            private.mkdir()
            stage(root/"staged",private,Path(sys.executable))
            archive = root/"preview.zip"
            created = export(root/"staged",archive)
            names = set(root.iterdir())
            self.assertEqual(verify(archive,created["zipSha256"].upper()),
                             {**created,"classification":"VERIFIED_STAGED_PREVIEW_ONLY"})
            self.assertEqual(set(root.iterdir()),names)
            with self.assertRaisesRegex(StageVerificationError,"^PREVIEW_ZIP_SHA_MISMATCH$"):
                verify(archive,"0"*64)

    def test_allowlist_and_inside_hashes_are_required_even_with_matching_zip_digest(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            private = root/"private"
            private.mkdir()
            stage(root/"staged",private,Path(sys.executable))
            archive = root/"preview.zip"
            export(root/"staged",archive)
            for defect, reason in (("extra","PREVIEW_ZIP_LAYOUT_UNCONFIRMED"),("changed","FILE_HASH_MISMATCH")):
                with self.subTest(defect=defect):
                    candidate = root/(defect+".zip")
                    with ZipFile(archive) as source, ZipFile(candidate,"w") as out:
                        for info in source.infolist():
                            data = source.read(info)
                            if defect=="changed" and info.filename=="worker/main.mjs":
                                data = b"changed"
                            out.writestr(info,data)
                        if defect=="extra":
                            out.writestr("unexpected.txt",b"extra")
                    with self.assertRaisesRegex(StageVerificationError,"^"+reason+"$"):
                        verify(candidate,sha256(candidate.read_bytes()).hexdigest())
