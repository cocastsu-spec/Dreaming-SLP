from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from dreaming_slp.browser import Browser
from dreaming_slp.browser_form_permits import BrowserFormPermits
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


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
        self.assertEqual(calls,["fixture-tab"])
