"""Read-only Cockpit CLI interoperability; no vendor code or credential access."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
from threading import Thread

from .accounts import Observation
from .store import Rejected

_MAX = 64 * 1024
_LABEL = re.compile(r"[a-zA-Z0-9_-]{1,80}\Z")
_ACCOUNT = re.compile(r"[a-zA-Z0-9_.@:-]{1,180}\Z")


@dataclass(frozen=True)
class QuotaReceipt:
    alias: str
    state: str
    allowance: int | None = None
    observed_at: int | None = None
    reset_at: int | None = None

    def observation(self, *, models, priority, excluded=False):
        return Observation(self.alias, "codex", frozenset(models), priority,
                           self.allowance if self.state == "available" else None,
                           self.observed_at, excluded=excluded)


def parse_quota(raw, *, alias, observed_at):
    """Caller gives provider-observed time, never the time of a cached CLI read."""
    if not isinstance(alias, str) or not _LABEL.fullmatch(alias):
        raise Rejected("VALIDATION")
    if not isinstance(raw, bytes) or len(raw) > _MAX:
        return QuotaReceipt(alias, "invalid_response")
    try:
        message = json.loads(raw)
    except (ValueError, RecursionError):
        return QuotaReceipt(alias, "invalid_response")
    quota = message.get("quota") if isinstance(message, dict) else None
    if not isinstance(quota, dict):
        return QuotaReceipt(alias, "invalid_response")
    status = quota.get("status")
    if status in ("stale", "failed", "unavailable"):
        return QuotaReceipt(alias, status)
    if status != "available" or type(observed_at) is not int or observed_at < 0:
        return QuotaReceipt(alias, "freshness_unknown")
    data = quota.get("data")
    if not isinstance(data, dict):
        return QuotaReceipt(alias, "invalid_response")
    effective = []
    resets = []
    for window in ("hourly", "weekly"):
        if data.get(window + "_window_present") is False:
            continue
        pct = data.get(window + "_percentage")
        reset_at = data.get(window + "_reset_time")
        if type(pct) is not int or not 0 <= pct <= 100:
            return QuotaReceipt(alias, "quota_unknown")
        effective.append(pct)
        if type(reset_at) is int and reset_at >= observed_at and pct == 0:
            resets.append(reset_at)
    if not effective:
        return QuotaReceipt(alias, "quota_unknown")
    # Reset is a wake hint only; the next observation must confirm positive quota.
    return QuotaReceipt(alias, "available", min(effective), observed_at, max(resets) if resets else None)


class CockpitQuota:
    def __init__(self, argv, *, directory, home, timeout=5):
        if (not isinstance(argv, (list,tuple)) or not argv or not all(isinstance(x,str) for x in argv) or
            not Path(argv[0]).is_absolute() or not Path(argv[0]).is_file() or type(timeout) not in (float,int) or not 0 < timeout <= 30):
            raise Rejected("INVALID_COCKPIT_CONFIG")
        self.argv = tuple(argv)
        self.directory, self.home, self.timeout = Path(directory), Path(home), timeout
        if not all(p.is_absolute() and p.is_dir() for p in (self.directory,self.home)):
            raise Rejected("INVALID_COCKPIT_CONFIG")

    def read(self, account_ref, *, alias, observed_at=None):
        if (not isinstance(account_ref,str) or not _ACCOUNT.fullmatch(account_ref) or account_ref.startswith("-") or
            not isinstance(alias, str) or not _LABEL.fullmatch(alias)):
            raise Rejected("VALIDATION")
        env = {key: value for key,value in os.environ.items() if key.upper() in ("PATH","SYSTEMROOT","WINDIR","LANG")}
        env.update(HOME=str(self.home),USERPROFILE=str(self.home))
        try:
            process = subprocess.Popen([*self.argv,"account","quota","codex",account_ref,"--json"],cwd=self.directory,env=env,
                                       stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,shell=False)
        except OSError:
            return QuotaReceipt(alias,"cli_unavailable")
        buffer = Queue(maxsize=1)
        def capture():
            try:
                buffer.put_nowait(process.stdout.read(_MAX+1))
            except (OSError,ValueError):
                buffer.put_nowait(b"")
        reader = Thread(target=capture,daemon=True)
        reader.start()
        try:
            raw = buffer.get(timeout=self.timeout)
            if len(raw)>_MAX:
                return QuotaReceipt(alias,"invalid_response")
            if process.wait(timeout=self.timeout):
                return QuotaReceipt(alias,"cli_unavailable")
            return parse_quota(raw,alias=alias,observed_at=observed_at)
        except (Empty,subprocess.TimeoutExpired):
            return QuotaReceipt(alias,"timeout")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)
            reader.join(timeout=2)
            process.stdout.close()
