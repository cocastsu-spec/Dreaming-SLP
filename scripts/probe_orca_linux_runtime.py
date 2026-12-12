"""Observe pinned Linux Orca with isolated, disposable CI profiles."""
import argparse
import errno
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
from tempfile import TemporaryDirectory
import time

from .check_orca_status import status_receipt

VERSION = "1.4.290"
PACKAGE_SHA = "ba2c8d8a12b856e419198d00f5f32eace11e0dfce3073e17f73190ed1ca1f3cf"
CLI_SHA = "169cdfc870f84171ad73da54f25ee8988329b6e0ec2dcfb3b6a199a61b7b3240"
PORT = "6779"
ELECTRON_SHA = "03100c52299d74c8f05a8f95338e24ffc65bcff36eb40776a00389fc2fc409af"
INSTALL = Path("/opt/Orca")
FOLDER_PASS = "LINUX_X64_INSTALLED_FOLDER_PLUGIN_PANEL_OBSERVED"
FOLDER_TASK_PASS = "LINUX_X64_INSTALLED_FOLDER_PLUGIN_TWO_RUN_TASK_OBSERVED"
FOLDER_STOP_PASS = "LINUX_X64_INSTALLED_FOLDER_PLUGIN_TWO_RUN_STOP_OBSERVED"
FOLDER_FILES_PASS = "LINUX_X64_INSTALLED_ACCESSIBILITY_TREE_TWO_RUN_FILE_CHANGES"
FOLDER_JOURNAL_PASS = "LINUX_X64_INSTALLED_PAGED_RUN_JOURNAL_TREE"
FOLDER_RUNBOX_PASS = "LINUX_X64_INSTALLED_FOLDER_PLUGIN_RUNBOX_BOUND"
FOLDER_CI = {"CI": "true", "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
             "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "GITHUB_REPOSITORY": "cocastsu-spec/Dreaming-SLP",
             "GITHUB_REF": "refs/heads/dots/cross-platform"}


def admitted_folder_ci(env):
    return (all(env.get(key) == value for key, value in FOLDER_CI.items())
            and re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA", "")) is not None)


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle,"sha256").hexdigest()


def profile_env(root,node_dir):
    env = {"PATH":f"{node_dir}:/usr/local/bin:/usr/bin:/bin","LANG":"C.UTF-8"}
    for name, label in (("HOME","home"),("XDG_CONFIG_HOME","config"),("XDG_CACHE_HOME","cache"),
                        ("XDG_DATA_HOME","data"),("XDG_RUNTIME_DIR","ipc")):
        directory = root / label
        directory.mkdir(mode=0o700,parents=True)
        env[name] = str(directory)
    return env


def local_status(cli, env):
    reply = subprocess.run([cli,"status","--environment","local","--json"],env=env,
                           capture_output=True,stdin=subprocess.DEVNULL,timeout=5,check=False)
    result = status_receipt(reply.stdout,reply.returncode)
    if result["classification"] != "RUNTIME_REACHABLE":
        return result["classification"],None
    envelope = json.loads(reply.stdout)
    body = envelope["result"]
    runtime, app, graph = body["runtime"], body.get("app"), body.get("graph")
    identity, meta = runtime["runtimeId"], envelope.get("_meta")
    if (envelope.get("id") != "local-status" or runtime.get("appVersion") != VERSION or
            runtime.get("state") != "ready" or runtime.get("connectionState") != "connected" or
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}",identity) or
            identity in {"none","unknown"} or not isinstance(meta,dict) or meta.get("runtimeId") != identity or
            not isinstance(graph,dict) or graph.get("state") != "ready" or
            not isinstance(app,dict) or app.get("running") is not True or
            type(app.get("pid")) is not int or app["pid"] < 1):
        return "RUNTIME_UNCONFIRMED",None
    return "RUNTIME_REACHABLE",(identity,app["pid"])


