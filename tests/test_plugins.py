from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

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

    def test_readiness_names_blocked_declared_dependency_without_claiming_worker_health(self):
        browser = self.manifest("browser", depends=["runbox"])
        self.plugins.prepare(self.manager, browser, "a" * 64)
        original = self.path.read_bytes()
        reader = Principal("reader", frozenset({"plugin.read@plugin/browser"}))
        blocked = {"registry": "DEPENDENCIES_UNAVAILABLE", "blockedDependencies": ["runbox"]}
        ready = {"registry": "DEPENDENCIES_READY", "blockedDependencies": []}
        self.assertEqual(self.plugins.readiness(reader, "browser"),
                         {"epoch": 0, "active": None, "candidate": blocked, "backend": "NOT_PROBED"})
        self.assertEqual(self.path.read_bytes(), original)
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.plugins.readiness(reader, "runbox")
        self.plugins.prepare(self.manager, self.manifest("runbox", depends=["other"]), "a" * 64)
        self.assertEqual(self.plugins.readiness(reader, "browser")["candidate"], blocked)
        self.start_artifact(self.manifest("other"))
        self.start_artifact(self.manifest("runbox", depends=["other"]))
        self.assertEqual(self.plugins.readiness(reader, "browser")["candidate"], ready)
        self.start_artifact(browser)
        self.plugins.prepare(self.manager, self.manifest("browser", version="2.0.0", depends=["provider"]), "b" * 64)
        self.assertEqual(self.plugins.readiness(reader, "browser"),
                         {"epoch": 1, "active": ready, "backend": "NOT_PROBED",
                          "candidate": {"registry": "DEPENDENCIES_UNAVAILABLE", "blockedDependencies": ["provider"]}})
        self.plugins.disable(self.manager, "other", epoch=1)
        self.assertEqual(self.plugins.readiness(reader, "browser")["active"], blocked)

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
        with self.assertRaisesRegex(Rejected, "ROLLBACK_DATA_UNVERIFIED"):
            self.plugins.rollback(self.manager, "browser", epoch=2, proven_digest="a" * 64,data_compatible=True)
        self.assertEqual(self.plugins.status(self.manager,"browser")["active"],"b"*64)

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

    def test_disable_retains_user_artifact_and_blocks_host_namespace_declarations(self):
        self.start_artifact(self.manifest("browser"))
        artifact = self.path.parent / "résumé fixture.txt"
        content = "Owner artifact ấ".encode("utf-8")
        artifact.write_bytes(content)
        self.assertEqual(self.plugins.disable(self.manager, "browser", epoch=1),
                         {"epoch": 2, "dataRetained": True})
        self.plugins = Plugins(Store(self.path))
        self.assertEqual(artifact.read_bytes(), content)
        with self.assertRaisesRegex(Rejected, "GRANT_REQUIRED"):
            self.plugins.authorize(self.manager, "browser", "browser.read", epoch=2)

        for prefix in ("kernel", "system"):
            for field in ("owns", "commands", "grants"):
                with self.subTest(prefix=prefix, field=field):
                    manifest = self.manifest("browser", version="1.1.0")
                    manifest[field].append(prefix + ".reserved")
                    with self.assertRaisesRegex(Rejected, "RESERVED_NAMESPACE"):
                        self.plugins.prepare(self.manager, manifest, "b" * 64)
        self.assertEqual(self.plugins.status(self.manager, "browser"),
                         {"epoch": 2, "registered": True, "active": None, "candidate": None})
        self.assertEqual(artifact.read_bytes(), content)


    def test_host_namespace_is_fenced_before_publication_and_invocation(self):
        legacy = self.manifest("browser")
        legacy["grants"].append("kernel.reserved")
        db = Mock()
        with self.assertRaisesRegex(Rejected, "RESERVED_NAMESPACE"):
            Plugins._install(db, "browser", legacy, "a" * 64, previous=None, epoch=1)
        self.assertEqual(db.mock_calls, [])
        self.start_artifact(self.manifest("browser"))
        with self.assertRaisesRegex(Rejected, "RESERVED_NAMESPACE"):
            self.plugins.authorize(self.manager, "browser", "kernel.reserved", epoch=1)
        self.assertEqual(self.plugins.authorize(self.manager, "browser", "browser.read", epoch=1), "a" * 64)
