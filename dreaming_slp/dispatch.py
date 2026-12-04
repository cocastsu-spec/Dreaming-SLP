"""Bridge durable Kernel intents to a scoped trusted adapter.

Transport and fixture readback are separate; missing or uncertain readback is
never retried/marked applied. The host adapter must enforce its own generation
fence at the native write and may not treat task text as executable authority.
"""
from dataclasses import dataclass
import json

from .effects import Effects
from .kernel import Kernel, identifier
from .store import Rejected


@dataclass(frozen=True)
class NativeLaunch:
    effect_id: str
    peer: str
    worktree: str
    provider: str
    thread: str
    started: bool


@dataclass(frozen=True)
class NativeStop:
    effect_id: str
    peers: tuple[str, ...]
    stopped: bool


class Dispatcher:
    def __init__(self, store):
        self.store = store
        self.effects = Effects(store)
        self.kernel = Kernel(store)

    def _intent(self, db, claim):
        row = db.execute("SELECT state,claim FROM effects WHERE id=? AND stream=? AND generation=?",
                         (claim.effect_id,claim.stream,claim.generation)).fetchone()
        aggregate = db.execute("SELECT generation,version,state FROM aggregates WHERE stream=?",
                               (claim.stream,)).fetchone()
        if (not row or not aggregate or row["state"]!="claimed" or row["claim"]!=claim.token or
            aggregate["generation"]!=claim.generation):
            raise Rejected("DISPATCH_FENCED")
        state = json.loads(aggregate["state"])
        task = state.get("tasks",{}).get(claim.payload.get("taskId"))
        if (state.get("stopped") or not task or task.get("status")!="ASSIGNED" or
            any(task.get(k)!=claim.payload.get(k) for k in ("peer","worktree","attempt"))):
            raise Rejected("DISPATCH_FENCED")
        return aggregate, task

    def launch_once(self, host, run, adapter):
        """Consume one launch/revise intent, with explicit native ownership readback."""
        stream = "run/" + identifier(run)
        self.store._authorize(host,"ConfirmNativeBinding",stream)
        claim = self.effects.claim(host,stream,kinds=("launch","revise"))
        if claim is None:
            return {"status":"idle"}
        try:
            with self.store.transaction() as db:
                _, task = self._intent(db,claim)
                request = {
                    "effectId":claim.effect_id,"run":run,"generation":claim.generation,
                    "taskId":claim.payload["taskId"],"peer":task["peer"],"worktree":task["worktree"],
                    "attempt":task["attempt"],"contract":task["contract"],"binding":task["binding"],
                }
            native = adapter(request)
            if (type(native) is not NativeLaunch or native.started is not True or native.effect_id!=claim.effect_id or
                native.peer!=request["peer"] or native.worktree!=request["worktree"]):
                raise Rejected("NATIVE_READBACK_UNVERIFIED")
            with self.store.transaction() as db:
                aggregate, _ = self._intent(db,claim)
                receipt=self.kernel.command(host,run,"ConfirmNativeBinding",{
                    "key":"native-"+claim.effect_id,"version":aggregate["version"],"generation":claim.generation,
                    "payload":{"taskId":request["taskId"],"peer":native.peer,"worktree":native.worktree,
                               "provider":native.provider,"thread":native.thread,"attempt":request["attempt"]},
                },connection=db)
                db.execute("UPDATE effects SET state='applied' WHERE id=? AND claim=?",(claim.effect_id,claim.token))
            return {"status":"applied","effectId":claim.effect_id,"sequence":receipt["sequence"]}
        except Exception:
            # Do not leak a prompt, path, account, thread or provider exception.
            try:
                self.effects.confirm(host,claim,"uncertain")
            except Rejected:
                pass
            return {"status":"uncertain","effectId":claim.effect_id}


    def stop_once(self, host, run, stop_adapter):
        stream = "run/" + identifier(run)
        self.store._authorize(host,"ConfirmRunStop",stream)
        claim = self.effects.claim(host,stream,kinds=("stop",))
        if claim is None:
            return {"status":"idle"}
        expected = claim.payload.get("peers")
        try:
            if not isinstance(expected,list) or not all(isinstance(x,str) for x in expected):
                raise Rejected("STOP_READBACK_UNVERIFIED")
            native = stop_adapter({"effectId":claim.effect_id,"run":run,
                                   "generation":claim.generation,"peers":tuple(expected)})
            if (type(native) is not NativeStop or native.stopped is not True or
                native.effect_id != claim.effect_id or tuple(sorted(native.peers)) != tuple(expected)):
                raise Rejected("STOP_READBACK_UNVERIFIED")
            with self.store.transaction() as db:
                row = db.execute("SELECT state,claim FROM effects WHERE id=? AND stream=? AND generation=?",
                                 (claim.effect_id,stream,claim.generation)).fetchone()
                agg = db.execute("SELECT generation,version FROM aggregates WHERE stream=?",(stream,)).fetchone()
                if (not row or not agg or row["state"]!="claimed" or row["claim"]!=claim.token or
                    agg["generation"]!=claim.generation):
                    raise Rejected("DISPATCH_FENCED")
                reply = self.kernel.command(host,run,"ConfirmRunStop",{
                    "key":"native-stop-"+claim.effect_id,"version":agg["version"],"generation":claim.generation,
                    "payload":{"peers":expected},
                },connection=db)
                db.execute("UPDATE effects SET state='applied' WHERE id=? AND claim=?",(claim.effect_id,claim.token))
            return {"status":"applied","effectId":claim.effect_id,"sequence":reply["sequence"]}
        except Exception:
            try:
                self.effects.confirm(host,claim,"uncertain")
            except Rejected:
                pass
            return {"status":"uncertain","effectId":claim.effect_id}
