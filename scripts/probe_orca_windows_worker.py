"""Qualify Windows dev worker against an independent pinned-package reference."""
from functools import partial
import json
from pathlib import Path
import re
import subprocess
import sys

from .probe_orca_dev_worker import (_BUNDLED, STAGE_SHA, _approved_asset, _ok, _rpc,
                                    inspect_worker)
from .probe_orca_run_snapshot import configure_probe_stage
from .stage_orca import stage
from .verify_worker_install import StageVerificationError, _snapshot

_SHA = re.compile(r"[a-f0-9]{64}")


def _content(info):
    value = info.get("contentHash")
    return value if isinstance(value,str) and _SHA.fullmatch(value) else None


def _reference(cli,env,directory,*, configured=False):
    before = _ok(_rpc(cli,env,"plugin","inspect",str(directory),local=False))
    content = _content(before)
    if content is None or not _approved_asset(before,directory,reference=(content,content),configured=configured):
        return None
    if not _ok(_rpc(cli,env,"plugin","types",str(directory),local=False)):
        return None
    after = _ok(_rpc(cli,env,"plugin","inspect",str(directory),local=False))
    typed = _content(after)
    pins = (content,typed)
    if typed is None or not _approved_asset(after,directory,reference=pins,generated_types=True,configured=configured):
        return None
    return pins


def _stock_reference(cli,env):
    # Only known folders from the independently pinned official setup payload.
    root = cli.parents[1]/"plugins"/"launch"
    expected = {}
    for key,(execution,_) in _BUNDLED.items():
        path = root/key
        if not path.exists():
            continue
        if not path.is_dir() or path.resolve(strict=True) != path:
            return None
        manifest = json.loads((path/"orca-plugin.json").read_bytes())
        if manifest.get("main") is not None:
            return None
        info = _ok(_rpc(cli,env,"plugin","inspect",str(path),local=False))
        verification = info.get("plugin") or {}
        grants = verification.get("grants") or {}
        digest = _content(info)
        if (info.get("valid") is not True or info.get("path") != str(path) or not digest or
                verification.get("pluginKey") != key or verification.get("version") != "1.0.0" or
                grants.get("execution") != execution or grants.get("capabilities") != []):
            return None
        expected[key] = (execution,digest)
    return expected


def inspect_windows_worker(cli,env,temp,*, configured=False, task_inbox=False, file_changes=False, peer_stop=False, claimed=False, reopen_run=False, observer=None):
    if observer is not None and (not configured or task_inbox or file_changes or peer_stop or reopen_run):
        return "WINDOWS_OBSERVER_PROFILE_NOT_CONFIGURED"
    if reopen_run and (not configured or task_inbox or file_changes or peer_stop or claimed):
        return "WINDOWS_REOPEN_PROFILE_NOT_CONFIGURED"
    if file_changes and (not configured or task_inbox):
        return "WINDOWS_FILE_CHANGES_PROFILE_NOT_CONFIGURED"
    if (claimed and not peer_stop) or (peer_stop and (not configured or task_inbox or file_changes)):
        return "WINDOWS_PEER_STOP_PROFILE_NOT_CONFIGURED"
    if file_changes:
        from .probe_orca_worktree_changes import PASS as FILE_CHANGES_PASS, create_repo, inspect_file_changes
    if peer_stop:
        from .probe_orca_peer_stop import CLAIMED_PASS, PASS as PEER_STOP_PASS, inspect_peer_stop
    try:
        directory,data = temp/"worker-reference",temp/"worker-reference-data"
        data.mkdir()
        stage(directory,data,Path(sys.executable))
        if _snapshot(directory)[1] != STAGE_SHA:
            return "WINDOWS_REFERENCE_STAGE_MISMATCH"
        python = Path(sys.executable).resolve(strict=True) if configured else None
        repo = create_repo(temp,env) if file_changes else None
        configured_stage = configure_probe_stage(directory,python,repository=repo) if configured else None
        pins = _reference(cli,env,directory,configured=configured)
        stock = _stock_reference(cli,env)
        if pins is None or stock is None:
            return "WINDOWS_WORKER_REFERENCE_UNCONFIRMED"
        options = ({"configured":True,"configured_python":python,"configured_stage":configured_stage}
                   if configured else {})
        if task_inbox:
            if not configured:
                return "WINDOWS_TASK_PROFILE_NOT_CONFIGURED"
            options["task_inbox"] = True
        if observer is not None:
            options["observer"] = partial(observer,python=python)
        if file_changes:
            options.update(repository=repo,observer=partial(inspect_file_changes,python=python))
        if peer_stop:
            options["observer"] = partial(inspect_peer_stop,python=python,**({"claimed":True} if claimed else {}))
        if reopen_run:
            from .probe_orca_reopen import PASS as REOPEN_PASS, inspect_reopen, restart_worker
            options["observer"] = partial(inspect_reopen,local_schedule=True,restart=partial(restart_worker,cli,env),python=python)
        outcome = inspect_worker(cli,env,temp,reference=pins,expected_bundles=stock,**options)
        if reopen_run and outcome == REOPEN_PASS:
            return "WINDOWS_TEST_REOPEN_RUN_OBSERVED"
        if peer_stop and outcome == (CLAIMED_PASS if claimed else PEER_STOP_PASS):
            return "WINDOWS_TEST_CLAIMED_PEER_STOP_OBSERVED" if claimed else "WINDOWS_TEST_UNSENT_PEER_STOP_OBSERVED"
        if file_changes and outcome == FILE_CHANGES_PASS:
            return "WINDOWS_TEST_ISOLATED_FILE_CHANGES_OBSERVED"
        return {"LOCAL_DEV_WORKER_OBSERVED":"WINDOWS_DEV_WORKER_OBSERVED",
                "LOCAL_TEST_RUN_SNAPSHOT_OBSERVED":"WINDOWS_TEST_RUN_SNAPSHOT_OBSERVED",
                "LOCAL_TEST_TASK_INBOX_OBSERVED":"WINDOWS_TEST_TASK_INBOX_OBSERVED"}.get(outcome,outcome)
    except (OSError,ValueError,TypeError,AttributeError,subprocess.SubprocessError,StageVerificationError):
        return "WINDOWS_WORKER_REFERENCE_UNCONFIRMED"
