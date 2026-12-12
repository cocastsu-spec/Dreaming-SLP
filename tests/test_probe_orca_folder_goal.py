import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from dreaming_slp.cockpit import CockpitCandidate

from scripts import probe_orca_folder_goal as proof

RUN = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


class InstalledGoalFixtureTests(unittest.TestCase):
    def test_fixture_requires_exact_states_and_form_wait_and_leaves_neighbor_untouched(self):
        for failed in (None,"VERIFICATION_FAILED",proof.FORM_WAIT,proof.JUMP):
            with self.subTest(failed=failed), TemporaryDirectory() as tmp:
                store = proof.Store(Path(tmp)/"fixture.sqlite")
                for run in (RUN,OTHER):
                    owner = proof.Principal("human",frozenset({"CreateRun@run/"+run}))
                    proof.Kernel(store).command(owner,run,"CreateRun",{"key":"create","version":0,"generation":1,
                        "payload":{"lead":"lead","supervisor":"sup","objective":"read-only scope fixture"}})
                read = proof.Principal("human",frozenset({"read@run/"+key for key in (RUN,OTHER)}))
                before = store.snapshot(read,"run/"+OTHER)
                calls = []
                def ui(run,neighbor,status,sequence):
                    self.assertEqual((run,neighbor),(RUN,OTHER))
                    self.assertEqual(store.snapshot(read,"run/"+RUN)["sequence"],sequence)
                    self.assertEqual(store.snapshot(read,"run/"+OTHER),before)
                    calls.append((status,sequence))
                    if status=="WAITING_TOOL_WRITE":
                        current=proof.Kernel(store).goal_progress(read,RUN)
                        self.assertEqual(current["browserWrites"],{"inFlight":1,"unresolved":0})
                        self.assertNotIn("browserWrites",proof.Kernel(store).goal_progress(read,OTHER))
                    return "UIA_TEST_MISSING" if status==failed else None
                outcome = proof.exercise(store,RUN,OTHER,ui)
                self.assertEqual(store.snapshot(read,"run/"+OTHER),before)
                goal_states = () if failed==proof.JUMP else proof.STATUSES if failed is None else proof.STATUSES[:proof.STATUSES.index(failed)+1]
                self.assertEqual(calls,[(proof.JUMP,1)]+list(zip(goal_states,(7,8,9,9,10))))
                if failed is None:
                    self.assertIn(("WAITING_TOOL_WRITE",9),calls)
                self.assertEqual(outcome,proof.PASS if failed is None else failed+"_UIA_TEST_MISSING")
                self.assertEqual(store.snapshot(read,"run/"+RUN)["state"]["completed"],failed is None)

    def test_installed_motion_requires_exact_profile_persistence_before_goal_checks(self):
        for scenario, expected in (("ok",proof.PASS),("base",proof.PASS),("wrong-type","MOTION_TOGGLE_STORAGE_UNCONFIRMED"),
                                   ("quota-write","INSTALLED_QUOTA_READ_MUTATED_STATE"),
                                   ("policy-write","INSTALLED_QUOTA_READ_MUTATED_STATE")):
            with self.subTest(scenario=scenario), TemporaryDirectory() as tmp:
                temp = Path(tmp).resolve()
                profile = temp/"primary"/"profile"
                runtime = profile/"dreaming-slp-runtime-v1"
                runtime.mkdir(parents=True)
                store = proof.Store(runtime/"dreaming-slp.sqlite")
                for run in (RUN,OTHER):
                    owner = proof.Principal("human",frozenset({"CreateRun@run/"+run}))
                    proof.Kernel(store).command(owner,run,"CreateRun",{"key":"create","version":0,"generation":1,
                        "payload":{"lead":"lead","supervisor":"sup","objective":"fixture"}})
                read = proof.Principal("human",frozenset({"read@run/"+key for key in (RUN,OTHER)}))
                snapshots = [store.snapshot(read,"run/"+key,owner_only=True,include_instance=True)
                             for key in (RUN,OTHER)]
                storage = profile/"plugins-data"/proof.KEY/"storage.json"
                storage.parent.mkdir(parents=True)
                data = {"portable.runs.v1":[OTHER,RUN],
                        "portable.last-open-run.v1":{"run":RUN,"storeInstance":snapshots[0]["storeInstance"]}}
                storage.write_text(json.dumps(data),encoding="utf-8")
                calls = []
                def ui(run,neighbor,status,sequence):
                    self.assertEqual((run,neighbor),(RUN,OTHER))
                    calls.append(status)
                    if status==proof.MOTION[0]:
                        value = "false" if scenario=="wrong-type" else False
                        storage.write_text(json.dumps({**data,proof.MOTION_KEY:value}),encoding="utf-8")
                    if scenario=="quota-write" and status==proof.QUOTA:
                        with store.transaction() as db:
                            db.execute("UPDATE cockpit_quota_view SET observed_at=observed_at+1")
                    if status==proof.QUOTA_POLICY:
                        profile_policy = runtime/"quota-policy.json"
                        row, = json.loads(profile_policy.read_bytes())
                        candidate = CockpitCandidate(row["alias"],row["accountId"],frozenset(row["models"]),
                                                     row["priority"],row["authenticated"],row["excluded"])
                        planner = proof.Principal("fixture",frozenset({"quota.plan@quota/human"}))
                        for model, reason in (("supported-fixture-model","OBSERVATION_STALE"),
                                              ("unsupported-fixture-model","MODEL_UNAVAILABLE")):
                            decision, ledger = proof.QuotaCache(store,initialize=False).preview_observed_reservations(
                                planner,"human",[candidate],model=model,now=proof.QUOTA_AT+600)
                            self.assertEqual((decision.account,decision.reasons,ledger),
                                             (None,((row["alias"],reason),),"NO_LEASE_LEDGER"))
                        if scenario=="policy-write":
                            profile_policy.write_text("[]",encoding="utf-8")
                    return None
                outcome = proof.inspect_installed_goal(temp,{"ORCA_USER_DATA_PATH":str(profile)},
                    {"run":RUN,"neighbor":OTHER,"baseline":snapshots[0],"neighbor_baseline":snapshots[1]},
                    ui=ui,include_model=scenario!="base")
                self.assertEqual(outcome,expected)
                required = list(proof.MOTION[:1]) if scenario=="wrong-type" else [*proof.MOTION,proof.QUOTA]
                if scenario in ("policy-write","ok"):
                    required.append(proof.QUOTA_POLICY)
                if scenario in ("ok","base"):
                    required.extend((proof.JUMP,*proof.STATUSES))
                self.assertEqual(calls,required)
                self.assertEqual((runtime/"quota-policy.json").exists(),scenario!="base")


    def test_quota_only_seeds_disposable_profile_without_routing_any_run(self):
        guard = "UIA_QUOTA_POLICY_CLICKABLE_POINT_UNAVAILABLE"
        for changed, issue, expected in (
                (False,None,proof.QUOTA_PASS), (True,None,"QUOTA_FIXTURE_CHANGED"),
                (False,guard,proof.QUOTA_POLICY+"_"+guard), (True,guard,"QUOTA_FIXTURE_CHANGED")):
            with self.subTest(changed=changed,issue=issue), TemporaryDirectory() as tmp:
                temp = Path(tmp).resolve()
                profile = temp / "primary" / "profile"
                data = profile / "dreaming-slp-runtime-v1"
                profile.mkdir(parents=True)
                self.assertFalse(data.exists())
                calls = []

                def ui(*args):
                    calls.append(args)
                    self.assertEqual(proof.runs_at(profile), [])
                    self.assertEqual(json.loads((data / "quota-policy.json").read_bytes())[0]["models"],
                                     ["supported-fixture-model"])
                    if changed:
                        (data / "quota-policy.json").write_bytes(b"[]")
                    return issue

                with patch.object(proof, "_rpc", return_value=(0, {"ok": True, "result": {
                        "pluginKey": proof.KEY, "plugin": {"pluginKey": proof.KEY, "isDev": False, "hasWorker": True},
                }})):
                    self.assertEqual(proof.inspect_quota_only(None, {"ORCA_USER_DATA_PATH": str(profile)}, temp,
                                                             prepare=None, capture=None, ui=ui), expected)
                self.assertEqual(calls, [("NO_RUN", "NO_RUN", proof.QUOTA_POLICY, 0)])
                self.assertEqual(proof.runs_at(profile), [])

    def test_installed_quota_restarts_after_seeding_before_either_observer(self):
        valid = {"pluginKey": proof.KEY, "isDev": False, "hasWorker": True}
        for scripted in (False, True):
            for code, plugin in ((0, valid), (1, valid), (0, {**valid, "isDev": True})):
                with self.subTest(scripted=scripted, code=code, plugin=plugin), TemporaryDirectory() as tmp:
                    temp = Path(tmp).resolve()
                    profile = temp / "primary" / "profile"
                    profile.mkdir(parents=True)
                    env = {"ORCA_USER_DATA_PATH": str(profile)}
                    data = profile / "dreaming-slp-runtime-v1"
                    ui = Mock(return_value=None)

                    def restart(*args):
                        self.assertEqual(args, ("orca", env, "plugin", "restart", proof.KEY))
                        self.assertTrue((data / "quota-policy.json").is_file())
                        state = proof._quota_state(proof.Store(data / "dreaming-slp.sqlite", initialize=False))
                        self.assertEqual(state[0][:3], ("human", proof.ALIAS, proof.QUOTA_AT))
                        observer.assert_not_called()
                        ui.assert_not_called()
                        return code, {"ok": True, "result": {"pluginKey": proof.KEY, "plugin": plugin}}

                    with patch.object(proof, "_rpc", side_effect=restart) as rpc, patch.object(
                            proof, "observe_scripted_quota", return_value=None) as observer:
                        result = proof.inspect_quota_only("orca", env, temp, prepare=None, capture=None,
                                                          ui=ui, scripted=scripted)
                    rpc.assert_called_once()
                    if code == 0 and plugin == valid:
                        self.assertEqual(result, proof.QUOTA_SCRIPTED_PASS if scripted else proof.QUOTA_PASS)
                        if scripted:
                            observer.assert_called_once_with(temp, env, prepare=None, capture=None)
                            ui.assert_not_called()
                        else:
                            ui.assert_called_once_with("NO_RUN", "NO_RUN", proof.QUOTA_POLICY, 0)
                            observer.assert_not_called()
                    else:
                        self.assertEqual(result, ("SCRIPTED_QUOTA" if scripted else "QUOTA")
                                         + "_INSTALLED_WORKER_RESTART_UNCONFIRMED")
                        observer.assert_not_called()
                        ui.assert_not_called()

    def test_scripted_quota_requires_two_exact_rendered_model_rows(self):
        from scripts import probe_orca_desktop_panel as desktop, probe_orca_panel_task as capture_task
        supported = "Model: supported - fixture - model"
        unsupported = "Model: unsupported-fixture-model"
        cases = (
            ("",supported,unsupported,None),
            ("",supported+"\nACK: SUPPORTED-FIXTURE-MODEL",unsupported,None),
            ("","ACK: SUPPORTED-FIXTURE-MODEL",unsupported,"SCRIPTED_QUOTA_SUPPORTED_MODEL_ACK_WITHOUT_RESULT"),
            ("","BLOCK: POLICY_UNCONFIGURED",unsupported,"SCRIPTED_QUOTA_SUPPORTED_MODEL_POLICY_UNCONFIGURED"),
            ("",supported+"\nBLOCK: PREVIEW_UNAVAILABLE",unsupported,
                "SCRIPTED_QUOTA_SUPPORTED_MODEL_CONFLICTING_RESULT"),
            ("",supported,"Acknowledged model: unsupported-fixture-model",
                "SCRIPTED_QUOTA_UNSUPPORTED_MODEL_UNCONFIRMED"),
            ("",supported,supported+"\n"+unsupported,"SCRIPTED_QUOTA_UNSUPPORTED_MODEL_UNCONFIRMED"),
            ("",supported,supported,"SCRIPTED_QUOTA_UNSUPPORTED_MODEL_UNCONFIRMED"),
            (supported,supported,unsupported,"SCRIPTED_QUOTA_BASELINE_RESULT_ALREADY_VISIBLE"),
            ("ACK: SUPPORTED-FIXTURE-MODEL",supported,unsupported,
                "SCRIPTED_QUOTA_BASELINE_DIAGNOSTIC_ALREADY_VISIBLE"),
        )
        for initial, first, second, expected in cases:
            with self.subTest(expected=expected), TemporaryDirectory() as tmp, \
                    patch.object(desktop,"_panel_result",return_value=True), \
                    patch.object(capture_task,"shot_issue",return_value=None):
                capture = Mock()
                pixels = Mock(side_effect=[(None,initial),(None,first),(None,second)])
                result = proof.observe_scripted_quota(Path(tmp),{},prepare=lambda:True,capture=capture,pixels=pixels)
                self.assertEqual(result,expected)
                self.assertIsNone(capture.call_args_list[0].args[1])
                active = [call.args[1] for call in capture.call_args_list[1:]]
                if initial:
                    self.assertEqual(active,[])
                else:
                    pairs = proof.CASES[:1] if expected and "_SUPPORTED_" in expected else proof.CASES
                    self.assertEqual(active,[[{"type":{"label":"Model cần kiểm tra"},"text":model,"replace":True},
                        {"press":{"text":"Xem tài khoản đủ điều kiện"}}] for model,_ in pairs])

    def test_scripted_quota_reports_exact_baseline_failure_without_input(self):
        from scripts import probe_orca_desktop_panel as desktop
        for readback, expected in (
                (("OCR_IMAGE_TOO_LARGE", None), "OCR_IMAGE_TOO_LARGE"),
                (("OCR_PROCESS_TIMED_OUT", None), "OCR_PROCESS_TIMED_OUT"),
                (("OCR_DECODER_TIMED_OUT", None), "OCR_DECODER_TIMED_OUT"),
                (("unexpected reader detail", None), "OCR_FAILED"),
                ((None, "\u2603"), "PIXEL_RECEIPT_INVALID")):
            with self.subTest(expected=expected), TemporaryDirectory() as tmp, patch.object(
                    desktop, "_panel_result", return_value=True):
                pixels = Mock(return_value=readback)
                capture = Mock()
                result = proof.observe_scripted_quota(Path(tmp), {}, prepare=lambda: True,
                                                      capture=capture, pixels=pixels)
                self.assertEqual(result, "SCRIPTED_QUOTA_BASELINE_" + expected)
                self.assertEqual(capture.call_count, 1)
                self.assertIsNone(capture.call_args.args[1])
                pixels.assert_called_once()

    def test_quota_models_have_separate_bounds_and_require_both_exact_receipts(self):
        from types import SimpleNamespace

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            powershell = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.touch()
            env = {"SystemRoot": str(root)}
            panel = {"pluginKey": proof.KEY, "kind": "panel", "panelId": "slp-control"}
            worker = {"pluginKey": proof.KEY, "plugin": {"pluginKey": proof.KEY, "isDev": False, "hasWorker": True}}
            supported = b"QUOTA_POLICY_SUPPORTED_UIA_MATCHED"
            unsupported = b"QUOTA_POLICY_UNSUPPORTED_UIA_MATCHED"
            for first, second, phases, expected in (
                (supported, unsupported, ["SUPPORTED", "UNSUPPORTED"], None),
                (unsupported, supported, ["SUPPORTED"], "UIA_UNCONFIRMED"),
                (supported, supported, ["SUPPORTED", "UNSUPPORTED"], "UIA_UNCONFIRMED"),
            ):
                replies = iter((first, second))
                compiled = []
                assembly_bytes = b"fixture helper bytes"

                def launch(command, **kwargs):
                    if command[-2] == "-CompileQuotaHelper":
                        target = Path(command[-1])
                        self.assertEqual(target.name, "quota-fixture.dll")
                        self.assertEqual(kwargs["timeout"], 55)
                        target.write_bytes(assembly_bytes)
                        compiled.append(target)
                        return SimpleNamespace(returncode=0, stdout=b"QUOTA_HELPER_PREPARED", stderr=b"")
                    self.assertEqual(kwargs["timeout"], 50)
                    self.assertEqual(Path(command[-2]), compiled[0])
                    self.assertEqual(command[-1], proof.sha256(assembly_bytes).hexdigest())
                    return SimpleNamespace(returncode=0, stdout=next(replies), stderr=b"")

                with self.subTest(first=first, second=second), patch.object(
                    proof, "_rpc", side_effect=[(0, {"ok": True, "result": result}) for result in (worker, panel)]
                ), patch.object(proof, "restore_fixture_window", return_value=123), patch.object(
                    proof.subprocess, "run", side_effect=launch
                ) as run:
                    self.assertEqual(proof.observe_goal_ui("unused", env, 42, "NO_RUN", "NO_RUN", proof.QUOTA_POLICY,
                                                          0, identity=lambda: True), expected)
                    self.assertEqual(len(compiled), 1)
                    self.assertFalse(compiled[0].exists())
                    calls = run.call_args_list
                    self.assertEqual(calls[0].args[0][-2], "-CompileQuotaHelper")
                    self.assertEqual([call.args[0][-3] for call in calls[1:]], phases)
                    self.assertTrue(all(call.args[0][-9:-3] == ["123", "42", "NO_RUN", "NO_RUN",
                                                               proof.QUOTA_POLICY, "0"] for call in calls[1:]))

    def test_quota_compile_timeout_never_starts_ui_actions(self):
        from types import SimpleNamespace

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            exe = root/"System32/WindowsPowerShell/v1.0/powershell.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            with patch.object(proof,"_rpc") as rpc, patch.object(proof,"restore_fixture_window") as restore, \
                    patch.object(proof.subprocess,"run",side_effect=proof.subprocess.TimeoutExpired("fixture",55)) as run:
                verdict = proof.observe_goal_ui("unused",{"SystemRoot":str(root)},42,"NO_RUN","NO_RUN",
                                               proof.QUOTA_POLICY,0,identity=lambda:True)
                self.assertEqual(verdict, "UIA_QUOTA_HELPER_PREPARE_TIMEOUT")
                self.assertEqual(run.call_args.args[0][-2], "-CompileQuotaHelper")
                rpc.assert_not_called()
                restore.assert_not_called()
            with patch.object(proof,"_rpc") as rpc, patch.object(proof,"restore_fixture_window") as restore, \
                    patch.object(proof.subprocess,"run",return_value=SimpleNamespace(
                        returncode=0, stdout=b"QUOTA_HELPER_PREPARED", stderr=b"")):
                self.assertEqual(proof.observe_goal_ui("unused",{"SystemRoot":str(root)},42,
                        "NO_RUN","NO_RUN",proof.QUOTA_POLICY,0,identity=lambda:True),
                        "UIA_QUOTA_HELPER_PREPARE_UNCONFIRMED")
                rpc.assert_not_called()
                restore.assert_not_called()

    def test_preinput_markers_are_exact_allowlisted_and_emitted_before_input(self):
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        boundaries = {
            "PROCESS_STARTED": "Add-Type -AssemblyName UIAutomationClient",
            "ROOT_OBTAINED": "function Find-Exact",
            "WINDOW_VERIFIED": "$inputs = @(Find-Exact $modelLabel",
            "INPUT_VERIFIED": "$node.SetFocus()",
            "FOCUSED": "[QuotaFixtureFocus]::EnterFixtureModel(",
        }
        for stage, next_step in boundaries.items():
            for model in ("SUPPORTED", "UNSUPPORTED"):
                with self.subTest(stage=stage, model=model):
                    marker = f"QUOTA_POLICY_{model}_{stage}".encode()
                    self.assertEqual(proof._quota_phase(b"private details\n" + marker + b"\r\n"),
                                     f"{model}_{stage}")
                    self.assertIsNone(proof._quota_phase(marker+b" private details"))
            self.assertLess(source.index("_" + stage + '"'), source.index(next_step))

    def test_quota_observation_reads_one_cached_snapshot_without_live_button_lookups(self):
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        self.assertIn("function Read-QuotaPreview {", source)
        observation = source.split("function Read-QuotaPreview {", 1)[1].split("function Press-QuotaPreview", 1)[0]
        poll = source.split("$readyNames =", 1)[1].split("if ($value.Current.Value", 1)[0]
        self.assertEqual(observation.count(".FindAll("), 1)
        self.assertIn("$node.Cached.IsEnabled", observation)
        self.assertNotIn(".Current.", observation)
        self.assertEqual(poll.count("Read-QuotaPreview"), 1)
        self.assertNotIn("$target.Current.", poll)
        self.assertNotIn("Find-Exact", poll)

    def test_fixture_enters_only_one_guarded_batch_and_requires_readback(self):
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        self.assertNotIn("SendWait(", source)
        self.assertIn("public static bool EnterFixtureModel", source)
        native = source.split("public static bool EnterFixtureModel", 1)[1].split("\n'@", 1)[0]
        self.assertEqual(native.count("SendInput("), 1)
        self.assertIn('model != "supported-fixture-model" && model != "unsupported-fixture-model"', native)
        self.assertLess(native.index("GetForegroundWindow() != window"), native.index("SendInput("))
        self.assertIn("== count", native)
        edit = source.index("[QuotaFixtureFocus]::EnterFixtureModel(")
        self.assertLess(source.index("_FOCUSED"), edit)
        self.assertLess(edit, source.index("$value.Current.Value -ceq $check.Value"))
        self.assertIsNone(proof._quota_phase(b"QUOTA_POLICY_SUPPORTED_INPUT_QUEUED arbitrary"))
        self.assertEqual(proof._quota_phase(b"QUOTA_POLICY_SUPPORTED_INPUT_QUEUED"), "SUPPORTED_INPUT_QUEUED")

    def test_desktop_receipt_keeps_failures_distinct_and_requires_marker(self):
        from types import SimpleNamespace

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            powershell = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
            powershell.parent.mkdir(parents=True)
            powershell.touch()
            env = {"SystemRoot": str(root)}
            panel = {"pluginKey": proof.KEY, "kind": "panel", "panelId": "slp-control"}
            cases = ((29, b"", "UIA_QUOTA_POLICY_PREVIEW_FOCUS_UNCONFIRMED"),
                     (30, b"QUOTA_POLICY_UIA_MATCHED", "UIA_QUOTA_POLICY_SUPPORTED_RESULT_UNCONFIRMED"),
                     (31, b"", "UIA_QUOTA_POLICY_UNSUPPORTED_RESULT_UNCONFIRMED"),
                     (32, b"", "UIA_QUOTA_POLICY_PREVIEW_BUTTON_UNCONFIRMED"),
                     (33, b"", "UIA_QUOTA_POLICY_PREVIEW_DISABLED"),
                     (34, b"", "UIA_QUOTA_POLICY_PREVIEW_OFFSCREEN"),
                     (36, b"", "UIA_QUOTA_POLICY_MODEL_EDIT_UNACKNOWLEDGED"),
                     (37, b"", "UIA_QUOTA_POLICY_INVOKE_PATTERN_UNAVAILABLE"),
                     (38, b"", "UIA_QUOTA_POLICY_INVOKE_DISPATCH_UNCONFIRMED"),
                     (39, b"", "UIA_QUOTA_POLICY_INPUT_HELPER_UNAVAILABLE"),
                     (40, b"", "UIA_QUOTA_POLICY_SUPPORTED_EDIT_UNCONFIRMED"),
                     (41, b"", "UIA_QUOTA_POLICY_UNSUPPORTED_EDIT_UNCONFIRMED"),
                     (42, b"", "UIA_QUOTA_POLICY_MODEL_CHANGED_BEFORE_INVOKE"),
                     (43, b"", "UIA_QUOTA_POLICY_MODEL_CHANGED_AFTER_INVOKE"),
                     (44, b"", "UIA_QUOTA_POLICY_RESULT_MARKER_WITHOUT_EXACT_LABELS"),
                     (45, b"", "UIA_QUOTA_POLICY_STILL_BUSY_NO_RESULT"),
                     (46, b"", "UIA_QUOTA_POLICY_RETURNED_IDLE_WITHOUT_RESULT"),
                     (47, b"", "UIA_QUOTA_POLICY_REQUEST_UNCONFIRMED"),
                     (52, b"", "UIA_QUOTA_POLICY_POINTER_DISPATCH_UNCONFIRMED"),
                     (53, b"", "UIA_QUOTA_POLICY_EXACT_HIT_UNCONFIRMED"),
                     (60, b"", "UIA_QUOTA_POLICY_CLICKABLE_POINT_UNAVAILABLE"),
                     (61, b"", "UIA_QUOTA_POLICY_HIT_ANCESTRY_UNCONFIRMED"),
                     (62, b"", "UIA_QUOTA_POLICY_PREVIEW_FOCUS_SCROLL_UNCONFIRMED"),
                     (0, b"", "UIA_UNCONFIRMED"),
                     (0, b"QUOTA_POLICY_UIA_MATCHED", None))
            with patch.object(proof, "_rpc", return_value=(0, {"ok": True, "result": panel})), \
                 patch.object(proof, "restore_fixture_window", return_value=123):
                for code, stdout, expected in cases:
                    with self.subTest(code=code, stdout=stdout), patch.object(
                            proof.subprocess, "run", return_value=SimpleNamespace(returncode=code, stdout=stdout, stderr=b"")):
                        self.assertEqual(proof.observe_goal_ui("unused", env, 42, RUN, OTHER, proof.QUOTA_POLICY,
                                                              1, identity=lambda: True), expected)

                for marker, expected in ((b"RUN_JOURNAL_UIA_MATCHED",None),
                                         (b"REVIEW_HISTORY_UIA_MATCHED","UIA_UNCONFIRMED")):
                    with patch.object(proof.subprocess,"run",return_value=SimpleNamespace(
                            returncode=0,stdout=marker,stderr=b"")) as invocation:
                        self.assertEqual(proof.observe_goal_ui("unused",env,42,RUN,OTHER,
                            proof.RUN_JOURNAL,proof.RUN_JOURNAL_HEAD,identity=lambda: True),expected)
                        self.assertEqual(invocation.call_args.args[0][-2:],[proof.RUN_JOURNAL,"51"])
                    self.assertEqual(invocation.call_args.kwargs["timeout"],100)
                self.assertEqual(proof.observe_goal_ui("unused",env,42,RUN,OTHER,proof.RUN_JOURNAL,
                                                      2,identity=lambda: True),"UIA_SCOPE_UNCONFIRMED")

                from subprocess import TimeoutExpired
                for marker, phase in (
                    (b"QUOTA_POLICY_SUPPORTED_EDITED", "SUPPORTED_EDITED"),
                    (b"QUOTA_POLICY_SUPPORTED_SENT", "SUPPORTED_SENT"),
                    (b"QUOTA_POLICY_SUPPORTED_BUSY", "SUPPORTED_BUSY"),
                    (b"QUOTA_POLICY_UNSUPPORTED_BUSY", "UNSUPPORTED_BUSY"),
                    (b"other text with QUOTA_POLICY_SUPPORTED_BUSY", None),
                ):
                    with self.subTest(marker=marker), patch.object(proof.subprocess, "run",
                            side_effect=TimeoutExpired("probe", 50, stderr=marker+b"\r\n")):
                        self.assertEqual(proof.observe_goal_ui("unused", env, 42, RUN, OTHER,
                            proof.QUOTA_POLICY, 1, identity=lambda: True),
                            "UIA_TIMEOUT" if phase is None else "UIA_TIMEOUT_"+phase)
                with patch.object(proof.subprocess, "run", return_value=SimpleNamespace(
                        returncode=30, stdout=b"", stderr=b"QUOTA_POLICY_SUPPORTED_SENT\nQUOTA_POLICY_SUPPORTED_BUSY")):
                    self.assertEqual(proof.observe_goal_ui("unused", env, 42, RUN, OTHER,
                        proof.QUOTA_POLICY, 1, identity=lambda: True),
                        "UIA_QUOTA_POLICY_SUPPORTED_BUSY_RESULT_UNCONFIRMED")

                for token in ("SEEN", "NOT_SEEN"):
                    label = f"SUPPORTED_PANEL_ACK_{token}"
                    details = (f"QUOTA_POLICY_SUPPORTED_READY_BUDGET_EXHAUSTED_PENDING_NOT_SEEN\n"
                               f"QUOTA_POLICY_{label}\nQUOTA_POLICY_SUPPORTED_FINAL_EDIT_VERIFIED")
                    with patch.object(proof.subprocess, "run", return_value=SimpleNamespace(
                            returncode=30, stdout=b"", stderr=details.encode("ascii"))):
                        self.assertEqual(proof.observe_goal_ui("unused", env, 42, RUN, OTHER,
                            proof.QUOTA_POLICY, 1, identity=lambda: True),
                            "UIA_QUOTA_POLICY_"+label+"_RESULT_UNCONFIRMED")

                for token in ("PENDING_SEEN", "PENDING_NOT_SEEN"):
                    label = f"UNSUPPORTED_READY_BUDGET_EXHAUSTED_{token}"
                    details = f"QUOTA_POLICY_{label}\nQUOTA_POLICY_UNSUPPORTED_FINAL_EDIT_VERIFIED"
                    with patch.object(proof.subprocess, "run", return_value=SimpleNamespace(
                            returncode=31, stdout=b"", stderr=details.encode("ascii"))):
                        self.assertEqual(proof.observe_goal_ui("unused", env, 42, RUN, OTHER,
                            proof.QUOTA_POLICY, 1, identity=lambda: True),
                            "UIA_QUOTA_POLICY_"+label+"_RESULT_UNCONFIRMED")

                with patch.object(proof.subprocess, "run", return_value=SimpleNamespace(
                        returncode=35, stdout=b"GOAL_UIA_MATCHED")):
                    self.assertEqual(proof.observe_goal_ui("unused", env, 42, RUN, OTHER,
                                                          "VERIFICATION_FAILED", 8, identity=lambda: True),
                                     "UIA_GOAL_RUN_REFRESH_UNCONFIRMED")

    def test_review_history_requires_two_exact_readbacks_and_unchanged_runs(self):
        for issue in (None,"UIA_UNCONFIRMED","mutated"):
            with self.subTest(issue=issue), TemporaryDirectory() as tmp:
                store = proof.Store(Path(tmp)/"fixture.sqlite")
                for run in (RUN,OTHER):
                    owner = proof.Principal("human",frozenset({"CreateRun@run/"+run}))
                    proof.Kernel(store).command(owner,run,"CreateRun",{"key":"create","version":0,"generation":1,
                        "payload":{"lead":"lead","supervisor":"sup","objective":"history fixture"}})
                calls=[]
                def ui(a,b,status,sequence):
                    calls.append((a,b,status,sequence))
                    for run,commit in zip((a,b),proof.REVIEW_COMMITS):
                        actor = proof.Principal("human",frozenset({"read@run/"+run}))
                        with store.read_snapshot() as db:
                            instance = store.instance(db)
                        history=proof.Kernel(store).attempt_timeline(actor,run,
                            {"taskId":proof.TASK,"attempt":1,"storeInstance":instance},owner_only=True)
                        self.assertEqual(history["candidateGitCommit"],commit)
                    if issue=="mutated":
                        lead = proof.Principal("lead",frozenset({"StopRun@run/"+b}))
                        proof.Kernel(store).command(lead,b,"StopRun",{"key":"unrelated","version":sequence,
                            "generation":1,"payload":{}})
                    return issue if issue!="mutated" else None
                result=proof.exercise_review_history(store,RUN,OTHER,ui)
                self.assertEqual(calls,[(RUN,OTHER,proof.REVIEW_HISTORY,6)])
                self.assertEqual(result,proof.REVIEW_HISTORY_PASS if issue is None else (
                    "REVIEW_HISTORY_MUTATED_RUN" if issue=="mutated" else "REVIEW_HISTORY_"+issue))

    def test_run_journal_requires_exact_scoped_events_without_writes(self):
        for issue in (None, "UIA_UNCONFIRMED", "mutated"):
            with self.subTest(issue=issue), TemporaryDirectory() as tmp:
                store = proof.Store(Path(tmp)/"fixture.sqlite")
                kernel = proof.Kernel(store)
                for run in (RUN,OTHER):
                    owner = proof.Principal("human",frozenset({"CreateRun@run/"+run}))
                    kernel.command(owner,run,"CreateRun",{"key":"create","version":0,"generation":1,
                        "payload":{"lead":"lead","supervisor":"sup","objective":"journal fixture"}})
                calls = []
                def ui(run, neighbor, status, sequence):
                    calls.append((run,neighbor,status,sequence))
                    if issue == "mutated":
                        lead = proof.Principal("lead",frozenset({"StopRun@run/"+neighbor}))
                        kernel.command(lead,neighbor,"StopRun",{"key":"mutation","version":1,
                            "generation":1,"payload":{}})
                        return None
                    return issue
                result = proof.exercise_run_journal(store,RUN,OTHER,ui)
                self.assertEqual(calls,[(RUN,OTHER,proof.RUN_JOURNAL,51)])
                self.assertEqual(result,proof.RUN_JOURNAL_PASS if issue is None else (
                    "RUN_JOURNAL_MUTATED_RUN" if issue=="mutated" else "RUN_JOURNAL_"+issue))

    def test_quota_uses_single_guarded_hit_tested_activation(self):
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        native = source.split("public static bool ClickFixtureButton",1)[1].split("public static bool EnterFixtureModel",1)[0]
        self.assertEqual(native.count("SendInput("),1)
        dispatch = native.index("SendInput(")
        for guard in ("actualPid != pid", "GetForegroundWindow() != window", "GetAsyncKeyState",
                      "GetAncestor(WindowFromPoint(current), 2) != window", "current.X != x", "current.Y != y"):
            self.assertLess(native.index(guard),dispatch)
        activation = source.split("function Press-QuotaPreview",1)[1].split("foreach ($check",1)[0]
        self.assertEqual(activation.count("::ClickFixtureButton("),1)
        self.assertNotIn(".Invoke()",activation)
        self.assertEqual(activation.count("$target.SetFocus()"),1)
        self.assertEqual(activation.count("TryGetClickablePoint("),2)
        self.assertLess(activation.index("TryGetClickablePoint("),activation.index("$target.SetFocus()"))
        self.assertLess(activation.index("$target.SetFocus()"),activation.rindex("TryGetClickablePoint("))
        self.assertNotIn("EnterFixtureModel",activation)
        dispatch = activation.index("::ClickFixtureButton(")
        for guard in ("if (!$target.TryGetClickablePoint([ref]$point)) { exit 60 }", "AutomationElement]::FromPoint",
                      "Automation]::Compare($hit,$target)", "if (!$matched) { exit 61 }",
                      "Automation]::Compare($focused,$target)",
                      "$target.Current.Name -cne $preview", "$edit.Current.Value -cne $expectedModel"):
            self.assertLess(activation.rindex(guard),dispatch)

    def test_journal_timeout_markers_are_exact_and_staged(self):
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        pairs = (("INITIAL_SELECTED", "Press-Exact ($firstRun + $selectedSuffix)"),
                 ("INITIAL_READ", "Read-Journal $Sequence"),
                 ("NEIGHBOR_SWITCH", "Switch-ObservedRun $otherRun $firstRun"),
                 ("NEIGHBOR_READ", "Read-Journal 1"),
                 ("RETURN_SWITCH", "Switch-ObservedRun $firstRun $otherRun"),
                 ("RETURN_READ", "Read-Journal $Sequence"))
        cursor = source.index("if ($Status -ceq 'RUN_JOURNAL')")
        for stage, command in pairs:
            label = "JOURNAL_UIA_" + stage
            marker = source.index("'" + label + "'",cursor)
            cursor = source.index(command,marker)
            self.assertEqual(proof._journal_phase(b"ignored\n"+label.encode()+b"\r\n"),stage)
            self.assertIsNone(proof._journal_phase(label.encode()+b" private detail"))

    def test_quota_timeout_separates_compiler_window_tree_and_final_edit(self):
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        cases = (
            ("HELPER_LOAD_STARTED","Add-Type -Path","HELPER_READY"),
            ("WINDOW_CHECK_STARTED","Assert-Selection","WINDOW_VERIFIED"),
            ("RESULT_WINDOW_CHECK_STARTED","Assert-Selection","RESULT_TREE_REQUESTED"),
            ("RESULT_TREE_REQUESTED","$root.FindAll","RESULT_TREE_RETURNED"),
            ("FINAL_EDIT_CHECK_STARTED","$value.Current.Value","FINAL_EDIT_VERIFIED"),
        )
        for start, call, end in cases:
            with self.subTest(stage=start):
                begin = source.index("_"+start+'"')
                finish = source.index("_"+end+'"',begin)
                self.assertIn(call,source[begin:finish])
                for phase in ("SUPPORTED","UNSUPPORTED"):
                    for label in (start,end):
                        token = phase+"_"+label
                        event = ("QUOTA_POLICY_"+token).encode()
                        self.assertEqual(proof._quota_phase(b"untrusted row\n"+event),token)
                        self.assertIsNone(proof._quota_phase(event+b" extra"))
        self.assertIsNone(proof._quota_phase(b"QUOTA_POLICY_UNSUPPORTED_PRIVATE_DETAILS"))

    def test_quota_requires_model_on_result_not_only_in_the_edit_control(self):
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        scope = source[source.index("$matchingModel = Text-Count"):source.index('QUOTA_POLICY_UIA_MATCHED')]
        self.assertIn("('Model: ' + $check.Value) $texts", scope)
        self.assertIn("('Model: ' + $check.OtherModel) $texts", scope)
        self.assertIn("$matchingModel -ge 1 -and $otherModel -eq 0", scope)
        self.assertIn("($matchingModel -lt 1 -or $otherModel -ne 0)) { exit 50 }", scope)

    def test_quota_waits_on_exact_read_only_marker_before_full_snapshot(self):
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        start = source.index('$readyNames =')
        phase1 = source.index('_READY_PROBE_REQUESTED"', start)
        phase2 = source.index('_READY_PROBE_RETURNED"', phase1)
        complete = source.index('$snapshot = Read-QuotaPreview', phase2)
        window = source.index('_READY_WINDOW_CHECK_STARTED"', start)
        self.assertIn('Assert-Selection', source[window:phase1])
        exhausted = source.index('_READY_BUDGET_EXHAUSTED_$evidence"', phase2)
        self.assertLess(exhausted, complete)
        self.assertIn('$readyNode.Cached.Name -cne $pendingName', source[phase2:exhausted])
        self.assertIn('$pendingObserved = $true', source[phase2:exhausted])
        self.assertIn("'Model: ' + $check.Value", source[start:phase1])
        self.assertIn('$root.FindFirst', source[phase1:phase2])
        self.assertNotIn('$root.FindAll', source[start:complete])
        self.assertEqual(source.count('$snapshot = Read-QuotaPreview'),1)
        for model in ("SUPPORTED", "UNSUPPORTED"):
            for step in ("READY_WINDOW_CHECK_STARTED", "READY_PROBE_REQUESTED", "READY_PROBE_RETURNED",
                         "READY_BUDGET_EXHAUSTED_PENDING_SEEN", "READY_BUDGET_EXHAUSTED_PENDING_NOT_SEEN"):
                marker = f"QUOTA_POLICY_{model}_{step}".encode("ascii")
                self.assertEqual(proof._quota_phase(marker), model+"_"+step)
                self.assertIsNone(proof._quota_phase(marker+b" extra"))

    def test_quota_stages_distinguish_boot_root_and_first_result_read(self):
        source = Path(proof.__file__).with_suffix(".ps1").read_text()
        boot = (source.index('_PROCESS_STARTED"'),source.index("Add-Type -AssemblyName"),
                source.index('_ROOT_REQUESTED"'),source.index("::FromHandle"),
                source.index('_ROOT_OBTAINED"'))
        self.assertEqual(boot,tuple(sorted(boot)))
        watch = (source.index('_SENT"'),source.index('_FIRST_READ_STARTED"'),
                 source.index('$snapshot = Read-QuotaPreview'),source.index('_FIRST_READ_RETURNED"'),
                 source.index('_BUSY"'))
        self.assertEqual(watch,tuple(sorted(watch)))
        for model in ("SUPPORTED","UNSUPPORTED"):
            for step in ("ROOT_REQUESTED","FIRST_READ_STARTED","FIRST_READ_RETURNED"):
                marker = f"QUOTA_POLICY_{model}_{step}".encode("ascii")
                self.assertEqual(proof._quota_phase(marker+b"\r\nprivate detail\n"),model+"_"+step)
                self.assertIsNone(proof._quota_phase(marker+b" unrelated suffix"))
