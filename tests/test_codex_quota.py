from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.codex_quota import CODEX_VERSION, QUOTA_RPC_METHOD, QuotaRead, recovery_gate
from dreaming_slp.kernel import Kernel
from dreaming_slp.providers import Binding, Leases
from dreaming_slp.store import Principal, Rejected, Store


class CodexQuotaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "state.sqlite")
        self.actor = Principal("owner", frozenset(f"{x}@run/R" for x in
                               ("CreateRun","StopRun","StopPeer","account.lease")))
        self.kernel = Kernel(self.store)
        self.kernel.command(self.actor, "R", "CreateRun", {"version": 0, "generation": 1, "key": "create",
                            "payload": {"lead": "L", "supervisor": "S", "objective": "quota fixture"}})
        self.leases = Leases(self.store)
        self.binding = Binding("R", "T", "P", "W", "codex", "provider-thread", "alias-a", 1)
        lead = Principal("L", frozenset({"AddTask@run/R","Assign@run/R"}))
        worker = Principal("worker", frozenset({"ConfirmNativeBinding@run/R"}))
        self.command(lead, "AddTask", 1, {"taskId":"T","criteria":["fixture"],
                     "contract":{"goal":"target","scope":"local","output":"receipt"}})
        self.command(lead, "Assign", 2, {"taskId":"T","peer":"P","reviewer":"reviewer","worktree":"W"})
        self.command(worker, "ConfirmNativeBinding", 3, {"taskId":"T","provider":"codex","peer":"P",
                     "thread":"provider-thread","worktree":"W","attempt":1})
        self.receipt = self.leases.acquire(self.actor, self.binding, now=1, expires=180)
        self.rpc_session = object()
        self.read = QuotaRead(self.binding, self.receipt, "verified-account-a", 9, 102, CODEX_VERSION, 1,
                             self.rpc_session, QUOTA_RPC_METHOD)

    def command(self, actor, action, version, payload):
        return self.kernel.command(actor, "R", action, {"version":version,"generation":1,
                                   "key":action,"payload":payload})

    @staticmethod
    def full(allowed, *, account="verified-account-a", request_id=9):
        return {"id": request_id, "result": {"accountId": account, "ordinaryUsageAllowed": allowed,
                "rateLimits": {"primary": {"usedPercent": 10, "resetsAt": 100}}}}

    def gate(self, message, *, read=None, current=None, receipt=None, now=105, response_session=None):
        with self.store.transaction() as db:
            return recovery_gate(self.leases, self.actor, current=current or self.binding,
                                 reservation=receipt or self.receipt, read=read or self.read,
                                 raw=json.dumps(message).encode(), wait_started_at=100, received_at=104,
                                 response_session=self.rpc_session if response_session is None else response_session,
                                 now=now, connection=db)

    def test_only_affirmative_full_matching_read_confirms_usage(self):
        self.assertEqual(self.gate(self.full(True)), "USAGE_CONFIRMED")
        for flag, expected in ((False, "WAIT_DEPLETED"), (None, "WAIT_UNKNOWN_USAGE"), (1, "WAIT_UNKNOWN_USAGE")):
            self.assertEqual(self.gate(self.full(flag)), expected)
        self.assertEqual(self.gate({"method": "account/rateLimits/updated",
                                    "params": {"rateLimits": {"primary": {"usedPercent": 10}}}}), "WAIT_NO_FULL_REPLY")
        self.assertEqual(self.gate(self.full(True, account=None)), "WAIT_ACCOUNT_UNVERIFIED")
        self.assertEqual(self.gate(self.full(True, account="wrong")), "WAIT_ACCOUNT_UNVERIFIED")
        self.assertEqual(self.gate(self.full(True, request_id=9.0)), "WAIT_NO_FULL_REPLY")

    def test_late_response_cannot_cross_lease_rotation_account_switch_or_stop(self):
        rotated = self.leases.renew(self.actor, self.binding, self.receipt, now=103, expires=200)
        self.assertEqual(self.gate(self.full(True), receipt=rotated), "WAIT_CONTEXT_CHANGED")
        with self.assertRaisesRegex(Rejected, "MIGRATION_LEASE_UNAVAILABLE"):
            self.gate(self.full(True))
        next_account = replace(self.binding, account="alias-b")
        next_receipt = self.leases.acquire(self.actor, next_account, now=103, expires=180)
        self.assertEqual(self.gate(self.full(True), current=next_account, receipt=next_receipt), "WAIT_CONTEXT_CHANGED")
        fresh = replace(self.read, binding=next_account, lease=next_receipt, verified_account_id="verified-account-b",
                        requested_at=103)
        self.assertEqual(self.gate(self.full(True, account="verified-account-b"), current=next_account,
                                   receipt=next_receipt, read=fresh), "USAGE_CONFIRMED")
        self.command(self.actor, "StopRun", 4, {})
        with self.assertRaisesRegex(Rejected, "STALE_GENERATION|STOPPED"):
            self.gate(self.full(True, account="verified-account-b"), current=next_account,
                      receipt=next_receipt, read=fresh)

    def test_a_peer_stop_blocks_usage_even_when_the_run_and_lease_remain_active(self):
        self.assertEqual(self.gate(self.full(True)), "USAGE_CONFIRMED")
        self.command(self.actor, "StopPeer", 4, {"taskId":"T","peer":"P","attempt":1})
        with self.store.transaction() as db:
            self.leases.assert_active(self.actor, self.binding, self.receipt, now=105, connection=db)
        self.assertEqual(self.gate(self.full(True)), "WAIT_TASK_NOT_ACTIVE")

    def test_old_read_or_wrong_version_does_not_satisfy_new_wait(self):
        self.assertEqual(self.gate(self.full(True), read=replace(self.read, attempt=2)), "WAIT_CONTEXT_CHANGED")
        self.assertEqual(self.gate(self.full(True), read=replace(self.read, requested_at=99)), "WAIT_STALE")
        self.assertEqual(self.gate(self.full(True), now=133), "WAIT_STALE")
        self.assertEqual(self.gate(self.full(True), read=replace(self.read, runtime_version="0.173.0")),
                         "WAIT_UNSUPPORTED_VERSION")

    def test_recycled_ids_and_other_methods_cannot_supply_a_full_quota_reply(self):
        reply = self.full(True)
        self.assertEqual(self.gate(reply, response_session=object()), "WAIT_CONTEXT_CHANGED")
        self.assertEqual(self.gate(reply, read=replace(self.read, rpc_session=None)), "WAIT_CONTEXT_CHANGED")
        wrong = replace(self.read, rpc_method="account/read")
        self.assertEqual(self.gate(reply, read=wrong), "WAIT_CONTEXT_CHANGED")
        self.assertEqual(self.gate(reply), "USAGE_CONFIRMED")
