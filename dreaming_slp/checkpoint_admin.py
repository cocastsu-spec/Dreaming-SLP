"""Capture and restore an explicitly selected local Dreaming-SLP database copy."""
import argparse
from pathlib import Path
import sqlite3
import stat

from .checkpoints import Checkpoints
from .file_identity import UnsafeSQLiteFiles, checked_sqlite_files
from .store import Principal, Rejected, Store, canonical


_DB = "dreaming-slp.sqlite"


def _directory(path):
    if not path.is_absolute() or path.resolve() != path or not path.is_dir():
        raise Rejected("CHECKPOINT_DIRECTORY_UNAVAILABLE")
    if getattr(path.lstat(),"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise Rejected("CHECKPOINT_DIRECTORY_UNAVAILABLE")
    return path


def _separate(*paths):
    for index, path in enumerate(paths):
        for other in paths[index+1:]:
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise Rejected("CHECKPOINT_DIRECTORIES_MUST_BE_SEPARATE")


def _source(data):
    try:
        path = checked_sqlite_files(data / _DB)
    except UnsafeSQLiteFiles as exc:
        raise Rejected("CHECKPOINT_SOURCE_UNAVAILABLE") from exc
    store = Store(path,initialize=False)
    with store.read_snapshot() as db:
        schema = db.execute("PRAGMA user_version").fetchone()[0]
        if (schema not in (1,2)
                or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='aggregates'").fetchone()):
            raise Rejected("CHECKPOINT_SOURCE_UNSUPPORTED")
        has_identity = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='store_identity'").fetchone()
        if not has_identity:
            # Historical schema 1 snapshots may predate incarnation tracking.
            if schema == 1:
                return store
            raise Rejected("CHECKPOINT_SOURCE_UNSUPPORTED")
        instance = Store.instance(db)
    return Store(path,initialize=False,expected_instance=instance)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data",type=Path,required=True,help="existing worker data directory")
    parser.add_argument("--backups",type=Path,required=True,help="existing separate private backup directory")
    actions = parser.add_subparsers(dest="action",required=True)
    actions.add_parser("capture").add_argument("name")
    for verb in ("restore","rehearse"):
        restore = actions.add_parser(verb)
        restore.add_argument("name")
        restore.add_argument("--destination-data",type=Path,required=True,help="existing separate empty directory")
    opts = parser.parse_args()
    try:
        data, backups = _directory(opts.data), _directory(opts.backups)
        if opts.action in {"restore","rehearse"}:
            dest = _directory(opts.destination_data)
            _separate(data,backups,dest)
            if any(dest.iterdir()):
                raise Rejected("RESTORE_DESTINATION_NOT_FRESH")
        else:
            _separate(data,backups)
        service = Checkpoints(_source(data),backups)
        if opts.action == "capture":
            actor = Principal("local-operator",frozenset({"checkpoint.capture@system"}))
            result = service.capture(actor,opts.name)
        else:
            actor = Principal("local-operator",frozenset({"checkpoint.restore@system","memory.backup@system"}))
            run = service.restore if opts.action == "restore" else service.rehearse
            result = run(actor,opts.name,destination=dest/_DB)
        public = {key:value for key,value in result.items() if key!="checkpoint"}
        print(canonical({"ok":True,"result":public,"classification":"LOCAL_DATABASE_ONLY",
                         "nativeResume":"NOT_RUN","installedAcceptance":"NOT_RUN"}))
    except Rejected as exc:
        print(canonical({"ok":False,"error":str(exc)}))
        return 2
    except (OSError, sqlite3.Error, RuntimeError):
        print(canonical({"ok":False,"error":"CHECKPOINT_IO_FAILED"}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
