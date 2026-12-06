"""Validate tracked Git archive inventory before staging it on Windows."""
import argparse
import hashlib
import json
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
                        hash_blob = hashlib.sha1(usedforsecurity=False) if len(candidate) == 40 else hashlib.sha256()
                        hash_blob.update(f"blob {row.file_size}\0".encode("ascii"))
                        with archive.open(row) as data:
                            while chunk := data.read(65536):
                                hash_blob.update(chunk)
                        if hash_blob.hexdigest() != expected_blobs[spelling]:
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
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--git", type=Path, help="trusted absolute Git executable")
    parser.add_argument("--checkout", type=Path, help="absolute checkout containing the candidate")
    args = parser.parse_args()
    if (args.git is None) != (args.checkout is None):
        parser.error("--git and --checkout must be provided together")
    try:
        expected = committed_blobs(args.git, args.checkout, args.candidate) if args.git else None
        result = verify_archive(args.source,args.candidate,expected_blobs=expected)
    except ArchiveRejected as exc:
        print(json.dumps({"status":"FAIL","reason":str(exc)}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
