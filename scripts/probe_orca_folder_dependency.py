"""Observe only the Browser registry of a disposable, normally installed Orca."""
import json
from hashlib import sha256
from pathlib import Path
import subprocess
import sys

from dreaming_slp.store import canonical

from .probe_orca_folder_task import OBJECTIVE, selection_readback
from .probe_orca_run_snapshot import _owner_snapshot

BROWSER, RUNBOX = "slp-browser", "slp-runbox"
PASS = "LINUX_X64_INSTALLED_BROWSER_DEPENDENCY_LABELS"


def registry_request(directory, data, env, plugin, operation, payload):
    if plugin not in (BROWSER, RUNBOX) or operation not in ("PluginPrepare", "PluginActivate"):
        raise ValueError("Unknown fixture registry operation")
    stream = "plugin/" + plugin
    args = [sys.executable, "-B", "-E", "-s", "-X", "utf8", "-m", "dreaming_slp.bridge",
            "--data", str(data), "--subject", "fixture-host", "--grant", "plugin.manage@" + stream]
    if operation == "PluginActivate":
        args.extend(("--grant", "plugin.attest@" + stream))
    request = {"schemaVersion": 1, "stream": stream, "operation": operation, "body": payload}
    reply = subprocess.run(args, input=(canonical(request) + "\n").encode(), capture_output=True,
                           timeout=10, cwd=directory / "runtime", env=env, check=False)
    if reply.returncode or not 0 < len(reply.stdout) <= 2048:
        raise ValueError("Fixture registry reply unconfirmed")
    return json.loads(reply.stdout)


def exercise(request, instance, observe):
    def manifest(name, depends):
        return {"id": name, "api": 1, "version": "1.0.0", "schema": 1, "owns": [name],
                "commands": [], "grants": [], "depends": depends}

    def prepare(name, depends):
        doc = manifest(name, depends)
        digest = sha256(canonical(doc).encode()).hexdigest()
        if request(name, "PluginPrepare", {"storeInstance": instance, "manifest": doc, "digest": digest}) != {
                "ok": True, "result": {"candidate": digest, "epoch": 0}}:
            raise ValueError("Fixture prepare rejected")
        return digest

    def activate(name, digest):
        return request(name, "PluginActivate", {"storeInstance": instance, "epoch": 0, "digest": digest,
                                               "provenDigest": digest, "granted": []})

    browser = prepare(BROWSER, [RUNBOX])
    if activate(BROWSER, browser) != {"ok": False, "error": "DEPENDENCY_UNAVAILABLE"}:
        return "BROWSER_DEPENDENCY_EXPECTED_DENIAL_ABSENT"
    result = observe("BLOCKED")
    if result != "BROWSER_DEPENDENCY_BLOCKED_OBSERVED":
        return result
    runbox = prepare(RUNBOX, [])
    for plugin, digest in ((RUNBOX, runbox), (BROWSER, browser)):
        if activate(plugin, digest) != {"ok": True, "result": {"active": digest, "epoch": 1}}:
            return "BROWSER_DEPENDENCY_ACTIVATION_UNCONFIRMED"
    result = observe("READY")
    return PASS if result == "BROWSER_DEPENDENCY_READY_OBSERVED" else result


def inspect_installed_dependency(temp, env, handoff, *, ui, identity):
    profile = temp / "primary" / "profile"
    directory = temp / "folder-install-plugin"
    data = profile / "dreaming-slp-runtime-v1"
    try:
        if any(path.resolve(strict=True) != path for path in (temp, profile, directory, directory/"runtime", data)):
            return "BROWSER_DEPENDENCY_PROFILE_UNCONFIRMED"
        run, baseline = handoff["run"], handoff["baseline"]
        instance = baseline["storeInstance"]

        def unchanged():
            return (identity() and baseline["state"]["objective"] == OBJECTIVE
                    and selection_readback(profile, run, instance) == "RUN_PREFERENCE_MATCHED"
                    and _owner_snapshot(directory, data, env, run, python=Path(sys.executable)) == baseline)

        def request(plugin, operation, payload):
            if not unchanged():
                raise ValueError("Fixture Run changed")
            return registry_request(directory, data, env, plugin, operation, payload)

        def observe(phase):
            if not unchanged():
                return "BROWSER_DEPENDENCY_SCOPE_CHANGED"
            result = ui(run, phase)
            return result if unchanged() else "BROWSER_DEPENDENCY_SCOPE_CHANGED"

        return exercise(request, instance, observe)
    except (AttributeError, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return "BROWSER_DEPENDENCY_FIXTURE_FAILED"
