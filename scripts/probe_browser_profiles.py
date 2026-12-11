"""Exercise two fresh, sandboxed local browser profiles against a synthetic loopback page.

This probe starts no Orca GUI, uses no account, and never opens personal profiles.
It reports booleans and package versions, not any profile IDs or page contents.
"""
import argparse
from contextlib import ExitStack, contextmanager
from hashlib import file_digest, sha256
import hmac
from importlib.metadata import PackageNotFoundError, version
from http.client import HTTPConnection
import json
import os
from multiprocessing import get_context
from pathlib import Path
import re
from secrets import token_bytes
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

from dreaming_slp.automation import Daily, OwnedTarget
from dreaming_slp.browser import Browser, origin
from dreaming_slp.browser_loopback_form import LoopbackFormBrowser
from dreaming_slp.mcp import LocalMcp
from dreaming_slp.runbox import Runbox, RunboxError
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.playwright_adapter import (BROWSER_LAUNCH_CATEGORIES, BROWSER_LAUNCH_PHASES,
                                            BrowserLaunchFailure, HostConfig, PlaywrightBrowser)
from dreaming_slp.skills import package_digest
from dreaming_slp.store import Principal, Rejected, Store, canonical
from .browser_profile_fixture import create_server, prepare_policy_routes
from .probe_orca_worktree_changes import SHARED, _git, create_repo


_FLAGS = (
    "dependencyBlockedBeforeLaunch", "browserReadAfterDependencyReady",
    "freshProfilesEmpty", "distinctProfiles", "crossProfileDenied",
    "newTabsIsolated", "crossProcessProfileBusy", "persistenceAfterReopen",
    "staleInputBlocked", "ownerInputAfterTakeover", "agentReturnsWithFreshLease",
    "recordedControlTracksTakeover",
    "sameOriginRedirectFollowed", "foreignOriginRequestsBlocked",
    "unapprovedFormPostBlockedBeforeTarget", "approvedLoopbackFormSentOnce",
    "scheduledBotFormReceiptBoundToRun", "browserReceiptRecalledByExactBot",
    "scheduledBotReviewedFormReceipt", "scheduledBotScopedMcpRead", "scheduledBotPinnedFormSkill",
    "independentFixtureWebhookWokeOnce",
    "openBrowserProfilesWithIsolatedRunboxChildren",
    "unboundPopupClosedWithoutTargetRequest", "attachmentBlockedWithoutPublication",
    "chromeProfileCloseFencesSyntheticPartial",
)
_FAILURES = {
    "PLAYWRIGHT_NOT_INSTALLED", "SANDBOXED_BROWSER_LAUNCH_FAILED",
    "PLAYWRIGHT_WEBSOCKET_ROUTING_REQUIRED", "BROWSER_EXIT_UNCONFIRMED",
    "BROWSER_DRIVER_EXIT_UNCONFIRMED",
    "BROWSER_ACTION_UNCONFIRMED", "ROUTE_FAILED", "UNBOUND_BROWSER_REQUEST",
    "PROFILE_ISOLATION_UNVERIFIED", "INVALID_BROWSER_HOST_CONFIG", "BROWSER_BOT_SCOPE_UNCONFIRMED",
    "BROWSER_RUNBOX_SCOPE_UNCONFIRMED", "BROWSER_DEPENDENCY_COMPONENT_UNCONFIRMED",
}
_NONCE = re.compile(r"[a-f0-9]{64}\Z")


def _observe(adapter, actor, profile, tab, expected):
    result = adapter.act(actor, profile=profile, lease=tab, action="read_text")
    lines = result["text"].splitlines()
    return (result["trust"] == "untrusted-data" and
            [line for line in lines if line.startswith("Fixture cookie: ")] == [f"Fixture cookie: {expected}"] and
            [line for line in lines if line.startswith("Fixture storage: ")] == [f"Fixture storage: {expected}"])


def _denied(callback, code):
    try:
        callback()
    except Rejected as exc:
        return str(exc) == code
    return False


def _request_busy_profile(sender, root, config, actor, profile):
    def unexpected_launch():
        raise Rejected("SECOND_BROWSER_NOT_ALLOWED_IN_PROBE")
    try:
        adapter = PlaywrightBrowser(Browser(Store(root / "fixture.sqlite",initialize=False),root / "browser"),
                                    config,launch=unexpected_launch)
        sender.send(_denied(lambda: adapter.open_profile(actor,profile=profile),"PROFILE_BUSY"))
    finally:
        sender.close()


def _contender_is_denied(root, config, actor, profile):
    ctx = get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    child = ctx.Process(target=_request_busy_profile,args=(writer,root,config,actor,profile),daemon=True)
    try:
        child.start()
        writer.close()
        if not reader.poll(8):
            return False
        try:
            verdict = reader.recv()
        except EOFError:
            return False
        child.join(timeout=2)
        return verdict is True and child.exitcode==0
    finally:
        reader.close()
        writer.close()
        if child.pid is not None:
            if child.is_alive():
                child.terminate()
                child.join(timeout=2)
            if child.is_alive():
                child.kill()
                child.join(timeout=2)


@contextmanager
def _serving(server):
    worker = Thread(target=server.serve_forever,daemon=True)
    worker.start()
    try:
        yield server
    finally:
        server.shutdown()
        worker.join(timeout=5)


