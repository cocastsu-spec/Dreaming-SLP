import http.client
from threading import Thread
import unittest

from scripts.browser_profile_fixture import create_server


class BrowserProfileFixtureTests(unittest.TestCase):
    def setUp(self):
        self.server = create_server()
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02})
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method="GET", **headers):
        with_connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            with_connection.request(method, path, headers=headers)
            response = with_connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            with_connection.close()

    def test_serves_only_fixed_assets_with_no_report_or_user_data(self):
        route = self.server.fixture_route
        status, headers, page = self.request(route, Cookie="private-fixture-test=not-to-be-echoed")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertNotIn(b"not-to-be-echoed", page)
        self.assertNotIn("Set-Cookie", headers)
        self.assertIn(b"Set fixture A", page)
        status, _, script = self.request(route.removesuffix("index.html") + "fixture.js")
        self.assertEqual(status, 200)
        self.assertIn(b"localStorage", script)
        self.assertIn(b"document.cookie", script)

    def test_has_no_neighbor_path_post_or_other_host_access(self):
        route = self.server.fixture_route
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path in ("/", "/other/index.html", route + "?ignored=1", "/../../README.md"):
            self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.request(route, Host="not-local.invalid")[0], 400)
        self.assertEqual(self.request(route, "POST")[0], 501)
