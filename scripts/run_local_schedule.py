"""Scoped local CLI for a host-owned schedule (no external network or model calls)."""
import argparse
import json
from pathlib import Path
import sys
import time

# A checked-out source tree and a stage copy both put their Python package on an explicit path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dreaming_slp.automation import Daily
from dreaming_slp.kernel import identifier
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal, Rejected


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--trigger", required=True)
    parser.add_argument("--bot", required=True)
    parser.add_argument("--at", type=int, default=None, help="UTC epoch seconds; defaults to current UTC time")
    sub = parser.add_subparsers(dest="command", required=True)
    calendar = sub.add_parser("daily")
    calendar.add_argument("--timezone", default="UTC")
    calendar.add_argument("--hour", required=True, type=int)
    calendar.add_argument("--minute", default=0, type=int)
    calendar.add_argument("--missed", choices=("skip","coalesce","catch-up"), default="coalesce")
    tick = sub.add_parser("tick")
    tick.add_argument("--limit", default=20, type=int)
    args = parser.parse_args()
    if not args.data.is_absolute() or not args.data.is_dir():
        parser.error("an existing absolute isolated data directory is required")
    try:
        trigger, bot = identifier(args.trigger), identifier(args.bot)
        now = int(time.time()) if args.at is None else args.at
        runtime = LocalRuntime(args.data / "dreaming-slp.sqlite")
        if args.command == "daily":
            actor = Principal("human",frozenset({"manage@trigger/"+trigger,"wake@bot/"+bot,"bot.read@bot/"+bot}))
            # Refuse to create a schedule for an absent Bot.
            runtime.bots.history(actor,bot)
            next_ticks = runtime.automation.save_schedule(actor,trigger,bot,Daily(args.timezone,args.hour,args.minute,args.missed),now=now)
            result = {"triggerId":trigger,"next":[{"instant":t.instant,"local":t.local} for t in next_ticks]}
        else:
            grants = {f"{operation}@trigger/{trigger}" for operation in ("collect","claim","dispatch")}
            grants |= {"wake@bot/"+bot,"bot.wake@bot/"+bot}
            actor = Principal("scheduler-cli",frozenset(grants))
            result = runtime.tick(actor,trigger,now=now,limit=args.limit)
        print(json.dumps({"ok":True,"result":result},ensure_ascii=False))
    except Rejected as error:
        print(json.dumps({"ok":False,"error":str(error)},ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
