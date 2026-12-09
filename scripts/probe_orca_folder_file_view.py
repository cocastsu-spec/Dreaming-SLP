"""Check actual scoped File Changes rendered by a normally installed Orca panel."""
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox, RunboxError
from dreaming_slp.store import Rejected, Store

from .probe_orca_desktop_panel import _panel_result
from .probe_orca_folder_task import runs_at, selection_readback
from .probe_orca_panel_task import shot_issue
from .probe_orca_run_snapshot import _owner_snapshot
from .probe_orca_worktree_changes import SHARED, _commit, _git, _task

PASS = "CI_NORMAL_PLUGIN_RENDERED_TWO_RUN_FILE_CHANGES"
REOPEN_READY = "CI_NORMAL_PLUGIN_FILE_VIEW_READY_FOR_REOPEN"
OBJECTIVES = ("ALPHAMEMO", "BRAVOTASK")
MARKERS = ("ALPHAFILE", "BRAVOFILE")
COMMON = "SHAREDFILE"


def pixel_matches(text, target, *, committed=False):
    if target not in (0, 1) or type(text) is not str or len(text) > 16000:
        return False
    lines = text.upper().splitlines()
    # The neighbor can have a button/control drawn. Markers are exclusive to rows.
    if len(lines) > 36 or not any(re.search(rf"\b{OBJECTIVES[target]}\b", line) for line in lines):
        return False
    own = rf"\b{MARKERS[target]}\s*\.\s*MD\b"
    common = rf"\b{COMMON}\s*\.\s*MD\b"
    count = r"\bCOMMIT\s*:?\s*2\b[^0-9]*\bCOMMIT\s*:?\s*0\b" if committed else (
        r"\bCOMMIT\s*:?\s*0\b[^0-9]*\bCOMMIT\s*:?\s*2\b")
    rows = [i for i, line in enumerate(lines) if re.search(own, line)]
    shared = [i for i, line in enumerate(lines) if re.search(common, line)]
    totals = [i for i, line in enumerate(lines) if re.search(count, line)]
    return (len(rows) == len(shared) == len(totals) == 1 and rows[0] != shared[0]
            and totals[0] < min(rows[0], shared[0])
            and not any(re.search(rf"\b{MARKERS[1-target]}\b", line) for line in lines))


def _pixels(image, env):
    system = Path(env.get("SystemRoot", ""))
    exe = system / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).resolve().with_name("probe_orca_file_pixels.ps1")
    if not system.is_absolute() or not exe.is_file():
        return "PIXEL_READER_NOT_AVAILABLE", None
    result = subprocess.run([exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", script, str(image)],
                            env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=27, check=False)
    if result.returncode != 0:
        return {3:"OCR_LANGUAGE_UNAVAILABLE",4:"OCR_IMAGE_TOO_LARGE"}.get(result.returncode, "OCR_FAILED"), None
    if len(result.stdout) > 16000 or not result.stdout.isascii():
        return "OCR_OUTPUT_UNVERIFIED", None
    return None, result.stdout.decode("ascii")


def seed_file_view(repo, root, temp, env, *, prepare, capture, handoff):
    phase = "BASE"
    try:
        profile = temp / "primary" / "profile"
        data = profile / "dreaming-slp-runtime-v1"
        directory = temp / "folder-install-plugin"
        python = Path(sys.executable).resolve(strict=True)
        if (env.get("ORCA_USER_DATA_PATH") != str(profile) or root.parent != data
                or root.resolve(strict=True) != root or repo.resolve(strict=True) != repo
                or repo != temp / "Kho Git thử" / "repo" or any(root.iterdir())
                or runs_at(profile) or _git(repo, env, "status", "--porcelain")):
            return "FILE_VIEW_FIXTURE_UNCONFIRMED"
        phase = "CREATE"
        runs, baseline = [], []
        for i, goal in enumerate(OBJECTIVES):
            issue, _ = take(temp, prepare, capture, "create-" + str(i), [
                {"type": {"label": "Mục tiêu Run"}, "text": goal}, press("Tạo mục tiêu"),
            ])
            # No command is replayed. Require durable success even if a capture was pending.
            if issue not in {None, "REQUESTS_PENDING"}:
                return "FILE_VIEW_CREATE_" + issue
            if issue == "REQUESTS_PENDING":
                image = temp / ("private-file-view-created-" + str(i) + ".png")
                if not _panel_result(capture(image, None), image):
                    return "FILE_VIEW_CREATE_REQUESTS_PENDING"
            indexed = runs_at(profile, cap=3)
            new = [row for row in indexed if row not in runs]
            if len(indexed) != i + 1 or len(new) != 1 or set(runs) - set(indexed):
                return "FILE_VIEW_RUNS_UNCONFIRMED"
            runs += new
            snap = _owner_snapshot(directory, data, env, new[0], python=python)
            if (snap["sequence"] != 1 or snap["generation"] != 1 or snap["state"].get("objective") != goal
                    or snap["state"].get("lead") != "lead-" + new[0] or snap["state"].get("tasks") != {}
                    or snap["state"].get("taskRequests") != {} or snap["state"].get("stopped") is not False
                    or snap["state"].get("completed") is not False
                    or selection_readback(profile, new[0], snap["storeInstance"], neighbor=runs[0] if i else None)
                    != "RUN_PREFERENCE_MATCHED"):
                return "FILE_VIEW_RUN_BASELINE_UNCONFIRMED"
            baseline.append(snap)
        if baseline[0]["storeInstance"] != baseline[1]["storeInstance"]:
            return "FILE_VIEW_STORE_CHANGED"

        phase = "SEED"
        shared_path = "tệp chung " + COMMON + ".md"
        _git(repo, env, "mv", "--", SHARED, shared_path)
        _commit(repo, env)
        base = _git(repo, env, "rev-parse", "HEAD").decode().strip()
        box = Runbox(repo, root)
        paths, seeded = [], []
        for i, run in enumerate(runs):
            handle = "pixels-" + str(i)
            path = box.allocate(handle, base)
            (path / shared_path).write_bytes(f"fixture-{i}\n".encode())
            (path / ("dấu riêng " + MARKERS[i] + ".md")).write_bytes(b"fixture\n")
            _task(Kernel(Store(data / "dreaming-slp.sqlite", initialize=False)), run, handle)
            current = _owner_snapshot(directory, data, env, run, python=python)
            if (current["storeInstance"] != baseline[i]["storeInstance"]
                    or current["sequence"] != 3 or current["generation"] != 1
                    or current["state"].get("objective") != OBJECTIVES[i]
                    or set(current["state"].get("tasks", {})) != {"same-task"}):
                return "FILE_VIEW_TASK_BINDING_UNCONFIRMED"
            paths.append(path)
            seeded.append(current)

        handoff.update(repo=repo, root=root, runs=runs, seeded=seeded, paths=paths, base=base,
                       statuses=[_git(path, env, "status", "--porcelain") for path in paths],
                       heads=[_git(path, env, "rev-parse", "HEAD") for path in paths])
        return REOPEN_READY
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RunboxError, Rejected, sqlite3.Error, subprocess.SubprocessError):
        return "FILE_VIEW_" + phase + "_FAILED"


