import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from dreaming_slp.bridge import dispatch
from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox
from dreaming_slp.store import Principal,Store
from scripts.probe_orca_worktree_changes import create_repo,_git,_task
from scripts import probe_orca_folder_retention as proof
from scripts.probe_orca_folder_retention import (ARTIFACT, ARTIFACTS, CONTENT, FILE, HANDLES, MODIFIED,
                                                      PASS, RESTORED, RETIRED, SHARED, exercise,
                                                      seed_dirty_checkout, seed_recovery_base)

class InstalledRetentionTests(unittest.TestCase):
    def test_native_accessibility_requires_same_identity_and_exact_success_marker(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            executable = base/"System32/WindowsPowerShell/v1.0/powershell.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            env = {"SystemRoot":str(base)}
            a,b = ("a"*8+"-0000-4000-8000-"+"0"*12,"b"*8+"-0000-4000-8000-"+"0"*12)
            with patch.object(proof.subprocess,"run",return_value=SimpleNamespace(
                    returncode=0,stdout=b"WORKTREE_RETENTION_UIA_MATCHED\n")) as native:
                self.assertEqual(proof.observe_accessibility(env,123,456,a,a,"select",identity=lambda: True),
                                 "UIA_SCOPE_UNCONFIRMED")
                native.assert_not_called()
                scopes = iter((True,False))
                self.assertEqual(proof.observe_accessibility(env,123,456,a,b,"stop",identity=lambda: next(scopes)),
                                 "UIA_DESKTOP_CHANGED")
                self.assertIsNone(proof.observe_accessibility(env,123,456,a,b,"dirty",identity=lambda: True))
                self.assertEqual(native.call_args.args[0][-5:],["456","123",a,b,"dirty"])


    def test_real_git_and_owner_stop_preserve_pending_artifacts(self):
        for fault in (None,"original-artifact","restored-runtime-data","restored-deleted-file"):
            with self.subTest(fault=fault), TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                repo = create_repo(root,os.environ)
                seed_recovery_base(repo,os.environ)
                box = Runbox(repo,root/"allocations")
                store = Store(root/"fixture.sqlite")
                kernel = Kernel(store)
                head = _git(repo,os.environ,"rev-parse","HEAD").decode().strip()
                runs = ("aaa","bbb")
                for i,run in enumerate(runs):
                    actor = Principal("human",frozenset({"CreateRun@run/"+run}))
                    kernel.command(actor,run,"CreateRun",{"version":0,"generation":1,"key":"create",
                        "payload":{"objective":"fixture","lead":"lead-"+run,"supervisor":"super-"+run}})
                    path = box.allocate(HANDLES[i],head)
                    (path.parent/"data"/ARTIFACT).write_bytes(ARTIFACTS[i])
                    if i == 0:
                        seed_dirty_checkout(path)
                    _task(kernel,run,HANDLES[i])
                calls = []

                def ui(run,neighbor,stage):
                    calls.append((run,stage))
                    self.assertNotEqual(run,neighbor)
                    if stage == "stop":
                        with store.read_snapshot() as db:
                            instance = store.instance(db)
                        actor = Principal("human",frozenset({"StopRun@run/"+run}))
                        dispatch(store,actor,{"schemaVersion":1,"stream":"run/"+run,"operation":"OwnerStopRun",
                            "body":{"version":3,"generation":1,"storeInstance":instance,"key":"stop-1","payload":{}}},
                            runbox_host=box)
                    if stage == "released" and fault == "original-artifact":
                        (box.root/HANDLES[1]/"data"/ARTIFACT).write_bytes(b"synthetic replacement content")

                restore = box.restore
                def replay(*args):
                    path = restore(*args)
                    if fault == "restored-runtime-data":
                        (path.parent/"data"/ARTIFACT).write_bytes(b"unexpected synthetic runtime data")
                    elif fault == "restored-deleted-file":
                        (path/RETIRED).write_bytes(b"unexpected restored deletion")
                    return path

                with patch.object(box,"restore",side_effect=replay):
                    result = exercise(store,box,runs,os.environ,ui=ui)
                expected = {"original-artifact":"RETENTION_ARTIFACT_CHANGED",
                            "restored-runtime-data":"RECOVERY_FRESH_CHECKOUT_UNCONFIRMED",
                            "restored-deleted-file":"RECOVERY_FRESH_CHECKOUT_UNCONFIRMED"}
                self.assertEqual(result,expected.get(fault,PASS))
                restored = box.root/RESTORED
                if fault == "original-artifact":
                    self.assertFalse(restored.exists())
                elif fault is None:
                    self.assertEqual((restored/"work"/FILE).read_bytes(),CONTENT)
                    self.assertEqual((restored/"work"/SHARED).read_bytes(),MODIFIED)
                    self.assertFalse((restored/"work"/RETIRED).exists())
                    self.assertTrue((repo/RETIRED).is_file())
                    self.assertNotEqual((repo/SHARED).read_bytes(),MODIFIED)
                    self.assertEqual(list((restored/"data").iterdir()),[])
                    with store.read_snapshot() as db:
                        self.assertIsNone(db.execute("SELECT 1 FROM kernel_worktree_refs WHERE worktree=?",
                                                     (RESTORED,)).fetchone())
                self.assertEqual(calls,[("bbb","select"),("bbb","clean"),("aaa","select"),("aaa","dirty"),
                    ("aaa","stop"),("aaa","dirty"),("bbb","select"),("bbb","released"),("aaa","select"),("aaa","dirty")])
