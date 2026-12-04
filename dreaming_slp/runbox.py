"""Git worktree backend: file/worktree separation, never an OS sandbox."""
import os
from pathlib import Path
import re
import subprocess
import sys


class RunboxError(Exception):
    pass


_KEY = re.compile(r"[a-zA-Z0-9_-]{1,60}")
_COMMIT = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")


def _git(cwd, *args):
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=45, check=False)
    if done.returncode:
        raise RunboxError(f"git {args[0]} failed (exit {done.returncode})")
    return done.stdout.strip()


class Runbox:
    tiers = frozenset({"worktree"})

    def __init__(self, repo, root):
        self.repo = Path(repo).resolve(strict=True)
        self.root = Path(root).resolve()
        if self.root == self.repo or self.root.is_relative_to(self.repo) or self.repo.is_relative_to(self.root):
            raise RunboxError("SEPARATE_ROOT_REQUIRED")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _dir(self, key, *, create=False):
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise RunboxError("INVALID_KEY")
        path = self.root / key
        if path.resolve() != path:
            raise RunboxError("UNSAFE_PATH")
        if create:
            path.mkdir(mode=0o700)
        return path

    def allocate(self, key, commit, *, tier="worktree"):
        if tier not in self.tiers:
            raise RunboxError("UNSUPPORTED_ISOLATION_TIER")
        if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
            raise RunboxError("PINNED_COMMIT_REQUIRED")
        commit = _git(self.repo, "rev-parse", "--verify", commit + "^{commit}")
        location = self._dir(key, create=True)
        work = location / "work"
        try:
            for name in ("data", "tmp"):
                (location / name).mkdir(mode=0o700)
            _git(self.repo, "worktree", "add", "--detach", str(work), commit)
        except BaseException:
            # Do not delete a Git checkout or files after an uncertain add.
            # Empty folders can be removed; a partial worktree is retained for recovery.
            for path in (location / "tmp", location / "data", location):
                try:
                    path.rmdir()
                except OSError:
                    pass
            raise
        return work

    def run_python(self, key, args, *, timeout=60):
        location = self._dir(key)
        work, tmp, data = (location / name for name in ("work", "tmp", "data"))
        if not all(p.is_dir() and p.resolve() == p for p in (work, tmp, data)):
            raise RunboxError("NOT_READY")
        env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "LANG", "LC_ALL") if k in os.environ}
        env.update({"TEMP": str(tmp), "TMP": str(tmp), "TMPDIR": str(tmp),
                    "DREAMING_SLP_DATA_DIR": str(data), "PYTHONUTF8": "1"})
        return subprocess.run([sys.executable, "-B", *args], cwd=work, env=env, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=timeout, check=False)

    def release_worktree(self, key):
        location = self._dir(key)
        work = location / "work"
        if not work.is_dir() or work.resolve() != work:
            raise RunboxError("NOT_READY")
        if _git(work, "status", "--porcelain", "--untracked-files=all", "--ignored"):
            return {"status": "retained", "reason": "worktree_files_present"}
        _git(self.repo, "worktree", "remove", str(work))
        # Runtime data may be evidence. Never remove it in this operation.
        return {"status": "released", "dataRetained": True}
