"""Checksummed local SQLite snapshots. Restore always creates a fresh database."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from tempfile import TemporaryDirectory

from .a2a import audit_stored_artifacts
from .automation import Automation
from .bots import Bots
from .browser import Browser
from .connectors import Connectors
from .effects import Effects
from .mcp import ToolFabric
from .migration import Migrations
from .memory import Memory
from .native_registry import NativeRegistry
from .remote import Remote
from .skills import SkillRegistry
from .store import Rejected, Store, canonical


_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_HEX = re.compile(r"[a-f0-9]{64}\Z")
_MAX = 256 * 1024 * 1024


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


def _audit(db):
    try:
        return audit_stored_artifacts(db)
    except sqlite3.DatabaseError as exc:
        raise Rejected("CHECKPOINT_ARTIFACT_INTEGRITY") from exc


class Checkpoints:
    def __init__(self, store, root):
        self.store = store
        self.root = Path(root).absolute()
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        if self.root.resolve() != self.root:
            raise Rejected("UNSAFE_CHECKPOINT_PATH")

    def capture(self, actor, name):
        self.store._authorize(actor,"checkpoint.capture","system")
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
            actual = Path(self.store.path).absolute()
            with closing(sqlite3.connect(actual.as_uri()+"?mode=ro",uri=True,timeout=5)) as source, closing(sqlite3.connect(db_file)) as candidate:
                source.backup(candidate)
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
        self.store._authorize(actor,"checkpoint.restore","system")
        self.store._authorize(actor,"memory.backup","system")
        # Read current source policy and tombstones from the active store, not the backup.
        directory = _safe(self.root,name)
        manifest_path, source = directory/"manifest.json",directory/"state.sqlite"
        if any(p.resolve()!=p or not p.is_file() for p in (manifest_path,source)):
            raise Rejected("CHECKPOINT_INCOMPLETE")
        with manifest_path.open("rb") as f:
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
            fd=os.open(staged,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with source.open("rb") as original, os.fdopen(fd,"wb") as output:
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
                audited = _audit(audit)
            staged_store = Store(staged)
            staged_store.rotate_restored_instance(actor)
            restored = Memory(staged_store)
            skills = SkillRegistry(staged_store)
            automation = Automation(staged_store)
            bots = Bots(staged_store)
            ToolFabric(staged_store).fence_restored_authority(actor)
            uncertain = Effects(staged_store).quarantine_restored(actor)
            native_targets = NativeRegistry(staged_store).fence_restored_targets(actor)
            provider_fences = Migrations(staged_store).fence_restored(actor)
            remote_fences = Remote(staged_store).fence_restored(actor)
            browser_fences = Browser.fence_restored(staged_store,actor)
            connectors_paused = Connectors(staged_store).fence_restored(actor)
            with self.store.transaction() as active:
                restored.apply_recovery_authority(actor,active)
                skills.apply_recovery_authority(actor,active)
                triggers = automation.fence_restored_triggers(actor,active,now=int(time.time()))
                paused_bots = bots.fence_restored_bots(actor,active)
                _seal_for_publication(staged)
                # Publish in an isolated owner-controlled directory. The hard
                # link prevents replacing a peer publisher's database file.
                _require_fresh_destination(dest)
                try:
                    os.link(staged,dest)
                except FileExistsError as exc:
                    raise Rejected("RESTORE_DESTINATION_NOT_FRESH") from exc
                except OSError as exc:
                    raise Rejected("ATOMIC_INSTALL_UNAVAILABLE") from exc
        return {"checkpoint":name,"status":"restored","sourceUnchanged":True,"artifactsVerified":audited,
                "schedulesPaused":triggers["schedule"],"webhooksPaused":triggers["webhook"],
                "effectsNeedingReview":uncertain,"nativeTargetsNeedingReview":native_targets,
                "botsPaused":paused_bots, "connectorsNeedingAuthorization":connectors_paused,
                **provider_fences, **remote_fences, **browser_fences}
