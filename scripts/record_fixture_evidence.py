"""Run explicit portable test slices and emit fixture observations for the 89-row exporter.

Successful fixture results are development evidence only. Never use this
script to certify an installed GUI, model session, live account or remote host.
"""
import argparse
import json
from pathlib import Path
import platform
import re
import subprocess
import sys

if __package__:
    from .export_acceptance import CHECKOUT, InvalidEvidence, _pinned_ledger
else:
    from export_acceptance import CHECKOUT, InvalidEvidence, _pinned_ledger


DOMAIN = {
    "test_multi_run.py": ("M01-T01","M01-T04"),
    # Worktree fixture processes and scoped Stop, without native GUI/provider proof.
    "test_parallel_peer_fixture.py": ("E01",),
    "test_kernel.py": ("M01-T02","M01-T05"),
    "test_store.py": ("M01-T03",),
    # Real detached-reviewer Git checkouts and a subprocess using fixture code.
    # The native thread is synthetic; this remains portable development evidence.
    "test_git_review_revision.py": ("E02",),
    "test_review_failover_integration.py": ("E03","E04","M04-T02"),
    # M04 policy projection only: depleted primary, eligible secondary,
    # exclusions/auth reasons. No live identity, migration or native reauth.
    "test_quota_preview.py": ("M04-T01","M04-T06"),
    "test_bots.py": ("M06-T01","M06-T02","M06-T03","M06-T04","M06-T05"),
    "test_mcp.py": ("M07-T01","M07-T02","M07-T03","M07-T04","M07-T05","P02"),
    "test_browser.py": ("M08-T02","M08-T03","M08-T04"),
    "test_remote.py": ("M09-T01","M09-T02","M09-T03","M09-T04","M09-T05"),
    "test_memory.py": ("M10-T01","M10-T02","M10-T03","M10-T04","M10-T05"),
    "test_skills.py": ("M11-T01","M11-T02","M11-T03","M11-T04"),
    "test_automation.py": ("M12-T01","M12-T02","M12-T03","M12-T04","M12-T05"),
    "test_crash_boundary.py": ("E07","M13-T01"),
    # Real local worker restarts and stores, with a synthetic receiver only.
    # Store-incarnation fencing is not a native provider recovery/lease proof.
    "test_recovery_process.py": ("M13-T02","M13-T03","M13-T04"),
    "test_checkpoints.py": ("M13-T05",),
    "test_evaluation.py": ("M14-T01","M14-T02","M14-T03","M14-T05"),
    "test_telemetry_stop_load.py": ("M14-T04",),
    "test_plugins.py": ("P01","P03","P05"),
    # Disposable SQLite contribution and actual artifact digests only; not a
    # native Orca install/worker upgrade or a production data migration.
    "test_plugin_rollback_journey.py": ("E08",),
    "test_acp.py": ("G01",),
    "test_a2a.py": ("G02",),
    "test_connectors.py": ("G03",),
    "test_bot_evidence_integration.py": ("E05",),
}
# Select an exact portable control for each row. The full Runbox suite also
# contains optional filesystem-capability tests and runs separately in CI.
RUNBOX_DOMAIN = (
    ("M05-T01", "test_concurrent_allocations_keep_live_ports_cwd_and_runtime_dirs_separate"),
    ("M05-T02", "test_isolation_preflight_never_runs_git_or_allocates_for_unsupported_tier"),
    ("M05-T03", "test_restart_reconciles_only_the_exact_ready_checkout_without_replaying_setup"),
    ("M05-T04", "test_snapshot_replays_uncommitted_files_and_deletions"),
    ("M05-T05", "test_retention_is_read_only_and_distinguishes_dirty_pending_and_released"),
)
# Exact portable slices: contribution data/authority after disable and
# staged resource parity across two runtime pins, not native invocation.
EXACT_FIXTURES = (
    ('P04', 'DOMAIN', 'test_plugins.py', 'test_plugins.PluginTests.test_disable_retains_user_artifact_and_blocks_host_namespace_declarations'),
    ('M11-T05', 'DOMAIN', 'test_skills.py', 'test_skills.SkillTests.test_M11_T05_two_runtime_bindings_have_same_bytes_no_execution'),
    # One Stop/late-ACK cut point with a synthetic host, not a real account move.
    ('M04-T04', 'NEGATIVE_CONTROL', 'test_migration.py',
     'test_migration.MigrationTests.test_leased_move_holds_same_task_revision_but_not_neighbor_or_stop'),
    # Synthetic driver, no native window or credentials: page content grants
    # no control, unsupported capture stays blocked, and driver errors are redacted.
    ('M08-T05', 'NEGATIVE_CONTROL', 'test_playwright_adapter.py',
     'test_playwright_adapter.PlaywrightAdapterTests.test_untrusted_page_text_does_not_authorize_control_or_expose_driver_details'),
    # Real process exit and a synthetic receiver: detect an unsafe second send,
    # without substituting this check for installed recovery acceptance.
    ('E07', 'NEGATIVE_CONTROL', 'test_browser_form_permits.py',
     'test_browser_form_permits.BrowserFormPermitTests.test_process_death_after_target_commit_then_run_stop_does_not_replay'),
)
WORKER = {
    "tests-js/orca.test.mjs": ("M02-T01",),
    "tests-js/activity.test.mjs": ("M02-T02","M02-T04","E09"),
    "tests-js/paseo-native.test.mjs": ("M03-T05",),
}
# The complete Orca contract launches many real Python worker subprocesses.
# Keep a bounded per-slice deadline without silently dropping slow tests.
_WORKER_TIMEOUT = {"tests-js/orca.test.mjs": 180}
_DEFAULT_TIMEOUT = 30
_RAN = re.compile(r"(?m)^Ran ([0-9]+) tests?(?: in [0-9.]+s)?$")
_PY_OK = re.compile(r"(?m)^OK(?: \([^\r\n]*\))?$")
_NOT_EXECUTED = re.compile(r"(?:skipped|expected failures)[= ]([0-9]+)")
_NODE_TOTALS = re.compile(r"(?m)^# (tests|pass|fail|cancelled|skipped|todo) ([0-9]{1,8})$")


