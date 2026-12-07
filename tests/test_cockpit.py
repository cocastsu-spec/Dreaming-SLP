from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
import json
from pathlib import Path
import sys
import tempfile
import unittest

from dreaming_slp.accounts import select
from dreaming_slp.cockpit import CockpitCandidate, CockpitQuota, QuotaCache, parse_quota
from dreaming_slp.store import Principal, Rejected, Store


def payload(status="available", hourly=10, weekly=50, account="private-account",
            captured=100, platform="codex"):
    data = {"hourly":{"remainingPercent":hourly,"resetAt":110,"windowMinutes":300},
            "weekly":{"remainingPercent":weekly},
            "providerUsage":{"privateMetadata":"must-not-escape"}}
    if hourly is None:
        del data["hourly"]
    if weekly is None:
        del data["weekly"]
    return json.dumps({"platform":platform,"accountId":account,
                       "quota":{"status":status,"updatedAt":captured,"data":data}}).encode()



class CockpitTests(unittest.TestCase):
    def test_an_elapsed_reset_requires_refresh_even_with_a_positive_cached_balance(self):
        receipt = parse_quota(payload(hourly=10), alias="work", expected_account_id="private-account")
        decision = lambda observation, now: select([observation], provider="codex", model="model",
                                                    now=now, maximum_age=60)
        old = receipt.observation(models=["model"], priority=1)
        self.assertEqual(decision(old, 109).account, "work")
        self.assertIsNone(decision(old, 110).account)
        self.assertEqual(decision(old, 110).reasons, (("work", "REFRESH_REQUIRED"),))
        self.assertEqual(receipt.summary(now=110)["state"], "refresh_required")
        data = json.loads(payload(captured=111, hourly=20))
        data["quota"]["data"]["hourly"]["resetAt"] = 200
        refreshed = parse_quota(json.dumps(data).encode(), alias="work", expected_account_id="private-account")
        self.assertEqual(decision(refreshed.observation(models=["model"], priority=1), 111).account, "work")

    def test_policy_evidence_preserves_observation_and_expires_at_first_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            cache=QuotaCache(Store(Path(directory)/"quota.sqlite"))
            writer=Principal("host",frozenset({"quota.write@quota/human"}))
            planner=Principal("owner",frozenset({"quota.plan@quota/human"}))
            candidate=CockpitCandidate("work","private-account",frozenset({"model"}),1,True)
            receipt=parse_quota(payload(),alias="work",expected_account_id="private-account")
            cache.record(writer,"human",receipt,now=101,started_ns=1)
            def preview(now):
                return cache.preview_selection(planner,"human",[candidate],model="model",now=now,include_evidence=True)
            decision, rows=preview(109)
            self.assertEqual(decision.account,"work")
            self.assertEqual(rows,[{"alias":"work","reason":"ELIGIBLE","observedAt":100,"cachedThrough":109}])
            decision, rows=preview(110)
            self.assertIsNone(decision.account)
            self.assertEqual(rows,[{"alias":"work","reason":"REFRESH_REQUIRED","observedAt":100,"cachedThrough":None}])
            _, rows=preview(99)
            self.assertEqual(rows,[{"alias":"work","reason":"OBSERVATION_STALE","observedAt":None,"cachedThrough":None}])

    def test_both_windows_gate_eligibility_and_reset_does_not_imply_allowance(self):
        result = parse_quota(payload(hourly=0),alias="work",expected_account_id="private-account")
        self.assertEqual((result.allowance,result.reset_at),(0,110))
        self.assertIsNone(select([result.observation(models=["model"],priority=1)],
                                 provider="codex",model="model",now=111,maximum_age=60).account)
        self.assertNotIn("private-account",repr(result))
        self.assertNotIn("must-not-escape",repr(result))

    def test_cached_or_invalid_status_never_claims_available_quota(self):
        cases = [(payload(status="stale"),"stale"),(payload(captured=None),"freshness_unknown"),
                 (payload(captured=True),"freshness_unknown"),(payload(weekly=True),"quota_unknown"),
                 (payload(platform="claude"),"invalid_response")]
        for raw,status in cases:
            with self.subTest(state=status):
                result = parse_quota(raw,alias="work",expected_account_id="private-account")
                self.assertEqual(result.state,status)
                self.assertIsNone(result.allowance)

    def test_cli_scope_is_read_only_and_raw_payload_is_not_returned(self):
        with tempfile.TemporaryDirectory() as path:
            fixture = ("import sys; assert sys.argv[1:]==['account','quota','codex','local-reference','--json'];"
                       f"sys.stdout.buffer.write({payload(account='local-reference')!r})")
            probe = CockpitQuota((sys.executable, "-c", fixture),directory=Path(path),home=Path(path))
            self.assertEqual(probe.read("local-reference",alias="fixture").observed_at,100)
            with self.assertRaisesRegex(Rejected,"VALIDATION"):
                probe.read("--refresh",alias="fixture")

    def test_cli_rejects_output_for_other_account_even_if_quota_is_positive(self):
        with tempfile.TemporaryDirectory() as path:
            fixture=f"import sys; sys.stdout.buffer.write({payload()!r})"
            probe=CockpitQuota((sys.executable,"-c",fixture),directory=Path(path),home=Path(path))
            receipt=probe.read("exact-local-account",alias="work")
            self.assertEqual(receipt.state,"account_mismatch")
            self.assertIsNone(receipt.allowance)
            self.assertEqual(receipt.windows,())
            self.assertNotIn("private-account",repr(receipt))

    def test_summary_preserves_each_window_and_ages_without_resetting_observation(self):
        receipt=parse_quota(payload(hourly=0),alias="work",expected_account_id="private-account")
        first=receipt.summary(now=105,maximum_age=15)
        self.assertEqual(first["observedAt"],100)
        self.assertEqual(first["ageSeconds"],5)
        self.assertEqual(first["windows"],[
            {"name":"hourly","remainingPercent":0,"resetAt":110},
            {"name":"weekly","remainingPercent":50,"resetAt":None},
        ])
        self.assertFalse(first["needsRefresh"])
        self.assertTrue(receipt.summary(now=111,maximum_age=15)["needsRefresh"])
        later=receipt.summary(now=116,maximum_age=15)
        self.assertEqual((later["state"],later["ageSeconds"],later["windows"]),("stale",16,first["windows"]))
        self.assertEqual(receipt.summary(now=99)["state"],"freshness_unknown")
        self.assertNotIn("private-account",repr(later))

    def test_ambiguous_json_cannot_override_account_id(self):
        raw=payload().replace(b'"accountId":',b'"accountId": "other", "accountId":',1)
        self.assertEqual(parse_quota(raw,alias="fixture",
                                     expected_account_id="private-account").state,"invalid_response")

    def test_independently_optional_windows_and_metadata_only(self):
        for hourly,weekly,names in ((10,None,["hourly"]),(None,50,["weekly"]),(None,None,[])):
            with self.subTest(names=names):
                receipt=parse_quota(payload(hourly=hourly,weekly=weekly),alias="work",
                                    expected_account_id="private-account")
                self.assertEqual([window.name for window in receipt.windows],names)
                self.assertEqual(receipt.allowance,hourly if hourly is not None else weekly)

    def test_fresh_partial_window_is_visible_but_cannot_make_an_account_eligible(self):
        with tempfile.TemporaryDirectory() as path:
            cache = QuotaCache(Store(Path(path)/"quota.sqlite"))
            writer = Principal("host",frozenset({"quota.write@quota/human"}))
            viewer = Principal("human",frozenset({"quota.read@quota/human","quota.plan@quota/human"}))
            candidate = CockpitCandidate("work","private-account",frozenset({"model"}),1,True)
            partial = parse_quota(payload(hourly=65,weekly=None),alias="work",expected_account_id="private-account")

            direct = select([partial.observation(models=["model"],priority=1)],provider="codex",
                            model="model",now=101,maximum_age=120)
            self.assertIsNone(direct.account)
            self.assertEqual(direct.reasons,(("work","ALLOWANCE_UNKNOWN"),))
            cache.record(writer,"human",partial,now=101,started_ns=1)
            row, = cache.overview(viewer,"human",now=101)
            self.assertEqual((row["state"],row["needsRefresh"],row["observedAt"]),("partial",True,100))
            self.assertEqual(row["windows"],[{"name":"hourly","remainingPercent":65,"resetAt":110}])
            self.assertEqual(cache.overview(viewer,"human",now=110)[0]["state"],"refresh_required")
            self.assertIsNone(cache.preview_selection(viewer,"human",[candidate],model="model",now=101).account)

            complete = parse_quota(payload(hourly=60,weekly=50,captured=102),alias="work",
                                   expected_account_id="private-account")
            cache.record(writer,"human",complete,now=102,started_ns=2)
            row, = cache.overview(viewer,"human",now=103)
            self.assertEqual((row["state"],row["needsRefresh"],row["observedAt"]),("available",False,102))
            self.assertEqual(cache.preview_selection(viewer,"human",[candidate],model="model",now=103).account,"work")

    def test_legacy_internal_storage_shape_does_not_make_account_eligible(self):
        raw=json.loads(payload())
        raw["quota"]["data"]={"hourly_percentage":100,"weekly_percentage":100}
        receipt=parse_quota(json.dumps(raw).encode(),alias="work",expected_account_id="private-account")
        self.assertEqual((receipt.state,receipt.allowance),("quota_unknown",None))

    def test_quota_projection_scope_replay_and_monotonic_observation_time(self):
        with tempfile.TemporaryDirectory() as path:
            db=Path(path)/'fixture.sqlite'
            writer=Principal("quota-host",frozenset({"quota.write@quota/human"}))
            owner=Principal("human",frozenset({"quota.read@quota/human"}))
            cache=QuotaCache(Store(db))
            def observation(at,hourly):
                return parse_quota(payload(hourly=hourly,captured=at),alias="work",
                                   expected_account_id="private-account")
            cache.record(writer,"human",observation(100,10),now=101)
            cache.record(writer,"human",observation(100,10),now=104)
            with self.assertRaisesRegex(Rejected,"QUOTA_OBSERVATION_CONFLICT"):
                cache.record(writer,"human",observation(100,20),now=104)
            with self.assertRaisesRegex(Rejected,"STALE_OBSERVATION"):
                cache.record(writer,"human",observation(99,50),now=104)
            with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
                cache.record(owner,"human",observation(105,30),now=105)
            reopened=QuotaCache(Store(db))
            with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
                reopened.overview(Principal("foreign",owner.grants),"human",now=200)
            self.assertEqual(reopened.overview(owner,"human",now=105)[0]["ageSeconds"],5)
            later=reopened.overview(owner,"human",now=221)[0]
            self.assertEqual((later["state"],later["observedAt"],later["windows"][0]["remainingPercent"]),
                             ("stale",100,10))
            self.assertNotIn("private-account",repr(later))

    def test_quota_alias_cannot_change_accounts_or_duplicate_one_account(self):
        with tempfile.TemporaryDirectory() as path:
            db = Path(path)/"fixture.sqlite"
            owner = Principal("human",frozenset({"quota.read@quota/human"}))
            writer = Principal("host",frozenset({"quota.write@quota/human"}))
            cache = QuotaCache(Store(db))
            def get(alias, account, captured):
                return parse_quota(payload(account=account,captured=captured),alias=alias,expected_account_id=account)
            cache.record(writer,"human",get("work","private-first-account",100),now=100)
            with self.assertRaisesRegex(Rejected,"^QUOTA_ALIAS_ACCOUNT_MISMATCH$"):
                cache.record(writer,"human",get("work","private-second-account",110),now=110)
            with self.assertRaisesRegex(Rejected,"^QUOTA_ACCOUNT_ALIAS_CONFLICT$"):
                cache.record(writer,"human",get("copy","private-first-account",110),now=110)
            cache.record(writer,"human",get("other","private-second-account",110),now=110)
            self.assertEqual([(r["alias"],r["observedAt"]) for r in cache.overview(owner,"human",now=111)],
                             [("other",110),("work",100)])
            self.assertNotIn(b"private-first-account",db.read_bytes())
            self.assertNotIn(b"private-second-account",db.read_bytes())

    def test_legacy_and_restored_rows_hide_unverified_account_windows(self):
        with tempfile.TemporaryDirectory() as path:
            db = Path(path)/"fixture.sqlite"
            owner = Principal("human",frozenset({"quota.read@quota/human"}))
            writer = Principal("host",frozenset({"quota.write@quota/human"}))
            store = Store(db)
            with store.transaction() as conn:
                conn.execute("""CREATE TABLE cockpit_quota_view (viewer TEXT,alias TEXT,
                             observed_at INTEGER,windows TEXT,PRIMARY KEY(viewer,alias))""")
                conn.execute("INSERT INTO cockpit_quota_view VALUES(?,?,?,?)",
                             ("human","work",100,'[["hourly",95,null]]'))
            cache = QuotaCache(store)
            obs = cache.overview(owner,"human",now=110)[0]
            self.assertEqual((obs["state"],obs["windows"],obs["needsRefresh"]),("account_unverified",[],True))
            capture = parse_quota(payload(captured=100),alias="work",expected_account_id="private-account")
            cache.record(writer,"human",capture,now=110)
            self.assertEqual(cache.overview(owner,"human",now=110)[0]["state"],"refresh_required")
            store.rotate_restored_instance(Principal("restore",frozenset({"checkpoint.restore@system"})))
            self.assertEqual(cache.overview(owner,"human",now=110)[0],obs)

    def test_failed_capture_does_not_refresh_data_or_override_newer_confirmation(self):
        with tempfile.TemporaryDirectory() as path:
            store = Store(Path(path)/"fixture.sqlite")
            owner = Principal("human",frozenset({"quota.read@quota/human"}))
            writer = Principal("host",frozenset({"quota.write@quota/human"}))
            cache = QuotaCache(store)
            receipt = parse_quota(payload(captured=100),alias="work",expected_account_id="private-account")
            cache.record(writer,"human",receipt,now=105,started_ns=100)
            def fail(when, account="private-account", alias="work"):
                cache.record_check_failure(writer,"human",alias=alias,account_id=account,
                                           started_ns=when,state="timeout")
            fail(300,"neighbor-account")
            fail(300,alias="unknown")
            self.assertNotIn("lastCheckFailure",cache.overview(owner,"human",now=105)[0])
            fail(200)
            old = cache.overview(owner,"human",now=105)[0]
            self.assertEqual((old["observedAt"],old["lastCheckFailure"],old["needsRefresh"]),(100,"timeout",True))
            cache.record(writer,"human",receipt,now=106,started_ns=300)
            fail(250)
            self.assertNotIn("lastCheckFailure",cache.overview(owner,"human",now=106)[0])
            self.assertEqual(cache.overview(owner,"human",now=106)[0]["ageSeconds"],6)

    def test_policy_preview_requires_exact_current_account_and_fresh_quota_after_reset(self):
        with tempfile.TemporaryDirectory() as path:
            store = Store(Path(path)/"fixture.sqlite")
            writer = Principal("host",frozenset({"quota.write@quota/human"}))
            planner = Principal("planner",frozenset({"quota.plan@quota/human"}))
            cache = QuotaCache(store)
            models = frozenset({"model"})
            plus = CockpitCandidate("plus","private-plus",models,1,True)
            business = CockpitCandidate("business","private-business",models,2,True)
            excluded = CockpitCandidate("excluded","private-excluded",models,0,True,excluded=True)
            def save(account, stamp, percent, reset, *, weekly=50):
                raw = json.loads(payload(account=account.account_id,captured=stamp,hourly=percent,weekly=weekly))
                raw["quota"]["data"]["hourly"]["resetAt"] = reset
                observation = parse_quota(json.dumps(raw).encode(),alias=account.alias,expected_account_id=account.account_id)
                cache.record(writer,"human",observation,now=stamp,started_ns=stamp)
            def choice(now, candidates=(plus,business,excluded), **args):
                return cache.preview_selection(planner,"human",candidates,model="model",now=now,**args)
            save(plus,100,0,110)
            save(business,100,25,140)
            save(excluded,100,100,140)
            self.assertEqual(choice(105).account,"business")
            self.assertEqual(dict(choice(110).reasons)["plus"],"REFRESH_REQUIRED")
            self.assertIsNone(choice(110,reserved=frozenset({"business"})).account)
            save(plus,111,0,120)
            self.assertEqual(dict(choice(111).reasons)["plus"],"DEPLETED")
            save(plus,112,30,120,weekly=None)
            self.assertEqual(dict(choice(112).reasons)["plus"],"ALLOWANCE_UNKNOWN")
            save(plus,113,30,120)
            self.assertEqual(choice(113).account,"plus")
            cache.record_check_failure(writer,"human",alias="plus",account_id=plus.account_id,
                                       started_ns=114,state="timeout")
            self.assertEqual(choice(114).account,"business")
            self.assertEqual(dict(choice(114).reasons)["plus"],"REFRESH_REQUIRED")
            save(plus,115,30,125)
            self.assertEqual(choice(115).account,"plus")
            wrong = CockpitCandidate("plus","private-wrong-account",models,1,True)
            self.assertIsNone(choice(115,(wrong,)).account)
            logged_out = CockpitCandidate("plus",plus.account_id,models,1,False)
            self.assertEqual(dict(choice(115,(logged_out,)).reasons)["plus"],"AUTH_REQUIRED")
            with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
                cache.preview_selection(writer,"human",(plus,),model="model",now=115)
            store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
            self.assertIsNone(choice(115).account)
            self.assertNotIn("private-plus",repr(choice(115)))

    def test_quota_selection_and_last_slot_reservation_share_one_transaction(self):
        from dreaming_slp.effects import Effects
        from dreaming_slp.kernel import Kernel
        from dreaming_slp.migration import Migrations
        from dreaming_slp.providers import Binding, Leases

        with tempfile.TemporaryDirectory() as path:
            db = Path(path)/"fixture.sqlite"
            store = Store(db)
            cache = QuotaCache(store)
            writer = Principal("host",frozenset({"quota.write@quota/human"}))
            candidate = CockpitCandidate("target","private-account",frozenset({"model"}),1,True)
            capture = parse_quota(payload(captured=100),alias="target",expected_account_id="private-account")
            cache.record(writer,"human",capture,now=100,started_ns=100)
            def setup(run):
                actor = Principal("planner",frozenset({"quota.plan@quota/human",*(f"{name}@run/{run}"
                                                       for name in ("CreateRun","account.lease","StopRun","dispatch","migration.manage"))}))
                kernel = Kernel(store)
                for version,(subject,command,body) in enumerate((
                    ("planner","CreateRun",{"lead":"lead","supervisor":"supervisor","objective":"fixture"}),
                    ("lead","AddTask",{"taskId":"T","criteria":["fixture"],
                                      "contract":{"goal":"local","scope":"local","output":"receipt"}}),
                    ("lead","Assign",{"taskId":"T","peer":"P","reviewer":"reviewer","worktree":"W"+run}),
                    ("worker","ConfirmNativeBinding",{"taskId":"T","provider":"codex","peer":"P",
                                                     "worktree":"W"+run,"thread":"thread"+run,"attempt":1}),
                )):
                    kernel.command(Principal(subject,frozenset({f"{command}@run/{run}"})),run,command,
                                   {"version":version,"generation":1,"key":command,"payload":body})
                return actor,Binding(run,"T","P","W"+run,"codex","thread"+run,"original"+run,1)
            scopes = [setup("A"),setup("B")]
            barrier = Barrier(2)
            def reserve(scope, *, wait=False):
                replica = QuotaCache(Store(db))
                if wait:
                    barrier.wait(timeout=5)
                return replica.reserve_selection(scope[0],"human",scope[1],(candidate,),
                                                 expected_attempt=1,expected_run_generation=1,model="model",now=105,expires=108)
            with ThreadPoolExecutor(2) as pool:
                all_results = list(pool.map(lambda state:reserve(state,wait=True),scopes))
            winner, = [i for i,(_,receipt) in enumerate(all_results) if receipt]
            self.assertEqual(dict(all_results[1-winner][0].reasons)["target"],"LEASE_UNAVAILABLE")
            self.assertEqual(reserve(scopes[winner]),all_results[winner])
            actor,binding = scopes[winner]
            Kernel(store).command(actor,binding.run,"StopRun",{"version":4,"generation":1,"key":"stop","payload":{}})
            with self.assertRaisesRegex(Rejected,"STALE_GENERATION|STOPPED"):
                reserve(scopes[winner])
            self.assertTrue(Leases(store).release(actor,replace(binding,account="target"),all_results[winner][1]))
            actor,binding = scopes[1-winner]
            claim = Effects(store).claim(actor,"run/"+binding.run)
            self.assertIsNotNone(claim)
            with self.assertRaisesRegex(Rejected,"^MIGRATION_RECONCILIATION_REQUIRED$"):
                reserve(scopes[1-winner])
            Effects(store).confirm(actor,claim,"not_applied")
            _, ticket = reserve(scopes[1-winner])
            self.assertIsNotNone(ticket)
            Migrations(store).begin(actor,binding,target_account="target",session_epoch=2,
                                    operation_key="one",reservation=ticket,now=106)
            alternate = CockpitCandidate("alternate","other-account",frozenset({"model"}),2,True)
            cache.record(writer,"human",parse_quota(payload(captured=100,account="other-account"),
                alias="alternate",expected_account_id="other-account"),now=100,started_ns=101)
            with self.assertRaisesRegex(Rejected,"^MIGRATION_RECONCILIATION_REQUIRED$"):
                cache.reserve_selection(actor,"human",binding,(candidate,alternate),
                                        expected_attempt=1,expected_run_generation=1,model="model",now=109,expires=112)
            preview, mode = cache.preview_observed_reservations(actor,"human",(candidate,alternate),model="model",now=109)
            self.assertEqual((preview.account,mode),("alternate","OBSERVED_ONLY"))
            self.assertEqual(dict(preview.reasons)["target"],"LEASE_UNAVAILABLE")
            third,third_binding = setup("C")
            decision, receipt = cache.reserve_selection(third,"human",third_binding,(candidate,alternate),
                                        expected_attempt=1,expected_run_generation=1,model="model",now=109,expires=112)
            self.assertEqual(dict(decision.reasons)["target"],"LEASE_UNAVAILABLE")
            self.assertEqual(decision.account,"alternate")
            self.assertIsNotNone(receipt)
