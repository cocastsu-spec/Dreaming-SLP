import assert from 'node:assert/strict';
import { test } from 'node:test';
import { PaseoNative, localPaseo, probeLocalPaseo, workspacePathKey } from '../orca/worker/paseo-native.mjs';

function fixture() {
  const binding = {run:'R',task:'T',peer:'E',generation:1,cwd:process.cwd(),workspaceId:'W',serverId:'H',providerModel:'codex/model',approvalMode:'approved'};
  const sent = [];
  const created = [];
  const snapshot={id:'P',workspaceId:'W',cwd:binding.cwd,provider:'codex',currentModeId:'approved',status:'idle',activeTurn:null,
    persistence:{provider:'codex',sessionId:'native-thread',nativeHandle:'native-thread'},
    runtimeInfo:{provider:'codex',sessionId:'native-thread'}};
  const handle = {id:'P',workspaceId:'W',cwd:binding.cwd,address:{serverId:'H',agentId:'P'},
    current:()=>snapshot, refresh:async()=>({agent:snapshot}),
    async send(prompt){sent.push(prompt);}};
  const workspace = {id:'W',directory:binding.cwd,refresh:async()=>({id:workspace.id,workspaceDirectory:workspace.directory}),
    agents:{async create(config){created.push(config);return handle;}}};
  let current = true;
  let daemon = 'H';
  const api = new PaseoNative({workspaces:{ref:()=>workspace},agents:{ref:()=>handle},
    providers:{waitForReady:async()=>({entries:[{provider:'codex',enabled:true,status:'ready',models:[{id:'model'}]}]})},
    getConnectionState:()=>({status:'connected'}),getServerId:()=>daemon},
    {authorize:async()=>current,allowedModes:new Map([['codex/model',new Set(['approved'])]])});
  return {api,binding,handle,snapshot,workspace,sent,created,revoke:()=>{current=false;},rebind:()=>{daemon='other';}};
}

test('create uses one existing workspace and sends prompt only after native identity readback', async () => {
  const f = fixture();
  const result = await f.api.create(f.binding,{providerModel:'codex/model',approvalMode:'approved',operationId:'op'});
  assert.equal(result.nativeThread,'native-thread');
  assert.equal(f.created[0].idempotencyKey,'op');
  assert.equal('prompt' in f.created[0],false);
  assert.deepEqual(await f.api.send({...f.binding,...result},'Benign local test'),
                   {status:'accepted_by_daemon',nativeThreadVerified:false});
  assert.deepEqual(f.sent,['Benign local test']);
});
test('mismatch and revoked generation cannot send or fall back to a new workspace', async () => {
  const f=fixture();
  const pin={...f.binding,agentId:'P',nativeThread:'native-thread'};
  f.snapshot.persistence={provider:'codex',sessionId:'new-thread',nativeHandle:'new-thread'};
  await assert.rejects(f.api.send(pin,'Stop if context differs'),/NATIVE_THREAD_MISMATCH/);
  f.workspace.directory=process.cwd()+'/different';
  await assert.rejects(f.api.create(f.binding,{providerModel:'codex/model',approvalMode:'approved',operationId:'op'}),/WORKSPACE_MISMATCH/);
  f.revoke();
  await assert.rejects(f.api.send(pin,'No permission'),/SCOPE_DENIED/);
  assert.deepEqual([f.sent.length,f.created.length],[0,0]);
});


test('local client setup rejects public or credential-bearing endpoints before opening the vault', async () => {
  let attempts=0;
  const config={authenticate:async()=>{attempts++;return undefined;},authorize:async()=>true,allowedModes:new Map(),
    loadClient:async()=>()=>({workspaces:{},agents:{},async connect(){},async close(){}})};
  for (const endpoint of ['ws://example.invalid/ws','ws://user:secret@127.0.0.1/ws','ws://127.0.0.1/ws?token=x']) {
    await assert.rejects(localPaseo({...config,endpoint}),/LOCAL_ENDPOINT_REQUIRED/);
  }
  assert.equal(attempts,0);
  const bound=await localPaseo({...config,endpoint:'ws://127.0.0.1:6767/ws'});
  assert.equal(attempts,1);
  await bound.close();
});

