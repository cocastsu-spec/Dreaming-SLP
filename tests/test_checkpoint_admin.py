from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.store import Store
from scripts.stage_orca import stage


class CheckpointAdminTests(unittest.TestCase):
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
