import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from dreaming_slp.bots import Bots
from dreaming_slp.store import Principal, Store


class BotHandoffCliTests(unittest.TestCase):
    def test_local_handoff_is_explicit_scoped_and_durable(self):
        with tempfile.TemporaryDirectory(prefix="Bàn giao Bot ") as tmp:
            data = Path(tmp).resolve()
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
                cmd = [sys.executable,"-m","dreaming_slp.bot_handoff","--data",str(data),
                       "--sender","A","--recipient",recipient,action,*args]
                proc = subprocess.run(cmd,capture_output=True,timeout=15)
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
            self.assertTrue(invoke("unlink")["result"]["removed"])
            self.assertEqual(invoke("send",*packet)["error"],"SCOPE_DENIED")
            new_link=invoke("link")["result"]["linkIncarnation"]
            self.assertNotEqual(new_link,link)
            queued=tuple("queued" if arg=="handoff" else arg for arg in packet)
            self.assertEqual(invoke("send",*queued)["error"],"STALE_BOT_LINK")
            self.assertEqual(bots.history(owner,"B")["consumed"],1)
            fresh=tuple(new_link if arg==link else arg for arg in queued)
            self.assertTrue(invoke("send",*fresh)["ok"])
            self.assertEqual(bots.history(owner,"B")["consumed"],2)