def _status_for_phase(cli, env, phase):
    """Return bounded diagnostics without copying child output or exception text."""
    try:
        return local_status(cli,env), None
    except subprocess.TimeoutExpired:
        return None, phase + "_TIMEOUT"
    except OSError:
        return None, phase + "_IO_UNCONFIRMED"
    except (ValueError, subprocess.SubprocessError):
        return None, phase + "_PROTOCOL_UNCONFIRMED"


def inspect_runtime(cli, temp, node_dir, worker=None, display=None, *, configured=False, desktop=None, reopen=None, additional_reopens=()):
    env = profile_env(temp/"primary",node_dir)
    sibling = profile_env(temp/"negative",node_dir)
    if configured or desktop is not None:
        # The pinned packaged CLI uses ORCA_USER_DATA_PATH to choose its
        # Electron profile; the Node host's ORCA_USER_DATA is a different input.
        for name, variables in (("primary",env),("negative",sibling)):
            profile = temp/name/"profile"
            profile.mkdir(mode=0o700)
            variables["ORCA_USER_DATA_PATH"] = str(profile)
    if display is not None:
        env.update(display)
        sibling.update(display)
        if desktop is None:
            env["ORCA_SERVE_RUNTIME"] = sibling["ORCA_SERVE_RUNTIME"] = "electron"
    baseline, problem = _status_for_phase(cli,env,"PROFILE_BASELINE")
    if problem or baseline[0] != "RUNTIME_UNREACHABLE":
        return problem or "PROFILE_BASELINE_UNCONFIRMED"
    command = ([desktop,"--user-data-dir="+env["ORCA_USER_DATA_PATH"]] if desktop is not None else
               [cli,"serve","--bind","127.0.0.1","--port",PORT,"--refuse-public","--no-pairing","--json"])
    if desktop is not None and "DBUS_SESSION_BUS_ADDRESS" in env:
        command.append("--force-renderer-accessibility")
    observed_pid = []
    initial = _run_once(cli, temp, env, sibling, command, worker, desktop=desktop, observed_pid=observed_pid)
    for trigger, after in (() if reopen is None else (reopen, *additional_reopens)):
        if initial != trigger:
            return initial
        if desktop is None or len(observed_pid) != 1:
            return "DESKTOP_REOPEN_BASELINE_UNCONFIRMED"
        baseline, problem = _status_for_phase(cli,env,"DESKTOP_REOPEN_BASELINE")
        if problem or baseline[0] != "RUNTIME_UNREACHABLE":
            return problem or "DESKTOP_REOPEN_BASELINE_UNCONFIRMED"
        initial = _run_once(cli, temp, env, sibling, command, after, desktop=desktop,
                            observed_pid=observed_pid, previous_pid=observed_pid[0])
    return initial


class RuntimeCleanupUnconfirmed(RuntimeError):
    """The isolated process was not observed to exit within the cleanup bound."""


def _stop_owned_runtime(server):
    # Keep both signals inside the process group started by this probe.
    for signum in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(server.pid, signum)
        except ProcessLookupError:
            pass  # No group found does not replace reaping the owned process.
        except OSError:
            raise RuntimeCleanupUnconfirmed from None
        try:
            server.wait(timeout=4)
            return
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            raise RuntimeCleanupUnconfirmed from None
    raise RuntimeCleanupUnconfirmed


