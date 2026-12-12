"""Observe a pinned, extracted Windows Orca runtime in a disposable CI profile."""
import argparse
import errno
from functools import partial
import json
import os
from pathlib import Path
import platform
import subprocess
from tempfile import TemporaryDirectory
import time

from .probe_orca_linux_runtime import VERSION, digest, local_status

CLI_SHA = "87218ecde18345310965f073743a8098b60a62f424a083ce1b0745d46a504d0a"
DESKTOP_SHA = "f932b0e74175447fb8d0e1d47e28296cfecd87f656acf1c11e3cb221e0a1361a"
PORT = "6779"
_ENV_KEYS = ("SystemRoot","WINDIR","PATH","COMSPEC","PATHEXT","PROCESSOR_ARCHITECTURE")


class OwnedProcessNotStopped(Exception):
    pass


def profile_env(root, parent):
    env = {key:parent[key] for key in _ENV_KEYS if key in parent}
    env["ORCA_SERVE_RUNTIME"] = "electron"
    for keys, label in ((("ORCA_USER_DATA_PATH",),"profile"),(("HOME","USERPROFILE"),"home"),
                        (("APPDATA",),"roaming"),(("LOCALAPPDATA",),"local"),(("TEMP","TMP"),"tmp")):
        directory = root / label
        directory.mkdir(parents=True,exist_ok=False)
        env.update({key:str(directory) for key in keys})
    return env


def reobserve_primary(read):
    observed = read()
    if observed == ("RUNTIME_UNREACHABLE", None):
        # Only re-read a transient absence. Never refresh an observed identity.
        time.sleep(.25)
        observed = read()
    return observed