test('read-only preflight reports daemon transport separately and closes its client', async () => {
  let closed=0;
  const result=await probeLocalPaseo({endpoint:'ws://127.0.0.1:6767/ws',
    loadClient:async()=>()=>({workspaces:{},agents:{},async connect(){},async close(){closed++;},
      getConnectionState:()=>({status:'connected'})})});
  assert.deepEqual(result,{transport:'daemon_connected',providerAuth:'not_tested',nativeTurn:'not_tested'});
  assert.equal(closed,1);
});

test('preflight bounds failures and never reads dependencies for a non-local URL', async () => {
  let loads=0;
  const loadClient=async()=>{loads++;throw new Error('sensitive path');};
  assert.equal((await probeLocalPaseo({endpoint:'ws://example.invalid/ws',loadClient})).transport,'invalid_endpoint');
  assert.equal(loads,0);
  assert.deepEqual(await probeLocalPaseo({endpoint:'ws://127.0.0.1:6767/ws',loadClient}),
    {transport:'sdk_unavailable',providerAuth:'not_tested',nativeTurn:'not_tested'});
});

test('wrong daemon is denied before SDK calls that could touch an unrelated workspace', async () => {
  const f=fixture();
  let lookups=0;
  f.api.client.workspaces.ref=()=>{lookups++;};
  f.rebind();
  await assert.rejects(f.api.inspectWorkspace(f.binding),/DAEMON_MISMATCH/);
  await assert.rejects(f.api.create(f.binding,{providerModel:'codex/model',approvalMode:'approved',operationId:'op'}),
    /DAEMON_MISMATCH/);
  assert.equal(lookups,0);
  assert.equal(f.created.length,0);
});

test('workspace inspection proves only authorized exact workspace and plain transport state', async () => {
  const f=fixture();
  assert.deepEqual(await f.api.inspectWorkspace(f.binding),
    {workspace:'verified',providerAuth:'not_tested',nativeTurn:'not_tested'});
  f.workspace.directory=process.cwd()+'/foreign';
  await assert.rejects(f.api.inspectWorkspace(f.binding),/WORKSPACE_MISMATCH/);
  assert.equal(f.created.length,0);
});

test('host change while workspace refresh is pending never creates an agent', async () => {
  const f=fixture();
  f.workspace.refresh=async()=>{f.rebind();return {id:f.workspace.id,workspaceDirectory:f.workspace.directory};};
  await assert.rejects(f.api.create(f.binding,{providerModel:'codex/model',approvalMode:'approved',operationId:'op'}),
    /DAEMON_MISMATCH/);
  assert.equal(f.created.length,0);
});

test('provider discovery scopes the daemon read to its exact workspace and returns only observations', async () => {
  const f=fixture();
  f.api.client.providers={waitForReady:async opts=>{
    assert.deepEqual(opts,{cwd:f.binding.cwd,timeoutMs:5000});
    return {entries:[{provider:'codex',enabled:true,status:'ready',models:[{id:'namespace/model'}],error:'private'}]};
  }};
  assert.deepEqual(await f.api.inspectProvider(f.binding,'codex/namespace/model'),
    {discovery:'ready',modelListed:true,providerAuth:'not_tested',nativeTurn:'not_tested'});
  assert.equal((await f.api.inspectProvider(f.binding,'codex/other')).modelListed,false);
  assert.equal((await f.api.inspectProvider(f.binding,'claude/other')).discovery,'unknown');
  assert.equal(f.created.length,0);
});

test('discovery never returns raw diagnostics or a stale host result', async () => {
  const f=fixture();
  f.api.client.providers={waitForReady:async()=>{throw new Error('private message');}};
  await assert.rejects(f.api.inspectProvider(f.binding,'codex/model'),/PASEO_PROVIDER_DISCOVERY_UNAVAILABLE/);
  f.api.client.providers.waitForReady=async()=>{f.rebind();return {entries:[]};};
  await assert.rejects(f.api.inspectProvider(f.binding,'codex/model'),/PASEO_DAEMON_MISMATCH/);
});

