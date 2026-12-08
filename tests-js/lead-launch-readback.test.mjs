import assert from 'node:assert/strict';
import test from 'node:test';
import {execFileSync} from 'node:child_process';
import {mkdtemp, rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {readLeadLaunch} from '../orca/worker/lead-launch-readback.mjs';

const ack = {run:'run-b',generation:1,lead:'same-profile',launchId:'launch-b',runtimeId:'runtime-one',
  projectId:'repo-b',workspaceId:'identity:worktree-b',terminalId:'terminal-b',agent:'codex',hostId:'local'};
const b = {id:ack.workspaceId,projectId:ack.projectId,kind:'worktree',hostId:'local',path:'private path'};
const workspaceList = rows => ({workspaces:rows,truncated:false});
const marker = {terminalId:'terminal-b',sessionId:'orca-session-b',agent:'codex',title:'private title'};
const good = {
  'workspace.list': () => workspaceList([{...b,id:'identity:worktree-a'},b]),
  'agents.list': () => ({agents:[{...marker,terminalId:'terminal-a',sessionId:'orca-session-a'},marker]})
};
const unavailable = {status:'UNAVAILABLE',binding:null};
function host(handlers) {
  const calls=[];
  return {calls,api:{major:1,minor:10},host:{has:name=>Object.hasOwn(handlers,name),
    async call(name,body){calls.push([name,body]);return handlers[name]();}}};
}

test('reads the exact registered local workspace and the terminal from the launch ACK only', async () => {
  const orca=host(good);
  const {projectId,agent,...expected}=ack;
  assert.deepEqual(await readLeadLaunch(orca,ack,()=>ack),{
    status:'PANE_BINDING_OBSERVED',binding:{...expected,sessionId:marker.sessionId}
  });
  assert.deepEqual(orca.calls,[['workspace.list',{}],['agents.list',{workspaceId:ack.workspaceId}],['workspace.list',{}]]);
});

test('no missing ACK recovery, wrong host, ambiguous or relocated workspace fallback', async () => {
  for (const untrusted of [{...ack,terminalId:null},{...ack,terminalId:'terminal-b\n'},{...ack,hostId:'remote'},{...ack,workspaceId:'repo::D:\\private worktree'}]) {
    const orca=host(good);
    assert.deepEqual(await readLeadLaunch(orca,untrusted,()=>ack),unavailable);
    assert.equal(orca.calls.length,0);
  }
  for (const workspaces of [[{...b,hostId:'ssh:other'}],[{...b,projectId:'wrong'}],[b,b],[]]) {
    const orca=host({...good,'workspace.list':()=>workspaceList(workspaces)});
    assert.deepEqual(await readLeadLaunch(orca,ack,()=>ack),unavailable);
    assert.deepEqual(orca.calls,[['workspace.list',{}]]);
  }
  let workspaceReads=0;
  const moving=host({...good,'workspace.list':()=>workspaceList(workspaceReads++ ? [{...b,hostId:'runtime:other'}] : [b])});
  assert.deepEqual(await readLeadLaunch(moving,ack,()=>ack),unavailable);
});

test('stale runtime or generation, wrong agent, duplicate terminal or session never issue a binding', async () => {
  for (const change of [{...ack,generation:2},{...ack,runtimeId:'runtime-two'}]) {
    let current=ack;
    const orca=host({...good,'agents.list':()=>{current=change;return {agents:[marker]};}});
    assert.deepEqual(await readLeadLaunch(orca,ack,()=>current),unavailable);
    assert.ok(orca.calls.every(([name])=>name==='workspace.list'||name==='agents.list'));
  }
  for (const agents of [[{...marker,agent:'claude'}],[{...marker,sessionId:null}],
    [marker,{...marker,sessionId:'different'}],[marker,{...marker,terminalId:'neighbor'}]]) {
    const orca=host({...good,'agents.list':()=>({agents})});
    assert.deepEqual(await readLeadLaunch(orca,ack,()=>ack),unavailable);
  }
  const blocked=host({...good,'agents.list':()=>{throw new Error('private vendor details');}});
  assert.deepEqual(await readLeadLaunch(blocked,ack,()=>ack),unavailable);
});

test('the exact observed binding survives a portable registry reopen without changing IDs', async t => {
  const folder=await mkdtemp(join(tmpdir(),'orca-lead-native-'));
  t.after(()=>rm(folder,{recursive:true,force:true}));
  const observation=await readLeadLaunch(host(good),ack,()=>ack);
  assert.equal(observation.status,'PANE_BINDING_OBSERVED');
  const output=execFileSync(process.env.TEST_PYTHON ?? 'python',['-B','-c',`
import json,sys
from pathlib import Path
from dreaming_slp.kernel import Kernel
from dreaming_slp.orca_launches import OrcaLaunchRegistry, OrcaLeadLaunch
from dreaming_slp.store import Principal, Store
target=json.loads(sys.argv[2])
run=target["run"]
lead=target["lead"]
store=Store(Path(sys.argv[1]))
owner=Principal("owner",frozenset({f"CreateRun@run/{run}",f"orca.launch.focus@run/{run}"}))
writer=Principal("runtime",frozenset({f"orca.launch.record@run/{run}","orca.launch.record@host/local"}))
Kernel(store).command(owner,run,"CreateRun",{"version":0,"generation":1,"key":"create",
                  "payload":{"objective":"fixture","lead":lead,"supervisor":"supervisor"}})
record=OrcaLeadLaunch(*(target[k] for k in ("run","generation","lead","launchId",
                      "runtimeId","workspaceId","terminalId","sessionId")))
OrcaLaunchRegistry(store).register(writer,record)
readback=OrcaLaunchRegistry(Store(store.path)).resolve(owner,run,target["runtimeId"])
print(json.dumps(readback.focus_binding()))
`,join(folder,'fixture.sqlite'),JSON.stringify(observation.binding)],{encoding:'utf8',timeout:10000});
  assert.deepEqual(JSON.parse(output),observation.binding);
});

test('session changing while confirming the workspace cannot become the observed binding', async () => {
  const row={...marker};
  let reads=0;
  const orca=host({...good,'agents.list':()=>({agents:[row]}),'workspace.list':()=>{
    if (++reads===2) row.sessionId='orca-session-replacement';
    return workspaceList([b]);
  }});
  assert.deepEqual(await readLeadLaunch(orca,ack,()=>ack),unavailable);
});
