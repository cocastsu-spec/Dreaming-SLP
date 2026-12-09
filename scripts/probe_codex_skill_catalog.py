"""Observe native repository skill discovery in two disposable roots, without a turn."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from dreaming_slp.native_probe import (
    _AGENT, _VERSION, _binary_still_selected, _pinned_binary, ProbeError, Rpc,
)
from dreaming_slp.skills import SkillRegistry, package_digest
from dreaming_slp.store import Principal, Rejected, Store

_SKILL = "dslp-document-fixture"
_SCOPE = "catalog-fixture"
_RESOURCES = ("docs/SKILL.md", "docs/sample.txt")


def _actor(name, *actions, run=None):
    grants = {f"skill.{action}@skills/{_SCOPE}" for action in actions}
    if run is not None:
        grants.add(f"skill.use@run/{run}")
    return Principal(name, frozenset(grants))


def _units(path):
    return len(str(path).encode("utf-16-le")) // 2


def _entry(project):
    return project / ".agents" / "skills" / _SKILL / "SKILL.md"


def _prepare(registry, root, label, index, *, deep=False, marker=""):
    workspace_base = root
    if deep:
        while _units(_entry(workspace_base / label)) < 278:
            workspace_base /= "standalone-skill-parent-long"
    project = workspace_base / label
    # An isolated repository marker is sufficient for this provider's
    # discovery boundary. No user Git config or repository is consulted.
    (project / ".git").mkdir(parents=True)
    destination = _entry(project).parent
    destination.mkdir(parents=True)
    manifest = {"id": _SKILL, "version": f"1.{index}.0", "source": "local:disposable-fixture",
                "entry": _RESOURCES[0], "resources": list(_RESOURCES), "runtimes": ["codex"],
                "requires": [], "dependencies": {}, "trust": "reviewed-source", "license": "MIT"}
    files = dict(zip(_RESOURCES, (
        f"---\nname: {_SKILL}\ndescription: Plain document fixture {index}.\n---\nRead sample.txt.\n{marker}".encode(),
        f"Synthetic local sample {index}.\n".encode(),
    )))
    author = _actor("fixture-author", "register", "propose")
    reviewer = _actor("fixture-reviewer", "inspect", "review")
    digest = registry.register(author, _SCOPE, manifest, files, expected_digest=package_digest(manifest, files))
    suite = "a" * 64
    proposal = registry.propose(author, _SCOPE, _SKILL, digest, suite_digest=suite, objective="Synthetic catalog probe")
    details = registry.inspect_proposal(reviewer, _SCOPE, proposal)
    registry.review(reviewer, _SCOPE, proposal, suite_digest=suite, result_digest="b" * 64,
                    candidate_digest=digest, baseline_digest=details["parent"], passed=True)
    registry.promote(_actor("fixture-operator", "promote"), _SCOPE, proposal)
    runner = _actor("fixture-runner", "pin", "load", run=label)
    binding = registry.pin(runner, _SCOPE, label, _SKILL, runtime="codex")
    with registry.stage_document_skill(runner, binding, scratch=root) as stage:
        for resource in _RESOURCES:
            name = Path(resource).name
            with (destination / name).open("xb") as output:
                output.write((stage.entry.parent / name).read_bytes())
    return project, destination / "SKILL.md", manifest, binding.digest


def _discover(rpc, fixture):
    project, entry, manifest, digest = fixture
    reply = rpc.request("skills/list", {"cwds": [str(project)], "forceReload": True})
    payload = reply.get("result")
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        raise ProbeError("catalog_unconfirmed")
    row = data[0]
    skills = row.get("skills")
    if row.get("cwd") != str(project) or row.get("errors") != [] or not isinstance(skills, list):
        raise ProbeError("catalog_unconfirmed")
    if not all(isinstance(skill, dict) for skill in skills):
        raise ProbeError("catalog_unconfirmed")
    matches = [skill for skill in skills if skill.get("name") == _SKILL]
    if len(matches) != 1 or matches[0].get("path") != str(entry) \
            or matches[0].get("enabled") is not True or matches[0].get("scope") != "repo":
        raise ProbeError("catalog_path_unconfirmed")
    files = {}
    for resource in _RESOURCES:
        path = entry.parent / Path(resource).name
        if path.resolve(strict=True) != path or not path.is_file():
            raise ProbeError("catalog_digest_unconfirmed")
        with path.open("rb") as source:
            files[resource] = source.read(4097)
        if len(files[resource]) > 4096:
            raise ProbeError("catalog_digest_unconfirmed")
    if package_digest(manifest, files) != digest:
        raise ProbeError("catalog_digest_unconfirmed")
    return digest


def _observe(rpc, isolated_home, fixtures, expected_version):
    greeting = rpc.request("initialize", {"clientInfo": {"name": "dreaming_slp_probe", "version": "0.1.0"}})
    result = greeting.get("result")
    agent = result.get("userAgent") if isinstance(result, dict) else None
    match = _AGENT.match(agent) if isinstance(agent, str) and len(agent) <= 1024 else None
    if not match or match[1] != expected_version:
        raise ProbeError("version_unconfirmed")
    if result.get("codexHome") != str(isolated_home):
        raise ProbeError("profile_unconfirmed")
    rpc.notify("initialized")
    account = rpc.request("account/read", {"refreshToken":False}).get("result")
    if (not isinstance(account,dict) or "account" not in account or account["account"] is not None
            or account.get("userId") is not None or account.get("requiresOpenaiAuth") is not True):
        raise ProbeError("account_unconfirmed")
    seen = [_discover(rpc, fixture) for fixture in fixtures]
    if len(seen) != 2 or seen[0] == seen[1]:
        raise ProbeError("neighbor_control_unconfirmed")


def probe(executable, *, expected_version, expected_sha, deep_fixture=False):
    if (not isinstance(expected_version,str) or not re.fullmatch(_VERSION,expected_version)
            or not isinstance(expected_sha,str) or not re.fullmatch(r"[a-f0-9]{64}",expected_sha)):
        raise ProbeError("invalid_pin")
    executable = Path(executable)
    if not executable.is_absolute() or not executable.is_file():
        raise ProbeError("executable_unavailable")
    pin, signature = _pinned_binary(executable,expected_sha)
    if pin != "matched":
        raise ProbeError("executable_" + pin)
    with tempfile.TemporaryDirectory(prefix="dreaming-slp-skill-catalog-") as temporary:
        root = Path(temporary).resolve()
        for name in ("home", "codex", "runtime", "tmp"):
            (root / name).mkdir(mode=0o700)
        registry = SkillRegistry(Store(root / "fixture.sqlite"))
        fixtures = [_prepare(registry, root, label, i, deep=deep_fixture and i==1)
                    for i, label in enumerate(("primary", "neighbor"))]
        if deep_fixture and not (_units(fixtures[0][1]) < 260 < _units(fixtures[1][1])):
            raise ProbeError("path_depth_unconfirmed")
        config = 'cli_auth_credentials_store = "file"\n' + "".join(
            f"[projects.{json.dumps(str(fixture[0]), ensure_ascii=False)}]\n"
            "trust_level = 'trusted'\n" for fixture in fixtures)
        isolated_home = root / "codex"
        (isolated_home / "config.toml").write_text(config, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "WINDIR", "SYSTEMROOT", "LANG"}}
        env.update(HOME=str(root / "home"), USERPROFILE=str(root / "home"), CODEX_HOME=str(isolated_home),
                   XDG_CONFIG_HOME=str(root / "home"), XDG_DATA_HOME=str(root / "home"),
                   XDG_CACHE_HOME=str(root / "tmp"), XDG_RUNTIME_DIR=str(root / "runtime"), TMPDIR=str(root / "tmp"),
                   TMP=str(root / "tmp"), TEMP=str(root / "tmp"), OPENAI_BASE_URL="http://127.0.0.1:0/v1")
        if not _binary_still_selected(executable,signature):
            raise ProbeError("executable_unverifiable")
        with subprocess.Popen([str(executable), "app-server", "--listen", "stdio://"],
                              cwd=fixtures[0][0], env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                _observe(Rpc(process, 5), isolated_home, fixtures, expected_version)
                if not _binary_still_selected(executable,signature):
                    raise ProbeError("executable_unverifiable")
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("codex", help="Absolute path of the trusted, pinned Codex executable")
    parser.add_argument("--expected-version",required=True)
    parser.add_argument("--expected-sha",required=True)
    parser.add_argument("--deep-fixture",action="store_true")
    args = parser.parse_args()
    try:
        probe(args.codex,expected_version=args.expected_version,expected_sha=args.expected_sha,
              deep_fixture=args.deep_fixture)
        status = "verified"
    except ProbeError as err:
        status = str(err)
    except (OSError, subprocess.SubprocessError, Rejected, ValueError):
        status = "unavailable"
    print(json.dumps({"classification": "NATIVE_DISCOVERY_ONLY",
                      "expectedVersion": args.expected_version if re.fullmatch(_VERSION,args.expected_version) else None,
                      "discovery": status,
                      "deepSkillPath": ("OVER_260_UTF16_UNITS" if status=="verified" else "UNVERIFIED")
                                       if args.deep_fixture else "NOT_RUN",
                      "providerAuth": "NOT_TESTED", "threadStart": "NOT_RUN", "nativeTurn": "NOT_RUN",
                      "installedAcceptance": "NOT_RUN"}, sort_keys=True))
    return int(status != "verified")


if __name__ == "__main__":
    raise SystemExit(main())
