"""Validate a preview ZIP against an independently obtained digest without extracting it."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from .verify_worker_install import (StageVerificationError, _CHECKSUMS, _EXPECT, _ITEM_LIMIT,
                                    _SHA, _TOTAL_LIMIT, _is_redirect, _manifest, _validate_inventory)


_ARCHIVE_LIMIT = _TOTAL_LIMIT + 64 * 1024


def _verified_archive(path, expected_sha256):
    if not isinstance(expected_sha256,str) or not _SHA.fullmatch(expected_sha256):
        raise StageVerificationError("EXPECTED_ZIP_SHA_INVALID")
    path = Path(path)
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise StageVerificationError("PREVIEW_ZIP_PATH_UNCONFIRMED")
    before = path.lstat()
    if (_is_redirect(before) or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or not 0 < before.st_size <= _ARCHIVE_LIMIT):
        raise StageVerificationError("PREVIEW_ZIP_FILE_UNCONFIRMED")
    flags = os.O_RDONLY | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_NONBLOCK",0) | getattr(os,"O_BINARY",0)
    with os.fdopen(os.open(path,flags),"rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before,opened) or opened.st_nlink != 1:
            raise StageVerificationError("PREVIEW_ZIP_FILE_CHANGED")
        raw = handle.read(_ARCHIVE_LIMIT+1)
        after = os.fstat(handle.fileno())
        if len(raw) != before.st_size or (opened.st_size,opened.st_mtime_ns) != (after.st_size,after.st_mtime_ns):
            raise StageVerificationError("PREVIEW_ZIP_FILE_CHANGED")
    digest = sha256(raw).hexdigest()
    if digest != expected_sha256.lower():
        raise StageVerificationError("PREVIEW_ZIP_SHA_MISMATCH")
    with ZipFile(BytesIO(raw)) as archive:
        entries = archive.infolist()
        if (archive.comment or [entry.filename for entry in entries] != sorted(_EXPECT | {_CHECKSUMS})
                or any(entry.filename != entry.orig_filename or entry.compress_type != ZIP_STORED
                       or entry.flag_bits & 1 or not 0 <= entry.file_size <= _ITEM_LIMIT
                       or entry.compress_size != entry.file_size
                       or not stat.S_ISREG(entry.external_attr >> 16) for entry in entries)
                or sum(entry.file_size for entry in entries) > _TOTAL_LIMIT):
            raise StageVerificationError("PREVIEW_ZIP_LAYOUT_UNCONFIRMED")
        files = {entry.filename:archive.read(entry) for entry in entries}
    stage_sha = _validate_inventory(files)
    _manifest(files["orca-plugin.json"])
    return files, {"classification":"VERIFIED_STAGED_PREVIEW_ONLY","files":len(files),"stageSha256":stage_sha,
                   "zipSha256":digest,"installedAcceptance":"NOT_RUN"}


def verify(path, expected_sha256):
    return _verified_archive(path,expected_sha256)[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip",type=Path,required=True)
    parser.add_argument("--expected-sha256",required=True)
    opts = parser.parse_args()
    try:
        result = verify(opts.zip,opts.expected_sha256)
    except StageVerificationError as error:
        result = {"error":str(error)}
    except (OSError, ValueError, RuntimeError, BadZipFile):
        result = {"error":"PREVIEW_ZIP_VERIFICATION_FAILED"}
    print(json.dumps(result,sort_keys=True))
    return 2 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
