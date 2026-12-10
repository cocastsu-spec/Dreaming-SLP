from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
from http.client import HTTPConnection, RemoteDisconnected
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
import json
import sqlite3
import subprocess
import sys
import unittest

from dreaming_slp.browser import Browser
from dreaming_slp.browser_form_permits import BrowserFormPermits
from dreaming_slp.checkpoints import Checkpoints
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


_CRASH_AFTER_TARGET_COMMIT = """
from contextlib import closing
import json, os, sqlite3, sys
from pathlib import Path

from dreaming_slp.browser import Browser, ProfileLease, TabLease
from dreaming_slp.browser_form_permits import BrowserFormPermits
from dreaming_slp.store import Principal, Store

root = Path(sys.argv[1])
request = json.load(sys.stdin)
profile = request.pop("profile_lease")
profile["storage_root"] = Path(profile["storage_root"])
profile = ProfileLease(**profile)
tab = TabLease(**request.pop("tab_lease"))
actor = Principal("peer", frozenset({
    "browser.input@profile/" + profile.profile_id,
    "browser.form.dispatch@profile/" + profile.profile_id,
    "browser.host@host/local",
}))
ledger = BrowserFormPermits(Browser(Store(root / "fixture.sqlite"),root / "profiles",clock=lambda:100))
claim = ledger.claim(actor,profile_lease=profile,tab_lease=tab,**request)

def send(native):
    assert native == "fixture-tab"
    with closing(sqlite3.connect(root / "crash-target.sqlite")) as receiver, receiver:
        receiver.execute("INSERT INTO deliveries VALUES (?)",(claim.body_digest,))
    # Target commit succeeded; the sender never returns a receipt or settles its lock.
    os._exit(23)

ledger._dispatch_once(actor,claim,profile_lease=profile,tab_lease=tab,send=send)
raise AssertionError("fixture did not terminate at the intended boundary")
"""


class BrowserFormPermitTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = Store(self.root/"fixture.sqlite")
        self.backend = Browser(self.store,self.root/"profiles",clock=lambda:100)
        self.ledger = BrowserFormPermits(self.backend)
        self.origin = "http://127.0.0.1:21123"
        maker = Principal("human",frozenset({"browser.create@host/local","CreateRun@run/R"}))
        Kernel(self.store).command(maker,"R","CreateRun",{"key":"create","version":0,"generation":1,
            "payload":{"lead":"lead","supervisor":"supervisor","objective":"local form"}})
        self.profile = self.backend.create_profile(maker,host="local",allowed_origins=[self.origin])
        def actor(subject, *verbs):
            return Principal(subject,frozenset({f"browser.{verb}@profile/{self.profile}" for verb in verbs}|
                                               {"browser.host@host/local"}))
        self.owner = actor("human","form.approve","control","input")
        self.peer = actor("peer","form.dispatch","open","input","route")
        self.intruder = actor("neighbor","form.approve","form.dispatch","input")
        self.profile_lease = self.backend.open_profile(self.peer,profile=self.profile,host="local")
        self.tab_lease = self.backend.open_tab(self.peer,profile_lease=self.profile_lease,
                                               native_target="fixture-tab",run_id="R",url=self.origin)
        with self.store.read_snapshot() as db:
            instance = self.store.instance(db)
        self.scope = {"profile_lease":self.profile_lease,"tab_lease":self.tab_lease,
                      "destination":self.origin+"/submit","body_digest":sha256(b"fixture").hexdigest(),
                      "expected_instance":instance}

    def approve(self, **overrides):
        return self.ledger.approve(self.owner,key="fixture-key",expires=120,**(self.scope|overrides))

    def ready_to_close(self, run):
        stream = "run/"+run
        kernel = Kernel(self.store)
        seq = 0

        def issue(subject, action, **payload):
            nonlocal seq
            actor = Principal(subject, frozenset({action+"@"+stream}))
            response = kernel.command(actor,run,action,
                {"key":action,"version":seq,"generation":1,"payload":payload})
            seq = response["sequence"]
            return response

        if run=="R":
            seq = 1
        else:
            issue("human","CreateRun",lead="lead",supervisor="supervisor",objective="local fixture")
        task = {"taskId":"T"}
        issue("lead","AddTask",**task,criteria=["fixture"],contract={"goal":"check","scope":"fixture","output":"receipt"})
        issue("lead","Assign",**task,peer="peer",reviewer="reviewer",worktree="worktree-"+run)
        issue("adapter","ConfirmNativeBinding",**task,peer="peer",worktree="worktree-"+run,
              provider="codex",thread="thread-"+run,attempt=1)
        digest = "b"*64
        issue("peer","Handback",**task,attempt=1,digest=digest,evidence=["evidence"])
        issue("reviewer","Review",**task,attempt=1,digest=digest,checks={"fixture":True})
        issue("lead","AcceptTask",**task,attempt=1,digest=digest)
        reader=Principal("human",frozenset({"read@"+stream}))
        candidate=kernel._accepted_digest(self.store.snapshot(reader,stream)["state"])
        issue("supervisor","VerifyRun",candidate=candidate,checks={"integration":True},evidence=["evidence"])
        return reader, lambda: issue("lead","CompleteRun",candidate=candidate)

    def test_unsettled_form_blocks_only_its_run_even_after_reopen(self):
        reader, close = self.ready_to_close("R")
        other, close_other = self.ready_to_close("neighbor")
        claim = self.ledger.claim(self.peer,permit=self.approve()["permitId"],**self.scope)
        reopened = Kernel(Store(self.store.path))
        active = reopened.goal_progress(reader,"R")
        self.assertEqual((active["status"],active.get("browserWrites")),
                         ("WAITING_TOOL_WRITE",{"inFlight":1,"unresolved":0}))
        self.assertNotIn(claim.permit,repr(active))
        with self.assertRaisesRegex(Rejected,"^RUN_BROWSER_WRITE_UNSETTLED$"):
            close()
        self.assertEqual(reopened.goal_progress(other,"neighbor")["status"],"READY_FOR_LEAD")
        self.assertEqual(close_other()["data"]["status"],"COMPLETED")
        self.ledger.finish(self.peer,claim)
        uncertain = reopened.goal_progress(reader,"R")
        self.assertEqual((uncertain["status"],uncertain.get("browserWrites")),
                         ("NEEDS_EFFECT_RECONCILIATION",{"inFlight":0,"unresolved":1}))
        with self.assertRaisesRegex(Rejected,"^RUN_BROWSER_WRITE_UNSETTLED$"):
            close()

    def test_approved_or_confirmed_form_does_not_block_completion(self):
        reader, close = self.ready_to_close("R")
        permit = self.approve()["permitId"]
        kernel = Kernel(self.store)
        self.assertEqual(kernel.goal_progress(reader,"R")["status"],"READY_FOR_LEAD")
        claim = self.ledger.claim(self.peer,permit=permit,**self.scope)
        self.ledger.finish(self.peer,claim,receipt_digest="c"*64)
        self.assertEqual(kernel.goal_progress(reader,"R")["status"],"READY_FOR_LEAD")
        self.assertEqual(close()["data"]["status"],"COMPLETED")

    def test_target_commit_with_lost_response_stays_uncertain_and_is_not_replayed(self):
        reader, close = self.ready_to_close("R")
        target = self.root/"independent-target.sqlite"
        with closing(sqlite3.connect(target)) as db, db:
            db.execute("CREATE TABLE delivered (op TEXT NOT NULL, digest TEXT NOT NULL)")
        payload = b"synthetic fixture"
        payload_digest = sha256(payload).hexdigest()
        endpoint = "/lost-ack-fixture"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_items):
                pass

            def do_POST(self):
                if (self.path!=endpoint or self.headers.get_all("Host")!=[f"127.0.0.1:{self.server.server_port}"] or
                        self.headers.get_all("Content-Length")!=[str(len(payload))]):
                    self.send_error(400)
                    return
                body = self.rfile.read(len(payload))
                if body!=payload:
                    self.send_error(400)
                    return
                with closing(sqlite3.connect(target)) as db, db:
                    db.execute("INSERT INTO delivered VALUES (?,?)",(endpoint,sha256(body).hexdigest()))
                # Target committed durably, then closes without a response.
                self.close_connection = True

        with HTTPServer(("127.0.0.1",0),Handler) as server:
            serving = Thread(target=server.serve_forever,kwargs={"poll_interval":.02},daemon=True)
            serving.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                maker = Principal("human",frozenset({"browser.create@host/local"}))
                profile = self.backend.create_profile(maker,host="local",allowed_origins=[origin])
                approver = Principal("human",frozenset({"browser.form.approve@profile/"+profile}))
                peer = Principal("peer",frozenset({"browser.host@host/local"} | {
                    f"browser.{verb}@profile/{profile}" for verb in ("open","route","input","form.dispatch")}))
                lease = self.backend.open_profile(peer,profile=profile,host="local")
                tab = self.backend.open_tab(peer,profile_lease=lease,native_target="lost-ack-tab",run_id="R",url=origin)
                scope = dict(profile_lease=lease,tab_lease=tab,destination=origin+endpoint,
                             body_digest=payload_digest,expected_instance=self.scope["expected_instance"])
                permit = self.ledger.approve(approver,key="lost-ack",expires=120,**scope)["permitId"]
                claim = self.ledger.claim(peer,permit=permit,**scope)
                responses=[]
                def send(native):
                    self.assertEqual(native,"lost-ack-tab")
                    with closing(HTTPConnection("127.0.0.1",server.server_port,timeout=3)) as connection:
                        connection.request("POST",endpoint,body=payload)
                        try:
                            connection.getresponse()
                        except RemoteDisconnected:
                            responses.append("lost")
                            raise
                status = self.ledger._dispatch_once(peer,claim,profile_lease=lease,tab_lease=tab,send=send)
                self.assertEqual((status["status"],responses),("uncertain",["lost"]))
                reopened = Store(self.store.path)
                ledger = BrowserFormPermits(Browser(reopened,self.root/"profiles",clock=lambda:101))
                with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_UNAVAILABLE$"):
                    ledger.claim(peer,permit=permit,**scope)
                with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_UNAVAILABLE$"):
                    ledger._dispatch_once(peer,claim,profile_lease=lease,tab_lease=tab,send=send)
                self.assertEqual(responses,["lost"])
                self.assertEqual(Kernel(reopened).goal_progress(reader,"R")["browserWrites"],
                                 {"inFlight":0,"unresolved":1})
                with self.assertRaisesRegex(Rejected,"^RUN_BROWSER_WRITE_UNSETTLED$"):
                    close()
                with closing(sqlite3.connect(target.as_uri()+"?mode=ro",uri=True)) as db:
                    self.assertEqual(db.execute("SELECT op,digest FROM delivered").fetchall(),
                                     [(endpoint,payload_digest)])
            finally:
                server.shutdown()
                serving.join(5)
                self.assertFalse(serving.is_alive())

    def test_checkpoint_copy_quarantines_only_unsettled_form_claims(self):
        reader, _close = self.ready_to_close("R")

        def approve(key):
            return self.ledger.approve(self.owner,key=key,expires=120,**self.scope)["permitId"]

        approved, claimed, uncertain, confirmed = [approve(key) for key in ("unused","pending","lost","done")]
        claim = self.ledger.claim(self.peer,permit=claimed,**self.scope)
        for permit, digest in ((uncertain,None),(confirmed,"c"*64)):
            active = self.ledger.claim(self.peer,permit=permit,**self.scope)
            self.ledger.finish(self.peer,active,receipt_digest=digest)

        curator = Principal("curator",frozenset({"checkpoint.capture@system","checkpoint.restore@system",
                                                   "memory.backup@system"}))
        checkpoint = Checkpoints(self.store,self.root/"checkpoints")
        checkpoint.capture(curator,"form-claim")
        path = self.root/"restored.sqlite"
        result = checkpoint.restore(curator,"form-claim",destination=path)

        def rows(store):
            with store.read_snapshot() as db:
                return {row["id"]:tuple(row)[1:] for row in db.execute(
                    "SELECT id,status,token,outcome_digest FROM browser_form_permits")}

        fresh = Store(path)
        self.assertEqual(rows(fresh),{
            approved:("approved",None,None), claimed:("uncertain",None,None),
            uncertain:("uncertain",None,None), confirmed:("confirmed",None,"c"*64),
        })
        self.assertEqual(result["browserFormWritesNeedingReview"],2)
        self.assertEqual(rows(self.store)[claimed],("claimed",claim.token,None))
        self.assertEqual(Kernel(fresh).goal_progress(reader,"R")["browserWrites"],{"inFlight":0,"unresolved":2})
        restored = BrowserFormPermits(Browser(fresh,self.root/"profiles",clock=lambda:101))
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            restored.finish(self.peer,claim,receipt_digest="c"*64)
        with fresh.read_snapshot() as db:
            fresh_scope = self.scope | {"expected_instance":fresh.instance(db)}
        with self.assertRaisesRegex(Rejected,"^STALE_PROFILE_LEASE$"):
            restored.claim(self.peer,permit=approved,**fresh_scope)

    def test_confirmed_tab_close_quarantines_only_that_tabs_claim(self):
        first = self.ledger.claim(self.peer,permit=self.approve()["permitId"],**self.scope)
        second_tab = self.backend.open_tab(self.peer,profile_lease=self.profile_lease,
                                            native_target="neighbor-tab",run_id="R",url=self.origin)
        second_scope = self.scope | {"tab_lease":second_tab}
        second_id = self.ledger.approve(self.owner,key="second",expires=120,**second_scope)["permitId"]
        second = self.ledger.claim(self.peer,permit=second_id,**second_scope)

        def states():
            with self.store.read_snapshot() as db:
                return {row[0]:tuple(row)[1:] for row in db.execute(
                    "SELECT id,status,token FROM browser_form_permits")}

        close = dict(profile_lease=self.profile_lease,tab_lease=self.tab_lease)
        with self.assertRaisesRegex(Rejected,"^BROWSER_TAB_EXIT_UNCONFIRMED$"):
            self.backend.close_tab(self.peer,**close,close_native=lambda _target:False)
        self.assertEqual(states(),{first.permit:("claimed",first.token),second.permit:("claimed",second.token)})
        self.backend.close_tab(self.peer,**close,close_native=lambda _target:True)
        self.assertEqual(states(),{first.permit:("uncertain",None),second.permit:("claimed",second.token)})
        with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_UNAVAILABLE$"):
            self.ledger.finish(self.peer,first,receipt_digest="c"*64)

    def test_confirmed_profile_close_quarantines_claim_without_authorizing_retry(self):
        reader, close = self.ready_to_close("R")
        permit = self.approve()["permitId"]
        claim = self.ledger.claim(self.peer,permit=permit,**self.scope)
        with self.assertRaisesRegex(Rejected,"^PROCESS_EXIT_UNCONFIRMED$"):
            self.backend.close_profile(self.peer,self.profile_lease,process_exited=False)
        self.assertEqual(Kernel(self.store).goal_progress(reader,"R")["browserWrites"],{"inFlight":1,"unresolved":0})
        self.backend.close_profile(self.peer,self.profile_lease,process_exited=True)
        progress = Kernel(Store(self.store.path)).goal_progress(reader,"R")
        self.assertEqual((progress["status"],progress["browserWrites"]),
                         ("NEEDS_EFFECT_RECONCILIATION",{"inFlight":0,"unresolved":1}))
        with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_UNAVAILABLE$"):
            self.ledger.finish(self.peer,claim,receipt_digest="c"*64)
        with self.assertRaisesRegex(Rejected,"^RUN_BROWSER_WRITE_UNSETTLED$"):
            close()

    def test_exact_approval_rejects_changed_target_body_or_wrong_principal(self):
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.ledger.approve(self.intruder,key="fixture-key",expires=120,**self.scope)
        for url in (self.origin+"/submit?unsafe=1","http://localhost:21123/submit",
                    self.origin+"/changed/../submit"):
            with self.assertRaisesRegex(Rejected,"^FORM_TARGET_DENIED$"):
                self.approve(destination=url)
        intended = self.approve()
        self.assertEqual(self.approve(),intended)
        with self.assertRaisesRegex(Rejected,"^FORM_INTENT_CONFLICT$"):
            self.approve(body_digest="a"*64)
        permit = intended["permitId"]
        with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_UNAVAILABLE$"):
            self.ledger.claim(self.peer,permit=permit,**(self.scope|{"destination":self.origin+"/other"}))
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            self.ledger.claim(self.peer,permit=permit,**(self.scope|{"expected_instance":"0"*32}))
        with self.store.read_snapshot() as db:
            row, = db.execute("SELECT binding,status FROM browser_form_permits")
            self.assertEqual(row["status"],"approved")
            self.assertNotIn("/submit",repr(tuple(row)))

    def test_only_one_worker_claims_after_reopen_and_uncertainty_never_replays(self):
        permit = self.approve()["permitId"]
        start = Barrier(2,timeout=6)
        def contender():
            ledger = BrowserFormPermits(Browser(Store(self.store.path),self.root/"profiles",clock=lambda:100))
            start.wait()
            try:
                return ledger.claim(self.peer,permit=permit,**self.scope)
            except Rejected as exc:
                self.assertEqual(str(exc),"FORM_PERMIT_UNAVAILABLE")
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            claim, = [result for result in pool.map(lambda _:contender(),range(2)) if result is not None]
        self.assertEqual(self.ledger.finish(self.peer,claim)["status"],"uncertain")
        with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_UNAVAILABLE$"):
            self.ledger.claim(self.peer,permit=permit,**self.scope)
        with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_UNAVAILABLE$"):
            self.ledger.finish(self.peer,claim,receipt_digest="a"*64)

    def test_takeover_invalidates_old_permit_even_after_control_returns(self):
        permit = self.approve()["permitId"]
        owner_lease = self.backend.take_over(self.owner,profile_lease=self.profile_lease,tab_lease=self.tab_lease)
        with self.assertRaisesRegex(Rejected,"^STALE_INPUT_LEASE$"):
            self.ledger.claim(self.peer,permit=permit,**self.scope)
        resumed = self.backend.return_control(self.owner,profile_lease=self.profile_lease,tab_lease=owner_lease)
        with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_UNAVAILABLE$"):
            self.ledger.claim(self.peer,permit=permit,**(self.scope|{"tab_lease":resumed}))


    def test_process_death_after_target_commit_then_run_stop_does_not_replay(self):
        target = self.root / "crash-target.sqlite"
        with closing(sqlite3.connect(target)) as db, db:
            # No uniqueness constraint: independent receiver detects duplicate writes.
            db.execute("CREATE TABLE deliveries (digest TEXT NOT NULL)")
        permit = self.approve()["permitId"]
        request = self.scope | {"permit":permit, "profile_lease":asdict(self.profile_lease),
                                "tab_lease":asdict(self.tab_lease)}
        request["profile_lease"]["storage_root"] = str(self.profile_lease.storage_root)
        child = subprocess.run([sys.executable,"-B","-c",_CRASH_AFTER_TARGET_COMMIT,str(self.root)],
                               input=json.dumps(request),text=True,stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,timeout=15)
        self.assertEqual(child.returncode,23)
        reopened = Store(self.store.path)
        kernel = Kernel(reopened)
        actor = Principal("human",frozenset({"read@run/R","StopRun@run/R"}))
        self.assertEqual(kernel.goal_progress(actor,"R")["browserWrites"],{"inFlight":1,"unresolved":0})
        kernel.command(actor,"R","StopRun",{"key":"stop","version":1,"generation":1,"payload":{}},
                       settle_unsent_stop=True)
        progress = kernel.goal_progress(actor,"R")
        self.assertEqual((progress["status"],progress["browserWrites"]),
                         ("STOPPED",{"inFlight":0,"unresolved":1}))
        with reopened.read_snapshot() as db:
            self.assertEqual(tuple(db.execute("SELECT status,token,outcome_digest FROM browser_form_permits").fetchone()),
                             ("uncertain",None,None))
        ledger = BrowserFormPermits(Browser(reopened,self.root/"profiles",clock=lambda:100))
        with self.assertRaisesRegex(Rejected,"^FORM_RUN_NOT_OPEN$"):
            ledger.claim(self.peer,permit=permit,**self.scope)
        with closing(sqlite3.connect(target)) as db:
            self.assertEqual(db.execute("SELECT digest FROM deliveries").fetchall(),[(self.scope["body_digest"],)])

    def test_run_stop_quarantines_only_its_claims_in_the_stop_transaction(self):
        kernel = Kernel(self.store)
        maker = Principal("human", frozenset({"CreateRun@run/neighbor"}))
        kernel.command(maker,"neighbor","CreateRun",{"key":"create","version":0,"generation":1,
            "payload":{"lead":"lead","supervisor":"supervisor","objective":"neighbor"}})
        other_tab = self.backend.open_tab(self.peer,profile_lease=self.profile_lease,
                                          native_target="neighbor-tab",run_id="neighbor",url=self.origin)
        other_scope = self.scope | {"tab_lease":other_tab}
        other = self.ledger.claim(self.peer,permit=self.approve(tab_lease=other_tab)["permitId"],**other_scope)
        claim = self.ledger.claim(self.peer,permit=self.approve()["permitId"],**self.scope)
        confirmed = self.ledger.approve(self.owner,key="confirmed",expires=120,**self.scope)["permitId"]
        settled = self.ledger.claim(self.peer,permit=confirmed,**self.scope)
        self.ledger.finish(self.peer,settled,receipt_digest="c"*64)
        stopper = Principal("human",frozenset({"StopRun@run/R"}))
        request = {"key":"stop","version":1,"generation":1,"payload":{}}

        def permits():
            with self.store.read_snapshot() as db:
                return {row["id"]:(row["status"],row["token"]) for row in
                        db.execute("SELECT id,status,token FROM browser_form_permits")}

        with self.assertRaisesRegex(ValueError,"fixture rollback"):
            with self.store.transaction() as db:
                kernel.command(stopper,"R","StopRun",request,connection=db,settle_unsent_stop=True)
                self.assertEqual(db.execute("SELECT status FROM browser_form_permits WHERE id=?",
                                           (claim.permit,)).fetchone()[0],"uncertain")
                raise ValueError("fixture rollback")
        self.assertEqual(permits()[claim.permit],("claimed",claim.token))
        receipt = kernel.command(stopper,"R","StopRun",request,settle_unsent_stop=True)
        self.assertEqual(receipt["data"],{"status":"STOPPED","proof":"NO_NATIVE_LAUNCH"})
        self.assertEqual(kernel.command(stopper,"R","StopRun",request,settle_unsent_stop=True),receipt)
        self.assertEqual(permits(),{claim.permit:("uncertain",None),other.permit:("claimed",other.token),
                                    confirmed:("confirmed",None)})
        with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_UNAVAILABLE$"):
            self.ledger.finish(self.peer,claim,receipt_digest="c"*64)
        self.assertEqual(self.ledger.finish(self.peer,other,receipt_digest="c"*64)["status"],"confirmed")

    def test_deadline_and_run_stop_fence_unclaimed_intent(self):
        permit = self.approve()["permitId"]
        self.backend.clock=lambda:120
        with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_EXPIRED$"):
            self.ledger.claim(self.peer,permit=permit,**self.scope)
        actor=Principal("human",frozenset({"StopRun@run/R"}))
        Kernel(self.store).command(actor,"R","StopRun",{"key":"stop","version":1,"generation":1,"payload":{}})
        with self.assertRaisesRegex(Rejected,"^FORM_RUN_NOT_OPEN$"):
            self.ledger.claim(self.peer,permit=permit,**self.scope)


    def test_dispatch_rechecks_active_binding_and_never_calls_effect_twice(self):
        permit = self.approve()["permitId"]
        claim = self.ledger.claim(self.peer,permit=permit,**self.scope)
        calls=[]
        def send(native):
            calls.append(native)
            return sha256(b"committed").hexdigest()
        args = {"profile_lease":self.profile_lease,"tab_lease":self.tab_lease,"send":send}
        self.assertEqual(self.ledger._dispatch_once(self.peer,claim,**args)["status"],"confirmed")
        with self.assertRaisesRegex(Rejected,"^FORM_PERMIT_UNAVAILABLE$"):
            self.ledger._dispatch_once(self.peer,claim,**args)
        stale = self.ledger.approve(self.owner,key="another",expires=120,**self.scope)["permitId"]
        claim = self.ledger.claim(self.peer,permit=stale,**self.scope)
        self.backend.take_over(self.owner,profile_lease=self.profile_lease,tab_lease=self.tab_lease)
        with self.assertRaisesRegex(Rejected,"^STALE_INPUT_LEASE$"):
            self.ledger._dispatch_once(self.peer,claim,**args)
        with self.store.read_snapshot() as db:
            states = {row[0]:tuple(row)[1:] for row in db.execute(
                "SELECT id,status,token FROM browser_form_permits")}
        self.assertEqual(states,{permit:("confirmed",None),stale:("uncertain",None)})
        self.assertEqual(calls,["fixture-tab"])
