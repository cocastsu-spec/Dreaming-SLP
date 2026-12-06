"""Explicit local owner-note ingestion. No file paths or commands in note data."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

from .bots import Bots
from .kernel import identifier
from .memory import Memory
from .store import Principal, Rejected, Store, canonical

_MAX_INPUT = 128 * 1024


def _pairs(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise Rejected("VALIDATION")
    return fields


def _note(operation):
    raw = sys.stdin.buffer.read(_MAX_INPUT + 1)
    if len(raw) > _MAX_INPUT:
        raise Rejected("TOO_LARGE")
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)
    fields = {"subject", "content"}
    if operation == "revise":
        fields |= {"parentSource", "parentRecord", "effectiveAt"}
    if not isinstance(data, dict) or set(data) != fields or not all(
        isinstance(data[k], str) for k in fields - {"effectiveAt"}
    ) or (operation == "revise" and type(data["effectiveAt"]) is not int):
        raise Rejected("VALIDATION")
    return data


def _apply(store, bot, source, operation, note):
    scope = "bot/" + bot
    parent_source, parent_record = None, None
    if operation == "revise":
        parent_source = identifier(note["parentSource"])
        parent_record = identifier(note["parentRecord"])
        if source == parent_source:
            raise Rejected("VALIDATION")
    actor = Principal("human", frozenset(
        {"memory." + verb + "@" + scope for verb in ("read", "write", "manage")}
        | {"memory.source." + verb + "@source/" + source for verb in ("read", "manage")}
        | ({"memory.source.read@source/" + parent_source} if parent_source else set())))
    memory = Memory(store)
    reference = "owner-note:" + source
    with store.transaction() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bot_profiles'").fetchone():
            raise Rejected("NOT_FOUND")
        if Bots._profile(db, bot)["owner"] != actor.subject:
            raise Rejected("SCOPE_DENIED")
        row = db.execute("SELECT * FROM memory_sources WHERE source_id=? AND scope=? AND reference=?",
                         (source, scope, reference)).fetchone()
        if operation == "revoke":
            if row is None:
                raise Rejected("NOT_FOUND")
            rev = memory.source(actor, source_id=source, scope=scope, reference=reference,
                                digest=row["digest"], trust=row["trust"], enabled=False, connection=db)
            return {"enabled":False, "sourceRevision":rev}
        if parent_source is not None:
            parent = db.execute("""SELECT 1 FROM memory_records r JOIN memory_sources s
                ON s.source_id=r.source_id AND s.scope=r.scope AND s.reference=r.source_ref
                WHERE r.record_id=? AND r.source_id=? AND r.scope=? AND r.source_ref=?
                    AND r.kind='semantic' AND r.subject=? AND s.enabled=1
                    AND NOT EXISTS(SELECT 1 FROM memory_tombstones t
                                   WHERE t.record_id=r.record_id OR t.ingest_key=r.ingest_key)""",
                (parent_record, parent_source, scope, "owner-note:" + parent_source, note["subject"])).fetchone()
            if parent is None:
                raise Rejected("NOT_FOUND")
        digest = sha256(canonical(note).encode("utf-8")).hexdigest()
        if row is not None:
            if not row["enabled"]:
                raise Rejected("SOURCE_REVOKED")
            if row["digest"] != digest:
                raise Rejected("SOURCE_CONTENT_CHANGED")
        elif db.execute("SELECT 1 FROM memory_sources WHERE source_id=?", (source,)).fetchone():
            raise Rejected("SOURCE_UNAVAILABLE")
        rev = memory.source(actor, source_id=source, scope=scope, reference=reference,
                            digest=digest, trust="observed", connection=db)
        record = memory.ingest(actor, scope=scope, source_id=source, kind="semantic",
                               subject=note["subject"], content=note["content"],
                               effective_at=note.get("effectiveAt"), supersedes=parent_record, connection=db)
        return {"recordId":record["record_id"], "created":record["created"], "sourceRevision":rev}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="existing isolated worker data directory")
    parser.add_argument("--bot", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("operation", choices=("ingest", "revise", "revoke"))
    args = parser.parse_args()
    try:
        path = args.data / "dreaming-slp.sqlite"
        if not path.is_absolute() or not path.is_file() or path.resolve() != path:
            raise Rejected("MEMORY_STORE_UNAVAILABLE")
        bot, source = identifier(args.bot), identifier(args.source)
        note = _note(args.operation) if args.operation != "revoke" else None
        result = _apply(Store(path), bot, source, args.operation, note)
        print(canonical({"ok":True, "result":result}))
    except Rejected as error:
        print(canonical({"ok":False, "error":str(error)}))
        return 2
    except (ValueError, RecursionError):
        print(canonical({"ok":False, "error":"VALIDATION"}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