test('Codex readback ignores cached runtime hints and redacts native identifiers', async () => {
  const f=fixture();
  const pin={...f.binding,agentId:'P',nativeThread:'native-thread'};
  const observed=await f.api.inspectCodexThread(pin);
  assert.deepEqual(observed,{nativeThread:'same',threadActivity:'idle',accountTransition:'not_tested',nativeTurn:'not_tested'});
  f.snapshot.persistence={provider:'codex',sessionId:'replacement',nativeHandle:'replacement'};
  assert.equal((await f.api.inspectCodexThread(pin)).nativeThread,'changed');
  f.snapshot.persistence={provider:'codex',sessionId:'native-thread'};
  assert.equal((await f.api.inspectCodexThread(pin)).nativeThread,'unverified');
  await assert.rejects(f.api.send(pin,'Do not send without exact native ID'),/NATIVE_THREAD_MISMATCH/);
  assert.equal(f.sent.length,0);
});

test('a retained native ID cannot send while closed or before an explicit idle readback', async () => {
  const f = fixture();
  const pin={...f.binding,agentId:'P',nativeThread:'native-thread'};
  // Retain the same persistence ID and simulate ambient account/default changes
  // which carry no proof about this exact agent or turn.
  Object.assign(f.snapshot,{status:'closed', account:{authMode:'chatgpt',planType:'plus',reason:null}});
  const closed = await f.api.inspectCodexThread(pin);
  assert.deepEqual(closed,{nativeThread:'same',threadActivity:'closed',
    accountTransition:'not_tested',nativeTurn:'not_tested'});
  await assert.rejects(f.api.send(pin,'Do not reopen'),/PASEO_NATIVE_THREAD_CLOSED/);
  for (const status of ['error','initializing',undefined]) {
    f.snapshot.status=status;
    await assert.rejects(f.api.send(pin,'Wait for exact readiness'),/PASEO_THREAD_READINESS_UNVERIFIED/);
  }
  f.snapshot.status='idle';
  delete f.snapshot.activeTurn;
  await assert.rejects(f.api.send(pin,'No turn readback'),/PASEO_THREAD_READINESS_UNVERIFIED/);
  assert.deepEqual(f.sent,[]);
  assert.deepEqual(f.created,[]);
  f.snapshot.activeTurn=null;
  assert.deepEqual(await f.api.send(pin,'Synthetic controlled send'),
    {status:'accepted_by_daemon',nativeThreadVerified:false});
  assert.deepEqual(f.sent,['Synthetic controlled send']);
});

test('fresh snapshot with wrong provider or workspace cannot stand in for Codex', async () => {
  const f=fixture();
  const pin={...f.binding,agentId:'P',nativeThread:'native-thread'};
  f.snapshot.provider='claude';
  await assert.rejects(f.api.inspectCodexThread(pin),/PROVIDER_MISMATCH/);
  f.snapshot.provider='codex';
  f.snapshot.workspaceId='foreign';
  await assert.rejects(f.api.inspectCodexThread(pin),/BINDING_MISMATCH/);
});

test('a changed or missing provider mode never permits sending a prompt', async () => {
  const f=fixture();
  const pin={...f.binding,agentId:'P',nativeThread:'native-thread'};
  for (const mode of ['foreign',null]) {
    f.snapshot.currentModeId=mode;
    await assert.rejects(f.api.send(pin,'Benign fixture'),/PASEO_MODE_UNVERIFIED/);
  }
  assert.equal(f.sent.length,0);
});

test('creation refuses unexpected provider mode readback without reporting a bound handle', async () => {
  const f=fixture();
  f.snapshot.currentModeId='foreign';
  await assert.rejects(f.api.create(f.binding,{providerModel:'codex/model',approvalMode:'approved',operationId:'op'}),
    /PASEO_MODE_UNVERIFIED/);
  assert.equal(f.created.length,1);
  assert.equal(f.sent.length,0);
});

test('read-only Codex probe uses upstream options, never sends, and does not return handle IDs', async () => {
  const f=fixture();
  f.snapshot.options={sandbox_mode:'read-only'};
  f.snapshot.persistence=null;
  const report=await f.api.probeReadOnlyCodex(f.binding,{providerModel:'codex/model',operationId:'probe'});
  assert.deepEqual(f.created,[{idempotencyKey:'probe',config:{provider:'codex/model',options:{sandbox_mode:'read-only'}}}]);
  assert.deepEqual(report,{agentRecord:'observed',readOnlySetting:true,nativeHandle:'unverified',
    nativeSandboxEnforcement:'not_tested',providerAuth:'not_tested',nativeTurn:'not_tested'});
  assert.equal(f.sent.length,0);
});

