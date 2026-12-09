from dataclasses import replace
import json
import unittest
from unittest.mock import Mock

from dreaming_slp.native_probe import Probe
from scripts.probe_codex_thread_metadata import inspect


class NativeThreadMetadataReceiptTests(unittest.TestCase):
    valid = Probe("initialized", "verified", observed_version="0.173.0", version_pin="matched",
                  executable_pin="matched", isolated_profile="empty_verified", ephemeral_readback="verified")

    def run_probe(self, evidence):
        probe = Mock(return_value=evidence)
        result = inspect("fixture.exe", version="0.173.0", digest="a"*64, probe=probe)
        probe.assert_called_once_with("fixture.exe", expected_version="0.173.0", expected_sha="a"*64,
                                      thread_readback=True)
        for key, expected in (("providerAuth", "NOT_TESTED"), ("providerTurn", "NOT_RUN"),
                              ("persistentSessionResume", "NOT_RUN"), ("installedAcceptance", "NOT_RUN")):
            self.assertEqual(result[key], expected)
        return result

    def test_complete_observation_confined_to_ephemeral_metadata(self):
        self.assertEqual(self.run_probe(self.valid)["classification"], "NATIVE_EPHEMERAL_METADATA_ONLY")

    def test_rejects_partial_runtime_or_pin_evidence_and_never_exports_private_data(self):
        for invalid in (
            {"observed_version":"0.172.0"}, {"executable_pin":"mismatch"}, {"isolated_profile":"account_unconfirmed"},
            {"ephemeral_start":"sandbox_unavailable"}, {"ephemeral_readback":"not_tested"},
            {"provider_auth":"unexpected"}, {"native_turn":"unexpected"},
            {"transport":"private-id", "model_catalog":[{"private-id":"private-chat"}]},
        ):
            with self.subTest(invalid=invalid):
                report = self.run_probe(replace(self.valid, **invalid))
                self.assertEqual(report["classification"], "NATIVE_METADATA_UNCONFIRMED")
                self.assertNotIn("private", json.dumps(report))
