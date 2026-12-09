"""One synthetic Run round-trip against an explicitly configured temporary Orca worker."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from .verify_worker_install import _snapshot

PYTHON = "/usr/bin/python3"
CONFIGURED_STAGE_SHA = "c57285a4499a945547be5dfd843d46e56907e15c61b940fd253fd9e097074d7c"
CONFIGURED_CONTENT_SHA = "3f5baecf11942b9df0f31002e20d06469b6c909da9c75effb03148138e779394"
CONFIGURED_TYPES_SHA = "8c2b6d15bb643c2606f75c5d0d79d5723a869e4b8bf2a6f914fb0a811ad7eba2"
OBJECTIVE = "Kiểm tra hồ sơ Run riêng trên CI"
_KEY = "local.slp-control"
_RUN = re.compile(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}")
_INSTANCE = re.compile(r"[a-f0-9]{32}")


def _json(value):
    return json.dumps(value,ensure_ascii=True,sort_keys=True,allow_nan=False)


def configure_probe_stage(directory, python=None, *, repository=None):
    """Change only a declared default in the disposable copy, not production."""
    manifest_file = directory/"orca-plugin.json"
    checksums_file = directory/"package-sha256.json"
    manifest = json.loads(manifest_file.read_bytes())
    settings = manifest["contributes"]["settings"]
    replacements = {"runtimePython":str(PYTHON if python is None else python)}
    if repository is not None:
        replacements["runboxRepository"] = str(repository)
    for key,value in replacements.items():
        matches = [row for row in settings if row.get("key") == key]
        if len(matches) != 1 or matches[0].get("default") != "" or matches[0].get("type") != "string":
            raise ValueError("Expected an unconfigured test setting")
        matches[0]["default"] = value
    manifest_file.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8",newline="\n")
    checksums = json.loads(checksums_file.read_bytes())
    checksums["orca-plugin.json"] = hashlib.sha256(manifest_file.read_bytes()).hexdigest()
    checksums_file.write_text(json.dumps(checksums,sort_keys=True,indent=2)+"\n",encoding="utf-8",newline="\n")
    return _snapshot(directory)[1]


def _result(reply,name):
    code,data = reply
    result = data.get("result")
    if (code or data.get("ok") is not True or not isinstance(result,dict) or
            result.get("pluginKey") != _KEY or result.get("name") != name or "result" not in result):
        raise ValueError("Expected exact worker reply")
    return result["result"]


def worker_denied(reply,name,reason):
    code,envelope = reply
    fault = envelope.get("error") or {}
    # Orca's development RPC normalizes thrown JS Error to action_failed.
    # Require the exact handler and reason, not a timeout or generic failure.
    return (code != 0 and envelope.get("ok") is False and fault.get("code") == "plugin_request_failed" and
            (fault.get("data") or {}).get("requestCode") == "action_failed" and
            fault.get("message") == f"{_KEY} answered {name} with action_failed: {reason}")


def _bridge_read(directory,data,env,run,subject,grant,operation,payload,*, python=None, stream_kind="run"):
    body = {"schemaVersion":1,"stream":stream_kind+"/"+run,"operation":operation,"body":payload}
    result = subprocess.run([str(PYTHON if python is None else python),"-B","-E","-s","-X","utf8","-m","dreaming_slp.bridge",
                             "--data",str(data),"--subject",subject,"--grant",grant+"@"+stream_kind+"/"+run],
                            cwd=directory/"runtime",env=env,input=(_json(body)+"\n").encode("utf-8"),
                            capture_output=True,timeout=10,check=False)
    if result.returncode or not 0 < len(result.stdout) <= 128*1024:
        raise ValueError("Independent bridge could not read")
    return json.loads(result.stdout)


def _owner_snapshot(directory,data,env,run,*, python=None):
    envelope = _bridge_read(directory,data,env,run,"human","read","OwnerSnapshot",{"stopPreflight":True},python=python)
    if envelope.get("ok") is not True or not isinstance(envelope.get("result"),dict):
        raise ValueError("Independent bridge rejected the read")
    return envelope["result"]


def inspect_run(call,directory,temp,env,*, task_inbox=False, python=None):
    try:
        profile = temp/"primary"/"profile"
        if env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile:
            return "RUN_PROFILE_UNCONFIRMED"
        run = _result(call("dreaming.create",{"objective":OBJECTIVE}),"dreaming.create")
        if not isinstance(run,str) or not _RUN.fullmatch(run):
            return "RUN_CREATE_UNCONFIRMED"
        if _result(call("dreaming.ackCreate",{"run":run}),"dreaming.ackCreate") is not True:
            return "RUN_CREATE_UNCONFIRMED"
        data = profile/"dreaming-slp-runtime-v1"
        if not data.is_dir() or data.resolve(strict=True) != data:
            return "RUN_STORE_NOT_FOUND"
        before = _owner_snapshot(directory,data,env,run,python=python)
        instance,state = before.get("storeInstance"),before.get("state")
        if (before.get("stream") != "run/"+run or not isinstance(instance,str) or not _INSTANCE.fullmatch(instance)
                or any(type(before.get(k)) is not int or before[k] != 1 for k in ("generation","sequence"))
                or not isinstance(state,dict) or state.get("objective") != OBJECTIVE
                or state.get("tasks") != {} or state.get("stopped") is not False):
            return "RUN_STORE_UNCONFIRMED"
        params = {"run":run,"storeInstance":instance}
        observed = _result(call("dreaming.snapshot",params),"dreaming.snapshot")
        if (_json(before) != _json(observed) or
                _json(before) != _json(_owner_snapshot(directory,data,env,run,python=python))):
            return "RUN_SNAPSHOT_MISMATCH"
        wrong = ("0" if instance[0] != "0" else "1")+instance[1:]
        if not worker_denied(call("dreaming.snapshot",{"run":run,"storeInstance":wrong}),
                             "dreaming.snapshot","STORE_INSTANCE_CHANGED"):
            return "RUN_STORE_DENIAL_NOT_OBSERVED"
    except (OSError,ValueError,TypeError,KeyError,AttributeError,subprocess.SubprocessError):
        return "RUN_SNAPSHOT_PROBE_FAILED"
    if not task_inbox:
        return "LOCAL_TEST_RUN_SNAPSHOT_OBSERVED"
    return _inspect_task_inbox(call,directory,data,env,run,before,python=python)


def _inspect_task_inbox(call,directory,data,env,run,before,*, python=None):
    """Submit one synthetic task, then independently read the assigned Lead inbox."""
    try:
        lead,instance = "lead-"+run,before["storeInstance"]
        if before["state"].get("lead") != lead or before["state"].get("taskRequests") != {}:
            return "TASK_BASELINE_UNCONFIRMED"
        request = _result(call("dreaming.requestTaskId",{}),"dreaming.requestTaskId")
        if not isinstance(request,str) or not _RUN.fullmatch(request):
            return "TASK_REQUEST_ID_UNCONFIRMED"
        draft = {"goal":"Giữ nguyên tên tệp","scope":"Chỉ đọc bản thử","output":"Biên nhận",
                 "criteria":["Chuỗi đường dẫn giữ nguyên"],
                 "paths":[r"D:\Dự án thử\đầu vào.md"]}
        payload = {"run":run,"requestId":request,"storeInstance":instance,**draft}
        ack = {"requestId":request,"status":"PENDING_LEAD","lead":lead}
        if _result(call("dreaming.requestTask",payload),"dreaming.requestTask") != ack:
            return "TASK_SUBMISSION_UNCONFIRMED"
        after = _owner_snapshot(directory,data,env,run,python=python)
        # A deliberate duplicate after acknowledged success is the idempotency
        # test, not an automatic retry of an uncertain submission.
        if (_result(call("dreaming.requestTask",payload),"dreaming.requestTask") != ack or
                _json(_owner_snapshot(directory,data,env,run,python=python)) != _json(after)):
            return "TASK_DUPLICATE_CHANGED_STORE"
        expected = {**draft,"requestedBy":"human","status":"PENDING_LEAD"}
        expected_state = {**before["state"],"taskRequests":{request:expected}}
        if _json(after) != _json({**before,"sequence":before["sequence"]+1,"state":expected_state}):
            return "TASK_STORE_DIVERGED"
        query = {"requestId":request,"storeInstance":instance}
        inbox = _bridge_read(directory,data,env,run,lead,"LeadRequests","LeadRequests",query,python=python)
        detail = inbox.get("result") or {}
        if (inbox.get("ok") is not True or detail.get("run") != run or detail.get("storeInstance") != instance or
                _json(detail.get("request")) != _json({**draft,"requestId":request,"status":"PENDING_LEAD"}) or
                _json([detail.get("sequence"),detail.get("generation")]) != _json([after["sequence"],after["generation"]])):
            return "TASK_LEAD_INBOX_DIVERGED"
        denied = _bridge_read(directory,data,env,run,"human","LeadRequests","LeadRequests",query,python=python)
        if denied != {"ok":False,"error":"SCOPE_DENIED"}:
            return "TASK_LEAD_SCOPE_NOT_ENFORCED"
        return "LOCAL_TEST_TASK_INBOX_OBSERVED"
    except (OSError,ValueError,TypeError,KeyError,AttributeError,subprocess.SubprocessError):
        return "TASK_INBOX_PROBE_FAILED"