def _check_takeover(adapter, agent, profile, lease, flags, run_id):
    owner = Principal("fixture-owner",frozenset(f"browser.{verb}@profile/{profile}"
                                                for verb in ("control","input","read")))

    def read(tab, run=run_id):
        return adapter.control_status(owner,profile=profile,lease=tab,run=run)

    def tracks(status, tab, mode):
        return status == {"source":"recorded_control","profileGeneration":before["profileGeneration"],
                           "tabGeneration":tab.generation,"controller":mode,"nativeProcess":"not_tested"}

    before = read(lease)
    before_valid = tracks(before,lease,"assigned_actor") and _denied(
        lambda: read(lease,"fixture-B"),"SCOPE_DENIED")
    old_click = lambda: adapter.act(agent,profile=profile,lease=lease,action="click",element="arm-b")
    owned = adapter.take_over(owner,profile=profile,lease=lease)
    during_valid = tracks(read(owned),owned,"profile_owner_takeover") and _denied(
        lambda: read(lease),"STALE_INPUT_LEASE")
    flags["staleInputBlocked"] = (_denied(old_click,"STALE_INPUT_LEASE") and
                                    _observe(adapter,owner,profile,owned,"A"))
    adapter.act(owner,profile=profile,lease=owned,action="click",element="arm-b")
    flags["ownerInputAfterTakeover"] = _observe(adapter,owner,profile,owned,"B")
    returned = adapter.return_control(owner,profile=profile,lease=owned)
    flags["recordedControlTracksTakeover"] = before_valid and during_valid and tracks(
        read(returned),returned,"assigned_actor") and _denied(lambda: read(owned),"STALE_INPUT_LEASE")
    stale_owner = lambda: adapter.act(owner,profile=profile,lease=owned,action="click",element="arm-a")
    flags["agentReturnsWithFreshLease"] = (_denied(old_click,"STALE_INPUT_LEASE") and
        _denied(stale_owner,"STALE_INPUT_LEASE") and returned.generation > owned.generation)
    adapter.act(agent,profile=profile,lease=returned,action="click",element="arm-a")
    flags["agentReturnsWithFreshLease"] &= _observe(adapter,agent,profile,returned,"A")


def _check_redirect(adapter, actor, profile, origin_url, routes, other, flags):
    # One benign direct request confirms the second listener is actually
    # reachable and its counter works. The browser must not add to it.
    client = HTTPConnection("127.0.0.1",other.server_port,timeout=3)
    try:
        client.request("GET",other.fixture_route)
        response = client.getresponse()
        response.read()
        baseline = other.request_hits
        if response.status != 200 or baseline != 1 or other.page_hits != 1:
            raise Rejected("PROFILE_ISOLATION_UNVERIFIED")
    finally:
        client.close()
    same, cross = routes
    lease = adapter.open_tab(actor,profile=profile,run="fixture-redirect",url=origin_url + same)
    flags["sameOriginRedirectFollowed"] = _observe(adapter,actor,profile,lease,"A")
    flags["foreignOriginRequestsBlocked"] = _denied(
        lambda: adapter.act(actor,profile=profile,lease=lease,action="navigate",value=origin_url + cross),
        "ORIGIN_DENIED",
    ) and other.request_hits == baseline


def _check_popup_and_attachment(adapter, actor, profile, lease, url, server, other, flags):
    # Observe real Chromium page creation and closure instead of calling the
    # URL policy directly. The foreign listener independently counts requests.
    state = adapter._profiles[profile]
    opener = state.tabs[lease.tab_id].page
    base, other_hits = set(state.context.pages), other.request_hits
    with state.context.expect_page(timeout=5_000) as event:
        adapter.act(actor,profile=profile,lease=lease,action="click",element="fixture-popup")
    popup = event.value
    deadline = monotonic() + 3
    while not popup.is_closed() and monotonic() < deadline:
        opener.wait_for_timeout(30)
    flags["unboundPopupClosedWithoutTargetRequest"] = (
        popup not in base and popup.is_closed() and set(state.context.pages)==base and
        other.request_hits==other_hits and _observe(adapter,actor,profile,lease,"A")
    )

    # The allowlisted GET can reach the fixture, but the attachment must not
    # become a Chromium download, a local file or a published artifact.
    observed_download = []
    opener.on("download", lambda _: observed_download.append(True))
    before = server.attachment_hits
    denied = _denied(lambda: adapter.act(actor,profile=profile,lease=lease,action="navigate",
                     value=origin(url)+server.fixture_attachment),"BROWSER_DOWNLOAD_DISABLED")
    opener.wait_for_timeout(30)
    with adapter.policy.store.read_snapshot() as db:
        records = db.execute("SELECT COUNT(*) FROM browser_downloads WHERE profile=?",(profile,)).fetchone()[0]
    flags["attachmentBlockedWithoutPublication"] = (
        denied and server.attachment_hits==before+1 and not observed_download and records==0 and
        not (state.lease.storage_root/"downloads").exists()
    )


def _check_form_policy(adapter, actor, profile, tab, server):
    path = server.fixture_route.removesuffix("index.html") + "submit"
    expected = "synthetic fixture only"
    # Prove the loopback target can accept this exact request; the browser
    # attempt below must not reach it under the default read-only policy.
    oracle = HTTPConnection("127.0.0.1",server.server_port,timeout=3)
    try:
        oracle.request("POST",path,body=expected)
        response = oracle.getresponse()
        if response.status!=200 or response.read()!=b"fixture only":
            return False
    finally:
        oracle.close()
    baseline = server.post_hits
    if baseline!=1:
        return False
    adapter.act(actor,profile=profile,lease=tab,action="fill",element="fixture-value",value=expected)
    adapter.act(actor,profile=profile,lease=tab,action="click",element="fixture-submit")
    end = monotonic()+3
    while monotonic()<end:
        result = adapter.act(actor,profile=profile,lease=tab,action="read_text")
        lines = [line for line in result["text"].splitlines() if line.startswith("Fixture form: ")]
        if lines==["Fixture form: blocked"]:
            return result["trust"]=="untrusted-data" and server.post_hits==baseline
        if lines not in (["Fixture form: pending"],["Fixture form: idle"]):
            return False
        sleep(.05)
    return False