def _run_once(cli, temp, env, sibling, command, worker, *, desktop, observed_pid, previous_pid=None):
    with (temp/"private-start.log").open("wb") as log:
        try:
            server = subprocess.Popen(
                command,
                env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,
            )
        except OSError:
            return "LOCAL_RUNTIME_LAUNCH_IO_UNCONFIRMED"
        try:
            cutoff = time.monotonic()+35
            status_timed_out = False
            while time.monotonic() < cutoff and server.poll() is None:
                try:
                    state, identity = local_status(cli,env)
                except subprocess.TimeoutExpired:
                    # During startup only, observe the same process again.
                    # Do not repeat a launch, worker action, or isolation check.
                    status_timed_out = True
                    continue
                except OSError:
                    return "LOCAL_RUNTIME_STARTUP_IO_UNCONFIRMED"
                except (ValueError, subprocess.SubprocessError):
                    return "LOCAL_RUNTIME_STARTUP_PROTOCOL_UNCONFIRMED"
                if state == "RUNTIME_REACHABLE":
                    if desktop is not None and (identity[1] != server.pid or identity[1] == previous_pid):
                        return "DESKTOP_RUNTIME_PID_MISMATCH"
                    sibling_status, problem = _status_for_phase(cli,sibling,"SIBLING_STATUS")
                    if problem or sibling_status[0] != "RUNTIME_UNREACHABLE":
                        return problem or "OTHER_PROFILE_NOT_ISOLATED"
                    primary_status, problem = _status_for_phase(cli,env,"PRIMARY_STATUS")
                    if problem or primary_status != (state,identity):
                        return problem or "RUNTIME_CHANGED"
                    if worker is not None:
                        try:
                            outcome = worker(cli,env,temp)
                        except subprocess.TimeoutExpired:
                            outcome = "LOCAL_WORKER_TIMEOUT"
                        except OSError:
                            outcome = "LOCAL_WORKER_IO_UNCONFIRMED"
                        except (ValueError, subprocess.SubprocessError):
                            outcome = "LOCAL_WORKER_PROTOCOL_UNCONFIRMED"
                        post_status, problem = _status_for_phase(cli,env,"POST_WORKER_STATUS")
                        if problem or post_status != (state,identity):
                            return problem or "RUNTIME_CHANGED"
                        observed_pid[:] = [identity[1]]
                        return outcome
                    return "LOCAL_HEADLESS_RUNTIME_OBSERVED"
                time.sleep(1)
            with (temp/"private-start.log").open("rb") as output:
                prefix = output.read(16*1024)
            if re.search(rb"listen (?:EPERM|EACCES)\b",prefix):
                return "LOCAL_LISTENER_DENIED"
            if b"EADDRINUSE" in prefix:
                return "LOCAL_ADDRESS_IN_USE"
            return "RUNTIME_START_STATUS_TIMEOUT" if status_timed_out else "RUNTIME_START_NOT_OBSERVED"
        finally:
            _stop_owned_runtime(server)


def _display(accessibility=False):
    name, authority = (os.environ.get(key,"") for key in ("DISPLAY","XAUTHORITY"))
    cookie = Path(authority)
    if (not re.fullmatch(r":[0-9]{1,5}(?:[.][0-9]{1,2})?",name) or
            not cookie.is_absolute() or cookie.is_symlink() or not cookie.is_file()):
        return None
    display = {"DISPLAY": name, "XAUTHORITY": authority}
    if accessibility:
        bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
        if (os.environ.get("DREAMING_SLP_CI_ATSPI") != "private"
                or not re.fullmatch(r"unix:(?:path|abstract)=/tmp/dbus-[A-Za-z0-9]+,guid=[a-f0-9]{32}", bus)):
            return None
        display["DBUS_SESSION_BUS_ADDRESS"] = bus
    return display


