"""Inspect or register one explicitly selected, static folder of skill documents."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys

from .file_identity import UnsafeSQLiteFiles, checked_sqlite_files, same_path_and_handle
from .skills import SkillRegistry, _MAX_BYTES, _check_document_package, _digest, _manifest, _name, package_digest
from .store import Principal, Rejected, Store, canonical


def _pairs(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise Rejected("INVALID_SKILL_MANIFEST")
    return data


def _plain(path, *, directory):
    info = path.lstat()
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if (not check(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not directory and info.st_nlink != 1)):
        raise Rejected("SKILL_IMPORT_UNSAFE_PATH")
    return info


def _signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read(root, name, remaining):
    path = root.joinpath(*name.split("/"))
    parents = [root, *reversed(tuple(p for p in path.parents if root in p.parents))]
    before_dirs = [_signature(_plain(p, directory=True)) for p in parents]
    before = _plain(path, directory=False)
    if before.st_size > remaining:
        raise Rejected("INVALID_SKILL_PACKAGE")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (getattr(opened, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not same_path_and_handle(before, opened)):
            raise Rejected("SKILL_IMPORT_CHANGED")
        payload = stream.read(before.st_size + 1)
        if len(payload) != before.st_size or _signature(os.fstat(stream.fileno())) != _signature(opened):
            raise Rejected("SKILL_IMPORT_CHANGED")
    if (_signature(_plain(path, directory=False)) != _signature(before) or
            [_signature(_plain(p, directory=True)) for p in parents] != before_dirs):
        raise Rejected("SKILL_IMPORT_CHANGED")
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("inspect", "register", "status"))
    parser.add_argument("--source-dir", type=Path)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--scope")
    parser.add_argument("--expected-digest")
    args = parser.parse_args()
    try:
        register = args.operation == "register"
        store = None
        if register or args.operation == "status":
            _name(args.scope)
            _digest(args.expected_digest)
            if args.data is None:
                raise Rejected("SKILL_STORE_UNAVAILABLE")
            db = checked_sqlite_files(args.data / "dreaming-slp.sqlite")
            observed = Store(db,initialize=False)
            with observed.read_snapshot() as connection:
                if connection.execute("PRAGMA user_version").fetchone()[0] != 2:
                    raise Rejected("SKILL_STORE_UNAVAILABLE")
                instance = observed.instance(connection)
            store = Store(db,initialize=False,expected_instance=instance)
        elif any(value is not None for value in (args.data, args.scope, args.expected_digest)):
            raise Rejected("VALIDATION")
        if args.operation == "status":
            if args.source_dir is not None:
                raise Rejected("VALIDATION")
            actor = Principal("local-skill-status", frozenset({"skill.inspect@skills/" + args.scope}))
            version = SkillRegistry(store,initialize=False).inspect_version(actor, args.scope, args.expected_digest)
            print(canonical({"ok":True,"result":version}))
            return 0
        root = args.source_dir
        if root is None or not root.is_absolute() or root.resolve(strict=True) != root:
            raise Rejected("SKILL_IMPORT_UNSAFE_PATH")
        _plain(root, directory=True)
        raw = sys.stdin.buffer.read(128 * 1024 + 1)
        if len(raw) > 128 * 1024:
            raise Rejected("INVALID_SKILL_MANIFEST")
        manifest = _manifest(json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs))
        if manifest["requires"]:
            raise Rejected("SKILL_DOCUMENT_ONLY")
        files, remaining = {}, _MAX_BYTES
        for name in manifest["resources"]:
            files[name] = _read(root, name, remaining)
            remaining -= len(files[name])
        _check_document_package(manifest, files)
        value = package_digest(manifest, files)
        if register:
            if value != args.expected_digest:
                raise Rejected("SKILL_INTEGRITY")
            actor = Principal("local-skill-import", frozenset({"skill.register@skills/" + args.scope}))
            # Recheck path aliases after reading the selected source documents.
            # Registry writes additionally pin the earlier database incarnation.
            checked_sqlite_files(db)
            SkillRegistry(store).register(actor, args.scope, manifest, files, expected_digest=value)
        print(canonical({"ok":True,"result":{"skillId":manifest["id"],"version":manifest["version"],
                         "digest":value,"resourceCount":len(files),
                         "status":"REGISTERED_ONLY" if register else "INSPECTED"}}))
        return 0
    except Rejected as error:
        print(canonical({"ok":False,"error":str(error)}))
    except (UnsafeSQLiteFiles, sqlite3.Error):
        print(canonical({"ok":False,"error":"SKILL_STORE_UNAVAILABLE"}))
    except (ValueError, RecursionError):
        print(canonical({"ok":False,"error":"INVALID_SKILL_MANIFEST"}))
    except (OSError, RuntimeError):
        print(canonical({"ok":False,"error":"SKILL_IMPORT_UNAVAILABLE"}))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
