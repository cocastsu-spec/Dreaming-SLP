"""Exercise a pinned real App Server with private history and loopback-only model replies."""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import time

from dreaming_slp.native_probe import (
    MAX_MESSAGE, ProbeError, Rpc, _AGENT, _binary_still_selected, _pinned_binary, _reject_constant, _unique_fields,
)
from scripts.verify_codex_persistent_fixture import fixture_persistent_readback

PINNED_VERSION = "0.173.0"
FIXTURE_INPUTS = ("Acknowledge fixture one in text.", "Acknowledge fixture two in text.")
QUOTA_INPUT = "Observe the synthetic usage limit."


class FixtureBlocked(Exception):
    pass


def fixture_sse(index, *, text=None):
    response_id = f"local-fixture-response-{index}"
    events = [
        {"type": "response.created", "response": {"id": response_id}},
        {"type": "response.output_item.done", "item": {
            "id": f"local-fixture-message-{index}", "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": (f"Local fixture reply {index}." if text is None else text)}],
        }},
        {"type": "response.completed", "response": {"id": response_id, "usage": {
            "input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
            "input_tokens_details": None, "output_tokens_details": None,
        }}},
    ]
    return "".join(f'event: {event["type"]}\ndata: {json.dumps(event)}\n\n' for event in events).encode("ascii")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def do_GET(self):
        if self.path != "/v1/models":
            return self.reject()
        self.send_payload(b'{"object":"list","data":[{"id":"fixture-model","object":"model"}]}', "application/json")

    def reject(self):
        self.send_response(400)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        length = self.headers.get("Content-Length", "")
        if self.path != "/v1/responses" or not re.fullmatch(r"[0-9]{1,7}", length) or not 1 <= int(length) <= 512_000:
            return self.reject()
        try:
            data = json.loads(self.rfile.read(int(length)))
        except (ValueError, UnicodeError, OSError):
            return self.reject()
        with self.server.fixture_lock:
            index = self.server.fixture_calls
            inputs = getattr(self.server, "fixture_inputs", FIXTURE_INPUTS)
            if (index >= len(inputs) or type(data) is not dict or data.get("model") != "fixture-model"
                    or inputs[index] not in json.dumps(data.get("input"))):
                self.server.fixture_rejected = True
                return self.reject()
            check = getattr(self.server,"fixture_input_check",None)
            if check is not None and not check(data.get("input")):
                self.server.fixture_rejected = True
                return self.reject()
            self.server.fixture_calls += 1
        if index == 1 and inputs == (FIXTURE_INPUTS[0], QUOTA_INPUT, FIXTURE_INPUTS[1]):
            payload = b'{"error":{"type":"usage_limit_reached","message":"Synthetic quota fixture."}}'
            return self.send_payload(payload, "application/json", status=429)
        gate = getattr(self.server, "first_reply_gate", None)
        if index == 0 and gate is not None:
            arrived, release = gate
            arrived.set()
            if not release.wait(getattr(self.server, "fixture_gate_timeout", 20)):
                self.server.fixture_rejected = True
                return self.reject()
            if getattr(self.server, "drop_released_fixture", False):
                return
        reply = getattr(self.server,"fixture_reply_text",None)
        self.send_payload(fixture_sse(index + 1,text=reply(index) if reply is not None else None), "text/event-stream")

    def send_payload(self, content, mime, *, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


@contextmanager
def loopback():
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.fixture_lock = Lock()
        server.fixture_calls = 0
        server.fixture_rejected = False
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(3)


def configure(root, port):
    for name in ("home", "codex", "tmp", "workspace", "ipc"):
        (root / name).mkdir(mode=0o700)
    base_url = f"http://127.0.0.1:{port}/v1"
    (root / "codex" / "config.toml").write_text(
        'model = "fixture-model"\nmodel_provider = "local_fixture"\nsandbox_mode = "read-only"\n'
        'approval_policy = "never"\ncli_auth_credentials_store = "file"\n'
        '[model_providers.local_fixture]\nname = "Local fixture"\n'
        f'base_url = "{base_url}"\nwire_api = "responses"\nrequest_max_retries = 0\nstream_max_retries = 0\n',
        encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "WINDIR", "SYSTEMROOT", "LANG"}}
    env.update(HOME=str(root / "home"), USERPROFILE=str(root / "home"), CODEX_HOME=str(root / "codex"),
               XDG_CONFIG_HOME=str(root / "home"), XDG_DATA_HOME=str(root / "home"),
               XDG_CACHE_HOME=str(root / "tmp"), XDG_RUNTIME_DIR=str(root / "ipc"),
               TEMP=str(root / "tmp"), TMP=str(root / "tmp"), TMPDIR=str(root / "tmp"),
               OPENAI_BASE_URL=base_url, CODEX_APP_SERVER_DISABLE_MANAGED_CONFIG="1")
    return env


