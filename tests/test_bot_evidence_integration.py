"""E05 portable integration slice: schedule, Bot, memory, skills, MCP and evidence."""
from hashlib import sha256
import hmac
import json
from secrets import token_bytes
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.automation import Daily, OwnedTarget
from dreaming_slp.kernel import Kernel
from dreaming_slp.mcp import LocalMcp, Tool
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.skills import package_digest
from dreaming_slp.store import Principal, Rejected, Store


_LOCAL_TOOL = r"""
import json
from pathlib import Path
import sys

name, log = sys.argv[1:]
for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    if method == "initialize":
        result = {"protocolVersion":request["params"]["protocolVersion"],"capabilities":{"tools":{}},
                  "serverInfo":{"name":"scoped-fixture","version":"1"}}
    elif method == "tools/list":
        result = {"tools":[{"name":"read","description":"local fixture",
                            "inputSchema":{"type":"object","properties":{},"additionalProperties":False}}]}
    elif method == "tools/call":
        assert request["params"] == {"name":"read","arguments":{}}
        with Path(log).open("a",encoding="utf-8") as out:
            out.write(name + "\n")
        result = {"content":[{"type":"text","text":"fixture " + name}]}
    else:
        continue
    print(json.dumps({"jsonrpc":"2.0","id":request["id"],"result":result}),flush=True)
"""


