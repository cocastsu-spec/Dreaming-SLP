"""Persistent mapping from a Kernel assignment to a verified native provider target."""
from contextlib import nullcontext
from dataclasses import asdict, dataclass
import json
import re

from .effects import proven_unsent_launch
from .store import Rejected, canonical


_ID=re.compile(r"[a-zA-Z0-9_-]{1,120}\Z")
_PROVIDERS={"codex","claude","gemini","pi","omp","opencode","copilot","acp"}


@dataclass(frozen=True)
class NativeTarget:
    run: str
    task: str
    peer: str
    worktree: str
    host: str
    adapter: str
    provider: str
    agent: str
    thread: str
    attempt: int
    run_epoch: int

    def __post_init__(self):
        if (not all(isinstance(v,str) and bool(_ID.fullmatch(v)) for v in
                (self.run,self.task,self.peer,self.worktree,self.host,self.adapter,self.agent,self.thread))
                or not isinstance(self.provider,str) or self.provider not in _PROVIDERS
                or any(type(n) is not int or not 1<=n<=2**31-1 for n in (self.attempt,self.run_epoch))):
            raise Rejected("NATIVE_TARGET_INVALID")


_ACTIVITY = frozenset({"idle", "running", "closed", "initializing", "error", "unknown"})
_TURN = frozenset({"reported_active", "reported_none", "unknown"})
_UNRESOLVED = frozenset({"NOT_FOUND", "STALE_GENERATION", "NATIVE_BINDING_MISMATCH", "NATIVE_THREAD_AMBIGUOUS"})


@dataclass(frozen=True)
class NativeActivity:
    """A host observation, not a native completion or Stop acknowledgment."""

    target: NativeTarget
    status: str
    active_turn: str

    def __post_init__(self):
        if (not isinstance(self.target, NativeTarget) or not isinstance(self.status, str) or
                self.status not in _ACTIVITY or not isinstance(self.active_turn, str) or
                self.active_turn not in _TURN):
            raise Rejected("NATIVE_ACTIVITY_INVALID")


