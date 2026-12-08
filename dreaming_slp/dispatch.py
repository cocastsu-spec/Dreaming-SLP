"""Bridge durable Kernel intents to a scoped trusted adapter.

Transport and fixture readback are separate; missing or uncertain readback is
never retried/marked applied. The host adapter must enforce its own generation
fence at the native write and may not treat task text as executable authority.
"""
from dataclasses import asdict, dataclass
import json
import time

from .migration import leased_move_holds_dispatch
from .effects import Effects
from .evaluation import Trace
from .kernel import Kernel, identifier
from .native_registry import NativeRegistry, NativeTarget
from .role_profiles import peer_launch_request, record_launch_profile
from .skills import SkillRegistry, dispatch_block_reason, record_dispatch_block
from .store import Rejected


@dataclass(frozen=True)
class NativeConfiguredProfile:
    revision: int
    model: str
    effort: str


@dataclass(frozen=True)
class NativeLaunch:
    effect_id: str
    peer: str
    worktree: str
    provider: str
    thread: str
    started: bool
    host: str | None = None
    adapter: str | None = None
    agent: str | None = None
    loaded_skills: tuple[tuple[str, str], ...] = ()
    configured_profile: NativeConfiguredProfile | None = None


@dataclass(frozen=True)
class NativePeerStop:
    effect_id: str
    peer: str
    worktree: str
    attempt: int
    binding: dict | None
    stopped: bool


@dataclass(frozen=True)
class NativeStop:
    effect_id: str
    peers: tuple[str, ...]
    stopped: bool


@dataclass(frozen=True)
class NativeTargetStop:
    effect_id: str
    generation: int
    target: NativeTarget
    quiesced: bool


