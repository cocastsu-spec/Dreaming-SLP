"""Durable browser profile, navigation policy, input fencing and artifact state.

This module is the host-side policy boundary, not a browser driver. Only the
trusted driver may supply native targets, call dispatch hooks or report bytes.
"""
from dataclasses import dataclass
from hashlib import sha256
from ipaddress import ip_address
from pathlib import Path
import json
import os
import re
import stat
from sqlite3 import IntegrityError
import time
from urllib.parse import urlsplit
from uuid import uuid4

from .file_identity import same_path_and_handle
from .store import Rejected, Store, canonical


_ID = re.compile(r"[a-zA-Z0-9_-]{1,100}\Z")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._ -]{0,99}\Z")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
_MAX_DOWNLOAD = 20 * 1024 * 1024
_MAX_CHUNK = 256 * 1024


def _id(value):
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise Rejected("VALIDATION")
    return value


def origin(url):
    """HTTP(S) origin with exact scheme, ASCII/punycode host and effective port."""
    if (not isinstance(url, str) or len(url) > 8192 or "\\" in url
            or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url)):
        raise Rejected("INVALID_URL")
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or any(ch in parsed.netloc for ch in ("%", "@")):
            raise ValueError
        host = parsed.hostname
        if not host or host.endswith("."):
            raise ValueError
        if ":" in host:
            host = "[" + str(ip_address(host)) + "]"
            if not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", parsed.netloc):
                raise ValueError
        else:
            raw_host = parsed.netloc.rsplit(":", 1)[0] if ":" in parsed.netloc else parsed.netloc
            if not raw_host or ":" in raw_host or parsed.netloc.endswith(":"):
                raise ValueError
            # Drivers report browser-canonical ASCII/punycode. Python's legacy
            # IDNA mapping otherwise differs from browser UTS #46 for some names.
            if not host.isascii():
                raise ValueError
            host = host.lower()
            labels = host.split(".")
            if len(host) > 253 or any(not _LABEL.fullmatch(label) for label in labels):
                raise ValueError
            # Avoid the browser's alternate IPv4 grammars (octal/abbreviated/hex).
            if labels[-1].isdigit() or re.fullmatch(r"0x[0-9a-f]*", labels[-1]):
                parsed_ip = ip_address(host)
                if str(parsed_ip) != host:
                    raise ValueError
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError
    except (ValueError, UnicodeError) as exc:
        raise Rejected("INVALID_URL") from exc
    default = 443 if parsed.scheme == "https" else 80
    return f"{parsed.scheme}://{host}" + (f":{port}" if port not in (None, default) else "")


def _safe_name(name):
    if (not isinstance(name, str) or not _NAME.fullmatch(name) or name.endswith((".", " "))
            or name.split(".", 1)[0].rstrip().lower() in _RESERVED):
        raise Rejected("UNSAFE_DOWNLOAD_NAME")
    return name


def _plain_path(path, *, directory, missing_allowed, rejection):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing_allowed:
            return None
        raise Rejected("DOWNLOAD_MISSING") from None
    except OSError as exc:
        raise Rejected(rejection) from exc
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise Rejected(rejection)
    return info


def _completed_digest(path, size):
    """Validate a bounded, stable regular file in the managed artifact store."""
    def signature(info):
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise Rejected("UNSAFE_DOWNLOAD_PATH")
        if info.st_size != size:
            raise Rejected("DOWNLOAD_INCOMPLETE")
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    if type(size) is not int or not 0 <= size <= _MAX_DOWNLOAD:
        raise Rejected("DOWNLOAD_INCOMPLETE")
    try:
        path_before = path.lstat()
        before = signature(path_before)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            handle_before = os.fstat(stream.fileno())
            opened = signature(handle_before)
            if not same_path_and_handle(path_before, handle_before):
                raise Rejected("DOWNLOAD_CHANGED")
            digest, remaining = sha256(), size
            while remaining:
                chunk = stream.read(min(remaining, _MAX_CHUNK))
                if not chunk:
                    raise Rejected("DOWNLOAD_INCOMPLETE")
                remaining -= len(chunk)
                digest.update(chunk)
            if (stream.read(1) or signature(os.fstat(stream.fileno())) != opened
                    or signature(path.lstat()) != before):
                raise Rejected("DOWNLOAD_CHANGED")
            return digest.hexdigest()
    except FileNotFoundError as exc:
        raise Rejected("DOWNLOAD_MISSING") from exc
    except OSError as exc:
        raise Rejected("DOWNLOAD_READ_FAILED") from exc