def result(rpc, method, arguments):
    payload = rpc.request(method, arguments).get("result")
    if type(payload) is not dict:
        raise FixtureBlocked(method)
    return payload


@contextmanager
def session(executable, signature, root, env, *, workspace=None, rpc_type=None):
    if not _binary_still_selected(executable, signature):
        raise FixtureBlocked("binary_changed")
    process = subprocess.Popen([str(executable), "app-server", "--listen", "stdio://"],
                               cwd=workspace if workspace is not None else root / "workspace", env=env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        rpc = (Rpc if rpc_type is None else rpc_type)(process,7)
        hello = result(rpc, "initialize", {"clientInfo":{"name":"dreaming_slp_probe","version":"0.1.0"}})
        agent = hello.get("userAgent")
        match = _AGENT.match(agent) if isinstance(agent, str) else None
        if not match or match[1] != PINNED_VERSION or hello.get("codexHome") != str(root / "codex"):
            raise FixtureBlocked("session_identity")
        rpc.notify("initialized")
        account = result(rpc, "account/read", {"refreshToken":False})
        if "account" not in account or account["account"] is not None or account.get("userId") is not None:
            raise FixtureBlocked("nonempty_account")
        yield rpc
        process.stdin.close()
        process.wait(timeout=12)
        if process.returncode != 0 or not _binary_still_selected(executable, signature):
            raise FixtureBlocked("cold_process_not_verified")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        process.stdin.close()
        process.stdout.close()


def scope_from(payload, workspace):
    thread = payload.get("thread")
    if (type(thread) is not dict or thread.get("ephemeral") is not False
            or thread.get("cwd") != str(workspace)
            or not all(type(thread.get(k)) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,120}",thread[k])
                       for k in ("id", "sessionId"))):
        raise FixtureBlocked("persistent_identity")
    return {"thread_id":thread["id"], "session_id":thread["sessionId"]}


def observe(rpc, workspace, scope, prior):
    return fixture_persistent_readback(rpc, workspace, **scope, prior_turn_id=prior) == "fixture_history_matched"


def start_turn(rpc, scope, text):
    message = {"type":"text", "text":text, "text_elements":[]}
    payload = result(rpc, "turn/start", {"threadId":scope["thread_id"], "input":[message]})
    row = payload.get("turn")
    turn_id = row.get("id") if type(row) is dict else None
    if type(turn_id) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}",turn_id):
        raise FixtureBlocked("turn_identity")
    return turn_id


def turn(rpc, workspace, scope, index):
    turn_id = start_turn(rpc, scope, FIXTURE_INPUTS[index])
    deadline = time.monotonic()+15
    while time.monotonic() < deadline:
        if observe(rpc, workspace, scope, turn_id):
            return turn_id
        time.sleep(.25)
    raise FixtureBlocked("completion_unconfirmed")