def _check_approved_form(adapter, actor, profile, tab, server, run):
    policy = adapter.policy
    owner = Principal("fixture-owner",frozenset(
        {"browser.form.approve@profile/"+profile,"browser.control@profile/"+profile}))
    with policy.store.read_snapshot() as db:
        instance = policy.store.instance(db)
    value = "synthetic fixture only"
    destination = f"http://127.0.0.1:{server.server_port}" + server.fixture_route.removesuffix("index.html")+"submit"
    form = {"profile":profile,"lease":tab,"destination":destination,"instance":instance,
            "body_digest":sha256(value.encode()).hexdigest()}
    approved = adapter.approve_form(owner,key="fixture-submission",expires=int(policy.clock())+90,**form)
    if approved.get("status")!="approved":
        return False,None
    before = server.post_hits
    adapter.act(actor,profile=profile,lease=tab,action="fill",element="fixture-value",value=value)
    submit = {"permit":approved["permitId"],"element":"fixture-submit",
              "response_digest":sha256(b"fixture only").hexdigest(),**form}
    if not _denied(lambda: adapter.submit_form(actor,**(submit|{"body_digest":"0"*64})),
                   "FORM_PERMIT_UNAVAILABLE") or server.post_hits!=before:
        return False,None
    result = adapter.submit_form(actor,**submit)
    passed = (result=={"permitId":approved["permitId"],"status":"confirmed"} and server.post_hits==before+1 and
              _denied(lambda: adapter.submit_form(actor,**submit),"FORM_PERMIT_UNAVAILABLE") and
              server.post_hits==before+1)
    if not passed:
        return False,None
    with policy.store.read_snapshot() as db:
        proof = db.execute("SELECT run,profile,tab,status,outcome_digest FROM browser_form_permits WHERE id=?",
                           (approved["permitId"],)).fetchone()
        expected = (run,profile,tab.tab_id,"confirmed",submit["response_digest"])
        return True,(approved["permitId"],proof["outcome_digest"]) if proof is not None and tuple(proof)==expected else None


def _scheduled_fixture(path):
    runtime = LocalRuntime(path)
    owner = Principal("fixture-owner",frozenset({
        "bot.manage@bot/fixture-A","bot.manage@bot/fixture-B","bot.read@bot/fixture-A","bot.read@bot/fixture-B",
        "manage@trigger/browser-fixture","collect@trigger/browser-fixture","claim@trigger/browser-fixture",
        "dispatch@trigger/browser-fixture","wake@bot/fixture-A","bot.wake@bot/fixture-A",
    }))
    runtime.bots.create(owner,"fixture-A","Record a local approved form",budget=2)
    runtime.bots.create(owner,"fixture-B","Remain idle in the browser fixture",budget=1)
    due = runtime.automation.save_schedule(owner,"browser-fixture","fixture-A",Daily("UTC",9,0),
                                           now=1_700_000_000)[0].instant
    receipt, = runtime.tick(owner,"browser-fixture",now=due)["receipts"]
    run = receipt["runId"]
    if (receipt["status"]!="woken" or not run or runtime.tick(owner,"browser-fixture",now=due)["receipts"] or
            runtime.bots.history(owner,"fixture-A")["runs"]!=[{"run":run,"epoch":1,"wakeOrigin":"schedule"}] or
            runtime.bots.history(owner,"fixture-B")["runs"]):
        raise Rejected("BROWSER_BOT_SCOPE_UNCONFIRMED")
    return runtime,owner,run


def _independent_run(runtime):
    run = "fixture-B-run"
    owner = Principal("fixture-owner",frozenset({"CreateRun@run/"+run}))
    runtime.kernel.command(owner,run,"CreateRun",{"key":"browser-fixture","version":0,"generation":1,
                           "payload":{"lead":"fixture-B","supervisor":"fixture-review","objective":"Independent local Run"}})
    return run


def _isolated_worktree_children(root, runs, before, still_open):
    fixture = root / "worktree-fixture"
    fixture.mkdir()
    env = {key:value for key,value in os.environ.items() if not key.upper().startswith("GIT_")}
    repo = create_repo(fixture,env)
    base = _git(repo,env,"rev-parse","HEAD").decode("ascii").strip()
    box = Runbox(repo,root / "runbox",max_active=2)
    first, second = (box.allocate(run,base,reuse=False) for run in runs)
    script = ("from pathlib import Path; from os import environ; from sys import argv; "
              "p=Path(argv[1]); p.write_bytes(argv[2].encode('ascii')); "
              "(Path(environ['DREAMING_SLP_DATA_DIR'])/'marker').write_bytes(p.read_bytes()); "
              "print(p.read_text(encoding='ascii'))")
    # Both browser profiles stay open while each real isolated child edits
    # the same relative path. Re-observe both cookie and storage after each.
    if first == second or not before():
        return False
    for run, marker in zip(runs,("local-A","local-B"),strict=True):
        result = box.run_python(run,["-I","-c",script,SHARED,marker],timeout=20)
        if result.returncode != 0 or result.stdout.strip() != marker or not still_open():
            return False
    if ((repo/SHARED).read_bytes() != b"base\n" or
            _git(repo,env,"status","--porcelain") != b""):
        return False
    for run, work, marker in zip(runs,(first,second),(b"local-A",b"local-B"),strict=True):
        changes = box.changes(run)
        if (changes["base"] != base or changes["head"] != base or changes["committed"] or
                changes["pending"] != [{"path":SHARED,"index":" ","workingTree":"M"}] or
                (work/SHARED).read_bytes() != marker or
                (work.parent/"data"/"marker").read_bytes() != marker):
            return False
        (work/SHARED).write_bytes(b"base\n")
        if box.release_worktree(run)["status"] != "released":
            return False
    return still_open()


