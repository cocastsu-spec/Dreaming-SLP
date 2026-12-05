"""Validate tracked Git archive inventory before staging it on Windows."""
import argparse
import json
from pathlib import Path
import re
import stat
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


def verify_archive(path, candidate):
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
            if not {"scripts/stage_orca.py", "orca/orca-plugin.json"} <= plain_files:
                raise ArchiveRejected("MISSING_STAGE_ENTRY")
            return {"status":"PASS", "candidate":candidate, "files":len(plain_files)}
    except (BadZipFile, OSError, UnicodeError) as exc:
        raise ArchiveRejected("INVALID_ARCHIVE") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--candidate", required=True)
    args = parser.parse_args()
    try:
        result = verify_archive(args.source,args.candidate)
    except ArchiveRejected as exc:
        print(json.dumps({"status":"FAIL","reason":str(exc)}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
