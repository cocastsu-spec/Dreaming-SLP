from hashlib import sha1
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from scripts.check_source_archive import ArchiveRejected, verify_archive, verify_extracted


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

    def test_extracted_tree_requires_exact_bytes_and_inventory(self):
        self.write("docs/","docs/Tiếng Việt.md")
        destination = self.path.parent.resolve() / "Giải nén thử"
        committed = {}
        with ZipFile(self.path) as archive:
            archive.extractall(destination)
            for entry in archive.infolist():
                if not entry.is_dir():
                    data = archive.read(entry)
                    committed[entry.filename] = sha1(
                        f"blob {len(data)}\0".encode("ascii") + data, usedforsecurity=False
                    ).hexdigest()
        self.assertEqual(verify_extracted(destination,self.candidate,committed),
                         {"status":"PASS","candidate":self.candidate,"files":3,"extractedGitBlobs":"MATCHED"})
        source = destination/"scripts/stage_orca.py"
        source.write_bytes(b"FIXTURE")
        with self.assertRaisesRegex(ArchiveRejected,"^GIT_BLOB_MISMATCH$"):
            verify_extracted(destination,self.candidate,committed)
        source.unlink()
        with self.assertRaisesRegex(ArchiveRejected,"^GIT_TREE_INVENTORY_MISMATCH$"):
            verify_extracted(destination,self.candidate,committed)
        source.write_bytes(b"fixture")
        (destination/"unexpected-private-dir").mkdir()
        with self.assertRaisesRegex(ArchiveRejected,"^GIT_TREE_INVENTORY_MISMATCH$"):
            verify_extracted(destination,self.candidate,committed)

    def test_extracted_tree_rejects_hardlinked_entry(self):
        import os

        self.write()
        destination = self.path.parent.resolve() / "sample"
        with ZipFile(self.path) as archive:
            archive.extractall(destination)
        source = destination/"scripts/stage_orca.py"
        try:
            os.link(source,self.path.parent/"outside")
        except OSError:
            self.skipTest("Hard links unavailable")
        digest = sha1(b"blob 7\0fixture",usedforsecurity=False).hexdigest()
        committed = dict.fromkeys(("scripts/stage_orca.py","orca/orca-plugin.json"),digest)
        with self.assertRaisesRegex(ArchiveRejected,"^UNSUPPORTED_EXTRACTED_MEMBER$"):
            verify_extracted(destination,self.candidate,committed)

    def test_git_archive_must_match_every_committed_blob(self):
        from shutil import which
        import subprocess
        from scripts.check_source_archive import committed_blobs

        git = which("git")
        if not git:
            self.skipTest("Git unavailable")
        git = Path(git).resolve()
        repo = self.path.parent / "checkout"
        repo.mkdir()

        def call(*args):
            return subprocess.check_output([str(git), "-C", str(repo), *args], stderr=subprocess.DEVNULL)

        call("init")
        for name in ("scripts/stage_orca.py", "orca/orca-plugin.json", "note.txt"):
            dest = repo / name
            dest.parent.mkdir(exist_ok=True)
            dest.write_text("$Format:%H$", encoding="utf-8")
        for attribute, denial in (("# none", None), ("note.txt export-ignore", "GIT_TREE_INVENTORY_MISMATCH"),
                                  ("note.txt export-subst", "GIT_BLOB_MISMATCH")):
            with self.subTest(attribute=attribute):
                (repo / ".gitattributes").write_text(attribute + "\n", encoding="utf-8")
                call("add", "--all")
                call("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "-c", "commit.gpgsign=false", "commit", "-m", "fixture")
                head = call("rev-parse", "HEAD").decode("ascii").strip()
                call("-c", "core.autocrlf=false", "-c", "core.eol=lf", "archive", "--format=zip", "--output", str(self.path), head)
                expected = committed_blobs(git, repo, head)
                self.assertEqual(verify_archive(self.path, head)["status"], "PASS")
                if denial:
                    with self.assertRaisesRegex(ArchiveRejected, "^" + denial + "$"):
                        verify_archive(self.path, head, expected_blobs=expected)
                else:
                    self.assertEqual(verify_archive(self.path, head, expected_blobs=expected)["gitBlobs"], "MATCHED")

    def test_archive_verification_ignores_local_git_replacement_refs(self):
        from shutil import which
        import subprocess
        from scripts.check_source_archive import committed_blobs

        git = which("git")
        if not git:
            self.skipTest("Git unavailable")
        git = Path(git).resolve()
        repo = self.path.parent / "checkout"
        repo.mkdir()

        def call(*args):
            return subprocess.check_output([str(git), "-C", str(repo), *args], stderr=subprocess.DEVNULL)

        def commit(value):
            source.write_text(value, encoding="utf-8")
            call("add", "--all")
            call("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-m", "fixture")
            return call("rev-parse", "HEAD").decode("ascii").strip()

        call("init")
        source = repo / "scripts" / "stage_orca.py"
        source.parent.mkdir()
        (repo / "orca").mkdir()
        (repo / "orca" / "orca-plugin.json").write_text("{}", encoding="utf-8")
        intended, substitute = commit("original"), commit("replacement")
        call("replace", intended, substitute)
        self.assertIn(b"replacement", call("show", intended + ":scripts/stage_orca.py"))
        actual = self.path
        call("--no-replace-objects", "archive", "--format=zip", "--output", str(actual), intended)
        expected = committed_blobs(git, repo, intended)
        self.assertEqual(verify_archive(actual, intended, expected_blobs=expected)["gitBlobs"], "MATCHED")
        call("archive", "--format=zip", "--output", str(actual), intended)
        with self.assertRaisesRegex(ArchiveRejected, "^GIT_BLOB_MISMATCH$"):
            verify_archive(actual, intended, expected_blobs=expected)
