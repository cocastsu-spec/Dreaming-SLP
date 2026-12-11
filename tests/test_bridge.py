import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from dreaming_slp.mcp import Tool, ToolFabric
from dreaming_slp.plugins import Plugins
from dreaming_slp.store import Principal, Rejected, Store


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

    def test_trusted_host_can_activate_browser_only_after_runbox_is_ready(self):
        self.assertTrue(self.request("CreateRun", {"key": "start", "version": 0, "generation": 1,
                        "payload": {"lead": "lead", "supervisor": "supervisor", "objective": "Fixture"}})["ok"])
        db = Path(self.command[self.command.index("--data") + 1]) / "dreaming-slp.sqlite"
        with Store(db, initialize=False).read_snapshot() as tx:
            instance = Store.instance(tx)
        browser, runbox = "slp-browser", "slp-runbox"
        first, second = "a" * 64, "b" * 64

        def manifest(name, depends=()):
            return {"id":name,"api":1,"version":"1.0.0","schema":1,
                    "owns":[name],"commands":[],"grants":[],"depends":list(depends)}

        def prepare(target, doc, digest):
            return self.request("PluginPrepare", {"storeInstance":instance,"manifest":doc,"digest":digest},
                                "plugin/" + target)

        def activate(target, digest, proven=None):
            return self.request("PluginActivate", {"storeInstance":instance,"epoch":0,"digest":digest,
                    "provenDigest":digest if proven is None else proven,"granted":[]}, "plugin/" + target)

        doc = manifest(browser, [runbox])
        self.assertEqual(prepare(browser, doc, first), {"ok":False,"error":"SCOPE_DENIED"})
        self.command.extend(["--grant","plugin.manage@plugin/"+browser,"--grant","plugin.read@plugin/"+browser])
        self.assertEqual(self.request("PluginPrepare", {"storeInstance":"0"*32,"manifest":doc,"digest":first},
                                      "plugin/"+browser), {"ok":False,"error":"STORE_INSTANCE_CHANGED"})
        with Store(db, initialize=False).read_snapshot() as tx:
            self.assertIsNone(tx.execute("SELECT name FROM sqlite_master WHERE name='plugin_routes'").fetchone())
        self.assertEqual(prepare(browser, manifest(runbox), first), {"ok":False,"error":"SCOPE_DENIED"})
        self.assertEqual(prepare(browser, doc, first), {"ok":True,"result":{"candidate":first,"epoch":0}})
        self.assertEqual(activate(browser, first), {"ok":False,"error":"SCOPE_DENIED"})
        self.command.extend(["--grant","plugin.attest@plugin/"+browser,"--grant","plugin.manage@plugin/"+runbox,
                             "--grant","plugin.attest@plugin/"+runbox])
        self.assertEqual(activate(browser, first, proven=second), {"ok":False,"error":"NOT_READY"})
        self.assertEqual(activate(browser, first), {"ok":False,"error":"DEPENDENCY_UNAVAILABLE"})
        self.assertEqual(prepare(runbox, manifest(runbox), second), {"ok":True,"result":{"candidate":second,"epoch":0}})
        self.assertEqual(activate(runbox, second), {"ok":True,"result":{"active":second,"epoch":1}})
        self.assertEqual(activate(browser, first), {"ok":True,"result":{"active":first,"epoch":1}})
        view = self.request("PluginReadiness", {"storeInstance":instance}, "plugin/"+browser)["result"]
        self.assertEqual(view, {"epoch":1,"active":{"registry":"DEPENDENCIES_READY","blockedDependencies":[]},
                                "candidate":None,"backend":"NOT_PROBED"})

    def test_plugin_mcp_control_requires_host_grants_and_current_store(self):
        stream, scope = "plugin/tools", "run/R"
        self.assertTrue(self.request("CreateRun", {"key": "test-run", "version": 0, "generation": 1,
                        "payload": {"lead": "lead", "supervisor": "supervisor", "objective": "Fixture"}})["ok"])
        db = Path(self.command[self.command.index("--data") + 1]) / "dreaming-slp.sqlite"
        store = Store(db)
        with store.read_snapshot() as tx:
            instance = Store.instance(tx)
        host_grants = [f"plugin.manage@{stream}", f"plugin.attest@{stream}",
                       f"plugin.read@{stream}", f"mcp.manage@{scope}"]
        admin = Principal("owner", frozenset(host_grants))
        peer = Principal("peer", frozenset({f"mcp.invoke@{scope}"}))
        registry, tools = Plugins(store), ToolFabric(store)
        artifact = "a" * 64
        manifest = {"id": "tools", "version": "1.0.0", "api": 1, "schema": 1, "owns": ["tools"],
                    "grants": ["mcp.contribute"], "commands": [], "depends": []}
        registry.prepare(admin, manifest, artifact)
        registry.activate(admin, "tools", artifact, epoch=0, proven_digest=artifact, granted=["mcp.contribute"])
        ref, = tools.register(admin, scope, "fixture", [
            Tool("read", "read a benign fixture", {"type": "object", "properties": {}}, "read")], version="1")
        tools.grant(admin, scope, peer.subject, ref, invoke=True)
        queued = tools.enqueue(peer, scope, ref, "queued", {})["callId"]

        bind = {"storeInstance": instance, "run": "R", "server": "fixture", "epoch": 1, "serverRevision": 1}
        disable = {"storeInstance": instance, "epoch": 1}
        self.assertEqual(self.request("PluginMcpBind", bind, stream), {"ok": False, "error": "SCOPE_DENIED"})
        self.assertEqual(self.request("PluginReadiness", {"storeInstance": instance}, stream),
                         {"ok": False, "error": "SCOPE_DENIED"})
        for grant in host_grants[:-1]:
            self.command.extend(["--grant", grant])
        self.assertEqual(self.request("PluginMcpBind", bind, stream), {"ok": False, "error": "SCOPE_DENIED"})
        self.command.extend(["--grant", host_grants[-1]])
        self.assertEqual(self.request("PluginMcpBind", bind, stream), {"ok": True, "result": {"bound": True}})
        self.assertEqual(self.request("PluginDisable", dict(disable, epoch=True), stream),
                         {"ok": False, "error": "VALIDATION"})
        self.assertEqual(self.request("PluginDisable", dict(disable, storeInstance="0" * 32), stream),
                         {"ok": False, "error": "STORE_INSTANCE_CHANGED"})
        self.assertEqual(tools.status(peer, scope, queued)["status"], "queued")
        self.assertEqual(self.request("PluginDisable", disable, stream),
                         {"ok": True, "result": {"epoch": 2, "dataRetained": True}})
        self.assertEqual(self.request("PluginStatus", {"storeInstance": instance}, stream)["result"]["active"], None)
        self.assertEqual(tools.status(peer, scope, queued)["status"], "denied")
        with self.assertRaisesRegex(Rejected, "SERVER_DISABLED"):
            tools.enqueue(peer, scope, ref, "old-panel", {})
        self.assertEqual(self.request("PluginRemove", {"storeInstance": instance, "epoch": 2,
                                                        "retention": "retain"}, stream),
                         {"ok": True, "result": {"epoch": 3, "registered": False, "dataRetained": True}})
        readiness = self.request("PluginReadiness", {"storeInstance": instance}, stream)
        self.assertEqual(readiness, {"ok": True, "result": {"epoch": 3, "active": None,
                                                            "candidate": None, "backend": "NOT_PROBED"}})
        self.assertFalse(self.request("PluginStatus", {"storeInstance": instance}, stream)["result"]["registered"])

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
            instance=Store.instance(db)
            self.assertEqual(self.request("SupervisorOverview",{"storeInstance":instance})["result"]["storeInstance"],instance)
            self.assertEqual(self.request("SupervisorOverview",{"storeInstance":"0"*32})["error"],"STORE_INSTANCE_CHANGED")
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

    def test_scoped_task_submission_never_bootstraps_a_missing_store(self):
        self.command.extend(["--grant", "RequestTask@run/R"])
        data = Path(self.command[self.command.index("--data") + 1])
        payload = {"requestId": "task", "goal": "fixture", "scope": "local", "output": "receipt",
                   "criteria": ["path round-trips"], "paths": [r"D:\Dự án thử\đầu vào.md"]}
        scope = {"storeInstance": "a" * 32}
        cases = {
            "PendingTaskSubmission": scope,
            "ReserveTaskSubmission": {**scope, "payload": payload},
            "CommitTaskSubmission": {**scope, "requestId": "task"},
            "CancelTaskSubmission": {**scope, "requestId": "task"},
            "RequestTask": {**scope, "key": "task", "version": 1, "generation": 1, "payload": payload},
        }
        for operation, body in cases.items():
            with self.subTest(operation=operation):
                self.assertEqual(self.request(operation, body), {"ok": False, "error": "RUN_STORE_UNAVAILABLE"})
                self.assertEqual(list(data.iterdir()), [])

        owner = self.request("CreateRun", {"key": "create", "version": 0, "generation": 1,
                             "payload": {"lead": "lead", "supervisor": "sup", "objective": "fixture"}})
        self.assertTrue(owner["ok"])
        for operation, body in cases.items():
            with self.subTest(operation=operation):
                self.assertEqual(self.request(operation, body), {"ok": False, "error": "STORE_INSTANCE_CHANGED"})
        current = self.request("OwnerSnapshot", {"taskSubmission": True})["result"]["storeInstance"]
        scope = {"storeInstance": current}
        self.assertEqual(self.request("ReserveTaskSubmission", {**scope, "payload": payload})["result"]["status"],
                         "PENDING")
        self.assertEqual(self.request("PendingTaskSubmission", scope)["result"], payload)
        self.assertEqual(self.request("CommitTaskSubmission", {**scope, "requestId": "task"})["result"]["sequence"], 2)
        self.assertIsNone(self.request("PendingTaskSubmission", scope)["result"])
        view = self.request("OwnerSnapshot", {})["result"]["state"]
        self.assertEqual(view["taskRequests"]["task"]["paths"], payload["paths"])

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

    def test_panel_bot_history_requires_current_store_owner_in_addition_to_read_grant(self):
        from dreaming_slp.bots import Bots
        from dreaming_slp.store import Principal, Store

        data = Path(self.command[self.command.index("--data")+1])
        bots = Bots(Store(data/"dreaming-slp.sqlite"))
        foreign = Principal("other",frozenset({"bot.manage@bot/B","bot.wake@bot/B"}))
        bots.create(foreign,"B","foreign fixture objective",budget=2)
        wake = bots.wake(foreign,"B","foreign fixture event",epoch=1,now=1,expires=20)
        with bots.store.read_snapshot() as db:
            instance = bots.store.instance(db)

        self.command.extend(["--grant","bot.read@bot/B"])
        for body in ({},{"before":wake["runId"],"storeInstance":instance}):
            self.assertEqual(self.request("BotHistory",body,stream="bot/B"),
                             {"ok":False,"error":"SCOPE_DENIED"})
        self.command[self.command.index("--subject")+1]="other"
        history=self.request("BotHistory",{},stream="bot/B")["result"]
        self.assertEqual((history["consumed"],history["runCount"]),(1,1))
        self.assertEqual(history["runs"][0]["run"],wake["runId"])

    def test_schedule_preview_does_not_initialize_tables_or_take_a_writer_lock(self):
        from contextlib import closing
        from time import gmtime

        data = Path(self.command[self.command.index("--data")+1])
        db_path = data/"dreaming-slp.sqlite"
        self.command.extend(["--grant","bot.manage@bot/B"])
        schedule = {"triggerId":"daily","timezone":"UTC","hour":(gmtime().tm_hour+2)%24,"minute":0,"missed":"skip"}
        def query(operation,body):
            return self.request(operation,body,stream="bot/B")

        absent = query("BotSchedulePreview",{**schedule,"storeInstance":"0"*32})
        self.assertEqual(absent,{"ok":False,"error":"BOT_STORE_UNAVAILABLE"})
        self.assertFalse(db_path.exists())

        instance = query("BotStoreContext",{})["result"]["storeInstance"]
        self.assertTrue(query("BotCreate",{"objective":"fixture","budget":1,"storeInstance":instance})["ok"])
        self.assertEqual(query("BotSchedulePreview",schedule),{"ok":False,"error":"VALIDATION"})
        stale={**schedule,"storeInstance":("0" if instance[0]!="0" else "1")*32}
        self.assertEqual(query("BotSchedulePreview",stale),{"ok":False,"error":"STORE_INSTANCE_CHANGED"})
        self.assertEqual(query("BotScheduleSave",{**stale,"plan":"0"*64}),{"ok":False,"error":"STORE_INSTANCE_CHANGED"})
        schedule["storeInstance"]=instance
        with closing(sqlite3.connect(db_path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            list_tables = lambda: writer.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'automation_%'").fetchall()
            self.assertEqual(list_tables(),[])
            plan = query("BotSchedulePreview",schedule)["result"]
            self.assertEqual(plan["status"],"PREVIEW")
            self.assertEqual(len(plan["ticks"]),3)
            self.assertEqual(list_tables(),[])

        minute_now = query("BotSchedulePreview",schedule)["result"]["plan"]
        self.assertTrue(query("BotScheduleSave",{**schedule,"plan":minute_now})["ok"])
        with closing(sqlite3.connect(db_path)) as check:
            self.assertEqual(check.execute("SELECT COUNT(*) FROM automation_triggers").fetchone()[0],1)
            self.assertEqual(check.execute("SELECT COUNT(*) FROM automation_occurrences").fetchone()[0],0)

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
            self.assertEqual(self.request("OrcaLeadResolve",{**lookup,"requireAck":True}),
                             {"ok":True,"result":None})
            self.assertEqual(self.request("OrcaLeadResolve",{**lookup,"requireAck":False}),
                             {"ok":False,"error":"VALIDATION"})
            self.assertEqual(self.request("OrcaLeadResolve",{"runtimeId":"another-runtime"}),
                             {"ok":True,"result":None})
        self.command[self.command.index("--subject")+1]="other-owner"
        self.assertEqual(self.request("OrcaLeadResolve",lookup),{"ok":False,"error":"SCOPE_DENIED"})


    def test_owner_browser_overview_is_read_only_exact_and_metadata_only(self):
        from dreaming_slp.browser import Browser
        from dreaming_slp.store import Principal, Store

        data = Path(self.command[self.command.index("--data") + 1])
        db_path = data / "dreaming-slp.sqlite"
        create = {"key":"create","version":0,"generation":1,
                  "payload":{"lead":"lead","supervisor":"super","objective":"fixture"}}
        action = "OwnerBrowserControlOverview"
        self.assertFalse(self.request(action,{"generation":1,"sequence":1,"storeInstance":"a"*32})["ok"])
        self.assertFalse(db_path.exists())
        self.assertTrue(self.request("CreateRun",create)["ok"])
        scope = {k:v for k,v in self.request("OwnerSnapshot",{"stopPreflight":True})["result"].items()
                 if k in ("generation","sequence","storeInstance")}
        store = Store(db_path, initialize=False)
        before = db_path.read_bytes()
        empty = self.request(action,scope)["result"]
        self.assertEqual((empty["state"],empty["assignedActor"],empty["nativeProcess"]),
                         ("NOT_CONFIGURED",0,"NOT_TESTED"))
        self.assertEqual(db_path.read_bytes(),before)
        browser = Browser(store,data/"isolated-browser")
        profile_owner = Principal("owner",frozenset({"browser.create@host/local"}))
        profile = browser.create_profile(profile_owner,host="local",allowed_origins=["https://fixture.example"])
        human = Principal("owner",frozenset({"browser.host@host/local","browser.open@profile/"+profile,
                                             "browser.control@profile/"+profile}))
        agent = Principal("agent",frozenset({"browser.input@profile/"+profile}))
        lease = browser.open_profile(human,profile=profile,host="local")
        site = "https://fixture.example/private-path?placeholder=private-query"
        a = browser.open_tab(agent,profile_lease=lease,native_target="private-target-1",run_id="R",url=site)
        browser.open_tab(agent,profile_lease=lease,native_target="private-target-2",run_id="R",url=site)
        browser.open_tab(agent,profile_lease=lease,native_target="private-target-3",run_id="foreign",url=site)
        browser.take_over(human,profile_lease=lease,tab_lease=a)
        before = db_path.read_bytes()
        view = self.request(action,scope)["result"]
        self.assertEqual(view,{**scope,"run":"R","source":"RECORDED_CONTROL_ONLY","state":"RECORDED",
                               "assignedActor":1,"ownerTakeover":1,"nativeProcess":"NOT_TESTED"})
        self.assertEqual(db_path.read_bytes(),before)
        self.assertEqual(self.request(action,{**scope,"sequence":2})["error"],"STALE_BROWSER_STATUS")
        self.assertEqual(self.request(action,{**scope,"storeInstance":"f"*32})["error"],"STORE_INSTANCE_CHANGED")
        self.command[self.command.index("--subject")+1] = "agent"
        self.assertEqual(self.request(action,scope)["error"],"SCOPE_DENIED")
