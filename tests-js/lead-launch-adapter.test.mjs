import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import test from 'node:test';

import {launchLeadOnce} from '../orca/worker/lead-launch-adapter.mjs';

const plan={run:'R',generation:1,lead:'lead',launchId:'launch-id',runtimeId:'fixture-runtime',
  projectId:'project',workspaceId:'identity:workspace',agent:'codex',hostId:'local'};
const workspace={id:plan.workspaceId,hostId:'local',projectId:plan.projectId,kind:'worktree'};
const agent={terminalId:'terminal-artifact',sessionId:'session-artifact',agent:'codex'};
const result = status => ({status});
const shell = `
import sys,json
from pathlib import Path
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Store,Principal,Rejected
from dreaming_slp.orca_launches import OrcaLaunchIntent,OrcaLeadLaunch,OrcaLaunchRegistry
verb=sys.argv[1]
store=Store(Path(sys.argv[2]))
arg=json.loads(sys.argv[3])
run=arg["run"]
stamp=OrcaLaunchRegistry(store)
owner=Principal("owner",frozenset({f"CreateRun@run/{run}",f"orca.launch.focus@run/{run}"}))
host=Principal("host",frozenset({f"orca.launch.record@run/{run}","orca.launch.record@host/local"}))
core=("run","generation","lead","launchId","runtimeId")
try:
    if verb=="init":
        output=Kernel(store).command(owner,run,"CreateRun",{"version":0,"generation":1,"key":"init",
            "payload":{"lead":arg["lead"],"objective":"fixture","supervisor":"supervisor"}})
    elif verb=="resolve":
        selection=stamp.resolve(owner,run,arg["runtimeId"])
        output=selection.focus_binding() if selection else None
    elif verb=="register":
        output=stamp.register(host,OrcaLeadLaunch(*(arg[k] for k in
            (*core,"workspaceId","terminalId","sessionId"))))
    else:
        intent=OrcaLaunchIntent(*(arg[k] for k in (*core,"projectId","workspaceId","agent")))
        if verb=="begin": output=stamp.begin(host,intent)
        elif verb=="acknowledge": output=stamp.acknowledge(host,intent,arg["terminalId"])
        elif verb=="read": output=stamp.launch_ack(host,intent)
        else: raise AssertionError(verb)
    print(json.dumps({"output":output}))
except Rejected as e:
    print(json.dumps({"error":str(e)}))
`;

async function journalFixture(t) {
  const dir=await mkdtemp(join(tmpdir(),'orca-lead-adapter-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  const run=(verb,body=plan)=>{
    const output=JSON.parse(execFileSync(process.env.TEST_PYTHON??'python',['-B','-c',shell,verb,
      join(dir,'fixture.sqlite'),JSON.stringify(body)],{encoding:'utf8',timeout:10000}));
    if (output.error) throw new Error(output.error);
    return output.output;
  };
  run('init');
  const reopen=()=>({begin:target=>run('begin',target),readAck:target=>run('read',target),
    acknowledge:(target,terminalId)=>run('acknowledge',{...target,terminalId}),
    register:binding=>run('register',binding)});
  return {reopen,resolve:()=>run('resolve')};
}

function host({launch=()=>({terminalId:agent.terminalId}),list=()=>[agent],workspaces=()=>[workspace],
  enabled=true}={}) {
  const calls=[];
  return {calls,api:{major:1,minor:10},host:{has:method=>method!=='agent.launch'||enabled,
    async call(method,body) {
      calls.push([method,body]);
      if (method==='agent.launch') return launch();
      if (method==='agents.list') return {agents:list()};
      if (method==='workspace.list') return {workspaces:workspaces(),truncated:false};
      throw new Error('unexpected operation');
    }}};
}

test('one no-prompt launch; restart reads recorded ACK and registers only its exact pane',async t=>{
  const file=await journalFixture(t);
  const orca=host({list:()=>[]});
  assert.deepEqual(await launchLeadOnce(orca,{...plan,prompt:'not forwarded'},{journal:file.reopen(),resolvePlan:()=>plan}),
    result('ACK_RECORDED_UNVERIFIED'));
  assert.deepEqual(orca.calls.filter(([method])=>method==='agent.launch'),
    [['agent.launch',{workspaceId:plan.workspaceId,agent:plan.agent}]]);
  assert.equal(file.resolve(),null);
  const reopened=host({enabled:false});
  assert.deepEqual(await launchLeadOnce(reopened,plan,{journal:file.reopen(),resolvePlan:()=>plan}),
    result('PANE_BINDING_RECORDED'));
  assert.ok(reopened.calls.every(([method])=>method!=='agent.launch'));
  assert.equal(file.resolve().sessionId,agent.sessionId);
});

test('lost terminal acknowledgement cannot trigger launch again or discover another pane',async t=>{
  const file=await journalFixture(t);
  const orca=host({launch:()=>{throw new Error('private transport details');}});
  assert.deepEqual(await launchLeadOnce(orca,plan,{journal:file.reopen(),resolvePlan:()=>plan}),
    result('SEND_UNCERTAIN'));
  const reopened=host();
  assert.deepEqual(await launchLeadOnce(reopened,plan,{journal:file.reopen(),resolvePlan:()=>plan}),
    result('SEND_UNCERTAIN'));
  assert.ok(reopened.calls.every(([method])=>method!=='agent.launch'&&method!=='agents.list'));
  assert.equal(file.resolve(),null);
});

test('host and plan are rechecked after claim; old generation never starts an agent',async t=>{
  const file=await journalFixture(t);
  const journal=file.reopen();
  let current=plan;
  const begin=journal.begin;
  journal.begin=target=>{
    const outcome=begin(target);
    current={...target,generation:2};
    return outcome;
  };
  const orca=host();
  assert.deepEqual(await launchLeadOnce(orca,plan,{journal,resolvePlan:()=>current}),result('CLAIMED_NOT_SENT'));
  assert.ok(orca.calls.every(([method])=>method!=='agent.launch'));
  const remote=host({workspaces:()=>[{...workspace,hostId:'ssh:other'}]});
  assert.deepEqual(await launchLeadOnce(remote,plan,{journal:file.reopen(),resolvePlan:()=>plan}),result('UNAVAILABLE'));
  assert.ok(remote.calls.every(([method])=>method!=='agent.launch'));
});
