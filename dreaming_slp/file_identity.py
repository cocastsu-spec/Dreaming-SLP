"""Compare equivalent metadata when opening a file previously checked by path."""


def same_path_and_handle(path_stat, handle_stat):
    # On Windows, lstat may report creation time in st_ctime_ns while
    # fstat reports the NTFS change time in that slot. Use the explicitly
    # shared creation timestamp only for the path-to-handle comparison.
    # Callers should still check change timestamps within each source.
    windows = hasattr(path_stat, "st_birthtime_ns") and hasattr(handle_stat, "st_birthtime_ns") and hasattr(path_stat, "st_file_attributes")
    clock = "st_birthtime_ns" if windows else "st_ctime_ns"
    fields = ("st_dev", "st_ino", "st_mode", "st_nlink", "st_size", "st_mtime_ns", clock)
    return all(getattr(path_stat, field) == getattr(handle_stat, field) for field in fields)
