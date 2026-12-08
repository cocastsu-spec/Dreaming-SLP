"""E08 portable contribution rehearsal; no installed Orca worker."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import unittest

from dreaming_slp.plugins import Plugins
from dreaming_slp.store import Principal, Rejected, Store


class PluginRollbackJourneyTests(unittest.TestCase):
    def test_old_data_survives_failed_upgrade_clean_rollback_and_later_block(self):
        with tempfile.TemporaryDirectory(prefix="dslp dữ liệu plugin ") as folder:
            root = Path(folder)
            registry_path, owner_path = root/"registry.sqlite", root/"owner.sqlite"
            actor = Principal("owner",frozenset(f"plugin.{verb}@plugin/fixture"
                for verb in ("manage","attest","read","invoke")))
            versions = {}
            for version, schema in (("1.0.0",1),("1.1.0",1),("2.0.0",2)):
                artifact = root/(version+".txt")
                artifact.write_text("fixture worker "+version,encoding="utf-8")
                versions[version] = ({"id":"fixture","version":version,"schema":schema,"api":1,
                    "owns":["fixture"],"depends":[],"grants":["fixture.action"],"commands":[]},
                    sha256(artifact.read_bytes()).hexdigest())
            old, new = versions["1.0.0"][1], versions["1.1.0"][1]

            def open_registry():
                return Plugins(Store(registry_path))

            def activate(registry,version,epoch,**options):
                manifest,digest=versions[version]
                registry.prepare(actor,manifest,digest)
                return registry.activate(actor,"fixture",digest,epoch=epoch,proven_digest=digest,
                                         granted=["fixture.action"],**options)

            def read_rows():
                with closing(sqlite3.connect(owner_path.as_uri()+"?mode=ro",uri=True)) as db:
                    return db.execute("SELECT id,note FROM artifact ORDER BY id").fetchall()

            registry=open_registry()
            activate(registry,"1.0.0",0)
            registry.authorize(actor,"fixture","fixture.action",epoch=1,mutates=True)
            with closing(sqlite3.connect(owner_path)) as db, db:
                db.execute("CREATE TABLE artifact(id INTEGER PRIMARY KEY,note TEXT NOT NULL)")
                db.execute("INSERT INTO artifact VALUES (1,?)",("Bản ghi cũ",))
            before=sha256(owner_path.read_bytes()).hexdigest()
            with self.assertRaisesRegex(Rejected,"^MIGRATION_NOT_VERIFIED$"):
                activate(registry,"2.0.0",1)
            registry=open_registry()
            self.assertEqual(registry.authorize(actor,"fixture","fixture.action",epoch=1),old)
            self.assertEqual(sha256(owner_path.read_bytes()).hexdigest(),before)

            self.assertEqual(activate(registry,"1.1.0",1)["active"],new)
            self.assertEqual(registry.rollback(actor,"fixture",epoch=2,proven_digest=old)["active"],old)
            registry=open_registry()
            self.assertEqual(registry.authorize(actor,"fixture","fixture.action",epoch=3),old)
            self.assertEqual(sha256(owner_path.read_bytes()).hexdigest(),before)
            # A clean rollback establishes the newer artifact as the prior
            # route; use the same guarded path to return to it.
            self.assertEqual(registry.rollback(actor,"fixture",epoch=3,proven_digest=new)["active"],new)
            registry.authorize(actor,"fixture","fixture.action",epoch=4,mutates=True)
            with closing(sqlite3.connect(owner_path)) as db, db:
                db.execute("INSERT INTO artifact VALUES (2,?)",("Bản ghi mới",))
            current=sha256(owner_path.read_bytes()).hexdigest()
            registry=open_registry()
            for extra in ({},{"data_compatible":True}):
                with self.assertRaisesRegex(Rejected,"^ROLLBACK_DATA_UNVERIFIED$"):
                    registry.rollback(actor,"fixture",epoch=4,proven_digest=old,**extra)
            with self.assertRaisesRegex(Rejected,"^ROLLBACK_REQUIRED$"):
                activate(registry,"1.0.0",4,migrated_from=new)
            self.assertEqual(registry.authorize(actor,"fixture","fixture.action",epoch=4),new)
            with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
                registry.authorize(actor,"fixture","fixture.action",epoch=3)
            self.assertEqual(read_rows(),[(1,"Bản ghi cũ"),(2,"Bản ghi mới")])
            self.assertEqual(sha256(owner_path.read_bytes()).hexdigest(),current)
