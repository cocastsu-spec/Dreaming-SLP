"""Run all checked-in Node fixtures from one root and emit a sanitized staging receipt."""

import argparse
import json
from pathlib import Path
import subprocess

from .record_fixture_evidence import node_pass_count

ROOT = Path(__file__).resolve().parents[1]


def run(node, *, root=ROOT, timeout=180):
    if type(timeout) is not int or not 1 <= timeout <= 900:
        raise ValueError("NODE_TIMEOUT_INVALID")
    directory = root / "tests-js"
    paths = sorted(directory.glob("*.test.mjs"))
    report = {"testFiles": len(paths), "passedTests": 0, "status": "NOT_RUN", "exitCode": None}
    if not paths or directory.is_symlink() or any(p.is_symlink() or not p.is_file() for p in paths):
        return report
    try:
        outcome = subprocess.run(
            [node, "--test", "--test-reporter=tap", *(str(p.relative_to(root)) for p in paths)],
            cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, text=True,
            encoding="utf-8", errors="replace", shell=False,
        )
    except subprocess.TimeoutExpired:
        report.update(status="BLOCKED", reason="NODE_TIMEOUT")
        return report
    except OSError:
        report.update(status="BLOCKED", reason="NODE_UNAVAILABLE")
        return report
    report["exitCode"] = outcome.returncode
    if outcome.returncode != 0:
        report["status"] = "FAIL"
        return report
    passed = node_pass_count(outcome.stdout)
    if passed is not None:
        report.update(status="PASS", passedTests=passed)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", default="node")
    parser.add_argument("--timeout", type=int, default=180, metavar="SECONDS")
    args = parser.parse_args()
    if not 1 <= args.timeout <= 900:
        parser.error("--timeout must be between 1 and 900 seconds")
    receipt = run(args.node, timeout=args.timeout)
    print(json.dumps(receipt, sort_keys=True))
    return int(receipt["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
