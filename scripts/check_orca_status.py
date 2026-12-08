"""Sanitize one read-only Orca local status observation; never runs Orca."""
import argparse
import json
import re
import sys

from dreaming_slp.native_probe import _reject_constant, _unique_fields


_MAX = 64 * 1024


def status_receipt(raw, exit_code):
    # Local IPC reachability says nothing about which desktop profile owns the
    # worker. Keep these gates independent even for a reachable status reply.
    result = {"classification": "INVALID_STATUS", "desktopGui": "NOT_RUN", "worktreeReadback": "NOT_RUN",
              "workerProfileCorrelation": "NOT_RUN", "workerLaunch": "NOT_RUN"}
    if type(exit_code) is not int or not isinstance(raw, bytes) or not 0 < len(raw) <= _MAX:
        return result
    try:
        envelope = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return result
    if not isinstance(envelope, dict):
        return result
    if envelope.get("ok") is False and exit_code != 0 and "result" not in envelope:
        error = envelope.get("error")
        if isinstance(error, dict) and error.get("code") == "runtime_access_denied":
            result["classification"] = "CALLER_ACCESS_DENIED"
            data = error.get("data")
            code = data.get("systemCode") if isinstance(data, dict) else None
            if code in ("EACCES", "EPERM"):
                result["systemCode"] = code
        elif isinstance(error, dict) and error.get("code") == "runtime_unavailable":
            result["classification"] = "RUNTIME_UNREACHABLE"
        else:
            result["classification"] = "STATUS_ERROR"
    elif envelope.get("ok") is True and exit_code == 0 and "error" not in envelope:
        body = envelope.get("result")
        target = body.get("target") if isinstance(body, dict) else None
        if not isinstance(target, dict) or target.get("kind") != "local":
            result["classification"] = "TARGET_NOT_LOCAL"
            return result
        runtime = body.get("runtime")
        if isinstance(runtime, dict):
            identity = runtime.get("runtimeId")
            if runtime.get("reachable") is True and isinstance(identity, str) and 0 < len(identity) <= 256:
                result["classification"] = "RUNTIME_REACHABLE"
            elif runtime.get("reachable") is False:
                result["classification"] = "RUNTIME_UNREACHABLE"
                if runtime.get("state") in ("not_running", "stale_bootstrap", "starting"):
                    result["reportedState"] = runtime["state"]
    return result


def correlate_ready_local_runtime(before, after, *, expected_version, expected_pid):
    """Compare two private CLI reads around a read-only check; never grant authority.

    The caller must independently verify the exact test CLI, local target,
    profile and Desktop process. This checker cannot authenticate either read.
    """
    if (type(expected_pid) is not int or not 1 <= expected_pid <= 2**31-1
            or not isinstance(expected_version, str)
            or re.fullmatch(r"[0-9]{1,5}(?:[.][0-9]{1,5}){2}", expected_version) is None):
        return "INVALID_EXPECTATION"

    def identity(observation):
        if not isinstance(observation, tuple) or len(observation) != 2:
            return None
        raw, code = observation
        if status_receipt(raw, code)["classification"] != "RUNTIME_REACHABLE":
            return None
        envelope = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
        body = envelope["result"]
        runtime, app, graph, meta = body["runtime"], body.get("app"), body.get("graph"), envelope.get("_meta")
        rid = runtime["runtimeId"]
        if (envelope.get("id") != "local-status"
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}", rid) is None
                or rid in {"none", "unknown"} or not isinstance(meta, dict) or meta.get("runtimeId") != rid
                or runtime.get("appVersion") != expected_version or runtime.get("state") != "ready"
                or runtime.get("connectionState") != "connected"
                or not isinstance(graph, dict) or graph.get("state") != "ready"
                or not isinstance(app, dict) or app.get("running") is not True
                or type(app.get("pid")) is not int or app["pid"] != expected_pid):
            return None
        return rid

    first, last = identity(before), identity(after)
    if first is None or last is None:
        return "UNCONFIRMED"
    return "MATCHED_READS" if first == last else "RUNTIME_CHANGED"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exit-code", required=True, type=int)
    args = parser.parse_args()
    print(json.dumps(status_receipt(sys.stdin.buffer.read(_MAX + 1), args.exit_code), sort_keys=True))


if __name__ == "__main__":
    main()
