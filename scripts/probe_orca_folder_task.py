"""Submit a Task through the normally installed plugin, without development RPC."""
from contextlib import closing
from functools import partial
from pathlib import Path
import sqlite3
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


def inspect_folder_task(cli, env, temp, *, candidate, prepare, capture=None):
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
        if _owner_snapshot(directory, data, env, run, python=python)["state"].get("objective") != OBJECTIVE:
            return "FOLDER_TASK_OBJECTIVE_UNCONFIRMED"

        phase = "SUBMIT"
        return inspect_task_form(None, directory, temp, env, candidate=candidate,
                                 prepare_window=prepare, capture=capture, python=python, existing_run=run)
    except (OSError, TypeError, ValueError, KeyError, AttributeError, sqlite3.Error, subprocess.SubprocessError):
        return "FOLDER_TASK_" + phase + "_FAILED"
