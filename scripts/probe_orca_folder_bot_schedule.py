"""Read the scoped history of one scheduled Bot in installed Orca."""
import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

from dreaming_slp.automation import Daily, OwnedTarget
from dreaming_slp.memory import Memory
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal, Rejected, Store
from .check_panel_task_proof import UUID
from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_folder_task import plugin_data
from .probe_orca_owned_window import restore_fixture_window
from .probe_orca_panel_task import shot_issue

READY = "CI_INSTALLED_BOTS_READY_FOR_REOPEN"
PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_FOLDER_BOT_SCHEDULE"
MEMORY_PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_FOLDER_BOT_MEMORY_READS"
MEMORY_QUERY = "slp-ci-memory"
MEMORY_STAGES = ("memory-positive", "memory-revoked")
DELETE_STAGES = ("memory-delete-open", "memory-delete-stale", "memory-delete-fresh")
TRIGGER = "slp-ci-schedule-only"
NAMES = ("Synthetic scheduled Bot A","Synthetic adjacent Bot B")
DEFAULT_BUDGET = 1
DAILY = Daily("UTC",9,0,"coalesce")


def indexed_bots(profile):
    rows = plugin_data(profile,"storage.json")
    if type(rows) is not dict or rows.get("portable.bot-create.v1") is not None:
        return None
    bots = rows.get("portable.bots.v1",[])
    if (type(bots) is not list or len(bots)>2 or
            any(type(key) is not str or not UUID.fullmatch(key) for key in bots) or len(set(bots))!=len(bots)):
        return None
    return bots


def setup_bots(_cli, env, temp, *, prepare, capture, handoff):
    profile = temp/"primary"/"profile"
    index = indexed_bots(profile)
    storage = profile/"plugins-data"/KEY/"storage.json"
    fresh = index==[] or index is None and not storage.exists() and not storage.is_symlink()
    if env.get("ORCA_USER_DATA_PATH")!=str(profile) or profile.resolve(strict=True)!=profile or not fresh:
        return "INSTALLED_BOT_INITIAL_SCOPE_UNCONFIRMED"
    for index, name in enumerate(NAMES,1):
        if not prepare():
            return "INSTALLED_BOT_CREATE_WINDOW_UNCONFIRMED"
        png = temp/f"private-bot-create-{index}.png"
        # Use the real form default. The shot type action is not a verified replace.
        actions = [{"type":{"label":"Mục tiêu Bot"},"text":name},
                   {"press":{"text":"Tạo Bot"}}]
        error = shot_issue(capture(png,actions),png,len(actions))
        if error not in (None,"REQUESTS_PENDING"):
            return "INSTALLED_BOT_CREATE_"+error
        deadline = time.monotonic()+6
        while time.monotonic()<deadline:
            bots = indexed_bots(profile)
            if bots is not None and len(bots)==index:
                break
            time.sleep(.1)
        else:
            return "INSTALLED_BOT_CREATE_NOT_OBSERVED"
    handoff["bots"] = bots
    return READY


