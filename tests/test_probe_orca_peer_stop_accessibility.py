from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import probe_orca_peer_stop_accessibility as proof

RUN = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


class OrcaPeerStopAccessibilityTest(unittest.TestCase):
    def test_owned_window_receipt_is_exact_and_scope_is_rechecked_after_ui(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            exe = root/"System32/WindowsPowerShell/v1.0/powershell.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            panel = {"pluginKey":proof.KEY,"kind":"panel","panelId":"slp-control"}
            for code, raw, final_identity, mode, expected in (
                (0,b"STOP_DIALOG_UIA_MATCHED",True,"confirm",None),
                (0,b"STOP_AFTER_UIA_MATCHED",True,"confirm","UIA_RESULT_UNCONFIRMED"),
                (0,b"STOP_AFTER_UIA_MATCHED",True,"after",None),
                (0,b"STOP_AFTER_UIA_MATCHED",False,"after","OWNED_WINDOW_UNCONFIRMED"),
                (6,b"",True,"cancel","EXACT_CONFIRMATION_SCOPE_UNCONFIRMED"),
            ):
                with (self.subTest(mode=mode,code=code),patch.object(proof,"_rpc"),
                      patch.object(proof,"_ok",return_value=panel),
                      patch.object(proof,"restore_fixture_window",return_value=123),
                      patch.object(proof.subprocess,"run",return_value=CompletedProcess([],code,raw)) as proc):
                    checks = iter((True,True,final_identity))
                    self.assertEqual(proof.observe_peer_stop(Path("orca"),{"SystemRoot":str(root)},17,
                        RUN,OTHER,mode,identity=lambda:next(checks)),expected)
                    self.assertEqual(proc.call_args.args[0][-5:],["123","17",RUN,OTHER,mode])

    def test_reject_same_run_without_opening_panel(self):
        with patch.object(proof,"_rpc") as rpc:
            self.assertEqual(proof.observe_peer_stop(Path("orca"),{},17,RUN,RUN,"confirm",
                identity=lambda:True),"SCOPE_UNCONFIRMED")
            rpc.assert_not_called()
