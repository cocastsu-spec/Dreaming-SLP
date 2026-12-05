from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from scripts.check_source_archive import ArchiveRejected, verify_archive


class SourceArchiveTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"candidate.zip"
        self.candidate = "a"*40

    def write(self, *members):
        with ZipFile(self.path,"w") as archive:
            archive.comment = self.candidate.encode("ascii")
            for name in ("scripts/stage_orca.py","orca/orca-plugin.json",*members):
                archive.writestr(name,"" if name.endswith("/") else "fixture")

    def test_inventory_accepts_literal_unicode_and_explicit_directory(self):
        self.write("docs/","docs/Tiếng Việt.md")
        self.assertEqual(verify_archive(self.path,self.candidate),
                         {"status":"PASS","candidate":self.candidate,"files":3})

    def test_mismatched_candidate_comment_stops_before_extraction(self):
        self.write()
        with self.assertRaisesRegex(ArchiveRejected,"^ARCHIVE_CANDIDATE_MISMATCH$"):
            verify_archive(self.path,"b"*40)

    def test_alias_and_file_directory_collision_are_not_portable(self):
        for names in (("Docs/one.md","docs/two.md"),("guide","guide/readme.md"),
                      ("Việt.md","Vie\u0323\u0302t.md")):
            with self.subTest(names=names):
                self.write(*names)
                with self.assertRaisesRegex(ArchiveRejected,"^AMBIGUOUS_MEMBER$"):
                    verify_archive(self.path,self.candidate)

    def test_invalid_name_is_not_returned_in_failure(self):
        self.write("private-folder/AUX.md")
        with self.assertRaisesRegex(ArchiveRejected,"^NONPORTABLE_MEMBER$"):
            verify_archive(self.path,self.candidate)
