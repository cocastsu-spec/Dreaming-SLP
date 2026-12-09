import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from dreaming_slp.cockpit import QuotaCache, parse_quota
from dreaming_slp.kernel import Kernel
from dreaming_slp.providers import Binding, Leases
from dreaming_slp.store import Principal, Rejected, Store
from scripts.stage_orca import stage


class QuotaPreviewTests(unittest.TestCase):
    def test_staged_preview_explains_exact_quota_without_selecting_unverified_accounts(self):
        with tempfile.TemporaryDirectory(prefix="Quota thử ") as scratch:
            root = Path(scratch).resolve()
            data = root / "private"
            data.mkdir()
            plugin = root / "Orca thử"
            stage(plugin, data, Path(sys.executable))
            store = Store(data / "dreaming-slp.sqlite")
            cache = QuotaCache(store)
            writer = Principal("host",frozenset({"quota.write@quota/human"}))
            now = int(time.time())

            def seed(alias, hourly):
                account = "private-" + alias
                payload = {"platform":"codex","accountId":account,"quota":{"status":"available","updatedAt":now-10,
                           "data":{"hourly":{"remainingPercent":hourly,"resetAt":now+1000},
                                   "weekly":{"remainingPercent":80,"resetAt":now+2000}}}}
                receipt = parse_quota(json.dumps(payload).encode(),alias=alias,expected_account_id=account)
                cache.record(writer,"human",receipt,now=now,started_ns=1)

            seed("primary",0)
            seed("secondary",50)
            seed("excluded",90)

            rows = [{"alias":alias,"accountId":"private-"+alias,"priority":i,
                     "models":["fixture-model"],"authenticated":alias!="logged-out",
                     "excluded":alias=="excluded"}
                    for i,alias in enumerate(("excluded","logged-out","primary","secondary"))]

            def run(candidates,*flags):
                command = [sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.quota_preview",
                           "--data",str(data),"--model","fixture-model",*flags]
                r = subprocess.run(command,cwd=plugin/"runtime",input=json.dumps(candidates).encode(),
                                   capture_output=True,timeout=15)
                self.assertIn(r.returncode,(0,2),r.stderr.decode(errors="replace"))
                self.assertNotIn(b"private-",r.stdout)
                return json.loads(r.stdout)

            bad_sidecar = data / "dreaming-slp.sqlite-wal"
            bad_sidecar.mkdir()
            self.assertEqual(run(rows),{"ok":False,"error":"QUOTA_STORE_UNAVAILABLE"})
            self.assertTrue(bad_sidecar.is_dir())
            bad_sidecar.rmdir()
            report = run(rows)["result"]
            policy = root / "Chính sách riêng.json"
            policy.write_text(json.dumps(rows),encoding="utf-8")
            same = run([], "--policy-file", str(policy))["result"]
            self.assertGreaterEqual(same.pop("evaluatedAt"),report["evaluatedAt"])
            self.assertEqual(same,{key:val for key,val in report.items() if key!="evaluatedAt"})
            self.assertEqual(report["reasons"][-1],{"alias":"secondary","reason":"ELIGIBLE",
                                                    "observedAt":now-10,"cachedThrough":now+110})
            linked = root / "Alias.json"
            try:
                os.link(policy,linked)
            except OSError:
                pass
            else:
                self.assertEqual(run([], "--policy-file", str(linked))["error"],"QUOTA_POLICY_UNAVAILABLE")
                linked.unlink()
            policy.write_bytes(b"x" * (128 * 1024 + 1))
            self.assertEqual(run([], "--policy-file", str(policy))["error"],"QUOTA_POLICY_UNAVAILABLE")
            self.assertEqual(report["selectedAlias"],"secondary")
            self.assertEqual(report["leaseEvaluation"],"NOT_RUN")
            self.assertEqual(report["nativeAuth"],"NOT_TESTED")
            self.assertEqual(report["migration"],"NOT_RUN")
            self.assertEqual({r["alias"]:r["reason"] for r in report["reasons"]},
                             {"excluded":"EXCLUDED","logged-out":"AUTH_REQUIRED",
                              "primary":"DEPLETED","secondary":"ELIGIBLE"})
            self.assertEqual(run(rows[:-1])["result"]["state"],"WAITING_FOR_ACCOUNT")
            self.assertEqual(run(rows,"--check-reservations")["result"]["leaseEvaluation"],"NO_LEASE_LEDGER")
            with store.transaction() as db:
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='provider_leases'").fetchone())
            holder = Principal("private-owner",frozenset({"CreateRun@run/PrivateRun","account.lease@run/PrivateRun"}))
            Kernel(store).command(holder,"PrivateRun","CreateRun",{"version":0,"generation":1,"key":"fixture",
                "payload":{"lead":"lead","supervisor":"supervisor","objective":"fixture"}})
            leases = Leases(store)
            binding = Binding("PrivateRun","FixtureTask","FixturePeer","FixtureWorktree","codex","fixture-thread","secondary",1)
            lease = leases.acquire(holder,binding,now=now,expires=now+120)
            before = store.path.read_bytes()
            with store.transaction():
                # An existing reserved writer lock must not prevent a concurrent preview.
                observed = run(rows,"--check-reservations")["result"]
            self.assertEqual(store.path.read_bytes(),before)
            self.assertEqual((observed["leaseEvaluation"],observed["state"]),("OBSERVED_ONLY","WAITING_FOR_ACCOUNT"))
            self.assertEqual(observed["reasons"][-1],{"alias":"secondary","reason":"LEASE_UNAVAILABLE",
                                                      "observedAt":now-10,"cachedThrough":None})
            self.assertNotIn("PrivateRun",str(observed))
            self.assertNotIn(lease.lease_id,str(observed))
            self.assertEqual(leases.acquire(holder,binding,now=now,expires=now+60),lease)
            rows[-1]["accountId"] = "private-wrong-account"
            self.assertIsNone(run(rows)["result"]["selectedAlias"])
            self.assertEqual(run(rows,"--check-reservations")["result"]["reasons"][-1],
                             {"alias":"secondary","reason":"OBSERVATION_STALE","observedAt":None,"cachedThrough":None})
            rows[-1]["accountId"] = rows[-2]["accountId"]
            self.assertEqual(run(rows)["error"],"VALIDATION")


    def test_late_quota_refresh_respects_manually_reordered_host_policy(self):
        with tempfile.TemporaryDirectory(prefix="Quota ưu tiên ") as scratch:
            root = Path(scratch).resolve()
            data = root / "data"
            data.mkdir()
            policy = root / "policy.json"
            store = Store(data / "dreaming-slp.sqlite")
            cache = QuotaCache(store)
            writer = Principal("host",frozenset({"quota.write@quota/human"}))
            now = int(time.time())
            accounts = {"old":"fixture-account-a","manual":"fixture-account-b"}

            def record(alias, observed, remaining):
                account = accounts[alias]
                payload = {"platform":"codex","accountId":account,"quota":{"status":"available",
                    "updatedAt":observed,"data":{
                        "hourly":{"remainingPercent":remaining,"resetAt":now+600},
                        "weekly":{"remainingPercent":remaining,"resetAt":now+1200}}}}
                row = parse_quota(json.dumps(payload).encode(),alias=alias,expected_account_id=account)
                cache.record(writer,"human",row,now=now,started_ns=observed)

            def set_order(*aliases):
                # The documented preference is host-owned input, not a
                # command to change a provider application's default login.
                replacement = policy.with_suffix(".new")
                replacement.write_text(json.dumps([
                    {"alias":alias,"accountId":accounts[alias],"priority":index,
                     "models":["fixture-model"],"authenticated":True,"excluded":False}
                    for index,alias in enumerate(aliases)]),encoding="utf-8")
                replacement.replace(policy)

            def recent_preview():
                before = store.path.read_bytes()
                expected_policy = policy.read_bytes()
                run = subprocess.run([sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.quota_preview",
                    "--data",str(data),"--model","fixture-model","--policy-file",str(policy),"--check-reservations"],
                    input=b"",capture_output=True,timeout=15)
                self.assertEqual(run.returncode,0,run.stderr)
                self.assertNotIn(b"fixture-account",run.stdout)
                self.assertEqual(store.path.read_bytes(),before)
                self.assertEqual(policy.read_bytes(),expected_policy)
                return json.loads(run.stdout)["result"]

            record("old",now-20,70)
            record("manual",now-20,40)
            set_order("old","manual")
            self.assertEqual(recent_preview()["selectedAlias"],"old")

            set_order("manual","old")
            record("manual",now-5,40)
            # A late response for the formerly preferred account is valid
            # quota data, but has no authority to rewrite manual preference.
            record("old",now-2,99)
            with self.assertRaisesRegex(Rejected,"STALE_OBSERVATION"):
                record("manual",now-12,0)
            report = recent_preview()
            self.assertEqual(report["selectedAlias"],"manual")
            self.assertEqual({row["alias"]:row["observedAt"] for row in report["reasons"]},
                             {"manual":now-5,"old":now-2})
            self.assertEqual((report["nativeAuth"],report["migration"],report["leaseEvaluation"]),
                             ("NOT_TESTED","NOT_RUN","NO_LEASE_LEDGER"))


    def test_preview_does_not_initialize_or_migrate_legacy_database(self):
        with tempfile.TemporaryDirectory(prefix="Quota legacy thử ") as scratch:
            data = Path(scratch).resolve()
            path = data / "dreaming-slp.sqlite"
            with sqlite3.connect(path) as db:
                db.execute("PRAGMA user_version=1")
                db.execute("CREATE TABLE cockpit_quota_view (viewer TEXT, alias TEXT)")
            db.close()
            before = path.read_bytes()
            for flags in ([],["--check-reservations"]):
                for exists in (True,False):
                    if not exists:
                        path.unlink()
                    r = subprocess.run([sys.executable,"-m","dreaming_slp.quota_preview",
                                        "--data",str(data),"--model","fixture-model",*flags],
                                       input=b"[]",capture_output=True,timeout=15)
                    self.assertEqual(r.returncode,2,r.stderr)
                    self.assertEqual(json.loads(r.stdout),{"ok":False,"error":"QUOTA_STORE_UNAVAILABLE"})
                    if exists:
                        self.assertEqual(path.read_bytes(),before)
                    else:
                        self.assertEqual(list(data.iterdir()),[])
                        path.write_bytes(before)
