"""Exercise deletion only on synthetic notes in an owned disposable Bot."""
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile

from dreaming_slp.checkpoints import Checkpoints
from dreaming_slp.file_identity import checked_sqlite_files
from dreaming_slp.memory import Memory
from dreaming_slp.store import Principal, Rejected, Store
from .probe_orca_dev_worker import KEY
from .probe_orca_folder_bot_schedule import DELETE_STAGES as STAGES, indexed_bots
from .probe_orca_folder_task import plugin_data

SOURCE = "fixture-delete-source"
NEIGHBOR = "fixture-retained-source"
QUERY = "SLP CI delete fixture"
TARGET_BODY = QUERY + " target"
TARGET_QUERY = TARGET_BODY
NEIGHBOR_BODY = QUERY + " keep"
PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_SCOPED_MEMORY_DELETE"


def _profile(temp, env, handoff):
    profile = temp/"primary"/"profile"
    if env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile:
        raise ValueError("Unexpected fixture profile")
    bots = indexed_bots(profile)
    if bots is None or len(bots) != 2 or bots != handoff["bots"]:
        raise ValueError("Unexpected fixture Bot index")
    data = profile/"dreaming-slp-runtime-v1"
    store = Store(checked_sqlite_files(data/"dreaming-slp.sqlite"),initialize=False)
    with store.read_snapshot() as db:
        rows = db.execute("SELECT id,owner FROM bot_profiles ORDER BY id LIMIT 3").fetchall()
        if [tuple(row) for row in rows] != sorted((bot,"human") for bot in bots):
            raise ValueError("Unexpected fixture owners")
        if db.execute("SELECT 1 FROM aggregates LIMIT 1").fetchone():
            raise ValueError("Unexpected fixture Run")
    return profile, bots[0], data, store


def configure_offline(temp, env, *, handoff):
    """Called only after Orca has shut down its owned CI profile."""
    pending = None
    try:
        profile, bot, _, _ = _profile(temp,env,handoff)
        settings = plugin_data(profile,"settings.json")
        if (not settings or settings.get("runtimePython") != str(Path(sys.executable).resolve(strict=True))
                or settings.keys() - {"runtimePython","botMemoryManage","botMemoryCorrectionSource"}
                or settings.get("botMemoryManage","") != ""
                or settings.get("botMemoryCorrectionSource","") != ""):
            return False
        configured = {**settings,"botMemoryManage":bot}
        destination = profile/"plugins-data"/KEY/"settings.json"
        with NamedTemporaryFile(prefix="slp-fixture-",dir=destination.parent,delete=False) as handle:
            pending = Path(handle.name)
            handle.write(json.dumps(configured).encode("utf-8"))
        if plugin_data(profile,"settings.json") != settings:
            return False
        os.replace(pending,destination)
        return plugin_data(profile,"settings.json") == configured
    except (OSError,ValueError,RuntimeError,KeyError,Rejected,sqlite3.Error):
        return False
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def inspect_installed(temp, env, handoff, *, ui):
    try:
        profile, bot, data, store = _profile(temp,env,handoff)
        settings = plugin_data(profile,"settings.json")
        if not settings or settings.get("botMemoryManage") != bot or settings.get("botMemoryCorrectionSource","") != "":
            return "MEMORY_DELETE_SETTINGS_UNCONFIRMED"
        storage = plugin_data(profile,"storage.json")
        policy = data/"bot-memory-read-sources.json"
        payload = json.dumps([[bot,[SOURCE,NEIGHBOR]]]).encode("utf-8")
        with policy.open("xb") as file:
            file.write(payload)
        try:
            outcome = exercise(store,bot,recovery_root=temp/"memory-delete-recovery",ui=ui)
        finally:
            policy.unlink()
        if plugin_data(profile,"storage.json") != storage or plugin_data(profile,"settings.json") != settings:
            return "MEMORY_DELETE_PROFILE_CHANGED"
        return outcome
    except (OSError,ValueError,RuntimeError,KeyError,Rejected,sqlite3.Error):
        return "MEMORY_DELETE_PROFILE_FAILED"


def _observe_failed_confirmation(store, scope, target, neighbor):
    """A read-only point-in-time fixture observation, not a UI pass."""
    with store.read_snapshot() as db:
        rows = db.execute("""SELECT record_id,content FROM memory_records
            WHERE scope=? AND record_id IN (?,?)""", (scope,target,neighbor))
        content = dict(rows)
        tombstones = {row[0] for row in db.execute("""SELECT record_id FROM memory_tombstones
            WHERE scope=? AND record_id IN (?,?)""", (scope,target,neighbor))}
    if content == {target:"",neighbor:NEIGHBOR_BODY} and tombstones == {target}:
        return "TARGET_TOMBSTONED"
    if content == {target:TARGET_BODY,neighbor:NEIGHBOR_BODY} and not tombstones:
        return "BOTH_RECORDS_PRESENT"
    return "RECORD_STATE_UNCONFIRMED"


