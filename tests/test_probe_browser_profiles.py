from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from dreaming_slp.browser_form_permits import BrowserFormPermits
from dreaming_slp.store import Principal, Rejected, Store
from scripts import probe_browser_profiles as browser_probe


class BrowserProfileProbeTests(unittest.TestCase):
    def setUp(self):
        region = TemporaryDirectory()
        self.addCleanup(region.cleanup)
        self.binary = Path(region.name).resolve() / "fixture-browser"
        self.binary.write_bytes(b"fixture")
        self.hash = sha256(b"fixture").hexdigest()

    def test_dependency_fixture_rejects_stale_registry_before_or_after_browser_read(self):
        root = self.binary.parent
        runtime = browser_probe.LocalRuntime(root / "dependency.sqlite")
        confirm = browser_probe._prepare_browser_dependency_fixture(runtime)
        self.assertIsNone(confirm())
        owner = Principal("fixture", frozenset({"plugin.manage@plugin/slp-runbox"}))
        runtime.plugins.disable(owner, "slp-runbox", epoch=1)
        with self.assertRaisesRegex(Rejected, "^BROWSER_DEPENDENCY_COMPONENT_UNCONFIRMED$"):
            confirm()

    def test_component_receipt_does_not_claim_dependency_or_browser_without_probe(self):
        result = browser_probe.probe(self.binary, "0" * 64)
        self.assertFalse(result["flags"]["dependencyBlockedBeforeLaunch"])
        self.assertFalse(result["flags"]["browserReadAfterDependencyReady"])
        self.assertEqual(result["installedAcceptance"], "NOT_RUN")

    def test_wrong_binary_hash_skips_dependency_and_server(self):
        with patch.object(browser_probe,"version") as dependency, patch.object(browser_probe,"create_server") as server:
            result = browser_probe.probe(self.binary,"0"*64)
        self.assertEqual(result["reason"],"BROWSER_BINARY_UNVERIFIED")
        self.assertEqual(result["installedAcceptance"],"NOT_RUN")
        dependency.assert_not_called()
        server.assert_not_called()

    def test_unexpected_driver_errors_never_leave_the_probe(self):
        # No actual socket or browser is needed to exercise the output policy.
        with patch.object(browser_probe,"version",return_value="fixture"), patch.object(browser_probe,"create_server") as server:
            server.side_effect=Rejected("a private path and driver payload")
            result = browser_probe.probe(self.binary,self.hash)
        self.assertEqual(result["reason"],"BROWSER_PROBE_UNCONFIRMED")
        self.assertEqual(result["status"],"BLOCKED")
        self.assertNotIn("private",repr(result))
        self.assertNotIn(str(self.binary),repr(result))

    def test_launch_receipt_accepts_only_bounded_stage_and_profile_position(self):
        failure = browser_probe._FixtureLaunchFailure("CONTEXT_START","REOPEN_SECOND","TIMEOUT")
        with patch.object(browser_probe,"version",return_value="fixture"), patch.object(
            browser_probe,"create_server",side_effect=failure
        ):
            result = browser_probe.probe(self.binary,self.hash)
        self.assertEqual((result["status"],result["reason"],result["launchPhase"],result["launchPosition"],result["launchCategory"]),
                         ("BLOCKED","SANDBOXED_BROWSER_LAUNCH_FAILED","CONTEXT_START","REOPEN_SECOND","TIMEOUT"))
        unknown = browser_probe._FixtureLaunchFailure("private stack path","private profile identifier","private exception")
        self.assertEqual(browser_probe._diagnose_fixture_launch(unknown),
                         {"launchPhase":"UNKNOWN","launchPosition":"UNKNOWN","launchCategory":"UNKNOWN"})

    def test_separate_process_refuses_busy_profile_before_launch(self):
        root = self.binary.parent
        policy = browser_probe.Browser(Store(root/"fixture.sqlite"),root/"browser")
        maker = Principal("creator",frozenset({"browser.create@host/fixture"}))
        profile = policy.create_profile(maker,host="fixture",allowed_origins=["http://127.0.0.1:1234"])
        actor = Principal("owner",frozenset({"browser.host@host/fixture",f"browser.open@profile/{profile}",
                                             f"browser.route@profile/{profile}"}))
        config = browser_probe.HostConfig("fixture",self.binary)
        lease = policy.open_profile(actor,profile=profile,host="fixture")
        with policy.store.read_snapshot() as db:
            self.assertEqual(policy._matching_profile(db,lease)["generation"],lease.generation)
        self.assertTrue(browser_probe._contender_is_denied(root,config,actor,profile))
        policy.close_profile(actor,lease,process_exited=True)
        self.assertFalse(browser_probe._contender_is_denied(root,config,actor,profile))

    def test_real_scheduled_run_keeps_browser_receipt_provenance_private_on_reopen(self):
        path = self.binary.parent/"bot-fixture.sqlite"
        runtime,owner,run = browser_probe._scheduled_fixture(path)
        self.assertEqual(runtime.bots.history(owner,"fixture-A")["runs"][0]["run"],run)
        self.assertEqual(runtime.bots.history(owner,"fixture-B")["runs"],[])
        digest = sha256(b"fixture result").hexdigest()
        record = browser_probe._record_browser_receipt(runtime,run,digest)
        self.assertTrue(browser_probe._read_browser_receipt(path,record,run,digest))
        self.assertFalse(browser_probe._read_browser_receipt(path,record,"other-run",digest))

    def test_review_binds_only_a_confirmed_form_receipt_to_its_scheduled_run(self):
        root=self.binary.parent
        runtime,owner,run=browser_probe._scheduled_fixture(root/"review.sqlite")
        neighbor=browser_probe._independent_run(runtime)
        browser=browser_probe.Browser(runtime.store,root/"profiles",clock=lambda:100)
        ledger=BrowserFormPermits(browser)
        origin="http://127.0.0.1:21123"
        maker=Principal("fixture-owner",frozenset({"browser.create@host/fixture"}))
        profile=browser.create_profile(maker,host="fixture",allowed_origins=[origin])
        human=Principal(maker.subject,frozenset({"browser.form.approve@profile/"+profile}))
        peer=Principal("fixture-peer",frozenset({"browser.host@host/fixture"} |
            {"browser."+verb+"@profile/"+profile for verb in ("open","route","input","form.dispatch")}))
        lease=browser.open_profile(peer,profile=profile,host="fixture")
        tab=browser.open_tab(peer,profile_lease=lease,native_target="local-fixture",run_id=run,url=origin)
        with runtime.store.read_snapshot() as db:
            instance=runtime.store.instance(db)
        scope=dict(profile_lease=lease,tab_lease=tab,destination=origin+"/submit",
                   body_digest=sha256(b"fixture").hexdigest(),expected_instance=instance)
        permit=ledger.approve(human,key="receipt",expires=120,**scope)["permitId"]
        digest=sha256(b"fixture receipt").hexdigest()
        self.assertFalse(browser_probe._review_form_run(runtime,owner,run,permit,digest))
        claim=ledger.claim(peer,permit=permit,**scope)
        self.assertEqual(ledger.finish(peer,claim,receipt_digest=digest)["status"],"confirmed")
        self.assertFalse(browser_probe._review_form_run(runtime,owner,neighbor,permit,digest))
        self.assertFalse(browser_probe._review_form_run(runtime,owner,run,permit,"0"*64))
        tool_call=browser_probe._scoped_form_mcp_read(runtime,run,root)
        self.assertIsInstance(tool_call,str)
        self.assertFalse(browser_probe._review_form_run(runtime,owner,run,permit,digest,tool_call="wrong-call"))
        binding=browser_probe._pin_form_skill(runtime,run)
        self.assertTrue(browser_probe._form_skill_readback(runtime,run,binding))
        self.assertFalse(browser_probe._form_skill_readback(runtime,neighbor,binding))
        self.assertFalse(browser_probe._review_form_run(runtime,owner,run,permit,digest,
                                                       tool_call=tool_call,skill_digest="0"*64))
        self.assertTrue(browser_probe._review_form_run(runtime,owner,run,permit,digest,
                                                      tool_call=tool_call,skill_digest=binding))
        reader=Principal(owner.subject,owner.grants|{"read@run/"+run})
        self.assertEqual(runtime.bots.history(reader,"fixture-A")["runs"][0]["evidence"],[permit,tool_call,binding])
        self.assertEqual(runtime.bots.history(owner,"fixture-B")["runs"],[])
        observed=runtime.bots.run_overview(Store(runtime.store.path),owner,"fixture-A",run)
        self.assertEqual((observed["phase"],observed["acceptedTaskCount"],observed["evidenceRecorded"]),("COMPLETED",1,True))
        self.assertNotIn(permit,repr(observed))
        self.assertFalse(browser_probe._review_form_run(runtime,owner,run,permit,digest))
        self.assertTrue(browser_probe._check_second_wake(runtime.store.path,owner,run,binding))
        reopened=browser_probe.LocalRuntime(runtime.store.path)
        history=reopened.bots.history(owner,"fixture-A",panel_summary=True)
        self.assertEqual([(r["wakeOrigin"],r["phase"]) for r in history["runs"]],
                         [("schedule","COMPLETED"),("webhook","OPEN")])
        self.assertNotEqual(history["runs"][1]["run"],run)
        self.assertFalse(browser_probe._form_skill_readback(reopened,history["runs"][1]["run"],binding))
        reader=Principal("fixture-owner",frozenset({"read@run/"+neighbor}))
        self.assertEqual(runtime.store.snapshot(reader,"run/"+neighbor)["sequence"],1)

    def test_isolated_worktree_children_and_exact_second_run(self):
        root = self.binary.parent
        runtime, owner, first = browser_probe._scheduled_fixture(root/"overlap.sqlite")
        second = browser_probe._independent_run(runtime)
        read = Principal("fixture-owner",frozenset({"read@run/"+second}))
        self.assertEqual(runtime.store.snapshot(read,"run/"+second)["state"]["lead"],"fixture-B")
        self.assertNotEqual(first,second)
        self.assertEqual(runtime.bots.history(owner,"fixture-B")["runs"],[])
        observe = Mock(side_effect=(True,True,True,True))
        self.assertTrue(browser_probe._isolated_worktree_children(root,(first,second),observe,observe))
        self.assertEqual(observe.call_count,4)

    def test_missing_browser_readback_blocks_overlap_proof(self):
        root = self.binary.parent
        observe = Mock(side_effect=(True,False))
        self.assertFalse(browser_probe._isolated_worktree_children(
            root,("fixture-A","fixture-B"),observe,observe))
        self.assertEqual(observe.call_count,2)

    def test_readback_requires_both_independent_markers(self):
        adapter = Mock()
        for lines, trust, expected in (
            ("Fixture cookie: A\nFixture storage: A","untrusted-data",True),
            ("Fixture cookie: A\nFixture storage: B","untrusted-data",False),
            ("Fixture cookie: B\nFixture cookie: A\nFixture storage: A","untrusted-data",False),
            ("Fixture cookie: A\nFixture storage: A","trusted",False),
        ):
            with self.subTest(lines=lines,trust=trust):
                adapter.act.return_value={"text":lines,"trust":trust}
                self.assertEqual(browser_probe._observe(adapter,"owner","p","tab","A"),expected)
