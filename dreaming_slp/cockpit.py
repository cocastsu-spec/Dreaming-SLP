"""Read-only Cockpit CLI interoperability; no vendor code or credential access."""
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
import hmac
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
from threading import Thread

from .accounts import Observation, select
from .migration import leased_move_holds_account, leased_move_holds_dispatch, require_current_migration_source
from .providers import Binding, Leases
from .store import Rejected, canonical

_MAX = 64 * 1024
_LABEL = re.compile(r"[a-zA-Z0-9_-]{1,80}\Z")
_CAPTURE_FAILURES = frozenset({"stale","failed","unavailable","invalid_response","account_mismatch",
                              "freshness_unknown","quota_unknown","cli_unavailable","timeout","refresh_required"})
_ACCOUNT = re.compile(r"[a-zA-Z0-9_.@:-]{1,180}\Z")


@dataclass(frozen=True)
class QuotaWindow:
    name: str
    remaining_percent: int
    reset_at: int | None


@dataclass(frozen=True)
class QuotaReceipt:
    alias: str
    state: str
    allowance: int | None = None
    observed_at: int | None = None
    reset_at: int | None = None
    windows: tuple[QuotaWindow, ...] = ()
    _account_id: str | None = field(default=None, repr=False, compare=False)

    def observation(self, *, models, priority, excluded=False):
        earliest_reset = min((w.reset_at for w in self.windows if w.reset_at is not None), default=None)
        complete = {w.name for w in self.windows} == {"hourly","weekly"}
        return Observation(self.alias, "codex", frozenset(models), priority,
                           self.allowance if self.state == "available" and complete else None,
                           self.observed_at, excluded=excluded, refresh_at=earliest_reset)

    def summary(self, *, now, maximum_age=120):
        """Read only. A reset becomes a refresh hint, never new quota."""
        if type(now) is not int or now < 0 or type(maximum_age) is not int or not 0 <= maximum_age <= 86400:
            raise Rejected("VALIDATION")
        age = None if self.observed_at is None or self.observed_at > now else now - self.observed_at
        state = self.state
        if state == "available":
            state = "freshness_unknown" if age is None else "stale" if age > maximum_age else "available"
            if state == "available" and any(w.reset_at is not None and now >= w.reset_at for w in self.windows):
                state = "refresh_required"
            elif state == "available" and {w.name for w in self.windows} != {"hourly","weekly"}:
                state = "partial"
        return {"alias":self.alias,"source":"cockpit","state":state,"observedAt":self.observed_at,
                "ageSeconds":age,"windows":[{"name":w.name,"remainingPercent":w.remaining_percent,"resetAt":w.reset_at}
                                           for w in self.windows],
                "needsRefresh":state != "available"}


@dataclass(frozen=True)
class CockpitCandidate:
    """Current policy plus an independently established account login verdict."""
    alias: str
    account_id: str = field(repr=False)
    models: frozenset[str]
    priority: int
    authenticated: bool
    excluded: bool = False

    def __post_init__(self):
        if (not isinstance(self.alias,str) or not _LABEL.fullmatch(self.alias) or
                not isinstance(self.account_id,str) or not _ACCOUNT.fullmatch(self.account_id) or
                self.account_id.startswith("-") or not isinstance(self.models,frozenset) or
                len(self.models)>80 or any(not isinstance(model,str) or not model or len(model)>120 for model in self.models) or
                type(self.priority) is not int or not 0<=self.priority<=10000 or
                type(self.authenticated) is not bool or type(self.excluded) is not bool):
            raise Rejected("VALIDATION")


