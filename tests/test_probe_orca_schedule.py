import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from dreaming_slp.store import Store
from scripts.probe_orca_run_snapshot import _bridge_read
from scripts import probe_orca_schedule as probe
from scripts.stage_orca import stage
from tests.test_probe_orca_reopen import denial, result


class ScheduleProbeTests(unittest.TestCase):
    def test_staged_scheduler_is_observed_and_false_history_is_rejected(self):
        for mislabel in (False, True):
            with self.subTest(mislabel=mislabel), TemporaryDirectory() as folder:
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
                    if mislabel and method == probe.HISTORY and row["runs"]:
                        row["runs"][0]["wakeOrigin"] = "unknown"
                    return result(method, row)

                self.assertEqual(probe.inspect_schedule(call, package, data, os.environ, python=sys.executable),
                                 "SCHEDULE_HISTORY_DIVERGED" if mislabel else probe.PASS)