class QuotaRpc(Rpc):
    """Retain only scoped terminal metadata from the isolated App Server."""

    def __init__(self, process, timeout):
        self.completions = Queue(maxsize=4)
        super().__init__(process, timeout)

    def _read(self):
        while True:
            raw = self.process.stdout.readline(MAX_MESSAGE + 1)
            bounded = raw if raw and len(raw) <= MAX_MESSAGE else None
            try:
                if bounded is not None:
                    message = json.loads(bounded, object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
                    if (isinstance(message, dict) and "id" not in message
                            and message.get("method") == "turn/completed"):
                        if message.get("jsonrpc", "2.0") != "2.0":
                            raise ValueError("invalid completion version")
                        params = message.get("params")
                        row = params.get("turn") if isinstance(params, dict) else None
                        if not isinstance(row, dict):
                            raise ValueError("invalid completion")
                        error = row.get("error")
                        if row.get("status") == "failed":
                            code = error.get("codexErrorInfo") if isinstance(error, dict) else None
                            label = ("FAILED_USAGE_LIMIT_EXCEEDED" if code == "usageLimitExceeded" else
                                     "FAILED_NO_ERROR_KIND" if code is None else "FAILED_OTHER_ERROR_KIND")
                        elif row.get("status") == "completed" and error is None:
                            label = "COMPLETED"
                        else:
                            label = "OTHER_TERMINAL"
                        self.completions.put_nowait((params.get("threadId"), row.get("id"), label))
                        continue
                self.messages.put_nowait(bounded)
            except (Full, ValueError, RecursionError):
                self.overflow.set()
                return
            if bounded is None:
                return

    def terminal(self, thread_id, turn_id):
        try:
            thread, turn, label = self.completions.get(timeout=15)
        except Empty:
            return "NO_COMPLETION"
        if self.overflow.is_set() or (thread, turn) != (thread_id, turn_id):
            return "UNCONFIRMED_COMPLETION_SCOPE"
        return label


def inspect(executable, sha, *, quota_recovery=False):
    report = {"classification":"COLD_CODEX_FIXTURE_UNCONFIRMED", "stage":"executable-pin",
              "model":"LOOPBACK_FIXTURE_ONLY", "providerAuth":"NOT_TESTED", "installedAcceptance":"NOT_RUN",
              "productionResume":"NOT_RUN", "accountSwitch":"NOT_RUN"}
    if type(sha) is not str or not re.fullmatch(r"[a-f0-9]{64}", sha):
        return report
    path = Path(executable)
    if not path.is_absolute():
        return report
    pin, signature = _pinned_binary(path, sha)
    if pin != "matched":
        return report
    report["stage"] = "loopback"
    try:
        with loopback() as server, TemporaryDirectory(prefix="dslp-codex-cold-") as tmp:
            root = Path(tmp).resolve(strict=True)
            if quota_recovery:
                server.fixture_inputs = (FIXTURE_INPUTS[0], QUOTA_INPUT, FIXTURE_INPUTS[1])
            env = configure(root, server.server_address[1])
            workspace = root / "workspace"
            report["stage"] = "first-process"
            first = session(path, signature, root, env, rpc_type=QuotaRpc) if quota_recovery else session(
                path, signature, root, env)
            with first as rpc:
                scope = scope_from(result(rpc, "thread/start", {"cwd":str(workspace), "ephemeral":False,
                                                                "sandbox":"read-only", "approvalPolicy":"never"}), workspace)
                report["stage"] = "first-fixture-turn"
                prior = turn(rpc, workspace, scope, 0)
                failed = None
                if quota_recovery:
                    report["stage"] = "baseline-completion"
                    if rpc.terminal(scope["thread_id"], prior) != "COMPLETED":
                        return report
                    report["stage"] = "terminal-fixture-quota"
                    failed = start_turn(rpc, scope, QUOTA_INPUT)
                    if failed == prior:
                        return report
                    report["quotaObservation"] = rpc.terminal(scope["thread_id"], failed)
                    report["quotaDeliveryConfirmed"] = server.fixture_calls == 2 and not server.fixture_rejected
                    if report["quotaObservation"] != "FAILED_USAGE_LIMIT_EXCEEDED" or not report["quotaDeliveryConfirmed"]:
                        return report
                report["stage"] = "first-process-exit"
            report["stage"] = "cold-readback"
            with session(path, signature, root, env) as rpc:
                if not observe(rpc, workspace, scope, prior):
                    return report
                report["stage"] = "cold-resume"
                resumed = scope_from(result(rpc, "thread/resume", {"threadId":scope["thread_id"], "excludeTurns":True}),
                                     workspace)
                if resumed != scope:
                    return report
                report["stage"] = "second-fixture-turn"
                later = turn(rpc, workspace, scope, 1)
                if later in (prior, failed) or not observe(rpc, workspace, scope, prior):
                    return report
                report["stage"] = "second-process-exit"
            report["stage"] = "loopback-receipts"
            if server.fixture_calls != (3 if quota_recovery else 2) or server.fixture_rejected:
                return report
    except (OSError, ValueError, FixtureBlocked, ProbeError, subprocess.SubprocessError):
        return report
    classification = ("COLD_CODEX_TERMINAL_QUOTA_LOOPBACK_ONLY" if quota_recovery
                      else "COLD_CODEX_LOOPBACK_FIXTURE_ONLY")
    return {**report, "classification":classification, "stage":"verified",
            "sameThread":True, "sameWorkspace":True, "priorTurnFound":True, "fixtureTurns":2,
            **({"terminalQuota":"FAILED_USAGE_LIMIT_EXCEEDED", "oldProcessExited":True} if quota_recovery else {})}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--quota-recovery", action="store_true")
    args = parser.parse_args()
    report = inspect(args.executable, args.sha256, quota_recovery=args.quota_recovery)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["stage"] == "verified" else 2


if __name__ == "__main__":
    raise SystemExit(main())
