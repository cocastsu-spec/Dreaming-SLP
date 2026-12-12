"""Check installed Orca Goal Status against a disposable two-Run fixture."""
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
import subprocess
from tempfile import TemporaryDirectory

from dreaming_slp.browser import Browser
from dreaming_slp.browser_form_permits import BrowserFormPermits
from dreaming_slp.cockpit import QuotaCache, QuotaReceipt, QuotaWindow
from dreaming_slp.file_identity import UnsafeSQLiteFiles, checked_sqlite_files
from dreaming_slp.kernel import Kernel, git_review_digest
from dreaming_slp.store import Principal, Rejected, Store, canonical
from .check_panel_task_proof import UUID
from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_folder_task import plugin_data, runs_at, selection_readback
from .probe_orca_quota_worker import ACCOUNT, ALIAS, CASES, _quota_state
from .probe_orca_owned_window import restore_fixture_window

PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_FOLDER_GOAL_PROGRESS"
QUOTA_PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_QUOTA_POLICY_PREVIEWS"
REVIEW_HISTORY_PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_REVIEW_HISTORY"
REVIEW_HISTORY = "REVIEW_HISTORY"
RUN_JOURNAL = "RUN_JOURNAL"
RUN_JOURNAL_PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_PAGED_RUN_JOURNAL"
RUN_JOURNAL_HEAD = 51
PEER_BOARD = "PEER_BOARD"
PEER_BOARD_PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_TWENTY_PEER_BOARD"
PEER_BOARD_HEAD = 41
MCP_REVOKE_UI = ("MCP_REVOKE_CANCEL", "MCP_REVOKE_CONFIRM")
BROWSER_DEPENDENCY_UI = ("BROWSER_DEPENDENCY_BLOCKED", "BROWSER_DEPENDENCY_READY")
REVIEW_COMMITS = ("c"*40, "d"*40)
TASK = "goal-fixture-task"
PEER = "goal-fixture-peer"
DIGEST = "3"*64
JUMP = "LEAD_FOCUS_DEFAULT_DENIED"
MOTION = ("MOTION_TOGGLE","MOTION_REFRESH")
MOTION_KEY = "portable.reduced-motion.v1"
QUOTA = "QUOTA_CACHED_AGE"
QUOTA_POLICY = "QUOTA_MODEL_POLICY"
QUOTA_AT = 1700000000
FORM_WAIT = "WAITING_TOOL_WRITE"
STATUSES = ("NEEDS_VERIFICATION","VERIFICATION_FAILED",FORM_WAIT,"READY_FOR_LEAD","COMPLETED")


def _fixture_form_claim(store, run):
    """Create a real ledger claim without starting a browser or sending input."""
    origin = "http://127.0.0.1:21125"
    browser = Browser(store,Path(store.path).parent/"goal-fixture-browser",clock=lambda:100)
    ledger = BrowserFormPermits(browser)
    maker = Principal("human",frozenset({"browser.create@host/fixture"}))
    profile = browser.create_profile(maker,host="fixture",allowed_origins=[origin])
    approver = Principal("human",frozenset({"browser.form.approve@profile/"+profile}))
    peer = Principal(PEER,frozenset({"browser.host@host/fixture"} | {
        "browser."+verb+"@profile/"+profile for verb in ("open","route","input","form.dispatch")}))
    lease = browser.open_profile(peer,profile=profile,host="fixture")
    tab = browser.open_tab(peer,profile_lease=lease,native_target="goal-form-fixture",run_id=run,url=origin)
    with store.read_snapshot() as db:
        instance = store.instance(db)
    scope = dict(profile_lease=lease,tab_lease=tab,destination=origin+"/fixture/submit",
                 body_digest=sha256(b"fixture").hexdigest(),expected_instance=instance)
    approved = ledger.approve(approver,key="goal-form",expires=120,**scope)
    return ledger,peer,ledger.claim(peer,permit=approved["permitId"],**scope)


