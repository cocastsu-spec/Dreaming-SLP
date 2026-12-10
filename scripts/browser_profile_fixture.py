"""A synthetic, loopback-only page for installed browser profile qualification."""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import secrets


_PAGE = b"""<!doctype html>
<meta charset="utf-8">
<title>Dreaming-SLP profile fixture</title>
<h1>Synthetic browser profile check</h1>
<p id="cookie-state" role="status"></p>
<p id="storage-state" role="status"></p>
<button id="arm-a">Set fixture A</button>
<button id="arm-b">Set fixture B</button>
<form id="fixture-form">
  <label for="fixture-value">Fixture value</label>
  <input id="fixture-value" name="value">
  <button id="fixture-submit" type="submit">Submit fixture</button>
</form>
<p id="form-state" role="status">Fixture form: idle</p>
<script src="fixture.js" defer></script>
"""

_SCRIPT = b"""'use strict';
const prefix = 'dslp_fixture=';
const allowed = new Set(['A', 'B']);
const display = value => allowed.has(value) ? value : 'unset';
const storageKey = 'dslp_fixture:' + location.pathname;
function render() {
    const entry = document.cookie.split('; ').find(part => part.startsWith(prefix));
    document.getElementById('cookie-state').textContent =
        'Fixture cookie: ' + display(entry ? entry.slice(prefix.length) : null);
    document.getElementById('storage-state').textContent =
        'Fixture storage: ' + display(localStorage.getItem(storageKey));
}
for (const marker of allowed) {
    document.getElementById('arm-' + marker.toLowerCase()).addEventListener('click', () => {
        const path = location.pathname.slice(0, location.pathname.lastIndexOf('/') + 1);
        document.cookie = prefix + marker + '; Max-Age=3600; SameSite=Strict; Path=' + path;
        localStorage.setItem(storageKey, marker);
        render();
    });
}
render();
document.getElementById('fixture-form').addEventListener('submit', async event => {
    event.preventDefault();
    const status = document.getElementById('form-state');
    status.textContent = 'Fixture form: pending';
    try {
        const body = document.getElementById('fixture-value').value;
        const response = await fetch('submit', {method: 'POST', body});
        status.textContent = response.ok ? 'Fixture form: reached target' : 'Fixture form: target error';
    } catch (_) {
        status.textContent = 'Fixture form: blocked';
    }
});
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        host = f"127.0.0.1:{self.server.server_port}"
        # Validate the Host as well as the bind address. Serve only these
        # in-memory literals, not files, input, redirects or arbitrary URLs.
        route = self.server.fixture_route
        if self.headers.get_all("Host") != [host]:
            self._send(400, b"", "text/plain")
            return
        self.server.request_hits += 1
        if self.path == route:
            self.server.page_hits += 1
            page = _PAGE
            if self.server.popup_target:
                page += (b'<a id="fixture-popup" target="_blank" rel="opener" href="' +
                         self.server.popup_target.encode("ascii") + b'">Open fixture popup</a>')
            self._send(200, page, "text/html; charset=utf-8")
        elif self.path in self.server.fixture_redirects:
            self.send_response(302)
            self.send_header("Location", self.server.fixture_redirects[self.path])
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == self.server.fixture_attachment:
            self.server.attachment_hits += 1
            self._send(200, b"synthetic attachment", "application/octet-stream", attachment=True)
        elif self.path == route.removesuffix("index.html") + "fixture.js":
            self._send(200, _SCRIPT, "text/javascript; charset=utf-8")
        else:
            self._send(404, b"", "text/plain")

    def do_POST(self):
        host = f"127.0.0.1:{self.server.server_port}"
        path = self.server.fixture_route.removesuffix("index.html") + "submit"
        length = self.headers.get_all("Content-Length")
        expected = b"synthetic fixture only"
        admitted = self.headers.get_all("Host") == [host] and self.path == path
        # Closing with unread request bytes can reset the TCP response.
        # At the exact loopback endpoint, drain a short invalid test body as
        # well. Never read an oversized, ambiguous, or off-route short body.
        size = len(expected) if length == [str(len(expected))] else 0
        if not size and admitted and len(length or ()) == 1:
            bounded_lengths = {str(n): n for n in range(1, len(expected))}
            size = bounded_lengths.get(length[0], 0)
        body = self.rfile.read(size) if size else None
        if not admitted:
            self._send(404, b"", "text/plain")
            return
        self.server.post_hits += 1
        if body != expected:
            self._send(400,b"", "text/plain")
            return
        self._send(200,b"fixture only", "text/plain")

    def _send(self, status, body, content_type, *, attachment=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if attachment:
            self.send_header("Content-Disposition", 'attachment; filename="synthetic.txt"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        # Do not record request paths, headers, cookies or clients.
        pass

    def setup(self):
        self.request.settimeout(3)
        super().setup()


def create_server():
    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.fixture_route = f"/{secrets.token_hex(12)}/index.html"
    server.fixture_redirects = {}
    server.fixture_attachment = server.fixture_route.removesuffix("index.html") + "attachment"
    server.attachment_hits = 0
    server.popup_target = None
    server.page_hits = 0
    server.request_hits = 0
    server.post_hits = 0
    return server


def prepare_policy_routes(server, other):
    """Install only test-local redirect targets; no CLI/user-provided target."""
    if (server.server_address[0] != "127.0.0.1" or other.server_address[0] != "127.0.0.1" or
            server.server_port == other.server_port):
        raise ValueError("distinct loopback fixtures required")
    prefix = server.fixture_route.removesuffix("index.html")
    same, cross = prefix + "same", prefix + "cross"
    server.popup_target = f"http://127.0.0.1:{other.server_port}{other.fixture_route}"
    server.fixture_redirects = {
        same: server.fixture_route,
        cross: f"http://127.0.0.1:{other.server_port}{other.fixture_route}",
    }
    return same, cross


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    with create_server() as server:
        print(f"http://127.0.0.1:{server.server_port}{server.fixture_route}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
