import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from scripts import workstation_smoke as smoke


class WorkstationSmokeTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.install = self.root / "installation"
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.cli = self.install / "resources" / "bin" / "orca.exe"
        self.cli.parent.mkdir(parents=True)
        self.cli.write_bytes(b"fixture cli")
        (self.install / "Orca.exe").write_bytes(b"fixture desktop")
        self.candidate = "a" * 40
        self.mock("sys.platform", "win32")
        self.host = self.mock("_windows_11_x64_host", return_value="native_x64_workstation")
        self.display = self.mock("_windows_display", return_value="possible")
        self.source = self.mock("_pinned_ledger", return_value=(self.candidate, []))
        self.identity = self.mock("digest", side_effect=lambda p:
                                 smoke.CLI_SHA if p == self.cli else smoke.DESKTOP_SHA)
        self.runtime = self.mock("inspect_runtime", return_value=smoke.PASS)
        self.mock("subprocess.CREATE_NEW_PROCESS_GROUP", 512, create=True)

    def mock(self, name, *args, **kwargs):
        patcher = mock.patch("scripts.workstation_smoke." + name, *args, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def invoke(self, **changes):
        args = dict(install=self.install, scratch=self.scratch, expected_candidate=self.candidate,
                    authorized_lab=True)
        return smoke.run(**(args | changes))

    def test_host_authority_and_session_fail_closed(self):
        for opt, host, window, reason in (
            (False, "native_x64_workstation", "possible", "LAB_NOT_AUTHORIZED"),
            (True, "not_workstation", "possible", "WORKSTATION_UNCONFIRMED"),
            (True, "native_x64_workstation", "unknown", "VISIBLE_STATION_UNCONFIRMED"),
        ):
            self.host.return_value, self.display.return_value = host, window
            self.assertEqual(self.invoke(authorized_lab=opt)["classification"], reason)
        self.runtime.assert_not_called()
        self.source.assert_not_called()
        self.identity.assert_not_called()
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_candidate_installation_or_scratch_mismatch_never_launches(self):
        self.assertEqual(self.invoke(expected_candidate="b"*40)["classification"], "CANDIDATE_UNCONFIRMED")
        self.assertEqual(self.invoke(scratch=self.cli.parent)["classification"], "PATH_UNCONFIRMED")
        self.identity.side_effect = None
        self.identity.return_value = "0" * 64
        self.assertEqual(self.invoke()["classification"], "ORCA_IDENTITY_UNCONFIRMED")
        self.runtime.assert_not_called()
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_smoke_only_uses_a_fresh_profile_and_discards_private_output(self):
        def run(cli, fixture_parent, env, **kwargs):
            self.assertEqual(cli, self.cli)
            self.assertEqual(kwargs["desktop"], self.install / "Orca.exe")
            self.assertEqual(fixture_parent.parent.resolve(), self.scratch)
            self.assertEqual(list(fixture_parent.iterdir()), [])
            (fixture_parent / "private.log").write_text("no public output")
            return smoke.PASS
        self.runtime.side_effect = run
        receipt = self.invoke()
        self.assertEqual(receipt["classification"], smoke.PASS)
        self.assertEqual(receipt["candidate"], self.candidate)
        self.assertEqual(receipt["provider"], "NOT_RUN")
        self.assertEqual(receipt["windowsAcceptance"], "NOT_RUN")
        self.assertNotIn(os.fspath(self.root), str(receipt))
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_partial_success_does_not_survive_candidate_change_or_cleanup_failure(self):
        self.source.side_effect = [(self.candidate, []), ("b"*40, [])]
        self.assertEqual(self.invoke()["classification"], "CANDIDATE_CHANGED")
        self.source.side_effect = None

        def cleanup(temp):
            temp.cleanup()
            return False
        self.mock("_cleanup", side_effect=cleanup)
        self.assertEqual(self.invoke()["classification"], "SCRATCH_CLEANUP_UNCONFIRMED")

    def test_two_run_task_uses_an_owned_reopen_on_an_authorized_workstation(self):
        self.runtime.return_value = "WINDOWS_11_X64_SCOPED_TWO_RUN_TASK_OBSERVED"
        self.assertEqual(self.invoke(case="two-run-task",authorized_lab=False)["classification"],
                         "LAB_NOT_AUTHORIZED")
        self.assertEqual(self.invoke(case="other")["classification"],"CASE_UNCONFIRMED")
        self.runtime.assert_not_called()

        receipt = self.invoke(case="two-run-task")
        options = self.runtime.call_args.kwargs
        first, second = options["worker"], options["reopen_worker"]
        self.assertTrue(options["bind_desktop_identity"])
        self.assertEqual(options["reopen_after"],smoke.REOPEN_READY)
        self.assertEqual(first.keywords["candidate"],self.candidate)
        self.assertTrue(first.keywords["folder_task"])
        self.assertTrue(first.keywords["two_runs"])
        self.assertTrue(second.keywords["reopened"])
        self.assertEqual(second.keywords["two_run_task_success"],smoke.TASK_PASS)
        self.assertIs(first.keywords["handoff"],second.keywords["handoff"])
        self.assertEqual(receipt["classification"],self.runtime.return_value)
        self.assertEqual(receipt["nativeGui"],"SCOPED_TWO_RUN_TASK_HANDOFF")
        self.assertEqual(receipt["windowsAcceptance"],"NOT_RUN")
        self.assertEqual(receipt["provider"],"NOT_RUN")
        self.assertNotIn(os.fspath(self.root),str(receipt))
        self.assertEqual(list(self.scratch.iterdir()),[])

    def test_two_run_task_refuses_panel_only_or_historical_other_host_outcome(self):
        for unchanged in (smoke.PASS, "WINDOWS_11_ARM64_INSTALLED_FOLDER_PLUGIN_TWO_RUN_TASK_OBSERVED"):
            with self.subTest(outcome=unchanged):
                self.runtime.return_value = unchanged
                receipt = self.invoke(case="two-run-task")
                self.assertEqual(receipt["classification"],"TWO_RUN_TASK_SMOKE_UNCONFIRMED")
                self.assertEqual(receipt["nativeGui"],"NOT_VERIFIED")

    def test_two_run_stop_refuses_task_only_receipt_and_pins_owned_reopen(self):
        self.runtime.return_value = smoke.TASK_PASS
        self.assertEqual(self.invoke(case="two-run-stop")["classification"],"TWO_RUN_STOP_SMOKE_UNCONFIRMED")
        self.runtime.return_value = "WINDOWS_11_X64_SCOPED_TWO_RUN_STOP_OBSERVED"
        result = self.invoke(case="two-run-stop")
        self.assertEqual(result["classification"], self.runtime.return_value)
        self.assertEqual(result["nativeGui"], "SCOPED_TWO_RUN_STOP")
        self.assertEqual(result["provider"], "NOT_RUN")
        self.assertEqual(result["windowsAcceptance"], "NOT_RUN")
        options = self.runtime.call_args.kwargs
        self.assertTrue(options["bind_desktop_identity"])
        self.assertEqual(options["reopen_after"], smoke.REOPEN_READY)
        first, second = options["worker"], options["reopen_worker"]
        self.assertIs(first.keywords["handoff"], second.keywords["handoff"])
        self.assertTrue(first.keywords["two_runs"])
        self.assertTrue(second.keywords["reopened"])
        self.assertTrue(second.keywords["stop"])
        self.assertEqual(second.keywords["two_run_stop_success"],result["classification"])
        self.assertEqual(list(self.scratch.iterdir()),[])

    def test_file_changes_requires_exact_three_reopens_and_scoped_tree_receipt(self):
        from scripts.probe_orca_folder_file_view import A_READY, B_COMMIT_READY, REOPEN_READY as FILE_REOPEN
        self.runtime.return_value = smoke.STOP_PASS
        self.assertEqual(self.invoke(case="two-run-file-changes")["classification"],"FILE_CHANGES_SMOKE_UNCONFIRMED")
        self.runtime.return_value = "WINDOWS_11_X64_SCOPED_TWO_RUN_FILE_CHANGES_TREE_OBSERVED"
        result = self.invoke(case="two-run-file-changes")
        self.assertEqual(result["classification"],self.runtime.return_value)
        self.assertEqual(result["nativeGui"],"SCOPED_TWO_RUN_FILE_CHANGES_TREE_NOT_VIEWPORT")
        self.assertEqual(result["provider"],"NOT_RUN")
        self.assertEqual(result["windowsAcceptance"],"NOT_RUN")

        options = self.runtime.call_args.kwargs
        first = options["worker"]
        self.assertTrue(options["bind_desktop_identity"])
        self.assertEqual(options["reopen_after"],FILE_REOPEN)
        self.assertTrue(first.keywords["file_view"])
        self.assertEqual(first.keywords["candidate"],self.candidate)
        extra = options["additional_reopens"]
        self.assertEqual([label for label, _ in extra],[A_READY,B_COMMIT_READY])
        for phase, callback in zip(("b","a","b-after"), (options["reopen_worker"], extra[0][1], extra[1][1]), strict=True):
            self.assertTrue(callback.keywords["reopened"])
            self.assertEqual(callback.keywords.get("file_phase","b"),phase)
            self.assertIs(callback.keywords["handoff"],first.keywords["handoff"])
            self.assertEqual(callback.keywords["file_tree_success"],result["classification"])
        self.assertEqual(list(self.scratch.iterdir()),[])

    def test_file_changes_preserves_exact_viewport_accessibility_without_claiming_pixels(self):
        visible = "WINDOWS_11_X64_SCOPED_TWO_RUN_FILE_CHANGES_ACCESSIBLE_OBSERVED"
        for observed, expected in (
            ("WINDOWS_11_ARM64_INSTALLED_ACCESSIBLE_TWO_RUN_FILE_CHANGES","FILE_CHANGES_SMOKE_UNCONFIRMED"),
            (visible,visible),
        ):
            with self.subTest(observed=observed):
                self.runtime.return_value = observed
                receipt = self.invoke(case="two-run-file-changes")
                self.assertEqual(receipt["classification"],expected)
                self.assertEqual(receipt["nativeGui"],"SCOPED_TWO_RUN_FILE_CHANGES_ACCESSIBILITY"
                                 if observed==visible else "NOT_VERIFIED")
                self.assertEqual((receipt["provider"],receipt["windowsAcceptance"]),("NOT_RUN","NOT_RUN"))
                final = self.runtime.call_args.kwargs["additional_reopens"][-1][1]
                self.assertEqual(final.keywords["file_view_success"],visible)
        self.runtime.return_value = visible
        self.assertEqual(self.invoke(case="two-run-stop")["classification"],"TWO_RUN_STOP_SMOKE_UNCONFIRMED")

    def test_run_journal_keeps_the_exact_owned_case_and_host_receipt(self):
        from scripts.probe_orca_win11_install import SERVER_RUN_JOURNAL_PASS
        self.assertEqual(self.invoke(case="run-journal",authorized_lab=False)["classification"],
                         "LAB_NOT_AUTHORIZED")
        self.runtime.assert_not_called()
        self.runtime.return_value = SERVER_RUN_JOURNAL_PASS
        self.assertEqual(self.invoke(case="run-journal")["classification"],"RUN_JOURNAL_SMOKE_UNCONFIRMED")
        self.runtime.return_value = smoke.JOURNAL_PASS
        receipt = self.invoke(case="run-journal")
        self.assertEqual(receipt["classification"],smoke.JOURNAL_PASS)
        self.assertEqual(receipt["nativeGui"],"SCOPED_PAGED_RUN_JOURNAL")
        self.assertEqual((receipt["provider"],receipt["windowsAcceptance"]),("NOT_RUN","NOT_RUN"))
        options = self.runtime.call_args.kwargs
        self.assertTrue(options["bind_desktop_identity"])
        self.assertEqual(options["reopen_after"],smoke.REOPEN_READY)
        first, second = options["worker"].keywords, options["reopen_worker"].keywords
        self.assertEqual(first["candidate"],self.candidate)
        self.assertTrue(first["folder_task"] and first["two_runs"] and first["run_journal"])
        self.assertFalse(first["stop"])
        self.assertTrue(second["reopened"])
        self.assertEqual(second["run_journal_success"],smoke.JOURNAL_PASS)
        self.assertIs(first["handoff"],second["handoff"])

    def test_bot_memory_requires_owned_reopen_and_workstation_read_and_revocation(self):
        from scripts.probe_orca_folder_bot_schedule import READY
        from scripts.probe_orca_win11_install import SERVER_MEMORY_PASS
        self.assertEqual(self.invoke(case="bot-memory",authorized_lab=False)["classification"],
                         "LAB_NOT_AUTHORIZED")
        self.runtime.assert_not_called()
        for outside in (SERVER_MEMORY_PASS,smoke.JOURNAL_PASS,"BOT_MEMORY_REVOKE_UNCONFIRMED"):
            with self.subTest(outside=outside):
                self.runtime.return_value = outside
                self.assertEqual(self.invoke(case="bot-memory")["classification"],"BOT_MEMORY_SMOKE_UNCONFIRMED")
        self.runtime.return_value = smoke.MEMORY_PASS
        receipt = self.invoke(case="bot-memory")
        self.assertEqual(receipt["classification"],smoke.MEMORY_PASS)
        self.assertEqual(receipt["nativeGui"],"SCOPED_BOT_MEMORY_READ_AND_REVOCATION")
        self.assertEqual((receipt["orcaInstaller"],receipt["provider"],receipt["windowsAcceptance"]),
                         ("NOT_RUN","NOT_RUN","NOT_RUN"))
        options = self.runtime.call_args.kwargs
        self.assertTrue(options["bind_desktop_identity"])
        self.assertEqual(options["reopen_after"],READY)
        first, second = options["worker"].keywords, options["reopen_worker"].keywords
        self.assertEqual(first["candidate"],self.candidate)
        self.assertTrue(first["bot_memory"] and second["reopened"])
        self.assertEqual(second["bot_memory_success"],smoke.MEMORY_PASS)
        self.assertIs(first["handoff"],second["handoff"])
        self.assertNotIn(os.fspath(self.root),str(receipt))
        self.assertEqual(list(self.scratch.iterdir()),[])

    def test_checkout_recovery_requires_own_input_desktop_and_private_pipe_before_launch(self):
        desk = self.mock("_windows_thread_desktop_input",return_value="not_receiving_input")
        pipe = self.mock("_probe_windows_pipe",return_value={"status":"blocked"})
        self.assertEqual(self.invoke(case="checkout-recovery",authorized_lab=False)["classification"],
                         "LAB_NOT_AUTHORIZED")
        desk.assert_not_called()
        self.assertEqual(self.invoke(case="checkout-recovery")["classification"],"INPUT_DESKTOP_UNCONFIRMED")
        pipe.assert_not_called()
        desk.return_value = "receiving_input"
        self.assertEqual(self.invoke(case="checkout-recovery")["classification"],"PRIVATE_NAMED_PIPE_UNCONFIRMED")
        pipe.assert_called_once_with("windows")
        self.runtime.assert_not_called()
        self.assertEqual(list(self.scratch.iterdir()),[])

    def test_checkout_recovery_requires_exact_lab_outcome_after_owned_reopen(self):
        from scripts.probe_orca_folder_file_view import REOPEN_READY
        from scripts.probe_orca_win11_install import SERVER_RETENTION_PASS
        self.mock("_windows_thread_desktop_input",return_value="receiving_input")
        self.mock("_probe_windows_pipe",return_value={"status":"available"})
        for outside in (SERVER_RETENTION_PASS,smoke.STOP_PASS,"RETENTION_SELECT_UIA_TIMEOUT"):
            self.runtime.return_value = outside
            receipt = self.invoke(case="checkout-recovery")
            self.assertEqual((receipt["classification"],receipt["worktreeRecoveryChanges"]),
                             ("CHECKOUT_RECOVERY_SMOKE_UNCONFIRMED","NOT_RUN"))
        self.runtime.return_value = smoke.RECOVERY_PASS
        receipt = self.invoke(case="checkout-recovery")
        self.assertEqual(receipt["classification"],smoke.RECOVERY_PASS)
        self.assertEqual(receipt["nativeGui"],"SCOPED_CHECKOUT_RECOVERY_AFTER_STOP")
        self.assertEqual(receipt["worktreeRecoveryChanges"],"TRACKED_EDIT_AND_DELETION_PLUS_UNTRACKED_FILE")
        self.assertEqual((receipt["orcaInstaller"],receipt["provider"],receipt["windowsAcceptance"]),
                         ("NOT_RUN","NOT_RUN","NOT_RUN"))
        options = self.runtime.call_args.kwargs
        first,second = options["worker"].keywords,options["reopen_worker"].keywords
        self.assertTrue(options["bind_desktop_identity"])
        self.assertEqual(options["reopen_after"],REOPEN_READY)
        self.assertIs(first["handoff"],second["handoff"])
        self.assertEqual(first["candidate"],self.candidate)
        self.assertTrue(first["retention"] and second["reopened"])
        self.assertEqual(second["retention_success"],smoke.RECOVERY_PASS)
        self.assertEqual(list(self.scratch.iterdir()),[])

    def test_unconfirmed_profile_isolation_retains_scratch_and_stops_suite(self):
        cleanup = self.mock("_cleanup", side_effect=AssertionError("uncertain profile must not be removed"))
        self.mock("_windows_thread_desktop_input", return_value="receiving_input")
        self.mock("_probe_windows_pipe", return_value={"status":"available"})
        self.runtime.return_value = "WINDOWS_REOPEN_NOT_ISOLATED"
        args = dict(install=self.install,scratch=self.scratch,expected_candidate=self.candidate,authorized_lab=True)
        report = smoke.run_suite(**args)
        self.runtime.assert_called_once()
        cleanup.assert_not_called()
        self.assertEqual(report["preflight"],smoke.PREFLIGHT_READY)
        self.assertEqual(report["scopedPassed"],0)
        self.assertEqual(report["cases"][0]["classification"],"WINDOWS_REOPEN_NOT_ISOLATED")
        self.assertTrue(all(case["classification"]=="NOT_RUN" for case in report["cases"][1:]))
        self.assertEqual(len(list(self.scratch.iterdir())),1)
        self.assertEqual(report["windowsAcceptance"],"NOT_RUN")
        self.assertNotIn(os.fspath(self.root),str(report))

    def test_offline_configuration_failure_can_clean_owned_scratch(self):
        self.mock("_windows_thread_desktop_input", return_value="receiving_input")
        self.mock("_probe_windows_pipe", return_value={"status":"available"})
        self.runtime.return_value = "WINDOWS_REOPEN_PREPARATION_UNCONFIRMED"
        result = self.invoke(case="bot-memory-delete")
        self.assertEqual(result["classification"],"BOT_MEMORY_DELETE_SMOKE_UNCONFIRMED")
        self.assertEqual(result["botMemoryDelete"],"NOT_RUN")
        self.assertEqual(list(self.scratch.iterdir()),[])

    def test_memory_delete_requires_disposable_desktop_and_exact_receipt(self):
        from scripts.probe_orca_folder_bot_schedule import READY
        from scripts.probe_orca_memory_delete import PASS as SERVER_DELETE_PASS, configure_offline

        display = self.mock("_windows_thread_desktop_input", return_value="unconfirmed")
        pipe = self.mock("_probe_windows_pipe", return_value={"status":"unavailable"})
        case = "bot-memory-delete"
        self.assertEqual(self.invoke(case=case)["classification"],"INPUT_DESKTOP_UNCONFIRMED")
        pipe.assert_not_called()
        display.return_value = "receiving_input"
        self.assertEqual(self.invoke(case=case)["classification"],"PRIVATE_NAMED_PIPE_UNCONFIRMED")
        self.runtime.assert_not_called()
        pipe.return_value = {"status":"available"}
        preflight = self.invoke(case=case,preflight_only=True)
        self.assertEqual(preflight["classification"],smoke.PREFLIGHT_READY)
        self.assertEqual(preflight["botMemoryDelete"],"NOT_RUN")
        self.runtime.assert_not_called()

        self.runtime.return_value = SERVER_DELETE_PASS
        failed = self.invoke(case=case)
        self.assertEqual(failed["classification"],"BOT_MEMORY_DELETE_SMOKE_UNCONFIRMED")
        self.assertEqual(failed["botMemoryDeleteRecovery"],"NOT_RUN")
        self.runtime.return_value = smoke.MEMORY_DELETE_PASS
        result = self.invoke(case=case)
        kw = self.runtime.call_args.kwargs
        first, second, configure = (kw[k] for k in ("worker","reopen_worker","before_reopen"))
        self.assertTrue(kw["bind_desktop_identity"])
        self.assertEqual(kw["reopen_after"],READY)
        self.assertTrue(first.keywords["bot_memory_delete"])
        self.assertFalse(first.keywords["bot_memory"])
        self.assertTrue(second.keywords["reopened"])
        self.assertIs(configure.func,configure_offline)
        self.assertIs(first.keywords["handoff"],second.keywords["handoff"])
        self.assertIs(first.keywords["handoff"],configure.keywords["handoff"])
        self.assertEqual(second.keywords["bot_memory_delete_success"],smoke.MEMORY_DELETE_PASS)
        self.assertEqual(result["classification"],smoke.MEMORY_DELETE_PASS)
        self.assertEqual(result["botMemoryDeleteRecovery"],"OLDER_CHECKPOINT_RESTORED_WITH_EXACT_TOMBSTONE_AFTER_REINDEX")
        self.assertEqual(result["windowsAcceptance"],"NOT_RUN")
        self.assertEqual(result["provider"],"NOT_RUN")
        self.assertEqual(list(self.scratch.iterdir()),[])

    def test_quota_model_requires_exact_workstation_and_never_reports_provider_activity(self):
        from scripts.probe_orca_win11_install import SERVER_QUOTA_PASS,SERVER_QUOTA_SCRIPTED_PASS
        desk = self.mock("_windows_thread_desktop_input",return_value="unconfirmed")
        pipe = self.mock("_probe_windows_pipe",return_value={"status":"available"})
        self.assertEqual(self.invoke(case="quota-model")["classification"],"INPUT_DESKTOP_UNCONFIRMED")
        self.runtime.assert_not_called()
        pipe.assert_not_called()
        desk.return_value = "receiving_input"
        for outside in (SERVER_QUOTA_PASS,SERVER_QUOTA_SCRIPTED_PASS,smoke.RECOVERY_PASS):
            self.runtime.return_value = outside
            receipt = self.invoke(case="quota-model")
            self.assertEqual((receipt["classification"],receipt["cachedQuotaModel"]),
                             ("QUOTA_MODEL_SMOKE_UNCONFIRMED","NOT_RUN"))
        self.runtime.return_value = smoke.QUOTA_PASS
        receipt = self.invoke(case="quota-model")
        options = self.runtime.call_args.kwargs
        self.assertTrue(options["bind_desktop_identity"])
        self.assertNotIn("reopen_worker",options)
        worker = options["worker"].keywords
        self.assertEqual(worker["candidate"],self.candidate)
        self.assertTrue(worker["quota_model"])
        self.assertEqual(worker["quota_model_success"],smoke.QUOTA_PASS)
        self.assertEqual(receipt["nativeGui"],"SCOPED_ACCESSIBLE_CACHE_ONLY_QUOTA_MODELS")
        self.assertEqual(receipt["cachedQuotaModel"],"TWO_EXACT_CACHE_ONLY_RESULTS_NO_ACCOUNT_CHANGE")
        self.assertEqual((receipt["provider"],receipt["windowsAcceptance"]),("NOT_RUN","NOT_RUN"))
        self.assertEqual(len(list(self.scratch.iterdir())),0)

    def test_smoke_suite_runs_only_exact_scoped_cases_and_continues_independently(self):
        calls = []

        def one(**inputs):
            self.assertTrue(inputs["authorized_lab"])
            self.assertEqual(inputs["expected_candidate"],self.candidate)
            case = inputs["case"]
            calls.append((case,inputs.get("preflight_only",False)))
            if inputs.get("preflight_only"):
                return {"candidate":self.candidate,"classification":smoke.PREFLIGHT_READY}
            expected,failure = smoke.CASES[case]
            if case=="two-run-task":
                return {"candidate":self.candidate,"classification":failure}
            outcome,gui = next(iter(expected.items()))
            return {"candidate":self.candidate,"classification":outcome,"nativeGui":gui,
                    "orcaInstaller":"NOT_RUN","provider":"NOT_RUN","windowsAcceptance":"NOT_RUN"}

        with mock.patch.object(smoke,"run",side_effect=one):
            report = smoke.run_suite(install=self.install,scratch=self.scratch,
                                     expected_candidate=self.candidate,authorized_lab=True)
        self.assertEqual(calls,[("checkout-recovery",True),*((case,False) for case in smoke.CASES)])
        self.assertEqual(report["classification"],"WORKSTATION_SCOPE_SUITE_INCOMPLETE")
        self.assertEqual(report["scopedPassed"],len(smoke.CASES)-1)
        self.assertEqual(report["scopedRequired"],len(smoke.CASES))
        self.assertEqual(report["windowsAcceptance"],"NOT_RUN")
        self.assertNotIn("blockedBy",report)

    def test_smoke_suite_clean_result_still_cannot_certify_the_product(self):
        inputs = dict(install=self.install,scratch=self.scratch,expected_candidate=self.candidate,authorized_lab=True)
        preflight = {"candidate":self.candidate,"classification":smoke.PREFLIGHT_READY}
        successes = []
        for expected,_ in smoke.CASES.values():
            outcome,gui = next(iter(expected.items()))
            successes.append({"candidate":self.candidate,"classification":outcome,"nativeGui":gui,
                              "orcaInstaller":"NOT_RUN","provider":"NOT_RUN","windowsAcceptance":"NOT_RUN"})
        for tampered in (False,True):
            with self.subTest(tampered=tampered), mock.patch.object(smoke,"run",side_effect=[
                    preflight,{**successes[0],"provider":"PASS"} if tampered else successes[0],*successes[1:]]):
                report = smoke.run_suite(**inputs)
            self.assertEqual(report["classification"],"WORKSTATION_SCOPE_SUITE_INCOMPLETE" if tampered else smoke.SUITE_PASS)
            self.assertEqual(report["scopedPassed"],len(successes)-int(tampered))
            self.assertEqual((report["provider"],report["windowsAcceptance"]),("NOT_RUN","NOT_RUN"))

    def test_smoke_suite_stops_after_uncertain_cleanup_and_rejects_hosted_receipts(self):
        cases = list(smoke.CASES.items())
        preflight = {"candidate":self.candidate,"classification":smoke.PREFLIGHT_READY}
        bad = {"candidate":self.candidate,"classification":"WINDOWS_SERVER_2025_X64_INSTALLED_FOLDER_PLUGIN_PANEL_OBSERVED"}
        unsafe = {"candidate":self.candidate,"classification":"OWNED_PROCESS_STOP_UNCONFIRMED"}
        with mock.patch.object(smoke,"run",side_effect=[preflight,bad,unsafe]) as one:
            report = smoke.run_suite(install=self.install,scratch=self.scratch,
                                     expected_candidate=self.candidate,authorized_lab=True)
        self.assertEqual(one.call_count,3)
        self.assertEqual(report["classification"],"WORKSTATION_SCOPE_SUITE_BLOCKED")
        self.assertEqual(report["blockedBy"],"OWNED_PROCESS_STOP_UNCONFIRMED")
        self.assertEqual(report["scopedPassed"],0)
        self.assertEqual(report["cases"][0]["classification"],cases[0][1][1])
        self.assertTrue(all(item["classification"]=="NOT_RUN" for item in report["cases"][2:]))
        self.assertEqual(report["windowsAcceptance"],"NOT_RUN")

    def test_preflight_checks_both_pins_without_writing_or_launching(self):
        temp = self.mock("TemporaryDirectory")
        receipt = self.invoke(case="run-journal",preflight_only=True)
        self.assertEqual(receipt,{
            "classification":smoke.PREFLIGHT_READY,"candidate":self.candidate,
            "nativeGui":"NOT_RUN","orcaInstaller":"NOT_RUN",
            "provider":"NOT_RUN","windowsAcceptance":"NOT_RUN",
        })
        self.assertEqual(self.identity.call_args_list,
                         [mock.call(self.cli),mock.call(self.install/"Orca.exe")])
        self.runtime.assert_not_called()
        temp.assert_not_called()
        self.assertEqual(list(self.scratch.iterdir()),[])

    def test_preflight_cannot_skip_host_desktop_candidate_or_install_checks(self):
        for changes, classification in (
            ({"authorized_lab":False},"LAB_NOT_AUTHORIZED"),
            ({"case":"other"},"CASE_UNCONFIRMED"),
            ({"expected_candidate":"b"*40},"CANDIDATE_UNCONFIRMED"),
            ({"scratch":self.cli.parent},"PATH_UNCONFIRMED"),
        ):
            with self.subTest(classification=classification):
                result = self.invoke(preflight_only=True,**changes)
                self.assertEqual(result["classification"],classification)
                self.assertEqual(result["nativeGui"],"NOT_RUN")
        self.display.return_value = "unknown"
        self.assertEqual(self.invoke(preflight_only=True)["classification"],"VISIBLE_STATION_UNCONFIRMED")
        self.display.return_value = "possible"
        self.identity.side_effect = None
        self.identity.return_value = "0"*64
        self.assertEqual(self.invoke(preflight_only=True)["classification"],"ORCA_IDENTITY_UNCONFIRMED")
        self.runtime.assert_not_called()
        self.assertEqual(list(self.scratch.iterdir()),[])

    def test_stop_uncertainty_preserves_the_fixture_for_lab_reconciliation(self):
        self.runtime.side_effect = smoke.OwnedProcessNotStopped()
        cleanup = self.mock("_cleanup")
        self.assertEqual(self.invoke()["classification"], "OWNED_PROCESS_STOP_UNCONFIRMED")
        cleanup.assert_not_called()
        self.assertEqual(len(list(self.scratch.iterdir())), 1)
