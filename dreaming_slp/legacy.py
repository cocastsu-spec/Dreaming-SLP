"""Read-only preflight for a copied SLP-Orca 1.3.0 workspace.

Schemas observed in the reference package: native tasks 1 (migration input) or
2, paired with native run-state 1. The bundled Paseo examples use a different
camelCase sample format and are intentionally not accepted as native state.
Only the two canonical JSON files are read; companion artifacts are stat-only.
No state is imported, migrated, repaired, locked, or written by this inspector.
"""
from __future__ import annotations

from collections import Counter, deque
from hashlib import sha256
import json
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat

from .file_identity import same_path_and_handle
from .store import Rejected


_MAX_FILE = 8 * 1024 * 1024
_MAX_TASKS = 10_000
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_TASKS = "tasks.json"
_RUN = "run-state.json"
_LIST_FIELDS = ("dependencies", "scope", "evidence", "handbacks", "events")
_LAUNCH = frozenset(("idle", "pending", "unknown", "confirmed", "failed"))

# Historical wire states, not the current Dreaming-SLP transition model.
_EDGES = {
    "READY": ("ASSIGNED", "BLOCKED", "CANCELED"),
    "QUEUED": ("ASSIGNED", "BLOCKED", "CANCELED"),
    "ASSIGNED": ("RUNNING", "IN_PROGRESS", "BLOCKED", "CANCELED"),
    "RUNNING": ("REPORTED", "SELF_VERIFIED", "IN_PROGRESS", "BLOCKED", "CANCELED"),
    "IN_PROGRESS": ("SELF_VERIFIED", "BLOCKED", "CANCELED"),
    "REPORTED": ("VERIFYING", "REWORK", "BLOCKED"),
    "VERIFYING": ("ACCEPTED", "REWORK", "BLOCKED"),
    "SELF_VERIFIED": ("READY_FOR_REVIEW", "INTEGRATING", "BLOCKED"),
    "READY_FOR_REVIEW": ("UNDER_REVIEW", "INTEGRATING", "BLOCKED"),
    "UNDER_REVIEW": ("REVIEW_PASSED", "CHANGES_REQUESTED", "BLOCKED"),
    "REVIEW_PASSED": ("INTEGRATING",),
    "INTEGRATING": ("ACCEPTED", "CHANGES_REQUESTED", "BLOCKED"),
    "CHANGES_REQUESTED": ("IN_PROGRESS",),
    "REWORK": ("RUNNING", "IN_PROGRESS"),
    "BLOCKED": ("READY", "CANCELED"),
    "ACCEPTED": (),
    "CANCELED": (),
}


def _reject(code):
    # No filesystem paths, identifying metadata, scalar values or excerpts.
    raise Rejected(code)


def _is_reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _metadata(path, *, directory=False, missing="LEGACY_MISSING_STATE"):
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        _reject(missing)
    except (OSError, ValueError):
        _reject("LEGACY_STATE_UNAVAILABLE")
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if _is_reparse(info) or not check(info.st_mode) or (not directory and info.st_nlink != 1):
        _reject("LEGACY_UNSAFE_PATH")
    return info


