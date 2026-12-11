"""Explicit, one-trigger HTTP intake for a trusted loopback host."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re
import sqlite3
import time

from .automation import Automation, OwnedTarget, _MAX_BODY
from .store import Principal, Rejected


PATH = "/v1/dreaming-slp/webhook"


def bind_loopback(automation, actor, trigger, target, *, clock=time.time):
    """Bind an ephemeral loopback port; the owning host starts/stops serving.

    Input can enqueue only a signed event for the pinned target. A separate
    authorized dispatcher consumes it after the durable receipt is written.
    """
    if (not isinstance(automation, Automation) or not isinstance(actor, Principal)
            or not isinstance(trigger, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", trigger)
            or type(target) is not OwnedTarget or target.kind != "webhook"):
        raise ValueError("exact webhook scope required")
    automation._authorize(actor, "ingress", trigger)
    with automation.store.read_snapshot() as db:
        instance = automation.store.instance(db)

    class Handler(BaseHTTPRequestHandler):
        server_version = "DreamingSLP"
        sys_version = ""

        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_args):
            pass

        def send_error(self, code, *_args, **_kwargs):
            self.reply(code, {"error": "REQUEST_REJECTED"})

        def reply(self, code, value):
            self.close_connection = True
            body = json.dumps(value, separators=(",", ":")).encode("ascii")
            self.send_response_only(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if getattr(self, "command", None) != "HEAD":
                self.wfile.write(body)

        def do_POST(self):
            if (self.path != PATH or self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]
                    or any(key in self.headers for key in ("Origin", "Transfer-Encoding", "Expect"))):
                return self.reply(400, {"error": "REQUEST_REJECTED"})
            length = self.headers.get_all("Content-Length") or []
            timestamp = self.headers.get_all("X-Dreaming-Signed-At") or []
            signature = self.headers.get_all("X-Dreaming-Signature") or []
            if (self.headers.get_all("Content-Type") != ["application/json"]
                    or len(length) != 1 or not re.fullmatch(r"[0-9]{1,5}", length[0])):
                return self.reply(400, {"error": "INVALID_DELIVERY"})
            count = int(length[0])
            if not 0 < count <= _MAX_BODY:
                return self.reply(413, {"error": "INVALID_DELIVERY"})
            if (len(timestamp) != 1 or not re.fullmatch(r"[0-9]{1,12}", timestamp[0])
                    or len(signature) != 1 or not re.fullmatch(r"v1=[0-9a-f]{64}", signature[0])):
                return self.reply(403, {"error": "AUTH_DENIED"})
            try:
                body = self.rfile.read(count)
            except OSError:
                return self.reply(400, {"error": "INVALID_DELIVERY"})
            if len(body) != count:
                return self.reply(400, {"error": "INVALID_DELIVERY"})
            try:
                receipt = automation.receive_webhook(actor, trigger, body, signed_at=int(timestamp[0]),
                    signature=signature[0], now=int(clock()), expected_target=target, expected_instance=instance)
            except Rejected as exc:
                code = str(exc)
                if code == "AUTH_DENIED":
                    return self.reply(403, {"error": "AUTH_DENIED"})
                if code in {"INVALID_DELIVERY", "VALIDATION"}:
                    return self.reply(400, {"error": "INVALID_DELIVERY"})
                if code == "AUTH_UNAVAILABLE":
                    return self.reply(503, {"error": "INTAKE_UNAVAILABLE"})
                return self.reply(409, {"error": "DELIVERY_REFUSED"})
            except (OSError, sqlite3.Error):
                return self.reply(503, {"error": "INTAKE_UNAVAILABLE"})
            status = receipt["status"]
            return self.reply(202 if status in {"pending", "claimed"} else 200,
                              {"wakeId": receipt["wakeId"], "status": status})

    class Server(HTTPServer):
        # Serial by design: local receipt intake does not spawn request threads.
        def handle_error(self, _request, _client_address):
            pass  # Never echo private headers, bodies, paths or socket errors.

    return Server(("127.0.0.1", 0), Handler)
