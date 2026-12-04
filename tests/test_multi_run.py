"""M01 composed fixture: two Leads on one database retain Run isolation."""
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


class MultiRunIntegration(unittest.TestCase):
    def test_two_runs_cannot_take_the_other_worktree_or_stop_the_other_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "db.sqlite")
            service = Kernel(store)
            def call(run, who, command, version, **payload):
                actor = Principal(who, frozenset({command + "@run/" + run}))
                return service.command(actor, run, command, {"version":version,"generation":1,
                                       "key":f"{command}-{version}","payload":payload})
            for run,lead,supervisor in (("A","LeadA","SupA"),("B","LeadB","SupB")):
                call(run,"human","CreateRun",0,lead=lead,supervisor=supervisor,objective="fixture "+run)
                call(run,lead,"AddTask",1,taskId="job",criteria=["fixture"],
                     contract={"goal":"check","scope":"isolated","output":"receipt"})
            call("A","LeadA","Assign",2,taskId="job",peer="PeerA",reviewer="ReviewerA",worktree="work-A")
            with self.assertRaisesRegex(Rejected,"WORKTREE_IN_USE"):
                call("B","LeadB","Assign",2,taskId="job",peer="PeerB",reviewer="ReviewerB",worktree="work-A")
            call("B","LeadB","Assign",2,taskId="job",peer="PeerB",reviewer="ReviewerB",worktree="work-B")
            with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
                call("B","LeadA","StopRun",3)
            call("A","LeadA","StopRun",3)
            owner = Principal("owner",frozenset({"read@run/A","read@run/B"}))
            self.assertTrue(store.snapshot(owner,"run/A")["state"]["stopped"])
            other = store.snapshot(owner,"run/B")["state"]
            self.assertFalse(other["stopped"])
            self.assertEqual(other["tasks"]["job"]["peer"],"PeerB")


    def test_reopen_v1_state_backfills_existing_worktree_without_losing_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "db.sqlite"
            store = Store(db_path)
            with store.transaction() as db:
                db.execute("DROP TABLE kernel_worktree_refs")
                db.execute("INSERT INTO aggregates VALUES('run/old',1,1,?)",
                           ('{"tasks":{"legacy":{"worktree":"legacy-tree"}}}',))
                db.execute("PRAGMA user_version=1")
            reopened = Store(db_path)
            with reopened.transaction() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],2)
                owner = db.execute("SELECT stream,task FROM kernel_worktree_refs WHERE worktree='legacy-tree'").fetchone()
                self.assertEqual(tuple(owner),("run/old","legacy"))
