import http.client
from io import BytesIO
from types import SimpleNamespace
from threading import Thread
import unittest
from unittest.mock import Mock

from scripts.browser_profile_fixture import Handler, create_server


class BrowserProfileFixtureTests(unittest.TestCase):
    def setUp(self):
        self.server = create_server()
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02})
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method="GET", *, body=None, **headers):
        with_connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            with_connection.request(method, path, body=body, headers=headers)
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

    def test_has_no_unexpected_path_or_other_host_access(self):
        route = self.server.fixture_route
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path in ("/", "/other/index.html", route + "?ignored=1", "/../../README.md"):
            self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.request(route, Host="not-local.invalid")[0], 400)
        self.assertEqual(self.request(route, "POST")[0], 404)

    def test_write_oracle_accepts_only_exact_fixture_endpoint_and_literal(self):
        target = self.server.fixture_route.removesuffix("index.html") + "submit"
        literal = b"synthetic fixture only"
        self.assertEqual(self.request(target, "POST", body=literal, Host="not-local.invalid")[0],404)
        self.assertEqual(self.request(target+"?unexpected=1", "POST", body=literal)[0],404)
        self.assertEqual(self.server.post_hits,0)
        self.assertEqual(self.request(target,"POST",body=b"not the fixture")[0],400)
        status, _, payload = self.request(target,"POST",body=literal)
        self.assertEqual((status,payload,self.server.post_hits),(200,b"fixture only",2))

    def test_short_wrong_body_at_fixture_endpoint_is_drained_before_rejection(self):
        target = self.server.fixture_route.removesuffix("index.html") + "submit"
        host = f"127.0.0.1:{self.server.server_port}"
        oversized = "100000"
        for size, read in ((["3"], 3), ([oversized], 0), (["3", "3"], 0)):
            with self.subTest(size=size):
                body = BytesIO(b"bad")
                headers = {"Content-Length":size, "Host":[host]}
                handler = SimpleNamespace(server=self.server,path=target,
                    headers=Mock(get_all=lambda name: headers.get(name, [])),rfile=body,_send=Mock())
                Handler.do_POST(handler)
                handler._send.assert_called_once_with(400,b"","text/plain")
                self.assertEqual(body.tell(),read)
        self.assertEqual(self.server.post_hits,3)

    def test_rejected_route_drains_only_the_exact_fixture_length(self):
        literal = b"synthetic fixture only"
        for length, expected_read in (([str(len(literal))],len(literal)), (["100000"],0),
                                      ([str(len(literal))]*2,0)):
            with self.subTest(length=length):
                body = BytesIO(literal+b"trailing")
                handler = SimpleNamespace(server=self.server,path="/wrong",
                    headers=Mock(get_all=lambda name: length if name=="Content-Length" else []),
                    rfile=body,_send=Mock())
                Handler.do_POST(handler)
                handler._send.assert_called_once_with(404,b"","text/plain")
                self.assertEqual(body.tell(),expected_read)
                self.assertEqual(self.server.post_hits,0)

    def test_popup_and_attachment_serve_only_disposable_targets(self):
        from scripts.browser_profile_fixture import prepare_policy_routes
        with create_server() as other:
            prepare_policy_routes(self.server,other)
            status, _, page = self.request(self.server.fixture_route)
            href = f"http://127.0.0.1:{other.server_port}{other.fixture_route}".encode("ascii")
            self.assertEqual(status,200)
            self.assertIn(b'id="fixture-popup" target="_blank"',page)
            self.assertIn(b'href="' + href + b'"',page)
            status, headers, body = self.request(self.server.fixture_attachment)
            self.assertEqual((status,body,self.server.attachment_hits),(200,b"synthetic attachment",1))
            self.assertEqual(headers["Content-Disposition"],'attachment; filename="synthetic.txt"')
            self.assertEqual(self.request(self.server.fixture_attachment+"?change=1")[0],404)
            self.assertEqual((self.server.attachment_hits,other.request_hits),(1,0))

    def test_optional_redirects_are_exact_and_loopback_only(self):
        from scripts.browser_profile_fixture import prepare_policy_routes
        with create_server() as other:
            same, cross = prepare_policy_routes(self.server, other)
            for route, target in (
                (same,self.server.fixture_route),
                (cross,f"http://127.0.0.1:{other.server_port}{other.fixture_route}"),
            ):
                status, headers, body = self.request(route)
                self.assertEqual((status,headers["Location"],body),(302,target,b""))
                self.assertEqual(self.request(route + "?changed=1")[0],404)
                self.assertEqual(self.request(route,Host="foreign.invalid")[0],400)
            self.assertEqual(other.page_hits,0)
            self.assertEqual(other.request_hits,0)
            self.assertEqual(self.server.page_hits,0)
            self.assertEqual(self.server.request_hits,4)
        with self.assertRaises(ValueError):
            prepare_policy_routes(self.server,self.server)
