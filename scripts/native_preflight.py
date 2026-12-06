"""Check which native gates are runnable without signing in or mutating host settings."""
import argparse
import ctypes
from ctypes import wintypes
from hashlib import file_digest
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import stat
import sys
from tempfile import TemporaryDirectory


def resolved(name, override, lookup=shutil.which):
    if override is None:
        found = lookup(name)
        return Path(found).absolute() if found else None
    override = Path(override)
    if not override.is_absolute() or not override.is_file():
        return None
    return override


def _probe_socket(family, *, bind=None):
    stage = "create"
    try:
        with socket.socket(family) as channel:
            if bind is not None:
                stage = "bind"
                channel.bind(bind)
                stage = "listen"
                channel.listen(1)
                channel.settimeout(1)
                stage = "roundtrip"
                with socket.socket(family) as client:
                    client.settimeout(1)
                    client.connect(channel.getsockname())
                    server, _ = channel.accept()
                    with server:
                        server.settimeout(1)
                        client.sendall(b"v")
                        if server.recv(1) != b"v":
                            return {"status":"blocked","errno":None,"stage":stage}
    except (OSError, ValueError) as exc:
        return {"status": "blocked", "errno": getattr(exc,"errno",None), "stage":stage}
    return {"status": "available"}


def _probe_unix(native_platform):
    if native_platform == "windows" or not hasattr(socket,"AF_UNIX"):
        return {"status":"not_applicable"}
    try:
        with TemporaryDirectory(prefix="dslp-ipc-") as path:
            return _probe_socket(socket.AF_UNIX, bind=str(Path(path)/"probe.sock"))
    except OSError as exc:
        return {"status":"blocked","errno":exc.errno,"stage":"temporary_directory"}


def _windows_display(loader=None):
    """Classify this process's window station, not the presence of an Orca GUI."""
    class UserObjectFlags(ctypes.Structure):
        # Win32 BOOL and DWORD are both exactly 32 bits.
        _fields_ = [("inherit", ctypes.c_int32), ("reserved", ctypes.c_int32),
                    ("flags", ctypes.c_uint32)]

    try:
        if loader is None:
            loader = ctypes.WinDLL
        user32 = loader("user32")
        current = user32.GetProcessWindowStation
        current.argtypes = []
        current.restype = wintypes.HANDLE
        read = user32.GetUserObjectInformationW
        read.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                         ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
        read.restype = ctypes.c_int32
        station = current()  # Borrowed handle, owned by the calling process.
        flags = UserObjectFlags()
        needed = ctypes.c_uint32()
        if not station or not read(station, 1, ctypes.byref(flags), ctypes.sizeof(flags), ctypes.byref(needed)):
            return "unknown"
        return "possible" if flags.flags & 1 else "missing"
    except (OSError, AttributeError):
        return "unknown"


def _orca_pin(path, expected):
    if expected is None:
        return "not_pinned"
    if not isinstance(expected,str) or not re.fullmatch(r"[0-9a-fA-F]{64}",expected):
        return "invalid_pin"
    try:
        metadata = path.lstat()
        if (path.resolve()!=path or not stat.S_ISREG(metadata.st_mode)
                or getattr(metadata,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return "unavailable"
        with path.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            if not os.path.samestat(metadata,opened):
                return "unavailable"
            digest = file_digest(handle,"sha256").hexdigest()
            end = os.fstat(handle.fileno())
        final = path.lstat()
        if (not os.path.samestat(metadata,final) or
                (metadata.st_size,metadata.st_mtime_ns)!=(opened.st_size,opened.st_mtime_ns) or
                (opened.st_size,opened.st_mtime_ns)!=(end.st_size,end.st_mtime_ns) or
                (end.st_size,end.st_mtime_ns)!=(final.st_size,final.st_mtime_ns)):
            return "unavailable"
    except (OSError,RuntimeError):
        return "unavailable"
    return "matched" if digest == expected.lower() else "mismatch"


def inspect(*, orca=None, orca_sha256=None, codex=None, paseo=None, cockpit=None, chromium=None, lookup=shutil.which):
    native_platform = platform.system().lower()
    cli = {
        "orca": resolved("orca-ide", orca, lookup),
        "codex": resolved("codex", codex, lookup),
        "paseo": resolved("paseo", paseo, lookup),
        "cockpit": resolved("cockpit-cli", cockpit, lookup),
        "chromium": resolved("chromium", chromium, lookup),
        "git": resolved("git", None, lookup),
        "node": resolved("node", None, lookup),
    }
    sockets = {"loopback": _probe_socket(socket.AF_INET, bind=("127.0.0.1",0))}
    sockets["unix"] = _probe_unix(native_platform)
    display = (_windows_display() if native_platform == "windows" else
               "possible" if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") else "missing")
    out = {
        "os": native_platform,
        "python": list(sys.version_info[:3]),
        "executables": {name: "present" if path else "missing" for name,path in cli.items()},
        "transport": sockets,
        "display": display,
        "orca_manifest": "not_run",
        "orca_identity": "not_checked",
        "release": "not_verified",
    }
    # PATH discovery is a presence observation, not authorization to execute.
    if orca is not None:
        out["orca_identity"] = _orca_pin(cli["orca"],orca_sha256) if cli["orca"] else "unavailable"
    if out["orca_identity"] == "matched":
        plugin = Path(__file__).resolve().parents[1] / "orca"
        try:
            check = subprocess.run([str(cli["orca"]), "plugin", "validate", str(plugin), "--json"],
                                   stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                   check=False,timeout=15,shell=False)
            out["orca_manifest"] = "validated" if check.returncode == 0 else "rejected"
        except subprocess.TimeoutExpired:
            out["orca_manifest"] = "timeout"
        except OSError:
            out["orca_manifest"] = "unavailable"
    return out


def main():
    parser = argparse.ArgumentParser()
    for tool in ("orca","codex","paseo","cockpit","chromium"):
        parser.add_argument("--"+tool, type=Path)
    parser.add_argument("--orca-sha256",help="independently verified digest of the exact executable")
    print(json.dumps(inspect(**vars(parser.parse_args())),ensure_ascii=False,sort_keys=True,indent=2))


if __name__ == "__main__":
    main()
