import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Store
from scripts import probe_orca_run_snapshot as probe
from scripts.stage_orca import stage
from scripts.verify_worker_install import _snapshot


class OrcaRunProbeTests(unittest.TestCase):
    def test_only_private_manifest_default_is_changed(self):
        with TemporaryDirectory() as folder:
            temp=Path(folder).resolve()
            data=temp/"data"
            data.mkdir()
            directory=temp/"stage"
            stage(directory,data,Path(sys.executable))
            before,_=_snapshot(directory)
            self.assertEqual(probe.configure_probe_stage(directory),probe.CONFIGURED_STAGE_SHA)
            after,_=_snapshot(directory)
            changes={name for name in before if before[name]!=after[name]}
            self.assertEqual(changes,{"orca-plugin.json","package-sha256.json"})
            original=json.loads(before["orca-plugin.json"])
            configured=json.loads(after["orca-plugin.json"])
            setting=next(row for row in configured["contributes"]["settings"] if row["key"]=="runtimePython")
            self.assertEqual(setting["default"],"/usr/bin/python3")
            setting["default"]=""
            self.assertEqual(configured,original)

    def test_scoped_worker_read_agrees_with_real_independent_owner_store(self):
        run="9a7a79ad-86f5-45f5-a2b7-794c052c91f6"
        with TemporaryDirectory() as folder:
            temp=Path(folder).resolve()
            profile=temp/"primary"/"profile"
            data=profile/"dreaming-slp-runtime-v1"
            data.mkdir(parents=True)
            directory=temp/"stage"
            stage(directory,data,Path(sys.executable))
            stream="run/"+run
            owner=Principal("human",frozenset({"CreateRun@"+stream,"read@"+stream}))
            store=Store(data/"dreaming-slp.sqlite")
            Kernel(store).command(owner,run,"CreateRun",{"version":0,"generation":1,"key":"create",
                "payload":{"objective":probe.OBJECTIVE,"lead":"lead","supervisor":"supervisor"}})
            snapshot=store.snapshot(owner,stream,include_instance=True,owner_only=True)
            def call(name,body):
                if name=="dreaming.snapshot" and body["storeInstance"]!=snapshot["storeInstance"]:
                    return 1,{"ok":False,"error":{"code":"plugin_request_failed",
                              "message":"local.slp-control answered dreaming.snapshot with action_failed: STORE_INSTANCE_CHANGED",
                              "data":{"requestCode":"action_failed"}}}
                result={"dreaming.create":run,"dreaming.ackCreate":True,"dreaming.snapshot":snapshot}[name]
                return 0,{"ok":True,"result":{"pluginKey":"local.slp-control","name":name,"result":result}}
            env={key:os.environ[key] for key in ("SystemRoot","WINDIR","PATH","TEMP","TMP") if key in os.environ}
            env["ORCA_USER_DATA_PATH"]=str(profile)
            with patch.object(probe,"PYTHON",sys.executable):
                self.assertEqual(probe.inspect_run(call,directory,temp,env),"LOCAL_TEST_RUN_SNAPSHOT_OBSERVED")
                snapshot["sequence"]=True
                self.assertEqual(probe.inspect_run(call,directory,temp,env),"RUN_SNAPSHOT_MISMATCH")


    def test_one_literal_task_reaches_only_the_assigned_lead_inbox(self):
        run="9a7a79ad-86f5-45f5-a2b7-794c052c91f6"
        request="495ef4f9-920b-4711-b744-8b138a13cb00"
        with TemporaryDirectory() as folder:
            temp=Path(folder).resolve()
            data=temp/"data"
            data.mkdir()
            directory=temp/"stage"
            stage(directory,data,Path(sys.executable))
            stream,lead="run/"+run,"lead-"+run
            actor=Principal("human",frozenset({"CreateRun@"+stream,"RequestTask@"+stream,"read@"+stream}))
            store=Store(data/"dreaming-slp.sqlite")
            kernel=Kernel(store)
            kernel.command(actor,run,"CreateRun",{"version":0,"generation":1,"key":"create",
                "payload":{"objective":probe.OBJECTIVE,"lead":lead,"supervisor":"supervisor"}})
            before=store.snapshot(actor,stream,include_instance=True,owner_only=True)
            submissions=[]
            def call(name,body):
                if name=="dreaming.requestTaskId":
                    result=request
                else:
                    self.assertEqual(name,"dreaming.requestTask")
                    self.assertEqual(body["paths"],[r"D:\Dự án thử\đầu vào.md"])
                    self.assertEqual(body["storeInstance"],before["storeInstance"])
                    if not submissions:
                        kernel.command(actor,run,"RequestTask",{"version":1,"generation":1,"key":"task",
                            "payload":{k:v for k,v in body.items() if k not in ("run","storeInstance")}})
                    submissions.append(body)
                    result={"requestId":request,"status":"PENDING_LEAD","lead":lead}
                return 0,{"ok":True,"result":{"pluginKey":"local.slp-control","name":name,"result":result}}
            env={key:os.environ[key] for key in ("SystemRoot","WINDIR","PATH","TEMP","TMP") if key in os.environ}
            with patch.object(probe,"PYTHON",sys.executable):
                self.assertEqual(probe._inspect_task_inbox(call,directory,data,env,run,before),
                                 "LOCAL_TEST_TASK_INBOX_OBSERVED")
            self.assertEqual(len(submissions),2)
            self.assertEqual(submissions[0],submissions[1])
            self.assertEqual(store.snapshot(actor,stream)["state"]["tasks"],{})
