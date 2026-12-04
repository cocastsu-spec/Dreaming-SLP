import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { register } from '../orca/worker/main.mjs';

test('Orca worker contract reaches real Python and cannot read foreign runs', async t => {
  const data = await mkdtemp(join(tmpdir(), 'Dreaming SLP-'));
  t.after(() => rm(data, {recursive: true, force: true}));
  const routes = new Map();
  const storage = new Map();
  register({panels: {handle: (key, fn) => routes.set(key, fn)},
    storage: {get: key => storage.get(key), set: (key, value) => storage.set(key, value)}},
    {python: process.env.TEST_PYTHON ?? execFileSync('python', ['-c', 'import sys; print(sys.executable)'], {encoding: 'utf8'}).trim(), data, source: process.cwd()});
  const context = {panel: {surface: 'panel', contributionId: 'slp-control'}};
  const call = (operation, input, ctx = context) => routes.get('dreaming.' + operation)(input, ctx);
  assert.equal((await call('health', {})).backend, 'paths-present');
  assert.deepEqual(await call('providerProbe',{provider:'codex'}),{provider:'codex',transport:'unconfigured'});
  await assert.rejects(call('providerProbe',{provider:'codex',path:'untrusted'}),/VALIDATION/);
  await assert.rejects(call('providerProbe',{provider:'codex'},{panel:{surface:'panel',contributionId:'other'}}),/SCOPE_DENIED/);
  const run = await call('create', {objective: 'Đọc nội dung thử nghiệm'});
  assert.deepEqual(await call('runs', {}), [run]);
  assert.equal((await call('snapshot', {run})).state.objective, 'Đọc nội dung thử nghiệm');
  await assert.rejects(call('snapshot', {run: 'foreign'}), /SCOPE_DENIED/);
  await assert.rejects(call('snapshot', {run}, {panel: {surface: 'panel', contributionId: 'other'}}), /SCOPE_DENIED/);
  const windowsPath = String.raw`D:\Dự án thử\đầu vào.md`;
  const requestId = await call('requestTaskId', {});
  const payload = {run,requestId,goal:'Sửa thử',scope:'test',output:'diff',criteria:['có test'],paths:[windowsPath]};
  const draft = await call('requestTask',payload);
  assert.deepEqual(await call('requestTask',payload),draft);
  const selected = await call('snapshot',{run});
  assert.equal(draft.status,'PENDING_LEAD');
  assert.deepEqual(selected.state.taskRequests[draft.requestId].paths,[windowsPath]);
  assert.equal(Object.keys(selected.state.tasks).length,0);
  assert.equal((await call('stop', {run})).status, 'STOPPING');
  assert.equal((await call('snapshot', {run})).state.stopped, true);
  const bot = await call('botCreate', {objective: 'Chỉ chạy fixture', budget: 1});
  assert.deepEqual(await call('bots', {}), [bot.botId]);
  assert.equal((await call('botHistory', {bot: bot.botId})).consumed, 0);
  await call('botPause', {bot: bot.botId, enabled: false, epoch: 1});
  assert.equal((await call('botHistory', {bot: bot.botId})).enabled, false);
  await assert.rejects(call('botHistory', {bot: 'foreign'}), /SCOPE_DENIED/);
});
