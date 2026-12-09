"""Match one live Orca panel submission to the assigned Lead's durable inbox."""
from copy import deepcopy
import json
import re
import subprocess

from .check_panel_task_proof import ProofError, check, task_actions, UUID, SHA
from .probe_orca_desktop_panel import _panel_result
from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_run_snapshot import _bridge_read, _owner_snapshot, _result

PASS = "CI_LIVE_PANEL_TASK_HANDOFF_OBSERVED"
EXPECTED = {
    "goal": "Giữ nguyên tên tệp",
    "scope": "Chỉ xử lý dữ liệu tổng hợp",
    "output": "Một biên nhận riêng",
    "criteria": ["Giữ nguyên dấu tiếng Việt"],
    "paths": [r"D:\Dự án thử\đầu vào riêng.md"],
}


def capture_live(cli, env, out, actions=None, *, readable=False):
    opts = () if actions is None else ("--act", json.dumps(actions, ensure_ascii=True))
    view = ("--width", "560", "--theme", "light") if readable else ()
    return _rpc(cli, env, "plugin", "shot", KEY, "--panel", "slp-control", "--out", str(out), *view, *opts)


def action_rejection(error):
    """Recognize the pinned renderer's action classes, not its echoed query."""
    if not isinstance(error, str) or len(error) > 8192:
        return "REJECTED"
    if re.fullmatch(r'(press|type): nothing in the panel matches \{ [^\r\n]+ \}', error):
        return "CONTROL_NOT_FOUND"
    if re.fullmatch(r'(press|type): the (Button|Input|Textarea) is disabled', error):
        return "CONTROL_DISABLED"
    if re.fullmatch(r'type: the (Input|Textarea) is not on screen', error):
        return "CONTROL_OFFSCREEN"
    if re.fullmatch(r'press: the (Button|ListItem) has no onPress', error):
        return "CONTROL_NO_HANDLER"
    return "REJECTED"


def shot_issue(reply, image, action_count):
    """Return only closed-set reasons and a bounded action number, never CLI text."""
    code, envelope = reply
    error = envelope.get("error")
    if isinstance(error, dict):
        data = error.get("data")
        reason = data.get("reason") if isinstance(data, dict) else None
        if reason in ("window_shown", "act_unsupported"):
            return reason.upper()
        if error.get("code") in ("invalid_params", "validation", "invalid_argument"):
            return "CLI_ARGUMENTS_REJECTED"
    info = envelope.get("result")
    if not isinstance(info, dict):
        return "CLI_REJECTED" if code else "RESULT_MISSING"
    actions = info.get("actions")
    if isinstance(actions, list) and len(actions) <= action_count:
        for index, action in enumerate(actions, 1):
            if not isinstance(action, dict) or action.get("ok") is not True or action.get("error"):
                reason = action_rejection(action.get("error") if isinstance(action, dict) else None)
                return f"ACTION_{index}_{reason}"
        if len(actions) != action_count:
            return "ACTION_RECEIPTS_INCOMPLETE"
    if info.get("settled") is not True:
        return "UNSETTLED"
    if info.get("errors") != []:
        return "PANEL_ERRORS"
    if code or envelope.get("ok") is not True:
        return "CLI_NONZERO"
    if "scenario" in info or info.get("replay", False) is not False:
        return "NOT_LIVE"
    if info.get("restored") is not True:
        return "PANEL_STATE_NOT_RESTORED"
    if not isinstance(actions, list) or len(actions) != action_count:
        return "ACTION_RECEIPTS_MISSING"
    if info.get("path") != str(image):
        return "OUTPUT_PATH_MISMATCH"
    if not _panel_result(reply, image, allow_pending=True):
        return "PNG_OR_DIMENSIONS_UNCONFIRMED"
    return "REQUESTS_PENDING" if info["pendingRequests"] else None


def request_observation(before, after):
    """A read-only observation, not proof that UI acts succeeded."""
    if after == before:
        return "REQUEST_ABSENT"
    if (after.get("stream") == before.get("stream") and after.get("storeInstance") == before.get("storeInstance")
            and after.get("generation") == before.get("generation") and after.get("sequence") == before["sequence"] + 1
            and isinstance(after.get("state"), dict) and isinstance(after["state"].get("taskRequests"), dict)
            and len(after["state"]["taskRequests"]) == 1):
        return "REQUEST_OBSERVED"
    return "REQUEST_UNKNOWN"

