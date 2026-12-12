"""Observe a pinned Orca installation in an already authorized disposable Win11 x64 lab."""
import argparse
from functools import partial
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from .export_acceptance import InvalidEvidence, _pinned_ledger
from .native_preflight import (_probe_windows_pipe, _windows_11_x64_host, _windows_display,
                               _windows_thread_desktop_input)
from .probe_orca_desktop_panel import inspect_desktop_panel
from .probe_orca_folder_install import PASS as FOLDER_PASS, inspect_folder_install
from .probe_orca_folder_task import REOPEN_READY
from .probe_orca_win11_install import file_view_lifecycle, retention_lifecycle, task_desktop
from .probe_orca_windows_runtime import (CLI_SHA, DESKTOP_SHA, OwnedProcessNotStopped,
                                         _cleanup, digest, inspect_runtime)

PREFLIGHT_READY = "WORKSTATION_PREFLIGHT_READY"
PASS = "WINDOWS_11_X64_SCOPED_FOLDER_PLUGIN_OBSERVED"
TASK_PASS = "WINDOWS_11_X64_SCOPED_TWO_RUN_TASK_OBSERVED"
STOP_PASS = "WINDOWS_11_X64_SCOPED_TWO_RUN_STOP_OBSERVED"
FILE_PASS = "WINDOWS_11_X64_SCOPED_TWO_RUN_FILE_CHANGES_TREE_OBSERVED"
MEMORY_PASS = "WINDOWS_11_X64_SCOPED_BOT_MEMORY_READS_OBSERVED"
MEMORY_DELETE_PASS = "WINDOWS_11_X64_SCOPED_BOT_MEMORY_DELETE_OBSERVED"
JOURNAL_PASS = "WINDOWS_11_X64_SCOPED_PAGED_RUN_JOURNAL_OBSERVED"
FILE_VISIBLE_PASS = "WINDOWS_11_X64_SCOPED_TWO_RUN_FILE_CHANGES_ACCESSIBLE_OBSERVED"
RECOVERY_PASS = "WINDOWS_11_X64_SCOPED_CHECKOUT_RECOVERY_OBSERVED"
QUOTA_PASS = "WINDOWS_11_X64_SCOPED_CACHE_ONLY_QUOTA_MODELS_OBSERVED"
CASES = {"panel": ({PASS: "SCOPED_PANEL_SMOKE"}, "FOLDER_PLUGIN_SMOKE_UNCONFIRMED"),
         "two-run-task": ({TASK_PASS: "SCOPED_TWO_RUN_TASK_HANDOFF"}, "TWO_RUN_TASK_SMOKE_UNCONFIRMED"),
         "two-run-stop": ({STOP_PASS: "SCOPED_TWO_RUN_STOP"}, "TWO_RUN_STOP_SMOKE_UNCONFIRMED"),
         "bot-memory": ({MEMORY_PASS: "SCOPED_BOT_MEMORY_READ_AND_REVOCATION"}, "BOT_MEMORY_SMOKE_UNCONFIRMED"),
         "bot-memory-delete": ({MEMORY_DELETE_PASS: "SCOPED_BOT_MEMORY_DELETE_AND_RECOVERY"},
                               "BOT_MEMORY_DELETE_SMOKE_UNCONFIRMED"),
         "run-journal": ({JOURNAL_PASS: "SCOPED_PAGED_RUN_JOURNAL"}, "RUN_JOURNAL_SMOKE_UNCONFIRMED"),
         "checkout-recovery": ({RECOVERY_PASS: "SCOPED_CHECKOUT_RECOVERY_AFTER_STOP"},
                               "CHECKOUT_RECOVERY_SMOKE_UNCONFIRMED"),
         "quota-model": ({QUOTA_PASS: "SCOPED_ACCESSIBLE_CACHE_ONLY_QUOTA_MODELS"},
                         "QUOTA_MODEL_SMOKE_UNCONFIRMED"),
         "two-run-file-changes": ({FILE_PASS: "SCOPED_TWO_RUN_FILE_CHANGES_TREE_NOT_VIEWPORT",
                                  FILE_VISIBLE_PASS: "SCOPED_TWO_RUN_FILE_CHANGES_ACCESSIBILITY"},
                                 "FILE_CHANGES_SMOKE_UNCONFIRMED")}


