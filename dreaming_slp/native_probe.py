"""A credential-free Codex App Server probe, separate from live native acceptance."""
import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import stat
import subprocess
import tempfile
from threading import Event, Thread
import time


MAX_MESSAGE = 1024 * 1024


@dataclass(frozen=True)
class Probe:
    transport: str
    ephemeral_start: str
    provider_auth: str = "not_tested"
    native_turn: str = "not_tested"
    cross_account_continuity: str = "not_tested"


class ProbeError(Exception):
    pass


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
                message = json.loads(raw)
            except (ValueError, RecursionError) as exc:
                raise ProbeError("invalid_transport") from exc
            if not isinstance(message, dict):
                raise ProbeError("invalid_transport")
            if message.get("id") == wanted and "method" not in message:
                return message
            if time.monotonic() >= deadline:
                raise ProbeError("timeout")


def codex_probe(executable, *, timeout=5):
    executable = Path(executable)
    if not executable.is_absolute() or not executable.is_file() or not 0 < timeout <= 30:
        raise ValueError("absolute Codex executable and a bounded timeout required")
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "WINDIR", "SYSTEMROOT", "LANG"}}
    with tempfile.TemporaryDirectory(prefix="dreaming-slp-native-") as working:
        root = Path(working)
        for name in ("home", "codex", "tmp", "project", "runtime"):
            (root / name).mkdir(mode=stat.S_IRWXU)
        env.update(HOME=str(root / "home"), USERPROFILE=str(root / "home"), CODEX_HOME=str(root / "codex"),
                   XDG_RUNTIME_DIR=str(root / "runtime"), TEMP=str(root / "tmp"), TMP=str(root / "tmp"),
                   TMPDIR=str(root / "tmp"))
        try:
            process = subprocess.Popen([str(executable), "app-server", "--listen", "stdio://"],
                                       cwd=root / "project", env=env, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False)
        except OSError:
            return Probe("unavailable", "not_tested")
        try:
            rpc = Rpc(process, timeout)
            greeting = rpc.request("initialize", {"clientInfo": {"name": "dreaming_slp_probe", "version": "0.1.0"}})
            if not isinstance(greeting.get("result"), dict):
                return Probe("rejected", "not_tested")
            rpc.notify("initialized")
            try:
                reply = rpc.request("thread/start", {"cwd": str(root / "project"), "ephemeral": True,
                                                      "sandbox": "read-only", "approvalPolicy": "never"})
            except ProbeError as err:
                return Probe("initialized", str(err))
            if "error" in reply:
                error = reply["error"]
                message = str(error.get("message", "")).lower() if isinstance(error, dict) else ""
                if "sandbox helper" in message or "bubblewrap" in message:
                    return Probe("initialized", "sandbox_unavailable")
                return Probe("initialized", "rejected")
            result = reply.get("result")
            thread = result.get("thread") if isinstance(result, dict) else None
            valid = isinstance(thread, dict) and bool(thread.get("id")) and thread.get("ephemeral") is True
            return Probe("initialized", "verified" if valid else "unconfirmed")
        except ProbeError as err:
            return Probe(str(err), "not_tested")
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
    args = parser.parse_args()
    print(json.dumps(asdict(codex_probe(args.codex)), sort_keys=True))


if __name__ == "__main__":
    main()
