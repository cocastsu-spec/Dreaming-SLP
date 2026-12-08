"""SQLite reservations for task submission; test workers reopen independently."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


class TaskSubmissionIntentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "fixture.sqlite"
        self.store = Store(self.path)
        self.kernel = Kernel(self.store)
        self.owner = Principal("owner",frozenset(x+"@run/R" for x in ("CreateRun","RequestTask","read","StopRun")))
        self.kernel.command(self.owner,"R","CreateRun",{"generation":1,"version":0,"key":"create",
                            "payload":{"lead":"lead","supervisor":"supervisor","objective":"Synthetic fixture"}})
        with self.store.transaction() as db:
            self.instance = self.store.instance(db)

    def draft(self, key):
        return {"requestId":key,"goal":"Gửi đúng bản nháp","scope":"fixture","output":"receipt",
                "criteria":["keep literal path"],"paths":[r"D:\Dự án thử\đầu vào.md"]}

    def test_two_workers_reserve_only_one_payload_and_commit_it_once(self):
        ready = Barrier(2)
        def reserve(key):
            kernel = Kernel(Store(self.path))
            ready.wait(timeout=5)
            try:
                return kernel.reserve_task_submission(self.owner,"R",self.instance,self.draft(key))["requestId"]
            except Rejected as exc:
                return str(exc)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(reserve,("a","b")))
        self.assertEqual(results.count("TASK_SUBMISSION_PENDING"),1)
        winner = next(result for result in results if result != "TASK_SUBMISSION_PENDING")
        reopened = Kernel(Store(self.path))
        self.assertEqual(reopened.pending_task_submission(self.owner,"R",self.instance), self.draft(winner))
        self.assertEqual(self.store.snapshot(self.owner,"run/R")["state"]["taskRequests"],{})
        with self.assertRaisesRegex(Rejected,"^TASK_SUBMISSION_PENDING$"):
            reopened.reserve_task_submission(self.owner,"R",self.instance,{**self.draft(winner),"goal":"changed"})
        receipt = reopened.commit_task_submission(self.owner,"R",self.instance,winner)
        self.assertEqual(receipt["data"]["requestId"],winner)
        self.assertIsNone(reopened.pending_task_submission(self.owner,"R",self.instance))
        self.assertEqual(self.store.snapshot(self.owner,"run/R")["state"]["taskRequests"][winner]["paths"],
                         self.draft(winner)["paths"])
        with self.assertRaisesRegex(Rejected,"^TASK_SUBMISSION_UNAVAILABLE$"):
            reopened.commit_task_submission(self.owner,"R",self.instance,winner)
        self.assertEqual(self.store.snapshot(self.owner,"run/R")["sequence"],2)

    def test_owner_stop_and_store_instance_fence_reservations(self):
        self.kernel.reserve_task_submission(self.owner,"R",self.instance,self.draft("a"))
        outsider = Principal("outsider",self.owner.grants)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.kernel.pending_task_submission(outsider,"R",self.instance)
        self.kernel.command(self.owner,"R","StopRun",{"generation":1,"version":1,"key":"stop","payload":{}})
        with self.assertRaisesRegex(Rejected,"^TASK_SUBMISSION_UNAVAILABLE$"):
            self.kernel.commit_task_submission(self.owner,"R",self.instance,"a")
        self.assertIsNone(self.kernel.pending_task_submission(self.owner,"R",self.instance))
        self.assertEqual(self.store.snapshot(self.owner,"run/R")["state"]["taskRequests"],{})

    def test_supported_copy_rotation_clears_pending_submission_authority(self):
        import sqlite3

        self.kernel.reserve_task_submission(self.owner,"R",self.instance,self.draft("a"))
        copy = Store(self.path.with_name("copy.sqlite"))
        with closing(sqlite3.connect(self.path)) as original, original, closing(sqlite3.connect(copy.path)) as target, target:
            original.backup(target)
        copy.rotate_restored_instance(Principal("restore",frozenset({"checkpoint.restore@system"})))
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            Kernel(copy).commit_task_submission(self.owner,"R",self.instance,"a")
        with copy.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM task_submission_intents").fetchone()[0],0)
        self.assertEqual(self.kernel.pending_task_submission(self.owner,"R",self.instance),self.draft("a"))

    def test_cancel_and_commit_contend_without_resurrecting_request(self):
        self.kernel.reserve_task_submission(self.owner,"R",self.instance,self.draft("a"))
        ready = Barrier(2)
        def transition(action):
            kernel = Kernel(Store(self.path))
            ready.wait(timeout=5)
            try:
                return getattr(kernel,action)(self.owner,"R",self.instance,"a")
            except Rejected as exc:
                return str(exc)
        with ThreadPoolExecutor(2) as pool:
            cancel, commit = pool.map(transition,("cancel_task_submission","commit_task_submission"))
        saved = self.store.snapshot(self.owner,"run/R")
        if isinstance(cancel,dict):
            self.assertEqual(cancel,{"requestId":"a","status":"CANCELLED"})
            self.assertEqual(commit,"TASK_SUBMISSION_UNAVAILABLE")
            with self.assertRaisesRegex(Rejected,"^TASK_SUBMISSION_CANCELLED$"):
                self.kernel.reserve_task_submission(self.owner,"R",self.instance,self.draft("a"))
            with self.assertRaisesRegex(Rejected,"^TASK_SUBMISSION_CANCELLED$"):
                self.kernel.command(self.owner,"R","RequestTask",{"generation":1,"version":1,"key":"a",
                                    "payload":self.draft("a")})
            self.assertEqual(saved["state"]["taskRequests"],{})
        else:
            self.assertEqual(cancel,"TASK_ALREADY_SUBMITTED")
            self.assertEqual(commit["data"]["requestId"],"a")
            self.assertEqual(list(saved["state"]["taskRequests"]),["a"])

    def test_recovery_read_distinguishes_cancellation_from_missing_receipt(self):
        self.kernel.reserve_task_submission(self.owner,"R",self.instance,self.draft("a"))
        self.kernel.cancel_task_submission(self.owner,"R",self.instance,"a")
        self.kernel.reserve_task_submission(self.owner,"R",self.instance,self.draft("b"))
        reopened = Kernel(Store(self.path))
        for key, cancelled in (("a",True),("b",False),("unknown",False)):
            self.assertEqual(reopened.pending_task_submission(self.owner,"R",self.instance,mirrored_request_id=key),
                             {"pending":self.draft("b"),"mirroredRequestCancelled":cancelled})
        outsider = Principal("outsider",self.owner.grants)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            reopened.pending_task_submission(outsider,"R",self.instance,mirrored_request_id="a")
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            reopened.pending_task_submission(self.owner,"R","old-store",mirrored_request_id="a")
        self.assertEqual(self.store.snapshot(self.owner,"run/R")["state"]["taskRequests"],{})

    def test_cancel_before_reservation_fences_only_the_exact_request(self):
        fresh = Kernel(Store(self.path))
        key = "not-yet-reserved"
        cancel = lambda owner, instance: fresh.cancel_task_submission(owner, "R", instance, key)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            cancel(Principal("outsider",self.owner.grants),self.instance)
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            cancel(self.owner,"old-store")
        expected = {"requestId":key,"status":"CANCELLED"}
        self.assertEqual(cancel(self.owner,self.instance),expected)
        self.assertEqual(cancel(self.owner,self.instance),expected)
        with self.assertRaisesRegex(Rejected,"^TASK_SUBMISSION_CANCELLED$"):
            self.kernel.reserve_task_submission(self.owner,"R",self.instance,self.draft(key))
        with self.assertRaisesRegex(Rejected,"^TASK_SUBMISSION_CANCELLED$"):
            self.kernel.command(self.owner,"R","RequestTask",{"generation":1,"version":1,"key":key,
                                "payload":self.draft(key)})
        self.assertEqual(self.store.snapshot(self.owner,"run/R")["state"]["taskRequests"],{})
        self.kernel.reserve_task_submission(self.owner,"R",self.instance,self.draft("edited"))
        self.assertEqual(cancel(self.owner,self.instance),expected)
        self.assertEqual(self.kernel.pending_task_submission(self.owner,"R",self.instance),self.draft("edited"))
