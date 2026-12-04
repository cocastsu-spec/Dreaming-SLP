import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.paseo import PaseoProbe, launch_receipt
from dreaming_slp.store import Rejected


class PaseoTests(unittest.TestCase):
    def test_real_child_diagnostic_does_not_export_daemon_details(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            work.mkdir()
            fixture = ("import json,sys; assert sys.argv[1:]==['provider','diagnostic','codex','--json'];"
                       "print(json.dumps({'provider':'codex','diagnostic':'private-host/home'}))")
            probe = PaseoProbe((sys.executable,"-c",fixture), directory=work, home=root)
            result = probe.diagnostic("codex")
            self.assertEqual(result.transport,"diagnostic_received")
            self.assertEqual(result.native_inference,"unverified")
            self.assertNotIn("private-host", repr(result))
            with self.assertRaisesRegex(Rejected, "PASEO_UNSUPPORTED_PROVIDER"):
                probe.diagnostic("unsupported")

    def test_paseo_ack_cannot_be_substituted_for_thread_proof(self):
        with TemporaryDirectory() as tmp:
            receipt = {"provider":"codex","cwd":tmp,"agentId":"paseo-1","status":"running","title":"private"}
            summary = launch_receipt(json.dumps(receipt).encode(), provider="codex", expected_cwd=tmp)
            self.assertIsNone(summary["nativeThread"])
            self.assertNotIn("title", summary)
            with self.assertRaisesRegex(Rejected, "PASEO_WORKTREE_MISMATCH"):
                launch_receipt(json.dumps({**receipt,"cwd":"."}).encode(), provider="codex", expected_cwd=tmp)
