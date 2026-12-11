from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest import TestCase

from dreaming_slp.automation import OwnedTarget
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal, Rejected
from dreaming_slp.webhook_ingress import PATH, bind_loopback
from scripts.stage_orca import stage


class LoopbackWebhookTests(TestCase):
    now = 1780000000
    secret = b"synthetic-webhook-key" * 2
    rotated_secret = b"synthetic-rotated-key" * 2
    body = b'{"id":"private-fixture-event","type":"note.created","version":1}'
    trigger = "hook"
    target = OwnedTarget("owner", "bot", "webhook", 1)
    ingress = Principal("ingress", frozenset({"ingress@trigger/hook"}))
    dispatcher = Principal("worker", frozenset({"claim@trigger/hook","dispatch@trigger/hook",
                                               "wake@bot/bot","bot.wake@bot/bot"}))

    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db = Path(root.name)/"slp.sqlite"
        self.runtime = LocalRuntime(self.db,
                                    resolve_webhook_secret={
                                        "vault:fixture": self.secret,
                                        "vault:rotated": self.rotated_secret,
                                    }.get)
        owner = Principal("owner", frozenset({"bot.manage@bot/bot","manage@trigger/hook","wake@bot/bot"}))
        self.runtime.bots.create(owner,"bot","Local fixture")
        self.runtime.automation.save_webhook(owner,"hook","bot","note.created","vault:fixture",now=self.now)

    def run_server(self, target=None):
        server = bind_loopback(self.runtime.automation,self.ingress,self.trigger,
                               target or self.target,clock=lambda:self.now)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        serving = Thread(target=server.serve_forever,kwargs={"poll_interval":0.025})
        serving.start()
        self.addCleanup(server.server_close)
        self.addCleanup(serving.join, 5)
        self.addCleanup(server.shutdown)
        return server

    def send(self, server, *, signature=None, headers=None, secret=None):
        key = f"dreaming-slp-webhook-v1\n{self.trigger}\n{self.now}\n".encode()
        sign = "v1=" + hmac.new(secret if secret is not None else self.secret,key+self.body,hashlib.sha256).hexdigest()
        client = HTTPConnection(*server.server_address,timeout=4)
        try:
            client.request("POST",PATH,self.body,{
                "Content-Type":"application/json","X-Dreaming-Signed-At":str(self.now),
                "X-Dreaming-Signature": signature or sign, **(headers or {}),
            })
            reply = client.getresponse()
            return reply.status, json.loads(reply.read())
        finally:
            client.close()

    def test_signed_ack_precedes_drain_and_replay_binds_same_single_wake(self):
        server = self.run_server()
        status, denial = self.send(server,signature="v1="+"0"*64)
        self.assertEqual((status,denial),(403,{"error":"AUTH_DENIED"}))
        self.assertEqual(self.runtime.drain_webhook(self.dispatcher,"hook","bot",now=self.now,
                                                    expected_target=self.target),[])
        self.assertEqual(self.send(server,headers={"Origin":"http://fixture.invalid"})[0],400)
        status, pending = self.send(server)
        self.assertEqual((status,pending["status"]),(202,"pending"))
        self.assertEqual(set(pending),{"status","wakeId"})
        with self.runtime.store.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT run_id FROM automation_occurrences").fetchone()[0],None)
        receipt, = self.runtime.drain_webhook(self.dispatcher,"hook","bot",now=self.now,
                                              expected_target=self.target)
        self.assertEqual(receipt["wakeId"],pending["wakeId"])
        status, replay = self.send(server)
        self.assertEqual((status,replay),(200,{"status":"woken","wakeId":pending["wakeId"]}))
        self.assertEqual(self.runtime.drain_webhook(self.dispatcher,"hook","bot",now=self.now,
                                                    expected_target=self.target),[])
        self.assertNotIn("private-fixture-event",json.dumps(replay))

    def test_header_size_and_target_are_fail_closed(self):
        server = self.run_server(OwnedTarget("owner","other","webhook",1))
        self.assertEqual(self.send(server),(409,{"error":"DELIVERY_REFUSED"}))
        for lengths, expected in ((("65537",),413), (("1","2"),400)):
            with self.subTest(lengths=lengths):
                client = HTTPConnection(*server.server_address,timeout=4)
                try:
                    client.putrequest("POST",PATH)
                    client.putheader("Content-Type","application/json")
                    for size in lengths:
                        client.putheader("Content-Length",size)
                    client.endheaders()
                    reply = client.getresponse()
                    self.assertEqual((reply.status,json.loads(reply.read())),(expected,{"error":"INVALID_DELIVERY"}))
                finally:
                    client.close()
        self.assertEqual(self.runtime.drain_webhook(self.dispatcher,"hook","bot",now=self.now,
                                                    expected_target=self.target),[])

    def test_binding_cannot_deliver_into_replacement_store(self):
        server = self.run_server()
        with self.runtime.store.transaction() as db:
            db.execute("UPDATE store_identity SET nonce=? WHERE slot=1",("a"*32,))
        self.assertEqual(self.send(server),(409,{"error":"DELIVERY_REFUSED"}))
        self.assertEqual(self.runtime.drain_webhook(self.dispatcher,"hook","bot",now=self.now,
                                                    expected_target=self.target),[])

    def test_rotation_requires_rebinding_and_does_not_revive_an_old_receipt(self):
        old = self.run_server()
        status, pending = self.send(old)
        self.assertEqual((status,pending["status"]),(202,"pending"))
        owner = Principal("owner",frozenset({"bot.manage@bot/bot","manage@trigger/hook"}))
        with self.runtime.store.read_snapshot() as db:
            instance = self.runtime.store.instance(db)
        self.now += 1
        rotated = self.runtime.automation.rotate_webhook_reference(
            owner,"hook","bot","vault:rotated",now=self.now,
            expected_generation=1,expected_instance=instance)
        self.assertEqual(rotated["suppressedCount"],1)
        self.assertEqual(self.send(old,secret=self.rotated_secret),(409,{"error":"DELIVERY_REFUSED"}))

        target = OwnedTarget("owner","bot","webhook",rotated["generation"])
        current = self.run_server(target)
        self.assertEqual(self.send(current),(403,{"error":"AUTH_DENIED"}))
        self.assertEqual(self.send(current,secret=self.rotated_secret),
                         (200,{"status":"suppressed","wakeId":pending["wakeId"]}))
        self.assertEqual(self.runtime.drain_webhook(self.dispatcher,"hook","bot",now=self.now,
                                                    expected_target=target),[])
        self.body = b'{"id":"new-fixture-event","type":"note.created","version":1}'
        status, new = self.send(current,secret=self.rotated_secret)
        self.assertEqual((status,new["status"]),(202,"pending"))
        self.assertNotEqual(new["wakeId"],pending["wakeId"])
        receipt, = self.runtime.drain_webhook(self.dispatcher,"hook","bot",now=self.now,
                                              expected_target=target)
        self.assertEqual(receipt["wakeId"],new["wakeId"])

    def test_binding_rejects_unscoped_actor_or_non_webhook_target(self):
        with self.assertRaises(Rejected):
            bind_loopback(self.runtime.automation,Principal("other",frozenset()),"hook",self.target)
        with self.assertRaises(ValueError):
            bind_loopback(self.runtime.automation,self.ingress,"hook",OwnedTarget("owner","bot","schedule",1))


    def test_staged_ingress_process_restart_replays_the_original_receipt(self):
        child_code = """
from pathlib import Path
import sys
package, db, instant = sys.argv[1:]
sys.path.insert(0, package)
from dreaming_slp.automation import OwnedTarget
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal
from dreaming_slp import webhook_ingress
assert Path(webhook_ingress.__file__).resolve().is_relative_to(Path(package))
runtime = LocalRuntime(Path(db), resolve_webhook_secret=lambda ref:
                       b"synthetic-webhook-key" * 2 if ref=="vault:fixture" else None)
actor = Principal("ingress", frozenset({"ingress@trigger/hook"}))
with webhook_ingress.bind_loopback(runtime.automation, actor, "hook",
        OwnedTarget("owner","bot","webhook",1), clock=lambda:int(instant)) as server:
    server.timeout = 8
    print(server.server_port, flush=True)
    server.handle_request()
"""
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            scratch = root / "data"
            scratch.mkdir(mode=0o700)
            stage(root/"plugin",scratch,Path(sys.executable))
            packaged = root / "plugin" / "runtime"
            self.assertTrue((packaged / "dreaming_slp" / "webhook_ingress.py").is_file())

            def one():
                command = [sys.executable,"-I","-B","-X","utf8","-c",child_code,
                           str(packaged),str(self.db.resolve()),str(self.now)]
                with subprocess.Popen(command, cwd=scratch, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
                    with ThreadPoolExecutor(max_workers=1) as reader:
                        try:
                            port_text = reader.submit(child.stdout.readline).result(timeout=12)
                            digits = port_text.strip()
                            self.assertTrue(digits.isdigit() and 1 <= len(digits) <= 5)
                            port = int(port_text)
                            self.assertTrue(0 < port <= 65535)
                            reply = self.send(SimpleNamespace(server_address=("127.0.0.1",port)))
                            self.assertEqual(child.wait(timeout=10),0)
                            return reply
                        finally:
                            if child.poll() is None:
                                child.kill()
                                child.wait(timeout=5)

            status, pending = one()
            self.assertEqual((status,pending["status"]),(202,"pending"))
            restarted = LocalRuntime(self.db)
            receipt, = restarted.drain_webhook(self.dispatcher,"hook","bot",now=self.now,
                                               expected_target=self.target)
            self.assertEqual(receipt["wakeId"],pending["wakeId"])
            self.assertEqual(one(),(200,{"wakeId":pending["wakeId"],"status":"woken"}))
            self.assertEqual(restarted.drain_webhook(self.dispatcher,"hook","bot",now=self.now,
                                                    expected_target=self.target),[])
            with restarted.store.read_snapshot() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM aggregates WHERE stream LIKE 'run/%'").fetchone()[0],1)