# Do not remove a profile if another listener may still own it, or
# continue the suite on a host whose isolation could not be verified.
_PROFILE_ISOLATION_BLOCKERS = frozenset({
    "PROFILE_BASELINE_UNCONFIRMED", "WINDOWS_BASELINE_STATUS_TIMEOUT",
    "OTHER_PROFILE_NOT_ISOLATED", "WINDOWS_REOPEN_NOT_ISOLATED",
    "WINDOWS_REOPEN_BASELINE_TIMEOUT",
})
_PRESERVE_SCRATCH = _PROFILE_ISOLATION_BLOCKERS | {"OWNED_PROCESS_STOP_UNCONFIRMED"}


def run(*, install, scratch, expected_candidate, authorized_lab, case="panel", preflight_only=False):
    checkout = Path(__file__).resolve().parents[1]
    candidate = None
    expected, outcome = CASES.get(case, ({},None)) if isinstance(case, str) else ({},None)

    def receipt(outcome):
        report = {"classification": outcome, "candidate": candidate, "orcaInstaller": "NOT_RUN",
                  "nativeGui": "NOT_RUN" if preflight_only else expected.get(outcome, "NOT_VERIFIED"),
                  "provider": "NOT_RUN", "windowsAcceptance": "NOT_RUN"}
        if case=="checkout-recovery":
            report["worktreeRecoveryChanges"] = ("TRACKED_EDIT_AND_DELETION_PLUS_UNTRACKED_FILE"
                                                  if outcome==RECOVERY_PASS else "NOT_RUN")
        if case=="quota-model":
            report["cachedQuotaModel"] = ("TWO_EXACT_CACHE_ONLY_RESULTS_NO_ACCOUNT_CHANGE"
                                           if outcome==QUOTA_PASS else "NOT_RUN")
        if case=="bot-memory-delete":
            report["botMemoryDelete"] = ("STALE_CONFIRMATION_REJECTED_FRESH_TARGET_TOMBSTONED_NEIGHBOR_RETAINED"
                                         if outcome==MEMORY_DELETE_PASS else "NOT_RUN")
            report["botMemoryDeleteRecovery"] = ("OLDER_CHECKPOINT_RESTORED_WITH_EXACT_TOMBSTONE_AFTER_REINDEX"
                                                 if outcome==MEMORY_DELETE_PASS else "NOT_RUN")
        return report

    if not authorized_lab:
        return receipt("LAB_NOT_AUTHORIZED")
    if not expected:
        return receipt("CASE_UNCONFIRMED")
    if sys.platform != "win32" or _windows_11_x64_host("windows") != "native_x64_workstation":
        return receipt("WORKSTATION_UNCONFIRMED")
    if _windows_display() != "possible":
        return receipt("VISIBLE_STATION_UNCONFIRMED")
    if type(expected_candidate) is not str or not re.fullmatch(r"[a-f0-9]{40}",expected_candidate):
        return receipt("CANDIDATE_UNCONFIRMED")
    try:
        if _pinned_ledger(checkout)[0] != expected_candidate:
            return receipt("CANDIDATE_UNCONFIRMED")
        candidate = expected_candidate
    except (InvalidEvidence, OSError, UnicodeError):
        return receipt("CANDIDATE_UNCONFIRMED")
    try:
        if any(not path.is_absolute() or not path.is_dir() or path.resolve(strict=True) != path
               for path in (install, scratch)):
            return receipt("PATH_UNCONFIRMED")
        if (scratch.is_relative_to(install) or scratch.is_relative_to(checkout)
                or install.is_relative_to(scratch)):
            return receipt("PATH_UNCONFIRMED")
        cli, desktop = install / "resources" / "bin" / "orca.exe", install / "Orca.exe"
        if any(not path.is_file() or path.resolve(strict=True) != path or digest(path) != pin
               for path,pin in ((cli, CLI_SHA), (desktop, DESKTOP_SHA))):
            return receipt("ORCA_IDENTITY_UNCONFIRMED")
    except (OSError, RuntimeError):
        return receipt("PATH_OR_ORCA_UNCONFIRMED")
    if case in {"checkout-recovery","quota-model","bot-memory-delete"}:
        if _windows_thread_desktop_input()!="receiving_input":
            return receipt("INPUT_DESKTOP_UNCONFIRMED")
        if _probe_windows_pipe("windows").get("status")!="available":
            return receipt("PRIVATE_NAMED_PIPE_UNCONFIRMED")
    if preflight_only:
        # Reading both pins and the exact candidate is not evidence that the
        # app runs or that its profile can be created or observed.
        return receipt(PREFLIGHT_READY)
    try:
        temp = TemporaryDirectory(prefix="dslp-workstation-", dir=scratch, delete=False)
    except OSError:
        return receipt("SCRATCH_UNAVAILABLE")
    try:
        reopen = {}
        if case == "two-run-file-changes":
            worker, reopen = file_view_lifecycle(candidate, file_tree_success=FILE_PASS,
                                                 file_view_success=FILE_VISIBLE_PASS)
            reopen["bind_desktop_identity"] = True
        elif case == "checkout-recovery":
            worker, reopen = retention_lifecycle(candidate,retention_success=RECOVERY_PASS)
            reopen["bind_desktop_identity"] = True
        elif case == "quota-model":
            worker = partial(task_desktop,candidate=candidate,quota_model=True,
                             quota_model_success=QUOTA_PASS)
            reopen = {"bind_desktop_identity": True}
        elif case in {"bot-memory","bot-memory-delete"}:
            from .probe_orca_folder_bot_schedule import READY
            handoff = {}
            deleting = case == "bot-memory-delete"
            worker = partial(task_desktop, candidate=candidate, handoff=handoff, bot_memory=not deleting,
                             bot_memory_delete=deleting, bot_memory_success=MEMORY_PASS,
                             bot_memory_delete_success=MEMORY_DELETE_PASS)
            reopen = {"bind_desktop_identity": True, "reopen_after": READY,
                      "reopen_worker": partial(worker, reopened=True)}
            if deleting:
                from .probe_orca_memory_delete import configure_offline
                reopen["before_reopen"] = partial(configure_offline,handoff=handoff)
        elif case != "panel":
            worker = partial(task_desktop, candidate=candidate, folder_task=True, handoff={}, two_runs=True,
                             stop=case=="two-run-stop", run_journal=case=="run-journal",
                             two_run_task_success=TASK_PASS, two_run_stop_success=STOP_PASS,
                             run_journal_success=JOURNAL_PASS)
            reopen = {"bind_desktop_identity": True, "reopen_after": REOPEN_READY,
                      "reopen_worker": partial(worker, reopened=True)}
        else:
            worker = partial(inspect_desktop_panel, worker_probe=inspect_folder_install,
                             worker_success=FOLDER_PASS, success=PASS)
        observed = inspect_runtime(cli, Path(temp.name), os.environ, worker=worker, desktop=desktop,
                                   group_flag=subprocess.CREATE_NEW_PROCESS_GROUP, **reopen)
        if observed in _PROFILE_ISOLATION_BLOCKERS:
            outcome = observed
        elif observed in expected:
            outcome = observed if _pinned_ledger(checkout)[0] == candidate else "CANDIDATE_CHANGED"
    except OwnedProcessNotStopped:
        outcome = "OWNED_PROCESS_STOP_UNCONFIRMED"
    except (OSError, ValueError, InvalidEvidence, subprocess.SubprocessError):
        pass
    finally:
        if outcome not in _PRESERVE_SCRATCH and not _cleanup(temp):
            outcome = "SCRATCH_CLEANUP_UNCONFIRMED"
    return receipt(outcome)