def probe(package, *, worker=None, electron=False, configured=False, desktop=False, reopen=None, additional_reopens=(), accessibility=False):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        return "UNSUPPORTED_HOST"
    try:
        if digest(package) != PACKAGE_SHA:
            return "PACKAGE_DIGEST_MISMATCH"
        node = shutil.which("node")
        if node is None or not Path(node).is_absolute():
            return "NODE_NOT_FOUND"
        with TemporaryDirectory(prefix="slp-orca-") as folder:
            temp = Path(folder)
            try:
                with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as check:
                    check.bind(str(temp/"ipc-sample"))
                    check.listen(1)
            except OSError as exc:
                if exc.errno in (errno.EPERM,errno.EACCES):
                    return "LOCAL_LISTENER_DENIED"
                raise
            display = None
            app = None
            if electron:
                display = _display(accessibility)
                if display is None:
                    return "LOCAL_PRIVATE_AT_SPI_DISPLAY_UNVERIFIED" if accessibility else "LOCAL_DISPLAY_UNVERIFIED"
                if digest(INSTALL/"orca-ide") != ELECTRON_SHA:
                    return "ELECTRON_DIGEST_MISMATCH"
                cli = INSTALL/"resources/bin/orca-ide"
                if desktop:
                    app = INSTALL/"orca-ide"
            else:
                payload = temp/"payload"
                subprocess.run(["/usr/bin/dpkg-deb","-x",package,payload],stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL,timeout=50,check=True)
                cli = payload/"opt/Orca/resources/bin/orca-ide"
            if digest(cli) != CLI_SHA:
                return "CLI_DIGEST_MISMATCH"
            return inspect_runtime(cli,temp,Path(node).parent,worker,display,configured=configured,desktop=app,reopen=reopen,additional_reopens=additional_reopens)
    except RuntimeCleanupUnconfirmed:
        return "LOCAL_RUNTIME_CLEANUP_UNCONFIRMED"
    except subprocess.TimeoutExpired:
        return "LOCAL_PROBE_TIMEOUT"
    except (OSError,ValueError,subprocess.SubprocessError):
        return "LOCAL_PROBE_FAILED"


def fixture_window_prepare(cli, env):
    from .probe_orca_x11_window import minimize_fixture_window

    state = local_status(cli, env)
    def checked_minimize():
        return (state[0] == "RUNTIME_REACHABLE" and state[1] is not None and local_status(cli, env) == state
                and minimize_fixture_window(state[1][1], env) and local_status(cli, env) == state)
    return checked_minimize


def installed_runbox_check(cli, env, temp, *, candidate):
    from .probe_orca_desktop_panel import inspect_desktop_panel
    from .probe_orca_folder_runbox import PASS as BOUND, inspect_runbox_setup
    from .probe_orca_folder_task import inspect_folder_task

    worker = partial(inspect_folder_task, candidate=candidate, prepare=fixture_window_prepare(cli, env),
                     after_python=inspect_runbox_setup)
    return inspect_desktop_panel(cli, env, temp, worker_probe=worker, worker_success=BOUND,
                                 success=FOLDER_RUNBOX_PASS)


def installed_file_view(candidate):
    from .probe_orca_desktop_panel import inspect_desktop_panel
    from .probe_orca_folder_file_view import (A_READY, B_COMMIT_READY, TREE_PASS, REOPEN_READY,
                                               inspect_reopened_file_view, seed_file_view)
    from .probe_orca_folder_runbox import inspect_runbox_setup
    from .probe_orca_folder_task import inspect_folder_task
    from .probe_orca_linux_file_view import observer
    from .probe_orca_panel_task import capture_live

    handoff = {}

    def initial(cli, env, temp):
        bind = partial(inspect_runbox_setup, after_binding=partial(seed_file_view, handoff=handoff, bind_activity_fixture=True))
        worker = partial(inspect_folder_task, candidate=candidate, prepare=fixture_window_prepare(cli, env),
                         after_python=bind)
        return inspect_desktop_panel(cli, env, temp, worker_probe=worker, worker_success=REOPEN_READY,
                                     success=REOPEN_READY)

    def after(cli, env, temp, *, stage):
        state = local_status(cli, env)
        if state[0] != "RUNTIME_REACHABLE" or state[1] is None:
            return "AT_SPI_RUNTIME_UNCONFIRMED"
        result = inspect_reopened_file_view(
            temp, env, prepare=fixture_window_prepare(cli, env), capture=partial(capture_live, cli, env),
            handoff=handoff, stage=stage, accessible=observer(
                cli, env, state[1][1], identity=lambda: local_status(cli, env) == state),
            before_read=observer(cli, env, state[1][1], identity=lambda: local_status(cli, env) == state,
                                 peer_fallback=True) if stage == "b" else None)
        return FOLDER_FILES_PASS if result == TREE_PASS else result

    return initial, (REOPEN_READY, partial(after, stage="b")), (
        (A_READY, partial(after, stage="a")), (B_COMMIT_READY, partial(after, stage="b-after")))