@dataclass(frozen=True)
class ProfileLease:
    profile_id: str
    host: str
    token: str
    generation: int
    storage_root: Path


@dataclass(frozen=True)
class TabLease:
    tab_id: str
    generation: int
    owner: str


class Browser:
    def __init__(self, store, root, *, clock=time.time):
        self.store = store
        self.root = Path(root).absolute()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.is_symlink() or self.root.resolve() != self.root:
            raise Rejected("UNSAFE_PROFILE_ROOT")
        self.clock = clock
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS browser_profiles(
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, host TEXT NOT NULL, origins TEXT NOT NULL,
                persistence INTEGER NOT NULL, retention_seconds INTEGER NOT NULL,
                token TEXT, generation INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS browser_tabs(
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, native_target TEXT NOT NULL, run_id TEXT NOT NULL,
                agent TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
                profile_generation INTEGER NOT NULL, last_origin TEXT NOT NULL, state TEXT NOT NULL,
                UNIQUE(profile,profile_generation,native_target))""")
            db.execute("""CREATE TABLE IF NOT EXISTS browser_downloads(
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, tab TEXT NOT NULL, generation INTEGER NOT NULL,
                filename TEXT NOT NULL, state TEXT NOT NULL, size INTEGER NOT NULL, digest TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS browser_control(
                tab TEXT NOT NULL, generation INTEGER NOT NULL, action TEXT NOT NULL,
                actor TEXT NOT NULL, previous_owner TEXT NOT NULL, new_owner TEXT NOT NULL,
                at INTEGER NOT NULL, PRIMARY KEY(tab,generation))""")
            self._restore_schema(db)

    @staticmethod
    def _restore_schema(db):
        db.execute("CREATE TABLE IF NOT EXISTS browser_restore_fences (profile TEXT PRIMARY KEY)")

    @staticmethod
    def _quarantine_form_claims(db, *, profile=None, tab=None, run=None):
        """An invalidated browser lease or stopped Run cannot answer a claimed form."""
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='browser_form_permits'").fetchone():
            db.execute("UPDATE browser_form_permits SET status='uncertain',token=NULL WHERE status='claimed' "
                       "AND (? IS NULL OR profile=?) AND (? IS NULL OR tab=?) AND (? IS NULL OR run=?)",
                       (profile,profile,tab,tab,run,run))

    @classmethod
    def fence_restored(cls, store, actor):
        """Fence copied browser metadata without opening or touching profile storage."""
        store._authorize(actor, "checkpoint.restore", "system")
        with store.transaction() as db:
            core = {"browser_profiles","browser_tabs","browser_downloads"}
            tables = {row[0] for row in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
                AND name IN ('browser_profiles','browser_tabs','browser_downloads','browser_form_permits')""")}
            if tables and not core <= tables:
                raise Rejected("BROWSER_CHECKPOINT_INCOMPLETE")
            profiles = unavailable = unresolved_forms = 0
            if tables:
                cls._restore_schema(db)
                db.execute("INSERT OR IGNORE INTO browser_restore_fences SELECT id FROM browser_profiles")
                profiles = db.execute("SELECT COUNT(*) FROM browser_restore_fences").fetchone()[0]
                db.execute("UPDATE browser_profiles SET token=NULL,generation=generation+1 WHERE token IS NOT NULL")
                db.execute("UPDATE browser_tabs SET state='closed',generation=generation+1 WHERE state='open'")
                db.execute("UPDATE browser_downloads SET state='interrupted' WHERE state='pending'")
                db.execute("UPDATE browser_downloads SET state='unavailable_after_restore' WHERE state='complete'")
                unavailable = db.execute("""SELECT COUNT(*) FROM browser_downloads
                    WHERE state='unavailable_after_restore'""").fetchone()[0]
            if "browser_form_permits" in tables:
                # A copied claim belongs to the old instance and closed tab.
                # It may already have reached the target: never reapprove it.
                cls._quarantine_form_claims(db)
                unresolved_forms = db.execute("SELECT COUNT(*) FROM browser_form_permits "
                                              "WHERE status='uncertain'").fetchone()[0]
            return {"browserProfilesNeedingReplacement":profiles,"browserArtifactsUnavailable":unavailable,
                    "browserFormWritesNeedingReview":unresolved_forms}

    @staticmethod
    def run_control_overview(store, actor, run, selection):
        """Read the current Run owner's browser control counts, never browser liveness."""
        with store.read_snapshot() as db:
            snap = store.snapshot(actor, "run/" + _id(run), connection=db,
                                  owner_only=True, include_instance=True)
            if selection["storeInstance"] != snap["storeInstance"]:
                raise Rejected("STORE_INSTANCE_CHANGED")
            if any(selection[key] != snap[key] for key in ("generation", "sequence")):
                raise Rejected("STALE_BROWSER_STATUS")
            tables = {row[0] for row in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
                AND name IN ('browser_profiles','browser_tabs')""")}
            if tables and len(tables) != 2:
                raise Rejected("BROWSER_STORE_UNAVAILABLE")
            agents = takeovers = 0
            if tables:
                agents, takeovers, invalid = db.execute("""
                    SELECT count(CASE WHEN t.owner=t.agent THEN 1 END),
                           count(CASE WHEN t.owner<>t.agent AND t.owner=p.owner THEN 1 END),
                           count(CASE WHEN t.owner<>t.agent AND t.owner<>p.owner THEN 1 END)
                    FROM browser_tabs t JOIN browser_profiles p ON t.profile=p.id
                          AND t.profile_generation=p.generation
                    WHERE t.run_id=? AND p.owner=? AND t.state='open' AND p.token IS NOT NULL
                    """, (run,actor.subject)).fetchone()
                if invalid:
                    raise Rejected("INVALID_CONTROL_STATE")
            info = {"run":run,"generation":snap["generation"],"sequence":snap["sequence"],
                    "storeInstance":snap["storeInstance"],"source":"RECORDED_CONTROL_ONLY",
                    "state":"RECORDED" if tables else "NOT_CONFIGURED","assignedActor":agents,
                    "ownerTakeover":takeovers,"nativeProcess":"NOT_TESTED"}
            # A host may project the one built-in contribution's metadata
            # after verifying the Run owner. This grants no browser actions.
            if "plugin.read@plugin/slp-browser" in actor.grants:
                from .plugins import Plugins
                info["pluginRegistry"] = None
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='plugin_routes'").fetchone():
                    try:
                        info["pluginRegistry"] = Plugins(store, initialize=False).readiness(
                            actor, "slp-browser", connection=db)
                    except Rejected as exc:
                        if str(exc) != "NOT_FOUND":
                            raise
            return info

    @staticmethod
    def _auth(actor, action, profile):
        Store._authorize(actor, "browser." + action, "profile/" + _id(profile))

    def _dir(self, profile):
        path = self.root / _id(profile)
        if self.root.is_symlink() or self.root.resolve() != self.root or path.resolve() != path:
            raise Rejected("UNSAFE_PROFILE_ROOT")
        return path

    def create_profile(self, actor, *, host, allowed_origins, persistence=True, retention_seconds=7*24*3600):
        Store._authorize(actor, "browser.create", "host/" + _id(host))
        if (not isinstance(allowed_origins, (tuple, list, set, frozenset))
                or not 1 <= len(allowed_origins) <= 100 or type(persistence) is not bool
                or type(retention_seconds) is not int or not 0 <= retention_seconds <= 365*24*3600):
            raise Rejected("VALIDATION")
        allowed = set()
        for url in allowed_origins:
            normalized = origin(url)
            parsed = urlsplit(url)
            if parsed.path not in {"", "/"} or parsed.query or parsed.fragment or "?" in url or "#" in url:
                raise Rejected("ORIGIN_ONLY")
            allowed.add(normalized)
        pid = str(uuid4())
        with self.store.transaction() as db:
            db.execute("INSERT INTO browser_profiles VALUES(?,?,?,?,?,?,NULL,0)",
                       (pid, actor.subject, host, canonical(sorted(allowed)), persistence, retention_seconds))
        return pid

    @staticmethod
    def _matching_profile(db, lease):
        if not isinstance(lease, ProfileLease):
            raise Rejected("VALIDATION")
        row = db.execute("SELECT * FROM browser_profiles WHERE id=? AND host=? AND token=? AND generation=?",
                         (lease.profile_id, lease.host, lease.token, lease.generation)).fetchone()
        if row is None:
            raise Rejected("STALE_PROFILE_LEASE")
        return row

    def open_profile(self, actor, *, profile, host):
        self._auth(actor, "open", profile)
        Store._authorize(actor, "browser.host", "host/" + _id(host))
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM browser_profiles WHERE id=? AND host=?", (profile, host)).fetchone()
            if row is None:
                raise Rejected("NOT_FOUND")
            if db.execute("SELECT 1 FROM browser_restore_fences WHERE profile=?", (profile,)).fetchone():
                raise Rejected("BROWSER_RESTORE_REQUIRES_NEW_PROFILE")
            if row["token"] is not None:
                raise Rejected("PROFILE_BUSY")
            # Nonpersistent profiles get a new directory each time, never personal Chrome storage.
            location = self._dir(profile)
            generation = row["generation"] + 1
            if not row["persistence"]:
                location /= f"generation-{generation}"
            location.mkdir(parents=True, exist_ok=True, mode=0o700)
            if location.resolve() != location or not location.is_dir():
                raise Rejected("UNSAFE_PROFILE_ROOT")
            token = str(uuid4())
            db.execute("UPDATE browser_profiles SET token=?,generation=? WHERE id=?", (token, generation, profile))
            return ProfileLease(profile, host, token, generation, location)

    def close_profile(self, actor, lease, *, process_exited):
        """Caller is the trusted host and must confirm that the exact process exited."""
        Store._authorize(actor, "browser.host", "host/" + _id(lease.host))
        self._auth(actor, "open", lease.profile_id)
        if process_exited is not True:
            raise Rejected("PROCESS_EXIT_UNCONFIRMED")
        with self.store.transaction() as db:
            self._matching_profile(db, lease)
            db.execute("UPDATE browser_tabs SET state='closed',generation=generation+1 WHERE profile=? AND state='open'",
                       (lease.profile_id,))
            db.execute("UPDATE browser_downloads SET state='interrupted' WHERE profile=? AND state='pending'",
                       (lease.profile_id,))
            self._quarantine_form_claims(db,profile=lease.profile_id)
            db.execute("UPDATE browser_profiles SET token=NULL WHERE id=?", (lease.profile_id,))

    @staticmethod
    def _route(profile, url):
        dest = origin(url)
        if dest not in json.loads(profile["origins"]):
            raise Rejected("ORIGIN_DENIED")
        return dest

    def open_tab(self, actor, *, profile_lease, native_target, run_id, url):
        self._auth(actor, "input", profile_lease.profile_id)
        _id(native_target)
        _id(run_id)
        with self.store.transaction() as db:
            profile = self._matching_profile(db, profile_lease)
            dest = self._route(profile, url)
            tab_id = str(uuid4())
            try:
                db.execute("INSERT INTO browser_tabs VALUES(?,?,?,?,?,?,1,?,?,'open')",
                           (tab_id, profile_lease.profile_id, native_target, run_id, actor.subject, actor.subject,
                            profile_lease.generation, dest))
            except IntegrityError as exc:
                raise Rejected("TARGET_ALREADY_BOUND") from exc
            return TabLease(tab_id, 1, actor.subject)

    def _tab(self, db, profile, lease, *, generation=True):
        if not isinstance(lease, TabLease):
            raise Rejected("VALIDATION")
        row = db.execute("""SELECT * FROM browser_tabs WHERE id=? AND profile=? AND profile_generation=?
                         AND state='open'""", (_id(lease.tab_id), profile["id"], profile["generation"])).fetchone()
        if row is None:
            raise Rejected("NOT_FOUND")
        if generation and (lease.generation != row["generation"] or lease.owner != row["owner"]):
            raise Rejected("STALE_INPUT_LEASE")
        return row

    def authorize_route(self, actor, *, profile_lease, tab_lease, url, event):
        """Call for every navigation, redirect and popup BEFORE browser dispatch."""
        self._auth(actor, "route", profile_lease.profile_id)
        if not isinstance(event, str) or event not in {"navigation", "redirect", "popup"}:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            profile = self._matching_profile(db, profile_lease)
            self._tab(db, profile, tab_lease, generation=False)
            return self._route(profile, url)

    def observe_navigation(self, actor, *, profile_lease, tab_lease, url):
        self._auth(actor, "route", profile_lease.profile_id)
        with self.store.transaction() as db:
            profile = self._matching_profile(db, profile_lease)
            tab = self._tab(db, profile, tab_lease, generation=False)
            dest = self._route(profile, url)
            db.execute("UPDATE browser_tabs SET last_origin=? WHERE id=?", (dest, tab["id"]))
            return dest

    def act(self, actor, *, profile_lease, tab_lease, current_url, dispatch):
        """Synchronous driver handoff, serialized with takeover and close.

        The trusted driver's dispatch must not enqueue a future input or reenter
        Browser. It must target the supplied native ID and acknowledge actual
        input delivery before returning. Re-check live URL before calling.
        """
        self._auth(actor, "input", profile_lease.profile_id)
        if not callable(dispatch):
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            profile = self._matching_profile(db, profile_lease)
            tab = self._tab(db, profile, tab_lease)
            if tab["owner"] != actor.subject:
                raise Rejected("SCOPE_DENIED")
            dest = self._route(profile, current_url)
            if dest != tab["last_origin"]:
                raise Rejected("ROUTE_NOT_OBSERVED")
            return dispatch(tab["native_target"])

    def close_tab(self, actor, *, profile_lease, tab_lease, close_native):
        """Fence the exact tab only after the trusted driver confirms closure."""
        self._auth(actor, "input", profile_lease.profile_id)
        if not callable(close_native):
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            profile = self._matching_profile(db, profile_lease)
            tab = self._tab(db, profile, tab_lease)
            if tab["owner"] != actor.subject:
                raise Rejected("SCOPE_DENIED")
            if close_native(tab["native_target"]) is not True:
                raise Rejected("BROWSER_TAB_EXIT_UNCONFIRMED")
            db.execute("UPDATE browser_tabs SET state='closed',generation=generation+1 WHERE id=?", (tab["id"],))
            db.execute("UPDATE browser_downloads SET state='interrupted' WHERE tab=? AND state='pending'", (tab["id"],))
            self._quarantine_form_claims(db,profile=profile["id"],tab=tab["id"])
            return {"status": "closed"}

    def _control(self, actor, profile_lease, tab_lease, action):
        self._auth(actor, "control", profile_lease.profile_id)
        with self.store.transaction() as db:
            profile = self._matching_profile(db, profile_lease)
            tab = self._tab(db, profile, tab_lease)
            if actor.subject != profile["owner"]:
                raise Rejected("SCOPE_DENIED")
            if action == "takeover":
                if tab["owner"] != tab["agent"] or tab["owner"] == actor.subject:
                    raise Rejected("INVALID_CONTROL_STATE")
                new_owner = actor.subject
            else:
                if tab["owner"] != actor.subject or tab["agent"] == actor.subject:
                    raise Rejected("INVALID_CONTROL_STATE")
                new_owner = tab["agent"]
            generation = tab["generation"] + 1
            db.execute("UPDATE browser_tabs SET owner=?,generation=? WHERE id=?", (new_owner, generation, tab["id"]))
            db.execute("INSERT INTO browser_control VALUES(?,?,?,?,?,?,?)",
                       (tab["id"], generation, action, actor.subject, tab["owner"], new_owner, int(self.clock())))
            # A partially written download started by the previous owner cannot finish under the new lease.
            db.execute("UPDATE browser_downloads SET state='interrupted' WHERE tab=? AND state='pending'", (tab["id"],))
            self._quarantine_form_claims(db,profile=profile["id"],tab=tab["id"])
            return TabLease(tab["id"], generation, new_owner)

    def control_status(self, actor, *, profile_lease, tab_lease, run_id, native_target):
        """Read the exact recorded control lease, without giving a caller input authority."""
        if not isinstance(profile_lease, ProfileLease):
            raise Rejected("VALIDATION")
        self._auth(actor, "read", profile_lease.profile_id)
        _id(run_id)
        _id(native_target)
        with self.store.read_snapshot() as db:
            profile = self._matching_profile(db, profile_lease)
            tab = self._tab(db, profile, tab_lease)
            if tab["run_id"] != run_id or actor.subject not in {profile["owner"],tab["agent"]}:
                raise Rejected("SCOPE_DENIED")
            if tab["native_target"] != native_target:
                raise Rejected("NATIVE_TARGET_MISMATCH")
            if tab["owner"] not in {profile["owner"],tab["agent"]}:
                raise Rejected("INVALID_CONTROL_STATE")
            return {"source":"recorded_control","profileGeneration":profile["generation"],
                    "tabGeneration":tab["generation"],
                    "controller":"assigned_actor" if tab["owner"]==tab["agent"] else "profile_owner_takeover",
                    "nativeProcess":"not_tested"}

    def take_over(self, actor, *, profile_lease, tab_lease):
        return self._control(actor, profile_lease, tab_lease, "takeover")

    def return_control(self, actor, *, profile_lease, tab_lease):
        return self._control(actor, profile_lease, tab_lease, "return")

    def _artifact_path(self, profile, item, *, pending, create=False):
        base = self._dir(profile) / "downloads"
        info = _plain_path(base, directory=True, missing_allowed=create, rejection="UNSAFE_DOWNLOAD_PATH")
        if info is None:
            base.mkdir(exist_ok=True, mode=0o700)
            _plain_path(base, directory=True, missing_allowed=False, rejection="UNSAFE_DOWNLOAD_PATH")
        if base.resolve() != base:
            raise Rejected("UNSAFE_DOWNLOAD_PATH")
        filename = ".part-" + _id(item["id"]) if pending else _id(item["id"]) + "-" + _safe_name(item["filename"])
        path = base / filename
        _plain_path(path, directory=False, missing_allowed=True, rejection="UNSAFE_DOWNLOAD_PATH")
        return path

    def begin_download(self, actor, *, profile_lease, tab_lease, url, filename):
        self._auth(actor, "download", profile_lease.profile_id)
        filename = _safe_name(filename)
        with self.store.transaction() as db:
            profile = self._matching_profile(db, profile_lease)
            tab = self._tab(db, profile, tab_lease)
            if actor.subject != tab["owner"]:
                raise Rejected("SCOPE_DENIED")
            self._route(profile, url)
            item = {"id": str(uuid4()), "filename": filename}
            part = self._artifact_path(profile["id"], item, pending=True, create=True)
            os.close(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            db.execute("INSERT INTO browser_downloads VALUES(?,?,?,?,?,'pending',0,NULL)",
                       (item["id"], profile["id"], tab["id"], tab["generation"], filename))
            return item["id"]

    def _pending(self, db, actor, profile_lease, tab_lease, download_id):
        self._auth(actor, "download", profile_lease.profile_id)
        profile = self._matching_profile(db, profile_lease)
        tab = self._tab(db, profile, tab_lease)
        if actor.subject != tab["owner"]:
            raise Rejected("SCOPE_DENIED")
        row = db.execute("""SELECT * FROM browser_downloads WHERE id=? AND profile=? AND tab=?
                         AND generation=? AND state='pending'""",
                         (_id(download_id), profile["id"], tab["id"], tab["generation"])).fetchone()
        if row is None:
            raise Rejected("DOWNLOAD_NOT_PENDING")
        return row

    def _verified_partial(self, row):
        path = self._artifact_path(row["profile"], row, pending=True)
        info = _plain_path(path, directory=False, missing_allowed=False, rejection="UNSAFE_DOWNLOAD_PATH")
        if info.st_size != row["size"] or info.st_nlink != 1:
            raise Rejected("DOWNLOAD_CHANGED")
        return path, info

    @staticmethod
    def _interrupt_download(db, download_id):
        db.execute("UPDATE browser_downloads SET state='interrupted' WHERE id=?", (download_id,))

    def interrupt_download(self, actor, *, profile_lease, tab_lease, download_id):
        """Fence one pending transfer; this confirms no native cancellation."""
        with self.store.transaction() as db:
            row = self._pending(db, actor, profile_lease, tab_lease, download_id)
            self._interrupt_download(db, row["id"])
            return {"id": row["id"], "state": "interrupted"}

    def append_download(self, actor, *, profile_lease, tab_lease, download_id, offset, data):
        if not isinstance(data, bytes) or not 0 < len(data) <= _MAX_CHUNK or type(offset) is not int:
            raise Rejected("VALIDATION")
        failure = None
        with self.store.transaction() as db:
            row = self._pending(db, actor, profile_lease, tab_lease, download_id)
            if offset != row["size"] or offset + len(data) > _MAX_DOWNLOAD:
                raise Rejected("DOWNLOAD_OFFSET_MISMATCH")
            flags = (os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
            try:
                path, identity = self._verified_partial(row)
                with os.fdopen(os.open(path, flags), "ab") as stream:
                    opened = os.fstat(stream.fileno())
                    if (not stat.S_ISREG(opened.st_mode) or not os.path.samestat(identity, opened) or
                            opened.st_size != offset or opened.st_nlink != 1):
                        raise Rejected("DOWNLOAD_CHANGED")
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                    final = _plain_path(path, directory=False, missing_allowed=False, rejection="UNSAFE_DOWNLOAD_PATH")
                    if final.st_size != offset + len(data) or final.st_nlink != 1 or not os.path.samestat(opened,final):
                        raise Rejected("DOWNLOAD_CHANGED")
            except (OSError, Rejected) as exc:
                # The failed write or flush may have left a prefix on disk.
                # Keep size at the last verified offset and fence this ID before
                # returning the failure. Recovery is an explicit new download.
                self._interrupt_download(db, download_id)
                failure = exc
            else:
                db.execute("UPDATE browser_downloads SET size=? WHERE id=?", (offset + len(data), download_id))
        if isinstance(failure, Rejected):
            raise failure
        if failure is not None:
            raise Rejected("DOWNLOAD_WRITE_FAILED") from failure
        return offset + len(data)

    def finish_download(self, actor, *, profile_lease, tab_lease, download_id, size, digest):
        if type(size) is not int or not 0 <= size <= _MAX_DOWNLOAD or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise Rejected("VALIDATION")
        failure = None
        with self.store.transaction() as db:
            row = self._pending(db, actor, profile_lease, tab_lease, download_id)
            if size != row["size"]:
                raise Rejected("DOWNLOAD_INCOMPLETE")
            try:
                part, _ = self._verified_partial(row)
                actual = _completed_digest(part,size)
            except Rejected as exc:
                self._interrupt_download(db, download_id)
                failure = exc
            else:
                if actual != digest:
                    raise Rejected("DOWNLOAD_DIGEST_MISMATCH")
                try:
                    target = self._artifact_path(row["profile"], row, pending=False)
                    os.link(part, target)  # Atomic publication to a new name; never overwrite.
                    part.unlink()
                except (OSError, Rejected):
                    # Do not expose a possibly published file without a
                    # committed receipt, and do not overwrite it on retry.
                    self._interrupt_download(db, download_id)
                    failure = Rejected("DOWNLOAD_PUBLICATION_FAILED")
                else:
                    db.execute("UPDATE browser_downloads SET state='complete',digest=? WHERE id=?", (digest, download_id))
                    return {"id": download_id, "size": size, "digest": digest, "name": row["filename"]}
        raise failure

    def download(self, actor, *, profile, download_id):
        self._auth(actor, "read", profile)
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM browser_downloads WHERE id=? AND profile=?",
                             (_id(download_id), profile)).fetchone()
            if row is None:
                raise Rejected("NOT_FOUND")
            public = {field: row[field] for field in ("id", "filename", "state", "size", "digest")}
            if row["state"] == "complete":
                target = self._artifact_path(profile, row, pending=False)
                if _completed_digest(target, row["size"]) != row["digest"]:
                    raise Rejected("DOWNLOAD_DIGEST_MISMATCH")
                public["artifact"] = row["id"]
            return public
