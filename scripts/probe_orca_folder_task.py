"""Submit a Task through the normally installed plugin, without development RPC."""
from contextlib import closing
from functools import partial
import json
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys

from dreaming_slp.file_identity import checked_sqlite_files

from .check_panel_task_proof import UUID
from .probe_orca_desktop_panel import _panel_result
from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_folder_install import PASS as INSTALL_PASS, inspect_folder_install
from .probe_orca_panel_task import PASS, capture_live, inspect_task_form, shot_issue
from .probe_orca_run_snapshot import _owner_snapshot

OBJECTIVE = "Synthetic installed plugin Run"
REOPEN_READY = "CI_NORMAL_PLUGIN_RUN_READY_FOR_DESKTOP_REOPEN"


def runs_at(profile):
    """Read no more than two fixture Run keys from the exact local database."""
    store = profile / "dreaming-slp-runtime-v1" / "dreaming-slp.sqlite"
    if not store.parent.exists() and not store.parent.is_symlink():
        return []
    checked_sqlite_files(store, allow_missing=True)
    if not store.exists():
        return []
    with closing(sqlite3.connect(store.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        rows = db.execute("SELECT stream FROM aggregates WHERE stream LIKE 'run/%' LIMIT 2").fetchall()
    keys = [row[0].removeprefix("run/") for row in rows]
    if any(not UUID.fullmatch(key) for key in keys):
        raise ValueError("Invalid fixture Run")
    return keys


def selection_readback(profile, run, instance):
    """Report only a bounded verdict from Orca's pinned fixture storage file."""
    storage = profile / "plugins-data" / KEY / "storage.json"
    try:
        for path in (profile, storage.parent.parent, storage.parent, storage):
            info = path.lstat()
            if (path.resolve(strict=True) != path or stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                return "PLUGIN_STORAGE_UNCONFIRMED"
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 16384):
            return "PLUGIN_STORAGE_UNCONFIRMED"
        with storage.open("rb") as handle:
            raw = handle.read(16385)
        if len(raw) > 16384:
            return "PLUGIN_STORAGE_UNCONFIRMED"
        data = json.loads(raw)
        if not isinstance(data, dict):
            return "PLUGIN_STORAGE_UNCONFIRMED"
        if data.get("portable.runs.v1") != [run]:
            return "RUN_NOT_INDEXED"
        if data.get("portable.run-create.v1") is not None:
            return "RUN_CREATE_NOT_ACKED"
        return ("RUN_PREFERENCE_MATCHED" if data.get("portable.last-open-run.v1") ==
                {"run": run, "storeInstance": instance} else "RUN_PREFERENCE_UNCONFIRMED")
    except (OSError, RuntimeError, ValueError):
        return "PLUGIN_STORAGE_UNCONFIRMED"


def inspect_folder_task(cli, env, temp, *, candidate, prepare, capture=None, handoff=None):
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

        phase = "CREATE"
        issue = shot("folder-run", [
            {"type": {"label": "Mục tiêu Run"}, "text": OBJECTIVE},
            {"press": {"text": "Tạo mục tiêu"}},
        ])
        if issue:
            return "FOLDER_TASK_CREATE_" + issue
        runs = runs_at(profile)
        if len(runs) != 1:
            return "FOLDER_TASK_RUN_COUNT_UNCONFIRMED"
        run, = runs
        data = profile / "dreaming-slp-runtime-v1"
        baseline = _owner_snapshot(directory, data, env, run, python=python)
        if baseline["state"].get("objective") != OBJECTIVE:
            return "FOLDER_TASK_OBJECTIVE_UNCONFIRMED"

        if handoff is not None:
            if selection_readback(profile, run, baseline["storeInstance"]) != "RUN_PREFERENCE_MATCHED":
                return "FOLDER_TASK_REOPEN_PREF_UNCONFIRMED"
            handoff.update(run=run, baseline=baseline)
            return REOPEN_READY

        phase = "SUBMIT"
        result = inspect_task_form(None, directory, temp, env, candidate=candidate,
                                   prepare_window=prepare, capture=capture, python=python, existing_run=run)
        if result.startswith("LIVE_TASK_SHOT_ACTION_") and result.endswith("_REQUEST_ABSENT"):
            return result + "_" + selection_readback(profile, run, baseline["storeInstance"])
        return result
    except (OSError, TypeError, ValueError, KeyError, AttributeError, sqlite3.Error, subprocess.SubprocessError):
        return "FOLDER_TASK_" + phase + "_FAILED"


def inspect_reopened_task(cli, env, temp, *, candidate, prepare, handoff, capture=None):
    """Use the normal panel on the second owned Desktop, with no Run mutation."""
    try:
        run = handoff["run"]
        baseline = handoff["baseline"]
        profile = temp / "primary" / "profile"
        if (env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile
                or runs_at(profile) != [run]
                or selection_readback(profile, run, baseline["storeInstance"]) != "RUN_PREFERENCE_MATCHED"):
            return "FOLDER_TASK_REOPEN_PREF_UNCONFIRMED"
        directory = temp / "folder-install-plugin"
        data = profile / "dreaming-slp-runtime-v1"
        python = Path(sys.executable).resolve(strict=True)
        if _owner_snapshot(directory, data, env, run, python=python) != baseline:
            return "FOLDER_TASK_REOPEN_RUN_CHANGED"
        capture = partial(capture_live, cli, env) if capture is None else capture
        return inspect_task_form(None, directory, temp, env, candidate=candidate,
                                 prepare_window=prepare, capture=capture, python=python,
                                 existing_run=run, reopened_desktop=True)
    except (OSError, TypeError, ValueError, KeyError, AttributeError, sqlite3.Error, subprocess.SubprocessError):
        return "FOLDER_TASK_REOPEN_FAILED"
