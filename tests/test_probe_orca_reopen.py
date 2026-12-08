import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal,Rejected,Store
from scripts import probe_orca_reopen as probe
from scripts.stage_orca import stage


def result(method,value):
    return 0,{"ok":True,"result":{"name":method,"pluginKey":probe.KEY,"result":value}}


def denial(method,reason):
    return 1,{"ok":False,"error":{"code":"plugin_request_failed","data":{"requestCode":"action_failed"},
              "message":f"{probe.KEY} answered {method} with action_failed: {reason}"}}


class ReopenProofTests(unittest.TestCase):
    def test_restart_receipt_only_admits_the_exact_native_dev_worker(self):
        row={"pluginKey":probe.KEY,"isDev":True,"hasWorker":True}
        for plugin,expected in ((row,True),({**row,"pluginKey":"foreign"},False),({**row,"hasWorker":False},False)):
            with patch.object(probe,"_rpc",return_value=(0,{"ok":True,"result":{"pluginKey":probe.KEY,"plugin":plugin}})) as rpc:
                self.assertEqual(probe.restart_worker("pinned",{}),expected)
                rpc.assert_called_once_with("pinned",{},"plugin","restart",probe.KEY)

    def test_real_store_reselects_or_detects_missing_or_false_readback(self):
        for lost,wrong_goal in ((False,False),(True,False),(False,True)):
            with self.subTest(lost=lost,wrong_goal=wrong_goal), TemporaryDirectory() as folder:
                root=Path(folder).resolve()
                data=root/"primary"/"profile"/"dreaming-slp-runtime-v1"
                data.mkdir(parents=True)
                stage_data=root/"test-data"
                stage_data.mkdir()
                stage(root/"stage",stage_data,Path(sys.executable))
                store=Store(data/"dreaming-slp.sqlite")
                hint=None
                restarts=[]
                def restart():
                    nonlocal hint
                    restarts.append(True)
                    if lost:
                        hint=None
                    return True
                def call(method,params):
                    nonlocal hint
                    if method==probe.LAST:
                        return result(method,hint)
                    if method=="dreaming.create":
                        run=str(uuid4())
                        stream="run/"+run
                        actor=Principal("human",frozenset({"CreateRun@"+stream}))
                        Kernel(store).command(actor,run,"CreateRun",{"key":"new","version":0,"generation":1,
                            "payload":{"lead":"lead-"+run,"supervisor":"sup-"+run,"objective":params["objective"]}})
                        return result(method,run)
                    if method=="dreaming.ackCreate":
                        return result(method,True)
                    stream="run/"+params["run"]
                    actor=Principal("human",frozenset({"read@"+stream}))
                    snap=store.snapshot(actor,stream,include_instance=True)
                    if "storeInstance" in params and params["storeInstance"]!=snap["storeInstance"]:
                        return denial(method,"STORE_INSTANCE_CHANGED")
                    if method==probe.GOAL:
                        scope={key:params[key] for key in ("storeInstance","sequence","generation")}
                        try:
                            goal=Kernel(store).goal_progress(actor,params["run"],selection=scope)
                        except Rejected as exc:
                            return denial(method,str(exc))
                        if wrong_goal and goal["pendingLeadRequests"]:
                            goal["status"]="COMPLETED"
                        return result(method,goal)
                    if method==probe.SNAPSHOT:
                        return result(method,snap)
                    if method==probe.REMEMBER:
                        hint=params
                        return result(method,hint)
                    return result(method,[{"type":row["type"],"generation":row["generation"],"sequence":row["sequence"]}
                                          for row in store.events(actor,stream,0,50)])
                outcome=probe.inspect_reopen(call,root/"stage",root,os.environ,restart=restart,python=sys.executable)
                self.assertEqual(outcome,"REOPEN_AFTER_RESTART_DIVERGED" if lost else
                                 "REOPEN_GOAL_PROGRESS_DIVERGED" if wrong_goal else probe.PASS)
                self.assertEqual(restarts,[True])
