"""Exercise actual Runbox setup through a normally installed Orca panel."""
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys

from .probe_orca_desktop_panel import _panel_result
from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_folder_task import plugin_data, runs_at
from .probe_orca_panel_task import shot_issue
from .probe_orca_worktree_changes import _git, create_repo

PASS = "CI_NORMAL_PLUGIN_RUNBOX_BOUND"


def canonical_dir(path):
    info = path.lstat()
    return (path == path.resolve(strict=True) and stat.S_ISDIR(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def pending_before_save(reply, image):
    """Only the exact driver rejection proves no save handler ran."""
    info = reply[1].get("result")
    if not isinstance(info,dict) or info.get("path")!=str(image) or info.get("restored") is not True:
        return False
    if "scenario" in info or info.get("replay",False) is not False or info.get("errors") != []:
        return False
    pending = info.get("pendingRequests")
    return (type(pending) is int and pending > 0 and info.get("actions") == [
        {"ok":True},{"ok":True},{"ok":False,"error":"press: the Button is disabled"},
    ])


def inspect_runbox_setup(cli, env, temp, *, prepare, capture, after_binding=None):
    phase = "PROFILE"
    try:
        profile = temp / "primary" / "profile"
        if env.get("ORCA_USER_DATA_PATH") != str(profile) or not canonical_dir(profile) or runs_at(profile):
            return "RUNBOX_SETUP_PROFILE_UNCONFIRMED"
        settings = plugin_data(profile, "settings.json")
        if (not settings or settings.get("runtimePython") != str(Path(sys.executable).resolve(strict=True))
                or settings.get("runboxRepository", "") != ""):
            return "RUNBOX_SETUP_SETTINGS_UNCONFIRMED"
        fixture = temp / "Kho Git thử"
        fixture.mkdir()
        repo = create_repo(fixture, env)
        if not canonical_dir(repo):
            return "RUNBOX_SETUP_REPO_UNCONFIRMED"
        base = _git(repo, env, "rev-parse", "HEAD")
        key = str(repo).lower() if os.name == "nt" else str(repo)
        data = profile / "dreaming-slp-runtime-v1"
        bound = data / ("runbox-" + sha256(key.encode("utf-8")).hexdigest())
        try:
            bound.lstat()
            return "RUNBOX_SETUP_ALREADY_BOUND"
        except FileNotFoundError:
            pass

        phase = "SAVE"
        if prepare() is not True:
            return "RUNBOX_SETUP_WINDOW_UNCONFIRMED"
        image = temp / "private-runbox-save.png"
        # The worker restart need not remount an already open panel. Re-run
        # its normal refresh in this capture before using the dependent field.
        actions = [
            {"press": {"text": "Tải lại"}},
            {"type": {"label": "Đường dẫn kho Git cho Runbox"}, "text": str(repo)},
            {"press": {"text": "Dùng kho Git này"}},
        ]
        reply = capture(image, actions)
        issue = shot_issue(reply, image, len(actions))
        if issue == "ACTION_3_CONTROL_DISABLED" and pending_before_save(reply,image):
            # Only Refresh and the local draft edit ran. After the pending
            # reads settle, recheck that no save changed the fresh fixture
            # before making the first actual save attempt. Never repeat it.
            ready = temp/"private-runbox-before-save-readback.png"
            if not _panel_result(capture(ready,None),ready):
                return "RUNBOX_SETUP_SAVE_READINESS_UNCONFIRMED"
            if (plugin_data(profile,"settings.json") != settings or runs_at(profile)
                    or os.path.lexists(bound) or _git(repo,env,"rev-parse","HEAD") != base
                    or _git(repo,env,"status","--porcelain")):
                return "RUNBOX_SETUP_SAVE_BASELINE_CHANGED"
            if prepare() is not True:
                return "RUNBOX_SETUP_SAVE_READINESS_WINDOW_UNCONFIRMED"
            image = temp/"private-runbox-save-after-readiness.png"
            issue = shot_issue(capture(image,actions),image,len(actions))
        if issue == "REQUESTS_PENDING":
            readback_image = temp / "private-runbox-save-readback.png"
            if not _panel_result(capture(readback_image, None), readback_image):
                return "RUNBOX_SETUP_SAVE_REQUESTS_PENDING"
        elif issue:
            return "RUNBOX_SETUP_SAVE_" + issue
        expected = {**settings, "runboxRepository": str(repo)}
        if plugin_data(profile, "settings.json") != expected:
            return "RUNBOX_SETUP_SETTINGS_READBACK_MISMATCH"

        phase = "RESTART"
        dto = _ok(_rpc(cli, env, "plugin", "restart", KEY))
        plugin = dto.get("plugin") or {}
        if (dto.get("pluginKey") != KEY or plugin.get("pluginKey") != KEY
                or plugin.get("isDev") is not False or plugin.get("hasWorker") is not True):
            return "RUNBOX_SETUP_RESTART_UNCONFIRMED"
        if prepare() is not True:
            return "RUNBOX_SETUP_RESTART_WINDOW_UNCONFIRMED"
        # An action-free capture can show the existing panel without
        # calling the replacement worker. Refresh sends a read-only request.
        image = temp / "private-runbox-restart.png"
        issue = shot_issue(capture(image, [{"press": {"text": "Tải lại"}}]), image, 1)
        if issue == "REQUESTS_PENDING":
            readback_image = temp / "private-runbox-restart-readback.png"
            if not _panel_result(capture(readback_image, None), readback_image):
                return "RUNBOX_SETUP_RESTART_REQUESTS_PENDING"
        elif issue:
            return "RUNBOX_SETUP_RESTART_" + issue

        phase = "BINDING"
        if not canonical_dir(data):
            return "RUNBOX_SETUP_RUNTIME_DIRECTORY_UNCONFIRMED"
        try:
            canonical_bound = canonical_dir(bound)
        except FileNotFoundError:
            return "RUNBOX_SETUP_BINDING_ABSENT_AFTER_REFRESH"
        if not canonical_bound or any(bound.iterdir()):
            return "RUNBOX_SETUP_BINDING_UNCONFIRMED"
        if runs_at(profile) or plugin_data(profile, "settings.json") != expected:
            return "RUNBOX_SETUP_PROFILE_CHANGED"
        if _git(repo, env, "rev-parse", "HEAD") != base or _git(repo, env, "status", "--porcelain"):
            return "RUNBOX_SETUP_FIXTURE_GIT_CHANGED"
        return PASS if after_binding is None else after_binding(repo, bound, temp, env, prepare=prepare, capture=capture)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error, subprocess.SubprocessError):
        return "RUNBOX_SETUP_" + phase + "_FAILED"