test('read-only probe refuses a wrong setting and a non-Codex profile', async () => {
  const f=fixture();
  await assert.rejects(f.api.probeReadOnlyCodex(f.binding,{providerModel:'claude/model',operationId:'probe'}),
    /PASEO_PROFILE_NOT_APPROVED/);
  assert.equal(f.created.length,0);
  f.snapshot.options={sandbox_mode:'workspace-write'};
  await assert.rejects(f.api.probeReadOnlyCodex(f.binding,{providerModel:'codex/model',operationId:'probe'}),
    /PASEO_SANDBOX_SETTING_UNVERIFIED/);
  assert.equal(f.sent.length,0);
});

test('activity reads the exact native session and never exports prompts, tool requests or provider identifiers', async () => {
  const f = fixture();
  const pin = {...f.binding,agentId:'P',nativeThread:'native-thread'};
  const s = f.snapshot;
  Object.assign(s,{status:'running',activeTurn:{turnId:'private-turn'},pendingPermissions:[{token:'private-token'}],
    backgroundWork:{count:2,runningCount:1},capabilities:{supportsStreaming:true,supportsToolInvocations:false},
    lastError:'private-error'});
  f.handle.queue={list:async options=>{
    assert.deepEqual(options,{timeout:3000});
    return {held:true,items:[{text:'private-prompt'}]};
  }};
  assert.deepEqual(await f.api.observeActivity(pin),{
    source:'paseo_daemon',nativeThread:'same',status:'running',activeTurn:'reported_active',
    pendingPermissions:1,queue:{pending:1,held:true},backgroundWork:{total:2,running:1},
    capabilities:{streaming:'reported_supported',persistence:'unknown',mcp:'unknown',tools:'reported_unsupported'},
    dispatchAttribution:'unverified',liveProcessContinuity:'not_tested',stopProof:'not_tested',
  });
  assert.equal(f.sent.length,0);
});

test('a missing queue, capability, or turn report never becomes a false idle or Stop proof', async () => {
  const f = fixture();
  f.snapshot.status='idle';
  delete f.snapshot.activeTurn;
  f.handle.queue={list:async()=>{throw new Error('private diagnostics');}};
  const observed=await f.api.observeActivity({...f.binding,agentId:'P',nativeThread:'native-thread'});
  assert.equal(observed.status,'idle');
  assert.equal(observed.activeTurn,'unknown');
  assert.equal(observed.pendingPermissions,null);
  assert.equal(observed.queue,null);
  assert.equal(observed.backgroundWork,null);
  assert.equal(observed.stopProof,'not_tested');
});

test('same saved session through host recovery activity does not attest an SLP operation', async () => {
  const f = fixture();
  const pin = {...f.binding,agentId:'P',nativeThread:'native-thread'};
  // The daemon reports activity on a retained agent; there was no SLP send or create.
  Object.assign(f.snapshot,{status:'running',activeTurn:{turnId:'synthetic-host-recovery'}});
  const recovering = await f.api.observeActivity(pin);
  assert.equal(recovering.nativeThread,'same');
  assert.equal(recovering.activeTurn,'reported_active');
  await assert.rejects(f.api.send(pin,'Do not duplicate recovery'),/PASEO_TURN_IN_PROGRESS/);
  Object.assign(f.snapshot,{status:'closed',activeTurn:null});
  const unloaded = await f.api.observeActivity(pin);
  assert.equal(unloaded.nativeThread,'same');
  assert.equal(unloaded.activeTurn,'reported_none');
  await assert.rejects(f.api.send(pin,'Do not reopen'),/PASEO_NATIVE_THREAD_CLOSED/);
  for (const observation of [recovering,unloaded]) {
    assert.equal(observation.dispatchAttribution,'unverified');
    assert.equal(observation.liveProcessContinuity,'not_tested');
    assert.equal(observation.stopProof,'not_tested');
  }
  assert.deepEqual([f.sent.length,f.created.length],[0,0]);
});

