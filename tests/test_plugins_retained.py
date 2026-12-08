"""Contribution lifecycle compatibility across a disabled/reopened registry."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from dreaming_slp.plugins import Plugins
from dreaming_slp.store import Principal, Rejected, Store


class PluginRetainedSchemaTests(unittest.TestCase):
    def test_disabled_store_keeps_schema_gate_and_data_across_reopen(self):
        with tempfile.TemporaryDirectory(prefix="dslp giữ dữ liệu ") as root:
            path = Path(root) / "registry.sqlite"
            owned = Path(root) / "owned.sqlite"
            actor = Principal("manager", frozenset("plugin." + perm + "@plugin/fixture"
                for perm in ("manage", "attest", "invoke", "read")))
            before, same_schema, next_schema = ("a" * 64, "b" * 64, "c" * 64)

            def setup(version, schema):
                return {"id": "fixture", "version": version, "schema": schema, "api": 1,
                        "owns": ["fixture"], "depends": [], "grants": ["fixture.read"], "commands": []}

            def promote(digest, epoch, **kwargs):
                return registry.activate(actor, "fixture", digest, epoch=epoch, proven_digest=digest,
                                         granted=["fixture.read"], **kwargs)

            def owner_records():
                with closing(sqlite3.connect(owned.as_uri() + "?mode=ro", uri=True)) as db:
                    return db.execute("SELECT value FROM artifact ORDER BY rowid").fetchall()

            registry = Plugins(Store(path))
            first = setup("1.0.0", 1)
            registry.prepare(actor, first, before)
            promote(before, 0)
            registry.authorize(actor, "fixture", "fixture.read", epoch=1, mutates=True)
            with closing(sqlite3.connect(owned)) as db, db:
                db.execute("CREATE TABLE artifact(value TEXT NOT NULL)")
                db.execute("INSERT INTO artifact VALUES (?)", ("Bản ghi do chủ sở hữu tạo",))
            expected = owner_records()
            registry.disable(actor, "fixture", epoch=1)
            registry = Plugins(Store(path))
            registry.prepare(actor, first, before)
            self.assertEqual(promote(before, 2)["active"], before)
            registry.disable(actor, "fixture", epoch=3)
            registry = Plugins(Store(path))

            for digest, version, schema in ((same_schema, "1.1.0", 1), (next_schema, "2.0.0", 2)):
                with self.subTest(schema=schema):
                    registry.prepare(actor, setup(version, schema), digest)
                    with self.assertRaisesRegex(Rejected, "^MIGRATION_NOT_VERIFIED$"):
                        promote(digest, 4)
                    self.assertEqual(registry.status(actor, "fixture"),
                        {"epoch": 4, "registered": True, "active": None, "candidate": digest})
                    with self.assertRaisesRegex(Rejected, "^GRANT_REQUIRED$"):
                        registry.authorize(actor, "fixture", "fixture.read", epoch=4)
                    self.assertEqual(owner_records(), expected)
            with self.assertRaisesRegex(Rejected, "^MIGRATION_NOT_VERIFIED$"):
                promote(next_schema, 4, migrated_from=same_schema)
            self.assertEqual(promote(next_schema, 4, migrated_from=before)["active"], next_schema)
            registry = Plugins(Store(path))
            self.assertEqual(registry.authorize(actor, "fixture", "fixture.read", epoch=5), next_schema)
            self.assertEqual(owner_records(), expected)

    def test_clean_disabled_store_still_requires_exact_source_for_schema_change(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "registry.sqlite"
            actor = Principal("manager", frozenset("plugin." + perm + "@plugin/fixture"
                for perm in ("manage", "attest", "read")))
            old, new = "a" * 64, "d" * 64
            registry = Plugins(Store(path))
            manifest = {"id": "fixture", "version": "1.0.0", "schema": 1, "api": 1,
                        "owns": ["fixture"], "depends": [], "grants": [], "commands": []}
            registry.prepare(actor, manifest, old)
            registry.activate(actor, "fixture", old, epoch=0, proven_digest=old)
            registry.disable(actor, "fixture", epoch=1)
            registry = Plugins(Store(path))
            registry.prepare(actor, {**manifest, "schema": 2, "version": "2.0.0"}, new)
            with self.assertRaisesRegex(Rejected, "^MIGRATION_NOT_VERIFIED$"):
                registry.activate(actor, "fixture", new, epoch=2, proven_digest=new)
            self.assertIsNone(registry.status(actor, "fixture")["active"])
            self.assertEqual(registry.activate(actor, "fixture", new, epoch=2, proven_digest=new,
                             migrated_from=old)["active"], new)
