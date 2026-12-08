import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from dreaming_slp.cockpit import QuotaCache
from dreaming_slp.store import Principal, Store
from scripts.stage_orca import stage


class CockpitCLITest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.data = self.root / "Dữ liệu quota"
        self.data.mkdir()
        self.db = self.data / "dreaming-slp.sqlite"
        Store(self.db)
        self.owner = Principal("human", frozenset({"quota.read@quota/human"}))
        self.at = int(time.time()) - 5
        self.private = "fixture-private-account"

    def read(self, account=None, *, captured=None, stdin=None, status="available", data=None, restore_before_return=False, runtime=None):
        # The actual operator entry point calls the real subprocess transport.
        # Only the executable invocation is supplied by the test rather than a vendor binary.
        payload = json.dumps({"platform":"codex", "accountId":account or self.private,
                              "quota":{"status":status, "updatedAt":self.at if captured is None else captured,
                                       "data":{"hourly":{"remainingPercent":35}}}})
        command = ["account","quota","codex",self.private,"--json"]
        fixture = f"import sys; assert sys.argv[1:]=={command!r}; print({payload!r})"
        runner = f"""
import sys
from scripts import read_local_quota as cli
from dreaming_slp.cockpit import CockpitQuota
from dreaming_slp.store import Principal, Store

class FixtureProbe(CockpitQuota):
    def read(self, account, *, alias):
        receipt = super().read(account, alias=alias)
        if {restore_before_return!r}:
            owner = Principal("restore", frozenset({{"checkpoint.restore@system"}}))
            Store({str(self.db)!r}).rotate_restored_instance(owner)
        return receipt

cli.CockpitQuota=lambda argv,**kw: FixtureProbe((sys.executable, '-c', {fixture!r}), **kw)
raise SystemExit(cli.main())
"""
        process = subprocess.run([sys.executable, "-B", "-E", "-s", "-c", runner, "--data", str(data or self.data),
                                  "--cockpit", sys.executable, "--home", str(self.data), "--alias", "fixture"],
                                 input=stdin if stdin is not None else self.private.encode(),
                                 capture_output=True, check=False, timeout=15, cwd=runtime)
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


    def test_in_flight_quota_probe_cannot_revalidate_a_restored_store(self):
        self.assertEqual(self.read()[0], 0)
        for status in ("available", "failed"):
            with self.subTest(status=status):
                code, body = self.read(status=status, captured=self.at + 1, restore_before_return=True)
                self.assertEqual((code, body), (2, {"ok": False, "error": "STORE_INSTANCE_CHANGED"}))
                stale = self.overview()[0]
                self.assertEqual((stale["state"], stale["windows"]), ("account_unverified", []))
                self.assertNotIn("lastCheckFailure", stale)
                self.assertEqual(self.read(captured=self.at + 1)[0], 0)
                current = self.overview()[0]
                self.assertEqual((current["state"], current["observedAt"]), ("partial", self.at + 1))


    def test_staged_quota_reader_and_worker_share_only_scoped_summary(self):
        staged = self.root / "Gói quota thử"
        stage(staged, self.data, Path(sys.executable))
        runtime = staged / "runtime"
        self.assertTrue((runtime / "scripts" / "read_local_quota.py").is_file())
        self.assertEqual(self.read(runtime=runtime)[0], 0)

        visible = self.worker(runtime, self.data, "human", "QuotaOverview")
        self.assertTrue(visible["ok"])
        row, = visible["result"]
        self.assertEqual((row["alias"], row["state"], row["observedAt"]), ("fixture", "partial", self.at))
        self.assertEqual(row["windows"][0]["remainingPercent"], 35)
        self.assertEqual(self.worker(runtime, self.data, "neighbor", "QuotaOverview"), {"ok": False, "error": "SCOPE_DENIED"})
        self.assertEqual(self.worker(runtime, self.data, "human", "QuotaRefresh"), {"ok": False, "error": "UNSUPPORTED"})


    def worker(self, runtime, data, subject, operation):
        request = {"schemaVersion": 1, "stream": "quota/human", "operation": operation, "body": {}}
        result = subprocess.run([sys.executable, "-B", "-E", "-s", "-m", "dreaming_slp.bridge",
                                 "--data", str(data), "--subject", subject, "--grant", "quota.read@quota/human"],
                                input=(json.dumps(request) + "\n").encode(), cwd=runtime,
                                capture_output=True, timeout=5, check=False)
        self.assertEqual(result.stderr, b"")
        self.assertNotIn(self.private.encode(), result.stdout)
        return json.loads(result.stdout)

    def test_staged_quota_panel_never_initializes_storage_or_takes_the_writer_lock(self):
        staged = self.root / "Gói chỉ đọc"
        stage(staged, self.data, Path(sys.executable))
        runtime = staged / "runtime"
        empty = self.root / "Chưa có dữ liệu"
        empty.mkdir()
        read = {"ok": True, "result": []}
        self.assertEqual(self.worker(runtime, empty, "neighbor", "QuotaOverview"),
                         {"ok": False, "error": "SCOPE_DENIED"})
        self.assertEqual(self.worker(runtime, empty, "human", "QuotaRefresh"),
                         {"ok": False, "error": "UNSUPPORTED"})
        self.assertEqual(self.worker(runtime, empty, "human", "QuotaOverview"), read)
        self.assertEqual(list(empty.iterdir()), [])

        # Reading a healthy freshly initialized DB must not create a quota table.
        store = Store(self.db, initialize=False)
        self.assertEqual(self.worker(runtime, self.data, "human", "QuotaOverview"), read)
        with store.read_snapshot() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='cockpit_quota_view'").fetchone())
        self.assertEqual(self.read(runtime=runtime)[0], 0)
        with store.transaction():
            cached = self.worker(runtime, self.data, "human", "QuotaOverview")
        self.assertEqual(cached["result"][0]["observedAt"], self.at)
