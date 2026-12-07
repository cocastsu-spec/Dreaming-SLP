from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import time
from threading import Barrier
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dreaming_slp.automation import OwnedTarget
from dreaming_slp.checkpoints import Checkpoints
from dreaming_slp.kernel import Kernel
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal, Rejected
from scripts.stage_orca import stage


class LocalEventRuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = self.root / "state"
        self.data.mkdir()
        self.path = self.data / "dreaming-slp.sqlite"
        self.now = 2_000_000_000
        self.owner = Principal("owner", frozenset({
            "manage@trigger/listener","subscribe@source/fixture-source",
            "bot.manage@bot/B","wake@bot/B","bot.manage@bot/other","wake@bot/other",
        }))
        self.producer = Principal("fixture-source", frozenset({"ingress@trigger/listener"}))
        self.worker = Principal("worker", frozenset({
            "claim@trigger/listener","dispatch@trigger/listener","read@trigger/listener","wake@bot/B","bot.wake@bot/B",
        }))
        self.runtime = LocalRuntime(self.path)
        self.runtime.bots.create(self.owner,"B","synthetic local event",budget=2)
        self.runtime.bots.create(Principal("neighbor",frozenset({"bot.manage@bot/other"})),
                                 "other","synthetic neighbor",budget=2)
        self.target = OwnedTarget("owner","B","local_event",1)

    def subscribe(self, actor=None, bot="B"):
        self.runtime.automation.save_local_subscription(actor or self.owner,"listener",bot,
            "fixture-source","fixture.completed",now=self.now)

    def receive(self, event="event-1", generation=1, *, actor=None, kind="fixture.completed", app=None):
        return (app or self.runtime).automation.receive_local_event(actor or self.producer,"listener",
            event,kind,now=self.now+1,generation=generation)

    def test_bound_ingress_persists_before_dispatch_and_replay_survives_worker_race(self):
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.subscribe(Principal("owner",self.owner.grants - {"subscribe@source/fixture-source"}))
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.subscribe(bot="other")
        self.subscribe()
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.receive(actor=Principal("different-source",self.producer.grants))
        with self.assertRaisesRegex(Rejected,"^INVALID_DELIVERY$"):
            self.receive(kind="fixture.unexpected")
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            self.receive(generation=2)
        accepted = self.receive()
        self.assertEqual((accepted["authVerdict"],accepted["status"],accepted["runId"]),("internal","pending",None))
        self.assertNotIn("event-1",accepted["eventKey"])
        reopened = LocalRuntime(self.path)
        self.assertEqual(self.receive(app=reopened),accepted)
        with self.assertRaisesRegex(Rejected,"^LOCAL_EVENT_TARGET_REQUIRED$"):
            reopened.automation.claim(self.worker,"listener",now=self.now+1)
        with self.assertRaisesRegex(Rejected,"^LOCAL_EVENT_TARGET_MISMATCH$"):
            reopened.drain_local_events(self.worker,"listener",OwnedTarget("owner","other","local_event",1),now=self.now+1)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            reopened.drain_local_events(Principal("worker",self.worker.grants-{"bot.wake@bot/B"}),
                                        "listener",self.target,now=self.now+1)

        barrier = Barrier(2)
        workers = [reopened,LocalRuntime(self.path)]
        def drain(app):
            barrier.wait(timeout=5)
            return app.drain_local_events(self.worker,"listener",self.target,now=self.now+1)

        with ThreadPoolExecutor(2) as pool:
            receipts = [row for result in pool.map(drain,workers) for row in result]
        receipt, = receipts
        self.assertEqual(receipt["wakeId"],accepted["wakeId"])
        self.assertEqual(self.receive(app=LocalRuntime(self.path)),receipt)
        self.assertEqual(receipt["status"],"woken")
        with self.runtime.store.read_snapshot() as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT bot,run FROM bot_wakes")],[("B",receipt["runId"])])

    def test_pause_and_restore_fence_the_prior_generation(self):
        self.subscribe()
        self.receive()
        claim = self.runtime.automation.claim(self.worker,"listener",now=self.now+1,expected_target=self.target)
        actor = Principal("owner",frozenset({"checkpoint.capture@system","checkpoint.restore@system","memory.backup@system"}))
        checkpoints = Checkpoints(self.runtime.store,self.root/"backups")
        checkpoints.capture(actor,"event")

        disabled = self.runtime.automation.set_enabled(self.owner,"listener",False,now=self.now+2,expected_generation=1)
        self.assertEqual(disabled["generation"],2)
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            self.runtime.deliver_wake(self.worker,claim,now=self.now+2,expected_target=self.target)
        with self.assertRaisesRegex(Rejected,"^TRIGGER_PAUSED$"):
            self.receive(generation=2)

        with patch("dreaming_slp.checkpoints.time.time",return_value=self.now+3):
            proof = checkpoints.restore(actor,"event",destination=self.root/"restored.sqlite")
        self.assertEqual(proof["localSubscriptionsPaused"],1)
        restored = LocalRuntime(self.root/"restored.sqlite")
        state = restored.automation.trigger_status(self.worker,"listener")
        self.assertFalse(state["enabled"])
        self.assertGreater(state["generation"],2)
        resumed = restored.automation.set_enabled(self.owner,"listener",True,now=self.now+4,
                                                  expected_generation=state["generation"])
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            self.receive(app=restored)
        with restored.store.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bot_wakes").fetchone()[0],0)
            self.assertEqual(tuple(db.execute("SELECT state,suppress_reason FROM automation_occurrences").fetchone()),
                             ("suppressed","restore-fenced"))
            epoch = db.execute("SELECT epoch FROM bot_profiles WHERE id='B'").fetchone()[0]
        restored.bots.set_enabled(self.owner,"B",True,expected_epoch=epoch)
        generation = resumed["generation"]
        self.assertEqual(self.receive(generation=generation,app=restored)["status"],"suppressed")
        self.assertEqual(self.receive("fresh",generation,app=restored)["status"],"pending")
        receipt, = restored.drain_local_events(self.worker,"listener",OwnedTarget("owner","B","local_event",generation),
                                               now=self.now+5)
        self.assertEqual(receipt["status"],"woken")

    def open_source_run(self, owner="owner", run="source-run"):
        kernel = Kernel(self.runtime.store)
        stream = "run/" + run
        version = 0

        def issue(subject, action, **payload):
            nonlocal version
            result = kernel.command(Principal(subject,frozenset({action+"@"+stream})),run,action,
                                    {"version":version,"generation":1,"key":str(version),"payload":payload})
            version = result["sequence"]
            return result

        issue(owner,"CreateRun",lead="lead",supervisor="supervisor",objective="synthetic source")
        return kernel, run, stream, issue

    def complete_source_run(self,kernel,stream,issue,reader):
        issue("lead","AddTask",taskId="T",criteria=["verify"],
              contract={"goal":"check","scope":"local fixture","output":"receipt"})
        issue("lead","Assign",taskId="T",peer="peer",reviewer="reviewer",worktree="fixture-tree")
        issue("adapter","ConfirmNativeBinding",taskId="T",peer="peer",worktree="fixture-tree",
              provider="codex",thread="synthetic-thread",attempt=1)
        digest = "a"*64
        issue("peer","Handback",taskId="T",attempt=1,digest=digest,evidence=["receipt"])
        issue("reviewer","Review",taskId="T",attempt=1,digest=digest,checks={"verify":True})
        issue("lead","AcceptTask",taskId="T",attempt=1,digest=digest)
        candidate = kernel._accepted_digest(self.runtime.store.snapshot(reader,stream)["state"])
        issue("supervisor","VerifyRun",candidate=candidate,checks={"integration":True},evidence=["receipt"])
        self.assertEqual(issue("lead","CompleteRun",candidate=candidate)["data"]["status"],"COMPLETED")

    def test_kernel_completion_is_bound_and_read_from_committed_run(self):
        kernel,run,stream,issue = self.open_source_run()
        event_type = "kernel.run.completed"
        with self.assertRaisesRegex(Rejected,"^VALIDATION$"):
            self.runtime.automation.save_local_subscription(self.owner,"listener","B","fixture-source",
                                                             event_type,now=self.now)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.runtime.automation.save_local_subscription(self.owner,"listener","B","fixture-source",
                                                             event_type,now=self.now,source_run=run)
        reader = Principal("owner",self.owner.grants | {"read@"+stream})
        self.runtime.automation.save_local_subscription(reader,"listener","B","fixture-source",
                                                         event_type,now=self.now,source_run=run)
        observer = Principal(self.producer.subject,self.producer.grants | {"read@"+stream})
        with self.assertRaisesRegex(Rejected,"^KERNEL_EVENT_PROOF_REQUIRED$"):
            self.receive(kind=event_type)
        with self.assertRaisesRegex(Rejected,"^RUN_SOURCE_NOT_COMPLETED$"):
            self.runtime.automation.receive_run_completion(observer,"listener",now=self.now+1,generation=1)

        self.complete_source_run(kernel,stream,issue,reader)

        reopened = LocalRuntime(self.path)
        for unscoped in (self.producer, Principal(self.producer.subject,self.producer.grants | {"read@run/neighbor"})):
            with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
                reopened.automation.receive_run_completion(unscoped,"listener",now=self.now+2,generation=1)
        accepted = reopened.automation.receive_run_completion(observer,"listener",now=self.now+2,generation=1)
        self.assertEqual(accepted["status"],"pending")
        receipt, = reopened.drain_local_events(self.worker,"listener",self.target,now=self.now+2)
        self.assertEqual(receipt["status"],"woken")
        self.assertEqual(receipt["wakeId"],accepted["wakeId"])
        self.assertEqual(reopened.automation.receive_run_completion(observer,"listener",now=self.now+3,generation=1),
                         receipt)
        self.assertEqual(reopened.drain_local_events(self.worker,"listener",self.target,now=self.now+3),[])
        with reopened.store.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bot_wakes").fetchone()[0],1)
        history_reader = Principal("owner",frozenset({"bot.read@bot/B"}))
        for panel in (True,False):
            with self.subTest(panel=panel):
                entry, = reopened.bots.history(history_reader,"B",panel_summary=panel)["runs"]
                self.assertEqual((entry["run"],entry["wakeOrigin"]),(receipt["runId"],"local_event"))
                self.assertNotIn("source-run", str(entry))
                self.assertNotIn(accepted["eventKey"],str(entry))

        # A malformed fixture ledger is not acceptable source evidence even when
        # the Run ID and Bot still match.
        with reopened.store.transaction() as db:
            db.execute("UPDATE automation_occurrences SET wake_id=? WHERE run_id=?",
                       ("unmatched-fixture-receipt",receipt["runId"]))
        for panel in (True,False):
            with self.subTest(panel=panel, receipt="unmatched"):
                entry, = reopened.bots.history(history_reader,"B",panel_summary=panel)["runs"]
                self.assertEqual(entry["wakeOrigin"],"unknown")

    def test_staged_cli_arms_and_observes_only_the_exact_owned_pair(self):
        _,run,_,_ = self.open_source_run()
        human = Principal("human",frozenset({"bot.manage@bot/cli-bot"}))
        self.runtime.bots.create(human,"cli-bot","synthetic",budget=2)
        staged = self.root / "Gói thử"
        stage(staged,self.data,Path(sys.executable))
        script = staged/"runtime"/"scripts"/"run_local_schedule.py"
        entry = [sys.executable,"-B","-E","-s","-X","utf8",str(script),"--data",str(self.data),
                 "--trigger","completion-private"]

        def cli(action,*,bot="cli-bot",source=run,generation=1,wanted=0,extra=(),wait=None):
            args = ["--source-run",source]
            if action=="observe-completion":
                args += ["--generation",str(generation)]
                if wait is not None:
                    args += ["--wait",str(wait)]
            result = subprocess.run([*entry,"--bot",bot,*extra,action,*args],capture_output=True,timeout=15)
            self.assertEqual((result.returncode,result.stderr),(wanted,b""))
            self.assertFalse(any(value in result.stdout for value in
                                 (b"completion-private",b"cli-bot",b"source-run",b"wakeId",b"runId")))
            return json.loads(result.stdout)

        self.assertEqual(cli("arm-completion",wanted=2),{"ok":False,"error":"SCOPE_DENIED"})
        # Create an owned Run through Kernel only; nothing changes ownership of the other Run.
        kernel,owned,owned_scope,owned_issue = self.open_source_run(owner="human",run="cli-run")
        self.assertEqual(cli("arm-completion",source=owned),
                         {"ok":True,"result":{"status":"ARMED","generation":1}})
        self.assertEqual(cli("observe-completion",source=owned,wanted=2),
                         {"ok":False,"error":"RUN_SOURCE_NOT_COMPLETED"})
        self.assertEqual(cli("observe-completion",source=owned,wanted=2,wait=1),
                         {"ok":False,"error":"COMPLETION_WAIT_TIMEOUT"})
        self.assertEqual(cli("observe-completion",source=owned,wanted=2,wait=3601),
                         {"ok":False,"error":"VALIDATION"})
        self.assertEqual(cli("observe-completion",wanted=2,wait=10),{"ok":False,"error":"SCOPE_DENIED"})
        self.assertEqual(cli("observe-completion",bot="B",source=owned,wanted=2,wait=10),
                         {"ok":False,"error":"LOCAL_EVENT_TARGET_MISMATCH"})
        self.assertEqual(cli("observe-completion",source=owned,generation=2,wanted=2,wait=10),
                         {"ok":False,"error":"STALE_GENERATION"})
        self.assertEqual(cli("observe-completion",source=owned,wanted=2,extra=("--at","100")),
                         {"ok":False,"error":"VALIDATION"})

        # This fixture marks the first actual wait, so the independent
        # observer must start before the Kernel commits the source completion.
        marker = self.root / "observer-ready"
        shim = """import pathlib,runpy,sys,time
marker=pathlib.Path(sys.argv.pop(1))
sys.argv.pop(0)
sleep=time.sleep
def marked_sleep(seconds):
    marker.touch()
    return sleep(seconds)
time.sleep=marked_sleep
runpy.run_path(sys.argv[0],run_name='__main__')
"""
        flags, script_and_args = entry[:6], entry[6:]
        cmd = [*flags,"-c",shim,str(marker),*script_and_args,"--bot","cli-bot",
               "observe-completion","--source-run",owned,"--generation","1","--wait","10"]
        with subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as process:
            try:
                deadline = time.monotonic()+8
                while not marker.exists() and process.poll() is None and time.monotonic()<deadline:
                    time.sleep(0.05)
                self.assertTrue(marker.is_file())
                with self.runtime.store.read_snapshot() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM bot_wakes").fetchone()[0],0)
                self.complete_source_run(kernel,owned_scope,owned_issue,
                                         Principal("human",frozenset({"read@"+owned_scope})))
                stdout,stderr = process.communicate(timeout=12)
                self.assertEqual((process.returncode,stderr),(0,b""))
                self.assertEqual(json.loads(stdout),{"ok":True,"result":{"status":"woken","newRuns":1}})
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()

        self.assertEqual(cli("observe-completion",source=owned),{"ok":True,"result":{"status":"woken","newRuns":0}})
        with self.runtime.store.read_snapshot() as db:
            self.assertEqual([tuple(row) for row in db.execute("SELECT bot,count(*) FROM bot_wakes GROUP BY bot")],
                             [("cli-bot",1)])