def _read(root, name, before, state_fd=None):
    """Check type and identity at open, before/after bounded read and in the caller."""
    if before.st_size > _MAX_FILE:
        _reject("LEGACY_STATE_TOO_LARGE")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(name if state_fd is not None else root / name, flags, dir_fd=state_fd)
        with os.fdopen(fd, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if (_is_reparse(opened) or not stat.S_ISREG(opened.st_mode)
                    or opened.st_nlink != 1 or not same_path_and_handle(before, opened)):
                _reject("LEGACY_STATE_CHANGED")
            payload = stream.read(_MAX_FILE + 1)
            if _identity(os.fstat(stream.fileno())) != _identity(opened):
                _reject("LEGACY_STATE_CHANGED")
    except (OSError, ValueError):
        _reject("LEGACY_STATE_UNAVAILABLE")
    if len(payload) > _MAX_FILE:
        _reject("LEGACY_STATE_TOO_LARGE")
    if len(payload) != before.st_size:
        _reject("LEGACY_STATE_CHANGED")
    return payload


def _pairs(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            _reject("LEGACY_INVALID_JSON")
        data[key] = value
    return data


def _number(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        _reject("LEGACY_INVALID_JSON")
    return parsed


def _document(payload):
    try:
        data = json.loads(payload.decode("utf-8"), object_pairs_hook=_pairs,
                          parse_constant=lambda _: _reject("LEGACY_INVALID_JSON"), parse_float=_number)
    except (ValueError, RecursionError):
        _reject("LEGACY_INVALID_JSON")
    if not isinstance(data, dict):
        _reject("LEGACY_INVALID_SHAPE")
    return data


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip()) and "\x00" not in value


def _identifier(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _row_history(value):
    return isinstance(value, list) and all(isinstance(record, dict) and record for record in value)


def _tagged_history(value):
    return _row_history(value) and all(_nonempty(record.get("type")) and _nonempty(record.get("recorded_at"))
                                       for record in value)


def _path_parts(value):
    if not _nonempty(value) or len(value) > 2048:
        _reject("LEGACY_INVALID_ARTIFACT_REFERENCE")
    portable = value.replace("\\", "/")
    parts = portable.split("/")
    win = PureWindowsPath(value)
    if (PurePosixPath(portable).is_absolute() or win.drive or win.root or
            any(segment in {"", ".", ".."} or ":" in segment or segment.endswith((".", " "))
                for segment in parts)):
        _reject("LEGACY_INVALID_ARTIFACT_REFERENCE")
    # Never even stat the conventional credential stores or hidden state inputs.
    private = {".aws", ".codex", ".github", ".git", ".ssh", "secrets", "credentials", "auth.json", ".env"}
    if any(segment.lower() in private or segment.lower().startswith(".env.") for segment in parts):
        _reject("LEGACY_INVALID_ARTIFACT_REFERENCE")
    return tuple(parts)


def _artifact(workspace, parts):
    path = workspace
    for i, component in enumerate(parts):
        path /= component
        _metadata(path, directory=i < len(parts) - 1, missing="LEGACY_MISSING_ARTIFACT")


def _task_history(task, status, events):
    state = None
    counts = Counter()
    for event in events:
        event_type = event["type"]
        if event_type not in {"transition", "rework_requested"}:
            continue
        previous, target = event.get("from"), event.get("to")
        if (not isinstance(previous, str) or not isinstance(target, str) or previous not in _EDGES
                or target not in _EDGES[previous] or event.get("actor") != "Lead"
                or (state is None and previous not in {"READY", "QUEUED"})
                or (state is not None and previous != state)):
            _reject("LEGACY_INCOMPLETE_HISTORY")
        if event_type == "rework_requested":
            if previous not in {"CHANGES_REQUESTED", "REWORK"} or target != "IN_PROGRESS":
                _reject("LEGACY_INCOMPLETE_HISTORY")
            counts["reworks"] += 1
            if event.get("rework_count") != counts["reworks"]:
                _reject("LEGACY_INCOMPLETE_HISTORY")
        state = target
        counts["transitions"] += 1
    if ((state is None and status not in {"READY", "QUEUED"}) or (state is not None and state != status)
            or counts["reworks"] != task.get("rework_count", 0)):
        _reject("LEGACY_INCOMPLETE_HISTORY")
    return counts["transitions"]


def _task_data(state, run):
    version = state.get("schema_version")
    if "schemaVersion" in state or "schemaVersion" in run:
        _reject("LEGACY_UNSUPPORTED_EXAMPLE_SCHEMA")
    if type(version) is not int or version not in {1, 2} or type(run.get("schema_version")) is not int or run["schema_version"] != 1:
        _reject("LEGACY_UNSUPPORTED_SCHEMA")
    if not _identifier(state.get("project_id")) or state["project_id"] != run.get("project_id"):
        _reject("LEGACY_PROJECT_MISMATCH")
    if not all(_nonempty(state.get(key)) for key in ("project_root", "updated_at")) or not _nonempty(run.get("objective")):
        _reject("LEGACY_INVALID_SHAPE")
    if any(key not in run or not (run[key] is None or isinstance(run[key], dict))
           for key in ("lead", "supervisor", "monitor")):
        _reject("LEGACY_INVALID_SHAPE")
    if "run_id" not in run or (run["run_id"] is not None and not _nonempty(run["run_id"])):
        _reject("LEGACY_INVALID_SHAPE")
    audit = state.get("audit_events", []) if version == 1 else state.get("audit_events")
    if version == 1 and audit is None:
        audit = []
    recovery = run.get("recovery_events", [])
    if not _tagged_history(audit) or not _tagged_history(recovery):
        _reject("LEGACY_INCOMPLETE_HISTORY")
    tasks = state.get("tasks")
    if not isinstance(tasks, dict) or len(tasks) > _MAX_TASKS:
        _reject("LEGACY_INVALID_SHAPE")

    counts = Counter({"tasks": len(tasks), "transitions": 0, "handbacks": 0, "evidence": 0,
                      "task_events": 0, "audit_events": len(audit), "recovery_events": len(recovery)})
    statuses, graph, artifacts = Counter(), {}, set()
    dispatches = set()
    for identifier, task in tasks.items():
        if (not _identifier(identifier) or not isinstance(task, dict) or task.get("task_id") != identifier
                or not isinstance(task.get("status"), str) or task["status"] not in _EDGES
                or type(task.get("attempt")) is not int or task["attempt"] < 1
                or type(task.get("rework_count", 0)) is not int or task.get("rework_count", 0) < 0):
            _reject("LEGACY_INVALID_TASK")
        lists = {}
        for field in _LIST_FIELDS:
            value = task.get(field)
            if value is None and version == 1:
                value = []
            if not isinstance(value, list):
                _reject("LEGACY_INCOMPLETE_HISTORY")
            lists[field] = value
        dependencies = lists["dependencies"]
        if (not all(_identifier(dep) and dep in tasks for dep in dependencies) or
                len(set(dependencies)) != len(dependencies)):
            _reject("LEGACY_INVALID_DEPENDENCY_GRAPH")
        graph[identifier] = dependencies
        if not all(_nonempty(path) for path in lists["scope"]):
            _reject("LEGACY_INVALID_TASK")
        if not _row_history(lists["handbacks"]) or not _row_history(lists["evidence"]) or not _tagged_history(lists["events"]):
            _reject("LEGACY_INCOMPLETE_HISTORY")
        for field in ("attachments", "required_skills"):
            values = task.get(field, [])
            if not isinstance(values, list) or len(values) > 50 or not all(_nonempty(v) for v in values):
                _reject("LEGACY_INVALID_TASK")
        native, launch = task.get("native"), task.get("peer_launch")
        if not (isinstance(native, dict) or (native is None and version == 1)):
            _reject("LEGACY_INVALID_TASK")
        if not (isinstance(launch, dict) or (launch is None and version == 1)):
            _reject("LEGACY_INVALID_TASK")
        if launch is not None:
            status = launch.get("status")
            if not (isinstance(status, str) and status in _LAUNCH or version == 1 and status is None):
                _reject("LEGACY_INVALID_TASK")
            if launch.get("stage") is not None and not isinstance(launch["stage"], str):
                _reject("LEGACY_INVALID_TASK")
        dispatch = (native or {}).get("dispatch_id")
        if dispatch is not None:
            if not _nonempty(dispatch) or dispatch in dispatches:
                _reject("LEGACY_BINDING_CONFLICT")
            dispatches.add(dispatch)
        if (native or {}).get("run_id") is not None and native["run_id"] != run["run_id"]:
            _reject("LEGACY_BINDING_CONFLICT")
        if task.get("private_context_required") is not None and type(task["private_context_required"]) is not bool:
            _reject("LEGACY_INVALID_TASK")
        artifacts.add(_path_parts(task.get("contract_path")))
        if task["status"] == "ACCEPTED" and not lists["evidence"]:
            _reject("LEGACY_INCOMPLETE_HISTORY")
        counts["transitions"] += _task_history(task, task["status"], lists["events"])
        counts["task_events"] += len(lists["events"])
        counts["handbacks"] += len(lists["handbacks"])
        counts["evidence"] += len(lists["evidence"])
        statuses[task["status"]] += 1

    # Verify dependency cycles without unbounded recursion.
    inbound = {task: len(deps) for task, deps in graph.items()}
    outgoing = {task: [] for task in graph}
    for task, dependencies in graph.items():
        for dependency in dependencies:
            outgoing[dependency].append(task)
    queue = deque(task for task, count in inbound.items() if count == 0)
    seen = 0
    while queue:
        task = queue.popleft()
        seen += 1
        for child in outgoing[task]:
            inbound[child] -= 1
            if inbound[child] == 0:
                queue.append(child)
    if seen != len(graph):
        _reject("LEGACY_INVALID_DEPENDENCY_GRAPH")
    return (version, counts, statuses, artifacts)


def inspect_legacy_workspace(workspace):
    """Return redacted digests, counts and read-only preflight status.

    Pass a quiescent workspace copy. The inspector checks both input identities
    around the read but does not take the old mutating lock or promise a snapshot
    of a live writer. Receipt is not proof of migration/rollback acceptance.
    """
    root = Path(workspace).absolute()
    _metadata(root, directory=True)
    try:
        root = root.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        _reject("LEGACY_STATE_UNAVAILABLE")
    state = root / ".slp"
    directory = _metadata(state, directory=True)
    before = {name: _metadata(state / name) for name in (_TASKS, _RUN)}
    state_fd = None
    try:
        if os.open in os.supports_dir_fd:
            state_fd = os.open(state, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
            if _identity(os.fstat(state_fd)) != _identity(directory):
                _reject("LEGACY_STATE_CHANGED")
        raw = {name: _read(state, name, info, state_fd) for name, info in before.items()}
    except (OSError, ValueError):
        _reject("LEGACY_STATE_UNAVAILABLE")
    finally:
        if state_fd is not None:
            os.close(state_fd)
    task_version, counts, statuses, artifacts = _task_data(_document(raw[_TASKS]), _document(raw[_RUN]))
    for name in ("project-model.md", "decisions.md", "alerts.jsonl"):
        _artifact(state, (name,))
    for reference in artifacts:
        _artifact(root, reference)
    if (_identity(_metadata(state, directory=True)) != _identity(directory)
            or any(_identity(_metadata(state / name)) != _identity(info) for name, info in before.items())):
        _reject("LEGACY_STATE_CHANGED")
    return {
        "format": "slp-orca-native-state", "tasks_schema_version": task_version, "run_schema_version": 1,
        "validation": "read_only_preflight", "migration_executed": False,
        "artifact_presence_only": True, "companion_artifacts": 3, "task_contracts": len(artifacts),
        "counts": dict(counts), "task_statuses": dict(sorted(statuses.items())),
        "sha256": {name: sha256(content).hexdigest() for name, content in raw.items()},
    }
