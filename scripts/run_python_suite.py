"""Run all Python fixtures and emit a bounded receipt without raw test output."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPException, RemoteDisconnected
import io
import json
from pathlib import Path
import re
import sqlite3
import unittest


_TEST_ID = re.compile(r"(test_[A-Za-z0-9_]+)\.[A-Za-z_][A-Za-z0-9_]*\.test_[A-Za-z0-9_]+")


def fixture_id(test, modules):
    # Subtest IDs can include arbitrary parameters.
    identity = getattr(test, "test_case", test).id()
    match = _TEST_ID.fullmatch(identity) if isinstance(identity, str) and len(identity) <= 160 else None
    return identity if match and match[1] in modules else None


def error_category(error):
    # Use fixed labels, never exception text, attributes, or class names.
    for cls, label in ((RemoteDisconnected, "HTTP_DISCONNECTED"),
                       (ConnectionResetError, "CONNECTION_RESET"), (TimeoutError, "TIMEOUT"),
                       (HTTPException, "HTTP_ERROR"), (sqlite3.Error, "SQLITE_ERROR"),
                       (OSError, "OS_ERROR"), (ValueError, "VALUE_ERROR")):
        if isinstance(error, cls):
            return label
    return "OTHER"


def summarize(result, modules, *, categories=None):
    failures = []
    seen = set()
    for kind, records in (("FAIL", result.failures), ("ERROR", result.errors)):
        for test, _ in records:
            identity = fixture_id(test, modules)
            if identity and identity not in seen and len(failures) < 5:
                entry = {"test": identity, "kind": kind}
                if kind == "ERROR" and categories is not None and id(test) in categories:
                    entry["category"] = categories[id(test)]
                failures.append(entry)
                seen.add(identity)
    passed = (result.wasSuccessful() and not result.expectedFailures and
              result.testsRun > len(result.skipped))
    return {"status": "PASS" if passed else "FAIL", "tests": result.testsRun,
            "skipped": len(result.skipped), "failureCount": len(result.failures),
            "errorCount": len(result.errors), "failedTests": failures}


def run(root=Path("tests"), *, progress=None):
    modules = {p.stem for p in root.glob("test_*.py")}

    categories = {}

    class ObservedResult(unittest.TextTestResult):
        def addError(self, test, err):
            categories[id(test)] = error_category(err[1])
            super().addError(test, err)

        def addSubTest(self, test, subtest, err):
            if err is not None and not issubclass(err[0], test.failureException):
                categories[id(subtest)] = error_category(err[1])
            super().addSubTest(test, subtest, err)

        def startTest(self, test):
            if progress is not None:
                progress(fixture_id(test, modules))
            super().startTest(test)

    # Never print a traceback, runtime path, subtest parameter or child output.
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        suites = unittest.TestLoader().discover(str(root))
        result = unittest.TextTestRunner(stream=io.StringIO(), buffer=True,
                                         resultclass=ObservedResult).run(suites)
    return summarize(result, modules, categories=categories)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    def save(receipt):
        raw = json.dumps(receipt, separators=(",", ":"), ensure_ascii=True)
        if args.output is None:
            if receipt["status"] != "RUNNING":
                print(raw)
        else:
            args.output.write_text(raw, encoding="ascii")

    last = None

    def started(identity):
        nonlocal last
        last = identity
        save({"status": "RUNNING", "lastStarted": identity})

    try:
        if args.output is not None:
            started(None)
        receipt = run(progress=started if args.output is not None else None)
    except (Exception, KeyboardInterrupt) as exc:
        categories = {OSError: "OS_ERROR", ValueError: "VALUE_ERROR", TypeError: "TYPE_ERROR",
                      RuntimeError: "RUNTIME_ERROR", ImportError: "IMPORT_ERROR",
                      SystemError: "SYSTEM_ERROR", KeyboardInterrupt: "INTERRUPTED"}
        receipt = {"status": "ABORTED", "lastStarted": last,
                   "reason": next((v for k, v in categories.items() if isinstance(exc, k)), "OTHER")}
    save(receipt)
    return 0 if receipt["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