test('activity does not mix an old queue with a newer turn on the same native thread', async () => {
  for (const update of [{status:'idle',activeTurn:null},{activeTurn:{turnId:'fixture-next-turn'}}]) {
    const f = fixture();
    const pin = {...f.binding,agentId:'P',nativeThread:'native-thread'};
    Object.assign(f.snapshot,{status:'running',activeTurn:{turnId:'fixture-prior-turn'}});
    f.handle.queue = {list:async()=>{
      Object.assign(f.snapshot,update);
      return {held:true,items:[{text:'private old item'}]};
    }};
    const observed = await f.api.observeActivity(pin);
    assert.equal(observed.nativeThread,'same');
    assert.equal(observed.status,update.status ?? 'running');
    assert.equal(observed.activeTurn,update.activeTurn===null?'reported_none':'reported_active');
    assert.equal(observed.queue,null);
    assert.equal(observed.dispatchAttribution,'unverified');
    assert.equal(observed.stopProof,'not_tested');
    assert.doesNotMatch(JSON.stringify(observed),/private old item|fixture-(prior|next)-turn/);
    assert.equal(f.sent.length,0);
  }
});

test('activity denies stale authorization or swapped native thread after queue read', async () => {
  for (const change of ['revoke','rebind','thread']) {
    const f=fixture();
    const pin={...f.binding,agentId:'P',nativeThread:'native-thread'};
    f.handle.queue={list:async()=>{
      if (change==='thread') f.snapshot.persistence={provider:'codex',sessionId:'other',nativeHandle:'other'};
      else f[change]();
      return {held:false,items:[]};
    }};
    await assert.rejects(f.api.observeActivity(pin),/SCOPE_DENIED|DAEMON_MISMATCH|NATIVE_THREAD_MISMATCH/);
  }
});

test('create does not trust a cached allowlist when the daemon model is missing or ambiguous', async () => {
  const f=fixture();
  const options={providerModel:'codex/model',approvalMode:'approved',operationId:'intent'};
  for (const models of [[],[{id:'another-model'}],[{id:'model'},{id:'model'}]]) {
    f.api.client.providers.waitForReady=async()=>({entries:[{provider:'codex',enabled:true,status:'ready',models}]});
    await assert.rejects(f.api.create(f.binding,options),/PASEO_MODEL_NOT_CONFIRMED/);
    await assert.rejects(f.api.probeReadOnlyCodex(f.binding,options),/PASEO_MODEL_NOT_CONFIRMED/);
  }
  assert.deepEqual(f.created,[]);
  assert.deepEqual(f.sent,[]);
});

test('disposable probe requires exact workspace and listed model before no-prompt creation', async () => {
  const {runProbe}=await import('../scripts/probe_paseo_read_only.mjs');
  const packet={purpose:'disposable-read-only',endpoint:'ws://127.0.0.1:1234/ws',cwd:process.cwd(),
    serverId:'H',workspaceId:'W',providerModel:'codex/model',operationId:'attempt'};
  const ops=[];
  const f=fixture();
  f.snapshot.options={sandbox_mode:'read-only'};
  f.snapshot.persistence=null;
  f.api.client.providers={waitForReady:async()=>({
    entries:[{provider:'codex',status:'ready',models:[{id:'model'}]}],
  })};
  const connect=async config=>{
    ops.push('connect');
    f.api.authorize=config.authorize;
    assert.equal(await config.authenticate(),undefined);
    return {adapter:f.api,async close(){ops.push('closed');}};
  };
  assert.equal((await runProbe({...packet,credential:'do-not-read'},{connect})).status,'INVALID_INPUT');
  assert.equal(ops.length,0);
  assert.equal((await runProbe({...packet,providerModel:'codex/not-listed'},{connect})).status,'MODEL_NOT_CONFIRMED');
  assert.equal((await runProbe({...packet,workspaceId:'other'},{connect})).status,'WORKSPACE_BLOCKED');
  assert.equal(f.created.length,0);
  const report=await runProbe(packet,{connect});
  assert.deepEqual(report,{classification:'DISPOSABLE_DAEMON_ONLY',installedAcceptance:'NOT_RUN',
    providerAuth:'not_tested',nativeTurn:'not_tested',status:'READ_ONLY_SETTING_OBSERVED',
    workspace:'verified',modelListed:true,nativeHandle:'unverified',nativeSandboxEnforcement:'not_tested'});
  assert.deepEqual(f.created,[{idempotencyKey:'attempt',config:{provider:'codex/model',options:{sandbox_mode:'read-only'}}}]);
  assert.equal(f.sent.length,0);
  assert.deepEqual(ops,['connect','closed','connect','closed','connect','closed']);
  let providerReads=0;
  f.api.client.providers.waitForReady=async()=>({entries:[{provider:'codex',status:'ready',
    models:++providerReads===1?[{id:'model'}]:[]}]});
  assert.equal((await runProbe(packet,{connect})).status,'MODEL_NOT_CONFIRMED');
  assert.equal(providerReads,2);
  assert.equal(f.created.length,1);
  f.api.client.providers.waitForReady=async()=>({entries:[{provider:'codex',status:'ready',models:[{id:'model'}]}]});
  f.snapshot.options.sandbox_mode='unexpected';
  assert.equal((await runProbe(packet,{connect})).status,'RECORD_OUTCOME_UNCERTAIN');
  f.workspace.agents.create=async()=>{throw new Error('PASEO_MODEL_NOT_CONFIRMED');};
  assert.equal((await runProbe(packet,{connect})).status,'RECORD_OUTCOME_UNCERTAIN');
});


