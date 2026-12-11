"""Hard process death tests with a separate durable fixture side effect."""
from contextlib import closing
import json
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest

from dreaming_slp.checkpoints import Checkpoints
from dreaming_slp.dispatch import Dispatcher, NativeLaunch
from dreaming_slp.effects import Claim, Effects
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store
from scripts.stage_orca import stage


_PACKAGE_ENTRY = r"""
from pathlib import Path
import sys

package = Path(sys.argv.pop(1))
sys.path.insert(0, str(package))
import dreaming_slp.effects, dreaming_slp.dispatch
for module in (dreaming_slp.effects, dreaming_slp.dispatch):
    if not Path(module.__file__).resolve().is_relative_to(package):
        raise RuntimeError("recovery fixture did not use packaged runtime")
"""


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


_REVISION_CHILD = r"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3, sys, time

from dreaming_slp.dispatch import Dispatcher, NativeLaunch
from dreaming_slp.store import Principal, Store

root = Path(sys.argv[1])
host = Principal("adapter", frozenset({
    "dispatch@run/revise", "ConfirmNativeBinding@run/revise", "native.bind@run/revise",
    "native.resolve@run/revise", "native.host@host/local",
}))
dispatcher = Dispatcher(Store(root / "kernel.sqlite"))

def revise(request):
    prior = request["previousTarget"]
    assert request["operation"] == "revise" and request["findings"] == ["correct-value"]
    assert request["attempt"] == 2 and prior["attempt"] == 1
    assert request["peer"] == "peer" and request["worktree"] == "worktree-revise"
    assert prior["agent"] == "fixture-agent" and prior["thread"] == "fixture-thread"
    with closing(sqlite3.connect(root / "receiver.sqlite")) as receiver, receiver:
        receiver.execute("INSERT INTO received VALUES (?)", (request["effectId"],))
    return NativeLaunch(request["effectId"], request["peer"], request["worktree"],
                        "codex", "fixture-thread", True, "local", "paseo", "fixture-agent")

result = dispatcher.launch_once(host, "revise", revise)
assert result["status"] == "applied"
(root / "worktree-revise" / "result.txt").write_bytes(b"value=corrected\n")
temp = root / "revision.tmp"
temp.write_text(json.dumps(result), encoding="utf-8")
temp.replace(root / "revision.json")
# Simulate interruption mid-task before the Peer can submit handback.
while True:
    time.sleep(1)
"""


_RESTORE_CHILD = r"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3, sys, time

from dreaming_slp.dispatch import Dispatcher, NativeLaunch
from dreaming_slp.store import Principal, Rejected, Store

root, name, instance = sys.argv[1:]
root = Path(root)
(root / (name + ".ready")).touch()
deadline = time.monotonic() + 20
while not (root / (name + ".go")).exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("fixture barrier")
    time.sleep(0.01)

actor = Principal(name, frozenset({"dispatch@run/restore", "ConfirmNativeBinding@run/restore"}))

def receiver(request):
    # Independent durable target deliberately permits duplicates.
    with closing(sqlite3.connect(root / "receiver.sqlite")) as db, db:
        db.execute("INSERT INTO received VALUES (?)", (request["effectId"],))
    return NativeLaunch(request["effectId"], request["peer"], request["worktree"],
                        "codex", "fixture-thread", True)

try:
    store = Store(root / "restored.sqlite", initialize=False, expected_instance=instance)
    result = Dispatcher(store).launch_once(actor, "restore", receiver)
except Rejected as exc:
    result = {"status": str(exc)}
temp = root / (name + ".tmp")
temp.write_text(json.dumps(result), encoding="utf-8")
temp.replace(root / (name + ".json"))
"""


class RecoveryProcessTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="SLP recovery fixture ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        data = self.root / "stage-data"
        data.mkdir(mode=0o700)
        stage(self.root / "staged plugin",data,Path(sys.executable))
        self.package = self.root / "staged plugin" / "runtime"
        self.store = Store(self.root / "kernel.sqlite")
        with closing(sqlite3.connect(self.root / "receiver.sqlite")) as db, db:
            db.execute("CREATE TABLE received (id TEXT NOT NULL)")

    def command(self, run, actor, action, seq, payload):
        principal = Principal(actor,frozenset({action + "@run/" + run}))
        return Kernel(self.store).command(principal,run,action,
            {"version":seq,"generation":1,"key":f"{action}-{seq}","payload":payload})

    def allocate(self, run):
        self.command(run,"person","CreateRun",0,{"lead":"lead","supervisor":"super","objective":"fixture"})
        self.command(run,"lead","AddTask",1,{"taskId":"T","criteria":["check"],
                     "contract":{"goal":"fixture","scope":"local","output":"receipt"}})
        return self.command(run,"lead","Assign",2,{"taskId":"T","peer":"peer","reviewer":"review",
                            "worktree":"worktree-" + run})["effectId"]

    def packaged_child(self, script, *args):
        process = subprocess.Popen(
            [sys.executable,"-I","-B","-X","utf8","-c",_PACKAGE_ENTRY+script,str(self.package),
             str(self.root),*args],
            cwd=self.root,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
        )
        self.addCleanup(self.reap,process)
        return process

    def child(self, run, phase, name):
        return self.packaged_child(_CHILD,"run/"+run,phase,name)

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

    def test_revision_worker_death_preserves_diff_binding_and_prior_review(self):
        run = "revise"
        base = self.root / "base"
        base.mkdir()
        hooks = self.root / "empty-hooks"
        hooks.mkdir()
        workspace = self.root / "worktree-revise"
        tracked = workspace / "result.txt"

        def git(*args, cwd=workspace):
            return subprocess.run(["git", "-c", "core.autocrlf=false", "-c",
                                   f"core.hooksPath={hooks.as_posix()}", *args], cwd=cwd,
                                  check=True, capture_output=True, timeout=15).stdout

        git("init", "--quiet", cwd=base)
        (base / "result.txt").write_bytes(b"value=initial\n")
        git("add", "--", "result.txt", cwd=base)
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Fixture", cwd=base)
        git("worktree", "add", "--quiet", "--detach", str(workspace), "HEAD", cwd=base)
        first_digest = sha256(tracked.read_bytes()).hexdigest()
        self.allocate(run)
        host = Principal("adapter", frozenset({
            "dispatch@run/revise", "ConfirmNativeBinding@run/revise", "native.bind@run/revise",
            "native.resolve@run/revise", "native.host@host/local", "read@run/revise",
        }))
        pending = Dispatcher(self.store)
        initial = pending.launch_once(host, run, lambda req:
            NativeLaunch(req["effectId"], req["peer"], req["worktree"], "codex",
                         "fixture-thread", True, "local", "paseo", "fixture-agent"))
        self.assertEqual(initial["status"], "applied")
        self.command(run, "peer", "Handback", initial["sequence"],
                     dict(taskId="T", attempt=1, digest=first_digest, evidence=["fixture-result"]))
        self.command(run, "review", "Review", initial["sequence"]+1,
                     dict(taskId="T", attempt=1, digest=first_digest, checks={"check": False},
                          findings=["correct-value"]))
        revision = self.command(run, "lead", "RequestRevision", initial["sequence"]+2,
                                dict(taskId="T", attempt=1, digest=first_digest))
        process = self.packaged_child(_REVISION_CHILD)
        observed = self.checkpoint(process, "revision")
        self.assertIsNone(process.poll())
        self.reap(process)
        self.assertNotEqual(process.returncode, 0)

        self.assertEqual(observed["effectId"], revision["effectId"])
        self.store = Store(self.root / "kernel.sqlite")
        restarted = Dispatcher(self.store)
        self.assertEqual(restarted.launch_once(host, run, lambda _: self.fail("revision replayed")),
                         {"status": "idle"})
        self.assertEqual(self.external_count(revision["effectId"]), 1)
        active = restarted.native.target(host, run, "T")
        self.assertEqual((active.peer, active.worktree, active.thread, active.agent, active.attempt),
                         ("peer", "worktree-revise", "fixture-thread", "fixture-agent", 2))
        diff = git("diff", "--no-ext-diff", "--", "result.txt")
        self.assertIn(b"-value=initial", diff)
        self.assertIn(b"+value=corrected", diff)
        self.assertEqual((base / "result.txt").read_bytes(), b"value=initial\n")
        self.assertEqual(sha256(git("show", ":result.txt")).hexdigest(), first_digest)
        revised_digest = sha256(tracked.read_bytes()).hexdigest()
        self.assertNotEqual(first_digest, revised_digest)
        seq = observed["sequence"]
        self.command(run, "peer", "Handback", seq,
                     dict(taskId="T", attempt=2, digest=revised_digest, evidence=["fixture-result"]))
        with self.assertRaisesRegex(Rejected, "^REJECT_STALE_REVIEW$"):
            Kernel(self.store).command(Principal("review", frozenset({"Review@run/revise"})),
                run, "Review", dict(version=seq+1, generation=1, key="stale-review",
                    payload=dict(taskId="T", attempt=1, digest=first_digest, checks={"check": True})))
        self.command(run, "review", "Review", seq+1,
                     dict(taskId="T", attempt=2, digest=revised_digest, checks={"check": True}))
        self.command(run, "lead", "AcceptTask", seq+2,
                     dict(taskId="T", attempt=2, digest=revised_digest))
        task = self.store.snapshot(host, "run/revise")["state"]["tasks"]["T"]
        self.assertEqual(task["status"], "ACCEPTED")
        self.assertEqual([(item["attempt"], item["digest"], item["review"]["findings"])
                          for item in task["history"]],
                         [(1, first_digest, ["correct-value"]), (2, revised_digest, [])])

    def test_stale_recovery_worker_cannot_send_into_restored_database(self):
        run = "restore"
        copied_effect = self.allocate(run)
        supervisor = Principal("super", frozenset({"read@run/restore"}))
        archivist = Principal("archivist", frozenset({
            "checkpoint.capture@system", "checkpoint.restore@system", "memory.backup@system",
        }))
        source = self.store
        old_instance = source.snapshot(supervisor, "run/restore", include_instance=True)["storeInstance"]
        checkpoints = Checkpoints(source, self.root / "backups")
        checkpoints.capture(archivist, "before-switch")

        def worker(name, instance):
            proc = self.packaged_child(_RESTORE_CHILD,name,instance)
            self.wait_for_file(proc, self.root / (name + ".ready"))
            return proc

        stale = worker("old-worker", old_instance)
        old_host = Principal("old-worker", frozenset({"dispatch@run/restore"}))
        original_claim = Effects(source).claim(old_host, "run/restore")
        self.assertEqual(original_claim.effect_id, copied_effect)
        destination = self.root / "restored.sqlite"
        report = checkpoints.restore(archivist, "before-switch", destination=destination)
        self.assertEqual(report["effectsNeedingReview"], 1)
        self.store = Store(destination)
        new_instance = self.store.snapshot(supervisor, "run/restore",
                                           include_instance=True)["storeInstance"]
        self.assertNotEqual(old_instance, new_instance)
        with self.assertRaisesRegex(Rejected, "^STORE_INSTANCE_CHANGED$"):
            Effects(self.store).confirm(old_host, original_claim, "applied", expected_instance=old_instance)

        # Only a freshly authorized, unrelated Task may dispatch after restore.
        self.command(run, "lead", "AddTask", 3, dict(taskId="fresh", criteria=["check"],
            contract={"goal": "fixture", "scope": "local", "output": "receipt"}))
        fresh = self.command(run, "lead", "Assign", 4, dict(taskId="fresh", peer="fresh-peer",
                             reviewer="review", worktree="fresh-worktree"))["effectId"]
        contenders = [(name, worker(name, new_instance)) for name in ("new-a", "new-b")]
        # The stale worker wakes while the new Task is dispatchable, not after it was consumed.
        (self.root / "old-worker.go").touch()
        self.assertEqual(self.checkpoint(stale, "old-worker"), {"status": "STORE_INSTANCE_CHANGED"})
        self.assertEqual(stale.wait(timeout=10), 0)
        self.assertEqual(self.external_count(fresh), 0)

        for name, _ in contenders:
            (self.root / (name + ".go")).touch()
        results = [self.checkpoint(proc, name) for name, proc in contenders]
        self.assertEqual(sorted(r["status"] for r in results), ["applied", "idle"])
        self.assertEqual([r["effectId"] for r in results if r["status"] == "applied"], [fresh])
        self.assertEqual([proc.wait(timeout=10) for _, proc in contenders], [0, 0])
        self.assertEqual(self.external_count(fresh), 1)
        self.assertEqual(self.external_count(copied_effect), 0)
        self.assertEqual(source.snapshot(supervisor, "run/restore")["sequence"], 3)
        with self.store.read_snapshot() as db:
            self.assertEqual(dict(db.execute("SELECT id,state FROM effects")),
                             {copied_effect: "uncertain", fresh: "applied"})
