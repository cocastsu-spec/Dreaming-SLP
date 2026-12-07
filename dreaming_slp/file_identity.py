"""Portable local file identity checks used before reading private runtime data."""
from pathlib import Path
import stat


class UnsafeSQLiteFiles(ValueError):
    """A bare, canonical database path and regular private sidecars are required."""


def checked_sqlite_files(path, *, allow_missing=False):
    """Inspect the observed file set; not a race-proof filesystem sandbox."""
    def redirected(info):
        return stat.S_ISLNK(info.st_mode) or bool(
            getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        )

    path = Path(path)
    try:
        parent = path.parent
        if not path.is_absolute() or parent.resolve(strict=True) != parent:
            raise UnsafeSQLiteFiles
        directory = parent.lstat()
        if redirected(directory) or not stat.S_ISDIR(directory.st_mode):
            raise UnsafeSQLiteFiles
        for suffix in ("", "-wal", "-shm", "-journal"):
            entry = path.with_name(path.name + suffix)
            try:
                info = entry.lstat()
            except FileNotFoundError:
                if suffix or allow_missing:
                    continue
                raise
            if redirected(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise UnsafeSQLiteFiles
        return path
    except (OSError, RuntimeError) as exc:
        raise UnsafeSQLiteFiles from exc


def same_path_and_handle(path_stat, handle_stat, *, windows_executable=False):
    # On Windows, lstat may report creation time in st_ctime_ns while
    # fstat reports the NTFS change time in that slot. Use the explicitly
    # shared creation timestamp only for the path-to-handle comparison.
    # Callers should still check change timestamps within each source.
    windows = hasattr(path_stat, "st_birthtime_ns") and hasattr(handle_stat, "st_birthtime_ns") and hasattr(path_stat, "st_file_attributes")
    clock = "st_birthtime_ns" if windows else "st_ctime_ns"
    fields = ("st_dev", "st_ino", "st_nlink", "st_size", "st_mtime_ns", clock)
    if not all(getattr(path_stat, field) == getattr(handle_stat, field) for field in fields):
        return False
    # Windows infers execute bits from the .exe filename on path stats.
    # The opened binary handle does not carry its pathname for this inference.
    mask = ~0o111 if windows and windows_executable else ~0
    return (path_stat.st_mode & mask) == (handle_stat.st_mode & mask)
