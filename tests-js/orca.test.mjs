import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdir, mkdtemp, readFile, readdir, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { bridge, probeCodex, providerDiagnostics, register, validModelOptions } from '../orca/worker/main.mjs';
import { loadFileChanges, loadWorktreeRetention, summarizeRun } from '../orca/src/activity.mjs';

const goalScope = (run,{storeInstance,generation,sequence}) => ({run,storeInstance,generation,sequence});

test('owner panel reads Supervisor handovers only for the exact selected Run snapshot', async t => {
  const data=await mkdtemp(join(tmpdir(),'SLP supervisor history-'));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ?? execFileSync('python',['-c','import sys;print(sys.executable)'],
    {encoding:'utf8'}).trim();
  const routes=new Map(), storage=new Map();
  register({panels:{handle:(key,fn)=>routes.set(key,fn)},
    storage:{get:key=>storage.get(key),set:(key,value)=>storage.set(key,value)}},
    {python,data,source:process.cwd()});
  const ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  const call=(name,body,context=ctx)=>routes.get('dreaming.'+name)(body,context);
  const run=await call('create',{objective:'Supervisor history fixture'});
  assert.equal(await call('ackCreate',{run}),true);
  const original=await call('snapshot',{run});
  const before=goalScope(run,original);
  assert.deepEqual((await call('supervisorHistory',before)).events,[]);
  execFileSync(python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal,Store
path,run,instance,previous=sys.argv[1:]
Kernel(Store(Path(path)/'dreaming-slp.sqlite')).command(
    Principal('human',frozenset({'ReplaceSupervisor@run/'+run})),run,'ReplaceSupervisor',{
      'version':1,'generation':1,'key':'handoff',
      'payload':{'previous':previous,'supervisor':'new-supervisor','reason':'Bàn giao ca trực','storeInstance':instance}
    })
`,data,run,before.storeInstance,original.state.supervisor],{timeout:15000});
  await assert.rejects(call('supervisorHistory',before),/STALE_SUPERVISOR_HISTORY/);
  const current=goalScope(run,await call('snapshot',{run}));
  const latest=await call('supervisorHistory',current);
  assert.equal(latest.currentSupervisor,'new-supervisor');
  assert.equal(latest.events.length,1);
  assert.deepEqual({...latest.events[0],recordedAt:0},{sequence:2,previous:original.state.supervisor,
    supervisor:'new-supervisor',changedBy:'human',reason:'Bàn giao ca trực',recordedAt:0});
  await assert.rejects(call('supervisorHistory',{...current,run:'foreign'}),/SCOPE_DENIED/);
  await assert.rejects(call('supervisorHistory',{...current,storeInstance:'0'.repeat(32)}),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(call('supervisorHistory',{...current,actor:'human'}),/SCOPE_DENIED/);
  assert.equal(routes.has('dreaming.replaceSupervisor'),false);
});

test('Run timeline rejects old cursors after the selected store is replaced', async t => {
  const data=await mkdtemp(join(tmpdir(),'SLP timeline instance-'));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ?? execFileSync('python',['-c','import sys;print(sys.executable)'],
    {encoding:'utf8'}).trim();
  const routes=new Map(), storage=new Map();
  const cfg={python,data,source:process.cwd()};
  register({panels:{handle:(key,fn)=>routes.set(key,fn)},
    storage:{get:key=>storage.get(key),set:(key,value)=>storage.set(key,value)}},cfg);
  const ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  const call=(name,body)=>routes.get('dreaming.'+name)(body,ctx);
  await assert.rejects(bridge(cfg,'NoRun','OwnerEvents',{limit:50,after:0,storeInstance:'0'.repeat(32)}),
    /^Error: RUN_STORE_UNAVAILABLE$/);
  assert.deepEqual(await readdir(data),[]);
  const run=await call('create',{objective:'Timeline restore fixture'});
  assert.equal(await call('ackCreate',{run}),true);
  const old=await call('snapshot',{run});
  assert.deepEqual(await call('events',{run,storeInstance:old.storeInstance,after:0}),
    [{type:'CreateRun',sequence:1,generation:1}]);
  await assert.rejects(call('events',{run,after:0}),/^Error: SCOPE_DENIED$/);
  await assert.rejects(bridge(cfg,run,'OwnerEvents',{limit:50,after:0}),/^Error: VALIDATION$/);
  execFileSync(python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal,Store
store=Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
run=sys.argv[2]
store.rotate_restored_instance(Principal('fixture',frozenset({'checkpoint.restore@system'})))
Kernel(store).command(Principal('human',frozenset({'StopRun@run/'+run})),run,'StopRun',
    {'version':1,'generation':1,'key':'new-timeline','payload':{}})
`,data,run],{timeout:15000});
  await assert.rejects(call('events',{run,storeInstance:old.storeInstance,after:1}),
    /^Error: STORE_INSTANCE_CHANGED$/);
  const current=await call('snapshot',{run});
  assert.notEqual(current.storeInstance,old.storeInstance);
  assert.deepEqual((await call('events',{run,storeInstance:current.storeInstance,after:1}))
    .map(({type})=>type),['StopRun']);
  assert.deepEqual(await call('events',{run,storeInstance:current.storeInstance,after:current.sequence}),[]);
});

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
  assert.equal((await call('health', {})).backend, 'protocol-ready');
  assert.deepEqual(await readdir(data), []);
  const cfg = {python:process.env.TEST_PYTHON ?? execFileSync('python',['-c','import sys;print(sys.executable)'],
    {encoding:'utf8'}).trim(), data, source:process.cwd()};
  for (const op of ['OrcaLeadBegin','OrcaLeadAcknowledge','OrcaLeadReadAck','OrcaLeadRegister','OrcaLeadResolve','OrcaLeadCheckOwner']) {
    assert.equal(routes.has('dreaming.'+op),false);
    await assert.rejects(bridge(cfg,'R',op,{}),/^Error: UNSUPPORTED$/);
  }

  assert.deepEqual(await call('quotaOverview',{}),[]);
  await assert.rejects(call('quotaOverview',{account:'foreign'}),/VALIDATION/);
  const quotaPython=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  execFileSync(quotaPython,['-B','-c',`
import json,sys,time
from pathlib import Path
from dreaming_slp.cockpit import QuotaCache, parse_quota
from dreaming_slp.store import Principal, Store
cache=QuotaCache(Store(Path(sys.argv[1])/'dreaming-slp.sqlite'))
now=int(time.time())
for viewer,alias in [('human','allowed'),('foreign','not-shared')]:
    actor=Principal('quota-host',frozenset({'quota.write@quota/'+viewer}))
    raw=json.dumps({"platform":"codex","accountId":"fixture-private-id",
        "quota":{"status":"available","updatedAt":now-600,
        "data":{"hourly":{"remainingPercent":0},"weekly":{"remainingPercent":40}}}}).encode()
    receipt=parse_quota(raw,alias=alias,expected_account_id="fixture-private-id")
    cache.record(actor,viewer,receipt,now=now)
actor=Principal('quota-host',frozenset({'quota.write@quota/human'}))
raw=json.dumps({"platform":"codex","accountId":"second-private-id","quota":{"status":"available",
    "updatedAt":now,"data":{"hourly":{"remainingPercent":65}}}}).encode()
cache.record(actor,'human',parse_quota(raw,alias='partial',expected_account_id='second-private-id'),now=now)
`,data],{timeout:10000});
  const quota=await call('quotaOverview',{});
  assert.deepEqual(quota.map(row=>[row.alias,row.state]),[['allowed','stale'],['partial','partial']]);
  assert.deepEqual(quota[1].windows,[{name:'hourly',remainingPercent:65,resetAt:null}]);
  assert.equal(quota[1].needsRefresh,true);
  assert.equal(quota[0].windows[0].remainingPercent,0);
  assert.ok(quota[0].ageSeconds>=600);
  assert.ok(!JSON.stringify(quota).includes('fixture-private-id'));
  assert.ok(!JSON.stringify(quota).includes('second-private-id'));
  assert.deepEqual(await call('providerProbe',{provider:'codex'}),{provider:'codex',transport:'unconfigured'});
  const providers = await call('providerDiagnostics',{});
  assert.deepEqual(providers.profiles.map(p=>p.provider),['codex','claude','gemini','pi','omp','acp']);
  assert.equal(providers.profiles[0].state,'unconfigured');
  assert.equal(providers.profiles[1].state,'not_wired_in_panel');
  assert.equal(providers.profiles[1].capabilities.usage.state,'unknown');
  await assert.rejects(call('providerDiagnostics',{path:'forbidden'}),/VALIDATION/);
  await assert.rejects(call('providerProbe',{provider:'codex',path:'untrusted'}),/VALIDATION/);
  await assert.rejects(call('providerProbe',{provider:'codex'},{panel:{surface:'panel',contributionId:'other'}}),/SCOPE_DENIED/);
  const run = await call('create', {objective: 'Đọc nội dung thử nghiệm'});
  assert.deepEqual(await call('runs', {}), [run]);
  assert.equal(await call('ackCreate',{run}),true);
  assert.equal((await call('snapshot', {run})).state.objective, 'Đọc nội dung thử nghiệm');
  const opened = goalScope(run,await call('snapshot',{run}));
  assert.equal((await call('goalStatus',opened)).status,'WAITING_TASKS');
  await assert.rejects(call('goalStatus',{...opened,run:'foreign'}),/SCOPE_DENIED/);
  await assert.rejects(call('goalStatus',{run}),/SCOPE_DENIED/);
  await assert.rejects(call('goalStatus',{...opened,storeInstance:'a'.repeat(32)}),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(call('snapshot', {run: 'foreign'}), /SCOPE_DENIED/);
  await assert.rejects(call('snapshot', {run}, {panel: {surface: 'panel', contributionId: 'other'}}), /SCOPE_DENIED/);
  const windowsPath = String.raw`D:\Dự án thử\đầu vào.md`;
  const requestId = await call('requestTaskId', {});
  const payload = {run,requestId,goal:'Sửa thử',scope:'test',output:'diff',criteria:['có test'],paths:[windowsPath]};
  const draft = await call('requestTask',payload);
  assert.deepEqual(await call('requestTask',payload),draft);
  const selected = await call('snapshot',{run});
  assert.equal(draft.status,'PENDING_LEAD');
  await assert.rejects(call('goalStatus',opened),/STALE_GOAL_STATUS/);
  const afterRequest=goalScope(run,selected);
  const goal=await call('goalStatus',afterRequest);
  assert.equal(goal.status,'WAITING_LEAD_REQUESTS');
  assert.equal(goal.pendingLeadRequests,1);
  assert.deepEqual(goal.reconciliation,[]);
  assert.equal(goal.sequence,selected.sequence);
  assert.deepEqual(selected.state.taskRequests[draft.requestId].paths,[windowsPath]);
  assert.equal(Object.keys(selected.state.tasks).length,0);
  const log = await call('events',{run,storeInstance:selected.storeInstance,after:0});
  assert.deepEqual(log.map(row=>[row.sequence,row.type]),[[1,'CreateRun'],[2,'RequestTask']]);
  assert.equal(Object.hasOwn(log[1],'data'),false);
  assert.deepEqual(await call('events',{run,storeInstance:selected.storeInstance,after:2}),[]);
  await assert.rejects(call('events',{run:'foreign',storeInstance:selected.storeInstance,after:0}),/SCOPE_DENIED/);
  const stop = {run,generation:selected.generation,sequence:selected.sequence,storeInstance:selected.storeInstance};
  await assert.rejects(call('stop',{run}),/SCOPE_DENIED/);
  await assert.rejects(call('stop',{...stop,sequence:stop.sequence-1}),/STALE_RUN_STOP_TARGET/);
  assert.equal((await call('snapshot',{run})).state.stopped,false);
  assert.deepEqual(await call('stop',stop),{status:'STOPPED',proof:'NO_NATIVE_LAUNCH'});
  await assert.rejects(call('stop',stop),/STALE_RUN_STOP_TARGET/);
  await assert.rejects(call('goalStatus',afterRequest),/STALE_GOAL_STATUS/);
  assert.equal((await call('goalStatus',goalScope(run,await call('snapshot',{run})))).status,'STOPPED');
  assert.equal((await call('snapshot', {run})).state.stopped, true);
  const bot = await call('botCreate', {objective: 'Chỉ chạy fixture', budget: 1});
  assert.equal(await call('ackBotCreate',{bot:bot.botId}),true);
  assert.deepEqual(await call('bots', {}), [bot.botId]);
  const otherBot = await call('botCreate',{objective:'Run khác',budget:1});
  assert.equal(await call('ackBotCreate',{bot:otherBot.botId}),true);
  assert.equal((await call('botHistory', {bot: bot.botId})).consumed, 0);
  assert.deepEqual((await call('botHistory', {bot: bot.botId})).schedules, []);
  const fixtureHour=(new Date().getUTCHours()+2)%24;
  const otherHistory=await call('botHistory',{bot:otherBot.botId});
  const newSchedule={bot:otherBot.botId,storeInstance:otherHistory.storeInstance,triggerId:'gui-daily',timezone:'UTC',hour:fixtureHour,minute:47,missed:'skip'};
  const invalidStore=(otherHistory.storeInstance[0]==='0'?'1':'0').repeat(32);
  await assert.rejects(call('botSchedulePreview',{...newSchedule,storeInstance:invalidStore}),/STORE_INSTANCE_CHANGED/);
  const preview=await call('botSchedulePreview',newSchedule);
  assert.equal(preview.status,'PREVIEW');
  assert.equal(preview.ticks.length,3);
  const suffix='T'+String(fixtureHour).padStart(2,'0')+':47:00+00:00';
  assert.ok(preview.ticks.every(tick=>tick.utc===tick.local && tick.utc.endsWith(suffix)));
  assert.deepEqual((await call('botHistory',{bot:otherBot.botId})).schedules,[]);
  await assert.rejects(call('botScheduleSave',{...newSchedule,bot:bot.botId,plan:preview.plan}),/SCHEDULE_PREVIEW_CHANGED/);
  await assert.rejects(call('botScheduleSave',{...newSchedule,minute:12,plan:preview.plan}),/SCHEDULE_PREVIEW_CHANGED/);
  const verified={...newSchedule,plan:preview.plan};
  await assert.rejects(call('botScheduleSave',{...verified,storeInstance:invalidStore}),/STORE_INSTANCE_CHANGED/);
  assert.equal((await call('botScheduleSave',verified)).status,'SAVED');
  assert.equal((await call('botScheduleSave',verified)).status,'ALREADY_SAVED');
  await assert.rejects(call('botScheduleSave',{...verified,plan:'0'.repeat(64)}),/SCHEDULE_PREVIEW_CHANGED/);
  const schedules=(await call('botHistory',{bot:otherBot.botId})).schedules;
  assert.deepEqual(schedules.map(row=>[row.triggerId,row.missed,row.generation]),[['gui-daily','skip',1]]);
  const python = process.env.TEST_PYTHON ?? execFileSync('python',['-c','import sys;print(sys.executable)'],
    {encoding:'utf8'}).trim();
  const seed = `
from pathlib import Path
import sys
from dreaming_slp.automation import Automation, Daily
from dreaming_slp.store import Principal, Store
root, bot = sys.argv[1:]
automation = Automation(Store(Path(root)/"dreaming-slp.sqlite"))
def actor(subject, trigger):
    return Principal(subject,frozenset({"manage@trigger/"+trigger,"wake@bot/"+bot}))
local=actor("human","local-schedule")
automation.save_schedule(local,"local-schedule",bot,Daily("UTC",12,30),now=1767225600)
automation.save_schedule(actor("someone-else","foreign-schedule"),"foreign-schedule",bot,Daily("UTC",12,30),now=1767225600)
automation.save_webhook(actor("human","secret-hook"),"secret-hook",bot,"event","private-reference",now=1767225600)
`;
  execFileSync(python,['-B','-c',seed,data,bot.botId]);
  const visible = (await call('botHistory', {bot:bot.botId})).schedules;
  assert.equal(visible.length,1);
  assert.equal(visible[0].triggerId,'local-schedule');
  assert.equal(visible[0].status,'SCHEDULED');
  assert.equal(visible[0].activeRunCount,0);
  assert.deepEqual(visible[0].activeRuns,[]);
  assert.match(visible[0].next.local,/T12:30:00\+00:00$/);
  const pause={bot:bot.botId,triggerId:'local-schedule',enabled:false,generation:visible[0].generation,storeInstance:visible[0].storeInstance};
  for (const bad of [{...pause,bot:otherBot.botId},{...pause,triggerId:'foreign-schedule'},
    {...pause,triggerId:'secret-hook'},{...pause,triggerId:'missing'}]) {
    await assert.rejects(call('botScheduleSetEnabled',bad),/SCOPE_DENIED/);
  }
  await assert.rejects(call('botScheduleSetEnabled',{...pause,storeInstance:'a'.repeat(32)}),/STORE_INSTANCE_CHANGED/);
  assert.equal((await call('botScheduleSetEnabled',pause)).generation,2);
  const paused = (await call('botHistory',{bot:bot.botId})).schedules[0];
  assert.equal(paused.status,'PAUSED');
  assert.equal(paused.generation,2);
  assert.equal(paused.next,null);
  await assert.rejects(call('botScheduleSetEnabled',{...pause,enabled:true}),/STALE_GENERATION/);
  assert.equal((await call('botScheduleSetEnabled',{...pause,enabled:true,generation:2})).generation,3);
  assert.equal((await call('botHistory',{bot:bot.botId})).schedules[0].status,'SCHEDULED');
  const viewForEdit = await call('botHistory',{bot:bot.botId});
  const actionScope={bot:bot.botId,epoch:viewForEdit.epoch,storeInstance:viewForEdit.storeInstance};
  const replaced=execFileSync(python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.store import Store, Principal
store = Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
store.rotate_restored_instance(Principal('owner',frozenset({'checkpoint.restore@system'})))
with store.read_snapshot() as db:
    print(Store.instance(db))
`,data],{encoding:'utf8'}).trim();
  assert.notEqual(replaced,actionScope.storeInstance);
  await assert.rejects(call('botPause',{...actionScope,enabled:false}),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(call('botSetBudget',{...actionScope,budget:0}),/STORE_INSTANCE_CHANGED/);
  const replacement = await call('botHistory',{bot:bot.botId});
  assert.deepEqual([replacement.storeInstance,replacement.epoch,replacement.budget,replacement.enabled],
    [replaced,viewForEdit.epoch,viewForEdit.budget,true]);
  const pausedBot = await call('botPause', {...actionScope, storeInstance:replaced, enabled:false});
  assert.equal(pausedBot.state, 'PAUSED');
  assert.equal(pausedBot.openRunCount, 0);
  assert.equal((await call('botHistory', {bot: bot.botId})).enabled, false);
  const editBudget={bot:bot.botId,epoch:pausedBot.epoch,storeInstance:replaced,budget:0};
  await assert.rejects(call('botSetBudget',{...editBudget,bot:'foreign'}),/SCOPE_DENIED/);
  await assert.rejects(call('botSetBudget',editBudget,{panel:{surface:'panel',contributionId:'other'}}),/SCOPE_DENIED/);
  await assert.rejects(call('botSetBudget',{...editBudget,budget:'0'}),/VALIDATION/);
  const budgetReceipt=await call('botSetBudget',editBudget);
  assert.equal(budgetReceipt.epoch,pausedBot.epoch+1);
  await assert.rejects(call('botSetBudget',{...editBudget,budget:2}),/STALE_GENERATION/);
  const afterBudget=await call('botHistory',{bot:bot.botId});
  assert.deepEqual([afterBudget.budget,afterBudget.remaining,afterBudget.consumed,afterBudget.enabled],[0,0,0,false]);
  assert.equal((await call('botHistory',{bot:otherBot.botId})).budget,1);
  await assert.rejects(call('botHistory', {bot: 'foreign'}), /SCOPE_DENIED/);
});

test('last opened Run survives worker restart but is only a hint for the original database', async t=>{
  const data=await realpath(await mkdtemp(join(tmpdir(),'Dreaming SLP last Run-')));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const storage=new Map(), ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  let dropPreferenceWrite=false;
  const boot=()=>{
    const routes=new Map();
    register({panels:{handle:(key,fn)=>routes.set(key,fn)},storage:{
      get:key=>storage.get(key),set:(key,value)=>{
        if (key==='portable.last-open-run.v1' && dropPreferenceWrite) return;
        storage.set(key,value);
      }}},{python,data,source:process.cwd()});
    return (key,input,context=ctx)=>routes.get('dreaming.'+key)(input,context);
  };
  const call=boot();
  assert.equal(await call('lastOpenRun',{}),null);
  assert.deepEqual(await readdir(data),[]);
  const make=async objective=>{
    const run=await call('create',{objective});
    assert.equal(await call('ackCreate',{run}),true);
    return run;
  };
  const a=await make('A'), b=await make('B');
  const select=async run=>({run,storeInstance:(await call('snapshot',{run})).storeInstance});
  const first=await select(a), second=await select(b);
  const initialGoal=goalScope(b,await call('snapshot',second));
  assert.deepEqual(await call('rememberOpenRun',first),first);
  dropPreferenceWrite=true;
  await assert.rejects(call('rememberOpenRun',second),/RUN_PREFERENCE_UNCONFIRMED/);
  assert.deepEqual(await boot()('lastOpenRun',{}),first);
  dropPreferenceWrite=false;
  assert.deepEqual(await call('rememberOpenRun',second),second);
  const reopened=boot();
  assert.deepEqual(await reopened('lastOpenRun',{}),second);
  assert.equal((await reopened('snapshot',second)).state.objective,'B');
  await assert.rejects(reopened('rememberOpenRun',{...second,run:'foreign'}),/SCOPE_DENIED/);
  await assert.rejects(reopened('lastOpenRun',{},{panel:{surface:'panel',contributionId:'another'}}),/SCOPE_DENIED/);
  execFileSync(python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.store import Store, Principal
Store(Path(sys.argv[1])/'dreaming-slp.sqlite').rotate_restored_instance(
    Principal('fixture-restorer',frozenset({'checkpoint.restore@system'})))
`,data],{timeout:10000});
  await assert.rejects(reopened('snapshot',second),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(reopened('goalStatus',initialGoal),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(reopened('rememberOpenRun',second),/STORE_INSTANCE_CHANGED/);
  assert.deepEqual(await reopened('lastOpenRun',{}),second);
  const explicit = await select(b);
  assert.notEqual(explicit.storeInstance,second.storeInstance);
  const freshGoal=await reopened('goalStatus',goalScope(b,await reopened('snapshot',explicit)));
  assert.equal(freshGoal.sequence,initialGoal.sequence);
  assert.equal(freshGoal.storeInstance,explicit.storeInstance);
  assert.deepEqual(await reopened('rememberOpenRun',explicit),explicit);
  assert.deepEqual((await reopened('events',{...explicit,after:0})).map(row=>row.type),['CreateRun']);
  storage.set('portable.runs.v1',[a]);
  assert.equal(await boot()('lastOpenRun',{}),null);
});

