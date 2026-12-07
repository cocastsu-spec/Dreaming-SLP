"""Scoped local CLI for a host-owned schedule (no external network or model calls)."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sqlite3
import sys
import time

# A checked-out source tree and a stage copy both put their Python package on an explicit path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dreaming_slp.automation import Automation, Daily, OwnedTarget, preview_schedule
from dreaming_slp.bots import Bots
from dreaming_slp.file_identity import UnsafeSQLiteFiles, checked_sqlite_files
from dreaming_slp.kernel import identifier
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal, Rejected, Store

_LOCAL_COMPLETION_SOURCE = "kernel-completion-cli"


def exact_trigger(automation, trigger, bot, *, kind):
    bot = identifier(bot)
    owner = Principal("human",frozenset({"read@trigger/"+trigger,"manage@trigger/"+trigger}))
    with automation.store.read_snapshot() as db:
        status = automation.trigger_status(owner,trigger,owner_only=True,connection=db)
        if status["targetBot"] != bot or status["kind"] != kind:
            raise Rejected("SCHEDULE_TARGET_MISMATCH" if kind == "schedule" else "WEBHOOK_TARGET_MISMATCH")
        if Bots._profile(db,bot)["owner"] != owner.subject:
            raise Rejected("SCOPE_DENIED")
    return owner, status


def tick_exact(runtime, trigger, bot, now, limit):
    owner,status = exact_trigger(runtime.automation,trigger,bot,kind="schedule")
    grants = {f"{operation}@trigger/{trigger}" for operation in ("collect","claim","dispatch")}
    grants |= {"wake@bot/"+bot,"bot.wake@bot/"+bot}
    actor = Principal("scheduler-cli",frozenset(grants))
    return runtime.tick(actor,trigger,now=now,limit=limit,
                        expected_target=OwnedTarget(owner.subject,bot,"schedule",status["generation"]))


def batch_sweep(runtime, targets, now, limit, *, private_output=False):
    results = []
    for index, (trigger,bot) in enumerate(targets, 1):
        key = {"target":index} if private_output else {"triggerId":trigger}
        try:
            outcome = tick_exact(runtime,trigger,bot,now,limit)
        except Rejected as error:
            if str(error)=="STORE_INSTANCE_CHANGED":
                raise
            results.append({**key,"ok":False,"error":str(error)})
            continue
        run_ids = [row["runId"] for row in outcome["receipts"] if row["runId"] is not None]
        result = {**key,"ok":True,"statuses":[row["status"] for row in outcome["receipts"]]}
        if private_output:
            result["wokenCount"] = len(run_ids)
        else:
            result.update(collected=outcome["collected"],runIds=run_ids)
        results.append(result)
    return {"ok":all(row["ok"] for row in results),"result":{"targets":results}}


def pin_runtime(db_path):
    checked_sqlite_files(db_path)
    existing = Store(db_path,initialize=False)
    with existing.read_snapshot() as db:
        instance = existing.instance(db)
    return LocalRuntime(db_path,expected_store_instance=instance)


def toggle_exact(automation, trigger, bot, enabled, *, now, generation):
    owner, _ = exact_trigger(automation,trigger,bot,kind="schedule")
    actor = Principal(owner.subject,frozenset({"bot.manage@bot/"+bot}))
    return automation.set_bot_schedule_enabled(actor,bot,trigger,enabled,now=now,
                                               expected_generation=generation)


def arm_completion(runtime, trigger, bot, run, now):
    owner = Principal("human",frozenset({"manage@trigger/"+trigger,"bot.manage@bot/"+bot,
        "wake@bot/"+bot,"read@run/"+run,"subscribe@source/"+_LOCAL_COMPLETION_SOURCE}))
    runtime.automation.save_local_subscription(owner,trigger,bot,_LOCAL_COMPLETION_SOURCE,
                                                "kernel.run.completed",now=now,source_run=run)
    return {"status":"ARMED","generation":1}


def observe_completion(runtime, trigger, bot, run, generation, now):
    target = OwnedTarget("human",bot,"local_event",generation)
    observer = Principal(_LOCAL_COMPLETION_SOURCE,frozenset({"ingress@trigger/"+trigger,"read@run/"+run}))
    accepted = runtime.automation.receive_run_completion(observer,trigger,now=now,generation=generation,
                                                          expected_target=target)
    worker = Principal(_LOCAL_COMPLETION_SOURCE,frozenset({"claim@trigger/"+trigger,"dispatch@trigger/"+trigger,
                                                          "wake@bot/"+bot,"bot.wake@bot/"+bot}))
    receipts = runtime.drain_local_events(worker,trigger,target,now=now,limit=1)
    return {"status":receipts[0]["status"] if receipts else accepted["status"],
            "newRuns":sum(receipt["runId"] is not None for receipt in receipts)}


def wait_for_completion(runtime, trigger, bot, run, generation, wait_seconds):
    """Foreground only. Retry a not-yet-complete Run or a live pending wake."""
    deadline = time.monotonic() + wait_seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Rejected("COMPLETION_WAIT_TIMEOUT")
        checked_sqlite_files(runtime.store.path)
        try:
            observed = observe_completion(runtime,trigger,bot,run,generation,int(time.time()))
        except Rejected as error:
            if str(error) != "RUN_SOURCE_NOT_COMPLETED":
                raise
        else:
            if observed["status"] not in {"pending","claimed"}:
                return observed
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(1,remaining))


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
    sub.add_parser("due",help="read-only preview of the selected schedule's collection policy")
    for name in ("pause", "resume"):
        toggle = sub.add_parser(name)
        toggle.add_argument("--generation", required=True, type=int)
    tick = sub.add_parser("tick")
    tick.add_argument("--limit", default=20, type=int)
    webhook = sub.add_parser("drain-webhook",help="drain already verified events for one owned local webhook")
    webhook.add_argument("--limit",default=10,type=int)
    arm = sub.add_parser("arm-completion",help="bind one owned open Run and one owned Bot")
    arm.add_argument("--source-run",required=True)
    observe = sub.add_parser("observe-completion",help="check and dispatch one authorized Kernel completion")
    observe.add_argument("--source-run",required=True)
    observe.add_argument("--generation",required=True,type=int)
    observe.add_argument("--wait",type=int,default=0,metavar="SECONDS",
                         help="foreground wait of up to 3600 seconds; 0 checks once")
    batch = sub.add_parser("tick-many",help="one bounded sweep over explicitly listed local schedules")
    batch.add_argument("--target",action="append",nargs=2,required=True,metavar=("TRIGGER","BOT"))
    batch.add_argument("--limit",default=10,type=int,help="maximum claims per schedule, 1 to 20")
    watch = sub.add_parser("watch",help="foreground loop over explicitly listed local schedules")
    watch.add_argument("--target",action="append",nargs=2,required=True,metavar=("TRIGGER","BOT"))
    watch.add_argument("--limit",default=10,type=int)
    watch.add_argument("--interval",type=int,default=30,help="seconds between sweeps, 1 to 300")
    watch.add_argument("--cycles",type=int,default=0,help="0 runs until interrupted; 1 to 1000 is a bounded check")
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
        db_path = args.data / "dreaming-slp.sqlite"
        if args.command in ("tick-many","watch"):
            targets = args.target
            if args.bot is not None or args.trigger is not None or not 1 <= len(targets) <= 20 or not 1 <= args.limit <= 20:
                raise Rejected("VALIDATION")
            for trigger,bot in targets:
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}",trigger):
                    raise Rejected("VALIDATION")
                identifier(bot)
            if len({trigger for trigger, _ in targets}) != len(targets):
                raise Rejected("DUPLICATE_TARGET")
            if args.command == "tick-many":
                report = batch_sweep(pin_runtime(db_path),targets,now,args.limit)
                print(json.dumps(report,ensure_ascii=False))
                return 0 if report["ok"] else 2
            if args.at is not None or not 1 <= args.interval <= 300 or not 0 <= args.cycles <= 1000:
                raise Rejected("VALIDATION")
            runtime = pin_runtime(db_path)
            cycle, all_ok = 0, True
            try:
                while not args.cycles or cycle < args.cycles:
                    checked_sqlite_files(db_path)
                    cycle += 1
                    report = batch_sweep(runtime,targets,int(time.time()),args.limit,private_output=True)
                    all_ok = all_ok and report["ok"]
                    print(json.dumps({**report,"cycle":cycle},ensure_ascii=False),flush=True)
                    if not args.cycles or cycle < args.cycles:
                        time.sleep(args.interval)
            except KeyboardInterrupt:
                return 130
            return 0 if all_ok else 2
        trigger, bot = args.trigger, identifier(args.bot)
        if not isinstance(trigger,str):
            raise Rejected("VALIDATION")
        if args.command in {"status","due"}:
            checked_sqlite_files(db_path)
            reader = Automation(Store(db_path,initialize=False),initialize=False)
            if args.command == "status":
                _, result = exact_trigger(reader,trigger,bot,kind="schedule")
            else:
                actor = Principal("human",frozenset({"read@trigger/"+trigger}))
                result = reader.inspect_due(actor,trigger,bot,now=now)
            print(json.dumps({"ok":True,"result":result},ensure_ascii=False))
            return 0
        runtime = pin_runtime(db_path)
        automation = runtime.automation
        if args.command in {"arm-completion","observe-completion"}:
            if args.at is not None:
                raise Rejected("VALIDATION")
            run = identifier(args.source_run)
            if args.command == "arm-completion":
                result = arm_completion(runtime,trigger,bot,run,now)
            else:
                if not 0 <= args.wait <= 3600:
                    raise Rejected("VALIDATION")
                if args.wait:
                    try:
                        result = wait_for_completion(runtime,trigger,bot,run,args.generation,args.wait)
                    except KeyboardInterrupt:
                        return 130
                else:
                    result = observe_completion(runtime,trigger,bot,run,args.generation,now)
        elif args.command == "drain-webhook":
            if args.at is not None or not 1 <= args.limit <= 20:
                raise Rejected("VALIDATION")
            owner,status = exact_trigger(automation,trigger,bot,kind="webhook")
            actor = Principal("webhook-cli",frozenset({"claim@trigger/"+trigger,"dispatch@trigger/"+trigger,
                                                      "wake@bot/"+bot,"bot.wake@bot/"+bot}))
            receipts = runtime.drain_webhook(actor,trigger,bot,now=int(time.time()),limit=args.limit,
                         expected_target=OwnedTarget(owner.subject,bot,"webhook",status["generation"]))
            result = {"processed":len(receipts),"statuses":dict(Counter(row["status"] for row in receipts))}
        elif args.command == "daily":
            actor = Principal("human",frozenset({"bot.manage@bot/"+bot}))
            plan = automation.plan_bot_schedule(actor,bot,trigger,rule,now=now)
            automation.plan_bot_schedule(actor,bot,trigger,rule,now=now,expected_plan=plan["plan"])
            result = {"triggerId":trigger,"next":[{"instant":t["instant"],"local":t["local"]} for t in plan["ticks"]]}
        else:
            if args.command in {"pause","resume"}:
                result = toggle_exact(automation,trigger,bot,args.command=="resume",
                                      now=now,generation=args.generation)
            else:
                result = tick_exact(runtime,trigger,bot,now,args.limit)
        print(json.dumps({"ok":True,"result":result},ensure_ascii=False))
    except Rejected as error:
        print(json.dumps({"ok":False,"error":str(error)},ensure_ascii=False))
        return 2
    except (OSError,sqlite3.Error,UnsafeSQLiteFiles):
        print(json.dumps({"ok":False,"error":"SCHEDULE_STORE_UNAVAILABLE"}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
