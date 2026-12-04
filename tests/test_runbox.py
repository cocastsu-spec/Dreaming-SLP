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
