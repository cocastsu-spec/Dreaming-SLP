from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase

from scripts.stage_orca import stage


class PackagedAssignRaceTests(TestCase):
    def test_two_peer_assignments_race_and_only_the_winner_can_replay(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            data = root / "data"
            data.mkdir(mode=0o700)
            package = root / "package"
            stage(package, data, Path(sys.executable).resolve())
            bootstrap = (
                "import runpy,sys;"
                "sys.path.insert(0,sys.argv.pop(1));"
                "runpy.run_module('dreaming_slp.bridge',run_name='__main__')"
            )

            def invoke(actor, operation, version, key, **payload):
                wire = {"schemaVersion":1,"stream":"run/R","operation":operation,
                        "body":{"version":version,"generation":1,"key":key,"payload":payload}}
                result = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", bootstrap, str(package / "runtime"),
                     "--data", str(data), "--subject", actor, "--grant", operation+"@run/R"],
                    input=(json.dumps(wire)+"\n").encode("ascii"), cwd=root,
                    capture_output=True, timeout=20,
                )
                self.assertEqual((result.returncode,result.stderr),(0,b""))
                return json.loads(result.stdout)

            self.assertTrue(invoke("owner","CreateRun",0,"run",lead="lead",
                                   supervisor="supervisor",objective="meeting notes")["ok"])
            self.assertTrue(invoke("lead","AddTask",1,"task",taskId="T",criteria=["checked"],
                                   contract={"goal":"notes","scope":"local","output":"summary"})["ok"])

            barrier = Barrier(2)
            def assign(peer, *, race=False):
                if race:
                    barrier.wait(timeout=5)
                return invoke("lead","Assign",2,"assign-"+peer,taskId="T",peer=peer,
                              reviewer="reviewer",worktree="worktree-"+peer)

            with ThreadPoolExecutor(2) as pool:
                peers = ("peer-a","peer-b")
                running = {peer:pool.submit(assign,peer,race=True) for peer in peers}
                results = {peer:work.result(timeout=25) for peer,work in running.items()}

            winner, = [peer for peer,value in results.items() if value["ok"]]
            loser, = [peer for peer in peers if peer != winner]
            self.assertEqual(results[loser],{"ok":False,"error":"VERSION_CONFLICT"})
            self.assertEqual(assign(winner),results[winner])
            self.assertEqual(assign(loser),results[loser])

            with closing(sqlite3.connect(data/"dreaming-slp.sqlite")) as db:
                seq,state = db.execute("SELECT version,state FROM aggregates WHERE stream='run/R'").fetchone()
                task = json.loads(state)["tasks"]["T"]
                effects = db.execute("SELECT id,body FROM effects WHERE stream='run/R'").fetchall()
                assigns = db.execute("SELECT count(*) FROM events WHERE stream='run/R' AND event='Assign'").fetchone()[0]
            self.assertEqual((seq,task["peer"],task["worktree"],task["attempt"],assigns),
                             (3,winner,"worktree-"+winner,1,1))
            (effect_id, body), = effects
            self.assertEqual(effect_id,results[winner]["result"]["effectId"])
            launch = json.loads(body)
            self.assertEqual((launch["kind"],launch["taskId"],launch["peer"]),
                             ("launch","T",winner))