class NativeRegistry:
    def __init__(self, store, *, initialize=True):
        self.store=store
        if not initialize:
            return
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS native_targets(
                run TEXT NOT NULL,task TEXT NOT NULL,host TEXT NOT NULL,adapter TEXT NOT NULL,agent TEXT NOT NULL,
                record TEXT NOT NULL,state TEXT NOT NULL,PRIMARY KEY(run,task),UNIQUE(host,adapter,agent))""")
            # Non-unique so a legacy collision can be read and fenced without
            # guessing which of the previously recorded assignments owns it.
            db.execute("""CREATE INDEX IF NOT EXISTS native_thread_identity ON native_targets(
                host,json_extract(record,'$.provider'),json_extract(record,'$.thread'))""")

    def fence_restored_targets(self, actor):
        """Retain historical bindings without granting authority over live provider handles."""
        self.store._authorize(actor, "checkpoint.restore", "system")
        with self.store.transaction() as db:
            db.execute("UPDATE native_targets SET state='quarantined' WHERE state='active'")
            return db.execute("SELECT count(*) FROM native_targets WHERE state='quarantined'").fetchone()[0]

    @staticmethod
    def _assert_current(db,target,*,allow_stopping=False):
        run=db.execute("SELECT generation,state FROM aggregates WHERE stream=?",("run/"+target.run,)).fetchone()
        if not run or run["generation"]!=target.run_epoch:
            raise Rejected("STALE_GENERATION")
        state=json.loads(run["state"])
        task=state.get("tasks",{}).get(target.task,{})
        allowed={"IN_PROGRESS","REVIEWING"} | ({"STOPPING"} if allow_stopping else set())
        binding={"provider":target.provider,"thread":target.thread,"peer":target.peer,"worktree":target.worktree}
        if (state.get("stopped") or state.get("completed") or task.get("status") not in allowed or
            task.get("binding")!=binding or task.get("attempt")!=target.attempt):
            raise Rejected("NATIVE_BINDING_MISMATCH")

    @staticmethod
    def _thread_conflict(db,target):
        # Wrapper agent IDs can differ even when pointing at the same native
        # session. Include quarantined history so restore never reissues it.
        return db.execute("""SELECT 1 FROM native_targets WHERE host=?
                AND json_extract(record,'$.provider')=? AND json_extract(record,'$.thread')=?
                AND (run<>? OR task<>?) LIMIT 1""",
                (target.host,target.provider,target.thread,target.run,target.task)).fetchone() is not None

    def bind(self, actor, target, *, connection=None):
        if not isinstance(target,NativeTarget):
            raise Rejected("NATIVE_TARGET_INVALID")
        self.store._authorize(actor,"native.bind","run/"+target.run)
        self.store._authorize(actor,"native.host","host/"+target.host)
        with (self.store.transaction() if connection is None else nullcontext(connection)) as db:
            self._assert_current(db,target)
            row=db.execute("SELECT state,record FROM native_targets WHERE run=? AND task=?", (target.run,target.task)).fetchone()
            if row:
                previous=NativeTarget(**json.loads(row["record"]))
                if row["state"]!="active" or (previous.peer,previous.worktree,previous.host,previous.adapter,
                    previous.provider,previous.agent,previous.thread,previous.run_epoch)!=(
                    target.peer,target.worktree,target.host,target.adapter,target.provider,target.agent,target.thread,target.run_epoch):
                    raise Rejected("NATIVE_BINDING_MISMATCH")
                if target.attempt<previous.attempt:
                    raise Rejected("STALE_ATTEMPT")
            other=db.execute("SELECT run,task FROM native_targets WHERE host=? AND adapter=? AND agent=?",
                             (target.host,target.adapter,target.agent)).fetchone()
            if other and (other["run"],other["task"])!=(target.run,target.task):
                raise Rejected("NATIVE_AGENT_ALREADY_BOUND")
            if self._thread_conflict(db,target):
                raise Rejected("NATIVE_THREAD_ALREADY_BOUND")
            db.execute("INSERT INTO native_targets VALUES(?,?,?,?,?,?,'active') ON CONFLICT(run,task) DO UPDATE SET record=excluded.record",
                       (target.run,target.task,target.host,target.adapter,target.agent,canonical(asdict(target))))
        return {"run":target.run,"task":target.task,"peer":target.peer,"attempt":target.attempt}

    def target(self, actor, run, task, *, allow_stopping=False, connection=None):
        self.store._authorize(actor,"native.resolve","run/"+run)
        with (self.store.read_snapshot() if connection is None else nullcontext(connection)) as db:
            row=db.execute("SELECT record FROM native_targets WHERE run=? AND task=? AND state='active'",(run,task)).fetchone()
            if not row:
                raise Rejected("NOT_FOUND")
            target=NativeTarget(**json.loads(row["record"]))
            self.store._authorize(actor,"native.host","host/"+target.host)
            self._assert_current(db,target,allow_stopping=allow_stopping)
            if self._thread_conflict(db,target):
                raise Rejected("NATIVE_THREAD_AMBIGUOUS")
            return target

    def _supervisor_pin(self, principal, host_actor, run, task, store_scope):
        from .kernel import Kernel

        with self.store.read_snapshot() as db:
            overview = Kernel(self.store).supervisor_overview(principal, run, {**store_scope,"taskId":task},connection=db)
            # A role can be replaced and reappointed while I/O is pending.
            # The Run sequence also fences that round trip, even with the same target.
            instance = (self.store.instance(db),overview["sequence"])
            row = overview["tasks"][0]
            if row["status"] not in {"IN_PROGRESS", "REVIEWING"} or not row["bindingRecorded"]:
                return overview, instance, None
            try:
                target = self.target(host_actor, run, task, connection=db)
            except Rejected as exc:
                if str(exc) not in _UNRESOLVED:
                    raise
                target = None
            return overview, instance, target

    @staticmethod
    def _supervisor_result(overview, pinned, current, observed):
        if (pinned[1] is None or pinned != current or type(observed) is not NativeActivity or
                observed.target != pinned[1]):
            return {**overview, "nativeActivity":{"status":"UNAVAILABLE", "stopProof":"NOT_TESTED"}}
        activity = {"status":observed.status, "activeTurn":observed.active_turn,
                    "source":"TRUSTED_HOST_OBSERVATION", "stopProof":"NOT_TESTED"}
        return {**overview, "nativeActivity":activity}

    def supervisor_activity(self, principal, host_actor, run, task, observe, *, store_scope=None):
        """Read live activity for one current assignment through a trusted host callback."""
        scope = dict(store_scope or {})
        overview, instance, target = self._supervisor_pin(principal, host_actor, run, task, scope)
        if target is None:
            return self._supervisor_result(overview,(instance,None),(instance,None),None)
        try:
            observed = observe(target)
        except Exception:
            observed = None
        latest, current_instance, current = self._supervisor_pin(principal, host_actor, run, task, scope)
        return self._supervisor_result(latest,(instance,target),(current_instance,current),observed)

    async def supervisor_activity_async(self, principal, host_actor, run, task, observe, *, store_scope=None):
        """Await trusted provider I/O outside SQLite, then recheck a coherent snapshot."""
        scope = dict(store_scope or {})
        overview, instance, target = self._supervisor_pin(principal, host_actor, run, task, scope)
        if target is None:
            return self._supervisor_result(overview,(instance,None),(instance,None),None)
        try:
            observed = await observe(target)
        except Exception:
            observed = None
        latest, current_instance, current = self._supervisor_pin(principal, host_actor, run, task, scope)
        return self._supervisor_result(latest,(instance,target),(current_instance,current),observed)

    def owner_activity(self, principal, run, scope, *, host=None):
        """Read an exact owner-selected Peer via optional trusted host observation.

        Authority and selection are checked in coherent snapshots on both
        sides of host I/O. No user request can supply a host or a native ID.
        """
        fields = {"taskId","peer","attempt","generation","sequence","storeInstance"}
        if (type(scope) is not dict or set(scope) != fields or
                any(type(scope[k]) is not str or not _ID.fullmatch(scope[k]) for k in ("taskId","peer")) or
                any(type(scope[k]) is not int or not 1 <= scope[k] <= 2**53-1
                    for k in ("attempt","generation","sequence")) or
                type(scope["storeInstance"]) is not str or not re.fullmatch(r"[a-f0-9]{32}",scope["storeInstance"])):
            raise Rejected("VALIDATION")
        stream = "run/"+run

        def pin():
            with self.store.read_snapshot() as db:
                row = self.store.snapshot(principal, stream, connection=db, include_instance=True, owner_only=True)
                if row["storeInstance"] != scope["storeInstance"]:
                    raise Rejected("STORE_INSTANCE_CHANGED")
                task = row["state"].get("tasks",{}).get(scope["taskId"])
                if ((row["generation"],row["sequence"]) != (scope["generation"],scope["sequence"]) or
                        not task or (task.get("peer"),task.get("attempt")) != (scope["peer"],scope["attempt"])):
                    raise Rejected("STALE_ACTIVITY_TARGET")
                if host is None or task.get("status") not in {"IN_PROGRESS","REVIEWING"} or not task.get("binding"):
                    return None
                try:
                    return self.target(host[0], run, scope["taskId"], connection=db)
                except Rejected as exc:
                    if str(exc) not in _UNRESOLVED:
                        raise
                    return None

        target = pin()
        reply = {**scope,"run":run,"nativeActivity":{"status":"UNAVAILABLE","stopProof":"NOT_TESTED"}}
        if target is None:
            return reply
        try:
            observed = host[1](target)
        except Exception:
            observed = None
        current = pin()
        if current == target and type(observed) is NativeActivity and observed.target == target:
            reply["nativeActivity"] = {"status":observed.status,"activeTurn":observed.active_turn,
                                       "source":"TRUSTED_HOST_OBSERVATION","stopProof":"NOT_TESTED"}
        return reply

    def revision_target(self, actor, db, *, run, task_id, task, generation):
        """Resolve the previous native handle for a currently claimed revision.

        The dispatcher must validate the live effect claim in the same transaction.
        This is identity lookup, not permission to send a turn after a stop fence.
        """
        self.store._authorize(actor, "native.resolve", "run/"+run)
        row=db.execute("SELECT record FROM native_targets WHERE run=? AND task=? AND state='active'",
                       (run,task_id)).fetchone()
        if not row:
            raise Rejected("NOT_FOUND")
        target=NativeTarget(**json.loads(row["record"]))
        self.store._authorize(actor,"native.host","host/"+target.host)
        if (target.run_epoch!=generation or target.attempt+1!=task["attempt"] or
            target.peer!=task["peer"] or target.worktree!=task["worktree"] or task["binding"]!=
            {"provider":target.provider,"thread":target.thread,"peer":target.peer,"worktree":target.worktree}):
            raise Rejected("NATIVE_BINDING_MISMATCH")
        if self._thread_conflict(db,target):
            raise Rejected("NATIVE_THREAD_AMBIGUOUS")
        return target

    def targets_for_run_stop(self, actor, run, generation, *, expected_instance=None):
        """Resolve original handles only for a currently fenced Run's pending Stop."""
        self.store._authorize(actor, "native.stop", "run/"+run)
        if type(generation) is not int:
            raise Rejected("STALE_GENERATION")
        with self.store.read_snapshot() as db:
            if expected_instance is not None and self.store.instance(db) != expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            row=db.execute("SELECT state,generation FROM aggregates WHERE stream=?",("run/"+run,)).fetchone()
            if not row or generation!=row["generation"]:
                raise Rejected("STALE_GENERATION")
            state=json.loads(row["state"])
            receipt=state.get("stopReceipt")
            if not state.get("stopped") or not receipt or receipt["status"]!="STOPPING":
                raise Rejected("STOP_NOT_PENDING")
            expected=set(receipt["peers"])
            targets=[]
            unresolved=set()
            seen=set()
            known={row["task"]: NativeTarget(**json.loads(row["record"]))
                   for row in db.execute("SELECT task,record FROM native_targets WHERE run=? AND state='active'",(run,))}
            for task_id, task in sorted(state["tasks"].items()):
                peer=task.get("peer")
                if peer not in expected or task["status"]=="ACCEPTED":
                    continue
                seen.add(peer)
                # An older Run Stop receipt can still list this Peer. A
                # confirmed stopped assignment needs no second native action.
                if task["status"]=="STOPPED":
                    continue
                target=known.get(task_id)
                if not target or not self._matches_stop_target(db,target,task,generation-1):
                    if target is not None or not proven_unsent_launch(db,"run/"+run,task_id,task,generation-1):
                        unresolved.add(peer)
                    continue
                try:
                    self.store._authorize(actor,"native.host","host/"+target.host)
                except Rejected:
                    unresolved.add(peer)
                    continue
                targets.append(target)
            # Every task for a Peer needs to be accounted for. A valid handle for one
            # assignment does not prove a sibling assignment never launched.
            return tuple(targets), tuple(sorted(unresolved | (expected - seen)))

    def target_for_peer_stop(self, actor, run, task_id, generation, *, expected_instance=None):
        """Return the pinned target, or None only for a proven unsent launch."""
        self.store._authorize(actor,"native.stop","run/"+run)
        with self.store.read_snapshot() as db:
            if expected_instance is not None and self.store.instance(db) != expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            row=db.execute("SELECT state,generation FROM aggregates WHERE stream=?",("run/"+run,)).fetchone()
            if not row or type(generation) is not int or generation!=row["generation"]:
                raise Rejected("STALE_GENERATION")
            state=json.loads(row["state"])
            task=state.get("tasks",{}).get(task_id,{})
            if state.get("stopped") or task.get("status")!="STOPPING":
                raise Rejected("STOP_NOT_PENDING")
            native=db.execute("SELECT record FROM native_targets WHERE run=? AND task=? AND state='active'",
                              (run,task_id)).fetchone()
            if native:
                target=NativeTarget(**json.loads(native["record"]))
                self.store._authorize(actor,"native.host","host/"+target.host)
                if not self._matches_stop_target(db,target,task,generation):
                    raise Rejected("STOP_TARGET_UNVERIFIED")
                return target
            if proven_unsent_launch(db,"run/"+run,task_id,task,generation):
                return None
            raise Rejected("STOP_TARGET_UNVERIFIED")

    @staticmethod
    def _matches_stop_target(db,target,task,run_epoch):
        binding={"provider":target.provider,"thread":target.thread,"peer":target.peer,"worktree":target.worktree}
        if target.run_epoch!=run_epoch or task.get("binding")!=binding or NativeRegistry._thread_conflict(db,target):
            return False
        if task["attempt"]==target.attempt:
            return True
        if task["attempt"]!=target.attempt+1 or task.get("stateBeforeStop",task["status"])!="ASSIGNED":
            return False
        # Only an unsent revision may use an older handle without reconciliation.
        row=db.execute(
            "SELECT state FROM effects WHERE stream=? AND generation=? AND json_extract(body,'$.kind')='revise'"
            " AND json_extract(body,'$.taskId')=? AND json_extract(body,'$.attempt')=?",
            ("run/"+target.run,run_epoch,target.task,task["attempt"])).fetchone()
        return row is not None and row["state"]=="fenced"
