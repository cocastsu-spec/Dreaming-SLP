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


def _pipe_roundtrip():
    """Child-only Windows loopback probe; never connects to an existing app."""
    from multiprocessing.connection import Client, Listener
    from secrets import token_bytes, token_hex
    from threading import Event, Thread

    address = r"\\.\pipe\dreaming-slp-probe-" + token_hex(16)
    auth = token_bytes(32)
    done = Event()
    stage = "create"
    try:
        with Listener(address, family="AF_PIPE", authkey=auth) as listener:
            stage = "roundtrip"

            def send():
                try:
                    with Client(address, family="AF_PIPE", authkey=auth) as client:
                        client.send_bytes(b"v")
                        if client.recv_bytes(1) == b"v":
                            done.set()
                except (OSError, EOFError):
                    pass

            Thread(target=send,daemon=True).start()
            with listener.accept() as channel:
                if channel.recv_bytes(1) != b"v":
                    return {"status":"blocked","stage":stage,"errno":None}
                channel.send_bytes(b"v")
                return {"status":"available"} if done.wait(1) else {"status":"blocked","stage":stage,"errno":None}
    except (OSError, EOFError, ValueError) as exc:
        return {"status":"blocked","stage":stage,"errno":getattr(exc,"errno",None)}


def _probe_windows_pipe(native_platform):
    if native_platform != "windows":
        return {"status":"not_applicable"}
    try:
        reply = subprocess.run([sys.executable,"-I","-B",str(Path(__file__).resolve()),"--pipe-child"],
                               stdin=subprocess.DEVNULL,capture_output=True,shell=False,timeout=5,check=True)
        row = json.loads(reply.stdout)
        if row == {"status":"available"}:
            return row
        if (isinstance(row,dict) and set(row)=={"status","stage","errno"} and row["status"]=="blocked" and
                row["stage"] in ("create","roundtrip") and
                (row["errno"] is None or type(row["errno"]) is int and 0 <= row["errno"] <= 65535)):
            return row
    except subprocess.TimeoutExpired:
        return {"status":"blocked","stage":"timeout","errno":None}
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        pass
    return {"status":"blocked","stage":"probe_unavailable","errno":None}


def machine_pair():
    # IsWow64Process2 reports process emulation separately from native OS.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    call = kernel.IsWow64Process2
    call.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort))
    call.restype = ctypes.c_int
    process, native = ctypes.c_ushort(), ctypes.c_ushort()
    if not call(kernel.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native)):
        raise OSError("Native machine not confirmed")
    return process.value, native.value


def _windows_11_x64_host(native_platform):
    if native_platform != "windows":
        return "not_applicable"
    try:
        version = sys.getwindowsversion()
        if version.product_type not in (1, 2, 3):
            return "unknown"
        if version.product_type != 1:
            return "not_workstation"
        if version.major != 10 or version.build < 22000:
            return "not_windows_11"
        process, native = machine_pair()
    except (AttributeError, OSError):
        return "unknown"
    if native == 0:
        return "unknown"
    if native != 0x8664:
        return "not_x64_host"
    return "not_native_process" if process else "native_x64_workstation"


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


def _windows_thread_desktop_input(loader=None):
    """Read UOI_IO on this thread's borrowed desktop; send no input."""
    try:
        if loader is None:
            loader = ctypes.WinDLL
        user32, kernel32 = loader("user32"), loader("kernel32")
        current = kernel32.GetCurrentThreadId
        current.argtypes = []
        current.restype = ctypes.c_uint32
        desktop = user32.GetThreadDesktop
        desktop.argtypes = [ctypes.c_uint32]
        desktop.restype = wintypes.HANDLE
        read = user32.GetUserObjectInformationW
        read.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                         ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
        read.restype = ctypes.c_int32
        handle = desktop(current())  # Borrowed; never close or switch it.
        receives_input, needed = ctypes.c_int32(), ctypes.c_uint32()
        if not handle or not read(handle, 6, ctypes.byref(receives_input),
                                  ctypes.sizeof(receives_input), ctypes.byref(needed)):
            return "unconfirmed"
        if needed.value != ctypes.sizeof(receives_input):
            return "unconfirmed"
        return "receiving_input" if receives_input.value else "not_receiving_input"
    except (OSError, AttributeError):
        return "unconfirmed"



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
    sockets["windowsNamedPipe"] = _probe_windows_pipe(native_platform)
    display = (_windows_display() if native_platform == "windows" else
               "possible" if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") else "missing")
    host = _windows_11_x64_host(native_platform)
    input_desktop = (_windows_thread_desktop_input() if native_platform == "windows" and display == "possible"
                     else "unconfirmed" if native_platform == "windows" else "not_applicable")
    gui_candidate = (host == "native_x64_workstation" and display == "possible"
                     and input_desktop == "receiving_input" and sockets["windowsNamedPipe"]["status"] == "available")
    out = {
        "os": native_platform,
        "python": list(sys.version_info[:3]),
        "executables": {name: "present" if path else "missing" for name,path in cli.items()},
        "transport": sockets,
        "display": display,
        "windows11X64Host": host,
        "windowsThreadDesktopInput": input_desktop,
        "windows11X64GuiPreflight": ("candidate" if gui_candidate else "blocked") if native_platform == "windows"
                                     else "not_applicable",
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
    if sys.argv[1:] == ["--pipe-child"]:
        if os.name != "nt":
            return 2
        print(json.dumps(_pipe_roundtrip()))
        return 0
    parser = argparse.ArgumentParser()
    for tool in ("orca","codex","paseo","cockpit","chromium"):
        parser.add_argument("--"+tool, type=Path)
    parser.add_argument("--orca-sha256",help="independently verified digest of the exact executable")
    print(json.dumps(inspect(**vars(parser.parse_args())),ensure_ascii=False,sort_keys=True,indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