def exercise(store, bots, directory, data, env, *, configure, observe, clock=time.time):
    runtime = LocalRuntime(store.path)
    a,b = bots
    human = Principal("human",frozenset({"bot.read@bot/"+a,"bot.read@bot/"+b,"bot.manage@bot/"+a,"read@trigger/"+TRIGGER}))
    def history(bot):
        return runtime.bots.history(human,bot,panel_summary=True)
    with store.read_snapshot() as db:
        saved = [db.execute("SELECT owner,objective,budget FROM bot_profiles WHERE id=?",(bot,)).fetchone() for bot in bots]
        if any(row is None or row["owner"]!="human" for row in saved):
            return "BOT_PROFILE_SCOPE_UNCONFIRMED"
        if [row["objective"] for row in saved]!=list(NAMES):
            return "BOT_PROFILE_OBJECTIVE_UNCONFIRMED"
        if any(row["budget"]!=DEFAULT_BUDGET for row in saved):
            return "BOT_PROFILE_BUDGET_UNCONFIRMED"
    before_a,before_b = history(a),history(b)
    if any(row["consumed"]!=0 or row["runCount"]!=0 for row in (before_a,before_b)):
        return "BOT_INITIAL_HISTORY_UNCONFIRMED"
    def trigger():
        return runtime.automation.trigger_status(human,TRIGGER,owner_only=True)
    try:
        trigger()
    except Rejected as exc:
        if str(exc) != "NOT_FOUND":
            raise
    else:
        return "BOT_SCHEDULE_NOT_FRESH"
    now = int(clock())
    plan = runtime.automation.plan_bot_schedule(human,a,TRIGGER,DAILY,now=now)
    # Avoid an ambiguous preview during a clock boundary. Do not save anything
    # unless the displayed local/UTC pairs can be compared exactly.
    instant = plan["ticks"][0]["instant"]
    if instant-now < 180:
        return "BOT_SCHEDULE_PREVIEW_BOUNDARY"
    issue = configure(a,plan,now)
    if issue:
        return "BOT_SCHEDULE_"+issue
    status = trigger()
    with store.read_snapshot() as db:
        row = db.execute("SELECT rule FROM automation_triggers WHERE id=?", (TRIGGER,)).fetchone()
        if row is None or json.loads(row["rule"])!=vars(DAILY):
            return "BOT_SCHEDULE_RULE_UNCONFIRMED"
    due = runtime.automation.inspect_due(human,TRIGGER,a,now=instant)
    if (status["targetBot"]!=a or status["kind"]!="schedule" or status["generation"]!=1 or
            status["enabled"] is not True or not now<=status["cursor"]<instant or
            due["missed"]!=DAILY.missed or due["selected"]!=[
                {"instant":instant,"local":plan["ticks"][0]["local"]}] or
            history(a)!=before_a or history(b)!=before_b):
        return "BOT_SCHEDULE_SAVE_UNCONFIRMED"
    def tick(bot,time_at,expected_code=0):
        script = directory/"runtime"/"scripts"/"run_local_schedule.py"
        result = subprocess.run([sys.executable,"-B","-E","-s","-X","utf8",str(script),"--data",str(data),
            "--bot",bot,"--trigger",TRIGGER,"--at",str(time_at),"tick"],env=env,capture_output=True,timeout=15)
        if result.returncode!=expected_code or result.stderr or not 0<len(result.stdout)<=32768:
            raise ValueError("tick")
        return json.loads(result.stdout)
    empty = {"ok":True,"result":{"triggerId":TRIGGER,"collected":0,"receipts":[]}}
    if tick(b,instant,2)!={"ok":False,"error":"SCHEDULE_TARGET_MISMATCH"} or tick(a,instant-1)!=empty:
        return "BOT_EARLY_OR_NEIGHBOR_TICK_MUTATED"
    response = tick(a,instant)
    result = response.get("result",{})
    rows = result.get("receipts")
    if response.get("ok") is not True or result.get("collected")!=1 or type(rows) is not list or len(rows)!=1:
        return "BOT_EXACTLY_ONE_WAKE_UNCONFIRMED"
    run = rows[0].get("runId")
    if type(run) is not str or not run or rows[0].get("status")!="woken":
        return "BOT_WAKE_UNCONFIRMED"
    after = history(a)
    if (after["runs"]!=[{"run":run,"epoch":1,"wakeOrigin":"schedule","phase":"OPEN"}] or
            after["consumed"]!=1 or after["runCount"]!=1 or history(b)!=before_b or tick(a,instant)!=empty):
        return "BOT_HISTORY_SCOPE_UNCONFIRMED"
    # Saving leaves A selected with a pre-tick view. Select B first to prove
    # isolation, then reselect A and require the exact new history.
    for bot, stage in ((b,"neighbor"),(a,"scheduled")):
        issue = observe(bot,run,stage)
        if issue:
            return stage.upper()+"_"+issue
    if history(a)!=after or history(b)!=before_b:
        return "BOT_PANEL_READ_MUTATED"

    # Hold a real durable claim before Run commit. The exact same claim is
    # presented after Pause and after reopening the SQLite runtime.
    next_tick = plan["ticks"][1]["instant"]
    target = OwnedTarget(human.subject,a,"schedule",status["generation"])
    worker = Principal("installed-schedule-fixture",frozenset(
        {f"{verb}@trigger/{TRIGGER}" for verb in ("collect","claim","read","dispatch")} |
        {"wake@bot/"+a,"bot.wake@bot/"+a}))
    collected = runtime.automation.collect_due(worker,TRIGGER,now=next_tick,expected_target=target)
    claim = runtime.automation.claim(worker,TRIGGER,now=next_tick,expected_target=target)
    if claim is None or claim.generation!=1 or len(collected["occurrences"])!=1:
        return "BOT_PAUSE_CLAIM_UNCONFIRMED"
    receipt = runtime.automation.occurrence(worker,TRIGGER,claim.event_key)
    if (receipt["status"]!="claimed" or receipt["instant"]!=next_tick or receipt["runId"] is not None or
            history(a)!=after or history(b)!=before_b):
        return "BOT_PAUSE_CLAIM_SCOPE_UNCONFIRMED"
    issue = observe(a,run,"pause",fenced_tick=next_tick)
    if issue:
        return "PAUSE_"+issue
    paused = trigger()
    if (paused["enabled"] is not False or paused["generation"]!=2 or paused["cursor"]<next_tick or
            paused["targetBot"]!=a):
        return "BOT_PAUSE_GENERATION_UNCONFIRMED"
    reopened = LocalRuntime(store.path)
    try:
        reopened.deliver_wake(worker,claim,now=next_tick+1,expected_target=target)
    except Rejected as exc:
        if str(exc)!="STALE_GENERATION":
            return "BOT_PAUSE_WRONG_DISPATCH_VERDICT"
    else:
        return "BOT_PAUSE_STALE_DISPATCH_ACCEPTED"
    suppressed = reopened.automation.occurrence(worker,TRIGGER,claim.event_key)
    if (suppressed["status"]!="suppressed" or suppressed["suppressReason"]!="generation-fenced" or
            suppressed["runId"] is not None or history(a)!=after or history(b)!=before_b):
        return "BOT_PAUSE_HISTORY_UNCONFIRMED"
    issue = observe(a,run,"resume",fenced_tick=next_tick)
    if issue:
        return "RESUME_"+issue
    resumed = trigger()
    if (resumed["enabled"] is not True or resumed["generation"]!=3 or resumed["cursor"]!=paused["cursor"] or
            resumed["targetBot"]!=a or history(a)["budget"]!=2 or history(a)["runs"]!=after["runs"] or
            history(b)!=before_b):
        return "BOT_RESUME_GENERATION_UNCONFIRMED"
    third = plan["ticks"][2]["instant"]
    if tick(a,next_tick)!=empty or tick(a,third-1)!=empty:
        return "BOT_RESUME_REPLAYED_PAUSE_INTERVAL"
    result = tick(a,third)
    entries = result.get("result",{}).get("receipts",[])
    if (result.get("ok") is not True or result["result"]["collected"]!=1 or len(entries)!=1 or
            entries[0]["status"]!="woken" or entries[0]["generation"]!=3):
        return "BOT_RESUME_FRESH_WAKE_UNCONFIRMED"
    fresh = entries[0]["runId"]
    final = history(a)
    if (type(fresh) is not str or not fresh or fresh==run or final["consumed"]!=2 or final["runCount"]!=2 or
            {r["run"]:r for r in final["runs"]}!={run:after["runs"][0],
                fresh:{"run":fresh,"epoch":2,"wakeOrigin":"schedule","phase":"OPEN"}} or
            tick(a,third)!=empty or reopened.automation.occurrence(worker,TRIGGER,claim.event_key)!=suppressed or
            history(b)!=before_b):
        return "BOT_RESUME_HISTORY_UNCONFIRMED"
    for bot, stage in ((b,"neighbor"),(a,"resumed")):
        issue = observe(bot,fresh,stage,**({"fenced_tick":next_tick} if stage=="resumed" else {}))
        if issue:
            return stage.upper()+"_"+issue
    if history(a)!=final or history(b)!=before_b:
        return "BOT_RESUME_READ_MUTATED"
    return PASS


