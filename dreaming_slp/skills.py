"""Durable, scoped skill catalog. Only trusted runtime adapters use this service.

Packages are maps of resource names to bytes, never extracted from an archive or
executed here. Active versions are pointers; Run bindings remain immutable.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unicodedata import normalize
from uuid import uuid4

from .store import Rejected, canonical

_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}\Z")
_VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:[-+][a-zA-Z0-9.-]+)?\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", *(f"COM{n}" for n in "123456789¹²³"),
             *(f"LPT{n}" for n in "123456789¹²³")}
_FIELDS = {"id", "version", "source", "entry", "resources", "runtimes", "dependencies",
           "requires", "trust", "license"}
_MAX_FILES, _MAX_BYTES, _MAX_DEPENDENCIES = 128, 4 * 1024 * 1024, 64
_MAX_GRAPH_BYTES = 16 * 1024 * 1024


def _valid(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _name(value):
    if not _valid(_NAME, value):
        raise Rejected("INVALID_SKILL_NAME")
    return value


def _digest(value):
    if not _valid(_DIGEST, value):
        raise Rejected("INVALID_SKILL_DIGEST")
    return value


def _path(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 240 or normalize("NFC", value) != value:
        raise Rejected("INVALID_SKILL_PATH")
    for segment in value.split("/"):
        if (not segment or segment[-1] in " ."
                or segment.split(".", 1)[0].rstrip(" ").upper() in _RESERVED
                or re.search(r"~[0-9]+(?:\.|$)",segment)
                or any(not c.isprintable() or c in '\\:<>?"|*' for c in segment)):
            raise Rejected("INVALID_SKILL_PATH")
    return value


def _text(value, maximum=512):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise Rejected("INVALID_SKILL_MANIFEST")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise Rejected("INVALID_SKILL_MANIFEST") from None
    return value


def _list(value, check, maximum=_MAX_FILES):
    if not isinstance(value, (list, tuple)) or len(value) > maximum:
        raise Rejected("INVALID_SKILL_MANIFEST")
    items = [check(item) for item in value]
    if len(set(items)) != len(items):
        raise Rejected("INVALID_SKILL_MANIFEST")
    return sorted(items)


def _manifest(value):
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise Rejected("INVALID_SKILL_MANIFEST")
    dependencies = value["dependencies"]
    trust = value["trust"]
    version = value["version"]
    if (not isinstance(dependencies, dict) or len(dependencies) > _MAX_DEPENDENCIES
            or trust not in ("untrusted", "reviewed-source")
            or not _valid(_VERSION, version) or len(version) > 64):
        raise Rejected("INVALID_SKILL_MANIFEST")
    name = _name(value["id"])
    if name in dependencies:
        raise Rejected("SKILL_DEPENDENCY_CYCLE")
    entry = _path(value["entry"])
    paths = _list(value["resources"], _path)
    folded = {normalize("NFC", p.casefold()) for p in paths}
    # Reject case-insensitive aliases and file/directory collisions on Windows.
    directories = {}
    for path in paths:
        parts = path.split("/")
        for depth in range(1,len(parts)):
            key = "/".join(parts[:depth])
            if directories.setdefault(normalize("NFC",key.casefold()),key) != key:
                raise Rejected("INVALID_SKILL_PATH")
    if (entry not in paths or len(folded) != len(paths)
            or any("/".join(p.split("/")[:i]) in folded for p in folded for i in range(1, p.count("/") + 1))):
        raise Rejected("INVALID_SKILL_PATH")
    runtimes = _list(value["runtimes"], _name)
    if not runtimes:
        raise Rejected("INVALID_SKILL_MANIFEST")
    return {"id": name, "version": version, "source": _text(value["source"]), "entry": entry,
            "resources": paths, "runtimes": runtimes,
            "dependencies": {_name(k): _digest(v) for k, v in dependencies.items()},
            "requires": _list(value["requires"], _name), "trust": trust,
            "license": _text(value["license"], 128)}


def _files(manifest, files):
    if not isinstance(files, dict) or set(files) != set(manifest["resources"]):
        raise Rejected("INVALID_SKILL_PACKAGE")
    if (any(not isinstance(body, bytes) for body in files.values())
            or sum(len(body) for body in files.values()) > _MAX_BYTES):
        raise Rejected("INVALID_SKILL_PACKAGE")
    return files


def _hash_package(manifest, files):
    return sha256(canonical({"manifest": manifest,
                             "files": {name: sha256(body).hexdigest() for name, body in files.items()}})
                  .encode("utf-8")).hexdigest()


def package_digest(manifest, files):
    """Calculate the SHA-256 of a canonical manifest plus path/content hashes."""
    manifest = _manifest(manifest)
    return _hash_package(manifest, _files(manifest, files))


@dataclass(frozen=True)
class SkillBinding:
    skill: str
    digest: str
    entry: str
    run: str
    scope: str
    runtime: str
    grant_revision: int
    store_instance: str = field(repr=False)


@dataclass(frozen=True)
class StagedSkill:
    binding: SkillBinding
    root: Path
    entry: Path
    dependency_entries: tuple[tuple[str, Path], ...]


_DOCUMENT_SUFFIXES = frozenset({".md",".txt",".json",".yaml",".yml",".csv"})


def _check_document_package(manifest, files):
    if Path(manifest["entry"]).suffix.casefold() != ".md":
        raise Rejected("SKILL_DOCUMENT_ONLY")
    for name, raw in files.items():
        if Path(name).suffix.casefold() not in _DOCUMENT_SUFFIXES:
            raise Rejected("SKILL_DOCUMENT_ONLY")
        try:
            if b"\0" in raw or raw.startswith(b"#!"):
                raise Rejected("SKILL_DOCUMENT_ONLY")
            raw.decode("utf-8")
        except UnicodeError:
            raise Rejected("SKILL_DOCUMENT_ONLY") from None


DISPATCH_BLOCK_REASONS = frozenset({
    "SKILL_HOST_UNCONFIGURED", "SKILL_BINDING_NOT_FOUND", "SKILL_RUNTIME_UNSUPPORTED",
    "SKILL_REVOKED", "SKILL_INTEGRITY", "SKILL_PACKAGE_MISSING", "SKILL_DEPENDENCY_CYCLE",
    "SKILL_DEPENDENCY_CONFLICT", "SKILL_DEPENDENCY_LIMIT", "SKILL_POLICY_DENIED",
})

def dispatch_block_reason(error):
    value = str(error)
    return value if value in DISPATCH_BLOCK_REASONS else "SKILL_POLICY_DENIED"

def record_dispatch_block(db, effect, instance, reason):
    db.execute("""INSERT INTO skill_dispatch_blocks VALUES(?,?,?)
        ON CONFLICT(effect) DO UPDATE SET instance=excluded.instance,reason=excluded.reason""",
        (effect,instance,reason))


def pending_skill_block(db, store, stream, generation, task, attempt):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_dispatch_blocks'").fetchone():
        return None
    row = db.execute("""SELECT b.reason FROM skill_dispatch_blocks b JOIN effects e ON b.effect=e.id
        WHERE b.instance=? AND e.stream=? AND e.generation=? AND e.state='pending'
          AND json_extract(e.body,'$.taskId')=? AND json_extract(e.body,'$.attempt')=?
          AND json_extract(e.body,'$.kind') IN ('launch','revise') ORDER BY e.rowid DESC LIMIT 1""",
        (store.instance(db),stream,generation,task,attempt)).fetchone()
    return row["reason"] if row is not None and row["reason"] in DISPATCH_BLOCK_REASONS else None


class SkillRegistry:
    """Requires skill.* grants scoped to skills/<scope>; no grant is implicit."""
    def __init__(self, store, *, initialize=True):
        self.store = store
        if not initialize:
            return
        with store.transaction() as db:
            for sql in (
                """CREATE TABLE IF NOT EXISTS skill_versions (
                    scope TEXT NOT NULL, skill TEXT NOT NULL, version TEXT NOT NULL, digest TEXT NOT NULL,
                    manifest TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(scope, digest), UNIQUE(scope, skill, version))""",
                """CREATE TABLE IF NOT EXISTS skill_files (
                    scope TEXT NOT NULL, digest TEXT NOT NULL, path TEXT NOT NULL, content BLOB NOT NULL,
                    PRIMARY KEY(scope, digest, path))""",
                """CREATE TABLE IF NOT EXISTS skill_active (
                    scope TEXT NOT NULL, skill TEXT NOT NULL, digest TEXT NOT NULL,
                    PRIMARY KEY(scope, skill))""",
                """CREATE TABLE IF NOT EXISTS skill_pins (
                    scope TEXT NOT NULL, run TEXT NOT NULL, skill TEXT NOT NULL, digest TEXT NOT NULL,
                    runtime TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(scope, run, skill))""",
                """CREATE TABLE IF NOT EXISTS skill_proposals (
                    scope TEXT NOT NULL, id TEXT NOT NULL, skill TEXT NOT NULL, digest TEXT NOT NULL,
                    parent TEXT, suite TEXT NOT NULL, objective TEXT NOT NULL, proposer TEXT NOT NULL,
                    reviewer TEXT, result TEXT, decision TEXT NOT NULL,
                    PRIMARY KEY(scope, id))""",
                """CREATE TABLE IF NOT EXISTS skill_audit (
                    seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, skill TEXT NOT NULL,
                    action TEXT NOT NULL, actor TEXT NOT NULL, digest TEXT NOT NULL, detail TEXT NOT NULL)""",
                """CREATE TABLE IF NOT EXISTS skill_dispatch_blocks (
                    effect TEXT PRIMARY KEY, instance TEXT NOT NULL, reason TEXT NOT NULL)""",
            ):
                db.execute(sql)

    def _auth(self, actor, scope, action):
        self.store._authorize(actor, action, "skills/" + _name(scope))

    @staticmethod
    def _audit(db, scope, skill, action, actor, digest, detail):
        db.execute("INSERT INTO skill_audit(scope,skill,action,actor,digest,detail) VALUES(?,?,?,?,?,?)",
                   (scope, skill, action, actor.subject, digest, canonical(detail)))

    @staticmethod
    def _artifact(db, scope, digest, skill=None, *, verify_revoked=False):
        row = db.execute("""SELECT skill,version,revoked,
            CASE WHEN length(CAST(manifest AS BLOB)) <= 131072 THEN manifest END AS manifest
            FROM skill_versions WHERE scope=? AND digest=?""", (scope,digest)).fetchone()
        if row is None:
            raise Rejected("SKILL_PACKAGE_MISSING")
        actual_skill, version, revoked, raw_manifest = row
        if skill is not None and actual_skill != skill:
            raise Rejected("SKILL_PACKAGE_MISSING")
        if revoked and not verify_revoked:
            raise Rejected("SKILL_REVOKED")
        sizes = db.execute("""SELECT count(*),coalesce(sum(size),0),coalesce(max(bad),0) FROM (
            SELECT length(content) AS size, CASE WHEN typeof(content)!='blob' OR
                length(CAST(path AS BLOB))>960 THEN 1 ELSE 0 END AS bad
            FROM skill_files WHERE scope=? AND digest=? LIMIT ?)""",(scope,digest,_MAX_FILES+1)).fetchone()
        if raw_manifest is None or sizes[0] > _MAX_FILES or sizes[1] > _MAX_BYTES or sizes[2]:
            raise Rejected("SKILL_INTEGRITY")
        files = dict(db.execute("SELECT path,content FROM skill_files WHERE scope=? AND digest=?", (scope, digest)))
        try:
            manifest = _manifest(json.loads(raw_manifest))
            if manifest["id"] != actual_skill or manifest["version"] != version:
                raise Rejected("SKILL_INTEGRITY")
            if _hash_package(manifest, _files(manifest, files)) != digest:
                raise Rejected("SKILL_INTEGRITY")
        except (Rejected, ValueError, TypeError):
            raise Rejected("SKILL_INTEGRITY") from None
        return manifest, files

    @staticmethod
    def audit_stored_packages(db):
        """Verify bytes in a private checkpoint copy without granting load authority."""
        # These tables are created atomically; skill_dispatch_blocks is
        # independent and can exist without a catalog.
        links = (("skill_active", "digest"), ("skill_pins", "digest"),
                 ("skill_proposals", "digest"), ("skill_proposals", "parent"), ("skill_audit", "digest"))
        expected_tables = {"skill_versions", "skill_files"} | {table for table, _ in links}
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        present = tables & expected_tables
        if not present:
            return 0
        if present != expected_tables or db.execute(
            "SELECT 1 FROM skill_files f LEFT JOIN skill_versions v "
            "ON v.scope=f.scope AND v.digest=f.digest WHERE v.digest IS NULL LIMIT 1"
        ).fetchone():
            raise Rejected("SKILL_INTEGRITY")
        for table, column in links:
            # SQL identifiers come only from the fixed catalog schema above.
            include = "r.parent IS NOT NULL AND " if column == "parent" else ""
            if db.execute(
                f"SELECT 1 FROM {table} r LEFT JOIN skill_versions v "
                f"ON v.scope=r.scope AND v.digest=r.{column} AND v.skill=r.skill "
                f"WHERE {include}v.digest IS NULL LIMIT 1"
            ).fetchone():
                raise Rejected("SKILL_INTEGRITY")
        checked = 0
        for scope, skill, digest in db.execute("SELECT scope,skill,digest FROM skill_versions"):
            # Recalled packages remain non-loadable; checking their bytes does
            # not change revocation, active versions, or existing Run bindings.
            manifest, _ = SkillRegistry._artifact(db, _name(scope), _digest(digest), _name(skill), verify_revoked=True)
            for dependency, target in manifest["dependencies"].items():
                if not db.execute(
                    "SELECT 1 FROM skill_versions WHERE scope=? AND digest=? AND skill=?",
                    (scope, target, dependency),
                ).fetchone():
                    raise Rejected("SKILL_INTEGRITY")
            checked += 1
        return checked

    def _graph(self, db, scope, digest, skill=None):
        artifacts = {}
        stack = set()
        by_name = {}
        total_bytes = 0

        def visit(key, expected):
            nonlocal total_bytes
            if key in stack:
                raise Rejected("SKILL_DEPENDENCY_CYCLE")
            if key in artifacts:
                if expected is not None and artifacts[key][0]["id"] != expected:
                    raise Rejected("SKILL_DEPENDENCY_CONFLICT")
                return
            if len(stack) + len(artifacts) >= _MAX_DEPENDENCIES:
                raise Rejected("SKILL_DEPENDENCY_LIMIT")
            manifest, files = self._artifact(db, scope, key, expected)
            total_bytes += sum(len(body) for body in files.values())
            if total_bytes > _MAX_GRAPH_BYTES:
                raise Rejected("SKILL_DEPENDENCY_LIMIT")
            name = manifest["id"]
            if name in by_name:
                # Multiple versions of one name are ambiguous even when pinned.
                code = "SKILL_DEPENDENCY_CYCLE" if by_name[name] in stack else "SKILL_DEPENDENCY_CONFLICT"
                raise Rejected(code)
            by_name[name] = key
            stack.add(key)
            for dep_name, dep_digest in manifest["dependencies"].items():
                visit(dep_digest, dep_name)
            stack.remove(key)
            artifacts[key] = (manifest, files)

        visit(digest, skill)
        return artifacts

    def register(self, actor, scope, manifest, files, *, expected_digest):
        self._auth(actor, scope, "skill.register")
        manifest = _manifest(manifest)
        files = _files(manifest, files)
        digest = _hash_package(manifest, files)
        if digest != _digest(expected_digest):
            raise Rejected("SKILL_INTEGRITY")
        with self.store.transaction() as db:
            old = db.execute("SELECT digest FROM skill_versions WHERE scope=? AND skill=? AND version=?",
                             (scope, manifest["id"], manifest["version"])).fetchone()
            if old:
                if old["digest"] != digest:
                    raise Rejected("SKILL_VERSION_CONFLICT")
                self._graph(db, scope, digest, manifest["id"])
                return digest
            db.execute("INSERT INTO skill_versions(scope,skill,version,digest,manifest) VALUES(?,?,?,?,?)",
                       (scope, manifest["id"], manifest["version"], digest, canonical(manifest)))
            db.executemany("INSERT INTO skill_files VALUES(?,?,?,?)",
                           ((scope, digest, path, body) for path, body in files.items()))
            self._graph(db, scope, digest, manifest["id"])
            self._audit(db, scope, manifest["id"], "register", actor, digest, {})
        return digest

    @staticmethod
    def _active(db, scope, skill):
        row = db.execute("SELECT digest FROM skill_active WHERE scope=? AND skill=?", (scope, skill)).fetchone()
        return row["digest"] if row else None

    @staticmethod
    def _set_active(db, scope, skill, digest):
        db.execute("INSERT INTO skill_active VALUES(?,?,?) ON CONFLICT(scope,skill) DO UPDATE SET digest=excluded.digest",
                   (scope, skill, digest))

    def propose(self, actor, scope, skill, digest, *, suite_digest, objective):
        self._auth(actor, scope, "skill.propose")
        proposal = uuid4().hex
        _digest(suite_digest)
        _text(objective)
        with self.store.transaction() as db:
            self._graph(db, scope, _digest(digest), _name(skill))
            parent = self._active(db, scope, skill)
            if parent == digest:
                raise Rejected("SKILL_ALREADY_ACTIVE")
            db.execute("""INSERT INTO skill_proposals VALUES(?,?,?,?,?,?,?,?,NULL,NULL,'pending')""",
                       (scope, proposal, skill, digest, parent, suite_digest, objective, actor.subject))
            self._audit(db, scope, skill, "propose", actor, digest, {"proposal": proposal, "parent": parent})
        return proposal

    @staticmethod
    def _proposal(db, scope, proposal):
        row = db.execute("SELECT * FROM skill_proposals WHERE scope=? AND id=?",
                         (scope, _name(proposal))).fetchone()
        if row is None:
            raise Rejected("SKILL_PROPOSAL_NOT_FOUND")
        return row

    def inspect_proposal(self, actor, scope, proposal):
        self._auth(actor, scope, "skill.inspect")
        with self.store.read_snapshot() as db:
            return dict(self._proposal(db, scope, proposal))

    def review(self, actor, scope, proposal, *, suite_digest, result_digest, candidate_digest, baseline_digest, passed):
        self._auth(actor, scope, "skill.review")
        _digest(result_digest)
        if type(passed) is not bool:
            raise Rejected("INVALID_SKILL_EVALUATION")
        with self.store.transaction() as db:
            row = self._proposal(db, scope, proposal)
            if (row["proposer"] == actor.subject or row["decision"] != "pending"
                    or row["suite"] != _digest(suite_digest)
                    or row["digest"] != _digest(candidate_digest)
                    or row["parent"] != baseline_digest):
                raise Rejected("SKILL_REVIEW_INVALID")
            self._graph(db, scope, row["digest"], row["skill"])
            db.execute("UPDATE skill_proposals SET reviewer=?,result=?,decision=? WHERE scope=? AND id=?",
                       (actor.subject, result_digest, "passed" if passed else "failed", scope, proposal))
            self._audit(db, scope, row["skill"], "review", actor, row["digest"],
                        {"proposal": proposal, "result": result_digest, "passed": passed})

    @staticmethod
    def _required(artifacts):
        return {cap for manifest, _ in artifacts.values() for cap in manifest["requires"]}

    def promote(self, actor, scope, proposal):
        self._auth(actor, scope, "skill.promote")
        with self.store.transaction() as db:
            row = self._proposal(db, scope, proposal)
            if row["decision"] != "passed" or row["proposer"] == actor.subject:
                raise Rejected("SKILL_PROMOTION_DENIED")
            if self._active(db, scope, row["skill"]) != row["parent"]:
                raise Rejected("SKILL_ACTIVE_CHANGED")
            candidate = self._graph(db, scope, row["digest"], row["skill"])
            baseline = self._graph(db, scope, row["parent"], row["skill"]) if row["parent"] else {}
            if self._required(candidate) - self._required(baseline):
                self._auth(actor, scope, "skill.expand")
            self._set_active(db, scope, row["skill"], row["digest"])
            db.execute("UPDATE skill_proposals SET decision='promoted' WHERE scope=? AND id=?", (scope, proposal))
            self._audit(db, scope, row["skill"], "promote", actor, row["digest"],
                        {"proposal": proposal, "parent": row["parent"]})
        return row["digest"]

    def rollback(self, actor, scope, skill, *, digest, expected_active):
        self._auth(actor, scope, "skill.rollback")
        _name(skill)
        _digest(digest)
        _digest(expected_active)
        with self.store.transaction() as db:
            if self._active(db, scope, skill) != expected_active:
                raise Rejected("SKILL_ACTIVE_CHANGED")
            self._graph(db, scope, digest, skill)
            if not db.execute("""SELECT 1 FROM skill_audit WHERE scope=? AND skill=? AND digest=?
                              AND action='promote'""", (scope, skill, digest)).fetchone():
                raise Rejected("SKILL_ROLLBACK_NOT_APPROVED")
            self._set_active(db, scope, skill, digest)
            self._audit(db, scope, skill, "rollback", actor, digest, {"previous": expected_active})
        return digest

    def apply_recovery_authority(self, actor, active):
        """Deny old copies of revoked or unknown packages before publication.

        Called only for a private restore while the active Store is locked.
        Current artifacts, pointers and approvals are never imported.
        """
        self.store._authorize(actor, "checkpoint.restore", "system")
        has_catalog = active.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='skill_versions'").fetchone()
        with self.store.transaction() as restored:
            history = restored.execute("SELECT scope,skill,version,digest FROM skill_versions WHERE revoked=0").fetchall()
            for scope, skill, version, digest in history:
                current = active.execute("SELECT skill,version,revoked FROM skill_versions WHERE scope=? AND digest=?",
                                         (scope, digest)).fetchone() if has_catalog else None
                if current is not None and (current["skill"], current["version"]) != (skill, version):
                    raise Rejected("SKILL_RECOVERY_AUTHORITY_CONFLICT")
                if current is None or current["revoked"] != 0:
                    restored.execute("UPDATE skill_versions SET revoked=1 WHERE scope=? AND digest=?",
                                     (scope, digest))

    def revoke(self, actor, scope, skill, digest, *, reason):
        self._auth(actor, scope, "skill.revoke")
        _name(skill)
        _digest(digest)
        _text(reason)
        with self.store.transaction() as db:
            updated = db.execute("UPDATE skill_versions SET revoked=1 WHERE scope=? AND digest=? AND skill=? AND revoked=0",
                                 (scope, digest, skill)).rowcount
            if not updated:
                raise Rejected("SKILL_PACKAGE_MISSING_OR_REVOKED")
            self._audit(db, scope, skill, "revoke", actor, digest, {"reason": reason})

    def _verify_runtime(self, actor, scope, runtime, artifacts):
        if any(runtime not in manifest["runtimes"] for manifest, _ in artifacts.values()):
            raise Rejected("SKILL_RUNTIME_UNSUPPORTED")
        for capability in self._required(artifacts):
            self._auth(actor, scope, "capability:" + capability)

    def inspect_version(self, actor, scope, digest):
        self._auth(actor, scope, "skill.inspect")
        digest = _digest(digest)
        with self.store.read_snapshot() as db:
            row = db.execute("""SELECT skill,version,revoked FROM skill_versions
                                WHERE scope=? AND digest=?""", (scope,digest)).fetchone()
            if row is None:
                raise Rejected("SKILL_PACKAGE_MISSING")
            selected = self._active(db, scope, row["skill"]) == digest
            status = "REVOKED" if row["revoked"] else "ACTIVE" if selected else "REGISTERED"
            if not row["revoked"]:
                self._graph(db, scope, digest, row["skill"])
            return {"skillId":row["skill"], "version":row["version"], "digest":digest,
                    "status":status, "selectedDefault":selected,
                    "packageIntegrity":"NOT_CHECKED" if row["revoked"] else "VERIFIED",
                    "nativeLoad":"NOT_TESTED"}

    def catalog(self, actor, scope):
        self._auth(actor, scope, "skill.inspect")
        with self.store.read_snapshot() as db:
            rows = db.execute(
                "SELECT active.skill,active.digest,ver.version,ver.revoked FROM skill_active active "
                "JOIN skill_versions ver ON ver.scope=active.scope AND ver.digest=active.digest "
                "WHERE active.scope=? ORDER BY active.skill LIMIT 1000", (scope,))
            return [dict(row) for row in rows]

    def pin(self, actor, scope, run, skill, *, runtime, grant_revision=0):
        self._auth(actor, scope, "skill.pin")
        _name(runtime)
        self.store._authorize(actor, "skill.use", "run/" + _name(run))
        _name(skill)
        if type(grant_revision) is not int or grant_revision < 0:
            raise Rejected("INVALID_SKILL_GRANT_REVISION")
        with self.store.transaction() as db:
            saved = db.execute("SELECT * FROM skill_pins WHERE scope=? AND run=? AND skill=?",
                               (scope, run, skill)).fetchone()
            if saved and saved["runtime"] != runtime:
                raise Rejected("SKILL_BINDING_CONFLICT")
            digest = saved["digest"] if saved else self._active(db, scope, skill)
            if digest is None:
                raise Rejected("SKILL_NOT_INSTALLED")
            artifacts = self._graph(db, scope, digest, skill)
            self._verify_runtime(actor, scope, runtime, artifacts)
            if saved:
                grant_revision = saved["revision"]
            else:
                db.execute("INSERT INTO skill_pins VALUES(?,?,?,?,?,?)",
                           (scope, run, skill, digest, runtime, grant_revision))
                self._audit(db, scope, skill, "pin", actor, digest,
                            {"run": run, "runtime": runtime, "grantRevision": grant_revision})
            return SkillBinding(skill, digest, artifacts[digest][0]["entry"], run, scope, runtime,
                                grant_revision, self.store.instance(db))

    def dispatch_bindings(self, actor, scope, run, required, *, runtime, connection):
        """Check immutable pins under the dispatch transaction, never auto-install a skill."""
        self._auth(actor,scope,"skill.load")
        self.store._authorize(actor,"skill.use","run/" + _name(run))
        _name(runtime)
        verified = []
        for skill in required:
            saved = connection.execute("SELECT * FROM skill_pins WHERE scope=? AND run=? AND skill=?",
                                       (scope,run,_name(skill))).fetchone()
            if not saved:
                raise Rejected("SKILL_BINDING_NOT_FOUND")
            if saved["runtime"] != runtime:
                raise Rejected("SKILL_RUNTIME_UNSUPPORTED")
            artifacts = self._graph(connection,scope,saved["digest"],skill)
            self._verify_runtime(actor,scope,runtime,artifacts)
            verified.append((skill,saved["digest"]))
        return tuple(verified)

    def load_resource(self, actor, scope, run, skill, resource, *, dependency=None):
        self._auth(actor, scope, "skill.load")
        self.store._authorize(actor, "skill.use", "run/" + _name(run))
        _name(skill)
        _path(resource)
        with self.store.transaction() as db:
            saved = db.execute("SELECT * FROM skill_pins WHERE scope=? AND run=? AND skill=?",
                               (scope, run, skill)).fetchone()
            if not saved:
                raise Rejected("SKILL_BINDING_NOT_FOUND")
            artifacts = self._graph(db, scope, saved["digest"], skill)
            self._verify_runtime(actor, scope, saved["runtime"], artifacts)
            target = saved["digest"]
            if dependency is not None:
                target = next((key for key, (manifest, _) in artifacts.items()
                               if manifest["id"] == _name(dependency)), None)
                if target is None:
                    raise Rejected("SKILL_DEPENDENCY_NOT_FOUND")
            files = artifacts[target][1]
            if resource not in files:
                raise Rejected("SKILL_RESOURCE_NOT_FOUND")
            return files[resource]

    def _document_binding_graph(self, db, actor, binding):
        if self.store.instance(db) != binding.store_instance:
            raise Rejected("STORE_INSTANCE_CHANGED")
        saved = db.execute("SELECT * FROM skill_pins WHERE scope=? AND run=? AND skill=?",
                           (binding.scope, binding.run, binding.skill)).fetchone()
        if saved is None or (saved["digest"], saved["runtime"], saved["revision"]) != (
            binding.digest, binding.runtime, binding.grant_revision
        ):
            raise Rejected("SKILL_BINDING_CONFLICT")
        artifacts = self._graph(db, binding.scope, binding.digest, binding.skill)
        if artifacts[binding.digest][0]["entry"] != binding.entry:
            raise Rejected("SKILL_BINDING_CONFLICT")
        self._verify_runtime(actor, binding.scope, binding.runtime, artifacts)
        return artifacts

    @contextmanager
    def stage_document_skill(self, actor, binding, *, scratch):
        """Yield an ephemeral text-only copy for a trusted host; never run or install it."""
        if type(binding) is not SkillBinding:
            raise Rejected("SKILL_BINDING_CONFLICT")
        self._auth(actor, binding.scope, "skill.load")
        self.store._authorize(actor, "skill.use", "run/" + _name(binding.run))
        _name(binding.skill)
        scratch = Path(scratch)
        if not scratch.is_absolute() or not scratch.is_dir() or scratch.resolve() != scratch:
            raise Rejected("SKILL_STAGING_ROOT_INVALID")
        with self.store.transaction() as db:
            artifacts = self._document_binding_graph(db, actor, binding)
        for manifest, files in artifacts.values():
            _check_document_package(manifest, files)
        with TemporaryDirectory(prefix="slp-document-skill-",dir=scratch) as work:
            root = Path(work)
            for digest, (_, files) in artifacts.items():
                for name, raw in files.items():
                    destination = root/digest/name
                    destination.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                    with destination.open("xb") as output:
                        output.write(raw)
            dependencies = tuple(sorted((manifest["id"],root/digest/manifest["entry"])
                                        for digest,(manifest,_) in artifacts.items() if digest != binding.digest))
            # Copy outside the transaction, then recheck the exact pin and
            # every dependency's digest/revocation before handing off the copy.
            # This is a point-in-time check, not a lease for future use.
            with self.store.transaction() as db:
                self._document_binding_graph(db, actor, binding)
            yield StagedSkill(binding,root,root/binding.digest/binding.entry,dependencies)


def inspect_task_pins(store, actor, stream, scope, target):
    """Owner-only view; optionally hash one exact pin, never expose payloads."""
    base = {"taskId","attempt","generation","sequence","storeInstance"}
    fields = set(target)
    verifying = fields == base | {"verifySkill","verifyDigest"}
    if not verifying and fields != base:
        raise Rejected("VALIDATION")
    selected = (_name(target["verifySkill"]),_digest(target["verifyDigest"])) if verifying else None
    from .kernel import identifier
    task_id = identifier(target["taskId"])
    run = identifier(stream.removeprefix("run/"))
    store._authorize(actor,"skill.inspect_task",stream)
    if scope is None:
        raise Rejected("SKILL_HOST_UNCONFIGURED")
    store._authorize(actor,"skill.inspect","skills/" + _name(scope))
    if (not _valid(re.compile(r"[a-f0-9]{32}\Z"),target["storeInstance"])
            or any(type(target[k]) is not int or target[k] < 0 for k in ("attempt","generation","sequence"))):
        raise Rejected("VALIDATION")

    with store.read_snapshot() as db:
        snap = store.snapshot(actor,stream,include_instance=True,connection=db,owner_only=True)
        if snap["storeInstance"] != target["storeInstance"]:
            raise Rejected("STORE_INSTANCE_CHANGED")
        task = snap["state"].get("tasks",{}).get(task_id)
        if task is None:
            raise Rejected("NOT_FOUND")
        if ((snap["sequence"],snap["generation"],task.get("attempt")) !=
                (target["sequence"],target["generation"],target["attempt"])):
            raise Rejected("SKILL_TARGET_CHANGED")
        required = task.get("requiredSkills")
        if required is None:
            raise Rejected("SKILL_REQUIREMENTS_UNVERIFIED")
        _list(required,_name,16)
        if selected and selected[0] not in required:
            raise Rejected("SKILL_TARGET_CHANGED")
        count = db.execute("""SELECT count(*) FROM sqlite_master WHERE type='table'
                              AND name IN ('skill_versions','skill_pins','skill_active')""").fetchone()[0]
        result = []
        for skill in required:
            item = {"skillId":skill,"state":"REGISTRY_UNAVAILABLE","version":None,"digest":None,
                    "runtime":None,"packageIntegrity":"NOT_CHECKED","nativeLoad":"NOT_TESTED"}
            if count == 3:
                pin = db.execute("SELECT digest,runtime FROM skill_pins WHERE scope=? AND run=? AND skill=?",
                                 (scope,run,skill)).fetchone()
                digest = pin["digest"] if pin else SkillRegistry._active(db,scope,skill)
                item["state"] = "NOT_INSTALLED" if digest is None else "PACKAGE_MISSING"
                if _valid(_DIGEST,digest):
                    row = db.execute("""SELECT version,revoked FROM skill_versions
                                         WHERE scope=? AND skill=? AND digest=?""", (scope,skill,digest)).fetchone()
                    if row is not None and _valid(_VERSION,row["version"]) and len(row["version"]) <= 64:
                        item.update(version=row["version"],digest=digest,
                                    runtime=pin["runtime"] if pin and _valid(_NAME,pin["runtime"]) else None,
                                    state="REVOKED" if row["revoked"] else "PINNED" if pin else "UNPINNED_DEFAULT")
            if selected and selected[0] == skill:
                if item["state"] != "PINNED" or item["digest"] != selected[1]:
                    raise Rejected("SKILL_TARGET_CHANGED")
                try:
                    artifacts = SkillRegistry(store,initialize=False)._graph(db,scope,selected[1],skill)
                except Rejected as exc:
                    item.update(packageIntegrity="FAILED", integrityReason=dispatch_block_reason(exc))
                else:
                    item.update(packageIntegrity="VERIFIED",
                                declaredRuntime="SUPPORTED" if all(item["runtime"] in manifest["runtimes"]
                                    for manifest,_ in artifacts.values()) else "UNSUPPORTED")
            result.append(item)
        return {**target,"run":run,"skills":result}
