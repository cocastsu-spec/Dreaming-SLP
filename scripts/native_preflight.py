"""Check which native gates are runnable without signing in or mutating host settings."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys


def resolved(name, override, lookup=shutil.which):
    if override is None:
        found = lookup(name)
        return Path(found).absolute() if found else None
    override = Path(override)
    if not override.is_absolute() or not override.is_file():
        return None
    return override


def _probe_socket(family, *, bind=None):
    try:
        with socket.socket(family) as channel:
            if bind is not None:
                channel.bind(bind)
    except (OSError, ValueError) as exc:
        return {"status": "blocked", "errno": getattr(exc,"errno",None)}
    return {"status": "available"}


def inspect(*, orca=None, codex=None, paseo=None, cockpit=None, chromium=None, lookup=shutil.which):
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
    sockets["unix"] = _probe_socket(socket.AF_UNIX) if hasattr(socket,"AF_UNIX") else {"status":"not_available"}
    display = native_platform == "windows" or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    out = {
        "os": native_platform,
        "python": list(sys.version_info[:3]),
        "executables": {name: "present" if path else "missing" for name,path in cli.items()},
        "transport": sockets,
        "display": "possible" if display else "missing",
        "orca_manifest": "not_run",
        "release": "not_verified",
    }
    if cli["orca"] is not None:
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
    print(json.dumps(inspect(**vars(parser.parse_args())),ensure_ascii=False,sort_keys=True,indent=2))


if __name__ == "__main__":
    main()