SUITE_PASS = "WINDOWS_11_X64_SCOPED_FIXTURE_SUITE_OBSERVED"
SUITE_BLOCKERS = frozenset({
    "LAB_NOT_AUTHORIZED", "WORKSTATION_UNCONFIRMED", "VISIBLE_STATION_UNCONFIRMED",
    "INPUT_DESKTOP_UNCONFIRMED", "PRIVATE_NAMED_PIPE_UNCONFIRMED", "CANDIDATE_UNCONFIRMED",
    "CANDIDATE_CHANGED", "PATH_UNCONFIRMED", "ORCA_IDENTITY_UNCONFIRMED",
    "PATH_OR_ORCA_UNCONFIRMED", "SCRATCH_UNAVAILABLE", "OWNED_PROCESS_STOP_UNCONFIRMED",
    "SCRATCH_CLEANUP_UNCONFIRMED",
}) | _PROFILE_ISOLATION_BLOCKERS


def run_suite(*, install, scratch, expected_candidate, authorized_lab, preflight_only=False):
    """Run supported smoke cases in separate owned profiles, never the product matrix."""
    inputs = {"install":install, "scratch":scratch, "expected_candidate":expected_candidate,
              "authorized_lab":authorized_lab}
    baseline = run(**inputs,case="checkout-recovery",preflight_only=True)
    if preflight_only:
        return baseline
    candidate = baseline.get("candidate")
    if (type(expected_candidate) is not str or candidate!=expected_candidate or
            not re.fullmatch(r"[a-f0-9]{40}",expected_candidate)):
        candidate = None
    report = {"classification":"WORKSTATION_SCOPE_SUITE_BLOCKED","candidate":candidate,
              "preflight":baseline["classification"],"cases":[],"scopedPassed":0,
              "scopedRequired":len(CASES),"orcaInstaller":"NOT_RUN","provider":"NOT_RUN",
              "windowsAcceptance":"NOT_RUN"}
    if candidate is None or baseline["classification"]!=PREFLIGHT_READY:
        return report
    blocker = None
    for case,(expected,uncertain) in CASES.items():
        if blocker:
            report["cases"].append({"case":case,"classification":"NOT_RUN"})
            continue
        result = run(**inputs,case=case)
        outcome = result.get("classification")
        if outcome in SUITE_BLOCKERS:
            blocker = outcome
        elif result.get("candidate")!=candidate:
            outcome = blocker = "CANDIDATE_CHANGED"
        elif outcome in expected:
            if (result.get("nativeGui") == expected[outcome] and
                    all(result.get(key)=="NOT_RUN" for key in ("orcaInstaller","provider","windowsAcceptance"))):
                report["scopedPassed"] += 1
            else:
                outcome = uncertain
        else:
            outcome = uncertain
        report["cases"].append({"case":case,"classification":outcome})
    report["classification"] = ("WORKSTATION_SCOPE_SUITE_BLOCKED" if blocker else SUITE_PASS
                                if report["scopedPassed"]==len(CASES) else "WORKSTATION_SCOPE_SUITE_INCOMPLETE")
    if blocker:
        report["blockedBy"] = blocker
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", required=True, type=Path, help="canonical root of the existing pinned Orca installation")
    parser.add_argument("--scratch", required=True, type=Path, help="existing disposable lab scratch root")
    parser.add_argument("--candidate", required=True, dest="expected_candidate", help="full Git SHA of the clean checkout")
    parser.add_argument("--case", choices=(*CASES,"smoke-suite"), default="panel",
                        help="run an individual fixture or all supported smoke cases in separate profiles")
    parser.add_argument("--preflight-only", action="store_true",
                        help="check pinned lab prerequisites without creating a profile or launching Orca")
    parser.add_argument("--authorized-lab", action="store_true",
                        help="affirm that this is a separately approved disposable lab, not a production profile")
    args = parser.parse_args()
    if args.case=="smoke-suite":
        options = vars(args).copy()
        options.pop("case")
        result = run_suite(**options)
        expected = (PREFLIGHT_READY,) if args.preflight_only else (SUITE_PASS,)
    else:
        result = run(**vars(args))
        expected = (PREFLIGHT_READY,) if args.preflight_only else CASES[args.case][0]
    print(json.dumps(result, sort_keys=True))
    return 0 if result["classification"] in expected else 1


if __name__ == "__main__":
    raise SystemExit(main())
