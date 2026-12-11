"""Bounded stdio transport for a trusted host adapter, not a network listener.

The embedding host chooses the principal from its authenticated context. The
panel cannot select a principal, grants, process executable, or state path.
"""
import argparse
from hashlib import sha256
import json
import re
from pathlib import Path
import sqlite3
import sys
import time

from .automation import Automation, Daily
from .bots import Bots
from .cockpit import QuotaCache
from .file_identity import UnsafeSQLiteFiles, checked_sqlite_files
from .kernel import Kernel, identifier
from .memory import Memory
from .store import Principal, Rejected, Store, canonical

MAX_LINE = 64 * 1024
MAX_RESPONSE = 1024 * 1024
OPERATIONS = {"read", "LeadRequests", "SupervisorOverview", "CreateRun", "ReplaceSupervisor", "RequestTask", "ApproveTaskRequest", "AddTask", "SetTaskDependencies", "Assign", "ConfirmNativeBinding", "Handback",
              "Review", "RequestRevision", "AcceptTask", "VerifyRun", "CompleteRun", "StopRun", "StopPeer"}
BOT_OPERATIONS = {"BotCreate": "bot.manage", "BotStoreContext":"bot.manage", "BotCreationState":"bot.manage", "BotHistory": "bot.read", "BotRunOverview": "bot.read",
                  "BotMemorySearch": "bot.read", "BotMemoryOpen": "bot.read", "BotMemoryCompare": "bot.read", "BotMemoryCorrect": "bot.read", "BotMemoryDelete": "bot.read", "BotPause": "bot.manage",
                  "BotScheduleSetEnabled": "bot.manage", "BotSchedulePreview": "bot.manage",
                  "BotScheduleSave": "bot.manage", "BotSetBudget": "bot.budget"}


# Explicit admin-only host operations; do not add to the panel grant map.
PLUGIN_MCP_OPERATIONS = {"PluginStatus": ("read", {"storeInstance"}),
                         "PluginReadiness": ("read", {"storeInstance"}),
                         "PluginPrepare": ("manage", {"storeInstance", "manifest", "digest"}),
                         "PluginActivate": ("attest", {"storeInstance", "epoch", "digest", "provenDigest", "granted"}),
                         "PluginMcpBind": ("manage", {"storeInstance", "run", "server", "epoch", "serverRevision"}),
                         "PluginDisable": ("manage", {"storeInstance", "epoch"}),
                         "PluginRemove": ("manage", {"storeInstance", "epoch", "retention"})}


def _plugin_control(store, principal, stream, action, body):
    from .plugins import Plugins

    if action not in PLUGIN_MCP_OPERATIONS:
        raise Rejected("UNSUPPORTED")
    grant, fields = PLUGIN_MCP_OPERATIONS[action]
    store._authorize(principal, "plugin." + grant, stream)
    if set(body) != fields:
        raise Rejected("VALIDATION")
    instance = body["storeInstance"]
    if not isinstance(instance, str) or not re.fullmatch(r"[a-f0-9]{32}", instance):
        raise Rejected("VALIDATION")
    plugin = stream.removeprefix("plugin/")
    selected = Store(store.path, initialize=False, expected_instance=instance)
    service = Plugins(selected, initialize=False)
    if action == "PluginStatus":
        return service.status(principal, plugin)
    if action == "PluginReadiness":
        return service.readiness(principal, plugin)
    if action == "PluginPrepare":
        if not isinstance(body["manifest"], dict) or body["manifest"].get("id") != plugin:
            raise Rejected("SCOPE_DENIED")
        return Plugins(selected).prepare(principal, body["manifest"], body["digest"])
    if action == "PluginActivate":
        granted = body["granted"]
        if (not isinstance(granted, list) or len(granted) > 100 or
                any(not isinstance(cap, str) or len(cap) > 80 for cap in granted)):
            raise Rejected("VALIDATION")
        return service.activate(principal, plugin, body["digest"], epoch=body["epoch"],
                                proven_digest=body["provenDigest"], granted=granted)
    if action == "PluginDisable":
        return service.disable(principal, plugin, epoch=body["epoch"])
    if action == "PluginRemove":
        return service.remove(principal, plugin, epoch=body["epoch"], retention=body["retention"])
    scope = "run/" + identifier(body["run"])
    service.bind_mcp_server(principal, plugin, scope, body["server"], epoch=body["epoch"],
                            server_revision=body["serverRevision"])
    return {"bound": True}


