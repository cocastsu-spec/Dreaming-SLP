"""ACP v1 session binding/cancellation over host-configured local stdio.

This narrow adapter offers no file/terminal/auth/MCP capabilities, and never
routes agent messages to tools. It is not the security sandbox for its child.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import subprocess
from threading import Event, Lock, Thread
import time
from uuid import uuid4

_PROTOCOL = 1
_FRAME_LIMIT = 64 * 1024
_TEXT_LIMIT = 16 * 1024
_STOP_REASONS = {"end_turn", "max_tokens", "max_turn_requests", "refusal", "cancelled"}


class AcpError(Exception):
    def __init__(self, code, *, method=None, rpc_code=None):
        super().__init__(code)
        self.code, self.method, self.rpc_code = code, method, rpc_code


def _deadline(timeout):
    if type(timeout) not in (int, float) or not 0.01 <= timeout <= 300:
        raise AcpError("INVALID_TIMEOUT")
    return time.monotonic() + timeout


def _opaque(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and not any(ord(c) < 32 for c in value)


@dataclass(frozen=True)
class SessionBinding:
    runtime: str
    native_id: str
    cwd: str


@dataclass(frozen=True)
class TurnTicket:
    binding: SessionBinding
    request_id: int
    connection_id: str


@dataclass(frozen=True)
class TurnOutcome:
    binding: SessionBinding
    request_id: int
    stop_reason: str
    cancel_requested: bool
    chunks: tuple[str, ...]
    truncated: bool

    @property
    def cancel_acknowledged(self):
        return self.cancel_requested and self.stop_reason == "cancelled"


class _Stdio:
    def __init__(self, argv, cwd):
        env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "WINDIR", "LANG")}
        try:
            self.process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                            bufsize=0, shell=False)
        except OSError as exc:
            raise AcpError("TRANSPORT_UNAVAILABLE") from exc
        self.output = Queue(maxsize=64)
        self.failed = Event()
        self.write_lock = Lock()
        self.thread = Thread(target=self._reader, daemon=True)
        self.thread.start()

    def _reader(self):
        pending = bytearray()
        try:
            while part := os.read(self.process.stdout.fileno(), 4096):
                pending.extend(part)
                while (end := pending.find(b"\n")) >= 0:
                    if end > _FRAME_LIMIT:
                        raise ValueError("oversized")
                    self.output.put_nowait(bytes(pending[:end]))
                    del pending[:end + 1]
                if len(pending) > _FRAME_LIMIT:
                    raise ValueError("oversized")
        except (OSError, ValueError, Full):
            pass
        finally:
            try:
                self.output.put_nowait(None)
            except Full:
                self.failed.set()

    def send(self, msg, deadline):
        try:
            payload = json.dumps(msg, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
            raise AcpError("VALIDATION") from exc
        if len(payload) > _FRAME_LIMIT:
            raise AcpError("FRAME_TOO_LARGE")
        remain = deadline - time.monotonic()
        if self.failed.is_set() or remain <= 0 or not self.write_lock.acquire(timeout=remain):
            raise AcpError("OUTCOME_UNCERTAIN")
        try:
            if self.failed.is_set():
                raise AcpError("OUTCOME_UNCERTAIN")
            result = Queue(maxsize=1)

            def write():
                remaining = memoryview(payload)
                try:
                    while remaining:
                        n = os.write(self.process.stdin.fileno(), remaining)
                        if n < 1:
                            raise OSError
                        remaining = remaining[n:]
                    result.put_nowait(True)
                except (OSError, ValueError):
                    result.put_nowait(False)

            Thread(target=write, daemon=True).start()
            try:
                written = result.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                written = False
            if not written:
                self.failed.set()
                raise AcpError("OUTCOME_UNCERTAIN")
        finally:
            self.write_lock.release()

    def receive(self, deadline):
        remain = deadline - time.monotonic()
        if self.failed.is_set() or remain <= 0:
            raise AcpError("OUTCOME_UNCERTAIN")
        try:
            raw = self.output.get(timeout=remain)
        except Empty as exc:
            self.failed.set()
            raise AcpError("OUTCOME_UNCERTAIN") from exc
        if raw is None:
            self.failed.set()
            raise AcpError("OUTCOME_UNCERTAIN")
        try:
            obj = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            self.failed.set()
            raise AcpError("INVALID_RPC") from exc
        if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0":
            self.failed.set()
            raise AcpError("INVALID_RPC")
        return obj

    def close(self):
        self.failed.set()
        child = self.process
        if child.poll() is None:
            try:
                child.terminate()
                child.wait(timeout=0.75)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)
        child.stdin.close()
        child.stdout.close()


class AcpAdapter:
    """One ACP wire connection and at most one logical session/active prompt.

    The trusted host supplies the executable, scope directory and runtime ID.
    A provider receives an empty MCP server list and minimal client capability
    advertisement; all executable/file/terminal RPC requests are refused.
    """

    def __init__(self, runtime, argv, *, directory, timeout=3.0):
        if (not _opaque(runtime) or not isinstance(argv, (list, tuple)) or not argv
                or any(not isinstance(arg, str) or "\x00" in arg for arg in argv)):
            raise AcpError("VALIDATION")
        exe, cwd = Path(argv[0]), Path(directory)
        if not exe.is_absolute() or not exe.is_file() or not cwd.is_absolute() or not cwd.is_dir():
            raise AcpError("VALIDATION")
        _deadline(timeout)
        self.runtime, self.argv, self.cwd, self.timeout = runtime, tuple(argv), str(cwd.resolve()), timeout
        self.connection_id = str(uuid4())
        self.binding = None
        self.transport = None
        self.used = False
        self.sequence = 0
        self.features = frozenset()
        self.state_lock, self.reader_lock = Lock(), Lock()
        self._pending = None
        self._cancel_requested = False
        self._fenced = False

    def __enter__(self):
        if self.used:
            raise AcpError("CONNECTION_ALREADY_USED")
        self.used = True
        self.transport = _Stdio(self.argv, self.cwd)
        try:
            reply = self._roundtrip("initialize", {
                "protocolVersion": _PROTOCOL, "clientCapabilities": {},
                "clientInfo": {"name": "dreaming-slp", "version": "0.1"},
            })
            if type(reply.get("protocolVersion")) is not int or reply["protocolVersion"] != _PROTOCOL:
                raise AcpError("UNSUPPORTED_PROTOCOL")
            caps = reply.get("agentCapabilities", {})
            if not isinstance(caps, dict):
                raise AcpError("INVALID_RPC")
            options = caps.get("sessionCapabilities", {})
            if not isinstance(options, dict):
                raise AcpError("INVALID_RPC")
            features = set()
            if caps.get("loadSession") is True:
                features.add("load")
            if isinstance(options.get("resume"), dict):
                features.add("resume")
            self.features = frozenset(features)
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.transport is not None:
            self.transport.close()
            self.transport = None

    def _ready(self):
        if self._fenced:
            raise AcpError("OUTCOME_UNCERTAIN")
        if self.transport is None:
            raise AcpError("NOT_CONNECTED")

    def supports(self, feature):
        return feature in self.features

    def require(self, feature):
        self._ready()
        if feature not in self.features:
            raise AcpError("UNSUPPORTED_FEATURE", method=feature)

    def _send(self, obj, deadline):
        self._ready()
        self.transport.send({"jsonrpc": "2.0", **obj}, deadline)

    def _request(self, method, params, deadline):
        with self.state_lock:
            self.sequence += 1
            request_id = self.sequence
        self._send({"id": request_id, "method": method, "params": params}, deadline)
        return request_id

    def _reply(self, wanted, method, deadline, on_update):
        transport = self.transport
        if transport is None:
            raise AcpError("NOT_CONNECTED")
        while True:
            value = transport.receive(deadline)
            msg_id = value.get("id")
            if "method" in value:
                if type(msg_id) in (int, str):
                    # No authorization or tool execution for agent-initiated RPC.
                    if value["method"] == "session/request_permission":
                        reply = {"result": {"outcome": {"outcome": "cancelled"}}}
                    else:
                        reply = {"error": {"code": -32601, "message": "Method not enabled"}}
                    self._send({"id": msg_id, **reply}, deadline)
                elif value["method"] == "session/update":
                    on_update(value.get("params"))
                continue
            if type(msg_id) is not int or msg_id != wanted:
                continue
            if "error" in value:
                error = value["error"]
                code = error.get("code") if isinstance(error, dict) else None
                raise AcpError("UNSUPPORTED_FEATURE" if code == -32601 else "AGENT_ERROR",
                               method=method, rpc_code=code if type(code) is int else None)
            if not isinstance(value.get("result"), dict):
                raise AcpError("INVALID_RPC", method=method)
            return value["result"]

    def _roundtrip(self, method, params, on_update=lambda _: None):
        self._ready()
        deadline = _deadline(self.timeout)
        request_id = self._request(method, params, deadline)
        return self._reply(request_id, method, deadline, on_update)

    def _ensure_no_binding(self):
        self._ready()
        if self.binding is not None:
            raise AcpError("SESSION_ALREADY_BOUND")

    @staticmethod
    def _updated_session(params):
        if not isinstance(params, dict) or not _opaque(params.get("sessionId")) or not isinstance(params.get("update"), dict):
            raise AcpError("INVALID_RPC")
        return params["sessionId"]

    def open(self):
        with self.reader_lock:
            return self._open_locked()

    def _open_locked(self):
        self._ensure_no_binding()
        seen = set()

        def track(params):
            seen.add(self._updated_session(params))
            if len(seen) > 1:
                raise AcpError("SESSION_MISMATCH")

        try:
            reply = self._roundtrip("session/new", {"cwd": self.cwd, "mcpServers": []}, track)
            session_id = reply.get("sessionId")
            if not _opaque(session_id):
                raise AcpError("INVALID_RPC")
            if seen and seen != {session_id}:
                raise AcpError("SESSION_MISMATCH")
        except AcpError:
            self._fenced = True
            raise
        self.binding = SessionBinding(self.runtime, session_id, self.cwd)
        return self.binding

    def attach(self, existing, *, replay=False):
        with self.reader_lock:
            return self._attach_locked(existing, replay=replay)

    def _attach_locked(self, existing, *, replay):
        self._ensure_no_binding()
        if (not isinstance(existing, SessionBinding) or existing.runtime != self.runtime
                or existing.cwd != self.cwd or not _opaque(existing.native_id) or type(replay) is not bool):
            raise AcpError("SESSION_MISMATCH")
        feature = "load" if replay else "resume"
        self.require(feature)

        def track(params):
            if self._updated_session(params) != existing.native_id:
                raise AcpError("SESSION_MISMATCH")

        try:
            reply = self._roundtrip("session/" + feature, {
                "cwd": self.cwd, "mcpServers": [], "sessionId": existing.native_id,
            }, track)
            if "sessionId" in reply and reply["sessionId"] != existing.native_id:
                raise AcpError("SESSION_MISMATCH")
        except AcpError:
            self._fenced = True
            raise
        self.binding = existing
        return existing

    def start_turn(self, binding, text):
        self._ready()
        if self.binding is None or binding != self.binding:
            raise AcpError("SESSION_MISMATCH")
        if not isinstance(text, str) or not text or len(text.encode("utf-8", errors="replace")) > _TEXT_LIMIT:
            raise AcpError("INVALID_PROMPT")
        with self.state_lock:
            if self._pending is not None:
                raise AcpError("TURN_ALREADY_PENDING")
            self.sequence += 1
            ticket = TurnTicket(binding, self.sequence, self.connection_id)
            try:
                self._send({"id": ticket.request_id, "method": "session/prompt", "params": {
                    "sessionId": binding.native_id, "prompt": [{"type": "text", "text": text}],
                }}, _deadline(self.timeout))
            except AcpError:
                self._fenced = True
                raise
            self._pending, self._cancel_requested = ticket, False
            return ticket

    def _active(self, ticket):
        if not isinstance(ticket, TurnTicket) or ticket != self._pending or ticket.connection_id != self.connection_id:
            raise AcpError("TURN_MISMATCH")

    def request_cancel(self, ticket):
        self._ready()
        with self.state_lock:
            self._active(ticket)
            if not self._cancel_requested:
                try:
                    self._send({"method": "session/cancel", "params": {"sessionId": ticket.binding.native_id}},
                               _deadline(self.timeout))
                except AcpError:
                    self._fenced = True
                    raise
                self._cancel_requested = True
        # ACP cancel is a notification, never the terminal acknowledgement.
        return "pending_terminal"

    def wait_turn(self, ticket, *, timeout=None):
        self._ready()
        with self.state_lock:
            self._active(ticket)
        deadline = _deadline(self.timeout if timeout is None else timeout)
        if not self.reader_lock.acquire(blocking=False):
            raise AcpError("WAIT_IN_PROGRESS")
        try:
            with self.state_lock:
                self._active(ticket)
        except AcpError:
            self.reader_lock.release()
            raise
        chunks = []
        used = 0
        truncated = False

        def update(params):
            nonlocal used, truncated
            if self._updated_session(params) != ticket.binding.native_id:
                raise AcpError("SESSION_MISMATCH")
            data = params["update"]
            # Only return text data. Tool/activity metadata is never acted on.
            if data.get("sessionUpdate") == "agent_message_chunk":
                content = data.get("content")
                if isinstance(content, dict) and content.get("type") == "text" and isinstance(content.get("text"), str):
                    encoded = content["text"].encode("utf-8", errors="replace")
                    remaining = _TEXT_LIMIT - used
                    if encoded and remaining > 0:
                        safe = encoded[:remaining].decode("utf-8", "ignore")
                        chunks.append(safe)
                        used += min(remaining, len(encoded))
                    if len(encoded) > remaining:
                        truncated = True

        try:
            result = self._reply(ticket.request_id, "session/prompt", deadline, update)
            reason = result.get("stopReason")
            if not isinstance(reason, str) or reason not in _STOP_REASONS:
                raise AcpError("INVALID_STOP_REASON")
            with self.state_lock:
                self._active(ticket)
                response = TurnOutcome(ticket.binding, ticket.request_id, reason, self._cancel_requested,
                                       tuple(chunks), truncated)
                self._pending = None
            return response
        except AcpError:
            self._fenced = True
            raise
        finally:
            self.reader_lock.release()

    def cancel_and_wait(self, ticket, *, timeout=None):
        self.request_cancel(ticket)
        return self.wait_turn(ticket, timeout=timeout)
