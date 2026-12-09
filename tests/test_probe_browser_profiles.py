from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from dreaming_slp.store import Principal, Rejected, Store
from scripts import probe_browser_profiles as browser_probe


class BrowserProfileProbeTests(unittest.TestCase):
    def setUp(self):
        region = TemporaryDirectory()
        self.addCleanup(region.cleanup)
        self.binary = Path(region.name).resolve() / "fixture-browser"
        self.binary.write_bytes(b"fixture")
        self.hash = sha256(b"fixture").hexdigest()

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
