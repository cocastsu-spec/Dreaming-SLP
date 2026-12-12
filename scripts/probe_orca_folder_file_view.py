"""Check actual scoped File Changes rendered by a normally installed Orca panel."""
from base64 import b64decode
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox, RunboxError
from dreaming_slp.store import Principal, Rejected, Store

from .probe_orca_desktop_panel import _panel_result
from .probe_orca_folder_task import plugin_data, runs_at, selection_readback
from .probe_orca_panel_task import shot_issue
from .probe_orca_run_snapshot import _owner_snapshot
from .probe_orca_worktree_changes import SHARED, _commit, _git, _task

PASS = "CI_NORMAL_PLUGIN_RENDERED_TWO_RUN_FILE_CHANGES"
TREE_PASS = "CI_NORMAL_PLUGIN_ACCESSIBILITY_TREE_TWO_RUN_FILE_CHANGES"
TREE_ONLY = "UIA_TREE_ONLY"
REOPEN_READY = "CI_NORMAL_PLUGIN_FILE_VIEW_READY_FOR_REOPEN"
A_READY = "CI_NORMAL_PLUGIN_FILE_VIEW_A_SELECTED"
B_COMMIT_READY = "CI_NORMAL_PLUGIN_FILE_VIEW_B_SELECTED_AFTER_A_COMMIT"
OBJECTIVES = ("ALPHAMEMO", "BRAVOTASK")
MARKERS = ("ALPHAFILE", "BRAVOFILE")
COMMON = "SHAREDFILE"


def pixel_result(text, target, *, committed=False, run=None, neighbor_run=None, selection_bound=False):
    """Return only bounded classifications, never actual recognized text."""
    if target not in (0, 1) or type(text) is not str or len(text) > 16000:
        return "OCR_OUTPUT_UNVERIFIED"
    lines = text.upper().splitlines()
    if len(lines) > 36:
        return "OCR_OUTPUT_UNVERIFIED"
    if any(re.search(rf"\b{MARKERS[1-target]}\b", line) for line in lines):
        return "NEIGHBOR_MARKER_VISIBLE"
    if run is not None:
        if not all(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", value)
                   for value in (run, neighbor_run)) or run == neighbor_run:
            return "RUN_SCOPE_UNCONFIRMED"
        normalized = re.sub(r"\s*-\s*", "-", " ".join(lines))
        task = r"\bTASK SAME-TASK\s*[^\w]*\s*L.N GIAO 1\b"
        if selection_bound:
            # The persisted selection is independently checked immediately before and
            # after the live observation. Do not claim that OCR read its exact UUID.
            visible_ids = re.findall(
                r"\bRUN ([A-F0-9]{8}(?:-[A-F0-9]{4}){3}-[A-F0-9]{12})\s*[^\w]*\s*TASK\b",
                normalized)
            if any(value != run.upper() for value in visible_ids):
                return "CONFLICTING_RUN_SCOPE"
            if len(re.findall(task, normalized)) != 1:
                return "TASK_ATTEMPT_UNCONFIRMED"
        elif not re.search(rf"\bRUN {re.escape(run.upper())}\s*[^\w]*\s*{task}", normalized) or re.search(
                rf"\bRUN {re.escape(neighbor_run.upper())}\s*[^\w]*\s*TASK\b", normalized):
            return "RUN_SCOPE_UNCONFIRMED"
    elif not any(re.search(rf"\b{OBJECTIVES[target]}\b", line) for line in lines):
        if not lines:
            return "NO_FIXTURE_TOKENS"
        if any(re.search(r"\bFILE\s+CHANGES\b", line) for line in lines):
            return "RUN_HEADING_UNVERIFIED_LIST_SEEN"
        if any(re.search(r"\bDREAMING\b", line) for line in lines):
            return "RUN_HEADING_UNVERIFIED_SHELL_SEEN"
        return "RUN_HEADING_UNVERIFIED"
    if not any(re.search(r"\bFILE\s+CHANGES\b", line) for line in lines):
        return "LIST_HEADING_UNVERIFIED"
    own = rf"\b{MARKERS[target]}\s*\.\s*MD\b"
    common = rf"\b{COMMON}\s*\.\s*MD\b"
    count = r"\bCOMMIT\s*:?\s*2\b[^0-9]*\bCOMMIT\s*:?\s*0\b" if committed else (
        r"\bCOMMIT\s*:?\s*0\b[^0-9]*\bCOMMIT\s*:?\s*2\b")
    rows = [i for i, line in enumerate(lines) if re.search(own, line)]
    shared = [i for i, line in enumerate(lines) if re.search(common, line)]
    totals = [i for i, line in enumerate(lines) if re.search(count, line)]
    if len(totals) != 1:
        return "COUNTS_UNVERIFIED"
    if len(rows) != 1 or len(shared) != 1 or rows[0] == shared[0] or totals[0] >= min(rows[0], shared[0]):
        return "ROWS_UNVERIFIED"
    return None


