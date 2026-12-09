"""Join the normal installed Orca Stop control to two disposable Codex sessions."""
import sqlite3
import subprocess

from dreaming_slp.native_probe import ProbeError, _pinned_binary
from dreaming_slp.runbox import RunboxError
from dreaming_slp.store import Rejected, Store
from .check_panel_task_proof import UUID
from .probe_codex_cold_fixture import FixtureBlocked
from .probe_codex_peer_stop_fixture import TASK, exercise, until
from .probe_orca_folder_task import selection_readback
from .probe_orca_panel_task import shot_issue
from .probe_orca_run_snapshot import _owner_snapshot

PIN = "ca2ad541683b3743e62bc3fb8b4d226bb4b88b555314e902a9851b45dd5fcaf7"
PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_FOLDER_CODEX_PEER_STOP_LOOPBACK"


def cases(run):
    # React's key is not a testId in this installed panel. Press the
    # already-selected Run's actual label; that loads its fresh snapshot.
    origin = [{"press":{"text":f"{run} (đang xem)"}},{"press":{"text":"Stop Peer"}}]
    return (origin + [{"press":{"text":"Hủy"}}],
            origin + [{"press":{"text":"Xác nhận dừng Peer"}}],
            origin)


def inspect_installed_peer_stop(executable, temp, env, handoff, *, prepare, capture, python):
    stage, issue = "PIN", None
    try:
        pin, digest = _pinned_binary(executable,PIN)
        if pin != "matched":
            return "INSTALLED_PEER_STOP_BINARY_UNCONFIRMED"
        stage = "ADMISSION"
        run, neighbor = handoff["run"], handoff["neighbor"]
        profile = temp/"primary"/"profile"
        if (not all(isinstance(key,str) and UUID.fullmatch(key) for key in (run,neighbor)) or run==neighbor
                or env.get("ORCA_USER_DATA_PATH")!=str(profile) or profile.resolve(strict=True)!=profile):
            return "INSTALLED_PEER_STOP_SCOPE_UNCONFIRMED"
        directory = temp/"folder-install-plugin"
        data = profile/"dreaming-slp-runtime-v1"
        baseline, other = handoff["baseline"], handoff["neighbor_baseline"]

        def selected():
            return selection_readback(profile,run,baseline["storeInstance"],neighbor=neighbor) == "RUN_PREFERENCE_MATCHED"

        def snapshot(key):
            return _owner_snapshot(directory,data,env,key,python=python)

        if not selected() or snapshot(run)!=baseline or snapshot(neighbor)!=other:
            return "INSTALLED_PEER_STOP_REOPEN_UNCONFIRMED"
        root = temp/"private-native-stop-fixture"
        root.mkdir()
        store = Store(data/"dreaming-slp.sqlite",initialize=False,expected_instance=baseline["storeInstance"])
        cancel, confirm, repeat = cases(run)

        def action(name, steps):
            if prepare() is not True or not selected():
                return "WINDOW_OR_SCOPE_UNCONFIRMED"
            image = temp/f"private-peer-stop-{name}.png"
            return shot_issue(capture(image,steps),image,len(steps))

        def request_stop():
            nonlocal issue
            before, unaffected = snapshot(run), snapshot(neighbor)
            issue = action("cancel",cancel)
            if issue:
                issue = "CANCEL_"+issue
                return False
            if snapshot(run)!=before or snapshot(neighbor)!=unaffected:
                issue = "CANCEL_MUTATED_SCOPE"
                return False
            issue = action("confirm",confirm)
            if issue not in (None,"REQUESTS_PENDING"):
                issue = "CONFIRM_"+issue
                return False
            if not until(lambda:snapshot(run)["state"]["tasks"][TASK]["status"]=="STOPPING",6):
                issue = "CONFIRM_INTENT_NOT_OBSERVED"
                return False
            issue = None
            return snapshot(neighbor)==unaffected and selected()

        def read_stopped():
            nonlocal issue
            before, unaffected = snapshot(run), snapshot(neighbor)
            if before["state"]["tasks"][TASK]["status"]!="STOPPED":
                issue = "STOPPED_NOT_OBSERVED"
                return False
            # The installed panel no longer offers this control for a stopped
            # Peer. First prove the exact visible Run button reloaded its state.
            issue = action("after",repeat)
            if issue!="ACTION_2_CONTROL_NOT_FOUND":
                issue = "POST_STOP_CONTROL_"+(issue or "STILL_PRESENT")
                return False
            issue = None
            return snapshot(run)==before and snapshot(neighbor)==unaffected and selected()

        report = {}
        stage = "EXERCISE"
        if exercise(executable,digest,root,report,installed=(store,run,neighbor,request_stop,read_stopped)):
            return PASS
        return "INSTALLED_PEER_STOP_"+(issue or report.get("stage",stage).upper().replace("-","_"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error, ProbeError,
            FixtureBlocked, Rejected, RunboxError, subprocess.SubprocessError):
        return "INSTALLED_PEER_STOP_"+(issue or stage+"_FAILED")