class QuotaCache:
    """A trusted writer persists only redacted observations for one local viewer."""
    def __init__(self, store, *, initialize=True):
        self.store = store
        if not initialize:
            return
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS cockpit_quota_view (
                viewer TEXT NOT NULL, alias TEXT NOT NULL, observed_at INTEGER NOT NULL,
                windows TEXT NOT NULL, PRIMARY KEY(viewer,alias))""")
            fields = {row["name"] for row in db.execute("PRAGMA table_info(cockpit_quota_view)")}
            for name,sql_type in (("source_instance","TEXT"),("account_tag","TEXT"),
                                  ("check_started_ns","INTEGER"),("check_state","TEXT")):
                if name not in fields:
                    db.execute(f"ALTER TABLE cockpit_quota_view ADD COLUMN {name} {sql_type}")

    @staticmethod
    def _scope(viewer):
        if not isinstance(viewer,str) or not _LABEL.fullmatch(viewer):
            raise Rejected("VALIDATION")
        return "quota/"+viewer

    @staticmethod
    def _tag(instance, account_id):
        return hmac.digest(bytes.fromhex(instance), account_id.encode("ascii"), "sha256").hex()

    @staticmethod
    def _check_capture_stamp(started_ns):
        if type(started_ns) is not int or not 0 < started_ns <= 2**63-1:
            raise Rejected("VALIDATION")

    @staticmethod
    def _mark_check(db, viewer, alias, started_ns, state):
        # If two timestamps ever tie, prefer successful confirmation.
        db.execute("""UPDATE cockpit_quota_view SET check_started_ns=?,check_state=? WHERE viewer=? AND alias=?
            AND (check_started_ns IS NULL OR check_started_ns<? OR (check_started_ns=? AND ?='confirmed'))""",
            (started_ns,state,viewer,alias,started_ns,started_ns,state))

    def record_check_failure(self, actor, viewer, *, alias, account_id, started_ns, state):
        self.store._authorize(actor,"quota.write",self._scope(viewer))
        if (not isinstance(alias,str) or not _LABEL.fullmatch(alias) or
                not isinstance(account_id,str) or not _ACCOUNT.fullmatch(account_id) or account_id.startswith("-") or
                not isinstance(state,str) or state not in _CAPTURE_FAILURES):
            raise Rejected("VALIDATION")
        self._check_capture_stamp(started_ns)
        with self.store.transaction() as db:
            instance = self.store.instance(db)
            exact = db.execute("""SELECT 1 FROM cockpit_quota_view
                                  WHERE viewer=? AND alias=? AND account_tag=? AND source_instance=?""",
                               (viewer,alias,self._tag(instance,account_id),instance)).fetchone()
            if exact:
                self._mark_check(db,viewer,alias,started_ns,state)

    def record(self, actor, viewer, receipt, *, now, started_ns=None):
        self.store._authorize(actor,"quota.write",self._scope(viewer))
        if (type(receipt) is not QuotaReceipt or not isinstance(receipt.alias,str) or not _LABEL.fullmatch(receipt.alias) or
            receipt.state!="available" or not isinstance(receipt._account_id,str) or
            not _ACCOUNT.fullmatch(receipt._account_id) or receipt._account_id.startswith("-") or
            type(now) is not int or type(receipt.observed_at) is not int or
            not 0<=receipt.observed_at<=now<=253402300799 or type(receipt.windows) is not tuple or
            not 1<=len(receipt.windows)<=2):
            raise Rejected("QUOTA_OBSERVATION_UNVERIFIED")
        if started_ns is not None:
            self._check_capture_stamp(started_ns)
        names=set()
        for window in receipt.windows:
            if (type(window) is not QuotaWindow or window.name not in ("hourly","weekly") or window.name in names or
                type(window.remaining_percent) is not int or not 0<=window.remaining_percent<=100 or
                (window.reset_at is not None and (type(window.reset_at) is not int or
                                                not receipt.observed_at<=window.reset_at<=253402300799))):
                raise Rejected("QUOTA_OBSERVATION_UNVERIFIED")
            names.add(window.name)
        windows=canonical([[w.name,w.remaining_percent,w.reset_at] for w in sorted(receipt.windows,key=lambda w:w.name)])
        with self.store.transaction() as db:
            instance = self.store.instance(db)
            tag = self._tag(instance,receipt._account_id)
            prior=db.execute("""SELECT observed_at,windows,account_tag,source_instance FROM cockpit_quota_view
                                WHERE viewer=? AND alias=?""",(viewer,receipt.alias)).fetchone()
            if prior and prior["source_instance"] == instance:
                if prior["account_tag"] != tag:
                    raise Rejected("QUOTA_ALIAS_ACCOUNT_MISMATCH")
                if receipt.observed_at < prior["observed_at"]:
                    raise Rejected("STALE_OBSERVATION")
                if receipt.observed_at == prior["observed_at"]:
                    if windows!=prior["windows"]:
                        raise Rejected("QUOTA_OBSERVATION_CONFLICT")
                    if started_ns is not None:
                        self._mark_check(db,viewer,receipt.alias,started_ns,"confirmed")
                    return
            elif not prior and db.execute("SELECT COUNT(*) FROM cockpit_quota_view WHERE viewer=?",
                                         (viewer,)).fetchone()[0]>=30:
                raise Rejected("CAPACITY")
            other = db.execute("""SELECT 1 FROM cockpit_quota_view WHERE viewer=? AND account_tag=? AND
                                  source_instance=? AND alias<>?""",(viewer,tag,instance,receipt.alias)).fetchone()
            if other:
                raise Rejected("QUOTA_ACCOUNT_ALIAS_CONFLICT")
            db.execute("""INSERT INTO cockpit_quota_view(viewer,alias,observed_at,windows,source_instance,account_tag)
                VALUES(?,?,?,?,?,?) ON CONFLICT(viewer,alias) DO UPDATE SET observed_at=excluded.observed_at,
                windows=excluded.windows,
                check_started_ns=CASE WHEN source_instance=excluded.source_instance THEN check_started_ns END,
                check_state=CASE WHEN source_instance=excluded.source_instance THEN check_state END,
                source_instance=excluded.source_instance,account_tag=excluded.account_tag""",
                       (viewer,receipt.alias,receipt.observed_at,windows,instance,tag))
            if started_ns is not None:
                self._mark_check(db,viewer,receipt.alias,started_ns,"confirmed")

    def overview(self, actor, viewer, *, now):
        self.store._authorize(actor,"quota.read",self._scope(viewer))
        if actor.subject!=viewer:
            raise Rejected("SCOPE_DENIED")
        with self.store.transaction() as db:
            instance = self.store.instance(db)
            rows=db.execute("""SELECT alias,observed_at,windows,source_instance,account_tag,check_state
                               FROM cockpit_quota_view WHERE viewer=? ORDER BY alias""",(viewer,)).fetchall()
        result = []
        for row in rows:
            current = row["source_instance"] == instance and row["account_tag"]
            receipt = (QuotaReceipt(row["alias"],"available",observed_at=row["observed_at"],
                        windows=tuple(QuotaWindow(*w) for w in json.loads(row["windows"])))
                       if current else QuotaReceipt(row["alias"],"account_unverified"))
            summary = receipt.summary(now=now)
            failure = row["check_state"] if current and row["check_state"] in _CAPTURE_FAILURES else None
            if failure:
                summary["lastCheckFailure"] = failure
                summary["needsRefresh"] = True
            result.append(summary)
        return result


    def preview_selection(self, actor, viewer, candidates, *, model, now, maximum_age=120, reserved=frozenset(),
                          connection=None, include_evidence=False):
        """Read-only planner input. No lease, login, migration, or provider turn."""
        self.store._authorize(actor,"quota.plan",self._scope(viewer))
        if (not isinstance(candidates,(tuple,list)) or len(candidates)>30 or
                not all(type(item) is CockpitCandidate for item in candidates) or
                len({item.alias for item in candidates})!=len(candidates) or
                len({item.account_id for item in candidates})!=len(candidates) or
                not isinstance(model,str) or not 0<len(model)<=120 or
                type(now) is not int or not 0<=now<=253402300799 or
                type(maximum_age) is not int or not 0<=maximum_age<=86400 or
                not isinstance(reserved,frozenset) or not reserved<={item.alias for item in candidates}):
            raise Rejected("VALIDATION")
        candidates = tuple(candidates)
        with (self.store.read_snapshot() if connection is None else nullcontext(connection)) as db:
            identity = db.execute("SELECT nonce FROM store_identity WHERE slot=1").fetchone()
            if not identity or not isinstance(identity[0], str) or not re.fullmatch(r"[0-9a-f]{32}", identity[0]):
                raise Rejected("QUOTA_STORE_UNAVAILABLE")
            instance = identity[0]
            rows = {row["alias"]:row for row in db.execute("""SELECT alias,source_instance,account_tag,
                windows,observed_at,check_state FROM cockpit_quota_view WHERE viewer=?""",(viewer,))}
        observed = []
        for candidate in candidates:
            row = rows.get(candidate.alias)
            verified = (row and row["source_instance"]==instance and
                        row["account_tag"]==self._tag(instance,candidate.account_id))
            windows = tuple(QuotaWindow(*w) for w in json.loads(row["windows"])) if verified else ()
            # A partial measurement cannot establish overall remaining quota.
            allowance = min(w.remaining_percent for w in windows) if {w.name for w in windows}=={"hourly","weekly"} else None
            earliest = min((w.reset_at for w in windows if w.reset_at is not None),default=None)
            observed.append(Observation(candidate.alias,"codex",candidate.models,candidate.priority,
                allowance,row["observed_at"] if verified else None, authenticated=candidate.authenticated,
                excluded=candidate.excluded,refresh_at=earliest,
                refresh_failed=bool(verified and row["check_state"]!="confirmed")))
        decision = select(observed,provider="codex",model=model,now=now,maximum_age=maximum_age,reserved=reserved)
        if not include_evidence:
            return decision
        by_alias = {row.account:row for row in observed}
        evidence = []
        for alias, reason in decision.reasons:
            row = by_alias[alias]
            original = row.observed_at if type(row.observed_at) is int and 0 <= row.observed_at <= now else None
            # This is an upper bound on cached freshness, not a lease or a
            # guarantee that usages, holds or account eligibility won't change.
            through = min(original+maximum_age,253402300799) if reason=="ELIGIBLE" and original is not None else None
            if through is not None and row.refresh_at is not None:
                through = min(through,row.refresh_at-1)
            evidence.append({"alias":alias,"reason":reason,"observedAt":original,"cachedThrough":through})
        return decision, evidence

    def preview_observed_reservations(self, actor, viewer, candidates, *, model, now, include_evidence=False):
        """Preview cached quota plus existing global holds; never reserve an account."""
        self.store._authorize(actor,"quota.plan",self._scope(viewer))
        if viewer!="human":
            raise Rejected("SCOPE_DENIED")
        with self.store.read_snapshot() as db:
            # Validate candidate identities before using any alias for a lookup.
            initial = self.preview_selection(actor,viewer,candidates,model=model,now=now,connection=db,
                                             include_evidence=include_evidence)
            baseline = initial[0] if include_evidence else initial
            tables = {row[0] for row in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
                AND name IN ('provider_leases','provider_moves')""")}
            if not tables:
                return initial,"NO_LEASE_LEDGER"
            reserved = set()
            # Do not reveal hold status for an alias whose identity and
            # eligibility could not already be verified by the quota policy.
            for alias,reason in baseline.reasons:
                if reason!="ELIGIBLE":
                    continue
                live_lease = "provider_leases" in tables and db.execute("""SELECT 1 FROM provider_leases
                    WHERE provider='codex' AND account=? AND expires>?""",(alias,now)).fetchone()
                migration_hold = "provider_moves" in tables and leased_move_holds_account(db,"codex",alias)
                if live_lease or migration_hold:
                    reserved.add(alias)
            decision = self.preview_selection(actor,viewer,candidates,model=model,now=now,
                                              reserved=frozenset(reserved),connection=db,
                                              include_evidence=include_evidence) if reserved else initial
            return decision,"OBSERVED_ONLY"


    def reserve_selection(self, actor, viewer, current, candidates, *, expected_attempt, expected_run_generation,
                          model, now, expires, maximum_age=120):
        """Reserve an alternate scoped to the Run; current carries the native session epoch."""
        if (viewer!="human" or type(current) is not Binding or current.provider!="codex" or type(expected_attempt) is not int or
                expected_attempt<1 or type(expected_run_generation) is not int or expected_run_generation<1 or
                not isinstance(candidates,(tuple,list)) or
                len(candidates)>30 or not all(type(item) is CockpitCandidate for item in candidates) or
                any(item.alias==current.account for item in candidates)):
            raise Rejected("VALIDATION")
        stream = "run/"+current.run
        self.store._authorize(actor,"quota.plan",self._scope(viewer))
        self.store._authorize(actor,"account.lease",stream)
        leases = Leases(self.store)
        leases._check_window(current,now,expires)
        aliases = frozenset(item.alias for item in candidates)
        with self.store.transaction() as db:
            leases._check_run(db,replace(current,generation=expected_run_generation))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_restore_fence'").fetchone() and db.execute(
                    "SELECT 1 FROM provider_restore_fence WHERE run=?",(current.run,)).fetchone():
                raise Rejected("MIGRATION_RESTORE_RECONCILIATION_REQUIRED")
            state = json.loads(db.execute("SELECT state FROM aggregates WHERE stream=?",(stream,)).fetchone()["state"])
            task = state.get("tasks",{}).get(current.task,{})
            if (task.get("attempt")!=expected_attempt or task.get("status") not in {"IN_PROGRESS","REVIEWING"} or
                    task.get("binding")!={key:getattr(current,key) for key in ("provider","thread","peer","worktree")}):
                raise Rejected("BINDING_MISMATCH")
            require_current_migration_source(db,current,expected_run_generation)
            if db.execute("""SELECT 1 FROM effects WHERE stream=? AND generation=? AND
                    state IN ('claimed','uncertain') AND
                    (json_extract(body,'$.taskId') IS NULL OR json_extract(body,'$.taskId')=?) LIMIT 1""",
                    (stream,expected_run_generation,current.task)).fetchone():
                raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")
            live = db.execute("SELECT * FROM provider_leases WHERE provider=? AND expires>?",
                              (current.provider,now)).fetchall()
            owned = [row for row in live if row["account"]!=current.account and
                     (row["run"],row["task"],row["peer"],row["generation"])==
                     (current.run,current.task,current.peer,expected_run_generation)]
            if len(owned)>1 or (owned and (owned[0]["holder"]!=actor.subject or owned[0]["account"] not in aliases or
                    (owned[0]["worktree"],owned[0]["thread"])!=(current.worktree,current.thread))):
                raise Rejected("MIGRATION_LEASE_UNAVAILABLE")
            pinned = owned[0]["account"] if owned else None
            blocked = {row["account"] for row in live if row["account"]!=pinned}
            if not pinned and leased_move_holds_dispatch(db,current.run,current.task,current.peer):
                raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")
            blocked.update(alias for alias in aliases if alias!=pinned and
                           leased_move_holds_account(db,current.provider,alias))
            if pinned:
                # Never reserve a second alternate on retry. An invalidated
                # reservation must be released through its exact receipt.
                blocked.update(aliases-{pinned})
            decision = self.preview_selection(actor,viewer,candidates,model=model,now=now,maximum_age=maximum_age,
                                              reserved=frozenset(blocked & aliases),connection=db)
            if decision.account is None:
                return decision,None
            chosen = replace(current,account=decision.account,generation=expected_run_generation)
            return decision,leases.acquire(actor,chosen,now=now,expires=expires,connection=db)


