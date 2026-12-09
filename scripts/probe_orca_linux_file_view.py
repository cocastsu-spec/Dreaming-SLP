"""Read only private Orca renderer PNGs from the disposable installed Linux probe."""
from pathlib import Path
import subprocess

from .probe_orca_folder_file_view import calibrate_file_ocr, pixel_result, press, take


def read_png(path, env):
    exe = Path("/usr/bin/tesseract")
    if not exe.is_file():
        return "OCR_NOT_AVAILABLE", None
    if path.is_symlink() or not path.is_file() or not 100 <= path.stat().st_size <= 4_000_000:
        return "OCR_IMAGE_UNVERIFIED", None
    try:
        reply = subprocess.run([exe, path, "stdout", "-l", "eng", "--psm", "6"], env=env,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=12, check=False)
        if reply.returncode or len(reply.stdout) > 16000:
            return "OCR_UNVERIFIED", None
        return None, reply.stdout.decode("utf-8", errors="strict")
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return "OCR_FAILED", None


def observer(temp, env, prepare, capture, stage):
    calibrated = False

    def read(target, run, neighbor_run, committed):
        nonlocal calibrated
        if not calibrated:
            failure = calibrate_file_ocr(temp, env, pixels=read_png) if stage == "b" else None
            if failure is not None:
                return failure
            calibrated = True
        suffix = stage + ("-committed" if committed else "")
        issue, image = take(temp, prepare, capture, suffix, [press("Xem file thay đổi")])
        if issue:
            return issue
        issue, ocr = read_png(image, env)
        if issue:
            return issue
        return pixel_result(ocr, target, committed=committed, run=run, neighbor_run=neighbor_run,
                            selection_bound=True)

    return read
