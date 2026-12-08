"""Match one live Orca panel submission to the assigned Lead's durable inbox."""
from copy import deepcopy
import json
import subprocess

from .check_panel_task_proof import check, task_actions, UUID, SHA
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


def capture_live(cli, env, out, actions):
    return _rpc(cli, env, "plugin", "shot", KEY, "--panel", "slp-control", "--out", str(out),
                "--act", json.dumps(actions, ensure_ascii=True))


def inspect_task_form(call, directory, temp, env, *, candidate, prepare_window, capture, python=None):
    if not isinstance(candidate, str) or not SHA.fullmatch(candidate):
        return "LIVE_TASK_CANDIDATE_UNCONFIRMED"
    stage = "SETUP"
    try:
        def read(name, body):
            return _result(call(name, body), name)

        profile = temp / "primary" / "profile"
        if env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile:
            return "LIVE_TASK_PROFILE_UNCONFIRMED"
        if read("dreaming.runs", {}) != [] or read("dreaming.lastOpenRun", {}) is not None:
            return "LIVE_TASK_PROFILE_NOT_EMPTY"
        run = read("dreaming.create", {"objective": "Synthetic panel Task fixture"})
        if not isinstance(run, str) or not UUID.fullmatch(run) or read("dreaming.ackCreate", {"run": run}) is not True:
            return "LIVE_TASK_RUN_UNCONFIRMED"
        data = profile / "dreaming-slp-runtime-v1"
        before = _owner_snapshot(directory, data, env, run, python=python)
        if before.get("sequence") != 1 or before["state"].get("taskRequests") != {}:
            return "LIVE_TASK_BASELINE_UNCONFIRMED"
        expected = deepcopy(EXPECTED)
        acts = task_actions(run, expected)
        stage = "SHOT"
        if prepare_window() is not True:
            return "LIVE_TASK_WINDOW_NOT_MINIMIZED"
        image = temp / "private-task-panel.png"
        reply = capture(image, deepcopy(acts))
        # A failed capture may still have submitted. Record an uncertain outcome
        # without reissuing actions or trying a direct worker mutation.
        if not _panel_result(reply, image):
            return "LIVE_TASK_SHOT_UNCONFIRMED"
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
                       "after": after, "lead": lead["result"], "expected": expected, "submittedActions": acts})
        return PASS if proof["status"] == "CONSISTENT" else "LIVE_TASK_READBACK_UNCONFIRMED"
    except (OSError, TypeError, ValueError, KeyError, AttributeError, subprocess.SubprocessError):
        return "LIVE_TASK_" + stage + "_FAILED"
