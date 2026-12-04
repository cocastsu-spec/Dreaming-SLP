"""Git worktree backend: file/worktree separation, never an OS sandbox."""
import os
import json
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

    def _registered_allocation(self, location, key):
        manifest = location / "allocation.json"
        work = location / "work"
        if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 8192:
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
        try:
            prior = json.loads(manifest.read_text(encoding="utf-8"))
        except (ValueError,OSError) as exc:
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED") from exc
        if (not isinstance(prior,dict) or set(prior)!={"version","key","base","tier","repo"} or
            type(prior["version"]) is not int or prior["version"]!=1 or prior["key"]!=key or
            prior["repo"]!=str(self.repo) or prior["tier"]!="worktree" or
            not isinstance(prior["base"],str) or not _COMMIT.fullmatch(prior["base"])):
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
        if not work.is_dir() or work.resolve()!=work:
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
        common = _git(work,"rev-parse","--path-format=absolute","--git-common-dir")
        expected = _git(self.repo,"rev-parse","--path-format=absolute","--git-common-dir")
        entries = _git(self.repo,"worktree","list","--porcelain","-z").split("\0")
        if Path(common).resolve()!=Path(expected).resolve() or not any(
            item.startswith("worktree ") and Path(item[9:]).resolve()==work for item in entries
        ):
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
        return prior

    def allocate(self, key, commit, *, tier="worktree", reuse=True):
        if tier not in self.tiers:
            raise RunboxError("UNSUPPORTED_ISOLATION_TIER")
        if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
            raise RunboxError("PINNED_COMMIT_REQUIRED")
        commit = _git(self.repo, "rev-parse", "--verify", commit + "^{commit}")
        location = self._dir(key)
        work = location / "work"
        manifest = location / "allocation.json"
        try:
            location.mkdir(mode=0o700)
        except FileExistsError:
            if not reuse:
                raise RunboxError("FRESH_ALLOCATION_REQUIRED")
            if self._registered_allocation(location,key)["base"]!=commit:
                raise RunboxError("ALLOCATION_CONFLICT")
            return work
        try:
            for name in ("data", "tmp"):
                (location/name).mkdir(mode=0o700)
            _git(self.repo,"worktree","add","--detach",str(work),commit)
            # Publish the allocation receipt only after the Git registration succeeds.
            pending=location/"allocation.pending"
            with pending.open("x",encoding="utf-8") as f:
                json.dump({"version":1,"key":key,"base":commit,"tier":tier,"repo":str(self.repo)},f,sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            pending.replace(manifest)
        except BaseException:
            # Never dispose a recorded worktree after an uncertain Git operation.
            for path in (location/"tmp",location/"data",location):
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
        allocation = self._registered_allocation(location,key)
        if _git(work,"rev-parse","HEAD")!=allocation["base"]:
            return {"status":"retained","reason":"worktree_head_changed"}
        if _git(work, "status", "--porcelain", "--untracked-files=all", "--ignored"):
            return {"status": "retained", "reason": "worktree_files_present"}
        _git(self.repo, "worktree", "remove", str(work))
        # Runtime data may be evidence. Never remove it in this operation.
        return {"status": "released", "dataRetained": True}

    def snapshot(self, key, *, max_total=8 * 1024 * 1024):
        """Return a private checkout snapshot; never include ignored files or runtime storage."""
        from base64 import b64encode
        from hashlib import sha256

        if type(max_total) is not int or not 1 <= max_total <= 32 * 1024 * 1024:
            raise RunboxError("SNAPSHOT_LIMIT")
        work = self._dir(key) / "work"
        if not work.is_dir() or work.resolve() != work:
            raise RunboxError("NOT_READY")
        base = _git(work, "rev-parse", "HEAD")

        def paths(*flags):
            result = subprocess.run(["git", "-C", str(work), "ls-files", "-z", *flags],
                                    capture_output=True, check=False, timeout=15)
            if result.returncode:
                raise RunboxError("LIST_FAILED")
            try:
                return set(result.stdout.decode("utf-8").rstrip("\0").split("\0")) - {""}
            except UnicodeError as exc:
                raise RunboxError("UNSUPPORTED_PATH_ENCODING") from exc

        tracked = paths("--cached")
        owned = sorted(tracked | paths("--others", "--exclude-standard"))
        if len(owned) > 10000:
            raise RunboxError("SNAPSHOT_LIMIT")
        entries = []
        remaining = max_total
        for name in owned:
            target = _contained(work, name)
            if target.is_symlink():
                raise RunboxError("UNSUPPORTED_LINK")
            if not target.exists() and name in tracked:
                entries.append({"path": name, "deleted": True})
                continue
            if not target.is_file():
                raise RunboxError("UNSUPPORTED_ENTRY")
            with target.open("rb") as handle:
                data = handle.read(remaining + 1)
            remaining -= len(data)
            if remaining < 0:
                raise RunboxError("SNAPSHOT_LIMIT")
            entries.append({"path": name, "sha256": sha256(data).hexdigest(), "executable": bool(target.stat().st_mode & 0o100),
                            "data": b64encode(data).decode("ascii")})
        index_diff = _git(work, "diff", "--cached", "--name-only")
        if index_diff:
            raise RunboxError("STAGED_STATE_UNSUPPORTED")
        return {"schema": 1, "base": base, "entries": entries}

    def restore(self, key, manifest):
        """Restore into a fresh allocated worktree; validate all data before writing."""
        from base64 import b64decode
        from hashlib import sha256

        if not isinstance(manifest, dict) or set(manifest) != {"schema", "base", "entries"} or manifest["schema"] != 1:
            raise RunboxError("INVALID_MANIFEST")
        if not isinstance(manifest["entries"], list) or len(manifest["entries"]) > 10000:
            raise RunboxError("SNAPSHOT_LIMIT")
        location = self._dir(key) / "work"
        prepared = []
        total = 0
        seen = set()
        for entry in manifest["entries"]:
            if not isinstance(entry, dict):
                raise RunboxError("INVALID_MANIFEST")
            name = entry.get("path")
            target = _contained(location, name)
            if name.casefold() in seen:
                raise RunboxError("DUPLICATE_PATH")
            seen.add(name.casefold())
            if set(entry) == {"path", "deleted"} and entry["deleted"] is True:
                prepared.append((name, None, False))
                continue
            if set(entry) != {"path", "sha256", "executable", "data"} or type(entry["executable"]) is not bool or not isinstance(entry["data"], str):
                raise RunboxError("INVALID_MANIFEST")
            if len(entry["data"]) > 45 * 1024 * 1024:
                raise RunboxError("SNAPSHOT_LIMIT")
            try:
                data = b64decode(entry["data"], validate=True)
            except ValueError as exc:
                raise RunboxError("INVALID_MANIFEST") from exc
            total += len(data)
            if total > 32 * 1024 * 1024:
                raise RunboxError("SNAPSHOT_LIMIT")
            if sha256(data).hexdigest() != entry["sha256"]:
                raise RunboxError("CHECKSUM_MISMATCH")
            prepared.append((name, data, entry["executable"]))
        for path in seen:
            parents = path.split("/")[:-1]
            if any("/".join(parents[:depth]) in seen for depth in range(1,len(parents)+1)):
                raise RunboxError("PATH_PREFIX_CONFLICT")
        work = self.allocate(key, manifest["base"], reuse=False)
        # Check actual base paths again: a real checkout can introduce a symlink/submodule.
        changes = [(_contained(work, name), data, mode) for name, data, mode in prepared]
        if any(target.is_symlink() or (target.exists() and not target.is_file()) for target, _, _ in changes):
            raise RunboxError("UNSUPPORTED_ENTRY")
        for target, data, executable in changes:
            if data is None:
                target.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                if os.name != "nt":
                    target.chmod(0o755 if executable else 0o644)
        return work


def _contained(root, name):
    if not isinstance(name, str) or not name or "\\" in name or any(ord(c) < 32 for c in name):
        raise RunboxError("UNSAFE_PATH")
    parts = name.split("/")
    if any(not p or p in {".", ".."} or p.casefold() == ".git" or p.endswith((".", " ")) or
           any(c in ':*?"<>|' for c in p) or p.split(".", 1)[0].casefold() in {
              "con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
              *(f"lpt{i}" for i in range(1, 10))}
           for p in parts):
        raise RunboxError("UNSAFE_PATH")
    target = root.joinpath(*parts)
    if target.resolve() != target:
        raise RunboxError("UNSAFE_PATH")
    return target