test('workspace identity preserves case and rejects Windows and Linux path aliases', async () => {
  const win = value => workspacePathKey(value,'win32');
  assert.equal(win('c:/Dự án/Run'),String.raw`C:\Dự án\Run`);
  assert.notEqual(win('C:/Dự án/Run'),win('C:/Dự án/run'));
  assert.notEqual(win('//Host/share/Run'),win('//Host/share/run'));
  assert.equal(win('//Host/share/Dự án'),String.raw`\\Host\share\Dự án`);
  for (const bad of ['C:relative','/drive-relative','C:/box/../Run','C:/Run.','C:/Run ',
                     'C:/box/Run:stream','//?/C:/Run','//./pipe/Test','//Host','C:/Run\u0000']) {
    assert.equal(win(bad),null,bad);
  }
  assert.equal(workspacePathKey('/srv/Run/../Other','linux'),null);
  assert.equal(workspacePathKey('//srv/Run','linux'),null);
  assert.notEqual(workspacePathKey('/srv/Run','linux'),workspacePathKey('/srv/run','linux'));
  const f = fixture();
  f.workspace.directory=f.binding.cwd+'/../'+f.binding.cwd.split(/[/\\]/).at(-1);
  await assert.rejects(f.api.create(f.binding,{providerModel:'codex/model',approvalMode:'approved',operationId:'op'}),
    /WORKSPACE_MISMATCH/);
  assert.equal(f.created.length,0);
});


test('provider discovery does not attribute a ready response after workspace rebinding', async () => {
  const f = fixture();
  let reads=0;
  f.workspace.refresh=async()=>{reads++; return {id:f.workspace.id,workspaceDirectory:f.workspace.directory};};
  f.api.client.providers={waitForReady:async()=>{
    f.workspace.directory=process.cwd()+'/replacement';
    return {entries:[{provider:'codex',enabled:true,status:'ready',models:[{id:'model'}]}]};
  }};
  await assert.rejects(f.api.inspectProvider(f.binding,'codex/model'),/PASEO_WORKSPACE_MISMATCH/);
  assert.equal(reads,2);
  assert.deepEqual(f.created,[]);
});

test('agent create never binds from cached metadata when exact daemon readback disagrees', async () => {
  const request={providerModel:'codex/model',approvalMode:'approved',operationId:'one-op'};
  for (const [patch,expected] of [
    [{id:'foreign'},/PASEO_BINDING_MISMATCH/],
    [{workspaceId:'foreign'},/PASEO_BINDING_MISMATCH/],
    [{cwd:process.cwd()+'/foreign'},/PASEO_BINDING_MISMATCH/],
    [{currentModeId:'foreign'},/PASEO_MODE_UNVERIFIED/],
  ]) {
    const f=fixture();
    // Handle.current() remains successful but it is not the daemon readback.
    f.handle.refresh=async()=>({agent:{...f.snapshot,...patch}});
    await assert.rejects(f.api.create(f.binding,request),expected);
    assert.equal(f.created.length,1);
    assert.equal(f.created[0].idempotencyKey,'one-op');
    assert.deepEqual(f.sent,[]);
  }
  const f=fixture();
  f.handle.refresh=async()=>{f.revoke();return {agent:f.snapshot};};
  await assert.rejects(f.api.create(f.binding,request),/PASEO_SCOPE_DENIED/);
  assert.equal(f.created.length,1);
  assert.deepEqual(f.sent,[]);
});

