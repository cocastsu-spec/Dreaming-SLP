from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import perf_counter_ns
import tempfile
import unittest
from unittest.mock import patch

from dreaming_slp.dispatch import Dispatcher, NativeConfiguredProfile, NativeLaunch, NativePeerStop, NativeStop, NativeTargetStop
from dreaming_slp.evaluation import TraceBuffer
from dreaming_slp.kernel import Kernel
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.bridge import dispatch
from dreaming_slp.store import Principal, Rejected, Store


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)/"db.sqlite"
        self.store = Store(self.path)
        self.kernel = Kernel(self.store)
        self.host = Principal("adapter",frozenset({"ConfirmNativeBinding@run/R","ConfirmRunStop@run/R","ConfirmPeerStop@run/R","dispatch@run/R","read@run/R"}))
        self.send("human","CreateRun",0,lead="lead",supervisor="super",objective="fixture")
        self.send("lead","AddTask",1,taskId="job",criteria=["fixture"],contract={"goal":"run","scope":"local","output":"receipt"})
        self.assignment=self.send("lead","Assign",2,taskId="job",peer="peer",reviewer="review",worktree="box")

    def send(self,name,command,version,**payload):
        return self.kernel.command(Principal(name,frozenset({command+"@run/R"})),"R",command,
                                   {"version":version,"generation":1,"key":str(version),"payload":payload})

    @staticmethod
    def launch(req, worktree=None):
        return NativeLaunch(req["effectId"],req["peer"],worktree or req["worktree"],"codex","thread",True)

    def test_exact_readback_attaches_real_kernel_state_and_receipt_together(self):
        dispatcher = Dispatcher(self.store)
        result = dispatcher.launch_once(self.host,"R",self.launch)
        self.assertEqual(result["status"],"applied")
        self.assertEqual(dispatcher.launch_once(self.host,"R",self.launch)["status"],"idle")
        task=self.store.snapshot(self.host,"run/R")["state"]["tasks"]["job"]
        self.assertEqual((task["status"],task["binding"]["thread"]),("IN_PROGRESS","thread"))

    def test_restart_skips_superseded_unsent_launch_and_serves_next_task(self):
        # An old host bound the first Task without consuming its outbox row.
        self.send("adapter","ConfirmNativeBinding",3,taskId="job",peer="peer",worktree="box",
                  provider="codex",thread="existing",attempt=1)
        self.send("lead","AddTask",4,taskId="next",criteria=["fixture"],
                  contract={"goal":"next","scope":"local","output":"receipt"})
        next_assignment = self.send("lead","Assign",5,taskId="next",peer="other",reviewer="review",worktree="box2")
        observed = []
        def launch(request):
            observed.append(request["taskId"])
            return self.launch(request)
        restarted = Dispatcher(Store(self.path))
        result = restarted.launch_once(self.host,"R",launch)
        self.assertEqual((result["status"],result["effectId"]),("applied",next_assignment["effectId"]))
        self.assertEqual(observed,["next"])
        with self.store.read_snapshot() as db:
            first = db.execute("SELECT state,claim FROM effects WHERE id=?",(self.assignment["effectId"],)).fetchone()
            self.assertEqual(tuple(first),("fenced",None))
        self.assertEqual(restarted.launch_once(self.host,"R",launch),{"status":"idle"})
        head = self.store.snapshot(self.host,"run/R")["state"]
        self.assertEqual(head["tasks"]["job"]["binding"]["thread"],"existing")

    def test_local_runtime_correlates_exact_dispatch_effect_and_tolerates_trace_failure(self):
        runtime = LocalRuntime(self.path)
        viewer = Principal("viewer",frozenset({"trace.read@run/R"}))
        reply = runtime.dispatcher.launch_once(self.host,"R",self.launch)
        receipt, = runtime.telemetry.query(viewer,"R", task="job", attempt=1,
                                           generation=1, operation=reply["effectId"])
        self.assertEqual((receipt["kind"],receipt["outcome"]),("effect","confirmed"))
        self.assertEqual(runtime.telemetry.query(viewer,"R",generation=2,operation=reply["effectId"]),[])
        self.assertEqual(runtime.telemetry.metrics(viewer,"R")["usage"]["observations"],0)
        self.assertNotIn("thread",repr(receipt))
        self.send("lead","StopPeer",4,taskId="job",peer="peer",attempt=1)
        def readback(req):
            return NativePeerStop(req["effectId"],req["peer"],req["worktree"],req["attempt"],req["binding"],True)
        with patch.object(runtime.telemetry,"emit",side_effect=OSError("exporter offline")):
            stop = runtime.dispatcher.stop_peer_once(self.host,"R",readback)
        self.assertEqual(stop["status"],"applied")
        self.assertEqual(runtime.dispatcher.stop_peer_once(self.host,"R",readback)["status"],"idle")
        self.assertEqual(self.store.snapshot(self.host,"run/R")["state"]["tasks"]["job"]["status"],"STOPPED")

    def test_peer_stop_telemetry_is_scoped_and_never_implies_a_latency(self):
        runtime = LocalRuntime(self.path)
        viewer = Principal("viewer",frozenset({"trace.read@run/R"}))
        runtime.dispatcher.launch_once(self.host,"R",self.launch)
        self.send("lead","StopPeer",4,taskId="job",peer="peer",attempt=1)

        def readback(req):
            return NativePeerStop(req["effectId"],req["peer"],req["worktree"],req["attempt"],req["binding"],True)

        reply = runtime.dispatcher.stop_peer_once(self.host,"R",readback)
        self.assertEqual(reply["status"],"applied")
        self.assertEqual(runtime.dispatcher.stop_peer_once(self.host,"R",readback)["status"],"idle")
        receipt, = runtime.telemetry.query(viewer,"R",task="job",attempt=1,generation=1,
                                           operation=reply["effectId"])
        self.assertEqual((receipt["kind"],receipt["outcome"],receipt["latency_ms"]),("stop","confirmed",None))
        self.assertEqual(runtime.telemetry.query(viewer,"R",attempt=2,operation=reply["effectId"]),[])
        self.assertEqual(runtime.telemetry.metrics(viewer,"R")["stopLatency"],
                         dict(unit="ms",observations=1,known=0,unknown=1,p50=None,p95=None))

    def test_exporter_outage_does_not_block_exact_peer_stop_with_twenty_assignments(self):
        self.exercise_exporter_outage()

    def exercise_exporter_outage(self):
        """Run the same 20-Peer fixture for correctness and optional measurements."""
        buffer = TraceBuffer(capacity=8)
        dispatcher = Dispatcher(self.store, telemetry=buffer)
        viewer = Principal("trace-reader", frozenset({"trace.read@run/R","trace.export@run/R"}))
        operator = Principal("operator", frozenset({"trace.health@telemetry"}))
        for index in range(19):
            task = f"task-{index}"
            version = 3 + index * 2
            self.send("lead","AddTask",version,taskId=task,criteria=["fixture"],
                      contract={"goal":"run","scope":"local","output":"receipt"})
            self.send("lead","Assign",version+1,taskId=task,peer=f"peer-{index}",reviewer="review",
                      worktree=f"box-{index}")

        entered, release = Event(), Event()

        def offline_sink(_):
            entered.set()
            if not release.wait(15):
                raise TimeoutError("fixture did not release exporter")
            raise OSError("fixture exporter offline")

        def do_operational_work():
            def launch(req):
                return NativeLaunch(req["effectId"],req["peer"],req["worktree"],"codex",
                                    "fixture-" + req["peer"],True)
            for _ in range(20):
                self.assertEqual(dispatcher.launch_once(self.host,"R",launch)["status"],"applied")
            head = self.store.snapshot(self.host,"run/R")
            start_ns = perf_counter_ns()
            self.send("lead","StopPeer",head["sequence"],taskId="job",peer="peer",attempt=1)

            def stop(req):
                self.assertEqual((req["peer"],req["worktree"],req["attempt"]),("peer","box",1))
                return NativePeerStop(req["effectId"],req["peer"],req["worktree"],
                                      req["attempt"],req["binding"],True)

            receipt = dispatcher.stop_peer_once(self.host,"R",stop)
            return receipt, perf_counter_ns() - start_ns

        with ThreadPoolExecutor(max_workers=2) as pool:
            exporter = pool.submit(buffer.export,viewer,"R",candidate="a"*40,sink=offline_sink)
            try:
                self.assertTrue(entered.wait(5))
                receipt, stop_ns = pool.submit(do_operational_work).result(timeout=8)
                self.assertFalse(exporter.done())
                self.assertEqual(receipt["status"],"applied")
                state = Store(self.path).snapshot(self.host,"run/R")["state"]
                self.assertFalse(state["stopped"])
                self.assertEqual(state["tasks"]["job"]["status"],"STOPPED")
                self.assertEqual(sum(task["status"]=="IN_PROGRESS" for task in state["tasks"].values()),19)
                self.assertEqual(buffer.health(operator),{"size":8,"capacity":8,"dropped":13})
                trace, = buffer.query(viewer,"R",task="job",attempt=1,generation=1,operation=receipt["effectId"])
                self.assertEqual((trace["kind"],trace["outcome"],trace["latency_ms"]),("stop","confirmed",None))
            finally:
                release.set()
            with self.assertRaisesRegex(OSError,"^fixture exporter offline$"):
                exporter.result(timeout=5)
        restarted = Dispatcher(Store(self.path),telemetry=buffer)
        self.assertEqual(restarted.stop_peer_once(self.host,"R",lambda _:self.fail("replayed Stop"))["status"],"idle")
        return stop_ns

    def test_unverified_peer_stop_telemetry_does_not_count_as_confirmed(self):
        runtime = LocalRuntime(self.path)
        viewer = Principal("viewer",frozenset({"trace.read@run/R"}))
        runtime.dispatcher.launch_once(self.host,"R",self.launch)
        self.send("lead","StopPeer",4,taskId="job",peer="peer",attempt=1)
        reply = runtime.dispatcher.stop_peer_once(self.host,"R",lambda req:
            NativePeerStop(req["effectId"],req["peer"],req["worktree"],2,req["binding"],True))
        self.assertEqual(reply["status"],"uncertain")
        receipt, = runtime.telemetry.query(viewer,"R",task="job",attempt=1,generation=1,
                                           operation=reply["effectId"])
        self.assertEqual((receipt["kind"],receipt["outcome"],receipt["latency_ms"]),("stop","unknown",None))
        self.assertEqual(runtime.telemetry.metrics(viewer,"R")["stopLatency"]["observations"],0)
        self.assertEqual(self.store.snapshot(self.host,"run/R")["state"]["tasks"]["job"]["status"],"STOPPING")

    def test_foreign_readback_is_never_promoted_and_never_replayed(self):
        runtime = LocalRuntime(self.path)
        result=runtime.dispatcher.launch_once(self.host,"R",lambda r:self.launch(r,"foreign"))
        self.assertEqual(result["status"],"uncertain")
        viewer = Principal("viewer",frozenset({"trace.read@run/R"}))
        self.assertEqual(runtime.telemetry.query(viewer,"R",operation=result["effectId"])[0]["outcome"],"unknown")
        timeline=dispatch(Store(self.path),self.host,{"schemaVersion":1,"stream":"run/R",
            "operation":"AttemptTimeline","body":{"taskId":"job","attempt":1}})
        self.assertEqual(timeline["currentUncertainOperations"],["launch"])
        self.assertNotIn(result["effectId"],repr(timeline))
        self.assertNotIn("foreign",repr(timeline))
        task=self.store.snapshot(self.host,"run/R")["state"]["tasks"]["job"]
        self.assertIsNone(task["binding"])
        self.assertEqual(Dispatcher(Store(self.path)).launch_once(self.host,"R",self.launch)["status"],"idle")

    def test_stop_during_native_launch_refuses_a_late_binding(self):
        def stop_while_launching(req):
            self.send("human","StopRun",3)
            return self.launch(req)
        result=Dispatcher(self.store).launch_once(self.host,"R",stop_while_launching)
        self.assertEqual(result["status"],"uncertain")
        state=self.store.snapshot(self.host,"run/R")["state"]
        self.assertTrue(state["stopped"])
        self.assertIsNone(state["tasks"]["job"]["binding"])


    def test_launch_consumer_never_claims_an_effect_for_the_stop_adapter(self):
        self.send("human","StopRun",3)
        dispatcher=Dispatcher(self.store)
        self.assertEqual(dispatcher.launch_once(self.host,"R",self.launch)["status"],"idle")
        stop=dispatcher.effects.claim(self.host,"run/R",kinds=("stop",))
        self.assertEqual(stop.payload["kind"],"stop")


    def test_stop_acknowledges_only_exact_expected_peer_set(self):
        dispatcher=Dispatcher(self.store)
        self.send("human","StopRun",3)
        reply=dispatcher.stop_once(self.host,"R",lambda r:NativeStop(r["effectId"],r["peers"],True))
        self.assertEqual(reply["status"],"applied")
        state=self.store.snapshot(self.host,"run/R")["state"]
        self.assertEqual(state["stopReceipt"]["status"],"STOPPED")

    def test_peer_stop_claim_from_old_store_is_not_sent_or_mutated(self):
        dispatcher = Dispatcher(self.store)
        self.send("lead","StopPeer",3,taskId="job",peer="peer",attempt=1)
        restorer = Principal("restorer",frozenset({"checkpoint.restore@system"}))
        claim = dispatcher.effects.claim

        def claim_then_restore(*args, **kwargs):
            found = claim(*args, **kwargs)
            self.store.rotate_restored_instance(restorer)
            return found

        calls = []
        with patch.object(dispatcher.effects,"claim",side_effect=claim_then_restore):
            result = dispatcher.stop_peer_once(self.host,"R",lambda req: calls.append(req["effectId"]))
        self.assertEqual(calls,[])
        self.assertEqual(result["status"],"uncertain")
        state = self.store.snapshot(self.host,"run/R")["state"]
        self.assertEqual(state["tasks"]["job"]["status"],"STOPPING")
        with self.store.read_snapshot() as db:
            effect = db.execute("SELECT state FROM effects WHERE id=?",(result["effectId"],)).fetchone()
            self.assertEqual(effect["state"],"claimed")

    def test_run_stop_late_ack_does_not_write_into_replacement_store(self):
        dispatcher = Dispatcher(self.store)
        self.send("human","StopRun",3)
        restorer = Principal("restorer",frozenset({"checkpoint.restore@system"}))
        calls = []

        def native(req):
            calls.append(req["effectId"])
            self.store.rotate_restored_instance(restorer)
            return NativeStop(req["effectId"],req["peers"],True)

        result = dispatcher.stop_once(self.host,"R",native)
        self.assertEqual(result["status"],"uncertain")
        self.assertEqual(calls,[result["effectId"]])
        self.assertEqual(self.store.snapshot(self.host,"run/R")["state"]["stopReceipt"]["status"],"STOPPING")
        with self.store.read_snapshot() as db:
            effect = db.execute("SELECT state FROM effects WHERE id=?",(result["effectId"],)).fetchone()
            self.assertEqual(effect["state"],"claimed")

    def test_native_stop_confirmations_cannot_bypass_claim_and_readback(self):
        dispatcher = Dispatcher(self.store)
        self.send("human", "StopPeer", 3, taskId="job", peer="peer", attempt=1)
        peer = {"key":"manual", "version":4, "generation":1,
                "payload":{"taskId":"job", "peer":"peer", "attempt":1, "worktree":"box", "binding":None}}
        with self.assertRaisesRegex(Rejected,"UNSUPPORTED"):
            dispatch(self.store,self.host,{"schemaVersion":1,"stream":"run/R","operation":"ConfirmPeerStop","body":peer})
        with self.assertRaisesRegex(Rejected,"NATIVE_STOP_DISPATCH_REQUIRED"):
            self.kernel.command(self.host,"R","ConfirmPeerStop",peer)
        self.assertEqual(self.store.snapshot(self.host,"run/R")["state"]["tasks"]["job"]["status"],"STOPPING")
        self.send("human", "StopRun", 4)
        run = {"key":"manual", "version":5, "generation":2, "payload":{"peers":["peer"]}}
        with self.assertRaisesRegex(Rejected,"NATIVE_STOP_DISPATCH_REQUIRED"):
            self.kernel.command(self.host,"R","ConfirmRunStop",run)
        self.assertEqual(self.store.snapshot(self.host,"run/R")["state"]["stopReceipt"]["status"],"STOPPING")
        self.assertEqual(dispatcher.stop_once(self.host,"R",lambda row:NativeStop(row["effectId"],row["peers"],True))
                         ["status"],"applied")

    def test_wrong_native_stop_receipt_keeps_stop_pending(self):
        dispatcher=Dispatcher(self.store)
        self.send("human","StopRun",3)
        reply=dispatcher.stop_once(self.host,"R",lambda r:NativeStop(r["effectId"],("wrong",),True))
        self.assertEqual(reply["status"],"uncertain")
        self.assertEqual(self.store.snapshot(self.host,"run/R")["state"]["stopReceipt"]["status"],"STOPPING")

    def test_goal_reconciliation_limits_current_task_rows_without_effect_ids(self):
        dispatcher = Dispatcher(self.store)
        for i in reversed(range(21)):
            seq = self.store.snapshot(self.host, "run/R")["sequence"]
            task = f"task-{i:02d}"
            self.send("lead", "AddTask", seq, taskId=task, criteria=["fixture"],
                      contract={"goal": "run", "scope": "local", "output": "receipt"})
            self.send("lead", "Assign", seq+1, taskId=task, peer="peer", reviewer="review",
                      worktree=f"box-{i}")
        effects = [dispatcher.launch_once(self.host, "R", lambda _: None) for _ in range(22)]
        self.assertTrue(all(result["status"] == "uncertain" for result in effects))
        goal = dispatch(self.store, self.host, {"schemaVersion": 1, "stream": "run/R",
                                               "operation": "GoalStatus", "body": {}})
        self.assertEqual(goal["uncertainEffectCount"], 22)
        self.assertEqual(goal["reconciliation"], [
            {"taskId": task, "operation": "launch", "attempt": 1}
            for task in ["job", *(f"task-{i:02d}" for i in range(19))]
        ])
        self.assertFalse(any(result["effectId"] in str(goal) for result in effects))
        self.send("human", "StopRun", goal["sequence"])
        stop = dispatcher.stop_once(self.host, "R", lambda _: None)
        self.assertEqual(stop["status"], "uncertain")
        current = self.kernel.goal_progress(self.host, "R")
        self.assertEqual(current["uncertainEffectCount"], 1)
        self.assertEqual(current["reconciliation"], [
            {"taskId": None, "operation": "stop", "attempt": None},
        ])

    def test_stop_one_peer_does_not_fence_a_second_launch(self):
        self.send("lead","AddTask",3,taskId="two",criteria=["fixture"],contract={"goal":"run","scope":"local","output":"receipt"})
        self.send("lead","Assign",4,taskId="two",peer="other",reviewer="review",worktree="other-tree")
        request=self.send("human","StopPeer",5,taskId="job",peer="peer",attempt=1)
        self.assertEqual(request["data"]["status"],"STOPPING")
        launched=Dispatcher(self.store).launch_once(self.host,"R",lambda r: NativeLaunch(
            r["effectId"],r["peer"],r["worktree"],"codex","other-thread",True))
        self.assertEqual(launched["status"],"applied")
        task_state=self.store.snapshot(self.host,"run/R")["state"]["tasks"]
        self.assertEqual([task_state[t]["status"] for t in ("job","two")],["STOPPING","IN_PROGRESS"])
        pending=Dispatcher(self.store).effects.claim(self.host,"run/R",kinds=("stop-peer",))
        self.assertEqual((pending.payload["taskId"],pending.payload["peer"]),("job","peer"))

    def test_old_attempt_cannot_stop_reassigned_peer(self):
        from dreaming_slp.store import Rejected
        with self.assertRaisesRegex(Rejected,"STALE_PEER_TARGET"):
            self.send("human","StopPeer",3,taskId="job",peer="peer",attempt=9)
        self.assertFalse(self.store.snapshot(self.host,"run/R")["state"]["stopped"])


    def test_exact_peer_stop_receipt_does_not_stop_the_run(self):
        self.send("human","StopPeer",3,taskId="job",peer="peer",attempt=1)
        dispatcher=Dispatcher(self.store)
        reply=dispatcher.stop_peer_once(self.host,"R",lambda r:
            NativePeerStop(r["effectId"],r["peer"],r["worktree"],r["attempt"],r["binding"],True))
        self.assertEqual(reply["status"],"applied")
        state=self.store.snapshot(self.host,"run/R")["state"]
        self.assertEqual(state["tasks"]["job"]["status"],"STOPPED")
        self.assertFalse(state["stopped"])


    def test_exact_host_target_and_kernel_ack_commit_together(self):
        scoped = Principal("adapter",self.host.grants | {"native.bind@run/R","native.resolve@run/R","native.host@host/local"})
        dispatcher=Dispatcher(self.store)
        result=dispatcher.launch_once(scoped,"R",lambda r: NativeLaunch(r["effectId"],"peer","box","codex","native",
                                                                         True,"local","paseo","agent-1"))
        self.assertEqual(result["status"],"applied")
        native=Dispatcher(Store(self.path)).native.target(scoped,"R","job")
        self.assertEqual((native.agent,native.thread),("agent-1","native"))

    def test_competing_native_wrappers_have_one_durable_launch_and_no_retry(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        other="Other"
        for version,(name,command,payload) in enumerate((
            ("human","CreateRun",dict(lead="lead",supervisor="super",objective="other fixture")),
            ("lead","AddTask",dict(taskId="job",criteria=["check"],contract={"goal":"run","scope":"local","output":"receipt"})),
            ("lead","Assign",dict(taskId="job",peer="peer",reviewer="review",worktree="other-box")),
        )):
            grant=Principal(name,frozenset({command+"@run/"+other}))
            self.kernel.command(grant,other,command,{"version":version,"generation":1,"key":str(version),"payload":payload})
        host=Principal("adapter",frozenset({"native.host@host/local"} |
            {action+"@run/"+run for action in ("ConfirmNativeBinding","native.bind","native.resolve","dispatch","read")
             for run in ("R",other)}))
        ready=Barrier(2)
        def dispatch_run(run):
            dispatcher=Dispatcher(Store(self.path))
            def wrapper(request):
                ready.wait(timeout=5)
                return NativeLaunch(request["effectId"],request["peer"],request["worktree"],
                                    "codex","private-shared-thread",True,"local","paseo","wrapper-"+run)
            return dispatcher.launch_once(host,run,wrapper)

        with ThreadPoolExecutor(2) as pool:
            results=dict(zip(("R",other),pool.map(dispatch_run,("R",other))))
        self.assertCountEqual([result["status"] for result in results.values()],["applied","uncertain"])
        self.assertNotIn("private-shared-thread",str(results))
        winner=next(run for run,result in results.items() if result["status"]=="applied")
        loser=other if winner=="R" else "R"
        reopened=Dispatcher(Store(self.path))
        self.assertEqual(reopened.native.target(host,winner,"job").agent,"wrapper-"+winner)
        with self.assertRaisesRegex(Rejected,"^NOT_FOUND$"):
            reopened.native.target(host,loser,"job")
        task=reopened.store.snapshot(host,"run/"+loser)["state"]["tasks"]["job"]
        self.assertEqual((task["status"],task["binding"]),("ASSIGNED",None))
        with reopened.store.transaction() as db:
            states=dict(db.execute("SELECT stream,state FROM effects WHERE json_extract(body,'$.kind')='launch'"))
        self.assertEqual(states,{"run/"+winner:"applied","run/"+loser:"uncertain"})
        healthy=reopened.kernel.goal_progress(host,winner)
        blocked=reopened.kernel.goal_progress(host,loser)
        self.assertEqual((healthy["status"],healthy["uncertainEffectCount"]),("WAITING_TASKS",0))
        self.assertEqual((blocked["status"],blocked["uncertainEffectCount"]),("NEEDS_EFFECT_RECONCILIATION",1))
        self.assertNotIn(results[loser]["effectId"],str(blocked))
        self.assertNotIn("private-shared-thread",str(blocked))
        supervisor=Principal("super",frozenset({"SupervisorOverview@run/"+run for run in (winner,loser)}))
        clean=reopened.kernel.supervisor_overview(supervisor,winner,{"taskId":"job"})
        uncertain=reopened.kernel.supervisor_overview(supervisor,loser,{"taskId":"job"})
        self.assertEqual(clean["uncertainOperations"],[])
        self.assertEqual(uncertain["uncertainOperations"],["launch"])
        self.assertNotIn(results[loser]["effectId"],str(uncertain))
        self.assertNotIn("private-shared-thread",str(uncertain))
        self.assertNotIn("uncertainOperations",reopened.kernel.supervisor_overview(supervisor,loser,{}))
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            reopened.kernel.supervisor_overview(
                Principal("peer",supervisor.grants),loser,{"taskId":"job"})
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            reopened.kernel.goal_progress(Principal("viewer",frozenset({"read@run/"+winner})),loser)
        for run in (winner,loser):
            self.assertEqual(reopened.launch_once(host,run,lambda _:self.fail("must not replay"))["status"],"idle")

    def test_unapproved_native_host_leaves_kernel_ack_uncommitted(self):
        scoped = Principal("adapter",self.host.grants | {"native.bind@run/R","native.resolve@run/R","native.host@host/local"})
        result=Dispatcher(self.store).launch_once(scoped,"R",lambda r: NativeLaunch(r["effectId"],"peer","box","codex","native",
                                                                                  True,"foreign","paseo","agent-1"))
        self.assertEqual(result["status"],"uncertain")
        task=self.store.snapshot(scoped,"run/R")["state"]["tasks"]["job"]
        self.assertEqual(task["status"],"ASSIGNED")
        self.assertIsNone(task["binding"])

    def prepare_revision(self):
        scoped = Principal("adapter",self.host.grants | {"native.bind@run/R","native.resolve@run/R","native.host@host/local"})
        dispatcher = Dispatcher(self.store)
        def receipt(r, *, agent="agent-1"):
            return NativeLaunch(r["effectId"],"peer","box","codex","native",True,"local","paseo",agent)
        self.assertEqual(dispatcher.launch_once(scoped,"R",receipt)["status"],"applied")
        digest="a"*64
        self.send("peer","Handback",4,taskId="job",attempt=1,digest=digest,evidence=["file"])
        self.send("review","Review",5,taskId="job",attempt=1,digest=digest,checks={"fixture":False},findings=["fix-one"])
        self.send("lead","RequestRevision",6,taskId="job",attempt=1,digest=digest)
        return dispatcher,scoped,receipt

    def test_revision_receives_pinned_prior_target_and_findings(self):
        dispatcher,scoped,receipt=self.prepare_revision()
        observed=[]
        def revise(req):
            observed.append(req)
            return receipt(req)
        self.assertEqual(dispatcher.launch_once(scoped,"R",revise)["status"],"applied")
        self.assertEqual(observed[0]["operation"],"revise")
        self.assertEqual(observed[0]["findings"],["fix-one"])
        self.assertEqual(observed[0]["previousTarget"]["agent"],"agent-1")
        self.assertEqual(observed[0]["previousTarget"]["attempt"],1)
        self.assertEqual(observed[0]["attempt"],2)
        self.assertEqual(dispatcher.native.target(scoped,"R","job").attempt,2)

    def test_revision_receipt_cannot_swap_agent_with_same_thread(self):
        dispatcher,scoped,receipt=self.prepare_revision()
        result=dispatcher.launch_once(scoped,"R",lambda req:receipt(req,agent="different"))
        self.assertEqual(result["status"],"uncertain")
        self.assertEqual(self.store.snapshot(scoped,"run/R")["state"]["tasks"]["job"]["status"],"ASSIGNED")
        self.assertEqual(dispatcher.launch_once(scoped,"R",receipt)["status"],"idle")

    def reopen_two_runs_for_revision(self):
        dispatcher, scoped, receipt = self.prepare_revision()
        neighbor = "Neighbor"
        for seq, (actor, action, payload) in enumerate((
            ("human", "CreateRun", {"lead":"lead", "supervisor":"super", "objective":"fixture"}),
            ("lead", "AddTask", {"taskId":"job", "criteria":["fixture"],
                                 "contract":{"goal":"run", "scope":"local", "output":"receipt"}}),
            ("lead", "Assign", {"taskId":"job", "peer":"peer", "reviewer":"review", "worktree":"neighbor-box"}),
        )):
            self.kernel.command(Principal(actor, frozenset({action+"@run/"+neighbor})), neighbor, action,
                                {"version":seq, "generation":1, "key":str(seq), "payload":payload})
        neighbor_scope = Principal("adapter", frozenset({"native.host@host/local"} |
            {verb+"@run/"+neighbor for verb in ("ConfirmNativeBinding", "native.bind", "native.resolve",
                                                "dispatch", "read")}))
        self.assertEqual(dispatcher.launch_once(neighbor_scope, neighbor, lambda req: NativeLaunch(
            req["effectId"], req["peer"], req["worktree"], "codex", "neighbor-thread", True,
            "local", "paseo", "neighbor-agent"))["status"], "applied")
        self.store = Store(self.path)
        return Dispatcher(self.store), scoped, receipt, neighbor_scope, self.store.snapshot(neighbor_scope, "run/Neighbor")

    def test_reopened_revision_uses_original_worktree_and_thread_with_same_label_neighbor(self):
        restarted, scoped, receipt, neighbor_scope, before = self.reopen_two_runs_for_revision()
        def revise(req):
            self.assertEqual((req["run"], req["taskId"], req["peer"], req["worktree"], req["attempt"]),
                             ("R", "job", "peer", "box", 2))
            target = req["previousTarget"]
            self.assertEqual((target["run"], target["thread"], target["worktree"], target["attempt"]),
                             ("R", "native", "box", 1))
            return receipt(req)
        self.assertEqual(restarted.launch_once(scoped, "R", revise)["status"], "applied")
        exact = restarted.native.target(scoped, "R", "job")
        self.assertEqual((exact.thread, exact.worktree, exact.attempt), ("native", "box", 2))
        neighbor = restarted.native.target(neighbor_scope, "Neighbor", "job")
        self.assertEqual((neighbor.thread, neighbor.worktree, neighbor.attempt), ("neighbor-thread", "neighbor-box", 1))
        self.assertEqual(self.store.snapshot(neighbor_scope, "run/Neighbor"), before)
        self.assertEqual(restarted.launch_once(scoped, "R", lambda _: self.fail("must not dispatch twice"))["status"], "idle")

    def test_reopened_revision_quarantines_same_agent_receipt_with_neighbor_thread(self):
        from dataclasses import replace
        restarted, scoped, receipt, neighbor_scope, before = self.reopen_two_runs_for_revision()
        own_before = self.store.snapshot(scoped, "run/R")
        calls = []
        def wrong(req):
            calls.append(req["previousTarget"]["thread"])
            return replace(receipt(req), thread="neighbor-thread")
        self.assertEqual(restarted.launch_once(scoped, "R", wrong)["status"], "uncertain")
        self.assertEqual(calls, ["native"])
        self.assertEqual(self.store.snapshot(scoped, "run/R"), own_before)
        self.assertEqual(self.store.snapshot(neighbor_scope, "run/Neighbor"), before)
        self.assertEqual(Dispatcher(Store(self.path)).launch_once(scoped, "R", wrong)["status"], "idle")
        self.assertEqual(calls, ["native"])

    def test_revision_does_not_disclose_target_without_resolve_grant(self):
        dispatcher,scoped,receipt=self.prepare_revision()
        unscoped=Principal(scoped.subject,scoped.grants-{"native.resolve@run/R"})
        calls=[]
        result=dispatcher.launch_once(unscoped,"R",lambda req:calls.append(req))
        self.assertEqual(result["status"],"uncertain")
        self.assertEqual(calls,[])

    def test_adapter_cannot_redirect_assignment_by_mutating_the_request(self):
        def mutate(req):
            req["peer"]="foreign"
            req["worktree"]="foreign"
            return NativeLaunch(req["effectId"],req["peer"],req["worktree"],"codex","thread",True)
        result=Dispatcher(self.store).launch_once(self.host,"R",mutate)
        self.assertEqual(result["status"],"uncertain")
        self.assertIsNone(self.store.snapshot(self.host,"run/R")["state"]["tasks"]["job"]["binding"])

    def test_registered_run_stop_checks_every_target_readback(self):
        dispatcher,scoped,_=self.prepare_revision()
        scoped=Principal(scoped.subject,scoped.grants | {"native.stop@run/R"})
        self.send("human","StopRun",7)
        calls=[]
        def stop(target,effect,generation):
            calls.append((target.agent,target.attempt,generation))
            return NativeTargetStop(effect,generation,target,True)
        self.assertEqual(dispatcher.stop_registered_run_once(scoped,"R",stop)["status"],"applied")
        self.assertEqual(calls,[("agent-1",1,2)])

    def test_run_stop_does_not_resend_stop_for_a_quiesced_assignment(self):
        dispatcher = Dispatcher(self.store)
        host = Principal(self.host.subject,self.host.grants |
                         {"native.stop@run/R","native.bind@run/R","native.host@host/local"})
        def launch(req):
            box = req["worktree"]
            return NativeLaunch(req["effectId"],req["peer"],box,"codex","thread-"+box,
                                True,"local","paseo","agent-"+box)
        self.assertEqual(dispatcher.launch_once(host,"R",launch)["status"],"applied")
        self.send("human","StopPeer",4,taskId="job",peer="peer",attempt=1)
        calls=[]
        def stop(target,effect,generation):
            calls.append((target.task,target.thread))
            return NativeTargetStop(effect,generation,target,True)
        self.assertEqual(dispatcher.stop_registered_peer_once(host,"R",stop)["status"],"applied")
        self.send("lead","AddTask",6,taskId="sibling",criteria=["fixture"],
                  contract={"goal":"check","scope":"local","output":"receipt"})
        self.send("lead","Assign",7,taskId="sibling",peer="peer",reviewer="reviewer",worktree="box-2")
        self.assertEqual(dispatcher.launch_once(host,"R",launch)["status"],"applied")
        self.send("human","StopRun",9)
        self.assertEqual(dispatcher.stop_registered_run_once(host,"R",stop)["status"],"applied")
        self.assertEqual(calls,[("job","thread-box"),("sibling","thread-box-2")])

    def test_registered_run_stop_waits_when_revision_write_was_in_flight(self):
        dispatcher,scoped,_=self.prepare_revision()
        scoped=Principal(scoped.subject,scoped.grants | {"native.stop@run/R"})
        self.assertIsNotNone(dispatcher.effects.claim(scoped,"run/R",kinds=("revise",)))
        self.send("human","StopRun",7)
        calls=[]
        self.assertEqual(dispatcher.stop_registered_run_once(scoped,"R",lambda *args:calls.append(args))["status"],
                         "uncertain")
        self.assertEqual(calls,[])
        self.assertEqual(self.store.snapshot(scoped,"run/R")["state"]["stopReceipt"]["status"],"STOPPING")

    def test_registered_run_stop_rejects_a_previous_fence_receipt(self):
        dispatcher,scoped,_=self.prepare_revision()
        scoped=Principal(scoped.subject,scoped.grants | {"native.stop@run/R"})
        self.send("human","StopRun",7)
        reply=dispatcher.stop_registered_run_once(scoped,"R",lambda target,effect,generation:
            NativeTargetStop(effect,generation-1,target,True))
        self.assertEqual(reply["status"],"uncertain")
        self.assertEqual(self.store.snapshot(scoped,"run/R")["state"]["stopReceipt"]["status"],"STOPPING")

    def test_peer_stop_skips_provider_only_when_launch_was_never_claimed(self):
        dispatcher=Dispatcher(self.store)
        scoped=Principal(self.host.subject,self.host.grants | {"native.stop@run/R"})
        self.send("human","StopPeer",3,taskId="job",peer="peer",attempt=1)
        result=dispatcher.stop_registered_peer_once(scoped,"R",lambda *_: self.fail("unexpected native stop"))
        self.assertEqual(result["status"],"applied")
        state=self.store.snapshot(scoped,"run/R")["state"]
        self.assertEqual(state["tasks"]["job"]["status"],"STOPPED")
        self.assertFalse(state["stopped"])

    def test_registered_run_stop_counts_exact_unsent_assignments_as_fenced(self):
        dispatcher=Dispatcher(self.store)
        scoped=Principal(self.host.subject,self.host.grants | {"native.stop@run/R"})
        self.send("human","StopRun",3)
        result=dispatcher.stop_registered_run_once(scoped,"R",lambda *_: self.fail("unexpected native stop"))
        self.assertEqual(result["status"],"applied")
        self.assertEqual(self.store.snapshot(scoped,"run/R")["state"]["stopReceipt"]["status"],"STOPPED")

    def test_registered_run_stop_stops_known_target_without_acknowledging_unknown_sibling(self):
        dispatcher=Dispatcher(self.store)
        scoped=Principal(self.host.subject,self.host.grants |
                         {"native.stop@run/R","native.bind@run/R","native.host@host/local"})
        result=dispatcher.launch_once(scoped,"R",lambda req:NativeLaunch(
            req["effectId"],"peer","box","codex","native",True,"local","paseo","agent-1"))
        self.assertEqual(result["status"],"applied")
        self.send("lead","AddTask",4,taskId="sibling",criteria=["fixture"],
                  contract={"goal":"run","scope":"local","output":"receipt"})
        self.send("lead","Assign",5,taskId="sibling",peer="peer",reviewer="review",worktree="box2")
        self.assertIsNotNone(dispatcher.effects.claim(scoped,"run/R",kinds=("launch",)))
        self.send("human","StopRun",6)
        invoked=[]
        def stop(target,effect,generation):
            invoked.append((target.task,target.agent))
            return NativeTargetStop(effect,generation,target,True)
        result=dispatcher.stop_registered_run_once(scoped,"R",stop)
        self.assertEqual(invoked,[("job","agent-1")])
        self.assertEqual(result["status"],"uncertain")
        self.assertEqual(self.store.snapshot(scoped,"run/R")["state"]["stopReceipt"]["status"],"STOPPING")

    def test_peer_stop_never_assumes_claimed_launch_was_unsent(self):
        dispatcher=Dispatcher(self.store)
        scoped=Principal(self.host.subject,self.host.grants | {"native.stop@run/R"})
        self.assertIsNotNone(dispatcher.effects.claim(scoped,"run/R",kinds=("launch",)))
        self.send("human","StopPeer",3,taskId="job",peer="peer",attempt=1)
        invoked=[]
        result=dispatcher.stop_registered_peer_once(scoped,"R",lambda *args: invoked.append(args))
        self.assertEqual(result["status"],"uncertain")
        self.assertEqual(invoked,[])
        self.assertEqual(self.store.snapshot(scoped,"run/R")["state"]["tasks"]["job"]["status"],"STOPPING")

    def test_native_peer_stop_ack_without_owned_handle_quiescence_stays_uncertain(self):
        dispatcher = Dispatcher(self.store)
        scoped = Principal(self.host.subject, self.host.grants |
                           {"native.stop@run/R", "native.bind@run/R", "native.host@host/local"})
        launch = lambda r: NativeLaunch(r["effectId"], r["peer"], r["worktree"], "codex",
                                        "thread-" + r["taskId"], True, "local", "paseo",
                                        "agent-" + r["taskId"])
        self.assertEqual(dispatcher.launch_once(scoped, "R", launch)["status"], "applied")
        self.send("lead", "AddTask", 4, taskId="sibling", criteria=["fixture"],
                  contract={"goal": "run", "scope": "local", "output": "receipt"})
        self.send("lead", "Assign", 5, taskId="sibling", peer="peer", reviewer="review", worktree="box2")
        self.assertEqual(dispatcher.launch_once(scoped, "R", launch)["status"], "applied")
        self.send("human", "StopPeer", 7, taskId="job", peer="peer", attempt=1)
        observed = []

        def turn_ack_without_handle_proof(target, effect, generation):
            observed.append((target.task, target.agent, target.thread))
            return NativeTargetStop(effect, generation, target, False)

        self.assertEqual(dispatcher.stop_registered_peer_once(scoped, "R", turn_ack_without_handle_proof)
                         ["status"], "uncertain")
        self.assertEqual(observed, [("job", "agent-job", "thread-job")])
        state = self.store.snapshot(scoped, "run/R")["state"]
        self.assertEqual(state["tasks"]["job"]["status"], "STOPPING")
        self.assertEqual(state["tasks"]["sibling"]["status"], "IN_PROGRESS")
        self.assertFalse(state["stopped"])
        reopened = Dispatcher(Store(self.path))
        self.assertEqual(reopened.stop_registered_peer_once(scoped, "R", turn_ack_without_handle_proof)
                         ["status"], "idle")
        self.assertEqual(len(observed), 1)

    def test_registered_peer_stop_uses_exact_prior_native_target_for_unsent_revision(self):
        dispatcher,scoped,_=self.prepare_revision()
        scoped=Principal(scoped.subject,scoped.grants | {"native.stop@run/R"})
        self.send("human","StopPeer",7,taskId="job",peer="peer",attempt=2)
        def stop(target,effect,generation):
            self.assertEqual((target.agent,target.thread,target.attempt),("agent-1","native",1))
            return NativeTargetStop(effect,generation,target,True)
        self.assertEqual(dispatcher.stop_registered_peer_once(scoped,"R",stop)["status"],"applied")
        self.assertEqual(self.store.snapshot(scoped,"run/R")["state"]["tasks"]["job"]["status"],"STOPPED")

    def test_registered_peer_stop_rejects_receipt_after_run_fence(self):
        dispatcher,scoped,_=self.prepare_revision()
        scoped=Principal(scoped.subject,scoped.grants | {"native.stop@run/R"})
        self.send("human","StopPeer",7,taskId="job",peer="peer",attempt=2)
        def stop(target,effect,generation):
            self.send("human","StopRun",8)
            return NativeTargetStop(effect,generation,target,True)
        self.assertEqual(dispatcher.stop_registered_peer_once(scoped,"R",stop)["status"],"uncertain")
        self.assertEqual(self.store.snapshot(scoped,"run/R")["state"]["stopReceipt"]["status"],"STOPPING")

    def prepare_required_skill_task(self):
        self.assertEqual(Dispatcher(self.store).launch_once(self.host,"R",self.launch)["status"],"applied")
        self.send("lead","AddTask",4,taskId="with-skill",criteria=["fixture"],
                  contract={"goal":"checked","scope":"local","output":"receipt"},requiredSkills=["docs-guide"])
        return self.send("lead","Assign",5,taskId="with-skill",peer="peer2",reviewer="review",worktree="box2")

    def install_required_fixture_pin(self, dispatcher):
        from dreaming_slp.skills import package_digest
        reg = dispatcher.skills
        authors = Principal("author",frozenset({"skill.register@skills/project","skill.propose@skills/project"}))
        reviewer = Principal("reviewer",frozenset({"skill.review@skills/project"}))
        promoter = Principal("operator",frozenset({"skill.promote@skills/project","skill.revoke@skills/project"}))
        manifest = {"id":"docs-guide","version":"1.0.0","source":"fixture","entry":"SKILL.md",
                    "resources":["SKILL.md"],"runtimes":["codex"],"dependencies":{},"requires":[],
                    "trust":"reviewed-source","license":"MIT"}
        files = {"SKILL.md":b"benign fixture"}
        digest = package_digest(manifest,files)
        reg.register(authors,"project",manifest,files,expected_digest=digest)
        proposal = reg.propose(authors,"project","docs-guide",digest,suite_digest="1"*64,objective="check fixture")
        reg.review(reviewer,"project",proposal,suite_digest="1"*64,result_digest="2"*64,
                   candidate_digest=digest,baseline_digest=None,passed=True)
        reg.promote(promoter,"project",proposal)
        self.host = Principal(self.host.subject,self.host.grants | {
            "skill.load@skills/project","skill.pin@skills/project","skill.use@run/R"})
        reg.pin(self.host,"project","R","docs-guide",runtime="codex")
        return digest,promoter

    def test_required_skill_blocks_before_claim_and_retries_after_exact_pin(self):
        from dataclasses import replace
        receipt = self.prepare_required_skill_task()
        dispatcher=Dispatcher(self.store)

        def should_not_launch(_):
            self.fail("required skill absent")

        self.assertEqual(dispatcher.launch_once(self.host,"R",should_not_launch),
                         {"status":"skill_blocked","reason":"SKILL_HOST_UNCONFIGURED"})
        def last_block():
            return Kernel(Store(self.store.path)).attempt_timeline(self.host,"R",
                {"taskId":"with-skill","attempt":1})["currentSkillBlock"]
        self.assertEqual(last_block(),"SKILL_HOST_UNCONFIGURED")
        with self.store.transaction() as db:
            self.assertEqual(db.execute("SELECT state FROM effects WHERE id=?",(receipt["effectId"],)).fetchone()[0],
                             "pending")
        with self.assertRaisesRegex(Rejected,"REQUIRED_SKILL_DISPATCH_ONLY"):
            self.send("adapter","ConfirmNativeBinding",6,taskId="with-skill",peer="peer2",worktree="box2",
                      provider="codex",thread="guessed",attempt=1)
        digest,_ = self.install_required_fixture_pin(dispatcher)
        self.assertEqual(dispatcher.launch_once(self.host,"R",should_not_launch,skill_scope="project",skill_runtime="pi"),
                         {"status":"skill_blocked","reason":"SKILL_RUNTIME_UNSUPPORTED"})
        self.assertEqual(last_block(),"SKILL_RUNTIME_UNSUPPORTED")
        self.store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
        self.assertIsNone(last_block())
        self.assertEqual(dispatcher.launch_once(self.host,"R",should_not_launch,skill_scope="project",skill_runtime="pi"),
                         {"status":"skill_blocked","reason":"SKILL_RUNTIME_UNSUPPORTED"})
        self.assertEqual(last_block(),"SKILL_RUNTIME_UNSUPPORTED")

        def launch(req):
            self.assertEqual(req["requiredSkills"],(("docs-guide",digest),))
            self.assertIsNone(last_block())
            return replace(self.launch(req),loaded_skills=req["requiredSkills"])

        result=dispatcher.launch_once(self.host,"R",launch,skill_scope="project",skill_runtime="codex")
        self.assertEqual(result["status"],"applied")
        view = Kernel(Store(self.store.path)).attempt_timeline(self.host, "R", {"taskId":"with-skill", "attempt":1})
        self.assertIsNone(view["currentSkillBlock"])
        binding = next(event for event in view["events"] if event["event"] == "ConfirmNativeBinding")
        self.assertEqual(binding["loadedSkills"], [{"id":"docs-guide", "digest":digest}])
        self.assertEqual(set(binding), {"event","sequence","generation","loadedSkills"})

    def test_required_skill_readback_without_digest_is_uncertain(self):
        self.prepare_required_skill_task()
        dispatcher=Dispatcher(self.store)
        self.install_required_fixture_pin(dispatcher)
        result=dispatcher.launch_once(self.host,"R",self.launch,skill_scope="project",skill_runtime="codex")
        self.assertEqual(result["status"],"uncertain")
        task=self.store.snapshot(self.host,"run/R")["state"]["tasks"]["with-skill"]
        self.assertIsNone(task["binding"])
        view = self.kernel.attempt_timeline(self.host, "R", {"taskId":"with-skill", "attempt":1})
        self.assertEqual(view["currentUncertainOperations"], ["launch"])
        self.assertFalse(any("loadedSkills" in event for event in view["events"]))

    def test_skill_check_can_requeue_exact_claim_only_before_adapter_call(self):
        from dataclasses import replace
        from unittest.mock import patch

        queued = self.prepare_required_skill_task()
        dispatcher = Dispatcher(self.store)
        digest,_ = self.install_required_fixture_pin(dispatcher)
        claim = dispatcher.effects.claim

        def lose_pin(*args,**kwargs):
            result = claim(*args,**kwargs)
            self.assertEqual(result.effect_id,queued["effectId"])
            with self.store.transaction() as db:
                db.execute("DELETE FROM skill_pins WHERE scope='project' AND run='R' AND skill='docs-guide'")
            return result

        def unexpected(_):
            self.fail("pre-adapter skill check must prevent provider work")

        with patch.object(dispatcher.effects,"claim",side_effect=lose_pin):
            self.assertEqual(dispatcher.launch_once(self.host,"R",unexpected,skill_scope="project",skill_runtime="codex"),
                             {"status":"skill_blocked","reason":"SKILL_BINDING_NOT_FOUND"})
        with self.store.read_snapshot() as db:
            self.assertEqual(tuple(db.execute("SELECT state,claim FROM effects WHERE id=?",(queued["effectId"],)).fetchone()),
                             ("pending",None))
        view = self.kernel.attempt_timeline(self.host,"R",{"taskId":"with-skill","attempt":1})
        self.assertEqual(view["currentSkillBlock"],"SKILL_BINDING_NOT_FOUND")
        self.assertEqual(view["currentUncertainOperations"],[])
        dispatcher.skills.pin(self.host,"project","R","docs-guide",runtime="codex")

        def launch(request):
            self.assertEqual(request["effectId"],queued["effectId"])
            self.assertEqual(request["requiredSkills"],(("docs-guide",digest),))
            return replace(self.launch(request),loaded_skills=request["requiredSkills"])

        result = dispatcher.launch_once(self.host,"R",launch,skill_scope="project",skill_runtime="codex")
        self.assertEqual((result["status"],result["effectId"]),("applied",queued["effectId"]))

    def test_launch_claim_from_an_old_store_instance_is_not_sent_or_mutated(self):
        from unittest.mock import patch

        queued = self.prepare_required_skill_task()
        dispatcher = Dispatcher(self.store)
        self.install_required_fixture_pin(dispatcher)
        claim = dispatcher.effects.claim

        def rotate(*args,**kwargs):
            result = claim(*args,**kwargs)
            self.store.rotate_restored_instance(Principal("restorer",frozenset({"checkpoint.restore@system"})))
            return result

        def unexpected(_):
            self.fail("do not send from a claim made on the old store")

        with patch.object(dispatcher.effects,"claim",side_effect=rotate):
            result = dispatcher.launch_once(self.host,"R",unexpected,skill_scope="project",skill_runtime="codex")
        self.assertEqual(result,{"status":"uncertain","effectId":queued["effectId"]})
        with self.store.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT state FROM effects WHERE id=?",(queued["effectId"],)).fetchone()[0],"claimed")

    def test_blocked_skill_does_not_starve_independent_assignments(self):
        from dataclasses import replace
        blocked=self.prepare_required_skill_task()
        ready=[]
        for index in range(2):
            task=f"ordinary-{index}"
            version=6+2*index
            self.send("lead","AddTask",version,taskId=task,criteria=["fixture"],
                      contract={"goal":"check","scope":"local","output":"receipt"})
            ready.append(self.send("lead","Assign",version+1,taskId=task,peer=f"worker-{index}",
                                   reviewer="review",worktree=f"fixture-{index}")["effectId"])
        dispatcher=Dispatcher(self.store)
        for effect in ready:
            result=dispatcher.launch_once(self.host,"R",self.launch)
            self.assertEqual((result["status"],result["effectId"]),("applied",effect))
        self.assertEqual(dispatcher.launch_once(self.host,"R",self.launch),
                         {"status":"skill_blocked","reason":"SKILL_HOST_UNCONFIGURED"})
        with self.store.transaction() as db:
            self.assertEqual(tuple(db.execute("SELECT state,claim FROM effects WHERE id=?",
                                              (blocked["effectId"],)).fetchone()),("pending",None))
        digest,_=self.install_required_fixture_pin(dispatcher)
        def launch(req):
            self.assertEqual(req["requiredSkills"],(("docs-guide",digest),))
            return replace(self.launch(req),loaded_skills=req["requiredSkills"])
        result=dispatcher.launch_once(self.host,"R",launch,skill_scope="project",skill_runtime="codex")
        self.assertEqual((result["status"],result["effectId"]),("applied",blocked["effectId"]))
        self.assertEqual(dispatcher.launch_once(self.host,"R",self.launch),{"status":"idle"})

    def test_skill_revoked_during_revision_preserves_only_prior_attempt_receipt(self):
        self.prepare_required_skill_task()
        dispatcher = Dispatcher(self.store)
        pinned, promoter = self.install_required_fixture_pin(dispatcher)
        scope = "project"
        self.host = Principal("adapter", self.host.grants | {
            "native.bind@run/R", "native.resolve@run/R", "native.host@host/local"})

        def launch(req):
            self.assertEqual(req["requiredSkills"], (("docs-guide", pinned),))
            return NativeLaunch(req["effectId"], req["peer"], req["worktree"], "codex",
                                "fixture-thread", True, "local", "paseo", "agent-2",
                                loaded_skills=req["requiredSkills"])

        def dispatch_one(adapter):
            return dispatcher.launch_once(self.host, "R", adapter, skill_scope=scope, skill_runtime="codex")

        self.assertEqual(dispatch_one(launch)["status"], "applied")
        result_digest = "a" * 64
        self.send("peer2", "Handback", 7, taskId="with-skill", attempt=1,
                  digest=result_digest, evidence=["fixture-file"])
        self.send("review", "Review", 8, taskId="with-skill", attempt=1,
                  digest=result_digest, checks={"fixture":False}, findings=["fix-fixture"])
        self.send("lead", "RequestRevision", 9, taskId="with-skill", attempt=1, digest=result_digest)

        def revoke_in_flight(req):
            self.assertEqual((req["operation"],req["attempt"],req["previousTarget"]["attempt"]), ("revise",2,1))
            receipt = launch(req)
            dispatcher.skills.revoke(promoter, scope, "docs-guide", pinned, reason="withdraw fixture")
            return receipt

        self.assertEqual(dispatch_one(revoke_in_flight)["status"], "uncertain")
        self.assertEqual(dispatch_one(lambda _: self.fail("uncertain revision must not replay"))["status"], "idle")

        def timeline(number, viewer=self.host):
            return dispatch(Store(self.path), viewer, {"schemaVersion":1,"stream":"run/R",
                "operation":"AttemptTimeline","body":{"taskId":"with-skill","attempt":number}})

        earlier, current = timeline(1), timeline(2)
        self.assertEqual([row["loadedSkills"] for row in earlier["events"] if "loadedSkills" in row],
                         [[{"id":"docs-guide","digest":pinned}]])
        self.assertIsNone(earlier["currentUncertainOperations"])
        self.assertEqual(current["currentUncertainOperations"], ["revise"])
        self.assertFalse(any("loadedSkills" in event for event in current["events"]))
        self.assertNotIn("fixture-thread",repr(earlier))
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            timeline(1, Principal("other",frozenset({"read@run/Other"})))

    def save_peer_preference(self, revision=0, model="codex-fixture", effort="medium"):
        owner=Principal("human",frozenset({"read@run/R","role_profile.write@run/R"}))
        snap=self.store.snapshot(owner,"run/R",include_instance=True)
        from dreaming_slp.role_profiles import save_profile
        return save_profile(self.store,owner,"run/R",{"storeInstance":snap["storeInstance"],
            "generation":snap["generation"],"role":"peer","revision":revision,"model":model,"effort":effort},
            lambda:[{"model":"codex-fixture","efforts":["medium","high"]}])

    def test_model_preference_cannot_silently_fall_back_and_can_be_explicitly_cleared(self):
        self.save_peer_preference()
        dispatcher=Dispatcher(self.store)
        blocked={"status":"role_profile_blocked","reason":"PROFILE_HOST_UNCONFIGURED"}
        self.assertEqual(dispatcher.launch_once(self.host,"R",lambda _:self.fail("silent fallback")),blocked)
        self.assertEqual(self.save_peer_preference(1,None,None)["revision"],2)
        self.assertEqual(dispatcher.launch_once(self.host,"R",self.launch)["status"],"applied")

    def test_profile_configuration_receipt_is_exact_and_is_not_turn_model_evidence(self):
        self.save_peer_preference()
        scoped=Principal("adapter",self.host.grants | {"native.bind@run/R","native.host@host/local"})
        dispatcher=Dispatcher(self.store)
        def configured(req):
            self.assertEqual(req["requestedProfile"],{"provider":"codex","model":"codex-fixture",
                                                       "effort":"medium","revision":1})
            self.save_peer_preference(1,effort="high")
            return NativeLaunch(req["effectId"],"peer","box","codex","test-native",True,"local","paseo","test-agent",
                                configured_profile=NativeConfiguredProfile(1,"codex-fixture","medium"))
        reply=dispatcher.launch_once(scoped,"R",lambda _:self.fail("plain adapter"),profile_adapter=configured)
        self.assertEqual(reply["status"],"applied")
        receipt=self.kernel.attempt_timeline(scoped,"R",{"taskId":"job","attempt":1})["events"][-1]
        self.assertEqual(receipt["configuredProfile"],{"provider":"codex","model":"codex-fixture","effort":"medium",
                         "revision":1,"evidence":"NATIVE_CONFIGURATION_READBACK","turnModel":None})
        self.assertNotIn("test-native",repr(receipt))

    def test_profile_ack_mismatch_does_not_bind_or_replay_provider(self):
        self.save_peer_preference()
        dispatcher=Dispatcher(self.store)
        def wrong(req):
            return NativeLaunch(req["effectId"],"peer","box","codex","test-native",True,"local","paseo","test-agent",
                                configured_profile=NativeConfiguredProfile(1,"codex-fixture","high"))
        self.assertEqual(dispatcher.launch_once(self.host,"R",self.launch,profile_adapter=wrong)["status"],"uncertain")
        timeline=self.kernel.attempt_timeline(self.host,"R",{"taskId":"job","attempt":1})
        self.assertEqual(timeline["currentUncertainOperations"],["launch"])
        self.assertTrue(all("configuredProfile" not in item for item in timeline["events"]))
        self.assertEqual(dispatcher.launch_once(self.host,"R",self.launch,
                                                profile_adapter=lambda _:self.fail("must not replay"))["status"],"idle")

    def test_preference_does_not_change_existing_thread_revision(self):
        dispatcher,scoped,receipt=self.prepare_revision()
        self.save_peer_preference()
        def revise(req):
            self.assertEqual(req["operation"],"revise")
            self.assertNotIn("requestedProfile",req)
            return receipt(req)
        self.assertEqual(dispatcher.launch_once(scoped,"R",revise)["status"],"applied")
