from hashlib import sha256
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts.compare_fixture_platforms import compare
from scripts.export_acceptance import InvalidEvidence, _digest, build_report


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "export_acceptance.py"
LEDGER = ROOT / "docs" / "acceptance.md"


@unittest.skipUnless(shutil.which("git"), "Git is required to prove exact candidate")
class ExportAcceptanceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.worktree = Path(directory.name)
        (self.worktree / "docs").mkdir()
        (self.worktree / "scripts").mkdir()
        shutil.copyfile(SCRIPT, self.worktree / "scripts" / SCRIPT.name)
        self.ledger = self.worktree / "docs" / LEDGER.name
        source = LEDGER.read_text(encoding="utf-8").replace(
            "No product-level evidence yet", "/private/USER_PATH sk-placeholder-secret")
        self.ledger.write_text(source, encoding="utf-8")
        self.git("init", "-q")
        self.commit()
        self.host = platform.system()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.worktree), *args],
                                       stderr=subprocess.DEVNULL, text=True).strip()

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "evidence fixture")
        self.candidate = self.git("rev-parse", "HEAD")

    def fixture(self, observations, **overrides):
        return {"schemaVersion": 1, "candidateCommit": self.candidate, "executionOS": self.host,
                "classification": "SYNTHETIC_FIXTURE", "observations": observations, **overrides}

    def run_cli(self, payload=None):
        args = [sys.executable, str(self.worktree / "scripts" / SCRIPT.name)]
        if payload is not None:
            args.append("--fixtures-stdin")
            if not isinstance(payload, bytes):
                payload = json.dumps(payload).encode()
        return subprocess.run(args, input=payload, capture_output=True, timeout=10)

    def rows(self, result):
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        exported = json.loads(result.stdout)
        report = exported["report"]
        canonical = json.dumps(report, sort_keys=True, separators=(",", ":")).encode("ascii")
        self.assertEqual(exported["sha256"], sha256(canonical).hexdigest())
        self.assertFalse(report["releaseReady"])
        self.assertEqual(report["productStatusCount"], {"NOT_RUN": 89})
        self.assertEqual(len(report["rows"]), 89)
        self.assertTrue(all(row["candidateCommit"] == self.candidate and row["executionOS"] == self.host
                            and not row["installedAcceptanceProven"] for row in report["rows"]))
        self.assertNotIn(b"USER_PATH", result.stdout)
        self.assertNotIn(b"sk-placeholder-secret", result.stdout)
        return {row["id"]: row for row in report["rows"]}

    def test_authoritative_89_rows_preserved_without_fixtures(self):
        result = self.run_cli()
        rows = self.rows(result)
        self.assertTrue(all(row["fixtureEvidence"] == [] for row in rows.values()))
        self.assertEqual(self.run_cli().stdout, result.stdout)

    def parity_export(self, host, observations):
        payload = json.dumps(self.fixture(observations,executionOS=host)).encode("utf-8")
        return build_report(self.worktree,execution_os=host,payload=payload)

    def test_fixture_comparison_keeps_missing_os_and_evidence_distinct_from_pass(self):
        left = self.parity_export("Linux",[
            {"id":"E10","kind":"PACKAGE_STAGING","status":"PASS"},
            {"id":"M05-T01","kind":"DOMAIN","status":"PASS"},
            {"id":"M05-T02","kind":"NEGATIVE_CONTROL","status":"BLOCKED"},
            {"id":"M07-T01","kind":"DOMAIN","status":"PASS"},
        ])
        one = compare(self.worktree,[left])["report"]
        self.assertEqual(one["missingOS"],["Windows"])
        self.assertTrue(all(row["comparison"]=="MISSING_OBSERVATION" for row in one["comparison"]))
        right = self.parity_export("Windows",[
            {"id":"E10","kind":"PACKAGE_STAGING","status":"PASS"},
            {"id":"M05-T01","kind":"DOMAIN","status":"FAIL"},
            {"id":"M05-T02","kind":"NEGATIVE_CONTROL","status":"BLOCKED"},
        ])
        pair = compare(self.worktree,[right,left])
        self.assertEqual(pair,compare(self.worktree,[left,right]))
        report = pair["report"]
        self.assertEqual(report["missingOS"],[])
        self.assertEqual({row["id"]:row["comparison"] for row in report["comparison"]},
            {"E10":"MATCHED_FIXTURE_PASS","M05-T01":"DIFFERENT",
             "M05-T02":"MATCHED_WITHOUT_PASS","M07-T01":"MISSING_OBSERVATION"})
        self.assertFalse(report["releaseReady"])
        self.assertEqual(report["hostAuthenticity"],"NOT_ASSESSED")
        self.assertEqual(report["installedModulesProven"],0)

    def test_fixture_comparison_rejects_stale_duplicate_and_self_hashed_promotions(self):
        left = self.parity_export("Linux",[])
        right = self.parity_export("Windows",[])
        with self.assertRaisesRegex(InvalidEvidence,"repeat"):
            compare(self.worktree,[left,left])
        edited = {**right["report"],"releaseReady":True,
                  "path":"/private/system-token-that-must-not-be-echoed"}
        with self.assertRaisesRegex(InvalidEvidence,"does not match") as caught:
            compare(self.worktree,[left,{"report":edited,"sha256":_digest(edited)}])
        self.assertNotIn("system-token",str(caught.exception))
        self.ledger.write_text(self.ledger.read_text(encoding="utf-8")+"\nNew fixture candidate.\n",encoding="utf-8")
        self.commit()
        new = self.parity_export("Linux",[])
        with self.assertRaises(InvalidEvidence):
            compare(self.worktree,[new,right])

    def test_synthetic_pass_does_not_promote_product_row(self):
        result = self.run_cli(self.fixture([
            {"id": "E10", "kind": "PACKAGE_STAGING", "status": "PASS"},
            {"id": "M14-T02", "kind": "NEGATIVE_CONTROL", "status": "FAIL"},
        ]))
        rows = self.rows(result)
        self.assertEqual(rows["E10"]["productStatus"], "NOT_RUN")
        self.assertEqual(rows["E10"]["fixtureEvidence"],
                         [{"classification": "SYNTHETIC_FIXTURE", "kind": "PACKAGE_STAGING", "status": "PASS"}])
        self.assertEqual(rows["E09"]["fixtureEvidence"], [])

    def test_module_progress_distinguishes_installed_and_fixture_observations(self):
        data = self.fixture([
            {"id":"M04-T06","kind":"NEGATIVE_CONTROL","status":"PASS"},
            {"id":"M04-T06","kind":"DOMAIN","status":"PASS"},
            {"id":"M04-T06","kind":"OFFLINE_PROBE","status":"FAIL"},
            {"id":"M14-T05","kind":"UNIT","status":"PASS"},
            {"id":"E01","kind":"WORKER_CONTRACT","status":"PASS"},
        ])
        result = self.run_cli(data)
        self.rows(result)
        summary = json.loads(result.stdout)["report"]["moduleReadiness"]
        modules = {row["id"]:row for row in summary["modules"]}
        self.assertEqual((summary["requiredModules"],summary["installedModulesProven"]),(14,0))
        self.assertEqual(len(modules),14)
        self.assertEqual(sum(row["requiredRows"] for row in modules.values()),71)
        self.assertEqual(modules["M04"],{"id":"M04","requiredRows":6,"productStatusCount":{"NOT_RUN":6},
                                         "rowsWithPassingFixtures":1,"rowsWithFailingFixtures":1})
        self.assertEqual(modules["M01"]["rowsWithPassingFixtures"],0)
        self.assertEqual(sum(row["rowsWithPassingFixtures"] for row in modules.values()),2)
        self.assertEqual(modules["M14"]["rowsWithPassingFixtures"],1)

    def test_rejects_fabricated_install_and_wrong_candidate_or_os(self):
        row = {"id": "E10", "kind": "WORKER_CONTRACT", "status": "PASS"}
        for data in (
            self.fixture([row], classification="WINDOWS_INSTALLED"),
            self.fixture([row], executionOS="Windows" if self.host != "Windows" else "Linux"),
            self.fixture([row], candidateCommit="a" * 40),
            self.fixture([{**row, "installedAcceptanceProven": True}]),
            self.fixture([row, row]),
            self.fixture([{"id": "E99", "kind": "UNIT", "status": "PASS"}]),
            self.fixture([{"id": "E10", "kind": "LIVE", "status": "PASS"}]),
            b'{"schemaVersion":2,"schemaVersion":1}',
            b'{"schemaVersion":' + b"9" * 10_000 + b"}",
            self.fixture([{**row, "credential": "sk-do-not-echo"}]),
        ):
            with self.subTest(data=data):
                result = self.run_cli(data)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(b"Traceback", result.stderr)
                self.assertNotIn(b"sk-do-not-echo", result.stderr)

    def test_rejects_dirty_and_pass_marked_product_ledgers(self):
        self.ledger.write_text(self.ledger.read_text(encoding="utf-8").replace(
            "| E10 | NOT_RUN |", "| E10 | PASS |"), encoding="utf-8")
        dirty = self.run_cli()
        self.assertEqual(dirty.returncode, 2)
        self.assertIn(b"clean Git checkout", dirty.stderr)
        self.commit()
        committed = self.run_cli()
        self.assertEqual(committed.returncode, 2)
        self.assertEqual(committed.stdout, b"")
        self.assertIn(b"cannot assert installed acceptance", committed.stderr)

    def test_hidden_tracked_edits_refuse_to_create_candidate_report(self):
        source=self.worktree/"fixture.py"
        original=b"def fixture(): return 1\n"
        modified=b"def fixture(): return 77777\n"
        source.write_bytes(original)
        self.commit()
        for flag in ("assume-unchanged","skip-worktree"):
            with self.subTest(flag=flag):
                self.git("update-index","--"+flag,"--","fixture.py")
                source.write_bytes(modified)
                self.assertEqual(self.git("status","--porcelain=v1"),"")
                self.assertEqual(source.read_bytes(),modified)
                result=self.run_cli(self.fixture([{"id":"E10","kind":"UNIT","status":"PASS"}]))
                self.assertEqual((result.returncode,result.stdout),(2,b""))
                self.assertIn(b"Git index can hide checkout changes",result.stderr)
                self.assertNotIn(b"fixture.py",result.stderr)
                self.git("update-index","--no-"+flag,"--","fixture.py")
                source.write_bytes(original)
                self.rows(self.run_cli())

    def test_fixture_checkout_cannot_follow_git_replacement_commit(self):
        original = self.candidate
        changed = self.worktree / "replacement-only.py"
        changed.write_text("CHANGED = True\n", encoding="utf-8")
        self.commit()
        replacement = self.candidate
        self.git("update-ref", "HEAD", original)
        self.git("replace", original, replacement)
        self.assertEqual(self.git("status", "--porcelain=v1"), "")
        result = self.run_cli()
        self.assertEqual((result.returncode, result.stdout), (2, b""))
        self.assertIn(b"clean Git checkout", result.stderr)
        self.assertNotIn(b"replacement-only", result.stderr)
        self.git("replace", "-d", original)
        self.git("reset", "--hard", original)
        self.candidate = original
        self.rows(self.run_cli())
