"""Exercise private File Changes for two synthetic Runs through real Orca IPC."""
from hashlib import sha256
import os
import subprocess

from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox, RunboxError
from dreaming_slp.store import Principal, Rejected, Store

from .probe_orca_run_snapshot import _owner_snapshot, _result, _RUN, worker_denied

ACTION = "dreaming.worktreeChanges"
TASK = "same-task"
SHARED = "tệp chung.md"
MARKERS = ("dấu A.md", "dấu B.md")
PASS = "LOCAL_TEST_ISOLATED_FILE_CHANGES_OBSERVED"


def _git(repo, env, *args):
    return subprocess.run(["git", "--no-replace-objects", "-C", str(repo), *args],
                          env=env, capture_output=True, check=True, timeout=12).stdout


def _commit(repo, env):
    _git(repo, env, "add", "--", ".")
    _git(repo, env, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Fixture")


def create_repo(temp, env):
    repo, hooks = temp/"repo", temp/"hooks"
    repo.mkdir()
    hooks.mkdir()
    _git(repo, env, "init", "--template=", "--quiet")
    _git(repo, env, "config", "--local", "core.hooksPath", str(hooks))
    _git(repo, env, "config", "--local", "core.autocrlf", "false")
    (repo/SHARED).write_bytes(b"base\n")
    _commit(repo, env)
    return repo


def _task(kernel, run, worktree):
    contract = {"goal":"Fixture","scope":"Synthetic only","output":"Read paths"}
    for version, operation, payload in (
        (1, "AddTask", {"taskId":TASK,"criteria":["Read paths"],"contract":contract}),
        (2, "Assign", {"taskId":TASK,"peer":"peer-"+run,"reviewer":"review-"+run,"worktree":worktree}),
    ):
        actor = Principal("lead-"+run, frozenset({operation+"@run/"+run}))
        kernel.command(actor,run,operation,{"version":version,"generation":1,"key":str(version),"payload":payload})


def inspect_file_changes(call, directory, temp, env, repo, *, python=None):
    data = temp/"primary"/"profile"/"dreaming-slp-runtime-v1"
    repo_key = str(repo).lower() if os.name=="nt" else str(repo)
    root = data/("runbox-"+sha256(repo_key.encode("utf-8")).hexdigest())
    try:
        if not root.is_dir() or root.resolve(strict=True) != root:
            return "FILE_CHANGES_RUNBOX_UNCONFIRMED"
    except OSError:
        return "FILE_CHANGES_RUNBOX_UNCONFIRMED"
    return exercise_file_changes(call,directory,data,root,env,repo,python=python)


def exercise_file_changes(call, directory, data, root, env, repo, *, python=None):
    phase = "BASE"
    try:
        base = _git(repo,env,"rev-parse","HEAD").decode().strip()
        if _git(repo,env,"status","--porcelain"):
            return "FILE_CHANGES_BASE_NOT_CLEAN"
        runbox = Runbox(repo,root)
        payloads, paths = [], []
        for index in range(2):
            run = _result(call("dreaming.create",{"objective":"Synthetic file isolation"}),"dreaming.create")
            if (not isinstance(run,str) or not _RUN.fullmatch(run) or
                    any(payload["run"] == run for payload in payloads) or
                    _result(call("dreaming.ackCreate",{"run":run}),"dreaming.ackCreate") is not True):
                return "FILE_CHANGES_RUN_CREATE_UNCONFIRMED"
            phase = "ALLOCATION"
            worktree = "proof-"+str(index)
            path = runbox.allocate(worktree,base)
            (path/SHARED).write_bytes(f"fixture-{index}\n".encode())
            (path/MARKERS[index]).write_bytes(b"fixture\n")
            phase = "TASK_SETUP"
            _task(Kernel(Store(data/"dreaming-slp.sqlite",initialize=False)),run,worktree)
            phase = "SNAPSHOT"
            snap = _owner_snapshot(directory,data,env,run,python=python)
            payloads.append({"run":run,"taskId":TASK,"attempt":1,
                             **{key:snap[key] for key in ("storeInstance","sequence","generation")}})
            paths.append(path)
        one, two = payloads
        pending = lambda filename,index,tree: {"path":filename,"index":index,"workingTree":tree}
        expected = [{**payload,"committed":[],
                     "pending":sorted([pending(SHARED," ","M"),pending(marker,"?","?")],key=lambda row:row["path"])}
                    for payload,marker in zip(payloads,MARKERS)]
        def read(payload):
            dto = _result(call(ACTION,payload),ACTION)
            return {**dto,"pending":sorted(dto["pending"],key=lambda row:row["path"])}
        phase = "OBSERVATION"
        if [read(one),read(two),read(one)] != [expected[0],expected[1],expected[0]]:
            return "FILE_CHANGES_SELECTION_DIVERGED"
        if not worker_denied(call(ACTION,{**one,"sequence":one["sequence"]-1}),ACTION,"STALE_WORKTREE_READ"):
            return "FILE_CHANGES_STALE_NOT_DENIED"
        if not worker_denied(call(ACTION,{**one,"run":"unregistered-fixture-run"}),ACTION,"SCOPE_DENIED"):
            return "FILE_CHANGES_WRONG_RUN_NOT_DENIED"
        phase = "COMMIT"
        _commit(paths[0],env)
        committed = {**one,"pending":[],"committed":[{"path":MARKERS[0],"status":"A"},{"path":SHARED,"status":"M"}]}
        if [read(two),read(one)] != [expected[1],committed]:
            return "FILE_CHANGES_COMMIT_CROSSED_SCOPE"
        if _git(repo,env,"status","--porcelain") or _git(repo,env,"rev-parse","HEAD").decode().strip()!=base:
            return "FILE_CHANGES_BASE_CHANGED"
        return PASS
    except (OSError,ValueError,TypeError,KeyError,AttributeError,Rejected,RunboxError,subprocess.SubprocessError):
        return "FILE_CHANGES_"+phase+"_FAILED"


def inspect_scoped_worker(cli,env,temp):
    from pathlib import Path
    import sys
    from .probe_orca_dev_worker import STAGE_SHA, inspect_worker
    from .probe_orca_run_snapshot import configure_probe_stage
    from .probe_orca_windows_worker import _reference
    from .stage_orca import stage
    from .verify_worker_install import StageVerificationError, _snapshot

    try:
        repo = create_repo(temp,env)
        directory, data = temp/"changes-reference",temp/"changes-reference-data"
        data.mkdir()
        stage(directory,data,Path(sys.executable))
        if _snapshot(directory)[1] != STAGE_SHA:
            return "FILE_CHANGES_REFERENCE_STAGE_MISMATCH"
        expected_stage = configure_probe_stage(directory,repository=repo)
        reference = _reference(cli,env,directory,configured=True)
        if reference is None:
            return "FILE_CHANGES_REFERENCE_UNCONFIRMED"
        return inspect_worker(cli,env,temp,configured=True,configured_stage=expected_stage,
                              reference=reference,repository=repo,observer=inspect_file_changes)
    except (OSError,ValueError,subprocess.SubprocessError,StageVerificationError):
        return "FILE_CHANGES_REFERENCE_UNCONFIRMED"
