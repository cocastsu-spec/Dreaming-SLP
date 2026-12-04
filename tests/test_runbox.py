from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from dreaming_slp.runbox import Runbox, RunboxError


@unittest.skipUnless(shutil.which("git"), "Git required")
class RunboxTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "seed").write_text("base", encoding="utf-8")
        self.git("add", "seed")
        self.git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "base")
        self.commit = self.git("rev-parse", "HEAD")
        self.box = Runbox(self.repo, root / "runboxes")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def test_isolated_worktree_dataset_and_environment(self):
        a, b = (self.box.allocate(key, self.commit) for key in ("a", "b"))
        (a / "seed").write_text("a", encoding="utf-8")
        (b / "seed").write_text("b", encoding="utf-8")
        script = "from pathlib import Path; import os; print(Path('seed').read_text()); print(os.environ['DREAMING_SLP_DATA_DIR'])"
        for key, path in (("a", a), ("b", b)):
            result = self.box.run_python(key, ["-c", script])
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.splitlines(), [key, str(path.parent / "data")])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.box.release_worktree("a")["status"], "retained")
        self.assertTrue(a.is_dir())

    def test_tier_fails_closed_and_clean_release_retains_data(self):
        with self.assertRaisesRegex(RunboxError, "UNSUPPORTED"):
            self.box.allocate("unsupported", self.commit, tier="sandbox")
        self.assertFalse((self.box.root / "unsupported").exists())
        work = self.box.allocate("clean", self.commit)
        (work.parent / "data" / "evidence").write_text("proof", encoding="utf-8")
        self.assertEqual(self.box.release_worktree("clean"), {"status": "released", "dataRetained": True})
        self.assertFalse(work.exists())
        self.assertEqual((work.parent / "data" / "evidence").read_text(encoding="utf-8"), "proof")

    def test_traversal_and_unpinned_refs_are_rejected(self):
        with self.assertRaisesRegex(RunboxError, "INVALID_KEY"):
            self.box.allocate("../outside", self.commit)
        with self.assertRaisesRegex(RunboxError, "PINNED_COMMIT"):
            self.box.allocate("inside", "HEAD")

    def test_snapshot_replays_uncommitted_files_and_deletions(self):
        a = self.box.allocate("source", self.commit)
        (a / "seed").unlink()
        (a / "dữ liệu.bin").write_bytes(b"\x00\x98")
        manifest = self.box.snapshot("source")
        restored = self.box.restore("target", manifest)
        self.assertFalse((restored / "seed").exists())
        self.assertEqual((restored / "dữ liệu.bin").read_bytes(), b"\x00\x98")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_wrong_snapshot_digest_is_rejected_before_allocation(self):
        self.box.allocate("source", self.commit)
        manifest = self.box.snapshot("source")
        manifest["entries"][0]["sha256"] = "0" * 64
        with self.assertRaisesRegex(RunboxError, "CHECKSUM_MISMATCH"):
            self.box.restore("target", manifest)
        self.assertFalse((self.box.root / "target").exists())

    def test_restore_never_overwrites_an_existing_allocation(self):
        source = self.box.allocate("source", self.commit)
        target = self.box.allocate("target", self.commit)
        (source / "seed").write_text("snapshot",encoding="utf-8")
        (target / "seed").write_text("keep existing edits",encoding="utf-8")
        with self.assertRaisesRegex(RunboxError,"FRESH_ALLOCATION_REQUIRED"):
            self.box.restore("target",self.box.snapshot("source"))
        self.assertEqual((target/"seed").read_text(encoding="utf-8"),"keep existing edits")

    def test_restore_rejects_file_directory_collision_before_allocating(self):
        self.box.allocate("source",self.commit)
        manifest=self.box.snapshot("source")
        manifest["entries"].append({**manifest["entries"][0],"path":"SEED/subfile"})
        with self.assertRaisesRegex(RunboxError,"PATH_PREFIX_CONFLICT"):
            self.box.restore("target",manifest)
        self.assertFalse((self.box.root/"target").exists())

    def test_release_retains_clean_detached_commit_and_checks_allocation_receipt(self):
        work = self.box.allocate("committed",self.commit)
        subprocess.run(["git","-C",str(work),"-c","user.name=fixture","-c","user.email=fixture@example.invalid",
                        "commit","--allow-empty","-qm","candidate"],check=True)
        self.assertEqual(self.box.release_worktree("committed"),{"status":"retained","reason":"worktree_head_changed"})
        self.assertTrue(work.is_dir())
        clean = self.box.allocate("unverified",self.commit)
        (clean.parent/"allocation.json").write_text("{}",encoding="utf-8")
        with self.assertRaisesRegex(RunboxError,"RECONCILE_REQUIRED"):
            self.box.release_worktree("unverified")
        self.assertTrue(clean.is_dir())


    def test_retry_returns_same_registered_worktree_and_preserves_dirty_edits(self):
        first=self.box.allocate("repeat",self.commit)
        (first/"seed").write_text("uncommitted",encoding="utf-8")
        self.assertEqual(self.box.allocate("repeat",self.commit),first)
        self.assertEqual((first/"seed").read_text(encoding="utf-8"),"uncommitted")
        entries=[line for line in self.git("worktree","list","--porcelain").splitlines() if line.startswith("worktree ")]
        self.assertEqual(len(entries),2)
        folder=self.box.root/"partial"
        folder.mkdir()
        with self.assertRaisesRegex(RunboxError,"RECONCILE_REQUIRED"):
            self.box.allocate("partial",self.commit)
