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
