"""In-process projection of one authorized task's private Git filenames."""
import json
import re

from .kernel import identifier
from .runbox import RunboxError
from .store import Rejected


def _read_assignment(store, viewer, stream, task_id):
    with store.read_snapshot() as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != 2:
            raise Rejected("UNSUPPORTED_SCHEMA")
        row = db.execute("SELECT state,version,generation FROM aggregates WHERE stream=?", (stream,)).fetchone()
        if row is None:
            raise Rejected("NOT_FOUND")
        state = json.loads(row["state"])
        if viewer.subject not in {state["createdBy"],state["lead"]}:
            raise Rejected("SCOPE_DENIED")
        task = state["tasks"].get(task_id)
        if task is None:
            raise Rejected("NOT_FOUND")
        ref = task.get("worktree")
        if ref is None:
            raise Rejected("WORKTREE_UNASSIGNED")
        owner = db.execute("SELECT stream,task FROM kernel_worktree_refs WHERE worktree=?", (ref,)).fetchone()
        if owner is None or (owner["stream"],owner["task"]) != (stream,task_id):
            raise Rejected("WORKTREE_BINDING_UNVERIFIED")
        return (row["generation"],row["version"],task["attempt"],ref,store.instance(db))


def task_changes(store, viewer, run_id, task_id, runbox, *, retention=False, expected_instance=None):
    """The authenticated adapter chooses runbox; identifiers never select an arbitrary path."""
    stream = "run/" + identifier(run_id)
    task_id = identifier(task_id)
    store._authorize(viewer, "WorktreeRetention" if retention else "WorktreeChanges", stream)
    before = _read_assignment(store, viewer, stream, task_id)
    generation,sequence,attempt,ref,instance = before
    if expected_instance is not None and expected_instance != instance:
        raise Rejected("STORE_INSTANCE_CHANGED")
    try:
        result = runbox.retention(ref) if retention else runbox.changes(ref)
    except RunboxError as error:
        if str(error) in {"CHANGE_LIST_LIMIT", "WORKTREE_INDEX_STATE_UNVERIFIED"}:
            raise Rejected(str(error)) from None
        raise Rejected("WORKTREE_UNAVAILABLE") from None
    # Git observation is outside the transaction. A concurrent state change invalidates
    # this advisory read; don't show even filenames from a superseded assignment.
    if _read_assignment(store,viewer,stream,task_id) != before:
        raise Rejected("STALE_WORKTREE_READ")
    return {**result, "run":run_id,"taskId":task_id,"generation":generation,
            "sequence":sequence,"attempt":attempt,"storeInstance":instance}


def capture_task_snapshot(store, owner, run_id, task_id, runbox, *, selection):
    """Private in-process capture; never expose file bytes through panel or stdio.

    The trusted host chooses the Runbox and may retain the manifest privately.
    A restore creates a new allocation; it grants no Run or Task ownership.
    """
    stream = "run/" + identifier(run_id)
    task_id = identifier(task_id)
    store._authorize(owner,"WorktreeSnapshot",stream)
    if (not isinstance(selection,dict) or set(selection) != {"generation","sequence","attempt","storeInstance"}
            or not isinstance(selection["storeInstance"],str)
            or not re.fullmatch(r"[a-f0-9]{32}",selection["storeInstance"])
            or any(type(selection[key]) is not int or not 1 <= selection[key] <= 2**53-1
                   for key in ("generation","sequence","attempt"))):
        raise Rejected("VALIDATION")
    before = _read_assignment(store,owner,stream,task_id)
    generation, sequence, attempt, ref, instance = before
    if selection["storeInstance"] != instance:
        raise Rejected("STORE_INSTANCE_CHANGED")
    if (generation,sequence,attempt) != (selection["generation"],selection["sequence"],selection["attempt"]):
        raise Rejected("STALE_WORKTREE_READ")
    try:
        manifest = runbox.snapshot(ref)
    except RunboxError:
        raise Rejected("WORKTREE_SNAPSHOT_UNAVAILABLE") from None
    if _read_assignment(store,owner,stream,task_id) != before:
        raise Rejected("STALE_WORKTREE_READ")
    return manifest
