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
  const run = await call('create', {objective: 'Đọc nội dung thử nghiệm'});
  assert.deepEqual(await call('runs', {}), [run]);
  assert.equal((await call('snapshot', {run})).state.objective, 'Đọc nội dung thử nghiệm');
  await assert.rejects(call('snapshot', {run: 'foreign'}), /SCOPE_DENIED/);
  await assert.rejects(call('snapshot', {run}, {panel: {surface: 'panel', contributionId: 'other'}}), /SCOPE_DENIED/);
  assert.equal((await call('stop', {run})).status, 'STOPPING');
  assert.equal((await call('snapshot', {run})).state.stopped, true);
  const bot = await call('botCreate', {objective: 'Chỉ chạy fixture', budget: 1});
  assert.deepEqual(await call('bots', {}), [bot.botId]);
  assert.equal((await call('botHistory', {bot: bot.botId})).consumed, 0);
  await call('botPause', {bot: bot.botId, enabled: false, epoch: 1});
  assert.equal((await call('botHistory', {bot: bot.botId})).enabled, false);
  await assert.rejects(call('botHistory', {bot: 'foreign'}), /SCOPE_DENIED/);
});
