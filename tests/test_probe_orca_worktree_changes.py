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
                box=Runbox(repo,data/"wb")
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

    def test_only_two_fresh_fixture_runs_are_admitted_before_allocating_worktrees(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            data = root / "db"
            data.mkdir()
            stage_data = root / "stage-data"
            stage_data.mkdir()
            staged = root / "stage"
            python = Path(sys.executable)
            stage(staged, stage_data, python)
            repo = probe.create_repo(root, os.environ)
            box = Runbox(repo, data / "runbox")
            store = Store(data / "dreaming-slp.sqlite")
            kernel = Kernel(store)
            def create(objective):
                run = str(uuid4())
                actor = Principal("human", frozenset({"CreateRun@run/" + run}))
                kernel.command(actor, run, "CreateRun", {"version": 0, "generation": 1, "key": "create",
                    "payload": {"lead": "lead-" + run, "supervisor": "supervisor-" + run, "objective": objective}})
                return run

            a = create("Synthetic file isolation")
            b = create("Synthetic file isolation")
            def scoped(runs, runbox=box.root):
                return probe.fresh_fixture_snapshots(staged, data, runbox, os.environ, runs, python=python)

            saved = scoped([a, b])
            self.assertEqual([row["stream"] for row in saved], ["run/" + a, "run/" + b])
            self.assertEqual(saved[0]["storeInstance"], saved[1]["storeInstance"])
            self.assertIsNone(scoped([a, a]))
            self.assertIsNone(scoped([a, b], root))
            lead = Principal("lead-" + b, frozenset({"AddTask@run/" + b}))
            kernel.command(lead, b, "AddTask", {"version": 1, "generation": 1, "key": "extra",
                "payload": {"taskId": "already-used", "criteria": ["fixture"],
                            "contract": {"goal": "fixture", "scope": "local", "output": "receipt"}}})
            self.assertIsNone(scoped([a, b]))
            c = create("Other run")
            self.assertIsNone(scoped([a, c]))
            response = [success("dreaming.create", a), success("dreaming.ackCreate", True),
                        success("dreaming.create", c), success("dreaming.ackCreate", True)]
            with patch.object(probe.Runbox, "allocate") as allocate:
                def reply(_method, _body):
                    return response.pop(0)
                self.assertEqual(probe.exercise_file_changes(reply, staged, data, box.root, os.environ, repo,
                                                             python=python), "FILE_CHANGES_FIXTURE_SCOPE_UNCONFIRMED")
                allocate.assert_not_called()
            self.assertEqual(probe._git(repo, os.environ, "status", "--porcelain"), b"")
