"""Trusted operator entry point for one read of cached Cockpit quota."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dreaming_slp.cockpit import CockpitQuota, QuotaCache
from dreaming_slp.store import Principal, Rejected, Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path, help="existing isolated Dreaming-SLP data directory")
    parser.add_argument("--cockpit", required=True, type=Path, help="absolute path to the approved Cockpit CLI binary")
    parser.add_argument("--home", required=True, type=Path, help="same-user home for the running Cockpit profile")
    parser.add_argument("--alias", required=True, help="stable, non-sensitive account label")
    args = parser.parse_args()
    try:
        db_path = args.data / "dreaming-slp.sqlite"
        if not args.data.is_absolute() or not db_path.is_file() or db_path.resolve() != db_path:
            raise Rejected("QUOTA_STORE_UNAVAILABLE")
        if sys.stdin.isatty():
            raise Rejected("ACCOUNT_ID_STDIN_REQUIRED")
        raw_id = sys.stdin.buffer.read(185)
        if len(raw_id) > 182:
            raise Rejected("VALIDATION")
        try:
            account_ref = raw_id.removesuffix(b"\n").removesuffix(b"\r").decode("ascii")
        except UnicodeError:
            raise Rejected("VALIDATION") from None
        probe = CockpitQuota((str(args.cockpit),), directory=args.data, home=args.home)
        store = Store(db_path, initialize=False)
        with store.read_snapshot() as db:
            instance = store.instance(db)
        started_ns = time.time_ns()
        receipt = probe.read(account_ref, alias=args.alias)
        now = int(time.time())
        result = receipt.summary(now=now)
        writer = Principal("cockpit-quota-cli", frozenset({"quota.write@quota/human"}))
        # A response from before restore cannot confirm or invalidate the new store.
        cache = QuotaCache(Store(db_path, initialize=False, expected_instance=instance))
        # One validated window can be recorded, but neither the panel nor
        # account policy should treat it as a complete observation.
        if result["state"] not in {"available", "partial"}:
            cache.record_check_failure(writer,"human",alias=args.alias,account_id=account_ref,
                                       started_ns=started_ns,state=result["state"])
            print(json.dumps({"ok":False, "result":result}))
            return 2
        cache.record(writer, "human", receipt, now=now, started_ns=started_ns)
        print(json.dumps({"ok":True, "result":result}))
        return 0
    except Rejected as error:
        print(json.dumps({"ok":False, "error":str(error)}))
    except (OSError, sqlite3.Error):
        print(json.dumps({"ok":False, "error":"QUOTA_STORE_UNAVAILABLE"}))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