def _check_synthetic_partial_reopen(adapter, owners, profiles, runs, url):
    # Fixture bytes exercise the real durable store, not Chromium downloads.
    a, b = owners
    pa, pb = profiles
    scopes, ids = [], []
    payloads = (b"partial fixture", b"neighbor fixture")
    for actor, profile, run, payload in zip(owners,profiles,runs,payloads,strict=True):
        lease = adapter.open_tab(actor,profile=profile,run=run,url=url)
        scope = {"profile_lease":adapter._profiles[profile].lease,"tab_lease":lease}
        item = adapter.policy.begin_download(actor,**scope,url=url,filename="fixture.txt")
        if adapter.policy.append_download(actor,**scope,download_id=item,offset=0,data=payload)!=len(payload):
            return False
        scopes.append(scope)
        ids.append(item)
    old = adapter._profiles[pa]
    bound_pages = tuple(old.context.pages)
    if not bound_pages:
        return False
    adapter.close_profile(a,profile=pa)
    if pa in adapter._profiles or not all(page.is_closed() for page in bound_pages):
        return False
    closed = adapter.policy.download(a,profile=pa,download_id=ids[0])
    if (closed["state"]!="interrupted" or closed["size"]!=len(payloads[0]) or
            closed["digest"] is not None or "artifact" in closed or
            not _observe(adapter,b,pb,scopes[1]["tab_lease"],"B")):
        return False
    digest = sha256(payloads[1]).hexdigest()
    adapter.policy.finish_download(b,**scopes[1],download_id=ids[1],size=len(payloads[1]),digest=digest)
    neighbor = adapter.policy.download(b,profile=pb,download_id=ids[1])
    adapter.open_profile(a,profile=pa)
    new = adapter._profiles[pa].lease
    lease = adapter.open_tab(a,profile=pa,run=runs[0],url=url)
    stale = _denied(lambda: adapter.policy.finish_download(a,**scopes[0],download_id=ids[0],
                   size=len(payloads[0]),digest=sha256(payloads[0]).hexdigest()),"STALE_PROFILE_LEASE")
    return (neighbor.get("artifact")==ids[1] and neighbor["digest"]==digest and
            new.storage_root==old.lease.storage_root and new.generation>old.lease.generation and
            stale and adapter.policy.download(a,profile=pa,download_id=ids[0])==closed and
            _observe(adapter,a,pa,lease,"A") and _observe(adapter,b,pb,scopes[1]["tab_lease"],"B"))


def _record_browser_receipt(runtime,run,digest):
    scope = "bot/fixture-A"
    source = "form-fixture"
    curator = Principal("fixture-curator",frozenset({"memory.manage@"+scope,"memory.write@"+scope,"memory.read@"+scope,
                                                     "memory.source.manage@source/"+source,"memory.source.read@source/"+source}))
    runtime.memory.source(curator,source_id=source,scope=scope,reference="fixture-run:"+run,digest=digest)
    return runtime.memory.ingest(curator,scope=scope,kind="semantic",subject="local form",
                                 source_id=source,content="One confirmed loopback form receipt")["record_id"]


def _read_browser_receipt(path,record,run,digest):
    memory = LocalRuntime(path).memory
    target = "bot/fixture-A"
    a = Principal("fixture-A",frozenset({"memory.read@"+target,"memory.source.read@source/form-fixture"}))
    b = Principal("fixture-B",frozenset({"memory.read@bot/fixture-B","memory.source.read@source/form-fixture"}))
    found = memory.fetch(a,record_id=record,scopes=[target])
    return (found["record_id"]==record and found["source_ref"]=="fixture-run:"+run and
            found["source_digest"]==digest and _denied(
                lambda: memory.fetch(b,record_id=record,scopes=["bot/fixture-B"]),"NOT_FOUND"))


_FORM_MCP_FIXTURE = r'''
import json, sys
from pathlib import Path
name, counter = sys.argv[1:]
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    if method == "initialize":
        result = {"protocolVersion":request["params"]["protocolVersion"],"capabilities":{"tools":{}},
                  "serverInfo":{"name":"form-fixture","version":"1"}}
    elif method == "tools/list":
        result = {"tools":[{"name":"read","description":"Read a fixed fixture marker",
                            "inputSchema":{"type":"object","properties":{},"additionalProperties":False}}]}
    elif method == "tools/call":
        if request["params"] != {"name":"read","arguments":{}}:
            raise ValueError("fixture accepts only read")
        with Path(counter).open("a",encoding="ascii") as out:
            out.write(name+"\n")
        result = {"content":[{"type":"text","text":"fixture "+name}]}
    else:
        continue
    print(json.dumps({"jsonrpc":"2.0","id":request["id"],"result":result}),flush=True)
'''