def installed_journal_check(candidate):
    from .probe_orca_desktop_panel import inspect_desktop_panel
    from .probe_orca_folder_goal import RUN_JOURNAL_PASS, inspect_installed_run_journal
    from .probe_orca_folder_task import REOPEN_READY, inspect_folder_task
    from .probe_orca_linux_run_journal import observe_journal

    handoff = {}

    def initial(cli, env, temp):
        worker = partial(inspect_folder_task, candidate=candidate, handoff=handoff,
                         two_runs=True, prepare=fixture_window_prepare(cli,env))
        return inspect_desktop_panel(cli,env,temp,worker_probe=worker,
                                     worker_success=REOPEN_READY,success=REOPEN_READY)

    def after(cli, env, temp):
        ready = local_status(cli,env)
        if ready[0]!="RUNTIME_REACHABLE" or ready[1] is None:
            return "AT_SPI_JOURNAL_RUNTIME_UNCONFIRMED"
        ui = partial(observe_journal,cli,env,ready[1][1],identity=lambda:local_status(cli,env)==ready)
        result = inspect_installed_run_journal(temp,env,handoff,ui=ui)
        return FOLDER_JOURNAL_PASS if result==RUN_JOURNAL_PASS else result

    return initial,(REOPEN_READY,after)


def installed_dependency_check(candidate):
    from .probe_orca_dependency_labels import observe_installed
    from .probe_orca_desktop_panel import inspect_desktop_panel
    from .probe_orca_folder_dependency import inspect_installed_dependency
    from .probe_orca_folder_task import REOPEN_READY, inspect_folder_task

    handoff = {}

    def initial(cli, env, temp):
        worker = partial(inspect_folder_task, candidate=candidate, handoff=handoff,
                         prepare=fixture_window_prepare(cli, env))
        return inspect_desktop_panel(cli, env, temp, worker_probe=worker,
                                     worker_success=REOPEN_READY, success=REOPEN_READY)

    def after(cli, env, temp):
        ready = local_status(cli, env)
        if ready[0] != "RUNTIME_REACHABLE" or ready[1] is None:
            return "BROWSER_DEPENDENCY_RUNTIME_UNCONFIRMED"

        def identity():
            return local_status(cli, env) == ready

        ui = partial(observe_installed, cli, env, ready[1][1], identity=identity)
        return inspect_installed_dependency(temp, env, handoff, ui=ui, identity=identity)

    return initial, (REOPEN_READY, after)