def exercise(store, run, neighbor, observe):
    owner = Principal("human",frozenset({"read@run/"+key for key in (run,neighbor)}))
    def view(key):
        return store.snapshot(owner,"run/"+key,owner_only=True,include_instance=True)
    initial, unrelated = view(run), view(neighbor)
    if any(row["sequence"]!=1 or row["generation"]!=1 or row["state"]["tasks"] or
           row["state"]["stopped"] or row["state"]["completed"] for row in (initial,unrelated)):
        return "INITIAL_STATE_UNCONFIRMED"
    jump = observe(run,neighbor,JUMP,initial["sequence"])
    if jump is not None:
        return JUMP+"_"+jump
    if view(run)!=initial or view(neighbor)!=unrelated:
        return JUMP+"_READ_MUTATED_SCOPE"
    lead = initial["state"]["lead"]
    kernel = Kernel(store)

    def apply(actor, action, payload):
        snap = view(run)
        return kernel.command(Principal(actor,frozenset({action+"@run/"+run})),run,action,
            {"version":snap["sequence"],"generation":snap["generation"],"key":f"fixture-{snap['sequence']}",
             "payload":payload})
    def observed(stage, gate):
        current = view(run)
        actual = kernel.goal_progress(owner,run,selection={k:current[k] for k in ("sequence","generation","storeInstance")})
        if (actual["status"]!=stage or actual["gates"]!=[{"id":"integration","status":gate}]
                or actual["acceptedTaskCount"]!=1 or view(neighbor)!=unrelated or
                actual.get("browserWrites")!=({"inFlight":1,"unresolved":0} if stage==FORM_WAIT else None)):
            return stage+"_STORE_UNCONFIRMED"
        result = observe(run,neighbor,stage,current["sequence"])
        if result is not None:
            return stage+"_"+result
        if view(run)!=current or view(neighbor)!=unrelated:
            return stage+"_READ_MUTATED_SCOPE"
        return None

    apply(lead,"AddTask",{"taskId":TASK,"criteria":["check"],"contract":{
        "goal":"fixture","scope":"local","output":"check"}})
    apply(lead,"Assign",{"taskId":TASK,"peer":PEER,"reviewer":"fixture-reviewer","worktree":"fixture-box"})
    item = {"taskId":TASK,"attempt":1}
    apply("fixture-worker","ConfirmNativeBinding",{**item,"peer":PEER,"worktree":"fixture-box",
        "provider":"fixture","thread":"fixture-goal-thread"})
    item["digest"] = DIGEST
    apply(PEER,"Handback",{**item,"evidence":["fixture"]})
    apply("fixture-reviewer","Review",{**item,"checks":{"check":True}})
    apply(lead,"AcceptTask",item)
    issue = observed(STATUSES[0],"NOT_VERIFIED")
    if issue:
        return issue
    candidate = sha256(canonical({TASK:{"attempt":1,"digest":DIGEST}}).encode()).hexdigest()
    proof = {"candidate":candidate,"evidence":["synthetic-panel-proof"]}
    apply("fixture-reviewer","VerifyRun",{**proof,"checks":{"integration":False}})
    issue = observed(STATUSES[1],"FAIL")
    if issue:
        return issue
    apply("fixture-reviewer","VerifyRun",{**proof,"checks":{"integration":True}})
    ledger, peer, claim = _fixture_form_claim(store,run)
    issue = observed(FORM_WAIT,"PASS")
    if issue:
        return issue
    try:
        apply(lead,"CompleteRun",{"candidate":candidate})
    except Rejected as exc:
        if str(exc)!="RUN_BROWSER_WRITE_UNSETTLED":
            return "FORM_WAIT_WRONG_COMPLETION_VERDICT"
    else:
        return "FORM_WAIT_COMPLETION_NOT_FENCED"
    # A synthetic receipt proves readback only; no request or native input was sent.
    settled = ledger.finish(peer,claim,receipt_digest=sha256(b"synthetic form receipt").hexdigest())
    if settled!= {"permitId":claim.permit,"status":"confirmed"}:
        return "FORM_WAIT_SETTLEMENT_UNCONFIRMED"
    issue = observed("READY_FOR_LEAD","PASS")
    if issue:
        return issue
    apply(lead,"CompleteRun",{"candidate":candidate})
    return observed("COMPLETED","PASS") or PASS


def exercise_review_history(store, run, neighbor, ui):
    runs = (run,neighbor)
    owner = Principal("human",frozenset({"read@run/"+key for key in runs}))
    kernel = Kernel(store)

    def view(key):
        return store.snapshot(owner,"run/"+key,owner_only=True,include_instance=True)
    initial = [view(key) for key in runs]
    if any(row["sequence"]!=1 or row["generation"]!=1 or row["state"]["tasks"] or
           row["state"]["stopped"] or row["state"]["completed"] for row in initial):
        return "REVIEW_HISTORY_BASELINE_UNCONFIRMED"
    for key, commit in zip(runs,REVIEW_COMMITS):
        lead = view(key)["state"]["lead"]
        box = "fixture-history-box-"+key
        def apply(actor, action, payload):
            seq = view(key)["sequence"]
            return kernel.command(Principal(actor,frozenset({action+"@run/"+key})),key,action,
                                  {"version":seq,"generation":1,"key":"history-"+str(seq),"payload":payload})
        apply(lead,"AddTask",{"taskId":TASK,"criteria":["check"],"contract":{
            "goal":"fixture","scope":"local","output":"check"}})
        apply(lead,"Assign",{"taskId":TASK,"peer":PEER,"reviewer":"fixture-reviewer","worktree":box})
        item = {"taskId":TASK,"attempt":1}
        apply("fixture-worker","ConfirmNativeBinding",{**item,"peer":PEER,"worktree":box,
              "provider":"fixture","thread":"fixture-history-thread-"+key})
        item["digest"] = git_review_digest(commit)
        apply(PEER,"Handback",{**item,"gitCommit":commit,"evidence":["fixture-review"]})
        apply("fixture-reviewer","Review",{**item,"checks":{"check":True}})
    before = [view(key) for key in runs]
    issue = ui(run,neighbor,REVIEW_HISTORY,before[0]["sequence"])
    if [view(key) for key in runs] != before:
        return "REVIEW_HISTORY_MUTATED_RUN"
    return REVIEW_HISTORY_PASS if issue is None else "REVIEW_HISTORY_"+issue


def exercise_run_journal(store, run, neighbor, ui):
    runs = (run, neighbor)
    owner = Principal("human", frozenset({"read@run/"+key for key in runs}))

    def snapshots():
        return [store.snapshot(owner,"run/"+key,owner_only=True,include_instance=True) for key in runs]

    baseline = snapshots()
    if any((row["sequence"], row["generation"]) != (1,1) or row["state"]["tasks"] or
           row["state"]["stopped"] or row["state"]["completed"] for row in baseline):
        return "RUN_JOURNAL_BASELINE_UNCONFIRMED"
    kernel = Kernel(store)
    instance = baseline[0]["storeInstance"]
    previous = baseline[0]["state"]["supervisor"]
    replace = Principal("human",frozenset({"ReplaceSupervisor@run/"+run}))
    for seq in range(2,RUN_JOURNAL_HEAD):
        supervisor = "journal-supervisor-"+str(seq)
        kernel.command(replace,run,"ReplaceSupervisor",{"version":seq-1,"generation":1,
            "key":"journal-supervisor-"+str(seq),"payload":{"previous":previous,
            "supervisor":supervisor,"reason":"Disposable journal fixture","storeInstance":instance}})
        previous = supervisor
    lead = Principal(baseline[0]["state"]["lead"],frozenset({"AddTask@run/"+run}))
    kernel.command(lead,run,"AddTask",{"version":RUN_JOURNAL_HEAD-1,"generation":1,"key":"journal-add",
        "payload":{"taskId":TASK,"criteria":["check"],"contract":{
            "goal":"fixture","scope":"local","output":"check"}}})
    before = snapshots()
    def events(key, after=0):
        return store.events(owner,"run/"+key,after=after,limit=50,owner_only=True,expected_instance=instance)
    def event(kind, seq):
        return {"type":kind,"sequence":seq,"generation":1}
    create = event("CreateRun",1)
    first_page = [create]+[event("ReplaceSupervisor",seq) for seq in range(2,RUN_JOURNAL_HEAD)]
    next_page = [event("AddTask",RUN_JOURNAL_HEAD)]
    def exact_pages():
        return (events(run)==first_page and events(run,50)==next_page and
                events(run,RUN_JOURNAL_HEAD)==[] and events(neighbor)==[create] and events(neighbor,1)==[])
    if before[1] != baseline[1] or not exact_pages():
        return "RUN_JOURNAL_EVENTS_UNCONFIRMED"
    issue = ui(run,neighbor,RUN_JOURNAL,RUN_JOURNAL_HEAD)
    if snapshots() != before or not exact_pages():
        return "RUN_JOURNAL_MUTATED_RUN"
    return RUN_JOURNAL_PASS if issue is None else "RUN_JOURNAL_"+issue


