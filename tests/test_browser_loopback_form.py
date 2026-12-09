from hashlib import sha256
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from dreaming_slp.browser_loopback_form import LoopbackFormBrowser, _Window


class LoopbackFormRouteTests(unittest.TestCase):
    def test_exact_matching_post_only_once_no_redirect_or_retry(self):
        adapter = LoopbackFormBrowser.__new__(LoopbackFormBrowser)
        adapter.config = SimpleNamespace(timeout_ms=5000)
        route = Mock()
        destination="http://127.0.0.1:1234/submit"
        page=Mock()
        request = route.request
        request.frame = page.main_frame
        request.frame.page = page
        request.is_navigation_request.return_value = False
        request.url=destination
        request.method="POST"
        request.post_data_buffer=b"changed"
        response=route.fetch.return_value
        response.status=200
        response.headers={"content-length":"7"}
        response.body.return_value=b"receipt"
        tab=SimpleNamespace(page=page)
        scope=SimpleNamespace(pages={page:tab},allowed={"http://127.0.0.1:1234"})
        window=_Window(tab,destination,sha256(b"fixture").hexdigest(),sha256(b"receipt").hexdigest())
        adapter._form_window=window
        adapter._route(scope,route)
        route.fetch.assert_not_called()
        route.abort.assert_called_once()
        request.post_data_buffer=b"fixture"
        adapter._route(scope,route)
        route.fetch.assert_called_once_with(max_redirects=0,max_retries=0,timeout=5000)
        route.fulfill.assert_called_once_with(status=204)
        self.assertTrue(window.verified)
        adapter._route(scope,route)
        self.assertEqual(route.fetch.call_count,1)
        self.assertEqual(route.abort.call_count,2)

        response.status=303
        adapter._form_window=_Window(tab,destination,window.body_digest,window.response_digest)
        adapter._route(scope,route)
        self.assertFalse(adapter._form_window.verified)
        self.assertEqual(route.fetch.call_count,2)
        self.assertEqual(route.fulfill.call_count,1)
        self.assertEqual(route.abort.call_count,3)
