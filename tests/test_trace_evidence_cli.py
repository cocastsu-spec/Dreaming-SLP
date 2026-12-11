from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import unittest

from dreaming_slp.evaluation import Trace, TraceBuffer
from dreaming_slp.store import Principal, canonical


class TraceEvidenceCliTests(unittest.TestCase):
    candidate = "a" * 40

    def run_cli(self, raw, candidate=None):
        return subprocess.run(
            [sys.executable, "-B", "-m", "scripts.verify_trace_evidence",
             "--candidate", candidate or self.candidate],
            cwd=Path(__file__).resolve().parents[1], input=raw, capture_output=True,
            encoding="utf-8", timeout=10,
        )

    def sample(self, *, artifact=False):
        buffer = TraceBuffer()
        viewer = Principal("viewer", frozenset(
            {"trace.read@run/R", "trace.export@run/R"} |
            ({"artifact.read@run/R"} if artifact else set())
        ))
        self.assertTrue(buffer.emit(Trace("R", "T", 1, 1, "corr", "op", "review", "failed",
                                         42, artifact="PRIVATE_TRACE_VALUE")))
        return buffer.export(viewer, "R", candidate=self.candidate)

    def test_clean_process_verifies_export_with_or_without_artifact_grant(self):
        for artifact in (False, True):
            envelope = self.sample(artifact=artifact)
            result = self.run_cli(canonical(envelope))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {
                "classification": "TRACE_EVIDENCE_INTEGRITY_ONLY", "candidate": self.candidate,
                "records": 1, "sha256": envelope["sha256"],
            })
            self.assertEqual(result.stderr, "")

    def test_rejects_rehashed_out_of_scope_rows_and_non_redacted_values(self):
        original = self.sample(artifact=True)
        for field, value in (
            ("run", "f" * 24), ("artifact", "PRIVATE_TRACE_VALUE"),
            ("attempt", False), ("kind", "private-kind"), ("account", "PRIVATE_TRACE_VALUE"),
            ("usage_tokens", 5), ("mode", "logical"), ("payload", "PRIVATE_TRACE_VALUE"),
        ):
            with self.subTest(field=field):
                tampered = deepcopy(original)
                tampered["report"]["records"][0][field] = value
                tampered["sha256"] = sha256(canonical(tampered["report"]).encode()).hexdigest()
                result = self.run_cli(canonical(tampered))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr.strip(), "INVALID_TRACE_EVIDENCE")

    def test_rejects_wrong_candidate_checksum_duplicate_keys_and_oversize(self):
        envelope = self.sample()
        raw = canonical(envelope)
        corrupt = dict(envelope, sha256="0" * 64)
        for value, candidate in ((raw, "b" * 40), (canonical(corrupt), None),
                                 ('{"report":{},' + raw[1:], None),
                                 (" " * (8 * 1024 * 1024 + 1), None)):
            with self.subTest(length=len(value), candidate=candidate):
                result = self.run_cli(value, candidate)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr.strip(), "INVALID_TRACE_EVIDENCE")
