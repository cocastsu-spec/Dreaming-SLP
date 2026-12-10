"""Read one allowlisted handler from an exact dev plugin in an isolated Orca profile."""
import json
from pathlib import Path
import re
import subprocess
import sys

from .probe_orca_run_snapshot import (CONFIGURED_CONTENT_SHA, CONFIGURED_STAGE_SHA, CONFIGURED_TYPES_SHA,
                                      configure_probe_stage, inspect_run, worker_denied)
from .stage_orca import stage
from .verify_worker_install import StageVerificationError, _snapshot

KEY = "local.slp-control"
CAPABILITIES = {"workspace:read","storage:own","settings:own"}
STAGE_SHA = "40e38bf1709f8f1df7781ba01fa2d9e6c8bfd38dd57bb68861667692436a92c6"
CONTENT_SHA = "cb7f1edd4a4ee26eecc92390d61fd69cafa5d5b85f1b3b081d540f3937c5b7d2"
GENERATED_TYPES_CONTENT_SHA = "8f33328cbe7eb7fe7ad684742e2cbc59e1af547999bdea3f64f83d3590d5fc14"
METHOD = "dreaming.orcaHostReadiness"
# Public built-ins in the pinned Linux Orca package, verified by its own inspect
# command. Recipes never receive consent, and no bundle can start a worker.
_BUNDLED = {
    "stablyai.orca-github-vscode-theme":("data","7e17af8557dd0163ee0bc74aca3a6eb227f00bdd4b2ca04a68d78d891a24afb3"),
    "stablyai.orca-vscode-default-themes":("data","ce11b29f4c21bedeaa3613e7ce9c4a6863f800e6945754ad1e36d04e24991139"),
    "stablyai.orca-multipass-recipes":("declarative","577329442a4e838c367acdd64e7e8b9918d84af14884335a649b3e76ce4d7b09"),
}



def _rpc(cli, env, *args, local=True):
    argv = [cli,*args,*(("--environment","local") if local else ()),"--json"]
    reply = subprocess.run(argv,env=env,stdin=subprocess.DEVNULL,
                           capture_output=True,check=False,timeout=45)
    if not 0 < len(reply.stdout) <= 128*1024:
        raise ValueError("Orca response is missing or too large")
    data = json.loads(reply.stdout)
    if not isinstance(data,dict):
        raise ValueError("Orca response is not an envelope")
    return reply.returncode,data


def _ok(reply):
    code,envelope = reply
    result = envelope.get("result")
    return result if code == 0 and envelope.get("ok") is True and isinstance(result,dict) else {}


def _approved_asset(info, directory, *, generated_types=False, configured=False, reference=None):
    plugin = info.get("plugin") or {}
    grants = plugin.get("grants") or {}
    capabilities = [cap.get("kind") for cap in grants.get("capabilities",[])]
    content, types = ((CONFIGURED_CONTENT_SHA,CONFIGURED_TYPES_SHA) if configured
                      else (CONTENT_SHA,GENERATED_TYPES_CONTENT_SHA))
    if reference is not None:
        content,types = reference
    hashes = {content,types} if generated_types else {content}
    return (info.get("valid") is True and info.get("path") == str(directory) and
            info.get("contentHash") in hashes and plugin.get("pluginKey") == KEY and
            plugin.get("version") == "0.1.0" and plugin.get("needsApproval") is True and
            grants.get("execution") == "trusted-worker" and len(capabilities) == len(CAPABILITIES) and
            set(capabilities) == CAPABILITIES)


