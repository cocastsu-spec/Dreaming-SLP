"""A credential-free Codex App Server probe, separate from live native acceptance."""
import argparse
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
import os
import re
from pathlib import Path
from queue import Empty, Full, Queue
import stat
import subprocess
import tempfile
from threading import Event, Thread
import time

from .file_identity import same_path_and_handle
from .model_catalog import picker_models
from .store import Rejected


MAX_MESSAGE = 1024 * 1024
_MAX_BINARY_BYTES = 512 * 1024 * 1024
_VERSION = r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:[-+][A-Za-z0-9][A-Za-z0-9.-]{0,48})?"
_AGENT = re.compile(rf"^(?:dreaming_slp_probe|codex_cli_rs)/({_VERSION})(?=\s|$)")


@dataclass(frozen=True)
class Probe:
    transport: str
    ephemeral_start: str
    provider_auth: str = "not_tested"
    native_turn: str = "not_tested"
    cross_account_continuity: str = "not_tested"
    observed_version: str | None = None
    version_pin: str = "unconfigured"
    isolated_profile: str = "not_tested"
    model_catalog: list | None = None
    executable_pin: str = "unconfigured"
    ephemeral_readback: str = "not_tested"


class ProbeError(Exception):
    pass


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("invalid JSON constant")


class Rpc:
    def __init__(self, process, timeout):
        self.process = process
        self.timeout = timeout
        self.messages = Queue(maxsize=64)
        self.sequence = 0
        self.overflow = Event()
        Thread(target=self._read, daemon=True).start()

    def _read(self):
        while True:
            raw = self.process.stdout.readline(MAX_MESSAGE + 1)
            message = raw if raw and len(raw) <= MAX_MESSAGE else None
            try:
                self.messages.put_nowait(message)
            except Full:
                self.overflow.set()
                return
            if message is None:
                return

    def _write(self, message):
        try:
            self.process.stdin.write((json.dumps(message) + "\n").encode())
            self.process.stdin.flush()
        except OSError as exc:
            raise ProbeError("unavailable") from exc

    def notify(self, method):
        self._write({"method": method})

    def request(self, method, params):
        self.sequence += 1
        wanted = self.sequence
        self._write({"id": wanted, "method": method, "params": params})
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                raw = self.messages.get(timeout=max(0, deadline - time.monotonic()))
            except Empty as exc:
                raise ProbeError("timeout") from exc
            if raw is None or self.overflow.is_set():
                raise ProbeError("invalid_transport")
            try:
                message = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
            except (ValueError, RecursionError) as exc:
                raise ProbeError("invalid_transport") from exc
            if not isinstance(message, dict):
                raise ProbeError("invalid_transport")
            response_id = message.get("id")
            # A server request can reuse our ID in the opposite direction.
            # Python also considers True and 1.0 equal to 1; neither is our ID.
            if type(response_id) is int and response_id == wanted and "method" not in message:
                if (message.get("jsonrpc", "2.0") != "2.0"
                        or ("result" in message) == ("error" in message)):
                    raise ProbeError("invalid_transport")
                if "error" in message:
                    error = message["error"]
                    if (not isinstance(error, dict) or type(error.get("code")) is not int
                            or not isinstance(error.get("message"), str)):
                        raise ProbeError("invalid_transport")
                return message
            if time.monotonic() >= deadline:
                raise ProbeError("timeout")


