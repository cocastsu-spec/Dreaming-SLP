"""Check a sanitized M14 trace export without loading a runtime, store or plugin."""
import argparse
from dataclasses import fields
from hashlib import sha256
import hmac
import json
from pathlib import Path
import re
import sys

from dreaming_slp.evaluation import Trace
from dreaming_slp.store import canonical


_MAX_BYTES = 8 * 1024 * 1024
_MAX_RECORDS = 16384  # Maximum capacity of the version 1 producer.
_COMMIT = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_ALIAS = re.compile(r"[a-f0-9]{24}\Z")
_FIXTURE_MARKER = re.compile(rb"[A-Za-z0-9_-]{24,128}")
_TRACE_FIELDS = {field.name for field in fields(Trace)}
_REQUIRED = _TRACE_FIELDS - {"artifact"}


def matches(pattern, value):
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def verify(envelope, candidate):
    """Integrity and shape only; this does not authenticate any observation."""
    if (type(envelope) is not dict or set(envelope) != {"report", "sha256"} or
            not matches(_COMMIT, candidate) or not matches(_DIGEST, envelope["sha256"])):
        raise ValueError
    report = envelope["report"]
    if (type(report) is not dict or set(report) != {"evidenceVersion", "candidate", "run", "records", "completeness"}
            or type(report["evidenceVersion"]) is not int or report["evidenceVersion"] != 1
            or report["candidate"] != candidate or report["completeness"] != "partial_buffer"
            or not matches(_ALIAS, report["run"]) or type(report["records"]) is not list
            or len(report["records"]) > _MAX_RECORDS):
        raise ValueError
    for row in report["records"]:
        if (type(row) is not dict or set(row) not in (_REQUIRED, _TRACE_FIELDS) or row["run"] != report["run"]
                or not all(matches(_ALIAS, row[key]) for key in ("task", "correlation", "operation"))
                or not all(row.get(key) is None or matches(_ALIAS, row[key]) for key in ("account", "artifact"))
                or not Trace(**row).valid()):
            raise ValueError
    observed = sha256(canonical(report).encode("utf-8")).hexdigest()
    if not hmac.compare_digest(observed, envelope["sha256"]):
        raise ValueError
    return {"classification": "TRACE_EVIDENCE_INTEGRITY_ONLY", "candidate": candidate,
            "records": len(report["records"]), "sha256": observed}


def assert_marker_absent(verified_envelope, raw, marker_file):
    """Optional independent synthetic-marker check; no marker is reported."""
    if not marker_file.is_file():
        raise ValueError
    with marker_file.open("rb") as handle:
        marker = handle.read(131).removesuffix(b"\n").removesuffix(b"\r")
    if not _FIXTURE_MARKER.fullmatch(marker):
        raise ValueError
    # The parsed/canonical pass also catches JSON-escaped spellings.
    if marker in raw or marker in canonical(verified_envelope).encode("ascii"):
        raise ValueError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True, help="Expected full commit from the evidence handoff.")
    parser.add_argument("--fixture-marker-file", type=Path,
                        help="One synthetic marker only; never supply a real credential.")
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError
        envelope = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
        result = verify(envelope, args.candidate)
        if args.fixture_marker_file is not None:
            assert_marker_absent(envelope,raw,args.fixture_marker_file)
    except (OSError, ValueError, RecursionError):
        print("INVALID_TRACE_EVIDENCE", file=sys.stderr)
        return 1
    print(canonical(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
