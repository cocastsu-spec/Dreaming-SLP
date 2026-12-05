from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.codex_quota import CODEX_VERSION, QuotaRead, recovery_gate
from dreaming_slp.kernel import Kernel
from dreaming_slp.providers import Binding, Leases
from dreaming_slp.store import Principal, Rejected, Store


class CodexQuotaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "state.sqlite")
        self.actor = Principal("owner", frozenset({"CreateRun@run/R", "StopRun@run/R", "account.lease@run/R"}))
        self.kernel = Kernel(self.store)
        self.kernel.command(self.actor, "R", "CreateRun", {"version": 0, "generation": 1, "key": "create",
                            "payload": {"lead": "L", "supervisor": "S", "objective": "quota fixture"}})
        self.leases = Leases(self.store)
        self.binding = Binding("R", "T", "P", "W", "codex", "provider-thread", "alias-a", 1)
        self.receipt = self.leases.acquire(self.actor, self.binding, now=1, expires=180)
        self.read = QuotaRead(self.binding, self.receipt, "verified-account-a", 9, 102, CODEX_VERSION)

    @staticmethod
    def full(allowed, *, account="verified-account-a", request_id=9):
        return {"id": request_id, "result": {"accountId": account, "ordinaryUsageAllowed": allowed,
                "rateLimits": {"primary": {"usedPercent": 10, "resetsAt": 100}}}}

    def gate(self, message, *, read=None, current=None, receipt=None, now=105):
        with self.store.transaction() as db:
            return recovery_gate(self.leases, self.actor, current=current or self.binding,
                                 reservation=receipt or self.receipt, read=read or self.read,
                                 raw=json.dumps(message).encode(), wait_started_at=100, received_at=104,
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
        self.kernel.command(self.actor, "R", "StopRun", {"version": 1, "generation": 1, "key": "stop", "payload": {}})
        with self.assertRaisesRegex(Rejected, "STALE_GENERATION|STOPPED"):
            self.gate(self.full(True, account="verified-account-b"), current=next_account,
                      receipt=next_receipt, read=fresh)

    def test_old_read_or_wrong_version_does_not_satisfy_new_wait(self):
        self.assertEqual(self.gate(self.full(True), read=replace(self.read, requested_at=99)), "WAIT_STALE")
        self.assertEqual(self.gate(self.full(True), now=133), "WAIT_STALE")
        self.assertEqual(self.gate(self.full(True), read=replace(self.read, runtime_version="0.173.0")),
                         "WAIT_UNSUPPORTED_VERSION")
