"""In-process projection of one authorized task's private Git filenames."""
from subprocess import TimeoutExpired
import json
import re

from .kernel import digest, git_review_digest, identifier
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


def task_changes(store, viewer, run_id, task_id, runbox, *, selection, retention=False):
    """The authenticated adapter chooses runbox; identifiers never select an arbitrary path."""
    stream = "run/" + identifier(run_id)
    task_id = identifier(task_id)
    store._authorize(viewer, "WorktreeRetention" if retention else "WorktreeChanges", stream)
    if (not isinstance(selection,dict) or set(selection) != {"generation","sequence","attempt","storeInstance"}
            or not isinstance(selection["storeInstance"],str)
            or not re.fullmatch(r"[a-f0-9]{32}",selection["storeInstance"])
            or any(type(selection[key]) is not int or not 1 <= selection[key] <= 2**53-1
                   for key in ("generation","sequence","attempt"))):
        raise Rejected("VALIDATION")
    before = _read_assignment(store, viewer, stream, task_id)
    generation,sequence,attempt,ref,instance = before
    if selection["storeInstance"] != instance:
        raise Rejected("STORE_INSTANCE_CHANGED")
    if (generation,sequence,attempt) != (selection["generation"],selection["sequence"],selection["attempt"]):
        raise Rejected("STALE_WORKTREE_READ")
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
    fields = ("status","reason") if retention else ("committed","pending")
    return {**{key: result[key] for key in fields}, "run":run_id,"taskId":task_id,"generation":generation,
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


def preview_git_review_head(store, lead, run_id, task_id, runbox, *, selection, reviewed_digest):
    """Check one current, passed Git handback without accepting it.

    The trusted host supplies the Runbox and Lead. Git readback is point-in-time,
    not a lock on the checkout. No files, Git IDs, paths, or review contents
    leave this function. A generic artifact digest is not a Git handback.
    """
    stream = "run/" + identifier(run_id)
    task_id = identifier(task_id)
    store._authorize(lead, "GitReviewHead", stream)
    if (not isinstance(selection,dict) or set(selection)!={"generation","sequence","attempt","storeInstance"}
            or not isinstance(selection["storeInstance"],str)
            or not re.fullmatch(r"[a-f0-9]{32}",selection["storeInstance"])
            or any(type(selection[k]) is not int or not 1 <= selection[k] <= 2**53-1
                   for k in ("generation","sequence","attempt"))):
        raise Rejected("VALIDATION")
    digest(reviewed_digest)

    def current():
        with store.read_snapshot() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] != 2:
                raise Rejected("UNSUPPORTED_SCHEMA")
            row = db.execute("SELECT state,version,generation FROM aggregates WHERE stream=?", (stream,)).fetchone()
            if row is None:
                raise Rejected("NOT_FOUND")
            state = json.loads(row["state"])
            if lead.subject != state.get("lead"):
                raise Rejected("SCOPE_DENIED")
            if store.instance(db) != selection["storeInstance"]:
                raise Rejected("STORE_INSTANCE_CHANGED")
            if (row["version"],row["generation"]) != (selection["sequence"],selection["generation"]):
                raise Rejected("STALE_WORKTREE_READ")
            task = state["tasks"].get(task_id)
            if (state.get("stopped") or state.get("completed") or task is None
                    or task["status"]!="REVIEWING" or task["attempt"]!=selection["attempt"]
                    or task["digest"]!=reviewed_digest or task.get("gitCommit") is None
                    or not (task.get("review") or {}).get("passed")):
                raise Rejected("GIT_REVIEW_NOT_CURRENT")
            from .migration import leased_move_unsettled
            if leased_move_unsettled(db,run_id,task=task_id):
                raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")
            ref = task.get("worktree")
            owner = db.execute("SELECT stream,task FROM kernel_worktree_refs WHERE worktree=?",(ref,)).fetchone()
            if owner is None or (owner["stream"],owner["task"]) != (stream,task_id):
                raise Rejected("WORKTREE_BINDING_UNVERIFIED")
            return ref, task["gitCommit"]

    ref, commit = current()
    try:
        observed = runbox.changes(ref)
    except (RunboxError, OSError, TimeoutExpired):
        raise Rejected("GIT_REVIEW_HEAD_UNAVAILABLE") from None
    if current() != (ref,commit):
        raise Rejected("STALE_WORKTREE_READ")
    if observed["pending"]:
        raise Rejected("GIT_REVIEW_CHECKOUT_DIRTY")
    if observed["head"] != commit or git_review_digest(commit) != reviewed_digest:
        raise Rejected("GIT_REVIEW_HEAD_CHANGED")
    return {"status":"MATCHED_AT_READBACK","sequence":selection["sequence"],"attempt":selection["attempt"]}
