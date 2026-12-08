import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


class BridgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="dữ liệu ")
        self.addCleanup(temp.cleanup)
        self.command = [sys.executable, "-m", "dreaming_slp.bridge", "--data", str(Path(temp.name)),
                        "--subject", "owner", "--grant", "CreateRun@run/R", "--grant", "read@run/R"]

    def request(self, operation, body, stream="run/R", **extras):
        payload = {"schemaVersion": 1, "stream": stream, "operation": operation, "body": body, **extras}
        result = subprocess.run(self.command, input=(json.dumps(payload, ensure_ascii=False) + "\n").encode(),
                                capture_output=True, timeout=10, check=True)
        return json.loads(result.stdout)

    def test_runtime_directory_alias_does_not_initialize_neighbor_database(self):
        data_index = self.command.index("--data") + 1
        data = Path(self.command[data_index]).resolve()
        neighbor, alias = data / "neighbor", data / "alias"
        neighbor.mkdir()
        if os.name == "nt":
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(neighbor)],
                                    capture_output=True, timeout=10)
            if result.returncode:
                self.skipTest("local fixture could not create an NTFS junction")
            self.addCleanup(alias.rmdir)
        else:
            alias.symlink_to(neighbor, target_is_directory=True)
        self.command[data_index] = str(alias)
        self.assertEqual(self.request("RunStoreContext", {}), {"ok":False,"error":"UNSAFE_RUNTIME_DATA"})
        self.assertEqual(list(neighbor.iterdir()), [])

    def test_database_and_sidecar_hardlinks_cannot_redirect_runtime(self):
        data = Path(self.command[self.command.index("--data") + 1])
        with tempfile.TemporaryDirectory(prefix="neighbor store ") as temp:
            foreign = Path(temp) / "neighbor"
            foreign.write_bytes(b"synthetic neighbor bytes")
            for suffix in ("", "-wal", "-shm", "-journal"):
                with self.subTest(suffix=suffix):
                    link = data / ("dreaming-slp.sqlite" + suffix)
                    try:
                        os.link(foreign, link)
                    except OSError:
                        self.skipTest("fixture filesystem does not support hardlinks")
                    try:
                        self.assertEqual(self.request("RunStoreContext", {}), {"ok":False,"error":"UNSAFE_RUNTIME_DATA"})
                        self.assertEqual(foreign.read_bytes(), b"synthetic neighbor bytes")
                        if suffix:
                            self.assertFalse((data / "dreaming-slp.sqlite").exists())
                    finally:
                        link.unlink()

    def test_real_process_roundtrip_and_reopen(self):
        create = {"key": "create", "version": 0, "generation": 1,
                  "payload": {"lead": "lead", "supervisor": "supervisor", "objective": "Kiểm thử"}}
        first = self.request("CreateRun", create)
        self.assertTrue(first["ok"])
        self.assertEqual(self.request("CreateRun", create), first)
        self.assertEqual(self.request("Snapshot", {})["result"]["state"]["objective"], "Kiểm thử")
        self.assertEqual(len(self.request("Events", {"after": 0})["result"]), 1)

    def test_supervisor_handoff_reopens_through_distinct_stdio_principals(self):
        create = {"key":"create","version":0,"generation":1,
                  "payload":{"lead":"lead","supervisor":"old-supervisor","objective":"fixture"}}
        self.assertTrue(self.request("CreateRun",create)["ok"])
        before=self.request("OwnerSnapshot",{"stopPreflight":True})["result"]
        self.command.extend(["--grant","ReplaceSupervisor@run/R","--grant","SupervisorOverview@run/R"])
        actor=self.command.index("--subject")+1
        self.command[actor]="old-supervisor"
        self.assertTrue(self.request("SupervisorOverview",{})["ok"])
        handoff={"key":"handoff","version":1,"generation":1,
                 "payload":{"previous":"old-supervisor","supervisor":"new-supervisor",
                            "reason":"Bàn giao ca trực","storeInstance":before["storeInstance"]}}
        self.assertEqual(self.request("ReplaceSupervisor",handoff),{"ok":False,"error":"SCOPE_DENIED"})
        self.command[actor]="owner"
        result=self.request("ReplaceSupervisor",handoff)
        self.assertTrue(result["ok"])
        self.assertEqual(self.request("ReplaceSupervisor",handoff),result)
        self.command[actor]="old-supervisor"
        self.assertEqual(self.request("SupervisorOverview",{}),{"ok":False,"error":"SCOPE_DENIED"})
        self.command[actor]="new-supervisor"
        projected=self.request("SupervisorOverview",{})["result"]
        self.assertEqual((projected["sequence"],projected["generation"],projected["tasks"]),(2,1,[]))

    def test_task_submission_context_is_checked_inside_transaction_and_hidden_from_default_snapshot(self):
        self.command.extend(["--grant", "RequestTask@run/R"])
        create = {"key":"create","version":0,"generation":1,
                  "payload":{"lead":"lead","supervisor":"supervisor","objective":"fixture"}}
        self.assertTrue(self.request("CreateRun",create)["ok"])
        self.assertNotIn("storeInstance", self.request("Snapshot",{})["result"])
        before = self.request("Snapshot",{"taskSubmission":True})["result"]
        body = {"key":"task","version":1,"generation":1,"storeInstance":"not-this-store",
                "payload":{"requestId":"task","goal":"fixture","scope":"local","output":"receipt",
                           "criteria":["one"],"paths":[]}}
        self.assertEqual(self.request("RequestTask",body)["error"],"STORE_INSTANCE_CHANGED")
        self.assertEqual(self.request("Snapshot",{"taskSubmission":True})["result"],before)
        body["storeInstance"] = before["storeInstance"]
        committed = self.request("RequestTask",body)
        self.assertTrue(committed["ok"])
        self.assertEqual(self.request("RequestTask",body),committed)

    def test_panel_can_neither_forge_principal_nor_read_another_run(self):
        self.assertEqual(self.request("Snapshot", {}, principal={"subject": "lead"})["error"], "VALIDATION")
        self.assertEqual(self.request("Snapshot", {}, stream="run/other")["error"], "SCOPE_DENIED")
        self.assertEqual(self.request("Shell", {"argv": ["echo", "hello"]})["error"], "UNSUPPORTED")

    def test_lead_inbox_is_not_exposed_to_the_human_worker_grants(self):
        create = {"key":"create","version":0,"generation":1,
                  "payload":{"lead":"lead","supervisor":"supervisor","objective":"fixture"}}
        self.assertTrue(self.request("CreateRun",create)["ok"])
        self.assertEqual(self.request("LeadRequests",{})["error"],"SCOPE_DENIED")
        self.command = self.command[:self.command.index("--subject")] + [
            "--subject","lead","--grant","LeadRequests@run/R",
        ]
        self.assertEqual(self.request("LeadRequests",{})["result"]["requests"],[])
        self.assertEqual(self.request("Snapshot",{})["error"],"SCOPE_DENIED")

    def test_role_inspection_never_creates_or_upgrades_the_store(self):
        data = Path(self.command[self.command.index("--data")+1])
        path = data/"dreaming-slp.sqlite"
        self.command.extend(["--grant","SupervisorOverview@run/R"])
        self.assertEqual(self.request("SupervisorOverview",{}),{"ok":False,"error":"ROLE_STORE_UNAVAILABLE"})
        self.assertFalse(path.exists())
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE legacy_fixture(data TEXT)")
            db.execute("PRAGMA user_version=1")
        db.close()
        before = path.read_bytes()
        self.assertEqual(self.request("SupervisorOverview",{}),{"ok":False,"error":"UNSUPPORTED_SCHEMA"})
        self.assertEqual(path.read_bytes(),before)

    def test_lead_and_supervisor_read_committed_state_during_an_unrelated_write(self):
        data = Path(self.command[self.command.index("--data")+1])
        path = data/"dreaming-slp.sqlite"
        created = self.request("CreateRun",{"key":"create","version":0,"generation":1,
            "payload":{"lead":"lead","supervisor":"supervisor","objective":"fixture"}})
        self.assertTrue(created["ok"])
        before = path.read_bytes()
        self.command.extend(["--grant","LeadRequests@run/R","--grant","SupervisorOverview@run/R"])
        subject = self.command.index("--subject")+1
        with sqlite3.connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE aggregates SET version=version+50 WHERE stream='run/R'")
            self.command[subject] = "lead"
            inbox = self.request("LeadRequests",{})
            self.assertEqual((inbox["result"]["sequence"],inbox["result"]["requests"]),(1,[]))
            self.command[subject] = "supervisor"
            overview = self.request("SupervisorOverview",{})
            self.assertEqual((overview["result"]["sequence"],overview["result"]["tasks"]),(1,[]))
            self.assertEqual(overview["result"]["providerTranscript"],"NOT_CONNECTED")
            self.assertEqual(self.request("LeadRequests",{})["error"],"SCOPE_DENIED")
            db.rollback()
        db.close()
        self.assertEqual(path.read_bytes(),before)

    def test_stop_unclaimed_run_fences_launch_without_fabricating_provider_receipt(self):
        from dreaming_slp.effects import Effects
        from dreaming_slp.kernel import Kernel
        from dreaming_slp.store import Principal, Store

        self.command.extend(["--grant","StopRun@run/R"])
        data = Path(self.command[self.command.index("--data")+1])
        store = Store(data/"dreaming-slp.sqlite")
        kernel=Kernel(store)
        stream="run/R"
        def issue(subject,name,version,payload):
            return kernel.command(Principal(subject,frozenset({name+"@"+stream})),"R",name,
                {"key":name,"version":version,"generation":1,"payload":payload})
        issue("owner","CreateRun",0,{"lead":"lead","supervisor":"sup","objective":"fixture"})
        issue("lead","AddTask",1,{"taskId":"job","criteria":["fixture"],
                                 "contract":{"goal":"run","scope":"local","output":"receipt"}})
        launch=issue("lead","Assign",2,{"taskId":"job","peer":"peer","reviewer":"review","worktree":"box"})
        request={"key":"stop","version":3,"generation":1,"payload":{}}
        stopped=self.request("StopRun",request)
        self.assertEqual(stopped["result"]["data"],{"status":"STOPPED","proof":"NO_NATIVE_LAUNCH"})
        self.assertEqual(stopped["result"]["generation"],2)
        self.assertIsNone(stopped["result"]["effectId"])
        self.assertEqual(self.request("StopRun",request),stopped)
        self.assertEqual(self.request("ConfirmRunStop",request)["error"],"UNSUPPORTED")
        effects=Effects(store)
        actor=Principal("adapter",frozenset({"dispatch@run/R"}))
        self.assertIsNone(effects.claim(actor,stream))
        with store.transaction() as db:
            self.assertEqual(tuple(db.execute("SELECT state,claim FROM effects WHERE id=?",
                                             (launch["effectId"],)).fetchone()),("fenced",None))

    def test_owner_stop_requires_fresh_store_identity_and_creator_inside_write(self):
        from dreaming_slp.kernel import Kernel
        from dreaming_slp.store import Principal, Store

        self.command.extend(["--grant","StopRun@run/R","--grant","StopPeer@run/R"])
        data = Path(self.command[self.command.index("--data")+1])
        store = Store(data/"dreaming-slp.sqlite")
        kernel = Kernel(store)
        def issue(subject,name,version,payload):
            return kernel.command(Principal(subject,frozenset({name+"@run/R"})),"R",name,
                {"key":name,"version":version,"generation":1,"payload":payload})
        issue("owner","CreateRun",0,{"lead":"lead","supervisor":"sup","objective":"fixture"})
        issue("lead","AddTask",1,{"taskId":"job","criteria":["fixture"],
                                  "contract":{"goal":"run","scope":"local","output":"receipt"}})
        issue("lead","Assign",2,{"taskId":"job","peer":"peer","reviewer":"review","worktree":"box"})
        old = self.request("OwnerSnapshot",{"stopPreflight":True})["result"]
        self.assertNotIn("storeInstance",self.request("OwnerSnapshot",{})["result"])
        body = {"key":"stop","version":3,"generation":1,
                "payload":{"taskId":"job","peer":"peer","attempt":1},"storeInstance":old["storeInstance"]}
        stop_run = {**body,"key":"stop-run","payload":{}}
        self.assertEqual(self.request("OwnerStopRun",{k:v for k,v in stop_run.items() if k!="storeInstance"})["error"],
                         "VALIDATION")
        store.rotate_restored_instance(Principal("fixture",frozenset({"checkpoint.restore@system"})))
        new = self.request("OwnerSnapshot",{"stopPreflight":True})["result"]
        self.assertNotEqual(new["storeInstance"],old["storeInstance"])
        self.assertEqual((new["sequence"],new["generation"]),(old["sequence"],old["generation"]))
        self.assertEqual(self.request("OwnerStopPeer",body)["error"],"STORE_INSTANCE_CHANGED")
        self.assertEqual(self.request("OwnerStopRun",stop_run)["error"],"STORE_INSTANCE_CHANGED")
        self.assertEqual(self.request("OwnerSnapshot",{"stopPreflight":True})["result"],new)
        body["storeInstance"] = new["storeInstance"]
        stop_run["storeInstance"] = new["storeInstance"]
        subject = self.command.index("--subject")+1
        self.command[subject] = "lead"  # valid Kernel role, but not the panel owner
        self.assertEqual(self.request("OwnerStopPeer",body)["error"],"SCOPE_DENIED")
        self.assertEqual(self.request("OwnerStopRun",stop_run)["error"],"SCOPE_DENIED")
        self.command[subject] = "owner"
        result = self.request("OwnerStopPeer",body)
        self.assertEqual(result["result"]["data"]["proof"],"UNSENT_LAUNCH")
        self.assertEqual(self.request("OwnerStopPeer",body),result)
        self.assertEqual(self.request("OwnerStopRun",stop_run)["error"],"VERSION_CONFLICT")
        stop_run["version"] = result["result"]["sequence"]
        self.assertEqual(self.request("OwnerStopRun",stop_run)["result"]["data"]["proof"],"NO_NATIVE_LAUNCH")

    def test_bot_memory_stdio_uses_host_grants_and_rechecks_source_on_open(self):
        from dreaming_slp.bots import Bots
        from dreaming_slp.memory import Memory
        from dreaming_slp.store import Principal, Store

        data = Path(self.command[self.command.index("--data")+1])
        store = Store(data/"dreaming-slp.sqlite")
        memory = Memory(store)
        grants = {"bot.manage@bot/" + bot for bot in ("A","B")}
        for bot, source in (("A","alpha"), ("B","beta"), ("B","extra")):
            grants |= {"memory." + verb + "@bot/" + bot for verb in ("read","write","manage")}
            grants |= {"memory.source." + verb + "@source/" + source for verb in ("read","manage")}
        owner = Principal("owner", frozenset(grants))
        for bot in ("A","B"):
            Bots(store).create(owner, bot, "synthetic")
        rows = {}
        for bot, source in (("A","alpha"), ("B","beta"), ("B","extra")):
            memory.source(owner, scope="bot/"+bot, source_id=source, reference="fixture:"+source, digest="f"*64)
            rows[source] = memory.ingest(owner, scope="bot/"+bot, source_id=source,
                                         subject="Nhật ký", content="Nhật ký "+source, kind="episodic")["record_id"]
        bridged = memory.ingest(owner, scope="bot/B", source_id="alpha", subject="Nhật ký",
                                content="Nhật ký linked", kind="episodic")["record_id"]
        self.command.extend(["--grant","bot.read@bot/B","--grant","memory.read@bot/B",
                             "--grant","memory.read@bot/A","--grant","memory.source.read@source/alpha",
                             "--grant","memory.source.read@source/beta"])
        search = self.request("BotMemorySearch", {"query":"nhật ký"}, stream="bot/B")
        self.assertEqual(search["result"]["count"], 1)
        self.assertEqual(search["result"]["items"][0]["record_id"], rows["beta"])
        self.assertNotIn("Nhật ký extra", str(search))
        self.assertNotIn("Nhật ký alpha", str(search))
        self.assertEqual(self.request("BotMemorySearch", {"query":"Nhật ký","scopes":["bot/A"]}, stream="bot/B")["error"], "VALIDATION")
        self.assertEqual(self.request("BotMemoryOpen", {"recordId":rows["alpha"]}, stream="bot/B")["error"], "NOT_FOUND")
        self.assertEqual(self.request("BotMemoryOpen", {"recordId":bridged}, stream="bot/B")["error"], "NOT_FOUND")
        opening = {"recordId":rows["beta"]}
        self.assertEqual(self.request("BotMemoryOpen", opening, stream="bot/B")["result"]["content_trust"],
                         "untrusted-data")
        memory.source(owner, scope="bot/B", source_id="beta", reference="fixture:beta", digest="f"*64, enabled=False)
        self.assertEqual(self.request("BotMemoryOpen", opening, stream="bot/B")["error"], "NOT_FOUND")
        self.command[self.command.index("--subject")+1] = "other"
        self.assertEqual(self.request("BotMemorySearch", {"query":"Nhật ký"}, stream="bot/B")["error"], "SCOPE_DENIED")

    def test_confirmed_bot_memory_delete_checks_owner_and_creates_a_durable_tombstone(self):
        from dreaming_slp.bots import Bots
        from dreaming_slp.memory import Memory
        from dreaming_slp.store import Principal, Rejected, Store

        data = Path(self.command[self.command.index("--data")+1])
        store = Store(data/"dreaming-slp.sqlite")
        memory = Memory(store)
        stream = "bot/A"
        actor = Principal("owner",frozenset({"bot.manage@bot/A","memory.read@bot/A","memory.write@bot/A",
            "memory.manage@bot/A","memory.source.read@source/alpha","memory.source.manage@source/alpha"}))
        Bots(store).create(actor,"A","fixture")
        memory.source(actor,scope=stream,source_id="alpha",reference="fixture:alpha",digest="a"*64)
        item = {"scope":stream,"source_id":"alpha","kind":"semantic","subject":"fixture","content":"fixture"}
        record_id = memory.ingest(actor,**item)["record_id"]
        self.command.extend(["--grant","bot.read@bot/A","--grant","memory.read@bot/A","--grant","memory.manage@bot/A",
                             "--grant","memory.source.read@source/alpha"])
        opened = self.request("BotMemoryOpen",{"recordId":record_id},stream=stream)["result"]
        delete = {"recordId":record_id,"confirmation":opened["delete_confirmation"]}
        self.command[self.command.index("--subject")+1] = "different-owner"
        self.assertEqual(self.request("BotMemoryDelete",delete,stream=stream)["error"],"SCOPE_DENIED")
        self.command[self.command.index("--subject")+1] = "owner"
        self.assertEqual(self.request("BotMemoryDelete",delete,stream=stream)["result"],
                         {"status":"DELETED","record_id":record_id})
        self.assertEqual(self.request("BotMemoryOpen",{"recordId":record_id},stream=stream)["error"],"NOT_FOUND")
        self.assertEqual(memory.search(actor,query="fixture",scopes=[stream])["count"],0)
        with self.assertRaisesRegex(Rejected,"^TOMBSTONED$"):
            memory.ingest(actor,**item)

    def test_orca_owner_focus_read_does_not_initialize_store_or_reserve_writer(self):
        from contextlib import closing
        from dreaming_slp.orca_launches import OrcaLaunchRegistry, OrcaLeadLaunch
        from dreaming_slp.store import Principal, Store

        data = Path(self.command[self.command.index("--data")+1])
        db_path = data/"dreaming-slp.sqlite"
        self.command.extend(["--grant","orca.launch.focus@run/R"])
        lookup = {"runtimeId":"fixture-runtime"}
        self.assertEqual(self.request("OrcaLeadResolve",lookup),
                         {"ok":False,"error":"ORCA_LEAD_STORE_UNAVAILABLE"})
        self.assertFalse(db_path.exists())
        self.assertTrue(self.request("CreateRun", {"key":"create","version":0,"generation":1,
            "payload":{"lead":"lead","supervisor":"supervisor","objective":"fixture"}})["ok"])
        self.assertEqual(self.request("OrcaLeadResolve",lookup),{"ok":True,"result":None})
        with closing(sqlite3.connect(db_path)) as check:
            row = check.execute("SELECT 1 FROM sqlite_master WHERE name='orca_lead_launches'").fetchone()
        self.assertIsNone(row)

        host=Principal("fixture-host",frozenset({"orca.launch.record@run/R","orca.launch.record@host/local"}))
        launch=OrcaLeadLaunch("R",1,"lead","launch-fixture","fixture-runtime","work-fixture","pane-fixture","session-fixture")
        OrcaLaunchRegistry(Store(db_path)).register(host,launch)
        plan={"run":"R","generation":1,"lead":"lead","launchId":"launch-fixture","hostId":"local",
              "runtimeId":"fixture-runtime","projectId":"project","workspaceId":"work-fixture","agent":"codex"}
        with closing(sqlite3.connect(db_path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.request("OrcaLeadCheckOwner",plan),{"ok":True,"result":True})
            self.assertEqual(self.request("OrcaLeadResolve",lookup),{"ok":True,"result":launch.focus_binding()})
            self.assertEqual(self.request("OrcaLeadResolve",{"runtimeId":"another-runtime"}),
                             {"ok":True,"result":None})
        self.command[self.command.index("--subject")+1]="other-owner"
        self.assertEqual(self.request("OrcaLeadResolve",lookup),{"ok":False,"error":"SCOPE_DENIED"})
