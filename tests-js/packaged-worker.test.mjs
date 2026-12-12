import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { link, mkdir, mkdtemp, readdir, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { test } from 'node:test';

test('staged worker and bridge round-trip on a fresh Unicode package and reopen its Run', async t => {
  const root = await mkdtemp(join(tmpdir(),'Dreaming SLP installed bytes-'));
  t.after(()=>rm(root,{recursive:true,force:true,maxRetries:4}));
  const packagePath=join(root,'Gói thử có dấu');
  const storagePath=join(root,'Dữ liệu riêng');
  await mkdir(storagePath);
  const python=process.env.TEST_PYTHON ?? execFileSync('python',
    ['-X','utf8','-c','import sys; print(sys.executable)'],{encoding:'utf8'}).trim();
  const stageScript=fileURLToPath(new URL('../scripts/stage_orca.py',import.meta.url));
  const stage=JSON.parse(execFileSync(python,['-X','utf8',stageScript,'--dest',packagePath,'--data',
    storagePath,'--python',python],{cwd:root,encoding:'utf8',timeout:15000}));
  assert.equal(stage.mode,'staged_not_installed');
  // Load the entry from the actual package, not the source checkout. The
  // Python subprocess has cwd at the copied runtime and no PYTHONPATH.
  const {register}=await import(pathToFileURL(join(stage.plugin,'worker','main.mjs')).href);
  const config={python:stage.environment.DREAMING_SLP_PYTHON,
    source:stage.environment.DREAMING_SLP_SOURCE,data:stage.environment.DREAMING_SLP_DATA};
  assert.equal(config.source,join(resolve(stage.plugin),'runtime'));
  const ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  const storage=new Map();
  const boot=()=>{
    const routes=new Map();
    register({panels:{handle:(key,fn)=>routes.set(key,fn)},
      storage:{get:key=>storage.get(key),set:(key,value)=>storage.set(key,value)}},config);
    return (name,request)=>routes.get('dreaming.'+name)(request,ctx);
  };
  const call=boot();
  assert.equal((await call('health',{})).backend,'protocol-ready');
  assert.deepEqual(await readdir(config.data),[]);
  const objective='Kiểm thử gói độc lập';
  const run=await call('create',{objective});
  await call('ackCreate',{run});
  const reopened=boot();
  assert.deepEqual(await reopened('runs',{}),[run]);
  assert.equal((await reopened('snapshot',{run})).state.objective,objective);
  const requestId=await reopened('requestTaskId',{});
  const path=String.raw`D:\Dự án thử\tệp.md`;
  const submission={run,requestId,goal:'Thử gói đóng',scope:'fixture',output:'receipt',criteria:['check'],paths:[path]};
  assert.equal((await reopened('requestTask',submission)).requestId,requestId);
  const recovered=boot();
  assert.equal(await recovered('pendingTaskRequest',{run}),null);
  assert.deepEqual((await recovered('snapshot',{run})).state.taskRequests[requestId].paths,[path]);
  const roleRead=(operation,subject,body)=>JSON.parse(execFileSync(python,[
    '-B','-E','-s','-X','utf8','-m','dreaming_slp.bridge','--data',config.data,
    '--subject',subject,'--grant',operation+'@run/'+run,
  ],{cwd:config.source,encoding:'utf8',timeout:10000,
    input:JSON.stringify({schemaVersion:1,stream:'run/'+run,operation,body})+'\n'}));
  const inbox=roleRead('LeadRequests','lead-'+run,{requestId});
  assert.deepEqual(inbox.result.request.paths,[path]);
  assert.equal(inbox.result.request.status,'PENDING_LEAD');
  const supervision=roleRead('SupervisorOverview','supervisor-'+run,{});
  assert.equal(supervision.result.sequence,inbox.result.sequence);
  assert.deepEqual(supervision.result.tasks,[]);
  assert.equal(supervision.result.providerTranscript,'NOT_CONNECTED');
  assert.equal(roleRead('LeadRequests','supervisor-'+run,{requestId}).error,'SCOPE_DENIED');
  assert.deepEqual(await readdir(config.data),['dreaming-slp.sqlite']);
  await assert.rejects(reopened('snapshot',{run:'not-this-run'}),/SCOPE_DENIED/);
});

test('native activation uses only the configured Python and the active profile, with packaged source', async t => {
  const root = await mkdtemp(join(tmpdir(),'Dreaming SLP profile fixture-'));
  const keys = ['ORCA_USER_DATA_PATH','DREAMING_SLP_PYTHON','DREAMING_SLP_SOURCE','DREAMING_SLP_DATA'];
  const previous=Object.fromEntries(keys.map(key=>[key,process.env[key]]));
  t.after(async()=>{
    for (const key of keys) {
      if (previous[key] === undefined) delete process.env[key];
      else process.env[key]=previous[key];
    }
    await rm(root,{recursive:true,force:true,maxRetries:4});
  });
  const plugin=join(root,'Gói thử');
  const fixture=join(root,'fixture');
  const profile=join(root,'profile');
  const neighbor=join(root,'neighbor');
  await Promise.all([fixture,profile,neighbor].map(p=>mkdir(p)));
  const python=process.env.TEST_PYTHON ?? execFileSync('python',
    ['-X','utf8','-c','import sys; print(sys.executable)'],{encoding:'utf8'}).trim();
  const stageScript=fileURLToPath(new URL('../scripts/stage_orca.py',import.meta.url));
  const stage=JSON.parse(execFileSync(python,['-X','utf8',stageScript,'--dest',plugin,'--data',
    fixture,'--python',python],{cwd:root,encoding:'utf8',timeout:15000}));
  const {default:activate,deactivate}=await import(pathToFileURL(join(stage.plugin,'worker','main.mjs')).href);
  const ctx={panel:{surface:'panel',contributionId:'slp-control'}};
  const routes=new Map(), readKeys=[], storage=new Map();
  let configuredPython='';
  let configuredRepo='';
  let codexProbeExecutable='', codexProbeVersion='', codexProbeSha256='';
  let botMemoryManage='', botMemoryCorrectionSource='';
  const host={
    panels:{handle:(name,handler)=>{routes.set(name,handler); return {dispose:()=>routes.delete(name)};}},
    settings:{get:key=>{readKeys.push(key); return ({runtimePython:configuredPython,runboxRepository:configuredRepo,
      codexProbeExecutable,codexProbeVersion,codexProbeSha256,botMemoryManage,botMemoryCorrectionSource})[key];}},
    storage:{get:key=>storage.get(key),set:(key,value)=>storage.set(key,value)},
  };
  const call=(name,input={})=>routes.get('dreaming.'+name)(input,ctx);
  process.env.ORCA_USER_DATA_PATH=profile;
  process.env.DREAMING_SLP_PYTHON=python;
  process.env.DREAMING_SLP_SOURCE=neighbor;
  process.env.DREAMING_SLP_DATA=neighbor;
  await activate(host);
  assert.equal((await call('health')).backend,'unconfigured');
  assert.deepEqual(await readdir(profile),[]);
  deactivate();
  configuredPython=python;
  await activate(host);
  assert.equal((await call('health')).backend,'protocol-ready');
  const data=join(profile,'dreaming-slp-runtime-v1');
  assert.deepEqual(await readdir(data),[]);
  const run=await call('create',{objective:'Profile-bound fixture'});
  assert.ok(run);
  const snapshot = await call('snapshot',{run});
  const context = {run,sequence:snapshot.sequence,generation:snapshot.generation,storeInstance:snapshot.storeInstance};
  assert.deepEqual(await call('browserControlOverview',context),{...context,
    source:'RECORDED_CONTROL_ONLY',state:'NOT_CONFIGURED',assignedActor:0,ownerTakeover:0,nativeProcess:'NOT_TESTED',pluginRegistry:null});
  await assert.rejects(call('browserControlOverview',{...context,run:'neighbor'}),/SCOPE_DENIED/);
  await assert.rejects(call('browserControlOverview',{...context,sequence:context.sequence+1}),/STALE_BROWSER_STATUS/);

  execFileSync(python,['-B','-c',`
import sys
from pathlib import Path
from dreaming_slp.plugins import Plugins
from dreaming_slp.store import Principal, Store
registry = Plugins(Store(Path(sys.argv[1])))
admin = Principal("fixture", frozenset({"plugin.manage@plugin/slp-browser"}))
registry.prepare(admin, {"id":"slp-browser","api":1,"version":"1.0.0","schema":1,
                        "owns":["browser"],"depends":["slp-runbox"],"grants":[],"commands":[]}, "a"*64)
`,join(data,'dreaming-slp.sqlite')],{cwd:join(stage.plugin,'runtime'),timeout:10000});
  const browser = await call('browserControlOverview',context);
  assert.deepEqual(browser.pluginRegistry,{epoch:0,active:null,backend:'NOT_PROBED',
    candidate:{registry:'DEPENDENCIES_UNAVAILABLE',blockedDependencies:['slp-runbox']}});
  assert.equal(browser.nativeProcess,'NOT_TESTED');
  await assert.rejects(call('browserControlOverview',{...context,plugin:'other'}),/SCOPE_DENIED/);
  assert.deepEqual(await readdir(data),['dreaming-slp.sqlite']);
  assert.deepEqual(await readdir(neighbor),[]);
  assert.deepEqual(readKeys,['runtimePython','runtimePython','runboxRepository','codexProbeExecutable','codexProbeVersion','codexProbeSha256','botMemoryManage']);
  assert.equal((await call('codexModelOptions')).status,'NOT_CONFIGURED');
  const {storeInstance}=await call('snapshot',{run});
  const input={run,storeInstance,tier:'worktree'};
  assert.equal((await call('runboxPreflight',input)).status,'NOT_CONFIGURED');
  const quotaInput={model:'fixture-model'};
  assert.equal((await call('quotaPolicyPreview',quotaInput)).status,'POLICY_UNCONFIGURED');
  deactivate();

  const skillPolicy=join(data,'run-skill-inspection.json');
  execFileSync(python,['-B','-E','-s','-X','utf8','-c',[
    'from pathlib import Path',
    'from dreaming_slp.kernel import Kernel',
    'from dreaming_slp.store import Store,Principal',
    'from dreaming_slp.skills import SkillRegistry,package_digest',
    'import sys',
    'store=Store(Path(sys.argv[1])/"dreaming-slp.sqlite")',
    'run=sys.argv[2]',
    'scope="fixture-skill-scope"',
    'owner=Principal("human",frozenset({"read@run/"+run}))',
    'lead=store.snapshot(owner,"run/"+run)["state"]["lead"]',
    'Kernel(store).command(Principal(lead,frozenset({"AddTask@run/"+run})),run,"AddTask",{"key":"seed","version":1,"generation":1,"payload":{"taskId":"check","criteria":["safe"],"contract":{"goal":"review","scope":"local","output":"fixture"},"requiredSkills":["notes"]}})',
    'registry=SkillRegistry(store)',
    'def actor(name,op): return Principal(name,frozenset({op+"@skills/"+scope,"skill.use@run/"+run}))',
    'manifest={"id":"notes","version":"1.0.0","source":"fixture:local","entry":"SKILL.md","resources":["SKILL.md"],"runtimes":["codex"],"dependencies":{},"requires":[],"trust":"reviewed-source","license":"MIT"}',
    'files={"SKILL.md":b"private fixture body"}',
    'digest=registry.register(actor("author","skill.register"),scope,manifest,files,expected_digest=package_digest(manifest,files))',
    'proposal=registry.propose(actor("author","skill.propose"),scope,"notes",digest,suite_digest="a"*64,objective="fixture")',
    'registry.review(actor("reviewer","skill.review"),scope,proposal,suite_digest="a"*64,candidate_digest=digest,baseline_digest=None,result_digest="b"*64,passed=True)',
    'registry.promote(actor("operator","skill.promote"),scope,proposal)',
    'registry.pin(actor("host","skill.pin"),scope,run,"notes",runtime="codex")',
  ].join('\n'),data,run],{cwd:join(stage.plugin,'runtime'),timeout:10000});
  await activate(host);
  const skillView=await call('snapshot',{run});
  const skillInput={run,taskId:'check',attempt:0,storeInstance:skillView.storeInstance,
    generation:skillView.generation,sequence:skillView.sequence};
  await assert.rejects(call('taskSkillPins',skillInput),/SKILL_HOST_UNCONFIGURED/);
  await writeFile(skillPolicy,JSON.stringify([[run,'fixture-skill-scope'],[run,'other-scope']]));
  await assert.rejects(call('taskSkillPins',skillInput),/SKILL_HOST_UNCONFIGURED/);
  await writeFile(skillPolicy,JSON.stringify([[run,'fixture-skill-scope']]));
  await assert.rejects(call('taskSkillPins',{...skillInput,scope:'other-scope'}),/VALIDATION/);
  const inspected=await call('taskSkillPins',skillInput);
  assert.equal(inspected.skills.length,1);
  const noteSkill=inspected.skills[0];
  assert.equal(noteSkill.skillId,'notes');
  assert.match(noteSkill.digest,/^[a-f0-9]{64}$/);
  assert.equal(noteSkill.nativeLoad,'NOT_TESTED');
  const verifiedSkill=(await call('taskSkillPins',{...skillInput,verifySkill:'notes',verifyDigest:noteSkill.digest})).skills[0];
  assert.equal(verifiedSkill.packageIntegrity,'VERIFIED');
  assert.equal(verifiedSkill.nativeLoad,'NOT_TESTED');
  assert.ok(!JSON.stringify(verifiedSkill).includes('private fixture body'));
  await rm(skillPolicy);
  await assert.rejects(call('taskSkillPins',skillInput),/SKILL_HOST_UNCONFIGURED/);
  deactivate();

  const policy=join(data,'quota-policy.json');
  const privateAccount='fixture-private-account';
  const policyContent=JSON.stringify([{alias:'fixture',accountId:privateAccount,models:[quotaInput.model],
    priority:0,authenticated:false,excluded:false}]);
  await writeFile(policy,policyContent);
  execFileSync(python,['-B','-E','-s','-X','utf8','-c',[
    'from dreaming_slp.cockpit import QuotaCache',
    'from dreaming_slp.store import Store',
    'from pathlib import Path',
    'import sys',
    'QuotaCache(Store(Path(sys.argv[1])))',
  ].join('\n'),join(data,'dreaming-slp.sqlite')],{cwd:stage.environment.DREAMING_SLP_SOURCE,timeout:10000});
  await activate(host);
  const preview=await call('quotaPolicyPreview',quotaInput);
  assert.equal(preview.status,'PREVIEW');
  assert.equal(preview.reasons[0].reason,'AUTH_REQUIRED');
  assert.equal(preview.nativeAuth,'NOT_TESTED');
  assert.equal(preview.migration,'NOT_RUN');
  assert.equal(preview.selectedAlias,null);
  assert.ok(!JSON.stringify(preview).includes(privateAccount));
  await rm(policy);
  const outside=join(neighbor,'outside-policy.json');
  await writeFile(outside,policyContent);
  await link(outside,policy);
  assert.equal((await call('quotaPolicyPreview',quotaInput)).status,'QUOTA_POLICY_UNAVAILABLE');
  deactivate();
  await activate(host);
  assert.equal((await call('quotaPolicyPreview',quotaInput)).status,'POLICY_UNCONFIGURED');
  deactivate();
  await rm(policy);
  await rm(outside);

  const repos=[join(root,'Repo một'),join(root,'Repo hai')];
  for (const repo of repos) {
    await mkdir(repo);
    execFileSync('git',['-C',repo,'init','-q'],{timeout:10000});
    execFileSync('git',['-C',repo,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid',
      '-c','commit.gpgsign=false','commit','--allow-empty','-qm','test baseline'],{timeout:10000});
    configuredRepo=repo;
    await activate(host);
    const status=await call('runboxPreflight',input);
    assert.equal(status.status,'WORKTREE_LAYOUT_VERIFIED');
    assert.equal(status.processIsolation,false);
    assert.ok(!JSON.stringify(status).includes(repo));
    await assert.rejects(call('runboxPreflight',{...input,repo:neighbor}),/SCOPE_DENIED/);
    assert.equal(execFileSync('git',['-C',repo,'status','--porcelain'],{encoding:'utf8',timeout:10000}),'');
    deactivate();
  }
  const roots=(await readdir(data)).filter(name=>/^runbox-[a-f0-9]{64}$/.test(name));
  assert.equal(roots.length,2);
  for (const name of roots) assert.deepEqual(await readdir(join(data,name)),[]);
  configuredRepo=root; // Would place a Runbox underneath its own repo.
  await activate(host);
  assert.equal((await call('health')).backend,'protocol-ready');
  assert.equal((await call('runboxPreflight',input)).status,'NOT_CONFIGURED');
  assert.equal((await readdir(data)).filter(name=>name.startsWith('runbox-')).length,2);
  deactivate();
  codexProbeExecutable=python;
  codexProbeVersion='0.173.0';
  await activate(host);
  assert.equal((await call('codexModelOptions')).status,'NOT_CONFIGURED');
  deactivate();
  // A correctly named local file is not a runnable diagnostic configuration
  // without the explicit host pin, even when its version setting looks valid.
  codexProbeExecutable=join(root,process.platform==='win32'?'codex.exe':'codex');
  await writeFile(codexProbeExecutable,'diagnostic fixture, not executable');
  for (const badPin of ['', 'bad-pin']) {
    codexProbeSha256=badPin;
    await activate(host);
    assert.equal((await call('codexModelOptions')).status,'NOT_CONFIGURED');
    deactivate();
  }
  if (process.env.TEST_CODEX && process.env.TEST_CODEX_VERSION && process.env.TEST_CODEX_SHA) {
    codexProbeExecutable=process.env.TEST_CODEX;
    codexProbeVersion=process.env.TEST_CODEX_VERSION;
    codexProbeSha256='';
    await activate(host);
    assert.equal((await call('codexModelOptions')).status,'NOT_CONFIGURED');
    deactivate();
    codexProbeSha256=process.env.TEST_CODEX_SHA;
    await activate(host);
    const result=await call('codexModelOptions');
    assert.equal(result.status,'OBSERVED');
    assert.ok(result.models.length);
    assert.equal(result.execution,'NOT_TESTED');
    assert.equal(result.accountAvailability,'NOT_TESTED');
    deactivate();
    codexProbeVersion='0.0.0';
    await activate(host);
    const mismatch=await call('codexModelOptions');
    assert.equal(mismatch.status,'UNCONFIRMED');
    assert.deepEqual(mismatch.models,[]);
    deactivate();
    codexProbeVersion=process.env.TEST_CODEX_VERSION;
    codexProbeSha256='0'.repeat(64);
    await activate(host);
    const blocked=await call('codexModelOptions');
    assert.equal(blocked.status,'UNCONFIRMED');
    assert.deepEqual(blocked.models,[]);
    const diag=await call('providerDiagnostics');
    assert.equal(diag.profiles[0].executablePin,'mismatch');
    assert.equal(diag.profiles[0].capabilities.transport.state,'degraded');
    deactivate();
  }
  const memoryBot='11111111-1111-4111-8111-111111111111';
  const memoryPolicy=join(data,'bot-memory-read-sources.json');
  execFileSync(python,['-B','-E','-s','-X','utf8','-c',[
    'from pathlib import Path',
    'from dreaming_slp.bots import Bots',
    'from dreaming_slp.memory import Memory',
    'from dreaming_slp.store import Principal, Store',
    'import sys',
    'store=Store(Path(sys.argv[1])/"dreaming-slp.sqlite")',
    'bot=sys.argv[2]; scope="bot/"+bot',
    'actor=Principal("human",frozenset({"bot.manage@"+scope, "memory.manage@"+scope, "memory.write@"+scope, "memory.read@"+scope} | {"memory.source."+verb+"@source/"+source for verb in ("read", "manage") for source in ("chosen", "other")}))',
    'Bots(store).create(actor,bot,"Disposable memory fixture")',
    'memory=Memory(store)',
    'for source in ("chosen","other"):',
    '    memory.source(actor,source_id=source,scope=scope,reference="fixture",digest="e"*64,trust="verified")',
    '    memory.ingest(actor,scope=scope,kind="semantic",subject="nhật ký",source_id=source,content="nhật ký "+source)',
  ].join('\n'),data,memoryBot],{cwd:join(stage.plugin,'runtime'),timeout:10000});
  storage.set('portable.bots.v1',[memoryBot]);
  await activate(host);
  const memoryScope={bot:memoryBot,storeInstance:(await call('botHistory',{bot:memoryBot})).storeInstance};
  const query={...memoryScope,query:'nhật ký'};
  await assert.rejects(call('botMemorySearch',query),/MEMORY_HOST_UNCONFIGURED/);
  const grant=JSON.stringify([[memoryBot,['chosen']]]);
  const externalMemoryPolicy=join(neighbor,'memory-policy-fixture.json');
  await writeFile(externalMemoryPolicy,grant);
  await link(externalMemoryPolicy,memoryPolicy);
  await assert.rejects(call('botMemorySearch',query),/MEMORY_HOST_UNCONFIGURED/);
  await rm(memoryPolicy);
  await rm(externalMemoryPolicy);
  for (const denied of ['{"B":["chosen"]}', JSON.stringify([[memoryBot,['chosen']],[memoryBot,['other']]]),
                        JSON.stringify([[memoryBot,['*']]]),JSON.stringify([['C',['chosen']]]),'x'.repeat(8193)]) {
    await writeFile(memoryPolicy,denied);
    await assert.rejects(call('botMemorySearch',query),/MEMORY_HOST_UNCONFIGURED/);
  }
  await writeFile(memoryPolicy,grant);
  await assert.rejects(call('botMemorySearch',{...query,sources:['other']}),/SCOPE_DENIED/);
  const notes=await call('botMemorySearch',query);
  assert.deepEqual(notes.items.map(note=>note.snippet),['nhật ký chosen']);
  const target={...memoryScope,recordId:notes.items[0].record_id};
  const opened=await call('botMemoryOpen',target);
  assert.equal(opened.content,'nhật ký chosen');
  assert.equal(opened.delete_confirmation,undefined);
  assert.equal(opened.correction_confirmation,undefined);
  const compared=await call('botMemoryCompare',target);
  assert.equal(compared.alternative_count,0);
  await assert.rejects(call('botMemoryDelete',{bot:memoryBot,recordId:target.recordId,confirmation:'a'.repeat(64)}),/SCOPE_DENIED/);
  // Revocation is checked against the private file again, without a worker restart.
  await rm(memoryPolicy);
  await assert.rejects(call('botMemoryOpen',target),/MEMORY_HOST_UNCONFIGURED/);
  deactivate();
  // The real packaged worker is read-only until the trusted settings opt in.
  await writeFile(memoryPolicy,JSON.stringify([[memoryBot,['chosen','other']]]));
  botMemoryManage='*';
  await activate(host);
  assert.equal((await call('botMemoryOpen',target)).delete_confirmation,undefined);
  deactivate();
  botMemoryManage=memoryBot;
  botMemoryCorrectionSource='unlisted-source';
  await activate(host);
  const managed=await call('botMemoryOpen',target);
  assert.match(managed.delete_confirmation,/^[a-f0-9]{64}$/);
  assert.equal(managed.correction_confirmation,undefined);
  deactivate();
  botMemoryCorrectionSource='other';
  await activate(host);
  assert.match((await call('botMemoryOpen',target)).correction_confirmation,/^[a-f0-9]{64}$/);
  const deletion={bot:memoryBot,recordId:target.recordId,confirmation:managed.delete_confirmation};
  await assert.rejects(call('botMemoryDelete',{...deletion,bot:'another'}),/SCOPE_DENIED/);
  await writeFile(memoryPolicy,JSON.stringify([[memoryBot,['other']]]));
  await assert.rejects(call('botMemoryDelete',deletion),/NOT_FOUND/);
  await writeFile(memoryPolicy,JSON.stringify([[memoryBot,['chosen','other']]]));
  const reopened=await call('botMemoryOpen',target);
  assert.equal(reopened.content,'nhật ký chosen');
  assert.deepEqual(await call('botMemoryDelete',{...deletion,confirmation:reopened.delete_confirmation}),
    {recordId:target.recordId,status:'DELETED'});
  await assert.rejects(call('botMemoryOpen',target),/NOT_FOUND/);
  assert.deepEqual((await call('botMemorySearch',query)).items.map(note=>note.snippet),['nhật ký other']);
  await rm(memoryPolicy);
  deactivate();
  await symlink(neighbor,join(fixture,'dreaming-slp-runtime-v1'),process.platform==='win32'?'junction':'dir');
  process.env.ORCA_USER_DATA_PATH=fixture;
  await activate(host);
  assert.equal((await call('health')).backend,'unconfigured');
  assert.deepEqual(await readdir(neighbor),[]);
  deactivate();
});
