"""Sanitize one read-only Orca local status observation; never runs Orca."""
import argparse
import json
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exit-code", required=True, type=int)
    args = parser.parse_args()
    print(json.dumps(status_receipt(sys.stdin.buffer.read(_MAX + 1), args.exit_code), sort_keys=True))


if __name__ == "__main__":
    main()
