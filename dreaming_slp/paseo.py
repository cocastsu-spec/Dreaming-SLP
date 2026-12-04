"""Paseo CLI observations pinned to an inspected upstream response format."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
from threading import Thread

from .store import Rejected


# Upstream getpaseo/paseo b31565fb: commands/provider/diagnostic.ts,
# commands/agent/run.ts and output/json.ts.
PROVIDERS = frozenset({"codex", "claude", "gemini", "pi", "omp", "opencode", "copilot"})
MAX_FRAME = 64 * 1024
_NATIVE_AGENT = re.compile(r"[A-Za-z0-9_-]{1,120}\Z")


@dataclass(frozen=True)
class PaseoObservation:
    provider: str
    transport: str
    native_inference: str = "unverified"


def _json(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_FRAME:
        raise Rejected("PASEO_RESPONSE_TOO_LARGE")
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError):
        raise Rejected("PASEO_INVALID_RESPONSE") from None
    if not isinstance(parsed, dict):
        raise Rejected("PASEO_INVALID_RESPONSE")
    return parsed


def launch_receipt(raw, *, provider, expected_cwd):
    """Paseo agentId is not proof of provider thread ID or a native turn."""
    row = _json(raw)
    if row.get("provider") != provider or provider not in PROVIDERS:
        raise Rejected("PASEO_PROVIDER_MISMATCH")
    actual = row.get("cwd")
    if (not isinstance(actual, str) or not Path(actual).is_absolute() or
        Path(actual).resolve() != Path(expected_cwd).resolve()):
        raise Rejected("PASEO_WORKTREE_MISMATCH")
    agent = row.get("agentId")
    if not isinstance(agent, str) or not _NATIVE_AGENT.fullmatch(agent):
        raise Rejected("PASEO_INVALID_RESPONSE")
    status = row.get("status")
    if status not in ("created", "running", "completed"):
        raise Rejected("PASEO_INVALID_RESPONSE")
    return {"agentId": agent, "provider": provider, "paseoStatus": status,
            "nativeThread": None, "nativeInference": "unverified"}


class PaseoProbe:
    def __init__(self, argv, *, directory, home, timeout=5):
        if (not isinstance(argv, (tuple,list)) or not argv or not all(isinstance(p, str) for p in argv) or
            not Path(argv[0]).is_absolute() or not Path(argv[0]).is_file() or type(timeout) not in (float, int) or
            not 0 < timeout <= 30):
            raise Rejected("PASEO_INVALID_CONFIG")
        self.argv = tuple(argv)
        self.directory, self.home = Path(directory), Path(home)
        if any(not p.is_absolute() or not p.is_dir() for p in (self.directory, self.home)) or self.directory == self.home:
            raise Rejected("PASEO_INVALID_CONFIG")
        self.timeout = timeout

    def diagnostic(self, provider):
        if provider not in PROVIDERS:
            raise Rejected("PASEO_UNSUPPORTED_PROVIDER")
        env = {k: v for k,v in os.environ.items() if k.upper() in ("PATH","WINDIR","SYSTEMROOT","LANG")}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), PASEO_HOME=str(self.home))
        try:
            p = subprocess.Popen([*self.argv, "provider", "diagnostic", provider, "--json"], cwd=self.directory,
                                 env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False)
        except OSError:
            return PaseoObservation(provider, "unavailable")
        result = Queue(maxsize=1)
        def read():
            try:
                result.put_nowait(p.stdout.read(MAX_FRAME + 1))
            except (OSError, ValueError):
                result.put_nowait(b"")
        reader = Thread(target=read, daemon=True)
        reader.start()
        try:
            raw = result.get(timeout=self.timeout)
            if len(raw) > MAX_FRAME:
                return PaseoObservation(provider,"oversized_response")
            if p.wait(timeout=self.timeout) != 0:
                return PaseoObservation(provider, "diagnostic_failed")
            row = _json(raw)
            if row.get("provider") != provider or not isinstance(row.get("diagnostic"), str):
                return PaseoObservation(provider, "provider_mismatch")
            # Never return the free-form provider diagnostic: it may contain local paths and commands.
            return PaseoObservation(provider, "diagnostic_received")
        except (Empty, subprocess.TimeoutExpired):
            return PaseoObservation(provider, "timeout")
        except Rejected:
            return PaseoObservation(provider, "invalid_response")
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=3)
            reader.join(timeout=2)
            p.stdout.close()
