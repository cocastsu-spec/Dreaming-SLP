from pathlib import Path
import json
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import probe_orca_quota_worker as probe
from scripts.probe_orca_dev_worker import KEY


class QuotaWorkerProbeTests(unittest.TestCase):
    def test_seed_real_cache_and_require_exact_read_only_worker_receipts(self):
        for mode, expected in (("exact", probe.PASS), ("windows", probe.WINDOWS_PASS),
                               ("wrong", "QUOTA_UNSUPPORTED_PREVIEW_UNCONFIRMED"),
                               ("changed", "QUOTA_FIXTURE_CHANGED")):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                temp = Path(tmp).resolve()
                profile = temp / "primary" / "profile"
                profile.mkdir(parents=True)
                env = {"ORCA_USER_DATA_PATH": str(profile)}
                calls = []

                def worker(cli, child_env, scratch, *, configured, observer):
                    self.assertEqual((cli, child_env, scratch, configured), ("fixture", env, temp, True))
                    data = profile / "dreaming-slp-runtime-v1"
                    policy = data / "quota-policy.json"

                    def call(name, body):
                        model = body["model"]
                        calls.append((name, model))
                        reply = subprocess.run([sys.executable, "-B", "-m", "dreaming_slp.quota_preview",
                            "--data", data, "--policy-file", policy, "--check-reservations", "--model", model],
                            capture_output=True, timeout=10, check=True)
                        result = dict(json.loads(reply.stdout)["result"], status="PREVIEW", model=model)
                        if mode == "wrong" and len(calls) == 2:
                            result["reasons"][0]["reason"] = "OBSERVATION_STALE"
                        if mode == "changed":
                            policy.write_bytes(b"[]")
                        return 0, {"ok": True, "result": {"pluginKey": KEY, "name": name, "result": result}}

                    return observer(call, temp / "stage", temp, env, None,
                                    **({"python": Path(sys.executable)} if mode == "windows" else {}))

                from scripts import probe_orca_windows_worker
                target, attribute = ((probe_orca_windows_worker, "inspect_windows_worker") if mode == "windows"
                                     else (probe, "inspect_worker"))
                with patch.object(target, attribute, side_effect=worker):
                    self.assertEqual(probe.inspect_quota_worker("fixture", env, temp, windows=mode == "windows"),
                                     expected)
                self.assertEqual(calls, [(probe.METHOD, model) for model, _ in
                                         (probe.CASES[:1] if mode == "changed" else probe.CASES)])

    def test_rejects_unowned_profile_without_touching_it(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with patch.object(probe, "inspect_worker") as worker:
                self.assertEqual(probe.inspect_quota_worker("fixture", {"ORCA_USER_DATA_PATH": str(root)}, root),
                                 "QUOTA_PROFILE_UNCONFIRMED")
            worker.assert_not_called()
            self.assertEqual(list(root.iterdir()), [])
