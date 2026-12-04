from datetime import datetime, timezone
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest

from dreaming_slp.bots import Bots
from dreaming_slp.store import Principal, Store


class ScheduleCLITest(unittest.TestCase):
    def test_clean_process_schedule_and_tick_use_same_persistent_bot(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = Path(tmp.name).absolute()
        owner = Principal("human",frozenset({"bot.manage@bot/fixture","bot.read@bot/fixture"}))
        store = Store(data/"dreaming-slp.sqlite")
        Bots(store).create(owner,"fixture","local coding objective",budget=1)
        start = int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp())
        def cli(at,*args):
            result = subprocess.run([sys.executable,"scripts/run_local_schedule.py","--data",str(data),
                                    "--trigger","daily","--bot","fixture","--at",str(at),*args],
                                    check=True,capture_output=True,timeout=10)
            return json.loads(result.stdout)["result"]
        next_tick = cli(start,"daily","--hour","12")["next"][0]["instant"]
        first = cli(next_tick,"tick")
        second = cli(next_tick,"tick")
        self.assertEqual(len(first["receipts"]),1)
        self.assertEqual(second["receipts"],[])
        run_id = first["receipts"][0]["runId"]
        self.assertEqual(Bots(store).history(owner,"fixture")["runs"][0]["run"],run_id)