class BotEvidenceIntegration(unittest.TestCase):
    def test_one_wake_scopes_sources_and_tools_then_routes_evidence_to_review(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "db.sqlite"
            secret = token_bytes(32)  # Disposable input, never stored or printed.
            def resolver(ref):
                return secret if ref == "fixture:local" else None
            runtime = LocalRuntime(path,resolve_webhook_secret=resolver)
            actor = Principal("operator", frozenset({
                "bot.manage@bot/B", "bot.wake@bot/B", "wake@bot/B", "manage@trigger/timer",
                "collect@trigger/timer","claim@trigger/timer","dispatch@trigger/timer",
                "manage@trigger/fixture-hook","ingress@trigger/fixture-hook",
                "claim@trigger/fixture-hook","dispatch@trigger/fixture-hook",
            }))
            runtime.bots.create(actor,"B","Check a local fixture",budget=2,tools=["B.read"])
            aim = runtime.automation.save_schedule(actor,"timer","B",Daily("UTC",8,0),now=1700000000)[0].instant
            run = runtime.tick(actor,"timer",now=aim)["receipts"][0]["runId"]
            self.assertEqual(runtime.tick(actor,"timer",now=aim)["receipts"],[])
            scope = "run/"+run
            viewer = Principal("operator", frozenset({"bot.read@bot/B"}))
            wake_row, = runtime.bots.history(viewer, "B")["runs"]
            self.assertEqual(wake_row, {"run":run, "epoch":1, "wakeOrigin":"schedule"})
            self.assertEqual(runtime.bots.run_overview(runtime.store,viewer,"B",run), {
                "botId":"B","run":run,"wakeEpoch":1,"phase":"OPEN","sequence":1,
                "taskCount":0,"acceptedTaskCount":0,"evidenceRecorded":False,
            })

            memory_owner = Principal("curator",frozenset(f"memory.{x}@{s}" for s in ("bot/B","bot/Other")
                       for x in ("manage","read","write")) | frozenset(f"memory.source.{x}@source/{s}"
                       for s in ("B","Other") for x in ("manage","read")))
            for bot,content in (("B","fixture public hint"),("Other","fixture private hint")):
                runtime.memory.source(memory_owner,source_id=bot,scope="bot/"+bot,
                                      reference="fixture:"+bot,digest=sha256(bot.encode()).hexdigest())
                runtime.memory.ingest(memory_owner,scope="bot/"+bot,kind="semantic",subject="fixture",
                                       source_id=bot,content=content)
            bot_memory = Principal("B",frozenset({"memory.read@bot/B","memory.source.read@source/B"}))
            matches = runtime.memory.search(bot_memory,query="fixture",scopes=["bot/B","bot/Other"])
            self.assertEqual(matches["count"],1)
            self.assertNotIn("private hint",str(matches))

            scope_skill = "skills/project"
            actor_skill=lambda name,*grants: Principal(name,frozenset(x+"@"+scope_skill for x in grants))
            author = actor_skill("author","skill.register","skill.propose")
            reviewer = actor_skill("reviewer","skill.review","skill.inspect")
            promoter = actor_skill("operator","skill.promote")
            manifest = {"id":"guide","version":"1.0.0","source":"fixture","entry":"SKILL.md",
                        "resources":["SKILL.md"],"runtimes":["codex"],"requires":[],"dependencies":{},
                        "trust":"reviewed-source","license":"MIT"}
            files = {"SKILL.md":b"Use only the selected scoped fixture tool."}
            pin = package_digest(manifest,files)
            runtime.skills.register(author,"project",manifest,files,expected_digest=pin)
            proof = "c"*64
            proposal=runtime.skills.propose(author,"project","guide",pin,suite_digest=proof,objective="fixture")
            raw=runtime.skills.inspect_proposal(reviewer,"project",proposal)
            runtime.skills.review(reviewer,"project",proposal,suite_digest=proof,
                                  candidate_digest=pin,baseline_digest=raw["parent"],result_digest="d"*64,passed=True)
            runtime.skills.promote(promoter,"project",proposal)
            skill_peer=Principal("peer",frozenset({"skill.pin@"+scope_skill,"skill.load@"+scope_skill,"skill.use@"+scope}))
            self.assertEqual(runtime.skills.pin(skill_peer,"project",run,"guide",runtime="codex").digest,pin)
            self.assertEqual(runtime.skills.load_resource(skill_peer,"project",run,"guide","SKILL.md"),files["SKILL.md"])

            mcp_actor=lambda name,*grants: Principal(name,frozenset("mcp."+x+"@"+scope for x in grants))
            lead=mcp_actor("lead","manage")
            peer=mcp_actor("peer","discover","invoke")
            worker=mcp_actor("adapter","worker")
            fixture_dir = path.parent.resolve()
            traces={server:fixture_dir/(server + ".counter") for server in ("A","B")}

            def connect(server):
                return LocalMcp(server,[str(Path(sys.executable).resolve()),"-I","-u","-B","-c",_LOCAL_TOOL,
                                        server,str(traces[server])],directory=fixture_dir,read_tools=("read",))

            with connect("A") as server_a, connect("B") as server_b:
                a,=runtime.mcp.refresh_local(lead,scope,server_a,expected_version="1")
                b,=runtime.mcp.refresh_local(lead,scope,server_b,expected_version="1")
                runtime.mcp.grant(lead,scope,peer.subject,b,invoke=True)
                self.assertEqual([row["ref"] for row in runtime.mcp.discover(peer,scope,"read")],[b])
                with self.assertRaisesRegex(Rejected,"GRANT_DENIED"):
                    runtime.mcp.enqueue(peer,scope,a,"wrong",{})
                pending=runtime.mcp.enqueue(peer,scope,b,"read-one",{})
                with self.assertRaisesRegex(Rejected,"SERVER_BINDING_MISMATCH"):
                    runtime.mcp.dispatch_local(peer,worker,scope,pending["callId"],{},server_a)
                done=runtime.mcp.dispatch_local(peer,worker,scope,pending["callId"],{},server_b)
                self.assertEqual(done["status"],"completed")
                self.assertEqual(runtime.mcp.dispatch_local(peer,worker,scope,pending["callId"],{},server_b),done)
                result=LocalRuntime(path).mcp.result(peer,scope,pending["callId"])["output"]
                self.assertEqual(result,{"content":[{"type":"text","text":"fixture B"}]})
                output=result["content"][0]["text"]
                queued=runtime.mcp.enqueue(peer,scope,b,"queued-before-revoke",{})
                self.assertEqual(runtime.mcp.revoke(lead,scope,peer.subject,b.server,b.name),2)
                reopened_tools=LocalRuntime(path).mcp
                self.assertEqual(reopened_tools.discover(peer,scope,"read"),[])
                with self.assertRaisesRegex(Rejected,"^GRANT_DENIED$"):
                    reopened_tools.enqueue(peer,scope,b,"after-revoke",{})
                with self.assertRaisesRegex(Rejected,"^GRANT_DENIED$"):
                    reopened_tools.result(peer,scope,pending["callId"])
                self.assertEqual(reopened_tools.dispatch_local(
                    peer,worker,scope,queued["callId"],{},server_b)["status"],"denied")
            self.assertFalse(traces["A"].exists())
            self.assertEqual(traces["B"].read_text(encoding="utf-8").splitlines(),["B"])

            kernel=Kernel(runtime.store)
            seq=1
            def issue(name,action,**payload):
                nonlocal seq
                reply=kernel.command(Principal(name,frozenset({action+"@"+scope})),run,action,
                           {"version":seq,"generation":1,"key":str(seq),"payload":payload})
                seq=reply["sequence"]
                return reply
            lead_id="lead-"+run
            issue(lead_id,"AddTask",taskId="T",criteria=["verify"],contract={"goal":"check","scope":"fixture","output":"receipt"})
            issue(lead_id,"Assign",taskId="T",peer="peer",reviewer="reviewer",worktree="fixture-tree")
            issue("adapter","ConfirmNativeBinding",taskId="T",peer="peer",worktree="fixture-tree",provider="codex",thread="fixture-thread",attempt=1)
            digest=sha256(output.encode()).hexdigest()
            issue("peer","Handback",taskId="T",attempt=1,digest=digest,evidence=[pending["callId"]])
            issue("reviewer","Review",taskId="T",attempt=1,digest=digest,checks={"verify":True})
            result=issue(lead_id,"AcceptTask",taskId="T",attempt=1,digest=digest)
            self.assertEqual(result["data"]["status"],"ACCEPTED")
            run_reader=Principal("operator",frozenset({"read@"+scope,"bot.record@bot/B"}))
            def progress(**caller_body):
                from dreaming_slp.bridge import dispatch
                # Reopen the durable store for each projection, with no provider connection.
                return dispatch(Store(path),run_reader,{"schemaVersion":1,"stream":scope,
                                                        "operation":"GoalStatus","body":caller_body})
            self.assertEqual(progress()["status"],"NEEDS_VERIFICATION")
            self.assertEqual(progress()["gates"],[{"id":"integration","status":"NOT_VERIFIED"}])
            for provider_goal in ("completed","cleared","unavailable"):
                with self.subTest(provider_goal=provider_goal):
                    with self.assertRaisesRegex(Rejected,"VALIDATION"):
                        progress(providerGoal=provider_goal)
                    self.assertEqual(progress()["status"],"NEEDS_VERIFICATION")
                    self.assertEqual(progress()["sequence"],seq)
            with self.assertRaisesRegex(Rejected,"RUN_NOT_COMPLETED"):
                runtime.bots.record_result(run_reader,"B",run,[pending["callId"]])
            candidate=kernel._accepted_digest(runtime.store.snapshot(run_reader,scope)["state"])
            with self.assertRaisesRegex(Rejected,"RUN_VERIFICATION_REQUIRED"):
                issue(lead_id,"CompleteRun",candidate=candidate)
            with self.assertRaisesRegex(Rejected,"INDEPENDENT_VERIFIER_REQUIRED"):
                issue("peer","VerifyRun",candidate=candidate,checks={"integration":True},evidence=[pending["callId"]])
            issue("reviewer","VerifyRun",candidate=candidate,checks={"integration":False},evidence=[pending["callId"]])
            self.assertEqual(progress()["status"],"VERIFICATION_FAILED")
            self.assertEqual(progress()["gates"],[{"id":"integration","status":"FAIL"}])
            self.assertNotIn(pending["callId"],str(progress()))
            with self.assertRaisesRegex(Rejected,"RUN_VERIFICATION_REQUIRED"):
                issue(lead_id,"CompleteRun",candidate=candidate)
            issue("reviewer","VerifyRun",candidate=candidate,checks={"integration":True},evidence=[pending["callId"]])
            self.assertEqual(progress()["status"],"READY_FOR_LEAD")
            change, = runtime.mcp.register(lead,scope,"fixture-private-server",[
                Tool("fixture-private-method","test",dict(type="object",additionalProperties=False),"write")
            ],version="1")
            runtime.mcp.grant(lead,scope,peer.subject,change,invoke=True)
            open_write = runtime.mcp.enqueue(peer,scope,change,"fixture-private-key",{})["callId"]
            _, token = runtime.mcp.claim(peer,scope,open_write,{})
            self.assertEqual(progress()["status"],"WAITING_TOOL_WRITE")
            self.assertEqual(progress()["mcpWrites"],{"inFlight":1,"unresolved":0})
            with self.assertRaisesRegex(Rejected,"^RUN_MCP_WRITE_UNSETTLED$"):
                issue(lead_id,"CompleteRun",candidate=candidate)
            self.assertEqual(runtime.mcp.cancel(peer,scope,open_write)["status"],"cancel_pending")
            runtime.mcp.finish(worker,scope,open_write,token,outcome="cancelled")
            held = progress()
            self.assertEqual(held["status"],"NEEDS_EFFECT_RECONCILIATION")
            self.assertEqual(held["mcpWrites"],{"inFlight":0,"unresolved":1})
            for private in ("fixture-private-server","fixture-private-method","fixture-private-key",open_write):
                self.assertNotIn(private,repr(held))
            with self.assertRaisesRegex(Rejected,"^RUN_MCP_WRITE_UNSETTLED$"):
                issue(lead_id,"CompleteRun",candidate=candidate)
            instance = runtime.mcp.reconciliation_store(worker,scope,open_write)
            runtime.mcp.reconcile(worker,scope,open_write,applied=False,effect_receipt="fixture-no-write",
                                  expected_instance=instance)
            self.assertEqual(progress()["status"],"READY_FOR_LEAD")
            final=issue(lead_id,"CompleteRun",candidate=candidate)
            self.assertEqual(final["data"]["status"],"COMPLETED")
            self.assertEqual(progress()["status"],"COMPLETED")
            closed = runtime.bots.history(viewer, "B", panel_summary=True)
            self.assertEqual(closed["openRunCount"], 0)
            self.assertEqual(closed["runs"][0]["phase"], "COMPLETED")
            with self.assertRaisesRegex(Rejected,"^BOT_EVIDENCE_MISMATCH$"):
                runtime.bots.record_result(run_reader,"B",run,["unverified-ref"])
            with self.assertRaisesRegex(Rejected,"^BOT_EVIDENCE_MISMATCH$"):
                runtime.bots.record_result(run_reader,"B",run,[pending["callId"],"extra-ref"])
            runtime.bots.record_result(run_reader,"B",run,[pending["callId"]])

            runtime.bots.record_result(run_reader,"B",run,[pending["callId"]])  # exact replay
            published = runtime.bots.run_overview(runtime.store,viewer,"B",run)
            self.assertEqual((published["phase"],published["taskCount"],published["acceptedTaskCount"],
                              published["evidenceRecorded"]), ("COMPLETED",1,1,True))
            self.assertNotIn(pending["callId"],str(published))
            open_view=Principal(viewer.subject,viewer.grants | {"read@"+scope})
            from dreaming_slp.bots import Bots
            reopened=Bots(Store(path))
            self.assertEqual(reopened.history(open_view,"B")["runs"][0]["evidence"],[pending["callId"]])
            self.assertNotIn("evidence",reopened.history(viewer,"B")["runs"][0])

            # An independently authenticated local delivery may wake the same
            # Bot once, but its replay cannot inherit the schedule Run.
            trigger = "fixture-hook"
            at = aim + 10
            runtime.automation.save_webhook(actor,trigger,"B","marker.ready","fixture:local",now=at)
            target = OwnedTarget(actor.subject,"B","webhook",1)
            body = json.dumps({"id":"synthetic-fixture","type":"marker.ready","version":1}).encode()
            signature = "v1="+hmac.new(secret,f"dreaming-slp-webhook-v1\n{trigger}\n{at}\n".encode()+body,sha256).hexdigest()
            pending_hook = runtime.automation.receive_webhook(
                actor,trigger,body,signed_at=at,signature=signature,now=at,expected_target=target)
            after_reopen=LocalRuntime(path,resolve_webhook_secret=resolver)
            delivered,=after_reopen.drain_webhook(actor,trigger,"B",now=at,expected_target=target)
            replay=after_reopen.automation.receive_webhook(
                actor,trigger,body,signed_at=at,signature=signature,now=at+1,expected_target=target)
            self.assertEqual(replay,delivered)
            self.assertEqual(delivered["wakeId"],pending_hook["wakeId"])
            self.assertEqual(after_reopen.drain_webhook(actor,trigger,"B",now=at+1,expected_target=target),[])
            hook_run = delivered["runId"]
            self.assertNotEqual(hook_run,run)
            expected={run:("schedule","COMPLETED"),hook_run:("webhook","OPEN")}
            reads=after_reopen.bots.history(viewer,"B",panel_summary=True)
            self.assertEqual((reads["runCount"],reads["consumed"]),(2,2))
            self.assertEqual({row["run"]:(row["wakeOrigin"],row["phase"]) for row in reads["runs"]},expected)
            self.assertEqual(after_reopen.skills.load_resource(skill_peer,"project",run,"guide","SKILL.md"),files["SKILL.md"])
            read_other=Principal("Other",frozenset({"memory.read@bot/Other","memory.source.read@source/Other"}))
            self.assertEqual(after_reopen.memory.search(read_other,query="public hint",scopes=["bot/B","bot/Other"])["count"],0)
            self.assertEqual(traces["B"].read_text(encoding="utf-8").splitlines(),["B"])
