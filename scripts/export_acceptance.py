"""Export the committed Dreaming-SLP acceptance ledger plus synthetic evidence.

This CLI deliberately cannot assert installed acceptance. It never copies
source prose, logs, paths, identifiers, or arbitrary observation metadata to
the export. Run from a clean Git checkout and keep observations outside it.

Optional stdin format (--fixtures-stdin), using this checkout's exact SHA and
the current host OS:

    {"schemaVersion":1,"candidateCommit":"<full SHA>","executionOS":"Linux",
     "classification":"SYNTHETIC_FIXTURE","observations":[
       {"id":"M14-T02","kind":"NEGATIVE_CONTROL","status":"PASS"}]}
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys


MAX_LEDGER = 128 * 1024
MAX_OBSERVATIONS = 128 * 1024
CHECKOUT = Path(__file__).resolve().parents[1]
_LEDGER_HEADER = "| ID | Product status | Candidate evidence |"
_LEDGER_SEPARATOR = re.compile(r"^\|\s*:?-{3,}:?\s*\|\s*:?-{3,}:?\s*\|\s*:?-{3,}:?\s*\|$")
_ROW = re.compile(r"^\|\s*([A-Z0-9-]+)\s*\|\s*([A-Z_]+)\s*\|[^|]*\|$")
_SHA = re.compile(r"^[a-f0-9]{40}(?:[a-f0-9]{24})?$")
_PRODUCT_STATUS = frozenset({"NOT_RUN", "BLOCKED", "FAIL"})
_FIXTURE_STATUS = frozenset({"NOT_RUN", "BLOCKED", "FAIL", "PASS"})
_FIXTURE_KINDS = frozenset({"UNIT", "DOMAIN", "WORKER_CONTRACT", "PACKAGE_STAGING",
                            "OFFLINE_PROBE", "NEGATIVE_CONTROL"})
_OPERATING_SYSTEMS = frozenset({"Linux", "Windows", "Darwin"})
_ACCEPTANCE_IDS = frozenset(
    {f"E{i:02}" for i in range(1, 11)}
    | {f"G{i:02}" for i in range(1, 4)}
    | {f"P{i:02}" for i in range(1, 6)}
    | {f"M{i:02}-T{j:02}" for i in range(1, 15) for j in range(1, 6)}
    | {"M04-T06"}
)


class InvalidEvidence(ValueError):
    """Safe public validation errors; do not echo input."""


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return sha256(_canonical(value).encode("ascii")).hexdigest()


def parse_ledger(text):
    lines = text.splitlines()
    if lines.count(_LEDGER_HEADER) != 1:
        raise InvalidEvidence("Expected exactly one product acceptance table.")
    start = lines.index(_LEDGER_HEADER)
    if start + 1 >= len(lines) or not _LEDGER_SEPARATOR.fullmatch(lines[start + 1]):
        raise InvalidEvidence("Malformed product acceptance table.")
    result = {}
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        match = _ROW.fullmatch(line)
        if not match:
            raise InvalidEvidence("Malformed acceptance row.")
        row_id, status = match.groups()
        if row_id not in _ACCEPTANCE_IDS or row_id in result:
            raise InvalidEvidence("Unknown or duplicate acceptance ID.")
        if status not in _PRODUCT_STATUS:
            raise InvalidEvidence("Fixture exporter cannot assert installed acceptance or unsupported states.")
        result[row_id] = status
    if result.keys() != _ACCEPTANCE_IDS:
        raise InvalidEvidence("The product ledger is missing required rows.")
    return result


def _no_duplicate_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InvalidEvidence("Duplicate fixture JSON key.")
        obj[key] = value
    return obj


def load_fixtures(payload, *, candidate, execution_os):
    try:
        data = json.loads(payload.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
    except InvalidEvidence:
        raise
    except (ValueError, RecursionError) as exc:
        raise InvalidEvidence("Malformed fixture JSON.") from exc
    if (not isinstance(data, dict) or
        data.keys() != {"schemaVersion", "candidateCommit", "executionOS", "classification", "observations"} or
        type(data["schemaVersion"]) is not int or data["schemaVersion"] != 1 or
        data["candidateCommit"] != candidate or data["executionOS"] != execution_os or
        data["classification"] != "SYNTHETIC_FIXTURE" or not isinstance(data["observations"], list) or
        len(data["observations"]) > len(_ACCEPTANCE_IDS) * len(_FIXTURE_KINDS)):
        raise InvalidEvidence("Fixture source, candidate, OS or envelope is incompatible.")
    records = {row_id: {} for row_id in _ACCEPTANCE_IDS}
    for item in data["observations"]:
        if (not isinstance(item, dict) or item.keys() != {"id", "kind", "status"}
                or not all(isinstance(v, str) for v in item.values())
                or item["id"] not in _ACCEPTANCE_IDS or item["kind"] not in _FIXTURE_KINDS
                or item["status"] not in _FIXTURE_STATUS):
            raise InvalidEvidence("Unknown fixture row or non-allowlisted evidence metadata.")
        row = records[item["id"]]
        if item["kind"] in row:
            raise InvalidEvidence("Duplicate fixture observation cannot override an earlier result.")
        row[item["kind"]] = item["status"]
    return records


def _git(checkout, *argv):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        result = subprocess.run(
            ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-C", str(checkout), *argv], env=env, shell=False,
            check=True, capture_output=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise InvalidEvidence("Could not verify the Git checkout and committed ledger.") from exc
    return result.stdout


def _require_clean_tree(checkout):
    status = _git(checkout,"status","--porcelain=v1","--untracked-files=all","--ignore-submodules=none")
    if status:
        raise InvalidEvidence("Use a clean Git checkout for acceptance evidence.")
    # Porcelain status can hide dirty files set assume-unchanged or skip-worktree.
    markers = _git(checkout,"ls-files","-z","-v","--cached","--").split(b"\0")
    if markers[-1]!=b"" or any(not marker.startswith(b"H ") for marker in markers[:-1]):
        raise InvalidEvidence("The Git index can hide checkout changes; use a separate clean checkout.")


def _pinned_ledger(checkout):
    if _git(checkout, "rev-parse", "--show-prefix").strip():
        raise InvalidEvidence("Use the repository root for acceptance evidence.")
    candidate = _git(checkout, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    if not _SHA.fullmatch(candidate):
        raise InvalidEvidence("The candidate is not a full Git commit.")
    _require_clean_tree(checkout)
    size = _git(checkout, "cat-file", "-s", candidate + ":docs/acceptance.md").strip()
    if not size.isdigit() or int(size) > MAX_LEDGER:
        raise InvalidEvidence("The committed ledger exceeds the supported size.")
    text = _git(checkout, "show", candidate + ":docs/acceptance.md").decode("utf-8")
    current = _git(checkout, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    if current != candidate:
        raise InvalidEvidence("Checkout changed while reading acceptance evidence.")
    _require_clean_tree(checkout)
    return candidate, parse_ledger(text)


def _module_status(rows):
    grouped = {f"M{index:02}":[] for index in range(1,15)}
    for row in rows:
        module, _, _ = row["id"].partition("-")
        if module in grouped:
            grouped[module].append(row)
    return {
        "requiredModules":len(grouped),
        "installedModulesProven":sum(bool(items) and all(item["installedAcceptanceProven"] for item in items)
                                     for items in grouped.values()),
        "modules":[{"id":module,"requiredRows":len(items),
                    "productStatusCount":dict(Counter(item["productStatus"] for item in items)),
                    "rowsWithPassingFixtures":sum(any(evidence["status"]=="PASS" for evidence in item["fixtureEvidence"])
                                                  for item in items),
                    "rowsWithFailingFixtures":sum(any(evidence["status"]=="FAIL" for evidence in item["fixtureEvidence"])
                                                  for item in items)}
                   for module,items in grouped.items()],
    }


def build_report(checkout, *, execution_os, payload=None):
    if not isinstance(execution_os, str) or execution_os not in _OPERATING_SYSTEMS:
        raise InvalidEvidence("Unknown execution OS.")
    candidate, ledger = _pinned_ledger(checkout)
    fixtures = {}
    if payload is not None:
        if len(payload) > MAX_OBSERVATIONS:
            raise InvalidEvidence("Fixture input exceeds the supported size.")
        fixtures = load_fixtures(payload, candidate=candidate, execution_os=execution_os)
    rows = [{
        "id": row_id,
        "candidateCommit": candidate,
        "executionOS": execution_os,
        "productStatus": status,
        "installedAcceptanceProven": False,
        "fixtureEvidence": [
            {"kind": kind, "status": evidence, "classification": "SYNTHETIC_FIXTURE"}
            for kind, evidence in sorted(fixtures.get(row_id, {}).items())
        ],
    } for row_id, status in sorted(ledger.items())]
    report = {
        "schemaVersion": 1,
        "candidateCommit": candidate,
        "executionOS": execution_os,
        "classification": "FIXTURE_ONLY",
        "releaseReady": False,
        "productStatusCount": dict(Counter(ledger.values())),
        "productMatrixSha256": _digest(ledger),
        "syntheticObservationCount": sum(len(r["fixtureEvidence"]) for r in rows),
        "moduleReadiness": _module_status(rows),
        "rows": rows,
    }
    return {"report": report, "sha256": _digest(report)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures-stdin", action="store_true", help="read allowlisted synthetic fixture JSON from stdin")
    opts = parser.parse_args(argv)
    try:
        payload = sys.stdin.buffer.read(MAX_OBSERVATIONS + 1) if opts.fixtures_stdin else None
        result = build_report(CHECKOUT, execution_os=platform.system(), payload=payload)
    except (InvalidEvidence, UnicodeError) as exc:
        # Error details from Git, operating-system paths and input text must
        # never become part of a report.
        message = str(exc) if isinstance(exc, InvalidEvidence) else "The ledger is not UTF-8."
        print(f"acceptance export refused: {message}", file=sys.stderr)
        return 2
    print(_canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
