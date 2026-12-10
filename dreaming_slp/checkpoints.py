"""Checksummed local SQLite snapshots. Restore always creates a fresh database."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from tempfile import TemporaryDirectory

from .a2a import audit_stored_artifacts
from .file_identity import UnsafeSQLiteFiles, checked_sqlite_files
from .automation import Automation
from .bots import Bots
from .browser import Browser
from .connectors import Connectors
from .effects import Effects
from .mcp import ToolFabric
from .migration import Migrations
from .memory import Memory
from .native_registry import NativeRegistry
from .plugins import Plugins
from .remote import Remote
from .skills import SkillRegistry
from .store import Rejected, Store, canonical


_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_HEX = re.compile(r"[a-f0-9]{64}\Z")
_MAX = 256 * 1024 * 1024
_COPY_SECONDS = 30


def _digest(file):
    check = sha256()
    count = 0
    with file.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024),b""):
            count += len(block)
            if count > _MAX:
                raise Rejected("CHECKPOINT_TOO_LARGE")
            check.update(block)
    return check.hexdigest(), count


def _safe(root, name):
    if not isinstance(name, str) or not _ID.fullmatch(name):
        raise Rejected("VALIDATION")
    entry = root / name
    if entry.resolve() != entry:
        raise Rejected("UNSAFE_CHECKPOINT_PATH")
    return entry


@contextmanager
def _open_snapshot_file(path):
    """Refuse link/junction aliases and nonregular inputs during restore."""
    def regular(info):
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                not getattr(info,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    try:
        if path.resolve() != path:
            raise Rejected("CHECKPOINT_INCOMPLETE")
        before = path.lstat()
        if not regular(before):
            raise Rejected("CHECKPOINT_INCOMPLETE")
        flags = os.O_RDONLY | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_NONBLOCK",0) | getattr(os,"O_BINARY",0)
        descriptor = os.open(path,flags)
    except (OSError,RuntimeError) as exc:
        raise Rejected("CHECKPOINT_INCOMPLETE") from exc
    with os.fdopen(descriptor,"rb") as handle:
        seen = os.fstat(handle.fileno())
        if not regular(seen) or not os.path.samestat(before,seen):
            raise Rejected("CHECKPOINT_INCOMPLETE")
        yield handle
        try:
            end = path.lstat()
        except OSError as exc:
            raise Rejected("CHECKPOINT_INPUT_CHANGED") from exc
        if (not regular(end) or not os.path.samestat(seen,end) or
                (end.st_size,end.st_mtime_ns)!=(seen.st_size,seen.st_mtime_ns)):
            raise Rejected("CHECKPOINT_INPUT_CHANGED")


def _require_fresh_destination(dest):
    if dest.resolve() != dest or not dest.parent.is_dir():
        raise Rejected("RESTORE_DESTINATION_NOT_FRESH")
    # SQLite can consume adjacent sidecars by filename on first open, even
    # when the main file was absent. lstat also rejects dangling links.
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            dest.with_name(dest.name + suffix).lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise Rejected("RESTORE_DESTINATION_NOT_FRESH") from exc
        raise Rejected("RESTORE_DESTINATION_NOT_FRESH")


def _preflight_publication(leaf):
    """Check link and no-replace semantics on the actual staging volume."""
    source = leaf / "link-source"
    other = leaf / "link-other"
    linked = leaf / "link-destination"
    try:
        for path, marker in ((source, b"source"), (other, b"other")):
            with path.open("xb") as handle:
                handle.write(marker)
        os.link(source, linked)
        try:
            os.link(other, linked)
        except FileExistsError:
            pass
        else:
            raise Rejected("ATOMIC_INSTALL_UNAVAILABLE")
        if not source.samefile(linked) or linked.read_bytes() != b"source":
            raise Rejected("ATOMIC_INSTALL_UNAVAILABLE")
    except OSError as exc:
        raise Rejected("ATOMIC_INSTALL_UNAVAILABLE") from exc
    for path in (linked, other, source):
        path.unlink()


def _seal_for_publication(staged):
    """Publish a standalone main database, never a database needing sidecars."""
    try:
        with closing(sqlite3.connect(staged, timeout=5, isolation_level=None)) as db:
            if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise Rejected("RESTORE_STORAGE_NOT_SEALED")
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise Rejected("RESTORE_STORAGE_NOT_SEALED")
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                staged.with_name(staged.name + suffix).lstat()
            except FileNotFoundError:
                continue
            raise Rejected("RESTORE_STORAGE_NOT_SEALED")
        # A fresh name cannot repair a main file that was never flushed.
        with staged.open("r+b") as handle:
            os.fsync(handle.fileno())
    except (OSError, sqlite3.DatabaseError) as exc:
        raise Rejected("RESTORE_STORAGE_NOT_SEALED") from exc


def _private_create(path, flags):
    return os.open(path,flags,0o600)


def _audit(db):
    # Initialization can recreate these tables, concealing lost Run history.
    core = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('aggregates','events','receipts')")}
    if core != {"aggregates", "events", "receipts"}:
        raise Rejected("CHECKPOINT_KERNEL_INTEGRITY")
    # Store appends one event at each committed aggregate version.
    if (db.execute(
        "SELECT 1 FROM aggregates a LEFT JOIN events e ON e.stream=a.stream "
        "GROUP BY a.stream,a.version HAVING MIN(e.seq) IS NOT 1 "
        "OR MAX(e.seq) IS NOT a.version OR COUNT(e.seq) != a.version LIMIT 1"
    ).fetchone() or db.execute(
        "SELECT 1 FROM events e LEFT JOIN aggregates a ON a.stream=e.stream WHERE a.stream IS NULL LIMIT 1"
    ).fetchone()):
        raise Rejected("CHECKPOINT_KERNEL_INTEGRITY")
    # Each new event and idempotency receipt commit together; compare per
    # stream so a receipt in another Run cannot hide the lost record.
    if db.execute(
        "WITH saved AS (SELECT stream,COUNT(*) AS n FROM receipts GROUP BY stream) "
        "SELECT 1 FROM aggregates a LEFT JOIN saved r ON a.stream=r.stream WHERE r.n IS NOT a.version "
        "UNION ALL SELECT 1 FROM saved r LEFT JOIN aggregates a ON a.stream=r.stream WHERE a.stream IS NULL LIMIT 1"
    ).fetchone():
        raise Rejected("CHECKPOINT_KERNEL_INTEGRITY")
    try:
        artifacts = audit_stored_artifacts(db)
    except sqlite3.DatabaseError as exc:
        raise Rejected("CHECKPOINT_ARTIFACT_INTEGRITY") from exc
    try:
        packages = SkillRegistry.audit_stored_packages(db)
    except (Rejected, sqlite3.DatabaseError, RecursionError) as exc:
        raise Rejected("CHECKPOINT_SKILL_INTEGRITY") from exc
    return artifacts, packages


class Checkpoints:
    def __init__(self, store, root):
        self.store = store
        self.root = Path(root).absolute()
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        if self.root.resolve() != self.root:
            raise Rejected("UNSAFE_CHECKPOINT_PATH")

    def _source(self):
        try:
            return checked_sqlite_files(Path(self.store.path).absolute())
        except UnsafeSQLiteFiles as exc:
            raise Rejected("CHECKPOINT_SOURCE_UNAVAILABLE") from exc

    def capture(self, actor, name):
        self.store._authorize(actor,"checkpoint.capture","system")
        actual = self._source()
        directory = _safe(self.root,name)
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError as exc:
            raise Rejected("CHECKPOINT_EXISTS") from exc
        # Publish the manifest only after both files have been flushed.
        # A failed capture keeps the name reserved but has no restore marker.
        db_file = directory/"state.sqlite"
        try:
            fd = os.open(db_file,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            os.close(fd)
            with closing(sqlite3.connect(actual.as_uri()+"?mode=ro",uri=True,timeout=5)) as source, closing(sqlite3.connect(db_file)) as candidate:
                source.row_factory = candidate.row_factory = sqlite3.Row
                self.store._require_instance(source)
                page_size = source.execute("PRAGMA page_size").fetchone()[0]
                max_pages = _MAX // page_size
                if source.execute("PRAGMA page_count").fetchone()[0] > max_pages:
                    raise Rejected("CHECKPOINT_TOO_LARGE")

                cutoff = time.monotonic() + _COPY_SECONDS

                def check_progress(_status, _remaining, total):
                    # Other writers may grow the logical database after preflight.
                    if total > max_pages:
                        raise Rejected("CHECKPOINT_TOO_LARGE")
                    # A busy source or repeated backup restarts need not end on
                    # their own. Observe the deadline at SQLite's step boundary.
                    if time.monotonic() >= cutoff:
                        raise Rejected("CHECKPOINT_COPY_TIMEOUT")

                source.backup(candidate,pages=min(64,max_pages),progress=check_progress)
                # SQLite can copy a newer incarnation between the preliminary
                # check and backup. Only publish bytes from the expected store.
                self.store._require_instance(candidate)
                if candidate.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise Rejected("CHECKPOINT_INVALID")
                schema = candidate.execute("PRAGMA user_version").fetchone()[0]
                _audit(candidate)
            with db_file.open("r+b") as state:
                os.fsync(state.fileno())
            checksum,size = _digest(db_file)
            with TemporaryDirectory(prefix=".manifest-",dir=directory,ignore_cleanup_errors=True) as leaf:
                marker = Path(leaf) / "pending.json"
                fd = os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                with os.fdopen(fd,"w",encoding="utf-8") as f:
                    f.write(canonical({"version":1,"schema":schema,"sha256":checksum,"size":size}))
                    f.flush()
                    os.fsync(f.fileno())
                os.link(marker,directory/"manifest.json")
        except OSError as exc:
            raise Rejected("CHECKPOINT_STORAGE_WRITE_FAILED") from exc
        except sqlite3.DatabaseError as exc:
            if getattr(exc,"sqlite_errorcode",None) == sqlite3.SQLITE_FULL:
                raise Rejected("CHECKPOINT_STORAGE_FULL") from exc
            raise
        return {"checkpoint":name,"sha256":checksum,"size":size}

    def restore(self, actor, name, *, destination):
        return self._restore(actor,name,destination=destination,publish=True)

    def rehearse(self, actor, name, *, destination):
        """Exercise destination volume and live fences without publishing a file."""
        return self._restore(actor,name,destination=destination,publish=False)

    def _restore(self, actor, name, *, destination, publish):
        self.store._authorize(actor,"checkpoint.restore","system")
        self.store._authorize(actor,"memory.backup","system")
        self._source()
        # Read current source policy and tombstones from the active store, not the backup.
        directory = _safe(self.root,name)
        manifest_path, source = directory/"manifest.json",directory/"state.sqlite"
        with _open_snapshot_file(manifest_path) as f:
            raw = f.read(4097)
        try:
            manifest = json.loads(raw) if len(raw)<=4096 else None
        except (ValueError,RecursionError):
            manifest = None
        if (not isinstance(manifest,dict) or set(manifest)!={"version","schema","sha256","size"} or
            type(manifest["version"]) is not int or manifest["version"] != 1 or not isinstance(manifest["sha256"],str) or not _HEX.fullmatch(manifest["sha256"]) or
            type(manifest["size"]) is not int or type(manifest["schema"]) is not int):
            raise Rejected("CHECKPOINT_INVALID")
        dest = Path(destination).absolute()
        _require_fresh_destination(dest)
        with TemporaryDirectory(prefix=".dreaming-restore-",dir=dest.parent) as leaf:
            stage_dir = Path(leaf)
            _preflight_publication(stage_dir)
            staged = stage_dir / "state.sqlite"
            with _open_snapshot_file(source) as original, open(staged,"xb",opener=_private_create) as output:
                remaining = _MAX
                for block in iter(lambda: original.read(1024*1024),b""):
                    remaining -= len(block)
                    if remaining<0:
                        raise Rejected("CHECKPOINT_TOO_LARGE")
                    output.write(block)
            if _digest(staged)!=(manifest["sha256"],manifest["size"]):
                raise Rejected("CHECKPOINT_CHECKSUM")
            with closing(sqlite3.connect(staged)) as verify:
                if (verify.execute("PRAGMA quick_check").fetchone()[0]!="ok" or
                    verify.execute("PRAGMA user_version").fetchone()[0]!=manifest["schema"]):
                    raise Rejected("CHECKPOINT_INVALID")
            with closing(sqlite3.connect(staged)) as audit:
                audited, skill_packages = _audit(audit)
            staged_store = Store(staged)
            staged_store.rotate_restored_instance(actor)
            restored = Memory(staged_store)
            skills = SkillRegistry(staged_store)
            automation = Automation(staged_store)
            bots = Bots(staged_store)
            plugins = Plugins(staged_store)
            ToolFabric(staged_store).fence_restored_authority(actor)
            uncertain = Effects(staged_store).quarantine_restored(actor)
            native_targets = NativeRegistry(staged_store).fence_restored_targets(actor)
            provider_fences = Migrations(staged_store).fence_restored(actor)
            remote_fences = Remote(staged_store).fence_restored(actor)
            browser_fences = Browser.fence_restored(staged_store,actor)
            connectors_paused = Connectors(staged_store).fence_restored(actor)
            self._source()
            # A rehearsal never exposes its copy and needs only a coherent view
            # of committed authority. Real publication still holds a writer
            # reservation until the fresh destination is linked.
            access = self.store.transaction if publish else self.store.read_snapshot
            with access() as active:
                restored.apply_recovery_authority(actor,active)
                skills.apply_recovery_authority(actor,active)
                triggers = automation.fence_restored_triggers(actor,active,now=int(time.time()))
                paused_bots = bots.fence_restored_bots(actor,active)
                paused_contributions = plugins.fence_restored(actor,active)
                _seal_for_publication(staged)
                # Publish in an isolated owner-controlled directory. The hard
                # link prevents replacing a peer publisher's database file.
                _require_fresh_destination(dest)
                if publish:
                    try:
                        os.link(staged,dest)
                    except FileExistsError as exc:
                        raise Rejected("RESTORE_DESTINATION_NOT_FRESH") from exc
                    except OSError as exc:
                        raise Rejected("ATOMIC_INSTALL_UNAVAILABLE") from exc
        return {"checkpoint":name,"status":"restored" if publish else "rehearsed",
                **({"published":False} if not publish else {}),
                "sourceUnchanged":True,"artifactsVerified":audited,"skillPackagesVerified":skill_packages,
                "schedulesPaused":triggers["schedule"],"webhooksPaused":triggers["webhook"],
                "localSubscriptionsPaused":triggers["local_event"],
                "effectsNeedingReview":uncertain,"nativeTargetsNeedingReview":native_targets,
                "botsPaused":paused_bots, "connectorsNeedingAuthorization":connectors_paused,
                "contributionsNeedingReview":paused_contributions,
                **provider_fences, **remote_fences, **browser_fences}