ORCA_LAUNCH_OPERATIONS = {"OrcaLeadBegin", "OrcaLeadAcknowledge", "OrcaLeadReadAck", "OrcaLeadRegister", "OrcaLeadResolve", "OrcaLeadCheckOwner"}
ORCA_FOCUS_READS = frozenset({"OrcaLeadResolve", "OrcaLeadCheckOwner"})
ROLE_READ_ONLY = frozenset({"LeadRequests", "SupervisorOverview"})
BOT_MEMORY_READS = frozenset({"BotMemorySearch", "BotMemoryOpen", "BotMemoryCompare"})
BOT_MEMORY_WRITES = frozenset({"BotMemoryCorrect", "BotMemoryDelete"})
PROFILE_OPERATIONS = {"ReadRoleProfiles":"role_profile.read","SaveRoleProfile":"role_profile.write"}
WORKTREE_READS = frozenset({"WorktreeChanges", "WorktreeRetention"})
TASK_SUBMISSIONS = frozenset({"ReserveTaskSubmission", "PendingTaskSubmission",
                              "CommitTaskSubmission", "CancelTaskSubmission"})


def _orca_launch(store, principal, run, operation, body):
    # The worker's normal panel grant map does not contain these verbs.
    # Only a host-controlled adapter may supply the CLI grants.
    from .orca_launches import OrcaLaunchIntent, OrcaLaunchRegistry, OrcaLeadLaunch

    if "storeInstance" in body:
        # The trusted host carries its already observed profile identity to
        # every bridge invocation. Recheck on each SQLite transaction rather
        # than fencing in a separate read that a restore could race.
        instance = body["storeInstance"]
        if not isinstance(instance, str) or not re.fullmatch(r"[0-9a-f]{32}", instance):
            raise Rejected("VALIDATION")
        store = Store(store.path, initialize=False, expected_instance=instance)
        body = {key: value for key, value in body.items() if key != "storeInstance"}
    stream = "run/" + run
    if operation == "OrcaLeadResolve":
        store._authorize(principal, "orca.launch.focus", stream)
        if set(body) not in ({"runtimeId"},{"runtimeId","requireAck"}) or (
                "requireAck" in body and body["requireAck"] is not True):
            raise Rejected("VALIDATION")
        require_ack = body.get("requireAck",False)
        row = OrcaLaunchRegistry(store, initialize=False).resolve(
            principal, run, body["runtimeId"], require_ack=require_ack)
        return row if require_ack or row is None else row.focus_binding()

    if operation == "OrcaLeadCheckOwner":
        store._authorize(principal, "orca.launch.focus", stream)
    else:
        store._authorize(principal, "orca.launch.record", stream)
        store._authorize(principal, "orca.launch.record", "host/local")
    core = ("run", "generation", "lead", "launchId", "runtimeId")
    if body.get("run") != run or body.get("hostId") != "local":
        raise Rejected("SCOPE_DENIED")
    if operation == "OrcaLeadRegister":
        fields = (*core, "workspaceId", "terminalId", "sessionId")
    else:
        fields = (*core, "projectId", "workspaceId", "agent")
    extras = {"terminalId"} if operation == "OrcaLeadAcknowledge" else set()
    if set(body) != set(fields) | extras | {"hostId"}:
        raise Rejected("VALIDATION")

    registry = OrcaLaunchRegistry(store, initialize=operation not in ORCA_FOCUS_READS)
    args = [body[name] for name in fields]
    if operation == "OrcaLeadRegister":
        return registry.register(principal, OrcaLeadLaunch(*args), require_ack=True)
    intent = OrcaLaunchIntent(*args)
    if operation == "OrcaLeadCheckOwner":
        return registry.check_owner_plan(principal,intent)
    if operation == "OrcaLeadBegin":
        return registry.begin(principal, intent)
    if operation == "OrcaLeadAcknowledge":
        return registry.acknowledge(principal, intent, body["terminalId"])
    return registry.launch_ack(principal, intent)


def _bot_view_instance(body):
    instance = body.get("storeInstance")
    if not isinstance(instance,str) or not re.fullmatch(r"[a-f0-9]{32}",instance):
        raise Rejected("VALIDATION")
    return instance