def _scoped_form_mcp_read(runtime,run,root):
    scope = "run/"+run
    grant = lambda subject,*verbs: Principal(subject,frozenset("mcp."+v+"@"+scope for v in verbs))
    lead = grant("fixture-form-lead","manage")
    peer = grant("fixture-form-peer","discover","invoke")
    worker = grant("fixture-form-adapter","worker")
    counters = {name:root/(name+".mcp-fixture") for name in ("other","selected")}

    def connect(name):
        argv = [str(Path(sys.executable).resolve()),"-I","-B","-u","-c",_FORM_MCP_FIXTURE,name,str(counters[name])]
        return LocalMcp(name,argv,directory=root,read_tools=("read",),timeout=4)

    with connect("other") as other, connect("selected") as selected:
        ungranted, = runtime.mcp.refresh_local(lead,scope,other,expected_version="1")
        expected, = runtime.mcp.refresh_local(lead,scope,selected,expected_version="1")
        runtime.mcp.grant(lead,scope,peer.subject,expected,invoke=True)
        if ([row["ref"] for row in runtime.mcp.discover(peer,scope,"read")] != [expected] or
                not _denied(lambda: runtime.mcp.enqueue(peer,scope,ungranted,"wrong-form-tool",{}),"GRANT_DENIED")):
            return None
        pending = runtime.mcp.enqueue(peer,scope,expected,"form-read",{})
        call = pending["callId"]
        done = runtime.mcp.dispatch_local(peer,worker,scope,call,{},selected)
        output = runtime.mcp.result(peer,scope,call)["output"]
        if (done["status"]!="completed" or output!={"content":[{"type":"text","text":"fixture selected"}]} or
                runtime.mcp.dispatch_local(peer,worker,scope,call,{},selected)!=done):
            return None
        runtime.mcp.revoke(lead,scope,peer.subject,expected.server,expected.name)
        if not _denied(lambda: runtime.mcp.enqueue(peer,scope,expected,"after-form-tool-revoke",{}),"GRANT_DENIED"):
            return None
    if counters["other"].exists() or counters["selected"].read_text(encoding="ascii").splitlines()!=["selected"]:
        return None
    return call


_FORM_SKILL = "form-fixture-guide"
_FORM_SKILL_SCOPE = "browser-fixture"
_FORM_SKILL_FILES = {"SKILL.md":b"Verify one approved local form receipt in the scheduled Run."}


def _form_skill_actor(subject,*verbs,run=None):
    grants = {"skill."+verb+"@skills/"+_FORM_SKILL_SCOPE for verb in verbs}
    if run is not None:
        grants.add("skill.use@run/"+run)
    return Principal(subject,frozenset(grants))


def _pin_form_skill(runtime,run):
    manifest = {"id":_FORM_SKILL,"version":"1.0.0","source":"synthetic-form-fixture","entry":"SKILL.md",
                "resources":["SKILL.md"],"runtimes":["codex"],"requires":[],"dependencies":{},
                "trust":"reviewed-source","license":"MIT"}
    digest = package_digest(manifest,_FORM_SKILL_FILES)
    author = _form_skill_actor("fixture-skill-author","register","propose")
    reviewer = _form_skill_actor("fixture-skill-reviewer","inspect","review")
    registry = runtime.skills
    scope = _FORM_SKILL_SCOPE
    registry.register(author,scope,manifest,_FORM_SKILL_FILES,expected_digest=digest)
    suite = sha256(b"synthetic document check").hexdigest()
    proposal = registry.propose(author,scope,_FORM_SKILL,digest,suite_digest=suite,objective="Read a fixed fixture note")
    review = registry.inspect_proposal(reviewer,scope,proposal)
    registry.review(reviewer,scope,proposal,suite_digest=suite,candidate_digest=digest,
                    baseline_digest=review["parent"],result_digest=sha256(_FORM_SKILL_FILES["SKILL.md"]).hexdigest(),
                    passed=True)
    registry.promote(_form_skill_actor("fixture-skill-owner","promote"),scope,proposal)
    peer = _form_skill_actor("fixture-form-peer","pin","load",run=run)
    return registry.pin(peer,scope,run,_FORM_SKILL,runtime="codex").digest


def _form_skill_readback(runtime,run,digest):
    peer = _form_skill_actor("fixture-form-peer","load",run=run)
    scope = _FORM_SKILL_SCOPE
    try:
        with runtime.store.read_snapshot() as db:
            pins = runtime.skills.dispatch_bindings(peer,scope,run,(_FORM_SKILL,),runtime="codex",connection=db)
        return (pins==((_FORM_SKILL,digest),) and runtime.skills.load_resource(
            peer,scope,run,_FORM_SKILL,"SKILL.md")==_FORM_SKILL_FILES["SKILL.md"])
    except Rejected:
        return False


