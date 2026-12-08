import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from dreaming_slp.bots import Bots
from dreaming_slp.store import Principal, Store
from scripts.stage_orca import stage


class BotHandoffCliTests(unittest.TestCase):
    def test_local_handoff_is_explicit_scoped_and_durable(self):
        with tempfile.TemporaryDirectory(prefix="Bàn giao Bot ") as tmp:
            root = Path(tmp).resolve()
            data, plugin = root/"Dữ liệu Bot", root/"Gói Orca"
            data.mkdir()
            stage(plugin,data,Path(sys.executable))
            store = Store(data/"dreaming-slp.sqlite")
            bots = Bots(store)
            owner = Principal("human", frozenset({"bot.manage@bot/A","bot.manage@bot/B","bot.read@bot/B",
                                                   "bot.wake@bot/A"}))
            for bot in ("A","B"):
                bots.create(owner,bot,"fixture",budget=2)
            foreign = Principal("other", frozenset({"bot.manage@bot/C"}))
            bots.create(foreign,"C","fixture")
            now = int(time.time())
            parent = bots.wake(owner,"A","local",epoch=1,now=now,expires=now+300)["runId"]

            def invoke(action, *args, recipient="B"):
                cmd = [sys.executable,"-B","-E","-s","-m","dreaming_slp.bot_handoff","--data",str(data),
                       "--sender","A","--recipient",recipient,action,*args]
                proc = subprocess.run(cmd,cwd=plugin/"runtime",capture_output=True,timeout=15)
                self.assertIn(proc.returncode,(0,2),proc.stderr.decode("utf-8",errors="replace"))
                self.assertNotIn(b"private-ref",proc.stdout)
                return json.loads(proc.stdout)

            packet = ("--parent-run",parent,"--message-id","handoff","--payload-ref","private-ref",
                      "--sender-epoch","1","--epoch","1","--expires",str(now+300))
            self.assertEqual(invoke("send","--link-incarnation","0"*32,*packet)["error"],"SCOPE_DENIED")
            self.assertEqual(invoke("link",recipient="C")["error"],"SCOPE_DENIED")
            link=invoke("link")["result"]["linkIncarnation"]
            packet=("--link-incarnation",link,*packet)
            self.assertEqual(invoke("send",*packet[:-1],str(now-1))["error"],"EXPIRED_OR_INVALID")
            self.assertEqual(invoke("send",*packet[:-3],"2",*packet[-2:])["error"],"STALE_GENERATION")
            first = invoke("send",*packet)
            self.assertTrue(first["ok"])
            self.assertEqual(invoke("send",*packet),first)
            readback = Bots(Store(data/"dreaming-slp.sqlite")).history(owner,"B")
            self.assertEqual(readback["consumed"],1)
            self.assertEqual(readback["runs"][0]["wakeOrigin"],"handoff")
            self.assertTrue(invoke("unlink","--link-incarnation",link)["result"]["removed"])
            self.assertFalse(invoke("unlink","--link-incarnation",link)["result"]["removed"])
            self.assertEqual(invoke("send",*packet)["error"],"SCOPE_DENIED")
            new_link=invoke("link")["result"]["linkIncarnation"]
            self.assertNotEqual(new_link,link)
            self.assertEqual(invoke("unlink","--link-incarnation",link)["error"],"STALE_BOT_LINK")
            self.assertEqual(invoke("unlink","--link-incarnation",new_link,recipient="C")["error"],"SCOPE_DENIED")
            queued=tuple("queued" if arg=="handoff" else arg for arg in packet)
            self.assertEqual(invoke("send",*queued)["error"],"STALE_BOT_LINK")
            self.assertEqual(bots.history(owner,"B")["consumed"],1)
            fresh=tuple(new_link if arg==link else arg for arg in queued)
            self.assertTrue(invoke("send",*fresh)["ok"])
            self.assertEqual(bots.history(owner,"B")["consumed"],2)


    def test_handoff_never_initializes_or_migrates_an_unrelated_database(self):
        with tempfile.TemporaryDirectory(prefix="Bàn giao Bot ") as tmp:
            root = Path(tmp).resolve()
            data, plugin = root/"Dữ liệu Bot", root/"Gói Orca"
            data.mkdir()
            stage(plugin,data,Path(sys.executable))
            path = data/"dreaming-slp.sqlite"

            def link():
                proc = subprocess.run([sys.executable,"-B","-E","-s","-m","dreaming_slp.bot_handoff",
                    "--data",str(data),"--sender","A","--recipient","B","link"],
                    cwd=plugin/"runtime",capture_output=True,timeout=15)
                self.assertEqual((proc.returncode,proc.stderr),(2,b""))
                return json.loads(proc.stdout)

            self.assertEqual(link(),{"ok":False,"error":"BOT_STORE_UNAVAILABLE"})
            self.assertEqual(list(data.iterdir()),[])
            db = sqlite3.connect(path)
            try:
                db.execute("CREATE TABLE unrelated (payload TEXT)")
                db.execute("INSERT INTO unrelated VALUES ('fixture')")
                db.commit()
            finally:
                db.close()
            before = path.read_bytes()
            self.assertEqual(link(),{"ok":False,"error":"BOT_STORE_UNAVAILABLE"})
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(list(data.iterdir()),[path])

            # A current Kernel store without Bot tables is not auto-provisioned.
            Store(path)
            before = path.read_bytes()
            self.assertEqual(link(),{"ok":False,"error":"BOT_STORE_UNAVAILABLE"})
            self.assertEqual(path.read_bytes(),before)
