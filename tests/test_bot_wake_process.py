"""Prove a packaged Bot wake's commit survives loss of its caller's receipt."""
from contextlib import ExitStack
from pathlib import Path
import json
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest import TestCase

from dreaming_slp.bots import Bots
from dreaming_slp.store import Principal, Store
from scripts.stage_orca import stage


_CHILD = r"""
from pathlib import Path
import json
import sys
import time

package, db, root = map(Path,sys.argv[1:4])
name = sys.argv[4]
sys.path.insert(0, str(package))
from dreaming_slp import bots
from dreaming_slp.store import Principal, Store
assert Path(bots.__file__).resolve().is_relative_to(package)
(root / (name + ".ready")).touch()
deadline = time.monotonic() + 15
gate = "committed" if name == "other-channel" else "start"
while not (root / gate).exists():
    if time.monotonic() > deadline:
        raise RuntimeError("fixture barrier")
    time.sleep(0.02)
actor = Principal("fixture-owner",frozenset({"bot.wake@bot/fixture"}))
receipt = bots.Bots(Store(db)).wake(actor,"fixture","shared-event",epoch=1,now=1,expires=10)
if name == "no-ack":
    (root / "committed").touch()
    while True:
        time.sleep(1)
else:
    print(json.dumps(receipt),flush=True)
"""


class PackagedBotWakeRecovery(TestCase):
    @staticmethod
    def reap(process):
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()

    def wait_for(self, marker, process):
        deadline = time.monotonic() + 15
        while not marker.exists():
            self.assertIsNone(process.poll(), "fixture child exited before its barrier")
            self.assertLess(time.monotonic(),deadline,"fixture barrier timed out")
            time.sleep(0.02)

    def test_concurrent_callers_share_one_wake_after_commit_without_ack(self):
        with TemporaryDirectory(prefix="Bot wake proof ") as folder:
            root = Path(folder).resolve()
            data = root / "data"
            data.mkdir(mode=0o700)
            stage(root/"staged plugin",data,Path(sys.executable))
            package = root/"staged plugin"/"runtime"
            db = data/"dreaming-slp.sqlite"
            runtime = Bots(Store(db))
            owner = Principal("fixture-owner",frozenset({"bot.manage@bot/fixture","bot.read@bot/fixture"}))
            runtime.create(owner,"fixture","Disposable fixture Bot",budget=2)
            self.assertEqual(runtime.history(owner,"fixture")["runs"],[])

            def child(name):
                process = subprocess.Popen(
                    [sys.executable,"-I","-B","-X","utf8","-c",_CHILD,str(package),str(db),str(root),name],
                    cwd=data,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                )
                return process

            with ExitStack() as cleanup:
                lost = child("no-ack")
                cleanup.callback(self.reap,lost)
                other = child("other-channel")
                cleanup.callback(self.reap,other)
                self.wait_for(root/"no-ack.ready",lost)
                self.wait_for(root/"other-channel.ready",other)
                (root/"start").touch()
                self.wait_for(root/"committed",lost)
                lost.kill()
                raw, _ = lost.communicate(timeout=5)
                self.assertNotEqual(lost.returncode,0)
                self.assertEqual(raw,b"")
                raw, _ = other.communicate(timeout=10)
                self.assertEqual(other.returncode,0)
                receipt = json.loads(raw)

                replay = child("fresh-replay")
                cleanup.callback(self.reap,replay)
                raw, _ = replay.communicate(timeout=10)
                self.assertEqual(replay.returncode,0)
                self.assertEqual(json.loads(raw),receipt)
            restarted = Bots(Store(db))
            history = restarted.history(owner,"fixture")
            self.assertEqual(history["consumed"],1)
            self.assertEqual([row["run"] for row in history["runs"]],[receipt["runId"]])
            with restarted.store.read_snapshot() as snapshot:
                self.assertEqual(snapshot.execute("SELECT count(*) FROM bot_wakes").fetchone()[0],1)
                self.assertEqual(snapshot.execute("SELECT count(*) FROM aggregates").fetchone()[0],1)
