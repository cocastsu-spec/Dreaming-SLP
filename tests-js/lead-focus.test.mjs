import assert from 'node:assert/strict';
import test from 'node:test';
import {focusLeadPane} from '../orca/worker/lead-focus.mjs';

const lead = {run:'run-b',generation:1,lead:'Lead B',launchId:'launch-b',hostId:'local',runtimeId:'local-runtime-a',
  workspaceId:'workspace-b',terminalId:'terminal-b',sessionId:'session-b'};
function fixture(answers) {
  const calls = [];
  return {calls, api:{major:1,minor:10}, host:{has:name => Object.hasOwn(answers,name),
    async call(name, params) {
      calls.push([name,params]);
      return await answers[name]();
    }}};
}
const normal = {
  'agents.list': () => ({agents:[
    {terminalId:'terminal-a',sessionId:'session-a'},
    {terminalId:'terminal-b',sessionId:'session-b'},
  ]}),
  'terminal.focus': () => ({focused:true}),
  'workspace.readContext': () => ({workspaceId:'workspace-b',terminals:[{id:'terminal-b'}]}),
};
const readback = status => ({status,exactPaneReadback:'NOT_AVAILABLE'});

test('lead focus uses the registered workspace and pane, never a same-profile neighbor', async () => {
  const host = fixture(normal);
  assert.deepEqual(await focusLeadPane(host,lead,() => lead),readback('WORKSPACE_CONFIRMED'));
  assert.deepEqual(host.calls,[['agents.list',{workspaceId:'workspace-b'}],
    ['terminal.focus',{terminalId:'terminal-b'}],['workspace.readContext',{}]]);
});

test('lead focus never sends for missing sessions or stale same-terminal replacements', async () => {
  let current = lead;
  const host = fixture({...normal,'agents.list':() => {
    current = {...lead,sessionId:'replacement-session'};
    return normal['agents.list']();
  }});
  assert.deepEqual(await focusLeadPane(host,lead,() => current),readback('UNAVAILABLE'));
  assert.deepEqual(host.calls.map(([name])=>name),['agents.list']);
  const absent = fixture({...normal,'agents.list':() => ({agents:[{terminalId:'terminal-b',sessionId:null}]})});
  assert.deepEqual(await focusLeadPane(absent,lead,() => lead),readback('UNAVAILABLE'));
  assert.equal(absent.calls.length,1);
});

test('superseded, lost, and mismatched acknowledged focus are not retried', async () => {
  const cases = [
    [{...normal,'terminal.focus':() => ({focused:false})},'NOT_FOCUSED'],
    [{...normal,'terminal.focus':() => {throw new Error('private host diagnostic');}},'UNVERIFIED'],
    [{...normal,'workspace.readContext':() => ({workspaceId:'workspace-a',terminals:[{id:'terminal-a'}]})},'UNVERIFIED'],
  ];
  for (const [answers,status] of cases) {
    const host = fixture(answers);
    assert.deepEqual(await focusLeadPane(host,lead,() => lead),readback(status));
    assert.equal(host.calls.filter(([name])=>name==='terminal.focus').length,1);
  }
});

test('old focus control cannot address a different Orca runtime', async () => {
  const host = fixture(normal);
  assert.deepEqual(await focusLeadPane(host,lead,() => ({...lead,runtimeId:'local-runtime-b'})),
    readback('UNAVAILABLE'));
  assert.deepEqual(host.calls,[]);
});