def _probe_rpc(rpc, workspace, expected_version, isolated_home, *, catalog_only=False, thread_readback=False):
    greeting = rpc.request("initialize", {"clientInfo": {"name": "dreaming_slp_probe", "version": "0.1.0"}})
    info = greeting.get("result")
    if not isinstance(info, dict):
        return Probe("rejected", "not_tested")
    agent = info.get("userAgent")
    observed = _AGENT.match(agent) if isinstance(agent, str) and len(agent) <= 1024 else None
    version = observed.group(1) if observed else None
    pin = ("unconfigured" if expected_version is None else "unverifiable" if version is None else
           "matched" if version == expected_version else "mismatch")

    def result(ephemeral, profile="empty_verified"):
        return Probe("initialized", ephemeral, observed_version=version, version_pin=pin, isolated_profile=profile)

    if pin in ("unverifiable", "mismatch"):
        return result("not_tested", "not_tested")
    reported_home = info.get("codexHome")
    if not isinstance(reported_home, str) or len(reported_home) > 4096 or Path(reported_home) != isolated_home:
        return result("not_tested", "home_unconfirmed")
    rpc.notify("initialized")
    try:
        account = rpc.request("account/read", {"refreshToken":False}).get("result")
    except ProbeError:
        return result("not_tested", "account_unconfirmed")
    # Never continue if the supposedly empty profile resolves a user or login.
    if (not isinstance(account, dict) or "account" not in account or account["account"] is not None
            or account.get("userId") is not None or account.get("requiresOpenaiAuth") is not True):
        return result("not_tested", "account_unconfirmed")
    if catalog_only:
        if pin != "matched":
            return result("not_tested")
        try:
            reply = rpc.request("model/list", {"includeHidden":False,"limit":100})
            return replace(result("not_tested"),model_catalog=picker_models(reply.get("result")))
        except (ProbeError, Rejected):
            return result("not_tested")
    launch = {"cwd":str(workspace), "ephemeral":True, "sandbox":"read-only", "approvalPolicy":"never"}
    try:
        reply = rpc.request("thread/start", launch)
    except ProbeError as err:
        return result(str(err))
    if "error" in reply:
        error = reply["error"]
        message = str(error.get("message", "")).lower() if isinstance(error, dict) else ""
        return result("sandbox_unavailable" if "sandbox helper" in message or "bubblewrap" in message else "rejected")
    identity = _ephemeral_identity(reply)
    started = result("verified" if identity is not None else "unconfirmed")
    if not thread_readback or identity is None:
        return started
    try:
        status = _readback_isolated_threads(rpc, reply, launch, workspace)
    except ProbeError as err:
        status = str(err)
    return replace(started,ephemeral_readback=status)


def _ephemeral_identity(reply, workspace=None):
    payload = reply.get("result")
    thread = payload.get("thread") if isinstance(payload, dict) else None
    identity = thread.get("id") if isinstance(thread, dict) else None
    if (not isinstance(identity, str) or not 0 < len(identity) <= 256
            or not identity.isascii() or not all("!" <= char <= "~" for char in identity)
            or thread.get("ephemeral") is not True):
        return None
    if workspace is not None:
        cwd = thread.get("cwd")
        if (type(cwd) is not str or len(cwd) > 4096 or Path(cwd) != workspace
                or thread.get("turns") != []):
            return None
    return identity


def _readback_isolated_threads(rpc, first, launch, workspace):
    first_id = _ephemeral_identity(first, workspace)
    if first_id is None:
        return "unconfirmed"
    second = rpc.request("thread/start", launch)
    if "error" in second:
        return "rejected"
    second_id = _ephemeral_identity(second, workspace)
    if second_id is None or second_id == first_id:
        return "unconfirmed"
    for identity in (first_id, second_id):
        reply = rpc.request("thread/read", {"threadId":identity,"includeTurns":False})
        if "error" in reply:
            return "rejected"
        if _ephemeral_identity(reply, workspace) != identity:
            return "unconfirmed"
    return "verified"


def _binary_signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mode, info.st_mtime_ns, info.st_ctime_ns