def dispatch(store, principal, request, *, native_activity_host=None, runbox_host=None, model_catalog_host=None, memory_correction_source=None, skill_scope_host=None, runbox_paths=(None,None), telemetry=None):
    if not isinstance(request, dict) or set(request) != {"schemaVersion", "stream", "operation", "body"}:
        raise Rejected("VALIDATION")
    if type(request["schemaVersion"]) is not int or request["schemaVersion"] != 1:
        raise Rejected("UNSUPPORTED_SCHEMA")
    stream, action, body = request["stream"], request["operation"], request["body"]
    if not isinstance(stream, str) or not isinstance(body, dict) or not isinstance(action, str):
        raise Rejected("VALIDATION")
    if stream.startswith("plugin/"):
        return _plugin_control(store, principal, stream, action, body)
    if stream.startswith("quota/"):
        if action!="QuotaOverview" or body:
            raise Rejected("UNSUPPORTED")
        viewer = identifier(stream.removeprefix("quota/"))
        store._authorize(principal,"quota.read",stream)
        if principal.subject!=viewer:
            raise Rejected("SCOPE_DENIED")
        return QuotaCache(store, initialize=False).overview(principal,viewer,now=int(time.time()))
    if stream.startswith("bot/"):
        bot_id = identifier(stream.removeprefix("bot/"))
        if action not in BOT_OPERATIONS:
            raise Rejected("UNSUPPORTED")
        store._authorize(principal, BOT_OPERATIONS[action], stream)
        if action == "BotRunOverview":
            if set(body) != {"run","storeInstance"}:
                raise Rejected("VALIDATION")
            return Bots.run_overview(store,principal,bot_id,body["run"],expected_instance=_bot_view_instance(body))
        if action in {"BotStoreContext","BotCreationState","BotCreate"}:
            if action == "BotStoreContext":
                if body:
                    raise Rejected("VALIDATION")
                return Bots.creation_state(store,principal,bot_id)
            expected_fields = {"objective","budget"} | ({"storeInstance"} if action=="BotCreate" else set())
            if (set(body)!=expected_fields or not isinstance(body["objective"],str) or
                    not body["objective"].strip() or len(body["objective"])>4096 or
                    type(body["budget"]) is not int or not 0<=body["budget"]<=10000):
                raise Rejected("VALIDATION")
            if action == "BotCreationState":
                return Bots.creation_state(store,principal,bot_id,intent=body)
            instance = body["storeInstance"]
            if not isinstance(instance,str) or not re.fullmatch(r"[a-f0-9]{32}",instance):
                raise Rejected("VALIDATION")
            return Bots(store,expected_instance=instance).create(
                principal,bot_id,body["objective"],budget=body["budget"],expected_instance=instance)
        if action == "BotHistory":
            if body and set(body) != {"before","storeInstance"}:
                raise Rejected("VALIDATION")
            before = identifier(body["before"]) if body else None
            instance = _bot_view_instance(body) if body else None
            with store.read_snapshot() as db:
                profile = db.execute("SELECT owner FROM bot_profiles WHERE id=?",(bot_id,)).fetchone()
                if not profile or profile["owner"] != principal.subject:
                    raise Rejected("SCOPE_DENIED")
                history = Bots(store,initialize=False).history(principal,bot_id,panel_summary=True,before=before,
                                                               expected_instance=instance,connection=db)
                schedules = Automation(store,initialize=False).bot_schedules(
                    principal,bot_id,now=int(time.time()),include_instance=True,
                    expected_instance=history["storeInstance"],connection=db)
            return {**history, "schedules":schedules}
        if action in BOT_MEMORY_READS | BOT_MEMORY_WRITES:
            store._authorize(principal, "memory.read", stream)
            # Only this Bot's memory is visible. The enclosing host must
            # independently authorize every source; payload cannot add scopes.
            memory_actor = Principal(principal.subject, frozenset(
                grant for grant in principal.grants
                if grant in {"memory.read@" + stream,"memory.manage@" + stream,"memory.write@" + stream} or
                grant.startswith("memory.source.read@source/")))
            as_of = body.get("asOf")
            if "asOf" in body and type(as_of) is not int:
                raise Rejected("VALIDATION")
            fields = set(body) - {"asOf"}
            if action == "BotMemoryCorrect":
                if set(body) != {"recordId","confirmation","content"}:
                    raise Rejected("VALIDATION")
                store._authorize(principal,"memory.manage",stream)
                store._authorize(principal,"memory.write",stream)
                if memory_correction_source is None:
                    raise Rejected("MEMORY_CORRECTION_SOURCE_UNAVAILABLE")
                memory = Memory(store,initialize=False)
                with store.transaction() as db:
                    if Bots._profile(db,bot_id)["owner"] != principal.subject:
                        raise Rejected("SCOPE_DENIED")
                    return memory.correct_confirmed(memory_actor,record_id=body["recordId"],scope=stream,
                           source_id=memory_correction_source,confirmation=body["confirmation"],
                           content=body["content"],connection=db)
            if action == "BotMemoryDelete":
                if set(body) != {"recordId","confirmation"}:
                    raise Rejected("VALIDATION")
                store._authorize(principal,"memory.manage",stream)
                memory = Memory(store,initialize=False)
                with store.transaction() as db:
                    if Bots._profile(db,bot_id)["owner"] != principal.subject:
                        raise Rejected("SCOPE_DENIED")
                    return memory.delete_confirmed(memory_actor,record_id=body["recordId"],scope=stream,
                                                   confirmation=body["confirmation"],connection=db)
            scoped = "storeInstance" in body
            expected = ({"query"} if action == "BotMemorySearch" else {"recordId"})
            if action not in BOT_MEMORY_READS or fields != expected | ({"storeInstance"} if scoped else set()):
                raise Rejected("VALIDATION")
            instance = _bot_view_instance(body) if scoped else None
            # Ownership and source visibility are read from the same generation
            # of SQLite data. This does not create a DB, schema, or write lock.
            memory = Memory(store,initialize=False)
            with store.read_snapshot() as db:
                if Bots._profile(db,bot_id)["owner"] != principal.subject:
                    raise Rejected("SCOPE_DENIED")
                if scoped and store.instance(db) != instance:
                    raise Rejected("STORE_INSTANCE_CHANGED")
                options = dict(scopes=[stream],as_of=as_of,connection=db)
                if action == "BotMemorySearch":
                    result = memory.search(memory_actor,query=body["query"],limit=20,**options)
                elif action == "BotMemoryCompare":
                    result = memory.compare(memory_actor,record_id=body["recordId"],**options)
                else:
                    result = memory.fetch(memory_actor,record_id=body["recordId"],confirm_delete=True,
                                          correction_source=memory_correction_source,**options)
                return {**result,"storeInstance":instance} if scoped else result
        if action in {"BotSetBudget","BotPause"}:
            field = "budget" if action == "BotSetBudget" else "enabled"
            if set(body) != {field,"epoch","storeInstance"}:
                raise Rejected("VALIDATION")
            instance = _bot_view_instance(body)
            bots = Bots(store,expected_instance=instance)
            update = bots.set_budget if action == "BotSetBudget" else bots.set_enabled
            result = update(principal,bot_id,body[field],expected_epoch=body["epoch"],expected_instance=instance)
            return {**result,"storeInstance":instance}
        if action == "BotScheduleSetEnabled":
            instance = body.get("storeInstance")
            if (set(body)!={"triggerId","enabled","generation","storeInstance"} or
                    not isinstance(instance,str) or not re.fullmatch(r"[a-f0-9]{32}",instance)):
                raise Rejected("VALIDATION")
            return Automation(store).set_bot_schedule_enabled(
                principal, bot_id, body["triggerId"], body["enabled"], now=int(time.time()),
                expected_generation=body["generation"],expected_instance=instance)
        if action in {"BotSchedulePreview", "BotScheduleSave"}:
            fields = {"triggerId", "timezone", "hour", "minute", "missed", "storeInstance"}
            saving = action == "BotScheduleSave"
            if set(body) == fields | ({"plan"} if saving else set()) and (not saving or isinstance(body["plan"],str)):
                rule = Daily(body["timezone"],body["hour"],body["minute"],body["missed"])
                selected_store = Store(store.path,initialize=False,expected_instance=_bot_view_instance(body))
                return Automation(selected_store,initialize=saving).plan_bot_schedule(principal,bot_id,body["triggerId"],rule,
                    now=int(time.time()),expected_plan=body.get("plan"))
        raise Rejected("VALIDATION")
    if not stream.startswith("run/"):
        raise Rejected("VALIDATION")
    run_id = identifier(stream.removeprefix("run/"))
    if action in {"RunStoreContext","OwnerCreateRun","RunCreationState"}:
        store._authorize(principal,"CreateRun",stream)
        if action == "RunStoreContext":
            if body:
                raise Rejected("VALIDATION")
            with store.read_snapshot() as db:
                return {"storeInstance":store.instance(db)}
        fields = {"objective"} | ({"storeInstance"} if action=="OwnerCreateRun" else set())
        objective = body.get("objective")
        if set(body)!=fields or not isinstance(objective,str) or not objective.strip() or len(objective)>4096:
            raise Rejected("VALIDATION")
        payload = {"objective":objective,"lead":"lead-"+run_id,"supervisor":"supervisor-"+run_id}
        if action == "OwnerCreateRun":
            expected = body["storeInstance"]
            if not isinstance(expected,str) or not re.fullmatch(r"[a-f0-9]{32}",expected):
                raise Rejected("VALIDATION")
            with store.transaction() as db:
                if store.instance(db)!=expected:
                    raise Rejected("STORE_INSTANCE_CHANGED")
                return Kernel(store).command(principal,run_id,"CreateRun",
                    {"version":0,"generation":1,"key":run_id,"payload":payload},connection=db)
        with store.read_snapshot() as db:
            instance = store.instance(db)
            row = db.execute("SELECT state FROM aggregates WHERE stream=?",(stream,)).fetchone()
            receipt = db.execute("SELECT fingerprint FROM receipts WHERE actor=? AND stream=? AND action='CreateRun' AND key=?",
                                 (principal.subject,stream,run_id)).fetchone()
            if row is not None or receipt is not None:
                fingerprint = sha256(canonical({"targetGeneration":1,"payload":payload}).encode()).hexdigest()
                state = json.loads(row["state"]) if row is not None else None
                if (not state or state.get("createdBy")!=principal.subject or
                        not receipt or receipt["fingerprint"]!=fingerprint or
                        any(state.get(key)!=value for key,value in payload.items())):
                    raise Rejected("RUN_INTENT_CONFLICT")
            return {"run":run_id,"storeInstance":instance,"status":"PRESENT" if row is not None else "ABSENT"}
    if action in ORCA_LAUNCH_OPERATIONS:
        return _orca_launch(store,principal,run_id,action,body)
    if action == "InspectTaskSkillPins":
        from .skills import inspect_task_pins
        return inspect_task_pins(store,principal,stream,skill_scope_host,body)
    if action in PROFILE_OPERATIONS:
        from .role_profiles import read_profiles, save_profile
        if action == "ReadRoleProfiles":
            if body:
                raise Rejected("VALIDATION")
            return read_profiles(store,principal,stream)
        return save_profile(store,principal,stream,body,model_catalog_host)
    if action == "LeadRequests":
        return Kernel(store).lead_requests(principal,run_id,body)
    if action == "SupervisorOverview":
        if native_activity_host is not None and set(body) - {"storeInstance"} == {"taskId"}:
            # Supplied in-process by the trusted host, never from the stdio request.
            from .native_registry import NativeRegistry
            actor, observe = native_activity_host
            return NativeRegistry(store).supervisor_activity(
                principal, actor, run_id, body["taskId"], observe,
                store_scope={key:body[key] for key in body if key != "taskId"})
        return Kernel(store).supervisor_overview(principal,run_id,body)
    if action == "OwnerPeerActivity":
        from .native_registry import NativeRegistry
        return NativeRegistry(store, initialize=False).owner_activity(principal, run_id, body, host=native_activity_host)
    if action == "OwnerRunboxPreflight":
        from .runbox import inspect_host, RunboxError
        expected = body.get("storeInstance")
        if (set(body)!={"tier","storeInstance"} or not isinstance(expected,str) or
                not re.fullmatch(r"[a-f0-9]{32}",expected)):
            raise Rejected("VALIDATION")
        before = store.snapshot(principal,stream,include_instance=True,owner_only=True)
        if before["storeInstance"]!=expected:
            raise Rejected("STORE_INSTANCE_CHANGED")
        try:
            result = inspect_host(*runbox_paths,body["tier"])
        except RunboxError as exc:
            raise Rejected(str(exc)) from None
        after = store.snapshot(principal,stream,include_instance=True,owner_only=True)
        fields = ("storeInstance","generation","sequence")
        if any(before[field]!=after[field] for field in fields):
            raise Rejected("STALE_RUNBOX_PREFLIGHT")
        return {**result,"run":run_id,**{field:after[field] for field in fields}}
    if action in WORKTREE_READS:
        if "taskId" not in body:
            raise Rejected("VALIDATION")
        store._authorize(principal,action,stream)
        if runbox_host is None:
            raise Rejected("WORKTREE_HOST_UNCONFIGURED")
        from .worktree_changes import task_changes
        selection = {key:value for key,value in body.items() if key!="taskId"}
        return task_changes(store,principal,run_id,body["taskId"],runbox_host,retention=action=="WorktreeRetention",
                            selection=selection)
    if action == "McpPeerTools":
        if set(body) != {"taskId","storeInstance"}:
            raise Rejected("VALIDATION")
        store._authorize(principal,"mcp.inspect_assignment",stream)
        from .mcp import ToolFabric
        return ToolFabric(store,initialize=False).task_grant_summary(
            principal,run_id,body["taskId"],storeInstance=body["storeInstance"])
    if action == "McpRevokePeerTool":
        if set(body) != {"taskId","peer","attempt","generation","sequence","server","name","revision","storeInstance"}:
            raise Rejected("VALIDATION")
        store._authorize(principal,"mcp.revoke_assignment",stream)
        from .mcp import ToolFabric
        return ToolFabric(store,initialize=False).revoke_task_grant(principal,run_id,**body)
    if action in {"Snapshot","OwnerSnapshot"}:
        owner_only = action=="OwnerSnapshot"
        if not body:
            return store.snapshot(principal, stream, owner_only=owner_only)
        if owner_only and set(body)=={"storeInstance"}:
            expected = body["storeInstance"]
            if not isinstance(expected,str) or not re.fullmatch(r"[a-f0-9]{32}",expected):
                raise Rejected("VALIDATION")
            snapshot = store.snapshot(principal,stream,owner_only=True,include_instance=True)
            if snapshot["storeInstance"]!=expected:
                raise Rejected("STORE_INSTANCE_CHANGED")
            return snapshot
        if ((set(body) == {"taskSubmission"} and body["taskSubmission"] is True) or
                (owner_only and set(body) == {"stopPreflight"} and body["stopPreflight"] is True)):
            return store.snapshot(principal, stream, include_instance=True, owner_only=owner_only)
        raise Rejected("VALIDATION")
    if action == "OwnerSupervisorHistory":
        return Kernel(store).supervisor_history(principal,run_id,body)
    if action in {"AttemptTimeline","OwnerAttemptTimeline"}:
        return Kernel(store).attempt_timeline(principal,run_id,body,owner_only=action=="OwnerAttemptTimeline")
    if action in TASK_SUBMISSIONS:
        required = {"storeInstance"} | ({"payload"} if action == "ReserveTaskSubmission" else
                                       {"requestId"} if action in {"CommitTaskSubmission","CancelTaskSubmission"} else set())
        with_mirror = action == "PendingTaskSubmission" and set(body) == required | {"mirroredRequestId"}
        if set(body) != required and not with_mirror:
            raise Rejected("VALIDATION")
        if with_mirror and not isinstance(body["mirroredRequestId"],str):
            raise Rejected("VALIDATION")
        kernel = Kernel(store)
        if action == "ReserveTaskSubmission":
            return kernel.reserve_task_submission(principal,run_id,body["storeInstance"],body["payload"])
        if action == "CommitTaskSubmission":
            return kernel.commit_task_submission(principal,run_id,body["storeInstance"],body["requestId"])
        if action == "CancelTaskSubmission":
            return kernel.cancel_task_submission(principal,run_id,body["storeInstance"],body["requestId"])
        return kernel.pending_task_submission(principal,run_id,body["storeInstance"],
                                              mirrored_request_id=body.get("mirroredRequestId"))
    if action == "GoalStatus":
        if body:
            raise Rejected("VALIDATION")
        return Kernel(store).goal_progress(principal,run_id)
    if action == "OwnerBrowserControlOverview":
        if (set(body) != {"generation","sequence","storeInstance"} or
                not isinstance(body["storeInstance"],str) or not re.fullmatch(r"[a-f0-9]{32}",body["storeInstance"]) or
                any(type(body[key]) is not int or not 1 <= body[key] <= 2**53-1 for key in ("generation","sequence"))):
            raise Rejected("VALIDATION")
        from .browser import Browser
        return Browser.run_control_overview(store,principal,run_id,body)
    if action == "OwnerGoalStatus":
        if (set(body) != {"generation","sequence","storeInstance"} or
                not isinstance(body["storeInstance"],str) or not re.fullmatch(r"[a-f0-9]{32}",body["storeInstance"]) or
                any(type(body[key]) is not int or not 1 <= body[key] <= 2**53-1 for key in ("generation","sequence"))):
            raise Rejected("VALIDATION")
        return Kernel(store).goal_progress(principal,run_id,selection=body)
    if action == "Events" and set(body) <= {"after", "limit"}:
        return store.events(principal, stream, **body)
    if action == "OwnerEvents":
        expected = body.get("storeInstance")
        if (set(body) != {"after","limit","storeInstance"} or
                not isinstance(expected,str) or not re.fullmatch(r"[a-f0-9]{32}",expected)):
            raise Rejected("VALIDATION")
        return store.events(principal,stream,body["after"],body["limit"],owner_only=True,
                            expected_instance=expected)
    if action in {"OwnerStopRun","OwnerStopPeer"}:
        operation = action.removeprefix("Owner")
        store._authorize(principal,operation,stream)
        expected = body.get("storeInstance")
        if (set(body) != {"version","generation","key","payload","storeInstance"} or
                not isinstance(expected,str) or not re.fullmatch(r"[0-9a-f]{32}",expected)):
            raise Rejected("VALIDATION")
        body = {key:value for key,value in body.items() if key!="storeInstance"}
        with store.transaction() as db:
            if expected != store.instance(db):
                raise Rejected("STORE_INSTANCE_CHANGED")
            row = db.execute("SELECT state FROM aggregates WHERE stream=?",(stream,)).fetchone()
            if not row or json.loads(row["state"]).get("createdBy") != principal.subject:
                raise Rejected("SCOPE_DENIED")
            return Kernel(store).command(principal,run_id,operation,body,connection=db,settle_unsent_stop=True)
    if action == "AcceptGitTask":
        store._authorize(principal,"AcceptTask",stream)
        store._authorize(principal,"GitReviewHead",stream)
        if runbox_host is None:
            raise Rejected("TRUSTED_GIT_RECHECK_REQUIRED")
        if set(body)!={"version","generation","key","payload","storeInstance"}:
            raise Rejected("VALIDATION")
        request = {key:value for key,value in body.items() if key!="storeInstance"}
        return Kernel(store).accept_git_task(principal,run_id,request,runbox=runbox_host,
                                            store_instance=body["storeInstance"])
    if action not in OPERATIONS or action == "read":
        raise Rejected("UNSUPPORTED")
    if action == "RequestTask" and "storeInstance" in body:
        store._authorize(principal, action, stream)
        expected = body["storeInstance"]
        body = {key:value for key,value in body.items() if key != "storeInstance"}
        with store.transaction() as db:
            if expected != store.instance(db):
                raise Rejected("STORE_INSTANCE_CHANGED")
            return Kernel(store).command(principal,run_id,action,body,connection=db)
    return Kernel(store, telemetry=telemetry).command(principal, run_id, action, body,
                                 settle_unsent_stop=action in {"StopRun","StopPeer"})