def _review_form_run(runtime,owner,run,permit,digest,*,tool_call=None,skill_digest=None):
    """Bind a confirmed fixture permit to review and to the exact scheduled Run."""
    expected = {"run":run,"epoch":1,"wakeOrigin":"schedule"}
    if runtime.bots.history(owner,"fixture-A")["runs"] != [expected]:
        return False
    with runtime.store.read_snapshot() as db:
        form = db.execute("SELECT run,status,outcome_digest FROM browser_form_permits WHERE id=?", (permit,)).fetchone()
        if form is None or tuple(form)!=(run,"confirmed",digest):
            return False
        if tool_call is not None:
            call = db.execute("SELECT scope,actor,server,name,effect,status FROM mcp_calls WHERE id=?",
                              (tool_call,)).fetchone()
            if call is None or tuple(call)!=("run/"+run,"fixture-form-peer","selected","read","read","completed"):
                return False
    evidence = [permit] if tool_call is None else [permit,tool_call]
    if skill_digest is not None:
        if not _form_skill_readback(runtime,run,skill_digest):
            return False
        evidence.append(skill_digest)

    scope = "run/"+run
    lead,supervisor = "lead-"+run,"supervisor-"+run
    peer,verifier = "fixture-form-peer","fixture-form-reviewer"
    reader = Principal(owner.subject,owner.grants | {"read@"+scope,"bot.record@bot/fixture-A"})
    sequence = runtime.store.snapshot(reader,scope)["sequence"]
    if sequence != 1:
        return False

    def issue(subject, action, **payload):
        nonlocal sequence
        reply = runtime.kernel.command(Principal(subject,frozenset({action+"@"+scope})),run,action,
            {"version":sequence,"generation":1,"key":"form-proof-"+action,"payload":payload})
        sequence = reply["sequence"]

    task = {"taskId":"form-proof"}
    issue(lead,"AddTask",**task,criteria=["form"],contract={"goal":"review confirmed fixture form",
          "scope":"local fixture","output":"receipt"})
    issue(lead,"Assign",**task,peer=peer,reviewer=verifier,worktree="fixture-form-tree")
    # A synthetic binding exercises the review reducer, not a provider session.
    issue("fixture-form-adapter","ConfirmNativeBinding",**task,peer=peer,worktree="fixture-form-tree",
          provider="codex",thread="fixture-form-thread",attempt=1)
    issue(peer,"Handback",**task,attempt=1,digest=digest,evidence=evidence)
    issue(verifier,"Review",**task,attempt=1,digest=digest,checks={"form":True})
    issue(lead,"AcceptTask",**task,attempt=1,digest=digest)
    candidate = runtime.kernel._accepted_digest(runtime.store.snapshot(reader,scope)["state"])
    issue(supervisor,"VerifyRun",candidate=candidate,checks={"integration":True},evidence=evidence)
    issue(lead,"CompleteRun",candidate=candidate)
    runtime.bots.record_result(reader,"fixture-A",run,evidence)
    reopened = Store(runtime.store.path)
    observed = runtime.bots.run_overview(reopened,owner,"fixture-A",run)
    return (observed["phase"],observed["acceptedTaskCount"],observed["evidenceRecorded"]) == ("COMPLETED",1,True)


def _check_second_wake(path,owner,scheduled_run,skill):
    """A signed in-process fixture delivery creates one separate, unpinned Run."""
    trigger,bot = "browser-fixture-hook","fixture-A"
    actor = Principal(owner.subject,owner.grants | {
        f"{action}@trigger/{trigger}" for action in ("manage","ingress","claim","dispatch")})
    secret = token_bytes(32)
    ref = "browser-fixture-local"
    now = 1_700_120_000

    def reopen():
        return LocalRuntime(path,resolve_webhook_secret=lambda key: secret if key==ref else None)

    runtime = reopen()
    prior = runtime.bots.run_overview(runtime.store,owner,bot,scheduled_run)
    if prior["phase"]!="COMPLETED" or not prior["evidenceRecorded"]:
        return False
    runtime.automation.save_webhook(actor,trigger,bot,"fixture.reviewed",ref,now=now)
    target = OwnedTarget(actor.subject,bot,"webhook",1)
    body = b'{"id":"fixed-fixture-event","type":"fixture.reviewed","version":1}'
    signed = f"dreaming-slp-webhook-v1\n{trigger}\n{now}\n".encode("ascii")+body
    signature = "v1="+hmac.new(secret,signed,sha256).hexdigest()

    def receive(app, observed):
        return app.automation.receive_webhook(actor,trigger,body,signed_at=now,signature=signature,
                                              now=observed,expected_target=target)

    accepted = receive(runtime,now)
    if accepted["status"]!="pending" or accepted["runId"] is not None:
        return False
    worker = reopen()
    receipts = worker.drain_webhook(actor,trigger,bot,now=now,expected_target=target)
    if len(receipts)!=1:
        return False
    receipt = receipts[0]
    new = receipt["runId"]
    if receipt["status"]!="woken" or not new or new==scheduled_run or receipt["wakeId"]!=accepted["wakeId"]:
        return False
    final = reopen()
    history = final.bots.history(owner,bot,panel_summary=True)
    return (receive(final,now+1)==receipt and not final.drain_webhook(
                actor,trigger,bot,now=now+1,expected_target=target) and
            final.bots.run_overview(final.store,owner,bot,scheduled_run)==prior and
            (history["runCount"],history["consumed"])==(2,2) and
            {r["run"]:(r["wakeOrigin"],r["phase"]) for r in history["runs"]}==
                {scheduled_run:("schedule","COMPLETED"),new:("webhook","OPEN")} and
            not final.bots.history(owner,"fixture-B")["runs"] and
            not _form_skill_readback(final,new,skill))


_LAUNCH_POSITIONS = frozenset({"INITIAL_FIRST","INITIAL_SECOND","REOPEN_FIRST","REOPEN_SECOND"})


class _FixtureLaunchFailure(BrowserLaunchFailure):
    def __init__(self, phase, position, category="UNKNOWN"):
        super().__init__(phase,category)
        self.position = position if position in _LAUNCH_POSITIONS else "UNKNOWN"


def _diagnose_fixture_launch(failure):
    return {
        "launchPhase":failure.phase if failure.phase in BROWSER_LAUNCH_PHASES else "UNKNOWN",
        "launchCategory":failure.category if failure.category in BROWSER_LAUNCH_CATEGORIES else "UNKNOWN",
        "launchPosition":failure.position if failure.position in _LAUNCH_POSITIONS else "UNKNOWN",
    }


