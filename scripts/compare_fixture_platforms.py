"""Compare same-candidate Linux and Windows fixture exports without certifying installation."""
import json
from pathlib import Path
import sys

if __package__:
    from .export_acceptance import (CHECKOUT, InvalidEvidence, _canonical, _digest,
                                    _no_duplicate_keys, build_report)
else:
    from export_acceptance import (CHECKOUT, InvalidEvidence, _canonical, _digest,
                                   _no_duplicate_keys, build_report)

_MAX = 1024 * 1024
_HOSTS = ("Linux", "Windows")
_BAD_PACKET = "Expected one or two complete fixture exports for Linux and Windows."


def _verified(checkout: Path, entry):
    if not isinstance(entry,dict) or set(entry) != {"report","sha256"} or not isinstance(entry["report"],dict):
        raise InvalidEvidence(_BAD_PACKET)
    report = entry["report"]
    host = report.get("executionOS")
    if host not in _HOSTS or not isinstance(report.get("rows"),list) or len(report["rows"]) != 89:
        raise InvalidEvidence(_BAD_PACKET)
    observations = []
    for row in report["rows"]:
        if not isinstance(row,dict) or not isinstance(row.get("fixtureEvidence"),list):
            raise InvalidEvidence(_BAD_PACKET)
        for fixture in row["fixtureEvidence"]:
            if not isinstance(fixture,dict):
                raise InvalidEvidence(_BAD_PACKET)
            observations.append({"id":row.get("id"),"kind":fixture.get("kind"),"status":fixture.get("status")})
    claimed = {"schemaVersion":1,"candidateCommit":report.get("candidateCommit"),"executionOS":host,
               "classification":"SYNTHETIC_FIXTURE","observations":observations}
    # Reconstruct all rows, totals and evidence classes from the pinned Git
    # ledger and only the allowlisted observations. A digest alone isn't trust.
    expected = build_report(checkout,execution_os=host,payload=_canonical(claimed).encode("ascii"))
    if _canonical(entry) != _canonical(expected):
        raise InvalidEvidence("Fixture export does not match its candidate, schema, or derived summaries.")
    return host, expected


def compare(checkout: Path, entries):
    if not isinstance(entries,list) or not 1 <= len(entries) <= 2:
        raise InvalidEvidence(_BAD_PACKET)
    verified = {}
    for entry in entries:
        host, report = _verified(checkout,entry)
        if host in verified:
            raise InvalidEvidence("Fixture exports repeat the same OS.")
        verified[host] = report
    pinned = {(entry["report"]["candidateCommit"],entry["report"]["productMatrixSha256"])
              for entry in verified.values()}
    if len(pinned) != 1:
        raise InvalidEvidence("Candidate or committed acceptance matrix differs between exports.")
    candidate, matrix = next(iter(pinned))
    by_host = {host:{(row["id"],fixture["kind"]):fixture["status"] for row in entry["report"]["rows"]
                    for fixture in row["fixtureEvidence"]} for host,entry in verified.items()}
    linux, windows = (by_host.get(host,{}) for host in _HOSTS)
    comparison = []
    for row, kind in sorted(linux.keys() | windows.keys()):
        left, right = linux.get((row,kind)), windows.get((row,kind))
        if left is None or right is None:
            result = "MISSING_OBSERVATION"
        elif left != right:
            result = "DIFFERENT"
        elif left == "PASS":
            result = "MATCHED_FIXTURE_PASS"
        else:
            result = "MATCHED_WITHOUT_PASS"
        comparison.append({"id":row,"kind":kind,"linux":left,"windows":right,"comparison":result})
    view = {"schemaVersion":1,"candidateCommit":candidate,"productMatrixSha256":matrix,
            "classification":"FIXTURE_COMPARISON_ONLY","hostAuthenticity":"NOT_ASSESSED",
            "presentOS":[host for host in _HOSTS if host in verified],
            "missingOS":[host for host in _HOSTS if host not in verified],
            "inputSha256":{host:entry["sha256"] for host,entry in verified.items()},
            "comparison":comparison,"installedModulesProven":0,"releaseReady":False}
    return {"report":view,"sha256":_digest(view)}


def main():
    try:
        data = sys.stdin.buffer.read(_MAX + 1)
        if not data or len(data) > _MAX:
            raise InvalidEvidence(_BAD_PACKET)
        def invalid_number(_):
            raise InvalidEvidence(_BAD_PACKET)
        entries = json.loads(data.decode("utf-8"),object_pairs_hook=_no_duplicate_keys,parse_constant=invalid_number)
        result = compare(CHECKOUT,entries)
    except InvalidEvidence as exc:
        print("fixture comparison refused: " + str(exc),file=sys.stderr)
        return 2
    except (ValueError, RecursionError):
        print("fixture comparison refused: malformed input.",file=sys.stderr)
        return 2
    print(_canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
