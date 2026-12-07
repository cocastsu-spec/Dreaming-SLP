from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from dreaming_slp.store import Rejected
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
