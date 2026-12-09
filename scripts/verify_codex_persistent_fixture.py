"""Validate trusted synthetic Codex persistent-history readbacks without items."""
from pathlib import Path
import re

from dreaming_slp.native_probe import ProbeError


def fixture_persistent_readback(rpc, workspace, *, thread_id, session_id, prior_turn_id):
    """Check a bounded Codex 0.172 synthetic history; do not start or resume a turn.

    This is a read-only fixture contract, not a native provider or acceptance
    verdict. The caller must provide a disposable fixture RPC and independently
    known IDs. No transcript items are requested or returned by this helper.
    """
    identifier = r"[A-Za-z0-9_-]{1,120}"
    if (not isinstance(workspace, Path) or not workspace.is_absolute()
            or not all(type(value) is str and re.fullmatch(identifier, value)
                       for value in (thread_id, session_id, prior_turn_id))):
        return "fixture_scope_unconfirmed"
    try:
        metadata = rpc.request("thread/read", {"threadId":thread_id, "includeTurns":False}).get("result")
        thread = metadata.get("thread") if type(metadata) is dict else None
        cwd = thread.get("cwd") if type(thread) is dict else None
        if (type(cwd) is not str or len(cwd) > 4096 or Path(cwd) != workspace
                or thread.get("id") != thread_id or thread.get("sessionId") != session_id
                or thread.get("ephemeral") is not False or thread.get("turns") != []):
            return "fixture_thread_unconfirmed"
        result = rpc.request("thread/turns/list", {
            "threadId":thread_id, "limit":8, "sortDirection":"desc", "itemsView":"notLoaded",
        }).get("result")
    except ProbeError:
        return "fixture_read_unavailable"
    turns = result.get("data") if type(result) is dict else None
    if type(turns) is not list or not 1 <= len(turns) <= 8:
        return "fixture_prior_turn_unconfirmed"
    known = set()
    matched = False
    for turn in turns:
        value = turn.get("id") if type(turn) is dict else None
        if (type(value) is not str or not re.fullmatch(identifier,value) or value in known
                or turn.get("itemsView") != "notLoaded" or turn.get("items") != []):
            return "fixture_prior_turn_unconfirmed"
        known.add(value)
        matched |= value == prior_turn_id and turn.get("status") == "completed" and turn.get("error", True) is None
    return "fixture_history_matched" if matched else "fixture_prior_turn_unconfirmed"