def _runtime_database(root):
    try:
        return checked_sqlite_files(root / "dreaming-slp.sqlite", allow_missing=True)
    except UnsafeSQLiteFiles as exc:
        raise Rejected("UNSAFE_RUNTIME_DATA") from exc


def main():
    if sys.argv[1:] == ["--protocol-info"]:
        # Exercise the packaged entry point without reading or creating state.
        sys.stdout.buffer.write(b'{"component":"dreaming-slp-bridge","schemaVersion":1}\n')
        return 0
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--runbox-repo", type=Path)
    parser.add_argument("--runbox-root", type=Path)
    parser.add_argument("--git-review-run", help="Enable Git acceptance for one exact Run in a trusted local host")
    parser.add_argument("--codex", type=Path)
    parser.add_argument("--codex-sha")
    parser.add_argument("--codex-version")
    parser.add_argument("--memory-correction-source")
    parser.add_argument("--skill-scope")
    parser.add_argument("--grant", action="append", default=[])
    args = parser.parse_args()
    subject = identifier(args.subject)
    if args.git_review_run is not None:
        identifier(args.git_review_run)
    for grant in args.grant:
        action, mark, target = grant.partition("@")
        kind, slash, resource = target.partition("/")
        if not mark or not slash or not ((kind == "run" and (action in OPERATIONS or action in WORKTREE_READS or action in PROFILE_OPERATIONS.values() or action in {"mcp.manage","mcp.inspect_assignment","mcp.revoke_assignment","orca.launch.record","orca.launch.focus","skill.inspect_task","GitReviewHead"})) or
                                        (kind == "plugin" and action in {"plugin.read","plugin.manage","plugin.attest"}) or
                                        (kind == "host" and resource == "local" and action == "orca.launch.record") or
                                        (kind == "bot" and (action in BOT_OPERATIONS.values() or action in {"memory.read","memory.manage","memory.write"})) or
                                        (kind == "source" and action == "memory.source.read") or
                                        (kind == "quota" and action == "quota.read") or
                                        (kind == "skills" and action == "skill.inspect")):
            parser.error("invalid host grant")
        identifier(resource)
    if args.memory_correction_source is not None:
        identifier(args.memory_correction_source)
    if not args.data.is_absolute() or not args.data.is_dir():
        parser.error("an existing absolute data directory is required")
    actor = Principal(subject, frozenset(args.grant))
    raw = sys.stdin.buffer.readline(MAX_LINE + 1)
    def bad_constant(_):
        raise ValueError("non-finite JSON")
    try:
        if not raw or len(raw) > MAX_LINE:
            raise Rejected("TOO_LARGE" if raw else "VALIDATION")
        request = json.loads(raw, parse_constant=bad_constant)
        runbox_host = None
        operation = request.get("operation") if isinstance(request,dict) else None
        git_review = operation == "AcceptGitTask"
        if git_review:
            # This is outside request JSON and only trusted launchers set it.
            # Check before opening the store or touching any checkout.
            if args.git_review_run is None:
                raise Rejected("TRUSTED_GIT_RECHECK_REQUIRED")
            expected_stream = "run/" + args.git_review_run
            if request.get("stream") != expected_stream:
                raise Rejected("SCOPE_DENIED")
            Store._authorize(actor,"AcceptTask",expected_stream)
            Store._authorize(actor,"GitReviewHead",expected_stream)
        if isinstance(operation,str) and (git_review or operation in WORKTREE_READS):
            if args.runbox_repo is not None or args.runbox_root is not None:
                from .runbox import Runbox, RunboxError
                try:
                    dirs = (args.runbox_repo,args.runbox_root)
                    if not all(p is not None and p.is_absolute() and p.is_dir() and p.resolve() == p for p in dirs):
                        raise Rejected("WORKTREE_HOST_UNAVAILABLE")
                    runbox_host = Runbox(*dirs)
                except (OSError, RunboxError):
                    raise Rejected("WORKTREE_HOST_UNAVAILABLE") from None
        read_operation = operation
        stream = request.get("stream") if isinstance(request, dict) else None
        quota_view = isinstance(stream, str) and stream.startswith("quota/")
        plugin_control = isinstance(stream, str) and stream.startswith("plugin/")
        # A scoped panel operation must not initialize a store that vanished
        # after the panel read its Run identity.
        body = request.get("body") if isinstance(request, dict) else None
        existing_run = (operation in ("OwnerStopRun", "OwnerStopPeer") or
                        isinstance(operation, str) and operation in TASK_SUBMISSIONS or
                        operation == "RequestTask" and isinstance(body, dict) and "storeInstance" in body)
        existing_read = existing_run or quota_view or plugin_control or git_review or isinstance(read_operation,str) and read_operation in ROLE_READ_ONLY | ORCA_LAUNCH_OPERATIONS | WORKTREE_READS | BOT_MEMORY_READS | BOT_MEMORY_WRITES | {
            "BotHistory","BotRunOverview","BotCreationState","BotCreate","BotSetBudget","BotPause","BotSchedulePreview","OwnerCreateRun","RunCreationState","InspectTaskSkillPins","OwnerRunboxPreflight","McpPeerTools","McpRevokePeerTool","OwnerAttemptTimeline","OwnerSnapshot","OwnerPeerActivity","OwnerGoalStatus","GoalStatus","OwnerEvents","ReplaceSupervisor","OwnerSupervisorHistory","OwnerBrowserControlOverview",*PROFILE_OPERATIONS}
        def catalog():
            if args.codex is None or args.codex_version is None:
                return None
            from .native_probe import codex_probe
            try:
                return codex_probe(args.codex,expected_version=args.codex_version,expected_sha=args.codex_sha,catalog_only=True).model_catalog
            except (ValueError,OSError):
                return None
        store = Store(_runtime_database(args.data), initialize=not existing_read)
        try:
            result = dispatch(store, actor, request, runbox_host=runbox_host, model_catalog_host=catalog, memory_correction_source=args.memory_correction_source,
                              skill_scope_host=args.skill_scope,runbox_paths=(args.runbox_repo,args.runbox_root))
        except sqlite3.Error:
            if not existing_read:
                raise
            reason = ("QUOTA_STORE_UNAVAILABLE" if quota_view else
                      "PLUGIN_STORE_UNAVAILABLE" if plugin_control else
                      "ROLE_STORE_UNAVAILABLE" if read_operation in ROLE_READ_ONLY or read_operation in PROFILE_OPERATIONS else
                      "ORCA_LEAD_STORE_UNAVAILABLE" if read_operation in ORCA_LAUNCH_OPERATIONS else
                      "MEMORY_STORE_UNAVAILABLE" if read_operation in BOT_MEMORY_READS | BOT_MEMORY_WRITES else
                      "BOT_STORE_UNAVAILABLE" if read_operation in {"BotHistory","BotRunOverview","BotCreationState","BotCreate","BotSetBudget","BotPause","BotSchedulePreview"} else
                      "BROWSER_STORE_UNAVAILABLE" if read_operation == "OwnerBrowserControlOverview" else
                      "GIT_REVIEW_STORE_UNAVAILABLE" if git_review else
                      "RUN_STORE_UNAVAILABLE" if existing_run or read_operation in {"OwnerCreateRun","RunCreationState","OwnerAttemptTimeline","OwnerSnapshot","OwnerPeerActivity","OwnerGoalStatus","GoalStatus","OwnerEvents","ReplaceSupervisor","OwnerSupervisorHistory"} else
                      "SKILL_REGISTRY_UNAVAILABLE" if read_operation == "InspectTaskSkillPins" else
                      "MCP_STORE_UNAVAILABLE" if read_operation in {"McpPeerTools","McpRevokePeerTool"} else "WORKTREE_UNAVAILABLE")
            raise Rejected(reason) from None
        response = {"ok": True, "result": result}
    except Rejected as err:
        response = {"ok": False, "error": str(err)}
    except (ValueError, RecursionError):
        response = {"ok": False, "error": "VALIDATION"}
    blob = (canonical(response) + "\n").encode("utf-8")
    if len(blob) > MAX_RESPONSE:
        blob = b'{"ok":false,"error":"TOO_LARGE"}\n'
    sys.stdout.buffer.write(blob)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