def inspect_bots(temp,env,handoff,*,ui):
    try:
        profile = temp/"primary"/"profile"
        bots = indexed_bots(profile)
        if (env.get("ORCA_USER_DATA_PATH")!=str(profile) or profile.resolve(strict=True)!=profile or
                bots!=handoff["bots"] or len(bots)!=2):
            return "INSTALLED_BOT_REOPEN_UNCONFIRMED"
        data = profile/"dreaming-slp-runtime-v1"
        outcome = exercise(Store(data/"dreaming-slp.sqlite",initialize=False),bots,temp/"folder-install-plugin",data,env,configure=lambda bot,plan,_now:ui(bot,"none","configure",ticks=plan["ticks"]),observe=ui)
        return outcome if outcome==PASS else "INSTALLED_"+outcome
    except (OSError,ValueError,TypeError,KeyError,AttributeError,Rejected,sqlite3.Error,subprocess.SubprocessError):
        return "INSTALLED_BOT_FIXTURE_FAILED"


def exercise_memory(store, bots, policy, *, ui):
    owner, neighbor = bots
    chosen, excluded, other = ("slp-ci-chosen","slp-ci-excluded","slp-ci-neighbor")
    memory = Memory(store)
    for bot, source, content in ((owner,chosen,"SLP CI chosen body"),
                                 (owner,excluded,"SLP CI excluded body"),
                                 (neighbor,other,"SLP CI neighbor body")):
        scope = "bot/"+bot
        actor = Principal("human",frozenset({"memory.manage@"+scope,"memory.read@"+scope,"memory.write@"+scope,
            "memory.source.manage@source/"+source,"memory.source.read@source/"+source}))
        memory.source(actor,scope=scope,source_id=source,reference="synthetic fixture",digest="a"*64)
        memory.ingest(actor,scope=scope,source_id=source,kind="semantic",subject=MEMORY_QUERY,content=content)
    baseline = store.path.read_bytes()
    payload = json.dumps([[owner,[chosen]]]).encode("utf-8")
    with policy.open("xb") as file:
        file.write(payload)
    try:
        issue = ui(owner,"none",MEMORY_STAGES[0])
        if issue:
            return "BOT_MEMORY_READ_"+issue
        if policy.read_bytes()!=payload or store.path.read_bytes()!=baseline:
            return "BOT_MEMORY_READ_MUTATED_STATE"
    finally:
        policy.unlink(missing_ok=True)
    issue = ui(owner,"none",MEMORY_STAGES[1])
    if policy.exists() or policy.is_symlink() or store.path.read_bytes()!=baseline:
        return "BOT_MEMORY_REVOKE_MUTATED_STATE"
    return MEMORY_PASS if issue is None else "BOT_MEMORY_REVOKE_"+issue


