from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dreaming_slp import checkpoint_admin

from dreaming_slp.bots import Bots
from dreaming_slp.store import Principal, Store
from scripts.stage_orca import stage


class CheckpointAdminTests(unittest.TestCase):
    def test_capture_cli_refuses_replaced_store_after_preflight(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data, backups = root / "source", root / "backups"
            data.mkdir()
            backups.mkdir()
            active = Store(data / "dreaming-slp.sqlite")
            replace = Principal("fixture", frozenset({"checkpoint.restore@system"}))
            source = checkpoint_admin._source

            def rotate_after_check(path):
                selected = source(path)
                active.rotate_restored_instance(replace)
                return selected

            output = StringIO()
            with patch.object(checkpoint_admin, "_source", side_effect=rotate_after_check), patch.object(
                    sys, "argv", ["checkpoint_admin", "--data", str(data), "--backups", str(backups),
                                  "capture", "stale"]), redirect_stdout(output):
                self.assertEqual(checkpoint_admin.main(), 2)
            self.assertEqual(json.loads(output.getvalue()), {"ok": False, "error": "STORE_INSTANCE_CHANGED"})
            self.assertFalse((backups / "stale" / "manifest.json").exists())

    def test_cli_preserves_legacy_without_identity_but_not_invalid_modern_source(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data, backups = root / "source", root / "backups"
            data.mkdir()
            backups.mkdir()
            active = Store(data / "dreaming-slp.sqlite")
            with active.transaction() as db:
                db.execute("DROP TABLE store_identity")

            def capture(name):
                output = StringIO()
                with patch.object(sys, "argv", ["checkpoint_admin", "--data", str(data), "--backups",
                                                str(backups), "capture", name]), redirect_stdout(output):
                    code = checkpoint_admin.main()
                return code, json.loads(output.getvalue())

            self.assertEqual(capture("invalid"), (2, {"ok": False, "error": "CHECKPOINT_SOURCE_UNSUPPORTED"}))
            self.assertFalse((backups / "invalid").exists())
            with active.transaction() as db:
                db.execute("PRAGMA user_version=1")
            code, result = capture("legacy")
            self.assertEqual((code, result["classification"]), (0, "LOCAL_DATABASE_ONLY"))
            self.assertTrue((backups / "legacy" / "manifest.json").is_file())
            with active.read_snapshot() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='store_identity'").fetchone())

    def test_staged_capture_and_rehearsal_use_committed_state_without_a_writer_lock(self):
        with TemporaryDirectory(prefix="Kiểm thử phục hồi ") as tmp:
            root = Path(tmp).resolve()
            data, backups, dest = (root/name for name in ("source","backups","destination"))
            for directory in (data,backups,dest):
                directory.mkdir()
            plugin = root/"Gói thử"
            stage(plugin,data,Path(sys.executable))
            source = Store(data/"dreaming-slp.sqlite")
            Bots(source).create(Principal("owner",frozenset({"bot.manage@bot/A"})),"A","fixture",budget=2)
            cmd = [sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.checkpoint_admin",
                   "--data",str(data),"--backups",str(backups)]

            def run(*args):
                result = subprocess.run(cmd+list(args),cwd=plugin/"runtime",
                                        capture_output=True,encoding="utf-8",timeout=8)
                self.assertEqual(result.stderr,"")
                self.assertNotIn(str(root),result.stdout)
                return result.returncode,json.loads(result.stdout)

            with source.transaction() as writer:
                writer.execute("UPDATE bot_profiles SET owner='other' WHERE id='A'")
                code, capture = run("capture","before")
                self.assertEqual((code,capture["classification"]),(0,"LOCAL_DATABASE_ONLY"))
                archive = Store(backups/"before"/"state.sqlite",initialize=False)
                with archive.read_snapshot() as db:
                    self.assertEqual(db.execute("SELECT owner FROM bot_profiles WHERE id='A'").fetchone()[0],"owner")
                code, preview = run("rehearse","before","--destination-data",str(dest))
                self.assertEqual((code,preview["result"]["published"],preview["result"]["botsPaused"]),
                                 (0,False,1))
                self.assertEqual(list(dest.iterdir()),[])
            self.assertEqual(run("rehearse","before","--destination-data",str(dest)),
                             (2,{"ok":False,"error":"BOT_RECOVERY_OWNER_CONFLICT"}))
            self.assertEqual(run("restore","before","--destination-data",str(dest)),
                             (2,{"ok":False,"error":"BOT_RECOVERY_OWNER_CONFLICT"}))
            self.assertEqual(list(dest.iterdir()),[])

    def test_staged_operator_capture_and_restore_isolated_database(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data, backups, dest = [root/name for name in ("Dữ liệu gốc","Bản sao riêng","Phục hồi thử")]
            for path in (data,backups,dest):
                path.mkdir()
            source = data/"dreaming-slp.sqlite"
            store = Store(source)
            with store.transaction() as db:
                instance = Store.instance(db)
            original = sha256(source.read_bytes()).hexdigest()
            plugin = root/"Gói Orca"
            stage(plugin,data,Path(sys.executable))
            cmd = [sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.checkpoint_admin",
                   "--data",str(data),"--backups",str(backups)]
            def run(*argv):
                completed = subprocess.run(cmd+list(argv),cwd=plugin/"runtime",
                                           capture_output=True,encoding="utf-8",timeout=15)
                self.assertEqual(completed.stderr,"")
                self.assertNotIn(str(root),completed.stdout)
                return completed.returncode,json.loads(completed.stdout)
            side = data/"dreaming-slp.sqlite-journal"
            side.mkdir()
            self.assertEqual(run("capture","unsafe"),(2,{"ok":False,"error":"CHECKPOINT_SOURCE_UNAVAILABLE"}))
            self.assertFalse((backups/"unsafe").exists())
            self.assertTrue(side.is_dir())
            side.rmdir()
            code, captured = run("capture","fixture")
            self.assertEqual(code,0)
            archived = backups/"fixture"/"state.sqlite"
            self.assertEqual(captured["result"]["sha256"],sha256(archived.read_bytes()).hexdigest())
            self.assertEqual(captured["classification"],"LOCAL_DATABASE_ONLY")
            self.assertNotIn("checkpoint",captured["result"])
            self.assertEqual(run("capture","fixture"),(2,{"ok":False,"error":"CHECKPOINT_EXISTS"}))
            sidecar = dest/"dreaming-slp.sqlite-wal"
            sidecar.write_bytes(b"keep untouched")
            self.assertEqual(run("restore","fixture","--destination-data",str(dest)),
                             (2,{"ok":False,"error":"RESTORE_DESTINATION_NOT_FRESH"}))
            self.assertEqual(sidecar.read_bytes(),b"keep untouched")
            sidecar.unlink()
            foreign = root/"neighbor sidecar"
            foreign.write_bytes(b"synthetic neighbor bytes")
            try:
                os.link(foreign,side)
            except OSError:
                pass  # Supported filesystems exercise this additional negative.
            else:
                self.assertEqual(run("restore","fixture","--destination-data",str(dest)),
                                 (2,{"ok":False,"error":"CHECKPOINT_SOURCE_UNAVAILABLE"}))
                self.assertEqual(foreign.read_bytes(),b"synthetic neighbor bytes")
                self.assertEqual(list(dest.iterdir()),[])
                side.unlink()
            code, preview = run("rehearse","fixture","--destination-data",str(dest))
            self.assertEqual((code,preview["result"]["status"],preview["result"]["published"],
                              preview["nativeResume"],preview["installedAcceptance"]),
                             (0,"rehearsed",False,"NOT_RUN","NOT_RUN"))
            self.assertEqual(list(dest.iterdir()),[])
            self.assertEqual(sha256(source.read_bytes()).hexdigest(),original)
            code, restored = run("restore","fixture","--destination-data",str(dest))
            self.assertEqual((code,restored["result"]["status"],restored["nativeResume"],restored["installedAcceptance"]),
                             (0,"restored","NOT_RUN","NOT_RUN"))
            with Store(dest/"dreaming-slp.sqlite",initialize=False).transaction() as db:
                self.assertNotEqual(Store.instance(db),instance)
            self.assertEqual(sha256(source.read_bytes()).hexdigest(),original)
            source.unlink()
            self.assertEqual(run("capture","missing"),(2,{"ok":False,"error":"CHECKPOINT_SOURCE_UNAVAILABLE"}))
            self.assertFalse(source.exists())
            self.assertFalse((backups/"missing").exists())
