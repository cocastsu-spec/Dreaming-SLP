"""Compare two path-free Windows staging receipts, not installed-product evidence."""
import argparse
import json
from pathlib import Path
import re

from .export_acceptance import _no_duplicate_keys

_SHA = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_MAX = 8192


def _receipt(row, candidate, path_mode, offline_pins):
    constants = {"schemaVersion":2, "candidate":candidate, "platform":"Windows",
                 "classification":"STAGING_ONLY", "outcome":"STAGING_TESTS_PASS",
                 "nativeGui":"NOT_RUN", "provider":"NOT_RUN", "cleanOrcaInstall":"NOT_RUN",
                 "sourceArchiveGitBlobs":"MATCHED", "extractedGitBlobs":"MATCHED",
                 "stageCleanup":"REMOVED", "scratchRootMode":path_mode,
                 "pythonExitCode":0, "nodeExitCode":0}
    counts = ("sourceArchiveFiles","pythonTests","pythonTestsSkipped","nodeTestFiles","nodeTests")
    leaf_flags = ("scratchRootLeafHasSpace","scratchRootLeafHasNonAscii")
    if (not isinstance(row,dict) or set(row) != set(constants) | set(counts) | set(leaf_flags) | {"evidence","package"}
            or any(type(row[k]) is not type(v) or row[k] != v for k,v in constants.items())
            or any(type(row[k]) is not int or not 0 <= row[k] <= 1_000_000 for k in counts)
            or row["sourceArchiveFiles"] < 2 or row["pythonTests"] <= row["pythonTestsSkipped"]
            or not 1 <= row["nodeTestFiles"] <= row["nodeTests"]):
        raise ValueError("STAGE_RECEIPT_INVALID")
    if (any(type(row[k]) is not bool for k in leaf_flags) or
            (path_mode == "EXPLICIT" and not all(row[k] for k in leaf_flags))):
        raise ValueError("STAGE_PATH_FEATURES_INVALID")
    expected = dict.fromkeys(("cleanSource","sourceArchive","extractedSource","packageStage",
                              "manifestAndFiles","packagedBridge","pythonSuite","nodeSuite"),"PASS")
    if row["evidence"] != {**expected,"orcaOfflineValidate":"PASS" if offline_pins else "NOT_RUN"}:
        raise ValueError("STAGE_EVIDENCE_INVALID")
    package = row["package"]
    hashes = ("packageInventorySha256","orcaManifestSha256")
    pin_fields = set(offline_pins) if offline_pins else set()
    if (not isinstance(package,dict) or set(package) != {*hashes,"orcaPluginVersion","verifiedFileCount",*pin_fields}
            or any(not isinstance(package[k],str) or not _SHA.fullmatch(package[k]) for k in hashes)
            or not isinstance(package["orcaPluginVersion"],str)
            or not re.fullmatch(r"[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}",package["orcaPluginVersion"])
            or type(package["verifiedFileCount"]) is not int
            or not 1 <= package["verifiedFileCount"] <= row["sourceArchiveFiles"]):
        raise ValueError("STAGE_PACKAGE_INVALID")
    if offline_pins and any(package[key] != value for key,value in offline_pins.items()):
        raise ValueError("STAGE_OFFLINE_PIN_MISMATCH")
    return {**{k:row[k] for k in counts},"package":package}


def compare(default, unicode, candidate, *, expected_orca_sha=None, expected_stage_sha=None):
    if not isinstance(candidate,str) or not _COMMIT.fullmatch(candidate):
        raise ValueError("STAGE_CANDIDATE_INVALID")
    pins = None
    if expected_orca_sha is not None or expected_stage_sha is not None:
        if not all(isinstance(value,str) and _SHA.fullmatch(value)
                   for value in (expected_orca_sha,expected_stage_sha)):
            raise ValueError("STAGE_OFFLINE_PINS_REQUIRED")
        pins = {"orcaCliSha256":expected_orca_sha,"canonicalStageSha256":expected_stage_sha}
    a, b = _receipt(default,candidate,"DEFAULT",pins), _receipt(unicode,candidate,"EXPLICIT",pins)
    if a != b:
        raise ValueError("STAGE_PATH_PARITY_MISMATCH")
    return {"schemaVersion":2,"classification":"WINDOWS_STAGING_PATH_COMPARISON_ONLY","candidate":candidate,
            "scratchRootModes":["DEFAULT","EXPLICIT"],"explicitRootLeafHasSpace":True,
            "explicitRootLeafHasNonAscii":True,"hostAuthenticity":"NOT_ASSESSED",
            "samePackageAndTestCounts":True,**a,**({"orcaOfflineValidate":"PASS"} if pins else {}),
            "nativeGui":"NOT_RUN","provider":"NOT_RUN","cleanOrcaInstall":"NOT_RUN"}


def _load(path):
    with path.open("rb") as handle:
        raw = handle.read(_MAX + 1)
    if not raw or len(raw) > _MAX:
        raise ValueError("STAGE_INPUT_INVALID")
    return json.loads(raw.decode("utf-8-sig"),object_pairs_hook=_no_duplicate_keys)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--default",required=True,type=Path)
    parser.add_argument("--unicode",required=True,type=Path)
    parser.add_argument("--candidate",required=True)
    parser.add_argument("--expected-orca-sha",help="trusted SHA-256 for both offline Orca executable receipts")
    parser.add_argument("--expected-stage-sha",help="independently observed canonical stage SHA-256")
    args = parser.parse_args()
    try:
        result = compare(_load(args.default),_load(args.unicode),args.candidate,
                         expected_orca_sha=args.expected_orca_sha,expected_stage_sha=args.expected_stage_sha)
    except (ValueError,OSError,RecursionError):
        print(json.dumps({"status":"FAIL","reason":"WINDOWS_STAGE_COMPARISON_REJECTED"}))
        return 2
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
