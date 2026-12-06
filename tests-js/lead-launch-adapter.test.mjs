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
async function journalFixture(t) {
  const dir=await mkdtemp(join(tmpdir(),'orca-lead-adapter-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  const owner=['--subject','owner','--grant','CreateRun@run/R','--grant','orca.launch.focus@run/R'];
  const adapter=['--subject','host','--grant','orca.launch.record@run/R','--grant','orca.launch.record@host/local'];
  const run=(actor,operation,body,stream='run/R')=>{
    const payload=JSON.stringify({schemaVersion:1,stream,operation,body})+'\n';
    const output=JSON.parse(execFileSync(process.env.TEST_PYTHON??'python',[
      '-B','-E','-s','-X','utf8','-m','dreaming_slp.bridge','--data',dir,...actor,
    ],{input:payload,encoding:'utf8',timeout:10000}));
    if (!output.ok) throw new Error(output.error);
    return output.result;
  };
  run(owner,'CreateRun',{version:0,generation:1,key:'init',
    payload:{lead:plan.lead,objective:'fixture',supervisor:'supervisor'}});
  const reopen=()=>({
    begin:target=>run(adapter,'OrcaLeadBegin',target),
    readAck:target=>run(adapter,'OrcaLeadReadAck',target),
    acknowledge:(target,terminalId)=>run(adapter,'OrcaLeadAcknowledge',{...target,terminalId}),
    register:binding=>run(adapter,'OrcaLeadRegister',binding),
  });
  return {reopen,resolve:()=>run(owner,'OrcaLeadResolve',{runtimeId:plan.runtimeId}),
    owner,adapter,run};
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

test('trusted stdio requires both scopes and exact local identity before recording',async t=>{
  const file=await journalFixture(t);
  const begin='OrcaLeadBegin';
  assert.throws(()=>file.run(file.owner,begin,plan),/^Error: SCOPE_DENIED$/);
  assert.throws(()=>file.run(file.adapter.slice(0,4),begin,plan),/^Error: SCOPE_DENIED$/);
  assert.throws(()=>file.run(file.adapter,begin,{...plan,run:'other'}),/^Error: SCOPE_DENIED$/);
  assert.throws(()=>file.run(file.adapter,begin,plan,'run/other'),/^Error: SCOPE_DENIED$/);
  assert.throws(()=>file.run(file.adapter,begin,{...plan,hostId:'remote'}),/^Error: SCOPE_DENIED$/);
  assert.throws(()=>file.run(file.adapter,begin,{...plan,prompt:'unapproved'}),/^Error: VALIDATION$/);
  const {projectId,agent:unused,...binding}=plan;
  assert.throws(()=>file.reopen().register({...binding,terminalId:agent.terminalId,sessionId:agent.sessionId}),
    /^Error: ORCA_LAUNCH_ACK_MISMATCH$/);
  const notOwner=['--subject','foreign','--grant','orca.launch.focus@run/R'];
  assert.throws(()=>file.run(notOwner,'OrcaLeadResolve',{runtimeId:plan.runtimeId}),/^Error: SCOPE_DENIED$/);
  assert.equal(file.reopen().begin(plan),'SEND_ONCE');
});