def exercise(store, bot, *, recovery_root, ui):
    scope = "bot/" + bot
    actor = Principal("human", frozenset({f"memory.{cap}@{scope}" for cap in ("manage","read","write")} |
                      {f"memory.source.{cap}@source/{sid}" for cap in ("manage","read") for sid in (SOURCE,NEIGHBOR)}))
    memory = Memory(store)
    with store.read_snapshot() as db:
        row = db.execute("SELECT owner FROM bot_profiles WHERE id=?", (bot,)).fetchone()
        if row is None or row["owner"] != "human":
            return "MEMORY_DELETE_OWNER_UNCONFIRMED"
        if db.execute("SELECT 1 FROM memory_records LIMIT 1").fetchone() is not None:
            return "MEMORY_DELETE_FIXTURE_NOT_FRESH"

    def set_source(sid, *, enabled=True):
        return memory.source(actor, scope=scope, source_id=sid, reference="synthetic fixture",
                             digest="a"*64, trust="verified", enabled=enabled)

    def ingest(sid, content):
        set_source(sid)
        return memory.ingest(actor,scope=scope,source_id=sid,kind="semantic",
                             subject=QUERY,content=content)["record_id"]

    target=ingest(SOURCE,TARGET_BODY)
    neighbor=ingest(NEIGHBOR,NEIGHBOR_BODY)

    def read(rid):
        return memory.fetch(actor,record_id=rid,scopes=[scope],confirm_delete=True)

    def items(query=QUERY):
        return {row["record_id"] for row in memory.search(actor,query=query,scopes=[scope])["items"]}

    retained=read(neighbor)
    first=read(target)
    if (items() != {target,neighbor} or items(TARGET_QUERY) != {target}
            or first["content"] != TARGET_BODY or retained["content"] != NEIGHBOR_BODY):
        return "MEMORY_DELETE_FIXTURE_UNCONFIRMED"
    recovery_root.mkdir()
    backup = Principal("fixture-recovery",frozenset({"checkpoint.capture@system",
        "checkpoint.restore@system","memory.backup@system"}))
    checkpoints = Checkpoints(store,recovery_root/"checkpoints")
    captured = checkpoints.capture(backup,"before-delete")
    if captured.get("checkpoint") != "before-delete":
        return "MEMORY_DELETE_OLDER_CHECKPOINT_UNCONFIRMED"
    problem=ui(bot,STAGES[0])
    if problem:
        return "MEMORY_DELETE_OPEN_"+problem
    if read(target) != first or read(neighbor) != retained:
        return "MEMORY_DELETE_OPEN_MUTATED"

    # Revision advances while test UI holds the earlier confirmation. Restore
    # visibility before testing: a stale token must fail even with access back.
    set_source(SOURCE,enabled=False)
    set_source(SOURCE)
    fresh=read(target)
    if fresh["delete_confirmation"] == first["delete_confirmation"]:
        return "MEMORY_DELETE_FIXTURE_FENCE_UNCONFIRMED"
    problem=ui(bot,STAGES[1])
    if problem:
        return "MEMORY_DELETE_STALE_"+problem
    if items() != {target,neighbor} or read(target) != fresh or read(neighbor) != retained:
        return "MEMORY_DELETE_STALE_MUTATED"

    problem=ui(bot,STAGES[2])
    if problem:
        return "MEMORY_DELETE_FRESH_"+problem+"_"+_observe_failed_confirmation(store,scope,target,neighbor)
    if items() != {neighbor} or items(TARGET_QUERY) or read(neighbor) != retained:
        return "MEMORY_DELETE_NEIGHBOR_OR_SEARCH_UNCONFIRMED"
    try:
        read(target)
    except Rejected as exc:
        if str(exc) != "NOT_FOUND":
            return "MEMORY_DELETE_ABSENCE_UNCONFIRMED"
    else:
        return "MEMORY_DELETE_RECORD_STILL_PRESENT"
    tombstones = memory.tombstones(backup)
    if len(tombstones) != 1 or tombstones[0]["record_id"] != target:
        return "MEMORY_DELETE_TOMBSTONE_UNCONFIRMED"
    memory.reindex(backup)
    if items() != {neighbor} or memory.tombstones(backup) != tombstones:
        return "MEMORY_DELETE_REINDEX_FENCE_UNCONFIRMED"
    # Restore before the deletion to a new UTF-8 path. Read the restored store,
    # not just the restore receipt, and leave the live store unchanged.
    live_bytes = store.path.read_bytes()
    destination = recovery_root/"Khôi phục thử.sqlite"
    recovery = checkpoints.restore(backup,"before-delete",destination=destination)
    if recovery.get("status") != "restored" or store.path.read_bytes() != live_bytes:
        return "MEMORY_DELETE_RESTORE_UNCONFIRMED"
    restored = Memory(Store(destination,initialize=False),initialize=False)
    restored_ids = {row["record_id"] for row in restored.search(actor,query=QUERY,scopes=[scope])["items"]}
    if restored_ids != {neighbor} or restored.tombstones(backup) != tombstones:
        return "MEMORY_DELETE_RESTORE_FENCE_UNCONFIRMED"
    if restored.fetch(actor,record_id=neighbor,scopes=[scope])["content"] != NEIGHBOR_BODY:
        return "MEMORY_DELETE_RESTORE_NEIGHBOR_UNCONFIRMED"
    try:
        restored.fetch(actor,record_id=target,scopes=[scope])
    except Rejected as exc:
        return PASS if str(exc) == "NOT_FOUND" else "MEMORY_DELETE_RESTORE_ABSENCE_UNCONFIRMED"
    return "MEMORY_DELETE_RESTORED_RECORD_PRESENT"
