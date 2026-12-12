"""Offline verification for a staged Dreaming-SLP package, not native acceptance.

Orca plugin CLI reference:
https://github.com/stablyai/orca/blob/main/skill-guides/orca-plugin-authoring/references/cli.md
"""
import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
from tempfile import TemporaryDirectory

if __package__:
    from .stage_orca import HOST_TOOLS, PLUGIN_FILES, RUNTIME_FILES
else:
    from stage_orca import HOST_TOOLS, PLUGIN_FILES, RUNTIME_FILES

_SHA = re.compile(r"[a-fA-F0-9]{64}")
_CHECKSUMS = "package-sha256.json"
_ITEM_LIMIT = 2 * 1024 * 1024
_TOTAL_LIMIT = 16 * 1024 * 1024
_EXPECT = (frozenset(PLUGIN_FILES) | frozenset("runtime/dreaming_slp/" + name for name in RUNTIME_FILES)
           | frozenset("runtime/scripts/" + name for name in HOST_TOOLS))
_EXPECT_DIRS = frozenset(parent.as_posix() for rel in _EXPECT
                         for parent in Path(rel).parents if parent != Path("."))


class StageVerificationError(Exception):
    """Safe machine-readable error; never includes system paths or CLI output."""


def _fail(code):
    raise StageVerificationError(code)


def _json(raw, code):
    def unique(pairs):
        output = {}
        for key, value in pairs:
            if key in output:
                _fail(code)
            output[key] = value
        return output

    def bad_number(_):
        _fail(code)

    try:
        parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=bad_number)
    except (ValueError, UnicodeError, RecursionError):
        _fail(code)
    if not isinstance(parsed, dict):
        _fail(code)
    return parsed


def _is_redirect(st):
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _read_file(file, metadata, *, dir_fd=None):
    if _is_redirect(metadata) or not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink > 1:
        _fail("NON_REGULAR_STAGE_FILE")
    if metadata.st_size > _ITEM_LIMIT:
        _fail("STAGE_TOO_LARGE")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(file, flags, dir_fd=dir_fd), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(metadata, opened):
            _fail("STAGE_CHANGED_DURING_READ")
        data = handle.read(_ITEM_LIMIT + 1)
    if len(data) > _ITEM_LIMIT:
        _fail("STAGE_TOO_LARGE")
    return data


def _snapshot(stage):
    if not stage.is_absolute():
        _fail("STAGE_NOT_ABSOLUTE")
    metadata = stage.lstat()
    if _is_redirect(metadata) or not stat.S_ISDIR(metadata.st_mode):
        _fail("INVALID_STAGE_ROOT")
    bytes_by_path = {}
    total = 0

    def retain(relative, data):
        nonlocal total
        total += len(data)
        if total > _TOTAL_LIMIT:
            _fail("STAGE_TOO_LARGE")
        bytes_by_path[relative] = data

    def visit(descriptor, prefix=""):
        with os.scandir(descriptor) as scanned:
            for item in scanned:
                relative = prefix + item.name
                info = item.stat(follow_symlinks=False)
                if _is_redirect(info):
                    _fail("STAGE_REDIRECT")
                if stat.S_ISDIR(info.st_mode) and relative in _EXPECT_DIRS:
                    child = os.open(item.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                    try:
                        if not os.path.samestat(info, os.fstat(child)):
                            _fail("STAGE_CHANGED_DURING_READ")
                        visit(child, relative + "/")
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode) and relative in (_EXPECT | {_CHECKSUMS}):
                    retain(relative, _read_file(item.name, info, dir_fd=descriptor))
                else:
                    _fail("UNEXPECTED_STAGE_ENTRY")

    if os.scandir in os.supports_fd and os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
        root = os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(metadata, os.fstat(root)):
                _fail("STAGE_CHANGED_DURING_READ")
            visit(root)
        finally:
            os.close(root)
    else:
        # Windows rejects symlinks/junctions and verifies resolved descendants
        # before opening. Only the checked bytes go to the fresh CLI snapshot.
        stage = stage.resolve(strict=True)
        dirs = [stage]
        while dirs:
            directory = dirs.pop()
            if _is_redirect(directory.lstat()) or directory.resolve(strict=True) != directory:
                _fail("STAGE_REDIRECT")
            for item in directory.iterdir():
                relative = item.relative_to(stage).as_posix()
                metadata = item.lstat()
                if _is_redirect(metadata) or item.resolve(strict=True) != item:
                    _fail("STAGE_REDIRECT")
                if stat.S_ISDIR(metadata.st_mode) and relative in _EXPECT_DIRS:
                    dirs.append(item)
                elif stat.S_ISREG(metadata.st_mode) and relative in (_EXPECT | {_CHECKSUMS}):
                    retain(relative, _read_file(item, metadata))
                else:
                    _fail("UNEXPECTED_STAGE_ENTRY")
    return bytes_by_path, _validate_inventory(bytes_by_path)