test('Codex profile send requires runtime model/effort for the exact native session, not requested echoes', async () => {
  const f=fixture();
  const choice={provider:'codex',model:'model',effort:'high',revision:3};
  const pin={...f.binding,agentId:'P',nativeThread:'native-thread',configuredProfile:choice};
  const base={provider:'codex',sessionId:'native-thread',model:'model',thinkingOptionId:'high'};
  Object.assign(f.snapshot,{model:'model',thinkingOptionId:'high'});
  for (const [runtimeInfo,configuration] of [
    [undefined,'runtime_unverified'],
    [{...base,sessionId:'neighbor-thread'},'runtime_unverified'],
    [{...base,provider:'claude'},'runtime_unverified'],
    [{...base,thinkingOptionId:null},'runtime_unverified'],
    [{...base,thinkingOptionId:'medium'},'mismatch'],
    [{...base,model:'other'},'mismatch'],
  ]) {
    f.snapshot.runtimeInfo=runtimeInfo;
    assert.deepEqual(await f.api.inspectCodexConfiguration(pin),
      {source:'paseo_runtime_info',configuration,providerAuth:'not_tested',turnModel:'not_tested'});
    await assert.rejects(f.api.send(pin,'Fixture prompt'),/PASEO_CONFIGURATION_UNVERIFIED/);
    assert.equal(f.sent.length,0);
  }
  f.snapshot.runtimeInfo=base;
  assert.equal((await f.api.inspectCodexConfiguration(pin)).configuration,'matches');
  assert.equal((await f.api.send(pin,'Fixture prompt')).status,'accepted_by_daemon');
  assert.equal(f.sent.length,1);
});

test('configuration inspection and send refuse revoked generations and cross-daemon refreshes', async () => {
  const f=fixture();
  const pin={...f.binding,agentId:'P',nativeThread:'native-thread',
    configuredProfile:{provider:'codex',model:'model',effort:'high',revision:1}};
  const snapshot={...f.snapshot,runtimeInfo:{provider:'codex',sessionId:'native-thread',
                                             model:'model',thinkingOptionId:'high'}};
  await assert.rejects(f.api.inspectCodexConfiguration({...pin,configuredProfile:{...pin.configuredProfile,model:'other'}}),
    /PASEO_PROFILE_NOT_APPROVED/);
  f.handle.refresh=async()=>{f.revoke(); return {agent:snapshot};};
  await assert.rejects(f.api.inspectCodexConfiguration(pin),/SCOPE_DENIED/);
  const g=fixture();
  g.handle.refresh=async()=>{g.rebind(); return {agent:snapshot};};
  await assert.rejects(g.api.send(pin,'Fixture prompt'),/DAEMON_MISMATCH/);
  assert.deepEqual([f.sent.length,g.sent.length],[0,0]);
});

test('send rejects cached agent metadata after the workspace has changed', async () => {
  const f=fixture();
  const pin={...f.binding,agentId:'P',nativeThread:'native-thread'};
  let agentReads=0;
  f.handle.refresh=async()=>{agentReads++;return {agent:f.snapshot};};
  f.workspace.directory=process.cwd()+'/other-workspace';
  await assert.rejects(f.api.send(pin,'Fixture prompt'),/PASEO_WORKSPACE_MISMATCH/);
  assert.equal(agentReads,0);
  assert.deepEqual(f.sent,[]);
});

test('send failure or daemon change after handoff returns only uncertain, never retries', async () => {
  for (const interrupted of ['error','rebind','revoked']) {
    const f=fixture();
    const pin={...f.binding,agentId:'P',nativeThread:'native-thread'};
    f.handle.send=async prompt=>{
      f.sent.push(prompt);
      if (interrupted==='error') throw new Error('PRIVATE_PROVIDER_DIAGNOSTIC');
      if (interrupted==='rebind') f.rebind();
      if (interrupted==='revoked') f.revoke();
    };
    await assert.rejects(f.api.send(pin,'Fixture prompt'), error => {
      assert.equal(error.message,'PASEO_SEND_OUTCOME_UNCERTAIN');
      assert.equal(error.cause,undefined);
      return true;
    });
    assert.deepEqual(f.sent,['Fixture prompt']);
    assert.deepEqual(f.created,[]);
  }
});

