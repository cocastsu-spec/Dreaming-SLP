import json
from pathlib import Path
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

    def test_real_process_roundtrip_and_reopen(self):
        create = {"key": "create", "version": 0, "generation": 1,
                  "payload": {"lead": "lead", "supervisor": "supervisor", "objective": "Kiểm thử"}}
        first = self.request("CreateRun", create)
        self.assertTrue(first["ok"])
        self.assertEqual(self.request("CreateRun", create), first)
        self.assertEqual(self.request("Snapshot", {})["result"]["state"]["objective"], "Kiểm thử")
        self.assertEqual(len(self.request("Events", {"after": 0})["result"]), 1)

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
