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


    def test_select_timeout_reports_only_exact_closed_phase_and_never_replays(self):
        with TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            executable = base/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            env = {"SystemRoot":str(base)}
            a,b = ("a"*8+"-0000-4000-8000-"+"0"*12,"b"*8+"-0000-4000-8000-"+"0"*12)
            for stage, output, expected in (
                    ("select",b"RETENTION_SELECT_SELECTION_READING\r\nRETENTION_SELECT_SWITCH_ATTEMPTED\nprivate output",
                     "UIA_TIMEOUT_SWITCH_ATTEMPTED"),
                    ("select",b"RETENTION_SELECT_SWITCH_VERIFYING private", "UIA_TIMEOUT"),
                    ("dirty",b"RETENTION_SELECT_ROOT_ATTACHING", "UIA_TIMEOUT")):
                error = proof.subprocess.TimeoutExpired("fixture",30,stderr=output)
                with self.subTest(stage=stage,expected=expected), patch.object(
                        proof.subprocess,"run",side_effect=error) as native:
                    self.assertEqual(proof.observe_accessibility(env,123,456,a,b,stage,identity=lambda: True),expected)
                    native.assert_called_once()

    def test_select_batches_tree_reads_and_marks_the_single_dispatch(self):
        source = Path(proof.__file__).with_name("probe_orca_retention_accessibility.ps1").read_text()
        query = source.split("function Read-Selection",1)[1].split("function Is-Selected",1)[0]
        self.assertEqual(query.count("$root.FindAll("),1)
        self.assertIn(".Cached.Name",query)
        select = source.rsplit("if ($Stage -ceq 'select') {",1)[1].split("} elseif ($Stage -ceq 'stop')",1)[0]
        self.assertEqual(select.count("$invoke.Invoke()"),1)
        self.assertNotIn("Find-Exact",select)
        self.assertLess(select.index("SWITCH_ATTEMPTED"),select.index("$invoke.Invoke()"))
        self.assertLess(select.index("$invoke.Invoke()"),select.index("SWITCH_VERIFYING"))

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
