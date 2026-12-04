from pathlib import Path
import tempfile
import unittest

from dreaming_slp.plugins import Plugins
from dreaming_slp.store import Principal, Rejected, Store


class PluginTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name) / "store.sqlite"
        self.plugins = Plugins(Store(self.path))
        self.manager = Principal("manager", frozenset(f"plugin.{action}@plugin/{plugin}"
                                 for action in ("manage", "attest", "invoke", "read")
                                 for plugin in ("browser", "runbox", "other")))

    @staticmethod
    def manifest(plugin, *, version="1.0.0", schema=1, depends=(), owns=None):
        return {"id": plugin, "version": version, "schema": schema, "api": 1,
                "owns": [owns or plugin], "depends": list(depends), "grants": [plugin + ".read"], "commands": []}

    def start_artifact(self, manifest, letter="a", epoch=0, **kw):
        plugin, digest = manifest["id"], letter * 64
        self.plugins.prepare(self.manager, manifest, digest)
        return self.plugins.activate(self.manager, plugin, digest, epoch=epoch,
                                     proven_digest=digest, granted=[plugin + ".read"], **kw)

    def test_dependencies_and_revoke_fence(self):
        browser = self.manifest("browser", depends=["runbox"])
        with self.assertRaisesRegex(Rejected, "DEPENDENCY_UNAVAILABLE"):
            self.start_artifact(browser)
        self.start_artifact(self.manifest("runbox"))
        first = self.start_artifact(browser)
        self.assertEqual(first["epoch"], 1)
        self.assertEqual(self.plugins.authorize(self.manager, "browser", "browser.read", epoch=1), "a" * 64)
        self.plugins.disable(self.manager, "runbox", epoch=1)
        with self.assertRaisesRegex(Rejected, "DEPENDENCY_UNAVAILABLE"):
            self.plugins.authorize(self.manager, "browser", "browser.read", epoch=1)
        self.plugins.disable(self.manager, "browser", epoch=1)
        with self.assertRaisesRegex(Rejected, "STALE_GENERATION"):
            self.plugins.authorize(self.manager, "browser", "browser.read", epoch=1)

    def test_failed_upgrade_preserves_worker_and_rollback_checks_new_data(self):
        self.start_artifact(self.manifest("browser"))
        new = self.manifest("browser", version="2.0.0", schema=2)
        with self.assertRaisesRegex(Rejected, "MIGRATION_NOT_VERIFIED"):
            self.start_artifact(new, "b", epoch=1)
        self.plugins = Plugins(Store(self.path))
        self.assertEqual(self.plugins.status(self.manager, "browser")["active"], "a" * 64)
        self.start_artifact(new, "b", epoch=1, migrated_from="a" * 64)
        self.plugins.authorize(self.manager, "browser", "browser.read", epoch=2, mutates=True)
        with self.assertRaisesRegex(Rejected, "ROLLBACK_DATA_UNVERIFIED"):
            self.plugins.rollback(self.manager, "browser", epoch=2, proven_digest="a" * 64)
        self.assertEqual(self.plugins.rollback(self.manager, "browser", epoch=2, proven_digest="a" * 64,
                                               data_compatible=True)["active"], "a" * 64)

    def test_cycles_and_namespace_collisions(self):
        self.plugins.prepare(self.manager, self.manifest("browser", depends=["runbox"]), "a" * 64)
        with self.assertRaisesRegex(Rejected, "DEPENDENCY_CYCLE"):
            self.plugins.prepare(self.manager, self.manifest("runbox", depends=["browser"]), "b" * 64)
        self.start_artifact(self.manifest("runbox", owns="worktree"))
        with self.assertRaisesRegex(Rejected, "NAMESPACE_CONFLICT"):
            self.start_artifact(self.manifest("other", owns="worktree.references"))
        with self.assertRaisesRegex(Rejected, "RESERVED_NAMESPACE"):
            self.plugins.prepare(self.manager, self.manifest("other", owns="kernel.runs"), "c" * 64)


    def test_transitive_dependency_revocation_fences_the_top_level_worker(self):
        self.start_artifact(self.manifest("runbox"))
        self.start_artifact(self.manifest("browser", depends=["runbox"]))
        self.start_artifact(self.manifest("other", depends=["browser"]))
        self.assertEqual(self.plugins.authorize(self.manager, "other", "other.read", epoch=1), "a"*64)
        self.plugins.disable(self.manager, "runbox", epoch=1)
        with self.assertRaisesRegex(Rejected, "DEPENDENCY_UNAVAILABLE"):
            self.plugins.authorize(self.manager, "other", "other.read", epoch=1)