def _pinned_binary(path, expected):
    try:
        before = path.lstat()
        if (path.resolve(strict=True) != path or not stat.S_ISREG(before.st_mode) or
                getattr(before,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or
                not 0 < before.st_size <= _MAX_BINARY_BYTES):
            return "unverifiable", None
        flags = os.O_RDONLY | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_NONBLOCK",0) | getattr(os,"O_BINARY",0)
        with os.fdopen(os.open(path,flags),"rb") as f:
            opened = os.fstat(f.fileno())
            if not stat.S_ISREG(opened.st_mode) or not same_path_and_handle(before,opened,windows_executable=True):
                return "unverifiable", None
            remaining = before.st_size
            digest = sha256()
            while remaining:
                block = f.read(min(remaining,1024*1024))
                if not block:
                    return "unverifiable", None
                digest.update(block)
                remaining -= len(block)
            if f.read(1) or _binary_signature(os.fstat(f.fileno())) != _binary_signature(opened):
                return "unverifiable", None
        if _binary_signature(path.lstat()) != _binary_signature(before):
            return "unverifiable", None
    except (OSError,RuntimeError):
        return "unverifiable", None
    return ("matched",_binary_signature(before)) if digest.hexdigest() == expected else ("mismatch",None)


def _binary_still_selected(path, signature):
    try:
        return _binary_signature(path.lstat()) == signature
    except OSError:
        return False


def codex_probe(executable, *, timeout=5, expected_version=None, expected_sha=None, catalog_only=False,
                thread_readback=False):
    if thread_readback and (catalog_only or expected_version is None or expected_sha is None):
        raise ValueError("thread readback requires exact Codex version and executable pins, without catalog mode")
    if catalog_only and expected_version is None:
        raise ValueError("catalog inspection requires an exact Codex version pin")
    if expected_version is not None and (not isinstance(expected_version,str) or not re.fullmatch(_VERSION,expected_version)):
        raise ValueError("invalid expected Codex version")
    if expected_sha is not None and (not isinstance(expected_sha,str) or not re.fullmatch(r"[a-f0-9]{64}",expected_sha)):
        raise ValueError("invalid expected Codex executable digest")
    executable = Path(executable)
    if not executable.is_absolute() or not executable.is_file() or not 0 < timeout <= 30:
        raise ValueError("absolute Codex executable and a bounded timeout required")
    pin, signature = "unconfigured", None
    if expected_sha is not None:
        pin, signature = _pinned_binary(executable,expected_sha)
        if pin != "matched":
            return Probe("unavailable","not_tested",executable_pin=pin)
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "WINDIR", "SYSTEMROOT", "LANG"}}
    with tempfile.TemporaryDirectory(prefix="dreaming-slp-native-") as working:
        root = Path(working).resolve()
        for name in ("home", "codex", "tmp", "project", "runtime"):
            (root / name).mkdir(mode=stat.S_IRWXU)
        (root / "codex" / "config.toml").write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")
        env.update(HOME=str(root / "home"), USERPROFILE=str(root / "home"), CODEX_HOME=str(root / "codex"),
                   XDG_CONFIG_HOME=str(root / "home"), XDG_DATA_HOME=str(root / "home"),
                   XDG_CACHE_HOME=str(root / "tmp"), XDG_RUNTIME_DIR=str(root / "runtime"), TEMP=str(root / "tmp"), TMP=str(root / "tmp"),
                   TMPDIR=str(root / "tmp"))
        if catalog_only or thread_readback:
            # Neither diagnostic requires a live API or a provider turn.
            env["OPENAI_BASE_URL"] = "http://127.0.0.1:0/v1"
        if signature is not None and not _binary_still_selected(executable,signature):
            return Probe("unavailable","not_tested",executable_pin="unverifiable")
        try:
            process = subprocess.Popen([str(executable), "app-server", "--listen", "stdio://"],
                                       cwd=root / "project", env=env, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False)
        except OSError:
            return Probe("unavailable", "not_tested",executable_pin=pin)
        try:
            rpc = Rpc(process, timeout)
            result = _probe_rpc(rpc,root / "project",expected_version,root / "codex",catalog_only=catalog_only,
                                thread_readback=thread_readback)
            if signature is not None and not _binary_still_selected(executable,signature):
                return Probe("unavailable","not_tested",executable_pin="unverifiable")
            return replace(result,executable_pin=pin)
        except ProbeError as err:
            return Probe(str(err), "not_tested",executable_pin=pin)
        finally:
            # Close only the exact process started by the probe.
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
            process.stdin.close()
            process.stdout.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("codex")
    parser.add_argument("--expected-version")
    parser.add_argument("--expected-sha")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--catalog-only", action="store_true")
    mode.add_argument("--thread-readback", action="store_true")
    args = parser.parse_args()
    print(json.dumps(asdict(codex_probe(args.codex,expected_version=args.expected_version,expected_sha=args.expected_sha,
                            catalog_only=args.catalog_only,thread_readback=args.thread_readback)), sort_keys=True))


if __name__ == "__main__":
    main()