def inspect_runtime(cli,temp,parent,*, group_flag, worker=None, desktop=None, bind_desktop_identity=False,
                    reopen_worker=None, reopen_after=None, additional_reopens=(), before_reopen=None):
    if bind_desktop_identity and (desktop is None or worker is None):
        raise ValueError("An owned desktop and worker are required")
    if reopen_worker is not None and (not bind_desktop_identity or not reopen_after):
        raise ValueError("Reopen requires a pinned desktop and first-phase result")
    if before_reopen is not None and reopen_worker is None:
        raise ValueError("Offline preparation requires an owned reopen")
    if additional_reopens and (reopen_worker is None or len(additional_reopens) > 2):
        raise ValueError("Additional reopen phases require an exact owned profile")
    env = profile_env(temp/"primary",parent)
    sibling = profile_env(temp/"negative",parent)
    system = Path(env.get("SystemRoot",""))
    taskkill = system/"System32"/"taskkill.exe"
    if not system.is_absolute() or not taskkill.is_file():
        return "WINDOWS_PROCESS_CONTROL_UNAVAILABLE"
    try:
        baseline = local_status(cli,env)
    except subprocess.TimeoutExpired:
        return "WINDOWS_BASELINE_STATUS_TIMEOUT"
    if baseline[0] != "RUNTIME_UNREACHABLE":
        return "PROFILE_BASELINE_UNCONFIRMED"
    if desktop is not None:
        env.pop("ORCA_SERVE_RUNTIME",None)
        sibling.pop("ORCA_SERVE_RUNTIME",None)
    command = ([desktop,"--user-data-dir="+env["ORCA_USER_DATA_PATH"]] if desktop is not None else
               [cli,"serve","--bind","127.0.0.1","--port",PORT,"--refuse-public","--no-pairing","--json"])
    phase_pid = []
    def owned_session(phase_worker, log_name, old_pid=None):
        with (temp/log_name).open("wb") as log:
            server = subprocess.Popen(
                command,
                env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,creationflags=group_flag,
            )
            try:
                if old_pid is not None and old_pid == server.pid:
                    return "WINDOWS_REOPEN_PID_REUSED"
                cutoff = time.monotonic()+45
                status_timed_out = False
                timeout_reason = ("WINDOWS_PRIMARY_STATUS_TIMEOUT" if old_pid is None
                                  else "WINDOWS_REOPEN_STATUS_TIMEOUT")
                while time.monotonic() < cutoff and server.poll() is None:
                    try:
                        state,identity = local_status(cli,env)
                    except subprocess.TimeoutExpired:
                        # A transient status read during boot is not a failed worker
                        # operation. Allow one more read against this owned process.
                        if status_timed_out:
                            return timeout_reason
                        status_timed_out = True
                        time.sleep(1)
                        continue
                    if state == "RUNTIME_REACHABLE":
                        if desktop is not None and (identity is None or identity[1] != server.pid):
                            return "WINDOWS_DESKTOP_PID_UNCONFIRMED"
                        try:
                            if local_status(cli,sibling)[0] != "RUNTIME_UNREACHABLE":
                                return "OTHER_PROFILE_NOT_ISOLATED"
                            observed = reobserve_primary(lambda: local_status(cli,env))
                            if observed != (state,identity):
                                return ("WINDOWS_PRE_WORKER_RUNTIME_CHANGED" if observed[0]=="RUNTIME_REACHABLE"
                                        else "WINDOWS_PRE_WORKER_STATUS_UNCONFIRMED")
                        except subprocess.TimeoutExpired:
                            return "WINDOWS_PROFILE_READBACK_TIMEOUT"
                        if phase_worker is not None:
                            phase_pid.append(server.pid)
                            outcome = (phase_worker(cli,env,temp,desktop_identity=identity) if bind_desktop_identity
                                       else phase_worker(cli,env,temp))
                            try:
                                observed = reobserve_primary(lambda: local_status(cli,env))
                                if observed == (state,identity):
                                    return outcome
                                return ("WINDOWS_POST_WORKER_RUNTIME_CHANGED" if observed[0]=="RUNTIME_REACHABLE"
                                        else "WINDOWS_POST_WORKER_STATUS_UNCONFIRMED")
                            except subprocess.TimeoutExpired:
                                return "WINDOWS_POST_WORKER_STATUS_TIMEOUT"
                        return "WINDOWS_PORTABLE_RUNTIME_OBSERVED"
                    time.sleep(1)
                if status_timed_out and server.poll() is None:
                    return timeout_reason
                return "WINDOWS_RUNTIME_START_NOT_OBSERVED"
            finally:
                if server.poll() is None:
                    # Exact owned Popen process only; never find targets by name.
                    try:
                        subprocess.run([taskkill,"/PID",str(server.pid),"/T","/F"],env=env,
                                       stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL,timeout=8,check=False)
                        server.wait(timeout=8)
                    except (OSError,subprocess.TimeoutExpired):
                        raise OwnedProcessNotStopped() from None

    outcome = owned_session(worker, "private-start.log")
    if reopen_worker is None:
        return outcome
    for i, (expected, callback) in enumerate(((reopen_after, reopen_worker), *additional_reopens), 1):
        if outcome != expected:
            break
        try:
            if len(phase_pid) != i or local_status(cli,env)[0] != "RUNTIME_UNREACHABLE":
                return "WINDOWS_REOPEN_NOT_ISOLATED"
        except subprocess.TimeoutExpired:
            return "WINDOWS_REOPEN_BASELINE_TIMEOUT"
        if i == 1 and before_reopen is not None:
            # The previous owned process has exited and this exact profile is offline.
            # Do not reopen on failed preparation or a changed profile identity.
            if before_reopen(temp, dict(env)) is not True:
                return "WINDOWS_REOPEN_PREPARATION_UNCONFIRMED"
            try:
                if local_status(cli,env) != ("RUNTIME_UNREACHABLE",None):
                    return "WINDOWS_REOPEN_NOT_ISOLATED"
            except subprocess.TimeoutExpired:
                return "WINDOWS_REOPEN_BASELINE_TIMEOUT"
        outcome = owned_session(callback, f"private-reopen-{i}.log", old_pid=phase_pid[-1])
    return outcome


