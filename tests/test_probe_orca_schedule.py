import os
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from dreaming_slp.store import Store
from scripts.probe_orca_run_snapshot import _bridge_read
from scripts import probe_orca_schedule as probe
from scripts.stage_orca import stage
from tests.test_probe_orca_reopen import denial, result


class ScheduleProbeTests(unittest.TestCase):
    def test_staged_scheduler_is_observed_and_false_history_is_rejected(self):
        scenarios = {
            "normal": probe.PASS,
            "wrong_history": "SCHEDULE_HISTORY_DIVERGED",
            "early_stderr": "SCHEDULE_TICK_EARLY_STDERR",
            "due_timeout": "SCHEDULE_TICK_DUE_TIMEOUT",
            "due_stdout": "SCHEDULE_TICK_DUE_INVALID_RESPONSE",
            "replay_exit": "SCHEDULE_TICK_REPLAY_EXIT",
        }
        for scenario, expected in scenarios.items():
            with self.subTest(scenario=scenario), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                data, package = root / "test-data", root / "package"
                data.mkdir()
                stage(package, data, Path(sys.executable))
                store = Store(data / "dreaming-slp.sqlite")
                with store.read_snapshot() as db:
                    instance = store.instance(db)
                bots = []

                def call(method, payload):
                    if method == "dreaming.bots":
                        return result(method, bots)
                    if method == "dreaming.ackBotCreate":
                        return result(method, True)
                    stem = method.removeprefix("dreaming.")
                    operation = stem[:1].upper() + stem[1:]
                    if method == "dreaming.botCreate":
                        bot = str(uuid4())
                        bots.append(bot)
                        body = {**payload, "storeInstance": instance}
                    else:
                        bot = payload["bot"]
                        body = {key:value for key,value in payload.items() if key != "bot"}
                    grant = "bot.read" if method == probe.HISTORY else "bot.manage"
                    reply = _bridge_read(package, data, os.environ, bot, "human", grant, operation,
                                         body, python=sys.executable, stream_kind="bot")
                    if not reply["ok"]:
                        return denial(method, reply["error"])
                    row = reply["result"]
                    if scenario == "wrong_history" and method == probe.HISTORY and row["runs"]:
                        row["runs"][0]["wakeOrigin"] = "unknown"
                    return result(method, row)

                run = subprocess.run
                ticks = []

                def observe(argv, **kwargs):
                    if Path(argv[6]).name != "run_local_schedule.py":
                        return run(argv, **kwargs)
                    ticks.append(argv)
                    if scenario == "early_stderr" and len(ticks) == 2:
                        return subprocess.CompletedProcess(argv, 0, b"{}", b"private test diagnostic")
                    if scenario == "due_timeout" and len(ticks) == 3:
                        raise subprocess.TimeoutExpired(argv, 10, stderr=b"private test diagnostic")
                    if scenario == "due_stdout" and len(ticks) == 3:
                        return subprocess.CompletedProcess(argv, 0, b"bad private response", b"")
                    if scenario == "replay_exit" and len(ticks) == 4:
                        return subprocess.CompletedProcess(argv, 2, b"{}", b"")
                    return run(argv, **kwargs)

                with patch.object(subprocess, "run", side_effect=observe):
                    self.assertEqual(probe.inspect_schedule(call, package, data, os.environ, python=sys.executable),
                                     expected)
                self.assertEqual(len(ticks), {
                    "normal": 4, "wrong_history": 3, "early_stderr": 2,
                    "due_timeout": 3, "due_stdout": 3, "replay_exit": 4,
                }[scenario])
