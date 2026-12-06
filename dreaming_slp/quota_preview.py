"""Show a local Codex quota-policy decision without reserving or switching accounts."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys
import time

from .cockpit import CockpitCandidate, QuotaCache
from .store import Principal, Rejected, Store, canonical


def _pairs(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise Rejected("VALIDATION")
    return data


def _candidates():
    if sys.stdin.isatty():
        raise Rejected("PRIVATE_POLICY_STDIN_REQUIRED")
    raw = sys.stdin.buffer.read(128 * 1024 + 1)
    if len(raw) > 128 * 1024:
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
    parser.add_argument("--check-reservations",action="store_true",help="read recorded leases and migration holds without acquiring")
    args = parser.parse_args()
    try:
        db = args.data / "dreaming-slp.sqlite"
        if not db.is_absolute() or not db.is_file() or db.resolve() != db:
            raise Rejected("QUOTA_STORE_UNAVAILABLE")
        candidates = _candidates()
        actor = Principal("local-quota-preview",frozenset({"quota.plan@quota/human"}))
        cache = QuotaCache(Store(db, initialize=False), initialize=False)
        now = int(time.time())
        if args.check_reservations:
            decision, lease_evaluation = cache.preview_observed_reservations(
                actor,"human",candidates,model=args.model,now=now)
        else:
            decision = cache.preview_selection(actor,"human",candidates,model=args.model,now=now)
            lease_evaluation = "NOT_RUN"
        print(canonical({"ok":True,"result":{"mode":"CACHE_PREVIEW_ONLY","selectedAlias":decision.account,
                         "state":decision.state,"reasons":[{"alias":alias,"reason":reason}
                                                          for alias,reason in decision.reasons],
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