def pixel_matches(text, target, *, committed=False):
    return pixel_result(text, target, committed=committed) is None


_OCR_EXIT_REASONS = {
    3:"OCR_LANGUAGE_UNAVAILABLE", 4:"OCR_IMAGE_TOO_LARGE", 5:"OCR_OUTPUT_UNVERIFIED",
    10:"OCR_FILE_OPEN_TIMED_OUT", 11:"OCR_STREAM_OPEN_TIMED_OUT", 12:"OCR_DECODER_TIMED_OUT",
    13:"OCR_BITMAP_TIMED_OUT", 14:"OCR_RECOGNITION_TIMED_OUT",
}
OCR_FAILURES = frozenset(_OCR_EXIT_REASONS.values()) | {
    "PIXEL_READER_NOT_AVAILABLE", "OCR_PROCESS_TIMED_OUT", "OCR_PROCESS_START_FAILED", "OCR_FAILED",
}


def _pixels(image, env, *, mode="Files"):
    system = Path(env.get("SystemRoot", ""))
    exe = system / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).resolve().with_name("probe_orca_file_pixels.ps1")
    if mode not in ("Files","Quota") or not system.is_absolute() or not exe.is_file():
        return "PIXEL_READER_NOT_AVAILABLE", None
    try:
        args = [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", script, str(image)]
        if mode == "Quota":
            args.append("Quota")
        # Five WinRT waits can take five seconds each. Reserve a separate
        # startup/teardown margin on shared runners, still with one process.
        result = subprocess.run(args,
                                env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=45, check=False)
    except subprocess.TimeoutExpired:
        return "OCR_PROCESS_TIMED_OUT", None
    except OSError:
        return "OCR_PROCESS_START_FAILED", None
    if result.returncode != 0:
        return _OCR_EXIT_REASONS.get(result.returncode, "OCR_FAILED"), None
    if len(result.stdout) > 16000 or not result.stdout.isascii():
        return "OCR_OUTPUT_UNVERIFIED", None
    return None, result.stdout.decode("ascii")


def seed_file_view(repo, root, temp, env, *, prepare, capture, handoff, bind_activity_fixture=False, retention_fixture=False):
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
        if retention_fixture:
            if bind_activity_fixture:
                return "RETENTION_PROFILE_UNCONFIRMED"
            from .probe_orca_folder_retention import (ARTIFACT, ARTIFACTS, HANDLES, seed_dirty_checkout,
                                                       seed_recovery_base)
            seed_recovery_base(repo,env)
        else:
            shared_path = "tệp chung " + COMMON + ".md"
            _git(repo, env, "mv", "--", SHARED, shared_path)
            _commit(repo, env)
        base = _git(repo, env, "rev-parse", "HEAD").decode().strip()
        box = Runbox(repo, root)
        paths, seeded = [], []
        for i, run in enumerate(runs):
            handle = HANDLES[i] if retention_fixture else "pixels-" + str(i)
            path = box.allocate(handle, base)
            if retention_fixture:
                (path.parent/"data"/ARTIFACT).write_bytes(ARTIFACTS[i])
                if i == 0:
                    seed_dirty_checkout(path)
            else:
                (path / shared_path).write_bytes(f"fixture-{i}\n".encode())
                (path / ("dấu riêng " + MARKERS[i] + ".md")).write_bytes(b"fixture\n")
            kernel = Kernel(Store(data / "dreaming-slp.sqlite", initialize=False))
            _task(kernel, run, handle)
            if bind_activity_fixture:
                # Mark a synthetic assignment in progress. This fixture never
                # starts a provider process or configures an observer.
                actor = Principal("fixture-worker", frozenset({"ConfirmNativeBinding@run/"+run}))
                kernel.command(actor, run, "ConfirmNativeBinding", {
                    "version":3, "generation":1, "key":"fixture-peer-binding",
                    "payload":{"taskId":"same-task","peer":"peer-"+run,"worktree":handle,
                               "provider":"fixture","thread":"fixture-thread-"+str(i),"attempt":1},
                })
            current = _owner_snapshot(directory, data, env, run, python=python)
            if (current["storeInstance"] != baseline[i]["storeInstance"]
                    or current["sequence"] != (4 if bind_activity_fixture else 3) or current["generation"] != 1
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
    try:
        reply = capture(path, actions)
    except subprocess.TimeoutExpired:
        return "CAPTURE_TIMED_OUT", None
    except OSError:
        return "CAPTURE_START_FAILED", None
    issue = shot_issue(reply, path, len(actions))
    return issue, path


def press(text):
    return {"press": {"text": text}}


def selected(profile, runs, seeded, target):
    saved = plugin_data(profile, "storage.json")
    return (saved is not None and saved.get("portable.runs.v1") == runs
            and saved.get("portable.run-create.v1") is None
            and saved.get("portable.last-open-run.v1") ==
                {"run": runs[target], "storeInstance": seeded[target]["storeInstance"]})


def calibrate_file_ocr(temp, env, *, pixels=None):
    path = temp / "private-file-view-ocr-calibration.png"
    try:
        source = Path(__file__).with_name("orca-ocr-fixture.b64")
        content = b64decode(b"".join(source.read_bytes().split()), validate=True)
        if not content.startswith(b"\x89PNG\r\n\x1a\n") or not 100 <= len(content) <= 32768:
            return "OCR_CALIBRATION_FIXTURE_UNVERIFIED"
        with path.open("xb") as handle:
            handle.write(content)
    except (OSError, ValueError):
        return "OCR_CALIBRATION_FIXTURE_UNVERIFIED"
    issue, text = (pixels or _pixels)(path, env)
    if issue:
        return "OCR_CALIBRATION_" + issue
    if issue := pixel_result(text, 1):
        return "OCR_CALIBRATION_" + issue
    if pixel_matches(text, 0):
        return "OCR_CALIBRATION_SWAPPED_CONTROL_UNVERIFIED"
    return None


def inspect_reopened_file_view(temp, env, *, prepare, capture, handoff, stage, pixels=_pixels,
                               calibrate=calibrate_file_ocr, accessible=None, before_read=None):
    phase = "REOPEN"
    try:
        profile = temp / "primary" / "profile"
        data = profile / "dreaming-slp-runtime-v1"
        directory = temp / "folder-install-plugin"
        python = Path(sys.executable).resolve(strict=True)
        repo, root, runs, paths = (handoff[key] for key in ("repo", "root", "runs", "paths"))
        base, seeded, statuses, heads = (handoff[key] for key in ("base", "seeded", "statuses", "heads"))
        if stage not in ("b", "a", "b-after"):
            return "FILE_VIEW_REOPEN_STAGE_UNCONFIRMED"
        target = 0 if stage == "a" else 1
        other = 1 - target
        expected_statuses = [b"", statuses[1]] if stage == "b-after" else statuses
        expected_heads = [handoff["committed_head"], heads[1]] if stage == "b-after" else heads
        if (env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile
                or repo != temp / "Kho Git thử" / "repo" or repo.resolve(strict=True) != repo
                or root.parent != data or root.resolve(strict=True) != root
                or sorted(runs_at(profile, cap=3)) != sorted(runs)
                or not selected(profile, runs, seeded, target)):
            return "FILE_VIEW_REOPEN_SCOPE_UNCONFIRMED"
        box = Runbox(repo, root)
        if (paths != [root / ("pixels-" + str(i)) / "work" for i in range(2)]
                or any(box.changes("pixels-" + str(i), maximum_paths=2)["base"] != base for i in range(2))
                or _git(repo, env, "status", "--porcelain")
                or _git(repo, env, "rev-parse", "HEAD").decode().strip() != base
                or [_owner_snapshot(directory, data, env, run, python=python) for run in runs] != seeded
                or not all(statuses) or [_git(path, env, "status", "--porcelain") for path in paths] != expected_statuses
                or [_git(path, env, "rev-parse", "HEAD") for path in paths] != expected_heads):
            return "FILE_VIEW_REOPEN_FIXTURE_CHANGED"
        warmup = temp / ("private-file-view-reopen-" + stage + ".png")
        if prepare() is not True or not _panel_result(capture(warmup, None), warmup):
            return "FILE_VIEW_REOPEN_PANEL_NOT_READY"
        phase = "PREFLIGHT"
        if before_read is not None:
            issue = before_read(target, runs[target], runs[other], False)
            if issue:
                return "FILE_VIEW_" + issue
            if not selected(profile, runs, seeded, target):
                return "FILE_VIEW_PREFLIGHT_SELECTION_CHANGED"
        phase = "CALIBRATION"
        calibration_issue = calibrate(temp, env) if stage == "b" and accessible is None else None

        phase = "LIVE_CAPTURE"

        def read_view(name, committed):
            label = name.upper().replace("-", "_")
            if accessible is not None:
                if not selected(profile, runs, seeded, target):
                    return "FILE_VIEW_" + label + "_SELECTION_CHANGED"
                issue = accessible(target, runs[target], runs[other], committed)
                if not selected(profile, runs, seeded, target):
                    return "FILE_VIEW_" + label + "_SELECTION_CHANGED"
                if issue == TREE_ONLY:
                    handoff["accessibility_tree_only"] = True
                    return None
                return "FILE_VIEW_" + label + "_" + issue if issue else None
            issue, image = take(temp, prepare, capture, name, [press("Xem file thay đổi")])
            if issue:
                return "FILE_VIEW_" + label + "_" + issue
            issue, text = pixels(image, env)
            if issue:
                return "FILE_VIEW_" + label + "_" + issue
            if issue := pixel_result(text, target, committed=committed):
                return "FILE_VIEW_" + label + "_" + issue
            if pixel_matches(text, other, committed=committed):
                return "FILE_VIEW_" + label + "_SWAPPED_CONTROL_UNVERIFIED"
            return None
        read_issue = read_view(stage, False)
        if calibration_issue:
            # A calibration failure is never a pass. One real capture gives
            # separate evidence without changing Run selection or commit state.
            return "FILE_VIEW_" + calibration_issue + "__" + (
                read_issue.removeprefix("FILE_VIEW_") if read_issue else "LIVE_READ_MATCHED")
        if read_issue:
            return read_issue
        if stage == "a":
            _commit(paths[0], env)
            head = _git(paths[0], env, "rev-parse", "HEAD")
            if head == heads[0] or _git(paths[0], env, "status", "--porcelain"):
                return "FILE_VIEW_A_COMMIT_UNCONFIRMED"
            handoff["committed_head"] = head
            if issue := read_view("a-after", True):
                return issue
        if stage != "b-after":
            phase = "SWITCH"
            issue, _ = take(temp, prepare, capture, "select-" + str(other), [press(runs[other])])
            if issue not in {None, "REQUESTS_PENDING"}:
                return "FILE_VIEW_SWITCH_" + issue
            if issue == "REQUESTS_PENDING":
                image = temp / ("private-file-view-selection-settled-" + stage + ".png")
                if not _panel_result(capture(image, None), image):
                    return "FILE_VIEW_SWITCH_REQUESTS_PENDING"
            if not selected(profile, runs, seeded, other):
                return "FILE_VIEW_SWITCH_PREFERENCE_UNCONFIRMED"
            return A_READY if stage == "b" else B_COMMIT_READY
        if (_git(repo, env, "status", "--porcelain") or _git(repo, env, "rev-parse", "HEAD").decode().strip() != base
                or _git(paths[0], env, "status", "--porcelain")
                or _git(paths[1], env, "status", "--porcelain") != statuses[1]
                or _git(paths[1], env, "rev-parse", "HEAD") != heads[1]):
            return "FILE_VIEW_GIT_CROSSED_SCOPE"
        return TREE_PASS if handoff.get("accessibility_tree_only") is True else PASS
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RunboxError, Rejected, sqlite3.Error, subprocess.SubprocessError):
        return "FILE_VIEW_" + phase + "_FAILED"
