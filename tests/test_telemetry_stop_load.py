"""SQLite/dispatcher regression for M14-T04, without a native provider or network."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from dreaming_slp.dispatch import Dispatcher, NativeLaunch, NativePeerStop
from dreaming_slp.evaluation import Trace, TraceBuffer
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


class TelemetryStopLoadTests(unittest.TestCase):
    def test_peer_stop_commits_under_stream_load_while_exporter_is_down(self):
        with TemporaryDirectory() as temp:
            self.exercise(Path(temp) / "state.sqlite")

    def exercise(self, db_path):
        store = Store(db_path)
        kernel = Kernel(store)
        buffer = TraceBuffer(capacity=32)
        dispatcher = Dispatcher(store, telemetry=buffer)
        viewer = Principal("observer", frozenset({
            "trace.read@run/target", "trace.export@run/target", "trace.health@telemetry",
        }))

        def prepare(run, count):
            stream = "run/" + run
            host = Principal("adapter", frozenset({
                f"{op}@{stream}" for op in
                ("ConfirmNativeBinding", "ConfirmPeerStop", "dispatch", "read")
            }))

            def send(subject, op, **payload):
                version = 0 if op == "CreateRun" else store.snapshot(host, stream)["sequence"]
                return kernel.command(Principal(subject, frozenset({f"{op}@{stream}"})), run,
                                      op, dict(version=version, generation=1, key=str(version),
                                               payload=payload))

            send("human", "CreateRun", lead="lead", supervisor="super", objective="fixture")
            for i in range(count):
                task = f"job-{i}"
                send("lead", "AddTask", taskId=task, criteria=["fixture"],
                     contract=dict(goal="run", scope="local", output="receipt"))
                send("lead", "Assign", taskId=task, peer=f"peer-{i}", reviewer="review",
                     worktree=f"{run}-box-{i}")
                reply = dispatcher.launch_once(host, run, lambda req:
                    NativeLaunch(req["effectId"], req["peer"], req["worktree"],
                                 "codex", f"{run}-thread-{i}", True))
                self.assertEqual(reply["status"], "applied")
            return host, send

        host, send = prepare("target", 20)
        other_host, _ = prepare("neighbor", 1)
        def stream(rounds):
            for frame in range(rounds):
                for i in range(20):
                    self.assertTrue(buffer.emit(Trace("target", f"job-{i}", 1, 1,
                        f"peer-{i}", f"pulse-{frame}", "pulse", "confirmed", frame)))

        entered, release = Event(), Event()
        exports = []
        def offline_sink(body):
            exports.append(body)
            entered.set()
            release.wait(timeout=30)
            raise OSError("simulated exporter outage")

        before = buffer.health(viewer)
        stop_calls = []
        def readback(req):
            self.assertEqual((req["peer"], req["worktree"], req["attempt"]),
                             ("peer-7", "target-box-7", 1))
            stop_calls.append(req["effectId"])
            return NativePeerStop(req["effectId"], req["peer"], req["worktree"],
                                  req["attempt"], req["binding"], True)

        def stop_under_load():
            stream(256)
            send("lead", "StopPeer", taskId="job-7", peer="peer-7", attempt=1)
            result = dispatcher.stop_peer_once(host, "target", readback)
            self.assertEqual(result["status"], "applied")
            self.assertEqual(stop_calls, [result["effectId"]])
            self.assertEqual(dispatcher.stop_peer_once(host, "target", readback)["status"], "idle")
            receipt, = buffer.query(viewer, "target", task="job-7", operation=result["effectId"])
            self.assertEqual((receipt["kind"], receipt["outcome"]), ("stop", "confirmed"))
            stream(256)
            self.assertEqual(buffer.query(viewer, "target", operation=result["effectId"]), [])

        with ThreadPoolExecutor(max_workers=2) as pool:
            export = pool.submit(buffer.export, viewer, "target", candidate="a" * 40,
                                 sink=offline_sink)
            try:
                self.assertTrue(entered.wait(timeout=10))
                pool.submit(stop_under_load).result(timeout=15)
                self.assertFalse(export.done())
            finally:
                release.set()
            with self.assertRaisesRegex(OSError, "simulated exporter outage"):
                export.result(timeout=5)

        after = buffer.health(viewer)
        self.assertEqual(after, dict(capacity=32, size=32, dropped=before["size"] +
                                    before["dropped"] + 20 * 512 + 1 - 32))
        self.assertEqual(len(exports), 1)
        self.assertNotIn(b"job-", exports[0])
        self.assertNotIn(b"target-thread-", exports[0])
        with self.assertRaises(Rejected):
            buffer.query(viewer, "neighbor")

        state = Store(db_path).snapshot(host, "run/target")["state"]
        self.assertFalse(state.get("stopped"))
        self.assertEqual({task: row["status"] for task, row in state["tasks"].items()},
                         {f"job-{i}": "STOPPED" if i == 7 else "IN_PROGRESS"
                          for i in range(20)})
        self.assertEqual(store.snapshot(other_host, "run/neighbor")["state"]["tasks"]["job-0"]
                         ["status"], "IN_PROGRESS")