def inspect_installed_review_history(temp, env, handoff, *, ui):
    return _inspect_history_scope(temp,env,handoff,ui,exercise_review_history,"REVIEW_HISTORY",REVIEW_HISTORY_PASS)


def inspect_installed_run_journal(temp, env, handoff, *, ui):
    return _inspect_history_scope(temp,env,handoff,ui,exercise_run_journal,RUN_JOURNAL,RUN_JOURNAL_PASS)


def exercise_peer_board(store, run, neighbor, ui):
    owner = Principal("human", frozenset("read@run/"+key for key in (run, neighbor)))
    kernel = Kernel(store)

    def read(key):
        return store.snapshot(owner, "run/"+key, owner_only=True, include_instance=True)

    before, other = read(run), read(neighbor)
    if (before["sequence"], other["sequence"], before["generation"], other["generation"]) != (1, 1, 1, 1):
        return "PEER_BOARD_BASELINE_UNCONFIRMED"
    if any(row["state"]["tasks"] or row["state"]["stopped"] for row in (before, other)):
        return "PEER_BOARD_BASELINE_UNCONFIRMED"
    lead = before["state"]["lead"]

    def apply(kind, payload, version):
        principal = Principal(lead, frozenset({kind+"@run/"+run}))
        return kernel.command(principal, run, kind, {"version": version, "generation": 1,
            "key": f"peer-board-{version}", "payload": payload})

    for i in range(20):
        task = f"m14-task-{i:02}"
        apply("AddTask", {"taskId": task, "criteria": ["fixture"],
                          "contract": {"goal": "fixture", "scope": "local", "output": "read"}}, 2*i+1)
        apply("Assign", {"taskId": task, "peer": f"m14-peer-{i:02}", "reviewer": "fixture-reviewer",
                         "worktree": f"m14-worktree-{i:02}"}, 2*i+2)
    baseline = read(run)
    if baseline["sequence"] != PEER_BOARD_HEAD or read(neighbor) != other:
        return "PEER_BOARD_SEED_UNCONFIRMED"
    expected = {f"m14-task-{i:02}": (f"m14-peer-{i:02}", "ASSIGNED", 1) for i in range(20)}
    if {name: (row["peer"], row["status"], row["attempt"])
            for name, row in baseline["state"]["tasks"].items()} != expected:
        return "PEER_BOARD_FIXTURE_ROWS_UNCONFIRMED"
    issue = ui(run, neighbor, PEER_BOARD, PEER_BOARD_HEAD)
    if read(run) != baseline or read(neighbor) != other:
        return "PEER_BOARD_READ_MUTATED_RUN"
    return PEER_BOARD_PASS if issue is None else PEER_BOARD+"_"+issue


def inspect_installed_peer_board(temp, env, handoff, *, ui):
    return _inspect_history_scope(temp, env, handoff, ui, exercise_peer_board, PEER_BOARD, PEER_BOARD_PASS)


def _inspect_history_scope(temp, env, handoff, ui, exercise, scope, passed):
    try:
        profile = temp/"primary"/"profile"
        run, neighbor = handoff["run"], handoff["neighbor"]
        if (not all(isinstance(key,str) and UUID.fullmatch(key) for key in (run,neighbor)) or
                env.get("ORCA_USER_DATA_PATH")!=str(profile) or profile.resolve(strict=True)!=profile):
            return scope+"_PROFILE_UNCONFIRMED"
        expected = handoff["baseline"]["storeInstance"]
        if selection_readback(profile,run,expected,neighbor=neighbor)!="RUN_PREFERENCE_MATCHED":
            return scope+"_SELECTION_UNCONFIRMED"
        store = Store(profile/"dreaming-slp-runtime-v1"/"dreaming-slp.sqlite",initialize=False,expected_instance=expected)
        for key,name in ((run,"baseline"),(neighbor,"neighbor_baseline")):
            reader = Principal("human",frozenset({"read@run/"+key}))
            if store.snapshot(reader,"run/"+key,owner_only=True,include_instance=True)!=handoff[name]:
                return scope+"_BASELINE_UNCONFIRMED"
        outcome = exercise(store,run,neighbor,ui)
        if outcome==passed and selection_readback(profile,run,expected,neighbor=neighbor)!="RUN_PREFERENCE_MATCHED":
            return scope+"_FINAL_SELECTION_UNCONFIRMED"
        return outcome
    except (OSError,ValueError,TypeError,KeyError,AttributeError,Rejected,sqlite3.Error,subprocess.SubprocessError):
        return scope+"_FIXTURE_FAILED"