def installed_task_check(candidate, *, stop=False):
    from .probe_orca_desktop_panel import inspect_desktop_panel
    from .probe_orca_folder_task import PASS, REOPEN_READY, STOP_PASS, inspect_folder_task, inspect_reopened_task

    handoff = {}

    def initial(cli, env, temp):
        worker_probe = partial(inspect_folder_task, candidate=candidate, handoff=handoff, two_runs=True,
                               prepare=fixture_window_prepare(cli, env))
        return inspect_desktop_panel(cli, env, temp, worker_probe=worker_probe, worker_success=REOPEN_READY,
                                     success=REOPEN_READY)

    def after(cli, env, temp):
        result = inspect_reopened_task(cli, env, temp, candidate=candidate, handoff=handoff,
                                       prepare=fixture_window_prepare(cli, env), stop=stop)
        expected, outcome = (STOP_PASS, FOLDER_STOP_PASS) if stop else (PASS, FOLDER_TASK_PASS)
        return outcome if result == expected else result

    return initial, (REOPEN_READY, after)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package",type=Path)
    parser.add_argument("--worker",action="store_true")
    parser.add_argument("--electron",action="store_true")
    parser.add_argument("--run-snapshot",action="store_true")
    parser.add_argument("--task-inbox",action="store_true")
    parser.add_argument("--quota-preview",action="store_true")
    panel_mode = parser.add_mutually_exclusive_group()
    panel_mode.add_argument("--desktop-panel",action="store_true")
    panel_mode.add_argument("--folder-plugin", action="store_true")
    panel_mode.add_argument("--folder-file-view", action="store_true")
    panel_mode.add_argument("--folder-run-journal", action="store_true")
    panel_mode.add_argument("--folder-browser-dependency", action="store_true")
    panel_mode.add_argument("--folder-runbox", action="store_true")
    panel_mode.add_argument("--folder-two-run-task", action="store_true")
    panel_mode.add_argument("--folder-two-run-stop", action="store_true")
    parser.add_argument("--file-changes",action="store_true")
    stop_mode=parser.add_mutually_exclusive_group()
    stop_mode.add_argument("--peer-stop",action="store_true")
    stop_mode.add_argument("--peer-stop-claimed",action="store_true")
    parser.add_argument("--reopen-run",action="store_true")
    option = parser.parse_args()
    stop_probe = option.peer_stop or option.peer_stop_claimed
    normal_folder = option.folder_plugin or option.folder_runbox or option.folder_two_run_task or option.folder_two_run_stop or option.folder_file_view or option.folder_run_journal or option.folder_browser_dependency
    if option.reopen_run and not (option.electron and not option.worker and not option.run_snapshot and
                                  not option.desktop_panel and not option.file_changes and not stop_probe):
        parser.error("--reopen-run requires --electron and a dedicated profile")
    if stop_probe and not (option.electron and not option.worker and not option.run_snapshot and
                                  not option.desktop_panel and not option.file_changes):
        parser.error("--peer-stop requires --electron and a dedicated profile")
    if option.file_changes and not (option.electron and not option.worker and
                                    not option.run_snapshot and not option.desktop_panel):
        parser.error("--file-changes requires --electron and a dedicated profile")
    if option.desktop_panel and not (option.electron and not option.worker and not option.run_snapshot):
        parser.error("--desktop-panel requires --electron and runs its own worker probe")
    if option.task_inbox and not option.run_snapshot:
        parser.error("--task-inbox requires --run-snapshot")
    if option.run_snapshot and not (option.worker and option.electron):
        parser.error("--run-snapshot requires --worker and --electron")
    if normal_folder and not (option.electron and not any(
            (option.worker, option.run_snapshot, option.task_inbox, option.file_changes, stop_probe, option.reopen_run))):
        parser.error("--folder-plugin requires --electron and a dedicated profile")
    if option.quota_preview and not (option.electron and option.worker and not any(
            (option.run_snapshot, option.task_inbox, option.desktop_panel, normal_folder,
             option.file_changes, stop_probe, option.reopen_run))):
        parser.error("--quota-preview requires --worker --electron and a dedicated profile")
    from .probe_orca_quota_worker import PASS as QUOTA_PASS
    reopen = None
    extra_reopens = ()
    if option.quota_preview:
        from .probe_orca_quota_worker import inspect_quota_worker
        worker = inspect_quota_worker
    elif option.folder_file_view:
        worker, reopen, extra_reopens = installed_file_view(os.environ.get("GITHUB_SHA", ""))
    elif option.folder_browser_dependency:
        worker, reopen = installed_dependency_check(os.environ.get("GITHUB_SHA", ""))
    elif option.folder_run_journal:
        worker, reopen = installed_journal_check(os.environ.get("GITHUB_SHA", ""))
    elif option.folder_two_run_task or option.folder_two_run_stop:
        worker, reopen = installed_task_check(os.environ.get("GITHUB_SHA", ""), stop=option.folder_two_run_stop)
    elif option.folder_runbox:
        worker = partial(installed_runbox_check, candidate=os.environ.get("GITHUB_SHA", ""))
    elif option.folder_plugin:
        from .probe_orca_desktop_panel import inspect_desktop_panel
        from .probe_orca_folder_install import PASS as INSTALL_PASS, inspect_folder_install
        worker = partial(inspect_desktop_panel, worker_probe=inspect_folder_install,
                         worker_success=INSTALL_PASS, success=FOLDER_PASS)
    elif option.desktop_panel:
        from .probe_orca_desktop_panel import inspect_desktop_panel
        worker = inspect_desktop_panel
    elif option.reopen_run:
        from .probe_orca_dev_worker import inspect_worker
        from .probe_orca_reopen import inspect_reopen, restart_worker
        def worker(cli,env,temp):
            return inspect_worker(cli,env,temp,configured=True,
                                  observer=partial(inspect_reopen,local_schedule=True,restart=partial(restart_worker,cli,env)))
    elif stop_probe:
        from .probe_orca_dev_worker import inspect_worker
        from .probe_orca_peer_stop import inspect_peer_stop
        worker = partial(inspect_worker,configured=True,observer=partial(inspect_peer_stop,claimed=option.peer_stop_claimed))
    elif option.file_changes:
        from .probe_orca_worktree_changes import inspect_scoped_worker
        worker = inspect_scoped_worker
    elif option.worker:
        from .probe_orca_dev_worker import inspect_worker
        worker = partial(inspect_worker,configured=option.run_snapshot,task_inbox=option.task_inbox)
    else:
        worker = None
    desktop = option.desktop_panel or normal_folder
    if normal_folder and not admitted_folder_ci(os.environ):
        verdict = "LINUX_FOLDER_CI_UNCONFIRMED"
    else:
        verdict = probe(option.package.resolve(),worker=worker,electron=option.electron,
                        configured=option.quota_preview or option.run_snapshot or option.file_changes or stop_probe or option.reopen_run,
                        desktop=desktop,reopen=reopen,additional_reopens=extra_reopens,accessibility=option.folder_file_view or option.folder_run_journal or option.folder_browser_dependency)
    installed_task = option.folder_two_run_task and verdict == FOLDER_TASK_PASS
    installed_stop = option.folder_two_run_stop and verdict == FOLDER_STOP_PASS
    installed_runbox = option.folder_runbox and verdict == FOLDER_RUNBOX_PASS
    installed_files = option.folder_file_view and verdict == FOLDER_FILES_PASS
    from .probe_orca_folder_dependency import PASS as DEPENDENCY_PASS
    installed_dependency = option.folder_browser_dependency and verdict == DEPENDENCY_PASS
    installed_journal = option.folder_run_journal and verdict == FOLDER_JOURNAL_PASS
    installed_folder = (option.folder_plugin and verdict == FOLDER_PASS) or installed_task or installed_stop or installed_runbox or installed_files or installed_journal or installed_dependency
    panel_read = verdict == "LINUX_DESKTOP_PANEL_OBSERVED" or installed_folder
    inbox_read = verdict == "LOCAL_TEST_TASK_INBOX_OBSERVED"
    snapshot_read = verdict == "LOCAL_TEST_RUN_SNAPSHOT_OBSERVED" or inbox_read or verdict.startswith("TASK_")
    file_changes_read = verdict == "LOCAL_TEST_ISOLATED_FILE_CHANGES_OBSERVED"
    peer_stop_read = verdict == "LOCAL_TEST_UNSENT_PEER_STOP_OBSERVED"
    claimed_stop_read = verdict == "LOCAL_TEST_CLAIMED_PEER_STOP_OBSERVED"
    reopened = verdict == "LOCAL_TEST_REOPEN_RUN_OBSERVED"
    quota_read = verdict == QUOTA_PASS
    worker_read = quota_read or verdict == "LOCAL_DEV_WORKER_OBSERVED" or snapshot_read or panel_read or file_changes_read or peer_stop_read or claimed_stop_read or reopened
    print(json.dumps({"classification":verdict,"orcaVersion":VERSION,"nativeGui":"LIVE_PANEL_SCRIPTED_TWO_RUN_TASK" if installed_task else "LIVE_PANEL_SCRIPTED_TWO_RUN_STOP" if installed_stop else
                                  "OS_ACCESSIBILITY_TREE_NOT_VIEWPORT" if installed_files or installed_journal or installed_dependency else "LIVE_PANEL_SCRIPTED_RUNBOX_ACTIONS" if installed_runbox else "LIVE_PANEL_RENDER_ONLY" if panel_read else "NOT_RUN",
                      "runtimeMode":"DESKTOP" if desktop else "ELECTRON_SERVER" if option.electron else "NODE_SERVER",
                      "pluginWorker":"DECLARATIONS_ONLY" if worker_read else "NOT_RUN",
                      "candidate":os.environ["GITHUB_SHA"] if installed_folder else None,
                      "pluginMode":"INSTALLED_LOCAL_FOLDER" if installed_folder else "NOT_VERIFIED",
                      "previewArchiveInstall":"VERIFIED_ZIP_TO_LOCAL_FOLDER" if installed_folder else "NOT_RUN",
                      "pluginApproval":"MISSING_AND_STALE_DENIED" if installed_folder else "NOT_RUN",
                      "runSnapshot":"DISPOSABLE_CONFIGURED_PROBE" if snapshot_read else "NOT_RUN",
                      "taskInbox":"SCOPED_FORM_TO_LEAD_INBOX" if installed_task else "DISPOSABLE_CONFIGURED_PROBE" if inbox_read else "NOT_RUN",
                      "desktopReopen":"EXACT_PROFILE_REOPENED" if installed_task or installed_stop or installed_files or installed_journal or installed_dependency else "NOT_RUN",
                      "runRouting":"TWO_RUN_NEIGHBOR_UNCHANGED" if installed_task or installed_stop else "NOT_RUN",
                      "runStop":"CANCEL_NO_CHANGE_CONFIRM_NO_NATIVE_LAUNCH" if installed_stop else "NOT_RUN",
                      "runboxSetup":"EXACT_REPOSITORY_BOUND_AFTER_WORKER_RESTART" if installed_runbox or installed_files else "NOT_RUN",
                      "fileChanges":"TWO_RUN_FILE_LIST_TREE_NOT_VIEWPORT" if installed_files else "DISPOSABLE_CONFIGURED_PROBE" if file_changes_read else "NOT_RUN",
                      "runJournal":"TWO_RUN_TWO_PAGES_TREE_NO_WRITES" if installed_journal else "NOT_RUN",
                      "peerRuntimeFallback":"DISPLAYED_UNAVAILABLE_NO_OBSERVER" if installed_files else "NOT_RUN",
                      "peerStop":"UNSENT_LAUNCH_ONLY" if peer_stop_read else "CLAIMED_LAUNCH_UNCERTAIN" if claimed_stop_read else "NOT_RUN",
                      "reopenRun":"WORKER_RESTART_AND_STORE_FENCE" if reopened else "NOT_RUN",
                      "goalStatus":"COMMITTED_PROGRESS_AND_SELECTION_FENCES" if reopened else "NOT_RUN",
                      "scheduleWake":"SAVED_TRIGGER_SINGLE_LOCAL_BOT_WAKE" if reopened else "NOT_RUN",
                      "quotaPolicyPreview":"TWO_EXACT_CACHE_ONLY_DECISIONS" if quota_read else "NOT_RUN",
                      "browserRegistryDependency":"BLOCKED_TO_READY_IN_TREE_BACKEND_NOT_PROBED" if installed_dependency else "NOT_RUN",
                      "providerCancellation":"NOT_RUN","provider":"NOT_RUN","windowsAcceptance":"NOT_RUN"}))
    return 0 if installed_folder or quota_read or verdict in {"LOCAL_HEADLESS_RUNTIME_OBSERVED","LOCAL_DEV_WORKER_OBSERVED",
                            "LOCAL_TEST_RUN_SNAPSHOT_OBSERVED","LOCAL_TEST_TASK_INBOX_OBSERVED",
                            "LINUX_DESKTOP_PANEL_OBSERVED","LOCAL_TEST_ISOLATED_FILE_CHANGES_OBSERVED",
                            "LOCAL_TEST_UNSENT_PEER_STOP_OBSERVED","LOCAL_TEST_CLAIMED_PEER_STOP_OBSERVED","LOCAL_TEST_REOPEN_RUN_OBSERVED"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
