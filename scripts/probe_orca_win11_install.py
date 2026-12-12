"""Exercise pinned Orca installers in isolated GitHub-hosted Windows VMs."""
import argparse
from functools import partial
import json
import os
import re
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from .native_preflight import machine_pair
from .probe_orca_desktop_panel import inspect_desktop_panel
from .probe_orca_windows_runtime import (OwnedProcessNotStopped, _cleanup, digest, inspect_runtime,
                                         local_status, profile_env, reobserve_primary)
from .probe_orca_windows_worker import inspect_windows_worker
from .probe_orca_folder_native_stop import PASS as SERVER_NATIVE_STOP_PASS
from .probe_orca_folder_goal import PASS as SERVER_GOAL_PASS, QUOTA_PASS as SERVER_QUOTA_PASS, REVIEW_HISTORY_PASS as SERVER_REVIEW_HISTORY_PASS, RUN_JOURNAL_PASS as SERVER_RUN_JOURNAL_PASS, PEER_BOARD_PASS as SERVER_PEER_BOARD_PASS
from .probe_orca_folder_mcp import PASS as SERVER_MCP_PASS
from .probe_orca_folder_goal import QUOTA_SCRIPTED_PASS as SERVER_QUOTA_SCRIPTED_PASS
from .probe_orca_folder_retention import PASS as SERVER_RETENTION_PASS
from .probe_orca_memory_delete import PASS as SERVER_MEMORY_DELETE_PASS
from .probe_orca_folder_bot_schedule import PASS as SERVER_BOT_PASS, MEMORY_PASS as SERVER_MEMORY_PASS
from .probe_orca_folder_rollback import PASS as SERVER_ROLLBACK_PASS

SETUP_SHA = "263727b65e69852362df45578bc44b3e0179b9170a4eee888acbf3c003a36d02"
CLI_SHA = "a86c55affb8e390f3a5434c0d9fa40b06e4df1087757cc63cdf77284f413a26e"
DESKTOP_SHA = "116cb7b9b16d19a575f28921e4495c45e8a29d8899e0e291f9f63bf80922e57a"
PASS = "WINDOWS_11_ARM64_INSTALLED_APP_PANEL_OBSERVED"
FOLDER_TASK_PASS = "WINDOWS_11_ARM64_INSTALLED_FOLDER_PLUGIN_TASK_HANDOFF_OBSERVED"
TASK_PASS = "WINDOWS_11_ARM64_INSTALLED_APP_TASK_HANDOFF_OBSERVED"
FOLDER_PASS = "WINDOWS_11_ARM64_INSTALLED_FOLDER_PLUGIN_PANEL_OBSERVED"
FOLDER_TWO_TASK_PASS = "WINDOWS_11_ARM64_INSTALLED_FOLDER_PLUGIN_TWO_RUN_TASK_OBSERVED"
RUNBOX_PASS = "WINDOWS_11_ARM64_INSTALLED_FOLDER_PLUGIN_RUNBOX_BOUND"
FILE_VIEW_PASS = "WINDOWS_11_ARM64_INSTALLED_ACCESSIBLE_TWO_RUN_FILE_CHANGES"
FILE_TREE_PASS = "WINDOWS_11_ARM64_INSTALLED_ACCESSIBILITY_TREE_TWO_RUN_FILE_CHANGES"
SERVER_PREFIX = "WINDOWS_SERVER_2025_X64"
SERVER_FILE_VIEW_PASS = SERVER_PREFIX + "_INSTALLED_ACCESSIBLE_TWO_RUN_FILE_CHANGES"
SERVER_FILE_TREE_PASS = SERVER_PREFIX + "_INSTALLED_ACCESSIBILITY_TREE_TWO_RUN_FILE_CHANGES"
SERVER_FILES = {FILE_VIEW_PASS: SERVER_FILE_VIEW_PASS, FILE_TREE_PASS: SERVER_FILE_TREE_PASS}
FOLDER_TWO_STOP_PASS = "WINDOWS_11_ARM64_INSTALLED_FOLDER_PLUGIN_TWO_RUN_STOP_OBSERVED"
SERVER_PASS = SERVER_PREFIX + "_INSTALLED_FOLDER_PLUGIN_PANEL_OBSERVED"
SERVER_TWO_TASK_PASS = SERVER_PREFIX + "_INSTALLED_FOLDER_PLUGIN_TWO_RUN_TASK_OBSERVED"
SERVER_TWO_STOP_PASS = SERVER_PREFIX + "_INSTALLED_FOLDER_PLUGIN_TWO_RUN_STOP_OBSERVED"
SERVER_PINS = (
    "orca-windows-setup.exe",
    "3b5ce75890158f4fcccddda3b2f9487f3bd2b621f4107fb98b52354273546b8d",
    "87218ecde18345310965f073743a8098b60a62f424a083ce1b0745d46a504d0a",
    "f932b0e74175447fb8d0e1d47e28296cfecd87f656acf1c11e3cb221e0a1361a",
)
CI = {
    "CI": "true", "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
    "RUNNER_OS": "Windows", "RUNNER_ARCH": "ARM64", "GITHUB_REPOSITORY": "cocastsu-spec/Dreaming-SLP",
    "GITHUB_REF": "refs/heads/dots/cross-platform",
}


def admitted_host(env, version, process_machine, native_machine):
    # Product type 1 is a Windows workstation (never Windows Server).
    return (all(env.get(key) == expected for key, expected in CI.items())
            and (version.major, version.product_type) == (10, 1) and version.build >= 22000
            and (process_machine, native_machine) == (0, 0xAA64))


