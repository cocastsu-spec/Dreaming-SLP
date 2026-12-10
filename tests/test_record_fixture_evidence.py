import subprocess
from types import SimpleNamespace
from unittest import TestCase, mock

from scripts import export_acceptance
from scripts import record_fixture_evidence as fixture


class FixtureEvidenceTests(TestCase):
    def test_mapping_is_bounded_and_never_duplicates_same_class(self):
        seen=set()
        for kind, mapping in (("DOMAIN",fixture.DOMAIN),("WORKER_CONTRACT",fixture.WORKER)):
            for ids in mapping.values():
                for ident in ids:
                    self.assertIn(ident,export_acceptance._ACCEPTANCE_IDS)
                    self.assertNotIn((ident,kind),seen)
                    seen.add((ident,kind))

        exact = [(row,"DOMAIN") for row,_ in fixture.RUNBOX_DOMAIN]
        exact.extend((row,kind) for row,kind,_,_ in fixture.EXACT_FIXTURES)
        for row,kind in exact:
            self.assertIn(row,export_acceptance._ACCEPTANCE_IDS)
            self.assertIn(kind,export_acceptance._FIXTURE_KINDS)
            self.assertNotIn((row,kind),seen)
            seen.add((row,kind))

    def test_e02_uses_independent_git_reviewer_not_failover_fixture(self):
        self.assertEqual([filename for filename,ids in fixture.DOMAIN.items() if "E02" in ids],
                         ["test_git_review_revision.py"])

    def test_e07_reports_specific_process_loss_separately_from_generic_recovery(self):
        method = ("test_browser_form_permits.BrowserFormPermitTests."
                  "test_process_death_after_target_commit_then_run_stop_does_not_replay")
        def observe(argv, is_python, **options):
            if method in argv:
                self.assertTrue(is_python)
                self.assertIn("test_browser_form_permits.py", argv)
                self.assertEqual(options, {"expected_count":1})
                return "FAIL"
            return "PASS"
        with (mock.patch.object(fixture,"_pinned_ledger",return_value=("fixture",None)),
              mock.patch.object(fixture,"_run",side_effect=observe)):
            report = fixture.build()
        self.assertEqual(report["classification"],"SYNTHETIC_FIXTURE")
        self.assertEqual({item["kind"]:item["status"] for item in report["observations"]
                          if item["id"]=="E07"}, {"DOMAIN":"PASS","NEGATIVE_CONTROL":"FAIL"})

    def test_runbox_outcomes_are_recorded_independently(self):
        results = ["PASS","NOT_RUN","FAIL","PASS","BLOCKED"]
        with mock.patch.object(fixture,"_run",side_effect=results) as run:
            observed=fixture._runbox_observations()
        self.assertEqual([item["id"] for item in observed],[f"M05-T{i:02}" for i in range(1,6)])
        self.assertEqual([item["status"] for item in observed],results)
        for call, (_, method) in zip(run.call_args_list,fixture.RUNBOX_DOMAIN,strict=True):
            self.assertEqual(call.args[0][-4:],
                             ["test_runbox.py","-k","test_runbox.RunboxTests."+method,"-q"])
            self.assertEqual(call.kwargs,{"expected_count":1})

    def test_one_selected_fixture_cannot_pass_on_zero_multiple_or_incomplete_results(self):
        samples = (("Ran 2 tests in 0.1s\nOK","NOT_RUN"),
                   ("Ran 1 test in 0.1s","NOT_RUN"),
                   ("Ran 1 test in 0.1s\nOK (skipped=1)","NOT_RUN"),
                   ("Ran 1 test in 0.1s\nOK\nRan 1 test in 0.2s\nOK","NOT_RUN"),
                   ("Ran 1 test in 0.1s\nOK","PASS"))
        for stderr, status in samples:
            with self.subTest(stderr=stderr), mock.patch.object(fixture.subprocess,"run",return_value=SimpleNamespace(
                returncode=0,stdout="",stderr=stderr
            )):
                self.assertEqual(fixture._run(["synthetic"],True,expected_count=1),status)

    def test_no_work_and_skips_are_never_counted_as_pass(self):
        for output,wanted in [("Ran 0 tests","NOT_RUN"),("Ran 4 tests\nOK (skipped=1)","NOT_RUN"),("Ran 2 tests\nOK","PASS")]:
            with mock.patch.object(fixture.subprocess,"run",return_value=SimpleNamespace(
                returncode=0,stdout=output,stderr=""
            )):
                self.assertEqual(fixture._run(["synthetic"],True),wanted)

    def test_failure_uses_only_generic_status(self):
        with mock.patch.object(fixture.subprocess,"run",return_value=SimpleNamespace(
            returncode=1,stdout="secret fixture",stderr=""
        )):
            self.assertEqual(fixture._run(["synthetic"],True),"FAIL")

    def test_node_requires_complete_unskipped_footer(self):
        def footer(passed, skipped, todo):
            return f"# tests 2\n# suites 0\n# pass {passed}\n# fail 0\n# cancelled 0\n# skipped {skipped}\n# todo {todo}\n# duration_ms 1\n"
        for output, status in ((footer(2,0,0),"PASS"),(footer(1,1,0),"NOT_RUN"),
                               (footer(1,0,1),"NOT_RUN"),("# tests 2\n","NOT_RUN"),
                               (footer(2,0,0)+footer(2,0,0),"NOT_RUN")):
            with self.subTest(status=status, output=output), mock.patch.object(fixture.subprocess, "run",
                 return_value=SimpleNamespace(returncode=0, stdout=output, stderr="")):
                self.assertEqual(fixture._run(["synthetic"], False), status)

    def test_only_the_full_orca_contract_has_a_longer_bounded_budget(self):
        with (mock.patch.object(fixture, "_pinned_ledger", return_value=("fixture", None)),
              mock.patch.object(fixture, "_run", return_value="PASS") as run):
            receipt = fixture.build()
        calls = {call.args[0][-1]:call.kwargs.get("timeout", fixture._DEFAULT_TIMEOUT)
                 for call in run.call_args_list if call.args[0][0] == "node"}
        self.assertEqual(calls, {"tests-js/orca.test.mjs":180, "tests-js/activity.test.mjs":30,
                                 "tests-js/paseo-native.test.mjs":30, "tests-js/packaged-worker.test.mjs":30})
        self.assertEqual(receipt["classification"],"SYNTHETIC_FIXTURE")

    def test_timed_out_orca_slice_is_still_blocked_even_with_a_pass_footer(self):
        err = subprocess.TimeoutExpired("node", 180, output=b"# tests 1\n# pass 1")
        with mock.patch.object(fixture.subprocess, "run", side_effect=err) as run:
            self.assertEqual(fixture._run(["node", "fixture"], False, timeout=180), "BLOCKED")
        self.assertEqual(run.call_args.kwargs["timeout"], 180)