def _validate_inventory(bytes_by_path):
    if set(bytes_by_path) != _EXPECT | {_CHECKSUMS}:
        _fail("MISSING_STAGE_ENTRY")
    declared = _json(bytes_by_path[_CHECKSUMS], "INVALID_CHECKSUM_MANIFEST")
    if set(declared) != _EXPECT or any(not isinstance(x, str) or not _SHA.fullmatch(x) for x in declared.values()):
        _fail("INVALID_CHECKSUM_MANIFEST")
    actual = {k: sha256(bytes_by_path[k]).hexdigest() for k in _EXPECT}
    if {k: v.lower() for k, v in declared.items()} != actual:
        _fail("FILE_HASH_MISMATCH")
    canonical = json.dumps(actual, sort_keys=True, separators=(",", ":")).encode("ascii")
    return sha256(canonical).hexdigest()


def _manifest(raw):
    manifest = _json(raw, "INVALID_PLUGIN_MANIFEST")
    expected_keys = {"manifestVersion", "id", "name", "version", "description", "engines",
                     "execution", "main", "pluginApi", "contributes", "capabilities"}
    if (set(manifest) != expected_keys or type(manifest["manifestVersion"]) is not int or manifest["manifestVersion"] != 2
            or type(manifest["pluginApi"]) is not int or manifest["pluginApi"] != 1 or manifest["id"] != "slp-control"
            or manifest["main"] != "worker/main.mjs" or manifest["execution"] != "trusted-worker"):
        _fail("MANIFEST_POLICY_MISMATCH")
    if manifest["contributes"] != {"panels": [{
        "id": "slp-control", "title": "Dreaming-SLP", "icon": "layers",
        "entry": "src/panel.tsx", "ui": "components",
    }], "settings": [
        {"key":"runtimePython", "title":"Local Python executable", "type":"string", "default":"", "maxLength":4096},
        {"key":"runboxRepository", "title":"Local Runbox repository", "type":"string", "default":"", "maxLength":4096},
        {"key":"codexProbeExecutable", "title":"Codex executable for local diagnostics", "type":"string", "default":"", "maxLength":4096},
        {"key":"codexProbeVersion", "title":"Exact Codex version for local diagnostics", "type":"string", "default":"", "maxLength":96},
        {"key":"codexProbeSha256", "title":"Required Codex executable SHA-256 for local diagnostics", "type":"string", "default":"", "maxLength":64},
        {"key":"botMemoryManage", "title":"Exact Bot ID allowed to manage memory (optional)", "type":"string", "default":"", "maxLength":36},
        {"key":"botMemoryCorrectionSource", "title":"Authorized source ID for memory corrections (optional)", "type":"string", "default":"", "maxLength":80},
    ]}:
        _fail("MANIFEST_PANEL_MISMATCH")
    if manifest["capabilities"] != [{"kind": "workspace:read"}, {"kind": "storage:own"}, {"kind": "settings:own"}]:
        _fail("MANIFEST_CAPABILITIES_MISMATCH")
    if (not isinstance(manifest["version"], str) or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9a-zA-Z.-]{1,40})?", manifest["version"])
            or not isinstance(manifest["engines"], dict) or set(manifest["engines"]) != {"orca"}
            or not isinstance(manifest["engines"]["orca"], str)):
        _fail("INVALID_PLUGIN_MANIFEST")
    version_core = re.match(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}(?=$|[-+])", manifest["version"])
    if version_core is None:
        _fail("INVALID_PLUGIN_MANIFEST")
    return {"id": "slp-control", "version": version_core.group(), "worker": "declared", "panel": "declared"}