test('a lost creation reply and worker restart reserve and replay the exact Run only once', async t => {
  const data=await mkdtemp(join(tmpdir(),'Dreaming SLP create-'));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const storage=new Map();
  const ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  const boot=(failIndex=false)=>{
    const routes=new Map();
    register({panels:{handle:(key,fn)=>routes.set(key,fn)},
      storage:{get:key=>storage.get(key),set:(key,value)=>{
        if (failIndex && key==='portable.runs.v1') throw new Error('SIMULATED_INDEX_WRITE_FAILURE');
        storage.set(key,value);
      }}},{python,data,source:process.cwd()});
    return (key,input)=>routes.get('dreaming.'+key)(input,ctx);
  };
  const payload={objective:'Mục tiêu chưa nhận xác nhận'};
  await assert.rejects(boot(true)('create',payload),/SIMULATED_INDEX_WRITE_FAILURE/);
  const reserved=await boot()('pendingCreate',{});
  assert.equal(reserved.recovery,'SAME_STORE');
  assert.deepEqual(await boot()('runs',{}),[]);
  assert.equal(await boot()('create',payload),reserved.run); // Restore the index from the exact commit.
  const restarted=boot();
  const intent=await restarted('pendingCreate',{});
  assert.deepEqual(intent,reserved);
  assert.equal(intent.objective,payload.objective);
  await assert.rejects(restarted('create',{objective:'Do not create this Run'}),/RUN_INTENT_PENDING/);
  assert.equal(await restarted('ackCreate',{run:'another-run'}),false);
  assert.equal(await restarted('create',payload),intent.run);
  assert.deepEqual(await restarted('runs',{}),[intent.run]);
  assert.deepEqual((await restarted('events',{run:intent.run,storeInstance:(await restarted('snapshot',{run:intent.run})).storeInstance,after:0})).map(event=>event.type),['CreateRun']);
  assert.equal(await restarted('ackCreate',{run:intent.run}),true);
  assert.equal(await restarted('pendingCreate',{}),null);
});

test('Run Factory reconciles surviving creation read-only and does not replay into a restored store', async t=>{
  const root=await realpath(await mkdtemp(join(tmpdir(),'Dreaming SLP phục hồi Run-')));
  t.after(()=>rm(root,{recursive:true,force:true}));
  const [data,backups,absent,present]=['gốc','sao lưu','không còn','còn Run'].map(label=>join(root,label));
  await Promise.all([data,backups,absent,present].map(dir=>mkdir(dir)));
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const storage=new Map(), ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  let failIndex=false;
  const boot=directory=>{
    const routes=new Map();
    register({panels:{handle:(key,fn)=>routes.set(key,fn)},storage:{
      get:key=>storage.get(key),set:(key,value)=>{
        if (failIndex && key==='portable.runs.v1') throw new Error('INDEX_WRITE_FAILURE');
        storage.set(key,value);
      }}},{python,data:directory,source:process.cwd()});
    return (key,input)=>routes.get('dreaming.'+key)(input,ctx);
  };
  const checkpoint=(...args)=>execFileSync(python,['-B','-m','dreaming_slp.checkpoint_admin',
    '--data',data,'--backups',backups,...args],{encoding:'utf8',timeout:10000});
  const call=boot(data);
  const neighbor=await call('create',{objective:'Run khác'});
  await call('ackCreate',{run:neighbor});
  checkpoint('capture','before');
  const draft={objective:'Không tạo lại Run'};
  failIndex=true;
  await assert.rejects(call('create',draft),/INDEX_WRITE_FAILURE/);
  failIndex=false;
  const pending=structuredClone(storage.get('portable.run-create.v1')), run=pending.run;
  checkpoint('capture','after');
  checkpoint('restore','before','--destination-data',absent);
  checkpoint('restore','after','--destination-data',present);
  const clean=boot(absent), recovered=boot(present);
  for (const restored of [clean,recovered]) {
    assert.equal((await restored('pendingCreate',{})).recovery,'REPLACED_STORE');
    assert.deepEqual(await restored('runs',{}),[neighbor]);
    await assert.rejects(restored('create',draft),/STORE_INSTANCE_CHANGED/);
  }
  assert.deepEqual(await clean('reconcileRunCreate',{run}),{run,status:'ABSENT'});
  assert.equal(await clean('pendingCreate',{}),null);
  const state = await bridge({python,data:absent,source:process.cwd()},run,'RunCreationState',draft);
  assert.equal(state.status,'ABSENT');
  storage.set('portable.run-create.v1',{...pending,objective:'Mục tiêu không khớp'});
  await assert.rejects(recovered('reconcileRunCreate',{run}),/RUN_INTENT_CONFLICT/);
  assert.deepEqual(await recovered('runs',{}),[neighbor]);
  storage.set('portable.run-create.v1',{...draft,run}); // Legacy unbound journal.
  await assert.rejects(recovered('create',draft),/RUN_INTENT_STORE_CHANGED/);
  assert.deepEqual(await recovered('reconcileRunCreate',{run}),{run,status:'PRESENT'});
  assert.deepEqual(await recovered('runs',{}),[neighbor,run]);
  assert.deepEqual((await recovered('events',{run,storeInstance:(await recovered('snapshot',{run})).storeInstance,after:0})).map(event=>event.type),['CreateRun']);
  assert.equal(await recovered('pendingCreate',{}),null);
});

test('health rejects an incompatible bridge even when all configured paths exist', async t => {
  const scratch=await mkdtemp(join(tmpdir(),'Dreaming SLP health-'));
  t.after(()=>rm(scratch,{recursive:true,force:true}));
  const data=join(scratch,'data'), source=join(scratch,'source'), pkg=join(source,'dreaming_slp');
  await mkdir(data);
  await mkdir(pkg,{recursive:true});
  await writeFile(join(pkg,'__init__.py'),'');
  await writeFile(join(pkg,'bridge.py'),'print(\'{"component":"dreaming-slp-bridge","schemaVersion":2}\')\n');
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const routes=new Map();
  register({panels:{handle:(key,fn)=>routes.set(key,fn)}},{python,source,data});
  assert.deepEqual(await routes.get('dreaming.health')({}, {panel:{surface:'panel',contributionId:'slp-control'}}),
    {registered:true,backend:'unavailable'});
  assert.deepEqual(await readdir(data),[]);
});