def admitted_server(env, version, process_machine, native_machine):
    expected = {**CI, "RUNNER_ARCH": "X64"}
    return (all(env.get(key) == value for key, value in expected.items())
            and (version.major, version.product_type, version.build) == (10, 3, 26100)
            and (process_machine, native_machine) == (0, 0x8664))


def installer_command(setup, destination):
    if (not setup.is_absolute() or not destination.is_absolute()
            or any(char in str(path) for path in (setup, destination) for char in ('"', '\r', '\n'))):
        raise ValueError("Invalid literal installer path")
    # NSIS requires /D as the final, unquoted argument, even with spaces.
    return f'"{setup}" /S /D={destination}'



SERVER_DEPENDENCY_PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_BROWSER_DEPENDENCY_LABELS"

def task_desktop(cli, env, temp, *, desktop_identity, candidate, folder_task=False, handoff=None, reopened=False, two_runs=False, stop=False, runbox=False, file_view=False, file_phase="b", native_stop=None, goal=False, quota_model=False, quota_scripted=False, bot_schedule=False, rollback=False, review_history=False, run_journal=False, bot_memory=False, bot_memory_delete=False, retention=False, browser_dependency=False, peer_board=False, mcp_revoke=False,
                 two_run_task_success=FOLDER_TWO_TASK_PASS, two_run_stop_success=FOLDER_TWO_STOP_PASS,
                 file_tree_success=FILE_TREE_PASS, file_view_success=FILE_VIEW_PASS,
                 run_journal_success=SERVER_RUN_JOURNAL_PASS, bot_memory_success=SERVER_MEMORY_PASS,
                 retention_success=SERVER_RETENTION_PASS, quota_model_success=SERVER_QUOTA_PASS,
                 bot_memory_delete_success=SERVER_MEMORY_DELETE_PASS):
    from .probe_orca_owned_window import minimize_fixture_window
    from .probe_orca_panel_task import PASS as TASK_FORM_PASS, capture_live, inspect_task_form

    ready = ("RUNTIME_REACHABLE", desktop_identity)
    if reobserve_primary(lambda: local_status(cli, env)) != ready:
        return "LIVE_TASK_DESKTOP_IDENTITY_UNCONFIRMED"
    desktop_pid = desktop_identity[1]

    def prepare():
        return (local_status(cli, env) == ready and minimize_fixture_window(desktop_pid)
                and local_status(cli, env) == ready)

    if runbox or file_view or retention:
        from .probe_orca_folder_runbox import PASS as BOUND, inspect_runbox_setup
        from .probe_orca_folder_task import inspect_folder_task
        binding = inspect_runbox_setup
        if retention:
            if reopened:
                from .probe_orca_folder_retention import inspect_installed
                outcome = inspect_installed(cli,env,temp,pid=desktop_pid,handoff=handoff,prepare=prepare,
                                            capture=partial(capture_live,cli,env),
                                            identity=lambda:local_status(cli,env)==ready)
                return retention_success if outcome==SERVER_RETENTION_PASS else outcome
            from .probe_orca_folder_file_view import REOPEN_READY, seed_file_view
            binding = partial(binding,after_binding=partial(seed_file_view,handoff=handoff,retention_fixture=True))
        elif file_view:
            from .probe_orca_folder_file_view import (PASS as FILES_OBSERVED, TREE_PASS, REOPEN_READY,
                                                       inspect_reopened_file_view, seed_file_view)
            if reopened:
                from .probe_orca_file_accessibility import observe_file_view
                accessible = partial(observe_file_view, cli, env, desktop_pid,
                                     identity=lambda: local_status(cli, env) == ready)
                outcome = inspect_reopened_file_view(
                    temp, env, prepare=prepare, capture=partial(capture_live, cli, env),
                    handoff=handoff, stage=file_phase, accessible=accessible,
                    before_read=partial(accessible,peer_fallback=True) if file_phase == "b" else None)
                return {FILES_OBSERVED: file_view_success, TREE_PASS: file_tree_success}.get(outcome, outcome)
            binding = partial(binding, after_binding=partial(seed_file_view, handoff=handoff, bind_activity_fixture=True))
        worker = partial(inspect_folder_task, candidate=candidate, prepare=prepare, after_python=binding)
        return inspect_desktop_panel(cli, env, temp, worker_probe=worker,
                                     worker_success=REOPEN_READY if file_view or retention else BOUND,
                                     success=REOPEN_READY if file_view or retention else RUNBOX_PASS)

    if quota_model or quota_scripted:
        from .probe_orca_folder_goal import inspect_quota_only, observe_goal_ui
        from .probe_orca_folder_task import inspect_folder_task
        ui = partial(observe_goal_ui, cli, env, desktop_pid, identity=lambda: local_status(cli, env) == ready)
        expected = SERVER_QUOTA_SCRIPTED_PASS if quota_scripted else SERVER_QUOTA_PASS
        capture = partial(capture_live,cli,env,readable=True) if quota_scripted else None
        worker = partial(inspect_folder_task,candidate=candidate,prepare=prepare,capture=capture,
                         after_python=partial(inspect_quota_only,ui=ui,scripted=quota_scripted))
        return inspect_desktop_panel(cli, env, temp, worker_probe=worker, worker_success=expected,
                                     success=quota_model_success if quota_model else expected)

    if rollback:
        from .probe_orca_folder_rollback import inspect_replacement
        from .probe_orca_folder_task import inspect_folder_task
        worker = partial(inspect_folder_task,candidate=candidate,prepare=prepare,after_python=inspect_replacement)
        return inspect_desktop_panel(cli,env,temp,worker_probe=worker,
                                     worker_success=SERVER_ROLLBACK_PASS,success=SERVER_ROLLBACK_PASS)

    if bot_schedule or bot_memory or bot_memory_delete:
        from .probe_orca_folder_bot_schedule import READY, inspect_bot_memory, inspect_bots, observe_bot_ui, setup_bots
        from .probe_orca_folder_task import inspect_folder_task
        if reopened:
            ui = partial(observe_bot_ui,cli,env,desktop_pid,identity=lambda:local_status(cli,env)==ready)
            if bot_memory_delete:
                from .probe_orca_memory_delete import inspect_installed
                outcome = inspect_installed(temp,env,handoff,ui=lambda bot,stage: ui(bot,"none",stage))
                return bot_memory_delete_success if outcome == SERVER_MEMORY_DELETE_PASS else outcome
            if bot_memory:
                outcome = inspect_bot_memory(temp,env,handoff,ui=ui)
                return bot_memory_success if outcome == SERVER_MEMORY_PASS else outcome
            return inspect_bots(temp,env,handoff,ui=ui)
        worker = partial(inspect_folder_task,candidate=candidate,prepare=prepare,
                         after_python=partial(setup_bots,handoff=handoff))
        return inspect_desktop_panel(cli,env,temp,worker_probe=worker,worker_success=READY,success=READY)

    if folder_task:
        from .probe_orca_folder_task import REOPEN_READY, STOP_PASS, inspect_folder_task, inspect_reopened_task

        if reopened:
            if mcp_revoke:
                from .probe_orca_folder_mcp import inspect_installed_mcp
                from .probe_orca_folder_goal import observe_goal_ui
                ui = partial(observe_goal_ui, cli, env, desktop_pid, identity=lambda: local_status(cli, env) == ready)
                return inspect_installed_mcp(temp, env, handoff, ui=ui)
            if peer_board:
                from .probe_orca_folder_goal import inspect_installed_peer_board, observe_goal_ui
                ui = partial(observe_goal_ui, cli, env, desktop_pid, identity=lambda: local_status(cli, env) == ready)
                return inspect_installed_peer_board(temp, env, handoff, ui=ui)
            if browser_dependency:
                from .probe_orca_folder_dependency import PASS as DEPENDENCY_PASS, inspect_installed_dependency
                from .probe_orca_folder_goal import observe_goal_ui

                def identity():
                    return local_status(cli, env) == ready

                def ui(run, phase):
                    issue = observe_goal_ui(cli, env, desktop_pid, run, "NO_NEIGHBOR",
                                            "BROWSER_DEPENDENCY_" + phase, 1, identity=identity)
                    return issue or ("BROWSER_DEPENDENCY_" + phase + "_OBSERVED")

                outcome = inspect_installed_dependency(temp, env, handoff, ui=ui, identity=identity)
                return SERVER_DEPENDENCY_PASS if outcome == DEPENDENCY_PASS else outcome
            if run_journal:
                from .probe_orca_folder_goal import inspect_installed_run_journal, observe_goal_ui
                ui = partial(observe_goal_ui,cli,env,desktop_pid,identity=lambda:local_status(cli,env)==ready)
                outcome = inspect_installed_run_journal(temp,env,handoff,ui=ui)
                return run_journal_success if outcome == SERVER_RUN_JOURNAL_PASS else outcome
            if review_history:
                from .probe_orca_folder_goal import inspect_installed_review_history, observe_goal_ui
                ui = partial(observe_goal_ui,cli,env,desktop_pid,identity=lambda:local_status(cli,env)==ready)
                return inspect_installed_review_history(temp,env,handoff,ui=ui)
            if goal:
                from .probe_orca_folder_goal import inspect_installed_goal, observe_goal_ui
                ui = partial(observe_goal_ui,cli,env,desktop_pid,identity=lambda:local_status(cli,env)==ready)
                return inspect_installed_goal(temp,env,handoff,ui=ui)
            if native_stop is not None:
                from .probe_orca_folder_native_stop import inspect_installed_peer_stop
                from .probe_orca_peer_stop_accessibility import observe_peer_stop
                ui = partial(observe_peer_stop,cli,env,desktop_pid,identity=lambda:local_status(cli,env)==ready)
                return inspect_installed_peer_stop(native_stop,temp,env,handoff,ui=ui,
                                                   python=Path(sys.executable).resolve(strict=True))
            outcome = inspect_reopened_task(cli, env, temp, candidate=candidate, prepare=prepare, handoff=handoff, stop=stop)
            if stop:
                return two_run_stop_success if outcome == STOP_PASS else outcome
            return (two_run_task_success if two_runs else FOLDER_TASK_PASS) if outcome == TASK_FORM_PASS else outcome
        worker = partial(inspect_folder_task, candidate=candidate, prepare=prepare, handoff=handoff, two_runs=two_runs)
        result = REOPEN_READY if handoff is not None else TASK_FORM_PASS
        return inspect_desktop_panel(cli, env, temp, worker_probe=worker, worker_success=result,
                                     success=REOPEN_READY if handoff is not None else FOLDER_TASK_PASS)

    def observe(call, directory, scratch, isolated, _repository=None, *, python=None):
        return inspect_task_form(call,directory,scratch,isolated,candidate=candidate,prepare_window=prepare,
                                 capture=partial(capture_live,cli,env),python=python)

    worker=partial(inspect_windows_worker,configured=True,observer=observe)
    return inspect_desktop_panel(cli,env,temp,worker_probe=worker,worker_success=TASK_FORM_PASS,success=TASK_PASS)


