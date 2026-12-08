"""Check a private Orca Task submission evidence packet, not release acceptance."""
import json
import re
import sys

MAX_PACKET = 4 * 1024 * 1024
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
SHA = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?")
STORE = re.compile(r"[a-f0-9]{32}")
FIELDS = ("goal", "scope", "output", "criteria", "paths")
MAX_SHOT_ACTIONS = 20  # Orca 1.4.290 live --act limit


class ProofError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ProofError(reason)


def task_actions(run, expected, *, restored=False, refresh=False):
    """Canonical direct-submit actions for one live Orca panel shot."""
    def press(text):
        return {"press":{"text":text}}

    def enter(label, text):
        return {"type":{"label":label},"text":text}

    if refresh and not restored:
        raise ValueError("Refresh expects the saved Run selection")
    prefix = [press("Tải lại"), {"press": {"testId": run}}] if refresh else [] if restored else [press(run)]
    actions = prefix + [enter(label,expected[field]) for label,field in
                              (("Mục tiêu Task","goal"),("Phạm vi","scope"),("Đầu ra","output"))]
    for index, value in enumerate(expected["criteria"],1):
        if index > 1:
            actions.append(press("Thêm tiêu chí"))
        actions.append(enter("Tiêu chí" if index == 1 else f"Tiêu chí {index}",value))
    for index, value in enumerate(expected["paths"],1):
        if index > 1:
            actions.append(press("Thêm đường dẫn"))
        label = "Đường dẫn tài liệu 1 (tùy chọn)" if index == 1 else f"Đường dẫn tài liệu {index}"
        actions.append(enter(label,value))
    return actions + [press("Gửi cho Lead")]


def check(packet):
    required = {"candidate", "run", "shot", "before", "after", "lead", "expected", "submittedActions"}
    require(isinstance(packet, dict) and set(packet) in (required, required | {"restoredSelection"},
            required | {"restoredSelection", "selectionRefresh"}), "PACKET")
    candidate, run = packet["candidate"], packet["run"]
    require(isinstance(candidate, str) and SHA.fullmatch(candidate) and
            isinstance(run, str) and UUID.fullmatch(run), "IDENTITY")
    shot = packet["shot"]
    require(isinstance(shot, dict) and "scenario" not in shot and shot.get("replay", False) is False and
            shot.get("settled") is True and shot.get("restored") is True and shot.get("errors") == [] and
            type(shot.get("pendingRequests")) is int and shot["pendingRequests"] == 0, "SHOT_NOT_SETTLED")
    expected = packet["expected"]
    require(isinstance(expected, dict) and set(expected) == set(FIELDS) and
            all(isinstance(expected[k], str) and expected[k].strip() and len(expected[k]) <= 4096
                for k in FIELDS[:3]), "EXPECTED_PAYLOAD")
    criteria, paths = expected["criteria"], expected["paths"]
    require(isinstance(criteria, list) and 1 <= len(criteria) <= 100 and
            all(isinstance(value, str) and value.strip() and len(value) <= 512 for value in criteria) and
            len(set(criteria)) == len(criteria) and isinstance(paths, list) and len(paths) <= 16 and
            all(isinstance(value, str) and value.strip() and len(value) <= 1024 and
                all(ord(char) >= 32 for char in value) for value in paths), "EXPECTED_PAYLOAD")
    restored = "restoredSelection" in packet
    refresh = "selectionRefresh" in packet
    require(not refresh or packet["selectionRefresh"] is True, "SELECTION_REFRESH")
    submitted = task_actions(run,expected,restored=restored,refresh=refresh)
    require(len(submitted) <= MAX_SHOT_ACTIONS,"SHOT_ACTION_BUDGET")
    # Orca returns positional success booleans, not the original action body.
    # Compare to the separately retained private --act input, not to guesses.
    require(packet["submittedActions"] == submitted,"SHOT_INPUT_MISMATCH")
    actions = shot.get("actions")
    require(isinstance(actions, list) and len(actions) == len(submitted) and
            all(isinstance(action, dict) and action.get("ok") is True and not action.get("error")
                for action in actions), "SHOT_ACTIONS")

    def snapshot(value):
        require(isinstance(value, dict) and value.get("stream") == "run/" + run and
                type(value.get("sequence")) is int and value["sequence"] >= 1 and
                type(value.get("generation")) is int and value["generation"] >= 1 and
                isinstance(value.get("state"), dict), "RUN_BINDING")
        state = value["state"]
        require(state.get("lead") == "lead-" + run and state.get("stopped") is not True and
                state.get("tasks") == {}, "NOT_DISPOSABLE_RUN")
        return state

    before, after = packet["before"], packet["after"]
    initial, observed = snapshot(before), snapshot(after)
    instance = before.get("storeInstance")
    require(isinstance(instance,str) and STORE.fullmatch(instance) and after.get("storeInstance")==instance,
            "STORE_MISMATCH")
    if restored:
        require(packet["restoredSelection"] == {"run":run,"storeInstance":instance}, "RESTORED_SELECTION_MISMATCH")
    require(initial.get("taskRequests", {}) == {} and
            {key:value for key,value in initial.items() if key!="taskRequests"} ==
            {key:value for key,value in observed.items() if key!="taskRequests"} and
            before["sequence"] + 1 == after["sequence"] and before["generation"] == after["generation"],
            "UNEXPECTED_STATE_CHANGE")
    requests = observed.get("taskRequests")
    require(isinstance(requests, dict) and len(requests) == 1, "REQUEST_COUNT")
    request_id, request = next(iter(requests.items()))
    require(isinstance(request_id, str) and UUID.fullmatch(request_id) and isinstance(request, dict) and
            request == {**expected,"requestedBy":"human","status":"PENDING_LEAD"}, "REQUEST_MISMATCH")
    lead = packet["lead"]
    require(isinstance(lead, dict) and lead.get("run") == run and type(lead.get("sequence")) is int and
            lead["sequence"] == after["sequence"] and type(lead.get("generation")) is int and
            lead["generation"] == after["generation"] and lead.get("storeInstance")==instance and
            lead.get("request") == {**expected, "requestId": request_id, "status": "PENDING_LEAD"}, "LEAD_MISMATCH")
    return {"check": "M02-T01_TASK_SUBMISSION", "candidate": candidate, "status": "CONSISTENT",
            "sourceAuthenticity": "NOT_ASSESSED", "actionInput": "CONSISTENT", "leadWindowJump": "NOT_ASSESSED", "releaseReady": False}


def main():
    def distinct(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ProofError("DUPLICATE_KEY")
            obj[key] = value
        return obj

    def invalid_constant(_):
        raise ProofError("INVALID_NUMBER")

    try:
        raw = sys.stdin.buffer.read(MAX_PACKET + 1)
        require(0 < len(raw) <= MAX_PACKET, "INVALID_SIZE")
        result = check(json.loads(raw.decode("utf-8"), object_pairs_hook=distinct, parse_constant=invalid_constant))
    except ProofError as exc:
        print(json.dumps({"status": "REJECTED", "reason": str(exc), "releaseReady": False}))
        return 2
    except (ValueError, RecursionError):
        print(json.dumps({"status": "REJECTED", "reason": "INVALID_JSON", "releaseReady": False}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