test('whole-Run Stop rejects a restored store and requires a new exact preview', async t=>{
  const data=await realpath(await mkdtemp(join(tmpdir(),'Dreaming SLP dừng Run-')));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const routes=new Map(), storage=new Map(), ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  register({panels:{handle:(key,fn)=>routes.set(key,fn)},storage:{
    get:key=>storage.get(key),set:(key,value)=>storage.set(key,value)}},{python,data,source:process.cwd()});
  const call=(key,input)=>routes.get('dreaming.'+key)(input,ctx);
  const create=async objective=>{
    const run=await call('create',{objective});
    assert.equal(await call('ackCreate',{run}),true);
    return run;
  };
  const run=await create('Run đang chọn'), other=await create('Run bên cạnh');
  const target=async run=>{
    const {storeInstance,sequence,generation} = await call('snapshot',{run});
    return {run,storeInstance,sequence,generation};
  };
  const before = await target(run);
  execFileSync(python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.store import Store, Principal
Store(Path(sys.argv[1])/'dreaming-slp.sqlite').rotate_restored_instance(
    Principal('fixture-restorer',frozenset({'checkpoint.restore@system'})))
`,data],{timeout:10000});
  const refreshed = await target(run);
  assert.notEqual(refreshed.storeInstance,before.storeInstance);
  assert.deepEqual({...refreshed,storeInstance:before.storeInstance},before);
  await assert.rejects(call('stop',before),/STORE_INSTANCE_CHANGED/);
  assert.equal((await call('snapshot',{run})).state.stopped,false);
  assert.deepEqual(await call('stop',refreshed),{status:'STOPPED',proof:'NO_NATIVE_LAUNCH'});
  assert.equal((await call('snapshot',{run:other})).state.stopped,false);
});

test('Bot creation survives lost acknowledgement and index write failure without duplicate profiles', async t => {
  const data=await mkdtemp(join(tmpdir(),'Dreaming SLP Bot create-'));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const storage=new Map(), context={panel:{surface:'panel',contributionId:'slp-control'}};
  const boot=(failIndex=false)=>{
    const routes=new Map();
    register({panels:{handle:(key,fn)=>routes.set(key,fn)},storage:{
      get:key=>storage.get(key),set:(key,value)=>{
        if (failIndex && key==='portable.bots.v1') throw new Error('FAILED_INDEX_WRITE');
        storage.set(key,value);
      },
    }},{python,data,source:process.cwd()});
    return (key,input)=>routes.get('dreaming.'+key)(input,context);
  };
  const draft={objective:'Chỉ thử Bot',budget:2};
  await assert.rejects(boot(true)('botCreate',draft),/FAILED_INDEX_WRITE/);
  const call=boot(), {bot}=await call('pendingBotCreate',{});
  assert.deepEqual(await call('bots',{}),[]);
  assert.equal(await call('ackBotCreate',{bot}),false);
  await assert.rejects(call('botCreate',{...draft,budget:3}),/BOT_INTENT_PENDING/);
  assert.equal((await call('botCreate',draft)).botId,bot);
  const reopened=boot();
  const opened=await reopened('botHistory',{bot});
  await reopened('botPause',{bot,enabled:false,epoch:1,storeInstance:opened.storeInstance});
  assert.equal((await reopened('botCreate',draft)).botId,bot);
  const history=await reopened('botHistory',{bot});
  assert.equal(history.enabled,false);
  assert.equal(history.epoch,2);
  assert.deepEqual(await reopened('bots',{}),[bot]);
  assert.equal(await reopened('ackBotCreate',{bot:'foreign'}),false);
  assert.equal(await reopened('ackBotCreate',{bot}),true);
  assert.equal(await reopened('pendingBotCreate',{}),null);
  const count=execFileSync(python,['-B','-c',
    'import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute("SELECT COUNT(*) FROM bot_profiles").fetchone()[0])',
    join(data,'dreaming-slp.sqlite')],{encoding:'utf8'}).trim();
  assert.equal(count,'1');
});

test('Bot Factory does not replay a lost acknowledgement into a restored store', async t => {
  const root=await mkdtemp(join(tmpdir(),'Dreaming SLP khôi phục Bot-'));
  t.after(()=>rm(root,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const [data,backups,present,absent] = ['gốc','sao lưu','còn Bot','trước khi tạo'].map(name=>join(root,name));
  await Promise.all([data,backups,present,absent].map(dir=>mkdir(dir)));
  const storage=new Map(), ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  const boot=(directory,failIndex=false)=>{
    const routes=new Map(), cfg={python,data:directory,source:process.cwd()};
    register({panels:{handle:(key,fn)=>routes.set(key,fn)},storage:{
      get:key=>storage.get(key),set:(key,value)=>{
        if (failIndex && key==='portable.bots.v1') throw new Error('FAILED_INDEX_WRITE');
        storage.set(key,value);
      }}},cfg);
    return (key,input)=>routes.get('dreaming.'+key)(input,ctx);
  };
  const checkpoint=(...args)=>execFileSync(python,['-B','-m','dreaming_slp.checkpoint_admin',
    '--data', data,'--backups',backups,...args],{encoding:'utf8',timeout:10000});
  const ask=boot(data,true);
  await ask('create',{objective:'Khởi tạo kho'});
  checkpoint('capture','before');
  const draft={objective:'Không phát lại qua kho thay thế',budget:2};
  await assert.rejects(ask('botCreate',draft),/FAILED_INDEX_WRITE/);
  const {bot,recovery}=await ask('pendingBotCreate',{});
  assert.equal(recovery,'SAME_STORE');
  await assert.rejects(ask('reconcileBotCreate',{bot}),/BOT_INTENT_SAME_STORE/);
  checkpoint('capture','after');
  checkpoint('restore','before','--destination-data',absent);
  checkpoint('restore','after','--destination-data',present);
  const recoverPresent=boot(present), recoverAbsent=boot(absent);
  const pending = structuredClone(storage.get('portable.bot-create.v1'));
  for (const restored of [recoverPresent,recoverAbsent]) {
    assert.equal((await restored('pendingBotCreate',{})).recovery,'REPLACED_STORE');
    await assert.rejects(restored('botCreate',draft),/STORE_INSTANCE_CHANGED/);
    assert.deepEqual(await restored('bots',{}),[]);
  }
  assert.deepEqual(await recoverAbsent('reconcileBotCreate',{bot}),{botId:bot,status:'ABSENT'});
  assert.equal(await recoverAbsent('pendingBotCreate',{}),null);
  assert.deepEqual(await recoverAbsent('bots',{}),[]);
  await assert.rejects(recoverAbsent('botHistory',{bot}),/SCOPE_DENIED/);
  const absentProof = await bridge({python,data:absent,source:process.cwd()},bot,'BotCreationState',draft);
  assert.equal(absentProof.status,'ABSENT');
  storage.set('portable.bot-create.v1',pending);
  assert.deepEqual(await recoverPresent('reconcileBotCreate',{bot}),{botId:bot,status:'PRESENT'});
  assert.deepEqual(await recoverPresent('bots',{}),[bot]);
  assert.equal((await recoverPresent('botHistory',{bot})).consumed,0);
  assert.equal(await recoverPresent('pendingBotCreate',{}),null);
  storage.set('portable.bot-create.v1',{...pending,budget:3});
  await assert.rejects(recoverPresent('reconcileBotCreate',{bot}),/BOT_INTENT_CONFLICT/);
  assert.equal((await recoverPresent('pendingBotCreate',{})).recovery,'UNKNOWN');
  // Existing unbound journal entries can only be reconciled, not replayed.
  storage.set('portable.bot-create.v1',{...draft,bot});
  await assert.rejects(recoverPresent('botCreate',draft),/BOT_INTENT_STORE_CHANGED/);
  assert.deepEqual(await recoverPresent('reconcileBotCreate',{bot}),{botId:bot,status:'PRESENT'});
});

test('Human, assigned Lead, and assigned Supervisor hand off a request through the worker and real stdio entry points', async t => {
  const data=await mkdtemp(join(tmpdir(),'Dreaming SLP roles-'));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const routes=new Map(), storage=new Map();
  register({panels:{handle:(key,fn)=>routes.set(key,fn)},
    storage:{get:key=>storage.get(key),set:(key,value)=>storage.set(key,value)}},
    {python,data,source:process.cwd()});
  const context={panel:{surface:'panel',contributionId:'slp-control'}};
  const human=(key,body)=>routes.get('dreaming.'+key)(body,context);
  function role(subject,run,grants,operation,body) {
    const stream='run/'+run;
    const args=['-B','-m','dreaming_slp.bridge','--data',data,'--subject',subject,
      ...grants.flatMap(grant=>['--grant',grant+'@'+stream])];
    return JSON.parse(execFileSync(python,args,{encoding:'utf8',timeout:10000,
      input:JSON.stringify({schemaVersion:1,stream,operation,body})+'\n'}));
  }
  const first=await human('create',{objective:'Run thứ nhất'});
  assert.equal(await human('ackCreate',{run:first}),true);
  const second=await human('create',{objective:'Run khác'});
  assert.equal(await human('ackCreate',{run:second}),true);
  const requestId=await human('requestTaskId',{});
  const path=String.raw`D:\Dự án thử\đầu vào.md`;
  const paths = [path, '/tmp/Dự án thử/đầu ra.md'];
  const criteria=['Giữ nguyên đường dẫn','Kiểm tra đầu ra','Không thay đổi dữ liệu gốc'];
  const goal='Đọc yêu cầu mẫu ' + '🧪'.repeat(2049);
  const payload={run:first,requestId,goal,scope:'fixture',output:'receipt',criteria,paths};
  await assert.rejects(human('requestTask',{...payload,scope:'\u0085\u001c'}),/INVALID_DRAFT/);
  await assert.rejects(human('requestTask',{...payload,paths:['opaque\udfff']}),/INVALID_DRAFT/);
  await assert.rejects(human('requestTask',{...payload,criteria:[criteria[0],criteria[0]]}),/INVALID_DRAFT/);
  const submitted=await human('requestTask',payload);
  assert.equal(submitted.status,'PENDING_LEAD');
  const inbox=(subject,run,body)=>role(subject,run,['LeadRequests'],'LeadRequests',body);
  assert.equal(inbox('human',first,{}).error,'SCOPE_DENIED');
  assert.equal(inbox('lead-'+second,first,{}).error,'SCOPE_DENIED');
  const exact=inbox('lead-'+first,first,{requestId}).result;
  assert.equal(exact.request.goal,goal);
  assert.deepEqual(exact.request.paths,paths);
  assert.deepEqual(exact.request.criteria,criteria);
  const approve={key:'promote',version:exact.sequence,generation:exact.generation,
    payload:{requestId,taskId:'reviewed-task'}};
  const approval=(subject)=>role(subject,first,['ApproveTaskRequest'],'ApproveTaskRequest',approve);
  assert.equal(approval('human').error,'SCOPE_DENIED');
  assert.equal(approval('lead-'+second).error,'SCOPE_DENIED');
  assert.equal(approval('lead-'+first).result.data.status,'READY');
  assert.deepEqual(inbox('lead-'+first,first,{}).result.requests,[]);
  const inspect=(subject,run)=>role(subject,run,['SupervisorOverview'],'SupervisorOverview',{});
  assert.equal(inspect('supervisor-'+second,first).error,'SCOPE_DENIED');
  assert.deepEqual(inspect('supervisor-'+first,first).result.tasks,[
    {taskId:'reviewed-task',peer:null,attempt:0,status:'READY',bindingRecorded:false,reviewPassed:null},
  ]);
  assert.deepEqual(inspect('supervisor-'+second,second).result.tasks,[]);
  const snapshot=await human('snapshot',{run:first});
  assert.deepEqual(snapshot.state.tasks['reviewed-task'].criteria,criteria);
  assert.equal(snapshot.state.taskRequests[requestId].status,'ACCEPTED_BY_LEAD');
  assert.deepEqual(snapshot.state.tasks['reviewed-task'].contract.paths,paths);
  const dependent=role('lead-'+first,first,['AddTask'],'AddTask',{
    key:'dependent',version:snapshot.sequence,generation:snapshot.generation,
    payload:{taskId:'dependent',dependencies:['reviewed-task'],criteria:['Verify ordering'],requiredSkills:['fixture-notes'],
      contract:{goal:'Dependent Task',scope:'fixture',output:'receipt'}},
  });
  assert.equal(dependent.ok,true);
  const overview=summarizeRun(await human('snapshot',{run:first}),first);
  assert.equal(overview.lead,'lead-'+first);
  assert.equal(overview.supervisor,'supervisor-'+first);
  assert.equal(overview.taskRows.find(row=>row.taskId==='dependent').status,'WAITING_FOR_DEPENDENCIES');
  assert.deepEqual(overview.taskRows.find(row=>row.taskId==='dependent').requiredSkills,['fixture-notes']);
  assert.deepEqual(overview.taskRows.find(row=>row.taskId==='reviewed-task').requiredSkills,[]);
  assert.deepEqual(summarizeRun(await human('snapshot',{run:second}),second).taskRows,[]);
  const beforePeer=await human('snapshot',{run:first});
  function assign(taskId,peer,worktree,version) {
    return role('lead-'+first,first,['Assign'],'Assign',{
      key:'assign-'+taskId,version,generation:1,payload:{taskId,peer,reviewer:'reviewer',worktree},
    });
  }
  const assignment=assign('reviewed-task','peer1','box1',beforePeer.sequence);
  assert.equal(assignment.ok,true);
  const queuedMcp = execFileSync(python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.mcp import Tool, ToolFabric
from dreaming_slp.store import Principal, Store
fabric = ToolFabric(Store(Path(sys.argv[1]) / 'dreaming-slp.sqlite'))
tool = Tool('read','untrusted fixture description',{'type':'object','properties':{},'additionalProperties':False},'read')
for scope, subject, server in [('run/'+sys.argv[2],'peer1','A'),('run/'+sys.argv[2],'peer1','B'),
    ('run/'+sys.argv[2],'different-peer','not-this-peer'),('run/'+sys.argv[3],'peer1','not-this-run')]:
    lead = Principal('fixture',frozenset({'mcp.manage@'+scope}))
    ref, = fabric.register(lead,scope,server,[tool],version='1')
    fabric.grant(lead,scope,subject,ref,invoke=(server=='B'))
    if server=='B':
        caller = Principal(subject,frozenset({'mcp.invoke@'+scope}))
        print(fabric.enqueue(caller,scope,ref,'fixture-queued',{})['callId'])
`,data,first,second],{timeout:10000,encoding:'utf8'}).trim();
  const mcpScope={run:first,taskId:'reviewed-task',storeInstance:(await human('snapshot',{run:first})).storeInstance};
  const mcp = await human('mcpPeerTools',mcpScope);
  assert.deepEqual(mcp.tools,[{server:'A',name:'read',revision:1,status:'DISCOVERY_ONLY'},
    {server:'B',name:'read',revision:1,status:'INVOKE_GRANTED'}]);
  assert.equal(mcp.peer,'peer1');
  assert.ok(!JSON.stringify(mcp).includes('untrusted fixture description'));
  await assert.rejects(human('mcpPeerTools',{...mcpScope,subject:'different-peer'}),/SCOPE_DENIED/);
  await assert.rejects(human('mcpPeerTools',{...mcpScope,run:second}),/MCP_TASK_UNASSIGNED/);
  const deniedMcp = role('foreign',first,['mcp.inspect_assignment'],'McpPeerTools',{taskId:'reviewed-task',storeInstance:mcpScope.storeInstance});
  assert.equal(deniedMcp.error,'SCOPE_DENIED');
  const {run,taskId,peer,attempt,generation,sequence,storeInstance}=mcp;
  const revoke={run,taskId,peer,attempt,generation,sequence,storeInstance,server:'B',name:'read',revision:1};
  await assert.rejects(human('mcpPeerTools',{...mcpScope,storeInstance:'a'.repeat(32)}),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(human('mcpRevokePeerTool',{...revoke,storeInstance:'a'.repeat(32)}),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(human('mcpRevokePeerTool',{...revoke,peer:'different-peer'}),/STALE_MCP_ASSIGNMENT/);
  await assert.rejects(human('mcpRevokePeerTool',{...revoke,sequence:sequence-1}),/STALE_MCP_ASSIGNMENT/);
  await assert.rejects(human('mcpRevokePeerTool',{...revoke,revision:2}),/STALE_MCP_GRANT/);
  const {run:_run, ...body} = revoke;
  assert.equal(role('foreign',first,['mcp.revoke_assignment'],'McpRevokePeerTool',body).error,'SCOPE_DENIED');
  const revoked=await human('mcpRevokePeerTool',revoke);
  assert.deepEqual(revoked,{run,taskId,peer,server:'B',name:'read',revision:2,status:'REVOKED',queuedDenied:1});
  await assert.rejects(human('mcpRevokePeerTool',revoke),/STALE_MCP_GRANT/);
  assert.deepEqual((await human('mcpPeerTools',{run,taskId,storeInstance})).tools,
    [{server:'A',name:'read',revision:1,status:'DISCOVERY_ONLY'},{server:'B',name:'read',revision:2,status:'REVOKED'}]);
  assert.equal(execFileSync(python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.mcp import ToolFabric
from dreaming_slp.store import Principal, Store
fabric = ToolFabric(Store(Path(sys.argv[1]) / 'dreaming-slp.sqlite'))
scope = 'run/' + sys.argv[2]
caller = Principal('peer1',frozenset({'mcp.invoke@'+scope}))
assert fabric.status(caller,scope,sys.argv[3])['status'] == 'denied'
receipt, token = fabric.claim(caller,scope,sys.argv[3],{})
assert token is None
print(receipt['status'])
`,data,first,queuedMcp],{timeout:10000,encoding:'utf8'}).trim(),'denied');
  const attemptTarget={run:first,taskId:'reviewed-task',attempt:1,storeInstance};
  const trace=await human('attemptTimeline',attemptTarget);
  assert.deepEqual(trace.events,[{event:'Assign',sequence:assignment.result.sequence,generation:1}]);
  assert.equal(trace.through,assignment.result.sequence);
  assert.equal(trace.generation,1);
  assert.equal(trace.legacyUnattributed,0);
  assert.equal(trace.candidateEvidence,'UNRECORDED');
  await assert.rejects(human('attemptTimeline',{...attemptTarget,storeInstance:'a'.repeat(32)}),/STORE_INSTANCE_CHANGED/);
  assert.deepEqual(trace.currentUncertainOperations,[]);
  assert.ok(!JSON.stringify(trace).includes('box1'));
  await assert.rejects(human('attemptTimeline',{...attemptTarget,run:second}),/NOT_FOUND/);
  await assert.rejects(human('attemptTimeline',{...attemptTarget,run:'foreign'}),/SCOPE_DENIED/);
  await assert.rejects(human('attemptTimeline',{...attemptTarget,attempt:2}),/NOT_FOUND/);
  await assert.rejects(human('attemptTimeline',{...attemptTarget,attempt:0}),/SCOPE_DENIED/);
  await assert.rejects(human('attemptTimeline',{...attemptTarget,includeArtifacts:true}),/SCOPE_DENIED/);
  const stopSnapshot=await human('snapshot',{run:first});
  const stopTarget={run:first,generation:beforePeer.generation,taskId:'reviewed-task',peer:'peer1',attempt:1,
    storeInstance:stopSnapshot.storeInstance};
  await assert.rejects(human('stopPeer',{...stopTarget,generation:stopTarget.generation+1}),/STALE_PEER_TARGET/);
  assert.equal((await human('snapshot',{run:first})).state.tasks['reviewed-task'].status,'ASSIGNED');
  const {storeInstance:oldInstance,...unbound}=stopTarget;
  await assert.rejects(human('stopPeer',unbound),/SCOPE_DENIED/);
  execFileSync(python,['-B','-c',`
from pathlib import Path
import sys
from dreaming_slp.store import Principal, Store
Store(Path(sys.argv[1])/'dreaming-slp.sqlite').rotate_restored_instance(
    Principal('fixture-restorer',frozenset({'checkpoint.restore@system'})))
`,data],{timeout:10000});
  await assert.rejects(human('stopPeer',stopTarget),/STORE_INSTANCE_CHANGED/);
  const restored=await human('snapshot',{run:first});
  assert.equal(restored.sequence,stopSnapshot.sequence);
  assert.equal(restored.generation,stopSnapshot.generation);
  assert.notEqual(restored.storeInstance,oldInstance);
  assert.equal(restored.state.tasks['reviewed-task'].status,'ASSIGNED');
  const canceled=await human('stopPeer',{...stopTarget,storeInstance:restored.storeInstance});
  assert.equal(canceled.status,'STOPPED');
  assert.equal(canceled.proof,'UNSENT_LAUNCH');
  const beforeUnknown=await human('snapshot',{run:first});
  const unknown=role('lead-'+first,first,['AddTask'],'AddTask',{
    key:'unknown',version:beforeUnknown.sequence,generation:1,
    payload:{taskId:'unknown',criteria:['fixture'],contract:{goal:'fixture',scope:'local',output:'receipt'}},
  });
  assert.equal(unknown.ok,true);
  assert.equal(assign('unknown','peer2','box2',unknown.result.sequence).ok,true);
  execFileSync(python,['-B','-c',`
from pathlib import Path
import sys
from dreaming_slp.effects import Effects
from dreaming_slp.store import Principal, Store
stream='run/'+sys.argv[2]
claim=Effects(Store(Path(sys.argv[1])/'dreaming-slp.sqlite')).claim(
    Principal('adapter',frozenset({'dispatch@'+stream})),stream,kinds=('launch',))
assert claim and claim.payload['taskId']=='unknown'
`,data,first],{timeout:10000});
  const beforeClaimStop=await human('snapshot',{run:first});
  const claimedTarget={run:first,taskId:'unknown',peer:'peer2',attempt:1,
    generation:beforeClaimStop.generation,storeInstance:beforeClaimStop.storeInstance};
  assert.deepEqual(await human('stopPeer',claimedTarget),
    {status:'STOPPING',taskId:'unknown',peer:'peer2',attempt:1});
  assert.deepEqual(await human('stopPeer',claimedTarget),{status:'STOPPING'});
  const wholeRun = await human('snapshot',{run:first});
  assert.equal(wholeRun.sequence,beforeClaimStop.sequence+1);
  assert.equal((await human('stop',{run:first,generation:wholeRun.generation,sequence:wholeRun.sequence,
    storeInstance:wholeRun.storeInstance})).status,'STOPPING');
  assert.equal(inspect('supervisor-'+first,first).result.stopStatus,'STOPPING');
  assert.equal(inspect('supervisor-'+second,second).result.stopStatus,null);
});

test('opt-in Orca worker reads only the assigned worktree from Git through stdio', async t => {
  const data = await mkdtemp(join(tmpdir(),'Dreaming SLP changes-'));
  t.after(() => rm(data,{recursive:true,force:true}));
  const python = process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const repo=join(data,'repo'), root=join(data,'allocations');
  const seed = `
from pathlib import Path
import subprocess,sys
from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox
from dreaming_slp.store import Principal,Store
data=Path(sys.argv[1]).resolve()
repo=data/'repo'
repo.mkdir()
def git(*args):
    return subprocess.check_output(['git','-C',str(repo),*args],text=True).strip()
git('init','-q')
hooks=data/'fixture-no-hooks'
hooks.mkdir()
git('config','--local','core.hooksPath',hooks.as_posix())
(repo/'tracked').touch()
git('add','tracked')
git('-c','user.name=fixture','-c','user.email=fixture@example.invalid','-c','commit.gpgsign=false','commit','-qm','base')
base=git('rev-parse','HEAD')
box=Runbox(repo,data/'allocations')
kernel=Kernel(Store(data/'dreaming-slp.sqlite'))
for run,owner,ref in [('left','human','first'),('right','different-owner','second'),('middle','human','third')]:
    work=box.allocate(ref,base)
    (work/(ref+'-private')).write_text('private body',encoding='utf-8')
    def write(who,operation,at,payload):
        actor=Principal(who,frozenset({operation+'@run/'+run}))
        kernel.command(actor,run,operation,dict(version=at,generation=1,key=operation,payload=payload))
    write(owner,'CreateRun',0,dict(lead='lead',supervisor='supervisor',objective='test'))
    write('lead','AddTask',1,dict(taskId='same',dependencies=[],criteria=['ok'],
          contract=dict(goal='test',scope='local',output='test')))
    write('lead','Assign',2,dict(taskId='same',peer='peer',reviewer='reviewer',worktree=ref))
`;
  execFileSync(python,['-B','-c',seed,data],{timeout:10000});
  const context={panel:{surface:'panel',contributionId:'slp-control'}};
  const wire=cfg=>{
    const routes=new Map();
    register({panels:{handle:(key,func)=>routes.set(key,func)},storage:{
      get:key=>key==='portable.runs.v1'?['left','right','middle']:null}}, {python,data,source:process.cwd(),...cfg});
    return (input,ctx=context,method='worktreeChanges')=>routes.get('dreaming.'+method)(input,ctx);
  };
  const read=wire({runboxRepo:repo,runboxRoot:root});
  const initial=await read({run:'left'},context,'snapshot');
  const initialScope={run:'left',storeInstance:initial.storeInstance,tier:'worktree'};
  const preflight=(probe=initialScope,wireRead=read)=>wireRead(probe,context,'runboxPreflight');
  assert.deepEqual(await preflight(),{run:'left',storeInstance:initial.storeInstance,requestedTier:'worktree',
    backend:'worktree',processIsolation:false,status:'WORKTREE_LAYOUT_VERIFIED',generation:1,sequence:3});
  for (const tier of ['process','wsl2','container','vm','remote']) {
    const result=await preflight({...initialScope,tier});
    assert.equal(result.status,'TIER_UNSUPPORTED');
    assert.equal(result.requestedTier,tier);
    assert.equal(result.processIsolation,false);
  }
  assert.equal((await preflight(initialScope,wire({}))).status,'NOT_CONFIGURED');
  const missingRoot=join(data,'no-allocation-here');
  assert.equal((await preflight(initialScope,wire({runboxRepo:repo,runboxRoot:missingRoot}))).status,'HOST_PATHS_UNVERIFIED');
  assert.ok(!(await readdir(data)).includes('no-allocation-here'));
  assert.equal((await preflight(initialScope,wire({runboxRepo:root,runboxRoot:repo}))).status,'GIT_UNVERIFIED');
  await assert.rejects(preflight({...initialScope,run:'right'}),/SCOPE_DENIED/);
  await assert.rejects(preflight({...initialScope,storeInstance:'a'.repeat(32)}),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(preflight({...initialScope,repo}),/SCOPE_DENIED/);
  assert.deepEqual((await readdir(root)).sort(),['first','second','third']);
  const good={run:'left',taskId:'same',storeInstance:initial.storeInstance,
    sequence:initial.sequence,generation:initial.generation,attempt:1};
  await assert.rejects(wire({})(good),/WORKTREE_HOST_UNCONFIGURED/);
  const row=await read(good);
  assert.equal(row.run,'left');
  assert.equal(row.taskId,'same');
  assert.deepEqual(row,{...good,committed:[],pending:[{path:'first-private',index:'?',workingTree:'?'}]});
  for (const outdated of [{sequence:2},{generation:2},{attempt:2}]) {
    await assert.rejects(read({...good,...outdated}),/STALE_WORKTREE_READ/);
    await assert.rejects(read({...good,...outdated},context,'worktreeRetention'),/STALE_WORKTREE_READ/);
  }
  assert.ok(!JSON.stringify(row).includes('private body'));
  const retained = await read(good,context,'worktreeRetention');
  assert.deepEqual(retained,{...good,sequence:3,generation:1,attempt:1,
    status:'retained',reason:'worktree_files_present'});
  assert.ok(!JSON.stringify(retained).includes('first-private'));
  const scope = {...good,sequence:3,generation:1,attempt:1};
  assert.deepEqual(await loadWorktreeRetention({active:()=>true,observe:async()=>retained,
    confirm:async()=>scope}),retained);
  await assert.rejects(loadWorktreeRetention({active:()=>true,observe:async()=>retained,
    confirm:async()=>({...scope,run:'middle'})}),/STALE_WORKTREE_READ/);
  await assert.rejects(read({...good,run:'right'},context,'worktreeRetention'),/SCOPE_DENIED/);
  await assert.rejects(read({...good,worktreeRef:'second'},context,'worktreeRetention'),/SCOPE_DENIED/);
  await assert.rejects(read({...good,run:'right'}),/SCOPE_DENIED/);
  await assert.rejects(read({...good,worktreeRef:'second'}),/SCOPE_DENIED/);
  await assert.rejects(read(good,{panel:{surface:'panel',contributionId:'foreign'}}),/SCOPE_DENIED/);

  const deferred = () => {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return {promise, resolve};
  };
  let revision = 0, selected = null, displayed = null, confirmed = 0;
  const visit = (target, hold) => {
    selected = target.run;
    const token = ++revision;
    const active = () => token === revision && selected === target.run;
    return loadFileChanges({
      active,
      observe: async () => {
        const observed = await read(target);
        if (hold) {
          hold.captured.resolve(observed);
          await hold.release.promise;
        }
        return observed;
      },
      confirm: async () => {
        const snapshot = await read({run:target.run},context,'snapshot');
        const view = summarizeRun(snapshot,target.run);
        const task = view.taskRows.find(task => task.taskId === target.taskId);
        confirmed++;
        return {run:view.runId, taskId:task.taskId, attempt:task.attempt,
                sequence:view.sequence, generation:view.generation,storeInstance:view.storeInstance};
      }
    }).then(result => { if (result && active()) displayed = result; });
  };

  const holdA = {captured:deferred(),release:deferred()};
  const pendingA = visit(good,holdA);
  const previousA = await Promise.race([holdA.captured.promise,pendingA]);
  assert.equal(previousA.pending[0].path,'first-private');
  const holdB = {captured:deferred(),release:deferred()};
  const pendingB = visit({...good,run:'middle'},holdB);
  const previousB = await Promise.race([holdB.captured.promise,pendingB]);
  assert.equal(previousB.pending[0].path,'third-private');

  // Real Git-only edit: no Kernel event changes the first Run's sequence.
  await rm(join(root,'first','work','first-private'));
  await writeFile(join(root,'first','work','tệp-mới.md'),'fixture');
  await visit(good);
  const latest = displayed;
  assert.equal(latest.run,'left');
  assert.equal(latest.sequence,previousA.sequence);
  assert.equal(latest.attempt,previousA.attempt);
  assert.equal(latest.generation,previousA.generation);
  assert.deepEqual(latest.pending,[{path:'tệp-mới.md',index:'?',workingTree:'?'}]);
  holdB.release.resolve();
  await pendingB;
  assert.equal(displayed,latest);
  holdA.release.resolve();
  await pendingA;
  assert.equal(displayed,latest);
  assert.equal(confirmed,1);

  // Restore changes the store token even when all visible Run/Task versions match.
  const lastObserved = await read(good);
  execFileSync(python,['-B','-c',`
from pathlib import Path
import sys
from dreaming_slp.store import Principal, Store
Store(Path(sys.argv[1])/'dreaming-slp.sqlite').rotate_restored_instance(
    Principal('fixture-restorer',frozenset({'checkpoint.restore@system'})))
`,data],{timeout:10000});
  const restored=await read({run:'left'},context,'snapshot');
  assert.equal(restored.sequence,lastObserved.sequence);
  assert.notEqual(restored.storeInstance,good.storeInstance);
  await assert.rejects(read(good),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(read(good,context,'worktreeRetention'),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(loadFileChanges({active:()=>true,observe:()=>lastObserved,
    confirm:()=>({...scope,storeInstance:restored.storeInstance})}),/STALE_WORKTREE_READ/);
  const leftTarget = {...good,storeInstance:restored.storeInstance};
  const refreshed=await read(leftTarget);
  assert.deepEqual(refreshed.pending,lastObserved.pending);

  // Rehearse two conversations sharing a repo, with the same Task label.
  // The application sees only filenames/status; Git and file contents are
  // independently checked in the disposable worktrees.
  const middleTarget = {...leftTarget,run:'middle'};
  const firstWork = join(root,'first','work'), thirdWork=join(root,'third','work');
  const git = (cwd,...args) => execFileSync('git',['-C',cwd,...args],{encoding:'utf8',timeout:25000});
  await writeFile(join(repo,'tracked'),'dirty base');
  await writeFile(join(firstWork,'tracked'),'edit left');
  await writeFile(join(thirdWork,'tracked'),'edit middle');
  await rm(join(thirdWork,'third-private'));
  await writeFile(join(thirdWork,'ghi-chú-B.md'),'fixture B');
  const baseBefore=git(repo,'status','--porcelain=v1','-z');
  const rightBefore=git(join(root,'second','work'),'status','--porcelain=v1','-z');
  const middleBefore=git(thirdWork,'status','--porcelain=v1','-z');
  const firstBefore=git(firstWork,'status','--porcelain=v1','-z');
  assert.equal(firstBefore,' M tracked\0?? tệp-mới.md\0');
  assert.equal(middleBefore,' M tracked\0?? ghi-chú-B.md\0');

  await visit(leftTarget);
  assert.deepEqual(displayed.pending.map(item=>item.path),['tracked','tệp-mới.md']);
  await visit(middleTarget);
  assert.deepEqual(displayed.pending.map(item=>item.path),['tracked','ghi-chú-B.md']);
  await visit(leftTarget);
  assert.deepEqual(displayed.pending.map(item=>item.path),['tracked','tệp-mới.md']);
  git(firstWork,'add','--','tracked','tệp-mới.md');
  git(firstWork,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','-c','commit.gpgsign=false',
      'commit','--quiet','-m','Left fixture only');
  await visit(leftTarget);
  assert.deepEqual(displayed.pending,[]);
  assert.deepEqual(Object.fromEntries(displayed.committed.map(({path,status})=>[path,status])),
    {tracked:'M','tệp-mới.md':'A'});
  await visit(middleTarget);
  assert.deepEqual(displayed.committed,[]);
  assert.deepEqual(displayed.pending.map(item=>item.path),['tracked','ghi-chú-B.md']);
  assert.equal(git(thirdWork,'status','--porcelain=v1','-z'),middleBefore);
  assert.equal(git(join(root,'second','work'),'status','--porcelain=v1','-z'),rightBefore);
  assert.equal(git(repo,'status','--porcelain=v1','-z'),baseBefore);
  assert.equal(await readFile(join(repo,'tracked'),'utf8'),'dirty base');
  assert.equal(await readFile(join(thirdWork,'tracked'),'utf8'),'edit middle');
  assert.ok(!JSON.stringify(displayed).includes('edit middle'));
  await assert.rejects(read({...leftTarget,run:'right'}),/SCOPE_DENIED/);
});

test('Bot memory routes honor fixed host source grants and recheck open', async t => {
  const data = await mkdtemp(join(tmpdir(), 'Dreaming SLP memory-'));
  t.after(() => rm(data, {recursive: true, force: true}));
  const routes = new Map();
  const cfg = {python: process.env.TEST_PYTHON ?? execFileSync('python', ['-c', 'import sys;print(sys.executable)'],
    {encoding:'utf8'}).trim(), data, source: process.cwd()};
  register({panels:{handle:(key,fn)=>routes.set(key,fn)},
    storage:{get:key=>key==='portable.bots.v1' ? ['B','C'] : undefined, set:()=>assert.fail('unexpected write')}},cfg);
  const ctx = {panel:{surface:'panel',contributionId:'slp-control'}};
  let storeInstance='1'.repeat(32);
  const callRead = (method,input) => routes.get('dreaming.'+method)({storeInstance,...input},ctx);
  const search = input => callRead('botMemorySearch',input);
  const compare = input => callRead('botMemoryCompare',input);
  const open = input => callRead('botMemoryOpen',input);
  const remove = input => routes.get('dreaming.botMemoryDelete')(input,ctx);
  await assert.rejects(search({bot:'B',query:'nhật ký'}), /MEMORY_HOST_UNCONFIGURED/);
  cfg.botMemorySources = JSON.stringify({B:['chosen'], foreign:['other']});
  const seed = `
import sys
from pathlib import Path
from dreaming_slp.bots import Bots
from dreaming_slp.memory import Memory
from dreaming_slp.store import Principal, Store
store=Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
bot='bot/B'
owner=Principal('human',frozenset({'bot.manage@'+bot} |
  {'memory.'+verb+'@'+bot for verb in ('read','write','manage')} |
  {'memory.source.'+verb+'@source/'+sid for verb in ('read','manage') for sid in ('chosen','other')}))
memory=Memory(store)
if sys.argv[2]=='seed':
    Bots(store).create(owner,'B','fixtures')
    for sid in ('chosen','other'):
        memory.source(owner,scope=bot,source_id=sid,reference='fixture:'+sid,digest='e'*64)
        row=memory.ingest(owner,scope=bot,source_id=sid,subject='nhật ký',kind='semantic',
                          content='nhật ký '+sid,effective_at=100)
        if sid=='chosen':
            memory.source(owner,scope=bot,source_id=sid,reference='fixture:'+sid,digest='f'*64)
            memory.ingest(owner,scope=bot,source_id=sid,subject='nhật ký',kind='semantic',
                          content='nhật ký chosen v2',effective_at=200,supersedes=row['record_id'])
elif sys.argv[2]=='rotate':
    store.rotate_restored_instance(Principal('restorer',frozenset({'checkpoint.restore@system'})))
else:
    memory.source(owner,scope=bot,source_id='chosen',reference='fixture:chosen',digest='e'*64,enabled=sys.argv[2]=='enable')
`;
  execFileSync(cfg.python,['-B','-c',seed,data,'seed'],{timeout:10000});
  storeInstance=(await routes.get('dreaming.botHistory')({bot:'B'},ctx)).storeInstance;
  await assert.rejects(routes.get('dreaming.botMemorySearch')({bot:'B',query:'nhật ký'},ctx),/SCOPE_DENIED/);
  await assert.rejects(search({bot:'foreign',query:'nhật ký'}), /SCOPE_DENIED/);
  await assert.rejects(search({bot:'C',query:'nhật ký'}), /MEMORY_HOST_UNCONFIGURED/);
  await assert.rejects(search({bot:'B',query:'nhật ký',sources:['other']}), /SCOPE_DENIED/);
  const result = await search({bot:'B',query:'nhật ký'});
  assert.equal(result.count,1);
  assert.equal(result.storeInstance,storeInstance);
  assert.deepEqual(result.items.map(row=>row.snippet),['nhật ký chosen v2']);
  const opening = {bot:'B',recordId:result.items[0].record_id};
  const isolated = await compare(opening);
  assert.equal(isolated.status,'NO_VISIBLE_CONFLICT');
  assert.equal(isolated.alternative_count,0);
  assert.ok(!JSON.stringify(isolated).includes('other'));
  cfg.botMemorySources = JSON.stringify({B:['chosen','other']});
  const shared = await compare(opening);
  assert.equal(shared.status,'CONFLICT');
  assert.deepEqual(shared.alternatives.map(row=>[row.source_id,row.snippet]),[['other','nhật ký other']]);
  assert.ok(!JSON.stringify(shared).includes('fixture:other'));
  await assert.rejects(compare({...opening,bot:'C'}),/MEMORY_HOST_UNCONFIGURED/);
  cfg.botMemorySources = JSON.stringify({B:['chosen']});
  assert.equal((await compare(opening)).alternative_count,0);
  const readOnly = await open(opening);
  assert.equal(readOnly.content_trust,'untrusted-data');
  assert.equal(readOnly.delete_confirmation,undefined);
  await assert.rejects(remove({...opening,confirmation:'0'.repeat(64)}),/SCOPE_DENIED/);
  cfg.botMemoryManage = 'B';
  const prepared = {...opening,confirmation:(await open(opening)).delete_confirmation};
  assert.match(prepared.confirmation,/^[a-f0-9]{64}$/);
  const historical = await search({bot:'B',query:'nhật ký',asOf:199});
  assert.equal(historical.as_of,199);
  assert.deepEqual(historical.items.map(row=>[row.snippet,row.source_revision]),[['nhật ký chosen',1]]);
  const old = {bot:'B',recordId:historical.items[0].record_id,asOf:199};
  const openedOld = await open(old);
  assert.equal(openedOld.effective_at,100);
  assert.equal(openedOld.delete_confirmation,undefined);
  assert.equal((await compare(old)).status,'NO_VISIBLE_CONFLICT');
  assert.equal((await compare({bot:'B',recordId:old.recordId})).status,'HISTORICAL_RECORD');
  await assert.rejects(remove({...prepared,recordId:old.recordId}),/MEMORY_CONFIRMATION_CHANGED/);
  await assert.rejects(open({...opening,asOf:199}), /NOT_FOUND/);
  await assert.rejects(search({bot:'B',query:'nhật ký',asOf:null}), /SCOPE_DENIED/);
  execFileSync(cfg.python,['-B','-c',seed,data,'revoke'],{timeout:10000});
  await assert.rejects(open(opening), /NOT_FOUND/);
  await assert.rejects(compare(opening),/NOT_FOUND/);
  await assert.rejects(remove(prepared),/NOT_FOUND/);
  await assert.rejects(open(old), /NOT_FOUND/);
  assert.equal((await search({bot:'B',query:'nhật ký',asOf:199})).count,0);
  assert.equal((await search({bot:'B',query:'nhật ký'})).count,0);
  execFileSync(cfg.python,['-B','-c',seed,data,'enable'],{timeout:10000});
  execFileSync(cfg.python,['-B','-c',seed,data,'rotate'],{timeout:10000});
  await assert.rejects(search({bot:'B',query:'nhật ký'}),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(open(opening),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(compare(opening),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(remove(prepared),/MEMORY_CONFIRMATION_CHANGED/);
  const staleStore=storeInstance;
  storeInstance=(await routes.get('dreaming.botHistory')({bot:'B'},ctx)).storeInstance;
  assert.notEqual(storeInstance,staleStore);
  assert.equal((await open(opening)).storeInstance,storeInstance);
  const refreshed = {...opening,confirmation:(await open(opening)).delete_confirmation};
  assert.notEqual(refreshed.confirmation,prepared.confirmation);
  assert.deepEqual(await remove(refreshed),{recordId:opening.recordId,status:'DELETED'});
  await assert.rejects(open(opening),/NOT_FOUND/);
  await assert.rejects(remove(refreshed),/NOT_FOUND/);
  assert.deepEqual((await search({bot:'B',query:'nhật ký'})).items.map(item=>item.record_id),[old.recordId]);
});

test('Codex executable fingerprint mismatch never reports a runnable probe', async t => {
  const data = await mkdtemp(join(tmpdir(),'Dreaming Codex digest-'));
  t.after(() => rm(data,{recursive:true,force:true}));
  const codex = join(data,'fixture');
  await writeFile(codex,'fixture must never execute');
  const python = process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const cfg = {python,source:process.cwd(),codex,expectedCodexVersion:'0.173.0',expectedCodexSha:'0'.repeat(64)};
  const report = await probeCodex(cfg);
  assert.equal(report.transport,'unavailable');
  assert.equal(report.executablePin,'mismatch');
  assert.equal(report.ephemeralStart,'not_tested');
  assert.ok(!JSON.stringify(report).includes(codex));
  assert.deepEqual(await probeCodex(cfg,undefined,{catalogOnly:true}),{provider:'codex',transport:'unavailable'});
});

test('local Codex diagnostics cannot promote native features from transport', () => {
  const now = 1_900_000_000;
  const supported = providerDiagnostics({transport:'initialized',ephemeralStart:'verified',isolatedProfile:'empty_verified'},now).profiles[0];
  assert.equal(supported.observedAt,now);
  assert.equal(supported.capabilities.transport.state,'supported');
  assert.equal(supported.capabilities.ephemeralStart.state,'supported');
  for (const k of ['launch','identity','send','stop','nativeChild','usage','sameThreadResume','modelEffort']) {
    assert.deepEqual(supported.capabilities[k],{state:'unknown',source:null,reason:'not_tested'});
  }
  const blocked = providerDiagnostics({transport:'initialized',ephemeralStart:'sandbox_unavailable',isolatedProfile:'empty_verified'},now).profiles[0];
  assert.equal(blocked.capabilities.ephemeralStart.state,'degraded');
  assert.equal(blocked.capabilities.ephemeralStart.reason,'sandbox_unavailable');
  assert.equal(supported.isolatedProfile,'empty_verified');
  const wrongHome = providerDiagnostics({transport:'initialized',ephemeralStart:'verified',
    isolatedProfile:'home_unconfirmed'},now).profiles[0];
  assert.equal(wrongHome.isolatedProfile,'home_unconfirmed');
  assert.equal(wrongHome.capabilities.ephemeralStart.state,'unknown');
  assert.equal(wrongHome.capabilities.identity.state,'unknown');
});

test('Task submission survives worker restart before send and after commit without a duplicate', async t => {
  const data = await mkdtemp(join(tmpdir(),'Dreaming Task Journal-'));
  t.after(() => rm(data,{recursive:true,force:true}));
  const storage = new Map();
  const controller = new AbortController();
  const cfg = {python:process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim(),data,source:process.cwd()};
  const base = {panel:{surface:'panel',contributionId:'slp-control'}};
  function worker(failBeforeSend = false, overrideCfg = cfg, workerStorage = storage) {
    const routes = new Map();
    register({panels:{handle:(key,fn) => routes.set(key,fn)},storage:{
      get:key => workerStorage.get(key), set(key,value) {
        workerStorage.set(key,value);
        if (failBeforeSend && key.startsWith('portable.task-submit.v2.')) controller.abort();
      },
    }},overrideCfg);
    return (name,body,context=base) => routes.get('dreaming.'+name)(body,context);
  }
  let call = worker(true);
  const a = await call('create',{objective:'Exact Run'});
  await call('ackCreate',{run:a});
  const b = await call('create',{objective:'Neighbor Run'});
  await call('ackCreate',{run:b});
  const requestId = await call('requestTaskId',{});
  const payload = {run:a,requestId,goal:'Gửi lại đúng yêu cầu',scope:'fixture',output:'report',
    criteria:['check'],paths:[String.raw`D:\Dự án\tệp.md`, '/tmp/tệp.md']};
  await assert.rejects(call('requestTask',payload,{...base,signal:controller.signal}),/CANCELLED/);
  const savedMirror = storage.get('portable.task-submit.v2.' + a);
  call = worker();
  assert.deepEqual((await call('snapshot',{run:a})).state.taskRequests,{});
  assert.equal(await call('pendingTaskRequest',{run:b}),null);
  assert.deepEqual(await call('pendingTaskRequest',{run:a}),payload);
  // A separate worker does not share the private Orca journal. It sees the
  // exact reservation via stdio, and cannot substitute a different draft.
  const independent = worker(false,cfg,new Map([['portable.runs.v1',[a,b]]]));
  assert.deepEqual(await independent('pendingTaskRequest',{run:a}),payload);
  await assert.rejects(independent('requestTask',{...payload,requestId:await independent('requestTaskId',{})}),
    /TASK_SUBMISSION_PENDING/);
  const clonedData = join(data,'copy');
  await mkdir(clonedData);
  execFileSync(cfg.python,['-B','-c',`
from pathlib import Path
import sys
from dreaming_slp.store import Principal,Store
from dreaming_slp.checkpoints import Checkpoints
source, dest = map(Path,sys.argv[1:])
actor = Principal("fixture",frozenset({"checkpoint.capture@system","checkpoint.restore@system","memory.backup@system"}))
cp = Checkpoints(Store(source/"dreaming-slp.sqlite"),source/"checkpoints")
cp.capture(actor,"snapshot")
cp.restore(actor,"snapshot",destination=dest/"dreaming-slp.sqlite")
`,data,clonedData],{timeout:10000});
  const clone = worker(false,{...cfg,data:clonedData});
  const standaloneRestore = worker(false,{...cfg,data:clonedData},new Map([['portable.runs.v1',[a]]]));
  const storeInstance=(await call('snapshot',{run:a})).storeInstance;
  await assert.rejects(standaloneRestore('pendingTaskRequest',{run:a,storeInstance}),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(standaloneRestore('requestTask',{...payload,storeInstance}),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(standaloneRestore('cancelTaskRequest',{run:a,requestId,storeInstance}),/STORE_INSTANCE_CHANGED/);
  assert.deepEqual((await standaloneRestore('snapshot',{run:a})).state.taskRequests,{});
  await assert.rejects(clone('pendingTaskRequest',{run:a}),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(clone('requestTask',payload),/STORE_INSTANCE_CHANGED/);
  assert.deepEqual((await clone('snapshot',{run:a})).state.taskRequests,{});
  await assert.rejects(call('requestTask',{...payload,requestId:await call('requestTaskId',{})}),/TASK_SUBMISSION_PENDING/);
  await assert.rejects(call('requestTask',{...payload,paths:[]}),/TASK_SUBMISSION_PENDING/);
  assert.equal((await independent('requestTask',payload)).requestId,requestId);
  // Drop the caller's acknowledgment and start a fresh worker again.
  call = worker();
  assert.equal(await call('pendingTaskRequest',{run:a}),null);
  assert.equal((await call('requestTask',payload)).requestId,requestId);
  const saved = (await call('snapshot',{run:a})).state.taskRequests;
  assert.deepEqual(Object.keys(saved),[requestId]);
  assert.deepEqual(saved[requestId].paths,payload.paths);
  assert.deepEqual((await call('snapshot',{run:b})).state.taskRequests,{});
  await assert.rejects(call('cancelTaskRequest',{run:a,requestId}),/TASK_ALREADY_SUBMITTED/);
  // The panel froze this exact id, but the original submission never reached a worker.
  const unsent = {...payload,run:b,requestId:await call('requestTaskId',{})};
  assert.equal(await call('pendingTaskRequest',{run:b}),null);
  assert.deepEqual(await independent('cancelTaskRequest',{run:b,requestId:unsent.requestId}),
    {requestId:unsent.requestId,status:'CANCELLED'});
  await assert.rejects(call('requestTask',unsent),/TASK_SUBMISSION_CANCELLED/);
  assert.deepEqual(await call('pendingTaskRequest',{run:b,requestId:unsent.requestId}),
    {pending:null,cancelledRequestId:unsent.requestId});
  const draft = {...payload,run:b,requestId:await call('requestTaskId',{})};
  execFileSync(cfg.python,['-B','-c',`
import json,sys
from pathlib import Path
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal,Store
store=Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
d=json.loads(sys.argv[2])
run=d.pop('run')
with store.transaction() as db:
    instance=store.instance(db)
Kernel(store).reserve_task_submission(Principal('human',frozenset({'RequestTask@run/'+run})),run,instance,d)
`,data,JSON.stringify(draft)],{timeout:10000});
  await assert.rejects(call('cancelTaskRequest',{run:b,requestId}),/TASK_SUBMISSION_UNAVAILABLE/);
  assert.equal((await call('pendingTaskRequest',{run:b})).requestId,draft.requestId);
  const abandoned = {run:b,requestId:draft.requestId};
  // A different worker commits cancellation without clearing this worker's
  // mirror. Reopening that panel must not restore the discarded request.
  const mirrorKey = 'portable.task-submit.v2.' + b;
  storage.set(mirrorKey,{storeInstance:savedMirror.storeInstance,intent:draft});
  assert.deepEqual(await call('pendingTaskRequest',abandoned),{pending:draft,cancelledRequestId:null});
  assert.deepEqual(await independent('cancelTaskRequest',abandoned),{requestId:draft.requestId,status:'CANCELLED'});
  assert.deepEqual(await call('pendingTaskRequest',abandoned),{pending:null,cancelledRequestId:draft.requestId});
  assert.equal(storage.get(mirrorKey),null);
  assert.deepEqual(await call('pendingTaskRequest',abandoned),{pending:null,cancelledRequestId:draft.requestId});
  assert.deepEqual(await call('pendingTaskRequest',{run:a,requestId:draft.requestId}),{pending:null,cancelledRequestId:null});
  assert.deepEqual(await call('cancelTaskRequest',abandoned),{requestId:draft.requestId,status:'CANCELLED'});
  await assert.rejects(independent('requestTask',draft),/TASK_SUBMISSION_CANCELLED/);
  assert.equal(await independent('pendingTaskRequest',{run:b}),null);
  const edited = {...draft,goal:'Bản đã sửa',requestId:await call('requestTaskId',{})};
  assert.equal((await call('requestTask',edited)).requestId,edited.requestId);
  assert.deepEqual(Object.keys((await call('snapshot',{run:b})).state.taskRequests),[edited.requestId]);
});

test('Peer filter persists across worker registration without changing Run storage', async () => {
  const storage = new Map([['portable.runs.v1',['keep-run']]]);
  const ctx = {panel:{surface:'panel',contributionId:'slp-control'}};
  const open = () => {
    const routes = new Map();
    register({panels:{handle:(key, fn) => routes.set(key,fn)},
      storage:{get:key=>storage.get(key),set:(key,value)=>storage.set(key,value)}},{});
    return (route,input,context=ctx) => routes.get('dreaming.'+route)(input,context);
  };
  const call = open();
  assert.deepEqual(await call('activityFilter',{}),{mode:'all'});
  await assert.rejects(call('setActivityFilter',{mode:'stoppable',run:'keep-run'}),/VALIDATION/);
  await assert.rejects(call('setActivityFilter',{mode:'other'}),/VALIDATION/);
  await assert.rejects(call('setActivityFilter',{mode:'stoppable'},
    {panel:{surface:'panel',contributionId:'other'}}),/SCOPE_DENIED/);
  assert.equal(storage.size,1);
  assert.deepEqual(await call('setActivityFilter',{mode:'stoppable'}),{mode:'stoppable'});
  assert.deepEqual(await open()('activityFilter',{}),{mode:'stoppable'});
  assert.deepEqual(storage.get('portable.runs.v1'),['keep-run']);
  const key = [...storage.keys()].find(key => key !== 'portable.runs.v1');
  storage.set(key,{legacy:true});
  assert.deepEqual(await open()('activityFilter',{}),{mode:'all'});
  assert.deepEqual(storage.get(key),{legacy:true});
});

test('reduced motion is safe by default and persists only an exact acknowledged profile preference', async () => {
  const storage = new Map([['portable.runs.v1',['keep-run']],['portable.activity-filter.v1','attention']]);
  const key = 'portable.reduced-motion.v1';
  const ctx = {panel:{surface:'panel',contributionId:'slp-control'}};
  let allowWrite = true;
  const open = () => {
    const routes = new Map();
    register({panels:{handle:(key,fn)=>routes.set(key,fn)},
      storage:{get:k=>storage.get(k),set:(k,value)=>{if(allowWrite) storage.set(k,value)}}},{});
    return (route,input,context=ctx)=>routes.get('dreaming.'+route)(input,context);
  };
  const call = open();
  assert.deepEqual(await call('reducedMotion',{}),{enabled:true});
  await assert.rejects(call('reducedMotion',{run:'keep-run'}),/VALIDATION/);
  await assert.rejects(call('setReducedMotion',{enabled:'false'}),/VALIDATION/);
  await assert.rejects(call('setReducedMotion',{enabled:false,run:'keep-run'}),/VALIDATION/);
  await assert.rejects(call('setReducedMotion',{enabled:false},{panel:{surface:'panel',contributionId:'other'}}),/SCOPE_DENIED/);
  assert.equal(storage.has(key),false);
  allowWrite=false;
  await assert.rejects(call('setReducedMotion',{enabled:false}),/PREFERENCE_NOT_CONFIRMED/);
  allowWrite=true;
  assert.deepEqual(await call('setReducedMotion',{enabled:false}),{enabled:false});
  assert.deepEqual(await open()('reducedMotion',{}),{enabled:false});
  assert.deepEqual(await call('setReducedMotion',{enabled:true}),{enabled:true});
  assert.deepEqual(await open()('reducedMotion',{}),{enabled:true});
  storage.set(key,{enabled:false});
  assert.deepEqual(await call('reducedMotion',{}),{enabled:true});
  assert.deepEqual(storage.get('portable.runs.v1'),['keep-run']);
  assert.equal(storage.get('portable.activity-filter.v1'),'attention');
});

test('Orca host readiness reports only declared APIs and exposes no action or endpoint', async () => {
  const routes=new Map();
  const probes=[];
  const orca = {api:{major:1,minor:10},panels:{handle:(key,fn)=>routes.set(key,fn)},
    host:{has(method){
      probes.push(method);
      if (method==='agents.list') throw new Error('private details');
      return method==='workspace.list';
    },call(){assert.fail('capability report must not call the host');}}};
  register(orca,{});
  const check=routes.get('dreaming.orcaHostReadiness');
  const ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  assert.deepEqual(check({},ctx),{
    api:'COMPATIBLE_VERSION',scope:'DECLARATIONS_ONLY',desktop:'NOT_VERIFIED',runtimeIdentity:'NOT_VERIFIED',
    leadLaunch:'NOT_WIRED',leadFocus:'NOT_WIRED',methods:{workspaceList:'EXPOSED',agentList:'UNKNOWN',
      agentLaunch:'NOT_EXPOSED',terminalFocus:'NOT_EXPOSED',workspaceContext:'NOT_EXPOSED'}
  });
  assert.equal(probes.length,5);
  assert.throws(()=>check({run:'other'},ctx),/VALIDATION/);
  assert.throws(()=>check({},{panel:{surface:'panel',contributionId:'other'}}),/SCOPE_DENIED/);
  orca.api.minor=9;
  const old=check({},ctx);
  assert.equal(old.api,'UNKNOWN_OR_TOO_OLD');
  assert.ok(Object.values(old.methods).every(state=>state==='UNKNOWN'));
  assert.equal(probes.length,5);
});

test('attempt timeline re-reads migration and pending skill checks without exposing identities', async t => {
  const data = await mkdtemp(join(tmpdir(),'Dreaming SLP migration-'));
  t.after(() => rm(data,{recursive:true,force:true}));
  const python = process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const routes = new Map();
  register({panels:{handle:(key,fn)=>routes.set(key,fn)},storage:{
    get:key=>key==='portable.runs.v1'?['left','right','foreign','blocked','uncertain','git-fixture']:null}}, {python,data,source:process.cwd()});
  const context = {panel:{surface:'panel',contributionId:'slp-control'}};
  let timelineStore;
  const query = (run,attempt=1)=>routes.get('dreaming.attemptTimeline')({run,taskId:'same',attempt,storeInstance:timelineStore},context);
  const runFixture = (source,...args) => execFileSync(python,['-B','-c',source,data,...args],
    {timeout:10000,encoding:'utf8'}).trim();
  const move = runFixture(`
from pathlib import Path
import sys
from dreaming_slp.dispatch import Dispatcher
from dreaming_slp.kernel import Kernel, git_review_digest
from dreaming_slp.migration import Migrations
from dreaming_slp.providers import Binding
from dreaming_slp.store import Principal, Store
store=Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
kernel=Kernel(store)
for run in ('left','right','foreign','blocked','uncertain','git-fixture'):
    def send(subject,action,version,payload):
        actor=Principal(subject,frozenset({action+'@run/'+run}))
        kernel.command(actor,run,action,dict(version=version,generation=1,key=action,payload=payload))
    send('different-owner' if run=='foreign' else 'human','CreateRun',0,
         dict(lead='lead',supervisor='supervisor',objective='fixture'))
    send('lead','AddTask',1,dict(taskId='same',criteria=['fixture'],requiredSkills=['fixture-private-skill'] if run=='blocked' else [],
         contract=dict(goal='fixture',scope='local',output='text')))
    send('lead','Assign',2,dict(taskId='same',peer='peer',reviewer='reviewer',worktree='fixture-tree-'+run))
    if run=='blocked':
        host=Principal('adapter',frozenset({'dispatch@run/blocked','ConfirmNativeBinding@run/blocked'}))
        receipt=Dispatcher(store).launch_once(host,run,lambda _request: (_ for _ in ()).throw(AssertionError('no launch')))
        assert receipt=={'status':'skill_blocked','reason':'SKILL_HOST_UNCONFIGURED'}
        continue
    if run=='uncertain':
        from dreaming_slp.mcp import Tool, ToolFabric
        fabric=ToolFabric(store)
        scope='run/uncertain'
        controller=Principal('lead',frozenset({'mcp.manage@'+scope}))
        peer=Principal('peer',frozenset({'mcp.invoke@'+scope}))
        worker=Principal('worker',frozenset({'mcp.worker@'+scope}))
        tool,=fabric.register(controller,scope,'fixture-private-server',[
            Tool('write','fixture',dict(type='object',additionalProperties=False),'write')
        ],version='1')
        fabric.grant(controller,scope,peer.subject,tool,invoke=True)
        call=fabric.enqueue(peer,scope,tool,'fixture-private-key',{})['callId']
        _,ticket=fabric.claim(peer,scope,call,{})
        fabric.finish(worker,scope,call,ticket,outcome='transport_lost')
        host=Principal('adapter',frozenset({'dispatch@run/uncertain','ConfirmNativeBinding@run/uncertain'}))
        assert Dispatcher(store).launch_once(host,run,lambda _: None)['status']=='uncertain'
        continue
    send('adapter','ConfirmNativeBinding',3,dict(taskId='same',peer='peer',worktree='fixture-tree-'+run,
         provider='codex',thread='fixture-private-thread',attempt=1))
    if run=='right':
        payload=dict(taskId='same',attempt=1,digest='c'*64)
        send('peer','Handback',4,dict(**payload,evidence=['fixture-private-evidence']))
        send('reviewer','Review',5,dict(**payload,checks={'fixture':True}))
        send('lead','AcceptTask',6,payload)
    if run=='git-fixture':
        commit='d'*40
        payload=dict(taskId='same',attempt=1,digest=git_review_digest(commit))
        send('peer','Handback',4,dict(**payload,evidence=['boundary-proof'],gitCommit=commit))
        send('reviewer','Review',5,dict(**payload,checks={'fixture':True}))

actor=Principal('adapter',frozenset({'migration.manage@run/left'}))
before=Binding('left','same','peer','fixture-tree-left','codex','fixture-private-thread','fixture-old',1)
print(Migrations(store).begin(actor,before,target_account='fixture-new',session_epoch=2,
      operation_key='fixture-move')['migrationId'])
`);
  timelineStore = (await routes.get('dreaming.snapshot')({run:'left'},context)).storeInstance;
  const actual = await query('left');
  const empty = {fenced:0,legacyUnattributed:0,logical:0,native:0,pendingUnconfirmed:0,reconciledUnchanged:0,unknown:0};
  assert.deepEqual(actual.migrationOutcomes,{...empty,pendingUnconfirmed:1});
  assert.equal(actual.currentSkillBlock,null);
  const blocked = await query('blocked');
  assert.equal(blocked.currentSkillBlock,'SKILL_HOST_UNCONFIGURED');
  assert.ok(!JSON.stringify(blocked).includes('fixture-private-skill'));
  const reviewed = await query('right');
  assert.deepEqual(reviewed.migrationOutcomes,empty);
  assert.equal(reviewed.candidateEvidence,'ACCEPTANCE_BOUND');
  assert.equal(reviewed.candidateDigest,'c'.repeat(64));
  assert.equal(actual.candidateDigest,null);
  assert.equal(reviewed.candidateGitCommit,null);
  const gitReview = await query('git-fixture');
  assert.equal(gitReview.candidateEvidence,'REVIEW_BOUND');
  assert.equal(gitReview.candidateGitCommit,'d'.repeat(40));
  assert.equal(actual.candidateGitCommit,null);
  assert.ok(!JSON.stringify(reviewed).includes('fixture-private-evidence'));
  runFixture(`
from pathlib import Path
import sys
from dreaming_slp.store import Store
with Store(Path(sys.argv[1])/'dreaming-slp.sqlite').transaction() as db:
    db.execute("UPDATE events SET body=json_set(body,'$.data.digest',?) WHERE stream='run/right' AND event='Review'",
               ('e'*64,))
`);
  const conflict = await query('right');
  assert.equal(conflict.candidateEvidence,'CONFLICT');
  assert.equal(conflict.candidateDigest,null);
  assert.ok(!JSON.stringify(conflict).includes('e'.repeat(64)));
  await assert.rejects(query('foreign'),/SCOPE_DENIED/);
  const call = (method,body)=>routes.get('dreaming.'+method)(body,context);
  for (const [method,body] of [['snapshot',{}],['goalStatus',{generation:1,sequence:4,storeInstance:timelineStore}],['events',{after:0,storeInstance:timelineStore}],
                               ['stop',{}],['stopPeer',{taskId:'same',peer:'peer',attempt:1,generation:1}]]) {
    await assert.rejects(call(method,{...body,run:'foreign'}),/SCOPE_DENIED/);
  }
  assert.equal((await call('snapshot',{run:'left'})).stream,'run/left');
  const goal = async run => call('goalStatus',goalScope(run,await call('snapshot',{run})));
  assert.equal((await goal('left')).run,'left');
  assert.deepEqual((await goal('left')).reconciliation,[]);
  assert.deepEqual((await goal('left')).mcpWrites,{inFlight:0,unresolved:0});
  const waiting = await goal('uncertain');
  assert.equal(waiting.status,'NEEDS_EFFECT_RECONCILIATION');
  assert.deepEqual(waiting.mcpWrites,{inFlight:0,unresolved:1});
  assert.ok(!JSON.stringify(waiting).includes('fixture-private-server'));
  assert.deepEqual(waiting.reconciliation,[{taskId:'same',operation:'launch',attempt:1}]);
  assert.ok(!JSON.stringify(waiting).includes('fixture-tree-uncertain'));
  const beforeStop = await call('snapshot',{run:'blocked'});
  await call('stop',{run:'blocked',generation:beforeStop.generation,sequence:beforeStop.sequence,
    storeInstance:beforeStop.storeInstance});
  assert.equal((await query('blocked')).currentSkillBlock,null);
  assert.deepEqual((await call('events',{run:'left',storeInstance:timelineStore,after:3})),[
    {type:'ConfirmNativeBinding',sequence:4,generation:1},
  ]);
  await assert.rejects(query('left',2),/NOT_FOUND/);
  runFixture(`
from pathlib import Path
import sys
from dreaming_slp.migration import Migrations
from dreaming_slp.providers import Binding
from dreaming_slp.store import Principal, Store
store=Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
actor=Principal('adapter',frozenset({'migration.attest@run/left'}))
observed=Binding('left','same','peer','fixture-tree-left','codex','fixture-private-thread','fixture-new',2)
assert Migrations(store).commit(actor,sys.argv[2],observed,marker_equal=True,
                               native_readback=True)['verdict']=='native_verified'
`,move);
  const checked = await query('left');
  assert.equal(checked.through,actual.through);
  assert.equal(checked.generation,actual.generation);
  assert.deepEqual(checked.migrationOutcomes,{...empty,native:1});
  for(const value of ['fixture-tree','fixture-private-thread','fixture-old','fixture-new',move]) {
    assert.ok(!JSON.stringify(checked).includes(value));
  }
});

test('Bot history opens only a read-only summary of the selected Bot wake', async t=>{
  const data=await mkdtemp(join(tmpdir(),'Dreaming SLP Bot Run summary-'));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const [run,laterRun]=execFileSync(python,['-B','-c',`
from pathlib import Path
import sys
from dreaming_slp.automation import Daily, OwnedTarget
from dreaming_slp.runtime import LocalRuntime
from dreaming_slp.store import Principal
runtime=LocalRuntime(Path(sys.argv[1])/'dreaming-slp.sqlite')
owner=Principal('human',frozenset({'bot.manage@bot/B','bot.manage@bot/C','bot.wake@bot/B',
    'wake@bot/B','manage@trigger/timer','collect@trigger/timer','claim@trigger/timer','dispatch@trigger/timer'}))
runtime.bots.create(owner,'B','private fixture objective',budget=2)
runtime.bots.create(owner,'C','separate fixture objective',budget=1)
foreign=Principal('other',frozenset({'bot.manage@bot/D','bot.wake@bot/D'}))
runtime.bots.create(foreign,'D','other fixture owner',budget=1)
runtime.bots.wake(foreign,'D','other fixture event',epoch=1,now=1,expires=20)
due=runtime.automation.save_schedule(owner,'timer','B',Daily('UTC',8,0),now=1700000000)[0].instant
print(runtime.tick(owner,'timer',now=due)['receipts'][0]['runId'])
subscription_owner=Principal('human',owner.grants|{'manage@trigger/listener-private','subscribe@source/producer-private'})
runtime.automation.save_local_subscription(subscription_owner,'listener-private','B','producer-private','fixture.ready',now=due)
producer=Principal('producer-private',frozenset({'ingress@trigger/listener-private'}))
runtime.automation.receive_local_event(producer,'listener-private','fixture-event-private','fixture.ready',now=due+1,generation=1)
worker=Principal('worker',owner.grants|{'claim@trigger/listener-private','dispatch@trigger/listener-private'})
target=OwnedTarget('human','B','local_event',1)
print(runtime.drain_local_events(worker,'listener-private',target,now=due+1)[0]['runId'])
`,data],{encoding:'utf8',timeout:10000}).trim().split(/\r?\n/);
  const boot=()=>{
    const routes=new Map();
    const context={panel:{surface:'panel',contributionId:'slp-control'}};
    register({panels:{handle:(key,callback)=>routes.set(key,callback)},storage:{
      get:key=>key==='portable.bots.v1' ? ['B','C','D'] : undefined,
      set:()=>assert.fail('summary may not alter panel storage'),
    }},{python,data,source:process.cwd()});
    return (key,input)=>routes.get('dreaming.'+key)(input,context);
  };
  const call=boot();
  const history=await call('botHistory',{bot:'B'});
  assert.notEqual(laterRun,run);
  assert.deepEqual(history.runs.map(row=>row.run),[run,laterRun]);
  assert.deepEqual(history.runs.map(row=>row.wakeOrigin),['schedule','local_event']);
  for(const privateValue of ['listener-private','producer-private','fixture-event-private'])
    assert.ok(!JSON.stringify(history).includes(privateValue));
  const {storeInstance}=history;
  // A stale panel index knows D, but this data store gives D a different owner.
  await assert.rejects(call('botHistory',{bot:'D'}),/SCOPE_DENIED/);
  await assert.rejects(boot()('botHistory',{bot:'D',before:run,storeInstance}),/SCOPE_DENIED/);
  assert.deepEqual((await call('botHistory',{bot:'C'})).runs,[]);
  const expected={botId:'B',run,wakeEpoch:1,phase:'OPEN',sequence:1,taskCount:0,
    acceptedTaskCount:0,evidenceRecorded:false};
  assert.deepEqual(await call('botRunOverview',{bot:'B',run,storeInstance}),expected);
  assert.deepEqual(await boot()('botRunOverview',{bot:'B',run,storeInstance}),expected);
  assert.deepEqual(await boot()('botRunOverview',{bot:'B',run:laterRun,storeInstance}),{...expected,run:laterRun});
  await assert.rejects(call('botRunOverview',{bot:'C',run,storeInstance}),/SCOPE_DENIED/);
  await assert.rejects(call('botRunOverview',{bot:'D',run,storeInstance}),/SCOPE_DENIED/);
  await assert.rejects(call('botRunOverview',{bot:'B',run,storeInstance,includeEvidence:true}),/SCOPE_DENIED/);
  await assert.rejects(call('snapshot',{run}),/SCOPE_DENIED/);
  await assert.rejects(call('stop',{run}),/SCOPE_DENIED/);
  assert.deepEqual(await call('botRunOverview',{bot:'B',run,storeInstance}),expected);
  execFileSync(python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.store import Store, Principal
Store(Path(sys.argv[1])/'dreaming-slp.sqlite').rotate_restored_instance(
    Principal('restore-fixture',frozenset({'checkpoint.restore@system'})))
`,data],{timeout:10000});
  await assert.rejects(call('botRunOverview',{bot:'B',run,storeInstance}),/STORE_INSTANCE_CHANGED/);
  const fresh=await call('botHistory',{bot:'B'});
  assert.notEqual(fresh.storeInstance,storeInstance);
  assert.deepEqual(await call('botRunOverview',{bot:'B',run,storeInstance:fresh.storeInstance}),expected);
});

test('account policy panel reports cached precedence and reasons without private identities or reservations', async t=>{
  const data=await realpath(await mkdtemp(join(tmpdir(),'Dreaming SLP quota policy-')));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const path=join(data,'Chính sách riêng.json');
  const choices=['blocked','out','primary','alternate'].map((alias,index)=>({alias,accountId:'provider-'+alias,
    models:['fixture-model'],priority:index,authenticated:alias!=='out',excluded:alias==='blocked'}));
  await writeFile(path,JSON.stringify(choices));
  execFileSync(python,['-B','-c',`
import json,sys,time
from pathlib import Path
from dreaming_slp.cockpit import QuotaCache,parse_quota
from dreaming_slp.providers import Binding,Leases
from dreaming_slp.store import Principal,Store
from dreaming_slp.kernel import Kernel
store=Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
cache=QuotaCache(store)
now=int(time.time())
actor=Principal('fixture',frozenset({'quota.write@quota/human','CreateRun@run/R','account.lease@run/R'}))
for alias,percent in [('blocked',99),('primary',0),('alternate',75)]:
    account='provider-'+alias
    raw=json.dumps({'platform':'codex','accountId':account,'quota':{'status':'available','updatedAt':now-5,
      'data':{'hourly':{'remainingPercent':percent},'weekly':{'remainingPercent':90}}}}).encode()
    cache.record(actor,'human',parse_quota(raw,alias=alias,expected_account_id=account),now=now,started_ns=1)
Kernel(store).command(actor,'R','CreateRun',{'version':0,'generation':1,'key':'create',
    'payload':{'lead':'L','supervisor':'S','objective':'fixture hold'}})
leases=Leases(store)
if sys.argv[2]=='hold':
    leases.acquire(actor,Binding('R','T','P','W','codex','fixture-thread','alternate',1),now=now,expires=now+100)
`,data,'hold'],{timeout:10000});
  const ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  const worker=(policy)=>{
    const routes=new Map();
    register({panels:{handle:(key,fn)=>routes.set(key,fn)}},
      {python,source:process.cwd(),data,quotaPolicyFile:policy});
    return input=>routes.get('dreaming.quotaPolicyPreview')(input,ctx);
  };
  const input={model:'fixture-model'};
  assert.deepEqual(await worker(undefined)(input),{status:'POLICY_UNCONFIGURED'});
  assert.deepEqual(await worker(join(data,'absent.json'))(input),{status:'QUOTA_POLICY_UNAVAILABLE'});
  const call=worker(path);
  await assert.rejects(call({...input,policyFile:path}),/VALIDATION/);
  await assert.rejects(call({...input,account:'alternate'}),/VALIDATION/);
  await assert.rejects(call({model:'--policy-file'}),/VALIDATION/);
  const packet=await call(input);
  assert.equal(packet.state,'WAITING_FOR_ACCOUNT');
  assert.equal(packet.migration,'NOT_RUN');
  assert.equal(packet.nativeAuth,'NOT_TESTED');
  assert.ok(Number.isSafeInteger(packet.evaluatedAt));
  assert.deepEqual(packet.reasons.map(({alias,reason})=>({alias,reason})),[
    {alias:'blocked',reason:'EXCLUDED'},{alias:'out',reason:'AUTH_REQUIRED'},
    {alias:'primary',reason:'DEPLETED'},{alias:'alternate',reason:'LEASE_UNAVAILABLE'},
  ]);
  assert.equal(JSON.stringify(packet).includes('provider-'),false);
  execFileSync(python,['-B','-c',`
import sqlite3,sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1])/'dreaming-slp.sqlite') as db:
    assert db.execute('SELECT COUNT(*) FROM provider_leases').fetchone()[0]==1
    db.execute('DELETE FROM provider_leases')
`,data],{timeout:10000});
  const available=await call(input);
  assert.equal(available.selectedAlias,'alternate');
  assert.equal(available.state,'SELECTED');
  const explained = available.reasons.find(row=>row.alias==='alternate');
  assert.equal(explained.observedAt,packet.reasons.find(row=>row.alias==='alternate').observedAt);
  assert.equal(explained.cachedThrough,explained.observedAt+120);
  assert.ok(explained.observedAt < available.evaluatedAt);
  assert.equal(packet.reasons.find(row=>row.alias==='alternate').cachedThrough,null);
  assert.equal(JSON.stringify(available).includes(path),false);
  execFileSync(python,['-B','-c',`
import sqlite3,sys
from pathlib import Path
with sqlite3.connect(Path(sys.argv[1])/'dreaming-slp.sqlite') as db:
    assert db.execute('SELECT COUNT(*) FROM provider_leases').fetchone()[0]==0
`,data],{timeout:10000});
});

test('catalog options are explicit, bounded and path-free, and the panel cannot select a binary', async () => {
  const row = {id:'model-a',model:'model-a',efforts:['low','high'],defaultEffort:'low'};
  assert.equal(validModelOptions([row]),true);
  for (const bad of [[row,row],[{...row,debug:'private'}],[{...row,efforts:['low','low']}],
    [{...row,defaultEffort:'other'}],[{...row,model:'model-a\n'}]]) {
    assert.equal(validModelOptions(bad),false);
  }
  const routes = new Map();
  register({panels:{handle:(key,fn)=>routes.set(key,fn)},storage:{get:()=>undefined,set:()=>{}}},
    {source:process.cwd(),python:process.execPath,codex:process.execPath});
  const call = routes.get('dreaming.codexModelOptions');
  const owner = {panel:{surface:'panel',contributionId:'slp-control'}};
  assert.deepEqual(await call({},owner),{source:'LOCAL_OFFLINE_CATALOG',status:'NOT_CONFIGURED',
    models:[],accountAvailability:'NOT_TESTED',execution:'NOT_TESTED'});
  await assert.rejects(call({codex:process.execPath},owner),/VALIDATION/);
  await assert.rejects(call({}, {panel:{surface:'panel',contributionId:'neighbor'}}),/SCOPE_DENIED/);
});

test('Run role preferences reject untrusted catalog and scope while keeping empty roles readable', async t => {
  const data = await mkdtemp(join(tmpdir(),'Dreaming Roles-'));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const routes = new Map();
  const storage = new Map();
  register({panels:{handle:(key,fn)=>routes.set(key,fn)},storage:{
    get:key=>storage.get(key),set:(key,value)=>storage.set(key,value),
  }},{data,source:process.cwd(),python:process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim()});
  const ctx = {panel:{surface:'panel',contributionId:'slp-control'}};
  const call = (verb,body,scope=ctx)=>routes.get('dreaming.'+verb)(body,scope);
  const run = await call('create',{objective:'Role options fixture'});
  const view = await call('readRoleProfiles',{run});
  assert.deepEqual(view.roles.map(row=>[row.role,row.requested,row.effective]),
    [['lead',null,null],['supervisor',null,null],['peer',null,null]]);
  const input = {run,role:'peer',storeInstance:view.storeInstance,generation:view.generation,revision:0,
    model:'fixture',effort:'low'};
  await assert.rejects(call('saveRoleProfile',{...input,catalog:[{model:'fixture',efforts:['low']}]}),/VALIDATION/);
  await assert.rejects(call('saveRoleProfile',input,{panel:{surface:'panel',contributionId:'other'}}),/SCOPE_DENIED/);
  await assert.rejects(call('saveRoleProfile',input),/MODEL_CATALOG_UNCONFIRMED/);
  assert.deepEqual(await call('readRoleProfiles',{run}),view);
});

test('Bot correction commits a new linked note only with the host-approved correction source', async t => {
  const data = await mkdtemp(join(tmpdir(),'Dreaming Corrections-'));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const routes = new Map();
  const cfg = {data,source:process.cwd(),python:process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim(),
    botMemorySources:JSON.stringify({B:['original','correction']}),botMemoryManage:'B'};
  register({panels:{handle:(key,fn)=>routes.set(key,fn)},storage:{
    get:key=>key==='portable.bots.v1'?['B']:undefined,set:()=>assert.fail('unexpected write'),
  }},cfg);
  execFileSync(cfg.python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.bots import Bots
from dreaming_slp.memory import Memory
from dreaming_slp.store import Principal, Store
s=Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
scope='bot/B'
sources=('original','correction')
owner=Principal('human',frozenset({'bot.manage@'+scope}|
 {f'memory.{v}@{scope}' for v in ('read','write','manage')}|
 {f'memory.source.{v}@source/{p}' for p in sources for v in ('read','manage')}))
Bots(s).create(owner,'B','Correction fixture')
mem=Memory(s)
for name in sources:
    mem.source(owner,source_id=name,scope=scope,reference='fixture:'+name,digest='a'*64,trust='verified')
mem.ingest(owner,scope=scope,source_id='original',subject='Bằng chứng cũ',kind='semantic',content='báo cáo cũ',
           effective_at=100)
`,data],{timeout:10000});
  const ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  const call=(verb,body)=>routes.get('dreaming.'+verb)(body,ctx);
  const storeInstance=(await call('botHistory',{bot:'B'})).storeInstance;
  const readMemory = (operation,input) => call(operation,{storeInstance,...input});
  const current=await readMemory('botMemorySearch',{bot:'B',query:'báo cáo'});
  const spec={bot:'B',recordId:current.items[0].record_id};
  assert.equal((await readMemory('botMemoryOpen',spec)).correction_confirmation,undefined);
  cfg.botMemoryCorrectionSource='correction';
  const opened=await readMemory('botMemoryOpen',spec);
  assert.ok(opened.correction_confirmation);
  const edit={...spec,confirmation:opened.correction_confirmation,content:'báo cáo đính chính'};
  await assert.rejects(call('botMemoryCorrect',{...edit,sourceId:'original'}),/SCOPE_DENIED/);
  await assert.rejects(call('botMemoryCorrect',{...edit,asOf:100}),/SCOPE_DENIED/);
  const receipt=await call('botMemoryCorrect',edit);
  assert.equal(receipt.status,'CORRECTED');
  assert.equal(receipt.supersedes,spec.recordId);
  await assert.rejects(call('botMemoryCorrect',edit),/MEMORY_CONFIRMATION_CHANGED/);
  const now=await readMemory('botMemorySearch',{bot:'B',query:'báo cáo'});
  assert.deepEqual(now.items.map(item=>[item.record_id,item.source_id]),[[receipt.recordId,'correction']]);
  const old=(await readMemory('botMemorySearch',{bot:'B',query:'báo cáo',asOf:100})).items[0];
  assert.equal(old.record_id,spec.recordId);
  assert.equal((await readMemory('botMemoryOpen',{...spec,asOf:100})).correction_confirmation,undefined);
});

test('Task skill metadata route uses only the trusted Run registry and exact store snapshot', async t=>{
  const data=await mkdtemp(join(tmpdir(),'Dreaming Skill Pins-'));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const routes=new Map(), storage=new Map();
  const python=process.env.TEST_PYTHON ??
    execFileSync('python',['-c','import sys;print(sys.executable)'],{encoding:'utf8'}).trim();
  const cfg={python,source:process.cwd(),data,skillScopes:'{}'};
  register({panels:{handle:(key,fn)=>routes.set(key,fn)},storage:{
    get:key=>storage.get(key),set:(key,value)=>storage.set(key,value),
  }},cfg);
  const ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  const call=(op,input)=>routes.get('dreaming.'+op)(input,ctx);
  const run=await call('create',{objective:'Task skill scope fixture'});
  execFileSync(python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.store import Store,Principal
from dreaming_slp.kernel import Kernel
store=Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
run=sys.argv[2]
owner=Principal('human',frozenset({'read@run/'+run}))
lead=store.snapshot(owner,'run/'+run)['state']['lead']
Kernel(store).command(Principal(lead,frozenset({'AddTask@run/'+run})),run,'AddTask',{
 'key':'test','version':1,'generation':1,'payload':{'taskId':'fixture','criteria':['safe'],
 'contract':{'goal':'local','scope':'fixture','output':'receipt'},'requiredSkills':['notes']}})
`,data,run],{timeout:10000});
  const snapshot=await call('snapshot',{run});
  const args={run,taskId:'fixture',attempt:0,generation:snapshot.generation,sequence:snapshot.sequence,
    storeInstance:snapshot.storeInstance};
  await assert.rejects(call('taskSkillPins',args),/SKILL_HOST_UNCONFIGURED/);
  cfg.skillScopes=JSON.stringify({[run]:'notes-scope'});
  await assert.rejects(call('taskSkillPins',{...args,scope:'other-project'}),/VALIDATION/);
  const report=await call('taskSkillPins',args);
  assert.deepEqual(report.skills,[{skillId:'notes',state:'REGISTRY_UNAVAILABLE',version:null,digest:null,
    runtime:null,packageIntegrity:'NOT_CHECKED',nativeLoad:'NOT_TESTED'}]);
  await assert.rejects(call('taskSkillPins',{...args,attempt:1}),/SKILL_TARGET_CHANGED/);
  await assert.rejects(call('taskSkillPins',{...args,storeInstance:'0'.repeat(32)}),/STORE_INSTANCE_CHANGED/);
  const installed=execFileSync(python,['-B','-c',`
from pathlib import Path
import sys
from dreaming_slp.store import Store,Principal
from dreaming_slp.skills import SkillRegistry,package_digest
store=Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
run=sys.argv[2]
scope='notes-scope'
def actor(name,*ops):
    return Principal(name,frozenset({v+'@skills/'+scope for v in ops}|{'skill.use@run/'+run}))
registry=SkillRegistry(store)
manifest={'id':'notes','version':'1.0.0','source':'fixture:local','entry':'SKILL.md','resources':['SKILL.md'],
          'runtimes':['codex'],'dependencies':{},'requires':[],'trust':'reviewed-source','license':'MIT'}
files={'SKILL.md':b'fixture document, not a command'}
digest=registry.register(actor('author','skill.register'),scope,manifest,files,
                         expected_digest=package_digest(manifest,files))
proposal=registry.propose(actor('author','skill.propose'),scope,'notes',digest,suite_digest='a'*64,objective='fixture')
registry.review(actor('reviewer','skill.review'),scope,proposal,suite_digest='a'*64,
                candidate_digest=digest,baseline_digest=None,result_digest='b'*64,passed=True)
registry.promote(actor('operator','skill.promote'),scope,proposal)
registry.pin(actor('host','skill.pin'),scope,run,'notes',runtime='codex')
print(digest)
`,data,run],{timeout:10000,encoding:'utf8'}).trim();
  const exact={...args,verifySkill:'notes',verifyDigest:installed};
  await assert.rejects(call('taskSkillPins',{...exact,verifyDigest:'0'.repeat(64)}),/SKILL_TARGET_CHANGED/);
  const tested=await call('taskSkillPins',exact);
  assert.equal(tested.skills[0].packageIntegrity,'VERIFIED');
  assert.equal(tested.skills[0].declaredRuntime,'SUPPORTED');
  assert.equal(tested.skills[0].nativeLoad,'NOT_TESTED');
  assert.ok(!JSON.stringify(tested).includes('fixture document'));

});

