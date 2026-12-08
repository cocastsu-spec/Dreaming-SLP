"""Git worktree backend: file/worktree separation, never an OS sandbox."""
from contextlib import contextmanager
import os
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
from unicodedata import normalize

from .file_identity import same_path_and_handle


class RunboxError(Exception):
    pass


class _OperationBusy(RunboxError):
    pass


_KEY = re.compile(r"[a-zA-Z0-9_-]{1,60}")
_COMMIT = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
_WINDOWS_DEVICE_NAMES = frozenset({
    "con", "prn", "aux", "nul", "conin$", "conout$",
    *(f"{port}{n}" for port in ("com", "lpt") for n in "123456789¹²³"),
})


def _git_env():
    # An inherited GIT_DIR, GIT_INDEX_FILE or GIT_CONFIG_* can silently redirect a read.
    return {key:value for key,value in os.environ.items() if not key.upper().startswith("GIT_")}


# Pin the actual object graph even if the local repo has git-replace refs.
_GIT = ("git", "--no-replace-objects")


def _git(cwd, *args, timeout=45):
    done = subprocess.run([*_GIT, "-C", str(cwd), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, check=False, env=_git_env())
    if done.returncode:
        raise RunboxError(f"git {args[0]} failed (exit {done.returncode})")
    return done.stdout.strip()


def _listed_paths(work, *args):
    result = subprocess.run([*_GIT, "--no-optional-locks", "-C", str(work), "-c", "core.fsmonitor=false", *args],
                            capture_output=True, check=False, timeout=15, env=_git_env())
    if result.returncode:
        raise RunboxError("LIST_FAILED")
    try:
        return set(result.stdout.decode("utf-8").rstrip("\0").split("\0")) - {""}
    except UnicodeError as exc:
        raise RunboxError("UNSUPPORTED_PATH_ENCODING") from exc



def _change_fields(work, *args):
    try:
        result = subprocess.run([*_GIT, "--no-optional-locks", "-C", str(work), "-c", "core.fsmonitor=false", *args],
                                capture_output=True, check=False, timeout=15, env=_git_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RunboxError("CHANGE_LIST_UNAVAILABLE") from exc
    if result.returncode:
        raise RunboxError("CHANGE_LIST_UNAVAILABLE")
    if len(result.stdout)>4*1024*1024:
        raise RunboxError("CHANGE_LIST_LIMIT")
    if not result.stdout:
        return []
    if not result.stdout.endswith(b"\0"):
        raise RunboxError("INVALID_GIT_STATUS")
    try:
        fields=result.stdout[:-1].decode("utf-8").split("\0")
    except UnicodeError as exc:
        raise RunboxError("UNSUPPORTED_PATH_ENCODING") from exc
    if not all(fields):
        raise RunboxError("INVALID_GIT_STATUS")
    return fields

def _git_file_modes(work, *args, index):
    """Git records executable bits that Windows filesystem stat cannot recover."""
    fields = _change_fields(work, *args)
    modes = {}
    for field in fields:
        header, sep, path = field.partition("\t")
        parts = header.split(" ")
        if (not sep or not path or len(parts)!=3 or path in modes or
                parts[0] not in {"100644","100755"} or
                (index and (not _COMMIT.fullmatch(parts[1]) or parts[2]!="0")) or
                (not index and (parts[1]!="blob" or not _COMMIT.fullmatch(parts[2])))):
            raise RunboxError("UNSUPPORTED_ENTRY")
        modes[path] = parts[0]=="100755"
    return modes


def _native_posix_modes():
    return os.name != "nt"


def _check_index(work):
    result = subprocess.run([*_GIT, "--no-optional-locks", "-C", str(work), "-c", "core.fsmonitor=false",
                             "diff", "--cached", "--quiet", "--no-ext-diff", "--no-textconv", "--"],
                            capture_output=True, timeout=15, check=False, env=_git_env())
    if result.returncode:
        raise RunboxError("STAGED_STATE_UNSUPPORTED" if result.returncode == 1 else "INDEX_CHECK_FAILED")
    if any(not name.startswith("H ") for name in _listed_paths(work, "ls-files", "-z", "-v", "--cached")):
        raise RunboxError("SPECIAL_INDEX_STATE_UNSUPPORTED")


def _check_change_index(work):
    # Uppercase M (unmerged) is visible to status. Lowercase entries
    # (assume-unchanged) and S (skip-worktree) can hide real pending edits.
    fields = _change_fields(work, "ls-files", "-z", "-v", "--cached", "--")
    if any(field[:2] not in {"H ", "M "} for field in fields):
        raise RunboxError("WORKTREE_INDEX_STATE_UNVERIFIED")


def _portable_casing(paths):
    # Keep original UTF-8 names, but reject ambiguous Unicode or case
    # spellings, including aliases in directory prefixes.
    spellings = {}
    for path in paths:
        prefix = []
        for part in path.split("/"):
            prefix.append(part)
            name = "/".join(prefix)
            previous = spellings.setdefault(normalize("NFC", name.casefold()), name)
            if previous != name:
                raise RunboxError("CASE_ALIAS" if previous.casefold() == name.casefold() else "UNICODE_ALIAS")


def _plain_file(file_stat):
    return (stat.S_ISREG(file_stat.st_mode) and file_stat.st_nlink == 1 and
            not getattr(file_stat, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _optional_lstat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None
    except NotADirectoryError as exc:
        raise RunboxError("PATH_PREFIX_CONFLICT") from exc


def _reject_known_secret_paths(paths):
    """Do not read or restore common credential files, even when tracked."""
    common = {".env", ".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials",
              "id_rsa", "id_ed25519", "credentials.json", "service-account.json"}
    private_dirs = {".ssh", ".aws", ".gnupg"}
    for name in paths:
        parts = name.casefold().split("/")
        leaf = parts[-1]
        if (leaf in common or (leaf.startswith(".env.") and leaf not in {".env.example", ".env.sample"})
            or leaf.endswith((".pem", ".p12", ".pfx", ".key"))
            or private_dirs.intersection(parts[:-1])
            or tuple(parts[-2:]) in {(".codex","auth.json"), (".docker","config.json"), ("gh","hosts.yml")}):
            raise RunboxError("SNAPSHOT_CREDENTIAL_PATH")


ISOLATION_CHOICES = frozenset({"worktree","process","wsl2","container","vm","remote"})


def inspect_host(repo, root, tier):
    """Read configuration and Git layout only: no allocation, workload, or capacity claim."""
    if not isinstance(tier,str) or tier not in ISOLATION_CHOICES:
        raise RunboxError("INVALID_ISOLATION_TIER")
    base = {"backend":"worktree","requestedTier":tier,"processIsolation":False}
    if tier not in Runbox.tiers:
        return {**base,"status":"TIER_UNSUPPORTED"}
    if repo is None and root is None:
        return {**base,"status":"NOT_CONFIGURED"}
    try:
        for path in (repo,root):
            if (path is None or not path.is_absolute() or not path.is_dir() or path.resolve()!=path or
                    getattr(path.lstat(),"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return {**base,"status":"HOST_PATHS_UNVERIFIED"}
        if root.is_relative_to(repo) or repo.is_relative_to(root):
            return {**base,"status":"HOST_PATHS_UNVERIFIED"}
        observed = Path(_git(repo,"rev-parse","--show-toplevel",timeout=5))
        if not observed.is_absolute() or observed.resolve(strict=True)!=repo:
            return {**base,"status":"GIT_UNVERIFIED"}
        head = _git(repo,"rev-parse","--verify","HEAD^{commit}",timeout=5)
        if not _COMMIT.fullmatch(head):
            return {**base,"status":"GIT_UNVERIFIED"}
    except (RunboxError, OSError, RuntimeError, subprocess.TimeoutExpired):
        return {**base,"status":"GIT_UNVERIFIED"}
    return {**base,"status":"WORKTREE_LAYOUT_VERIFIED"}


class Runbox:
    tiers = frozenset({"worktree"})

    def __init__(self, repo, root, *, max_active=32):
        if type(max_active) is not int or not 1 <= max_active <= 128:
            raise RunboxError("INVALID_ALLOCATION_CAPACITY")
        self.max_active = max_active
        self.repo = Path(repo).resolve(strict=True)
        self.root = Path(root).resolve()
        if self.root == self.repo or self.root.is_relative_to(self.repo) or self.repo.is_relative_to(self.root):
            raise RunboxError("SEPARATE_ROOT_REQUIRED")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _dir(self, key, *, create=False):
        if not isinstance(key, str) or not _KEY.fullmatch(key) or key.casefold() in _WINDOWS_DEVICE_NAMES:
            raise RunboxError("INVALID_KEY")
        path = self.root / key
        info = _optional_lstat(path)
        if info is not None and (not stat.S_ISDIR(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise RunboxError("UNSAFE_PATH")
        if path.resolve() != path:
            raise RunboxError("UNSAFE_PATH")
        if create:
            path.mkdir(mode=0o700)
        return path

    def _allocation_receipt(self, location, key, *, ready=False):
        manifest = location / ("allocation.ready" if ready else "allocation.json")
        info = _optional_lstat(manifest)
        if info is None or not _plain_file(info) or info.st_size > 8192:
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
        return prior

    def _registered_allocation(self, location, key):
        if any(_optional_lstat(location/name) is not None for name in ("release.pending","release.json")):
            raise RunboxError("RELEASE_RECONCILE_REQUIRED")
        prior = self._allocation_receipt(location,key)
        self._verify_registered(location / "work")
        return prior

    def _verify_registered(self, work):
        if not work.is_dir() or work.resolve()!=work:
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
        top, common = self._worktree_roots(work)
        expected = _git(self.repo,"rev-parse","--path-format=absolute","--git-common-dir")
        entries = _git(self.repo,"worktree","list","--porcelain","-z").split("\0")
        if top != work or common != Path(expected).resolve() or not any(
            item.startswith("worktree ") and Path(item[9:]).resolve()==work for item in entries
        ):
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")

    @staticmethod
    def _worktree_roots(work):
        # Same Git common dir and a listed path do not establish which files
        # Git sees. A local worktree setting can point Git at a different root.
        roots = _git(work,"rev-parse","--path-format=absolute","--show-toplevel","--git-common-dir").split("\n")
        if len(roots) != 2 or not all(Path(path).is_absolute() for path in roots):
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
        return tuple(Path(path).resolve() for path in roots)

    def allocate(self, key, commit, *, tier="worktree", reuse=True):
        return self._allocate(key, commit, tier=tier, reuse=reuse)

    def _reserve_directory(self, location, key, commit, reuse):
        # Hold the root guard only through reservation. The new directory
        # consumes a slot before checkout/setup, including after interruption.
        with self._operation(self.root):
            if _optional_lstat(location) is not None:
                self._dir(key)
                if not reuse:
                    raise RunboxError("FRESH_ALLOCATION_REQUIRED")
                if self._registered_allocation(location,key)["base"]!=commit:
                    raise RunboxError("ALLOCATION_CONFLICT")
                self._runtime_dirs(location)
                return False
            active = 0
            registered = self._registered_paths()
            unaccounted = {path.parent for path in registered
                           if path.name == "work" and path.parent.parent == self.root}
            for count, candidate in enumerate(self.root.iterdir(),1):
                if count > 4096:
                    raise RunboxError("ALLOCATION_INVENTORY_UNVERIFIED")
                # Ignore dot-metadata and operation.guard; only legal keys are
                # counted, including broken or partially initialized entries.
                if not _KEY.fullmatch(candidate.name) or candidate.name.casefold() in _WINDOWS_DEVICE_NAMES:
                    continue
                if _optional_lstat(candidate) is None:
                    continue
                unaccounted.discard(candidate)
                try:
                    safe = self._dir(candidate.name)
                    receipt = safe/"release.json"
                    work = safe/"work"
                    if (_optional_lstat(receipt) is not None and _optional_lstat(safe/"release.pending") is None
                            and _optional_lstat(safe/"operation.guard") is None and _optional_lstat(work) is None):
                        self._read_release_receipt(receipt,
                            {"key":candidate.name,"allocation":self._allocation_receipt(safe,candidate.name),"version":1})
                        if work not in registered:
                            continue
                except RunboxError:
                    pass  # uncertain records cannot be used as free capacity
                active += 1
                if active >= self.max_active:
                    raise RunboxError("ALLOCATION_CAPACITY_EXHAUSTED")
            if active+len(unaccounted) >= self.max_active:
                raise RunboxError("ALLOCATION_CAPACITY_EXHAUSTED")
            location.mkdir(mode=0o700)
            return True

    def _allocate(self, key, commit, *, tier="worktree", reuse=True, prepare=None):
        if prepare is not None and reuse:
            raise RunboxError("FRESH_ALLOCATION_REQUIRED")
        if tier not in self.tiers:
            raise RunboxError("UNSUPPORTED_ISOLATION_TIER")
        if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
            raise RunboxError("PINNED_COMMIT_REQUIRED")
        location = self._dir(key)
        commit = _git(self.repo, "rev-parse", "--verify", commit + "^{commit}")
        work = location / "work"
        manifest = location / "allocation.json"
        if not self._reserve_directory(location,key,commit,reuse):
            return work
        git_started = False
        try:
            for name in ("data", "tmp"):
                (location/name).mkdir(mode=0o700)
            git_started = True
            _git(self.repo,"worktree","add","--detach",str(work),commit)
            if prepare is not None:
                prepare(work)
            # Publish the allocation receipt only after the Git registration succeeds.
            pending=location/"allocation.pending"
            with pending.open("x",encoding="utf-8") as f:
                json.dump({"version":1,"key":key,"base":commit,"tier":tier,"repo":str(self.repo)},f,sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            if prepare is None:
                # A complete plain checkout can be reconciled if interrupted
                # after this atomic boundary and before the final receipt.
                pending.replace(location/"allocation.ready")
                self._publish_allocation(location,key,commit)
            else:
                # Never publish a restore by replaying plain allocation recovery.
                pending.replace(manifest)
        except BaseException:
            # Keep all pieces after an uncertain Git operation. Ready recovery
            # relies on the exact existing checkout and its runtime dirs.
            if not git_started:
                for path in (location/"tmp",location/"data",location):
                    try:
                        path.rmdir()
                    except OSError:
                        pass
            raise
        return work

    def _publish_allocation(self, location, key, expected_commit):
        ready, manifest = location/"allocation.ready", location/"allocation.json"
        work = location/"work"
        with self._operation(location):
            if any(_optional_lstat(location/name) is not None for name in (
                    "release.pending","release.json","allocation.pending")):
                raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
            if _optional_lstat(manifest) is not None:
                if _optional_lstat(ready) is not None:
                    raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
                if self._registered_allocation(location,key)["base"] != expected_commit:
                    raise RunboxError("ALLOCATION_CONFLICT")
                self._runtime_dirs(location)
                return work
            if self._allocation_receipt(location,key,ready=True)["base"] != expected_commit:
                raise RunboxError("ALLOCATION_CONFLICT")
            self._verify_registered(work)
            self._runtime_dirs(location)
            if self._retention_reason(work,expected_commit) is not None:
                raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
            ready.replace(manifest)
            return work

    def reconcile_prepared_allocation(self, key, expected_commit):
        """Promote a verified ready receipt without installing, cleaning, or creating anything."""
        if not isinstance(expected_commit,str) or not _COMMIT.fullmatch(expected_commit):
            raise RunboxError("PINNED_COMMIT_REQUIRED")
        location = self._dir(key)
        if _optional_lstat(location) is None:
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
        return self._publish_allocation(location,key,expected_commit)

    @staticmethod
    def _runtime_dirs(location):
        tmp, data = location / "tmp", location / "data"
        for path in (tmp, data):
            info = _optional_lstat(path)
            if (info is None or not stat.S_ISDIR(info.st_mode) or path.resolve() != path or
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise RunboxError("RUNTIME_RECONCILE_REQUIRED")
        return tmp,data

    @staticmethod
    @contextmanager
    def _operation(location):
        # Exclusive across processes, not just threads. Never infer that an
        # old guard is stale from its age, as the host may still own a process.
        guard = location / "operation.guard"
        try:
            guard.mkdir(mode=0o700)
        except FileExistsError as exc:
            raise _OperationBusy("WORKTREE_OPERATION_ACTIVE_OR_UNCERTAIN") from exc
        except OSError as exc:
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED") from exc
        retain = False
        try:
            yield
        except (subprocess.TimeoutExpired, KeyboardInterrupt, SystemExit):
            retain = True
            raise
        finally:
            if not retain:
                try:
                    guard.rmdir()
                except OSError as exc:
                    raise RunboxError("WORKTREE_OPERATION_RECONCILE_REQUIRED") from exc

    def run_python(self, key, args, *, timeout=60):
        location = self._dir(key)
        with self._operation(location):
            self._registered_allocation(location,key)
            tmp,data = self._runtime_dirs(location)
            work = location / "work"
            env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "LANG", "LC_ALL") if k in os.environ}
            env.update({"TEMP": str(tmp), "TMP": str(tmp), "TMPDIR": str(tmp),
                        "DREAMING_SLP_DATA_DIR": str(data), "PYTHONUTF8": "1"})
            return subprocess.run([sys.executable, "-B", *args], cwd=work, env=env, capture_output=True,
                                  encoding="utf-8", errors="replace", timeout=timeout, check=False)

    def release_worktree(self, key):
        location = self._dir(key)
        try:
            with self._operation(location):
                return self._release_worktree(location,key)
        except _OperationBusy:
            return {"status":"retained","reason":"worktree_operation_active_or_uncertain"}

    def reconcile_release(self, key):
        """Finalize an interrupted release only when no checkout or registration remains."""
        location = self._dir(key)
        try:
            with self._operation(location):
                expected = {"key":key, "allocation":self._allocation_receipt(location,key), "version":1}
                receipt = location / "release.json"
                pending = location / "release.pending"
                finished = _optional_lstat(receipt) is not None
                pending_exists = _optional_lstat(pending) is not None
                if finished == pending_exists:
                    raise RunboxError("RELEASE_RECONCILE_REQUIRED")
                self._read_release_receipt(receipt if finished else pending, expected)
                self._verify_worktree_absent(location / "work")
                if not finished:
                    pending.replace(receipt)
                return {"status":"released","dataRetained":True}
        except _OperationBusy:
            return {"status":"retained","reason":"worktree_operation_active_or_uncertain"}

    @staticmethod
    def _read_release_receipt(receipt, expected):
        info = _optional_lstat(receipt)
        if info is None or not _plain_file(info) or info.st_size > 8192:
            raise RunboxError("RELEASE_RECONCILE_REQUIRED")
        try:
            prior = json.loads(receipt.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise RunboxError("RELEASE_RECONCILE_REQUIRED") from exc
        if json.dumps(prior, sort_keys=True) != json.dumps(expected, sort_keys=True):
            raise RunboxError("RELEASE_RECONCILE_REQUIRED")

    def _registered_paths(self):
        entries = _listed_paths(self.repo,"worktree","list","--porcelain","-z")
        paths = [Path(entry[9:]) for entry in entries if entry.startswith("worktree ")]
        if not paths or any(not path.is_absolute() for path in paths):
            raise RunboxError("RELEASE_RECONCILE_REQUIRED")
        return {path.resolve() for path in paths}

    def _verify_worktree_absent(self, work):
        if _optional_lstat(work) is not None or work in self._registered_paths():
            raise RunboxError("RELEASE_RECONCILE_REQUIRED")

    def _release_worktree(self, location, key):
        work = location / "work"
        receipt = location / "release.json"
        expected = {"key":key, "allocation":self._allocation_receipt(location,key), "version":1}
        result = {"status":"released","dataRetained":True}
        if _optional_lstat(receipt) is not None:
            if _optional_lstat(location/"release.pending") is not None:
                raise RunboxError("RELEASE_RECONCILE_REQUIRED")
            self._read_release_receipt(receipt, expected)
            self._verify_worktree_absent(work)
            return result
        allocation = self._registered_allocation(location,key)
        reason = self._retention_reason(work,allocation["base"])
        if reason is not None:
            return {"status":"retained","reason":reason}
        pending = location / "release.pending"
        try:
            with pending.open("x", encoding="utf-8") as handle:
                json.dump(expected, handle, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise RunboxError("RELEASE_RECONCILE_REQUIRED") from exc
        # Never force a removal. An interrupted or uncertain removal leaves the
        # pending receipt for the host instead of claiming a successful replay.
        _git(self.repo, "worktree", "remove", str(work))
        self._verify_worktree_absent(work)
        pending.replace(receipt)
        return result

    @staticmethod
    def _retention_reason(work, base):
        if _git(work,"rev-parse","HEAD")!=base:
            return "worktree_head_changed"
        # Git's normal status can hide files marked skip-worktree or
        # assume-unchanged. Do not remove work whose index cannot prove clean.
        try:
            _check_index(work)
        except RunboxError as exc:
            if str(exc) == "STAGED_STATE_UNSUPPORTED":
                return "worktree_files_present"
            if str(exc) == "SPECIAL_INDEX_STATE_UNSUPPORTED":
                return "worktree_index_state_unverified"
            raise
        if _change_fields(work, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored"):
            return "worktree_files_present"
        # A new commit can leave status clean even though the allocation's HEAD moved.
        return "worktree_head_changed" if _git(work,"rev-parse","HEAD") != base else None

    def retention(self,key):
        """Advisory checkout retention, not removal authority or export verification."""
        location = self._dir(key)
        unknown = {"status":"unverified","reason":"reconciliation_required"}
        if _optional_lstat(location/"operation.guard") is not None:
            return {"status":"retained","reason":"worktree_operation_active_or_uncertain"}
        receipt = location/"release.json"
        try:
            if _optional_lstat(location/"release.pending") is not None:
                return unknown
            if _optional_lstat(receipt) is not None:
                self._read_release_receipt(receipt,
                    {"key":key,"allocation":self._allocation_receipt(location,key),"version":1})
                self._verify_worktree_absent(location/"work")
                return {"status":"released","reason":"data_preserved_by_policy"}
            allocation = self._registered_allocation(location,key)
            reason = self._retention_reason(location/"work",allocation["base"])
            if self._registered_allocation(location,key) != allocation:
                return unknown
            if (_optional_lstat(location/"operation.guard") is not None or
                    _optional_lstat(location/"release.pending") is not None or _optional_lstat(receipt) is not None):
                return unknown
            return {"status":"retained" if reason else "present",
                    "reason":reason or "no_checkout_changes_observed"}
        except (RunboxError,OSError,subprocess.TimeoutExpired):
            return unknown

    def changes(self, key, *, maximum_paths=1000):
        """Private file names and Git statuses, not a patch, proof or atomic snapshot."""
        if type(maximum_paths) is not int or not 1 <= maximum_paths <= 5000:
            raise RunboxError("CHANGE_LIST_LIMIT")
        location = self._dir(key)
        allocation = self._registered_allocation(location, key)
        base = allocation["base"]
        work = location / "work"
        _check_change_index(work)
        head = _git(work, "rev-parse", "HEAD")
        if not _COMMIT.fullmatch(head):
            raise RunboxError("CHANGE_LIST_UNAVAILABLE")
        committed = _change_fields(work, "diff", "--name-status", "-z", "--no-renames", "--no-ext-diff",
                                   "--no-textconv", "--ignore-submodules=none", base, head, "--")
        pending = _change_fields(work, "status", "--porcelain=v1", "-z", "--no-renames",
                                 "--untracked-files=all", "--ignore-submodules=none")
        _check_change_index(work)
        if _git(work,"rev-parse","HEAD") != head:
            raise RunboxError("WORKTREE_HEAD_CHANGED")
        if self._registered_allocation(location,key) != allocation:
            raise RunboxError("ALLOCATION_RECONCILE_REQUIRED")
        if len(committed) % 2:
            raise RunboxError("INVALID_GIT_STATUS")
        if len(committed)//2 + len(pending) > maximum_paths:
            raise RunboxError("CHANGE_LIST_LIMIT")
        if any(row[2:3] != " " or len(row) < 4 for row in pending):
            raise RunboxError("INVALID_GIT_STATUS")
        return {"worktreeRef":key, "base":base, "head":head,
                "committed":[{"path":path,"status":status}
                             for status,path in zip(committed[::2], committed[1::2])],
                "pending":[{"path":row[3:],"index":row[0],"workingTree":row[1]} for row in pending]}

    def snapshot(self, key, *, max_total=8 * 1024 * 1024):
        """Return a private checkout snapshot; never include ignored files or runtime storage."""
        if type(max_total) is not int or not 1 <= max_total <= 32 * 1024 * 1024:
            raise RunboxError("SNAPSHOT_LIMIT")
        location = self._dir(key)
        with self._operation(location):
            return self._snapshot(location, key, max_total)

    def _snapshot(self, location, key, max_total):
        from base64 import b64encode
        from hashlib import sha256

        self._registered_allocation(location, key)
        work = location / "work"
        base = _git(work, "rev-parse", "HEAD")
        _check_index(work)

        tracked = _listed_paths(work, "ls-files", "-z", "--cached")
        posix_modes = _native_posix_modes()
        indexed_modes = {} if posix_modes else _git_file_modes(work,"ls-files","-z","--stage",index=True)
        if not posix_modes and indexed_modes.keys()!=tracked:
            raise RunboxError("SNAPSHOT_SOURCE_CHANGED")
        owned = sorted(tracked | _listed_paths(work, "ls-files", "-z", "--others", "--exclude-standard"))
        _reject_known_secret_paths(owned)
        _portable_casing(owned)
        if len(owned) > 10000:
            raise RunboxError("SNAPSHOT_LIMIT")
        entries = []
        captured = {}
        remaining = max_total
        for name in owned:
            target = _contained(work, name)
            info = _optional_lstat(target)
            if info is None and name in tracked:
                entries.append({"path": name, "deleted": True})
                captured[name] = None
                continue
            if info is None or not _plain_file(info):
                raise RunboxError("UNSUPPORTED_ENTRY")
            with target.open("rb") as handle:
                opened = os.fstat(handle.fileno())
                if not _plain_file(opened) or not same_path_and_handle(info, opened):
                    raise RunboxError("SNAPSHOT_SOURCE_CHANGED")
                data = handle.read(remaining + 1)
                after = os.fstat(handle.fileno())
                if (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns) != (
                    after.st_size, after.st_mtime_ns, after.st_ctime_ns
                ):
                    raise RunboxError("SNAPSHOT_SOURCE_CHANGED")
            remaining -= len(data)
            if remaining < 0:
                raise RunboxError("SNAPSHOT_LIMIT")
            executable = bool(after.st_mode & 0o100) if posix_modes else indexed_modes.get(name,False)
            entries.append({"path": name, "sha256": sha256(data).hexdigest(), "executable": executable,
                            "data": b64encode(data).decode("ascii")})
            captured[name] = info
        live_tracked = _listed_paths(work, "ls-files", "-z", "--cached")
        live_owned = live_tracked | _listed_paths(work, "ls-files", "-z", "--others", "--exclude-standard")
        if live_tracked != tracked or live_owned != captured.keys():
            raise RunboxError("SNAPSHOT_SOURCE_CHANGED")
        for name, previous in captured.items():
            current = _optional_lstat(_contained(work, name))
            if previous is None and current is None:
                continue
            if (previous is None or current is None or not _plain_file(current)
                    or not os.path.samestat(previous, current)
                    or (previous.st_size, previous.st_mtime_ns, previous.st_ctime_ns, previous.st_mode) !=
                       (current.st_size, current.st_mtime_ns, current.st_ctime_ns, current.st_mode)):
                raise RunboxError("SNAPSHOT_SOURCE_CHANGED")
        _check_index(work)
        if (_git(work, "rev-parse", "HEAD") != base or (not posix_modes and
                _git_file_modes(work,"ls-files","-z","--stage",index=True)!=indexed_modes)):
            raise RunboxError("SNAPSHOT_SOURCE_CHANGED")
        return {"schema": 1, "base": base, "entries": entries}

    def restore(self, key, manifest):
        """Restore into a fresh allocated worktree; validate all data before writing."""
        from base64 import b64decode
        from hashlib import sha256

        if not isinstance(manifest, dict) or set(manifest) != {"schema", "base", "entries"} or (type(manifest["schema"]) is not int or manifest["schema"] != 1):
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
            _contained(location, name)
            _reject_known_secret_paths((name,))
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
        names = [name for name, _, _ in prepared]
        _portable_casing(names)
        base = manifest["base"]
        if not isinstance(base, str) or not _COMMIT.fullmatch(base):
            raise RunboxError("PINNED_COMMIT_REQUIRED")
        base = _git(self.repo, "rev-parse", "--verify", base + "^{commit}")
        tracked = _listed_paths(self.repo, "ls-tree", "-r", "--name-only", "-z", base)
        _portable_casing([*names, *tracked])
        if not tracked.issubset(names) or any(data is None and name not in tracked for name, data, _ in prepared):
            raise RunboxError("SNAPSHOT_COVERAGE_MISMATCH")
        if not _native_posix_modes():
            modes = _git_file_modes(self.repo,"ls-tree","-r","-z",base,index=False)
            if modes.keys()!=tracked:
                raise RunboxError("SNAPSHOT_COVERAGE_MISMATCH")
            # A Windows worktree cannot faithfully carry an unstaged POSIX
            # executable change. Do not stage it implicitly or lose it silently.
            if any(data is not None and executable!=modes.get(name,False)
                   for name,data,executable in prepared):
                raise RunboxError("EXECUTABLE_DELTA_UNSUPPORTED")
        return self._allocate(key, base, reuse=False, prepare=lambda work: self._apply_restore(work, prepared))

    @staticmethod
    def _apply_restore(work, prepared):
        # Check actual base paths again: a real checkout can introduce a symlink/submodule.
        changes = [(_contained(work, name), data, mode) for name, data, mode in prepared]
        for target, _, _ in changes:
            info = _optional_lstat(target)
            if info is not None and not _plain_file(info):
                raise RunboxError("UNSUPPORTED_ENTRY")
        for target, data, executable in changes:
            if data is None:
                target.unlink(missing_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                if _native_posix_modes():
                    target.chmod(0o755 if executable else 0o644)


def _contained(root, name):
    if not isinstance(name, str) or not name or "\\" in name or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in name):
        raise RunboxError("UNSAFE_PATH")
    parts = name.split("/")
    if any(not p or p in {".", ".."} or p.casefold() == ".git" or p.endswith((".", " ")) or
           re.search(r"~[0-9]+(?:\.|$)", p) or
           any(c in ':*?"<>|' for c in p) or p.split(".", 1)[0].rstrip(" ").casefold() in _WINDOWS_DEVICE_NAMES
           for p in parts):
        raise RunboxError("UNSAFE_PATH")
    target = root.joinpath(*parts)
    current = root
    for part in parts:
        current /= part
        info = _optional_lstat(current)
        if info is not None and (stat.S_ISLNK(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise RunboxError("UNSUPPORTED_LINK")
    return target
