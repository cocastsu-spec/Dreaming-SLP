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
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        host = f"127.0.0.1:{self.server.server_port}"
        # Validate the Host as well as the bind address. Serve only these
        # in-memory literals, not files, input, redirects or arbitrary URLs.
        route = self.server.fixture_route
        if self.headers.get_all("Host") != [host]:
            self._send(400, b"", "text/plain")
        elif self.path == route:
            self._send(200, _PAGE, "text/html; charset=utf-8")
        elif self.path == route.removesuffix("index.html") + "fixture.js":
            self._send(200, _SCRIPT, "text/javascript; charset=utf-8")
        else:
            self._send(404, b"", "text/plain")

    def _send(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; frame-ancestors 'none'; "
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
    return server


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
