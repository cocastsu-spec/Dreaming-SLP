"""Confirm installed retention against one disposable two-Run Git fixture."""
from functools import partial
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess
import time

from dreaming_slp.bridge import dispatch
from dreaming_slp.file_identity import checked_sqlite_files
from dreaming_slp.runbox import Runbox, RunboxError
from dreaming_slp.store import Principal, Rejected, Store
from dreaming_slp.worktree_changes import capture_task_snapshot
from .check_panel_task_proof import UUID
from .probe_orca_desktop_panel import _panel_result
from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_folder_file_view import selected
from .probe_orca_folder_task import runs_at
from .probe_orca_owned_window import restore_fixture_window
from .probe_orca_worktree_changes import SHARED, TASK, _commit, _git

PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_SCOPED_WORKTREE_RETENTION_AND_RECOVERY"
RESTORED = "retention-restored"
HANDLES = ("retention-a","retention-b")
FILE = "tệp giữ lại RETENTIONONLY.md"
CONTENT = b"synthetic retained work\n"
RETIRED = "tệp đã xóa trong bản thử.md"
MODIFIED = b"synthetic tracked revision\n"
ARTIFACT = "chưa xuất.bin"
ARTIFACTS = (b"synthetic pending artifact A",b"synthetic pending artifact B")
DIRTY = {"status":"retained","reason":"worktree_files_present"}
CLEAN = {"status":"present","reason":"no_checkout_changes_observed"}
RELEASED = {"status":"released","reason":"data_preserved_by_policy"}


def seed_recovery_base(repo, env):
    with (repo/RETIRED).open("xb") as handle:
        handle.write(b"synthetic tracked base for deletion\n")
    _commit(repo,env)


def seed_dirty_checkout(path):
    (path/SHARED).write_bytes(MODIFIED)
    (path/RETIRED).unlink()
    with (path/FILE).open("xb") as handle:
        handle.write(CONTENT)


def recovery_changes_match(path):
    retired = path/RETIRED
    return (not retired.exists() and not retired.is_symlink()
            and (path/SHARED).read_bytes()==MODIFIED and (path/FILE).read_bytes()==CONTENT)


def prove_checkout_recovery(store, box, run, neighbor, *, previous, stopped, env):
    """Private host-side replay from the exact stopped Run, not a GUI export."""
    location = box.root/RESTORED
    if location.exists() or location.is_symlink():
        return "RECOVERY_DESTINATION_NOT_FRESH"

    def capture(actor, selected):
        selection = {k:selected[k] for k in ("sequence","generation","storeInstance")}
        return capture_task_snapshot(store,actor,run,TASK,box,selection={**selection,"attempt":1})

    owner = Principal("human",frozenset({"WorktreeSnapshot@run/"+run}))
    foreign = Principal("human",frozenset({"WorktreeSnapshot@run/"+neighbor}))
    for actor, selected, reason in ((foreign,stopped,"SCOPE_DENIED"),(owner,previous,"STALE_WORKTREE_READ")):
        try:
            capture(actor,selected)
        except Rejected as error:
            if str(error) != reason:
                return "RECOVERY_NEGATIVE_SCOPE_UNCONFIRMED"
        else:
            return "RECOVERY_NEGATIVE_SCOPE_UNCONFIRMED"

    manifest = capture(owner,stopped)
    entries = manifest.get("entries",())
    indexed = {item["path"]:item for item in entries}
    if (len(entries)!=3 or set(indexed)!={FILE,SHARED,RETIRED}
            or indexed[FILE].get("sha256")!=sha256(CONTENT).hexdigest()
            or indexed[SHARED].get("sha256")!=sha256(MODIFIED).hexdigest()
            or indexed[RETIRED]!={"path":RETIRED,"deleted":True}):
        return "RECOVERY_SOURCE_SCOPE_UNCONFIRMED"
    target = box.restore(RESTORED,manifest)
    if (target != location/"work" or target.resolve(strict=True)!=target or
            _git(target,env,"rev-parse","HEAD").decode("ascii").strip() != manifest["base"] or
            box.snapshot(RESTORED) != manifest or not recovery_changes_match(target)
            or list((location/"data").iterdir())):
        return "RECOVERY_FRESH_CHECKOUT_UNCONFIRMED"
    with store.read_snapshot() as db:
        if db.execute("SELECT 1 FROM kernel_worktree_refs WHERE worktree=?",(RESTORED,)).fetchone():
            return "RECOVERY_UNEXPECTED_TASK_BINDING"
    return None


