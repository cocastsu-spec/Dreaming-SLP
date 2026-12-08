"""Scoped local memory. Content and provenance are data, never instructions."""
from contextlib import nullcontext
from datetime import datetime, timezone
from hashlib import sha256
from unicodedata import normalize
from uuid import uuid4
import re
import time

from .store import Principal, Rejected, Store, canonical


_KINDS = frozenset({"identity", "semantic", "episodic", "procedural"})
_SCOPE = re.compile(r"(?:bot|project|user)/[a-zA-Z0-9_-]{1,80}\Z")
_ID = re.compile(r"[a-zA-Z0-9_-]{1,100}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_TRUST = {"unverified": 0, "observed": 1, "verified": 2}
_FIELDS = ("record_id", "scope", "kind", "subject", "source_id", "source_revision", "created_at",
           "effective_at", "expires_at", "supersedes", "digest")


def _checked(value, pattern):
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise Rejected("VALIDATION")
    return value


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise Rejected("VALIDATION")
    try:
        if len(value.encode("utf-8")) > limit:
            raise Rejected("VALIDATION")
    except UnicodeError as exc:
        raise Rejected("VALIDATION") from exc
    return value


def _date(value):
    # Normalize to UTC integer seconds; reject ambiguous floating-point values.
    if isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None:
        value = int(value.astimezone(timezone.utc).timestamp())
    if type(value) is not int or not 0 <= value <= 253402300799:
        raise Rejected("VALIDATION")
    return value


def _search_key(value):
    # Canonical equivalents (for example Vietnamese pasted from different
    # apps) match without dropping accents or changing stored provenance.
    return normalize("NFC", normalize("NFC", value).casefold())


def _authorize(actor, verb, resource):
    Store._authorize(actor, "memory." + verb, resource)


class Memory:
    """SQLite memory domain with current ACL filtering on every read.

    The host supplies trusted Principals. A source needs its own read grant in
    addition to the grant for the record's scope. Restore clients must pass the
    latest independently retained tombstones and source policy before exposing a restored copy.
    """

    def __init__(self, store, *, clock=time.time, restored_tombstones=None, initialize=True):
        self.store = store
        self.clock = clock
        self._check_schema_on_read = not initialize
        if not initialize:
            if restored_tombstones is not None:
                raise Rejected("VALIDATION")
            return
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS memory_sources(
                source_id TEXT PRIMARY KEY, scope TEXT NOT NULL, enabled INTEGER NOT NULL,
                revision INTEGER NOT NULL, reference TEXT NOT NULL, digest TEXT NOT NULL, trust TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS memory_records(
                record_id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL,
                source_id TEXT NOT NULL, source_revision INTEGER NOT NULL, source_ref TEXT NOT NULL,
                source_digest TEXT NOT NULL, trust TEXT NOT NULL, content TEXT NOT NULL,
                created_at INTEGER NOT NULL,effective_at INTEGER NOT NULL,expires_at INTEGER,
                supersedes TEXT,digest TEXT NOT NULL,ingest_key TEXT UNIQUE NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS memory_tombstones(
                record_id TEXT PRIMARY KEY, scope TEXT NOT NULL, deleted_at INTEGER NOT NULL,
                ingest_key TEXT UNIQUE NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS memory_scope_time ON memory_records(scope,effective_at)")
            db.execute("CREATE INDEX IF NOT EXISTS memory_lineage ON memory_records(supersedes)")
            if restored_tombstones is not None:
                self._apply_tombstones(db, restored_tombstones)

    def _now(self):
        return _date(int(self.clock()))

    def source(self, actor, *, source_id, scope, reference, digest, trust="unverified", enabled=True, connection=None):
        """Register a verified source identity or update its revision/readability."""
        _checked(source_id, _ID)
        _checked(scope, _SCOPE)
        _authorize(actor, "manage", scope)
        _authorize(actor, "source.manage", "source/" + source_id)
        _text(reference, 1024)
        _checked(digest, _HASH)
        if not isinstance(trust, str) or trust not in _TRUST or type(enabled) is not bool:
            raise Rejected("VALIDATION")
        with (self.store.transaction() if connection is None else nullcontext(connection)) as db:
            row = db.execute("SELECT * FROM memory_sources WHERE source_id=?", (source_id,)).fetchone()
            if row and row["scope"] != scope:
                raise Rejected("SCOPE_DENIED")
            if row and (row["reference"], row["digest"], row["trust"], row["enabled"]) == (
                reference, digest, trust, enabled
            ):
                return row["revision"]
            revision = row["revision"] + 1 if row else 1
            db.execute("""INSERT INTO memory_sources VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(source_id) DO UPDATE SET enabled=excluded.enabled,revision=excluded.revision,
                reference=excluded.reference,digest=excluded.digest,trust=excluded.trust""",
                       (source_id, scope, enabled, revision, reference, digest, trust))
            return revision

    @staticmethod
    def _source_for(db, actor, source_id):
        source = db.execute("SELECT * FROM memory_sources WHERE source_id=? AND enabled=1", (source_id,)).fetchone()
        if source is None:
            raise Rejected("NOT_FOUND")
        try:
            _authorize(actor, "source.read", "source/" + source_id)
            _authorize(actor, "read", source["scope"])
        except Rejected as exc:
            raise Rejected("NOT_FOUND") from exc
        return source

    def ingest(self, actor, *, scope, kind, subject, source_id, content, effective_at=None,
               expires_at=None, supersedes=None, connection=None):
        """Write once per immutable source version/content in this record scope."""
        _checked(scope, _SCOPE)
        _checked(source_id, _ID)
        _authorize(actor, "write", scope)
        _text(subject, 512)
        _text(content, 64 * 1024)
        if not isinstance(kind, str) or kind not in _KINDS:
            raise Rejected("VALIDATION")
        now = self._now()
        effective = now if effective_at is None else _date(effective_at)
        expires = None if expires_at is None else _date(expires_at)
        if expires is not None and expires <= max(effective, now):
            raise Rejected("VALIDATION")
        if supersedes is not None:
            _checked(supersedes, _ID)
            _authorize(actor, "manage", scope)
        digest = sha256(content.encode("utf-8")).hexdigest()
        with (self.store.transaction() if connection is None else nullcontext(connection)) as db:
            src = self._source_for(db, actor, source_id)
            ingest_key = sha256(canonical({
                "scope": scope, "kind": kind, "subject": subject, "source": source_id,
                "source_digest": src["digest"], "digest": digest, "effective": None if effective_at is None else effective,
                "expires": expires, "supersedes": supersedes,
            }).encode()).hexdigest()
            if db.execute("SELECT 1 FROM memory_tombstones WHERE ingest_key=?", (ingest_key,)).fetchone():
                raise Rejected("TOMBSTONED")
            old = db.execute("SELECT * FROM memory_records WHERE ingest_key=?", (ingest_key,)).fetchone()
            if old:
                if old["expires_at"] is not None and old["expires_at"] <= now:
                    raise Rejected("EXPIRED")
                return {"record_id": old["record_id"], "digest": digest, "created": False, "index": "sqlite"}
            if supersedes:
                parent = db.execute("""SELECT * FROM memory_records r WHERE record_id=? AND NOT EXISTS(
                    SELECT 1 FROM memory_tombstones t WHERE t.record_id=r.record_id OR t.ingest_key=r.ingest_key)""", (supersedes,)).fetchone()
                if parent is None or tuple(parent[key] for key in ("scope", "kind", "subject")) != (scope, kind, subject):
                    raise Rejected("NOT_FOUND")
                self._source_for(db, actor, parent["source_id"])
                if parent["effective_at"] > effective:
                    raise Rejected("VALIDATION")
            record_id = str(uuid4())
            db.execute("INSERT INTO memory_records VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (record_id, scope, kind, subject, source_id, src["revision"], src["reference"],
                        src["digest"], src["trust"], content, now, effective, expires, supersedes,
                        digest, ingest_key))
            return {"record_id": record_id, "digest": digest, "created": True, "index": "sqlite"}

    def _scopes(self, actor, scopes):
        if not isinstance(actor, Principal):
            raise Rejected("SCOPE_DENIED")
        if not isinstance(scopes, (list, tuple, set, frozenset)) or len(scopes) > 100:
            raise Rejected("VALIDATION")
        return sorted({s for s in (_checked(scope, _SCOPE) for scope in scopes)
                       if "memory.read@" + s in actor.grants})

    def _visible(self, db, actor, scopes, as_of, now, *, record_id=None, same_fact=None):
        if not scopes:
            return []
        source_ids = sorted({grant.split("@source/", 1)[1] for grant in actor.grants
                             if grant.startswith("memory.source.read@source/")
                             and _ID.fullmatch(grant.split("@source/", 1)[1])})
        source_scopes = sorted({grant.split("@", 1)[1] for grant in actor.grants
                                if grant.startswith("memory.read@")
                                and _SCOPE.fullmatch(grant.split("@", 1)[1])})
        if not source_ids or not source_scopes:
            return []
        if self._check_schema_on_read:
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                "('memory_records','memory_sources','memory_tombstones')")}
            if not tables:
                return []  # Fresh Bot: a read does not materialize memory.
            if len(tables) != 3:
                raise Rejected("MEMORY_STORE_UNAVAILABLE")
        # The relational filter runs before any count, rank, content or provenance is returned.
        marks = ",".join("?" for _ in scopes)
        source_marks = ",".join("?" for _ in source_scopes)
        source_clause = " OR ".join(
            "s.source_id IN (" + ",".join("?" for _ in source_ids[ix:ix + 400]) + ")"
            for ix in range(0, len(source_ids), 400)
        )
        sql = f"""SELECT r.* FROM memory_records r
            JOIN memory_sources s ON s.source_id=r.source_id AND s.enabled=1
            WHERE r.scope IN ({marks}) AND s.scope IN ({source_marks}) AND ({source_clause})
            AND r.effective_at<=? AND (r.expires_at IS NULL OR r.expires_at>?)
            AND NOT EXISTS(SELECT 1 FROM memory_tombstones t WHERE t.record_id=r.record_id OR t.ingest_key=r.ingest_key)"""
        args = [*scopes, *source_scopes, *source_ids, as_of, max(now, as_of)]
        if record_id is not None:
            sql += " AND r.record_id=?"
            args.append(record_id)
        if same_fact is not None:
            sql += " AND r.scope=? AND r.kind=? AND r.subject=?"
            args.extend(same_fact)
        return db.execute(sql, args).fetchall()

    @staticmethod
    def _item(row, *, include_content):
        out = {field: row[field] for field in _FIELDS}
        out.update(source_ref=row["source_ref"], source_digest=row["source_digest"], trust=row["trust"],
                   content_trust="untrusted-data")
        if include_content:
            out["content"] = row["content"]
        return out

    def search(self, actor, *, query, scopes, as_of=None, limit=20, connection=None):
        _text(query, 1024)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise Rejected("VALIDATION")
        now = self._now()
        instant = now if as_of is None else _date(as_of)
        permit = self._scopes(actor, scopes)
        with (self.store.read_snapshot() if connection is None else nullcontext(connection)) as db:
            visible = self._visible(db, actor, permit, instant, now)
        replaced = {r["supersedes"] for r in visible if r["supersedes"]}
        active = [r for r in visible if r["record_id"] not in replaced]
        peers = {}
        for row in active:
            peers.setdefault((row["scope"], row["kind"], row["subject"]), set()).add(row["digest"])
        tokens = tuple(_search_key(query).split())
        matched = []
        for row in active:
            haystack = _search_key(row["subject"] + " " + row["content"])
            if all(token in haystack for token in tokens):
                matched.append(row)
        ranked = sorted(matched, key=lambda r: (-_TRUST[r["trust"]], -r["effective_at"], r["record_id"]))
        items = []
        for row in ranked[:limit]:
            item = self._item(row, include_content=False)
            item["snippet"] = row["content"][:240]
            item["conflict"] = len(peers[(row["scope"], row["kind"], row["subject"])]) > 1
            items.append(item)
        return {"items": items, "count": len(ranked), "as_of": instant}

    def fetch(self, actor, *, record_id, scopes, as_of=None, connection=None, confirm_delete=False, correction_source=None):
        """Re-evaluate current grants, source state and tombstones; search is no authorization token."""
        _checked(record_id, _ID)
        now = self._now()
        instant = now if as_of is None else _date(as_of)
        permit = self._scopes(actor, scopes)
        with (self.store.read_snapshot() if connection is None else nullcontext(connection)) as db:
            rows = self._visible(db, actor, permit, instant, now, record_id=record_id)
            if not rows:
                raise Rejected("NOT_FOUND")
            row = rows[0]
            value = self._item(row, include_content=True)
            if confirm_delete and as_of is None and "memory.manage@" + row["scope"] in actor.grants:
                value["delete_confirmation"] = self._delete_confirmation(db,actor,row)
            if correction_source is not None and as_of is None:
                try:
                    _, token = self._correction_context(db,actor,row["scope"],record_id,correction_source,now)
                except Rejected:
                    pass  # Reading a note does not require a writable correction source.
                else:
                    value["correction_confirmation"] = token
            return value

    def _correction_context(self, db, actor, scope, record_id, source_id, now):
        _authorize(actor,"manage",scope)
        _authorize(actor,"write",scope)
        approved = self._source_for(db,actor,source_id)
        if approved["scope"] != scope or approved["trust"] != "verified":
            raise Rejected("MEMORY_CORRECTION_SOURCE_UNAVAILABLE")
        rows = self._visible(db,actor,[scope],now,now,record_id=record_id)
        if not rows:
            raise Rejected("NOT_FOUND")
        anchor = rows[0]
        same = self._visible(db,actor,[scope],now,now,
                             same_fact=tuple(anchor[k] for k in ("scope","kind","subject")))
        if any(row["supersedes"] == record_id for row in same):
            raise Rejected("MEMORY_CONFIRMATION_CHANGED")
        origin = self._source_for(db,actor,anchor["source_id"])
        token = sha256(canonical(["correct",self.store.instance(db),actor.subject,scope,record_id,
                                  anchor["digest"],origin["source_id"],origin["revision"],
                                  source_id,approved["revision"]]).encode("utf-8")).hexdigest()
        return anchor, token

    def correct_confirmed(self, actor, *, record_id, scope, source_id, confirmation, content, connection):
        """Create one linked revision, never overwriting an existing note."""
        _checked(record_id,_ID)
        _checked(scope,_SCOPE)
        _checked(confirmation,_HASH)
        _text(content,4096)
        now = self._now()
        anchor, expected = self._correction_context(connection,actor,scope,record_id,source_id,now)
        if expected != confirmation:
            raise Rejected("MEMORY_CONFIRMATION_CHANGED")
        if content == anchor["content"]:
            raise Rejected("MEMORY_NO_CHANGE")
        row = self.ingest(actor,scope=scope,kind=anchor["kind"],subject=anchor["subject"],
                          source_id=source_id,content=content,effective_at=now,expires_at=anchor["expires_at"],
                          supersedes=record_id,connection=connection)
        return {"record_id":row["record_id"],"supersedes":record_id,"status":"CORRECTED",
                "source_id":source_id,"effective_at":now}

    def compare(self, actor, *, record_id, scopes, as_of=None, connection=None):
        """Compare visible active alternatives from one current ACL snapshot.

        A hidden or deleted anchor has no comparison surface at all. A
        visible but superseded record is historical, not an active conflict.
        Do not return full notes, source paths, or hidden alternatives/counts.
        """
        _checked(record_id, _ID)
        now = self._now()
        instant = now if as_of is None else _date(as_of)
        permit = self._scopes(actor, scopes)
        with (self.store.read_snapshot() if connection is None else nullcontext(connection)) as db:
            anchors = self._visible(db, actor, permit, instant, now, record_id=record_id)
            if not anchors:
                raise Rejected("NOT_FOUND")
            anchor = anchors[0]
            rows = self._visible(db, actor, permit, instant, now,
                                 same_fact=tuple(anchor[key] for key in ("scope", "kind", "subject")))
            replaced = {row["supersedes"] for row in rows if row["supersedes"]}
            current = anchor["record_id"] not in replaced
            known = {anchor["digest"]}
            alternatives = []
            count = 0
            for row in sorted(rows,key=lambda r:(-_TRUST[r["trust"]],-r["effective_at"],r["record_id"])):
                if not current or row["record_id"] in replaced or row["digest"] in known:
                    continue
                known.add(row["digest"])
                count += 1
                if len(alternatives) < 10:
                    alternatives.append({key:row[key] for key in
                        ("record_id","source_id","source_revision","effective_at","trust")} |
                        {"snippet":row["content"][:240]})
            return {"record_id":record_id,"as_of":instant,
                    "status":"HISTORICAL_RECORD" if not current else "CONFLICT" if count else "NO_VISIBLE_CONFLICT",
                    "alternative_count":count,"alternatives":alternatives,"content_trust":"untrusted-data"}

    def _delete_confirmation(self, db, actor, row):
        origin = self._source_for(db, actor, row["source_id"])
        return sha256(canonical(["delete",self.store.instance(db),actor.subject,row["scope"],row["record_id"],
                                  row["digest"],row["source_id"],row["source_revision"],
                                  origin["revision"]]).encode("utf-8")).hexdigest()

    def delete_confirmed(self, actor, *, record_id, scope, confirmation, connection):
        _checked(confirmation,_HASH)
        opened = self.fetch(actor,record_id=record_id,scopes=[scope],connection=connection,confirm_delete=True)
        if opened.get("delete_confirmation") != confirmation:
            raise Rejected("MEMORY_CONFIRMATION_CHANGED")
        self.delete(actor,record_id=record_id,scope=scope,connection=connection)
        return {"record_id":record_id,"status":"DELETED"}

    def delete(self, actor, *, record_id, scope, connection=None):
        _checked(record_id, _ID)
        _checked(scope, _SCOPE)
        _authorize(actor, "manage", scope)
        with (self.store.transaction() if connection is None else nullcontext(connection)) as db:
            record = db.execute("SELECT ingest_key FROM memory_records WHERE record_id=? AND scope=?",
                                (record_id, scope)).fetchone()
            if record is None:
                raise Rejected("NOT_FOUND")
            self._apply_tombstones(db, ({"record_id": record_id, "scope": scope, "deleted_at": self._now(),
                                         "ingest_key": record["ingest_key"]},))

    def tombstones(self, actor):
        """Export only retention metadata, using a host-only disaster recovery grant."""
        _authorize(actor, "backup", "system")
        with self.store.transaction() as db:
            return [dict(r) for r in db.execute("SELECT * FROM memory_tombstones ORDER BY record_id")]

    @staticmethod
    def _apply_tombstones(db, tombstones):
        for row in tombstones:
            if not isinstance(row, dict) or set(row) != {"record_id", "scope", "deleted_at", "ingest_key"}:
                raise Rejected("VALIDATION")
            rid, scope = _checked(row["record_id"], _ID), _checked(row["scope"], _SCOPE)
            key = _checked(row["ingest_key"], _HASH)
            # Older snapshots may not contain the record at all. Its existing
            # deletion authority must still agree before importing another row.
            for relation in ("memory_records", "memory_tombstones"):
                if db.execute(f"""SELECT 1 FROM {relation} WHERE
                    (record_id=? AND (scope<>? OR ingest_key<>?)) OR (ingest_key=? AND scope<>?)""",
                              (rid, scope, key, key, scope)).fetchone():
                    raise Rejected("RESTORE_CONFLICT")
            db.execute("INSERT OR IGNORE INTO memory_tombstones VALUES(?,?,?,?)", (rid, scope, _date(row["deleted_at"]), key))
            db.execute("UPDATE memory_records SET content='' WHERE ingest_key=? AND scope=?", (key, scope))

    def apply_recovery_authority(self, actor, active):
        """Overlay current source policy and tombstones on a private restore.

        The caller holds the active Store's transaction until publishing the
        restored database. No active source content or records are imported.
        """
        _authorize(actor, "backup", "system")
        available = {row[0] for row in active.execute("""SELECT name FROM sqlite_master
            WHERE type='table' AND name IN ('memory_sources','memory_tombstones')""")}
        with self.store.transaction() as restored:
            if "memory_tombstones" in available:
                self._apply_tombstones(restored, (dict(row) for row in active.execute(
                    "SELECT * FROM memory_tombstones ORDER BY record_id")))
            stored = restored.execute("SELECT * FROM memory_sources ORDER BY source_id").fetchall()
            for prior in stored:
                sid = prior["source_id"]
                current = (active.execute("SELECT * FROM memory_sources WHERE source_id=?",(sid,)).fetchone()
                           if "memory_sources" in available else None)
                if current is None:
                    # No current authority for this historic source; do not grant access.
                    restored.execute("UPDATE memory_sources SET enabled=0 WHERE source_id=?",(sid,))
                    continue
                if current["scope"] != prior["scope"] or current["revision"] < prior["revision"]:
                    raise Rejected("MEMORY_RECOVERY_AUTHORITY_CONFLICT")
                restored.execute("""UPDATE memory_sources SET enabled=?,revision=?,reference=?,digest=?,trust=?
                                    WHERE source_id=?""",
                                 (current["enabled"],current["revision"],current["reference"],current["digest"],current["trust"],sid))

    def reindex(self, actor):
        """Record observed expiry and rebuild indexes in one maintenance transaction.

        Reads remain expiry-filtered even before maintenance. An authoritative
        tombstone then fences old snapshots and exact ingestion retries. This
        clears live SQLite content, not bytes in pre-existing backups or WALs.
        """
        _authorize(actor, "backup", "system")
        with self.store.transaction() as db:
            now = self._now()
            self._apply_tombstones(db, (dict(row) for row in db.execute("""
                SELECT r.record_id, r.scope, r.expires_at AS deleted_at, r.ingest_key
                FROM memory_records r WHERE r.expires_at<=?
                AND NOT EXISTS(SELECT 1 FROM memory_tombstones t
                    WHERE t.record_id=r.record_id OR t.ingest_key=r.ingest_key)
                ORDER BY r.record_id
            """, (now,)).fetchall()))
            db.execute("REINDEX memory_scope_time")
            db.execute("REINDEX memory_lineage")