def _prepare_browser_dependency_fixture(runtime):
    """Transition the same disposable registry used by the component test.

    This attests only synthetic descriptors. It grants no runtime capabilities
    and never treats registry readback as a live backend probe.
    """
    browser, runbox = "slp-browser", "slp-runbox"
    owner = Principal("dependency-fixture", frozenset(
        f"plugin.{capability}@plugin/{plugin}" for plugin in (browser, runbox)
        for capability in ("manage", "attest", "read")))
    registry = runtime.plugins
    with runtime.store.read_snapshot() as db:
        instance = Store.instance(db)

    def ready_state():
        with runtime.store.read_snapshot() as db:
            if Store.instance(db) != instance:
                raise Rejected("BROWSER_DEPENDENCY_COMPONENT_UNCONFIRMED")
            return registry.readiness(owner, browser, connection=db)

    def stage(plugin, dependencies):
        doc = {"id": plugin, "api": 1, "version": "1.0.0", "schema": 1, "owns": [plugin],
               "commands": [], "grants": [], "depends": dependencies}
        digest = sha256(canonical(doc).encode()).hexdigest()
        registry.prepare(owner, doc, digest)
        return digest

    def enable(plugin, digest):
        registry.activate(owner, plugin, digest, epoch=0, proven_digest=digest)

    blocked = {"epoch": 0, "active": None, "backend": "NOT_PROBED",
               "candidate": {"registry": "DEPENDENCIES_UNAVAILABLE", "blockedDependencies": [runbox]}}
    ready = {"epoch": 1, "candidate": None, "backend": "NOT_PROBED",
             "active": {"registry": "DEPENDENCIES_READY", "blockedDependencies": []}}
    candidate = stage(browser, [runbox])
    if not _denied(lambda: enable(browser, candidate), "DEPENDENCY_UNAVAILABLE") or ready_state() != blocked:
        raise Rejected("BROWSER_DEPENDENCY_COMPONENT_UNCONFIRMED")
    enable(runbox, stage(runbox, []))
    enable(browser, candidate)

    def assert_ready():
        if ready_state() != ready or registry.status(owner, browser).get("active") != candidate:
            raise Rejected("BROWSER_DEPENDENCY_COMPONENT_UNCONFIRMED")

    assert_ready()
    return assert_ready


def exercise(config, root, url, flags, *, routes, server, other, adapter_type=LoopbackFormBrowser):
    path = root / "fixture.sqlite"
    runtime,bot_owner,run = _scheduled_fixture(path)
    skill_digest = _pin_form_skill(runtime,run)
    flags["scheduledBotPinnedFormSkill"] = _form_skill_readback(runtime,run,skill_digest)
    if not flags["scheduledBotPinnedFormSkill"]:
        raise Rejected("BROWSER_BOT_SCOPE_UNCONFIRMED")
    tool_call = _scoped_form_mcp_read(runtime,run,root)
    flags["scheduledBotScopedMcpRead"] = tool_call is not None
    if not flags["scheduledBotScopedMcpRead"]:
        raise Rejected("BROWSER_BOT_SCOPE_UNCONFIRMED")
    runs = (run,_independent_run(runtime))
    dependency_ready = _prepare_browser_dependency_fixture(runtime)
    flags["dependencyBlockedBeforeLaunch"] = True
    policy = Browser(runtime.store, root / "browser")
    receipt_record = receipt_digest = receipt_permit = None
    maker = Principal("fixture-owner", frozenset({"browser.create@host/fixture"}))
    profiles = [policy.create_profile(maker, host="fixture", allowed_origins=[origin(url)])
                for _ in range(2)]
    owners = [Principal("fixture-" + mark, frozenset(
        {"browser.host@host/fixture"} | {f"browser.{action}@profile/{profile}"
                                       for action in ("open", "route", "input", "form.dispatch", "download", "read")}))
              for mark, profile in zip(("A","B"), profiles, strict=True)]
    flags["distinctProfiles"] = len(set(profiles)) == 2

    def opening(stack, adapter, stage):
        for actor, profile, ordinal in zip(owners, profiles, ("FIRST","SECOND"), strict=True):
            try:
                adapter.open_profile(actor, profile=profile)
            except BrowserLaunchFailure as exc:
                raise _FixtureLaunchFailure(exc.phase,stage+"_"+ordinal,exc.category) from None
            stack.callback(close_if_open,adapter,actor,profile)

    def close_if_open(adapter,actor,profile):
        if profile in adapter._profiles:
            adapter.close_profile(actor,profile=profile)

    def tabs(adapter):
        return [adapter.open_tab(actor, profile=profile, run=key, url=url)
                for actor, profile, key in zip(owners,profiles,runs,strict=True)]

    def all_observe(adapter, leases, expected):
        return all(_observe(adapter, actor, profile, lease, mark)
                   for actor, profile, lease, mark in zip(owners,profiles,leases,expected,strict=True))

    adapter = adapter_type(policy, config)
    with ExitStack() as close:
        dependency_ready()
        opening(close, adapter,"INITIAL")
        first = tabs(adapter)
        flags["freshProfilesEmpty"] = all_observe(adapter, first, ("unset","unset"))
        dependency_ready()
        flags["browserReadAfterDependencyReady"] = flags["freshProfilesEmpty"]
        for actor, profile, lease, mark in zip(owners,profiles,first,("a","b"),strict=True):
            adapter.act(actor, profile=profile, lease=lease, action="click", element=f"arm-{mark}")
        try:
            adapter.act(owners[0], profile=profiles[1], lease=first[1], action="read_text")
        except Rejected as exc:
            flags["crossProfileDenied"] = str(exc) == "SCOPE_DENIED"
        flags["newTabsIsolated"] = all_observe(adapter, tabs(adapter), ("A","B"))
        observed = lambda: all_observe(adapter,first,("A","B"))
        try:
            flags["openBrowserProfilesWithIsolatedRunboxChildren"] = _isolated_worktree_children(root,runs,observed,observed)
        except RunboxError:
            raise Rejected("BROWSER_RUNBOX_SCOPE_UNCONFIRMED") from None
        flags["crossProcessProfileBusy"] = (
            _contender_is_denied(root,config,owners[0],profiles[0]) and all_observe(adapter,first,("A","B"))
        )

    # Reopen via a new driver and fresh Store object, with the same leased
    # directories and fixture origin. Ordinary Chromium localStorage alone
    # cannot stand in for checking the persistent cookie too.
    reopened = adapter_type(Browser(Store(root / "fixture.sqlite"),root / "browser"), config)
    with ExitStack() as close:
        opening(close, reopened,"REOPEN")
        leases = tabs(reopened)
        flags["persistenceAfterReopen"] = all_observe(reopened, leases, ("A","B"))
        flags["unapprovedFormPostBlockedBeforeTarget"] = _check_form_policy(
            reopened,owners[0],profiles[0],leases[0],server) and _observe(
                reopened,owners[1],profiles[1],leases[1],"B")
        sent, form_receipt = _check_approved_form(reopened,owners[0],profiles[0],leases[0],server,run)
        flags["approvedLoopbackFormSentOnce"] = sent and _observe(reopened,owners[1],profiles[1],leases[1],"B")
        flags["scheduledBotFormReceiptBoundToRun"] = form_receipt is not None and not runtime.bots.history(
            bot_owner,"fixture-B")["runs"]
        if flags["scheduledBotFormReceiptBoundToRun"]:
            receipt_permit,receipt_digest = form_receipt
            receipt_record = _record_browser_receipt(runtime,run,receipt_digest)
        _check_takeover(reopened,owners[0],profiles[0],leases[0],flags,run)
        _check_popup_and_attachment(reopened,owners[0],profiles[0],
                                    reopened.open_tab(owners[0],profile=profiles[0],run=run,url=url),
                                    url,server,other,flags)
        _check_redirect(reopened,owners[0],profiles[0],origin(url),routes,other,flags)
        flags["chromeProfileCloseFencesSyntheticPartial"] = _check_synthetic_partial_reopen(
            reopened,owners,profiles,runs,url)
    flags["browserReceiptRecalledByExactBot"] = bool(receipt_record) and _read_browser_receipt(
        path,receipt_record,run,receipt_digest)
    if flags["browserReceiptRecalledByExactBot"]:
        flags["scheduledBotReviewedFormReceipt"] = _review_form_run(
            LocalRuntime(path),bot_owner,run,receipt_permit,receipt_digest,
            tool_call=tool_call,skill_digest=skill_digest)
    if flags["scheduledBotReviewedFormReceipt"]:
        flags["independentFixtureWebhookWokeOnce"] = _check_second_wake(path,bot_owner,run,skill_digest)
    if not all(flags.values()):
        raise Rejected("PROFILE_ISOLATION_UNVERIFIED")