test('a stale idle read cannot admit concurrent sends to one Paseo agent', async () => {
  const f=fixture();
  const pin={...f.binding,agentId:'P',nativeThread:'native-thread'};
  let release, entered;
  const held=new Promise(resolve=>{release=resolve;});
  const started=new Promise(resolve=>{entered=resolve;});
  f.handle.send=async prompt=>{f.sent.push(prompt); entered(); await held;};
  const neighbor={...f.handle,id:'Q',address:{serverId:'H',agentId:'Q'},
    refresh:async()=>({agent:{...f.snapshot,id:'Q',persistence:{
      provider:'codex',sessionId:'neighbor-thread',nativeHandle:'neighbor-thread'}}}),
    send:async prompt=>{f.sent.push(prompt);}};
  f.api.client.agents.ref=id=>id==='Q'?neighbor:f.handle;
  const first=f.api.send(pin,'First benign fixture prompt');
  await started;
  try {
    // Fresh fixtures intentionally keep returning idle until receipt.
    await assert.rejects(f.api.send(pin,'Competing fixture prompt'),/PASEO_SEND_IN_PROGRESS/);
    const second=await f.api.send({...pin,task:'other',peer:'other',agentId:'Q',nativeThread:'neighbor-thread'},
      'Independent fixture prompt');
    assert.equal(second.status,'accepted_by_daemon');
    assert.deepEqual(f.sent,['First benign fixture prompt','Independent fixture prompt']);
  } finally {
    release();
    await first;
  }
  f.snapshot.activeTurn={turnId:'active-turn'};
  await assert.rejects(f.api.send(pin,'Wait for native idle'),/PASEO_TURN_IN_PROGRESS/);
  f.snapshot.activeTurn=null;
  assert.equal((await f.api.send(pin,'Later intended prompt')).status,'accepted_by_daemon');
  assert.deepEqual(f.sent,['First benign fixture prompt','Independent fixture prompt','Later intended prompt']);
});

test('optional daemon startup probe retries only read-only local transport', async () => {
  const {probeDuringStartup}=await import('../scripts/probe_paseo.mjs');
  const endpoint='ws://127.0.0.1:6799/ws';
  const run=async outcomes=>{
    const probes=[], waits=[];
    const result=await probeDuringStartup(endpoint,{
      probe:async input=>{
        probes.push(input);
        return {transport:outcomes[probes.length-1],providerAuth:'not_tested',nativeTurn:'not_tested'};
      },
      wait:async ms=>waits.push(ms),
    });
    assert.ok(probes.every(input=>input.endpoint===endpoint && Object.keys(input).length===1));
    assert.equal(result.attempts,probes.length);
    return {result,waits};
  };
  const recovered=await run(['connection_unavailable','daemon_connected']);
  assert.deepEqual(recovered,{result:{transport:'daemon_connected',providerAuth:'not_tested',nativeTurn:'not_tested',attempts:2},waits:[1000]});
  const unavailable=await run(Array(3).fill('connection_unavailable'));
  assert.deepEqual(unavailable.waits,[1000,2000]);
  assert.equal(unavailable.result.attempts,3);
  for (const outcome of ['invalid_endpoint','sdk_unavailable','cleanup_unconfirmed','daemon_unconfirmed']) {
    const result=await run([outcome]);
    assert.equal(result.result.transport,outcome);
    assert.deepEqual(result.waits,[]);
  }
});

test('fresh workspace row must match the pin even when cached handle looks valid', async () => {
  for (const changed of [true,null,{id:'OTHER'}, {workspaceDirectory:'/unrelated-directory'}, {workspaceDirectory:undefined,directory:process.cwd()}]) {
    const f=fixture();
    f.workspace.refresh=async()=>changed===true||changed===null ? changed :
      {id:f.binding.workspaceId,workspaceDirectory:f.binding.cwd,...changed};
    await assert.rejects(f.api.inspectWorkspace(f.binding),/PASEO_WORKSPACE_MISMATCH/);
    await assert.rejects(f.api.create(f.binding,{providerModel:'codex/model',approvalMode:'approved',operationId:'none'}),
      /PASEO_WORKSPACE_MISMATCH/);
    assert.deepEqual(f.created,[]);
    assert.deepEqual(f.sent,[]);
  }
});