def inspect_bot_memory(temp,env,handoff,*,ui):
    try:
        profile = temp/"primary"/"profile"
        if env.get("ORCA_USER_DATA_PATH")!=str(profile) or profile.resolve(strict=True)!=profile:
            return "INSTALLED_BOT_MEMORY_PROFILE_UNCONFIRMED"
        bots = indexed_bots(profile)
        if bots!=handoff["bots"] or len(bots)!=2:
            return "INSTALLED_BOT_MEMORY_INDEX_UNCONFIRMED"
        storage = plugin_data(profile,"storage.json")
        data = profile/"dreaming-slp-runtime-v1"
        if data.resolve(strict=True)!=data:
            return "INSTALLED_BOT_MEMORY_PATH_UNCONFIRMED"
        store = Store(data/"dreaming-slp.sqlite",initialize=False)
        with store.read_snapshot() as db:
            rows=[tuple(row) for row in db.execute("SELECT id,owner FROM bot_profiles ORDER BY id")]
            if rows!=sorted((bot,"human") for bot in bots):
                return "INSTALLED_BOT_MEMORY_OWNER_UNCONFIRMED"
            if db.execute("SELECT 1 FROM aggregates LIMIT 1").fetchone():
                return "INSTALLED_BOT_MEMORY_BASELINE_UNCONFIRMED"
        outcome = exercise_memory(store,bots,data/"bot-memory-read-sources.json",ui=ui)
        return outcome if plugin_data(profile,"storage.json")==storage else "INSTALLED_BOT_MEMORY_STORAGE_CHANGED"
    except (OSError,ValueError,TypeError,KeyError,AttributeError,Rejected,sqlite3.Error,subprocess.SubprocessError):
        return "INSTALLED_BOT_MEMORY_FIXTURE_FAILED"