def _unique_pairs(pairs):
    result = {}
    for key,value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def parse_quota(raw, *, alias, expected_account_id):
    """Use the pinned Cockpit automation envelope and its capture timestamp."""
    if not isinstance(alias, str) or not _LABEL.fullmatch(alias):
        raise Rejected("VALIDATION")
    if (not isinstance(expected_account_id,str) or not _ACCOUNT.fullmatch(expected_account_id) or
        expected_account_id.startswith("-")):
        raise Rejected("VALIDATION")
    if not isinstance(raw, bytes) or len(raw) > _MAX:
        return QuotaReceipt(alias, "invalid_response")
    try:
        message = json.loads(raw,object_pairs_hook=_unique_pairs)
    except (ValueError, RecursionError):
        return QuotaReceipt(alias, "invalid_response")
    quota = message.get("quota") if isinstance(message, dict) else None
    if not isinstance(quota, dict) or message.get("platform") != "codex":
        return QuotaReceipt(alias, "invalid_response")
    if message.get("accountId") != expected_account_id:
        return QuotaReceipt(alias,"account_mismatch")
    status = quota.get("status")
    if status in ("stale", "failed", "unavailable"):
        return QuotaReceipt(alias, status)
    if status != "available":
        return QuotaReceipt(alias, "invalid_response")
    observed_at = quota.get("updatedAt")
    if type(observed_at) is not int or not 0 < observed_at <= 253402300799:
        return QuotaReceipt(alias, "freshness_unknown")
    data = quota.get("data")
    if not isinstance(data, dict):
        return QuotaReceipt(alias, "invalid_response")
    windows = []
    resets = []
    for window in ("hourly", "weekly"):
        if window not in data:
            continue
        limits = data[window]
        if not isinstance(limits, dict):
            return QuotaReceipt(alias, "quota_unknown")
        pct = limits.get("remainingPercent")
        reset_at = limits.get("resetAt")
        if type(pct) is not int or not 0 <= pct <= 100:
            return QuotaReceipt(alias, "quota_unknown")
        reset_at = reset_at if type(reset_at) is int and observed_at <= reset_at <= 253402300799 else None
        windows.append(QuotaWindow(window,pct,reset_at))
        if reset_at is not None and pct == 0:
            resets.append(reset_at)
    if not windows:
        return QuotaReceipt(alias, "quota_unknown")
    # Reset is a wake hint only; the next observation must confirm positive quota.
    return QuotaReceipt(alias, "available", min(w.remaining_percent for w in windows), observed_at,
                        max(resets) if resets else None,tuple(windows),_account_id=expected_account_id)


