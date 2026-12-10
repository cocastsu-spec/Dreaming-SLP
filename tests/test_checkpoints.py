from contextlib import closing
from errno import ENOSPC
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from dreaming_slp.checkpoints import Checkpoints
from dreaming_slp.memory import Memory
from dreaming_slp.remote import Remote, Target
from dreaming_slp.store import Principal, Rejected, Store


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root/"primary.sqlite")
        self.memory = Memory(self.store)
        self.checkpoints = Checkpoints(self.store,self.root/"backups")
        self.actor = Principal("curator",frozenset({
            "checkpoint.capture@system","checkpoint.restore@system","memory.backup@system","memory.manage@bot/B",
            "memory.read@bot/B","memory.write@bot/B","memory.source.read@source/seed","memory.source.manage@source/seed"
        }))
        self.memory.source(self.actor,source_id="seed",scope="bot/B",reference="synthetic",
                           digest=sha256(b"source").hexdigest())

    def test_capture_honors_expected_source_store_instance(self):
        with self.store.read_snapshot() as db:
            instance = Store.instance(db)
        scoped = Checkpoints(Store(self.store.path, initialize=False, expected_instance=instance),
                             self.root / "scoped-backups")
        healthy = scoped.capture(self.actor, "current")
        self.assertEqual(len(healthy["sha256"]), 64)
        self.store.rotate_restored_instance(self.actor)
        original = self.store.path.read_bytes()
        with self.assertRaisesRegex(Rejected, "^STORE_INSTANCE_CHANGED$"):
            scoped.capture(self.actor, "stale")
        self.assertFalse((self.root / "scoped-backups" / "stale" / "manifest.json").exists())
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_capture_checks_copy_if_store_incarnation_changes_during_backup(self):
        with self.store.read_snapshot() as db:
            instance = Store.instance(db)
        scoped = Checkpoints(Store(self.store.path, initialize=False, expected_instance=instance),
                             self.root / "scoped-backups")
        connect = sqlite3.connect
        src_uri = self.store.path.as_uri() + "?mode=ro"
        store, actor = self.store, self.actor

        class RotatedSource(sqlite3.Connection):
            def backup(self, destination, **options):
                store.rotate_restored_instance(actor)
                return super().backup(destination, **options)

        def opener(path, *args, **kwargs):
            if path == src_uri:
                kwargs["factory"] = RotatedSource
            return connect(path, *args, **kwargs)

        with patch("dreaming_slp.checkpoints.sqlite3.connect", side_effect=opener):
            with self.assertRaisesRegex(Rejected, "^STORE_INSTANCE_CHANGED$"):
                scoped.capture(actor, "rotated")
        self.assertFalse((self.root / "scoped-backups" / "rotated" / "manifest.json").exists())
        with store.read_snapshot() as db:
            self.assertNotEqual(Store.instance(db), instance)

    def test_capture_does_not_publish_manifest_after_flush_failure(self):
        original = self.store.path.read_bytes()
        failed = self.root / "backups" / "full"
        fsync = os.fsync
        calls = []

        def capacity_failure(fd):
            calls.append(fd)
            self.assertFalse((failed/"manifest.json").exists())
            if len(calls) == 2:
                raise OSError(ENOSPC, "fixture manifest flush")
            fsync(fd)

        with patch("dreaming_slp.checkpoints.os.fsync",side_effect=capacity_failure):
            with self.assertRaisesRegex(Rejected,"^CHECKPOINT_STORAGE_WRITE_FAILED$"):
                self.checkpoints.capture(self.actor,"full")
        self.assertEqual(len(calls),2)
        self.assertEqual([p.name for p in failed.iterdir()],["state.sqlite"])
        dest = self.root/"not-published.sqlite"
        with self.assertRaisesRegex(Rejected,"^CHECKPOINT_INCOMPLETE$"):
            self.checkpoints.restore(self.actor,"full",destination=dest)
        self.assertFalse(dest.exists())
        self.assertEqual(self.store.path.read_bytes(),original)
        self.checkpoints.capture(self.actor,"retry")
        self.assertEqual(self.checkpoints.restore(self.actor,"retry",destination=dest)["status"],"restored")

    def test_sqlite_backup_capacity_limit_cannot_publish_manifest(self):
        original = self.store.path.read_bytes()
        failed = self.root / "backups" / "limited"
        connect = sqlite3.connect

        def limit_candidate(path, *args, **kwargs):
            db = connect(path,*args,**kwargs)
            if path == failed/"state.sqlite":
                self.assertEqual(db.execute("PRAGMA max_page_count=1").fetchone()[0],1)
            return db

        with patch("dreaming_slp.checkpoints.sqlite3.connect",side_effect=limit_candidate):
            with self.assertRaisesRegex(Rejected,"^CHECKPOINT_STORAGE_FULL$") as error:
                self.checkpoints.capture(self.actor,"limited")
        self.assertEqual(error.exception.__cause__.sqlite_errorcode,sqlite3.SQLITE_FULL)
        self.assertFalse((failed/"manifest.json").exists())
        self.assertEqual(self.store.path.read_bytes(),original)

    def test_capture_rejects_an_oversize_source_before_copying_it(self):
        with self.store.transaction() as db:
            limit = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
        accepted = self.root / "exact.sqlite"
        with patch("dreaming_slp.checkpoints._MAX", limit):
            self.assertEqual(self.checkpoints.capture(self.actor, "exact")["size"], limit)
            self.assertEqual(self.checkpoints.restore(self.actor, "exact", destination=accepted)["status"], "restored")

        with self.store.transaction() as db:
            db.execute("CREATE TABLE synthetic_payload (body BLOB)")
            db.execute("INSERT INTO synthetic_payload VALUES (zeroblob(1048576))")
        original = self.store.path.read_bytes()
        with patch("dreaming_slp.checkpoints._MAX", limit):
            with self.assertRaisesRegex(Rejected, "^CHECKPOINT_TOO_LARGE$"):
                self.checkpoints.capture(self.actor, "oversize")
        failed = self.root / "backups" / "oversize"
        self.assertFalse((failed / "manifest.json").exists())
        self.assertEqual((failed / "state.sqlite").stat().st_size, 0)
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_checkpoint_requires_kernel_journal_before_initializing_copy(self):
        from dreaming_slp.kernel import Kernel

        actor = Principal("fixture", self.actor.grants | {"CreateRun@run/fixture"})
        Kernel(self.store).command(actor, "fixture", "CreateRun", {"key": "create", "version": 0,
            "generation": 1, "payload": {"lead": "lead", "supervisor": "sup", "objective": "Synthetic backup"}})
        original = self.store.path.read_bytes()
        self.checkpoints.capture(actor, "healthy")
        restored = self.root / "healthy.sqlite"
        self.assertEqual(self.checkpoints.restore(actor, "healthy", destination=restored)["status"], "restored")
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute("SELECT event FROM events").fetchall(), [("CreateRun",)])
            self.assertEqual(db.execute("SELECT count(*) FROM receipts").fetchone(), (1,))

        for table in ("aggregates", "events", "receipts"):
            with self.subTest(table=table):
                self.checkpoints.capture(actor, table)
                backup = self.root / "backups" / table / "state.sqlite"
                with closing(sqlite3.connect(backup)) as db, db:
                    db.execute(f"DROP TABLE {table}")
                backup_bytes = backup.read_bytes()
                marker = backup.with_name("manifest.json")
                manifest = json.loads(marker.read_bytes())
                manifest.update(size=len(backup_bytes), sha256=sha256(backup_bytes).hexdigest())
                marker.write_text(json.dumps(manifest), encoding="utf-8")
                dest = self.root / (table + ".sqlite")
                for verb in (self.checkpoints.rehearse, self.checkpoints.restore):
                    with self.assertRaisesRegex(Rejected, "^CHECKPOINT_KERNEL_INTEGRITY$"):
                        verb(actor, table, destination=dest)
                    self.assertFalse(dest.exists())
                self.assertEqual(backup.read_bytes(), backup_bytes)
        self.assertEqual(self.store.path.read_bytes(), original)

        with self.store.transaction() as db:
            db.execute("DROP TABLE events")
        incomplete = self.store.path.read_bytes()
        with self.assertRaisesRegex(Rejected, "^CHECKPOINT_KERNEL_INTEGRITY$"):
            self.checkpoints.capture(actor, "incomplete")
        self.assertFalse((self.root / "backups" / "incomplete" / "manifest.json").exists())
        self.assertEqual(self.store.path.read_bytes(), incomplete)

    def test_checkpoint_rejects_ledger_with_missing_or_orphaned_events(self):
        from dreaming_slp.kernel import Kernel

        actor = Principal("fixture", self.actor.grants | {"CreateRun@run/fixture", "StopRun@run/fixture"})
        kernel = Kernel(self.store)
        kernel.command(actor, "fixture", "CreateRun", {"key": "create", "version": 0, "generation": 1,
            "payload": {"lead": "lead", "supervisor": "sup", "objective": "Synthetic backup"}})
        kernel.command(actor, "fixture", "StopRun", {"key": "stop", "version": 1, "generation": 1, "payload": {}})
        before = self.store.path.read_bytes()
        for name, sql in (
            ("missing-first", "DELETE FROM events WHERE seq=1"),
            ("missing-last", "DELETE FROM events WHERE seq=2"),
            ("orphaned", "DELETE FROM aggregates"),
        ):
            with self.subTest(name=name):
                self.checkpoints.capture(actor, name)
                backup = self.root / "backups" / name / "state.sqlite"
                with closing(sqlite3.connect(backup)) as db, db:
                    self.assertEqual(db.execute(sql).rowcount, 1)
                raw = backup.read_bytes()
                marker = backup.with_name("manifest.json")
                manifest = json.loads(marker.read_bytes())
                manifest.update(size=len(raw), sha256=sha256(raw).hexdigest())
                marker.write_text(json.dumps(manifest), encoding="utf-8")
                dest = self.root / (name + ".sqlite")
                for verb in (self.checkpoints.rehearse, self.checkpoints.restore):
                    with self.assertRaisesRegex(Rejected, "^CHECKPOINT_KERNEL_INTEGRITY$"):
                        verb(actor, name, destination=dest)
                    self.assertFalse(dest.exists())
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_checkpoint_rejects_lost_or_misplaced_command_receipts(self):
        from dreaming_slp.kernel import Kernel

        actor = Principal("fixture", self.actor.grants | {"CreateRun@run/fixture"})
        Kernel(self.store).command(actor, "fixture", "CreateRun", {"key": "create", "version": 0,
            "generation": 1, "payload": {"lead": "lead", "supervisor": "sup", "objective": "Synthetic backup"}})
        before = self.store.path.read_bytes()
        for name, sql in (
            ("missing-receipt", "DELETE FROM receipts"),
            ("misplaced-receipt", "UPDATE receipts SET stream='run/other'"),
        ):
            with self.subTest(name=name):
                self.checkpoints.capture(actor, name)
                backup = self.root / "backups" / name / "state.sqlite"
                with closing(sqlite3.connect(backup)) as db, db:
                    self.assertEqual(db.execute(sql).rowcount, 1)
                    self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone(), (1,))
                raw = backup.read_bytes()
                marker = backup.with_name("manifest.json")
                manifest = json.loads(marker.read_bytes())
                manifest.update(size=len(raw), sha256=sha256(raw).hexdigest())
                marker.write_text(json.dumps(manifest), encoding="utf-8")
                dest = self.root / (name + ".sqlite")
                for verb in (self.checkpoints.rehearse, self.checkpoints.restore):
                    with self.assertRaisesRegex(Rejected, "^CHECKPOINT_KERNEL_INTEGRITY$"):
                        verb(actor, name, destination=dest)
                    self.assertFalse(dest.exists())
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_capture_aborts_a_copy_that_runs_past_its_deadline(self):
        with self.store.transaction() as db:
            db.execute("CREATE TABLE synthetic_payload (body BLOB)")
            db.execute("INSERT INTO synthetic_payload VALUES (zeroblob(1048576))")
        original = self.store.path.read_bytes()
        with patch("dreaming_slp.checkpoints.time.monotonic", side_effect=[100.0, 131.0]):
            with self.assertRaisesRegex(Rejected, "^CHECKPOINT_COPY_TIMEOUT$"):
                self.checkpoints.capture(self.actor, "timed-out")
        failed = self.root / "backups" / "timed-out"
        self.assertFalse((failed / "manifest.json").exists())
        self.assertEqual(self.store.path.read_bytes(), original)
        with self.assertRaisesRegex(Rejected, "^CHECKPOINT_INCOMPLETE$"):
            self.checkpoints.restore(self.actor, "timed-out", destination=self.root / "not-published.sqlite")
        self.checkpoints.capture(self.actor, "fresh")

    def test_capture_stops_if_source_grows_after_the_size_check(self):
        with self.store.transaction() as db:
            db.execute("CREATE TABLE synthetic_payload (body BLOB)")
            limit = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
        original_path = self.store.path
        connect = sqlite3.connect

        class GrowingSource(sqlite3.Connection):
            def backup(self, destination, **options):
                # A separate writer commits after preflight and before copying.
                with closing(connect(original_path)) as writer, writer:
                    writer.execute("INSERT INTO synthetic_payload VALUES (zeroblob(1048576))")
                return super().backup(destination, **options)

        def select_source(path, *args, **kwargs):
            if isinstance(path, str) and path == original_path.as_uri() + "?mode=ro":
                kwargs["factory"] = GrowingSource
            return connect(path, *args, **kwargs)

        with patch("dreaming_slp.checkpoints._MAX", limit), patch(
                "dreaming_slp.checkpoints.sqlite3.connect", side_effect=select_source):
            with self.assertRaisesRegex(Rejected, "^CHECKPOINT_TOO_LARGE$"):
                self.checkpoints.capture(self.actor, "grew")
        failed = self.root / "backups" / "grew"
        self.assertFalse((failed / "manifest.json").exists())
        self.assertLessEqual((failed / "state.sqlite").stat().st_size, limit)
        with closing(connect(original_path)) as writer:
            self.assertEqual(writer.execute("SELECT length(body) FROM synthetic_payload").fetchone(), (1048576,))

    def test_restore_applies_independent_deletion_before_exposing_db(self):
        row = self.memory.ingest(self.actor,scope="bot/B",source_id="seed",content="synthetic note",subject="note",kind="semantic")
        self.checkpoints.capture(self.actor,"old")
        self.memory.delete(self.actor,record_id=row["record_id"],scope="bot/B")
        dest = self.root/"restore.sqlite"
        result = self.checkpoints.restore(self.actor,"old",destination=dest)
        self.assertTrue(result["sourceUnchanged"])
        self.assertEqual(Memory(Store(dest)).search(self.actor,query="synthetic",scopes=["bot/B"])["count"],0)
        with self.assertRaisesRegex(Rejected,"RESTORE_DESTINATION_NOT_FRESH"):
            self.checkpoints.restore(self.actor,"old",destination=dest)

    def test_restore_cannot_reactivate_remote_pair_input_or_claim(self):
        remote = Remote(self.store)
        host = Principal("host",frozenset("remote."+right+"@host/H" for right in
                         ("admin","publish","dispatch","input-admin")))
        mobile = Principal("device",frozenset({"remote.connect@host/H"}))
        rights = {"session.view","session.stop","screen.view","screen.input"}
        identity = "c"*64
        target = Target("R","P","launch",1,"thread")
        remote.register_host(host,"H",identity)
        remote.configure_route(host,"H","direct",transport="lan",priority=1,healthy=True)
        remote.pair(host,"H",mobile.subject,rights)
        remote.publish(host,"H",target,cursor=1)
        conn = remote.attach(mobile,"H","direct",target,authenticated_host=identity,cursor=0)["connection"]
        remote.observe_focus(host,"H","editor")
        lease = remote.grant_input(host,mobile,"H",conn,surface="editor",now=10,ttl_ms=1000)
        remote.request_stop(mobile,"H",conn,"sent")
        sent = remote.claim_stop(host,"H","sent")
        remote.request_stop(mobile,"H",conn,"queued")
        self.checkpoints.capture(self.actor,"remote-copy")
        remote.revoke(host,"H",mobile.subject)
        dest = self.root/"remote-restored.sqlite"
        result = self.checkpoints.restore(self.actor,"remote-copy",destination=dest)
        self.assertEqual((result["remotePairsNeedingAuthorization"],result["remoteStopsNeedingReview"]),(1,1))
        restored = Remote(Store(dest))
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            restored.attach(mobile,"H","direct",target,authenticated_host=identity,cursor=0)
        with self.assertRaisesRegex(Rejected,"^RECEIPT_MISMATCH$"):
            restored.complete_stop(host,"H","sent",sent["claim"],target,confirmed=True)
        self.assertIsNone(restored.claim_stop(host,"H","sent"))
        self.assertIsNone(restored.claim_stop(host,"H","queued"))
        self.assertEqual(restored.pair(host,"H",mobile.subject,rights),3)
        with self.assertRaisesRegex(Rejected,"^ROUTE_OFFLINE$"):
            restored.attach(mobile,"H","direct",target,authenticated_host=identity,cursor=0)
        restored.configure_route(host,"H","direct",transport="lan",priority=1,healthy=True)
        with self.assertRaisesRegex(Rejected,"^STALE_TARGET$"):
            restored.attach(mobile,"H","direct",target,authenticated_host=identity,cursor=0)
        restored.publish(host,"H",target,cursor=2)
        new = restored.attach(mobile,"H","direct",target,authenticated_host=identity,cursor=0)["connection"]
        self.assertIsNone(restored.view_screen(mobile,"H",new)["surface"])
        with self.assertRaisesRegex(Rejected,"^CONNECTION_STALE$"):
            restored.input_permit(mobile,"H",conn,lease,surface="editor",now=11,step=1)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            remote.attach(mobile,"H","direct",target,authenticated_host=identity,cursor=0)
        # The copied receipt could not act on or modify the original store.
        self.assertEqual(remote.complete_stop(host,"H","sent",sent["claim"],target,confirmed=False),"uncertain")

    def test_restore_refuses_orphaned_sqlite_sidecars_without_overwriting(self):
        self.checkpoints.capture(self.actor, "old")
        original = self.store.path.read_bytes()
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                dest = self.root / ("restore " + suffix[1:] + " tiếng Việt.sqlite")
                sidecar = dest.with_name(dest.name + suffix)
                sidecar.write_bytes(b"unrelated fixture bytes")
                with self.assertRaisesRegex(Rejected, "^RESTORE_DESTINATION_NOT_FRESH$"):
                    self.checkpoints.restore(self.actor, "old", destination=dest)
                self.assertFalse(dest.exists())
                self.assertEqual(sidecar.read_bytes(), b"unrelated fixture bytes")
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_restore_rechecks_sidecars_at_publication(self):
        self.checkpoints.capture(self.actor, "old")
        dest = self.root / "fresh.sqlite"
        sidecar = self.root / "fresh.sqlite-wal"
        apply = Memory.apply_recovery_authority

        def stage_and_observe_neighbor(memory, actor, active):
            apply(memory, actor, active)
            sidecar.write_bytes(b"arrived during staging")

        with patch.object(Memory, "apply_recovery_authority", stage_and_observe_neighbor):
            with self.assertRaisesRegex(Rejected, "^RESTORE_DESTINATION_NOT_FRESH$"):
                self.checkpoints.restore(self.actor, "old", destination=dest)
        self.assertFalse(dest.exists())
        self.assertEqual(sidecar.read_bytes(), b"arrived during staging")
        self.assertEqual(list(self.root.glob(".dreaming-restore-*")), [])

    def test_unsupported_publication_fails_before_reading_snapshot_bytes(self):
        from errno import ENOTSUP

        self.checkpoints.capture(self.actor, "old")
        parent = self.root / "Đích Windows fixture"
        parent.mkdir()
        destination = parent / "new.sqlite"
        real_open = Path.open

        def only_manifest(path, *args, **kwargs):
            if path.name == "state.sqlite":
                self.fail("must test the destination before copying the backup")
            return real_open(path, *args, **kwargs)

        def unavailable(source, target):
            self.assertTrue(Path(source).is_relative_to(parent))
            self.assertTrue(Path(target).is_relative_to(parent))
            raise OSError(ENOTSUP, "fixture simulated no hard links")

        with patch("dreaming_slp.checkpoints.os.link", unavailable), patch.object(Path, "open", only_manifest):
            with self.assertRaisesRegex(Rejected, "^ATOMIC_INSTALL_UNAVAILABLE$"):
                self.checkpoints.restore(self.actor, "old", destination=destination)
        self.assertEqual(list(parent.iterdir()), [])

    def test_restore_publishes_standalone_file_after_staged_wal_changes(self):
        self.checkpoints.capture(self.actor, "old")
        original = self.store.path.read_bytes()
        dest = self.root/"Phục hồi.sqlite"
        real_apply = Memory.apply_recovery_authority

        def finish_in_wal(memory, actor, active):
            real_apply(memory,actor,active)
            with closing(sqlite3.connect(memory.store.path)) as stage:
                self.assertEqual(stage.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
                stage.execute("CREATE TABLE local_seal_fixture(value TEXT)")
                stage.execute("INSERT INTO local_seal_fixture VALUES ('committed')")
                stage.commit()

        with patch.object(Memory,"apply_recovery_authority",finish_in_wal):
            self.assertEqual(self.checkpoints.restore(self.actor,"old",destination=dest)["status"],"restored")
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertEqual([p.name for p in self.root.glob("Phục hồi.sqlite*")],[dest.name])
        with closing(sqlite3.connect(dest)) as reopened:
            self.assertEqual(reopened.execute("PRAGMA journal_mode").fetchone()[0],"delete")
            self.assertEqual(reopened.execute("SELECT value FROM local_seal_fixture").fetchone()[0],"committed")

    def test_restore_does_not_publish_if_flushing_main_file_fails(self):
        self.checkpoints.capture(self.actor,"old")
        original = self.store.path.read_bytes()
        dest = self.root/"not-published.sqlite"
        with patch("dreaming_slp.checkpoints.os.fsync",side_effect=OSError("synthetic disk failure")):
            with self.assertRaisesRegex(Rejected,"^RESTORE_STORAGE_NOT_SEALED$"):
                self.checkpoints.restore(self.actor,"old",destination=dest)
        self.assertFalse(dest.exists())
        self.assertEqual(self.store.path.read_bytes(),original)
        self.assertEqual(list(self.root.glob(".dreaming-restore-*")),[])

    def test_bad_hash_does_not_install_a_database(self):
        self.checkpoints.capture(self.actor,"old")
        source = self.root/"backups"/"old"/"state.sqlite"
        with source.open("ab") as handle:
            handle.write(b"corrupt")
        dest = self.root/"restore.sqlite"
        with self.assertRaisesRegex(Rejected,"CHECKPOINT_CHECKSUM"):
            self.checkpoints.restore(self.actor,"old",destination=dest)
        self.assertFalse(dest.exists())

    def test_restore_keeps_current_source_revocation_without_mutating_original(self):
        item = self.memory.ingest(self.actor,scope="bot/B",source_id="seed",content="protected report",
                                  subject="note",kind="semantic")
        self.checkpoints.capture(self.actor,"old")
        self.memory.source(self.actor,source_id="seed",scope="bot/B",reference="revoked source",
                           digest=sha256(b"source").hexdigest(),enabled=False)
        original = self.store.path.read_bytes()
        dest = self.root/"new.sqlite"
        self.checkpoints.restore(self.actor,"old",destination=dest)
        recovered = Memory(Store(dest))
        self.assertEqual(recovered.search(self.actor,scopes=["bot/B"],query="protected")["count"],0)
        with self.assertRaisesRegex(Rejected,"NOT_FOUND"):
            recovered.fetch(self.actor,record_id=item["record_id"],scopes=["bot/B"])
        with recovered.store.transaction() as db:
            self.assertEqual(tuple(db.execute("SELECT revision,enabled FROM memory_sources").fetchone()),(2,0))
        self.assertEqual(self.store.path.read_bytes(),original)

    def test_restore_stays_private_when_current_source_is_unknown(self):
        self.memory.ingest(self.actor,scope="bot/B",source_id="seed",content="historical report",
                           subject="note",kind="semantic")
        self.checkpoints.capture(self.actor,"old")
        fresh = Store(self.root/"independent.sqlite")
        before = fresh.path.read_bytes()
        snapshot = Checkpoints(fresh,self.root/"backups")
        dest = self.root/"new.sqlite"
        snapshot.restore(self.actor,"old",destination=dest)
        recovered = Memory(Store(dest))
        self.assertEqual(recovered.search(self.actor,scopes=["bot/B"],query="historical")["count"],0)
        self.assertEqual(fresh.path.read_bytes(),before)

    def test_restore_refuses_source_scope_conflict(self):
        self.checkpoints.capture(self.actor,"old")
        with self.store.transaction() as db:
            db.execute("UPDATE memory_sources SET scope='bot/other' WHERE source_id='seed'")
        dest = self.root/"new.sqlite"
        with self.assertRaisesRegex(Rejected,"MEMORY_RECOVERY_AUTHORITY_CONFLICT"):
            self.checkpoints.restore(self.actor,"old",destination=dest)
        self.assertFalse(dest.exists())

    def test_restore_does_not_reactivate_skill_revoked_after_capture(self):
        from dreaming_slp.skills import SkillRegistry, package_digest

        catalog = SkillRegistry(self.store)
        curator = Principal("catalog", frozenset({"skill.register@skills/project",
                                                  "skill.revoke@skills/project",
                                                  "skill.register@skills/other"}))
        files = {"SKILL.md": b"synthetic instructions"}
        manifest = {"id":"guide","version":"1.0.0","source":"synthetic","entry":"SKILL.md",
                    "resources":["SKILL.md"],"runtimes":["codex"],"dependencies":{},
                    "requires":[],"trust":"reviewed-source","license":"MIT"}
        digest = package_digest(manifest, files)
        catalog.register(curator, "project", manifest, files, expected_digest=digest)
        catalog.register(curator, "other", manifest, files, expected_digest=digest)
        self.checkpoints.capture(self.actor, "old")
        catalog.revoke(curator, "project", "guide", digest, reason="synthetic recall")
        original = self.store.path.read_bytes()
        dest = self.root/"restored.sqlite"
        self.checkpoints.restore(self.actor, "old", destination=dest)
        recovered = Store(dest)
        with recovered.transaction() as db:
            restored = dict(db.execute("SELECT scope,revoked FROM skill_versions WHERE digest=?", (digest,)))
            self.assertEqual(restored, {"project": 1, "other": 0})
        self.assertEqual(self.store.path.read_bytes(), original)

        # A snapshot cannot supply its own authorization on an unrelated local Store.
        unknown_store = Store(self.root/"independent.sqlite")
        unknown_dest = self.root/"restored-independent.sqlite"
        Checkpoints(unknown_store, self.root/"backups").restore(self.actor, "old", destination=unknown_dest)
        with Store(unknown_dest).transaction() as db:
            restored = dict(db.execute("SELECT scope,revoked FROM skill_versions WHERE digest=?", (digest,)))
            self.assertEqual(restored, {"project": 1, "other": 1})

    def test_checkpoint_verifies_skill_bytes_even_with_valid_outer_database_checksum(self):
        from dreaming_slp.skills import SkillRegistry, package_digest

        catalog = SkillRegistry(self.store)
        curator = Principal("catalog", frozenset({"skill.register@skills/project", "skill.revoke@skills/project"}))
        files = {"SKILL.md": b"original synthetic instructions"}
        manifest = {"id": "guide", "version": "1.0.0", "source": "synthetic", "entry": "SKILL.md",
                    "resources": ["SKILL.md"], "runtimes": ["codex"], "dependencies": {},
                    "requires": [], "trust": "reviewed-source", "license": "MIT"}
        digest = package_digest(manifest, files)
        catalog.register(curator, "project", manifest, files, expected_digest=digest)
        original = self.store.path.read_bytes()
        self.checkpoints.capture(self.actor, "clean")
        dest = self.root / "clean-restored.sqlite"
        result = self.checkpoints.restore(self.actor, "clean", destination=dest)
        self.assertEqual((result["artifactsVerified"], result["skillPackagesVerified"]), (0, 1))
        with closing(sqlite3.connect(dest)) as db:
            self.assertEqual(db.execute("SELECT content FROM skill_files WHERE digest=?", (digest,)).fetchone(),
                             (files["SKILL.md"],))

        for name, sql in (("changed", "UPDATE skill_files SET content=zeroblob(length(content)) WHERE digest=?"),
                          ("missing", "DELETE FROM skill_files WHERE digest=?")):
            with self.subTest(name=name):
                self.checkpoints.capture(self.actor, name)
                snapshot = self.root / "backups" / name / "state.sqlite"
                with closing(sqlite3.connect(snapshot)) as copy, copy:
                    copy.execute(sql, (digest,))
                raw = snapshot.read_bytes()
                marker = snapshot.with_name("manifest.json")
                metadata = json.loads(marker.read_bytes())
                metadata.update(sha256=sha256(raw).hexdigest(), size=len(raw))
                marker.write_text(json.dumps(metadata), encoding="utf-8")
                refused = self.root / (name + "-restored.sqlite")
                for verb in (self.checkpoints.rehearse, self.checkpoints.restore):
                    with self.assertRaisesRegex(Rejected, "^CHECKPOINT_SKILL_INTEGRITY$"):
                        verb(self.actor, name, destination=refused)
                    self.assertFalse(refused.exists())
        self.assertEqual(self.store.path.read_bytes(), original)
        catalog.revoke(curator, "project", "guide", digest, reason="synthetic recall")
        self.checkpoints.capture(self.actor, "revoked")
        dest = self.root / "revoked-restored.sqlite"
        self.assertEqual(self.checkpoints.restore(self.actor, "revoked", destination=dest)["skillPackagesVerified"], 1)
        with closing(sqlite3.connect(dest)) as db:
            self.assertEqual(db.execute("SELECT revoked FROM skill_versions WHERE digest=?", (digest,)).fetchone(), (1,))

        with self.store.transaction() as db:
            db.execute("DELETE FROM skill_files WHERE digest=?", (digest,))
        with self.assertRaisesRegex(Rejected, "^CHECKPOINT_SKILL_INTEGRITY$"):
            self.checkpoints.capture(self.actor, "incomplete-source")
        self.assertFalse((self.root / "backups" / "incomplete-source" / "manifest.json").exists())

    def test_checkpoint_rejects_missing_or_mismatched_skill_references(self):
        from dreaming_slp.skills import SkillRegistry, package_digest

        catalog = SkillRegistry(self.store)
        author = Principal("author", frozenset({"skill.register@skills/project", "skill.propose@skills/project"}))
        reviewer = Principal("reviewer", frozenset({"skill.review@skills/project"}))
        operator = Principal("operator", frozenset({"skill.promote@skills/project", "skill.revoke@skills/project"}))
        runner = Principal("runner", frozenset({"skill.pin@skills/project", "skill.use@run/r1"}))
        files = {"SKILL.md": b"synthetic instructions"}
        manifest = {"id": "guide", "version": "1.0.0", "source": "synthetic", "entry": "SKILL.md",
                    "resources": ["SKILL.md"], "runtimes": ["codex"], "dependencies": {},
                    "requires": [], "trust": "reviewed-source", "license": "MIT"}

        def register(**fields):
            candidate = dict(manifest, **fields)
            return catalog.register(author, "project", candidate, files, expected_digest=package_digest(candidate, files))

        parent = register()
        suite = "a" * 64
        first = catalog.propose(author, "project", "guide", parent, suite_digest=suite, objective="baseline")
        catalog.review(reviewer, "project", first, suite_digest=suite, result_digest="b" * 64,
                       candidate_digest=parent, baseline_digest=None, passed=True)
        catalog.promote(operator, "project", first)
        catalog.pin(runner, "project", "r1", "guide", runtime="codex")
        candidate = register(version="2.0.0")
        proposal = catalog.propose(author, "project", "guide", candidate, suite_digest=suite, objective="upgrade")
        register(id="dependent", dependencies={"guide": candidate})
        other = register(id="other")
        isolated_dependency = register(id="leaf")
        register(id="root-skill", dependencies={"leaf": isolated_dependency})
        catalog.revoke(operator, "project", "guide", parent, reason="retain recalled history")
        original = self.store.path.read_bytes()
        self.checkpoints.capture(self.actor, "valid")
        restored = self.root / "valid.sqlite"
        self.assertEqual(self.checkpoints.restore(self.actor, "valid", destination=restored)["skillPackagesVerified"], 6)
        with closing(sqlite3.connect(restored)) as db:
            self.assertEqual(db.execute("SELECT digest,parent FROM skill_proposals WHERE id=?", (proposal,)).fetchone(),
                             (candidate, parent))
            self.assertEqual(db.execute("SELECT digest FROM skill_pins").fetchone(), (parent,))

        mutations = {
            "deleted-version": (("DELETE FROM skill_files WHERE digest=?", (candidate,)),
                                ("DELETE FROM skill_versions WHERE digest=?", (candidate,))),
            "wrong-active": (("UPDATE skill_active SET digest=?", (other,)),),
            "wrong-pin": (("UPDATE skill_pins SET digest=?", (other,)),),
            "wrong-candidate": (("UPDATE skill_proposals SET digest=? WHERE id=?", (other, proposal)),),
            "wrong-parent": (("UPDATE skill_proposals SET parent=? WHERE id=?", (other, proposal)),),
            "missing-index": (("DROP TABLE skill_proposals", ()),),
            "missing-dependency": (("DELETE FROM skill_audit WHERE digest=?", (isolated_dependency,)),
                                   ("DELETE FROM skill_files WHERE digest=?", (isolated_dependency,)),
                                   ("DELETE FROM skill_versions WHERE digest=?", (isolated_dependency,))),
        }
        for name, statements in mutations.items():
            with self.subTest(name=name):
                self.checkpoints.capture(self.actor, name)
                snapshot = self.root / "backups" / name / "state.sqlite"
                with closing(sqlite3.connect(snapshot)) as copy, copy:
                    for sql, args in statements:
                        copy.execute(sql, args)
                raw = snapshot.read_bytes()
                marker = snapshot.with_name("manifest.json")
                metadata = json.loads(marker.read_bytes())
                metadata.update(sha256=sha256(raw).hexdigest(), size=len(raw))
                marker.write_text(json.dumps(metadata), encoding="utf-8")
                refused = self.root / (name + ".sqlite")
                for verb in (self.checkpoints.rehearse, self.checkpoints.restore):
                    with self.assertRaisesRegex(Rejected, "^CHECKPOINT_SKILL_INTEGRITY$"):
                        verb(self.actor, name, destination=refused)
                    self.assertFalse(refused.exists())
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_restore_pauses_schedules_and_fences_copied_claims(self):
        from dreaming_slp.automation import Automation, Daily

        owner = Principal("owner", frozenset({"manage@trigger/once-daily", "wake@bot/B"}))
        worker = Principal("worker", frozenset({"wake@bot/B"} | {
            f"{verb}@trigger/once-daily" for verb in ("read","collect","claim","dispatch")
        }))
        automation = Automation(self.store)
        start = 2_000_000_000
        first, second, third, fourth = [
            tick.instant for tick in automation.save_schedule(owner, "once-daily", "B", Daily("UTC", 12, 0), now=start)
        ][:4]
        automation.collect_due(worker, "once-daily", now=first)
        completed = automation.claim(worker, "once-daily", now=first)
        receipt = automation.wake(worker, completed, now=first, create_run=lambda db, wake: "finished")
        automation.collect_due(worker, "once-daily", now=second)
        copied_claim = automation.claim(worker, "once-daily", now=second)
        self.checkpoints.capture(self.actor, "old")
        automation.collect_due(worker, "once-daily", now=third)
        live_pause = automation.set_enabled(owner, "once-daily", False, now=third)
        original = self.store.path.read_bytes()

        dest = self.root/"restored.sqlite"
        with patch("dreaming_slp.checkpoints.time.time", return_value=second):
            result = self.checkpoints.restore(self.actor, "old", destination=dest)
        recovered = Automation(Store(dest))
        status = recovered.trigger_status(worker, "once-daily")
        self.assertFalse(status["enabled"])
        self.assertEqual(result["schedulesPaused"], 1)
        self.assertGreater(status["generation"], live_pause["generation"])
        self.assertEqual(status["cursor"], third)
        with self.assertRaisesRegex(Rejected, "^STALE_GENERATION$"):
            recovered.set_enabled(owner, "once-daily", True, now=second, expected_generation=live_pause["generation"])
        self.assertIsNone(recovered.claim(worker, "once-daily", now=second))
        self.assertEqual(recovered.occurrence(worker, "once-daily", copied_claim.event_key)["suppressReason"],
                         "restore-fenced")
        self.assertEqual(recovered.occurrence(worker, "once-daily", completed.event_key), receipt)
        with self.assertRaisesRegex(Rejected, "^STALE_CLAIM$"):
            recovered.wake(worker, copied_claim, now=second, create_run=lambda *args: self.fail("replayed wake"))
        recovered.set_enabled(owner, "once-daily", True, now=second, expected_generation=status["generation"])
        self.assertIsNone(recovered.claim(worker, "once-daily", now=second))
        self.assertEqual(recovered.collect_due(worker, "once-daily", now=third)["occurrences"], [])
        self.assertEqual(len(recovered.collect_due(worker, "once-daily", now=fourth)["occurrences"]), 1)
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_restore_fences_mcp_grants_and_does_not_replay_copied_calls(self):
        from dreaming_slp.mcp import Tool, ToolFabric

        from dreaming_slp.kernel import Kernel

        scope = "run/local"
        creator = Principal("owner",frozenset({"CreateRun@"+scope}))
        Kernel(self.store).command(creator,"local","CreateRun",{
            "version":0,"generation":1,"key":"create",
            "payload":{"lead":"lead","supervisor":"supervisor","objective":"Local MCP restore fixture"},
        })
        admin = Principal("admin", frozenset({"mcp.manage@" + scope}))
        peer = Principal("peer", frozenset({"mcp.discover@" + scope, "mcp.invoke@" + scope}))
        worker = Principal("worker", frozenset({"mcp.worker@" + scope}))
        fabric = ToolFabric(self.store)
        read, write = fabric.register(admin, scope, "fixture", [
            Tool("read", "Read fixture", {"type":"object"}, "read"),
            Tool("write", "Write fixture", {"type":"object"}, "write"),
        ], version="1")
        for ref in (read, write):
            fabric.grant(admin, scope, peer.subject, ref, invoke=True)
        complete = fabric.enqueue(peer, scope, read, "completed-read", {})["callId"]
        _, completed_claim = fabric.claim(peer, scope, complete, {})
        fabric.finish(worker, scope, complete, completed_claim, outcome="completed", result="private fixture")
        pending = fabric.enqueue(peer, scope, read, "queued-read", {})["callId"]
        reading = fabric.enqueue(peer, scope, read, "started-read", {})["callId"]
        fabric.claim(peer, scope, reading, {})
        with self.assertRaisesRegex(Rejected, "^INVALID_TRANSITION$"):
            fabric.reconciliation_store(worker, scope, reading)
        writing = fabric.enqueue(peer, scope, write, "started-write", {})["callId"]
        _, stale_claim = fabric.claim(peer, scope, writing, {})
        old_instance = fabric.reconciliation_store(worker, scope, writing)
        self.checkpoints.capture(self.actor, "old")
        fabric.revoke(admin, scope, peer.subject, read.server, read.name)
        original = self.store.path.read_bytes()

        dest = self.root/"restored.sqlite"
        self.checkpoints.restore(self.actor, "old", destination=dest)
        recovered = ToolFabric(Store(dest))
        self.assertEqual(recovered.discover(peer, scope), [])
        self.assertEqual(recovered.claim(peer, scope, pending, {})[0]["status"], "denied")
        self.assertEqual(recovered.status(peer, scope, reading)["status"], "unavailable")
        self.assertEqual(recovered.status(peer, scope, writing)["status"], "uncertain")
        self.assertEqual(recovered.status(peer, scope, complete)["status"], "completed")
        with self.assertRaisesRegex(Rejected, "^STALE_CLAIM$"):
            recovered.finish(worker, scope, writing, stale_claim, outcome="completed")
        with self.assertRaisesRegex(Rejected, "^STORE_INSTANCE_CHANGED$"):
            recovered.reconcile(worker, scope, writing, applied=True, effect_receipt="late-fixture",
                                expected_instance=old_instance)
        self.assertEqual(recovered.status(peer, scope, writing)["status"], "uncertain")
        revised_instance = recovered.reconciliation_store(worker, scope, writing)
        self.assertNotEqual(revised_instance, old_instance)
        fresh = recovered.reconcile(worker, scope, writing, applied=True, effect_receipt="fresh-readback",
                                    expected_instance=revised_instance)
        self.assertEqual((fresh["status"],fresh["effectReceipt"]),("reconciled_applied","fresh-readback"))
        recovered.set_enabled(admin, scope, "fixture", True)
        self.assertEqual(recovered.discover(peer, scope), [])
        recovered.grant(admin, scope, peer.subject, read, invoke=True)
        with self.assertRaisesRegex(Rejected, "^STALE_POLICY$"):
            recovered.result(peer, scope, complete)
        self.assertIsNone(recovered.claim(peer, scope, pending, {})[1])
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_restore_does_not_dispatch_copied_native_intents_or_attest_unsent(self):
        from dreaming_slp.dispatch import Dispatcher
        from dreaming_slp.effects import Effects
        from dreaming_slp.kernel import Kernel

        kernel = Kernel(self.store)
        host = Principal("worker", frozenset({"dispatch@run/fixture", "ConfirmNativeBinding@run/fixture"}))

        def command(subject, operation, version, **payload):
            actor = Principal(subject, frozenset({operation + "@run/fixture"}))
            return kernel.command(actor, "fixture", operation, {
                "version":version, "generation":1, "key":str(version), "payload":payload
            })

        command("human", "CreateRun", 0, lead="lead", supervisor="super", objective="fixture")
        for name, version in (("first", 1), ("second", 3)):
            command("lead", "AddTask", version, taskId=name, criteria=["fixture"],
                    contract={"goal":"run","scope":"local","output":"receipt"})
            command("lead", "Assign", version+1, taskId=name, peer="peer-"+name, reviewer="review", worktree="box-"+name)
        effects = Effects(self.store)
        first = effects.claim(host, "run/fixture")
        self.checkpoints.capture(self.actor, "old")
        # In the live database both launches were handed to a worker, but the snapshot only
        # knows about one. The copy cannot prove the second was never sent.
        second = effects.claim(host, "run/fixture")
        effects.confirm(host, second, "applied")
        original = self.store.path.read_bytes()

        dest = self.root/"restored.sqlite"
        receipt = self.checkpoints.restore(self.actor, "old", destination=dest)
        clone = Store(dest)
        sent = []
        self.assertEqual(Dispatcher(clone).launch_once(host, "fixture", sent.append)["status"], "idle")
        self.assertEqual(sent, [])
        self.assertEqual(receipt["effectsNeedingReview"], 2)
        with self.assertRaisesRegex(Rejected, "^STALE_CLAIM$"):
            Effects(clone).confirm(host, first, "applied")
        with clone.transaction() as db:
            self.assertEqual(dict(db.execute("SELECT id,state FROM effects")), {
                first.effect_id:"uncertain", second.effect_id:"uncertain"
            })
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_restore_cannot_observe_or_stop_copied_native_targets(self):
        from dreaming_slp.kernel import Kernel
        from dreaming_slp.native_registry import NativeRegistry, NativeTarget

        run = "fixture"
        kernel = Kernel(self.store)
        host = Principal("worker", frozenset({"native.host@host/local"} |
            {verb + "@run/" + run for verb in ("native.bind", "native.resolve", "native.stop")}))
        registry = NativeRegistry(self.store)

        def send(kernel, subject, action, seq, **payload):
            return kernel.command(Principal(subject, frozenset({action + "@run/" + run})),
                                  run, action, {"version":seq,"generation":1,"key":str(seq),"payload":payload})

        send(kernel, "user", "CreateRun", 0, lead="lead", supervisor="sup", objective="fixture")
        send(kernel, "lead", "AddTask", 1, taskId="T", criteria=["test"],
             contract={"goal":"do","scope":"local","output":"fixture"})
        send(kernel, "lead", "Assign", 2, taskId="T", peer="peer", reviewer="rev", worktree="box")
        send(kernel, "worker", "ConfirmNativeBinding", 3, taskId="T", peer="peer", worktree="box",
             provider="codex", thread="thread", attempt=1)
        target = NativeTarget(run,"T","peer","box","local","paseo","codex","agent","thread",1,1)
        registry.bind(host, target)
        self.checkpoints.capture(self.actor, "native")
        original = self.store.path.read_bytes()
        dest = self.root / "restored.sqlite"
        receipt = self.checkpoints.restore(self.actor, "native", destination=dest)
        clone = Store(dest)
        restored = NativeRegistry(clone)
        with self.assertRaisesRegex(Rejected, "^NOT_FOUND$"):
            restored.target(host, run, "T")
        self.assertEqual(receipt["nativeTargetsNeedingReview"], 1)
        with self.assertRaisesRegex(Rejected, "^NATIVE_BINDING_MISMATCH$"):
            restored.bind(host, target)
        send(Kernel(clone), "lead", "StopPeer", 4, taskId="T", peer="peer", attempt=1)
        with self.assertRaisesRegex(Rejected, "^STOP_TARGET_UNVERIFIED$"):
            restored.target_for_peer_stop(host, run, "T", 1)
        self.assertEqual(registry.target(host, run, "T"), target)
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_restore_fences_bot_epochs_links_and_spent_budget(self):
        from dreaming_slp.bots import Bots

        bots = Bots(self.store)
        owner = Principal("human", frozenset(f"bot.{verb}@bot/{bot}"
                            for verb in ("manage","wake","read") for bot in ("A","B")))
        for bot in ("A","B"):
            bots.create(owner, bot, "fixture", budget=3)
        link = bots.connect(owner,"A","B")
        first = bots.wake(owner,"A","original",epoch=1,now=1,expires=10)
        self.checkpoints.capture(self.actor, "old")
        bots.wake(owner,"A","after-backup",epoch=1,now=1,expires=10)
        paused = bots.set_enabled(owner,"A",False,expected_epoch=1)
        bots.disconnect(owner,"A","B",expected_incarnation=link)
        original = self.store.path.read_bytes()

        dest = self.root/"restored.sqlite"
        receipt = self.checkpoints.restore(self.actor, "old", destination=dest)
        recovered_store = Store(dest)
        recovered = Bots(recovered_store)
        self.assertEqual(receipt["botsPaused"],2)
        restored_a = recovered.history(owner,"A")
        restored_b = recovered.history(owner,"B")
        self.assertFalse(restored_a["enabled"])
        self.assertFalse(restored_b["enabled"])
        self.assertGreater(restored_a["epoch"], paused["epoch"])
        self.assertEqual(restored_a["consumed"],2)
        self.assertEqual([row["run"] for row in restored_a["runs"]], [first["runId"]])
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            recovered.set_enabled(owner,"A",True,expected_epoch=paused["epoch"])
        with self.assertRaisesRegex(Rejected,"^BOT_PAUSED$"):
            recovered.wake(owner,"A","new",epoch=restored_a["epoch"],now=1,expires=10)
        for bot, view in (("A",restored_a),("B",restored_b)):
            recovered.set_enabled(owner,bot,True,expected_epoch=view["epoch"])
        with self.assertRaisesRegex(Rejected,"^RECOVERY_EVENT_FENCED$"):
            recovered.wake(owner,"A","after-backup",epoch=restored_a["epoch"]+1,now=1,expires=10)
        self.assertEqual(recovered.history(owner,"A")["consumed"],2)
        parent = first["runId"]
        sender = Principal("A",frozenset({"bot.send@bot/A","bot.wake@bot/B","read@run/"+parent}))
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            recovered.wake(sender,"B","blocked-link",epoch=restored_b["epoch"]+1,now=1,expires=10,
                           sender="A",sender_epoch=restored_a["epoch"]+1,link_incarnation=link,parent_run=parent,payload_ref="synthetic")
        self.assertEqual(self.store.path.read_bytes(),original)

    def test_replayed_webhook_after_restore_is_terminal_without_run_or_extra_budget(self):
        import hashlib
        import hmac
        import json
        from dreaming_slp.runtime import LocalRuntime

        secret = b"synthetic" * 4
        resolve = lambda ref: secret if ref == "fixture-key" else None
        live = LocalRuntime(self.store.path, resolve_webhook_secret=resolve)
        owner = Principal("owner", frozenset({"bot.manage@bot/B","manage@trigger/hook","wake@bot/B"}))
        worker = Principal("worker", frozenset({"wake@bot/B","bot.wake@bot/B"} | {
            verb+"@trigger/hook" for verb in ("ingress","claim","dispatch","read")
        }))
        live.bots.create(owner,"B","fixture",budget=3)
        now = 2_000_000_000
        live.automation.save_webhook(owner,"hook","B","fixture","fixture-key",now=now)
        self.checkpoints.capture(self.actor,"old-hook")

        def event(runtime, key, instant):
            body = json.dumps({"id":key,"type":"fixture","version":1}).encode()
            message = f"dreaming-slp-webhook-v1\nhook\n{instant}\n".encode() + body
            signature = "v1=" + hmac.new(secret,message,hashlib.sha256).hexdigest()
            return runtime.automation.receive_webhook(worker,"hook",body,signed_at=instant,signature=signature,now=instant)

        event(live,"old",now+1)
        claimed = live.automation.claim(worker,"hook",now=now+1)
        self.assertEqual(live.deliver_wake(worker,claimed,now=now+1)["status"],"woken")
        original = self.store.path.read_bytes()

        dest = self.root/"hook-restored.sqlite"
        with patch("dreaming_slp.checkpoints.time.time",return_value=now+2):
            report = self.checkpoints.restore(self.actor,"old-hook",destination=dest)
        restored = LocalRuntime(dest,resolve_webhook_secret=resolve)
        status = restored.automation.trigger_status(worker,"hook")
        self.assertFalse(status["enabled"])
        self.assertEqual(report["webhooksPaused"],1)
        with self.assertRaisesRegex(Rejected,"^TRIGGER_PAUSED$"):
            event(restored,"fresh",now+2)
        restored.automation.set_enabled(owner,"hook",True,now=now+2,expected_generation=status["generation"])
        with restored.store.transaction() as db:
            epoch = db.execute("SELECT epoch FROM bot_profiles WHERE id='B'").fetchone()[0]
        restored.bots.set_enabled(owner,"B",True,expected_epoch=epoch)

        def readback():
            with restored.store.transaction() as db:
                return (db.execute("SELECT COUNT(*) FROM aggregates WHERE stream LIKE 'run/%'").fetchone()[0],
                        db.execute("SELECT spent FROM bot_profiles WHERE id='B'").fetchone()[0])

        baseline = readback()
        self.assertEqual(baseline,(0,1))
        event(restored,"old",now+3)
        claim = restored.automation.claim(worker,"hook",now=now+3)
        receipt = restored.deliver_wake(worker,claim,now=now+3)
        self.assertEqual((receipt["status"],receipt["suppressReason"],receipt["runId"]),
                         ("suppressed","recovery_event_fenced",None))
        self.assertEqual(restored.automation.retry(worker,claim,now=now+4),receipt)
        self.assertIsNone(restored.automation.claim(worker,"hook",now=now+300))
        self.assertEqual(readback(),baseline)
        event(restored,"fresh",now+4)
        new_claim = restored.automation.claim(worker,"hook",now=now+4)
        self.assertEqual(restored.deliver_wake(worker,new_claim,now=now+4)["status"],"woken")
        self.assertEqual(readback(),(1,2))
        self.assertEqual(self.store.path.read_bytes(),original)

    def test_rehearsal_executes_live_authority_fences_without_publication_or_leftovers(self):
        original_id = self.memory.ingest(self.actor,scope="bot/B",source_id="seed",content="deleted note",
                                         subject="fixture",kind="semantic")["record_id"]
        self.checkpoints.capture(self.actor,"rehearsal")
        self.memory.delete(self.actor,record_id=original_id,scope="bot/B")
        original = self.store.path.read_bytes()
        parent = self.root/"empty"
        parent.mkdir()
        target = parent/"preview.sqlite"
        do_link = os.link
        def no_publish(source,dest,*args,**kwargs):
            self.assertNotEqual(Path(dest),target)
            return do_link(source,dest,*args,**kwargs)
        with patch("dreaming_slp.checkpoints.os.link",side_effect=no_publish):
            preview = self.checkpoints.rehearse(self.actor,"rehearsal",destination=target)
        self.assertEqual((preview["status"],preview["published"]),("rehearsed",False))
        self.assertEqual(list(parent.iterdir()),[])
        self.assertEqual(self.store.path.read_bytes(),original)
        actual = self.checkpoints.restore(self.actor,"rehearsal",destination=target)
        self.assertEqual({k:v for k,v in preview.items() if k not in {"status","published"}},
                         {k:v for k,v in actual.items() if k!="status"})
        self.assertEqual(Memory(Store(target)).search(self.actor,query="deleted",scopes=["bot/B"])["count"],0)

    def test_rehearsal_rejects_aliased_or_corrupted_snapshot_without_leaving_files(self):
        self.checkpoints.capture(self.actor,"candidate")
        checkpoint = self.root/"backups"/"candidate"
        source = checkpoint/"state.sqlite"
        original = source.read_bytes()
        parent = self.root/"empty"
        parent.mkdir()
        target = parent/"preview.sqlite"
        alias = self.root/"second-reference"
        try:
            os.link(source,alias)
        except OSError:
            self.skipTest("fixture filesystem does not support hard links")
        with self.assertRaisesRegex(Rejected,"CHECKPOINT_INCOMPLETE"):
            self.checkpoints.rehearse(self.actor,"candidate",destination=target)
        self.assertEqual(alias.read_bytes(),original)
        alias.unlink()
        source.write_bytes(original[:-1]+bytes([original[-1]^1]))
        with self.assertRaisesRegex(Rejected,"CHECKPOINT_CHECKSUM"):
            self.checkpoints.rehearse(self.actor,"candidate",destination=target)
        self.assertEqual(list(parent.iterdir()),[])

    def test_restore_keeps_contribution_data_but_not_activation_or_pending_candidate(self):
        from dreaming_slp.plugins import Plugins

        manager = Principal("fixture-owner", frozenset(f"plugin.{verb}@plugin/fixture"
                            for verb in ("manage", "attest", "read", "invoke")))
        runtime = Plugins(self.store)
        manifest = {"id":"fixture","version":"1.0.0","api":1,"depends":[],
                    "owns":["fixture"],"grants":["fixture.read"],"commands":[],"schema":1}
        digest, candidate = "a" * 64, "b" * 64
        runtime.prepare(manager,manifest,digest)
        runtime.activate(manager,"fixture",digest,epoch=0,proven_digest=digest,granted=["fixture.read"])
        runtime.authorize(manager,"fixture","fixture.read",epoch=1,mutates=True)
        runtime.prepare(manager,{**manifest,"version":"2.0.0","schema":2},candidate)
        self.checkpoints.capture(self.actor,"plugin-active")
        runtime.disable(manager,"fixture",epoch=1)
        # The live registry advanced beyond the captured binding before restore.
        runtime.disable(manager,"fixture",epoch=2)
        original = self.store.path.read_bytes()
        dest = self.root / "bản phục hồi.sqlite"
        rehearsal = self.checkpoints.rehearse(self.actor,"plugin-active",destination=dest)
        self.assertFalse(dest.exists())
        report = self.checkpoints.restore(self.actor,"plugin-active",destination=dest)
        self.assertEqual(rehearsal.get("contributionsNeedingReview"),1)
        self.assertEqual(report.get("contributionsNeedingReview"),1)
        self.assertEqual(self.store.path.read_bytes(),original)

        recovered_store = Store(dest)
        recovered = Plugins(recovered_store)
        self.assertEqual(recovered.status(manager,"fixture"),
                         {"epoch":4,"registered":True,"active":None,"candidate":None})
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            recovered.authorize(manager,"fixture","fixture.read",epoch=1)
        with self.assertRaisesRegex(Rejected,"^STALE_GENERATION$"):
            recovered.authorize(manager,"fixture","fixture.read",epoch=3)
        with self.assertRaisesRegex(Rejected,"^GRANT_REQUIRED$"):
            recovered.authorize(manager,"fixture","fixture.read",epoch=4)
        with recovered_store.read_snapshot() as db:
            self.assertEqual({row[0] for row in db.execute("SELECT digest FROM plugin_artifact")},{digest,candidate})
            self.assertEqual(tuple(db.execute("SELECT previous,dirty FROM plugin_routes").fetchone()),(digest,1))
        recovered.prepare(manager,manifest,digest)
        recovered.activate(manager,"fixture",digest,epoch=4,proven_digest=digest,granted=["fixture.read"])
        self.assertEqual(recovered.authorize(manager,"fixture","fixture.read",epoch=5),digest)
        self.assertIsNone(runtime.status(manager,"fixture")["active"])