_CONFIGURE_PHASE_PREFIX = b"SLP_BOT_CONFIGURE_PHASE "
_CONFIGURE_PHASES = (
    b"LOAD_UIA", b"FIND_BOT", b"INVOKE_BOT", b"READ_TRIGGER",
    b"FIND_PREVIEW", b"INVOKE_PREVIEW", b"READ_PREVIEW", b"INVOKE_SAVE", b"READ_SAVE",
)


_MEMORY_PHASE_PREFIX = b"SLP_BOT_MEMORY_PHASE "
_MEMORY_SEARCH_PHASES = (b"FIND_SEARCH", b"INVOKE_SEARCH", b"READ_SEARCH")
_MEMORY_PHASES = {
    "memory-positive": (b"LOAD_UIA", b"FIND_BOT", b"FIND_FIELD", b"SET_QUERY",
                        *_MEMORY_SEARCH_PHASES, b"FIND_OPEN", b"INVOKE_OPEN", b"READ_OPEN"),
    "memory-revoked": (b"LOAD_UIA", b"FIND_FIELD", *_MEMORY_SEARCH_PHASES),
}


def _timeout_phase(stderr, prefix, phases):
    if not isinstance(stderr, bytes) or len(stderr) > 4096:
        return None
    # Timeout may cut the last line in half. Never forward raw UI or error text.
    markers = [line.rstrip(b"\r")[len(prefix):]
               for line in stderr.split(b"\n")[:-1] if line.startswith(prefix)]
    if markers and tuple(markers) == phases[:len(markers)]:
        return markers[-1].decode("ascii")
    return None