def _environment(home, *, host=True):
    # No credential/connector/profile hints or Node/Electron override variables.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if host and os.name == "nt" and k in os.environ}
    env["PATH"] = os.defpath if host else "/usr/bin:/bin"
    env["LC_ALL"] = "C"
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
                "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "TMP", "TMPDIR", "TEMP", "ORCA_USER_DATA_PATH"):
        env[key] = str(home)
    return env


def _isolated_check(orca, staged, timeout):
    # The documented check executes plugin code outside the Orca plugin
    # sandbox. No direct fallback: use a fresh Linux mount/network/process
    # namespace or return NOT_RUN. No user home or host runtime sockets bind in.
    if platform.system() != "Linux":
        return {"status": "NOT_RUN", "reason": "CHECK_ISOLATION_UNAVAILABLE"}
    bwrap = Path("/usr/bin/bwrap")
    if not bwrap.is_file() or orca.parent.name != "bin" or orca.parent.parent.name != "resources":
        return {"status": "NOT_RUN", "reason": "CHECK_ISOLATION_UNAVAILABLE"}
    install = orca.parents[2]
    if install in (Path("/"), Path("/usr"), Path("/opt"), Path.home()) or not (install / "resources").is_dir():
        return {"status": "NOT_RUN", "reason": "CHECK_ISOLATION_UNAVAILABLE"}
    base = [str(bwrap), "--unshare-all", "--new-session", "--die-with-parent", "--proc", "/proc",
            "--dev", "/dev", "--tmpfs", "/tmp", "--dir", "/tmp/home", "--dir", "/run", "--dir", "/etc"]
    for path in ("/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache"):
        if Path(path).exists():
            base.extend(("--ro-bind", path, path))
    opts = {"env": _environment(Path("/tmp/home"), host=False), "cwd": staged.parent,
            "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
            "timeout": timeout, "shell": False, "check": False}
    try:
        if subprocess.run([*base, "--", "/bin/true"], **opts).returncode != 0:
            return {"status": "NOT_RUN", "reason": "CHECK_ISOLATION_UNAVAILABLE"}
        args = [*base, "--ro-bind", str(install), "/orca-dist", "--ro-bind", str(staged), "/stage",
                "--chdir", "/stage", "--", "/orca-dist/" + orca.relative_to(install).as_posix(),
                "plugin", "check", "/stage", "--json"]
        code = subprocess.run(args, **opts).returncode
    except subprocess.TimeoutExpired:
        return {"status": "BLOCKED", "reason": "ORCA_TIMEOUT"}
    except OSError:
        return {"status": "NOT_RUN", "reason": "CHECK_ISOLATION_UNAVAILABLE"}
    return {"status": "PASSED" if code == 0 else "FAILED_OR_BLOCKED", "exit_code": code,
            "evidence": "ISOLATED_MOCK_PANEL"}