def probe(executable, expected_sha):
    flags = dict.fromkeys(_FLAGS,False)
    receipt = {"mode":"LOCAL_BROWSER_COMPONENT", "installedAcceptance":"NOT_RUN",
               "flags":flags, "chromiumSandboxRequested":True}
    try:
        path = Path(executable)
        if (not isinstance(expected_sha,str) or not _NONCE.fullmatch(expected_sha) or
                not path.is_absolute() or not path.is_file() or path != path.resolve()):
            raise Rejected("BROWSER_BINARY_UNVERIFIED")
        with path.open("rb") as binary:
            if file_digest(binary,"sha256").hexdigest() != expected_sha:
                raise Rejected("BROWSER_BINARY_UNVERIFIED")
        receipt["playwright"] = version("playwright")
        with TemporaryDirectory(prefix="dslp-browser-probe-") as directory, create_server() as server, create_server() as other:
            routes = prepare_policy_routes(server,other)
            with _serving(server), _serving(other):
                exercise(HostConfig("fixture",path,timeout_ms=12_000), Path(directory).resolve(),
                         f"http://127.0.0.1:{server.server_port}{server.fixture_route}",flags,routes=routes,server=server,other=other)
    except PackageNotFoundError:
        return {**receipt,"status":"BLOCKED","reason":"PLAYWRIGHT_NOT_INSTALLED"}
    except _FixtureLaunchFailure as exc:
        return {**receipt,"status":"BLOCKED","reason":"SANDBOXED_BROWSER_LAUNCH_FAILED",
                **_diagnose_fixture_launch(exc)}
    except Rejected as exc:
        code = str(exc)
        allowed = _FAILURES | {"BROWSER_BINARY_UNVERIFIED"}
        return {**receipt,"status":"BLOCKED","reason":code if code in allowed else "BROWSER_PROBE_UNCONFIRMED"}
    except OSError:
        return {**receipt,"status":"BLOCKED","reason":"LOCAL_FIXTURE_UNAVAILABLE"}
    except Exception:
        # Never publish driver or database exception strings with local paths.
        return {**receipt,"status":"BLOCKED","reason":"BROWSER_PROBE_UNCONFIRMED"}
    return {**receipt,"status":"PASS"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-executable", required=True, type=Path)
    parser.add_argument("--expected-browser-sha", required=True)
    args = parser.parse_args()
    receipt = probe(args.browser_executable,args.expected_browser_sha)
    print(json.dumps(receipt,sort_keys=True))
    return 0 if receipt["status"] == "PASS" else 3


if __name__ == "__main__":
    raise SystemExit(main())
