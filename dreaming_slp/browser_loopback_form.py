"""Opt-in trusted host adapter for a single approved local form request.

Default browser policy remains read-only. This module is not routed from Orca,
agent tools, or live web UI and does not support non-loopback destinations.
"""
from dataclasses import dataclass
from hashlib import sha256

from .browser import origin
from .browser_form_permits import BrowserFormPermits, _digest
from .playwright_adapter import PlaywrightBrowser, _ELEMENT
from .store import Rejected


@dataclass
class _Window:
    tab: object
    target: str
    body_digest: str
    response_digest: str
    sent: bool = False
    verified: bool = False


class LoopbackFormBrowser(PlaywrightBrowser):
    def __init__(self,policy,config,**options):
        super().__init__(policy,config,**options)
        self._permits = BrowserFormPermits(policy)
        self._form_window = None

    def approve_form(self,owner,*,profile,lease,key,destination,body_digest,expires,instance):
        state = self._controlled_profile(owner,profile)
        self._tab(state,lease)
        return self._permits.approve(owner,profile_lease=state.lease,tab_lease=lease,key=key,
                                     destination=destination,body_digest=body_digest,
                                     expires=expires,expected_instance=instance)

    def submit_form(self,actor,*,profile,lease,permit,element,destination,body_digest,response_digest,instance):
        state = self._read_profile_for_action(actor,profile)
        tab = self._tab(state,lease)
        if not tab.opened or self._form_window is not None:
            raise Rejected("FORM_NOT_READY")
        if not isinstance(element,str) or not _ELEMENT.fullmatch(element):
            raise Rejected("ELEMENT_ID_REQUIRED")
        _digest(response_digest)
        if origin(self._check_url(state,tab.page.url))!=origin(destination):
            raise Rejected("FORM_ORIGIN_CHANGED")
        claim = self._permits.claim(actor,profile_lease=state.lease,tab_lease=lease,permit=permit,
                                    destination=destination,body_digest=body_digest,expected_instance=instance)

        def send(native):
            if native!=tab.native or origin(self._check_url(state,tab.page.url))!=origin(claim.target):
                raise Rejected("FORM_ORIGIN_CHANGED")
            window = _Window(tab,claim.target,claim.body_digest,response_digest)
            self._form_window = window
            try:
                # Only a response issued by our route handler can become proof.
                with tab.page.expect_response(lambda resp: resp.url==claim.target and
                        resp.request.method=="POST" and resp.status==204,timeout=self.config.timeout_ms):
                    tab.page.locator("#"+element).click(timeout=self.config.timeout_ms,no_wait_after=True)
                return response_digest if window.verified else None
            finally:
                self._form_window = None

        try:
            return self._permits._dispatch_once(actor,claim,profile_lease=state.lease,tab_lease=lease,send=send)
        except Rejected:
            self._permits.finish(actor,claim)
            raise

    def _route(self,profile,route):
        window = self._form_window
        if window is None or route.request.method!="POST":
            return super()._route(profile,route)
        response = None
        try:
            request = route.request
            tab = window.tab
            payload = request.post_data_buffer
            if (window.sent or profile.pages.get(request.frame.page) is not tab or
                    request.frame!=tab.page.main_frame or request.is_navigation_request() or
                    self._check_url(profile,request.url)!=window.target or
                    type(payload) is not bytes or not 0<len(payload)<=2048 or
                    sha256(payload).hexdigest()!=window.body_digest):
                raise Rejected("FORM_REQUEST_DENIED")
            window.sent = True
            response = route.fetch(max_redirects=0,max_retries=0,timeout=self.config.timeout_ms)
            size = response.headers.get("content-length")
            if (response.status!=200 or not isinstance(size,str) or not size.isdecimal() or
                    not 0<int(size)<=256):
                raise Rejected("FORM_RECEIPT_UNCONFIRMED")
            receipt = response.body()
            if len(receipt)!=int(size) or sha256(receipt).hexdigest()!=window.response_digest:
                raise Rejected("FORM_RECEIPT_UNCONFIRMED")
            route.fulfill(status=204)
            window.verified = True
        except Exception:
            try:
                route.abort("blockedbyclient")
            except Exception:
                pass
        finally:
            if response is not None:
                try:
                    response.dispose()
                except Exception:
                    pass