def inspect_installed_goal(temp, env, handoff, *, ui, include_model=False):
    try:
        profile = temp/"primary"/"profile"
        run, neighbor = handoff["run"], handoff["neighbor"]
        if (not all(isinstance(key,str) and UUID.fullmatch(key) for key in (run,neighbor)) or run==neighbor
                or env.get("ORCA_USER_DATA_PATH")!=str(profile) or profile.resolve(strict=True)!=profile):
            return "INSTALLED_GOAL_SCOPE_UNCONFIRMED"
        expected = handoff["baseline"]["storeInstance"]
        def selected():
            return selection_readback(profile,run,expected,neighbor=neighbor)=="RUN_PREFERENCE_MATCHED"
        if not selected():
            return "INSTALLED_GOAL_SELECTION_UNCONFIRMED"
        store = Store(profile/"dreaming-slp-runtime-v1"/"dreaming-slp.sqlite",initialize=False,expected_instance=expected)
        for key, name in ((run,"baseline"),(neighbor,"neighbor_baseline")):
            owner = Principal("human",frozenset({"read@run/"+key}))
            if store.snapshot(owner,"run/"+key,owner_only=True,include_instance=True)!=handoff[name]:
                return "INSTALLED_GOAL_BASELINE_UNCONFIRMED"
        def observe(*args):
            if not selected():
                return "SELECTION_UNCONFIRMED"
            result = ui(*args)
            return result if selected() else "SELECTION_CHANGED"
        data = plugin_data(profile,"storage.json")
        if data is None or MOTION_KEY in data:
            return "INSTALLED_MOTION_INITIAL_UNCONFIRMED"
        policy_path = store.path.parent/"quota-policy.json"
        policy = canonical([{"alias":"fixture-stale-quota","accountId":"fixture-only-account",
                             "models":["supported-fixture-model"],"priority":0,
                             "authenticated":True,"excluded":False}])
        if include_model:
            with policy_path.open("x",encoding="utf-8",newline="\n") as handle:
                handle.write(policy)
        for stage in MOTION:
            result = observe(run,neighbor,stage,1)
            if result:
                return stage+"_"+result
            stored = plugin_data(profile,"storage.json")
            if stored is None or stored.get(MOTION_KEY) is not False or stored!={**data,MOTION_KEY:False}:
                return stage+"_STORAGE_UNCONFIRMED"
            for key, name in ((run,"baseline"),(neighbor,"neighbor_baseline")):
                owner = Principal("human",frozenset({"read@run/"+key}))
                if store.snapshot(owner,"run/"+key,owner_only=True,include_instance=True)!=handoff[name]:
                    return stage+"_MUTATED_RUN"
        cache = QuotaCache(store)
        account_writer = Principal("fixture",frozenset({"quota.write@quota/human"}))
        cache.record(account_writer,"human",QuotaReceipt("fixture-stale-quota","available",
            observed_at=QUOTA_AT,windows=(QuotaWindow("hourly",17,None),QuotaWindow("weekly",71,None)),
            _account_id="fixture-only-account"),now=QUOTA_AT+1,started_ns=1)
        def quota_readback():
            with store.read_snapshot() as db:
                tables = {row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                if {"provider_leases","provider_moves"} & tables:
                    return None
                return [tuple(r) for r in db.execute(
                    "SELECT viewer,alias,observed_at,windows,source_instance,account_tag,check_state "
                    "FROM cockpit_quota_view ORDER BY viewer,alias")]
        quota = quota_readback()
        if quota is None or len(quota)!=1 or quota[0][:3]!=("human","fixture-stale-quota",QUOTA_AT):
            return "INSTALLED_QUOTA_BASELINE_UNCONFIRMED"
        for stage in ((QUOTA,QUOTA_POLICY) if include_model else (QUOTA,)):
            issue = observe(run,neighbor,stage,1)
            if issue:
                return stage+"_"+issue
            if (quota_readback()!=quota or plugin_data(profile,"storage.json")!={**data,MOTION_KEY:False} or
                    (policy_path.read_bytes()!=policy.encode() if include_model else policy_path.exists())):
                return "INSTALLED_QUOTA_READ_MUTATED_STATE"
            for key, name in ((run,"baseline"),(neighbor,"neighbor_baseline")):
                owner = Principal("human",frozenset({"read@run/"+key}))
                if store.snapshot(owner,"run/"+key,owner_only=True,include_instance=True)!=handoff[name]:
                    return "INSTALLED_QUOTA_READ_MUTATED_RUN"
        answer = exercise(store,run,neighbor,observe)
        return answer if answer==PASS else "INSTALLED_GOAL_"+answer
    except (OSError,ValueError,TypeError,KeyError,AttributeError,Rejected,sqlite3.Error,subprocess.SubprocessError):
        return "INSTALLED_GOAL_FIXTURE_FAILED"


QUOTA_SCRIPTED_PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_SCRIPTED_QUOTA_RESULT_RENDERED"
_QUOTA_MODEL_RESULT = re.compile(r"^MODEL\s*:\s*((?:UN)?SUPPORTED)\s*-\s*FIXTURE\s*-\s*MODEL$",re.ASCII)


def quota_pixel_rows(text):
    if type(text) is not str or len(text) > 1024 or not text.isascii():
        return None
    lines = text.upper().splitlines()
    if len(lines) > 16:
        return None
    return [match.group(1) for line in lines if (match:=_QUOTA_MODEL_RESULT.fullmatch(line.strip()))]


def quota_pixel_diagnostics(text, expected):
    markers = set(text.upper().splitlines())
    blocks = markers & {"BLOCK: " + status for status in (
        "POLICY_UNCONFIGURED", "QUOTA_POLICY_UNAVAILABLE", "QUOTA_STORE_UNAVAILABLE",
        "VALIDATION", "PREVIEW_UNAVAILABLE", "PREVIEW_REQUEST_UNCONFIRMED")}
    if len(blocks) > 1:
        return "CONFLICTING_BLOCKS"
    if blocks:
        return next(iter(blocks)).removeprefix("BLOCK: ")
    if "ACK: " + expected + "-FIXTURE-MODEL" in markers:
        return "ACK_WITHOUT_RESULT"
    return "UNCONFIRMED"


def observe_scripted_quota(temp, env, *, prepare, capture, pixels=None):
    """Check exact rendered responses; never report the scripted input as native."""
    from .probe_orca_desktop_panel import _panel_result
    from .probe_orca_folder_file_view import _pixels
    from .probe_orca_panel_task import shot_issue

    if pixels is None:
        pixels = lambda image, variables: _pixels(image,variables,mode="Quota")
    # Negative calibration on the same installed app. A pre-existing result
    # would invalidate the scripted fixture, not become evidence for it.
    baseline = temp/"private-quota-scripted-baseline.png"
    if prepare() is not True or not _panel_result(capture(baseline,None),baseline):
        return "SCRIPTED_QUOTA_BASELINE_UNCONFIRMED"
    issue, text = pixels(baseline,env)
    if issue:
        # Preserve only the reader's fixed failure classes, not its output.
        known = ("PIXEL_READER_NOT_AVAILABLE", "OCR_PROCESS_TIMED_OUT", "OCR_PROCESS_START_FAILED",
                 "OCR_LANGUAGE_UNAVAILABLE", "OCR_IMAGE_TOO_LARGE", "OCR_OUTPUT_UNVERIFIED", "OCR_FAILED")
        return "SCRIPTED_QUOTA_BASELINE_" + (issue if issue in known else "OCR_FAILED")
    rows = quota_pixel_rows(text)
    if rows is None:
        return "SCRIPTED_QUOTA_BASELINE_PIXEL_RECEIPT_INVALID"
    if rows:
        return "SCRIPTED_QUOTA_BASELINE_RESULT_ALREADY_VISIBLE"
    if any(line.startswith(("ACK: ", "BLOCK: ")) for line in text.splitlines()):
        return "SCRIPTED_QUOTA_BASELINE_DIAGNOSTIC_ALREADY_VISIBLE"
    for index, (model,_) in enumerate(CASES):
        image = temp/f"private-quota-scripted-{index}.png"
        actions = [{"type":{"label":"Model cần kiểm tra"},"text":model,"replace":True},
                   {"press":{"text":"Xem tài khoản đủ điều kiện"}}]
        if prepare() is not True:
            return "SCRIPTED_QUOTA_WINDOW_UNCONFIRMED"
        issue = shot_issue(capture(image,actions),image,len(actions))
        if issue:
            return "SCRIPTED_QUOTA_"+issue
        issue, text = pixels(image,env)
        if issue:
            return "SCRIPTED_QUOTA_"+issue
        expected = model.split("-",1)[0].upper()
        rows = quota_pixel_rows(text)
        if rows is None:
            return "SCRIPTED_QUOTA_PIXEL_RECEIPT_INVALID"
        reason = quota_pixel_diagnostics(text,expected) if not rows else (
            "CONFLICTING_RESULT" if any(line.startswith("BLOCK: ") for line in text.splitlines()) else None)
        if rows != [expected] or reason:
            return f"SCRIPTED_QUOTA_{expected}_MODEL_{reason or 'UNCONFIRMED'}"
    return None


def inspect_quota_only(cli, env, temp, *, prepare, capture, ui=None, scripted=False):
    """Test the installed profile-level quota panel without creating a Run."""
    phase = "PROFILE"
    try:
        profile = temp / "primary" / "profile"
        if env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile:
            return "QUOTA_PROFILE_UNCONFIRMED"
        if runs_at(profile):
            return "QUOTA_PROFILE_NOT_FRESH"
        prior = plugin_data(profile, "storage.json")
        phase = "CACHE_SETUP"
        data = profile / "dreaming-slp-runtime-v1"
        # Keep the synthetic policy and cache inside the disposable profile.
        # An installed worker may already have activated during setup.
        data.mkdir(mode=0o700, exist_ok=True)
        db_path = checked_sqlite_files(data / "dreaming-slp.sqlite", allow_missing=True)
        store = Store(db_path)
        policy = data / "quota-policy.json"
        payload = canonical([{"alias": ALIAS, "accountId": ACCOUNT, "models": [CASES[0][0]],
                              "priority": 0, "authenticated": True, "excluded": False}]).encode("utf-8")
        with policy.open("xb") as handle:
            handle.write(payload)
        writer = Principal("fixture", frozenset({"quota.write@quota/human"}))
        QuotaCache(store).record(writer, "human", QuotaReceipt(ALIAS, "available", observed_at=QUOTA_AT,
            windows=(QuotaWindow("hourly", 17, None),), _account_id=ACCOUNT), now=QUOTA_AT + 1, started_ns=1)
        with store.read_snapshot() as db:
            instance = Store.instance(db)
        baseline = _quota_state(store)
        if len(baseline) != 1 or baseline[0][:3] != ("human", ALIAS, QUOTA_AT):
            return "QUOTA_BASELINE_UNCONFIRMED"
        if scripted:
            # The installed Python setup may already have activated the worker.
            # It snapshots policy availability before registering panel handlers.
            # Restart only this installed worker after seeding, before any input.
            phase = "WORKER_RESTART"
            restarted = _ok(_rpc(cli,env,"plugin","restart",KEY))
            worker = restarted.get("plugin") or {}
            if ((restarted.get("pluginKey"),worker.get("pluginKey"),worker.get("isDev"),worker.get("hasWorker"))
                    != (KEY,KEY,False,True)):
                return "SCRIPTED_QUOTA_INSTALLED_WORKER_RESTART_UNCONFIRMED"
        phase = "WINDOW_READBACK"
        issue = (observe_scripted_quota(temp,env,prepare=prepare,capture=capture) if scripted else
                 ui("NO_RUN","NO_RUN",QUOTA_POLICY,0))
        # A failed observer cannot turn into a pass. Independently check
        # that the cache-only path did not modify any fixture state anyway.
        phase = "STATE_READBACK"
        current = Store(store.path, initialize=False, expected_instance=instance)
        if (runs_at(profile) or plugin_data(profile, "storage.json") != prior or
                _quota_state(current) != baseline or policy.read_bytes() != payload):
            return "QUOTA_FIXTURE_CHANGED"
        if scripted:
            return issue or QUOTA_SCRIPTED_PASS
        return QUOTA_POLICY + "_" + issue if issue else QUOTA_PASS
    except (OSError, Rejected, UnsafeSQLiteFiles, sqlite3.Error, TypeError, ValueError, subprocess.SubprocessError):
        return "INSTALLED_QUOTA_" + phase + "_FAILED"


def _quota_phase(stderr):
    """Only expose exact fixture phase markers, never child-process logs."""
    prefix = b"QUOTA_POLICY_"
    phases = {prefix + (model + "_" + step).encode("ascii")
              for model in ("SUPPORTED", "UNSUPPORTED")
              for step in ("PROCESS_STARTED", "ROOT_REQUESTED", "ROOT_OBTAINED", "WINDOW_VERIFIED", "INPUT_VERIFIED",
                           "FOCUSED", "INPUT_QUEUED", "EDITED", "SENT", "FIRST_READ_STARTED",
                           "FIRST_READ_RETURNED", "BUSY", "HELPER_COMPILE_STARTED", "HELPER_LOAD_STARTED", "HELPER_READY",
                           "WINDOW_CHECK_STARTED", "READY_WINDOW_CHECK_STARTED", "READY_PROBE_REQUESTED",
                           "READY_PROBE_RETURNED", "READY_BUDGET_EXHAUSTED_PENDING_SEEN",
                           "READY_BUDGET_EXHAUSTED_PENDING_NOT_SEEN",
                           "RESULT_WINDOW_CHECK_STARTED", "RESULT_TREE_REQUESTED",
                           "RESULT_TREE_RETURNED", "FINAL_EDIT_CHECK_STARTED", "FINAL_EDIT_VERIFIED",
                           "PANEL_ACK_SEEN", "PANEL_ACK_NOT_SEEN")}
    return next((line[len(prefix):].decode("ascii") for line in reversed((stderr or b"").splitlines())
                 if line in phases), None)


def _journal_phase(stderr):
    prefix = b"JOURNAL_UIA_"
    phases = {prefix + name for name in (b"INITIAL_SELECTED", b"INITIAL_READ", b"NEIGHBOR_SWITCH",
              b"NEIGHBOR_READ", b"RETURN_SWITCH", b"RETURN_READ")}
    return next((line[len(prefix):].decode("ascii") for line in reversed((stderr or b"").splitlines())
                 if line in phases), None)


_MCP_UIA_PREFIX = b"MCP_UIA_PHASE "
_MCP_COMMON_PHASES = (b"REFRESH", b"OPEN_GRANTS", b"OPEN_DRAFT")


def _mcp_phase(stderr, status):
    if type(stderr) is not bytes or len(stderr) > 4096 or status not in MCP_REVOKE_UI:
        return None
    expected = _MCP_COMMON_PHASES + ((b"CANCEL",) if status == "MCP_REVOKE_CANCEL"
                                     else (b"CONFIRM", b"POST_CONFIRM_READ"))
    # A timed-out process may cut off the last line. Reject unknown, repeated
    # and out-of-order complete markers and never forward arbitrary output.
    trace = tuple(line.rstrip(b"\r")[len(_MCP_UIA_PREFIX):]
                  for line in stderr.split(b"\n")[:-1] if line.startswith(_MCP_UIA_PREFIX))
    if trace and trace == expected[:len(trace)]:
        return trace[-1].decode("ascii")
    return None


def observe_goal_ui(cli, env, pid, run, neighbor, status, sequence, *, identity):
    quota_only = status == QUOTA_POLICY and (run, neighbor, sequence) == ("NO_RUN", "NO_RUN", 0)
    dependency_only = (status in BROWSER_DEPENDENCY_UI and isinstance(run, str) and UUID.fullmatch(run)
                       is not None and (neighbor, sequence) == ("NO_NEIGHBOR", 1))
    if (type(pid) is not int or pid<1 or status not in (*STATUSES,JUMP,*MOTION,QUOTA,QUOTA_POLICY,REVIEW_HISTORY,RUN_JOURNAL,PEER_BOARD,*BROWSER_DEPENDENCY_UI,*MCP_REVOKE_UI) or
            type(sequence) is not int or (not quota_only and not dependency_only and (not 1<=sequence<=100 or (status==RUN_JOURNAL and sequence!=RUN_JOURNAL_HEAD) or (status==PEER_BOARD and sequence!=PEER_BOARD_HEAD) or (status in MCP_REVOKE_UI and sequence!=3) or run==neighbor or
            any(not isinstance(key,str) or not UUID.fullmatch(key) for key in (run,neighbor))))):
        return "UIA_SCOPE_UNCONFIRMED"
    if status in BROWSER_DEPENDENCY_UI and not dependency_only:
        return "UIA_SCOPE_UNCONFIRMED"
    root = Path(env.get("SystemRoot",""))
    powershell = root/"System32/WindowsPowerShell/v1.0/powershell.exe"
    if not root.is_absolute() or not powershell.is_file() or not identity():
        return "UIA_UNAVAILABLE"
    script = Path(__file__).with_suffix(".ps1").resolve()
    command = [powershell,"-NoLogo","-NoProfile","-NonInteractive","-File",script]
    if not quota_only:
        return _observe_goal_window(cli, env, pid, run, neighbor, status, sequence, identity, command)
    # Compile once with its own deadline before opening the panel; both UI
    # observations load only that exact helper from the disposable directory.
    try:
        scratch = TemporaryDirectory(prefix="slp-quota-helper-")
    except OSError:
        return "UIA_QUOTA_HELPER_PREPARE_UNCONFIRMED"
    with scratch as folder:
        try:
            assembly = Path(folder).resolve() / "quota-fixture.dll"
            ready = subprocess.run(command + ["-CompileQuotaHelper", str(assembly)], env=env,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=55, check=False)
            if ready.returncode or ready.stdout.strip() != b"QUOTA_HELPER_PREPARED" or not assembly.is_file():
                return "UIA_QUOTA_HELPER_PREPARE_UNCONFIRMED"
            with assembly.open("rb") as handle:
                content = handle.read(1_000_001)
            if not 0 < len(content) <= 1_000_000:
                return "UIA_QUOTA_HELPER_PREPARE_UNCONFIRMED"
        except subprocess.TimeoutExpired:
            return "UIA_QUOTA_HELPER_PREPARE_TIMEOUT"
        except (OSError, ValueError, subprocess.SubprocessError):
            return "UIA_QUOTA_HELPER_PREPARE_UNCONFIRMED"
        return _observe_goal_window(cli, env, pid, run, neighbor, status, sequence, identity, command,
                                    quota_helper=(str(assembly), sha256(content).hexdigest()))


def _observe_goal_window(cli, env, pid, run, neighbor, status, sequence, identity, command, *, quota_helper=None):
    quota_only = quota_helper is not None
    if not identity():
        return "WINDOW_IDENTITY_UNCONFIRMED"
    if status==MOTION[1] or quota_only:
        restarted = _ok(_rpc(cli,env,"plugin","restart",KEY))
        plugin = restarted.get("plugin") or {}
        if ((restarted.get("pluginKey"),plugin.get("pluginKey"),plugin.get("isDev"),plugin.get("hasWorker"))
                !=(KEY,KEY,False,True) or not identity()):
            return "QUOTA_WORKER_RESTART_UNCONFIRMED" if quota_only else "MOTION_WORKER_RESTART_UNCONFIRMED"
    opened = _ok(_rpc(cli,env,"plugin","open",KEY,"--panel","slp-control"))
    if (opened.get("pluginKey"),opened.get("kind"),opened.get("panelId"))!=(KEY,"panel","slp-control"):
        return "PANEL_OPEN_UNCONFIRMED"
    hwnd = restore_fixture_window(pid)
    if not hwnd or not identity():
        return "WINDOW_IDENTITY_UNCONFIRMED"
    command = command + [str(hwnd),str(pid),run,neighbor,status,str(sequence)]
    expected = (b"LEAD_DEFAULT_DENIAL_UIA_MATCHED" if status==JUMP else
                b"MOTION_UIA_MATCHED" if status in MOTION else
                b"QUOTA_UIA_MATCHED" if status==QUOTA else
                b"QUOTA_POLICY_UIA_MATCHED" if status==QUOTA_POLICY else
                b"REVIEW_HISTORY_UIA_MATCHED" if status==REVIEW_HISTORY else
                b"RUN_JOURNAL_UIA_MATCHED" if status==RUN_JOURNAL else
                b"PEER_BOARD_UIA_MATCHED" if status==PEER_BOARD else
                (status + "_UIA_MATCHED").encode("ascii") if status in (*BROWSER_DEPENDENCY_UI,*MCP_REVOKE_UI) else b"GOAL_UIA_MATCHED")
    # Each model gets one whole-process bound, including startup and readback.
    # Do not let setup consume the 16-second result allowance or replay input.
    # A → B → A can consume eight independently bounded 8s journal reads,
    # plus startup and selection. Keep one watchdog instead of retrying input.
    observer_bound = 100 if status in (RUN_JOURNAL, PEER_BOARD, *MCP_REVOKE_UI) else 50
    for model in (("SUPPORTED", "UNSUPPORTED") if quota_only else (None,)):
        if not identity():
            return "WINDOW_IDENTITY_UNCONFIRMED"
        try:
            helper_args = [model, *quota_helper] if model else []
            reply = subprocess.run(command + helper_args,
                                   env=env,stdin=subprocess.DEVNULL,capture_output=True,
                                   timeout=observer_bound,check=False)
        except subprocess.TimeoutExpired as exc:
            if not identity():
                return "WINDOW_IDENTITY_UNCONFIRMED"
            phase = (_quota_phase(exc.stderr) if status == QUOTA_POLICY else
                     _journal_phase(exc.stderr) if status == RUN_JOURNAL else
                     _mcp_phase(exc.stderr,status) if status in MCP_REVOKE_UI else None)
            return "UIA_TIMEOUT" + ("_" + phase if phase else ("_" + model if model else ""))
        if not identity():
            return "WINDOW_IDENTITY_UNCONFIRMED"
        marker = f"QUOTA_POLICY_{model}_UIA_MATCHED".encode("ascii") if model else expected
        if reply.returncode or reply.stdout.strip() != marker:
            break
    else:
        return None
    if status == QUOTA_POLICY and reply.returncode in (30, 31):
        model = {30: "SUPPORTED", 31: "UNSUPPORTED"}[reply.returncode]
        phase = _quota_phase(reply.stderr)
        if phase == model + "_BUSY":
            return "UIA_QUOTA_POLICY_" + phase + "_RESULT_UNCONFIRMED"
        # An exact persistent acknowledgement proves the panel accepted
        # the event, not that the worker returned or a provider was contacted.
        ack = _quota_phase(b"\n".join(
            line for line in (reply.stderr or b"").splitlines()
            if line in {f"QUOTA_POLICY_{model}_PANEL_ACK_{token}".encode("ascii")
                        for token in ("SEEN", "NOT_SEEN")}))
        if ack is not None:
            return "UIA_QUOTA_POLICY_" + ack + "_RESULT_UNCONFIRMED"
        # A missed transient pending label is not evidence the click failed.
        # Expose only the observer's two exact, scoped exhaustion markers.
        ready = _quota_phase(b"\n".join(
            line for line in (reply.stderr or b"").splitlines()
            if line in {f"QUOTA_POLICY_{model}_READY_BUDGET_EXHAUSTED_{token}".encode("ascii")
                        for token in ("PENDING_SEEN", "PENDING_NOT_SEEN")}))
        if ready is not None:
            return "UIA_QUOTA_POLICY_" + ready + "_RESULT_UNCONFIRMED"
    if status in MCP_REVOKE_UI and reply.returncode == 5:
        phase = _mcp_phase(reply.stderr,status)
        if phase:
            return "UIA_MCP_"+phase+"_BUTTON_UNCONFIRMED"
    return {3:"UIA_WINDOW_UNCONFIRMED",4:"UIA_RUN_UNCONFIRMED",5:"UIA_BUTTON_UNCONFIRMED",
            6:"UIA_RESULT_TEXT_UNCONFIRMED",7:"UIA_STALE_RESULT",8:"UIA_TEXT_LIMIT",9:"UIA_GOAL_LABEL_UNCONFIRMED",
            10:"UIA_GATE_LABEL_UNCONFIRMED",11:"UIA_COUNTER_LABEL_UNCONFIRMED",12:"UIA_LEAD_DEFAULT_GUARD_UNCONFIRMED",13:"UIA_MOTION_UNCONFIRMED",14:"UIA_QUOTA_UNCONFIRMED",15:"UIA_QUOTA_POLICY_INPUT_UNAVAILABLE",16:"UIA_QUOTA_POLICY_FOCUS_UNCONFIRMED",
            17:"UIA_QUOTA_POLICY_TYPED_MODEL_UNCONFIRMED",18:"UIA_QUOTA_POLICY_RESULT_UNCONFIRMED",
            19:"UIA_QUOTA_POLICY_HOST_UNCONFIGURED",20:"UIA_QUOTA_POLICY_FILE_UNAVAILABLE",
            21:"UIA_QUOTA_POLICY_STORE_UNAVAILABLE",22:"UIA_QUOTA_POLICY_VALIDATION_REJECTED",
            23:"UIA_QUOTA_POLICY_PREVIEW_UNAVAILABLE",24:"UIA_QUOTA_POLICY_PANEL_ERROR",
            25:"UIA_QUOTA_POLICY_UNEXPECTED_SELECTION",26:"UIA_QUOTA_POLICY_CONFLICTING_REASON",
            27:"UIA_QUOTA_POLICY_REASON_UNCONFIRMED",28:"UIA_QUOTA_POLICY_NO_ACCOUNT_UNCONFIRMED",
            29:"UIA_QUOTA_POLICY_PREVIEW_FOCUS_UNCONFIRMED",30:"UIA_QUOTA_POLICY_SUPPORTED_RESULT_UNCONFIRMED",
            31:"UIA_QUOTA_POLICY_UNSUPPORTED_RESULT_UNCONFIRMED",32:"UIA_QUOTA_POLICY_PREVIEW_BUTTON_UNCONFIRMED",
            33:"UIA_QUOTA_POLICY_PREVIEW_DISABLED",34:"UIA_QUOTA_POLICY_PREVIEW_OFFSCREEN",
            35:"UIA_GOAL_RUN_REFRESH_UNCONFIRMED",36:"UIA_QUOTA_POLICY_MODEL_EDIT_UNACKNOWLEDGED",
            37:"UIA_QUOTA_POLICY_INVOKE_PATTERN_UNAVAILABLE",
            38:"UIA_QUOTA_POLICY_INVOKE_DISPATCH_UNCONFIRMED",
            39:"UIA_QUOTA_POLICY_INPUT_HELPER_UNAVAILABLE",
            40:"UIA_QUOTA_POLICY_SUPPORTED_EDIT_UNCONFIRMED",
            41:"UIA_QUOTA_POLICY_UNSUPPORTED_EDIT_UNCONFIRMED",
            42:"UIA_QUOTA_POLICY_MODEL_CHANGED_BEFORE_INVOKE",
            43:"UIA_QUOTA_POLICY_MODEL_CHANGED_AFTER_INVOKE",
            44:"UIA_QUOTA_POLICY_RESULT_MARKER_WITHOUT_EXACT_LABELS",
            45:"UIA_QUOTA_POLICY_STILL_BUSY_NO_RESULT",
            46:"UIA_QUOTA_POLICY_RETURNED_IDLE_WITHOUT_RESULT",
            47:"UIA_QUOTA_POLICY_REQUEST_UNCONFIRMED",
            48:"UIA_QUOTA_POLICY_PRIOR_RESULT_UNCONFIRMED",
            49:"UIA_QUOTA_POLICY_FIXTURE_INPUT_UNCONFIRMED", 50:"UIA_QUOTA_POLICY_RESULT_MODEL_UNCONFIRMED", 51:"UIA_FORM_WAIT_UNCONFIRMED",
            54:"UIA_PEER_BOARD_ROWS_UNCONFIRMED",55:"UIA_EXACT_MCP_SCOPE_UNCONFIRMED",
            56:"UIA_MCP_GRANT_LABEL_UNCONFIRMED",57:"UIA_MCP_CONFIRMATION_UNCONFIRMED",
            58:"UIA_MCP_CANCEL_UNCONFIRMED",59:"UIA_MCP_REVOKE_READBACK_UNCONFIRMED",
            52:"UIA_QUOTA_POLICY_POINTER_DISPATCH_UNCONFIRMED",
            53:"UIA_QUOTA_POLICY_EXACT_HIT_UNCONFIRMED",
            60:"UIA_QUOTA_POLICY_CLICKABLE_POINT_UNAVAILABLE",
            61:"UIA_QUOTA_POLICY_HIT_ANCESTRY_UNCONFIRMED",
            62:"UIA_QUOTA_POLICY_PREVIEW_FOCUS_SCROLL_UNCONFIRMED"}.get(reply.returncode,"UIA_UNCONFIRMED")