def _fingerprint(reply):
    code,body = reply
    fault = body.get("error") or {}
    data = fault.get("data") or {}
    value = data.get("approvalFingerprint")
    # This is a typed approval value for one preverified local asset, not a
    # command. Never run the CLI's text or re-run with different permissions.
    if (code == 3 and body.get("ok") is False and fault.get("code") == "approval_required" and
            isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{15,159}",value)):
        return value
    return None


def _readback(result):
    observed = result.get("result") or {}
    methods = observed.get("methods") or {}
    return (result.get("pluginKey") == KEY and result.get("name") == METHOD and
            observed.get("scope") == "DECLARATIONS_ONLY" and
            observed.get("desktop") == "NOT_VERIFIED" and
            observed.get("runtimeIdentity") == "NOT_VERIFIED" and
            observed.get("leadLaunch") == "NOT_WIRED" and observed.get("leadFocus") == "NOT_WIRED" and
            set(methods) == {"workspaceList","agentList","agentLaunch","terminalFocus","workspaceContext"} and
            all(value in {"EXPOSED","NOT_EXPOSED","UNKNOWN"} for value in methods.values()))


def _bundled_inventory(rows, expected_bundles=_BUNDLED):
    if not isinstance(rows,list) or len(rows) > len(expected_bundles):
        return False
    seen = set()
    for row in rows:
        if not isinstance(row,dict):
            return False
        key, source = row.get("pluginKey"),row.get("source")
        if not isinstance(key,str) or key in seen or key not in expected_bundles or not isinstance(source,dict):
            return False
        execution,expected = expected_bundles[key]
        if (row.get("version") != "1.0.0" or row.get("bundled") is not True or row.get("isDev") is not False or
                row.get("hasWorker") is not False or row.get("execution") != execution or
                row.get("capabilities") != [] or row.get("commands") != [] or row.get("panels") != [] or
                row.get("mcpServers") not in (None,[]) or row.get("hooks") not in (None,[]) or
                source.get("kind") != "bundled" or source.get("contentHash") != expected or
                row.get("status") not in (("pending","disabled") if execution != "data"
                                          else ("idle","running","pending","disabled"))):
            return False
        seen.add(key)
    return True


def inspect_worker(cli, env, temp, *, configured=False, task_inbox=False,
                   reference=None, expected_bundles=_BUNDLED, configured_python=None,
                   configured_stage=CONFIGURED_STAGE_SHA, repository=None, observer=None):
    try:
        data, directory = temp/"bridge-data",temp/"staged-plugin"
        data.mkdir(mode=0o700)
        stage(directory,data,Path(sys.executable))
        if _snapshot(directory)[1] != STAGE_SHA:
            return "PLUGIN_STAGE_MISMATCH"
        if configured and configure_probe_stage(directory,configured_python,repository=repository) != configured_stage:
            return "CONFIGURED_STAGE_MISMATCH"
        def inspect(*, generated_types=False):
            observed = _ok(_rpc(cli,env,"plugin","inspect",str(directory),local=False))
            return _approved_asset(observed,directory,generated_types=generated_types,configured=configured,reference=reference)
        if not inspect():
            return "PLUGIN_CONTENT_MISMATCH"
        inventory_reply = _rpc(cli,env,"plugin","list")
        inventory = _ok(inventory_reply).get("plugins")
        if not isinstance(inventory,list):
            error = inventory_reply[1].get("error") or {}
            if error.get("code") == "runtime_unsupported" or error.get("message") == "Plugin service is not available on this runtime":
                return "PLUGIN_SERVICE_UNAVAILABLE"
            return "PLUGIN_INVENTORY_UNCONFIRMED"
        if not _bundled_inventory(inventory,expected_bundles):
            return "UNRECOGNIZED_PROFILE_PLUGIN"
        system = _ok(_rpc(cli,env,"plugin","system","on"))
        if system.get("enabled") is not True:
            return "PLUGIN_HOST_UNAVAILABLE"
        if not _bundled_inventory(system.get("plugins"),expected_bundles):
            return "UNRECOGNIZED_PROFILE_PLUGIN"
        load = ("plugin","dev","load",str(directory))
        fingerprint = _fingerprint(_rpc(cli,env,*load))
        if not fingerprint or not inspect():
            return "EXPECTED_APPROVAL_NOT_OBSERVED"
        loaded = _ok(_rpc(cli,env,*load,"--approve",fingerprint))
        if (loaded.get("pluginKey") != KEY or loaded.get("path") != str(directory) or
                loaded.get("approval") != "approve-flag"):
            return "PLUGIN_LOAD_UNCONFIRMED"
        # Official dev load may generate ignored typings; their independently
        # pinned bytes are the only admitted difference before worker I/O.
        if not inspect(generated_types=True):
            return "PLUGIN_CONTENT_CHANGED"
        def call(method,body):
            return _rpc(cli,env,"plugin","dev","request",KEY,method,"--panel","slp-control",
                        "--timeout-ms","10000","--data",json.dumps(body,ensure_ascii=True))
        if not _readback(_ok(call(METHOD,{}))):
            return "WORKER_READBACK_NOT_OBSERVED"
        if not worker_denied(call(METHOD,{"unexpected":True}),METHOD,"VALIDATION"):
            return "WORKER_DENIAL_NOT_OBSERVED"
        if observer is not None:
            outcome = observer(call,directory,temp,env,repository)
        elif configured:
            outcome = inspect_run(call,directory,temp,env,task_inbox=task_inbox,python=configured_python)
        else:
            outcome = "LOCAL_DEV_WORKER_OBSERVED"
        return outcome if inspect(generated_types=True) else "PLUGIN_CONTENT_CHANGED"
    except (OSError,TypeError,AttributeError,ValueError,subprocess.SubprocessError,StageVerificationError):
        return "WORKER_PROBE_FAILED"