def verify(stage, *, orca=None, expected_sha=None, expected_orca_sha=None, check=False, timeout=15.0):
    result = {"mode": "STAGING_ONLY", "host": platform.system().lower(), "manifest": "NOT_RUN", "hashes": "NOT_RUN",
              "expected_stage_sha256": expected_sha.lower() if isinstance(expected_sha, str) and _SHA.fullmatch(expected_sha) else None,
              "stage_sha256": None, "orca_validate": {"status": "NOT_RUN"}, "orca_check": {"status": "NOT_RUN"},
              "orca_cli_sha256": None, "orca_cli_identity": "UNPINNED",
              "native_gui": "NOT_RUN", "native_provider": "NOT_RUN", "status": "BLOCKED"}
    if expected_sha is not None and result["expected_stage_sha256"] is None:
        result["reason"] = "INVALID_EXPECTED_SHA256"
        return result
    if expected_orca_sha is not None and (
        not isinstance(expected_orca_sha, str) or not _SHA.fullmatch(expected_orca_sha)
    ):
        result["reason"] = "INVALID_ORCA_CLI_SHA256"
        return result
    if type(timeout) not in (float, int) or not 0.1 <= timeout <= 60:
        result["reason"] = "INVALID_TIMEOUT"
        return result
    if check and expected_sha is None:
        result["reason"] = "CHECK_REQUIRES_TRUSTED_STAGE_SHA256"
        return result
    try:
        files, digest = _snapshot(Path(stage))
        result["stage_sha256"] = digest
        if expected_sha is not None and result["expected_stage_sha256"] != digest:
            _fail("EXPECTED_STAGE_SHA256_MISMATCH")
        result["hashes"] = "MATCHED_EXPECTED_SHA256" if expected_sha else "SELF_CONSISTENT_UNPINNED"
        result["plugin"] = _manifest(files["orca-plugin.json"])
        result["manifest"] = "PASSED"
    except StageVerificationError as exc:
        result["status"], result["reason"] = "FAILED", str(exc)
        return result
    except (OSError, RuntimeError):
        result["reason"] = "STAGE_UNAVAILABLE"
        return result
    if orca is None:
        result["reason"] = "EXPLICIT_ORCA_CLI_REQUIRED"
        return result
    exe = Path(orca)
    try:
        if not exe.is_absolute() or not exe.is_file() or (os.name == "nt" and exe.suffix.lower() != ".exe"):
            result["reason"] = "EXPLICIT_ORCA_CLI_INVALID"
            return result
        exe = exe.resolve(strict=True)
    except (OSError, RuntimeError):
        result["reason"] = "EXPLICIT_ORCA_CLI_INVALID"
        return result
    if expected_orca_sha is None:
        result["reason"] = "ORCA_CLI_SHA256_REQUIRED"
        return result
    # Use an independently trusted installation directory. A file digest is
    # not a signature for adjacent runtime files or a protection from writers.
    try:
        with exe.open("rb") as candidate:
            measured = file_digest(candidate, "sha256").hexdigest()
    except OSError:
        result["reason"] = "ORCA_CLI_HASH_UNAVAILABLE"
        return result
    result["orca_cli_sha256"] = measured
    if expected_orca_sha.lower() != measured:
        result["status"], result["reason"] = "FAILED", "ORCA_CLI_SHA256_MISMATCH"
        result["orca_cli_identity"] = "MISMATCH"
        return result
    result["orca_cli_identity"] = "MATCHED_EXPECTED_SHA256"
    try:
        with TemporaryDirectory(prefix="dreaming-orca-verify-") as work:
            root = Path(work)
            home, staged = root / "home", root / "stage"
            home.mkdir(mode=0o700)
            staged.mkdir(mode=0o700)
            # Both CLI steps see the checked immutable-in-practice copy, not the
            # user-supplied directory which might change after validation.
            for name, raw in files.items():
                target = staged / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
            completed = subprocess.run([str(exe), "plugin", "validate", str(staged), "--json"],
                                       env=_environment(home), cwd=staged, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                                       timeout=timeout, shell=False)
            code = completed.returncode
            result["orca_validate"] = {"status": "PASSED" if code == 0 else "REJECTED",
                                       "exit_code": code, "evidence": "OFFLINE_CLI"}
            if code != 0:
                result["status"], result["reason"] = "FAILED", "ORCA_VALIDATE_REJECTED"
                return result
            if check:
                result["orca_check"] = _isolated_check(exe, staged, timeout)
                if result["orca_check"]["status"] != "PASSED":
                    result["reason"] = result["orca_check"].get("reason", "ORCA_CHECK_FAILED_OR_BLOCKED")
                    return result
    except subprocess.TimeoutExpired:
        result["reason"] = "ORCA_TIMEOUT"
        return result
    except OSError:
        result["reason"] = "ORCA_OR_TEMP_UNAVAILABLE"
        return result
    result["status"] = "PASSED"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, type=Path, help="absolute staged plugin directory")
    parser.add_argument("--orca", type=Path, help="explicit trusted Orca CLI executable; never resolved from PATH")
    parser.add_argument("--expected-sha", help="independently trusted canonical SHA-256 of the staged path/hash map")
    parser.add_argument("--expected-orca-sha", help="independently trusted SHA-256 of the exact Orca CLI executable")
    parser.add_argument("--check", action="store_true", help="request additionally isolated mock check, requiring --expected-sha")
    parser.add_argument("--timeout", type=float, default=15)
    args = parser.parse_args()
    result = verify(args.stage, orca=args.orca, expected_sha=args.expected_sha,
                    expected_orca_sha=args.expected_orca_sha, check=args.check, timeout=args.timeout)
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return {"PASSED": 0, "FAILED": 2, "BLOCKED": 3}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
