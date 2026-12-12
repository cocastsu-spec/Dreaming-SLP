import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Store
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

    def test_stop_cancel_and_confirm_require_exact_scoped_receipt(self):
        base = {"stream": "run/" + RUN, "storeInstance": "a" * 32, "sequence": 1,
                "generation": 1, "state": {"stopped": False, "completed": False,
                "objective": probe.OBJECTIVE, "taskRequests": {}, "tasks": {}}}
        stopped = {**base, "sequence": 2, "generation": 2, "state": {**base["state"],
                   "stopped": True, "stopReceipt": {"status": "STOPPED", "peers": [], "proof": "NO_NATIVE_LAUNCH"}}}
        cases = [
            (base, True, stopped, probe.STOP_PASS, 3),
            (stopped, True, stopped, "FOLDER_STOP_CANCEL_MUTATED_RUN", 2),
            (base, False, stopped, "FOLDER_STOP_CANCEL_MUTATED_RUN", 2),
            (base, True, {**stopped, "generation": 1}, "FOLDER_STOP_RECEIPT_UNCONFIRMED", 3),
            (base, True, {**stopped, "state": {**stopped["state"], "completed": True}},
             "FOLDER_STOP_RECEIPT_UNCONFIRMED", 3),
        ]
        for cancel, neighbor, confirm, expected, shots in cases:
            with self.subTest(receipt=expected), patch.object(probe, "_panel_result", return_value=True), \
                    patch.object(probe, "shot_issue", return_value=None), \
                    patch.object(probe, "_owner_snapshot", side_effect=[base, cancel, confirm]):
                capture = Mock()
                observed = probe.inspect_stop_controls(None, None, Path("."), {}, RUN, base,
                    prepare=lambda: True, capture=capture, python=None, neighbor_unchanged=lambda: neighbor)
                self.assertEqual(observed, expected)
                self.assertEqual(capture.call_count, shots)
                self.assertEqual(capture.call_args_list[1].args[1], [
                    {"press": {"text": "Dừng toàn bộ Run"}}, {"press": {"text": "Hủy"}},
                ])
                if shots == 3:
                    self.assertEqual(capture.call_args_list[2].args[1][1],
                                     {"press": {"text": "Xác nhận dừng toàn bộ Run"}})

    def test_stop_pending_confirm_only_allows_one_passive_capture(self):
        base = {"stream":"run/"+RUN,"storeInstance":"a"*32,"sequence":1,"generation":1,
                "state":{"stopped":False,"completed":False,"objective":probe.OBJECTIVE,
                         "taskRequests":{},"tasks":{}}}
        stopped = {**base,"sequence":2,"generation":2,"state":{**base["state"],"stopped":True,
                   "stopReceipt":{"status":"STOPPED","peers":[],"proof":"NO_NATIVE_LAUNCH"}}}
        for drain, receipt, expected in (
                (None,stopped,probe.STOP_PASS),
                (None,base,"FOLDER_STOP_RECEIPT_UNCONFIRMED"),
                ("REQUESTS_PENDING",stopped,"FOLDER_STOP_CONFIRM_REQUESTS_PENDING"),
                ("PANEL_ERRORS",stopped,"FOLDER_STOP_CONFIRM_PANEL_ERRORS")):
            with self.subTest(drain=drain,expected=expected), \
                    patch.object(probe,"_panel_result",return_value=True), \
                    patch.object(probe,"shot_issue",side_effect=[None,"REQUESTS_PENDING",drain]), \
                    patch.object(probe,"_owner_snapshot",side_effect=[base,base,receipt]):
                capture = Mock()
                result = probe.inspect_stop_controls(None,None,Path("."),{},RUN,base,prepare=lambda: True,
                    capture=capture,python=None,neighbor_unchanged=lambda: True)
                self.assertEqual(result,expected)
                self.assertEqual(capture.call_count,4)
                self.assertEqual(capture.call_args_list[2].args[1][-1],
                                 {"press":{"text":"Xác nhận dừng toàn bộ Run"}})
                self.assertIsNone(capture.call_args_list[3].args[1])

    def test_stop_never_claims_success_when_neighbor_changed_after_confirm(self):
        other = "2207462b-8461-44e3-9a98-073b6157c852"
        baseline = {"storeInstance": "a" * 32, "sequence": 1}
        handoff = {"run": RUN, "baseline": baseline, "neighbor": other, "neighbor_baseline": baseline}
        with TemporaryDirectory() as folder:
            temp = Path(folder).resolve()
            profile = temp / "primary" / "profile"
            profile.mkdir(parents=True)
            env = {"ORCA_USER_DATA_PATH": str(profile)}
            with patch.object(probe, "runs_at", return_value=[other, RUN]), \
                    patch.object(probe, "selection_readback", return_value="RUN_PREFERENCE_MATCHED"), \
                    patch.object(probe, "_owner_snapshot", side_effect=[baseline, baseline, {**baseline, "sequence": 2}]), \
                    patch.object(probe, "inspect_stop_controls", return_value=probe.STOP_PASS) as controls, \
                    patch.object(probe, "inspect_task_form") as task:
                result = probe.inspect_reopened_task("cli", env, temp, candidate="a"*40,
                                                     prepare=lambda: True, handoff=handoff, stop=True)
            self.assertEqual(result, "FOLDER_STOP_NEIGHBOR_CHANGED_AFTER")
            controls.assert_called_once()
            task.assert_not_called()

    def test_neighbor_readback_distinguishes_saved_preference_from_ack_without_second_create(self):
        other = "2207462b-8461-44e3-9a98-073b6157c852"
        instance = "a" * 32
        baseline = {"storeInstance": instance, "sequence": 1,
                    "state": {"objective": probe.NEIGHBOR_OBJECTIVE, "taskRequests": {}}}
        restart = (0, {"ok": True, "result": {"pluginKey": probe.KEY,
                   "plugin": {"pluginKey": probe.KEY, "isDev": False, "hasWorker": True}}})
        for matched, reason in ((False, "RUN_CREATE_NOT_ACKED"), (True, "RUN_PREFERENCE_SAVED_CREATE_NOT_ACKED")):
            with self.subTest(matched=matched), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                storage = root / "primary" / "profile" / "plugins-data" / probe.KEY / "storage.json"
                storage.parent.mkdir(parents=True)
                storage.write_text(json.dumps({
                    "portable.runs.v1": [other],
                    "portable.run-create.v1": {"run": other},
                    "portable.last-open-run.v1": {"run": other, "storeInstance": instance} if matched else None,
                }), encoding="utf-8")
                capture = Mock()
                handoff = {}
                with patch.object(probe, "inspect_folder_install", return_value=probe.INSTALL_PASS), \
                     patch.object(probe, "_rpc", return_value=restart), \
                     patch.object(probe, "_panel_result", return_value=True), \
                     patch.object(probe, "shot_issue", return_value=None), \
                     patch.object(probe, "runs_at", side_effect=[[], [], [other]]) as runs, \
                     patch.object(probe, "_owner_snapshot", return_value=baseline), \
                     patch.object(probe.time, "sleep") as sleep:
                    result = probe.inspect_folder_task("cli", {}, root, candidate="a"*40,
                                                       prepare=lambda: True, capture=capture,
                                                       handoff=handoff, two_runs=True)
                self.assertEqual(result, "FOLDER_TASK_NEIGHBOR_PREF_UNCONFIRMED_" + reason)
                self.assertNotIn(other, result)
                self.assertNotIn(instance, result)
                self.assertEqual(runs.call_count, 3)
                self.assertEqual(sleep.call_count, 7)
                create_actions = [call.args[1] for call in capture.call_args_list
                                  if call.args[1] and {"press": {"text": "Tạo mục tiêu"}} in call.args[1]]
                self.assertEqual(len(create_actions), 1)
                self.assertFalse(handoff)

    def test_pending_create_gets_only_readback_and_still_needs_exact_saved_run(self):
        baseline = {"storeInstance": "a" * 32, "state": {"objective": probe.OBJECTIVE}}
        cases = ((False, False, "FOLDER_TASK_CREATE_REQUESTS_PENDING"),
                 (False, True, probe.REOPEN_READY),
                 (True, False, "FOLDER_TASK_REOPEN_PREF_UNCONFIRMED"),
                 (True, True, probe.REOPEN_READY))
        for quiet, saved, expected in cases:
            with self.subTest(expected=expected), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                capture = Mock()
                restart = (0, {"ok": True, "result": {"pluginKey": probe.KEY,
                           "plugin": {"pluginKey": probe.KEY, "isDev": False, "hasWorker": True}}})
                handoff = {}
                with patch.object(probe, "inspect_folder_install", return_value=probe.INSTALL_PASS), \
                    patch.object(probe, "_rpc", return_value=restart), \
                    patch.object(probe, "_panel_result", side_effect=[True, True, quiet]), \
                    patch.object(probe, "shot_issue", side_effect=[None, "REQUESTS_PENDING"]), \
                    patch.object(probe, "runs_at", side_effect=[[], [], [RUN]]) as runs, \
                    patch.object(probe, "_owner_snapshot", return_value=baseline), \
                    patch.object(probe, "wait_for_saved_create", return_value=(RUN,baseline) if saved else None) as durable, \
                    patch.object(probe.time, "sleep"), \
                    patch.object(probe, "selection_readback", side_effect=(
                        ["RUN_CREATE_NOT_ACKED", "RUN_PREFERENCE_MATCHED"] if saved
                        else ["RUN_CREATE_NOT_ACKED"] * 8)) as readback:
                    result = probe.inspect_folder_task("cli", {}, root, candidate="a"*40,
                                                       prepare=lambda: True, capture=capture, handoff=handoff)
                self.assertEqual(result, expected)
                self.assertEqual(capture.call_count, 5)
                self.assertEqual(capture.call_args_list[-2].args[1][-1], {"press": {"text": "Tạo mục tiêu"}})
                self.assertIsNone(capture.call_args_list[-1].args[1])
                self.assertEqual(runs.call_count, 3 if quiet or saved else 2)
                self.assertEqual(bool(handoff), saved)
                self.assertEqual(readback.call_count, 2 if saved else 8 if quiet else 0)
                self.assertEqual(durable.call_count,0 if quiet else 1)
                active_captures = [call for call in capture.call_args_list
                                   if call.args[1] and {"press":{"text":"Tạo mục tiêu"}} in call.args[1]]
                self.assertEqual(len(active_captures),1)


    def test_late_create_readback_uses_exact_durable_neighbor_and_acked_selection(self):
        other = "a0f8cdef-9bee-4688-9a9e-944c770e6e31"
        with TemporaryDirectory() as folder:
            profile = Path(folder).resolve()
            data = profile/"dreaming-slp-runtime-v1"
            data.mkdir()
            store = Store(data/"dreaming-slp.sqlite")
            kernel = Kernel(store)
            for run, objective in ((other,probe.NEIGHBOR_OBJECTIVE),(RUN,probe.OBJECTIVE)):
                actor = Principal("human",frozenset({"CreateRun@run/"+run}))
                kernel.command(actor,run,"CreateRun",{"version":0,"generation":1,"key":"create",
                    "payload":{"lead":"lead-"+run,"supervisor":"super-"+run,"objective":objective}})
            reader = Principal("human",frozenset({"read@run/"+RUN}))
            def snapshot(run):
                return store.snapshot(reader,"run/"+run,include_instance=True,owner_only=True)

            baseline = snapshot(RUN)
            storage = profile/"plugins-data"/probe.KEY/"storage.json"
            storage.parent.mkdir(parents=True)
            pending = {
                "portable.runs.v1":[other,RUN],
                "portable.last-open-run.v1":{"run":RUN,"storeInstance":baseline["storeInstance"]},
                "portable.run-create.v1":{"run":RUN},
            }
            def save(payload):
                storage.write_text(json.dumps(payload),encoding="utf-8")

            save(pending)
            with patch.object(probe.time,"sleep"):
                self.assertIsNone(probe.wait_for_saved_create(profile,(other,),probe.OBJECTIVE,
                                  lambda _:self.fail("pending Create must not read a snapshot")))
            acknowledged = dict(pending)
            del acknowledged["portable.run-create.v1"]
            with patch.object(probe.time,"sleep",side_effect=lambda _:save(acknowledged)) as wait:
                result = probe.wait_for_saved_create(profile,(other,),probe.OBJECTIVE,snapshot)
            wait.assert_called_once()
            self.assertEqual(result,(RUN,baseline))
            self.assertIsNone(probe.wait_for_saved_create(profile,(),probe.OBJECTIVE,snapshot))
            self.assertIsNone(probe.wait_for_saved_create(profile,(other,),"wrong objective",snapshot))
            def replace_during_read(run):
                save({**acknowledged,"portable.last-open-run.v1":{"run":other,"storeInstance":baseline["storeInstance"]}})
                return snapshot(run)
            self.assertIsNone(probe.wait_for_saved_create(profile,(other,),probe.OBJECTIVE,replace_during_read))
