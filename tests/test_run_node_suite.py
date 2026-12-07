from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from scripts import run_node_suite

TAP = "# tests 2\n# pass 2\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n"


class NodeSuiteTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="dslp suite tiếng Việt ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.directory = self.root / "tests-js"
        self.directory.mkdir()

    def fixtures(self, *names):
        for name in names:
            (self.directory / name).touch()

    def test_discovers_all_fixture_files_without_shell_expansion(self):
        names = ("fresh fixture.test.mjs", "orca.test.mjs")
        self.fixtures(*names, "not-a-test.mjs")
        with mock.patch.object(run_node_suite.subprocess, "run", return_value=
                               subprocess.CompletedProcess([], 0, TAP, "")) as launch:
            report = run_node_suite.run("node", root=self.root)
        args, kwargs = launch.call_args
        self.assertEqual(args[0], ["node", "--test", "--test-reporter=tap",
                                   *(str(Path("tests-js") / name) for name in names)])
        self.assertIs(kwargs["shell"], False)
        self.assertEqual(kwargs["cwd"], self.root)
        self.assertEqual(report, {"testFiles": 2, "passedTests": 2, "status": "PASS", "exitCode": 0})

    def test_empty_or_partial_suite_cannot_pass(self):
        with mock.patch.object(run_node_suite.subprocess, "run") as launch:
            self.assertEqual(run_node_suite.run("node", root=self.root)["status"], "NOT_RUN")
        launch.assert_not_called()
        self.fixtures("new.test.mjs")
        partial = TAP.replace("# pass 2", "# pass 1").replace("# skipped 0", "# skipped 1")
        with mock.patch.object(run_node_suite.subprocess, "run", return_value=
                               subprocess.CompletedProcess([], 0, partial, "private stderr")):
            report = run_node_suite.run("node", root=self.root)
        self.assertEqual(report, {"testFiles": 1, "passedTests": 0, "status": "NOT_RUN", "exitCode": 0})
        self.assertNotIn("private", str(report))

    def test_runtime_failure_does_not_look_like_missing_tests(self):
        self.fixtures("orca.test.mjs")
        for result, expected in ((subprocess.CompletedProcess([], 1, TAP, ""), "FAIL"),
                                 (FileNotFoundError("node"), "BLOCKED")):
            kw = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
            with mock.patch.object(run_node_suite.subprocess, "run", **kw):
                self.assertEqual(run_node_suite.run("node", root=self.root)["status"], expected)

    def test_bounded_timeout_is_distinct_from_launch_failure_and_leaks_no_output(self):
        self.fixtures("orca.test.mjs")
        for failure, reason in ((subprocess.TimeoutExpired(["private binary"], 600, "private logs"),"NODE_TIMEOUT"),
                                (OSError("private path"),"NODE_UNAVAILABLE")):
            with mock.patch.object(run_node_suite.subprocess,"run",side_effect=failure) as launch:
                report = run_node_suite.run("node",root=self.root,timeout=600)
            self.assertEqual(launch.call_args.kwargs["timeout"],600)
            self.assertEqual(report,{"testFiles":1,"passedTests":0,"status":"BLOCKED",
                                     "exitCode":None,"reason":reason})
        for unsafe in (0, 901, True, 1.5):
            with mock.patch.object(run_node_suite.subprocess,"run") as launch:
                with self.assertRaisesRegex(ValueError,"^NODE_TIMEOUT_INVALID$"):
                    run_node_suite.run("node",root=self.root,timeout=unsafe)
                launch.assert_not_called()
