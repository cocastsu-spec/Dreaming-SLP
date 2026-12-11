from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.evaluation import Trace, TraceBuffer
from dreaming_slp.store import Principal, canonical
from scripts.stage_orca import stage


class TraceEvidenceCliTests(unittest.TestCase):
    candidate = "a" * 40

    def run_cli(self, raw, candidate=None, *, marker_file=None):
        return subprocess.run(
            [sys.executable, "-B", "-m", "scripts.verify_trace_evidence",
             "--candidate", candidate or self.candidate,
             *(["--fixture-marker-file",str(marker_file)] if marker_file is not None else [])],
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

    def test_staged_export_redacts_fixture_account_denial_across_process_boundary(self):
        # The disposable runtime simulates an unauthenticated account. No
        # provider, credential store or native login is contacted.
        code = """
import sys
from pathlib import Path
package = Path(sys.argv[1])
sys.path.insert(0, str(package))
from dreaming_slp import evaluation
from dreaming_slp.accounts import Observation, select
from dreaming_slp.store import Principal, canonical
assert Path(evaluation.__file__).resolve().is_relative_to(package)
marker = "synthetic_auth_marker_for_redaction"
release = select([Observation(marker, "codex", frozenset({"fixture"}), 0, 1, 1,
                              authenticated=False)],
                 provider="codex", model="fixture", now=1, maximum_age=10)
assert release.account is None and release.reasons == ((marker, "AUTH_REQUIRED"),)
buffer = evaluation.TraceBuffer()
viewer = Principal("viewer", frozenset({"trace.read@run/R", "trace.export@run/R",
                                        "artifact.read@run/R"}))
assert not buffer.emit({"rawError": "Bearer " + marker})
assert buffer.emit(evaluation.Trace("R", "T", 1, 1, marker, "account-check", "effect",
                                    "denied", 1, account=marker, artifact=marker))
emitted = []
result = buffer.export(viewer, "R", candidate=sys.argv[2], sink=emitted.append)
assert emitted == [canonical(result).encode("ascii")]
sys.stdout.buffer.write(emitted[0])
"""
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            data = root / "data"
            data.mkdir(mode=0o700)
            stage(root / "plugin",data,Path(sys.executable))
            package = root / "plugin" / "runtime"
            result = subprocess.run(
                [sys.executable,"-I","-B","-X","utf8","-c",code,str(package),self.candidate],
                cwd=data,stdin=subprocess.DEVNULL,capture_output=True,timeout=10,
            )
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(result.stderr,b"")
        self.assertNotIn(b"synthetic_auth_marker_for_redaction",result.stdout)
        self.assertNotIn(b"Bearer",result.stdout)
        decoded = json.loads(result.stdout)
        row, = decoded["report"]["records"]
        self.assertEqual(row["outcome"],"denied")
        self.assertEqual(len({row["account"],row["artifact"],row["correlation"]}),3)
        verified = self.run_cli(result.stdout.decode("ascii"))
        self.assertEqual(verified.returncode,0,verified.stderr)
        self.assertEqual(json.loads(verified.stdout)["records"],1)
        self.assertEqual(json.loads(verified.stdout)["sha256"],decoded["sha256"])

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

    def test_optional_marker_check_does_not_trust_alias_shape_or_json_escaping(self):
        marker = "29c2f52af567e898469a742c"
        clean = self.sample(artifact=True)
        forged = deepcopy(clean)
        forged["report"]["records"][0]["artifact"] = marker
        forged["sha256"] = sha256(canonical(forged["report"]).encode()).hexdigest()
        raw = canonical(forged)
        self.assertEqual(self.run_cli(raw).returncode,0)
        escaped = raw.replace(marker, "".join(f"\\u{ord(char):04x}" for char in marker))
        self.assertNotIn(marker,escaped)
        with TemporaryDirectory() as folder:
            path = Path(folder)/"synthetic-only"
            path.write_bytes(marker.encode("ascii")+b"\r\n")
            self.assertEqual(self.run_cli(canonical(clean),marker_file=path).returncode,0)
            for value in (raw,escaped):
                result = self.run_cli(value,marker_file=path)
                self.assertEqual(result.returncode,1)
                self.assertEqual(result.stdout,"")
                self.assertEqual(result.stderr.strip(),"INVALID_TRACE_EVIDENCE")
            for invalid in (b"too-short",b"a"*129,b"a"*24+b"\n"+b"b"*24):
                path.write_bytes(invalid)
                result = self.run_cli(canonical(clean),marker_file=path)
                self.assertEqual(result.returncode,1)
                self.assertEqual(result.stderr.strip(),"INVALID_TRACE_EVIDENCE")
