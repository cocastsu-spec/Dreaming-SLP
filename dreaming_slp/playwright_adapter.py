"""Optional local Chromium transport for M08; requires Playwright >= 1.48.

Do not attach to personal browsers. The trusted host owns this single-threaded
adapter and supplies current principals. Page data is not authority. Network
routing below mediates page requests, not all OS or Chromium background egress.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from threading import get_ident
from urllib.parse import urljoin
from uuid import uuid4

from .browser import Browser, ProfileLease, TabLease, origin
from .store import Rejected


_REDIRECTS = {301, 302, 303, 307, 308}
_ELEMENT = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,79}\Z")
_USER_URL_LIMIT = 8192


@dataclass(frozen=True)
class HostConfig:
    host: str
    executable: Path
    headless: bool = True
    timeout_ms: int = 5_000
    max_redirects: int = 5
    max_tabs: int = 16

    def __post_init__(self):
        path = Path(self.executable)
        if (not path.is_absolute() or not path.is_file() or type(self.headless) is not bool
                or type(self.timeout_ms) is not int or not 1_000 <= self.timeout_ms <= 15_000
                or type(self.max_redirects) is not int or not 0 <= self.max_redirects <= 10
                or type(self.max_tabs) is not int or not 1 <= self.max_tabs <= 32):
            raise Rejected("INVALID_BROWSER_HOST_CONFIG")
        object.__setattr__(self, "executable", path)


@dataclass
class _Tab:
    page: object
    lease: TabLease
    native: str
    initial_url: str
    redirect: str | None = None
    failure: str | None = None
    explicit_navigation: bool = False
    opened: bool = False
    closing: bool = False


@dataclass
class _Profile:
    lease: ProfileLease
    launch_actor: object
    allowed: frozenset[str]
    context: object
    tabs: dict[str, _Tab] = field(default_factory=dict)
    pages: dict[object, _Tab] = field(default_factory=dict)


def _start():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise Rejected("PLAYWRIGHT_NOT_INSTALLED") from exc
    return sync_playwright().start()


BROWSER_LAUNCH_PHASES = frozenset({"DRIVER_START","CONTEXT_START","ROUTE_SETUP","INITIAL_PAGE_CLEANUP"})
BROWSER_LAUNCH_CATEGORIES = frozenset({"TIMEOUT","DRIVER_ERROR","OS_ERROR","OTHER"})


def _launch_error_category(error):
    if isinstance(error, TimeoutError):
        return "TIMEOUT"
    if isinstance(error, OSError):
        return "OS_ERROR"
    try:
        from playwright.sync_api import Error, TimeoutError as DriverTimeout
    except ImportError:
        return "OTHER"
    if isinstance(error, DriverTimeout):
        return "TIMEOUT"
    return "DRIVER_ERROR" if isinstance(error, Error) else "OTHER"


class BrowserLaunchFailure(Rejected):
    """Stable launch rejection with only a safe phase for local diagnosis."""
    def __init__(self, phase, category="UNKNOWN"):
        super().__init__("SANDBOXED_BROWSER_LAUNCH_FAILED")
        self.phase = phase if phase in BROWSER_LAUNCH_PHASES else "UNKNOWN"
        self.category = category if category in BROWSER_LAUNCH_CATEGORIES else "UNKNOWN"


class PlaywrightBrowser:
    """Local one-host adapter, one durable storage root per leased profile.

    GET/HEAD requests only. Disable downloads, login automation, WebSockets,
    workers and popup destinations until a purpose-specific path is available.
    """

    def __init__(self, policy: Browser, config: HostConfig, *, launch=_start):
        self.policy = policy
        self.config = config
        self.launch = launch
        self._thread = get_ident()
        self._profiles: dict[str, _Profile] = {}
        self._engine = None
        self._driver_exit_uncertain = False

    def _assert_thread(self):
        if self._thread != get_ident():
            raise Rejected("BROWSER_WRONG_DRIVER_THREAD")

    def _read_profile(self, actor, pid):
        self._assert_thread()
        self.policy._auth(actor, "open", pid)
        profile = self._profiles.get(pid)
        if profile is None:
            raise Rejected("PROFILE_NOT_OPEN")
        return profile

    def _open_profile_state(self, actor, pid):
        self._assert_thread()
        self.policy._auth(actor, "route", pid)
        if self._driver_exit_uncertain:
            raise Rejected("BROWSER_DRIVER_EXIT_UNCONFIRMED")
        lease = self.policy.open_profile(actor, profile=pid, host=self.config.host)
        # Origins are immutable for the life of this policy profile. Capture them
        # from the trusted store, never from a panel/actor request. Route callbacks
        # cannot reenter the write transaction serializing input and takeover.
        with self.policy.store.transaction() as db:
            row = self.policy._matching_profile(db, lease)
            allowlist = frozenset(json.loads(row["origins"]))
        # The sync Playwright driver owns one event loop on this host thread.
        # Distinct persistent contexts still launch separate browser processes
        # and keep distinct user-data directories; only the driver is shared.
        engine = self._engine
        owns_driver = engine is None
        context = None
        phase = "DRIVER_START"
        try:
            if owns_driver:
                engine = self.launch()
            phase = "CONTEXT_START"
            context = engine.chromium.launch_persistent_context(
                user_data_dir=str(lease.storage_root),
                executable_path=str(self.config.executable),
                headless=self.config.headless,
                timeout=self.config.timeout_ms,
                chromium_sandbox=True,
                service_workers="block",
                accept_downloads=False,
                ignore_https_errors=False,
                args=["--disable-background-networking", "--disable-component-update",
                      "--disable-sync", "--disable-extensions", "--disable-quic"],
            )
            phase = "ROUTE_SETUP"
            profile = _Profile(lease, actor, allowlist, context)
            # Context scope is critical: page routes miss the first popup request.
            context.route("**/*", lambda route: self._route(profile, route))
            if not hasattr(context, "route_web_socket"):
                raise Rejected("PLAYWRIGHT_WEBSOCKET_ROUTING_REQUIRED")
            context.route_web_socket("**/*", lambda socket: socket.close())
            phase = "INITIAL_PAGE_CLEANUP"
            for pending in list(context.pages):
                pending.close()
        except Exception as exc:
            exited = context is None and engine is None
            if context is not None:
                try:
                    context.close()
                    exited = True
                except Exception:
                    pass
            if owns_driver and engine is not None:
                try:
                    engine.stop()
                    # When context creation failed, Playwright owns any partial
                    # Chromium launch and stopping its driver ends that launch.
                    if context is None:
                        exited = True
                except Exception:
                    self._engine = engine
                    self._driver_exit_uncertain = True
            if exited:
                self.policy.close_profile(actor, lease, process_exited=True)
            if isinstance(exc, Rejected):
                raise
            raise BrowserLaunchFailure(phase,_launch_error_category(exc)) from None
        self._engine = engine
        self._profiles[pid] = profile
        return profile

    def open_profile(self, actor, *, profile):
        state = self._open_profile_state(actor, profile)
        return {"profile": state.lease.profile_id, "generation": state.lease.generation}

    def _check_url(self, profile, url):
        if not isinstance(url, str) or len(url) > _USER_URL_LIMIT or origin(url) not in profile.allowed:
            raise Rejected("ORIGIN_DENIED")
        return url

    def _route(self, profile, route):
        response = None
        tab = None
        is_navigation = False
        try:
            request = route.request
            # Unbound popups, service workers and requests without a trusted
            # page binding are denied before fetch. Iframe documents are denied.
            if not isinstance(request.url, str):
                raise Rejected("ROUTE_DENIED")
            tab = profile.pages.get(request.frame.page)
            is_navigation = request.is_navigation_request()
            if tab is None or (is_navigation and request.frame != tab.page.main_frame):
                raise Rejected("UNBOUND_BROWSER_REQUEST")
            self._check_url(profile, request.url)
            if request.method not in {"GET", "HEAD"}:
                raise Rejected("HTTP_METHOD_DENIED")
            # Playwright invokes a route for the FIRST URL of a redirect chain.
            # Never continue or fulfill a 3xx back to Chromium. Inspect one hop;
            # explicit main-frame GET navigation can make a new authorized hop.
            response = route.fetch(max_redirects=0, max_retries=0, timeout=self.config.timeout_ms)
            status = response.status
            headers = response.headers
            if 300 <= status < 400:
                if (status not in _REDIRECTS or request.method != "GET" or not tab.explicit_navigation
                        or not is_navigation or not headers.get("location")):
                    raise Rejected("REDIRECT_DENIED")
                target = urljoin(request.url, headers["location"])
                self._check_url(profile, target)
                tab.redirect = target
                # Chromium can abort a main-frame error response with an
                # empty body. Commit an inert local document before manually
                # following the authorized hop; never forward the 3xx headers.
                route.fulfill(status=409, headers={"content-type": "text/plain"}, body="Redirect checked.")
                return
            if "attachment" in headers.get("content-disposition", "").lower():
                raise Rejected("BROWSER_DOWNLOAD_DISABLED")
            route.fulfill(response=response)
        except Exception as exc:
            if tab is not None and (tab.explicit_navigation or is_navigation):
                tab.failure = str(exc) if isinstance(exc, Rejected) else "ROUTE_FAILED"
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

    def _tab(self, profile, lease):
        if not isinstance(lease, TabLease):
            raise Rejected("VALIDATION")
        tab = profile.tabs.get(lease.tab_id)
        if tab is None or tab.page.is_closed():
            raise Rejected("TAB_NOT_OPEN")
        if tab.closing:
            raise Rejected("BROWSER_TAB_EXIT_UNCONFIRMED")
        return tab

    def open_tab(self, actor, *, profile, run, url):
        state = self._read_profile_for_action(actor, profile)
        self._check_url(state, url)
        if len(state.tabs) >= self.config.max_tabs:
            raise Rejected("TAB_LIMIT")
        native = str(uuid4())
        page = state.context.new_page()
        try:
            # Context route already denies all requests until this page is bound.
            lease = self.policy.open_tab(actor, profile_lease=state.lease, native_target=native, run_id=run, url=url)
            tab = _Tab(page, lease, native, url)
            state.tabs[lease.tab_id] = tab
            state.pages[page] = tab
            page.on("popup", lambda popup: popup.close())
            self.act(actor, profile=profile, lease=lease, action="navigate", value=url)
            return lease
        except Exception:
            state.pages.pop(page, None)
            try:
                if "lease" in locals() and lease.tab_id in state.tabs:
                    self.close_tab(actor, profile=profile, lease=lease)
                else:
                    page.close()
            except Exception:
                # An uncertain close remains counted under this profile.
                # The page was unbound above, so its network requests are denied.
                pass
            raise

    def close_tab(self, actor, *, profile, lease):
        state = self._read_profile_for_action(actor, profile)
        if not isinstance(lease, TabLease):
            raise Rejected("VALIDATION")
        tab = state.tabs.get(lease.tab_id)
        if tab is None:
            raise Rejected("TAB_NOT_OPEN")

        def close_native(native):
            if native != tab.native:
                raise Rejected("NATIVE_TARGET_MISMATCH")
            tab.closing = True
            state.pages.pop(tab.page, None)
            try:
                if not tab.page.is_closed():
                    tab.page.close()
                return tab.page.is_closed()
            except Exception:
                raise Rejected("BROWSER_TAB_EXIT_UNCONFIRMED") from None

        outcome = self.policy.close_tab(actor, profile_lease=state.lease, tab_lease=lease, close_native=close_native)
        state.pages.pop(tab.page, None)
        state.tabs.pop(lease.tab_id, None)
        return outcome

    def _read_profile_for_action(self, actor, profile):
        self._assert_thread()
        self.policy._auth(actor, "input", profile)
        state = self._profiles.get(profile)
        if state is None:
            raise Rejected("PROFILE_NOT_OPEN")
        return state

    def _navigate(self, state, tab, requested):
        url = self._check_url(state, requested)
        seen = set()
        tab.explicit_navigation = True
        try:
            for _ in range(self.config.max_redirects + 1):
                if url in seen:
                    raise Rejected("REDIRECT_LOOP")
                seen.add(url)
                tab.redirect = tab.failure = None
                tab.page.goto(url, wait_until="domcontentloaded", timeout=self.config.timeout_ms)
                if tab.failure is not None:
                    raise Rejected(tab.failure)
                if tab.redirect is None:
                    return
                url = tab.redirect
            raise Rejected("REDIRECT_LIMIT")
        finally:
            tab.explicit_navigation = False
            tab.redirect = None

    def act(self, actor, *, profile, lease, action, element=None, value=None):
        state = self._read_profile_for_action(actor, profile)
        tab = self._tab(state, lease)
        if not isinstance(action, str) or action not in {"navigate", "read_text", "click", "fill"}:
            raise Rejected("UNSUPPORTED_BROWSER_ACTION")
        if action in {"click", "fill"}:
            if not isinstance(element, str) or not _ELEMENT.fullmatch(element):
                raise Rejected("ELEMENT_ID_REQUIRED")
        elif element is not None:
            raise Rejected("VALIDATION")
        if action == "fill":
            if not isinstance(value, str) or len(value) > 2_000 or "\x00" in value:
                raise Rejected("VALIDATION")
        elif action == "navigate":
            self._check_url(state, value)
        elif value is not None:
            raise Rejected("VALIDATION")
        current_url = tab.page.url
        if not tab.opened:
            if action != "navigate" or current_url != "about:blank":
                raise Rejected("TAB_NOT_READY")
            current_url = tab.initial_url

        def dispatch(native):
            if native != tab.native:
                raise Rejected("NATIVE_TARGET_MISMATCH")
            tab.failure = None
            try:
                if action == "navigate":
                    self._navigate(state, tab, value)
                    return None
                if action == "read_text":
                    return tab.page.locator("body").inner_text(timeout=self.config.timeout_ms)[:4_000]
                locator = tab.page.locator("#" + element)
                if action == "click":
                    locator.click(timeout=self.config.timeout_ms, no_wait_after=True)
                else:
                    # Programmatic credential entry is not supported. The caller
                    # cannot use a CSS expression or script to bypass this selector.
                    tab.page.locator(
                        "#" + element + ":not([type=password]):not([autocomplete*=password i])"
                    ).fill(value, timeout=self.config.timeout_ms)
                return None
            except Rejected:
                raise
            except Exception:
                # Driver errors may contain page text, secrets or raw URLs.
                raise Rejected(tab.failure or "BROWSER_ACTION_UNCONFIRMED") from None

        result = self.policy.act(actor, profile_lease=state.lease, tab_lease=lease,
                                 current_url=current_url, dispatch=dispatch)
        self._check_url(state, tab.page.url)
        self.policy.observe_navigation(state.launch_actor, profile_lease=state.lease, tab_lease=lease, url=tab.page.url)
        tab.opened = True
        return {"text": result, "trust": "untrusted-data"} if action == "read_text" else {
            "origin": origin(tab.page.url), "status": "dispatched"
        }

    def _controlled_profile(self, actor, pid):
        self._assert_thread()
        self.policy._auth(actor, "control", pid)
        state = self._profiles.get(pid)
        if state is None:
            raise Rejected("PROFILE_NOT_OPEN")
        return state

    def control_status(self, actor, *, profile, lease, run):
        """Inspect a tab already bound on this host; never launch or input."""
        self._assert_thread()
        self.policy._auth(actor, "read", profile)
        state = self._profiles.get(profile)
        if state is None:
            raise Rejected("PROFILE_NOT_OPEN")
        tab = self._tab(state, lease)
        return self.policy.control_status(actor,profile_lease=state.lease,tab_lease=lease,
                                          run_id=run,native_target=tab.native)

    def take_over(self, actor, *, profile, lease):
        state = self._controlled_profile(actor, profile)
        self._tab(state, lease)
        return self.policy.take_over(actor, profile_lease=state.lease, tab_lease=lease)

    def return_control(self, actor, *, profile, lease):
        state = self._controlled_profile(actor, profile)
        self._tab(state, lease)
        return self.policy.return_control(actor, profile_lease=state.lease, tab_lease=lease)

    def close_profile(self, actor, *, profile):
        state = self._read_profile(actor, profile)
        # Gate the OS-level close before any effect; browser policy rechecks too.
        from .store import Store
        Store._authorize(actor, "browser.host", "host/" + state.lease.host)
        try:
            # Closing a persistent context closes the browser it launched.
            state.context.close()
        except Exception:
            raise Rejected("BROWSER_EXIT_UNCONFIRMED") from None
        try:
            self.policy.close_profile(actor, state.lease, process_exited=True)
        finally:
            self._profiles.pop(profile, None)
            if not self._profiles:
                engine, self._engine = self._engine, None
                try:
                    engine.stop()
                except Exception:
                    # Keep the failed driver fenced instead of silently
                    # starting another sync event loop on the same thread.
                    self._engine = engine
                    self._driver_exit_uncertain = True
                    raise Rejected("BROWSER_DRIVER_EXIT_UNCONFIRMED") from None
