import io
import json
import unittest

from scripts.run_python_suite import summarize


class PythonSuiteReceiptTests(unittest.TestCase):
    def test_only_known_fixture_identity_survives_subtest_failure(self):
        class Sample(unittest.TestCase):
            def test_error(self):
                with self.subTest(private="secret-marker"):
                    raise ValueError("private-exception")
        Sample.__module__ = "test_fixture"
        Sample.__qualname__ = "Sample"
        result = unittest.TextTestRunner(stream=io.StringIO()).run(Sample("test_error"))
        receipt = summarize(result, {"test_fixture"})
        self.assertEqual(receipt, {"status": "FAIL", "tests": 1, "skipped": 0,
                                  "failureCount": 0, "errorCount": 1,
                                  "failedTests": [{"test": "test_fixture.Sample.test_error", "kind": "ERROR"}]})
        self.assertEqual(summarize(result, set())["failedTests"], [])
        self.assertNotIn("private", json.dumps(receipt))

    def test_empty_or_all_skipped_suite_is_not_success(self):
        result = unittest.TestResult()
        self.assertEqual(summarize(result, set())["status"], "FAIL")
        result.testsRun = 1
        result.skipped.append((object(), "private-skip-reason"))
        receipt = summarize(result, set())
        self.assertEqual((receipt["status"], receipt["skipped"]), ("FAIL", 1))
        self.assertNotIn("private", json.dumps(receipt))
