"""Validate tracked Git archive and extracted bytes before staging on Windows."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import unicodedata
from zipfile import BadZipFile, ZipFile


class ArchiveRejected(ValueError):
    pass


_SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)\Z", re.I)
_MAX_ENTRIES = 20_000
_MAX_BYTES = 128 * 1024 * 1024


def _member(name):
    parts = name.split("/")
    if any(
        not part or part in {".", ".."} or part.endswith((" ", ".")) or part.casefold() == ".git"
        or any(ord(c) < 32 or ord(c) == 127 or c in '\\:*?"<>|' for c in part)
        or _DEVICE.fullmatch(part.split(".", 1)[0].rstrip(" "))
        or re.search(r"~[0-9]+(?:\.|$)", part)
        for part in parts
    ):
        raise ArchiveRejected("NONPORTABLE_MEMBER")
    return parts


def committed_blobs(git, checkout, candidate):
    if not _SHA.fullmatch(candidate):
        raise ArchiveRejected("INVALID_CANDIDATE")
    if not Path(git).is_absolute() or not Path(checkout).is_absolute():
        raise ArchiveRejected("INVALID_GIT_SOURCE")
    try:
        listed = subprocess.run(
            [str(git), "--no-replace-objects", "-C", str(checkout), "ls-tree", "-rz", "--full-tree", candidate],
            check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=15, shell=False,
        ).stdout
        rows = listed.split(b"\0")
        if rows[-1] != b"" or not 1 <= len(rows)-1 <= _MAX_ENTRIES:
            raise ArchiveRejected("INVALID_GIT_TREE")
        expected = {}
        for row in rows[:-1]:
            metadata, name = row.split(b"\t", 1)
            mode, kind, oid = metadata.decode("ascii").split(" ")
            name = name.decode("utf-8")
            if (mode not in {"100644", "100755"} or kind != "blob" or not _SHA.fullmatch(oid)
                    or len(oid) != len(candidate) or name in expected):
                raise ArchiveRejected("UNSUPPORTED_GIT_TREE_ENTRY")
            _member(name)
            expected[name] = oid
        return expected
    except ArchiveRejected:
        raise
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ArchiveRejected("INVALID_GIT_TREE") from exc


def _blob_digest(candidate, size, handle):
    digest = hashlib.sha1(usedforsecurity=False) if len(candidate) == 40 else hashlib.sha256()
    digest.update(f"blob {size}\0".encode("ascii"))
    remaining = size
    while remaining:
        chunk = handle.read(min(remaining, 65536))
        if not chunk:
            raise ArchiveRejected("GIT_BLOB_MISMATCH")
        remaining -= len(chunk)
        digest.update(chunk)
    if handle.read(1):
        raise ArchiveRejected("GIT_BLOB_MISMATCH")
    return digest.hexdigest()


def _redirected(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def verify_extracted(root, candidate, expected_blobs):
    """Confirm extraction preserved the exact Git inventory and every byte."""
    if not _SHA.fullmatch(candidate):
        raise ArchiveRejected("INVALID_CANDIDATE")
    root = Path(root)
    dirs = set()
    for name in expected_blobs:
        parts = name.split("/")
        dirs.update("/".join(parts[:i]) for i in range(1, len(parts)))
    try:
        info = root.lstat()
        if not root.is_absolute() or _redirected(info) or not stat.S_ISDIR(info.st_mode):
            raise ArchiveRejected("INVALID_EXTRACTED_ROOT")
        if root.resolve(strict=True) != root:
            raise ArchiveRejected("INVALID_EXTRACTED_ROOT")
        pending = [(root, "")]
        seen = set()
        total = 0
        while pending:
            directory, base = pending.pop()
            info = directory.lstat()
            if _redirected(info) or not stat.S_ISDIR(info.st_mode):
                raise ArchiveRejected("UNSUPPORTED_EXTRACTED_MEMBER")
            for path in directory.iterdir():
                name = base + path.name
                info = path.lstat()
                if _redirected(info):
                    raise ArchiveRejected("UNSUPPORTED_EXTRACTED_MEMBER")
                if name in dirs and stat.S_ISDIR(info.st_mode):
                    pending.append((path, name + "/"))
                    continue
                if name not in expected_blobs:
                    raise ArchiveRejected("GIT_TREE_INVENTORY_MISMATCH")
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ArchiveRejected("UNSUPPORTED_EXTRACTED_MEMBER")
                total += info.st_size
                if total > _MAX_BYTES:
                    raise ArchiveRejected("ARCHIVE_LIMIT")
                with path.open("rb") as handle:
                    opened = os.fstat(handle.fileno())
                    if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened) or opened.st_nlink != 1:
                        raise ArchiveRejected("UNSUPPORTED_EXTRACTED_MEMBER")
                    if _blob_digest(candidate, info.st_size, handle) != expected_blobs[name]:
                        raise ArchiveRejected("GIT_BLOB_MISMATCH")
                seen.add(name)
        if seen != expected_blobs.keys():
            raise ArchiveRejected("GIT_TREE_INVENTORY_MISMATCH")
        return {"status":"PASS", "candidate":candidate, "files":len(seen), "extractedGitBlobs":"MATCHED"}
    except (OSError, RuntimeError) as exc:
        raise ArchiveRejected("INVALID_EXTRACTED_TREE") from exc


def verify_archive(path, candidate, *, expected_blobs=None):
    if not isinstance(candidate, str) or not _SHA.fullmatch(candidate):
        raise ArchiveRejected("INVALID_CANDIDATE")
    try:
        if Path(path).stat().st_size > _MAX_BYTES:
            raise ArchiveRejected("ARCHIVE_LIMIT")
        with ZipFile(path) as archive:
            if archive.comment != candidate.encode("ascii"):
                raise ArchiveRejected("ARCHIVE_CANDIDATE_MISMATCH")
            entries = archive.infolist()
            if not 1 <= len(entries) <= _MAX_ENTRIES or sum(row.file_size for row in entries) > _MAX_BYTES:
                raise ArchiveRejected("ARCHIVE_LIMIT")
            names, prefixes, plain_files = set(), {}, set()
            for row in entries:
                directory = row.is_dir()
                spelling = row.orig_filename[:-1] if directory else row.orig_filename
                if spelling in names:
                    raise ArchiveRejected("DUPLICATE_MEMBER")
                names.add(spelling)
                parts = _member(spelling)
                kind = stat.S_IFMT(row.external_attr >> 16)
                if (kind not in ((0, stat.S_IFDIR) if directory else (0, stat.S_IFREG))
                        or row.external_attr & 0x400 or (directory and row.file_size)):
                    raise ArchiveRejected("UNSUPPORTED_MEMBER")
                for end in range(1,len(parts)+1):
                    prefix = "/".join(parts[:end])
                    is_file = end == len(parts) and not directory
                    folded = unicodedata.normalize("NFC",prefix.casefold())
                    if prefixes.setdefault(folded,(prefix,is_file)) != (prefix,is_file):
                        raise ArchiveRejected("AMBIGUOUS_MEMBER")
                if not directory:
                    plain_files.add(spelling)
                    if expected_blobs is not None:
                        if spelling not in expected_blobs:
                            raise ArchiveRejected("GIT_TREE_INVENTORY_MISMATCH")
                        with archive.open(row) as data:
                            digest = _blob_digest(candidate, row.file_size, data)
                        if digest != expected_blobs[spelling]:
                            raise ArchiveRejected("GIT_BLOB_MISMATCH")
            if not {"scripts/stage_orca.py", "orca/orca-plugin.json"} <= plain_files:
                raise ArchiveRejected("MISSING_STAGE_ENTRY")
            result = {"status":"PASS", "candidate":candidate, "files":len(plain_files)}
            if expected_blobs is not None:
                if plain_files != expected_blobs.keys():
                    raise ArchiveRejected("GIT_TREE_INVENTORY_MISMATCH")
                result["gitBlobs"] = "MATCHED"
            return result
    except (BadZipFile, OSError, UnicodeError, RuntimeError) as exc:
        raise ArchiveRejected("INVALID_ARCHIVE") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--source", type=Path)
    target.add_argument("--extracted", type=Path)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--git", type=Path, help="trusted absolute Git executable")
    parser.add_argument("--checkout", type=Path, help="absolute checkout containing the candidate")
    args = parser.parse_args()
    if (args.git is None) != (args.checkout is None):
        parser.error("--git and --checkout must be provided together")
    if args.extracted and args.git is None:
        parser.error("--extracted requires --git and --checkout")
    try:
        expected = committed_blobs(args.git, args.checkout, args.candidate) if args.git else None
        result = (verify_extracted(args.extracted,args.candidate,expected) if args.extracted else
                  verify_archive(args.source,args.candidate,expected_blobs=expected))
    except ArchiveRejected as exc:
        print(json.dumps({"status":"FAIL","reason":str(exc)}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
