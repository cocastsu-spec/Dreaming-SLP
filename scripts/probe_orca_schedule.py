"""Confirm a saved Orca schedule dispatches exactly one local Bot wake."""
from datetime import datetime, timezone
import json
import subprocess

from .probe_orca_run_snapshot import PYTHON, _result, _RUN, worker_denied

PASS = "TEST_LOCAL_SCHEDULE_WAKE_OBSERVED"
HISTORY = "dreaming.botHistory"
PREVIEW = "dreaming.botSchedulePreview"
SAVE = "dreaming.botScheduleSave"
TRIGGER = "orca-ci-daily"


class TickFailure(ValueError):
    """Carries a fixed diagnostic label, never subprocess output."""


def inspect_schedule(call, directory, data, env, *, python=None):
    phase = "SETUP"

    def read(method, body):
        return _result(call(method, body), method)

    def create(name):
        bot = read("dreaming.botCreate", {"objective": name, "budget": 2})["botId"]
        if not isinstance(bot, str) or not _RUN.fullmatch(bot) or read("dreaming.ackBotCreate", {"bot": bot}) is not True:
            raise ValueError("Unconfirmed test Bot")
        return bot

    def history(bot):
        row = read(HISTORY, {"bot": bot})
        if row.get("botId") != bot:
            raise ValueError("Wrong Bot history")
        return row

    def tick(stage, bot, instant, *, code=0):
        script = directory / "runtime" / "scripts" / "run_local_schedule.py"
        label = "SCHEDULE_TICK_" + stage
        try:
            result = subprocess.run([str(PYTHON if python is None else python), "-B", "-E", "-s", "-X", "utf8",
                                     str(script), "--data", str(data), "--bot", bot, "--trigger", TRIGGER,
                                     "--at", str(instant), "tick"], env=env, capture_output=True, timeout=10)
        except subprocess.TimeoutExpired:
            raise TickFailure(label + "_TIMEOUT") from None
        except (OSError, subprocess.SubprocessError):
            raise TickFailure(label + "_PROCESS") from None
        if result.returncode != code:
            raise TickFailure(label + "_EXIT")
        if result.stderr:
            raise TickFailure(label + "_STDERR")
        try:
            if not 0 < len(result.stdout) <= 32768:
                raise ValueError
            response = json.loads(result.stdout)
            if not isinstance(response, dict):
                raise ValueError
            return response
        except (ValueError, RecursionError):
            raise TickFailure(label + "_INVALID_RESPONSE") from None

    try:
        if read("dreaming.bots", {}) != []:
            return "SCHEDULE_PROFILE_NOT_EMPTY"
        a, b = create("Synthetic scheduled Bot A"), create("Synthetic neighboring Bot B")
        if a == b:
            return "SCHEDULE_BOTS_NOT_DISTINCT"
        before_a, before_b = history(a), history(b)
        if any(v["schedules"] or v["runs"] or v["consumed"] for v in (before_a, before_b)):
            return "SCHEDULE_BASELINE_DIVERGED"
        phase = "SAVE"
        hour = (datetime.now(timezone.utc).hour + 6) % 24
        request = {"bot": a, "storeInstance": before_a["storeInstance"], "triggerId": TRIGGER, "timezone": "UTC", "hour": hour, "minute": 15, "missed": "skip"}
        preview = read(PREVIEW, request)
        if preview["status"] != "PREVIEW" or preview["triggerId"] != TRIGGER or history(a) != before_a:
            return "SCHEDULE_PREVIEW_MUTATED"
        instant = preview["ticks"][0]["instant"]
        if (type(instant) is not int or not 0 < instant - int(datetime.now(timezone.utc).timestamp()) < 86400
                or datetime.fromtimestamp(instant, timezone.utc).strftime("%H:%M:%S") != f"{hour:02}:15:00"):
            return "SCHEDULE_TICK_UNCONFIRMED"
        save = {**request, "plan": preview["plan"]}
        if (not worker_denied(call(SAVE, {**save, "bot": b}), SAVE, "SCHEDULE_PREVIEW_CHANGED")
                or read(SAVE, save) != {"status": "SAVED", "triggerId": TRIGGER}
                or read(SAVE, save) != {"status": "ALREADY_SAVED", "triggerId": TRIGGER}):
            return "SCHEDULE_SAVE_DIVERGED"
        if [row["triggerId"] for row in history(a)["schedules"]] != [TRIGGER] or history(b) != before_b:
            return "SCHEDULE_SAVE_SCOPE_DIVERGED"
        phase = "DISPATCH"
        if (tick("WRONG_BOT", b, instant, code=2) != {"ok": False, "error": "SCHEDULE_TARGET_MISMATCH"}
                or tick("EARLY", a, instant - 1) != {"ok": True, "result": {"triggerId": TRIGGER, "collected": 0, "receipts": []}}):
            return "SCHEDULE_SCOPE_OR_EARLY_TICK_DIVERGED"
        response = tick("DUE", a, instant)
        receipts = response["result"]["receipts"]
        if response["ok"] is not True or response["result"]["collected"] != 1 or len(receipts) != 1:
            return "SCHEDULE_WAKE_COUNT_DIVERGED"
        run = receipts[0]["runId"]
        if receipts[0]["status"] != "woken" or not isinstance(run, str) or not run:
            return "SCHEDULE_WAKE_UNCONFIRMED"
        phase = "HISTORY"
        after = history(a)
        if (after["consumed"] != 1 or after["runCount"] != 1 or
                after["runs"] != [{"run": run, "epoch": 1, "wakeOrigin": "schedule", "phase": "OPEN"}]
                or history(b) != before_b):
            return "SCHEDULE_HISTORY_DIVERGED"
        if (tick("REPLAY", a, instant) != {"ok": True, "result": {"triggerId": TRIGGER, "collected": 0, "receipts": []}}
                or history(a) != after or history(b) != before_b):
            return "SCHEDULE_REPLAY_DIVERGED"
        return PASS
    except TickFailure as error:
        return str(error)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, subprocess.SubprocessError):
        return "SCHEDULE_" + phase + "_FAILED"