class CockpitQuota:
    def __init__(self, argv, *, directory, home, timeout=5):
        if (not isinstance(argv, (list,tuple)) or not argv or not all(isinstance(x,str) for x in argv) or
            not Path(argv[0]).is_absolute() or not Path(argv[0]).is_file() or type(timeout) not in (float,int) or not 0 < timeout <= 30):
            raise Rejected("INVALID_COCKPIT_CONFIG")
        self.argv = tuple(argv)
        self.directory, self.home, self.timeout = Path(directory), Path(home), timeout
        if not all(p.is_absolute() and p.is_dir() for p in (self.directory,self.home)):
            raise Rejected("INVALID_COCKPIT_CONFIG")

    def read(self, account_ref, *, alias):
        if (not isinstance(account_ref,str) or not _ACCOUNT.fullmatch(account_ref) or account_ref.startswith("-") or
            not isinstance(alias, str) or not _LABEL.fullmatch(alias)):
            raise Rejected("VALIDATION")
        env = {key: value for key,value in os.environ.items() if key.upper() in ("PATH","SYSTEMROOT","WINDIR","LANG")}
        env.update(HOME=str(self.home),USERPROFILE=str(self.home))
        try:
            process = subprocess.Popen([*self.argv,"account","quota","codex",account_ref,"--json"],cwd=self.directory,env=env,
                                       stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,shell=False)
        except OSError:
            return QuotaReceipt(alias,"cli_unavailable")
        buffer = Queue(maxsize=1)
        def capture():
            try:
                buffer.put_nowait(process.stdout.read(_MAX+1))
            except (OSError,ValueError):
                buffer.put_nowait(b"")
        reader = Thread(target=capture,daemon=True)
        reader.start()
        try:
            raw = buffer.get(timeout=self.timeout)
            if len(raw)>_MAX:
                return QuotaReceipt(alias,"invalid_response")
            if process.wait(timeout=self.timeout):
                return QuotaReceipt(alias,"cli_unavailable")
            return parse_quota(raw,alias=alias,expected_account_id=account_ref)
        except (Empty,subprocess.TimeoutExpired):
            return QuotaReceipt(alias,"timeout")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)
            reader.join(timeout=2)
            process.stdout.close()
