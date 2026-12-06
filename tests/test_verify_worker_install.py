from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts.stage_orca import stage
from scripts.verify_worker_install import verify


class VerifyWorkerInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="secure Orca stage ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.package = self.root / "plugin"
        self.data = self.root / "private-data"
        self.data.mkdir()
        stage(self.package, self.data, Path(sys.executable))
        self.cli = Path(sys.executable).absolute()
        self.cli_pin = sha256(self.cli.read_bytes()).hexdigest()

    def update_manifest_hash(self):
        ledger = self.package / "package-sha256.json"
        values = json.loads(ledger.read_text(encoding="utf-8"))
        values["orca-plugin.json"] = sha256((self.package / "orca-plugin.json").read_bytes()).hexdigest()
        ledger.write_text(json.dumps(values), encoding="utf-8")

    @staticmethod
    def evidence_not_native(result):
        assert result["mode"] == "STAGING_ONLY"
        assert result["native_gui"] == result["native_provider"] == "NOT_RUN"

    def test_requires_explicit_trusted_absolute_orca_executable(self):
        absent = verify(self.package)
        self.assertEqual(absent["manifest"], "PASSED")
        self.assertEqual(absent["hashes"], "SELF_CONSISTENT_UNPINNED")
        self.assertEqual(absent["reason"], "EXPLICIT_ORCA_CLI_REQUIRED")
        self.assertEqual(verify(self.package, orca="orca")["reason"], "EXPLICIT_ORCA_CLI_INVALID")
        self.evidence_not_native(absent)

    def test_validate_uses_fresh_snapshot_and_redacted_no_credentials_environment(self):
        bootstrap = verify(self.package)
        self.assertRegex(bootstrap["stage_sha256"], r"^[a-f0-9]{64}$")
        caller_home = str(self.data)

        def runner(args, **kwargs):
            executable, group, method, checked, json_arg = args
            self.assertEqual(Path(executable), self.cli.resolve())
            self.assertEqual((group, method, json_arg), ("plugin", "validate", "--json"))
            self.assertNotEqual(Path(checked), self.package)
            self.assertTrue((Path(checked) / "orca-plugin.json").is_file())
            self.assertEqual(kwargs["cwd"], Path(checked))
            self.assertFalse(kwargs["shell"])
            self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            self.assertNotEqual(kwargs["env"]["HOME"], caller_home)
            self.assertNotIn("GITHUB_TOKEN", kwargs["env"])
            self.assertNotIn("ORCA_CLI_COMMAND", kwargs["env"])
            self.assertNotIn("NODE_OPTIONS", kwargs["env"])
            return subprocess.CompletedProcess(args, 0)

        with patch.dict(os.environ, {"HOME": caller_home, "GITHUB_TOKEN": "private-token",
                                     "ORCA_CLI_COMMAND": "/private/orca", "NODE_OPTIONS": "private"}):
            with patch("scripts.verify_worker_install.subprocess.run", side_effect=runner) as run:
                result = verify(self.package, orca=self.cli, expected_sha=bootstrap["stage_sha256"].upper(),
                                expected_orca_sha=self.cli_pin)
        run.assert_called_once()
        self.assertEqual(result["status"], "PASSED")
        self.assertEqual(result["hashes"], "MATCHED_EXPECTED_SHA256")
        self.assertEqual(result["expected_stage_sha256"], result["stage_sha256"])
        self.assertEqual(result["orca_validate"]["status"], "PASSED")
        self.assertEqual(result["orca_check"]["status"], "NOT_RUN")
        self.assertNotIn(str(self.root), json.dumps(result))
        self.assertNotIn("private-token", json.dumps(result))
        self.evidence_not_native(result)

    def test_orca_cli_pin_is_verified_before_any_child_process(self):
        candidate = self.root / "orca-test.exe"
        candidate.write_bytes(b"test executable bytes; mocked process")
        pin = sha256(candidate.read_bytes()).hexdigest()
        with patch("scripts.verify_worker_install.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0)) as run:
            unpinned = verify(self.package, orca=candidate)
            self.assertEqual(unpinned["reason"],"ORCA_CLI_SHA256_REQUIRED")
            self.assertEqual(unpinned["orca_validate"]["status"],"NOT_RUN")
            invalid = verify(self.package, orca=candidate, expected_orca_sha="bad")
            self.assertEqual(invalid["reason"], "INVALID_ORCA_CLI_SHA256")
            mismatch = verify(self.package, orca=candidate, expected_orca_sha="0"*64)
            self.assertEqual(mismatch["reason"], "ORCA_CLI_SHA256_MISMATCH")
            self.assertEqual(mismatch["orca_cli_identity"], "MISMATCH")
            self.assertEqual(mismatch["orca_validate"]["status"], "NOT_RUN")
            run.assert_not_called()
            passed = verify(self.package, orca=candidate, expected_orca_sha=pin.upper())
            run.assert_called_once()
        self.assertEqual((passed["status"], passed["orca_cli_identity"], passed["orca_cli_sha256"]),
                         ("PASSED", "MATCHED_EXPECTED_SHA256", pin))
        self.assertNotIn(str(candidate), json.dumps(passed))
        self.evidence_not_native(passed)

    def test_tampered_files_and_independent_sha_prevent_execution(self):
        actual = verify(self.package)["stage_sha256"]
        script = self.package / "worker" / "main.mjs"
        script.write_bytes(script.read_bytes() + b"\n// altered\n")
        with patch("scripts.verify_worker_install.subprocess.run") as runner:
            bad = verify(self.package, orca=self.cli, expected_sha=actual)
            self.assertEqual(bad["reason"], "FILE_HASH_MISMATCH")
            ledger = self.package / "package-sha256.json"
            hashes = json.loads(ledger.read_text(encoding="utf-8"))
            hashes["worker/main.mjs"] = sha256(script.read_bytes()).hexdigest()
            ledger.write_text(json.dumps(hashes), encoding="utf-8")
            pinned = verify(self.package, orca=self.cli, expected_sha=actual)
            self.assertEqual(pinned["reason"], "EXPECTED_STAGE_SHA256_MISMATCH")
            runner.assert_not_called()

    def test_manifest_capability_changes_fail_even_when_all_hashes_match(self):
        mf = self.package / "orca-plugin.json"
        obj = json.loads(mf.read_text(encoding="utf-8"))
        obj["capabilities"].append({"kind": "terminal:write"})
        mf.write_text(json.dumps(obj), encoding="utf-8")
        self.update_manifest_hash()
        with patch("scripts.verify_worker_install.subprocess.run") as runner:
            result = verify(self.package, orca=self.cli)
        self.assertEqual(result["reason"], "MANIFEST_CAPABILITIES_MISMATCH")
        runner.assert_not_called()

    def test_extra_path_redirect_and_missing_file_fail_closed(self):
        extra = self.package / "untracked.txt"
        extra.write_text("unexpected", encoding="utf-8")
        self.assertEqual(verify(self.package)["reason"], "UNEXPECTED_STAGE_ENTRY")
        extra.unlink()
        worker = self.package / "worker" / "main.mjs"
        worker.unlink()
        self.assertEqual(verify(self.package)["reason"], "MISSING_STAGE_ENTRY")
        data = self.data / "private"
        data.write_text("private source content", encoding="utf-8")
        try:
            worker.symlink_to(data)
        except OSError:
            self.skipTest("symlink privilege not available")
        result = verify(self.package)
        self.assertEqual(result["reason"], "STAGE_REDIRECT")
        self.assertNotIn("private source content", json.dumps(result))

    def test_duplicate_checksum_key_and_manifest_path_are_rejected(self):
        checksum = self.package / "package-sha256.json"
        obj = json.loads(checksum.read_text(encoding="utf-8"))
        one = next(iter(obj))
        malicious = f'{json.dumps(obj)[:-1]}, {json.dumps(one)}: "{obj[one]}"}}'
        checksum.write_text(malicious, encoding="utf-8")
        self.assertEqual(verify(self.package)["reason"], "INVALID_CHECKSUM_MANIFEST")
        checksum.write_text(json.dumps(obj), encoding="utf-8")
        mf = self.package / "orca-plugin.json"
        metadata = json.loads(mf.read_text(encoding="utf-8"))
        metadata["main"] = "../outside.mjs"
        mf.write_text(json.dumps(metadata), encoding="utf-8")
        self.update_manifest_hash()
        self.assertEqual(verify(self.package)["reason"], "MANIFEST_POLICY_MISMATCH")

    def test_mock_check_requires_pin_and_never_falls_back_to_unsandboxed(self):
        self.assertEqual(verify(self.package, orca=self.cli, check=True)["reason"],
                         "CHECK_REQUIRES_TRUSTED_STAGE_SHA256")
        stage_sha = verify(self.package)["stage_sha256"]
        # Pin provided, but runner cannot be used as a mock panel outside Linux
        # isolation. The rejection is staging-only even when validation passes.
        with patch("scripts.verify_worker_install._isolated_check", return_value={
            "status": "NOT_RUN", "reason": "CHECK_ISOLATION_UNAVAILABLE",
        }) as isolated:
            with patch("scripts.verify_worker_install.subprocess.run",
                       return_value=subprocess.CompletedProcess([], 0)) as run:
                blocked = verify(self.package, orca=self.cli, expected_sha=stage_sha, expected_orca_sha=self.cli_pin, check=True)
        run.assert_called_once()
        isolated.assert_called_once()
        self.assertEqual(blocked["status"], "BLOCKED")
        self.assertEqual(blocked["reason"], "CHECK_ISOLATION_UNAVAILABLE")
        self.evidence_not_native(blocked)

    def test_validate_rejects_failures_and_timeout_without_claimed_native_evidence(self):
        with patch("scripts.verify_worker_install.subprocess.run",
                   side_effect=subprocess.TimeoutExpired(["orca"], 0.1)):
            timeout = verify(self.package, orca=self.cli, expected_orca_sha=self.cli_pin, timeout=0.1)
        self.assertEqual(timeout["reason"], "ORCA_TIMEOUT")
        self.assertEqual(timeout["status"], "BLOCKED")
        with patch("scripts.verify_worker_install.subprocess.run", return_value=subprocess.CompletedProcess([], 2)):
            failure = verify(self.package, orca=self.cli, expected_orca_sha=self.cli_pin)
        self.assertEqual(failure["reason"], "ORCA_VALIDATE_REJECTED")
        self.assertEqual(failure["orca_validate"]["exit_code"], 2)
        self.evidence_not_native(timeout)
        self.evidence_not_native(failure)


if __name__ == "__main__":
    unittest.main()
