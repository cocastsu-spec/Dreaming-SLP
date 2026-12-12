"""Submit a Task through the normally installed plugin, without development RPC."""
from contextlib import closing
from functools import partial
import json
import re
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import time

from dreaming_slp.file_identity import checked_sqlite_files

from .check_panel_task_proof import SHA, UUID
from .probe_orca_desktop_panel import _panel_result
from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_folder_install import PASS as INSTALL_PASS, inspect_folder_install
from .probe_orca_panel_task import PASS, capture_live, inspect_task_form, shot_issue
from .probe_orca_run_snapshot import _owner_snapshot

OBJECTIVE = "Synthetic installed plugin Run"
NEIGHBOR_OBJECTIVE = "Mục tiêu kiểm tra không nhận Task"
REOPEN_READY = "CI_NORMAL_PLUGIN_RUN_READY_FOR_DESKTOP_REOPEN"
STOP_PASS = "CI_LIVE_PANEL_TWO_RUN_STOP_OBSERVED"


def runs_at(profile, *, cap=2):
    """Read at most one excess fixture row from the exact local database."""
    if cap not in (2, 3):
        raise ValueError("Unexpected fixture capacity")
    store = profile / "dreaming-slp-runtime-v1" / "dreaming-slp.sqlite"
    if not store.parent.exists() and not store.parent.is_symlink():
        return []
    checked_sqlite_files(store, allow_missing=True)
    if not store.exists():
        return []
    with closing(sqlite3.connect(store.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        rows = db.execute("SELECT stream FROM aggregates WHERE stream LIKE 'run/%' LIMIT ?", (cap,)).fetchall()
    keys = [row[0].removeprefix("run/") for row in rows]
    if any(not UUID.fullmatch(key) for key in keys):
        raise ValueError("Invalid fixture Run")
    return keys


def plugin_data(profile, filename):
    """Read only a bounded canonical file in this fixture profile, never log values."""
    if filename not in {"storage.json", "settings.json"}:
        return None
    storage = profile / "plugins-data" / KEY / filename
    try:
        for path in (profile, storage.parent.parent, storage.parent, storage):
            info = path.lstat()
            if (path.resolve(strict=True) != path or stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                return None
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 16384):
            return None
        with storage.open("rb") as handle:
            raw = handle.read(16385)
        if len(raw) > 16384:
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, RuntimeError, ValueError):
        return None


def selection_readback(profile, run, instance, *, neighbor=None):
    """Report only a bounded verdict from Orca's pinned fixture storage file."""
    data = plugin_data(profile, "storage.json")
    if data is None:
        return "PLUGIN_STORAGE_UNCONFIRMED"
    order = [run] if neighbor is None else [neighbor, run]
    if data.get("portable.runs.v1") != order:
        return "RUN_NOT_INDEXED"
    preference_saved = data.get("portable.last-open-run.v1") == {"run": run, "storeInstance": instance}
    if data.get("portable.run-create.v1") is not None:
        return "RUN_PREFERENCE_SAVED_CREATE_NOT_ACKED" if preference_saved else "RUN_CREATE_NOT_ACKED"
    return "RUN_PREFERENCE_MATCHED" if preference_saved else "RUN_PREFERENCE_UNCONFIRMED"


def _await_selection(profile, run, instance, *, neighbor=None):
    """Allow the settled pane's private storage write to become observable."""
    for attempt in range(8):
        verdict = selection_readback(profile, run, instance, neighbor=neighbor)
        if verdict == "RUN_PREFERENCE_MATCHED":
            return verdict
        if attempt < 7:
            time.sleep(0.15)
    return verdict


def wait_for_saved_create(profile, known, objective, owner_snapshot):
    """Observe a qualified UI Create that was still pending; never replay it."""
    attempts = 12
    for number in range(attempts):
        durable = runs_at(profile,cap=3)
        if len(durable) > len(known)+1 or not set(known).issubset(durable):
            return None
        if len(durable) == len(known)+1:
            run, = set(durable)-set(known)
            data = plugin_data(profile,"storage.json")
            view = data.get("portable.last-open-run.v1") if data else None
            if isinstance(view,dict) and view.get("run")==run and UUID.fullmatch(run):
                instance = view.get("storeInstance")
                if isinstance(instance,str) and re.fullmatch(r"[a-f0-9]{32}",instance):
                    scope = selection_readback(profile,run,instance,neighbor=known[0] if known else None)
                    if scope == "RUN_PREFERENCE_MATCHED":
                        snap = owner_snapshot(run)
                        state = snap.get("state",{})
                        if (snap.get("stream") != "run/"+run or snap.get("storeInstance") != instance
                                or snap.get("sequence") != 1 or snap.get("generation") != 1
                                or state.get("createdBy") != "human" or state.get("objective") != objective
                                or state.get("tasks") != {} or state.get("taskRequests") != {}
                                or state.get("stopped") is not False or state.get("completed") is not False):
                            return None
                        if selection_readback(profile,run,instance,neighbor=known[0] if known else None) == scope:
                            return run,snap
                        return None
        if number+1<attempts:
            time.sleep(.15)
    return None


def inspect_folder_task(cli, env, temp, *, candidate, prepare, capture=None, handoff=None, two_runs=False, after_python=None):
    outcome = inspect_folder_install(cli, env, temp)
    if outcome != INSTALL_PASS:
        return outcome
    phase = "SETUP"
    try:
        directory = temp / "folder-install-plugin"
        profile = temp / "primary" / "profile"
        python = Path(sys.executable).resolve(strict=True)
        capture = partial(capture_live, cli, env) if capture is None else capture

        def shot(name, actions=None):
            image = temp / f"private-{name}-panel.png"
            reply = capture(image, actions)
            if actions is None:
                return None if _panel_result(reply, image) else "UNSETTLED"
            return shot_issue(reply, image, len(actions))

        if runs_at(profile) or shot("folder-preflight"):
            return "FOLDER_TASK_NOT_FRESH"
        phase = "PYTHON"
        if prepare() is not True:
            return "FOLDER_TASK_WINDOW_NOT_MINIMIZED"
        issue = shot("folder-python", [
            {"type": {"label": "Đường dẫn Python cục bộ"}, "text": str(python)},
            {"press": {"text": "Dùng Python này"}},
        ])
        if issue:
            return "FOLDER_TASK_PYTHON_" + issue

        phase = "RESTART"
        dto = _ok(_rpc(cli, env, "plugin", "restart", KEY))
        plugin = dto.get("plugin") or {}
        if (dto.get("pluginKey") != KEY or plugin.get("pluginKey") != KEY
                or plugin.get("isDev") is not False or plugin.get("hasWorker") is not True):
            return "FOLDER_TASK_INSTALLED_RESTART_UNCONFIRMED"
        if shot("folder-post-restart") or runs_at(profile) or prepare() is not True:
            return "FOLDER_TASK_POST_RESTART_UNCONFIRMED"

        if after_python is not None:
            return after_python(cli, env, temp, prepare=prepare, capture=capture)
        phase = "CREATE"
        data = profile / "dreaming-slp-runtime-v1"

        def create(name, objective, known=()):
            issue = shot(name, [
                {"type": {"label": "Mục tiêu Run"}, "text": objective},
                {"press": {"text": "Tạo mục tiêu"}},
            ])
            if issue != "REQUESTS_PENDING":
                return issue
            # The exact press was observed, but pending work may outlive the
            # first action-free capture. Only the exact durable acknowledgement
            # can substitute for a quiet capture. Never press Create twice.
            if shot(name + "-settled") is None:
                return None
            saved = wait_for_saved_create(profile,known,objective,
                lambda run:_owner_snapshot(directory,data,env,run,python=python))
            return None if saved is not None else "REQUESTS_PENDING"

        neighbor, neighbor_baseline = None, None
        if two_runs:
            if handoff is None:
                return "FOLDER_TASK_REOPEN_REQUIRED"
            issue = create("folder-neighbor", NEIGHBOR_OBJECTIVE)
            if issue:
                return "FOLDER_TASK_NEIGHBOR_" + issue
            neighbors = runs_at(profile, cap=3)
            if len(neighbors) != 1 or not UUID.fullmatch(neighbors[0]):
                return "FOLDER_TASK_NEIGHBOR_COUNT_UNCONFIRMED"
            neighbor, = neighbors
            neighbor_baseline = _owner_snapshot(directory, data, env, neighbor, python=python)
            if (neighbor_baseline["state"].get("objective") != NEIGHBOR_OBJECTIVE
                    or neighbor_baseline["sequence"] != 1 or neighbor_baseline["state"].get("taskRequests") != {}):
                return "FOLDER_TASK_NEIGHBOR_BASELINE_UNCONFIRMED"
            verdict = _await_selection(profile, neighbor, neighbor_baseline["storeInstance"])
            if verdict != "RUN_PREFERENCE_MATCHED":
                return "FOLDER_TASK_NEIGHBOR_PREF_UNCONFIRMED_" + verdict
            if prepare() is not True:
                return "FOLDER_TASK_NEIGHBOR_WINDOW_UNCONFIRMED"

        issue = create("folder-run", OBJECTIVE, (neighbor,) if neighbor else ())
        if issue:
            return "FOLDER_TASK_CREATE_" + issue
        runs = runs_at(profile, cap=3) if two_runs else runs_at(profile)
        if two_runs and (len(runs) != 2 or len(set(runs)) != 2 or neighbor not in runs):
            return "FOLDER_TASK_RUN_COUNT_UNCONFIRMED"
        targets = [key for key in runs if key != neighbor]
        if len(targets) != 1:
            return "FOLDER_TASK_RUN_COUNT_UNCONFIRMED"
        run, = targets
        baseline = _owner_snapshot(directory, data, env, run, python=python)
        if baseline["state"].get("objective") != OBJECTIVE:
            return "FOLDER_TASK_OBJECTIVE_UNCONFIRMED"
        if neighbor is not None and (
                baseline["storeInstance"] != neighbor_baseline["storeInstance"]
                or _owner_snapshot(directory, data, env, neighbor, python=python) != neighbor_baseline):
            return "FOLDER_TASK_NEIGHBOR_BASELINE_CHANGED"

        if handoff is not None:
            if _await_selection(profile, run, baseline["storeInstance"], neighbor=neighbor) != "RUN_PREFERENCE_MATCHED":
                return "FOLDER_TASK_REOPEN_PREF_UNCONFIRMED"
            handoff.update(run=run, baseline=baseline, neighbor=neighbor, neighbor_baseline=neighbor_baseline)
            return REOPEN_READY

        phase = "SUBMIT"
        result = inspect_task_form(None, directory, temp, env, candidate=candidate,
                                   prepare_window=prepare, capture=capture, python=python, existing_run=run)
        if result.startswith("LIVE_TASK_SHOT_ACTION_") and result.endswith("_REQUEST_ABSENT"):
            return result + "_" + selection_readback(profile, run, baseline["storeInstance"])
        return result
    except (OSError, TypeError, ValueError, KeyError, AttributeError, sqlite3.Error, subprocess.SubprocessError):
        return "FOLDER_TASK_" + phase + "_FAILED"


def inspect_stop_controls(directory, data, temp, env, run, baseline, *, prepare, capture, python, neighbor_unchanged):
    """Exercise Cancel and Confirm only on an otherwise empty disposable Run."""
    state = baseline["state"]
    if (baseline.get("stream") != "run/" + run or baseline.get("sequence") != 1
            or baseline.get("generation") != 1 or state.get("objective") != OBJECTIVE
            or state.get("stopped") is not False or state.get("completed") is not False
            or state.get("tasks") != {} or state.get("taskRequests") != {}):
        return "FOLDER_STOP_BASELINE_UNCONFIRMED"

    def snapshot():
        return _owner_snapshot(directory, data, env, run, python=python)

    def controls(step, button):
        if prepare() is not True:
            return "WINDOW_NOT_MINIMIZED"
        image = temp / f"private-folder-stop-{step}.png"
        actions = [{"press": {"text": "Dừng toàn bộ Run"}}, {"press": {"text": button}}]
        return shot_issue(capture(image, actions), image, len(actions))

    image = temp / "private-folder-stop-warmup.png"
    if not _panel_result(capture(image, None), image) or snapshot() != baseline:
        return "FOLDER_STOP_PANEL_NOT_READY"
    if issue := controls("cancel", "Hủy"):
        return "FOLDER_STOP_CANCEL_" + issue
    if snapshot() != baseline or not neighbor_unchanged():
        return "FOLDER_STOP_CANCEL_MUTATED_RUN"
    issue = controls("confirm", "Xác nhận dừng toàn bộ Run")
    if issue == "REQUESTS_PENDING":
        # Both button actions were acknowledged. Read the live panel once
        # without actions; never repeat Confirm. Still require the exact receipt.
        image = temp / "private-folder-stop-confirm-settled.png"
        issue = shot_issue(capture(image,None),image,0)
    if issue:
        return "FOLDER_STOP_CONFIRM_" + issue

    expected_state = {**state, "stopped": True,
                      "stopReceipt": {"status": "STOPPED", "peers": [], "proof": "NO_NATIVE_LAUNCH"}}
    expected = {**baseline, "sequence": 2, "generation": 2, "state": expected_state}
    return STOP_PASS if snapshot() == expected else "FOLDER_STOP_RECEIPT_UNCONFIRMED"


def inspect_reopened_task(cli, env, temp, *, candidate, prepare, handoff, capture=None, stop=False):
    """Verify the reopened normal plugin before exercising the selected fixture Run."""
    try:
        run = handoff["run"]
        baseline = handoff["baseline"]
        neighbor, neighbor_baseline = handoff.get("neighbor"), handoff.get("neighbor_baseline")
        if stop and (neighbor is None or not isinstance(candidate, str) or not SHA.fullmatch(candidate)):
            return "FOLDER_STOP_CANDIDATE_UNCONFIRMED"
        profile = temp / "primary" / "profile"
        if env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile:
            return "FOLDER_TASK_REOPEN_PROFILE_UNCONFIRMED"
        actual_runs = runs_at(profile, cap=3) if neighbor is not None else runs_at(profile)
        expected_runs = [run] if neighbor is None else [neighbor, run]
        if (sorted(actual_runs) != sorted(expected_runs)
                or _await_selection(profile, run, baseline["storeInstance"], neighbor=neighbor) != "RUN_PREFERENCE_MATCHED"):
            return "FOLDER_TASK_REOPEN_PREF_UNCONFIRMED"
        directory = temp / "folder-install-plugin"
        data = profile / "dreaming-slp-runtime-v1"
        python = Path(sys.executable).resolve(strict=True)
        if _owner_snapshot(directory, data, env, run, python=python) != baseline:
            return "FOLDER_TASK_REOPEN_RUN_CHANGED"
        def neighbor_unchanged():
            return (neighbor is None or
                    _owner_snapshot(directory, data, env, neighbor, python=python) == neighbor_baseline)
        if not neighbor_unchanged():
            return "FOLDER_STOP_NEIGHBOR_CHANGED_BEFORE" if stop else "FOLDER_TASK_NEIGHBOR_CHANGED_BEFORE_SUBMIT"
        capture = partial(capture_live, cli, env) if capture is None else capture
        if stop:
            result = inspect_stop_controls(directory, data, temp, env, run, baseline,
                                           prepare=prepare, capture=capture, python=python,
                                           neighbor_unchanged=neighbor_unchanged)
        else:
            result = inspect_task_form(None, directory, temp, env, candidate=candidate,
                                       prepare_window=prepare, capture=capture, python=python,
                                       existing_run=run, reopened_desktop=True)
        if not neighbor_unchanged():
            return "FOLDER_STOP_NEIGHBOR_CHANGED_AFTER" if stop else "FOLDER_TASK_NEIGHBOR_CHANGED_AFTER_SUBMIT"
        if neighbor is not None and sorted(runs_at(profile, cap=3)) != sorted(actual_runs):
            return "FOLDER_STOP_RUN_INDEX_CHANGED" if stop else "FOLDER_TASK_RUN_INDEX_CHANGED_AFTER_SUBMIT"
        return result
    except (OSError, TypeError, ValueError, KeyError, AttributeError, sqlite3.Error, subprocess.SubprocessError):
        return "FOLDER_TASK_REOPEN_FAILED"
