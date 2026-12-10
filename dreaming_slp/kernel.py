"""SLP task lifecycle. Only trusted adapters construct principals."""
from contextlib import nullcontext
import json
import re
import time
from hashlib import sha256

from .effects import proven_unsent_launch
from .evaluation import Trace
from .store import Rejected, canonical


ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
SHA = re.compile(r"[a-f0-9]{64}")


def identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


def digest(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


def git_review_digest(commit):
    """Domain digest for the full Git object ID of an immutable commit."""
    if not isinstance(commit,str) or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?",commit):
        raise Rejected("GIT_REVIEW_COMMIT_INVALID")
    return sha256(b"dreaming-slp:git-commit:v1\0"+commit.encode("ascii")).hexdigest()


class Kernel:
    def __init__(self, store, *, telemetry=None):
        self.store = store
        self.telemetry = telemetry

    def _read_revision(self, db, operation, stream, principal, row):
        # A pagination consistency token, not an authorization credential.
        return sha256(canonical([operation,self.store.instance(db),stream,principal.subject,
                                 row["version"],row["generation"]]).encode("utf-8")).hexdigest()

    @staticmethod
    def _require_role_read_schema(db):
        # A projection must not upgrade a legacy DB or reinterpret a newer one.
        if db.execute("PRAGMA user_version").fetchone()[0] != 2:
            raise Rejected("UNSUPPORTED_SCHEMA")

    def lead_requests(self, principal, run_id, options):
        """Read a Run's review inbox through the authenticated Lead host only."""
        stream = "run/" + identifier(run_id)
        self.store._authorize(principal, "LeadRequests", stream)
        if not isinstance(options, dict):
            raise Rejected("VALIDATION")
        detail = "requestId" in options
        if detail and set(options) not in ({"requestId"},{"requestId","storeInstance"}):
            raise Rejected("VALIDATION")
        bound = "storeInstance" in options
        expected_instance = options.get("storeInstance")
        if bound and (not isinstance(expected_instance,str) or not re.fullmatch(r"[a-f0-9]{32}",expected_instance)):
            raise Rejected("VALIDATION")
        if not detail and not set(options) <= {"cursor", "limit", "storeInstance"}:
            raise Rejected("VALIDATION")
        with self.store.read_snapshot() as db:
            self._require_role_read_schema(db)
            row = db.execute("SELECT state,version,generation FROM aggregates WHERE stream=?", (stream,)).fetchone()
            if not row:
                raise Rejected("NOT_FOUND")
            state = json.loads(row["state"])
            self._lead(principal.subject, state)
            requests = state.get("taskRequests", {})
            base = {"run":run_id,"sequence":row["version"],"generation":row["generation"]}
            if bound:
                instance = self.store.instance(db)
                if instance != expected_instance:
                    raise Rejected("STORE_INSTANCE_CHANGED")
                base["storeInstance"] = instance
            if detail:
                request_id = identifier(options["requestId"])
                item = requests.get(request_id)
                if item is None:
                    raise Rejected("NOT_FOUND")
                safe = {key:item[key] for key in ("status","goal","scope","output","criteria","paths")}
                return {**base,"request":{"requestId":request_id,**safe}}
            limit = options.get("limit",20)
            if type(limit) is not int or not 1<=limit<=40:
                raise Rejected("VALIDATION")
            after = None
            stamp = self._read_revision(db,"LeadRequests",stream,principal,row)
            if "cursor" in options:
                cursor = options["cursor"]
                if not isinstance(cursor,dict) or set(cursor)!={"after","revision"}:
                    raise Rejected("VALIDATION")
                after = identifier(cursor["after"])
                if (digest(cursor["revision"])!=stamp or after not in requests or
                        requests[after]["status"]!="PENDING_LEAD"):
                    raise Rejected("STALE_INBOX")
            pending = sorted(key for key,item in requests.items() if item["status"]=="PENDING_LEAD")
            keys = [key for key in pending if after is None or key>after]
            shown = [{"requestId":key,"goalPreview":requests[key]["goal"][:160]} for key in keys[:limit]]
            return {**base,"requests":shown,"pendingCount":len(pending),
                    "nextCursor":{"after":keys[limit-1],"revision":stamp} if len(keys)>limit else None}

    def supervisor_overview(self, principal, run_id, options, *, connection=None):
        """Project Kernel task status without attaching to the provider or exposing its transcript."""
        stream = "run/" + identifier(run_id)
        self.store._authorize(principal,"SupervisorOverview",stream)
        if not isinstance(options,dict) or not set(options)<={"taskId","cursor","limit","storeInstance"}:
            raise Rejected("VALIDATION")
        bound = "storeInstance" in options
        expected_instance = options.get("storeInstance")
        if bound and (not isinstance(expected_instance,str) or not re.fullmatch(r"[a-f0-9]{32}",expected_instance)):
            raise Rejected("VALIDATION")
        selected = identifier(options["taskId"]) if "taskId" in options else None
        if selected is not None and set(options) - {"storeInstance"} != {"taskId"}:
            raise Rejected("VALIDATION")
        limit = options.get("limit",40)
        if type(limit) is not int or not 1 <= limit <= 80:
            raise Rejected("VALIDATION")
        cursor = options.get("cursor")
        if "cursor" in options and (not isinstance(cursor,dict) or set(cursor)!={"after","revision"}):
            raise Rejected("VALIDATION")
        if cursor is not None:
            after,revision = identifier(cursor["after"]),digest(cursor["revision"])
        else:
            after,revision = None,None
        with (self.store.read_snapshot() if connection is None else nullcontext(connection)) as db:
            self._require_role_read_schema(db)
            row=db.execute("SELECT state,version,generation FROM aggregates WHERE stream=?", (stream,)).fetchone()
            if not row:
                raise Rejected("NOT_FOUND")
            state=json.loads(row["state"])
            if principal.subject!=state["supervisor"]:
                raise Rejected("SCOPE_DENIED")
            instance = self.store.instance(db) if bound else None
            if bound and instance != expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            tasks=state.get("tasks",{})
            if selected is not None and selected not in tasks:
                raise Rejected("NOT_FOUND")
            stamp = self._read_revision(db,"SupervisorOverview",stream,principal,row)
            if after is not None and (revision != stamp or after not in tasks):
                raise Rejected("STALE_SUPERVISOR_OVERVIEW")
            keys = sorted(task for task in tasks if after is None or task > after) if selected is None else [selected]
            rows=[]
            for task_id in keys[:limit]:
                task=tasks[task_id]
                latest=task["history"][-1] if task["history"] else {}
                review=latest.get("review") if latest.get("attempt")==task["attempt"] else None
                rows.append({"taskId":task_id,"peer":task.get("peer"),"attempt":task["attempt"],
                             "status":task["status"],"bindingRecorded":task.get("binding") is not None,
                             "reviewPassed":None if review is None else review["passed"]})
            stop=state.get("stopReceipt")
            detail = ({} if selected is None else {
                "uncertainOperations": sorted(kind for _,kind in self._current_uncertain_operations(
                    db,stream,row["generation"],state,task_id=selected)),
            })
            return {"run":run_id,"sequence":row["version"],"generation":row["generation"],
                    "lead":state["lead"],"tasks":rows,"taskCount":len(tasks),**detail,
                    **({"storeInstance":instance} if bound else {}),
                    "nextCursor":{"after":keys[limit-1],"revision":stamp} if len(keys)>limit else None,
                    "completed":state["completed"],
                    "stopStatus":None if stop is None else stop["status"],
                    "providerConnectivity":"UNKNOWN","providerTranscript":"NOT_CONNECTED"}

    def supervisor_history(self, principal, run_id, selection):
        """Return up to ten owner-visible handovers for an exact Run snapshot."""
        stream = "run/" + identifier(run_id)
        if (not isinstance(selection,dict) or set(selection) != {"storeInstance","sequence","generation"}
                or not isinstance(selection["storeInstance"],str)
                or not re.fullmatch(r"[a-f0-9]{32}",selection["storeInstance"])
                or any(type(selection[key]) is not int or not 1 <= selection[key] <= 2**53-1
                       for key in ("sequence","generation"))):
            raise Rejected("VALIDATION")
        with self.store.read_snapshot() as db:
            self._require_role_read_schema(db)
            snap = self.store.snapshot(principal,stream,include_instance=True,connection=db,owner_only=True)
            if snap["storeInstance"] != selection["storeInstance"]:
                raise Rejected("STORE_INSTANCE_CHANGED")
            if any(snap[key] != selection[key] for key in ("sequence","generation")):
                raise Rejected("STALE_SUPERVISOR_HISTORY")
            current = identifier(snap["state"].get("supervisor"))
            rows = db.execute("""SELECT seq,body FROM events WHERE stream=? AND event='ReplaceSupervisor'
                                 AND seq<=? ORDER BY seq DESC LIMIT 11""",(stream,selection["sequence"])).fetchall()
            events, expected = [], current
            for row in rows[:10]:
                try:
                    data = json.loads(row["body"])["data"]
                    previous, supervisor, actor = (identifier(data[key]) for key in ("previous","supervisor","changedBy"))
                    reason, recorded = data["reason"], data["recordedAt"]
                    if (supervisor != expected or supervisor == previous or actor != principal.subject or
                            type(reason) is not str or not 1 <= len(reason) <= 240 or not reason.strip()
                            or any(ord(ch) < 32 or ord(ch) == 127 for ch in reason) or
                            type(recorded) is not int or not 0 < recorded <= 253402300799):
                        raise ValueError
                except (KeyError,TypeError,ValueError,RecursionError,Rejected):
                    raise Rejected("SUPERVISOR_HISTORY_UNVERIFIED") from None
                events.append({"sequence":row["seq"],"previous":previous,"supervisor":supervisor,
                               "changedBy":actor,"reason":reason,"recordedAt":recorded})
                expected = previous
            return {"run":run_id,**selection,"currentSupervisor":current,"events":events,"more":len(rows)>10}

    def attempt_timeline(self, principal, run_id, options, *, owner_only=False):
        """Read exact attempt receipts without inferring ownership from time or current state."""
        stream = "run/" + identifier(run_id)
        self.store._authorize(principal,"read",stream)
        allowed = {"taskId","attempt","after","limit"} | ({"storeInstance"} if owner_only else set())
        if (not isinstance(options,dict) or not {"taskId","attempt"}<=set(options) or not set(options)<=allowed
                or (owner_only and ("storeInstance" not in options or
                    not isinstance(options["storeInstance"],str) or not re.fullmatch(r"[a-f0-9]{32}",options["storeInstance"])))):
            raise Rejected("VALIDATION")
        task_id = identifier(options["taskId"])
        attempt,after,limit = options["attempt"],options.get("after",0),options.get("limit",40)
        if not (type(attempt) is int and 1<=attempt<=2**63-1 and type(after) is int and 0<=after<=2**63-1 and
                type(limit) is int and 1<=limit<=80):
            raise Rejected("VALIDATION")
        events = "event IN ('Assign','ConfirmNativeBinding','Handback','Review','RequestRevision','AcceptTask')"
        with self.store.read_snapshot() as db:
            row = db.execute("SELECT version,generation,state FROM aggregates WHERE stream=?", (stream,)).fetchone()
            state = {} if row is None else json.loads(row["state"])
            if row is not None and owner_only and state.get("createdBy") != principal.subject:
                raise Rejected("SCOPE_DENIED")
            instance = self.store.instance(db)
            if owner_only and options["storeInstance"]!=instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            task = state.get("tasks",{}).get(task_id)
            if task is None or attempt>task.get("attempt",0):
                raise Rejected("NOT_FOUND")
            unknown = db.execute(f"""SELECT COUNT(*) FROM events WHERE stream=? AND {events}
                AND json_extract(body,'$.data.taskId')=? AND json_extract(body,'$.data.attempt') IS NULL""",
                (stream,task_id)).fetchone()[0]
            uncertain = (sorted(kind for _,kind in self._current_uncertain_operations(
                db,stream,row["generation"],state,task_id=task_id)) if attempt==task["attempt"] else None)
            from .migration import attempt_move_summary
            moves = attempt_move_summary(db,run_id,task_id,attempt)
            from .skills import pending_skill_block
            skill_block = (pending_skill_block(db,self.store,stream,row["generation"],task_id,attempt)
                           if task["attempt"]==attempt and task["status"]=="ASSIGNED" and not state["stopped"] else None)
            rows = db.execute(f"""SELECT event,body FROM events WHERE stream=? AND {events}
                AND json_extract(body,'$.data.taskId')=? AND json_extract(body,'$.data.attempt')=?
                AND seq>? ORDER BY seq LIMIT ?""", (stream,task_id,attempt,after,limit+1)).fetchall()
            from .role_profiles import launch_profile_readback
            candidate_evidence, candidate_digest = self._attempt_candidate_evidence(db,stream,task_id,attempt)
            candidate_git_commit = None
            if owner_only and candidate_digest is not None:
                history = [entry for entry in task.get("history",[]) if entry.get("attempt") == attempt]
                if len(history) > 1:
                    candidate_evidence, candidate_digest = "CONFLICT", None
                elif history and "gitCommit" in history[0]:
                    # The exact historical handback is scoped by a domain digest
                    # independently matched against the append-only receipts.
                    handback = history[0]
                    try:
                        commit = handback["gitCommit"]
                        if not (git_review_digest(commit) == candidate_digest == handback.get("digest")):
                            raise Rejected("GIT_HANDBACK_DIGEST_MISMATCH")
                    except Rejected:
                        candidate_evidence, candidate_digest = "CONFLICT", None
                    else:
                        candidate_git_commit = commit
            projected = []
            for event in rows[:limit]:
                body = json.loads(event["body"])
                item = {"event":event["event"],"sequence":body["sequence"],"generation":body["generation"]}
                if event["event"]=="Review":
                    item["passed"] = body["data"]["passed"]
                if event["event"]=="ConfirmNativeBinding" and "loadedSkills" in body["data"]:
                    item["loadedSkills"] = body["data"]["loadedSkills"]
                if event["event"]=="ConfirmNativeBinding":
                    observed = launch_profile_readback(db,stream,task_id,attempt,body["sequence"])
                    if observed is not None:
                        item["configuredProfile"] = observed
                projected.append(item)
        return {"run":run_id,"taskId":task_id,"attempt":attempt,"through":row["version"],"generation":row["generation"],"events":projected,
                "legacyUnattributed":unknown,"migrationOutcomes":moves,"currentUncertainOperations":uncertain,
                "currentSkillBlock":skill_block,"candidateEvidence":candidate_evidence,"storeInstance":instance,
                **({"candidateDigest":candidate_digest,"candidateGitCommit":candidate_git_commit} if owner_only else {}),
                "nextAfter":projected[-1]["sequence"] if len(rows)>limit else None}

    @staticmethod
    def _attempt_candidate_evidence(db, stream, task_id, attempt):
        # Compare only durable receipts of this exact attempt; do not infer
        # a binding from current task state, timestamp or a sibling attempt.
        rows = db.execute("""SELECT seq,event,body FROM events WHERE stream=?
            AND event IN ('Handback','Review','AcceptTask')
            AND json_extract(body,'$.data.taskId')=? AND json_extract(body,'$.data.attempt')=?
            ORDER BY seq LIMIT 4""",(stream,task_id,attempt)).fetchall()
        types = [row["event"] for row in rows]
        if not types or types==["Handback"]:
            return "UNRECORDED", None
        if types not in (["Handback","Review"],["Handback","Review","AcceptTask"]):
            return "CONFLICT", None
        records = [json.loads(row["body"])["data"] for row in rows]
        passed = records[1].get("passed")
        if type(passed) is not bool or (len(records)==3 and not passed):
            return "CONFLICT", None
        hashes = [record.get("digest") for record in records]
        if hashes[1] is None:
            return "LEGACY_UNVERIFIED", None
        if any(not isinstance(value,str) or not re.fullmatch(r"[a-f0-9]{64}",value) for value in hashes):
            return "CONFLICT", None
        if len(set(hashes))!=1:
            return "CONFLICT", None
        return ("ACCEPTANCE_BOUND" if len(records)==3 else "REVIEW_BOUND"), hashes[1]

    @staticmethod
    def _current_uncertain_operations(db, stream, generation, state, *, task_id=None):
        """Only allow-listed operations for the current attempt or an in-progress Run stop."""
        tasks = state.get("tasks",{})
        query = """SELECT json_extract(body,'$.kind'), json_extract(body,'$.taskId'),
            json_extract(body,'$.attempt') FROM effects
            WHERE stream=? AND generation=? AND state='uncertain'"""
        args = (stream,generation)
        if task_id is not None:
            query += " AND json_extract(body,'$.taskId')=?"
            args += (task_id,)
        operations = set()
        for kind,task,attempt in db.execute(query,args):
            if kind=="stop" and task_id is None and (state.get("stopReceipt") or {}).get("status")=="STOPPING":
                operations.add((None,kind))
            elif kind in ("launch","revise","stop-peer") and isinstance(task,str):
                current = tasks.get(task,{})
                expected = "STOPPING" if kind=="stop-peer" else "ASSIGNED"
                if type(attempt) is int and current.get("attempt")==attempt and current.get("status")==expected:
                    operations.add((task,kind))
        return operations

    def goal_progress(self, principal, run_id, *, selection=None):
        """Read the goal gates from one durable snapshot; never infer completion from provider exit."""
        stream = "run/" + identifier(run_id)
        with self.store.read_snapshot() as db:
            snapshot = self.store.snapshot(principal,stream,connection=db,owner_only=selection is not None,
                                           include_instance=selection is not None)
            if selection is not None:
                if selection["storeInstance"] != snapshot["storeInstance"]:
                    raise Rejected("STORE_INSTANCE_CHANGED")
                if any(selection[key] != snapshot[key] for key in ("generation","sequence")):
                    raise Rejected("STALE_GOAL_STATUS")
            state = snapshot["state"]
            tasks = state.get("tasks",{})
            uncertain = self._current_uncertain_operations(db,stream,snapshot["generation"],state)
            from .mcp import mcp_write_summary
            mcp_writes = mcp_write_summary(db,stream)
            from .browser_form_permits import form_write_summary
            browser_writes = form_write_summary(db,run_id)
            from .migration import leased_move_unsettled
            unsettled_move = leased_move_unsettled(db,run_id)
        accepted = sum(task["status"]=="ACCEPTED" for task in tasks.values())
        pending = sum(request["status"]=="PENDING_LEAD" for request in state.get("taskRequests",{}).values())
        proof = state.get("verification") or {}
        try:
            candidate = self._accepted_digest(state)
        except Rejected:
            candidate = None
        gates = sorted(state.get("requiredGates",["integration"]))
        checks = proof.get("checks",{})
        current = candidate is not None and proof.get("candidate")==candidate and set(checks)==set(gates)
        verdicts = [{"id":gate,"status":("PASS" if checks[gate] else "FAIL") if current else "NOT_VERIFIED"}
                    for gate in gates]
        if state.get("stopped"):
            progress = "STOPPED" if (state.get("stopReceipt") or {}).get("status")=="STOPPED" else "STOPPING"
        elif state.get("completed"):
            progress = "COMPLETED"
        elif uncertain or mcp_writes["unresolved"] or browser_writes["unresolved"]:
            progress = "NEEDS_EFFECT_RECONCILIATION"
        elif mcp_writes["inFlight"] or browser_writes["inFlight"]:
            progress = "WAITING_TOOL_WRITE"
        elif unsettled_move:
            progress = "WAITING_ACCOUNT_MOVE"
        elif pending:
            progress = "WAITING_LEAD_REQUESTS"
        elif candidate is None:
            progress = "WAITING_TASKS"
        elif not current:
            progress = "NEEDS_VERIFICATION"
        elif not all(checks.values()):
            progress = "VERIFICATION_FAILED"
        else:
            progress = "READY_FOR_LEAD"
        # Run Stop comes first. Task identifiers are already accessible to this
        # Run reader; effect/claim IDs and native binding never leave the store.
        displayed = sorted(uncertain, key=lambda item: (item[0] is not None, item[0] or "", item[1]))[:20]
        reconciliation = [{"taskId":task,"operation":kind,
                           "attempt":tasks[task]["attempt"] if task is not None else None}
                          for task,kind in displayed]
        return {"run":run_id,"sequence":snapshot["sequence"],"generation":snapshot["generation"],
                "status":progress,"taskCount":len(tasks),"acceptedTaskCount":accepted,
                "pendingLeadRequests":pending,"uncertainEffectCount":len(uncertain),
                "reconciliation":reconciliation,"mcpWrites":mcp_writes,"gates":verdicts,
                **({"browserWrites":browser_writes} if any(browser_writes.values()) else {}),
                **({"storeInstance":snapshot["storeInstance"]} if selection is not None else {})}

    def accept_git_task(self, principal, run_id, request, *, runbox, store_instance):
        """Trusted host entry point. Recheck the checkout before the Run CAS.

        A successful receipt accepts the immutable commit, not future checkout
        state. No external Git I/O is done in the SQLite writer transaction.
        """
        from .worktree_changes import preview_git_review_head

        stream = "run/" + identifier(run_id)
        self.store._authorize(principal,"AcceptTask",stream)
        self.store._authorize(principal,"GitReviewHead",stream)
        if (not isinstance(store_instance,str) or not re.fullmatch(r"[a-f0-9]{32}",store_instance)
                or not isinstance(request,dict) or set(request)!={"version","generation","key","payload"}
                or not isinstance(request["payload"],dict)
                or set(request["payload"])!={"taskId","attempt","digest"}):
            raise Rejected("VALIDATION")
        payload = dict(request["payload"])
        request = {**request,"payload":{**payload,"storeInstance":store_instance}}
        task_id = identifier(payload["taskId"])
        candidate = digest(payload["digest"])
        selection = {"sequence":request["version"],"generation":request["generation"],
                     "attempt":payload["attempt"],"storeInstance":store_instance}
        failure = None
        try:
            preview_git_review_head(self.store,principal,run_id,task_id,runbox,
                                    selection=selection,reviewed_digest=candidate)
        except Rejected as exc:
            # Store may still return an exact existing receipt. A failed
            # observation can never authorize a new state transition.
            failure = exc
        with self.store.transaction() as db:
            if self.store.instance(db) != store_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            return self.command(principal,run_id,"AcceptTask",request,connection=db,
                                _git_accept_context=(store_instance,failure))

    def command(self, principal, run_id, name, request, *, connection=None, settle_unsent_stop=False,
                _git_accept_context=None, _native_remote_stop=False):
        stream = "run/" + identifier(run_id)
        actions = {
            "CreateRun": self._create,
            "ReplaceSupervisor": self._replace_supervisor,
            "AddTask": self._add,
            "SetTaskDependencies": self._set_task_dependencies,
            "RequestTask": self._request_task,
            "ApproveTaskRequest": self._approve_task_request,
            "Assign": self._assign,
            "ConfirmNativeBinding": self._bind,
            "Handback": self._handback,
            "Review": self._review,
            "RequestRevision": self._revise,
            "AcceptTask": self._accept,
            "VerifyRun": self._verify_run,
            "CompleteRun": self._complete_run,
            "StopRun": self._stop,
            "StopPeer": self._stop_peer,
            "ConfirmPeerStop": self._confirm_peer_stop,
            "ConfirmRunStop": self._confirm_stop,
        }
        if name not in actions:
            raise Rejected("UNSUPPORTED")
        # Only the internal dispatcher may acknowledge Stop after native
        # readback and claim/generation validation in the same transaction.
        if name in {"ConfirmPeerStop", "ConfirmRunStop"} and connection is None:
            raise Rejected("NATIVE_STOP_DISPATCH_REQUIRED")
        if not isinstance(request, dict) or set(request) != {"version", "generation", "key", "payload"} or not isinstance(request["payload"], dict):
            raise Rejected("VALIDATION")

        if name == "ReplaceSupervisor" or (name == "ApproveTaskRequest" and "storeInstance" in request["payload"]):
            # Check the selected store before reading any idempotency receipt.
            self.store._authorize(principal,name,stream)
            instance = request["payload"].get("storeInstance")
            if not isinstance(instance,str) or not re.fullmatch(r"[a-f0-9]{32}",instance):
                raise Rejected("VALIDATION")
            if connection is None:
                with self.store.transaction() as db:
                    return self.command(principal,run_id,name,request,connection=db)
            if self.store.instance(connection) != instance:
                raise Rejected("STORE_INSTANCE_CHANGED")

        review_instance = None

        def handler(db, state, payload):
            nonlocal review_instance
            if name != "CreateRun" and not state:
                raise Rejected("NOT_FOUND")
            if state.get("completed"):
                raise Rejected("RUN_COMPLETED")
            if state.get("stopped") and name != "ConfirmRunStop":
                raise Rejected("STOPPED")
            if name == "ConfirmNativeBinding" and connection is None:
                tid = identifier(payload.get("taskId"))
                if "loadedSkills" in payload or state.get("tasks",{}).get(tid,{}).get("requiredSkills"):
                    raise Rejected("REQUIRED_SKILL_DISPATCH_ONLY")
            if name == "RequestTask":
                if principal.subject != state["createdBy"]:
                    raise Rejected("SCOPE_DENIED")
                if self._task_submission_cancelled(db,stream,identifier(payload.get("requestId"))):
                    raise Rejected("TASK_SUBMISSION_CANCELLED")
            if name == "RequestRevision":
                from .migration import leased_move_holds_dispatch
                tid = identifier(payload.get("taskId"))
                current = state.get("tasks",{}).get(tid,{})
                if principal.subject == state.get("lead") and leased_move_holds_dispatch(db,run_id,tid,current.get("peer")):
                    raise Rejected("MIGRATION_DISPATCH_HELD")
            if name == "AcceptTask":
                self._lead(principal.subject,state)
                tid, task = self._task(state,payload,{"REVIEWING"})
                from .migration import leased_move_unsettled
                if leased_move_unsettled(db,run_id,task=tid):
                    raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")
                if task.get("gitCommit") is not None or "storeInstance" in payload:
                    if _git_accept_context is None:
                        raise Rejected("TRUSTED_GIT_RECHECK_REQUIRED")
                    if _git_accept_context[1] is not None:
                        raise _git_accept_context[1]
                    if (task.get("gitCommit") is None or connection is None
                            or self.store.instance(db) != _git_accept_context[0]):
                        raise Rejected("TRUSTED_GIT_RECHECK_REQUIRED")
            result = actions[name](principal.subject, state, payload)
            if name == "Review" and self.telemetry is not None and connection is None:
                try:
                    review_instance = self.store.instance(db)
                except Exception:
                    pass
            if name == "CompleteRun":
                from .mcp import mcp_write_summary
                if any(mcp_write_summary(db,stream).values()):
                    raise Rejected("RUN_MCP_WRITE_UNSETTLED")
                from .browser_form_permits import form_write_summary
                if any(form_write_summary(db,run_id).values()):
                    raise Rejected("RUN_BROWSER_WRITE_UNSETTLED")
                from .migration import leased_move_unsettled
                if leased_move_unsettled(db,run_id):
                    raise Rejected("MIGRATION_RECONCILIATION_REQUIRED")
            if name == "StopPeer":
                if _native_remote_stop:
                    if connection is None or settle_unsent_stop:
                        raise Rejected("NATIVE_STOP_DISPATCH_REQUIRED")
                    result[2]["nativeRemote"] = True
                db.execute("UPDATE effects SET state=CASE WHEN state='pending' THEN 'fenced' ELSE 'uncertain' END"
                           " WHERE stream=? AND state IN ('pending','claimed') AND json_extract(body,'$.taskId')=?"
                           " AND json_extract(body,'$.peer')=? AND json_extract(body,'$.attempt')=? AND"
                           " json_extract(body,'$.kind') IN ('launch','revise')",
                           (stream,payload["taskId"],payload["peer"],payload["attempt"]))
                task = state["tasks"][payload["taskId"]]
                if settle_unsent_stop and proven_unsent_launch(db,stream,payload["taskId"],task,request["generation"]):
                    task["status"] = "STOPPED"
                    task["stopProof"] = "UNSENT_LAUNCH"
                    return state,{**result[1],"status":"STOPPED","proof":"UNSENT_LAUNCH"},None,False
            if name == "StopRun":
                from .browser import Browser
                # Dispatch and Stop use the same write lock. Any claim that
                # remains cannot be dispatched again after the Run is fenced.
                Browser._quarantine_form_claims(db,run=run_id)
            if name == "StopRun" and settle_unsent_stop:
                if all(proven_unsent_launch(db,stream,task_id,task,request["generation"],allow_pending=True)
                       for task_id,task in state["tasks"].items() if "peer" in task and task["status"]!="ACCEPTED"):
                    state["stopReceipt"].update(status="STOPPED",proof="NO_NATIVE_LAUNCH")
                    # Store.execute still advances the epoch and fences pending effects in this transaction.
                    return state,{"status":"STOPPED","proof":"NO_NATIVE_LAUNCH"},None,True
            if name == "Assign":
                task_id, worktree = payload["taskId"], payload["worktree"]
                owner = db.execute("SELECT stream,task FROM kernel_worktree_refs WHERE worktree=?", (worktree,)).fetchone()
                if owner and (owner["stream"],owner["task"]) != (stream,task_id):
                    raise Rejected("WORKTREE_IN_USE")
                db.execute("INSERT OR IGNORE INTO kernel_worktree_refs VALUES(?,?,?)", (worktree,stream,task_id))
            return result

        receipt = self.store.execute(principal, stream=stream, action=name, key=request["key"],
                                     expected_version=request["version"], generation=request["generation"],
                                     payload=request["payload"], apply=handler, connection=connection)
        # A cached receipt never ran the handler. An outer transaction can still
        # roll back, so only publish after this command's own commit.
        if review_instance is not None:
            try:
                data = receipt["data"]
                operation = sha256(canonical([review_instance,stream,receipt["sequence"]]).encode()).hexdigest()
                self.telemetry.emit(Trace(
                    run_id,data["taskId"],data["attempt"],receipt["generation"],operation,operation,
                    "review","confirmed" if data["passed"] else "failed",time.time_ns() // 1_000_000,
                    artifact=data["digest"],
                ))
            except Exception:
                # Observability must not change a committed review receipt.
                pass
        return receipt

    @staticmethod
    def _task(state, p, allowed):
        task_id = identifier(p.get("taskId"))
        task = state["tasks"].get(task_id)
        if task is None:
            raise Rejected("NOT_FOUND")
        if task["status"] not in allowed:
            raise Rejected("INVALID_TRANSITION")
        return task_id, task

    @staticmethod
    def _lead(actor, state):
        if actor != state["lead"]:
            raise Rejected("SCOPE_DENIED")

    @staticmethod
    def _create(actor, state, p):
        if state:
            raise Rejected("ALREADY_EXISTS")
        lead, supervisor = identifier(p.get("lead")), identifier(p.get("supervisor"))
        if lead == supervisor or not isinstance(p.get("objective"), str) or not p["objective"].strip():
            raise Rejected("VALIDATION")
        return {"lead": lead, "supervisor": supervisor, "createdBy": actor, "objective": p["objective"],
                "stopped": False, "completed": False, "requiredGates": ["integration"], "tasks": {}, "taskRequests": {}}, {"lead": lead, "supervisor": supervisor}, None, False

    @staticmethod
    def _replace_supervisor(actor, state, payload):
        if actor != state["createdBy"]:
            raise Rejected("SCOPE_DENIED")
        if set(payload) != {"previous","supervisor","reason","storeInstance"}:
            raise Rejected("VALIDATION")
        previous, supervisor = (identifier(payload[key]) for key in ("previous","supervisor"))
        reason = payload["reason"]
        if (not isinstance(reason,str) or not 1 <= len(reason) <= 240 or not reason.strip()
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in reason)):
            raise Rejected("VALIDATION")
        if previous != state["supervisor"]:
            raise Rejected("SUPERVISOR_CHANGED")
        if supervisor == previous:
            raise Rejected("SUPERVISOR_UNCHANGED")
        if (supervisor == state["lead"] or any(supervisor in (task.get("peer"),task.get("reviewer"))
                                                 for task in state["tasks"].values())):
            raise Rejected("ROLE_CONFLICT")
        state["supervisor"] = supervisor
        return state,{"previous":previous,"supervisor":supervisor,"changedBy":actor,
                      "reason":reason,"recordedAt":int(time.time())},None,False

    def _task_submission_context(self, db, principal, stream, instance):
        if instance != self.store.instance(db):
            raise Rejected("STORE_INSTANCE_CHANGED")
        row = db.execute("SELECT state,version,generation FROM aggregates WHERE stream=?",(stream,)).fetchone()
        if row is None:
            raise Rejected("NOT_FOUND")
        state = json.loads(row["state"])
        if principal.subject != state["createdBy"]:
            raise Rejected("SCOPE_DENIED")
        return row,state

    def reserve_task_submission(self, principal, run, instance, payload):
        """Reserve the exact payload before dispatch, across worker registrations."""
        stream = "run/" + identifier(run)
        self.store._authorize(principal,"RequestTask",stream)
        if not isinstance(payload,dict):
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            row,state = self._task_submission_context(db,principal,stream,instance)
            if state.get("completed") or state.get("stopped"):
                raise Rejected("RUN_CLOSED")
            if self._task_submission_cancelled(db,stream,identifier(payload.get("requestId"))):
                raise Rejected("TASK_SUBMISSION_CANCELLED")
            # Validation mutates only the in-memory copy, not the Lead's inbox.
            self._request_task(principal.subject,state,payload)
            encoded = canonical(payload)
            try:
                size = len(encoded.encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise Rejected("VALIDATION") from exc
            if size > 61*1024:
                raise Rejected("TOO_LARGE")
            existing = db.execute("SELECT generation,payload FROM task_submission_intents WHERE stream=?",
                                  (stream,)).fetchone()
            if existing and (existing["generation"] != row["generation"] or existing["payload"] != encoded):
                raise Rejected("TASK_SUBMISSION_PENDING")
            db.execute("INSERT OR IGNORE INTO task_submission_intents VALUES(?,?,?)",
                       (stream,row["generation"],encoded))
            return {"status":"PENDING","requestId":payload["requestId"],"generation":row["generation"]}

    @staticmethod
    def _task_submission_cancelled(db, stream, request_id):
        return db.execute("SELECT 1 FROM task_submission_cancellations WHERE stream=? AND request_id=?",
                          (stream,request_id)).fetchone() is not None

    def cancel_task_submission(self, principal, run, instance, request_id):
        stream = "run/" + identifier(run)
        self.store._authorize(principal,"RequestTask",stream)
        request_id = identifier(request_id)
        with self.store.transaction() as db:
            row,state = self._task_submission_context(db,principal,stream,instance)
            if request_id in state.get("taskRequests",{}):
                raise Rejected("TASK_ALREADY_SUBMITTED")
            receipt = {"status":"CANCELLED","requestId":request_id}
            if self._task_submission_cancelled(db,stream,request_id):
                return receipt
            pending = db.execute("SELECT generation,payload FROM task_submission_intents WHERE stream=?",
                                 (stream,)).fetchone()
            if pending and (pending["generation"] != row["generation"] or
                            json.loads(pending["payload"])["requestId"] != request_id):
                raise Rejected("TASK_SUBMISSION_UNAVAILABLE")
            if db.execute("SELECT count(*) FROM task_submission_cancellations WHERE stream=?",(stream,)).fetchone()[0] >= 500:
                raise Rejected("CAPACITY")
            # Even without a reservation, another worker may still receive this ID.
            db.execute("INSERT INTO task_submission_cancellations VALUES(?,?)",(stream,request_id))
            if pending:
                db.execute("DELETE FROM task_submission_intents WHERE stream=?",(stream,))
            return receipt

    def pending_task_submission(self, principal, run, instance, *, mirrored_request_id=None):
        stream = "run/" + identifier(run)
        self.store._authorize(principal,"RequestTask",stream)
        if mirrored_request_id is not None:
            mirrored_request_id = identifier(mirrored_request_id)
        with self.store.transaction() as db:
            row,state = self._task_submission_context(db,principal,stream,instance)
            pending = db.execute("SELECT generation,payload FROM task_submission_intents WHERE stream=?",
                                 (stream,)).fetchone()
            if pending and (state.get("completed") or state.get("stopped") or pending["generation"] != row["generation"]):
                db.execute("DELETE FROM task_submission_intents WHERE stream=?",(stream,))
                pending = None
            payload = json.loads(pending["payload"]) if pending else None
            if mirrored_request_id is not None:
                return {"pending":payload,"mirroredRequestCancelled":
                        self._task_submission_cancelled(db,stream,mirrored_request_id)}
            return payload

    def commit_task_submission(self, principal, run, instance, request_id):
        stream = "run/" + identifier(run)
        self.store._authorize(principal,"RequestTask",stream)
        request_id = identifier(request_id)
        with self.store.transaction() as db:
            row,state = self._task_submission_context(db,principal,stream,instance)
            pending = db.execute("SELECT generation,payload FROM task_submission_intents WHERE stream=?",
                                 (stream,)).fetchone()
            if state.get("completed") or state.get("stopped") or not pending or pending["generation"] != row["generation"]:
                raise Rejected("TASK_SUBMISSION_UNAVAILABLE")
            payload = json.loads(pending["payload"])
            if payload["requestId"] != request_id:
                raise Rejected("TASK_SUBMISSION_PENDING")
            reply = self.command(principal,run,"RequestTask",{"key":request_id,"payload":payload,
                                 "version":row["version"],"generation":row["generation"]},connection=db)
            db.execute("DELETE FROM task_submission_intents WHERE stream=?",(stream,))
            return reply

    def _request_task(self, actor, state, p):
        if actor != state["createdBy"]:
            raise Rejected("SCOPE_DENIED")
        if set(p) != {"requestId", "goal", "scope", "output", "criteria", "paths"}:
            raise Rejected("VALIDATION")
        rid = identifier(p["requestId"])
        fields = [p[k] for k in ("goal", "scope", "output")]
        if any(not isinstance(x, str) or not x.strip() or len(x) > 4096 for x in fields):
            raise Rejected("VALIDATION")
        criteria, paths = p["criteria"], p["paths"]
        if (not isinstance(criteria,list) or not 0 < len(criteria) <= 100 or
            not all(isinstance(x,str) and x.strip() and len(x)<=512 for x in criteria) or len(set(criteria)) != len(criteria) or
            not isinstance(paths,list) or len(paths)>16 or not all(isinstance(x,str) and x.strip() and len(x)<=1024
                and not any(ord(c)<32 for c in x) for x in paths)):
            raise Rejected("VALIDATION")
        requests = state.setdefault("taskRequests", {})
        if rid in requests:
            raise Rejected("ALREADY_EXISTS")
        if len(requests) >= 500:
            raise Rejected("CAPACITY")
        # Paths are opaque user-supplied references, never resolved or read by the control plane.
        requests[rid] = {"status":"PENDING_LEAD","requestedBy":actor,"goal":p["goal"],"scope":p["scope"],
                         "output":p["output"],"criteria":criteria,"paths":paths}
        return state, {"requestId":rid,"status":"PENDING_LEAD","lead":state["lead"]}, None, False

    def _approve_task_request(self, actor, state, p):
        self._lead(actor, state)
        rid = identifier(p.get("requestId"))
        request = state.get("taskRequests", {}).get(rid)
        if request is None:
            raise Rejected("NOT_FOUND")
        if request["status"] != "PENDING_LEAD":
            raise Rejected("INVALID_TRANSITION")
        task_id = identifier(p.get("taskId"))
        goal = {k: request[k] for k in ("goal","scope","output","paths")}
        state, public, effect, fence = self._add(actor, state, {"taskId":task_id,"criteria":request["criteria"],
                     "contract":goal,"dependencies":p.get("dependencies",[]),"requiredSkills":p.get("requiredSkills",[])})
        request.update(status="ACCEPTED_BY_LEAD",taskId=task_id)
        return state, {"requestId":rid, **public}, effect, fence

    def _add(self, actor, state, p):
        self._lead(actor, state)
        task = identifier(p.get("taskId"))
        deps = p.get("dependencies", [])
        if not isinstance(deps, list) or not all(isinstance(x, str) for x in deps):
            raise Rejected("VALIDATION")
        if task in state["tasks"] or len(set(deps)) != len(deps) or not set(deps) <= state["tasks"].keys():
            raise Rejected("INVALID_GRAPH")
        # A newly inserted task can reference only existing nodes.
        criteria = p.get("criteria")
        contract = p.get("contract")
        if (not isinstance(criteria, list) or not criteria or
            not all(isinstance(x, str) and x.strip() for x in criteria) or len(set(criteria)) != len(criteria) or
            not isinstance(contract, dict) or
            any(not isinstance(contract.get(k), str) or not contract[k].strip() for k in ("goal", "scope", "output"))):
            raise Rejected("VALIDATION")
        required = p.get("requiredSkills",[])
        if not isinstance(required,list) or len(required)>16:
            raise Rejected("VALIDATION")
        from .skills import _name as skill_name
        required = [skill_name(skill) for skill in required]
        if len(set(required)) != len(required):
            raise Rejected("VALIDATION")
        state["tasks"][task] = {"dependencies": deps, "requiredSkills":sorted(required), "criteria": criteria, "contract": contract,
                                "status": "READY", "attempt": 0, "history": []}
        return state, {"taskId": task, "status": "READY"}, None, False

    def _set_task_dependencies(self, actor, state, p):
        self._lead(actor,state)
        if set(p) != {"taskId","dependencies"} or not isinstance(p["dependencies"],list):
            raise Rejected("VALIDATION")
        task_id,task = self._task(state,p,{"READY"})
        if task["attempt"] != 0:
            raise Rejected("INVALID_TRANSITION")
        deps = [identifier(dep) for dep in p["dependencies"]]
        tasks = state["tasks"]
        if len(set(deps)) != len(deps) or not set(deps) <= tasks.keys():
            raise Rejected("INVALID_GRAPH")
        # Only this Task's outgoing edges change. A new cycle can therefore
        # only occur if a proposed prerequisite can already reach this Task.
        pending = list(deps)
        seen = set()
        while pending:
            dep = pending.pop()
            if dep == task_id:
                raise Rejected("INVALID_GRAPH")
            if dep not in seen:
                seen.add(dep)
                pending.extend(tasks[dep]["dependencies"])
        task["dependencies"] = deps
        return state, {"taskId":task_id,"dependencies":deps}, None, False

    def _assign(self, actor, state, p):
        self._lead(actor, state)
        tid, task = self._task(state, p, {"READY"})
        if any(state["tasks"][dep]["status"] != "ACCEPTED" for dep in task["dependencies"]):
            raise Rejected("WAITING_FOR_DEPENDENCIES")
        peer, reviewer, worktree = (identifier(p.get(k)) for k in ("peer", "reviewer", "worktree"))
        if len({peer, reviewer, state["lead"], state["supervisor"]}) != 4:
            raise Rejected("ROLE_CONFLICT")
        if any(other.get("worktree") == worktree and other["status"] != "ACCEPTED" for other in state["tasks"].values()):
            raise Rejected("WORKTREE_IN_USE")
        task.update(peer=peer, reviewer=reviewer, worktree=worktree, status="ASSIGNED", attempt=1, binding=None)
        outcome = {"taskId": tid, "peer": peer, "worktree": worktree, "attempt": 1}
        return state, outcome, {"kind": "launch", **outcome}, False

    def _bind(self, actor, state, p):
        tid, task = self._task(state, p, {"ASSIGNED"})
        if type(p.get("attempt")) is not int or p["attempt"] != task["attempt"]:
            raise Rejected("STALE_ATTEMPT")
        binding = {k: identifier(p.get(k)) for k in ("provider", "thread", "worktree", "peer")}
        if binding["worktree"] != task["worktree"] or binding["peer"] != task["peer"]:
            raise Rejected("BINDING_MISMATCH")
        if task["binding"] is not None and task["binding"] != binding:
            raise Rejected("NATIVE_THREAD_MISMATCH")
        required = task.get("requiredSkills", [])
        loaded = p.get("loadedSkills", [])
        if not isinstance(loaded, list) or len(loaded) != len(required) or any(
            not isinstance(item, dict) or set(item) != {"id", "digest"} or item["id"] != skill
            for item, skill in zip(loaded, required)
        ):
            raise Rejected("SKILL_LOAD_READBACK_UNVERIFIED")
        if loaded:
            loaded = [{"id":item["id"], "digest":digest(item["digest"])} for item in loaded]
        task.update(binding=binding, status="IN_PROGRESS")
        return state, {"taskId": tid, "attempt": task["attempt"],
                       **({"loadedSkills":loaded} if loaded else {})}, None, False

    def _handback(self, actor, state, p):
        tid, task = self._task(state, p, {"IN_PROGRESS"})
        if actor != task["peer"]:
            raise Rejected("SCOPE_DENIED")
        if type(p.get("attempt")) is not int or p["attempt"] != task["attempt"]:
            raise Rejected("STALE_ATTEMPT")
        contents = digest(p.get("digest"))
        evidence = p.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise Rejected("INSUFFICIENT_EVIDENCE")
        for item in evidence:
            identifier(item)
        commit = None
        if "gitCommit" in p:
            commit = p["gitCommit"]
            if git_review_digest(commit) != contents:
                raise Rejected("GIT_HANDBACK_DIGEST_MISMATCH")
        elif task.get("gitCommit") is not None:
            raise Rejected("GIT_HANDBACK_REQUIRED")
        task.update(digest=contents, evidence=evidence, status="REVIEWING", review=None)
        pin = {"gitCommit": commit} if commit is not None else {}
        task.update(pin)
        task["history"].append({"attempt":task["attempt"],"digest":contents,"evidence":evidence,**pin})
        return state, {"taskId": tid, "attempt": task["attempt"], "digest": contents}, None, False

    @staticmethod
    def _git_open_findings(task, *, including_current=False):
        # Each earlier failed review must be accounted for on the final
        # candidate, even if a subsequent failing review omits that finding.
        history = task["history"] if including_current else task["history"][:-1]
        return sorted({finding for row in history for finding in (row.get("review") or {}).get("findings",[])})

    @classmethod
    def _git_review_closures(cls, task, supplied):
        needed = cls._git_open_findings(task)
        if not isinstance(supplied,dict) or set(supplied) != set(needed):
            raise Rejected("GIT_FINDING_CLOSURE_REQUIRED")
        available = set(task["evidence"])
        for ref in supplied.values():
            if identifier(ref) not in available:
                raise Rejected("GIT_FINDING_EVIDENCE_MISMATCH")
        return dict(supplied)

    def _review(self, actor, state, p):
        tid, task = self._task(state, p, {"REVIEWING"})
        if actor != task["reviewer"]:
            raise Rejected("SCOPE_DENIED")
        if type(p.get("attempt")) is not int or p["attempt"] != task["attempt"] or p.get("digest") != task["digest"] or task["review"] is not None:
            raise Rejected("REJECT_STALE_REVIEW")
        checks, findings = p.get("checks"), p.get("findings", [])
        if not isinstance(checks, dict) or set(checks) != set(task["criteria"]) or any(type(x) is not bool for x in checks.values()):
            raise Rejected("VALIDATION")
        passed = all(checks.values())
        if not isinstance(findings, list) or (not passed and not findings) or (passed and findings):
            raise Rejected("VALIDATION")
        for item in findings:
            identifier(item)
        review = {"passed": passed, "findings": findings, "checks": checks, "actor": actor}
        if task.get("gitCommit") is not None:
            if passed:
                closures = self._git_review_closures(task,p.get("closures",{}))
                if closures:
                    review["closures"] = closures
            elif "closures" in p or len(set(findings)) != len(findings):
                raise Rejected("VALIDATION")
        task["review"] = review
        task["history"][-1]["review"] = review
        if not passed:
            task["status"] = "REVISION_REQUIRED"
        return state, {"taskId": tid, "attempt": task["attempt"], "passed": passed, "digest":task["digest"]}, None, False

    def _revise(self, actor, state, p):
        self._lead(actor, state)
        tid, task = self._task(state, p, {"REVISION_REQUIRED"})
        if type(p.get("attempt")) is not int or p["attempt"] != task["attempt"] or p.get("digest") != task["digest"]:
            raise Rejected("REJECT_STALE_REVIEW")
        task["attempt"] += 1
        task["status"] = "ASSIGNED"
        disposition = {"taskId": tid, "peer": task["peer"], "worktree": task["worktree"], "attempt": task["attempt"]}
        findings = (self._git_open_findings(task,including_current=True) if task.get("gitCommit") is not None
                    else task["review"]["findings"])
        return state, disposition, {"kind":"revise",**disposition,"binding":task["binding"],
                                    "findings":findings}, False

    def _accept(self, actor, state, p):
        self._lead(actor, state)
        tid, task = self._task(state, p, {"REVIEWING"})
        if type(p.get("attempt")) is not int or p["attempt"] != task["attempt"] or p.get("digest") != task["digest"]:
            raise Rejected("REJECT_STALE_REVIEW")
        if not task.get("review") or not task["review"]["passed"]:
            raise Rejected("INSUFFICIENT_EVIDENCE")
        if task.get("gitCommit") is not None:
            self._git_review_closures(task,task["review"].get("closures",{}))
        task["status"] = "ACCEPTED"
        return state, {"taskId": tid, "attempt": task["attempt"], "digest": task["digest"], "status": "ACCEPTED"}, None, False

    @staticmethod
    def _accepted_digest(state):
        tasks = state.get("tasks", {})
        if not tasks or any(task["status"] != "ACCEPTED" for task in tasks.values()) or any(
            request["status"] == "PENDING_LEAD" for request in state.get("taskRequests", {}).values()
        ):
            raise Rejected("RUN_NOT_READY")
        indexed = {key: {"attempt":task["attempt"],"digest":task["digest"]} for key,task in sorted(tasks.items())}
        return sha256(canonical(indexed).encode("utf-8")).hexdigest()

    def _verify_run(self, actor, state, p):
        if actor in {state["lead"],state["createdBy"]} or any(
            actor == task.get("peer") for task in state["tasks"].values()
        ):
            raise Rejected("INDEPENDENT_VERIFIER_REQUIRED")
        candidate = self._accepted_digest(state)
        if p.get("candidate") != candidate:
            raise Rejected("CANDIDATE_MISMATCH")
        checks, evidence = p.get("checks"), p.get("evidence")
        gates = set(state.get("requiredGates", ["integration"]))
        if not isinstance(checks,dict) or set(checks)!=gates or not all(type(v) is bool for v in checks.values()):
            raise Rejected("VALIDATION")
        if not isinstance(evidence,list) or not evidence:
            raise Rejected("INSUFFICIENT_EVIDENCE")
        proof = [identifier(item) for item in evidence]
        state["verification"]={"candidate":candidate,"checks":checks,"verifiedBy":actor,"evidence":proof}
        return state,{"candidate":candidate,"verified":all(checks.values())},None,False

    def _complete_run(self, actor, state, p):
        self._lead(actor,state)
        candidate = self._accepted_digest(state)
        if p.get("candidate") != candidate:
            raise Rejected("CANDIDATE_MISMATCH")
        proof = state.get("verification") or {}
        if proof.get("candidate")!=candidate or not proof.get("checks") or not all(proof["checks"].values()):
            raise Rejected("RUN_VERIFICATION_REQUIRED")
        state["completed"]=True
        return state,{"status":"COMPLETED","candidate":candidate},None,False

    @staticmethod
    def _peer_target(state, p, allowed):
        taskid, task = Kernel._task(state,p,allowed)
        if (identifier(p.get("peer")) != task["peer"] or type(p.get("attempt")) is not int or
            p["attempt"] != task["attempt"]):
            raise Rejected("STALE_PEER_TARGET")
        return taskid, task

    def _stop_peer(self, actor, state, p):
        if actor not in {state["lead"],state["createdBy"]}:
            raise Rejected("SCOPE_DENIED")
        tid, task = self._peer_target(state,p,{"ASSIGNED","IN_PROGRESS","REVIEWING","REVISION_REQUIRED"})
        task["stateBeforeStop"] = task["status"]
        task["status"] = "STOPPING"
        target = {"taskId":tid,"peer":task["peer"],"attempt":task["attempt"],"status":"STOPPING"}
        effect = {"kind":"stop-peer","taskId":tid,"peer":task["peer"],"attempt":task["attempt"],
                  "worktree":task["worktree"],"binding":task["binding"]}
        return state, target, effect, False

    def _confirm_peer_stop(self, actor, state, p):
        tid, task = self._peer_target(state,p,{"STOPPING"})
        if p.get("binding") != task["binding"] or p.get("worktree") != task["worktree"]:
            raise Rejected("NATIVE_STOP_UNVERIFIED")
        task["status"]="STOPPED"
        return state, {"taskId":tid,"peer":task["peer"],"status":"STOPPED"}, None, False

    def _stop(self, actor, state, p):
        if actor not in {state["lead"], state["createdBy"]}:
            raise Rejected("SCOPE_DENIED")
        state["stopped"] = True
        peers = sorted({t["peer"] for t in state["tasks"].values()
                        if "peer" in t and t["status"] not in {"ACCEPTED","STOPPED"}})
        state["stopReceipt"] = {"status":"STOPPING","peers":peers}
        return state, {"status":"STOPPING"}, {"kind":"stop","peers":peers}, True

    def _confirm_stop(self, actor, state, payload):
        awaiting = state.get("stopReceipt")
        if not state.get("stopped") or not awaiting or awaiting.get("status") != "STOPPING":
            raise Rejected("INVALID_TRANSITION")
        peers = payload.get("peers")
        if not isinstance(peers,list) or not all(isinstance(x,str) for x in peers) or sorted(peers)!=awaiting["peers"]:
            raise Rejected("NATIVE_STOP_UNVERIFIED")
        awaiting["status"] = "STOPPED"
        return state, {"status":"STOPPED"}, None, False