def file_view_lifecycle(candidate, *, runbox=False, file_tree_success=FILE_TREE_PASS, file_view_success=FILE_VIEW_PASS):
    from .probe_orca_folder_file_view import A_READY, B_COMMIT_READY, REOPEN_READY
    worker = partial(task_desktop, candidate=candidate, runbox=runbox, file_view=True, handoff={},
                     file_tree_success=file_tree_success, file_view_success=file_view_success)
    return worker, {
        "reopen_worker": partial(worker, reopened=True),
        "reopen_after": REOPEN_READY,
        "additional_reopens": ((A_READY, partial(worker, reopened=True, file_phase="a")),
                               (B_COMMIT_READY, partial(worker, reopened=True, file_phase="b-after"))),
    }


def retention_lifecycle(candidate, *, retention_success=SERVER_RETENTION_PASS):
    from .probe_orca_folder_file_view import REOPEN_READY
    worker = partial(task_desktop,candidate=candidate,retention=True,handoff={},
                     retention_success=retention_success)
    return worker, {"reopen_worker":partial(worker,reopened=True),"reopen_after":REOPEN_READY}


def probe(setup, runner_temp, env, *, task_form=False, folder_plugin=False, folder_task=False,
          server_x64=False, two_runs=False, stop=False, runbox=False, file_view=False, native_stop=None, goal=False, quota_model=False, quota_scripted=False, bot_schedule=False, rollback=False, review_history=False, run_journal=False, bot_memory=False, bot_memory_delete=False, retention=False, browser_dependency=False, peer_board=False, mcp_revoke=False):
    two_runs = two_runs or stop or goal or review_history or run_journal or peer_board or mcp_revoke or native_stop is not None
    prefix = SERVER_PREFIX if server_x64 else "WINDOWS_11_ARM64"
    setup_name, setup_sha, cli_sha, desktop_sha = (SERVER_PINS if server_x64 else (
        "orca-windows-setup-arm64.exe", SETUP_SHA, CLI_SHA, DESKTOP_SHA))
    if server_x64 and (task_form or folder_plugin or folder_task or runbox or (two_runs and file_view)):
        raise ValueError("Unsupported Windows Server probe mode")
    if (goal or quota_model or quota_scripted or bot_schedule or bot_memory or bot_memory_delete or retention or rollback or review_history or run_journal or browser_dependency or peer_board or mcp_revoke) and not server_x64:
        raise ValueError("Unsupported goal probe host")
    if browser_dependency and any((task_form, folder_plugin, folder_task, two_runs, stop, runbox,
                                   file_view, quota_model, quota_scripted, bot_schedule, rollback, bot_memory, bot_memory_delete, retention)):
        raise ValueError("Browser dependency requires a dedicated profile")
    setup_root = runner_temp / "orca-install-input"
    if native_stop is not None and (not server_x64 or native_stop!=setup_root/"codex-fixture.exe"
                                    or native_stop.resolve(strict=True)!=native_stop):
        raise ValueError("Unsupported native Peer Stop fixture input")
    if (runner_temp.resolve(strict=True) != runner_temp or setup_root.resolve(strict=True) != setup_root
            or setup != setup_root / setup_name or setup.resolve(strict=True) != setup
            or not setup.is_file() or digest(setup) != setup_sha):
        return prefix + "_SETUP_MISMATCH", False
    temporary = TemporaryDirectory(prefix="slp-orca-install-", dir=runner_temp, delete=False)
    installed = False
    cleanup_safe = True
    try:
        root = Path(temporary.name).resolve(strict=True)
        destination = root / "Orca Install"
        phase = "INSTALL"
        install_env = profile_env(root / "installer", env)
        install_env.pop("ORCA_SERVE_RUNTIME", None)
        with (root / "private-setup.log").open("wb") as log:
            process = subprocess.run(installer_command(setup, destination), executable=str(setup), cwd=root,
                                     env=install_env, stdin=subprocess.DEVNULL, stdout=log,
                                     stderr=subprocess.STDOUT, timeout=100, check=False)
        if process.returncode != 0:
            return prefix + "_INSTALLER_NONZERO", False
        phase = "READBACK"
        cli, desktop, uninstaller = destination / "resources" / "bin" / "orca.exe", destination / "Orca.exe", destination / "Uninstall Orca.exe"
        if (any(not path.is_file() or path.resolve(strict=True) != path for path in (cli, desktop, uninstaller))
                or digest(cli) != cli_sha or digest(desktop) != desktop_sha):
            return prefix + "_INSTALLED_IDENTITY_UNCONFIRMED", False
        installed = True
        phase = "PANEL"
        runtime_root = root / "runtime"
        runtime_root.mkdir()
        worker = partial(inspect_desktop_panel, worker_probe=inspect_windows_worker,
                         worker_success="WINDOWS_DEV_WORKER_OBSERVED", success=PASS)
        reopen = {}
        if file_view:
            worker, reopen = file_view_lifecycle(env.get("GITHUB_SHA"), runbox=runbox)
        elif retention:
            worker, reopen = retention_lifecycle(env.get("GITHUB_SHA"))
        elif runbox:
            worker = partial(task_desktop, candidate=env.get("GITHUB_SHA"), runbox=True, handoff={})
        if task_form:
            worker = partial(task_desktop, candidate=env.get("GITHUB_SHA"))
        if folder_task or two_runs or browser_dependency:
            from .probe_orca_folder_task import REOPEN_READY
            worker = partial(task_desktop, candidate=env.get("GITHUB_SHA"), folder_task=True, handoff={}, two_runs=two_runs, stop=stop, native_stop=native_stop, goal=goal, quota_model=quota_model, review_history=review_history, run_journal=run_journal, browser_dependency=browser_dependency, peer_board=peer_board, mcp_revoke=mcp_revoke)
            reopen = {"reopen_worker": partial(worker, reopened=True), "reopen_after": REOPEN_READY}
        if bot_schedule or bot_memory or bot_memory_delete:
            from .probe_orca_folder_bot_schedule import READY
            handoff = {}
            worker = partial(task_desktop,candidate=env.get("GITHUB_SHA"),handoff=handoff,bot_schedule=bot_schedule,
                             bot_memory=bot_memory,bot_memory_delete=bot_memory_delete)
            reopen = {"reopen_worker":partial(worker,reopened=True),"reopen_after":READY}
            if bot_memory_delete:
                from .probe_orca_memory_delete import configure_offline
                reopen["before_reopen"] = partial(configure_offline,handoff=handoff)
        if quota_model or quota_scripted:
            worker = partial(task_desktop,candidate=env.get("GITHUB_SHA"),quota_model=quota_model,quota_scripted=quota_scripted)
        if rollback:
            worker = partial(task_desktop,candidate=env.get("GITHUB_SHA"),rollback=True)
        if folder_plugin or (server_x64 and not two_runs and not file_view and not retention and not bot_schedule and not bot_memory and not bot_memory_delete and not rollback and not quota_model and not quota_scripted and not browser_dependency):
            from .probe_orca_folder_install import PASS as FOLDER_WORKER_PASS, inspect_folder_install
            worker = partial(inspect_desktop_panel,worker_probe=inspect_folder_install,
                             worker_success=FOLDER_WORKER_PASS,success=SERVER_PASS if server_x64 else FOLDER_PASS)
        outcome = inspect_runtime(cli, runtime_root, env, group_flag=subprocess.CREATE_NEW_PROCESS_GROUP,
                                  worker=worker, desktop=desktop, bind_desktop_identity=task_form or folder_task or two_runs or runbox or file_view or bot_schedule or bot_memory or bot_memory_delete or retention or rollback or quota_model or quota_scripted or browser_dependency, **reopen)
        if server_x64 and two_runs and outcome == FOLDER_TWO_TASK_PASS:
            outcome = SERVER_TWO_TASK_PASS
        if server_x64 and stop and outcome == FOLDER_TWO_STOP_PASS:
            outcome = SERVER_TWO_STOP_PASS
        if server_x64 and file_view:
            outcome = SERVER_FILES.get(outcome, outcome)
        if outcome in (PASS, TASK_PASS, FOLDER_PASS, FOLDER_TASK_PASS, FOLDER_TWO_TASK_PASS,
                       FOLDER_TWO_STOP_PASS, SERVER_TWO_STOP_PASS, SERVER_PASS, SERVER_TWO_TASK_PASS, RUNBOX_PASS, FILE_VIEW_PASS, FILE_TREE_PASS, SERVER_NATIVE_STOP_PASS, SERVER_GOAL_PASS, SERVER_QUOTA_PASS, SERVER_QUOTA_SCRIPTED_PASS, SERVER_BOT_PASS, SERVER_MEMORY_PASS, SERVER_MEMORY_DELETE_PASS, SERVER_RETENTION_PASS, SERVER_ROLLBACK_PASS, SERVER_REVIEW_HISTORY_PASS, SERVER_RUN_JOURNAL_PASS, SERVER_DEPENDENCY_PASS, SERVER_PEER_BOARD_PASS, SERVER_MCP_PASS, *SERVER_FILES.values()) and not _cleanup(temporary):
            return prefix + "_OBSERVED_CLEANUP_BLOCKED", installed
        return outcome, installed
    except OwnedProcessNotStopped:
        cleanup_safe = False
        return prefix + "_OWNED_PROCESS_STOP_UNCONFIRMED", installed
    except (OSError, ValueError, subprocess.SubprocessError):
        return prefix + "_" + phase + "_FAILED", installed
    finally:
        if cleanup_safe and Path(temporary.name).exists():
            _cleanup(temporary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("setup", type=Path)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument("--task-form", action="store_true")
    mode.add_argument("--folder-plugin", action="store_true")
    mode.add_argument("--folder-runbox", action="store_true")
    mode.add_argument("--folder-file-view", action="store_true")
    mode.add_argument("--folder-task", action="store_true")
    mode.add_argument("--folder-two-run-task", action="store_true")
    mode.add_argument("--folder-two-run-stop", action="store_true")
    mode.add_argument("--server-x64", action="store_true")
    mode.add_argument("--server-x64-two-run-task", action="store_true")
    mode.add_argument("--server-x64-folder-two-run-stop", action="store_true")
    mode.add_argument("--server-x64-folder-file-view", action="store_true")
    mode.add_argument("--server-x64-native-peer-stop", type=Path)
    mode.add_argument("--server-x64-folder-goal", action="store_true")
    mode.add_argument("--server-x64-folder-quota-model", action="store_true")
    mode.add_argument("--server-x64-folder-bot-schedule", action="store_true")
    mode.add_argument("--server-x64-folder-rollback", action="store_true")
    mode.add_argument("--server-x64-folder-review-history", action="store_true")
    mode.add_argument("--server-x64-folder-run-journal", action="store_true")
    mode.add_argument("--server-x64-folder-browser-dependency", action="store_true")
    mode.add_argument("--server-x64-folder-peer-board", action="store_true")
    mode.add_argument("--server-x64-folder-mcp-revoke", action="store_true")
    mode.add_argument("--server-x64-folder-bot-memory", action="store_true")
    mode.add_argument("--server-x64-folder-bot-memory-delete", action="store_true")
    mode.add_argument("--server-x64-task-retention", action="store_true")
    mode.add_argument("--server-x64-folder-quota-scripted", action="store_true")
    args = parser.parse_args()
    native_stop = args.server_x64_native_peer_stop
    quota_model = args.server_x64_folder_quota_model
    quota_scripted = args.server_x64_folder_quota_scripted
    goal = args.server_x64_folder_goal
    bot_schedule = args.server_x64_folder_bot_schedule
    bot_memory = args.server_x64_folder_bot_memory
    bot_memory_delete = args.server_x64_folder_bot_memory_delete
    rollback = args.server_x64_folder_rollback
    review_history = args.server_x64_folder_review_history
    run_journal = args.server_x64_folder_run_journal
    browser_dependency = args.server_x64_folder_browser_dependency
    peer_board = args.server_x64_folder_peer_board
    mcp_revoke = args.server_x64_folder_mcp_revoke
    server = mcp_revoke or peer_board or browser_dependency or run_journal or review_history or rollback or bot_schedule or bot_memory or bot_memory_delete or goal or quota_model or quota_scripted or native_stop is not None or args.server_x64 or args.server_x64_two_run_task or args.server_x64_folder_two_run_stop or args.server_x64_folder_file_view
    retention = args.server_x64_task_retention
    server = server or retention
    stop = args.folder_two_run_stop or args.server_x64_folder_two_run_stop
    file_view = args.folder_file_view or args.server_x64_folder_file_view
    two_runs = args.folder_two_run_task or args.server_x64_two_run_task
    installed = False
    prefix = SERVER_PREFIX if server else "WINDOWS_11_ARM64"
    admitted = admitted_server if server else admitted_host
    try:
        if sys.platform != "win32" or not admitted(os.environ, sys.getwindowsversion(), *machine_pair()):
            outcome = prefix + "_RUNNER_UNCONFIRMED"
        else:
            outcome, installed = probe(args.setup, Path(os.environ["RUNNER_TEMP"]), os.environ, task_form=args.task_form,
                                       folder_plugin=args.folder_plugin, folder_task=args.folder_task, server_x64=server,
                                       two_runs=two_runs, stop=stop, runbox=args.folder_runbox, file_view=file_view, native_stop=native_stop, goal=goal, quota_model=quota_model, quota_scripted=quota_scripted, bot_schedule=bot_schedule,rollback=rollback,review_history=review_history, run_journal=run_journal, bot_memory=bot_memory, bot_memory_delete=bot_memory_delete, retention=retention, browser_dependency=browser_dependency, peer_board=peer_board, mcp_revoke=mcp_revoke)
    except (OSError, ValueError, KeyError, AttributeError):
        outcome = prefix + "_PREFLIGHT_FAILED"
    candidate = os.environ.get("GITHUB_SHA", "")
    success = outcome == (SERVER_ROLLBACK_PASS if rollback else SERVER_BOT_PASS if bot_schedule else SERVER_GOAL_PASS if goal else SERVER_QUOTA_PASS if quota_model else SERVER_NATIVE_STOP_PASS if native_stop is not None else SERVER_TWO_TASK_PASS if args.server_x64_two_run_task else SERVER_TWO_STOP_PASS if args.server_x64_folder_two_run_stop else SERVER_PASS if server
                          else FOLDER_TWO_STOP_PASS if args.folder_two_run_stop
                          else FOLDER_TWO_TASK_PASS if args.folder_two_run_task
                          else FOLDER_TASK_PASS if args.folder_task else TASK_PASS if args.task_form
                          else FOLDER_PASS if args.folder_plugin else RUNBOX_PASS if args.folder_runbox
                          else PASS)
    if bot_memory:
        success = installed and outcome==SERVER_MEMORY_PASS
    if bot_memory_delete:
        success = installed and outcome==SERVER_MEMORY_DELETE_PASS
    if quota_scripted:
        success = installed and outcome==SERVER_QUOTA_SCRIPTED_PASS
    if retention:
        success = installed and outcome==SERVER_RETENTION_PASS
    if mcp_revoke:
        success = installed and outcome == SERVER_MCP_PASS
    if peer_board:
        success = installed and outcome == SERVER_PEER_BOARD_PASS
    if browser_dependency:
        success = installed and outcome == SERVER_DEPENDENCY_PASS
    if review_history or run_journal:
        success = installed and outcome==(SERVER_RUN_JOURNAL_PASS if run_journal else SERVER_REVIEW_HISTORY_PASS)
    if file_view:
        success = installed and outcome in (SERVER_FILES.values() if server else SERVER_FILES)
    files_observed = file_view and success
    file_tree_only = files_observed and outcome in (FILE_TREE_PASS, SERVER_FILE_TREE_PASS)
    print(json.dumps({
        "classification": outcome, "architecture": "X64" if server else "ARM64",
        "candidate": candidate if installed and re.fullmatch(r"[a-f0-9]{40}", candidate) else None,
        "orcaVersion": "1.4.290", "cleanOrcaInstall": "CI_INSTALLER_VERIFIED" if installed else "NOT_VERIFIED",
        "nativeGui": ("LIVE_PANEL_SCRIPTED_RUNBOX_ACTIONS" if args.folder_runbox
                      else "OS_ACCESSIBILITY_TREE_NOT_VIEWPORT" if file_tree_only
                      else "LIVE_PANEL_OS_ACCESSIBILITY_FILE_CHANGES" if files_observed
                      else "LIVE_PANEL_SCRIPTED_BOT_WRITES" if rollback
                      else "LIVE_PANEL_OS_ACCESSIBILITY_WORKTREE_RETENTION" if retention
                      else "LIVE_PANEL_OS_ACCESSIBILITY_BOT_MEMORY_DELETE" if bot_memory_delete
                      else "LIVE_PANEL_OS_ACCESSIBILITY_BOT_MEMORY" if bot_memory
                      else "LIVE_PANEL_OS_ACCESSIBILITY_BOT_HISTORY" if bot_schedule
                      else "LIVE_PANEL_SCRIPTED_QUOTA_RESULT_PIXELS" if quota_scripted
                      else "LIVE_PANEL_OS_ACCESSIBILITY_QUOTA_POLICY" if quota_model
                      else "LIVE_PANEL_OS_ACCESSIBILITY_SCOPED_MCP_REVOKE" if mcp_revoke
                      else "LIVE_PANEL_OS_ACCESSIBILITY_TWENTY_PEER_BOARD" if peer_board
                      else "LIVE_PANEL_OS_ACCESSIBILITY_BROWSER_DEPENDENCY" if browser_dependency
                      else "LIVE_PANEL_OS_ACCESSIBILITY_RUN_JOURNAL" if run_journal
                      else "LIVE_PANEL_OS_ACCESSIBILITY_REVIEW_HISTORY" if review_history
                      else "LIVE_PANEL_OS_ACCESSIBILITY_GOAL_PROGRESS" if goal
                      else "LIVE_PANEL_OS_ACCESSIBILITY_PEER_STOP" if native_stop is not None
                      else "LIVE_PANEL_SCRIPTED_STOP_ACTIONS" if stop
                      else "LIVE_PANEL_SCRIPTED_TASK_ACTIONS" if args.task_form or args.folder_task or two_runs else "LIVE_PANEL_RENDER_ONLY")
                     if success else "NOT_VERIFIED",
        "worktreeRetention": "STOPPED_DIRTY_RUN_RETAINED_CLEAN_NEIGHBOR_RELEASED" if retention and success else "NOT_RUN",
        "worktreeRetainedArtifacts": "BOTH_PRIVATE_FIXTURE_ARTIFACT_DIGESTS_UNCHANGED_NO_EXPORT" if retention and success else "NOT_RUN",
        "worktreeSnapshotRecovery": "STOPPED_RUN_CHECKOUT_RESTORED_TO_FRESH_UNBOUND_ALLOCATION" if retention and success else "NOT_RUN",
        "worktreeRecoveryChanges": "TRACKED_EDIT_AND_DELETION_PLUS_UNTRACKED_FILE" if retention and success else "NOT_RUN",
        "taskHandoff": "SCOPED_FORM_TO_LEAD_INBOX" if outcome in (TASK_PASS, FOLDER_TASK_PASS, FOLDER_TWO_TASK_PASS, SERVER_TWO_TASK_PASS) else "NOT_RUN",
        "humanPhysicalInput": "NOT_RUN", "leadWindowJump": "NOT_RUN",
        "leadFocusDefault": "ONE_CLICK_HOST_UNCONFIGURED" if outcome==SERVER_GOAL_PASS else "NOT_RUN",
        "reducedMotionPreference": "UIA_TOGGLE_PERSISTED_AFTER_WORKER_RESTART" if outcome==SERVER_GOAL_PASS else "NOT_RUN",
        "cachedQuotaAge": "UIA_AGED_ORIGINAL_OBSERVATION_NO_LEASE" if outcome==SERVER_GOAL_PASS else "NOT_RUN",
        "cachedQuotaModel": "CI_UIA_TWO_CACHE_ONLY_RESULTS_NO_ACCOUNT_CHANGE" if outcome==SERVER_QUOTA_PASS else "NOT_RUN",
        "scriptedQuotaModel": "TWO_EXACT_RESULT_ROWS_NO_CACHE_OR_ACCOUNT_CHANGE" if quota_scripted and success else "NOT_RUN",
        "desktopReopen": "EXACT_PROFILE_REOPENED" if files_observed or outcome in (FOLDER_TASK_PASS, FOLDER_TWO_TASK_PASS, FOLDER_TWO_STOP_PASS, SERVER_TWO_STOP_PASS, SERVER_TWO_TASK_PASS, SERVER_NATIVE_STOP_PASS, SERVER_GOAL_PASS, SERVER_BOT_PASS, SERVER_MEMORY_PASS, SERVER_MEMORY_DELETE_PASS, SERVER_RETENTION_PASS, SERVER_REVIEW_HISTORY_PASS, SERVER_RUN_JOURNAL_PASS, SERVER_DEPENDENCY_PASS, SERVER_PEER_BOARD_PASS, SERVER_MCP_PASS) and success else "NOT_RUN",
        "runRouting": "TWO_RUN_NEIGHBOR_UNCHANGED" if outcome in (FOLDER_TWO_TASK_PASS, FOLDER_TWO_STOP_PASS, SERVER_TWO_STOP_PASS, SERVER_TWO_TASK_PASS, SERVER_NATIVE_STOP_PASS, SERVER_GOAL_PASS) else "NOT_RUN",
        "runStop": "CANCEL_NO_CHANGE_CONFIRM_NO_NATIVE_LAUNCH" if outcome in (FOLDER_TWO_STOP_PASS, SERVER_TWO_STOP_PASS) else "NOT_RUN",
        "runboxSetup": "EXACT_REPOSITORY_BOUND_AFTER_RESTART" if files_observed or outcome == RUNBOX_PASS else "NOT_RUN",
        "fileChanges": "TWO_RUN_FILE_LIST_TREE_NOT_VIEWPORT" if file_tree_only else
                       "TWO_RUN_FILE_LIST_ACCESSIBILITY" if files_observed else "NOT_RUN",
        "peerRuntimeFallback": "DISPLAYED_UNAVAILABLE_NO_OBSERVER" if files_observed else "NOT_RUN",
        "pluginMode": ("INSTALLED_LOCAL_FOLDER" if args.folder_plugin or args.folder_runbox or file_view or args.folder_task or two_runs or stop or server else "DEV_PLUGIN") if success else "NOT_VERIFIED",
        "previewArchiveInstall": ("VERIFIED_ZIP_TO_LOCAL_FOLDER" if success and
                                   (args.folder_plugin or args.folder_runbox or file_view or args.folder_task or
                                    two_runs or stop or server) else "NOT_RUN"),
        "pluginApproval": "MISSING_AND_STALE_DENIED" if files_observed or outcome in (FOLDER_PASS, FOLDER_TASK_PASS, FOLDER_TWO_TASK_PASS, FOLDER_TWO_STOP_PASS, SERVER_TWO_STOP_PASS, SERVER_PASS, SERVER_TWO_TASK_PASS, SERVER_NATIVE_STOP_PASS, SERVER_GOAL_PASS, SERVER_QUOTA_PASS, SERVER_BOT_PASS, RUNBOX_PASS) else "NOT_RUN",
        "botMemory": "SCOPED_SEARCH_OPEN_AND_REVOKED_WITHOUT_RESTART" if outcome==SERVER_MEMORY_PASS else "NOT_RUN",
        "botMemoryDelete": "STALE_CONFIRMATION_REJECTED_FRESH_TARGET_TOMBSTONED_NEIGHBOR_RETAINED" if bot_memory_delete and success else "NOT_RUN",
        "botMemoryDeleteRecovery": "OLDER_CHECKPOINT_RESTORED_WITH_EXACT_TOMBSTONE_AFTER_REINDEX" if bot_memory_delete and success else "NOT_RUN",
        "botSchedule": "EXACT_PANEL_PREVIEW_SAVE_AND_ONE_WAKE" if outcome==SERVER_BOT_PASS else "NOT_RUN",
        "botScheduleSavedReadback": "EXACT_POLICY_AND_UTC_TICK" if outcome==SERVER_BOT_PASS else "NOT_RUN",
        "botSchedulePause": "CLAIM_FENCED_OLD_RUN_STILL_OPEN" if outcome==SERVER_BOT_PASS else "NOT_RUN",
        "botScheduleResume": "FRESH_GENERATION_WAKE_NO_CATCH_UP" if outcome==SERVER_BOT_PASS else "NOT_RUN",
        "goalBrowserWrite": "SYNTHETIC_CLAIM_DISPLAYED_AND_COMPLETION_FENCED" if outcome==SERVER_GOAL_PASS else "NOT_RUN",
        "botScheduleFenceLabel": "EXACT_CANCELLED_TICK_ON_PAUSE_RESUME_AND_RESELECT" if outcome==SERVER_BOT_PASS else "NOT_RUN",
        "pluginRollback": "SAME_SCHEMA_INVALID_REJECTED_NEW_DATA_RETAINED" if outcome==SERVER_ROLLBACK_PASS else "NOT_RUN",
        "mcpRevocation": "CANCEL_UNCHANGED_CONFIRM_EXACT_QUEUED_DENIAL_NO_TRANSPORT" if mcp_revoke and success else "NOT_RUN",
        "peerBoard": "TWENTY_ASSIGNED_A_B_A_NO_NATIVE_LAUNCH" if peer_board and success else "NOT_RUN",
        "browserRegistryDependency": "BLOCKED_TO_READY_IN_TREE_BACKEND_NOT_PROBED" if browser_dependency and success else "NOT_RUN",
        "runJournal": "TWO_PAGES_A_B_A_SCOPED_BOUNDARIES" if run_journal and success else "NOT_RUN",
        "reviewHistory": "TWO_RUNS_A_B_A_EXACT_COMMIT_LABELS" if review_history and success else "NOT_RUN",
        "goalProgress": "FOUR_EXACT_SEQUENCED_FIXTURE_STATES" if outcome==SERVER_GOAL_PASS else "NOT_RUN",
        "peerStop": "EXACT_TARGET_INTERRUPTED_SIBLING_COMPLETED" if outcome == SERVER_NATIVE_STOP_PASS else "NOT_RUN",
        "peerStopAdapter": "TRUSTED_LOOPBACK_FIXTURE_ONLY" if outcome == SERVER_NATIVE_STOP_PASS else "NOT_RUN",
        "provider": "NOT_RUN", "installedX64": "WINDOWS_SERVER_ONLY" if (server and files_observed) or outcome in (SERVER_PASS, SERVER_TWO_TASK_PASS, SERVER_TWO_STOP_PASS, SERVER_NATIVE_STOP_PASS, SERVER_GOAL_PASS, SERVER_QUOTA_SCRIPTED_PASS, SERVER_BOT_PASS, SERVER_MEMORY_PASS, SERVER_MEMORY_DELETE_PASS, SERVER_RETENTION_PASS, SERVER_ROLLBACK_PASS, SERVER_DEPENDENCY_PASS, SERVER_PEER_BOARD_PASS, SERVER_MCP_PASS) else "NOT_RUN",
        "windows11X64Workstation": "NOT_RUN", "windowsAcceptance": "NOT_RUN",
    }))
    return 0 if success else 2


if __name__ == "__main__":
    raise SystemExit(main())
