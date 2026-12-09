"""E02–E04 independent Linux fixture; no real provider/auth or desktop evidence."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.cockpit import CockpitCandidate, QuotaCache, parse_quota
from dreaming_slp.kernel import Kernel
from dreaming_slp.migration import Migrations
from dreaming_slp.providers import Binding
from dreaming_slp.store import Principal, Rejected, Store


class ReviewFailoverIntegration(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "state.sqlite")
        self.kernel = Kernel(self.store)
        self.migration = Migrations(self.store)
        self.subjects = {
            "human": {"CreateRun", "StopRun", "read"},
            "lead": {"AddTask", "Assign", "RequestRevision", "AcceptTask", "CompleteRun"},
            "peer": {"Handback"}, "reviewer": {"Review", "VerifyRun"},
            "adapter": {"ConfirmNativeBinding", "migration.manage", "migration.attest", "account.lease"},
        }
        self.seq = 0
        self.send("human","CreateRun",lead="lead",supervisor="supervisor",objective="Fixture: revise a benign text artifact")
        self.send("lead","AddTask",taskId="task",criteria=["exact"],
                  contract={"goal":"revise","scope":"isolated","output":"text"})
        self.send("lead","Assign",taskId="task",peer="peer",reviewer="reviewer",worktree="test-tree")
        self.native = Binding("R","task","peer","test-tree","codex","test-thread","source",1)
        self.bind(1)

    def actor(self, name):
        return Principal(name, frozenset(f"{op}@run/R" for op in self.subjects[name]))

    def send(self, actor, command, **payload):
        result = self.kernel.command(self.actor(actor),"R",command,
                     {"version":self.seq,"generation":1,"key":f"command-{self.seq}","payload":payload})
        self.seq = result["sequence"]
        return result

    def bind(self, attempt, thread="test-thread"):
        return self.send("adapter","ConfirmNativeBinding",taskId="task",peer="peer",worktree="test-tree",
                         provider="codex",thread=thread,attempt=attempt)

    def reject_and_revise(self):
        self.send("peer","Handback",taskId="task",attempt=1,digest="1"*64,evidence=["before"])
        self.send("reviewer","Review",taskId="task",attempt=1,digest="1"*64,checks={"exact":False},findings=["fixture"])
        self.send("lead","RequestRevision",taskId="task",attempt=1,digest="1"*64)
        self.bind(2)

    def attempt_history(self, attempt):
        return Kernel(Store(self.store.path)).attempt_timeline(self.actor("human"),"R",
                                                              {"taskId":"task","attempt":attempt})

    def test_reviewer_rework_and_migration_keep_binding_through_final_review(self):
        self.reject_and_revise()
        adapter = self.actor("adapter")
        move = self.migration.begin(adapter,self.native,target_account="target",session_epoch=2,operation_key="one")
        observed = replace(self.native,account="target",generation=2)
        # Readback is synthetic. Never treat this as live evidence of provider auth or retained context.
        self.assertEqual(self.migration.commit(adapter,move["migrationId"],observed,
                         marker_equal=True,native_readback=True)["verdict"],"native_verified")
        self.send("peer","Handback",taskId="task",attempt=2,digest="2"*64,evidence=["after"])
        with self.assertRaisesRegex(Rejected, "REJECT_STALE_REVIEW"):
            self.send("reviewer","Review",taskId="task",attempt=1,digest="1"*64,checks={"exact":True})
        self.send("reviewer","Review",taskId="task",attempt=2,digest="2"*64,checks={"exact":True})
        self.send("lead","AcceptTask",taskId="task",attempt=2,digest="2"*64)
        task = self.store.snapshot(self.actor("human"),"run/R")["state"]["tasks"]["task"]
        self.assertEqual(task["status"],"ACCEPTED")
        self.assertEqual(task["binding"]["thread"],self.native.thread)
        self.assertEqual([item["digest"] for item in task["history"]],["1"*64,"2"*64])
        first,second = self.attempt_history(1),self.attempt_history(2)
        self.assertEqual(first["migrationOutcomes"]["native"],0)
        self.assertEqual(second["migrationOutcomes"]["native"],1)
        self.assertEqual(second["migrationOutcomes"]["pendingUnconfirmed"],0)
        for value in (move["migrationId"],self.native.account,self.native.thread,"target"):
            self.assertNotIn(value,repr(second))

    def test_review_cannot_close_until_leased_native_move_settles(self):
        adapter = self.actor("adapter")
        observed = replace(self.native, account="target", generation=2)
        ticket = self.migration.leases.acquire(adapter, replace(observed, generation=1), now=10, expires=40)
        move = self.migration.begin(adapter, self.native, target_account="target", session_epoch=2,
                                    operation_key="native-move", reservation=ticket, now=11)
        self.send("peer", "Handback", taskId="task", attempt=1, digest="1"*64, evidence=["candidate"])
        self.send("reviewer", "Review", taskId="task", attempt=1, digest="1"*64, checks={"exact":True})
        with self.assertRaisesRegex(Rejected, "^MIGRATION_RECONCILIATION_REQUIRED$"):
            self.send("lead", "AcceptTask", taskId="task", attempt=1, digest="1"*64)
        reopened = Store(self.store.path)
        state = Kernel(reopened).goal_progress(self.actor("human"), "R")
        self.assertEqual(state["status"], "WAITING_ACCOUNT_MOVE")
        self.assertEqual((state["sequence"],state["acceptedTaskCount"]), (self.seq,0))
        self.assertNotIn(move["migrationId"], repr(state))
        self.assertEqual(Migrations(reopened).commit(adapter, move["migrationId"], observed,
                         marker_equal=True, native_readback=True, now=12),
                         {"state":"completed","verdict":"native_verified"})
        self.assertEqual(self.send("lead", "AcceptTask", taskId="task", attempt=1, digest="1"*64)["data"]["status"],
                         "ACCEPTED")
        self.assertEqual(Kernel(reopened).goal_progress(self.actor("human"),"R")["status"], "NEEDS_VERIFICATION")

    def test_older_accepted_task_cannot_hide_a_fenced_leased_move(self):
        adapter = self.actor("adapter")
        observed = replace(self.native, account="target", generation=2)
        ticket = self.migration.leases.acquire(adapter, replace(observed, generation=1), now=10, expires=40)
        move = self.migration.begin(adapter, self.native, target_account="target", session_epoch=2,
                                    operation_key="older-move", reservation=ticket, now=11)
        self.migration.commit(adapter, move["migrationId"], observed, marker_equal=True,
                              native_readback=True, now=12)
        self.send("peer", "Handback", taskId="task", attempt=1, digest="1"*64, evidence=["candidate"])
        self.send("reviewer", "Review", taskId="task", attempt=1, digest="1"*64, checks={"exact":True})
        self.send("lead", "AcceptTask", taskId="task", attempt=1, digest="1"*64)
        candidate = self.kernel._accepted_digest(self.store.snapshot(self.actor("human"),"run/R")["state"])
        self.send("reviewer", "VerifyRun", candidate=candidate, checks={"integration":True}, evidence=["fixture"])
        self.assertEqual(self.kernel.goal_progress(self.actor("human"),"R")["status"], "READY_FOR_LEAD")
        # Model a durable row written by an older runtime that could accept
        # the Task first and then fence the migration's late callback.
        with self.store.transaction() as db:
            db.execute("UPDATE provider_moves SET state='fenced',verdict=NULL,observed=NULL WHERE id=?",
                       (move["migrationId"],))
        with self.assertRaisesRegex(Rejected, "^MIGRATION_RECONCILIATION_REQUIRED$"):
            self.send("lead", "CompleteRun", candidate=candidate)
        view = Kernel(Store(self.store.path)).goal_progress(self.actor("human"),"R")
        self.assertEqual((view["status"],view["acceptedTaskCount"]), ("WAITING_ACCOUNT_MOVE",1))
        self.assertEqual(view["sequence"],self.seq)

    def test_old_attempt_callback_cannot_be_installed_in_rework(self):
        adapter = self.actor("adapter")
        move = self.migration.begin(adapter,self.native,target_account="target",session_epoch=2,operation_key="one")
        self.reject_and_revise()
        observed = replace(self.native,account="target",generation=2)
        self.assertEqual(self.migration.commit(adapter,move["migrationId"],observed,
                         marker_equal=True,native_readback=True),{"state":"fenced","verdict":None})
        self.assertEqual(self.attempt_history(1)["migrationOutcomes"]["fenced"],1)
        self.assertEqual(self.attempt_history(2)["migrationOutcomes"]["fenced"],0)
        with self.store.transaction() as db:
            db.execute("UPDATE provider_moves SET attempt=NULL WHERE id=?", (move["migrationId"],))
        self.assertEqual(self.attempt_history(1)["migrationOutcomes"]["legacyUnattributed"],1)
        self.assertEqual(self.attempt_history(2)["migrationOutcomes"]["fenced"],0)


    def test_stop_before_reset_blocks_late_reservation_after_restart(self):
        writer = Principal("observer", frozenset({"quota.write@quota/human"}))
        scoped = self.actor("adapter")
        actor = Principal(scoped.subject, scoped.grants | {"quota.plan@quota/human"})
        target = CockpitCandidate("target", "fixture-target", frozenset({"model"}), 0, True)
        cache = QuotaCache(self.store)

        def observe(cache, when, remaining, reset):
            raw = json.dumps({"platform": "codex", "accountId": target.account_id, "quota": {
                "status": "available", "updatedAt": when, "data": {
                    "hourly": {"remainingPercent": remaining, "resetAt": reset},
                    "weekly": {"remainingPercent": 50}}}}).encode()
            cache.record(writer, "human", parse_quota(raw, alias=target.alias,
                         expected_account_id=target.account_id), now=when, started_ns=when)

        def reserve(cache, now, generation=1):
            return cache.reserve_selection(actor, "human", self.native, (target,), expected_attempt=1,
                                           expected_run_generation=generation, model="model",
                                           now=now, expires=now+20)

        observe(cache, 100, 0, 110)
        decision, ticket = reserve(cache, 110)
        self.assertIsNone(ticket)
        self.assertEqual(dict(decision.reasons)["target"], "REFRESH_REQUIRED")
        self.send("human", "StopRun")
        reopened = Store(self.store.path)
        cache = QuotaCache(reopened)
        observe(cache, 111, 50, 130)
        with self.assertRaisesRegex(Rejected, "^STALE_GENERATION$"):
            reserve(cache, 111)
        snapshot = reopened.snapshot(self.actor("human"), "run/R")
        with self.assertRaisesRegex(Rejected, "^STOPPED$"):
            reserve(cache, 111, generation=snapshot["generation"])
        with reopened.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM provider_leases").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM provider_moves").fetchone()[0], 0)

    def _stop_after_reservation(self, *, move_started):
        actor = self.actor("adapter")
        reserved = replace(self.native, account="target")
        ticket = self.migration.leases.acquire(actor, reserved, now=100, expires=110)
        move = self.migration.begin(actor, self.native, target_account="target", session_epoch=2,
               operation_key="pending", reservation=ticket, now=101) if move_started else None
        self.send("human", "StopRun")
        reopened = Store(self.store.path)
        migration = Migrations(reopened)

        if move:
            observed = replace(reserved, generation=2)
            self.assertEqual(migration.commit(actor, move["migrationId"], observed,
                             marker_equal=True, native_readback=True, now=102),
                             {"state": "fenced", "verdict": None})
            with self.assertRaisesRegex(Rejected, "^STOPPED$"):
                migration.reconcile_unchanged(actor, "R", move["migrationId"],
                    lambda *_: self.fail("ordinary post-Stop reconciliation must not call native"))
        else:
            with self.assertRaisesRegex(Rejected, "^STOPPED$"):
                migration.begin(actor, self.native, target_account="target", session_epoch=2,
                                operation_key="late", reservation=ticket, now=102)
        self.assertTrue(migration.leases.release(actor, reserved, ticket))

        other = Principal("other", frozenset({"CreateRun@run/Second", "account.lease@run/Second"}))
        Kernel(reopened).command(other, "Second", "CreateRun", {
            "version": 0, "generation": 1, "key": "create",
            "payload": {"lead": "lead", "supervisor": "supervisor", "objective": "capacity fixture"}})
        def next_lease(account):
            return migration.leases.acquire(other, replace(reserved, run="Second", account=account),
                                            now=111, expires=130)
        if move:
            with self.assertRaisesRegex(Rejected, "^LEASE_UNAVAILABLE$"):
                next_lease("target")
        else:
            self.assertEqual(next_lease("target").expires, 130)
        self.assertEqual(next_lease("independent").expires, 130)

    def test_stop_after_reservation_allows_releasing_unstarted_target(self):
        self._stop_after_reservation(move_started=False)

    def test_stop_during_move_holds_uncertain_target_after_late_callback(self):
        self._stop_after_reservation(move_started=True)


    def test_verified_reset_reserves_failback_using_run_generation_not_native_epoch(self):
        writer = Principal("observer",frozenset({"quota.write@quota/human"}))
        scoped = self.actor("adapter")
        actor = Principal(scoped.subject,scoped.grants | {"quota.plan@quota/human"})
        source = CockpitCandidate("source","fixture-source",frozenset({"model"}),1,True)
        target = CockpitCandidate("target","fixture-target",frozenset({"model"}),1,True)
        excluded = CockpitCandidate("excluded","fixture-excluded",frozenset({"model"}),0,True,excluded=True)
        fallback = CockpitCandidate("fallback","fixture-fallback",frozenset({"model"}),2,True)
        cache = QuotaCache(self.store)

        def capture(candidate, when, remaining, reset):
            raw = json.dumps({"platform":"codex","accountId":candidate.account_id,"quota":{
                "status":"available","updatedAt":when,"data":{
                    "hourly":{"remainingPercent":remaining,"resetAt":reset},
                    "weekly":{"remainingPercent":50}}}}).encode()
            observation = parse_quota(raw,alias=candidate.alias,expected_account_id=candidate.account_id)
            cache.record(writer,"human",observation,now=when,started_ns=when)

        def reserve(binding, candidates, now, run_generation=1):
            return cache.reserve_selection(actor,"human",binding,candidates,expected_attempt=1,
                                           expected_run_generation=run_generation,model="model",
                                           now=now,expires=now+20)

        capture(source,100,0,110)
        capture(target,100,50,125)
        _, outgoing = reserve(self.native,(target,),101)
        self.assertIsNotNone(outgoing)
        move = self.migration.begin(actor,self.native,target_account="target",session_epoch=2,
                                    operation_key="out",reservation=outgoing,now=102)
        current = replace(self.native,account="target",generation=2)
        self.assertEqual(self.migration.commit(actor,move["migrationId"],current,
                         marker_equal=True,native_readback=True,now=103)["verdict"],"native_verified")

        restarted = Store(self.store.path)
        cache, migration = QuotaCache(restarted), Migrations(restarted)
        capture(target,110,0,122)
        capture(excluded,110,100,125)
        capture(fallback,110,0,127)
        alternates = (fallback, source, excluded)
        decision, ticket = reserve(current,alternates,110)
        self.assertIsNone(ticket)
        self.assertEqual(decision.state,"WAITING_FOR_ACCOUNT")
        self.assertEqual(dict(decision.reasons), {"source":"REFRESH_REQUIRED", "fallback":"DEPLETED", "excluded":"EXCLUDED"})
        capture(excluded,111,100,125)
        capture(source,111,0,116)
        decision, ticket = reserve(current,alternates,111)
        self.assertIsNone(ticket)
        self.assertEqual(dict(decision.reasons)["source"],"DEPLETED")
        self.assertEqual(decision.state,"WAITING_FOR_ACCOUNT")
        with restarted.read_snapshot() as db:
            self.assertEqual(db.execute(
                "SELECT account FROM provider_leases WHERE account != 'target' AND expires > 111").fetchall(), [])
        capture(fallback,116,50,130)
        capture(source,116,50,130)
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            reserve(current,alternates,116,run_generation=2)
        with self.assertRaisesRegex(Rejected,"^STALE_MIGRATION_SOURCE$"):
            reserve(replace(current,generation=1),alternates,116)
        decision, ticket = reserve(current,alternates,116)
        self.assertEqual(decision.account,"source")
        self.assertIsNotNone(ticket)
        self.assertEqual(reserve(current,alternates,117)[1],ticket)
        def failback():
            return migration.begin(actor,current,target_account="source",session_epoch=3,operation_key="back",
                                   reservation=ticket,now=117)
        back = failback()
        self.assertEqual(failback(), back)
        returned = replace(self.native,generation=3)
        self.assertEqual(migration.commit(actor,back["migrationId"],returned,marker_equal=True,
                         native_readback=True,now=118),{"state":"completed","verdict":"native_verified"})
        with self.assertRaisesRegex(Rejected,"^STALE_MIGRATION_SOURCE$"):
            reserve(current,alternates,118)
        with restarted.read_snapshot() as db:
            rows = [tuple(row) for row in db.execute("SELECT operation_key, account FROM provider_moves ORDER BY operation_key")]
            self.assertEqual(rows, [("back", "source"), ("out", "target")])
        snapshot = restarted.snapshot(self.actor("human"),"run/R")
        self.assertEqual(snapshot["generation"],1)
        self.assertEqual(snapshot["state"]["tasks"]["task"]["binding"],
                         {"peer":"peer","worktree":"test-tree","thread":"test-thread","provider":"codex"})
