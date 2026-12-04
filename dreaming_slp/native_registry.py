"""Persistent mapping from a Kernel assignment to a verified native provider target."""
from contextlib import nullcontext
from dataclasses import asdict, dataclass
import json
import re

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


class NativeRegistry:
    def __init__(self, store):
        self.store=store
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS native_targets(
                run TEXT NOT NULL,task TEXT NOT NULL,host TEXT NOT NULL,adapter TEXT NOT NULL,agent TEXT NOT NULL,
                record TEXT NOT NULL,state TEXT NOT NULL,PRIMARY KEY(run,task),UNIQUE(host,adapter,agent))""")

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
            db.execute("INSERT INTO native_targets VALUES(?,?,?,?,?,?,'active') ON CONFLICT(run,task) DO UPDATE SET record=excluded.record",
                       (target.run,target.task,target.host,target.adapter,target.agent,canonical(asdict(target))))
        return {"run":target.run,"task":target.task,"peer":target.peer,"attempt":target.attempt}

    def target(self, actor, run, task, *, allow_stopping=False):
        self.store._authorize(actor,"native.resolve","run/"+run)
        with self.store.transaction() as db:
            row=db.execute("SELECT record FROM native_targets WHERE run=? AND task=? AND state='active'",(run,task)).fetchone()
            if not row:
                raise Rejected("NOT_FOUND")
            target=NativeTarget(**json.loads(row["record"]))
            self.store._authorize(actor,"native.host","host/"+target.host)
            self._assert_current(db,target,allow_stopping=allow_stopping)
            return target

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
        return target

    def targets_for_run_stop(self, actor, run, generation):
        """Resolve original handles only for a currently fenced Run's pending Stop."""
        self.store._authorize(actor, "native.stop", "run/"+run)
        if type(generation) is not int:
            raise Rejected("STALE_GENERATION")
        with self.store.transaction() as db:
            row=db.execute("SELECT state,generation FROM aggregates WHERE stream=?",("run/"+run,)).fetchone()
            if not row or generation!=row["generation"]:
                raise Rejected("STALE_GENERATION")
            state=json.loads(row["state"])
            receipt=state.get("stopReceipt")
            if not state.get("stopped") or not receipt or receipt["status"]!="STOPPING":
                raise Rejected("STOP_NOT_PENDING")
            expected=receipt["peers"]
            targets=[]
            unresolved=set(expected)
            known=db.execute("SELECT record FROM native_targets WHERE run=? AND state='active' ORDER BY task",(run,))
            for result in known:
                binding=NativeTarget(**json.loads(result["record"]))
                if binding.peer not in expected:
                    continue
                task=state.get("tasks",{}).get(binding.task,{})
                native={"provider":binding.provider,"thread":binding.thread,"peer":binding.peer,"worktree":binding.worktree}
                if task.get("binding")!=native or task.get("attempt")!=binding.attempt or binding.run_epoch+1!=generation:
                    continue
                self.store._authorize(actor,"native.host","host/"+binding.host)
                targets.append(binding)
                unresolved.discard(binding.peer)
            # A peer with an uncertain launch can be missing here; the host must reconcile
            # unresolved and cannot declare those peers stopped from a database record.
            return tuple(targets), tuple(sorted(unresolved))
