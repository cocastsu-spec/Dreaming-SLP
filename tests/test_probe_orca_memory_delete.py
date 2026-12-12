import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from scripts import probe_orca_memory_delete as fixture
from dreaming_slp.bots import Bots
from dreaming_slp.memory import Memory
from dreaming_slp.store import Principal, Rejected, Store


class MemoryDeleteFixtureTests(unittest.TestCase):
    def test_offline_settings_scope_is_single_fresh_owned_bot(self):
        a,b = ["00000000-0000-4000-8000-" + suffix*12 for suffix in ("a","b")]
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            profile = root/"primary"/"profile"
            plugin = profile/"plugins-data"/fixture.KEY
            plugin.mkdir(parents=True)
            data = profile/"dreaming-slp-runtime-v1"
            data.mkdir()
            store = Store(data/"dreaming-slp.sqlite")
            for bot in (a,b):
                owner = Principal("human",frozenset({"bot.manage@bot/"+bot}))
                Bots(store).create(owner,bot,"fixture")
            (plugin/"storage.json").write_text(json.dumps({"portable.bots.v1":[a,b]}))
            settings = plugin/"settings.json"
            baseline = {"runtimePython":str(Path(sys.executable).resolve(strict=True))}
            settings.write_text(json.dumps(baseline))
            env = {"ORCA_USER_DATA_PATH":str(profile)}
            invoke = fixture.configure_offline
            self.assertFalse(invoke(root,{},handoff={"bots":[a,b]}))
            self.assertFalse(invoke(root,env,handoff={"bots":[b,a]}))
            self.assertEqual(json.loads(settings.read_bytes()),baseline)
            if os.name != "nt":
                alias = plugin/"settings-alias"
                alias.hardlink_to(settings)
                self.assertFalse(invoke(root,env,handoff={"bots":[a,b]}))
                alias.unlink()
            self.assertTrue(invoke(root,env,handoff={"bots":[a,b]}))
            self.assertFalse(invoke(root,env,handoff={"bots":[a,b]}))
            self.assertEqual(json.loads(settings.read_bytes()),{**baseline,"botMemoryManage":a})
            def blocked(bot, stage):
                self.assertEqual((bot,stage),(a,fixture.STAGES[0]))
                self.assertEqual(json.loads((data/"bot-memory-read-sources.json").read_bytes()),
                                 [[a,[fixture.SOURCE,fixture.NEIGHBOR]]])
                return "SYNTHETIC_BLOCK"
            self.assertEqual(fixture.inspect_installed(root,env,{"bots":[a,b]},ui=blocked),
                             "MEMORY_DELETE_OPEN_SYNTHETIC_BLOCK")
            self.assertFalse((data/"bot-memory-read-sources.json").exists())

    def test_current_confirmation_deletes_before_reindex_and_older_checkpoint_restore(self):
        self._exercise_confirmation()

    def test_failed_visual_readback_records_persisted_state_without_retry_or_restore(self):
        for after_delete in (False, True):
            with self.subTest(after_delete=after_delete):
                self._exercise_confirmation(fail_visual=True,after_delete=after_delete)

    def _exercise_confirmation(self, *, fail_visual=False, after_delete=True):
        with TemporaryDirectory() as temp:
            bot = "test-bot"
            scope = "bot/"+bot
            store=Store(Path(temp)/"fixture.sqlite")
            owner=Principal("human",frozenset({"bot.manage@"+scope,"memory.read@"+scope,"memory.manage@"+scope,
                                              "memory.source.read@source/"+fixture.SOURCE,
                                              "memory.source.read@source/"+fixture.NEIGHBOR}))
            Bots(store).create(owner,bot,"fixture")
            memory=Memory(store)
            saved={}
            stages=[]

            def remove(rid, confirmation):
                with store.transaction() as db:
                    return memory.delete_confirmed(owner,record_id=rid,scope=scope,confirmation=confirmation,
                                                   connection=db)

            def ui(current, stage):
                self.assertEqual(current,bot)
                stages.append(stage)
                found=memory.search(owner,query=fixture.QUERY,scopes=[scope])["items"]
                rid=next(row["record_id"] for row in found if row["source_id"]==fixture.SOURCE)
                if stage==fixture.STAGES[0]:
                    saved.update(memory.fetch(owner,record_id=rid,scopes=[scope],confirm_delete=True))
                elif stage==fixture.STAGES[1]:
                    with self.assertRaisesRegex(Rejected,"^MEMORY_CONFIRMATION_CHANGED$"):
                        remove(rid,saved["delete_confirmation"])
                else:
                    fresh=memory.fetch(owner,record_id=rid,scopes=[scope],confirm_delete=True)
                    if after_delete:
                        self.assertEqual(remove(rid,fresh["delete_confirmation"])["status"],"DELETED")
                    if fail_visual:
                        return ("UIA_MEMORY_DELETE_RETAINED_LABEL_UNCONFIRMED" if after_delete
                                else "UIA_MEMORY_DELETE_TARGET_LABEL_UNCONFIRMED")
                return None

            recovery = Path(temp)/"recovery"
            expected = fixture.PASS
            if fail_visual:
                expected = ("MEMORY_DELETE_FRESH_UIA_MEMORY_DELETE_RETAINED_LABEL_UNCONFIRMED_TARGET_TOMBSTONED"
                            if after_delete else
                            "MEMORY_DELETE_FRESH_UIA_MEMORY_DELETE_TARGET_LABEL_UNCONFIRMED_BOTH_RECORDS_PRESENT")
            self.assertEqual(fixture.exercise(store,bot,recovery_root=recovery,ui=ui),expected)
            self.assertEqual((recovery/"Khôi phục thử.sqlite").is_file(),not fail_visual)
            self.assertEqual(stages,list(fixture.STAGES))
            self.assertEqual(fixture.exercise(store,bot,recovery_root=recovery,ui=ui),"MEMORY_DELETE_FIXTURE_NOT_FRESH")
