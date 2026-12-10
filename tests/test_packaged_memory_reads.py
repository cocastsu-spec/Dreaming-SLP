"""Staged Bot memory reads use one snapshot and leave runtime storage unchanged."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.bots import Bots
from dreaming_slp.memory import Memory
from dreaming_slp.store import Principal, Store
from scripts.stage_orca import stage


class PackagedMemoryReadTests(unittest.TestCase):
    def test_staged_read_observes_committed_owner_and_source_while_writer_is_active(self):
        with TemporaryDirectory(prefix="Bộ nhớ thử ") as folder:
            root = Path(folder).resolve()
            data, plugin = root / "state", root / "Gói Orca thử"
            data.mkdir()
            stage(plugin,data,Path(sys.executable))
            runtime = plugin / "runtime"
            actor = Principal("human",frozenset({
                "bot.manage@bot/B","memory.manage@bot/B","memory.read@bot/B","memory.write@bot/B","memory.source.manage@source/fixture",
                "memory.source.read@source/fixture",
            }))

            def cli(operation, body):
                request = dict(schemaVersion=1,stream="bot/B",operation=operation,body=body)
                done = subprocess.run([sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.bridge",
                    "--data",str(data),"--subject","human","--grant","bot.read@bot/B","--grant","memory.read@bot/B",
                    "--grant","memory.source.read@source/fixture"],cwd=runtime,
                    capture_output=True,input=json.dumps(request).encode("utf-8")+b"\n",timeout=8)
                self.assertEqual((done.returncode,done.stderr),(0,b""))
                return json.loads(done.stdout)

            query = {"query":"ghi chú"}
            self.assertEqual(cli("BotMemorySearch",query),{"ok":False,"error":"MEMORY_STORE_UNAVAILABLE"})
            self.assertEqual(list(data.iterdir()),[])
            store = Store(data/"dreaming-slp.sqlite")
            Bots(store).create(actor,"B","fixture")
            before = store.path.read_bytes()
            self.assertEqual(cli("BotMemorySearch",query)["result"]["items"],[])
            self.assertEqual(cli("BotMemoryOpen",{"recordId":"unknown"}),{"ok":False,"error":"NOT_FOUND"})
            self.assertEqual(store.path.read_bytes(),before)

            memory = Memory(store)
            memory.source(actor,source_id="fixture",scope="bot/B",reference="fixture",
                          digest="a"*64)
            note = memory.ingest(actor,scope="bot/B",source_id="fixture",kind="semantic",
                                 subject="ghi chú",content="dữ liệu thử")
            selected = {"recordId":note["record_id"]}
            with store.transaction() as writer:
                writer.execute("UPDATE memory_sources SET enabled=0 WHERE source_id='fixture'")
                # A read blocked by this writer would time out rather than pass.
                result = cli("BotMemorySearch",query)
                self.assertEqual(result["result"]["count"],1)
                self.assertEqual(cli("BotMemoryOpen",selected)["result"]["content"],"dữ liệu thử")
                self.assertEqual(cli("BotMemoryCompare",selected)["result"]["status"],"NO_VISIBLE_CONFLICT")

            self.assertEqual(cli("BotMemorySearch",query)["result"]["count"],0)
            for operation in ("BotMemoryOpen","BotMemoryCompare"):
                self.assertEqual(cli(operation,selected),{"ok":False,"error":"NOT_FOUND"})
            with store.transaction() as writer:
                writer.execute("UPDATE bot_profiles SET owner='another' WHERE id='B'")
            self.assertEqual(cli("BotMemorySearch",query),{"ok":False,"error":"SCOPE_DENIED"})
            with store.transaction() as writer:
                writer.execute("UPDATE bot_profiles SET owner='human' WHERE id='B'")
                writer.execute("DROP TABLE memory_tombstones")
            self.assertEqual(cli("BotMemorySearch",query),{"ok":False,"error":"MEMORY_STORE_UNAVAILABLE"})
            with store.read_snapshot() as db:
                self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='memory_tombstones'").fetchone())

    def test_confirmed_memory_writes_never_bootstrap_a_missing_store_or_schema(self):
        with TemporaryDirectory(prefix="Bộ nhớ trống ") as folder:
            root = Path(folder).resolve()
            data, plugin = root/"state", root/"Gói Orca thử"
            data.mkdir()
            stage(plugin,data,Path(sys.executable))
            actor = Principal("human",frozenset({"bot.manage@bot/B"}))
            db_path = data/"dreaming-slp.sqlite"
            def invoke(operation, body, expected):
                packet = dict(schemaVersion=1,stream="bot/B",operation=operation,body=body)
                result = subprocess.run([sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.bridge",
                    "--data",str(data),"--subject","human","--grant","bot.read@bot/B","--grant","memory.read@bot/B",
                    "--grant","memory.manage@bot/B","--grant","memory.write@bot/B",
                    "--grant","memory.source.read@source/fixture","--memory-correction-source","fixture"],
                    cwd=plugin/"runtime",capture_output=True,input=json.dumps(packet).encode("utf-8")+b"\n",timeout=8)
                self.assertEqual((result.returncode,result.stderr),(0,b""))
                self.assertEqual(json.loads(result.stdout),{"ok":False,"error":expected})
            note = {"recordId":"stale-note","confirmation":"a"*64}
            for provisioned in (False,True):
                if provisioned:
                    Bots(Store(db_path)).create(actor,"B","fixture")
                before = db_path.read_bytes() if provisioned else None
                for operation, body in (("BotMemoryDelete",note),
                                        ("BotMemoryCorrect",{**note,"content":"Synthetic correction"})):
                    with self.subTest(provisioned=provisioned,operation=operation):
                        expected = "NOT_FOUND" if provisioned and operation=="BotMemoryDelete" else "MEMORY_STORE_UNAVAILABLE"
                        invoke(operation,body,expected)
                        self.assertEqual(sorted(p.name for p in data.iterdir()),[db_path.name] if provisioned else [])
                        if provisioned:
                            self.assertEqual(db_path.read_bytes(),before)
