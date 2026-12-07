"""Show a local Codex quota-policy decision without reserving or switching accounts."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import time

from .cockpit import CockpitCandidate, QuotaCache
from .file_identity import UnsafeSQLiteFiles, checked_sqlite_files
from .store import Principal, Rejected, Store, canonical


def _pairs(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise Rejected("VALIDATION")
    return data


_MAX_POLICY = 128 * 1024


def _policy_file(path):
    # A trusted host may opt in to exactly one private regular file. Do not
    # follow symlinks, hardlinks, mount/junction aliases or named pipes.
    def acceptable(info):
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                not getattr(info,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    try:
        if not path.is_absolute() or path.resolve() != path:
            raise Rejected("QUOTA_POLICY_UNAVAILABLE")
        before = path.lstat()
        if not acceptable(before) or before.st_size > _MAX_POLICY:
            raise Rejected("QUOTA_POLICY_UNAVAILABLE")
        flags = os.O_RDONLY | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_NONBLOCK",0) | getattr(os,"O_BINARY",0)
        with os.fdopen(os.open(path,flags),"rb") as handle:
            taken = os.fstat(handle.fileno())
            if not acceptable(taken) or not os.path.samestat(before,taken):
                raise Rejected("QUOTA_POLICY_UNAVAILABLE")
            raw = handle.read(_MAX_POLICY + 1)
            after = path.lstat()
            if (not acceptable(after) or not os.path.samestat(taken,after) or
                    (taken.st_size,taken.st_mtime_ns) != (after.st_size,after.st_mtime_ns)):
                raise Rejected("QUOTA_POLICY_UNAVAILABLE")
            return raw
    except (OSError, RuntimeError) as error:
        raise Rejected("QUOTA_POLICY_UNAVAILABLE") from error


def _candidates(policy_file):
    if policy_file is not None:
        raw = _policy_file(policy_file)
    else:
        if sys.stdin.isatty():
            raise Rejected("PRIVATE_POLICY_STDIN_REQUIRED")
        raw = sys.stdin.buffer.read(_MAX_POLICY + 1)
    if len(raw) > _MAX_POLICY:
        raise Rejected("VALIDATION")
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)
    if not isinstance(data, list) or len(data) > 30:
        raise Rejected("VALIDATION")
    out = []
    fields = {"alias","accountId","models","priority","authenticated","excluded"}
    for row in data:
        if (not isinstance(row,dict) or set(row) != fields or not isinstance(row["models"],list) or
                len(row["models"]) > 80 or not all(isinstance(item,str) for item in row["models"]) or
                len(set(row["models"])) != len(row["models"])):
            raise Rejected("VALIDATION")
        out.append(CockpitCandidate(row["alias"],row["accountId"],frozenset(row["models"]),
                                   row["priority"],row["authenticated"],row["excluded"]))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data",type=Path,required=True,help="existing isolated Dreaming-SLP data directory")
    parser.add_argument("--model",required=True)
    parser.add_argument("--policy-file",type=Path,help="optional private host-configured policy instead of stdin")
    parser.add_argument("--check-reservations",action="store_true",help="read recorded leases and migration holds without acquiring")
    args = parser.parse_args()
    try:
        try:
            db = checked_sqlite_files(args.data / "dreaming-slp.sqlite")
        except UnsafeSQLiteFiles as exc:
            raise Rejected("QUOTA_STORE_UNAVAILABLE") from exc
        candidates = _candidates(args.policy_file)
        actor = Principal("local-quota-preview",frozenset({"quota.plan@quota/human"}))
        cache = QuotaCache(Store(db, initialize=False), initialize=False)
        now = int(time.time())
        if args.check_reservations:
            (decision,evidence), lease_evaluation = cache.preview_observed_reservations(
                actor,"human",candidates,model=args.model,now=now,include_evidence=True)
        else:
            decision,evidence = cache.preview_selection(actor,"human",candidates,model=args.model,now=now,include_evidence=True)
            lease_evaluation = "NOT_RUN"
        print(canonical({"ok":True,"result":{"mode":"CACHE_PREVIEW_ONLY","selectedAlias":decision.account,
                         "state":decision.state,"reasons":evidence,"evaluatedAt":now,
                         "leaseEvaluation":lease_evaluation,"nativeAuth":"NOT_TESTED","migration":"NOT_RUN"}}))
        return 0
    except Rejected as error:
        print(canonical({"ok":False,"error":str(error)}))
    except (ValueError, TypeError, RecursionError):
        print(canonical({"ok":False,"error":"VALIDATION"}))
    except (OSError, sqlite3.Error):
        print(canonical({"ok":False,"error":"QUOTA_STORE_UNAVAILABLE"}))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
