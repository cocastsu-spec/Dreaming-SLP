import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox
from dreaming_slp.store import Principal, Rejected, Store
from dreaming_slp.worktree_changes import task_changes
from scripts import probe_orca_worktree_changes as probe
from scripts.stage_orca import stage


def success(action,data):
    return 0,{"ok":True,"result":{"pluginKey":"local.slp-control","name":action,"result":data}}


def denied(action,reason):
    return 1,{"ok":False,"error":{"code":"plugin_request_failed","data":{"requestCode":"action_failed"},
              "message":f"local.slp-control answered {action} with action_failed: {reason}"}}


class FileChangesProofTest(unittest.TestCase):
    def test_real_git_and_database_reject_cross_run_changes_or_commit_mixup(self):
        for corrupt in (False,True):
            with self.subTest(corrupt=corrupt), TemporaryDirectory() as folder:
                root=Path(folder).resolve()
                # Rehearse behavior under the validator temp directory without
                # reproducing the full Orca profile nesting a second time.
                data=root/"db"
                data.mkdir(parents=True)
                repo=probe.create_repo(root,os.environ)
                box=Runbox(repo,root/"wb")
                store=Store(data/"dreaming-slp.sqlite")
                kernel=Kernel(store)
                calls=[]
                runs=set()
                def call(action,payload):
                    if action=="dreaming.create":
                        run=str(uuid4())
                        actor=Principal("human",frozenset({"CreateRun@run/"+run}))
                        kernel.command(actor,run,"CreateRun",{"version":0,"generation":1,"key":"create",
                            "payload":{"lead":"lead-"+run,"supervisor":"supervisor-"+run,"objective":payload["objective"]}})
                        runs.add(run)
                        return success(action,run)
                    if action=="dreaming.ackCreate":
                        return success(action,payload["run"] in runs)
                    calls.append((action,payload))
                    run=payload["run"]
                    if run not in runs:
                        return denied(action,"SCOPE_DENIED")
                    actor=Principal("human",frozenset({"WorktreeChanges@run/"+run}))
                    selection={k:v for k,v in payload.items() if k not in {"run","taskId"}}
                    try:
                        result=task_changes(store,actor,run,payload["taskId"],box,selection=selection)
                    except Rejected as error:
                        return denied(action,str(error))
                    if corrupt and result["committed"]:
                        result["committed"][0]["path"]=probe.MARKERS[1]
                    return success(action,result)
                staged=root/"stage"
                staging_data=root/"staging-data"
                staging_data.mkdir()
                stage(staged,staging_data,Path(sys.executable))
                with patch("scripts.probe_orca_run_snapshot.PYTHON",sys.executable):
                    self.assertEqual(probe.exercise_file_changes(call,staged,data,box.root,os.environ,repo),
                                     "FILE_CHANGES_COMMIT_CROSSED_SCOPE" if corrupt else probe.PASS)
                self.assertEqual(len(calls),7)
