from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from dreaming_slp.native_probe import ProbeError
from dreaming_slp.skills import SkillRegistry
from dreaming_slp.store import Store
from scripts import probe_codex_skill_catalog as catalog


VERSION = "0.172.0-alpha.2"


class FakeRpc:
    def __init__(self, fixtures, *, version=VERSION, home=None):
        self.calls = []
        self.responses = {}
        self.version = version
        self.home = home
        self.account = {"account":None,"requiresOpenaiAuth":True}
        for cwd, entry, _, _ in fixtures:
            self.responses[str(cwd)] = {"cwd": str(cwd), "errors": [], "skills": [
                {"name": catalog._SKILL, "path": str(entry), "scope": "repo", "enabled": True}
            ]}

    def request(self, method, params):
        self.calls.append(method)
        if method == "initialize":
            return {"result": {"userAgent": f"dreaming_slp_probe/{self.version}", "codexHome": str(self.home)}}
        if method == "account/read":
            if params != {"refreshToken":False}:
                raise AssertionError("must not refresh")
            return {"result":self.account}
        if method == "skills/list" and params["forceReload"] is True:
            return {"result": {"data": [self.responses[params["cwds"][0]]]}}
        raise AssertionError(method)

    def notify(self, method):
        self.calls.append(method)


class CodexSkillCatalogTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        registry = SkillRegistry(Store(self.root / "fixture.sqlite"))
        self.fixtures = [catalog._prepare(registry, self.root, label, i)
                         for i, label in enumerate(("primary", "neighbor"))]
        self.rpc = FakeRpc(self.fixtures, home=self.root)

    def test_exact_profile_reads_two_scoped_catalogs_without_starting_a_thread(self):
        catalog._observe(self.rpc, self.root, self.fixtures, VERSION)
        self.assertNotEqual(self.fixtures[0][-1], self.fixtures[1][-1])
        self.assertEqual(self.rpc.calls, ["initialize", "initialized", "account/read", "skills/list", "skills/list"])

    def test_deep_standalone_catalog_rechecks_exact_path_and_reviewed_reference(self):
        registry = SkillRegistry(Store(self.root/"second.sqlite"))
        baseline = catalog._prepare(registry,self.root,"baseline",0)
        deep = catalog._prepare(registry,self.root,"deep",1,deep=True)
        self.assertLess(catalog._units(baseline[1]),260)
        self.assertGreater(catalog._units(deep[1]),260)
        rpc = FakeRpc([baseline,deep],home=self.root)
        catalog._observe(rpc,self.root,[baseline,deep],VERSION)
        (deep[1].parent/"sample.txt").unlink()
        with self.assertRaises((ProbeError,OSError)):
            catalog._observe(rpc,self.root,[baseline,deep],VERSION)

    def test_mismatch_in_version_or_home_never_lists_skills(self):
        for attr, bad, error in (("version", "0.172.0", "version_unconfirmed"),
                                 ("home", self.root / "different", "profile_unconfirmed")):
            rpc = FakeRpc(self.fixtures, home=self.root)
            setattr(rpc, attr, bad)
            with self.assertRaisesRegex(ProbeError, error):
                catalog._observe(rpc, self.root, self.fixtures, VERSION)
            self.assertEqual(rpc.calls, ["initialize"])

    def test_nonempty_or_unverified_account_never_lists_skills(self):
        for account in ({"account":{"type":"chatgpt"},"requiresOpenaiAuth":True},
                        {"account":None,"requiresOpenaiAuth":False},
                        {"account":None,"requiresOpenaiAuth":True,"userId":"synthetic"}):
            rpc=FakeRpc(self.fixtures,home=self.root)
            rpc.account=account
            with self.subTest(account=account), self.assertRaisesRegex(ProbeError,"account_unconfirmed"):
                catalog._observe(rpc,self.root,self.fixtures,VERSION)
            self.assertEqual(rpc.calls,["initialize","initialized","account/read"])

    def test_wrong_executable_digest_never_launches_the_catalog_process(self):
        executable=self.root/"codex-fixture"
        executable.write_bytes(b"fixture")
        with patch.object(catalog.subprocess,"Popen") as spawn:
            with self.assertRaisesRegex(ProbeError,"executable_mismatch"):
                catalog.probe(executable,expected_version=VERSION,expected_sha="0"*64)
        spawn.assert_not_called()

    def test_neighbor_or_duplicate_path_does_not_confirm_the_pin(self):
        first = self.rpc.responses[str(self.fixtures[0][0])]["skills"]
        other = self.rpc.responses[str(self.fixtures[1][0])]["skills"][0]
        first.append(other)
        with self.assertRaisesRegex(ProbeError, "catalog_path_unconfirmed"):
            catalog._observe(self.rpc, self.root, self.fixtures, VERSION)
        first[:] = [other]
        with self.assertRaisesRegex(ProbeError, "catalog_path_unconfirmed"):
            catalog._observe(self.rpc, self.root, self.fixtures, VERSION)

    def test_changed_resource_cannot_be_confirmed_by_an_enabled_exact_path(self):
        (self.fixtures[0][1].parent / "sample.txt").write_text("changed fixture", encoding="utf-8")
        with self.assertRaisesRegex(ProbeError, "catalog_digest_unconfirmed"):
            catalog._observe(self.rpc, self.root, self.fixtures, VERSION)
