import json
from pathlib import Path
import sys
import tempfile
import unittest

from dreaming_slp.accounts import select
from dreaming_slp.cockpit import CockpitQuota, parse_quota
from dreaming_slp.store import Rejected


def payload(status="available", hourly=10, weekly=50):
    return json.dumps({"accountId":"private-account","quota":{"status":status,"data":{
        "hourly_percentage":hourly,"weekly_percentage":weekly,"hourly_reset_time":110,
        "raw_data":{"credential":"must-not-escape"}
    }}}).encode()


class CockpitTests(unittest.TestCase):
    def test_both_windows_gate_eligibility_and_reset_does_not_imply_allowance(self):
        result = parse_quota(payload(hourly=0),alias="work",observed_at=100)
        self.assertEqual((result.allowance,result.reset_at),(0,110))
        self.assertIsNone(select([result.observation(models=["model"],priority=1)],
                                 provider="codex",model="model",now=111,maximum_age=60).account)
        self.assertNotIn("private-account",repr(result))
        self.assertNotIn("must-not-escape",repr(result))

    def test_cached_or_invalid_status_never_claims_available_quota(self):
        cases = [(payload(status="stale"),100,"stale"),(payload(),None,"freshness_unknown"),
                 (payload(weekly=True),100,"quota_unknown")]
        for raw,time,status in cases:
            with self.subTest(state=status):
                result = parse_quota(raw,alias="work",observed_at=time)
                self.assertEqual(result.state,status)
                self.assertIsNone(result.allowance)

    def test_cli_scope_is_read_only_and_raw_payload_is_not_returned(self):
        with tempfile.TemporaryDirectory() as path:
            fixture = ("import sys; assert sys.argv[1:]==['account','quota','codex','local-reference','--json'];"
                       f"sys.stdout.buffer.write({payload()!r})")
            probe = CockpitQuota((sys.executable, "-c", fixture),directory=Path(path),home=Path(path))
            self.assertEqual(probe.read("local-reference",alias="fixture",observed_at=1).allowance,10)
            with self.assertRaisesRegex(Rejected,"VALIDATION"):
                probe.read("--refresh",alias="fixture",observed_at=1)
