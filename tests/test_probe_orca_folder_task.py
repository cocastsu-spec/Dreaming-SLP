import json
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

    def test_failure_readback_reports_only_fixture_selection_categories(self):
        with TemporaryDirectory() as root:
            profile = Path(root).resolve()
            storage = profile / "plugins-data" / probe.KEY / "storage.json"
            instance = "a" * 32
            self.assertEqual(probe.selection_readback(profile, RUN, instance), "PLUGIN_STORAGE_UNCONFIRMED")
            storage.parent.mkdir(parents=True)
            data = {"portable.runs.v1": [RUN], "private_fixture":"nonce-private"}
            def inspect():
                storage.write_text(json.dumps(data), encoding="utf-8")
                result = probe.selection_readback(profile, RUN, instance)
                self.assertNotIn("nonce-private", result)
                self.assertNotIn(RUN, result)
                return result
            self.assertEqual(inspect(), "RUN_PREFERENCE_UNCONFIRMED")
            data["portable.run-create.v1"] = {"run":RUN}
            self.assertEqual(inspect(), "RUN_CREATE_NOT_ACKED")
            data["portable.run-create.v1"] = None
            data["portable.last-open-run.v1"] = {"run":RUN,"storeInstance":instance}
            self.assertEqual(inspect(), "RUN_PREFERENCE_MATCHED")
            data["portable.runs.v1"] = [RUN, "neighbor"]
            self.assertEqual(inspect(), "RUN_NOT_INDEXED")

    def test_reopen_never_submits_if_durable_run_changed(self):
        with TemporaryDirectory() as root:
            temp = Path(root).resolve()
            profile = temp / "primary" / "profile"
            profile.mkdir(parents=True)
            env = {"ORCA_USER_DATA_PATH":str(profile)}
            old = {"storeInstance":"a" * 32,"sequence":1}
            handoff = {"run":RUN,"baseline":old}
            for state in (old, {**old,"sequence":2}):
                with self.subTest(sequence=state["sequence"]), \
                     patch.object(probe,"runs_at",return_value=[RUN]), \
                     patch.object(probe,"selection_readback",return_value="RUN_PREFERENCE_MATCHED"), \
                     patch.object(probe,"_owner_snapshot",return_value=state), \
                     patch.object(probe,"inspect_task_form",return_value=probe.PASS) as submit:
                    result = probe.inspect_reopened_task("cli",env,temp,candidate="a"*40,
                                                         prepare=lambda:True,handoff=handoff)
                    if state == old:
                        self.assertEqual(result,probe.PASS)
                        self.assertTrue(submit.call_args.kwargs["reopened_desktop"])
                    else:
                        self.assertEqual(result,"FOLDER_TASK_REOPEN_RUN_CHANGED")
                        submit.assert_not_called()

    def test_two_runs_require_an_unchanged_neighbor_before_and_after_submission(self):
        other = "2207462b-8461-44e3-9a98-073b6157c852"
        snapshot = {"storeInstance":"a" * 32,"sequence":1}
        handoff = {"run":RUN,"baseline":snapshot,"neighbor":other,"neighbor_baseline":snapshot}
        changed = {**snapshot,"sequence":2}
        for before, after, outcome in (
            (snapshot, snapshot, probe.PASS),
            (changed, snapshot, "FOLDER_TASK_NEIGHBOR_CHANGED_BEFORE_SUBMIT"),
            (snapshot, changed, "FOLDER_TASK_NEIGHBOR_CHANGED_AFTER_SUBMIT"),
        ):
            with self.subTest(outcome=outcome), TemporaryDirectory() as root:
                temp = Path(root).resolve()
                profile = temp / "primary" / "profile"
                profile.mkdir(parents=True)
                with patch.object(probe,"runs_at",return_value=[RUN,other]) as runs, \
                     patch.object(probe,"selection_readback",return_value="RUN_PREFERENCE_MATCHED") as storage, \
                     patch.object(probe,"_owner_snapshot",side_effect=[snapshot,before,after]), \
                     patch.object(probe,"inspect_task_form",return_value=probe.PASS) as submit:
                    result = probe.inspect_reopened_task("cli",{"ORCA_USER_DATA_PATH":str(profile)},temp,
                                                         candidate="a"*40,prepare=lambda:True,handoff=handoff)
                self.assertEqual(result,outcome)
                self.assertEqual(runs.call_args.kwargs["cap"],3)
                self.assertEqual(storage.call_args.kwargs["neighbor"],other)
                if before != snapshot:
                    submit.assert_not_called()
                else:
                    self.assertEqual(submit.call_args.kwargs["existing_run"],RUN)

    def test_two_run_storage_binds_saved_run_to_exact_index_order(self):
        other = "2207462b-8461-44e3-9a98-073b6157c852"
        instance = "a" * 32
        with TemporaryDirectory() as root:
            profile = Path(root).resolve()
            storage = profile / "plugins-data" / probe.KEY / "storage.json"
            storage.parent.mkdir(parents=True)
            payload = {"portable.last-open-run.v1":{"run":RUN,"storeInstance":instance}}
            for order, verdict in (([other,RUN],"RUN_PREFERENCE_MATCHED"),
                                   ([RUN,other],"RUN_NOT_INDEXED"),([other,RUN,other],"RUN_NOT_INDEXED")):
                storage.write_text(json.dumps({**payload,"portable.runs.v1":order}),encoding="utf-8")
                self.assertEqual(probe.selection_readback(profile,RUN,instance,neighbor=other),verdict)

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
