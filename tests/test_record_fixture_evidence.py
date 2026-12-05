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
