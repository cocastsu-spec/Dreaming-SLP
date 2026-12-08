from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import probe_orca_folder_task as probe

RUN = "b3871bed-c512-4bcd-ac4f-054711ea7f95"


class InstalledTaskProbeTests(unittest.TestCase):
    def test_run_discovery_never_creates_database_and_limits_receipt(self):
        with TemporaryDirectory() as root:
            profile = Path(root).resolve()
            data = profile / "dreaming-slp-runtime-v1"
            store = data / "dreaming-slp.sqlite"
            self.assertEqual(probe.runs_at(profile), [])
            self.assertFalse(data.exists())
            data.mkdir()
            self.assertEqual(probe.runs_at(profile), [])
            self.assertFalse(store.exists())
            db = sqlite3.connect(store)
            try:
                with db:
                    db.execute("CREATE TABLE aggregates(stream TEXT)")
                    db.executemany("INSERT INTO aggregates VALUES (?)", [
                        ("bot/fixture",), ("run/" + RUN,), ("run/" + RUN,),
                        ("run/00000000-0000-0000-0000-000000000000",),
                    ])
                self.assertEqual(len(probe.runs_at(profile)), 2)
            finally:
                db.close()

    def test_uses_only_normal_restart_and_real_panel_actions(self):
        for is_dev in (False, True):
            with self.subTest(is_dev=is_dev), TemporaryDirectory() as root:
                temp = Path(root).resolve()
                capture, prepare = Mock(), Mock(return_value=True)
                restart = (0,{"ok":True,"result":{"pluginKey":probe.KEY,
                    "plugin":{"pluginKey":probe.KEY,"isDev":is_dev,"hasWorker":True}}})
                state = {"state":{"objective":probe.OBJECTIVE}}
                with patch.object(probe,"inspect_folder_install",return_value=probe.INSTALL_PASS), \
                     patch.object(probe,"runs_at",side_effect=[[],[],[RUN]]), \
                     patch.object(probe,"_panel_result",return_value=True), \
                     patch.object(probe,"shot_issue",return_value=None), \
                     patch.object(probe,"_owner_snapshot",return_value=state), \
                     patch.object(probe,"_rpc",return_value=restart) as rpc, \
                     patch.object(probe,"inspect_task_form",return_value=probe.PASS) as submit:
                    status = probe.inspect_folder_task("cli",{},temp,candidate="a"*40,
                                                       prepare=prepare,capture=capture)
                rpc.assert_called_once_with("cli",{},"plugin","restart",probe.KEY)
                self.assertEqual(capture.call_args_list[1].args[1][-1],{"press":{"text":"Dùng Python này"}})
                if is_dev:
                    self.assertEqual(status,"FOLDER_TASK_INSTALLED_RESTART_UNCONFIRMED")
                    submit.assert_not_called()
                else:
                    self.assertEqual(status,probe.PASS)
                    self.assertEqual(capture.call_args_list[-1].args[1][-1],{"press":{"text":"Tạo mục tiêu"}})
                    self.assertIsNone(submit.call_args.args[0])
                    self.assertEqual(submit.call_args.kwargs["existing_run"],RUN)