def _cleanup(temporary):
    # Windows may hold a test-profile file briefly after the owned tree stops.
    # Retry only the TemporaryDirectory object created by this probe.
    for delay in (0,0.25,0.5,1,2,4):
        if delay:
            time.sleep(delay)
        try:
            temporary.cleanup()
            return True
        except OSError as exc:
            if (getattr(exc,"winerror",None) not in {5,32,33,145} and
                    exc.errno not in {errno.EACCES,errno.EBUSY,errno.ENOTEMPTY,errno.EPERM}):
                return False
    return False


def probe(root, *, worker=None, live_desktop=False):
    if platform.system() != "Windows" or platform.machine().upper() not in {"AMD64","X86_64"}:
        return "UNSUPPORTED_HOST"
    try:
        cli, desktop = root/"resources"/"bin"/"orca.exe",root/"Orca.exe"
        if (cli.resolve(strict=True) != cli or desktop.resolve(strict=True) != desktop or
                digest(cli) != CLI_SHA or digest(desktop) != DESKTOP_SHA):
            return "WINDOWS_BINARY_DIGEST_MISMATCH"
        temporary = TemporaryDirectory(prefix="slp-win-orca-", delete=False)
    except (OSError,ValueError):
        return "WINDOWS_LOCAL_PROBE_FAILED"
    cleanup_safe = True
    try:
        verdict = inspect_runtime(cli,Path(temporary.name).resolve(),os.environ,
                                  group_flag=subprocess.CREATE_NEW_PROCESS_GROUP,worker=worker,
                                  desktop=desktop if live_desktop else None)
    except OwnedProcessNotStopped:
        cleanup_safe = False
        return "WINDOWS_OWNED_PROCESS_STOP_UNCONFIRMED"
    except OSError:
        verdict = "WINDOWS_PROFILE_OR_LAUNCH_IO_FAILED"
    except (ValueError,subprocess.SubprocessError):
        verdict = "WINDOWS_LOCAL_PROBE_FAILED"
    finally:
        cleaned = _cleanup(temporary) if cleanup_safe else False
    if not cleaned:
        return {
            "WINDOWS_PORTABLE_RUNTIME_OBSERVED":"WINDOWS_RUNTIME_OBSERVED_CLEANUP_BLOCKED",
            "WINDOWS_DEV_WORKER_OBSERVED":"WINDOWS_WORKER_OBSERVED_CLEANUP_BLOCKED",
            "WINDOWS_DEV_QUOTA_POLICY_PREVIEWS_OBSERVED":"WINDOWS_QUOTA_PREVIEW_OBSERVED_CLEANUP_BLOCKED",
            "WINDOWS_TEST_RUN_SNAPSHOT_OBSERVED":"WINDOWS_RUN_SNAPSHOT_OBSERVED_CLEANUP_BLOCKED",
            "WINDOWS_TEST_TASK_INBOX_OBSERVED":"WINDOWS_TASK_INBOX_OBSERVED_CLEANUP_BLOCKED",
            "WINDOWS_PORTABLE_DESKTOP_PANEL_OBSERVED":"WINDOWS_DESKTOP_PANEL_OBSERVED_CLEANUP_BLOCKED",
            "WINDOWS_TEST_ISOLATED_FILE_CHANGES_OBSERVED":"WINDOWS_FILE_CHANGES_OBSERVED_CLEANUP_BLOCKED",
            "WINDOWS_TEST_UNSENT_PEER_STOP_OBSERVED":"WINDOWS_PEER_STOP_OBSERVED_CLEANUP_BLOCKED",
            "WINDOWS_TEST_CLAIMED_PEER_STOP_OBSERVED":"WINDOWS_CLAIMED_PEER_STOP_OBSERVED_CLEANUP_BLOCKED",
            "WINDOWS_TEST_REOPEN_RUN_OBSERVED":"WINDOWS_REOPEN_RUN_OBSERVED_CLEANUP_BLOCKED",
        }.get(verdict,verdict)
    return verdict

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload",type=Path)
    parser.add_argument("--worker",action="store_true")
    parser.add_argument("--run-snapshot",action="store_true")
    parser.add_argument("--task-inbox",action="store_true")
    parser.add_argument("--quota-preview",action="store_true")
    parser.add_argument("--desktop-panel",action="store_true")
    parser.add_argument("--file-changes",action="store_true")
    stop_mode=parser.add_mutually_exclusive_group()
    stop_mode.add_argument("--peer-stop",action="store_true")
    stop_mode.add_argument("--peer-stop-claimed",action="store_true")
    parser.add_argument("--reopen-run",action="store_true")
    args = parser.parse_args()
    stop_probe = args.peer_stop or args.peer_stop_claimed
    if args.reopen_run and (stop_probe or args.worker or args.run_snapshot or args.task_inbox or args.desktop_panel or args.file_changes):
        parser.error("--reopen-run runs a separate clean profile")
    if stop_probe and (args.worker or args.run_snapshot or args.task_inbox or args.desktop_panel or args.file_changes):
        parser.error("--peer-stop runs a separate clean profile")
    if args.file_changes and (args.worker or args.run_snapshot or args.task_inbox or args.desktop_panel):
        parser.error("--file-changes runs a separate clean profile")
    if args.desktop_panel and (args.worker or args.run_snapshot or args.task_inbox):
        parser.error("--desktop-panel runs a separate clean profile")
    if args.task_inbox and not args.run_snapshot:
        parser.error("--task-inbox requires --run-snapshot")
    if args.run_snapshot and not args.worker:
        parser.error("--run-snapshot requires --worker")
    if args.quota_preview and (not args.worker or args.run_snapshot):
        parser.error("--quota-preview requires --worker and a dedicated profile")
    from .probe_orca_quota_worker import WINDOWS_PASS
    if args.quota_preview:
        from .probe_orca_quota_worker import inspect_quota_worker
        worker = partial(inspect_quota_worker, windows=True)
    elif args.desktop_panel:
        from .probe_orca_windows_worker import inspect_windows_worker
        from .probe_orca_desktop_panel import inspect_desktop_panel
        worker = partial(inspect_desktop_panel,worker_probe=inspect_windows_worker,
                         worker_success="WINDOWS_DEV_WORKER_OBSERVED",
                         success="WINDOWS_PORTABLE_DESKTOP_PANEL_OBSERVED")
    elif args.file_changes:
        from .probe_orca_windows_worker import inspect_windows_worker
        worker = partial(inspect_windows_worker,configured=True,file_changes=True)
    elif args.reopen_run:
        from .probe_orca_windows_worker import inspect_windows_worker
        worker = partial(inspect_windows_worker,configured=True,reopen_run=True)
    elif stop_probe:
        from .probe_orca_windows_worker import inspect_windows_worker
        worker = partial(inspect_windows_worker,configured=True,peer_stop=True,**({"claimed":True} if args.peer_stop_claimed else {}))
    elif args.worker:
        from .probe_orca_windows_worker import inspect_windows_worker
        worker = partial(inspect_windows_worker,configured=args.run_snapshot,task_inbox=args.task_inbox)
    else:
        worker = None
    verdict=probe(args.payload.resolve(),worker=worker,live_desktop=args.desktop_panel)
    rendered = verdict in ("WINDOWS_PORTABLE_DESKTOP_PANEL_OBSERVED","WINDOWS_DESKTOP_PANEL_OBSERVED_CLEANUP_BLOCKED")
    inbox = verdict in ("WINDOWS_TEST_TASK_INBOX_OBSERVED","WINDOWS_TASK_INBOX_OBSERVED_CLEANUP_BLOCKED")
    snapshot = inbox or verdict.startswith("TASK_") or verdict in (
        "WINDOWS_TEST_RUN_SNAPSHOT_OBSERVED","WINDOWS_RUN_SNAPSHOT_OBSERVED_CLEANUP_BLOCKED")
    file_changes = verdict in ("WINDOWS_TEST_ISOLATED_FILE_CHANGES_OBSERVED","WINDOWS_FILE_CHANGES_OBSERVED_CLEANUP_BLOCKED")
    peer_stop = verdict in ("WINDOWS_TEST_UNSENT_PEER_STOP_OBSERVED","WINDOWS_PEER_STOP_OBSERVED_CLEANUP_BLOCKED")
    claimed_stop = verdict in ("WINDOWS_TEST_CLAIMED_PEER_STOP_OBSERVED","WINDOWS_CLAIMED_PEER_STOP_OBSERVED_CLEANUP_BLOCKED")
    reopened = verdict in ("WINDOWS_TEST_REOPEN_RUN_OBSERVED","WINDOWS_REOPEN_RUN_OBSERVED_CLEANUP_BLOCKED")
    quota_read = verdict == WINDOWS_PASS
    observed = quota_read or rendered or snapshot or file_changes or peer_stop or claimed_stop or reopened or verdict in ("WINDOWS_DEV_WORKER_OBSERVED","WINDOWS_WORKER_OBSERVED_CLEANUP_BLOCKED")
    print(json.dumps({"classification":verdict,"orcaVersion":VERSION,"artifact":"EXTRACTED_SETUP_PAYLOAD",
                      "runtimeMode":"PORTABLE_DESKTOP" if args.desktop_panel else "ELECTRON_SERVER",
                      "nativeGui":"LIVE_PANEL_RENDER_ONLY" if rendered else "NOT_RUN",
                      "installedGui":"NOT_RUN","pluginWorker":"DECLARATIONS_ONLY" if observed else "NOT_RUN","runSnapshot":"DISPOSABLE_CONFIGURED_PROBE" if snapshot else "NOT_RUN",
                      "taskInbox":"DISPOSABLE_CONFIGURED_PROBE" if inbox else "NOT_RUN","provider":"NOT_RUN",
                      "fileChanges":"DISPOSABLE_CONFIGURED_PROBE" if file_changes else "NOT_RUN",
                      "peerStop":"UNSENT_LAUNCH_ONLY" if peer_stop else "CLAIMED_LAUNCH_UNCERTAIN" if claimed_stop else "NOT_RUN",
                      "reopenRun":"WORKER_RESTART_AND_STORE_FENCE" if reopened else "NOT_RUN",
                      "goalStatus":"COMMITTED_PROGRESS_AND_SELECTION_FENCES" if reopened else "NOT_RUN",
                      "scheduleWake":"SAVED_TRIGGER_SINGLE_LOCAL_BOT_WAKE" if reopened else "NOT_RUN",
                      "quotaPolicyPreview":"TWO_EXACT_CACHE_ONLY_DECISIONS" if quota_read else "NOT_RUN",
                      "providerCancellation":"NOT_RUN","windowsAcceptance":"NOT_RUN"}))
    return 0 if quota_read or verdict in {"WINDOWS_PORTABLE_RUNTIME_OBSERVED","WINDOWS_DEV_WORKER_OBSERVED",
                            "WINDOWS_TEST_RUN_SNAPSHOT_OBSERVED","WINDOWS_TEST_TASK_INBOX_OBSERVED",
                            "WINDOWS_PORTABLE_DESKTOP_PANEL_OBSERVED","WINDOWS_TEST_ISOLATED_FILE_CHANGES_OBSERVED",
                            "WINDOWS_TEST_UNSENT_PEER_STOP_OBSERVED","WINDOWS_TEST_CLAIMED_PEER_STOP_OBSERVED","WINDOWS_TEST_REOPEN_RUN_OBSERVED"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