test('trusted Peer observer uses owner-selected scope and discards replies after store replacement', async t => {
  const data = await mkdtemp(join(tmpdir(),'SLP Peer observer-'));
  t.after(()=>rm(data,{recursive:true,force:true}));
  const python=process.env.TEST_PYTHON ?? execFileSync('python',['-c','import sys;print(sys.executable)'],
    {encoding:'utf8'}).trim();
  const fixture = source => execFileSync(python,['-B','-c',source,data],{encoding:'utf8',timeout:15000}).trim();
  const storeInstance=fixture(`
import sys
from pathlib import Path
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal,Store
store=Store(Path(sys.argv[1])/'dreaming-slp.sqlite')
for run,owner in (('owned','human'),('foreign','other')):
    for version, actor, action, payload in (
        (0,owner,'CreateRun',dict(objective='test',lead='lead',supervisor='sup')),
        (1,'lead','AddTask',dict(taskId='T',criteria=['test'],contract=dict(goal='x',scope='x',output='x'))),
        (2,'lead','Assign',dict(taskId='T',peer='peer',reviewer='review',worktree='box-'+run)),
        (3,'worker','ConfirmNativeBinding',dict(taskId='T',peer='peer',worktree='box-'+run,provider='fixture',
                                              thread='fixture-thread-'+run,attempt=1)),
    ):
        Kernel(store).command(Principal(actor,frozenset({action+'@run/'+run})),run,action,
             dict(version=version,generation=1,key=str(version),payload=payload))
with store.read_snapshot() as db:
    print(store.instance(db))
`);
  const open=options=>{
    const routes=new Map();
    register({panels:{handle:(key,fn)=>routes.set(key,fn)},
      storage:{get:key=>key==='portable.runs.v1'?['owned','foreign']:null}},
      {python,data,source:process.cwd()},options);
    return (body,ctx={panel:{surface:'panel',contributionId:'slp-control'}})=>
      routes.get('dreaming.peerActivity')(body,ctx);
  };
  const scope={run:'owned',taskId:'T',peer:'peer',attempt:1,generation:1,sequence:4,storeInstance};
  const runtime={status:'running',activeTurn:'reported_active',source:'TRUSTED_HOST_OBSERVATION',stopProof:'NOT_TESTED'};
  const unknown={status:'UNAVAILABLE',stopProof:'NOT_TESTED'};
  const calls=[];
  let mode='running';
  const observe=async (input,{signal})=>{
    assert.deepEqual(input,scope);
    assert.equal(Object.isFrozen(input),true);
    assert.equal(signal.aborted,false);
    calls.push(mode);
    if(mode==='rotate'){
      fixture(`
import sys
from pathlib import Path
from dreaming_slp.store import Principal,Store
Store(Path(sys.argv[1])/'dreaming-slp.sqlite').rotate_restored_instance(
    Principal('restore',frozenset({'checkpoint.restore@system'})))
`);
    }
    return {...input,nativeActivity:mode==='private' ? {...runtime,thread:'private-thread'} : runtime};
  };
  assert.deepEqual((await open()(scope)).nativeActivity,unknown);
  const request=open({readPeerObservation:observe});
  await assert.rejects(request({...scope,run:'foreign'}),/SCOPE_DENIED/);
  await assert.rejects(request({...scope,sequence:3}),/STALE_ACTIVITY_TARGET/);
  await assert.rejects(request({...scope,observer:'override'}),/SCOPE_DENIED/);
  assert.equal(calls.length,0);
  assert.deepEqual((await request(scope)).nativeActivity,runtime);
  mode='private';
  assert.deepEqual((await request(scope)).nativeActivity,unknown);
  mode='rotate';
  await assert.rejects(request(scope),/STORE_INSTANCE_CHANGED/);
  assert.deepEqual(calls,['running','private','rotate']);
});
