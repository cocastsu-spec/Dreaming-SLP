from concurrent.futures import ThreadPoolExecutor
from errno import ENOSPC
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch

from dreaming_slp import runbox
from dreaming_slp.bridge import dispatch
from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox, RunboxError
from dreaming_slp.store import Principal, Rejected, Store


@unittest.skipUnless(shutil.which("git"), "Git required")
class RunboxTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "seed").write_text("base", encoding="utf-8")
        self.git("add", "seed")
        self.git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "base")
        self.commit = self.git("rev-parse", "HEAD")
        self.box = Runbox(self.repo, root / "runboxes")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def test_isolation_preflight_never_runs_git_or_allocates_for_unsupported_tier(self):
        root = self.box.root / "not-created"
        before = self.git("worktree", "list", "--porcelain")
        with patch("dreaming_slp.runbox.subprocess.run", side_effect=AssertionError("no Git or workload")):
            for tier in ("process","wsl2","container","vm","remote"):
                with self.subTest(tier=tier):
                    self.assertEqual(runbox.inspect_host(self.box.repo,root,tier),
                        {"backend":"worktree","requestedTier":tier,"processIsolation":False,"status":"TIER_UNSUPPORTED"})
            with self.assertRaisesRegex(RunboxError, "^INVALID_ISOLATION_TIER$"):
                runbox.inspect_host(self.box.repo,root,["worktree"])
        self.assertFalse(root.exists())
        self.assertEqual(self.git("worktree", "list", "--porcelain"),before)

    def test_allocations_reject_device_keys_without_touching_git_or_files(self):
        before = self.git("worktree", "list", "--porcelain")
        with patch("dreaming_slp.runbox._git", side_effect=AssertionError("must not query Git")):
            for key in ("CoN", "NuL", "COM9", "lPt1", "aux", "prn"):
                with self.subTest(key=key), self.assertRaisesRegex(RunboxError, "^INVALID_KEY$"):
                    self.box.allocate(key, self.commit)
        self.assertEqual(list(self.box.root.iterdir()), [])
        self.assertEqual(self.git("worktree", "list", "--porcelain"), before)
        self.assertTrue(self.box.allocate("con-fixture", self.commit).is_dir())

    def test_existing_non_directory_runbox_key_cannot_be_used(self):
        candidate = self.box.root / "existing"
        candidate.write_text("untouched", encoding="utf-8")
        with self.assertRaisesRegex(RunboxError, "^UNSAFE_PATH$"):
            self.box.allocate("existing", self.commit)
        with self.assertRaisesRegex(RunboxError, "^UNSAFE_PATH$"):
            self.box.release_worktree("existing")
        self.assertEqual(candidate.read_text(encoding="utf-8"), "untouched")

    def test_capacity_reserves_incomplete_setup_across_processes(self):
        box = Runbox(self.repo,self.box.root,max_active=1)
        started,finish = Event(),Event()
        def prepare(work):
            started.set()
            if not finish.wait(8):
                raise RuntimeError("fixture did not release")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(box._allocate,"first",self.commit,reuse=False,prepare=prepare)
            try:
                self.assertTrue(started.wait(5))
                denial = subprocess.run([sys.executable,"-B","-c", """
import sys
from dreaming_slp.runbox import Runbox,RunboxError
try:
    Runbox(sys.argv[1],sys.argv[2],max_active=1).allocate("second",sys.argv[3])
except RunboxError as exc:
    print(exc)
    raise SystemExit(3)
""",str(self.repo),str(box.root),self.commit],capture_output=True,text=True,timeout=5,check=False)
                self.assertEqual((denial.returncode,denial.stdout.strip()),(3,"ALLOCATION_CAPACITY_EXHAUSTED"))
                self.assertFalse((box.root/"second").exists())
                self.assertFalse((box.root/"first"/"allocation.json").exists())
            finally:
                finish.set()
            first = pending.result()
        self.assertEqual(box.allocate("first",self.commit),first)
        (first/"seed").write_text("retained work",encoding="utf-8")
        self.assertEqual(box.release_worktree("first")["status"],"retained")
        with self.assertRaisesRegex(RunboxError,"^ALLOCATION_CAPACITY_EXHAUSTED$"):
            box.allocate("second",self.commit)
        (first/"seed").write_text("base",encoding="utf-8")
        self.assertEqual(box.release_worktree("first")["status"],"released")
        self.assertTrue((first.parent/"data").is_dir())
        self.assertTrue(box.allocate("second",self.commit).is_dir())

    def test_no_space_before_git_checkout_releases_reservation_for_exact_retry(self):
        box = Runbox(self.repo, self.box.root, max_active=2)
        neighbor = box.allocate("neighbor", self.commit)
        (neighbor / "seed").write_text("neighbor dirty", encoding="utf-8")
        (self.repo / "seed").write_text("source dirty", encoding="utf-8")
        before = self.git("worktree", "list", "--porcelain")
        failed_location = box.root / "retry"
        mkdir = Path.mkdir

        def fail_runtime_temp(path, *args, **kwargs):
            if path == failed_location / "tmp":
                self.assertTrue((failed_location / "data").is_dir())
                raise OSError(ENOSPC, "fixture runtime temp")
            return mkdir(path, *args, **kwargs)

        # Fail before Git can create or register the new checkout.
        with patch.object(Path, "mkdir", new=fail_runtime_temp):
            with self.assertRaises(OSError) as failure:
                box.allocate("retry", self.commit)
        self.assertEqual(failure.exception.errno, ENOSPC)
        self.assertFalse(failed_location.exists())
        self.assertEqual(self.git("worktree", "list", "--porcelain"), before)
        self.assertEqual(list(box.root.iterdir()), [neighbor.parent])

        work = box.allocate("retry", self.commit)
        self.assertEqual(box.allocate("retry", self.commit), work)
        self.assertEqual(box._registered_paths(), {box.repo, neighbor, work})
        command = ["-c", "from pathlib import Path; print(Path('seed').read_text())"]
        for key, expected in (("retry", "base"), ("neighbor", "neighbor dirty")):
            with self.subTest(key=key):
                result = box.run_python(key, command)
                self.assertEqual((result.returncode, result.stdout.strip()), (0, expected))
        self.assertEqual((self.repo / "seed").read_text(encoding="utf-8"), "source dirty")

    def test_uncertain_inventory_does_not_free_a_capacity_slot(self):
        box = Runbox(self.repo,self.box.root,max_active=1)
        def abort(_):
            raise RuntimeError("fixture interrupted setup")
        with self.assertRaisesRegex(RuntimeError,"fixture interrupted"):
            box._allocate("incomplete",self.commit,reuse=False,prepare=abort)
        with self.assertRaisesRegex(RunboxError,"^ALLOCATION_CAPACITY_EXHAUSTED$"):
            box.allocate("new",self.commit)
        self.assertFalse((box.root/"new").exists())
        self.assertIn("incomplete",self.git("worktree","list","--porcelain"))

    def test_restart_reconciles_only_the_exact_ready_checkout_without_replaying_setup(self):
        crashed = subprocess.run([sys.executable,"-B","-c", """
import os,sys
from dreaming_slp.runbox import Runbox
box=Runbox(sys.argv[1],sys.argv[2],max_active=1)
box._publish_allocation=lambda *args: os._exit(37)
box.allocate("ready",sys.argv[3])
""",str(self.repo),str(self.box.root),self.commit],capture_output=True,timeout=10,check=False)
        self.assertEqual(crashed.returncode,37,crashed.stderr)
        box = Runbox(self.repo,self.box.root,max_active=1)
        location = box.root/"ready"
        work = location/"work"
        before = self.git("worktree","list","--porcelain")
        pending = (location/"allocation.ready").read_bytes()
        self.assertFalse((location/"allocation.json").exists())
        with self.assertRaisesRegex(RunboxError,"^ALLOCATION_CONFLICT$"):
            box.reconcile_prepared_allocation("ready","0"*len(self.commit))
        (work/"fixture-private").touch()
        with self.assertRaisesRegex(RunboxError,"^ALLOCATION_RECONCILE_REQUIRED$"):
            box.reconcile_prepared_allocation("ready",self.commit)
        self.assertEqual((location/"allocation.ready").read_bytes(),pending)
        self.assertTrue((work/"fixture-private").is_file())
        (work/"fixture-private").unlink()
        self.assertEqual(box.reconcile_prepared_allocation("ready",self.commit),work)
        self.assertEqual(box.reconcile_prepared_allocation("ready",self.commit),work)
        self.assertFalse((location/"allocation.ready").exists())
        self.assertEqual((location/"allocation.json").read_bytes(),pending)
        self.assertEqual(self.git("worktree","list","--porcelain"),before)
        self.assertEqual(box.run_python("ready",["-c","from pathlib import Path; print(Path('seed').read_text())"]).stdout.strip(),"base")

    def test_pending_receipt_without_ready_boundary_never_becomes_runnable(self):
        work = self.box.allocate("pending",self.commit)
        (work.parent/"allocation.json").replace(work.parent/"allocation.pending")
        with self.assertRaisesRegex(RunboxError,"^ALLOCATION_RECONCILE_REQUIRED$"):
            self.box.reconcile_prepared_allocation("pending",self.commit)
        self.assertTrue((work.parent/"allocation.pending").is_file())
        self.assertFalse((work.parent/"allocation.json").exists())

    def test_reparse_directory_metadata_is_rejected_before_resolution(self):
        flags = Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with patch("dreaming_slp.runbox._optional_lstat", return_value=flags), \
             patch.object(Path, "resolve", side_effect=AssertionError("must not resolve a reparse point")):
            with self.assertRaisesRegex(RunboxError, "^UNSAFE_PATH$"):
                self.box.allocate("junction", self.commit)

    def test_isolated_worktree_dataset_and_environment(self):
        a, b = (self.box.allocate(key, self.commit) for key in ("a", "b"))
        (a / "seed").write_text("a", encoding="utf-8")
        (b / "seed").write_text("b", encoding="utf-8")
        script = "from pathlib import Path; import os; print(Path('seed').read_text()); print(os.environ['DREAMING_SLP_DATA_DIR'])"
        for key, path in (("a", a), ("b", b)):
            result = self.box.run_python(key, ["-c", script])
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.splitlines(), [key, str(path.parent / "data")])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.box.release_worktree("a")["status"], "retained")
        self.assertTrue(a.is_dir())

    def test_concurrent_allocations_keep_live_ports_cwd_and_runtime_dirs_separate(self):
        # The test asks the OS for loopback ports; this isn't a product port allocator.
        script = """
import json,os,socket,tempfile
from pathlib import Path
value=Path('seed').read_text(encoding='utf-8')
data=Path(os.environ['DREAMING_SLP_DATA_DIR']).resolve()
temp=Path(tempfile.gettempdir()).resolve()
(temp/'same-output').write_text(value,encoding='utf-8')
with socket.socket() as listener:
    listener.bind(('127.0.0.1',0))
    listener.listen()
    listener.settimeout(8)
    pending=data/'ready.pending'
    pending.write_text(json.dumps({'port':listener.getsockname()[1],'cwd':str(Path.cwd().resolve()),
                                   'temp':str(temp),'data':str(data)}),encoding='utf-8')
    pending.replace(data/'ready.json')
    peer,_=listener.accept()
    with peer:
        peer.sendall((value+'\\n').encode('ascii'))
"""
        worktrees = {key:self.box.allocate(key,self.commit) for key in ("left","right")}
        (self.repo/"seed").write_text("base dirty",encoding="utf-8")
        for key, work in worktrees.items():
            (work/"seed").write_text(key,encoding="utf-8")
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {key:pool.submit(self.box.run_python,key,["-c",script],timeout=12) for key in worktrees}
            def wait_ready(key, work):
                path = work.parent/"data"/"ready.json"
                deadline = time.monotonic()+6
                while not path.exists():
                    if futures[key].done():
                        self.fail(f"fixture exited early: {futures[key].result().stderr}")
                    if time.monotonic()>=deadline:
                        self.fail("no fixture readiness record")
                    time.sleep(0.02)
                return json.loads(path.read_text(encoding="utf-8"))
            ready = {key:wait_ready(key,work) for key,work in worktrees.items()}
            self.assertTrue(all(not task.done() for task in futures.values()))
            self.assertEqual(len({row["port"] for row in ready.values()}),2)
            for key, work in worktrees.items():
                row = ready[key]
                self.assertEqual(Path(row["cwd"]),work)
                self.assertEqual(Path(row["data"]),work.parent/"data")
                self.assertEqual(Path(row["temp"]),work.parent/"tmp")
                with socket.create_connection(("127.0.0.1",row["port"]),timeout=3) as client:
                    with client.makefile("rb") as stream:
                        self.assertEqual(stream.readline(16),key.encode()+b"\n")
                self.assertEqual(futures[key].result(timeout=5).returncode,0)
                self.assertEqual((work.parent/"tmp"/"same-output").read_text(encoding="utf-8"),key)
        self.assertEqual((self.repo/"seed").read_text(encoding="utf-8"),"base dirty")

    def test_change_listing_does_not_write_index_or_take_optional_lock(self):
        work = self.box.allocate("read-only",self.commit)
        (work/"seed").write_text("changed",encoding="utf-8")
        index = Path(subprocess.check_output(["git","-C",str(work),"rev-parse","--path-format=absolute",
                                               "--git-path","index"],text=True).strip())
        before = index.read_bytes()
        lock = index.with_name(index.name+".lock")
        lock.write_bytes(b"synthetic reserved lock")
        self.assertEqual(self.box.changes("read-only")["pending"],
                         [{"path":"seed","index":" ","workingTree":"M"}])
        self.assertEqual(index.read_bytes(),before)
        self.assertEqual(lock.read_bytes(),b"synthetic reserved lock")

    def test_changes_are_scoped_to_registered_worktrees_including_local_commits(self):
        a, b = (self.box.allocate(key, self.commit) for key in ("a", "b"))

        def git(work, *args):
            return subprocess.check_output(["git","-C",str(work),*args])

        (self.repo / "seed").write_text("outside both allocations",encoding="utf-8")
        (a / "seed").write_text("only A, committed",encoding="utf-8")
        git(a,"add","seed")
        git(a,"-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","candidate")
        (a / "seed").write_text("only A, working tree",encoding="utf-8")
        (a / "tệp mới").write_text("do not expose contents",encoding="utf-8")
        (b / "seed").write_text("only B, staged",encoding="utf-8")
        git(b,"add","seed")
        (b / "seed").write_text("only B, staged and modified",encoding="utf-8")
        (a.parent / "data" / "private").write_text("outside worktree",encoding="utf-8")
        git(a,"config","core.quotePath","true")
        common=git(a,"rev-parse","--path-format=absolute","--git-common-dir").decode().strip()
        with patch.dict(os.environ,{"GIT_DIR":common,"GIT_WORK_TREE":str(b)}):
            left,right=self.box.changes("a"),self.box.changes("b")
        self.assertEqual(left["base"],self.commit)
        self.assertNotEqual(left["head"],self.commit)
        self.assertEqual(left["committed"],[{"path":"seed","status":"M"}])
        self.assertEqual(left["pending"],[
            {"path":"seed","index":" ","workingTree":"M"},
            {"path":"tệp mới","index":"?","workingTree":"?"},
        ])
        self.assertEqual(right["head"],self.commit)
        self.assertEqual(right["committed"],[])
        self.assertEqual(right["pending"],[{"path":"seed","index":"M","workingTree":"M"}])
        self.assertNotIn("do not expose",repr(left))
        self.assertEqual((self.repo/"seed").read_text(encoding="utf-8"),"outside both allocations")
        with self.assertRaisesRegex(RunboxError,"CHANGE_LIST_LIMIT"):
            self.box.changes("a",maximum_paths=1)
        with self.assertRaisesRegex(RunboxError,"RECONCILE_REQUIRED"):
            self.box.changes("unregistered")

    def test_changes_require_effective_git_root_to_match_the_allocation(self):
        work, neighbor = (self.box.allocate(key, self.commit) for key in ("left", "right"))
        (work / "tệp của left").touch()
        (neighbor / "tệp của right").touch()
        self.git("config", "extensions.worktreeConfig", "true")
        def local_config(*args):
            subprocess.check_call(["git", "-C", str(work), "config", "--worktree", *args])

        local_config("core.worktree", neighbor.as_posix())
        with patch("dreaming_slp.runbox._change_fields", wraps=runbox._change_fields) as inspect_files:
            with self.assertRaisesRegex(RunboxError, "^ALLOCATION_RECONCILE_REQUIRED$"):
                self.box.changes("left")
            inspect_files.assert_not_called()
        self.assertEqual(self.box.retention("left"), {
            "status":"unverified","reason":"reconciliation_required",
        })
        self.assertEqual([p["path"] for p in self.box.changes("right")["pending"]], ["tệp của right"])
        local_config("--unset", "core.worktree")
        self.assertEqual([p["path"] for p in self.box.changes("left")["pending"]], ["tệp của left"])

    def test_changes_discard_advisory_results_if_git_root_cannot_be_reconfirmed(self):
        work, neighbor = (self.box.allocate(key, self.commit) for key in ("left", "right"))
        (work / "tệp của left").touch()
        expected = self.box._worktree_roots(work)
        with patch.object(self.box,"_worktree_roots",side_effect=[expected,(neighbor,expected[1])]) as roots:
            with self.assertRaisesRegex(RunboxError, "^ALLOCATION_RECONCILE_REQUIRED$"):
                self.box.changes("left")
        self.assertEqual(roots.call_count,2)
        self.assertEqual([p["path"] for p in self.box.changes("left")["pending"]], ["tệp của left"])

    def test_changes_keep_allocated_base_and_pending_reversal_separate(self):
        name = "bản nháp"
        (self.repo / name).write_bytes(b"allocated base")
        self.git("add", "--", name)
        self.git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "anchor")
        anchor = self.git("rev-parse", "HEAD")
        a, b = (self.box.allocate(key, anchor) for key in ("left", "right"))

        def commit(work, label):
            subprocess.check_call(["git", "-C", str(work), "add", "--", name])
            subprocess.check_call(["git", "-C", str(work), "-c", "user.name=fixture",
                                   "-c", "user.email=fixture@example.invalid", "commit", "-qm", label])

        (a / name).write_bytes(b"committed change")
        commit(a, "left")
        (a / name).write_bytes(b"allocated base")
        (b / name).write_bytes(b"neighbor")
        (self.repo / name).write_bytes(b"advanced default")
        commit(self.repo, "default")
        self.assertNotEqual(self.git("rev-parse", "HEAD"), anchor)
        self.assertEqual(subprocess.check_output(["git", "-C", str(a), "diff", anchor, "--", name]), b"")
        left, right = self.box.changes("left"), self.box.changes("right")
        self.assertEqual((left["base"], right["base"], right["head"]), (anchor, anchor, anchor))
        self.assertEqual(left["committed"], [{"path": name, "status": "M"}])
        self.assertEqual(left["pending"], [{"path": name, "index": " ", "workingTree": "M"}])
        self.assertEqual(right["committed"], [])
        self.assertEqual(right["pending"], [{"path": name, "index": " ", "workingTree": "M"}])

    def test_bridge_resolves_changes_from_run_task_and_rechecks_after_git(self):
        store = Store(self.repo.parent / "test.sqlite")
        kernel = Kernel(store)
        def command(run, actor, name, version, **payload):
            return kernel.command(Principal(actor,frozenset({f"{name}@run/{run}"})),run,name,
                                  {"version":version,"generation":1,"key":name,"payload":payload})
        for run,owner,label in (("A","alice","left"),("B","bob","right")):
            work = self.box.allocate(label, self.commit)
            (work/f"{label}-private").touch()
            command(run,owner,"CreateRun",0,lead=f"lead-{label}",supervisor=f"supervisor-{label}",objective="fixture")
            command(run,f"lead-{label}","AddTask",1,taskId="same-task",criteria=["isolated"],dependencies=[],
                    contract={"goal":"fixture","scope":"local","output":"changes"})
            command(run,f"lead-{label}","Assign",2,taskId="same-task",peer=f"peer-{label}",
                    reviewer=f"review-{label}",worktree=label)
        with store.read_snapshot() as db:
            instance=store.instance(db)
        def request(run, subject="alice", **body):
            viewer = Principal(subject,frozenset({f"WorktreeChanges@run/{run}"}))
            return dispatch(store,viewer,{"schemaVersion":1,"stream":f"run/{run}",
                                          "operation":"WorktreeChanges","body":{"taskId":"same-task","sequence":3,
                                          "attempt":1,"generation":1,"storeInstance":instance,**body}},
                            runbox_host=self.box)
        with patch.object(self.box,"changes", wraps=self.box.changes) as observe:
            with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
                request("B")
            with self.assertRaisesRegex(Rejected,"VALIDATION"):
                request("A",worktreeRef="right")
            with self.assertRaisesRegex(Rejected,"STORE_INSTANCE_CHANGED"):
                request("A",storeInstance="0"*32)
            for outdated in ({"sequence":2},{"attempt":2},{"generation":2}):
                with self.assertRaisesRegex(Rejected,"STALE_WORKTREE_READ"):
                    request("A",**outdated)
            observe.assert_not_called()
            result = request("A")
            observe.assert_called_once_with("left")
        self.assertEqual((result["run"],result["taskId"],result["attempt"]),("A","same-task",1))
        self.assertEqual(set(result),{"run","taskId","sequence","attempt","generation","storeInstance","pending","committed"})
        self.assertEqual([row["path"] for row in result["pending"]],["left-private"])
        self.assertNotIn(str(self.repo.parent),repr(result))
        self.assertEqual([r["path"] for r in request("B","lead-right")["pending"]],["right-private"])
        subprocess.check_call(["git","-C",str(self.box.root/"left"/"work"),
                               "update-index","--assume-unchanged","seed"])
        with self.assertRaisesRegex(Rejected,"^WORKTREE_INDEX_STATE_UNVERIFIED$"):
            request("A")
        self.assertEqual([r["path"] for r in request("B","lead-right")["pending"]],["right-private"])
        subprocess.check_call(["git","-C",str(self.box.root/"left"/"work"),
                               "update-index","--no-assume-unchanged","seed"])
        original = self.box.changes
        def concurrent_stop(ref):
            selected = original(ref)
            command("A","alice","StopRun",3)
            return selected
        with patch.object(self.box,"changes",side_effect=concurrent_stop):
            with self.assertRaisesRegex(Rejected,"STALE_WORKTREE_READ"):
                request("A")

    def test_retention_after_stop_does_not_adopt_sibling_task_or_release(self):
        store = Store(self.repo.parent/"retention.sqlite")
        kernel = Kernel(store)
        owners = {"A":"alice","B":"bob"}

        def command(run, subject, name, version, **payload):
            actor = Principal(subject,frozenset({f"{name}@run/{run}"}))
            return kernel.command(actor,run,name,
                                  {"version":version,"generation":1,"key":name,"payload":payload})

        paths = {}
        for run, owner in owners.items():
            paths[run] = self.box.allocate(run.lower(),self.commit)
            command(run,owner,"CreateRun",0,lead="lead-"+run,supervisor="super-"+run,objective="fixture")
            command(run,"lead-"+run,"AddTask",1,taskId="same",criteria=["isolated"],dependencies=[],
                    contract={"goal":"fixture","scope":"local","output":"retention"})
            command(run,"lead-"+run,"Assign",2,taskId="same",peer="peer-"+run,
                    reviewer="review-"+run,worktree=run.lower())
        private = paths["A"]/"tệp giữ lại.txt"
        private.write_bytes(b"retained")
        worktrees = self.git("worktree","list","--porcelain")
        with store.read_snapshot() as db:
            instance = store.instance(db)

        def request(run, sequence, subject=None, *, generation=1):
            viewer = Principal(subject or owners[run],frozenset({f"WorktreeRetention@run/{run}"}))
            body = {"taskId":"same","sequence":sequence,"generation":generation,"attempt":1,"storeInstance":instance}
            return dispatch(store,viewer,{"schemaVersion":1,"stream":"run/"+run,
                            "operation":"WorktreeRetention","body":body},runbox_host=self.box)

        def assert_receipt(run, sequence, status, reason, *, generation=1):
            self.assertEqual(request(run,sequence,generation=generation),{"run":run,"taskId":"same","sequence":sequence,
                "generation":generation,"attempt":1,"storeInstance":instance,"status":status,"reason":reason})

        assert_receipt("A",3,"retained","worktree_files_present")
        assert_receipt("B",3,"present","no_checkout_changes_observed")
        command("A","alice","StopRun",3)
        with self.assertRaisesRegex(Rejected,"^STALE_WORKTREE_READ$"):
            request("A",3)
        with self.assertRaisesRegex(Rejected,"^STALE_WORKTREE_READ$"):
            request("A",4)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            request("B",3,subject="alice")
        assert_receipt("A",4,"retained","worktree_files_present",generation=2)
        assert_receipt("B",3,"present","no_checkout_changes_observed")
        self.assertEqual(self.git("worktree","list","--porcelain"),worktrees)
        self.assertEqual(private.read_bytes(),b"retained")
        self.assertEqual(self.box.release_worktree("b")["status"],"released")
        assert_receipt("B",3,"released","data_preserved_by_policy")
        assert_receipt("A",4,"retained","worktree_files_present",generation=2)
        self.assertFalse(paths["B"].exists())
        self.assertNotIn(paths["B"].as_posix(),self.git("worktree","list","--porcelain").replace("\\","/"))
        self.assertEqual(private.read_bytes(),b"retained")

    def test_retention_is_read_only_and_distinguishes_dirty_pending_and_released(self):
        work = self.box.allocate("retention",self.commit)
        location = work.parent
        def expect(status, reason):
            self.assertEqual(self.box.retention("retention"),{"status":status,"reason":reason})
        expect("present","no_checkout_changes_observed")
        fixture = work/"tệp-riêng.txt"
        fixture.write_text("do not remove",encoding="utf-8")
        expect("retained","worktree_files_present")
        self.assertEqual(fixture.read_text(encoding="utf-8"),"do not remove")
        guard = location/"operation.guard"
        guard.mkdir()
        expect("retained","worktree_operation_active_or_uncertain")
        self.assertTrue(guard.is_dir())
        guard.rmdir()
        pending = location/"release.pending"
        pending.touch()
        expect("unverified","reconciliation_required")
        self.assertTrue(pending.is_file())
        pending.unlink()
        fixture.unlink()
        self.assertEqual(self.box.release_worktree("retention")["status"],"released")
        receipt = location/"release.json"
        prior = receipt.read_bytes()
        expect("released","data_preserved_by_policy")
        self.assertEqual(receipt.read_bytes(),prior)
        work.mkdir()
        expect("unverified","reconciliation_required")
        self.assertTrue(work.is_dir())

    def test_retention_does_not_report_clean_if_head_moves_during_status(self):
        work = self.box.allocate("head-race",self.commit)
        other = self.box.allocate("unchanged",self.commit)
        self.assertEqual(self.box.retention("head-race")["status"],"present")
        original = runbox._change_fields

        def advance_head(path, *args):
            result = original(path,*args)
            if path == work and args[0] == "status":
                subprocess.check_call(["git","-C",str(work),"-c","user.name=fixture",
                    "-c","user.email=fixture@example.invalid","commit","--allow-empty","-qm","new head"])
            return result

        with patch("dreaming_slp.runbox._change_fields",side_effect=advance_head):
            report = self.box.retention("head-race")
        self.assertEqual(report,{"status":"retained","reason":"worktree_head_changed"})
        self.assertEqual(self.box.retention("unchanged")["status"],"present")
        self.assertTrue(work.is_dir() and other.is_dir())
        self.assertFalse((work.parent/"release.pending").exists())

    def test_retention_discards_result_when_checkout_identity_changes_during_read(self):
        work, neighbor = (self.box.allocate(key,self.commit) for key in ("left","right"))
        roots = self.box._worktree_roots(work)
        with patch.object(self.box,"_worktree_roots",side_effect=[roots,(neighbor,roots[1])]):
            self.assertEqual(self.box.retention("left"),
                             {"status":"unverified","reason":"reconciliation_required"})
        self.assertEqual(self.box.retention("right")["status"],"present")

    def test_tier_fails_closed_and_clean_release_retains_data(self):
        with self.assertRaisesRegex(RunboxError, "UNSUPPORTED"):
            self.box.allocate("unsupported", self.commit, tier="sandbox")
        self.assertFalse((self.box.root / "unsupported").exists())
        work = self.box.allocate("clean", self.commit)
        (work.parent / "data" / "evidence").write_text("proof", encoding="utf-8")
        self.assertEqual(self.box.release_worktree("clean"), {"status": "released", "dataRetained": True})
        self.assertFalse(work.exists())
        self.assertEqual((work.parent / "data" / "evidence").read_text(encoding="utf-8"), "proof")

    def test_cleanup_retains_clean_worktree_while_an_independent_handle_executes(self):
        work = self.box.allocate("active", self.commit)
        self.box.allocate("unrelated", self.commit)
        data = work.parent / "data"
        other = Runbox(self.repo, self.box.root)
        script = (
            "import os,time; from pathlib import Path; "
            "p=Path(os.environ['DREAMING_SLP_DATA_DIR']); (p/'ready').touch(); "
            "exec(\"while not (p/'finish').exists(): time.sleep(.02)\"); "
            "print(Path('seed').read_text(encoding='utf-8'))"
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.box.run_python, "active", ["-c", script], timeout=15)
            try:
                deadline = time.monotonic() + 8
                while not (data / "ready").exists():
                    if future.done() or time.monotonic() >= deadline:
                        self.fail("fixture did not signal active execution")
                    time.sleep(.02)
                self.assertEqual(other.release_worktree("active"),
                                 {"status": "retained", "reason": "worktree_operation_active_or_uncertain"})
                self.assertTrue(work.is_dir())
                with self.assertRaisesRegex(RunboxError, "WORKTREE_OPERATION_ACTIVE_OR_UNCERTAIN"):
                    other.snapshot("active")
                self.assertEqual(other.release_worktree("unrelated")["status"], "released")
                with self.assertRaisesRegex(RunboxError, "WORKTREE_OPERATION_ACTIVE_OR_UNCERTAIN"):
                    other.run_python("active", ["-c", "raise AssertionError('must not run')"])
            finally:
                (data / "finish").touch()
            result = future.result(timeout=8)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "base"))
        self.assertEqual(other.release_worktree("active")["status"], "released")

    def test_interrupted_operation_guard_is_not_cleared_automatically(self):
        work = self.box.allocate("uncertain", self.commit)
        guard = work.parent / "operation.guard"
        guard.mkdir()
        reopened = Runbox(self.repo, self.box.root)
        self.assertEqual(reopened.release_worktree("uncertain")["status"], "retained")
        with self.assertRaisesRegex(RunboxError, "WORKTREE_OPERATION_ACTIVE_OR_UNCERTAIN"):
            reopened.run_python("uncertain", ["-c", "raise AssertionError('must not run')"])
        self.assertTrue(guard.is_dir())
        self.assertTrue(work.is_dir())
        self.assertFalse((work.parent / "release.pending").exists())

    def test_direct_python_timeout_retains_guard_for_reconciliation(self):
        work = self.box.allocate("timeout", self.commit)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.box.run_python("timeout", ["-c", "import time; time.sleep(5)"], timeout=.2)
        self.assertTrue((work.parent / "operation.guard").is_dir())
        self.assertEqual(self.box.release_worktree("timeout")["status"], "retained")

    def test_clean_release_receipt_replays_after_restart_but_an_unknown_reappearance_does_not(self):
        work = self.box.allocate("replay",self.commit)
        expected = {"status":"released","dataRetained":True}
        self.assertEqual(self.box.release_worktree("replay"),expected)
        reopened = Runbox(self.repo,self.box.root)
        self.assertEqual(reopened.release_worktree("replay"),expected)
        work.mkdir()
        marker = work / "keep"
        marker.write_text("foreign",encoding="utf-8")
        with self.assertRaisesRegex(RunboxError,"RELEASE_RECONCILE_REQUIRED"):
            reopened.release_worktree("replay")
        self.assertEqual(marker.read_text(encoding="utf-8"),"foreign")

    def test_interrupted_release_never_retries_removal_without_reconciliation(self):
        work = self.box.allocate("interrupted",self.commit)
        (work.parent/"release.pending").touch()
        for call in (lambda:self.box.release_worktree("interrupted"),
                     lambda:self.box.run_python("interrupted",["-c","raise SystemExit(9)"])):
            with self.assertRaisesRegex(RunboxError,"RELEASE_RECONCILE_REQUIRED"):
                call()
        self.assertTrue(work.is_dir())

    def test_reconcile_finishes_interrupted_receipt_without_repeating_git_removal(self):
        work = self.box.allocate("finish-release",self.commit)
        evidence = work.parent/"data"/"keep"
        evidence.write_text("fixture evidence",encoding="utf-8")
        with patch.object(Path,"replace",side_effect=OSError("receipt publication interrupted")):
            with self.assertRaisesRegex(OSError,"receipt publication interrupted"):
                self.box.release_worktree("finish-release")
        self.assertFalse(work.exists())
        self.assertTrue((work.parent/"release.pending").is_file())
        reopened = Runbox(self.repo,self.box.root)
        with patch("dreaming_slp.runbox._git",side_effect=AssertionError("must not reissue any Git mutation")):
            receipt = reopened.reconcile_release("finish-release")
            self.assertEqual(receipt,{"status":"released","dataRetained":True})
            self.assertEqual(reopened.release_worktree("finish-release"),receipt)
        self.assertFalse((work.parent/"release.pending").exists())
        self.assertEqual(evidence.read_text(encoding="utf-8"),"fixture evidence")

    def test_reconcile_retains_live_or_still_registered_worktree(self):
        work = self.box.allocate("registered-release",self.commit)
        member = work/"seed"
        real_git = runbox._git
        def fail_remove(cwd,*args):
            if args[:2] == ("worktree","remove"):
                raise RunboxError("fixture removal interrupted")
            return real_git(cwd,*args)
        with patch("dreaming_slp.runbox._git",side_effect=fail_remove):
            with self.assertRaisesRegex(RunboxError,"fixture removal interrupted"):
                self.box.release_worktree("registered-release")
        reopened = Runbox(self.repo,self.box.root)
        with self.assertRaisesRegex(RunboxError,"RELEASE_RECONCILE_REQUIRED"):
            reopened.reconcile_release("registered-release")
        self.assertEqual(member.read_text(encoding="utf-8"),"base")
        moved = work.with_name("fixture-detach")
        work.rename(moved)
        try:
            entries = self.git("worktree","list","--porcelain","-z").split("\0")
            self.assertIn(work,[Path(row[9:]).resolve() for row in entries if row.startswith("worktree ")])
            with self.assertRaisesRegex(RunboxError,"RELEASE_RECONCILE_REQUIRED"):
                reopened.reconcile_release("registered-release")
            self.assertTrue((work.parent/"release.pending").is_file())
        finally:
            moved.rename(work)

    def test_exec_needs_git_registration_and_runtime_dirs(self):
        work = self.box.allocate("registered",self.commit)
        program = ["-c","from pathlib import Path; Path('must-not-run').touch()"]
        (work.parent / "tmp").rmdir()
        for call in (lambda:self.box.run_python("registered",program),
                     lambda:self.box.allocate("registered",self.commit)):
            with self.assertRaisesRegex(RunboxError,"RUNTIME_RECONCILE_REQUIRED"):
                call()
        self.assertFalse((work/"must-not-run").exists())
        (work.parent/"tmp").mkdir()
        (work.parent/"allocation.json").unlink()
        with self.assertRaisesRegex(RunboxError,"ALLOCATION_RECONCILE_REQUIRED"):
            self.box.run_python("registered",program)
        self.assertFalse((work/"must-not-run").exists())

    def test_traversal_and_unpinned_refs_are_rejected(self):
        with self.assertRaisesRegex(RunboxError, "INVALID_KEY"):
            self.box.allocate("../outside", self.commit)
        with self.assertRaisesRegex(RunboxError, "PINNED_COMMIT"):
            self.box.allocate("inside", "HEAD")

    def test_snapshot_replays_uncommitted_files_and_deletions(self):
        a = self.box.allocate("source", self.commit)
        (a / "seed").unlink()
        (a / "dữ liệu.bin").write_bytes(b"\x00\x98")
        manifest = self.box.snapshot("source")
        restored = self.box.restore("target", manifest)
        self.assertFalse((restored / "seed").exists())
        self.assertEqual((restored / "dữ liệu.bin").read_bytes(), b"\x00\x98")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_pinned_worktree_ignores_repository_replacement_refs(self):
        original = self.commit
        (self.repo/"seed").write_bytes(b"replacement")
        (self.repo/"foreign-only").write_bytes(b"other tree")
        self.git("add","--all")
        self.git("-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","different tree")
        replacement = self.git("rev-parse","HEAD")
        self.git("replace",original,replacement)
        self.assertEqual(self.git("show",original+":seed"),"replacement")

        work = self.box.allocate("pinned",original)
        self.assertEqual((work/"seed").read_bytes(),b"base")
        self.assertFalse((work/"foreign-only").exists())
        self.assertEqual(self.box.changes("pinned")["pending"],[])
        self.assertEqual(self.box.retention("pinned")["reason"],"no_checkout_changes_observed")
        (work/"seed").write_bytes(b"selected change")
        manifest = self.box.snapshot("pinned")
        self.assertEqual(manifest["base"],original)
        restored = self.box.restore("restored-pin",manifest)
        self.assertEqual((restored/"seed").read_bytes(),b"selected change")
        self.assertFalse((restored/"foreign-only").exists())
        self.assertEqual(self.git("show",original+":seed"),"replacement")

    def test_snapshot_ignores_inherited_git_worktree_and_index(self):
        selected = self.box.allocate("selected", self.commit)
        foreign = self.box.allocate("neighbor", self.commit)

        def git(work, *argv):
            return subprocess.check_output(["git", "-C", str(work), *argv], encoding="utf-8").strip()

        (selected / "tệp được chọn").write_bytes(b"local")
        (foreign / "sibling-only").write_bytes(b"foreign")
        git(foreign, "add", "--", "sibling-only")
        ambient = {"GIT_DIR": git(foreign, "rev-parse", "--absolute-git-dir"),
                   "GIT_WORK_TREE": str(foreign),
                   "GIT_INDEX_FILE": git(foreign, "rev-parse", "--path-format=absolute", "--git-path", "index")}
        with patch.dict(os.environ, ambient):
            report = self.box.snapshot("selected")
            self.assertEqual({row["path"] for row in report["entries"]}, {"seed", "tệp được chọn"})
            restored = self.box.restore("restored", report)
            self.assertFalse((restored / "sibling-only").exists())
            self.assertEqual((restored / "tệp được chọn").read_bytes(), b"local")
        self.assertEqual(git(foreign, "diff", "--cached", "--name-only"), "sibling-only")
        git(foreign, "reset", "--quiet", "--", "sibling-only")
        git(selected, "add", "--", "tệp được chọn")
        with patch.dict(os.environ, ambient), self.assertRaisesRegex(RunboxError, "STAGED_STATE_UNSUPPORTED"):
            self.box.snapshot("selected")

    def test_snapshot_rejects_file_inventory_changes_without_a_head_change(self):
        from dreaming_slp import runbox
        work = self.box.allocate("unstable", self.commit)
        listed = runbox._listed_paths
        def inventory(root, *args):
            result = listed(root, *args)
            if "--others" in args and not (work / "late").exists():
                (work / "late").write_text("late edit", encoding="utf-8")
            return result
        with patch.object(runbox, "_listed_paths", side_effect=inventory):
            with self.assertRaisesRegex(RunboxError, "SNAPSHOT_SOURCE_CHANGED"):
                self.box.snapshot("unstable")
        self.assertTrue((work / "late").is_file())
        self.assertFalse((work.parent / "operation.guard").exists())

    def test_wrong_snapshot_digest_is_rejected_before_allocation(self):
        self.box.allocate("source", self.commit)
        manifest = self.box.snapshot("source")
        manifest["entries"][0]["sha256"] = "0" * 64
        with self.assertRaisesRegex(RunboxError, "CHECKSUM_MISMATCH"):
            self.box.restore("target", manifest)
        self.assertFalse((self.box.root / "target").exists())

    def test_restore_never_overwrites_an_existing_allocation(self):
        source = self.box.allocate("source", self.commit)
        target = self.box.allocate("target", self.commit)
        (source / "seed").write_text("snapshot",encoding="utf-8")
        (target / "seed").write_text("keep existing edits",encoding="utf-8")
        with self.assertRaisesRegex(RunboxError,"FRESH_ALLOCATION_REQUIRED"):
            self.box.restore("target",self.box.snapshot("source"))
        self.assertEqual((target/"seed").read_text(encoding="utf-8"),"keep existing edits")

    def test_restore_rejects_incomplete_snapshot_instead_of_silently_using_base_bytes(self):
        source = self.box.allocate("source", self.commit)
        (source / "seed").write_text("uncommitted", encoding="utf-8")
        manifest = self.box.snapshot("source")
        manifest["entries"] = []
        with self.assertRaisesRegex(RunboxError, "SNAPSHOT_COVERAGE_MISMATCH"):
            self.box.restore("target", manifest)
        self.assertFalse((self.box.root / "target").exists())

    def test_restore_cannot_publish_an_allocation_before_all_files_apply(self):
        self.box.allocate("source", self.commit)
        manifest = self.box.snapshot("source")
        another = Runbox(self.repo, self.box.root)
        def interrupted(work, _prepared):
            (work / "seed").write_text("partial restore", encoding="utf-8")
            with self.assertRaisesRegex(RunboxError, "ALLOCATION_RECONCILE_REQUIRED"):
                another.run_python("target", ["-c", "raise AssertionError('never start')"])
            raise OSError("fixture write failure")
        with patch.object(self.box, "_apply_restore", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "fixture write failure"):
                self.box.restore("target", manifest)
        pending = self.box.root / "target"
        self.assertFalse((pending / "allocation.json").exists())
        self.assertEqual((pending / "work" / "seed").read_text(encoding="utf-8"), "partial restore")
        with self.assertRaisesRegex(RunboxError, "ALLOCATION_RECONCILE_REQUIRED"):
            another.allocate("target", self.commit)

    def test_restore_rejects_file_directory_collision_before_allocating(self):
        self.box.allocate("source",self.commit)
        manifest=self.box.snapshot("source")
        manifest["entries"].append({**manifest["entries"][0],"path":"SEED/subfile"})
        with self.assertRaisesRegex(RunboxError,"PATH_PREFIX_CONFLICT"):
            self.box.restore("target",manifest)
        self.assertFalse((self.box.root/"target").exists())

    def test_release_retains_clean_detached_commit_and_checks_allocation_receipt(self):
        work = self.box.allocate("committed",self.commit)
        subprocess.run(["git","-C",str(work),"-c","user.name=fixture","-c","user.email=fixture@example.invalid",
                        "commit","--allow-empty","-qm","candidate"],check=True)
        self.assertEqual(self.box.release_worktree("committed"),{"status":"retained","reason":"worktree_head_changed"})
        self.assertTrue(work.is_dir())
        clean = self.box.allocate("unverified",self.commit)
        (clean.parent/"allocation.json").write_text("{}",encoding="utf-8")
        with self.assertRaisesRegex(RunboxError,"RECONCILE_REQUIRED"):
            self.box.release_worktree("unverified")
        self.assertTrue(clean.is_dir())


    def test_retry_returns_same_registered_worktree_and_preserves_dirty_edits(self):
        first=self.box.allocate("repeat",self.commit)
        (first/"seed").write_text("uncommitted",encoding="utf-8")
        self.assertEqual(self.box.allocate("repeat",self.commit),first)
        self.assertEqual((first/"seed").read_text(encoding="utf-8"),"uncommitted")
        entries=[line for line in self.git("worktree","list","--porcelain").splitlines() if line.startswith("worktree ")]
        self.assertEqual(len(entries),2)
        folder=self.box.root/"partial"
        folder.mkdir()
        with self.assertRaisesRegex(RunboxError,"RECONCILE_REQUIRED"):
            self.box.allocate("partial",self.commit)

    def test_snapshot_rejects_staged_and_skip_worktree_state(self):
        work = self.box.allocate("index", self.commit)
        git = ["git", "-C", str(work)]
        (work / "seed").write_text("staged", encoding="utf-8")
        subprocess.run([*git, "add", "seed"], check=True)
        with self.assertRaisesRegex(RunboxError, "STAGED_STATE_UNSUPPORTED"):
            self.box.snapshot("index")
        subprocess.run([*git, "reset", "-q", "HEAD", "--", "seed"], check=True)
        subprocess.run([*git, "update-index", "--skip-worktree", "seed"], check=True)
        with self.assertRaisesRegex(RunboxError, "SPECIAL_INDEX_STATE_UNSUPPORTED"):
            self.box.snapshot("index")

    def test_snapshot_does_not_read_hardlinked_runtime_data(self):
        work = self.box.allocate("links", self.commit)
        private = work.parent / "data" / "private"
        private.write_text("never exported", encoding="utf-8")
        try:
            os.link(private, work / "linked")
        except OSError as exc:
            self.skipTest(f"Hardlink unavailable: {exc}")
        with self.assertRaisesRegex(RunboxError, "UNSUPPORTED_ENTRY"):
            self.box.snapshot("links")

    def test_snapshot_does_not_follow_link_to_file_outside_checkout(self):
        work = self.box.allocate("link", self.commit)
        (work / "seed").unlink()
        try:
            (work / "seed").symlink_to(self.repo / "seed")
        except OSError as exc:
            self.skipTest(f"Symlink unavailable: {exc}")
        with self.assertRaisesRegex(RunboxError, "UNSUPPORTED_LINK"):
            self.box.snapshot("link")

    def test_restore_rejects_nonportable_names_and_mixed_directory_case(self):
        for i, names in enumerate([
            ("CONIN$.txt",), ("LPT².txt",), ("AUX .txt",), ("folder/GIT~1/config",),
            ("a", "Folder/config", "folder/data"),
        ]):
            with self.subTest(names=names):
                manifest = {"schema": 1, "base": self.commit,
                            "entries": [{"path": name, "deleted": True} for name in names]}
                with self.assertRaisesRegex(RunboxError, "CASE_ALIAS|UNSAFE_PATH"):
                    self.box.restore(f"invalid{i}", manifest)
                self.assertFalse((self.box.root / f"invalid{i}").exists())

    def test_restore_rejects_case_alias_of_tracked_base_path(self):
        manifest = {"schema": 1, "base": self.commit,
                    "entries": [{"path": "Seed", "deleted": True}]}
        with self.assertRaisesRegex(RunboxError, "CASE_ALIAS"):
            self.box.restore("alias", manifest)
        self.assertFalse((self.box.root / "alias").exists())

    def test_restore_rejects_unicode_directory_alias_before_allocation(self):
        from base64 import b64encode
        from hashlib import sha256
        from unicodedata import normalize

        source = self.box.allocate("unicode-source",self.commit)
        (source/"Chú thích").mkdir()
        (source/"Chú thích"/"Tệp.txt").write_bytes(b"kept")
        manifest = self.box.snapshot("unicode-source")
        leaf = normalize("NFD","Chú thích")+"/Other.txt"
        manifest["entries"].append({"path":leaf,"data":b64encode(b"extra").decode("ascii"),
                                    "sha256":sha256(b"extra").hexdigest(),"executable":False})
        self.assertNotEqual(leaf.split("/")[0],"Chú thích")
        with self.assertRaisesRegex(RunboxError,"^UNICODE_ALIAS$"):
            self.box.restore("ambiguous",manifest)
        self.assertFalse((self.box.root/"ambiguous").exists())
        manifest["entries"].pop()
        restored = self.box.restore("unicode-exact",manifest)
        self.assertEqual((restored/"Chú thích"/"Tệp.txt").read_bytes(),b"kept")

    def test_snapshot_rejects_unicode_alias_before_reading_checkout_files(self):
        from unicodedata import normalize

        work = self.box.allocate("unicode-ambiguous",self.commit)
        composed = "Việt.txt"
        decomposed = normalize("NFD",composed)
        (work/composed).write_bytes(b"one")
        try:
            with (work/decomposed).open("xb") as file:
                file.write(b"two")
        except FileExistsError:
            self.skipTest("Filesystem already prevents equivalent Unicode spellings")
        saved_open = Path.open
        def forbid_checkout(path,*args,**kwargs):
            if path.is_relative_to(work):
                raise AssertionError("unexpected checkout read")
            return saved_open(path,*args,**kwargs)
        with patch.object(Path,"open",forbid_checkout):
            with self.assertRaisesRegex(RunboxError,"^UNICODE_ALIAS$"):
                self.box.snapshot("unicode-ambiguous")

    def test_snapshot_refuses_known_credential_files_before_opening_checkout_bytes(self):
        work = self.box.allocate("credential-test", self.commit)
        for name in (".env", "config/.ENV.Local", "nested/.AWS/credentials", ".codex/auth.json", "test.p12"):
            candidate = work / name
            candidate.parent.mkdir(parents=True, exist_ok=True)
            candidate.write_bytes(b"synthetic fixture, not a credential")
            real_open = Path.open

            def guarded_open(path, *args, **kwargs):
                if path.is_relative_to(work):
                    self.fail("checkpoint opened a file before validating the full inventory")
                return real_open(path, *args, **kwargs)

            with self.subTest(name=name), patch.object(Path,"open",guarded_open):
                with self.assertRaisesRegex(RunboxError,"^SNAPSHOT_CREDENTIAL_PATH$"):
                    self.box.snapshot("credential-test")
            candidate.unlink()
        (work / ".env.example").write_text("EXAMPLE_ONLY=placeholder",encoding="utf-8")
        snapshot = self.box.snapshot("credential-test")
        self.assertIn(".env.example",{entry["path"] for entry in snapshot["entries"]})
        (work / ".netrc").write_text("synthetic placeholder",encoding="utf-8")
        subprocess.check_call(["git","-C",str(work),"add","--",".netrc"])
        subprocess.check_call(["git","-C",str(work),"-c","user.name=fixture","-c",
                               "user.email=fixture@example.invalid","commit","-qm","synthetic local test"])
        with self.assertRaisesRegex(RunboxError,"^SNAPSHOT_CREDENTIAL_PATH$"):
            self.box.snapshot("credential-test")

    def test_restore_rejects_legacy_snapshot_with_credential_filename_before_allocation(self):
        self.box.allocate("source", self.commit)
        manifest = self.box.snapshot("source")
        manifest["entries"].append({**manifest["entries"][0], "path":"nested/.docker/config.json"})
        with self.assertRaisesRegex(RunboxError,"^SNAPSHOT_CREDENTIAL_PATH$"):
            self.box.restore("target",manifest)
        self.assertFalse((self.box.root / "target").exists())

    def test_release_retains_dirty_files_hidden_by_special_index_flags(self):
        for key, option in (("assume", "--assume-unchanged"), ("skip", "--skip-worktree")):
            with self.subTest(flag=option):
                work = self.box.allocate(key, self.commit)
                original_worktree = self.git("worktree", "list", "--porcelain")
                subprocess.check_call(["git","-C",str(work),"update-index",option,"seed"])
                (work / "seed").write_text("keep private edit",encoding="utf-8")
                self.assertEqual(subprocess.check_output(["git","-C",str(work),"status","--porcelain"]), b"")
                with self.assertRaisesRegex(RunboxError,"^WORKTREE_INDEX_STATE_UNVERIFIED$"):
                    self.box.changes(key)
                self.assertEqual(self.box.release_worktree(key),
                                 {"status":"retained","reason":"worktree_index_state_unverified"})
                self.assertEqual((work / "seed").read_text(encoding="utf-8"), "keep private edit")
                self.assertEqual(self.git("worktree", "list", "--porcelain"), original_worktree)
                self.assertFalse((work.parent / "release.pending").exists())
                self.assertFalse((work.parent / "release.json").exists())
                subprocess.check_call(["git","-C",str(work),"update-index",
                                       option.replace("--","--no-",1),"seed"])
                self.assertEqual(self.box.changes(key)["pending"],
                                 [{"path":"seed","index":" ","workingTree":"M"}])

    def test_non_posix_snapshot_uses_committed_exec_bit_not_host_stat(self):
        def git(work, *args):
            subprocess.check_call(["git","-C",str(work),*args])
        git(self.repo,"update-index","--chmod=+x","--","seed")
        git(self.repo,"-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","mode")
        base = self.git("rev-parse","HEAD")
        work = self.box.allocate("source",base)
        # Emulate Git for Windows ignoring filesystem exec metadata. The Git
        # object and index are real; changing the policy here isn't a Windows test.
        git(self.repo,"config","core.filemode","false")
        if os.name != "nt":
            (work/"seed").chmod(0o644)
        (work/"untracked").write_bytes(b"new")
        if os.name != "nt":
            (work/"untracked").chmod(0o755)
        with patch("dreaming_slp.runbox._native_posix_modes",return_value=False):
            manifest = self.box.snapshot("source")
            self.assertEqual({row["path"]:row["executable"] for row in manifest["entries"]},
                             {"seed":True,"untracked":False})
            restored = self.box.restore("target",manifest)
            for path in ("seed","untracked"):
                self.assertEqual((restored/path).read_bytes(),(work/path).read_bytes())

    def test_non_posix_restore_refuses_to_drop_exec_delta_before_creating_worktree(self):
        work = self.box.allocate("source",self.commit)
        manifest = self.box.snapshot("source")
        manifest["entries"][0]["executable"] = True
        before = self.git("worktree","list","--porcelain")
        with patch("dreaming_slp.runbox._native_posix_modes",return_value=False):
            with self.assertRaisesRegex(RunboxError,"^EXECUTABLE_DELTA_UNSUPPORTED$"):
                self.box.restore("target",manifest)
        self.assertFalse((work.parent.parent/"target").exists())
        self.assertEqual(self.git("worktree","list","--porcelain"),before)
        if os.name != "nt":
            restored=self.box.restore("valid-posix",manifest)
            self.assertTrue((restored/"seed").stat().st_mode & stat.S_IXUSR)

    def test_restore_keeps_checkout_eol_bytes_and_neighbor_changes(self):
        from hashlib import sha256

        def git(work,*args):
            return subprocess.check_output(["git","-C",str(work),*args])

        crlf,lf="Nhật ký.txt","Ghi chú.txt"
        base_bytes=b"first\nsecond\n"
        (self.repo/".gitattributes").write_bytes(b"*.txt text eol=crlf\n"+f'"{lf}" text eol=lf\n'.encode())
        # Write the requested checkout forms up front; Git normalizes the index.
        (self.repo/crlf).write_bytes(base_bytes.replace(b"\n",b"\r\n"))
        (self.repo/lf).write_bytes(base_bytes)
        self.git("add","--all")
        self.git("-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","EOL fixture")
        base=self.git("rev-parse","HEAD")
        selected,neighbor=(self.box.allocate(key,base) for key in ("eol-selected","eol-neighbor"))
        status=lambda work: git(work,"status","--porcelain=v1","-z")
        blob=lambda work,path: git(work,"show",":"+path)
        disk_hash=lambda work,path: sha256((work/path).read_bytes()).hexdigest()

        self.assertEqual(status(selected),b"")
        self.assertEqual(blob(selected,crlf),base_bytes)
        self.assertEqual((selected/crlf).read_bytes(),base_bytes.replace(b"\n",b"\r\n"))
        self.assertNotEqual(disk_hash(selected,crlf),sha256(blob(selected,crlf)).hexdigest())
        self.assertEqual((selected/lf).read_bytes(),base_bytes)

        (neighbor/crlf).write_bytes(b"neighbor only\r\n")
        (selected/crlf).write_bytes(b"selected only\r\nsecond\r\n")
        before_neighbor=(status(neighbor),disk_hash(neighbor,crlf))
        before_base=(status(self.repo),disk_hash(self.repo,crlf))
        expected_status=b" M "+crlf.encode()+b"\0"
        self.assertEqual(status(selected),expected_status)
        manifest=self.box.snapshot("eol-selected")
        restored=self.box.restore("eol-restored",manifest)
        self.assertEqual(status(restored),expected_status)
        for path in (crlf,lf):
            self.assertEqual(disk_hash(restored,path),disk_hash(selected,path))
            self.assertEqual(blob(restored,path),base_bytes)
        self.assertEqual((restored/crlf).read_bytes(),b"selected only\r\nsecond\r\n")
        self.assertEqual((restored/lf).read_bytes(),base_bytes)
        self.assertEqual((status(neighbor),disk_hash(neighbor,crlf)),before_neighbor)
        self.assertEqual((status(self.repo),disk_hash(self.repo,crlf)),before_base)
