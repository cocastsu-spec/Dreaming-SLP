import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.native_registry import NativeActivity, NativeTarget
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal, Rejected


class SupervisorRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "runtime.sqlite"
        self.host = Principal("worker", frozenset({"native.bind@run/A","native.bind@run/B",
            "native.resolve@run/A","native.resolve@run/B","native.host@host/local","native.host@host/remote"}))
        self.observers = {}
        self.runtime = LocalRuntime(self.path, supervisor_native_host=(self.host,self.observers))
        self.actor = Principal("supervisor-A",frozenset({"SupervisorOverview@run/A","SupervisorOverview@run/B"}))
        self.targets = {}
        for run, host in (("A","local"),("B","remote")):
            for sequence, (subject, action, payload) in enumerate((
                ("owner","CreateRun",{"lead":"lead","supervisor":"supervisor-"+run,"objective":"private-objective"}),
                ("lead","AddTask",{"taskId":"T","criteria":["check"],
                    "contract":{"goal":"private-goal","scope":"fixture","output":"receipt"}}),
                ("lead","Assign",{"taskId":"T","peer":"peer","reviewer":"reviewer","worktree":"tree-"+run}),
                ("worker","ConfirmNativeBinding",{"taskId":"T","peer":"peer","worktree":"tree-"+run,
                    "provider":"codex","thread":"private-"+run,"attempt":1}),
            )):
                self.send(run,subject,action,sequence,payload)
            self.targets[run] = NativeTarget(run,"T","peer","tree-"+run,host,"paseo","codex",
                "agent","private-"+run,1,1)
            self.runtime.native_registry.bind(self.host,self.targets[run])

    def send(self,run,subject,action,sequence,payload):
        return Kernel(self.runtime.store).command(Principal(subject,frozenset({action+"@run/"+run})),
            run,action,{"version":sequence,"generation":1,"key":str(sequence),"payload":payload})

    async def test_current_supervisor_can_only_observe_the_exact_adapter_and_task(self):
        called = []
        async def observer(target):
            called.append(target)
            await asyncio.sleep(0)
            return NativeActivity(target,"running","reported_active")
        self.observers[("local","paseo")] = observer
        self.observers[("remote","paseo")] = observer
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            await self.runtime.supervisor_overview(self.actor,"B",{"taskId":"T"})
        with self.assertRaisesRegex(Rejected,"VALIDATION"):
            await self.runtime.supervisor_overview(self.actor,"A",{"taskId":"T","host":"remote"})
        page = await self.runtime.supervisor_overview(self.actor,"A",{})
        self.assertNotIn("nativeActivity",page)
        self.assertFalse(called)
        view = await self.runtime.supervisor_overview(self.actor,"A",{"taskId":"T"})
        self.assertEqual(called,[self.targets["A"]])
        self.assertEqual(view["nativeActivity"],{"status":"running","activeTurn":"reported_active",
            "source":"TRUSTED_HOST_OBSERVATION","stopProof":"NOT_TESTED"})
        self.assertEqual(view["providerTranscript"],"NOT_CONNECTED")
        self.assertNotIn("private",str(view))
        del self.observers[("local","paseo")]
        view = await self.runtime.supervisor_overview(self.actor,"A",{"taskId":"T"})
        self.assertEqual(view["nativeActivity"],{"status":"UNAVAILABLE","stopProof":"NOT_TESTED"})
        self.assertEqual(called,[self.targets["A"]])

    async def test_exact_store_rotation_during_observation_drops_the_old_result(self):
        async def observer(target):
            await asyncio.sleep(0)
            # Keeps the target/attempt unchanged. This write would also fail with
            # a lock if the read path held an immediate transaction across I/O.
            self.runtime.store.rotate_restored_instance(
                Principal("restorer",frozenset({"checkpoint.restore@system"})))
            return NativeActivity(target,"idle","reported_none")
        self.observers[("local","paseo")] = observer
        view = await self.runtime.supervisor_overview(self.actor,"A",{"taskId":"T"})
        self.assertEqual(view["sequence"],4)
        self.assertEqual(view["tasks"][0]["attempt"],1)
        self.assertEqual(view["nativeActivity"],{"status":"UNAVAILABLE","stopProof":"NOT_TESTED"})

    async def test_reappointment_does_not_resurface_an_observation_from_the_prior_assignment(self):
        async def observer(target):
            await asyncio.sleep(0)
            with self.runtime.store.read_snapshot() as db:
                instance=self.runtime.store.instance(db)
            for version,old,new in ((4,"supervisor-A","interim"),(5,"interim","supervisor-A")):
                self.send("A","owner","ReplaceSupervisor",version,{
                    "previous":old,"supervisor":new,"reason":"fixture handover","storeInstance":instance,
                })
            return NativeActivity(target,"running","reported_active")
        self.observers[("local","paseo")]=observer
        stale = await self.runtime.supervisor_overview(self.actor,"A",{"taskId":"T"})
        self.assertEqual((stale["sequence"],stale["generation"]),(6,1))
        self.assertEqual(stale["nativeActivity"],{"status":"UNAVAILABLE","stopProof":"NOT_TESTED"})
        async def fresh(target):
            self.assertEqual(target,self.targets["A"])
            return NativeActivity(target,"idle","reported_none")
        self.observers[("local","paseo")]=fresh
        self.assertEqual((await self.runtime.supervisor_overview(self.actor,"A",{"taskId":"T"}))
                         ["nativeActivity"]["status"],"idle")

    async def test_stop_during_async_observation_returns_latest_kernel_state(self):
        async def observer(target):
            await asyncio.sleep(0)
            self.send("A","owner","StopRun",4,{})
            return NativeActivity(target,"idle","reported_none")
        self.observers[("local","paseo")] = observer
        view = await self.runtime.supervisor_overview(self.actor,"A",{"taskId":"T"})
        self.assertEqual((view["generation"],view["stopStatus"]),(2,"STOPPING"))
        self.assertEqual(view["nativeActivity"],{"status":"UNAVAILABLE","stopProof":"NOT_TESTED"})

    async def test_store_bound_view_rejects_replacement_before_and_after_provider_read(self):
        with self.runtime.store.read_snapshot() as db:
            instance=self.runtime.store.instance(db)
        options={"taskId":"T","storeInstance":instance}
        calls=[]
        async def observe(target):
            calls.append(target)
            return NativeActivity(target,"running","reported_active")
        self.observers[("local","paseo")]=observe
        page=await self.runtime.supervisor_overview(self.actor,"A",{"storeInstance":instance})
        self.assertEqual(page["storeInstance"],instance)
        self.assertFalse(calls)
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            await self.runtime.supervisor_overview(self.actor,"A",{**options,"storeInstance":"0"*32})
        with self.assertRaisesRegex(Rejected,"^VALIDATION$"):
            await self.runtime.supervisor_overview(self.actor,"A",{**options,"storeInstance":None})
        self.assertFalse(calls)
        view=await self.runtime.supervisor_overview(self.actor,"A",options)
        self.assertEqual((view["storeInstance"],view["nativeActivity"]["status"]),(instance,"running"))
        self.assertEqual(calls,[self.targets["A"]])

        async def restore(target):
            calls.append(target)
            self.runtime.store.rotate_restored_instance(
                Principal("restorer",frozenset({"checkpoint.restore@system"})))
            return NativeActivity(target,"idle","reported_none")
        self.observers[("local","paseo")]=restore
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            await self.runtime.supervisor_overview(self.actor,"A",options)
        self.assertEqual(calls,[self.targets["A"],self.targets["A"]])