def node_pass_count(stdout):
    """Return the positive count only for one complete, all-passed TAP footer."""
    fields = _NODE_TOTALS.findall(stdout)
    totals = {key: int(value) for key, value in fields}
    if len(fields) != 6 or len(totals) != 6 or not totals["tests"]:
        return None
    if totals["tests"] != totals["pass"] or any(totals[k] for k in ("fail", "cancelled", "skipped", "todo")):
        return None
    return totals["tests"]


def _run(argv, is_python, *, expected_count=None, timeout=_DEFAULT_TIMEOUT):
    try:
        outcome = subprocess.run(argv,cwd=CHECKOUT,stdin=subprocess.DEVNULL,capture_output=True,
                                 timeout=timeout,text=True,encoding="utf-8",errors="replace",shell=False)
    except (OSError,subprocess.TimeoutExpired):
        return "BLOCKED"
    if outcome.returncode != 0:
        return "FAIL"
    log = outcome.stdout + outcome.stderr
    if is_python:
        counts = _RAN.findall(log)
        if (len(counts) != 1 or len(_PY_OK.findall(log)) != 1 or int(counts[0]) == 0
                or (expected_count is not None and int(counts[0]) != expected_count)
                or any(int(n) > 0 for n in _NOT_EXECUTED.findall(log))):
            return "NOT_RUN"
    elif node_pass_count(outcome.stdout) is None:
        return "NOT_RUN"
    return "PASS"


def _runbox_observations():
    return [
        {"id":row, "kind":"DOMAIN", "status":_run(
            [sys.executable,"-m","unittest","discover","-s","tests","-p","test_runbox.py",
             "-k","test_runbox.RunboxTests." + method,"-q"],True,expected_count=1)}
        for row,method in RUNBOX_DOMAIN
    ]


def build():
    candidate,_ = _pinned_ledger(CHECKOUT)
    records=_runbox_observations()
    for row, kind, filename, method in EXACT_FIXTURES:
        status = _run([sys.executable,"-m","unittest","discover","-s","tests","-p",filename,
                       "-k",method,"-q"],True,expected_count=1)
        records.append({"id":row,"kind":kind,"status":status})
    for filename, ids in DOMAIN.items():
        status=_run([sys.executable,"-m","unittest","discover","-s","tests","-p",filename,"-q"],True)
        records.extend({"id":case,"kind":"DOMAIN","status":status} for case in ids)
    for filename, ids in WORKER.items():
        status=_run(["node","--test","--test-reporter=tap",filename],False,
                    timeout=_WORKER_TIMEOUT.get(filename,_DEFAULT_TIMEOUT))
        records.extend({"id":case,"kind":"WORKER_CONTRACT","status":status} for case in ids)
    status = _run(["node","--test","--test-reporter=tap","tests-js/packaged-worker.test.mjs"],False)
    records.append({"id":"M02-T01","kind":"PACKAGE_STAGING","status":status})
    status = _run([sys.executable,"-m","unittest","discover","-s","tests","-p","test_packaged_schedule_timeline.py","-q"],True)
    records.append({"id":"M12-T03","kind":"PACKAGE_STAGING","status":status})
    status = _run([sys.executable,"-m","unittest","discover","-s","tests","-p","test_packaged_worktree_snapshot.py","-q"],True)
    records.append({"id":"M05-T04","kind":"PACKAGE_STAGING","status":status})
    status = _run([sys.executable,"-m","unittest","discover","-s","tests","-p","test_packaged_memory_reads.py","-q"],True)
    records.append({"id":"M10-T04","kind":"PACKAGE_STAGING","status":status})
    if _pinned_ledger(CHECKOUT)[0] != candidate:
        raise InvalidEvidence("Checkout changed during fixture collection.")
    return {"schemaVersion":1,"candidateCommit":candidate,"executionOS":platform.system(),
            "classification":"SYNTHETIC_FIXTURE","observations":records}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        report=build()
    except InvalidEvidence as err:
        print("Fixture evidence unavailable: "+str(err),file=sys.stderr)
        return 2
    print(json.dumps(report,sort_keys=True,ensure_ascii=True))
    return int(any(x["status"]=="FAIL" for x in report["observations"]))


if __name__=="__main__":
    raise SystemExit(main())