def observe_bot_ui(cli,env,pid,bot,run,stage,*,identity,ticks=(),fenced_tick=None):
    if stage in DELETE_STAGES and run != "none":
        return "UIA_SCOPE_UNCONFIRMED"
    if type(pid) is not int or pid<1 or not UUID.fullmatch(bot) or not run or stage not in ("configure","scheduled","neighbor","pause","resume","resumed",*MEMORY_STAGES,*DELETE_STAGES):
        return "UIA_SCOPE_UNCONFIRMED"
    pairs = [f'{row["local"]} · UTC: {row["utc"]}' for row in ticks]
    if (stage=="configure" and len(pairs)!=3) or (stage!="configure" and pairs):
        return "UIA_SCOPE_UNCONFIRMED"
    if stage in ("pause","resume","resumed"):
        if type(fenced_tick) is not int or not 0 < fenced_tick <= 253370764799:
            return "UIA_SCOPE_UNCONFIRMED"
        tick = datetime(1970,1,1,tzinfo=timezone.utc) + timedelta(seconds=fenced_tick)
        if (tick.hour,tick.minute,tick.second) != (DAILY.hour,DAILY.minute,0):
            return "UIA_SCOPE_UNCONFIRMED"
        pairs = [tick.isoformat(timespec="milliseconds").replace("+00:00","Z")]
    elif fenced_tick is not None:
        return "UIA_SCOPE_UNCONFIRMED"
    encoded = [base64.b64encode(pair.encode()).decode("ascii") for pair in pairs]
    root = Path(env.get("SystemRoot",""))
    powershell = root/"System32/WindowsPowerShell/v1.0/powershell.exe"
    if not root.is_absolute() or not powershell.is_file() or not identity():
        return "UIA_UNAVAILABLE"
    if stage not in DELETE_STAGES[1:]:
        panel = _ok(_rpc(cli,env,"plugin","open",KEY,"--panel","slp-control"))
        if (panel.get("pluginKey"),panel.get("kind"),panel.get("panelId"))!=(KEY,"panel","slp-control"):
            return "PANEL_OPEN_UNCONFIRMED"
    hwnd = restore_fixture_window(pid)
    if not hwnd or not identity():
        return "UIA_WINDOW_UNCONFIRMED"
    try:
        reply = subprocess.run([powershell,"-NoLogo","-NoProfile","-NonInteractive","-File",
            Path(__file__).with_suffix(".ps1").resolve(),str(hwnd),str(pid),bot,run,stage,*encoded],
            env=env,stdin=subprocess.DEVNULL,capture_output=True,timeout=50,check=False)
    except subprocess.TimeoutExpired as error:
        if stage == "configure":
            phase = _timeout_phase(error.stderr, _CONFIGURE_PHASE_PREFIX, _CONFIGURE_PHASES)
            return "UIA_TIMEOUT_CONFIGURE_" + phase if phase else "UIA_TIMEOUT"
        if stage in _MEMORY_PHASES:
            phase = _timeout_phase(error.stderr, _MEMORY_PHASE_PREFIX, _MEMORY_PHASES[stage])
            return "UIA_TIMEOUT_MEMORY_" + phase if phase else "UIA_TIMEOUT"
        return "UIA_TIMEOUT"
    if not identity():
        return "UIA_WINDOW_UNCONFIRMED"
    marker = (b"BOT_UIA_SAVED_POLICY_UTC_MATCHED" if stage == "configure" else
              b"BOT_MEMORY_DELETE_UIA_MATCHED" if stage in DELETE_STAGES else
              b"BOT_MEMORY_UIA_MATCHED" if stage in MEMORY_STAGES else b"BOT_UIA_MATCHED")
    if reply.returncode==0 and reply.stdout.strip()==marker:
        return None
    return {3:"UIA_WINDOW_UNCONFIRMED",4:"UIA_BOT_BUTTON_UNCONFIRMED",6:"UIA_HISTORY_UNCONFIRMED",
            8:"UIA_TEXT_LIMIT",9:"UIA_TRIGGER_FIELD_UNCONFIRMED",
            10:"UIA_PREVIEW_UNCONFIRMED",11:"UIA_SAVE_UNCONFIRMED",12:"UIA_PAUSE_UNCONFIRMED",13:"UIA_OLD_RUN_SUMMARY_UNCONFIRMED",14:"UIA_BUDGET_UNCONFIRMED",
            15:"UIA_RESUME_UNCONFIRMED",16:"UIA_SCHEDULE_FENCE_LABEL_UNCONFIRMED",17:"UIA_MEMORY_RESULTS_UNCONFIRMED",
            18:"UIA_MEMORY_SCOPE_LEAK_OR_WRITE_OFFER",19:"UIA_MEMORY_OPEN_UNCONFIRMED",20:"UIA_MEMORY_REVOCATION_UNCONFIRMED",
            21:"UIA_MEMORY_KEYWORD_UNCONFIRMED",22:"UIA_MEMORY_BOT_SELECTION_UNCONFIRMED",
            23:"UIA_MEMORY_SEARCH_CONTROL_UNCONFIRMED",24:"UIA_MEMORY_QUERY_UNCONFIRMED",
            25:"UIA_SAVED_POLICY_OR_UTC_UNCONFIRMED",26:"UIA_MEMORY_BOT_CONTROL_UNCONFIRMED",
            27:"UIA_MEMORY_BOT_INVOKE_UNCONFIRMED",28:"UIA_MEMORY_DELETE_DRAFT_UNCONFIRMED",
            29:"UIA_MEMORY_DELETE_RESULT_UNCONFIRMED",
            30:"UIA_MEMORY_DELETE_TARGET_COUNT_UNCONFIRMED",31:"UIA_MEMORY_DELETE_TARGET_LABEL_UNCONFIRMED",
            32:"UIA_MEMORY_DELETE_RETAINED_COUNT_UNCONFIRMED",33:"UIA_MEMORY_DELETE_RETAINED_LABEL_UNCONFIRMED"}.get(reply.returncode,"UIA_UNCONFIRMED")
