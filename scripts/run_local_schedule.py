"""Scoped local CLI for a host-owned schedule (no external network or model calls)."""
import argparse
import json
from pathlib import Path
import sys
import time

# A checked-out source tree and a stage copy both put their Python package on an explicit path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dreaming_slp.automation import Automation, Daily, preview_schedule
from dreaming_slp.bots import Bots
from dreaming_slp.kernel import identifier
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal, Rejected, Store


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path)
    parser.add_argument("--trigger")
    parser.add_argument("--bot")
    parser.add_argument("--at", type=int, default=None, help="UTC epoch seconds; defaults to current UTC time")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "daily"):
        calendar = sub.add_parser(name)
        calendar.add_argument("--timezone", default="UTC")
        calendar.add_argument("--hour", required=True, type=int)
        calendar.add_argument("--minute", default=0, type=int)
        calendar.add_argument("--missed", choices=("skip","coalesce","catch-up"), default="coalesce")
        if name == "preview":
            calendar.add_argument("--count", default=5, type=int)
    sub.add_parser("status")
    for name in ("pause", "resume"):
        toggle = sub.add_parser(name)
        toggle.add_argument("--generation", required=True, type=int)
    tick = sub.add_parser("tick")
    tick.add_argument("--limit", default=20, type=int)
    args = parser.parse_args()
    now = int(time.time()) if args.at is None else args.at
    try:
        if args.command in ("preview", "daily"):
            rule = Daily(args.timezone,args.hour,args.minute,args.missed)
        if args.command == "preview":
            ticks = preview_schedule(rule,now,count=args.count)
            result = {"timezone":rule.timezone,"missed":rule.missed,
                      "next":[{"instant":t.instant,"local":t.local} for t in ticks]}
            print(json.dumps({"ok":True,"result":result},ensure_ascii=False))
            return 0
        if args.data is None or not args.data.is_absolute() or not args.data.is_dir():
            parser.error("an existing absolute isolated data directory is required")
        trigger, bot = identifier(args.trigger), identifier(args.bot)
        db_path = args.data / "dreaming-slp.sqlite"
        if not db_path.is_file() or db_path.resolve() != db_path:
            raise Rejected("SCHEDULE_STORE_UNAVAILABLE")
        store = Store(db_path)
        automation = Automation(store)
        if args.command == "daily":
            actor = Principal("human",frozenset({"manage@trigger/"+trigger,"wake@bot/"+bot,"bot.read@bot/"+bot}))
            # Refuse to create a schedule for an absent Bot.
            Bots(store).history(actor,bot)
            ticks = automation.save_schedule(actor,trigger,bot,rule,now=now)
            result = {"triggerId":trigger,"next":[{"instant":t.instant,"local":t.local} for t in ticks]}
        else:
            owner = Principal("human",frozenset({"read@trigger/"+trigger,"manage@trigger/"+trigger}))
            status = automation.trigger_status(owner,trigger)
            # The target is immutable. Reject a wrong argument before claiming or advancing the cursor.
            if status["targetBot"] != bot or status["kind"] != "schedule":
                raise Rejected("SCHEDULE_TARGET_MISMATCH")
            if args.command == "status":
                result = status
            elif args.command in {"pause","resume"}:
                result = automation.set_enabled(owner,trigger,args.command=="resume",now=now,
                                                       expected_generation=args.generation)
            else:
                grants = {f"{operation}@trigger/{trigger}" for operation in ("collect","claim","dispatch")}
                grants |= {"wake@bot/"+bot,"bot.wake@bot/"+bot}
                actor = Principal("scheduler-cli",frozenset(grants))
                result = LocalRuntime(db_path).tick(actor,trigger,now=now,limit=args.limit)
        print(json.dumps({"ok":True,"result":result},ensure_ascii=False))
    except Rejected as error:
        print(json.dumps({"ok":False,"error":str(error)},ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
