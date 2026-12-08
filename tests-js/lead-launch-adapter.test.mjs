import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdir,mkdtemp,realpath,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import test from 'node:test';

import {launchLeadOnce} from '../orca/worker/lead-launch-adapter.mjs';
import {createLocalLeadController,register} from '../orca/worker/main.mjs';

const plan={run:'R',generation:1,lead:'lead',launchId:'launch-id',runtimeId:'fixture-runtime',
  projectId:'project',workspaceId:'identity:workspace',agent:'codex',hostId:'local'};
const workspace={id:plan.workspaceId,hostId:'local',projectId:plan.projectId,kind:'worktree'};
const agent={terminalId:'terminal-artifact',sessionId:'session-artifact',agent:'codex'};
const result = status => ({status});
async function journalFixture(t, ownerSubject = 'owner') {
  const dir=await mkdtemp(join(tmpdir(),'orca-lead-adapter-'));
  t.after(()=>rm(dir,{recursive:true,force:true}));
  const owner=['--subject',ownerSubject,'--grant','CreateRun@run/R','--grant','orca.launch.focus@run/R'];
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
  const storeRead=[...owner,'--grant','read@run/R'];
  const storeInstance=run(storeRead,'OwnerSnapshot',{stopPreflight:true}).storeInstance;
  const rotateStoreIdentity=()=>execFileSync(process.env.TEST_PYTHON??'python',[
    '-B','-E','-s','-c',
    "import pathlib,sqlite3,sys,uuid; p=next(pathlib.Path(sys.argv[1]).glob('*.sqlite')); db=sqlite3.connect(p); db.execute('UPDATE store_identity SET nonce=?',(uuid.uuid4().hex,)); db.commit(); db.close()",
    dir,
  ]);
  const reopen=()=>({
    begin:target=>run(adapter,'OrcaLeadBegin',target),
    readAck:target=>run(adapter,'OrcaLeadReadAck',target),
    acknowledge:(target,terminalId)=>run(adapter,'OrcaLeadAcknowledge',{...target,terminalId}),
    register:binding=>run(adapter,'OrcaLeadRegister',binding),
  });
  const python=execFileSync(process.env.TEST_PYTHON??'python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  return {cfg:{python,source:process.cwd(),data:dir},reopen,resolve:()=>run(owner,'OrcaLeadResolve',{runtimeId:plan.runtimeId}),
    owner,adapter,run,storeInstance,rotateStoreIdentity};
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
      if (method==='terminal.focus') return {focused:true};
      if (method==='workspace.readContext') return {workspaceId:workspace.id,terminals:[{id:agent.terminalId}]};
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

test('local controller launches then focuses exact pane, but a prepared control cannot cross runtime',async t=>{
  const file=await journalFixture(t);
  const orca=host();
  let authority={run:plan.run,hostId:'local',owner:'owner',hostSubject:'daemon',runtimeId:plan.runtimeId,storeInstance:file.storeInstance,plan};
  const lookup=run=>run===authority.run ? authority : null;
  const first=createLocalLeadController(orca,file.cfg,lookup);
  assert.deepEqual(await first.launch({run:'R',runtimeId:plan.runtimeId}),result('UNAVAILABLE'));
  assert.deepEqual(orca.calls,[]);
  assert.deepEqual(await first.launch('R'),result('PANE_BINDING_RECORDED'));
  const restarted=createLocalLeadController(orca,file.cfg,lookup);
  assert.deepEqual(await restarted.launch('R'),result('PANE_BINDING_RECORDED'));
  assert.equal(orca.calls.filter(([operation])=>operation==='agent.launch').length,1);
  const jump=await restarted.prepareFocus('R');
  assert.equal(typeof jump,'function');
  assert.deepEqual(await jump(),{status:'WORKSPACE_CONFIRMED',exactPaneReadback:'NOT_AVAILABLE'});
  assert.equal(orca.calls.filter(([operation])=>operation==='terminal.focus').length,1);
  authority={...authority,runtimeId:'replacement-runtime'};
  assert.deepEqual(await jump(),{status:'UNAVAILABLE',exactPaneReadback:'NOT_AVAILABLE'});
  assert.equal(await restarted.prepareFocus('R'),null);
  assert.equal(orca.calls.filter(([operation])=>operation==='terminal.focus').length,1);
});

test('local controller refuses remote or unverified scopes before asking Orca to launch',async t=>{
  const file=await journalFixture(t);
  const orca=host();
  const exact={run:'R',hostId:'local',owner:'owner',hostSubject:'daemon',runtimeId:plan.runtimeId,
    storeInstance:file.storeInstance,plan};
  const denied=[
    null,
    {...exact,storeInstance:undefined},
    {...exact,hostId:'remote'},
    {...exact,runtimeId:'other-runtime'},
    {...exact,run:'neighbor'},
    {...exact,owner:'wrong-owner'},
  ];
  for(const scope of denied){
    const local=createLocalLeadController(orca,file.cfg,()=>scope);
    assert.deepEqual(await local.launch('R'),result('UNAVAILABLE'));
    assert.equal(await local.prepareFocus('R'),null);
  }
  assert.deepEqual(orca.calls,[]);
});

test('panel can offer an already-bound Lead only through trusted local host authority',async t=>{
  const file=await journalFixture(t,'human');
  const orca=host();
  let authority={run:'R',hostId:'local',owner:'human',hostSubject:'host',runtimeId:plan.runtimeId,storeInstance:file.storeInstance,plan};
  const lookup=run=>run==='R' ? authority : null;
  const routes=new Map();
  orca.panels={handle:(key,callback)=>routes.set(key,callback)};
  orca.storage={get:key=>key==='portable.runs.v1' ? ['R'] : null};
  const context={panel:{surface:'panel',contributionId:'slp-control'}};
  const panel=(name,input,ctx=context)=>routes.get('dreaming.'+name)(input,ctx);
  register(orca,file.cfg);
  const snapshot=await panel('snapshot',{run:'R'});
  const scope={run:'R',generation:1,storeInstance:snapshot.storeInstance};
  assert.deepEqual(await panel('leadFocusStatus',scope),{status:'HOST_UNCONFIGURED'});
  assert.equal(orca.calls.length,0);
  register(orca,file.cfg,{readLeadAuthority:lookup});
  assert.deepEqual(await panel('leadFocusStatus',scope),{status:'LEAD_UNVERIFIED'});
  assert.equal(orca.calls.length,0);
  const controller=createLocalLeadController(orca,file.cfg,lookup);
  assert.deepEqual(await controller.launch('R'),{status:'PANE_BINDING_RECORDED'});
  const request=async()=>{
    const offer=await panel('leadFocusStatus',scope);
    assert.equal(offer.status,'BOUND');
    assert.deepEqual(Object.keys(offer).sort(),['status','token']);
    return {...scope,token:offer.token};
  };
  const prepared=await request();
  await assert.rejects(panel('focusLead',{...prepared,terminalId:'foreign'}),/SCOPE_DENIED/);
  await assert.rejects(panel('leadFocusStatus',{...scope,run:'other'}),/SCOPE_DENIED/);
  const superseding=await request();
  assert.deepEqual(await panel('focusLead',prepared),{status:'OFFER_UNAVAILABLE'});
  assert.deepEqual(await panel('focusLead',superseding),{status:'WORKSPACE_CONFIRMED',exactPaneReadback:'NOT_AVAILABLE'});
  assert.deepEqual(await panel('focusLead',superseding),{status:'OFFER_UNAVAILABLE'});
  assert.deepEqual(orca.calls.filter(([method])=>method==='terminal.focus'),
    [['terminal.focus',{terminalId:agent.terminalId}]]);
  const stale=await request();
  authority={...authority,runtimeId:'changed'};
  assert.equal((await panel('focusLead',stale)).status,'UNAVAILABLE');
  assert.equal(orca.calls.filter(([method])=>method==='terminal.focus').length,1);
  assert.equal(orca.calls.filter(([method])=>method==='agent.launch').length,1);
});

test('reopened controller binds focus to the project in the durable vendor ACK',async t=>{
  const file=await journalFixture(t);
  const lookup=()=>({run:'R',hostId:'local',owner:'owner',hostSubject:'daemon',runtimeId:plan.runtimeId,storeInstance:file.storeInstance,plan});
  const started=host();
  assert.deepEqual(await createLocalLeadController(started,file.cfg,lookup).launch('R'),result('PANE_BINDING_RECORDED'));
  assert.equal(file.run(file.owner,'OrcaLeadResolve',{runtimeId:plan.runtimeId,requireAck:true}).projectId,plan.projectId);

  let projectId='other-project';
  const reopened=host({workspaces:()=>[{...workspace,projectId}]});
  const focus=await createLocalLeadController(reopened,file.cfg,lookup).prepareFocus('R');
  assert.equal(typeof focus,'function');
  assert.deepEqual(await focus(),{status:'UNAVAILABLE',exactPaneReadback:'NOT_AVAILABLE'});
  assert.deepEqual(reopened.calls,[['workspace.list',{}]]);
  projectId=plan.projectId;
  assert.deepEqual(await focus(),{status:'WORKSPACE_CONFIRMED',exactPaneReadback:'NOT_AVAILABLE'});
  assert.equal(reopened.calls.filter(([method])=>method==='terminal.focus').length,1);
});

test('trusted adapter cannot carry a Lead launch offer across a replacement store',async t=>{
  const file=await journalFixture(t);
  const orca=host();
  const authority={run:'R',hostId:'local',owner:'owner',hostSubject:'daemon',
    runtimeId:plan.runtimeId,storeInstance:file.storeInstance,plan};
  const controller=createLocalLeadController(orca,file.cfg,()=>authority);
  file.rotateStoreIdentity();
  assert.deepEqual(await controller.launch('R'),result('UNAVAILABLE'));
  assert.equal(await controller.prepareFocus('R'),null);
  assert.deepEqual(orca.calls,[]);
  assert.throws(()=>file.run(file.adapter,'OrcaLeadBegin',{...plan,storeInstance:file.storeInstance}),
    /^Error: STORE_INSTANCE_CHANGED$/);
  assert.throws(()=>file.run(file.adapter,'OrcaLeadBegin',{...plan,storeInstance:null}),
    /^Error: VALIDATION$/);
  assert.equal(file.reopen().begin(plan),'SEND_ONCE');
});

test('a vendor ACK arriving after replacement cannot bind or cause a second Lead launch',async t=>{
  const file=await journalFixture(t);
  const orca=host({launch:()=>{
    file.rotateStoreIdentity();
    return {terminalId:agent.terminalId};
  }});
  const authority={run:'R',hostId:'local',owner:'owner',hostSubject:'daemon',
    runtimeId:plan.runtimeId,storeInstance:file.storeInstance,plan};
  const controller=createLocalLeadController(orca,file.cfg,()=>authority);
  assert.deepEqual(await controller.launch('R'),result('SEND_UNCERTAIN'));
  assert.deepEqual(await controller.launch('R'),result('UNAVAILABLE'));
  assert.equal(await controller.prepareFocus('R'),null);
  assert.equal(orca.calls.filter(([k])=>k==='agent.launch').length,1);
  assert.equal(orca.calls.filter(([k])=>k==='agents.list').length,0);
});

test('trusted panel Lead launch consumes only its exact single-use offer and cannot pick an agent',async t=>{
  const file=await journalFixture(t,'human');
  const orca=host();
  let authority={run:'R',hostId:'local',owner:'human',hostSubject:'host',
    runtimeId:plan.runtimeId,storeInstance:file.storeInstance,plan};
  const routes=new Map();
  orca.panels={handle:(key,callback)=>routes.set(key,callback)};
  orca.storage={get:key=>key==='portable.runs.v1' ? ['R'] : null};
  const context={panel:{surface:'panel',contributionId:'slp-control'}};
  const call=(name,input)=>routes.get('dreaming.'+name)(input,context);
  register(orca,file.cfg);
  const scope={run:'R',storeInstance:file.storeInstance,generation:1,sequence:1};
  assert.deepEqual(await call('prepareLeadLaunch',scope),result('HOST_UNCONFIGURED'));
  register(orca,file.cfg,{readLeadAuthority:run=>run==='R' ? authority : null});
  const prepared=await call('prepareLeadLaunch',scope);
  assert.equal(prepared.status,'READY');
  assert.equal(orca.calls.length,0);
  await assert.rejects(call('launchLead',{...scope,token:prepared.token,agent:'foreign'}),/SCOPE_DENIED/);
  assert.deepEqual(await call('launchLead',{...scope,token:prepared.token,sequence:2}),result('OFFER_UNAVAILABLE'));
  authority={...authority,plan:{...plan,launchId:'another-intent'}};
  assert.deepEqual(await call('launchLead',{...scope,token:prepared.token}),result('UNAVAILABLE'));
  assert.ok(orca.calls.every(([method])=>method!=='agent.launch'));
  authority={...authority,plan};
  const next=await call('prepareLeadLaunch',scope);
  assert.equal(next.status,'READY');
  assert.deepEqual(await call('launchLead',{...scope,token:next.token}),result('PANE_BINDING_RECORDED'));
  assert.deepEqual(await call('launchLead',{...scope,token:next.token}),result('OFFER_UNAVAILABLE'));
  assert.deepEqual(orca.calls.filter(([method])=>method==='agent.launch'),
    [['agent.launch',{workspaceId:plan.workspaceId,agent:plan.agent}]]);
});

test('losing the current launch plan during final ACK read cannot register the pane',async t=>{
  const file=await journalFixture(t);
  const journal=file.reopen();
  assert.equal(journal.begin(plan),'SEND_ONCE');
  journal.acknowledge(plan,agent.terminalId);
  const orca=host({enabled:false});
  let current=plan;
  const readAck=journal.readAck;
  journal.readAck=target=>{
    const ack=readAck(target);
    if (orca.calls.filter(([op])=>op==='workspace.list').length===3) {
      current={...plan,runtimeId:'replacement-runtime'};
    }
    return ack;
  };
  assert.deepEqual(await launchLeadOnce(orca,plan,{journal,resolvePlan:()=>current}),
    result('ACK_RECORDED_UNVERIFIED'));
  assert.equal(file.resolve(),null);
  assert.equal(readAck(plan).terminalId,agent.terminalId);
  assert.ok(orca.calls.every(([op])=>op!=='agent.launch'));
});


test('trusted Runbox paths must match the same Orca IDs before launch',async t=>{
  const file=await journalFixture(t);
  const root=await realpath(file.cfg.data);
  const repo=join(root,'repo');
  const worktree=join(root,'Run được chọn');
  const neighbor=join(root,'Run lân cận');
  await Promise.all([repo,worktree,neighbor].map(path=>mkdir(path)));
  let path=worktree;
  const orca=host({workspaces:()=>[{...workspace,path}]});
  const call=orca.host.call;
  orca.host.call=(method,args)=>method==='project.list'
    ? {projects:[{id:plan.projectId,hostId:'local',path:repo,kind:'git'}],truncated:false}
    : call(method,args);
  let auth={owner:'owner',hostSubject:'host',hostId:'local',run:'R',runtimeId:plan.runtimeId,
    storeInstance:file.storeInstance,plan,runbox:{repo,worktree}};
  const controller=createLocalLeadController(orca,file.cfg,()=>auth);
  const first=await controller.prepareLaunch('R',()=>true);
  assert.equal(typeof first,'function');
  path=neighbor;
  assert.deepEqual(await first(),result('UNAVAILABLE'));
  path=worktree;
  const second=await controller.prepareLaunch('R',()=>true);
  assert.equal(typeof second,'function');
  delete auth.runbox;
  assert.deepEqual(await second(),result('UNAVAILABLE'));
  assert.ok(orca.calls.every(([op])=>op!=='agent.launch'));
  auth={...auth,runbox:{repo,worktree}};
  assert.deepEqual(await controller.launch('R'),result('PANE_BINDING_RECORDED'));
  assert.equal(orca.calls.filter(([op])=>op==='agent.launch').length,1);
});
