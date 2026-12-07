"""Exercise two fresh, sandboxed local browser profiles against a synthetic loopback page.

This probe starts no Orca GUI, uses no account, and never opens personal profiles.
It reports booleans and package versions, not any profile IDs or page contents.
"""
import argparse
from contextlib import ExitStack
from hashlib import file_digest
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Thread

from dreaming_slp.browser import Browser, origin
from dreaming_slp.playwright_adapter import HostConfig, PlaywrightBrowser
from dreaming_slp.store import Principal, Rejected, Store
from .browser_profile_fixture import create_server


_FLAGS = (
    "freshProfilesEmpty", "distinctProfiles", "crossProfileDenied",
    "newTabsIsolated", "persistenceAfterReopen",
)
_FAILURES = {
    "PLAYWRIGHT_NOT_INSTALLED", "SANDBOXED_BROWSER_LAUNCH_FAILED",
    "PLAYWRIGHT_WEBSOCKET_ROUTING_REQUIRED", "BROWSER_EXIT_UNCONFIRMED",
    "BROWSER_DRIVER_EXIT_UNCONFIRMED",
    "BROWSER_ACTION_UNCONFIRMED", "ROUTE_FAILED", "UNBOUND_BROWSER_REQUEST",
    "PROFILE_ISOLATION_UNVERIFIED", "INVALID_BROWSER_HOST_CONFIG",
}
_NONCE = re.compile(r"[a-f0-9]{64}\Z")


def _observe(adapter, actor, profile, tab, expected):
    result = adapter.act(actor, profile=profile, lease=tab, action="read_text")
    lines = result["text"].splitlines()
    return (result["trust"] == "untrusted-data" and
            [line for line in lines if line.startswith("Fixture cookie: ")] == [f"Fixture cookie: {expected}"] and
            [line for line in lines if line.startswith("Fixture storage: ")] == [f"Fixture storage: {expected}"])


def exercise(config, root, url, flags, *, adapter_type=PlaywrightBrowser):
    policy = Browser(Store(root / "fixture.sqlite"), root / "browser")
    maker = Principal("fixture-owner", frozenset({"browser.create@host/fixture"}))
    profiles = [policy.create_profile(maker, host="fixture", allowed_origins=[origin(url)])
                for _ in range(2)]
    owners = [Principal("fixture-" + mark, frozenset(
        {"browser.host@host/fixture"} | {f"browser.{action}@profile/{profile}"
                                       for action in ("open", "route", "input")}))
              for mark, profile in zip(("A","B"), profiles, strict=True)]
    flags["distinctProfiles"] = len(set(profiles)) == 2

    def opening(stack, adapter):
        for actor, profile in zip(owners, profiles, strict=True):
            adapter.open_profile(actor, profile=profile)
            stack.callback(adapter.close_profile, actor, profile=profile)

    def tabs(adapter):
        return [adapter.open_tab(actor, profile=profile, run="fixture-" + mark, url=url)
                for actor, profile, mark in zip(owners,profiles,("A","B"),strict=True)]

    def all_observe(adapter, leases, expected):
        return all(_observe(adapter, actor, profile, lease, mark)
                   for actor, profile, lease, mark in zip(owners,profiles,leases,expected,strict=True))

    adapter = adapter_type(policy, config)
    with ExitStack() as close:
        opening(close, adapter)
        first = tabs(adapter)
        flags["freshProfilesEmpty"] = all_observe(adapter, first, ("unset","unset"))
        for actor, profile, lease, mark in zip(owners,profiles,first,("a","b"),strict=True):
            adapter.act(actor, profile=profile, lease=lease, action="click", element=f"arm-{mark}")
        try:
            adapter.act(owners[0], profile=profiles[1], lease=first[1], action="read_text")
        except Rejected as exc:
            flags["crossProfileDenied"] = str(exc) == "SCOPE_DENIED"
        flags["newTabsIsolated"] = all_observe(adapter, tabs(adapter), ("A","B"))

    # Reopen via a new driver and fresh Store object, with the same leased
    # directories and fixture origin. Ordinary Chromium localStorage alone
    # cannot stand in for checking the persistent cookie too.
    reopened = adapter_type(Browser(Store(root / "fixture.sqlite"),root / "browser"), config)
    with ExitStack() as close:
        opening(close, reopened)
        flags["persistenceAfterReopen"] = all_observe(reopened, tabs(reopened), ("A","B"))
    if not all(flags.values()):
        raise Rejected("PROFILE_ISOLATION_UNVERIFIED")


def probe(executable, expected_sha):
    flags = dict.fromkeys(_FLAGS,False)
    receipt = {"mode":"LOCAL_BROWSER_COMPONENT", "installedAcceptance":"NOT_RUN",
               "flags":flags, "chromiumSandboxRequested":True}
    try:
        path = Path(executable)
        if (not isinstance(expected_sha,str) or not _NONCE.fullmatch(expected_sha) or
                not path.is_absolute() or not path.is_file() or path != path.resolve()):
            raise Rejected("BROWSER_BINARY_UNVERIFIED")
        with path.open("rb") as binary:
            if file_digest(binary,"sha256").hexdigest() != expected_sha:
                raise Rejected("BROWSER_BINARY_UNVERIFIED")
        receipt["playwright"] = version("playwright")
        with TemporaryDirectory(prefix="dslp-browser-probe-") as directory, create_server() as server:
            worker = Thread(target=server.serve_forever,daemon=True)
            worker.start()
            try:
                exercise(HostConfig("fixture",path,timeout_ms=12_000), Path(directory).resolve(),
                         f"http://127.0.0.1:{server.server_port}{server.fixture_route}",flags)
            finally:
                server.shutdown()
                worker.join(timeout=5)
    except PackageNotFoundError:
        return {**receipt,"status":"BLOCKED","reason":"PLAYWRIGHT_NOT_INSTALLED"}
    except Rejected as exc:
        code = str(exc)
        allowed = _FAILURES | {"BROWSER_BINARY_UNVERIFIED"}
        return {**receipt,"status":"BLOCKED","reason":code if code in allowed else "BROWSER_PROBE_UNCONFIRMED"}
    except OSError:
        return {**receipt,"status":"BLOCKED","reason":"LOCAL_FIXTURE_UNAVAILABLE"}
    except Exception:
        # Never publish driver or database exception strings with local paths.
        return {**receipt,"status":"BLOCKED","reason":"BROWSER_PROBE_UNCONFIRMED"}
    return {**receipt,"status":"PASS"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-executable", required=True, type=Path)
    parser.add_argument("--expected-browser-sha", required=True)
    args = parser.parse_args()
    receipt = probe(args.browser_executable,args.expected_browser_sha)
    print(json.dumps(receipt,sort_keys=True))
    return 0 if receipt["status"] == "PASS" else 3


if __name__ == "__main__":
    raise SystemExit(main())