def inspect_task_form(call, directory, temp, env, *, candidate, prepare_window, capture, python=None, existing_run=None, reopened_desktop=False):
    if not isinstance(candidate, str) or not SHA.fullmatch(candidate):
        return "LIVE_TASK_CANDIDATE_UNCONFIRMED"
    stage = "SETUP"
    try:
        def read(name, body):
            return _result(call(name, body), name)

        profile = temp / "primary" / "profile"
        if env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile:
            return "LIVE_TASK_PROFILE_UNCONFIRMED"
        run = existing_run
        if run is None:
            if read("dreaming.runs", {}) != [] or read("dreaming.lastOpenRun", {}) is not None:
                return "LIVE_TASK_PROFILE_NOT_EMPTY"
            run = read("dreaming.create", {"objective": "Synthetic panel Task fixture"})
            if not isinstance(run, str) or not UUID.fullmatch(run) or read("dreaming.ackCreate", {"run": run}) is not True:
                return "LIVE_TASK_RUN_UNCONFIRMED"
        elif call is not None or not isinstance(run, str) or not UUID.fullmatch(run):
            return "LIVE_TASK_RUN_UNCONFIRMED"
        data = profile / "dreaming-slp-runtime-v1"
        before = _owner_snapshot(directory, data, env, run, python=python)
        if before.get("sequence") != 1 or before["state"].get("taskRequests") != {}:
            return "LIVE_TASK_BASELINE_UNCONFIRMED"
        # Preselect only the sole fixture Run via the normal reopened-panel
        # preference. This probes the form itself, not the Run picker.
        restored = {"run":run,"storeInstance":before["storeInstance"]}
        stage = "PANEL_READY"
        if existing_run is None and (read("dreaming.runs", {}) != [run]
                or read("dreaming.rememberOpenRun", restored) != restored
                or read("dreaming.lastOpenRun", {}) != restored):
            return "LIVE_TASK_SELECTION_UNCONFIRMED"
        ready_image = temp / "private-ready-panel.png"
        if not _panel_result(capture(ready_image, None), ready_image):
            return "LIVE_TASK_PANEL_NOT_READY"
        if _owner_snapshot(directory,data,env,run,python=python) != before:
            return "LIVE_TASK_WARMUP_MUTATED_RUN"
        expected = deepcopy(EXPECTED)
        # Orca restores panel atoms after --act; the installed setup created
        # the Run in an earlier shot. Refresh and select the exact keyed
        # Run in the same shot as entry, independent of its display label.
        refresh = existing_run is not None and not reopened_desktop
        acts = task_actions(run, expected, restored=True, refresh=refresh)
        stage = "SHOT"
        if prepare_window() is not True:
            return "LIVE_TASK_WINDOW_NOT_MINIMIZED"
        image = temp / "private-task-panel.png"
        try:
            reply = capture(image, deepcopy(acts))
            issue = shot_issue(reply, image, len(acts))
        except (ValueError, OSError, subprocess.SubprocessError):
            issue = "CLI_RESULT_UNAVAILABLE"
        # Read back once on failure: a failed capture may have submitted.
        # Never repeat actions or try a direct worker mutation.
        if issue:
            try:
                observed = request_observation(before,_owner_snapshot(directory,data,env,run,python=python))
            except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
                observed = "REQUEST_UNKNOWN"
            return "LIVE_TASK_SHOT_" + issue + "_" + observed
        stage = "READBACK"
        after = _owner_snapshot(directory, data, env, run, python=python)
        requests = after["state"]["taskRequests"]
        if not isinstance(requests, dict) or len(requests) != 1:
            return "LIVE_TASK_REQUEST_COUNT_UNCONFIRMED"
        request_id = next(iter(requests))
        if not isinstance(request_id, str) or not UUID.fullmatch(request_id):
            return "LIVE_TASK_REQUEST_ID_UNCONFIRMED"
        query = {"requestId": request_id, "storeInstance": before["storeInstance"]}
        lead = _bridge_read(directory, data, env, run, "lead-" + run, "LeadRequests", "LeadRequests", query, python=python)
        denied = _bridge_read(directory, data, env, run, "human", "LeadRequests", "LeadRequests", query, python=python)
        if lead.get("ok") is not True or denied != {"ok": False, "error": "SCOPE_DENIED"}:
            return "LIVE_TASK_LEAD_SCOPE_UNCONFIRMED"
        proof = check({"candidate": candidate, "run": run, "shot": _ok(reply), "before": before,
                       "after": after, "lead": lead["result"], "expected": expected, "submittedActions": acts,
                       "restoredSelection": restored, **({"selectionRefresh": True} if refresh else {})})
        return PASS if proof["status"] == "CONSISTENT" else "LIVE_TASK_READBACK_UNCONFIRMED"
    except ProofError as exc:
        reason = str(exc)
        if reason in {"STORE_MISMATCH","UNEXPECTED_STATE_CHANGE","REQUEST_MISMATCH","LEAD_MISMATCH"}:
            return "LIVE_TASK_" + reason
        return "LIVE_TASK_PROOF_UNCONFIRMED"
    except (OSError, TypeError, ValueError, KeyError, AttributeError, subprocess.SubprocessError):
        return "LIVE_TASK_" + stage + "_FAILED"