def exercise(store, box, runs, env, *, ui):
    a,b = runs
    left,right = (box.root/key/"work" for key in HANDLES)
    pending = left/FILE
    artifacts = tuple(box.root/key/"data"/ARTIFACT for key in HANDLES)

    def artifact_hashes_match():
        for path, expected in zip(artifacts,ARTIFACTS):
            if path.resolve(strict=True)!=path or not path.is_file():
                return False
            with path.open("rb") as file:
                raw = file.read(len(expected)+1)
            if sha256(raw).digest()!=sha256(expected).digest():
                return False
        return True

    if not artifact_hashes_match():
        return "RETENTION_ARTIFACT_BASELINE_UNCONFIRMED"
    if a==b or pending.resolve(strict=True)!=pending or not recovery_changes_match(left):
        return "RETENTION_FIXTURE_UNCONFIRMED"

    def call(run, operation, grant, body):
        stream = "run/"+run
        actor = Principal("human",frozenset({grant+"@"+stream}))
        return dispatch(store,actor,{"schemaVersion":1,"stream":stream,"operation":operation,
                                    "body":body},runbox_host=box)

    def snapshot(run):
        return call(run,"OwnerSnapshot","read",{"stopPreflight":True})

    def verify(run, snap, expected):
        body = {k:snap[k] for k in ("sequence","generation","storeInstance")}
        body.update(taskId=TASK,attempt=1)
        return call(run,"WorktreeRetention","WorktreeRetention",body)=={**body,"run":run,**expected}

    def observe(run, stage):
        issue = ui(run,b if run==a else a,stage)
        return "RETENTION_"+stage.upper()+"_"+issue if issue else None

    def registered():
        return _git(box.repo,env,"worktree","list","--porcelain","-z").split(b"\x00\x00")

    def status(path):
        return _git(path,env,"status","--porcelain","-z")

    sa,sb = snapshot(a),snapshot(b)
    for run, snap, ref in ((a,sa,HANDLES[0]),(b,sb,HANDLES[1])):
        state = snap["state"]
        if (snap["sequence"]!=3 or snap["generation"]!=1 or state["stopped"] or state["completed"]
                or set(state["tasks"])!={TASK} or state["tasks"][TASK]["worktree"]!=ref):
            return "RETENTION_BASELINE_ASSIGNMENT_UNCONFIRMED"
    before,a_status = registered(),status(left)
    base = _git(box.repo,env,"rev-parse","HEAD")
    if status(box.repo) or not a_status or status(right) or not verify(a,sa,DIRTY) or not verify(b,sb,CLEAN):
        return "RETENTION_GIT_BASELINE_UNCONFIRMED"
    for run, stage in ((b,"select"),(b,"clean"),(a,"select"),(a,"dirty")):
        if issue := observe(run,stage):
            return issue
    if snapshot(a)!=sa or snapshot(b)!=sb or registered()!=before:
        return "RETENTION_READ_MUTATED"

    if issue := observe(a,"stop"):
        return issue
    stopped = snapshot(a)
    if (stopped["storeInstance"]!=sa["storeInstance"] or stopped["sequence"]!=4
            or stopped["generation"]!=2 or stopped["state"]["stopped"] is not True
            or stopped["state"]["stopReceipt"].get("proof")!="NO_NATIVE_LAUNCH"
            or snapshot(b)!=sb or not verify(a,stopped,DIRTY)):
        return "RETENTION_STOP_UNCONFIRMED"
    with store.read_snapshot() as db:
        effects = [tuple(row) for row in db.execute("SELECT stream,state FROM effects ORDER BY stream")]
    if effects != sorted((("run/"+a,"fenced"),("run/"+b,"pending"))):
        return "RETENTION_STOP_SCOPE_UNCONFIRMED"
    for run, stage in ((a,"dirty"),(b,"select")):
        if issue := observe(run,stage):
            return issue
    if registered()!=before or status(right) or snapshot(b)!=sb or not verify(b,sb,CLEAN):
        return "RETENTION_RELEASE_INPUT_UNCONFIRMED"

    if box.release_worktree(HANDLES[1])["status"]!="released" or right.exists() or right.is_symlink():
        return "RETENTION_RELEASE_UNCONFIRMED"
    after = registered()
    if len(before)!=len(after)+1 or len(set(before)-set(after))!=1 or set(after)-set(before):
        return "RETENTION_RELEASE_GIT_SCOPE_UNCONFIRMED"
    for run, stage in ((b,"released"),(a,"select"),(a,"dirty")):
        if issue := observe(run,stage):
            return issue
    if (snapshot(a)!=stopped or snapshot(b)!=sb or not recovery_changes_match(left)
            or status(left)!=a_status or registered()!=after or not verify(b,sb,RELEASED)):
        return "RETENTION_FINAL_STATE_UNCONFIRMED"
    if not artifact_hashes_match():
        return "RETENTION_ARTIFACT_CHANGED"
    if issue := prove_checkout_recovery(store,box,a,b,previous=sa,stopped=stopped,env=env):
        return issue
    if (snapshot(a)!=stopped or snapshot(b)!=sb or not recovery_changes_match(left) or
            status(left)!=a_status or status(box.repo) or _git(box.repo,env,"rev-parse","HEAD")!=base or
            not artifact_hashes_match()):
        return "RECOVERY_ORIGINAL_CHANGED"
    return PASS


