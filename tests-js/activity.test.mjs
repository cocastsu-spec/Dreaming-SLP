import assert from 'node:assert/strict';
import { test } from 'node:test';
import { activityRows, applyObservation, disconnect, fromKernelSnapshot, start, useSnapshot } from '../orca/src/activity.mjs';

const observation = {id: 'peer-A', taskId: 'A', execution: 'RUNNING', connected: true, observedAt: 100, generation: 1};
const snapshot = (state, sequence, agents) => useSnapshot(state, {runId: 'run-A', sequence, agents});
const observed = () => snapshot(start('run-A'), 5, [observation]);
const delta = (state, sequence, agent, runId = 'run-A') => applyObservation(state, {runId, sequence, agent});

test('expired heartbeat and reduced motion both stop the pulse without changing the execution text', () => {
  const live = observed();
  assert.equal(activityRows(live, 102)[0].pulse, true);
  assert.equal(activityRows(live, 102, {reducedMotion: true})[0].pulse, false);
  assert.equal(activityRows(live, 102, {reducedMotion: true})[0].execution, 'RUNNING');
  assert.equal(activityRows(live, 1000000)[0].connectivity, 'DISCONNECTED');
  assert.equal(activityRows(disconnect(live), 102)[0].pulse, false);
});

test('a gap demands a fresh snapshot and an old update cannot revive a stopped peer', () => {
  const live = observed();
  assert.equal(delta(live, 6, observation, 'run-B'), live);
  const gapped = delta(live, 7, observation);
  assert.equal(gapped.gap, true);
  assert.equal(activityRows(gapped, 102)[0].pulse, false);
  const stopped = snapshot(gapped, 7, [{...observation, generation: 2, execution: 'STOPPED'}]);
  const late = delta(stopped, 8, observation);
  assert.equal(activityRows(late, 102)[0].execution, 'STOPPED');
  assert.equal(snapshot(late, 6, [observation]), late);
});

test('a kernel task in progress is not provider heartbeat evidence', () => {
  const projected = fromKernelSnapshot({stream: 'run/run-A', sequence: 5, generation: 1, state: {
    tasks: {A: {peer: 'peer-A', status: 'IN_PROGRESS'}}
  }});
  assert.deepEqual(activityRows(projected, 100).map(r => [r.execution, r.connectivity, r.pulse]),
    [['UNKNOWN', 'UNVERIFIED', false]]);
});

test('panel freezes the exact task draft for each Run across navigation and lost acknowledgments', async () => {
  const {ackDraft,draftFor,editDraft,freezeDraft}=await import('../orca/src/task-draft.mjs');
  let drafts=new Map();
  for(const [field,value] of Object.entries({goal:'For A',scope:'local',output:'report',criterion:'correct',path:'C:\\Dữ liệu\\Báo cáo.md'})) {
    drafts=editDraft(drafts,'A',field,value);
  }
  const id='12345678-1234-1234-1234-123456789abc';
  drafts=freezeDraft(drafts,'A',id);
  const payload=draftFor(drafts,'A').pending;
  drafts=editDraft(drafts,'A','goal','Never overwrite frozen payload');
  drafts=editDraft(drafts,'B','goal','For B only');
  assert.equal(draftFor(drafts,'B').pending,null);
  assert.equal(draftFor(drafts,'A').pending,payload);
  assert.deepEqual(payload.paths,['C:\\Dữ liệu\\Báo cáo.md']);
  assert.equal(ackDraft(drafts,'B',id),drafts);
  const after=ackDraft(drafts,'A',id);
  assert.equal(draftFor(after,'A').goal,'');
  assert.equal(draftFor(after,'B').goal,'For B only');
});
