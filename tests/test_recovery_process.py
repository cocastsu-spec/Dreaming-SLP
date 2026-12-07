"""Hard process death tests with a separate durable fixture side effect."""
from contextlib import closing
import json
from dataclasses import asdict
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

from dreaming_slp.effects import Claim, Effects
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


_CHILD = r"""
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3, sys, time

from dreaming_slp.effects import Effects
from dreaming_slp.store import Principal, Store

root, stream, phase, name = sys.argv[1:]
root = Path(root)
actor = Principal(name, frozenset({"dispatch@" + stream}))
effects = Effects(Store(root / "kernel.sqlite"))
if phase == "race":
    (root / (name + ".ready")).touch()
    deadline = time.monotonic() + 10
    while not (root / (name + ".go")).exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("fixture barrier")
        time.sleep(0.01)
claim = effects.claim(actor, stream, kinds=("launch",))
record = {"claim": asdict(claim) if claim else None, "phase": phase}
if phase != "race":
    assert claim
    if phase != "before_send":
        with closing(sqlite3.connect(root / "receiver.sqlite")) as receiver, receiver:
            # Allow duplicates: the count is independent of the sender's journal.
            receiver.execute("INSERT INTO received VALUES (?)", (claim.effect_id,))
        if phase == "after_ack":
            with closing(sqlite3.connect(root / "receiver.sqlite")) as receiver, receiver:
                record["ack"] = receiver.execute("SELECT COUNT(*) FROM received WHERE id=?",
                                                 (claim.effect_id,)).fetchone()[0] == 1
file = root / (name + ".json")
temp = file.with_suffix(".tmp")
temp.write_text(json.dumps(record), encoding="utf-8")
temp.replace(file)
if phase != "race":
    while True:
        time.sleep(1)
"""


class RecoveryProcessTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="SLP recovery fixture ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "kernel.sqlite")
        with closing(sqlite3.connect(self.root / "receiver.sqlite")) as db, db:
            db.execute("CREATE TABLE received (id TEXT NOT NULL)")

    def command(self, run, actor, action, seq, payload):
        principal = Principal(actor,frozenset({action + "@run/" + run}))
        return Kernel(self.store).command(principal,run,action,
            {"version":seq,"generation":1,"key":action,"payload":payload})

    def allocate(self, run):
        self.command(run,"person","CreateRun",0,{"lead":"lead","supervisor":"super","objective":"fixture"})
        self.command(run,"lead","AddTask",1,{"taskId":"T","criteria":["check"],
                     "contract":{"goal":"fixture","scope":"local","output":"receipt"}})
        return self.command(run,"lead","Assign",2,{"taskId":"T","peer":"peer","reviewer":"review",
                            "worktree":"worktree-" + run})["effectId"]

    def child(self, run, phase, name):
        process = subprocess.Popen([sys.executable,"-B","-c",_CHILD,str(self.root),"run/"+run,phase,name],
            cwd=Path(__file__).resolve().parent.parent,stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.addCleanup(self.reap,process)
        return process

    @staticmethod
    def reap(process):
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)

    def wait_for_file(self, process, dest):
        deadline = time.monotonic()+10
        while time.monotonic()<deadline:
            if dest.exists():
                return
            if process.poll() is not None:
                break
            time.sleep(0.02)
        self.fail(f"Worker failed to reach checkpoint: {dest.name}, exit {process.poll()}")

    def checkpoint(self, process, name):
        dest = self.root / (name + ".json")
        self.wait_for_file(process,dest)
        return json.loads(dest.read_text(encoding="utf-8"))

    @staticmethod
    def recovery_actor(run):
        return Principal("recovery",frozenset({f"dispatch@run/{run}",f"recover@run/{run}"}))

    def external_count(self, effect_id):
        with closing(sqlite3.connect(self.root / "receiver.sqlite")) as db, db:
            return db.execute("SELECT COUNT(*) FROM received WHERE id=?", (effect_id,)).fetchone()[0]

    def test_kill_before_send_after_send_and_after_ack_never_replays(self):
        for i, phase in enumerate(("before_send","after_send","after_ack")):
            with self.subTest(phase=phase):
                run = f"R{i}"
                effect_id = self.allocate(run)
                process = self.child(run,phase,phase)
                observed = self.checkpoint(process,phase)
                self.assertEqual(observed["claim"]["effect_id"],effect_id)
                self.assertEqual(observed.get("ack"),True if phase=="after_ack" else None)
                self.assertIsNone(process.poll())
                self.reap(process)
                self.assertNotEqual(process.returncode,0)

                restarted = Effects(Store(self.root / "kernel.sqlite"))
                actor = self.recovery_actor(run)
                self.assertIsNone(restarted.claim(actor,"run/"+run))
                claim = Claim(**observed["claim"])
                self.assertEqual(restarted.quarantine_orphan(actor,claim),"uncertain")
                with self.assertRaisesRegex(Rejected,"NEEDS_RECONCILIATION"):
                    restarted.confirm(actor,claim,"applied")
                self.assertIsNone(restarted.claim(actor,"run/"+run))
                self.assertEqual(self.external_count(effect_id),int(phase!="before_send"))

    def test_two_processes_contend_for_one_claim_and_other_run_can_continue(self):
        effect_id = self.allocate("race")
        first = self.child("race","race","worker-a")
        second = self.child("race","race","worker-b")
        workers = [(first,"worker-a"),(second,"worker-b")]
        for process, name in workers:
            self.wait_for_file(process,self.root/(name+".ready"))
        for _, name in workers:
            (self.root/(name+".go")).touch()
        records = [self.checkpoint(process,name) for process,name in workers]
        self.assertEqual(first.wait(timeout=10),0)
        self.assertEqual(second.wait(timeout=10),0)
        claim, = [record["claim"] for record in records if record["claim"] is not None]
        self.assertEqual(claim["effect_id"], effect_id)
        recovered = Effects(Store(self.root / "kernel.sqlite"))
        self.assertEqual(recovered.quarantine_orphan(self.recovery_actor("race"),Claim(**claim)),"uncertain")
        self.assertIsNone(recovered.claim(self.recovery_actor("race"),"run/race"))
        other_id = self.allocate("independent")
        other = self.child("independent","race","worker-independent")
        self.wait_for_file(other,self.root/"worker-independent.ready")
        (self.root/"worker-independent.go").touch()
        self.assertEqual(self.checkpoint(other,"worker-independent")["claim"]["effect_id"],other_id)
        self.assertEqual(other.wait(timeout=10),0)

    def test_run_stop_survives_restart_and_fences_pending_launch(self):
        effect_id = self.allocate("stopped")
        self.command("stopped","lead","StopRun",3,{})
        process = self.child("stopped","race","after-stop")
        self.wait_for_file(process,self.root/"after-stop.ready")
        (self.root/"after-stop.go").touch()
        self.assertIsNone(self.checkpoint(process,"after-stop")["claim"])
        self.assertEqual(process.wait(timeout=10),0)
        self.assertEqual(self.external_count(effect_id),0)
        restarted = Store(self.root/"kernel.sqlite")
        reader = Principal("reader",frozenset({"read@run/stopped"}))
        self.assertTrue(restarted.snapshot(reader,"run/stopped")["state"]["stopped"])
