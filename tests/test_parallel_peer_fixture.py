"""E01 development control: real fixture processes, not native Orca or providers."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from unittest import TestCase, skipUnless

from dreaming_slp.dispatch import Dispatcher, NativeLaunch, NativePeerStop
from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox
from dreaming_slp.store import Principal, Rejected, Store

CHILD = r"""
import json, os, tempfile, time
from pathlib import Path
data=Path(os.environ["DREAMING_SLP_DATA_DIR"])
tmp=Path(tempfile.gettempdir())
c=Path.cwd()
marker=(c/"seed").read_text(encoding="utf-8")
(tmp/"shared-output").write_text(marker,encoding="utf-8")
p=data/"ready.tmp"
p.write_text(json.dumps({"cwd":str(c),"tmp":str(tmp),"data":str(data),"marker":marker}),encoding="utf-8")
p.replace(data/"ready.json")
deadline=time.monotonic()+20
while time.monotonic()<deadline:
    signal=data/"release"
    if signal.is_file():
        action=signal.read_text(encoding="ascii")
        if action not in {"stop","finish"}:
            raise RuntimeError("bad fixture signal")
        (data/"result").write_text(action+":"+marker,encoding="utf-8")
        break
    time.sleep(.02)
else:
    raise RuntimeError("fixture deadline")
"""


@skipUnless(shutil.which("git"), "Git required")
class ParallelPeerFixtureTests(TestCase):
    def test_two_runs_overlap_and_stop_only_the_scoped_fixture_child(self):
        with tempfile.TemporaryDirectory(prefix="SLP bốn Peer ") as temp:
            root=Path(temp).resolve()
            repo=root/"base"
            repo.mkdir()
            def git(*args):
                return subprocess.check_output(["git","-C",str(repo),*args],text=True,timeout=10).strip()
            git("init","-q")
            (repo/"seed").write_text("base",encoding="utf-8")
            git("add","seed")
            git("-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","base")
            pin=git("rev-parse","HEAD")
            box=Runbox(repo,root/"workboxes")
            store=Store(root/"worker.sqlite")
            kernel,dispatcher=Kernel(store),Dispatcher(store)
            def principal(name,action,run):
                return Principal(name,frozenset({action+"@run/"+run}))
            def snapshot(run):
                return store.snapshot(principal("viewer","read",run),"run/"+run)
            def send(run,name,action,**p):
                seq=0 if action=="CreateRun" else snapshot(run)["sequence"]
                return kernel.command(principal(name,action,run),run,action,
                     {"key":action+str(seq),"version":seq,"generation":1,"payload":p})
            def host(run):
                return Principal("fixture-host",frozenset(a+"@run/"+run for a in
                     ("ConfirmNativeBinding","ConfirmPeerStop","dispatch","read")))
            requests={}
            folders={}
            for run in ("A","B"):
                send(run,"human","CreateRun",lead="Lead"+run,supervisor="Sup"+run,objective="fixture")
                for idx in (1,2):
                    task, peer, allocation="job"+str(idx),"Peer"+run+str(idx),"box-"+run+str(idx)
                    work=box.allocate(allocation,pin)
                    (work/"seed").write_text(f"Dấu {run}{idx}",encoding="utf-8")
                    folders[allocation]=work
                    send(run,"Lead"+run,"AddTask",taskId=task,criteria=["fixture"],
                         contract={"goal":"test","scope":"scratch","output":"receipt"})
                    send(run,"Lead"+run,"Assign",taskId=task,peer=peer,reviewer="Review"+run,worktree=allocation)
                    requests[allocation]=(run,task,peer)
            self.assertEqual(git("status","--porcelain"),"")
            with ThreadPoolExecutor(max_workers=4) as pool:
                jobs={key:pool.submit(box.run_python,key,["-c",CHILD],timeout=25) for key in folders}
                def release(key,what):
                    data=folders[key].parent/"data"
                    data.mkdir(exist_ok=True)
                    tmp=data/"release.pending"
                    tmp.write_text(what,encoding="ascii")
                    tmp.replace(data/"release")
                try:
                    deadline=time.monotonic()+10
                    for key, work in folders.items():
                        p=work.parent/"data"/"ready.json"
                        while not p.is_file():
                            self.assertFalse(jobs[key].done(), f"{key} exited before the barrier")
                            self.assertLess(time.monotonic(), deadline, f"{key} did not reach the barrier")
                            time.sleep(.02)
                        info=json.loads(p.read_text(encoding="utf-8"))
                        self.assertEqual(tuple(Path(info[k]).resolve() for k in ("cwd", "data", "tmp")),
                                         (work, work.parent/"data", work.parent/"tmp"))
                        self.assertEqual(info["marker"], "Dấu "+key[-2:])
                    self.assertTrue(all(not f.done() for f in jobs.values()))
                    for run in ("A","B"):
                        def launch(req):
                            key=req["worktree"]
                            target=requests[key]
                            self.assertEqual((target[0], target[2]), (run, req["peer"]))
                            self.assertFalse(jobs[key].done())
                            return NativeLaunch(req["effectId"],req["peer"],key,"fixture","thread-"+key,True)
                        for i in (1,2):
                            self.assertEqual(dispatcher.launch_once(host(run),run,launch)["status"],"applied")
                        own=kernel.supervisor_overview(principal("Sup"+run,"SupervisorOverview",run),run,{})
                        self.assertEqual({t["peer"] for t in own["tasks"]}, {"Peer"+run+"1","Peer"+run+"2"})
                    for denial in (
                      lambda:kernel.supervisor_overview(principal("SupA","SupervisorOverview","B"),"B",{}),
                      lambda:send("B","LeadA","StopPeer",taskId="job1",peer="PeerB1",attempt=1)):
                        try:
                            denial()
                        except Rejected as e:
                            self.assertEqual(str(e),"SCOPE_DENIED")
                        else:
                            self.fail("scoped fixture operation was not denied")
                    self.assertTrue(all(not f.done() for f in jobs.values()))
                    send("B","LeadB","StopPeer",taskId="job1",peer="PeerB1",attempt=1)
                    def stop(req):
                        key=req["worktree"]
                        self.assertEqual(requests[key],("B","job1","PeerB1"))
                        release(key,"stop")
                        self.assertEqual(jobs[key].result(timeout=5).returncode,0)
                        self.assertEqual((folders[key].parent/"data"/"result").read_text(encoding="utf-8"),
                                         "stop:Dấu B1")
                        return NativePeerStop(req["effectId"],req["peer"],key,req["attempt"],req["binding"],True)
                    self.assertEqual(dispatcher.stop_peer_once(host("B"),"B",stop)["status"],"applied")
                    self.assertEqual(snapshot("B")["state"]["tasks"]["job1"]["status"],"STOPPED")
                    self.assertTrue(all(not f.done() for k,f in jobs.items() if k!="box-B1"))
                    self.assertFalse(snapshot("B")["state"]["stopped"])
                    self.assertTrue(all(snapshot(run)["state"]["tasks"][task]["status"]=="IN_PROGRESS"
                                        for k,(run,task,_) in requests.items() if k!="box-B1"))
                    self.assertEqual(git("status","--porcelain"),"")
                finally:
                    for key,f in jobs.items():
                        if not f.done():
                            release(key,"finish")
                for key,f in jobs.items():
                    self.assertEqual(f.result(timeout=8).returncode,0)
                    if key!="box-B1":
                        self.assertEqual((folders[key].parent/"data"/"result").read_text(encoding="utf-8"),
                                         "finish:Dấu "+key[-2:])