class Dispatcher:
    def __init__(self, store, *, telemetry=None):
        self.store = store
        self.telemetry = telemetry
        self.effects = Effects(store)
        self.kernel = Kernel(store)
        self.native = NativeRegistry(store)
        self.skills = SkillRegistry(store)

    def _trace_task_effect(self, run, claim, outcome, *, kind="effect"):
        # No task text, native target IDs, usage, or native stop latency.
        # This is a dispatcher observation, not proof of a provider turn.
        if self.telemetry is not None:
            try:
                self.telemetry.emit(Trace(
                    run, claim.payload["taskId"], claim.payload["attempt"], claim.generation,
                    claim.effect_id, claim.effect_id, kind, outcome, time.time_ns() // 1_000_000,
                ))
            except Exception:
                # Telemetry failure cannot change durable receipts or trigger replay.
                pass

    @staticmethod
    def _matching_assignment(state, payload):
        task = state.get("tasks",{}).get(payload.get("taskId"))
        if (state.get("stopped") or state.get("completed") or not task or task.get("status")!="ASSIGNED" or
            any(task.get(key)!=payload.get(key) for key in ("peer","worktree","attempt"))):
            return None
        return task

    def _intent(self, db, claim):
        row = db.execute("SELECT state,claim FROM effects WHERE id=? AND stream=? AND generation=?",
                         (claim.effect_id,claim.stream,claim.generation)).fetchone()
        aggregate = db.execute("SELECT generation,version,state FROM aggregates WHERE stream=?",
                               (claim.stream,)).fetchone()
        if (not row or not aggregate or row["state"]!="claimed" or row["claim"]!=claim.token or
            aggregate["generation"]!=claim.generation):
            raise Rejected("DISPATCH_FENCED")
        state = json.loads(aggregate["state"])
        task = self._matching_assignment(state,claim.payload)
        if task is None:
            raise Rejected("DISPATCH_FENCED")
        if leased_move_holds_dispatch(db,claim.stream.removeprefix("run/"),claim.payload.get("taskId"),task["peer"]):
            raise Rejected("MIGRATION_DISPATCH_HELD")
        return aggregate, task

    def launch_once(self, host, run, adapter, *, skill_scope=None, skill_runtime=None, profile_adapter=None):
        """Consume one launch/revise intent, with explicit native ownership readback.

        Only a trusted profile-capable host adapter may configure a requested
        model/effort. It must independently verify native entitlement, apply
        the exact pair, and return observed configuration with its binding.
        Revisions do not reconfigure existing native threads.
        """
        stream = "run/" + identifier(run)
        self.store._authorize(host,"ConfirmNativeBinding",stream)
        def skills_for(db,task):
            required = task.get("requiredSkills",[])
            if not required:
                return ()
            if skill_scope is None or skill_runtime is None:
                raise Rejected("SKILL_HOST_UNCONFIGURED")
            return self.skills.dispatch_bindings(host,skill_scope,run,required,runtime=skill_runtime,connection=db)

        run_state = None
        blocked_reason = None
        move_held = False
        profile_held = False
        claim_instance = None
        assessments = []
        superseded = object()
        def eligible(db,payload):
            nonlocal run_state, blocked_reason, move_held, profile_held
            if run_state is None:
                row = db.execute("SELECT state FROM aggregates WHERE stream=?",(stream,)).fetchone()
                run_state = json.loads(row["state"])
            task = self._matching_assignment(run_state,payload)
            if task is None:
                assessments.append(superseded)
                return False
            if leased_move_holds_dispatch(db,run,payload.get("taskId"),task.get("peer")):
                move_held = True
                assessments.append(None)
                return False
            try:
                skills_for(db,task)
            except Rejected as exc:
                safe = dispatch_block_reason(exc)
                assessments.append(safe)
                if blocked_reason is None:
                    blocked_reason = safe
                return False
            if payload["kind"] == "launch" and not callable(profile_adapter) and peer_launch_request(db,stream):
                profile_held = True
                assessments.append(None)
                return False
            assessments.append(None)
            return True

        def record_assessments(db,effects):
            nonlocal claim_instance
            if not effects:
                return
            instance = self.store.instance(db)
            claim_instance = instance
            for effect,reason in zip(effects,assessments,strict=True):
                if reason is superseded:
                    # Still under the claim writer lock, and only an unsent
                    # intent is retired. Existing claimed/uncertain work is
                    # never inferred to be unsent by this scan.
                    db.execute("""UPDATE effects SET state='fenced'
                                  WHERE id=? AND state='pending' AND claim IS NULL""",(effect,))
                if reason is None or reason is superseded:
                    db.execute("DELETE FROM skill_dispatch_blocks WHERE effect=?",(effect,))
                else:
                    record_dispatch_block(db,effect,instance,reason)

        claim = self.effects.claim(host,stream,kinds=("launch","revise"),eligible=eligible,after_scan=record_assessments)
        if claim is None:
            if move_held:
                return {"status":"migration_held"}
            if blocked_reason is not None:
                return {"status":"skill_blocked","reason":blocked_reason}
            if profile_held:
                return {"status":"role_profile_blocked","reason":"PROFILE_HOST_UNCONFIGURED"}
            return {"status":"idle"}
        try:
            with self.store.transaction() as db:
                if self.store.instance(db) != claim_instance:
                    raise Rejected("STORE_INSTANCE_CHANGED")
                _, task = self._intent(db,claim)
                try:
                    required_skills=skills_for(db,task)
                except Rejected as exc:
                    # Only this code path has both the exact live claim and
                    # proof from control flow that the adapter was never called.
                    reason = dispatch_block_reason(exc)
                    changed = db.execute("""UPDATE effects SET state='pending',claim=NULL
                        WHERE id=? AND stream=? AND generation=? AND state='claimed' AND claim=?""",
                        (claim.effect_id,claim.stream,claim.generation,claim.token)).rowcount
                    if changed != 1:
                        raise Rejected("DISPATCH_FENCED") from None
                    record_dispatch_block(db,claim.effect_id,self.store.instance(db),reason)
                    return {"status":"skill_blocked","reason":reason}
                operation=claim.payload["kind"]
                preference = peer_launch_request(db,stream) if operation=="launch" else None
                if preference and not callable(profile_adapter):
                    changed = db.execute("""UPDATE effects SET state='pending',claim=NULL
                        WHERE id=? AND stream=? AND generation=? AND state='claimed' AND claim=?""",
                        (claim.effect_id,claim.stream,claim.generation,claim.token)).rowcount
                    if changed != 1:
                        raise Rejected("DISPATCH_FENCED")
                    return {"status":"role_profile_blocked","reason":"PROFILE_HOST_UNCONFIGURED"}
                previous = None
                if operation == "revise":
                    previous = self.native.revision_target(host,db,run=run,task_id=claim.payload["taskId"],
                                                           task=task,generation=claim.generation)
                request = {
                    "operation":operation,"previousTarget":asdict(previous) if previous else None,
                    "findings":claim.payload.get("findings",[]),
                    "effectId":claim.effect_id,"run":run,"generation":claim.generation,
                    "taskId":claim.payload["taskId"],"peer":task["peer"],"worktree":task["worktree"],
                    "attempt":task["attempt"],"contract":task["contract"],"binding":task["binding"],
                    "requiredSkills":required_skills,
                    **({"requestedProfile":dict(preference)} if preference else {}),
                }
            native = (profile_adapter if preference else adapter)(request)
            if (type(native) is not NativeLaunch or native.started is not True or native.effect_id!=claim.effect_id or
                native.peer!=claim.payload["peer"] or native.worktree!=claim.payload["worktree"]):
                raise Rejected("NATIVE_READBACK_UNVERIFIED")
            observed = native.configured_profile
            if preference and (type(observed) is not NativeConfiguredProfile
                    or type(observed.revision) is not int or observed.revision != preference["revision"]
                    or observed.model != preference["model"] or observed.effort != preference["effort"]
                    or native.provider != preference["provider"]
                    or not all(type(x) is str and x for x in (native.host,native.adapter,native.agent))):
                raise Rejected("NATIVE_PROFILE_READBACK_UNVERIFIED")
            if not preference and observed is not None:
                raise Rejected("NATIVE_PROFILE_READBACK_UNVERIFIED")
            if native.loaded_skills != required_skills or (required_skills and native.provider != skill_runtime):
                raise Rejected("SKILL_LOAD_READBACK_UNVERIFIED")
            if previous and (native.host,native.adapter,native.agent,native.provider,native.thread)!=(
                    previous.host,previous.adapter,previous.agent,previous.provider,previous.thread):
                raise Rejected("NATIVE_READBACK_UNVERIFIED")
            with self.store.transaction() as db:
                if self.store.instance(db) != claim_instance:
                    raise Rejected("STORE_INSTANCE_CHANGED")
                aggregate, current = self._intent(db,claim)
                if skills_for(db,current) != required_skills:
                    raise Rejected("SKILL_LOAD_READBACK_UNVERIFIED")
                receipt=self.kernel.command(host,run,"ConfirmNativeBinding",{
                    "key":"native-"+claim.effect_id,"version":aggregate["version"],"generation":claim.generation,
                    "payload":{"taskId":claim.payload["taskId"],"peer":native.peer,"worktree":native.worktree,
                               "provider":native.provider,"thread":native.thread,"attempt":claim.payload["attempt"],
                               **({"loadedSkills":[{"id":name,"digest":value} for name,value in required_skills]}
                                  if required_skills else {})},
                },connection=db)
                if any(field is not None for field in (native.host,native.adapter,native.agent)):
                    self.native.bind(host,NativeTarget(
                        run=run,task=claim.payload["taskId"],peer=native.peer,worktree=native.worktree,
                        host=native.host,adapter=native.adapter,provider=native.provider,agent=native.agent,
                        thread=native.thread,attempt=claim.payload["attempt"],run_epoch=claim.generation,
                    ),connection=db)
                if preference:
                    record_launch_profile(db,stream,claim.payload["taskId"],claim.payload["attempt"],
                                          receipt["sequence"],preference)
                db.execute("UPDATE effects SET state='applied' WHERE id=? AND claim=?",(claim.effect_id,claim.token))
            self._trace_task_effect(run,claim,"confirmed")
            return {"status":"applied","effectId":claim.effect_id,"sequence":receipt["sequence"]}
        except Exception:
            # Do not leak a prompt, path, account, thread or provider exception.
            try:
                self.effects.confirm(host,claim,"uncertain",expected_instance=claim_instance)
            except Rejected:
                pass
            self._trace_task_effect(run,claim,"unknown")
            return {"status":"uncertain","effectId":claim.effect_id}


    def _claim_stop(self, host, stream, kind, *, registered=False):
        instance = None
        def pin(db, rows):
            nonlocal instance
            if rows:
                instance = self.store.instance(db)
        eligible = None if registered or kind != "stop-peer" else lambda _,body: body.get("nativeRemote") is not True
        claim = self.effects.claim(host,stream,kinds=(kind,),eligible=eligible,after_scan=pin)
        return claim, instance

    def _check_stop_claim(self, db, claim, instance):
        if self.store.instance(db) != instance:
            raise Rejected("STORE_INSTANCE_CHANGED")
        effect = db.execute("SELECT state,claim FROM effects WHERE id=? AND stream=? AND generation=?",
                            (claim.effect_id,claim.stream,claim.generation)).fetchone()
        agg = db.execute("SELECT generation,version,state FROM aggregates WHERE stream=?",(claim.stream,)).fetchone()
        if (not effect or not agg or effect["state"]!="claimed" or effect["claim"]!=claim.token or
                agg["generation"]!=claim.generation):
            raise Rejected("DISPATCH_FENCED")
        return agg

    def stop_registered_run_once(self, host, run, stop_target):
        """Stop only fully resolved, previously verified native handles.

        A provider cancellation acknowledgment is not enough: the trusted host
        must verify the exact target is quiesced before returning a receipt.
        """
        self.store._authorize(host,"native.stop","run/"+identifier(run))

        def stop(request, instance):
            effect_id, generation=request["effectId"], request["generation"]
            targets, unresolved=self.native.targets_for_run_stop(host,run,generation,expected_instance=instance)
            incomplete = bool(unresolved)
            for target in targets:
                with self.store.read_snapshot() as db:
                    if self.store.instance(db) != instance:
                        raise Rejected("STORE_INSTANCE_CHANGED")
                try:
                    receipt=stop_target(target,effect_id,generation)
                except Exception:
                    incomplete = True
                    continue
                if (type(receipt) is not NativeTargetStop or receipt.target!=target or
                    receipt.effect_id!=effect_id or type(receipt.generation) is not int or
                    receipt.generation!=generation or receipt.quiesced is not True):
                    incomplete = True
            if incomplete:
                raise Rejected("STOP_READBACK_UNVERIFIED")
            return NativeStop(effect_id,request["peers"],True)

        return self._stop_once(host,run,stop)

    def stop_once(self, host, run, stop_adapter):
        return self._stop_once(host,run,lambda request, _: stop_adapter(request))

    def _stop_once(self, host, run, stop_adapter):
        stream = "run/" + identifier(run)
        self.store._authorize(host,"ConfirmRunStop",stream)
        claim, instance = self._claim_stop(host,stream,"stop")
        if claim is None:
            return {"status":"idle"}
        expected = claim.payload.get("peers")
        try:
            if not isinstance(expected,list) or not all(isinstance(x,str) for x in expected):
                raise Rejected("STOP_READBACK_UNVERIFIED")
            with self.store.read_snapshot() as db:
                self._check_stop_claim(db,claim,instance)
            native = stop_adapter({"effectId":claim.effect_id,"run":run,
                                   "generation":claim.generation,"peers":tuple(expected)},instance)
            if (type(native) is not NativeStop or native.stopped is not True or
                native.effect_id != claim.effect_id or tuple(sorted(native.peers)) != tuple(expected)):
                raise Rejected("STOP_READBACK_UNVERIFIED")
            with self.store.transaction() as db:
                agg = self._check_stop_claim(db,claim,instance)
                reply = self.kernel.command(host,run,"ConfirmRunStop",{
                    "key":"native-stop-"+claim.effect_id,"version":agg["version"],"generation":claim.generation,
                    "payload":{"peers":expected},
                },connection=db)
                db.execute("UPDATE effects SET state='applied' WHERE id=? AND claim=?",(claim.effect_id,claim.token))
            return {"status":"applied","effectId":claim.effect_id,"sequence":reply["sequence"]}
        except Exception:
            try:
                self.effects.confirm(host,claim,"uncertain",expected_instance=instance)
            except Rejected:
                pass
            return {"status":"uncertain","effectId":claim.effect_id}


    def stop_registered_peer_once(self, host, run, stop_target):
        """Acknowledge only an exact quiesced target or an atomically fenced unsent launch."""
        self.store._authorize(host,"native.stop","run/"+identifier(run))

        def stop(request, instance):
            effect, generation = request["effectId"], request["generation"]
            target = self.native.target_for_peer_stop(host,run,request["taskId"],generation,expected_instance=instance)
            if request.get("nativeRemote") is True:
                from .remote import Target, target_for_native
                with self.store.read_snapshot() as db:
                    row = db.execute("""SELECT s.binding,s.host FROM remote_kernel_stop k JOIN remote_stop s
                        ON s.host=k.host AND s.id=k.id WHERE k.effect=? AND k.store_instance=?
                        AND s.state='kernel_queued'""",(effect,instance)).fetchone()
                    if target is None or row is None or row["host"] != target.host:
                        raise Rejected("REMOTE_STOP_LINK_UNVERIFIED")
                    published = Target(**json.loads(row["binding"]))
                    if target_for_native(target,generation=published.generation) != published:
                        raise Rejected("REMOTE_STOP_LINK_UNVERIFIED")
            if target is not None:
                receipt = stop_target(target,effect,generation)
                if (type(receipt) is not NativeTargetStop or receipt.target!=target or
                    receipt.effect_id!=effect or type(receipt.generation) is not int or
                    receipt.generation!=generation or receipt.quiesced is not True):
                    raise Rejected("STOP_READBACK_UNVERIFIED")
            return NativePeerStop(effect,request["peer"],request["worktree"],request["attempt"],
                                  request["binding"],True)

        return self._stop_peer_once(host,run,stop,registered=True)

    def stop_peer_once(self, host, run, stop_adapter):
        return self._stop_peer_once(host,run,lambda request, _: stop_adapter(request))

    def _stop_peer_once(self, host, run, stop_adapter, *, registered=False):
        stream = "run/" + identifier(run)
        self.store._authorize(host,"ConfirmPeerStop",stream)
        claim, instance = self._claim_stop(host,stream,"stop-peer",registered=registered)
        if claim is None:
            return {"status":"idle"}
        def target(db):
            agg = self._check_stop_claim(db,claim,instance)
            state = json.loads(agg["state"])
            task = state.get("tasks",{}).get(claim.payload["taskId"],{})
            if (state.get("stopped") or task.get("status")!="STOPPING" or
                any(task.get(name)!=claim.payload[name] for name in ("peer","worktree","binding","attempt"))):
                raise Rejected("DISPATCH_FENCED")
            return agg
        try:
            with self.store.read_snapshot() as db:
                target(db)
            native=stop_adapter({"effectId":claim.effect_id,"run":run,"generation":claim.generation,**claim.payload},instance)
            if (type(native) is not NativePeerStop or native.stopped is not True or native.effect_id != claim.effect_id or
                any(getattr(native,name)!=claim.payload[name] for name in ("peer","worktree","binding","attempt"))):
                raise Rejected("STOP_READBACK_UNVERIFIED")
            with self.store.transaction() as db:
                aggregate=target(db)
                result=self.kernel.command(host,run,"ConfirmPeerStop",{
                    "key":"native-stop-peer-"+claim.effect_id,"version":aggregate["version"],"generation":claim.generation,
                    "payload":{key:claim.payload[key] for key in ("taskId","peer","attempt","worktree","binding")},
                },connection=db)
                db.execute("UPDATE effects SET state='applied' WHERE id=? AND claim=?",(claim.effect_id,claim.token))
                if claim.payload.get("nativeRemote") is True:
                    linked = db.execute("SELECT host,id FROM remote_kernel_stop WHERE effect=? AND store_instance=?",
                                        (claim.effect_id,instance)).fetchone()
                    if not linked or db.execute("""UPDATE remote_stop SET state='acknowledged'
                        WHERE host=? AND id=? AND state='kernel_queued' AND run=? AND peer=?""",
                        (linked["host"],linked["id"],run,claim.payload["peer"])).rowcount != 1:
                        raise Rejected("REMOTE_STOP_LINK_UNVERIFIED")
            self._trace_task_effect(run,claim,"confirmed",kind="stop")
            return {"status":"applied","effectId":claim.effect_id,"sequence":result["sequence"]}
        except Exception:
            try:
                self.effects.confirm(host,claim,"uncertain",expected_instance=instance)
            except Rejected:
                pass
            self._trace_task_effect(run,claim,"unknown",kind="stop")
            return {"status":"uncertain","effectId":claim.effect_id}