def take(temp, prepare, capture, name, actions):
    if prepare() is not True:
        return "WINDOW_UNCONFIRMED", None
    path = temp / ("private-file-view-" + name + ".png")
    issue = shot_issue(capture(path, actions), path, len(actions))
    return issue, path


def press(text):
    return {"press": {"text": text}}


def inspect_reopened_file_view(temp, env, *, prepare, capture, handoff, pixels=_pixels):
    phase = "REOPEN"
    try:
        profile = temp / "primary" / "profile"
        data = profile / "dreaming-slp-runtime-v1"
        directory = temp / "folder-install-plugin"
        python = Path(sys.executable).resolve(strict=True)
        repo, root, runs, paths = (handoff[key] for key in ("repo", "root", "runs", "paths"))
        base, seeded, statuses, heads = (handoff[key] for key in ("base", "seeded", "statuses", "heads"))
        if (env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile
                or repo != temp / "Kho Git thử" / "repo" or repo.resolve(strict=True) != repo
                or root.parent != data or root.resolve(strict=True) != root
                or sorted(runs_at(profile, cap=3)) != sorted(runs)
                or selection_readback(profile, runs[1], seeded[1]["storeInstance"], neighbor=runs[0])
                != "RUN_PREFERENCE_MATCHED"):
            return "FILE_VIEW_REOPEN_SCOPE_UNCONFIRMED"
        box = Runbox(repo, root)
        if (paths != [root / ("pixels-" + str(i)) / "work" for i in range(2)]
                or any(box.changes("pixels-" + str(i), maximum_paths=2)["base"] != base for i in range(2))
                or _git(repo, env, "status", "--porcelain")
                or _git(repo, env, "rev-parse", "HEAD").decode().strip() != base
                or [_owner_snapshot(directory, data, env, run, python=python) for run in runs] != seeded
                or not all(statuses) or [_git(path, env, "status", "--porcelain") for path in paths] != statuses
                or [_git(path, env, "rev-parse", "HEAD") for path in paths] != heads):
            return "FILE_VIEW_REOPEN_FIXTURE_CHANGED"
        warmup = temp / "private-file-view-reopen.png"
        if prepare() is not True or not _panel_result(capture(warmup, None), warmup):
            return "FILE_VIEW_REOPEN_PANEL_NOT_READY"
        phase = "PIXELS"
        # Each shot restores panel atoms; explicit navigation is repeated inside the shot.
        a, b = [press(run) for run in runs]
        reads = press("Xem file thay đổi")
        tests = [
            ("a", 0, [a, reads], False),
            ("b", 1, [a, reads, b, reads], False),
            ("return", 0, [a, reads, b, reads, a, reads], False),
            ("b-after", 1, [a, b, reads], False),
            ("a-after", 0, [a, reads], True),
        ]
        for index, (name, target, actions, committed) in enumerate(tests):
            if index == 3:
                _commit(paths[0], env)
            issue, image = take(temp, prepare, capture, name, actions)
            if issue:
                return "FILE_VIEW_" + name.upper() + "_" + issue
            issue, text = pixels(image, env)
            if issue:
                return "FILE_VIEW_" + issue
            if not pixel_matches(text, target, committed=committed) or pixel_matches(text, 1-target, committed=committed):
                return "FILE_VIEW_" + name.upper() + "_ROWS_UNVERIFIED"
        if (_git(repo, env, "status", "--porcelain") or _git(repo, env, "rev-parse", "HEAD").decode().strip() != base
                or _git(paths[0], env, "status", "--porcelain")
                or _git(paths[1], env, "status", "--porcelain") != statuses[1]
                or _git(paths[1], env, "rev-parse", "HEAD") != heads[1]):
            return "FILE_VIEW_GIT_CROSSED_SCOPE"
        return PASS
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RunboxError, Rejected, sqlite3.Error, subprocess.SubprocessError):
        return "FILE_VIEW_" + phase + "_FAILED"