def observe_accessibility(env, pid, handle, run, neighbor, stage, *, identity):
    system = Path(env.get("SystemRoot",""))
    powershell = system/"System32/WindowsPowerShell/v1.0/powershell.exe"
    if (type(pid) is not int or pid < 1 or type(handle) is not int or handle < 1
            or any(not isinstance(x,str) or not UUID.fullmatch(x) for x in (run,neighbor))
            or run == neighbor or stage not in ("select","clean","dirty","stop","released")
            or not system.is_absolute() or not powershell.is_file() or not identity()):
        return "UIA_SCOPE_UNCONFIRMED"
    try:
        reply = subprocess.run([powershell,"-NoLogo","-NoProfile","-NonInteractive","-File",
            Path(__file__).with_name("probe_orca_retention_accessibility.ps1").resolve(),
            str(handle),str(pid),run,neighbor,stage],env=env,stdin=subprocess.DEVNULL,
            capture_output=True,timeout=30,check=False)
    except subprocess.TimeoutExpired as error:
        if stage=="select":
            prefix = b"RETENTION_SELECT_"
            phases = {prefix+x for x in (b"ASSEMBLY_LOADING",b"ROOT_ATTACHING",b"SELECTION_READING",
                      b"TARGET_READING",b"SWITCH_ATTEMPTED",b"SWITCH_VERIFYING",b"RESTORED_VERIFYING")}
            stderr = error.stderr if isinstance(error.stderr,bytes) else b""
            for line in reversed(stderr[-4096:].splitlines()):
                if line in phases:
                    return "UIA_TIMEOUT_"+line[len(prefix):].decode("ascii")
        return "UIA_TIMEOUT"
    if not identity():
        return "UIA_DESKTOP_CHANGED"
    if reply.returncode == 0 and reply.stdout.strip() == b"WORKTREE_RETENTION_UIA_MATCHED":
        return None
    return {3:"UIA_WINDOW_UNCONFIRMED",4:"UIA_SELECTION_UNCONFIRMED",5:"UIA_BUTTON_UNCONFIRMED",
            6:"UIA_STOP_DRAFT_UNCONFIRMED",7:"UIA_STOP_UNCONFIRMED",8:"UIA_REASON_UNCONFIRMED",
            9:"UIA_RESTORED_SELECTION_UNCONFIRMED",10:"UIA_SWITCH_UNCONFIRMED"}.get(
                reply.returncode,"UIA_UNCONFIRMED")


def inspect_installed(cli,env,temp,*,pid,handoff,identity,prepare,capture):
    try:
        profile = temp/"primary"/"profile"
        data = profile/"dreaming-slp-runtime-v1"
        repo, root, runs, seeded = (handoff[k] for k in ("repo","root","runs","seeded"))
        expected_root = data/("runbox-"+sha256(str(repo).lower().encode("utf-8")).hexdigest())
        if (env.get("ORCA_USER_DATA_PATH")!=str(profile) or profile.resolve(strict=True)!=profile
                or repo!=temp/"Kho Git thử"/"repo" or repo.resolve(strict=True)!=repo
                or root!=expected_root or root.resolve(strict=True)!=root
                or not isinstance(runs,list) or len(runs)!=2 or len(set(runs))!=2
                or sorted(runs_at(profile,cap=3))!=sorted(runs)
                or not selected(profile,runs,seeded,1) or not identity()):
            return "RETENTION_PROFILE_UNCONFIRMED"
        store = Store(checked_sqlite_files(data/"dreaming-slp.sqlite"),initialize=False)
        warmup = temp/"private-retention-warmup.png"
        # The same action-free preparation used by installed File Changes.
        # It does not select a Run or issue a Stop.
        if prepare() is not True or not _panel_result(capture(warmup,None),warmup) or not identity():
            return "RETENTION_PANEL_NOT_READY"
        opened = _ok(_rpc(cli,env,"plugin","open",KEY,"--panel","slp-control"))
        if (opened.get("pluginKey"),opened.get("kind"),opened.get("panelId"))!=(KEY,"panel","slp-control"):
            return "RETENTION_PANEL_OPEN_UNCONFIRMED"
        handle = restore_fixture_window(pid)
        if not handle or not identity():
            return "RETENTION_WINDOW_UNCONFIRMED"
        native = partial(observe_accessibility,env,pid,handle,identity=identity)

        def observe(run,neighbor,stage):
            target = runs.index(run)
            if stage!="select" and not selected(profile,runs,seeded,target):
                return "PROFILE_SELECTION_UNCONFIRMED"
            if issue := native(run,neighbor,stage):
                return issue
            cutoff = time.monotonic()+3
            while time.monotonic()<cutoff and identity():
                if selected(profile,runs,seeded,target):
                    return None
                time.sleep(.1)
            return "PROFILE_SELECTION_READBACK_UNCONFIRMED"

        return exercise(store,Runbox(repo,root),runs,env,ui=observe)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,RunboxError,Rejected,sqlite3.Error,subprocess.SubprocessError):
        return "RETENTION_FIXTURE_FAILED"
