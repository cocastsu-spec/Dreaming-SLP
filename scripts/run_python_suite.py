"""Run all Python fixtures and emit a bounded receipt without raw test output."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import re
import unittest


_TEST_ID = re.compile(r"(test_[A-Za-z0-9_]+)\.[A-Za-z_][A-Za-z0-9_]*\.test_[A-Za-z0-9_]+")


def summarize(result, modules):
    failures = []
    seen = set()
    for kind, records in (("FAIL", result.failures), ("ERROR", result.errors)):
        for test, _ in records:
            # A failing subtest can contain arbitrary parameters in its ID.
            test = getattr(test, "test_case", test)
            identity = test.id()
            match = _TEST_ID.fullmatch(identity) if len(identity) <= 160 else None
            if match and match[1] in modules and identity not in seen and len(failures) < 5:
                failures.append({"test": identity, "kind": kind})
                seen.add(identity)
    passed = (result.wasSuccessful() and not result.expectedFailures and
              result.testsRun > len(result.skipped))
    return {"status": "PASS" if passed else "FAIL", "tests": result.testsRun,
            "skipped": len(result.skipped), "failureCount": len(result.failures),
            "errorCount": len(result.errors), "failedTests": failures}


def run(root=Path("tests")):
    # Never print a traceback, runtime path, subtest parameter or child output.
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        suites = unittest.TestLoader().discover(str(root))
        result = unittest.TextTestRunner(stream=io.StringIO(), buffer=True).run(suites)
    modules = {p.stem for p in root.glob("test_*.py")}
    return summarize(result, modules)


if __name__ == "__main__":
    receipt = run()
    print(json.dumps(receipt, separators=(",", ":"), ensure_ascii=True))
    raise SystemExit(0 if receipt["status"] == "PASS" else 1)
