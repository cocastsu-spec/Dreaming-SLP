import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from dreaming_slp.cockpit import QuotaCache
from dreaming_slp.store import Principal, Store


class CockpitCLITest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name).resolve()
        self.db = self.data / "dreaming-slp.sqlite"
        Store(self.db)
        self.owner = Principal("human", frozenset({"quota.read@quota/human"}))
        self.at = int(time.time()) - 5
        self.private = "fixture-private-account"

    def read(self, account=None, *, captured=None, stdin=None, status="available", data=None):
        # The actual operator entry point calls the real subprocess transport.
        # Only the executable invocation is supplied by the test rather than a vendor binary.
        payload = json.dumps({"platform":"codex", "accountId":account or self.private,
                              "quota":{"status":status, "updatedAt":self.at if captured is None else captured,
                                       "data":{"hourly":{"remainingPercent":35}}}})
        command = ["account","quota","codex",self.private,"--json"]
        fixture = f"import sys; assert sys.argv[1:]=={command!r}; print({payload!r})"
        runner = (
            "import sys; from scripts import read_local_quota as cli; from dreaming_slp.cockpit import CockpitQuota;"
            f"cli.CockpitQuota=lambda argv,**kw: CockpitQuota((sys.executable,'-c',{fixture!r}),**kw); "
            "raise SystemExit(cli.main())"
        )
        process = subprocess.run([sys.executable, "-c", runner, "--data", str(data or self.data),
                                  "--cockpit", sys.executable, "--home", str(self.data), "--alias", "fixture"],
                                 input=stdin if stdin is not None else self.private.encode(),
                                 capture_output=True, check=False, timeout=15)
        self.assertEqual(process.stderr, b"")
        self.assertNotIn(self.private.encode(), process.stdout)
        return process.returncode, json.loads(process.stdout)

    def overview(self):
        return QuotaCache(Store(self.db)).overview(self.owner, "human", now=self.at + 10)

    def test_exact_cached_snapshot_reaches_persistent_human_overview(self):
        rc, body = self.read(stdin=self.private.encode() + b"\r\n")
        self.assertEqual((rc, body["ok"]),(0, True))
        self.assertEqual((body["result"]["state"],body["result"]["needsRefresh"]),("partial",True))
        self.assertEqual(self.read()[0], 0)
        self.assertEqual(len(self.overview()), 1)
        self.assertEqual((self.overview()[0]["observedAt"],self.overview()[0]["state"]),(self.at,"partial"))
        self.assertEqual(self.overview()[0]["windows"][0]["remainingPercent"], 35)
        self.assertNotIn(self.private.encode(), self.db.read_bytes())

    def test_refuses_wrong_account_stale_result_and_invalid_target_without_overwriting(self):
        self.assertEqual(self.read()[0], 0)
        for kwargs, state in (({"account":"other"}, "account_mismatch"),
                              ({"status":"stale"}, "stale"),
                              ({"captured":self.at-121}, "stale")):
            with self.subTest(state=state, kwargs=kwargs):
                code, result = self.read(**kwargs)
                self.assertEqual((code,result["result"]["state"]),(2,state))
        self.assertEqual(self.read(stdin=b"--refresh")[1]["error"], "VALIDATION")
        self.assertEqual(self.read(stdin=b"a"*185)[1]["error"], "VALIDATION")
        self.assertEqual(self.read(captured=self.at-1)[1]["error"], "STALE_OBSERVATION")
        missing = self.data / "missing"
        self.assertEqual(self.read(data=missing)[1]["error"], "QUOTA_STORE_UNAVAILABLE")
        self.assertFalse(missing.exists())
        self.assertEqual(self.overview()[0]["observedAt"], self.at)

    def test_operator_failure_is_visible_but_cannot_refresh_last_observation(self):
        self.assertEqual(self.read()[0],0)
        self.assertEqual(self.read(status="failed")[0],2)
        reported = self.overview()[0]
        self.assertEqual((reported["lastCheckFailure"],reported["observedAt"],reported["needsRefresh"]),
                         ("failed",self.at,True))
        self.assertEqual(reported["windows"][0]["remainingPercent"],35)
        self.assertEqual(self.read()[0],0)
        self.assertNotIn("lastCheckFailure",self.overview()[0])
        self.assertEqual(self.overview()[0]["observedAt"],self.at)
