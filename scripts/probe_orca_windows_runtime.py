"""Observe a pinned, extracted Windows Orca runtime in a disposable CI profile."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
from tempfile import TemporaryDirectory
import time

from .probe_orca_linux_runtime import VERSION, digest, local_status

CLI_SHA = "87218ecde18345310965f073743a8098b60a62f424a083ce1b0745d46a504d0a"
DESKTOP_SHA = "f932b0e74175447fb8d0e1d47e28296cfecd87f656acf1c11e3cb221e0a1361a"
PORT = "6779"
_ENV_KEYS = ("SystemRoot","WINDIR","PATH","COMSPEC","PATHEXT","PROCESSOR_ARCHITECTURE")


def profile_env(root, parent):
    env = {key:parent[key] for key in _ENV_KEYS if key in parent}
    env["ORCA_SERVE_RUNTIME"] = "electron"
    for keys, label in ((("ORCA_USER_DATA_PATH",),"profile"),(("HOME","USERPROFILE"),"home"),
                        (("APPDATA",),"roaming"),(("LOCALAPPDATA",),"local"),(("TEMP","TMP"),"tmp")):
        directory = root / label
        directory.mkdir(parents=True,exist_ok=False)
        env.update({key:str(directory) for key in keys})
    return env


def inspect_runtime(cli,temp,parent,*, group_flag, worker=None):
    env = profile_env(temp/"primary",parent)
    sibling = profile_env(temp/"negative",parent)
    system = Path(env.get("SystemRoot",""))
    taskkill = system/"System32"/"taskkill.exe"
    if not system.is_absolute() or not taskkill.is_file():
        return "WINDOWS_PROCESS_CONTROL_UNAVAILABLE"
    if local_status(cli,env)[0] != "RUNTIME_UNREACHABLE":
        return "PROFILE_BASELINE_UNCONFIRMED"
    with (temp/"private-start.log").open("wb") as log:
        server = subprocess.Popen(
            [cli,"serve","--bind","127.0.0.1","--port",PORT,"--refuse-public","--no-pairing","--json"],
            env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,creationflags=group_flag,
        )
        try:
            cutoff = time.monotonic()+45
            while time.monotonic() < cutoff and server.poll() is None:
                state,identity = local_status(cli,env)
                if state == "RUNTIME_REACHABLE":
                    if local_status(cli,sibling)[0] != "RUNTIME_UNREACHABLE":
                        return "OTHER_PROFILE_NOT_ISOLATED"
                    if local_status(cli,env) != (state,identity):
                        return "RUNTIME_CHANGED"
                    if worker is not None:
                        outcome = worker(cli,env,temp)
                        return outcome if local_status(cli,env) == (state,identity) else "RUNTIME_CHANGED"
                    return "WINDOWS_PORTABLE_RUNTIME_OBSERVED"
                time.sleep(1)
            return "WINDOWS_RUNTIME_START_NOT_OBSERVED"
        finally:
            if server.poll() is None:
                # Exact owned Popen process only; never find targets by name.
                subprocess.run([taskkill,"/PID",str(server.pid),"/T","/F"],env=env,
                               stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,timeout=8,check=False)
                server.wait(timeout=8)


def probe(root, *, worker=None):
    if platform.system() != "Windows" or platform.machine().upper() not in {"AMD64","X86_64"}:
        return "UNSUPPORTED_HOST"
    try:
        cli, desktop = root/"resources"/"bin"/"orca.exe",root/"Orca.exe"
        if (cli.resolve(strict=True) != cli or desktop.resolve(strict=True) != desktop or
                digest(cli) != CLI_SHA or digest(desktop) != DESKTOP_SHA):
            return "WINDOWS_BINARY_DIGEST_MISMATCH"
        with TemporaryDirectory(prefix="slp-win-orca-") as folder:
            return inspect_runtime(cli,Path(folder).resolve(),os.environ,
                                   group_flag=subprocess.CREATE_NEW_PROCESS_GROUP,worker=worker)
    except (OSError,ValueError,subprocess.SubprocessError):
        return "WINDOWS_LOCAL_PROBE_FAILED"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload",type=Path)
    parser.add_argument("--worker",action="store_true")
    args = parser.parse_args()
    if args.worker:
        from .probe_orca_windows_worker import inspect_windows_worker
        worker = inspect_windows_worker
    else:
        worker = None
    verdict=probe(args.payload.resolve(),worker=worker)
    observed = verdict == "WINDOWS_DEV_WORKER_OBSERVED"
    print(json.dumps({"classification":verdict,"orcaVersion":VERSION,"artifact":"EXTRACTED_SETUP_PAYLOAD",
                      "runtimeMode":"ELECTRON_SERVER","installedGui":"NOT_RUN","pluginWorker":"DECLARATIONS_ONLY" if observed else "NOT_RUN","provider":"NOT_RUN",
                      "windowsAcceptance":"NOT_RUN"}))
    return 0 if observed or verdict == "WINDOWS_PORTABLE_RUNTIME_OBSERVED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
