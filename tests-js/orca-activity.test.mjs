import assert from 'node:assert/strict';
import test from 'node:test';
import {readOrcaActivity} from '../orca/worker/orca-activity.mjs';

const binding = Object.freeze({run:'run-a',task:'task-a',peer:'peer-a',generation:2,attempt:3,
  hostId:'local',workspaceId:'workspace-a',terminalId:'terminal-a',sessionId:'session-a'});
const row = {terminalId:binding.terminalId,sessionId:binding.sessionId,state:'working',
  stateStartedAt:10,title:'private title',task:{title:'private task'}};
const unknown = {status:'UNAVAILABLE',stopProof:'NOT_TESTED'};
const host = (rows, called = () => {}) => ({api:{major:1,minor:10},host:{
  has(name) {return name === 'agents.list';},
  async call(name, params) {
    assert.equal(name, 'agents.list');
    assert.deepEqual(params, {workspaceId:'workspace-a'});
    called();
    return {agents:rows};
  },
}});

test('explicit workspace read projects only the exact native identity and original timestamp', async () => {
  const other = {...row, terminalId:'terminal-b',sessionId:'session-b'};
  let count = 0;
  const result = await readOrcaActivity(host([other,row], () => count++), binding, () => binding, () => 30);
  assert.equal(count, 1);
  assert.deepEqual(result, {status:'OBSERVED',source:'ORCA_AGENT_LIST',state:'working',
    stateStartedAt:10,readAt:30,heartbeatAt:null,stopProof:'NOT_TESTED'});
  const done = await readOrcaActivity(host([{...row,state:'done'}]), binding, () => binding, () => 40);
  assert.equal(done.state, 'done');
  assert.equal(done.heartbeatAt, null);
  assert.equal(done.stopProof, 'NOT_TESTED');
});

test('missing, duplicate, malformed or changed Orca identities do not authorize display', async () => {
  for (const rows of [[],[row,row],[{...row,sessionId:null}],[{...row,sessionId:'new'}],
    [{...row,state:'RUNNING'}],[{...row,stateStartedAt:40}]]) {
    assert.deepEqual(await readOrcaActivity(host(rows),binding,() => binding,() => 30),unknown);
  }
  let current = binding;
  const pending = host([row], () => {current = {...binding,attempt:4};});
  assert.deepEqual(await readOrcaActivity(pending,binding,() => current,() => 30),unknown);
  let called = false;
  const untouched = host([row], () => {called=true;});
  assert.deepEqual(await readOrcaActivity(untouched,binding,() => current,() => 30),unknown);
  assert.deepEqual(await readOrcaActivity(untouched,{...binding,hostId:'remote'},() => binding,() => 30),unknown);
  assert.equal(called, false);
  assert.deepEqual(await readOrcaActivity({...untouched,api:{major:1,minor:9}},binding,() => binding,() => 30),unknown);
  assert.deepEqual(await readOrcaActivity({...untouched,host:{has: () => false}},binding,() => binding,() => 30),unknown);
  assert.equal(called, false);
});
