import { peerActivityObservation } from '../src/activity.mjs';
import { spawn } from 'node:child_process';
import { constants } from 'node:fs';
import { lstat, mkdir, open, realpath, stat } from 'node:fs/promises';
import { basename, isAbsolute, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash, randomUUID } from 'node:crypto';
import { focusLeadPane } from './lead-focus.mjs';
import { launchLeadOnce } from './lead-launch-adapter.mjs';
import { resolveLocalLeadWorkspace } from './lead-workspace.mjs';
import { validTaskText } from '../src/task-draft.mjs';

const ID = /^[a-z0-9_-]{1,80}$/i;
const validSkillScope = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(value) && !/\s/.test(value);
const SERVER_VERSION = /^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:[-+][a-zA-Z0-9][a-zA-Z0-9.-]{0,48})?$/;
const VERSION_PINS = new Set(['unconfigured','matched','mismatch','unverifiable']);
const ISOLATED_PROFILES = new Set(['not_tested','empty_verified','home_unconfirmed','account_unconfirmed']);
const PANEL = 'slp-control';
const KEY = 'portable.runs.v1';
const CREATE_KEY = 'portable.run-create.v1';
const BOTS_KEY = 'portable.bots.v1';
const BOT_CREATE_KEY = 'portable.bot-create.v1';
const RUN_PREF_KEY = 'portable.last-open-run.v1';
const ACTIVITY_PREF_KEY = 'portable.activity-filter.v1';
const MOTION_PREF_KEY = 'portable.reduced-motion.v1';
const RUNBOX_TIERS = new Set(['worktree','process','wsl2','container','vm','remote']);
const ACTIVITY_FILTERS = new Set(['all', 'stoppable', 'attention']);
const LIMIT = 1024 * 1024;
const MIGRATION_COUNTS = ['fenced','legacyUnattributed','logical','native','pendingUnconfirmed',
  'reconciledUnchanged','unknown'];
const SKILL_BLOCKS = new Set(['SKILL_HOST_UNCONFIGURED','SKILL_BINDING_NOT_FOUND','SKILL_RUNTIME_UNSUPPORTED',
  'SKILL_REVOKED','SKILL_INTEGRITY','SKILL_PACKAGE_MISSING','SKILL_DEPENDENCY_CYCLE',
  'SKILL_DEPENDENCY_CONFLICT','SKILL_DEPENDENCY_LIMIT','SKILL_POLICY_DENIED']);

function validMigrationCounts(value) {
  return !!value && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).sort().join() === MIGRATION_COUNTS.join() &&
    MIGRATION_COUNTS.every(name => Number.isSafeInteger(value[name]) && value[name] >= 0);
}
const validStoreInstance = value => typeof value === 'string' && /^[a-f0-9]{32}$/.test(value);
const PYTHON_FLAGS = ['-B', '-E', '-s', '-X', 'utf8'];

function checkContext(context) {
  if (context?.signal?.aborted ||
      context?.panel?.surface !== 'panel' ||
      context.panel.contributionId !== PANEL) throw new Error('SCOPE_DENIED');
}

function validMemoryTime(value) {
  return Number.isSafeInteger(value) && value >= 0 && value <= 253402300799;
}

async function privateReadPolicy(policy, key, validate, unavailable) {
  // Fixed private-profile read opt-ins contain only IDs, never content or write grants.
  const same = (a,b) => a.isFile() && b.isFile() && a.nlink === 1n && b.nlink === 1n &&
    ['dev','ino','size','mtimeNs','ctimeNs'].every(key=>a[key]===b[key]);
  try {
    if (relative(policy,await realpath(policy))) throw new Error();
    const before = await lstat(policy,{bigint:true});
    if (!before.isFile() || before.nlink !== 1n || before.size < 2n || before.size > 8192n) throw new Error();
    const flags = constants.O_RDONLY | (process.platform === 'win32' ? 0 :
      constants.O_NOFOLLOW | constants.O_NONBLOCK);
    const file = await open(policy,flags);
    let entries;
    try {
      if (!same(before,await file.stat({bigint:true})) || relative(policy,await realpath(policy))) throw new Error();
      const bytes=Buffer.alloc(8193);
      const result=await file.read(bytes,0,bytes.length,0);
      if (BigInt(result.bytesRead)!==before.size || !same(before,await file.stat({bigint:true})) ||
          !same(before,await lstat(policy,{bigint:true})) || relative(policy,await realpath(policy))) throw new Error();
      entries=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes.subarray(0,result.bytesRead)));
    } finally { await file.close(); }
    if (!Array.isArray(entries) || entries.length>64) throw new Error();
    const entriesById=new Map();
    for (const entry of entries) {
      if (!Array.isArray(entry) || entry.length!==2 ||
          typeof entry[0]!=='string' || !ID.test(entry[0]) ||
          entriesById.has(entry[0]) || !validate(entry[1])) throw new Error();
      entriesById.set(entry[0],entry[1]);
    }
    if (!entriesById.has(key)) throw new Error();
    return entriesById.get(key);
  } catch { throw new Error(unavailable); }
}

async function botMemorySources(cfg, bot) {
  if (cfg.memoryReadPolicyFile) return privateReadPolicy(cfg.memoryReadPolicyFile,bot,sources=>
    Array.isArray(sources) && sources.length>0 && sources.length<=32 &&
    sources.every(id=>typeof id==='string' && ID.test(id)) &&
    new Set(sources).size===sources.length,'MEMORY_HOST_UNCONFIGURED');
  const raw = cfg.botMemorySources;
  if (typeof raw !== 'string' || raw.length > 8192) throw new Error('MEMORY_HOST_UNCONFIGURED');
  let map;
  try { map = JSON.parse(raw); } catch { throw new Error('MEMORY_HOST_UNCONFIGURED'); }
  const sources = map && !Array.isArray(map) && Object.hasOwn(map, bot) ? map[bot] : null;
  if (!Array.isArray(sources) || !sources.length || sources.length > 32 ||
      !sources.every(id => typeof id === 'string' && ID.test(id)) ||
      new Set(sources).size !== sources.length) throw new Error('MEMORY_HOST_UNCONFIGURED');
  return sources;
}

export async function bridge(cfg, run, operation, body, signal) {
  if (!ID.test(run) || ![cfg.python, cfg.source, cfg.data].every(p => typeof p === 'string' && isAbsolute(p))) {
    throw new Error('INVALID_RUNTIME_CONFIG');
  }
  const grants = {'CreateRun': 'CreateRun', 'OwnerCreateRun':'CreateRun', 'RunStoreContext':'CreateRun',
    'RunCreationState':'CreateRun', 'OwnerSnapshot': 'read', 'OwnerPeerActivity':'read', 'OwnerGoalStatus':'read', 'OwnerBrowserControlOverview':'read', 'OwnerSupervisorHistory':'read', 'OwnerAttemptTimeline':'read', 'OwnerEvents': 'read', 'OwnerStopRun': 'StopRun',
    'ReserveTaskSubmission':'RequestTask', 'PendingTaskSubmission':'RequestTask', 'CommitTaskSubmission':'RequestTask',
    'CancelTaskSubmission':'RequestTask',
    'OwnerStopPeer': 'StopPeer', 'BotCreate': 'bot.manage', 'BotStoreContext':'bot.manage', 'BotCreationState':'bot.manage', 'BotHistory': 'bot.read', 'BotRunOverview':'bot.read',
    'BotMemorySearch':'bot.read', 'BotMemoryOpen':'bot.read', 'BotMemoryCompare':'bot.read', 'BotMemoryCorrect':'bot.read', 'BotMemoryDelete':'bot.read',
    'BotPause': 'bot.manage', 'BotSetBudget': 'bot.budget', 'BotScheduleSetEnabled': 'bot.manage', 'BotSchedulePreview':'bot.manage',
    'BotScheduleSave':'bot.manage', 'QuotaOverview':'quota.read', 'WorktreeChanges':'WorktreeChanges','WorktreeRetention':'WorktreeRetention','OwnerRunboxPreflight':'read',
    'McpPeerTools':'mcp.inspect_assignment', 'McpRevokePeerTool':'mcp.revoke_assignment',
    'ReadRoleProfiles':'role_profile.read','SaveRoleProfile':'role_profile.write',
    'InspectTaskSkillPins':'skill.inspect_task'};
  if (!Object.hasOwn(grants, operation)) throw new Error('UNSUPPORTED');
  const realm = grants[operation].startsWith('bot.') ? 'bot/' : operation==='QuotaOverview' ? 'quota/' : 'run/';
  const stream = realm + run;
  if (signal?.aborted) throw new Error('CANCELLED');
  const input = JSON.stringify({schemaVersion: 1, stream, operation, body}) + '\n';
  if (Buffer.byteLength(input) > 64 * 1024) throw new Error('TOO_LARGE');
  const args = [...PYTHON_FLAGS, '-m', 'dreaming_slp.bridge', '--data', cfg.data, '--subject', 'human',
                '--grant', grants[operation] + '@' + stream];
  if (operation === 'OwnerBrowserControlOverview') args.push('--grant','plugin.read@plugin/slp-browser');
  if (['BotMemorySearch','BotMemoryOpen','BotMemoryCompare','BotMemoryCorrect','BotMemoryDelete'].includes(operation)) {
    const manages = cfg.botMemoryManage === run;
    if (['BotMemoryDelete','BotMemoryCorrect'].includes(operation) && !manages) throw new Error('SCOPE_DENIED');
    args.push('--grant', 'memory.read@' + stream);
    const sources = await botMemorySources(cfg,run);
    if (['BotMemoryOpen','BotMemoryDelete','BotMemoryCorrect'].includes(operation) && manages)
      args.push('--grant','memory.manage@'+stream);
    const correction = cfg.botMemoryCorrectionSource;
    const canCorrect = manages && typeof correction === 'string' && ID.test(correction) && sources.includes(correction);
    if (operation === 'BotMemoryCorrect' && !canCorrect) throw new Error('MEMORY_CORRECTION_SOURCE_UNAVAILABLE');
    if (canCorrect && ['BotMemoryOpen','BotMemoryCorrect'].includes(operation)) {
      args.push('--grant','memory.write@'+stream,'--memory-correction-source',correction);
    }
    for (const source of sources) args.push('--grant', 'memory.source.read@source/' + source);
  }
  const readsChanges = ['WorktreeChanges','WorktreeRetention'].includes(operation);
  if (readsChanges) {
    if (![cfg.runboxRepo,cfg.runboxRoot].every(p => typeof p === 'string' && isAbsolute(p))) {
      throw new Error('WORKTREE_HOST_UNCONFIGURED');
    }
    args.push('--runbox-repo',cfg.runboxRepo,'--runbox-root',cfg.runboxRoot);
  }
  if (operation === 'OwnerRunboxPreflight') {
    for (const [flag,path] of [['--runbox-repo',cfg.runboxRepo],['--runbox-root',cfg.runboxRoot]]) {
      if (typeof path === 'string' && path) args.push(flag,path);
    }
  }
  if (operation === 'InspectTaskSkillPins') {
    let scope;
    if (cfg.skillReadPolicyFile) {
      scope=await privateReadPolicy(cfg.skillReadPolicyFile,run,validSkillScope,'SKILL_HOST_UNCONFIGURED');
    } else {
      const raw = cfg.skillScopes;
      let mapping;
      try {
        if (typeof raw !== 'string' || raw.length > 8192) throw new Error();
        mapping=JSON.parse(raw);
      } catch { throw new Error('SKILL_HOST_UNCONFIGURED'); }
      scope = mapping && !Array.isArray(mapping) && Object.hasOwn(mapping,run) ? mapping[run] : null;
      if (!validSkillScope(scope)) throw new Error('SKILL_HOST_UNCONFIGURED');
    }
    args.push('--grant','read@'+stream,'--grant','skill.inspect@skills/'+scope,'--skill-scope',scope);
  }
  if (operation === 'ReadRoleProfiles' || operation === 'SaveRoleProfile') args.push('--grant','read@'+stream);
  if (operation === 'SaveRoleProfile' && !(body?.model === null && body?.effort === null)) {
    if (typeof cfg.codex !== 'string' || !isAbsolute(cfg.codex) ||
        typeof cfg.expectedCodexVersion !== 'string' || !SERVER_VERSION.test(cfg.expectedCodexVersion))
      throw new Error('MODEL_CATALOG_UNCONFIRMED');
    args.push('--codex',cfg.codex,'--codex-version',cfg.expectedCodexVersion);
    if (cfg.expectedCodexSha !== undefined) {
      if (typeof cfg.expectedCodexSha !== 'string' || !/^[a-f0-9]{64}$/.test(cfg.expectedCodexSha))
        throw new Error('INVALID_RUNTIME_CONFIG');
      args.push('--codex-sha',cfg.expectedCodexSha);
    }
  }
  return pythonJson(cfg, args, input, signal, readsChanges ? 45000 : operation === 'SaveRoleProfile' ? 30000 : 15000, message => {
    if (message?.ok === true) return message.result;
    throw new Error(typeof message?.error === 'string' && /^[A-Z_]{1,40}$/.test(message.error)
      ? message.error : 'INVALID_BRIDGE_RESPONSE');
  });
}

async function pythonJson(cfg, args, input, signal, timeout, validate, acceptedExitCodes = [0]) {
  return new Promise((done, fail) => {
    const child = spawn(cfg.python, args, {cwd: cfg.source, shell: false, windowsHide: true,
      stdio: ['pipe', 'pipe', 'ignore'], signal, env: Object.fromEntries(
        Object.entries(process.env).filter(([key]) => ['PATH', 'SYSTEMROOT', 'WINDIR', 'LANG', 'TEMP', 'TMP'].includes(key.toUpperCase()))
      )});
    let received = 0;
    const chunks = [];
    const timer = setTimeout(() => {child.kill(); fail(new Error('OUTCOME_UNCERTAIN'));}, timeout);
    child.stdin.on('error', () => {clearTimeout(timer); fail(new Error('OUTCOME_UNCERTAIN'));});
    child.on('error', () => {clearTimeout(timer); fail(new Error('BRIDGE_UNAVAILABLE'));});
    child.stdout.on('data', chunk => {
      received += chunk.length;
      if (received > LIMIT) {child.kill(); clearTimeout(timer); fail(new Error('TOO_LARGE'));}
      else chunks.push(chunk);
    });
    child.on('close', code => {
      clearTimeout(timer);
      if (!acceptedExitCodes.includes(code)) return fail(new Error('OUTCOME_UNCERTAIN'));
      let message;
      try {message = JSON.parse(Buffer.concat(chunks).toString('utf8'));}
      catch {return fail(new Error('INVALID_BRIDGE_RESPONSE'));}
      try {done(validate(message,code));} catch (err) {fail(err);}
    });
    child.stdin.end(input);
  });
}

/**
 * Host-only composition; deliberately not registered as a panel handler.
 * The caller supplies an authenticated local runtime/scope lookup. Neither
 * the renderer nor process environment may assert a runtime identity.
 */
export function createLocalLeadController(orca,cfg,readAuthority) {
  if (typeof readAuthority !== 'function' ||
      ![cfg?.python,cfg?.source,cfg?.data].every(p=>typeof p==='string' && isAbsolute(p))) {
    throw new Error('INVALID_RUNTIME_CONFIG');
  }
  const runtime = Object.freeze({python:cfg.python,source:cfg.source,data:cfg.data});
  const unavailable = {status:'UNAVAILABLE'};
  const validId = value => typeof value === 'string' && ID.test(value);
  const validRuntime = value => typeof value === 'string' &&
    /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}(?![\s\S])/u.test(value);
  async function readScope(run) {
    if (!validId(run)) return null;
    const got = await readAuthority(run);
    if (got?.run !== run || got.hostId !== 'local' || !validId(got.owner) ||
        !validId(got.hostSubject) || !validRuntime(got.runtimeId) || !validStoreInstance(got.storeInstance)) return null;
    const plan = got.plan && {...got.plan};
    let repo = null, worktree = null;
    if (Object.hasOwn(got,'runbox')) {
      // This comes only from the host's existing Runbox registration.
      ({repo,worktree} = got.runbox ?? {});
      const observed = await resolveLocalLeadWorkspace(orca,{repo,worktree});
      if (!observed || observed.projectId!==plan?.projectId || observed.workspaceId!==plan?.workspaceId) return null;
    }
    return {run,owner:got.owner,hostSubject:got.hostSubject,runtimeId:got.runtimeId,
      storeInstance:got.storeInstance,plan,repo,worktree};
  }
  async function sameScope(scope) {
    const current = await readScope(scope.run);
    return current && ['owner','hostSubject','runtimeId','storeInstance','repo','worktree'].every(key=>current[key]===scope[key]) ? current : null;
  }
  function call(scope,operation,body,record) {
    const stream='run/'+scope.run;
    const args=[...PYTHON_FLAGS,'-m','dreaming_slp.bridge','--data',runtime.data,
      '--subject',record ? scope.hostSubject : scope.owner,
      '--grant',(record ? 'orca.launch.record@' : 'orca.launch.focus@')+stream];
    if (record) args.push('--grant','orca.launch.record@host/local');
    const input=JSON.stringify({schemaVersion:1,stream,operation,body:{...body,storeInstance:scope.storeInstance}})+'\n';
    if (Buffer.byteLength(input)>64*1024) throw new Error('TOO_LARGE');
    return pythonJson(runtime,args,input,undefined,15000,response=>{
      if (response?.ok!==true) throw new Error('LEAD_JOURNAL_UNAVAILABLE');
      return response.result;
    });
  }
  function matchingPlan(scope, current) {
    return current?.plan?.runtimeId === scope.runtimeId &&
      current.plan.hostId === 'local' && current.plan.run === scope.run ? current.plan : null;
  }
  async function currentPlan(scope, currentSelection) {
    if (!await currentSelection()) return null;
    const plan = matchingPlan(scope,await sameScope(scope));
    return plan && await call(scope,'OrcaLeadCheckOwner',plan,false) === true &&
      await currentSelection() ? plan : null;
  }
  async function launchScope(scope, planned, currentSelection) {
    if (!planned || !await currentSelection()) return {...unavailable};
    return launchLeadOnce(orca,planned,{
      resolvePlan:()=>currentPlan(scope,currentSelection),
      journal:{
        begin:body=>call(scope,'OrcaLeadBegin',body,true),
        readAck:body=>call(scope,'OrcaLeadReadAck',body,true),
        acknowledge:(body,terminalId)=>call(scope,'OrcaLeadAcknowledge',{...body,terminalId},true),
        register:body=>call(scope,'OrcaLeadRegister',body,true),
      },
    });
  }
  return Object.freeze({
    async launch(run) {
      try {
        const scope=await readScope(run);
        return scope ? await launchScope(scope,matchingPlan(scope,scope),()=>true) : {...unavailable};
      } catch { return {...unavailable}; }
    },
    async prepareLaunch(run, currentSelection) {
      try {
        if (typeof currentSelection!=='function') return null;
        const scope=await readScope(run);
        if (!scope) return null;
        const current=await currentPlan(scope,currentSelection);
        if (!current) return null;
        const planned=Object.freeze({...current});
        return async () => {
          try { return await launchScope(scope,planned,currentSelection); }
          catch { return {...unavailable}; }
        };
      } catch { return null; }
    },
    async prepareFocus(run, currentSelection = () => true) {
      try {
        const scope=await readScope(run);
        if (!scope) return null;
        const current=async()=>{
          if (!await currentSelection() || !await sameScope(scope)) return null;
          const binding = await call(scope,'OrcaLeadResolve',{runtimeId:scope.runtimeId,requireAck:true},false);
          return await sameScope(scope) && await currentSelection() ? binding : null;
        };
        const binding=await current();
        return binding?.run===run && binding.runtimeId===scope.runtimeId && binding.hostId==='local' ?
          ()=>focusLeadPane(orca,binding,current) : null;
      } catch { return null; }
    },
  });
}

export async function probeCodex(cfg, signal, {catalogOnly = false} = {}) {
  if (![cfg.python,cfg.source].every(p => typeof p === 'string' && isAbsolute(p))) {
    throw new Error('INVALID_RUNTIME_CONFIG');
  }
  if (typeof cfg.codex !== 'string' || !isAbsolute(cfg.codex)) return {provider:'codex', transport:'unconfigured'};
  if (catalogOnly && cfg.expectedCodexVersion === undefined) return {provider:'codex',transport:'unconfigured'};
  const args=[...PYTHON_FLAGS,'-m','dreaming_slp.native_probe',cfg.codex];
  if (catalogOnly) args.push('--catalog-only');
  if (cfg.expectedCodexVersion !== undefined) {
    if (typeof cfg.expectedCodexVersion !== 'string' || !SERVER_VERSION.test(cfg.expectedCodexVersion))
      throw new Error('INVALID_RUNTIME_CONFIG');
    args.push('--expected-version',cfg.expectedCodexVersion);
  }
  if (cfg.expectedCodexSha !== undefined) {
    if (typeof cfg.expectedCodexSha !== 'string' || !/^[a-f0-9]{64}$/.test(cfg.expectedCodexSha))
      throw new Error('INVALID_RUNTIME_CONFIG');
    args.push('--expected-sha',cfg.expectedCodexSha);
  }
  return pythonJson(cfg,args,'',signal,20000,reply => {
    const state=new Set(['initialized','not_tested','sandbox_unavailable','unavailable','rejected',
      'verified','unconfirmed','timeout','invalid_transport']);
    if (!reply || !state.has(reply.transport) || !state.has(reply.ephemeral_start) ||
        reply.provider_auth !== 'not_tested' || reply.native_turn !== 'not_tested' ||
        !ISOLATED_PROFILES.has(reply.isolated_profile) || (reply.ephemeral_start !== 'not_tested' &&
          (reply.transport !== 'initialized' || reply.isolated_profile !== 'empty_verified')) ||
        !VERSION_PINS.has(reply.version_pin) || !VERSION_PINS.has(reply.executable_pin) ||
        (cfg.expectedCodexSha !== undefined && reply.transport === 'initialized' && reply.executable_pin !== 'matched') || (reply.observed_version !== null &&
          (typeof reply.observed_version !== 'string' || !SERVER_VERSION.test(reply.observed_version)))) {
      throw new Error('INVALID_BRIDGE_RESPONSE');
    }
    if (catalogOnly) {
      if (reply.model_catalog === null) return {provider:'codex',transport:reply.transport};
      if (reply.transport !== 'initialized' || reply.version_pin !== 'matched' ||
          reply.observed_version !== cfg.expectedCodexVersion || reply.isolated_profile !== 'empty_verified' ||
          reply.ephemeral_start !== 'not_tested' || !validModelOptions(reply.model_catalog))
        throw new Error('INVALID_BRIDGE_RESPONSE');
      return {provider:'codex',transport:reply.transport,models:reply.model_catalog};
    }
    return {provider:'codex',transport:reply.transport,ephemeralStart:reply.ephemeral_start,
      observedVersion:reply.observed_version,versionPin:reply.version_pin,isolatedProfile:reply.isolated_profile,
      executablePin:reply.executable_pin};
  });
}

const PROVIDER_PROFILES = ['codex','claude','gemini','pi','omp','acp'];
const PROVIDER_FEATURES = ['transport','ephemeralStart','launch','identity','send','stream','stop','status',
  'sameThreadResume','crossAccountResume','modelEffort','nativeTools','permission','nativeChild','usage','restart','artifact'];

export function providerDiagnostics(codex, observedAt = null) {
  const transport = codex?.transport ?? 'unconfigured';
  return {platform:process.platform,profiles:PROVIDER_PROFILES.map(provider => {
    const isCodex = provider === 'codex';
    const configured = isCodex && transport !== 'unconfigured';
    const state = !isCodex ? 'not_wired_in_panel' : configured ? 'probed_local' : 'unconfigured';
    const capabilities = Object.fromEntries(PROVIDER_FEATURES.map(feature =>
      [feature,{state:'unknown',source:null,reason:!isCodex ? 'panel_adapter_not_wired' : 'not_tested'}]));
    if (configured) {
      capabilities.transport = {state:transport === 'initialized' ? 'supported' : 'degraded',
        source:'codex_app_server_probe',reason:transport};
      if (codex.isolatedProfile === 'empty_verified' && codex.ephemeralStart !== 'not_tested') {
        capabilities.ephemeralStart = {state:codex.ephemeralStart === 'verified' ? 'supported' : 'degraded',
          source:'codex_app_server_probe',reason:codex.ephemeralStart};
      }
    }
    return {provider,state,observedAt:configured ? observedAt : null,capabilities,
      observedVersion:configured ? codex.observedVersion ?? null : null,
      versionPin:configured ? codex.versionPin ?? 'unconfigured' : 'unconfigured',
      executablePin:configured ? codex.executablePin ?? 'unconfigured' : 'unconfigured',
      isolatedProfile:configured && ISOLATED_PROFILES.has(codex.isolatedProfile) ? codex.isolatedProfile : 'not_tested'};
  })};
}

const POLICY_REASONS = new Set(['EXCLUDED','AUTH_REQUIRED','MODEL_UNAVAILABLE','LEASE_UNAVAILABLE',
  'OBSERVATION_STALE','ALLOWANCE_UNKNOWN','REFRESH_REQUIRED','DEPLETED','ELIGIBLE']);
const MODEL_NAME = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$/;
const MODEL_EFFORT = /^[a-z][a-z0-9_-]{0,31}$/;

export function validModelOptions(rows) {
  return Array.isArray(rows) && rows.length > 0 && rows.length <= 100 && rows.every(row =>
    row && typeof row === 'object' && Object.keys(row).sort().join() === 'defaultEffort,efforts,id,model' &&
    [row.id,row.model].every(value=>typeof value === 'string' && MODEL_NAME.test(value) && !/\s/.test(value)) &&
    Array.isArray(row.efforts) && row.efforts.length > 0 && row.efforts.length <= 16 &&
    row.efforts.every(value=>typeof value === 'string' && MODEL_EFFORT.test(value) && !/\s/.test(value)) &&
    new Set(row.efforts).size === row.efforts.length && row.efforts.includes(row.defaultEffort)) &&
    new Set(rows.map(row=>row.id)).size === rows.length && new Set(rows.map(row=>row.model)).size === rows.length;
}

async function previewAccountPolicy(cfg,model,signal) {
  if (typeof cfg.quotaPolicyFile !== 'string' || !isAbsolute(cfg.quotaPolicyFile))
    return {status:'POLICY_UNCONFIGURED'};
  if (![cfg.python,cfg.source,cfg.data].every(path=>typeof path==='string'&&isAbsolute(path)))
    throw new Error('INVALID_RUNTIME_CONFIG');
  const args = [...PYTHON_FLAGS,'-m','dreaming_slp.quota_preview','--data',cfg.data,
    '--model',model,'--policy-file',cfg.quotaPolicyFile,'--check-reservations'];
  return pythonJson(cfg,args,'',signal,15000,(packet,code)=>{
    if (code === 2 && packet?.ok === false) {
      return {status: ['QUOTA_STORE_UNAVAILABLE','QUOTA_POLICY_UNAVAILABLE','VALIDATION'].includes(packet?.error) ?
        packet.error : 'PREVIEW_UNAVAILABLE'};
    }
    if (code !== 0 || packet?.ok !== true) throw new Error('INVALID_BRIDGE_RESPONSE');
    const result=packet.result;
    if (!result || Object.keys(result).sort().join() !== 'evaluatedAt,leaseEvaluation,migration,mode,nativeAuth,reasons,selectedAlias,state' ||
        !validMemoryTime(result.evaluatedAt) ||
        result.mode !== 'CACHE_PREVIEW_ONLY' || result.nativeAuth !== 'NOT_TESTED' || result.migration !== 'NOT_RUN' ||
        !['OBSERVED_ONLY','NO_LEASE_LEDGER'].includes(result.leaseEvaluation) ||
        !Array.isArray(result.reasons) || result.reasons.length > 30 ||
        result.reasons.some(row=>!row || Object.keys(row).sort().join() !== 'alias,cachedThrough,observedAt,reason' ||
          typeof row.alias !== 'string' || !ID.test(row.alias) || !POLICY_REASONS.has(row.reason) ||
          (row.observedAt !== null && (!validMemoryTime(row.observedAt) || row.observedAt > result.evaluatedAt)) ||
          (row.reason === 'ELIGIBLE' ? !validMemoryTime(row.observedAt) || !validMemoryTime(row.cachedThrough) ||
            row.cachedThrough < result.evaluatedAt || row.cachedThrough > row.observedAt + 120 : row.cachedThrough !== null)) ||
        new Set(result.reasons.map(row=>row.alias)).size !== result.reasons.length)
      throw new Error('INVALID_BRIDGE_RESPONSE');
    const first = result.reasons.find(row=>row.reason==='ELIGIBLE')?.alias ?? null;
    if (result.selectedAlias !== first || result.state !== (first ? 'SELECTED':'WAITING_FOR_ACCOUNT'))
      throw new Error('INVALID_BRIDGE_RESPONSE');
    return {status:'PREVIEW',model,...result};
  },[0,2]);
}

export function orcaHostReadiness(orca) {
  const methods = {'workspaceList':'workspace.list','agentList':'agents.list',
    'agentLaunch':'agent.launch','terminalFocus':'terminal.focus','workspaceContext':'workspace.readContext'};
  const supported = orca?.api?.major === 1 && Number.isSafeInteger(orca.api.minor) && orca.api.minor >= 10;
  const report = {api:supported ? 'COMPATIBLE_VERSION' : 'UNKNOWN_OR_TOO_OLD',scope:'DECLARATIONS_ONLY',
    desktop:'NOT_VERIFIED',runtimeIdentity:'NOT_VERIFIED',leadLaunch:'NOT_WIRED',leadFocus:'NOT_WIRED'};
  report.methods = Object.fromEntries(Object.entries(methods).map(([key,method]) => {
    if (!supported || typeof orca?.host?.has !== 'function') return [key,'UNKNOWN'];
    try {
      const available = orca.host.has(method);
      return [key,available === true ? 'EXPOSED' : available === false ? 'NOT_EXPOSED' : 'UNKNOWN'];
    } catch {
      return [key,'UNKNOWN'];
    }
  }));
  return report;
}

export function register(orca, cfg, {readLeadAuthority, readPeerObservation} = {}) {
  // Only trusted in-process host composition can supply this callback. The
  // packaged default has no authority source and never accepts one from UI/env.
  const leadController = typeof readLeadAuthority === 'function' ?
    createLocalLeadController(orca,cfg,async run=>{
      const value = await readLeadAuthority(run);
      return value?.owner === 'human' ? value : null;
    }) : null;
  const focusOffers = new Map();
  const launchOffers = new Map();
  const focusKey = /^[a-f0-9-]{36}$/;

  let queue = Promise.resolve();
  const serialize = operation => {
    const outcome = queue.then(operation);
    queue = outcome.catch(() => undefined);
    return outcome;
  };
  async function list(key = KEY) {
    const data = await orca.storage.get(key);
    return Array.isArray(data) ? data.filter(run => typeof run === 'string' && ID.test(run)) : [];
  }
  async function pendingCreate() {
    const row = await orca.storage.get(CREATE_KEY);
    if (row == null) return null;
    if (!row || !['objective,run','objective,run,storeInstance'].includes(Object.keys(row).sort().join()) ||
        (Object.hasOwn(row,'storeInstance') && !validStoreInstance(row.storeInstance)) || typeof row.run !== 'string' || !ID.test(row.run) ||
        typeof row.objective !== 'string' || !row.objective.trim() || row.objective.length > 4096) {
      throw new Error('INVALID_RUN_INTENT');
    }
    return row;
  }
  async function runCreationProof(pending, signal) {
    const proof = await bridge(cfg,pending.run,'RunCreationState',{objective:pending.objective},signal);
    if (proof?.run !== pending.run || !validStoreInstance(proof.storeInstance) ||
        !['PRESENT','ABSENT'].includes(proof.status)) throw new Error('UNVERIFIED_RUN');
    return proof;
  }
  const taskIntentKey = run => 'portable.task-submit.v2.' + run;
  async function ownerStoreSnapshot(run, purpose, signal) {
    const value = await bridge(cfg,run,'OwnerSnapshot',purpose,signal);
    if (value.stream !== 'run/' + run || typeof value.storeInstance !== 'string' ||
        !/^[a-f0-9]{32}$/.test(value.storeInstance)) throw new Error('STORE_INSTANCE_UNVERIFIED');
    return value;
  }
  function validFocusSelection(input) {
    return input && typeof input.run === 'string' && ID.test(input.run) &&
      Number.isSafeInteger(input.generation) && input.generation > 0 &&
      typeof input.storeInstance === 'string' && /^[a-f0-9]{32}$/.test(input.storeInstance);
  }
  async function currentLeadSelection(scope, ctx) {
    checkContext(ctx);
    const snapshot = await ownerStoreSnapshot(scope.run,{stopPreflight:true},ctx.signal);
    checkContext(ctx);
    return snapshot.storeInstance === scope.storeInstance && snapshot.generation === scope.generation &&
      (scope.sequence === undefined || snapshot.sequence === scope.sequence) &&
      !snapshot.state.stopped && !snapshot.state.completed;
  }
  async function taskContext(run, signal, expectedInstance = undefined) {
    const snapshot = await ownerStoreSnapshot(run,{taskSubmission:true},signal);
    if (expectedInstance !== undefined && snapshot.storeInstance !== expectedInstance)
      throw new Error('STORE_INSTANCE_CHANGED');
    return snapshot;
  }
  function taskPayload(input) {
    if (!input || Object.keys(input).sort().join() !== 'criteria,goal,output,paths,requestId,run,scope' ||
        typeof input.requestId !== 'string' || !/^[a-f0-9-]{36}$/.test(input.requestId) ||
        typeof input.run !== 'string' || !ID.test(input.run)) throw new Error('SCOPE_DENIED');
    if (![input.goal,input.scope,input.output].every(value => validTaskText(value,4096)) ||
        !Array.isArray(input.criteria) || input.criteria.length < 1 || input.criteria.length > 100 ||
        !input.criteria.every(value=>validTaskText(value,512)) || new Set(input.criteria).size!==input.criteria.length ||
        !Array.isArray(input.paths) || input.paths.length > 16 ||
        !input.paths.every(path => validTaskText(path,1024) && !/[\x00-\x1f]/.test(path))) throw new Error('INVALID_DRAFT');
    const task = {requestId:input.requestId,goal:input.goal,scope:input.scope,output:input.output,
      criteria:[...input.criteria],paths:[...input.paths]};
    if (Buffer.byteLength(JSON.stringify(task)) > 61 * 1024) throw new Error('TOO_LARGE');
    return task;
  }
  async function taskIntent(run,instance) {
    const row = await orca.storage.get(taskIntentKey(run));
    if (row == null) return null;
    if (row.storeInstance !== instance) throw new Error('STORE_INSTANCE_CHANGED');
    if (row.intent?.run !== run) throw new Error('INVALID_TASK_INTENT');
    return {run,...taskPayload(row.intent)};
  }
  function observedTask(snapshot, task) {
    const requests = snapshot.state.taskRequests ?? {};
    if (!Object.hasOwn(requests, task.requestId)) return false;
    const last = requests[task.requestId];
    if (!['goal','scope','output','criteria','paths'].every(key =>
      JSON.stringify(last[key]) === JSON.stringify(task[key]))) throw new Error('TASK_INTENT_CONFLICT');
    return true;
  }
  const validBotGoal = value => typeof value === 'string' && value.trim().length > 0 && Array.from(value).length <= 4096;
  const validBotBudget = value => Number.isInteger(value) && value >= 0 && value <= 10000;
  async function pendingBotCreate() {
    const row = await orca.storage.get(BOT_CREATE_KEY);
    if (row == null) return null;
    const fields = Object.keys(row).sort().join();
    if (!['bot,budget,objective','bot,budget,objective,storeInstance'].includes(fields) ||
        (Object.hasOwn(row,'storeInstance') && !validStoreInstance(row.storeInstance)) || typeof row.bot !== 'string' ||
        !ID.test(row.bot) || !validBotGoal(row.objective) || !validBotBudget(row.budget)) {
      throw new Error('INVALID_BOT_INTENT');
    }
    return row;
  }
  async function confirmBot(pending, signal) {
    if (!validStoreInstance(pending.storeInstance)) throw new Error('BOT_INTENT_STORE_CHANGED');
    const receipt = await bridge(cfg, pending.bot, 'BotCreate',
      {objective:pending.objective,budget:pending.budget,storeInstance:pending.storeInstance}, signal);
    if (receipt?.botId !== pending.bot || receipt.epoch !== 1 || receipt.state !== 'SLEEPING') {
      throw new Error('UNVERIFIED_BOT');
    }
    return receipt;
  }
  async function botCreationProof(pending, signal) {
    const proof = await bridge(cfg,pending.bot,'BotCreationState',
      {objective:pending.objective,budget:pending.budget},signal);
    if (proof?.botId !== pending.bot || !validStoreInstance(proof.storeInstance) ||
        !['PRESENT','ABSENT'].includes(proof.status)) throw new Error('UNVERIFIED_BOT');
    return proof;
  }
  async function schedulePlan(input, ctx, save) {
    checkContext(ctx);
    const keys = save ? 'bot,hour,minute,missed,plan,storeInstance,timezone,triggerId' : 'bot,hour,minute,missed,storeInstance,timezone,triggerId';
    if (!input || Object.keys(input).sort().join() !== keys || !validStoreInstance(input.storeInstance) ||
        typeof input.triggerId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(input.triggerId) ||
        typeof input.timezone !== 'string' || input.timezone.length < 1 || input.timezone.length > 128 ||
        !Number.isSafeInteger(input.hour) || input.hour < 0 || input.hour > 23 ||
        !Number.isSafeInteger(input.minute) || input.minute < 0 || input.minute > 59 ||
        !['skip','coalesce','catch-up'].includes(input.missed) ||
        (save && (typeof input.plan !== 'string' || !/^[a-f0-9]{64}$/.test(input.plan))) ||
        !(await list(BOTS_KEY)).includes(input.bot)) throw new Error('SCOPE_DENIED');
    const {bot, ...body} = input;
    return bridge(cfg, bot, save ? 'BotScheduleSave' : 'BotSchedulePreview', body, ctx.signal);
  }
  async function health(context) {
    checkContext(context);
    const configured = [cfg.python, cfg.source, cfg.data].every(p => typeof p === 'string' && isAbsolute(p));
    if (!configured) return {registered: true, backend: 'unconfigured'};
    try {
      const [python, source, data] = await Promise.all([stat(cfg.python), stat(resolve(cfg.source, 'dreaming_slp', 'bridge.py')), stat(cfg.data)]);
      if (!python.isFile() || !source.isFile() || !data.isDirectory()) return {registered: true, backend: 'unavailable'};
      return await pythonJson(cfg, [...PYTHON_FLAGS, '-m', 'dreaming_slp.bridge', '--protocol-info'], '', context.signal, 5000, reply => {
        if (!reply || Object.keys(reply).sort().join() !== 'component,schemaVersion' ||
            reply.component !== 'dreaming-slp-bridge' || reply.schemaVersion !== 1) throw new Error('INVALID_BRIDGE_RESPONSE');
        return {registered: true, backend: 'protocol-ready'};
      });
    } catch {return {registered: true, backend: 'unavailable'};}
  }
  const readMemory = (operation,key,validate) => async (input,ctx) => {
    checkContext(ctx);
    const fields = input ? Object.keys(input).sort().join() : '';
    if (![`bot,${key},storeInstance`,`asOf,bot,${key},storeInstance`].includes(fields) ||
        !validate(input[key]) || !validStoreInstance(input.storeInstance) ||
        (Object.hasOwn(input,'asOf') && !validMemoryTime(input.asOf)) ||
        !(await list(BOTS_KEY)).includes(input.bot)) throw new Error('SCOPE_DENIED');
    const {bot,...body}=input;
    checkContext(ctx);
    const result = await bridge(cfg,bot,operation,body,ctx.signal);
    checkContext(ctx);
    if (result?.storeInstance !== input.storeInstance) throw new Error('INVALID_BRIDGE_RESPONSE');
    return result;
  };


  return [
    orca.panels.handle('dreaming.activityFilter', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Array.isArray(input) || typeof input !== 'object' || Object.keys(input).length)
        throw new Error('VALIDATION');
      const saved = await orca.storage.get(ACTIVITY_PREF_KEY);
      checkContext(ctx);
      return {mode:ACTIVITY_FILTERS.has(saved) ? saved : 'all'};
    }),
    orca.panels.handle('dreaming.setActivityFilter', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).join() !== 'mode' || !ACTIVITY_FILTERS.has(input.mode))
        throw new Error('VALIDATION');
      await orca.storage.set(ACTIVITY_PREF_KEY,input.mode);
      checkContext(ctx);
      if (await orca.storage.get(ACTIVITY_PREF_KEY) !== input.mode) throw new Error('PREFERENCE_NOT_CONFIRMED');
      checkContext(ctx);
      return {mode:input.mode};
    })),
    orca.panels.handle('dreaming.reducedMotion', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Array.isArray(input) || typeof input !== 'object' || Object.keys(input).length)
        throw new Error('VALIDATION');
      const saved = await orca.storage.get(MOTION_PREF_KEY);
      checkContext(ctx);
      return {enabled:saved !== false};
    }),
    orca.panels.handle('dreaming.setReducedMotion', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).join() !== 'enabled' || typeof input.enabled !== 'boolean')
        throw new Error('VALIDATION');
      await orca.storage.set(MOTION_PREF_KEY,input.enabled);
      checkContext(ctx);
      if (await orca.storage.get(MOTION_PREF_KEY) !== input.enabled) throw new Error('PREFERENCE_NOT_CONFIRMED');
      checkContext(ctx);
      return {enabled:input.enabled};
    })),
    orca.panels.handle('dreaming.health', (_, ctx) => health(ctx)),
    orca.panels.handle('dreaming.orcaHostReadiness', (input, ctx) => {
      checkContext(ctx);
      if (!input || Array.isArray(input) || typeof input !== 'object' || Object.keys(input).length)
        throw new Error('VALIDATION');
      return orcaHostReadiness(orca);
    }),
    orca.panels.handle('dreaming.quotaPolicyPreview', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).join() !== 'model' || typeof input.model !== 'string' ||
          !MODEL_NAME.test(input.model)) throw new Error('VALIDATION');
      const result = await previewAccountPolicy(cfg,input.model,ctx.signal);
      checkContext(ctx);
      return result;
    }),
    orca.panels.handle('dreaming.quotaOverview', async (input, ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).length) throw new Error('VALIDATION');
      return bridge(cfg,'human','QuotaOverview',{},ctx.signal);
    }),
    orca.panels.handle('dreaming.providerDiagnostics', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Array.isArray(input) || typeof input !== 'object' || Object.keys(input).length) throw new Error('VALIDATION');
      const probe = await probeCodex(cfg,ctx.signal);
      return providerDiagnostics(probe, Math.floor(Date.now()/1000));
    })),
    orca.panels.handle('dreaming.taskSkillPins', async (input,ctx) => {
      checkContext(ctx);
      const fields = input ? Object.keys(input).sort().join() : '';
      const base = 'attempt,generation,run,sequence,storeInstance,taskId';
      const verifying = fields === base+',verifyDigest,verifySkill';
      if (!input || (!verifying && fields !== base) || typeof input.run !== 'string' || !ID.test(input.run) ||
          typeof input.taskId !== 'string' || !ID.test(input.taskId) ||
          typeof input.storeInstance !== 'string' || !/^[a-f0-9]{32}$/.test(input.storeInstance) ||
          !Number.isSafeInteger(input.attempt) || input.attempt < 0 ||
          !['generation','sequence'].every(key=>Number.isSafeInteger(input[key]) && input[key] > 0) ||
          (verifying && (typeof input.verifySkill !== 'string' || /\s/.test(input.verifySkill) ||
            !/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(input.verifySkill) ||
            typeof input.verifyDigest !== 'string' || !/^[a-f0-9]{64}$/.test(input.verifyDigest))))
        throw new Error('VALIDATION');
      const {run,...body}=input;
      const result=await bridge(cfg,run,'InspectTaskSkillPins',body,ctx.signal);
      checkContext(ctx);
      if (result?.run !== run || Object.keys(body).some(key=>result[key] !== body[key]) ||
          !Array.isArray(result.skills) || result.skills.length > 16) throw new Error('INVALID_BRIDGE_RESPONSE');
      return result;
    }),
    orca.panels.handle('dreaming.readRoleProfiles', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).join() !== 'run' || typeof input.run !== 'string' || !ID.test(input.run))
        throw new Error('VALIDATION');
      const result = await bridge(cfg,input.run,'ReadRoleProfiles',{},ctx.signal);
      checkContext(ctx);
      return result;
    }),
    orca.panels.handle('dreaming.saveRoleProfile', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'effort,generation,model,revision,role,run,storeInstance' ||
          typeof input.run !== 'string' || !ID.test(input.run) ||
          (!(input.model === null && input.effort === null) &&
            (typeof input.model !== 'string' || !MODEL_NAME.test(input.model) || /\s/.test(input.model) ||
              typeof input.effort !== 'string' || !MODEL_EFFORT.test(input.effort) || /\s/.test(input.effort))) ||
          !['lead','supervisor','peer'].includes(input.role) ||
          typeof input.storeInstance !== 'string' || !/^[a-f0-9]{32}$/.test(input.storeInstance) ||
          !Number.isSafeInteger(input.generation) || input.generation < 1 ||
          !Number.isSafeInteger(input.revision) || input.revision < 0) throw new Error('VALIDATION');
      const {run,...body}=input;
      const result = await bridge(cfg,run,'SaveRoleProfile',body,ctx.signal);
      checkContext(ctx);
      return result;
    }),
    orca.panels.handle('dreaming.codexModelOptions', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Array.isArray(input) || typeof input !== 'object' || Object.keys(input).length) throw new Error('VALIDATION');
      const probe = await probeCodex(cfg,ctx.signal,{catalogOnly:true});
      checkContext(ctx);
      return {source:'LOCAL_OFFLINE_CATALOG',status:probe.models ? 'OBSERVED' :
        probe.transport === 'unconfigured' ? 'NOT_CONFIGURED' : 'UNCONFIRMED',
        models:probe.models ?? [],accountAvailability:'NOT_TESTED',execution:'NOT_TESTED'};
    }),
    orca.panels.handle('dreaming.providerProbe', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).join() !== 'provider' || input.provider !== 'codex') throw new Error('VALIDATION');
      return probeCodex(cfg,ctx.signal);
    })),
    orca.panels.handle('dreaming.runs', (_, ctx) => {checkContext(ctx); return list();}),
    orca.panels.handle('dreaming.pendingCreate', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).length) throw new Error('VALIDATION');
      const pending = await pendingCreate();
      if (!pending) return null;
      const {storeInstance,...draft} = pending;
      const proof = await runCreationProof(pending,ctx.signal).catch(() => null);
      return {...draft,recovery:!proof ? 'UNKNOWN' : storeInstance === proof.storeInstance ? 'SAME_STORE' : 'REPLACED_STORE'};
    })),
    orca.panels.handle('dreaming.create', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).join() !== 'objective' || typeof input.objective !== 'string' ||
          input.objective.trim().length === 0 || input.objective.length > 4096) throw new Error('VALIDATION');
      const current = await list();
      let pending = await pendingCreate();
      if (pending && pending.objective !== input.objective) throw new Error('RUN_INTENT_PENDING');
      if (!pending) {
        if (current.length >= 500) throw new Error('CAPACITY');
        const run = randomUUID();
        const scope = await bridge(cfg,run,'RunStoreContext',{},ctx.signal);
        if (!validStoreInstance(scope?.storeInstance)) throw new Error('UNVERIFIED_RUN');
        checkContext(ctx);
        pending = {run,objective:input.objective,storeInstance:scope.storeInstance};
        await orca.storage.set(CREATE_KEY,pending);
      }
      const {run,objective,storeInstance} = pending;
      if (!validStoreInstance(storeInstance)) throw new Error('RUN_INTENT_STORE_CHANGED');
      if (!current.includes(run) && current.length >= 500) throw new Error('CAPACITY');
      const receipt = await bridge(cfg,run,'OwnerCreateRun',{objective,storeInstance},ctx.signal);
      if (receipt?.stream !== 'run/'+run || receipt.sequence !== 1 || receipt.generation !== 1)
        throw new Error('UNVERIFIED_RUN');
      checkContext(ctx);
      if (!current.includes(run)) await orca.storage.set(KEY,[...current,run]);
      return run;
    })),
    orca.panels.handle('dreaming.ackCreate', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).join() !== 'run' || typeof input.run !== 'string' || !ID.test(input.run)) {
        throw new Error('VALIDATION');
      }
      const pending = await pendingCreate();
      if (!pending || pending.run !== input.run || !(await list()).includes(pending.run)) return false;
      const proof = await runCreationProof(pending,ctx.signal);
      if (proof.storeInstance !== pending.storeInstance) throw new Error('RUN_INTENT_STORE_CHANGED');
      if (proof.status !== 'PRESENT') throw new Error('UNVERIFIED_RUN');
      checkContext(ctx);
      await orca.storage.set(CREATE_KEY,null);
      return true;
    })),
    orca.panels.handle('dreaming.reconcileRunCreate', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      const pending = await pendingCreate();
      if (!input || Object.keys(input).join() !== 'run' || !pending || input.run !== pending.run)
        throw new Error('SCOPE_DENIED');
      const proof = await runCreationProof(pending,ctx.signal);
      if (proof.storeInstance === pending.storeInstance) throw new Error('RUN_INTENT_SAME_STORE');
      const ids = await list();
      checkContext(ctx);
      if (proof.status === 'PRESENT' && !ids.includes(pending.run)) {
        if (ids.length >= 500) throw new Error('CAPACITY');
        await orca.storage.set(KEY,[...ids,pending.run]);
      }
      await orca.storage.set(CREATE_KEY,null);
      return {run:pending.run,status:proof.status};
    })),
    orca.panels.handle('dreaming.lastOpenRun', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).length) throw new Error('VALIDATION');
      const row = await orca.storage.get(RUN_PREF_KEY);
      if (!row || Object.keys(row).sort().join() !== 'run,storeInstance' ||
          !validStoreInstance(row.storeInstance) || !(await list()).includes(row.run)) return null;
      return {run:row.run,storeInstance:row.storeInstance};
    })),
    orca.panels.handle('dreaming.rememberOpenRun', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'run,storeInstance' ||
          !validStoreInstance(input.storeInstance) || !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const {run,storeInstance} = input;
      const snapshot=await ownerStoreSnapshot(run,{storeInstance},ctx.signal);
      checkContext(ctx);
      if (snapshot.storeInstance !== storeInstance) throw new Error('STORE_INSTANCE_CHANGED');
      await orca.storage.set(RUN_PREF_KEY,{run,storeInstance});
      checkContext(ctx);
      const saved = await orca.storage.get(RUN_PREF_KEY);
      checkContext(ctx);
      if (!saved || Object.keys(saved).sort().join() !== 'run,storeInstance' ||
          saved.run !== run || saved.storeInstance !== storeInstance) throw new Error('RUN_PREFERENCE_UNCONFIRMED');
      return {run,storeInstance};
    })),
    orca.panels.handle('dreaming.snapshot', async (input, ctx) => {
      checkContext(ctx);
      const keys = input ? Object.keys(input).sort().join() : '';
      if (!['run','run,storeInstance'].includes(keys) ||
          (keys !== 'run' && !validStoreInstance(input.storeInstance)) || !(await list()).includes(input.run))
        throw new Error('SCOPE_DENIED');
      return ownerStoreSnapshot(input.run,keys==='run' ? {stopPreflight:true} : {storeInstance:input.storeInstance},ctx.signal);
    }),
    orca.panels.handle('dreaming.prepareLeadLaunch', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!validFocusSelection(input) || Object.keys(input).sort().join() !== 'generation,run,sequence,storeInstance' ||
          !Number.isSafeInteger(input.sequence) || input.sequence < 1 || !(await list()).includes(input.run))
        throw new Error('SCOPE_DENIED');
      const scope = Object.freeze({...input});
      launchOffers.delete(scope.run);
      if (!await currentLeadSelection(scope,ctx)) return {status:'SELECTION_CHANGED'};
      if (!leadController) return {status:'HOST_UNCONFIGURED'};
      const readiness = orcaHostReadiness(orca);
      if (!['workspaceList','agentList','agentLaunch'].every(key=>readiness.methods[key]==='EXPOSED'))
        return {status:'HOST_INCOMPATIBLE'};
      let actionContext = ctx;
      const offer = await leadController.prepareLaunch(scope.run,()=>currentLeadSelection(scope,actionContext));
      if (!offer) return {status:'LEAD_UNVERIFIED'};
      if (!await currentLeadSelection(scope,ctx)) return {status:'SELECTION_CHANGED'};
      if (launchOffers.size >= 32) launchOffers.delete(launchOffers.keys().next().value);
      const token = randomUUID();
      launchOffers.set(scope.run,{scope,token,deadline:performance.now()+60000,
        use: clickContext => { actionContext=clickContext; return offer(); }});
      return {status:'READY', token};
    })),
    orca.panels.handle('dreaming.launchLead', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!validFocusSelection(input) || Object.keys(input).sort().join() !== 'generation,run,sequence,storeInstance,token' ||
          !Number.isSafeInteger(input.sequence) || input.sequence < 1 || typeof input.token !== 'string' ||
          !focusKey.test(input.token) || !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const offer = launchOffers.get(input.run);
      if (!offer || offer.token !== input.token ||
          !['generation','sequence','storeInstance'].every(key=>offer.scope[key]===input[key]))
        return {status:'OFFER_UNAVAILABLE'};
      launchOffers.delete(input.run);
      if (offer.deadline <= performance.now() || !await currentLeadSelection(offer.scope,ctx))
        return {status:'OFFER_UNAVAILABLE'};
      return offer.use(ctx);
    })),
    orca.panels.handle('dreaming.leadFocusStatus', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!validFocusSelection(input) || Object.keys(input).sort().join() !== 'generation,run,storeInstance' ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const scope = Object.freeze({...input});
      focusOffers.delete(scope.run);
      const current = () => currentLeadSelection(scope,ctx);
      if (!await current()) return {status:'SELECTION_CHANGED'};
      if (!leadController) return {status:'HOST_UNCONFIGURED'};
      const check = orcaHostReadiness(orca);
      if (!['workspaceList','agentList','terminalFocus','workspaceContext'].every(key=>check.methods[key]==='EXPOSED'))
        return {status:'HOST_INCOMPATIBLE'};
      // Capture only the verified binding and selection, never a mutable
      // renderer-provided native ID. Rebind cancellation to the click below.
      let actionContext = ctx;
      const offer = await leadController.prepareFocus(scope.run,()=>currentLeadSelection(scope,actionContext));
      if (!offer) return {status:'LEAD_UNVERIFIED'};
      if (!await current()) return {status:'SELECTION_CHANGED'};
      if (focusOffers.size >= 32) focusOffers.delete(focusOffers.keys().next().value);
      const token = randomUUID();
      focusOffers.set(scope.run,{scope,token,deadline:performance.now()+60000,
        use: clickContext => { actionContext=clickContext; return offer(); }});
      return {status:'BOUND', token};
    })),
    orca.panels.handle('dreaming.focusLead', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!validFocusSelection(input) || Object.keys(input).sort().join() !== 'generation,run,storeInstance,token' ||
          typeof input.token !== 'string' || !focusKey.test(input.token) ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const offer = focusOffers.get(input.run);
      if (!offer || offer.token !== input.token || offer.scope.generation !== input.generation ||
          offer.scope.storeInstance !== input.storeInstance) return {status:'OFFER_UNAVAILABLE'};
      focusOffers.delete(input.run);
      if (offer.deadline <= performance.now() || !await currentLeadSelection(offer.scope,ctx))
        return {status:'OFFER_UNAVAILABLE'};
      return offer.use(ctx);
    })),
    orca.panels.handle('dreaming.goalStatus', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'generation,run,sequence,storeInstance' ||
          !validStoreInstance(input.storeInstance) || !Number.isSafeInteger(input.generation) || input.generation < 1 ||
          !Number.isSafeInteger(input.sequence) || input.sequence < 1 || !(await list()).includes(input.run))
        throw new Error('SCOPE_DENIED');
      const {run,...scope}=input;
      const result = await bridge(cfg,run,'OwnerGoalStatus',scope,ctx.signal);
      if (result?.run !== run || Object.keys(scope).some(key=>result[key]!==scope[key]))
        throw new Error('INVALID_BRIDGE_RESPONSE');
      return result;
    }),
    orca.panels.handle('dreaming.browserControlOverview', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'generation,run,sequence,storeInstance' ||
          typeof input.run !== 'string' || !ID.test(input.run) || !validStoreInstance(input.storeInstance) ||
          !['sequence','generation'].every(key=>Number.isSafeInteger(input[key]) && input[key]>0) ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const {run,...scope} = input;
      const result = await bridge(cfg,run,'OwnerBrowserControlOverview',scope,ctx.signal);
      checkContext(ctx);
      if (!result || Object.keys(result).sort().join() !==
          'assignedActor,generation,nativeProcess,ownerTakeover,pluginRegistry,run,sequence,source,state,storeInstance' ||
          result.run !== run || Object.keys(scope).some(key=>result[key]!==scope[key]) ||
          result.source !== 'RECORDED_CONTROL_ONLY' || result.nativeProcess !== 'NOT_TESTED' ||
          (result.pluginRegistry !== null && (!result.pluginRegistry ||
            Object.keys(result.pluginRegistry).sort().join() !== 'active,backend,candidate,epoch' ||
            result.pluginRegistry.backend !== 'NOT_PROBED' ||
            !Number.isSafeInteger(result.pluginRegistry.epoch) || result.pluginRegistry.epoch < 0 ||
            ![result.pluginRegistry.active,result.pluginRegistry.candidate].every(entry =>
              entry === null || (entry && Object.keys(entry).sort().join() === 'blockedDependencies,registry' &&
                Array.isArray(entry.blockedDependencies) && entry.blockedDependencies.length <= 100 &&
                entry.blockedDependencies.every(dep => typeof dep === 'string' && /^[a-z][a-z0-9.-]{0,79}$/.test(dep)) &&
                entry.registry === (entry.blockedDependencies.length ? 'DEPENDENCIES_UNAVAILABLE' : 'DEPENDENCIES_READY'))))) ||
          !['RECORDED','NOT_CONFIGURED'].includes(result.state) ||
          !['assignedActor','ownerTakeover'].every(key=>Number.isSafeInteger(result[key]) && result[key]>=0) ||
          (result.state === 'NOT_CONFIGURED' && (result.assignedActor || result.ownerTakeover)))
        throw new Error('INVALID_BRIDGE_RESPONSE');
      return result;
    }),
    orca.panels.handle('dreaming.peerActivity', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'attempt,generation,peer,run,sequence,storeInstance,taskId' ||
          !['run','taskId','peer'].every(key=>typeof input[key] === 'string' && ID.test(input[key])) ||
          !['attempt','generation','sequence'].every(key=>Number.isSafeInteger(input[key]) && input[key]>0) ||
          !validStoreInstance(input.storeInstance) || !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const {run,...scope}=input;
      const request=Object.freeze({run,...scope});
      async function ownerRead() {
        const view=await bridge(cfg,run,'OwnerPeerActivity',scope,ctx.signal);
        checkContext(ctx);
        if (peerActivityObservation(view,request) === null) throw new Error('INVALID_BRIDGE_RESPONSE');
        return view;
      }
      const base=await ownerRead();
      // As for Lead authority, only trusted in-process composition can provide
      // this observer. It cannot be selected by a setting or panel argument.
      if (typeof readPeerObservation !== 'function') return base;
      const snapshot=await ownerStoreSnapshot(run,{storeInstance:scope.storeInstance},ctx.signal);
      checkContext(ctx);
      if (snapshot.sequence!==scope.sequence || snapshot.generation!==scope.generation)
        throw new Error('STALE_ACTIVITY_TARGET');
      const task=Object.hasOwn(snapshot.state.tasks,scope.taskId) ? snapshot.state.tasks[scope.taskId] : null;
      if (!task || task.attempt!==scope.attempt || task.peer!==scope.peer)
        throw new Error('STALE_ACTIVITY_TARGET');
      if (snapshot.state.stopped || snapshot.state.completed ||
          !['IN_PROGRESS','REVIEWING'].includes(task.status) || !task.binding) return base;
      let observation=null, timer;
      const abort=new AbortController();
      const cancel=()=>abort.abort();
      ctx.signal?.addEventListener('abort',cancel,{once:true});
      if (ctx.signal?.aborted) cancel();
      try {
        observation=await Promise.race([
          Promise.resolve().then(()=>abort.signal.aborted ? null : readPeerObservation(request,{signal:abort.signal})),
          new Promise(resolve=>{timer=setTimeout(()=>{abort.abort();resolve(null)},5000)}),
        ]);
      } catch {
        // A failed observer cannot establish stopped, running or idle.
      } finally {
        clearTimeout(timer);
        ctx.signal?.removeEventListener('abort',cancel);
      }
      const current=await ownerRead();
      const label=peerActivityObservation(observation,request);
      if (label!=='RUNNING' && label!=='IDLE') return current;
      return {...request,nativeActivity:{status:label==='RUNNING' ? 'running' : 'idle',
        activeTurn:label==='RUNNING' ? 'reported_active' : 'reported_none',
        source:'TRUSTED_HOST_OBSERVATION',stopProof:'NOT_TESTED'}};
    }),
    orca.panels.handle('dreaming.supervisorHistory', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'generation,run,sequence,storeInstance' ||
          typeof input.run !== 'string' || !ID.test(input.run) || !validStoreInstance(input.storeInstance) ||
          !['sequence','generation'].every(key=>Number.isSafeInteger(input[key]) && input[key]>0) ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const {run,...scope}=input;
      const result=await bridge(cfg,run,'OwnerSupervisorHistory',scope,ctx.signal);
      checkContext(ctx);
      const role = value => typeof value === 'string' && !/\s/.test(value) && ID.test(value);
      if (!result || Object.keys(result).sort().join() !== 'currentSupervisor,events,generation,more,run,sequence,storeInstance' ||
          result.run !== run || Object.keys(scope).some(key=>result[key]!==scope[key]) ||
          !role(result.currentSupervisor) || typeof result.more !== 'boolean' ||
          !Array.isArray(result.events) || result.events.length>10 || (result.more && result.events.length!==10)) {
        throw new Error('INVALID_BRIDGE_RESPONSE');
      }
      let current=result.currentSupervisor, last=scope.sequence+1;
      for (const event of result.events) {
        if (!event || Object.keys(event).sort().join()!=='changedBy,previous,reason,recordedAt,sequence,supervisor' ||
            !role(event.previous) || !role(event.changedBy) || event.supervisor!==current ||
            event.previous===event.supervisor || !Number.isSafeInteger(event.sequence) ||
            event.sequence<1 || event.sequence>=last || typeof event.reason!=='string' ||
            !event.reason.trim() || Array.from(event.reason).length>240 || /[\x00-\x1f\x7f]/.test(event.reason) ||
            !Number.isSafeInteger(event.recordedAt) || event.recordedAt<=0 || event.recordedAt>253402300799)
          throw new Error('INVALID_BRIDGE_RESPONSE');
        current=event.previous;
        last=event.sequence;
      }
      return result;
    }),
    orca.panels.handle('dreaming.attemptTimeline', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'attempt,run,storeInstance,taskId' || !validStoreInstance(input.storeInstance) ||
          typeof input.taskId !== 'string' || !ID.test(input.taskId) ||
          !Number.isSafeInteger(input.attempt) || input.attempt < 1 ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const result = await bridge(cfg,input.run,'OwnerAttemptTimeline',
        {taskId:input.taskId,attempt:input.attempt,storeInstance:input.storeInstance},ctx.signal);
      const operations = result?.currentUncertainOperations;
      const candidateBound = ['REVIEW_BOUND','ACCEPTANCE_BOUND'].includes(result?.candidateEvidence);
      if (result?.run !== input.run || result.taskId !== input.taskId || result.attempt !== input.attempt ||
          result.storeInstance !== input.storeInstance ||
          (candidateBound ? (typeof result.candidateDigest !== 'string' ||
             result.candidateDigest.length !== 64 || !/^[a-f0-9]{64}$/.test(result.candidateDigest)) :
             result.candidateDigest !== null) ||
          (result.candidateGitCommit !== null && (!candidateBound ||
             typeof result.candidateGitCommit !== 'string' || !/^[a-f0-9]{40}(?:[a-f0-9]{24})?$/.test(result.candidateGitCommit) ||
             createHash('sha256').update('dreaming-slp:git-commit:v1\0').update(result.candidateGitCommit)
              .digest('hex') !== result.candidateDigest)) ||
          !['UNRECORDED','LEGACY_UNVERIFIED','CONFLICT','REVIEW_BOUND','ACCEPTANCE_BOUND'].includes(result.candidateEvidence) ||
          !Number.isSafeInteger(result.through) || !Number.isSafeInteger(result.generation) || result.generation < 1 ||
          (result.currentSkillBlock !== null && !SKILL_BLOCKS.has(result.currentSkillBlock)) ||
          !validMigrationCounts(result.migrationOutcomes) ||
          !Array.isArray(result.events) || result.events.some(row => !row ||
            (Object.hasOwn(row,'loadedSkills') && (row.event !== 'ConfirmNativeBinding' ||
              !Array.isArray(row.loadedSkills) || !row.loadedSkills.length || row.loadedSkills.length > 16 ||
              row.loadedSkills.some(skill => !skill || Object.keys(skill).sort().join() !== 'digest,id' ||
                typeof skill.id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(skill.id) ||
                typeof skill.digest !== 'string' || !/^[a-f0-9]{64}$/.test(skill.digest)) ||
              new Set(row.loadedSkills.map(skill => skill.id)).size !== row.loadedSkills.length))) ||
          (operations !== null && (!Array.isArray(operations) || operations.length > 3 ||
           operations.some(value => !['launch','revise','stop-peer'].includes(value)) ||
           new Set(operations).size !== operations.length))) throw new Error('INVALID_BRIDGE_RESPONSE');
      return result;
    }),
    orca.panels.handle('dreaming.runboxPreflight', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'run,storeInstance,tier' ||
          !validStoreInstance(input.storeInstance) || !RUNBOX_TIERS.has(input.tier) ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const result = await bridge(cfg,input.run,'OwnerRunboxPreflight',
        {storeInstance:input.storeInstance,tier:input.tier},ctx.signal);
      checkContext(ctx);
      const worktree = ['NOT_CONFIGURED','HOST_PATHS_UNVERIFIED','GIT_UNVERIFIED','WORKTREE_LAYOUT_VERIFIED'];
      if (!result || Object.keys(result).sort().join() !==
            'backend,generation,processIsolation,requestedTier,run,sequence,status,storeInstance' ||
          result.run !== input.run || result.storeInstance !== input.storeInstance ||
          result.requestedTier !== input.tier || result.backend !== 'worktree' || result.processIsolation !== false ||
          !(input.tier === 'worktree' ? worktree : ['TIER_UNSUPPORTED']).includes(result.status) ||
          ![result.generation,result.sequence].every(value=>Number.isSafeInteger(value) && value>0))
        throw new Error('INVALID_BRIDGE_RESPONSE');
      return result;
    }),
    orca.panels.handle('dreaming.worktreeChanges', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'attempt,generation,run,sequence,storeInstance,taskId' ||
          !validStoreInstance(input.storeInstance) ||
          !['attempt','generation','sequence'].every(key=>Number.isSafeInteger(input[key]) && input[key]>0) ||
          typeof input.taskId !== 'string' || !ID.test(input.taskId) ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const {run,...body} = input;
      const result = await bridge(cfg,run,'WorktreeChanges',body,ctx.signal);
      checkContext(ctx);
      if (!result || Object.keys(input).some(key=>input[key]!==result[key]) ||
          Object.keys(result).sort().join() !== 'attempt,committed,generation,pending,run,sequence,storeInstance,taskId' ||
          !Array.isArray(result.pending) || !Array.isArray(result.committed)) throw new Error('INVALID_BRIDGE_RESPONSE');
      return result;
    }),
    orca.panels.handle('dreaming.worktreeRetention', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'attempt,generation,run,sequence,storeInstance,taskId' ||
          !validStoreInstance(input.storeInstance) ||
          !['attempt','generation','sequence'].every(key=>Number.isSafeInteger(input[key]) && input[key]>0) ||
          typeof input.taskId !== 'string' || !ID.test(input.taskId) ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const {run,...body} = input;
      const result = await bridge(cfg,run,'WorktreeRetention',body,ctx.signal);
      checkContext(ctx);
      const reasons = new Map([
        ['retained',new Set(['worktree_operation_active_or_uncertain','worktree_head_changed',
          'worktree_files_present','worktree_index_state_unverified'])],
        ['present',new Set(['no_checkout_changes_observed'])],
        ['unverified',new Set(['reconciliation_required'])],
        ['released',new Set(['data_preserved_by_policy'])],
      ]);
      if (!result || Object.keys(input).some(key=>input[key]!==result[key]) ||
          Object.keys(result).sort().join() !== 'attempt,generation,reason,run,sequence,status,storeInstance,taskId' ||
          !reasons.get(result.status)?.has(result.reason)) throw new Error('INVALID_BRIDGE_RESPONSE');
      return result;
    }),
    orca.panels.handle('dreaming.events', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'after,run,storeInstance' ||
          !validStoreInstance(input.storeInstance) || !Number.isSafeInteger(input.after) ||
          input.after < 0 || !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const {run,...page} = input;
      const rows = await bridge(cfg,run,'OwnerEvents',{...page,limit:50},ctx.signal);
      checkContext(ctx);
      if (!Array.isArray(rows)) throw new Error('INVALID_BRIDGE_RESPONSE');
      return rows.map(row=>({type:row.type, sequence:row.sequence, generation:row.generation}));
    }),
    orca.panels.handle('dreaming.mcpPeerTools', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'run,storeInstance,taskId' || !validStoreInstance(input.storeInstance) ||
          typeof input.taskId !== 'string' || !ID.test(input.taskId) ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const result=await bridge(cfg,input.run,'McpPeerTools',{taskId:input.taskId,storeInstance:input.storeInstance},ctx.signal);
      checkContext(ctx);
      if (result?.run !== input.run || result.taskId !== input.taskId ||
          result.storeInstance !== input.storeInstance || !Array.isArray(result.tools))
        throw new Error('INVALID_BRIDGE_RESPONSE');
      return result;
    }),
    orca.panels.handle('dreaming.mcpRevokePeerTool', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'attempt,generation,name,peer,revision,run,sequence,server,storeInstance,taskId' ||
          !validStoreInstance(input.storeInstance) || !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const {run,...target} = input;
      return bridge(cfg,run,'McpRevokePeerTool',target,ctx.signal);
    })),
    orca.panels.handle('dreaming.requestTaskId', (_, ctx) => {checkContext(ctx); return randomUUID();}),
    orca.panels.handle('dreaming.pendingTaskRequest', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      const fields = input ? Object.keys(input).filter(key => key !== 'storeInstance').sort().join() : '';
      const explicit = fields === 'requestId,run';
      if ((!explicit && fields !== 'run') ||
          (explicit && (typeof input.requestId !== 'string' || !/^[a-f0-9-]{36}$/.test(input.requestId))) ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const current = await taskContext(input.run,ctx.signal,input.storeInstance);
      let local = await taskIntent(input.run,current.storeInstance);
      const request = {storeInstance:current.storeInstance};
      const checkedId = input.requestId ?? local?.requestId;
      if (checkedId) request.mirroredRequestId = checkedId;
      const reply = await bridge(cfg,input.run,'PendingTaskSubmission',request,ctx.signal);
      let pending = reply;
      let cancelled = false;
      if (checkedId) {
        if (!reply || typeof reply.mirroredRequestCancelled !== 'boolean' ||
            !Object.hasOwn(reply,'pending')) throw new Error('INVALID_BRIDGE_RESPONSE');
        pending = reply.pending;
        cancelled = reply.mirroredRequestCancelled;
        if (cancelled && local?.requestId === checkedId) {
          if ((await taskIntent(input.run,current.storeInstance))?.requestId === checkedId)
            await orca.storage.set(taskIntentKey(input.run),null);
          local = null;
        }
      }
      const result = value => explicit ? {pending:value,cancelledRequestId:cancelled ? checkedId : null} : value;
      if (pending) {
        const durable = {run:input.run,...taskPayload({run:input.run,...pending})};
        if (local && !observedTask(current,local) && JSON.stringify(local) !== JSON.stringify(durable))
          throw new Error('TASK_INTENT_CONFLICT');
        return result(durable);
      }
      if (!local) return result(null);
      if (!observedTask(current,local)) {
        // A fenced or closed Run cannot later commit the saved submission.
        if (!current.state.stopped && !current.state.completed &&
            Object.keys(current.state.taskRequests ?? {}).length < 500) return result(local);
      }
      await orca.storage.set(taskIntentKey(input.run),null);
      return result(null);
    })),
    orca.panels.handle('dreaming.cancelTaskRequest', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).filter(key => key !== 'storeInstance').sort().join() !== 'requestId,run' ||
          typeof input.requestId !== 'string' || !/^[a-f0-9-]{36}$/.test(input.requestId) ||
          !(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const current = await taskContext(input.run,ctx.signal,input.storeInstance);
      await taskIntent(input.run,current.storeInstance);
      const request = {storeInstance:current.storeInstance,requestId:input.requestId};
      const receipt = await bridge(cfg,input.run,'CancelTaskSubmission',request,ctx.signal);
      if (receipt?.status !== 'CANCELLED' || receipt.requestId !== input.requestId)
        throw new Error('UNVERIFIED_TASK_CANCELLATION');
      if ((await taskIntent(input.run,current.storeInstance))?.requestId === input.requestId)
        await orca.storage.set(taskIntentKey(input.run),null);
      return receipt;
    })),
    orca.panels.handle('dreaming.requestTask', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      const {storeInstance:expectedInstance,...payload} = input ?? {};
      const task = taskPayload(payload);
      if (!(await list()).includes(input.run)) throw new Error('SCOPE_DENIED');
      const snapshot = await taskContext(input.run,ctx.signal,expectedInstance);
      const local = await taskIntent(input.run,snapshot.storeInstance);
      const acknowledged = current => ({requestId:task.requestId,status:current.state.taskRequests[task.requestId].status,
        lead:current.state.lead});
      if (local && !observedTask(snapshot,local) && JSON.stringify(local) !== JSON.stringify({run:input.run,...task})) {
        throw new Error('TASK_SUBMISSION_PENDING');
      }
      if (observedTask(snapshot,task)) return acknowledged(snapshot);
      const storeInstance = snapshot.storeInstance;
      try {
        const receipt = await bridge(cfg,input.run,'ReserveTaskSubmission',{storeInstance,payload:task},ctx.signal);
        if (receipt?.status !== 'PENDING' || receipt.requestId !== task.requestId) throw new Error('UNVERIFIED_TASK_RESERVATION');
        // Retain compatibility with the private journal; the durable store
        // has already locked the exact payload across worker processes.
        await orca.storage.set(taskIntentKey(input.run),{storeInstance:snapshot.storeInstance,intent:{run:input.run,...task}});
        const result = await bridge(cfg,input.run,'CommitTaskSubmission',{storeInstance,requestId:task.requestId},ctx.signal);
        return result.data;
      } catch (err) {
        // A missing acknowledgement is not proof of failure. Verify exact
        // payload in the same store before reporting success; never resend here.
        const current = await taskContext(input.run,ctx.signal).catch(() => null);
        if (current?.storeInstance === storeInstance && observedTask(current,task)) return acknowledged(current);
        throw err;
      }
    })),
    orca.panels.handle('dreaming.bots', (_, ctx) => {checkContext(ctx); return list(BOTS_KEY);}),
    orca.panels.handle('dreaming.pendingBotCreate', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).length) throw new Error('VALIDATION');
      const pending = await pendingBotCreate();
      if (!pending) return null;
      const {storeInstance, ...draft} = pending;
      const proof = await botCreationProof(pending,ctx.signal).catch(() => null);
      return {...draft,recovery:!proof ? 'UNKNOWN' : storeInstance === proof.storeInstance ? 'SAME_STORE' : 'REPLACED_STORE'};
    })),
    orca.panels.handle('dreaming.botCreate', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'budget,objective' ||
          !validBotGoal(input.objective) || !validBotBudget(input.budget)) throw new Error('VALIDATION');
      const ids = await list(BOTS_KEY);
      let pending = await pendingBotCreate();
      if (pending && (pending.objective !== input.objective || pending.budget !== input.budget)) {
        throw new Error('BOT_INTENT_PENDING');
      }
      if (!pending) {
        if (ids.length >= 500) throw new Error('CAPACITY');
        const bot = randomUUID();
        const scope = await bridge(cfg,bot,'BotStoreContext',{},ctx.signal);
        if (!validStoreInstance(scope?.storeInstance)) throw new Error('UNVERIFIED_BOT');
        checkContext(ctx);
        pending = {bot,objective:input.objective,budget:input.budget,storeInstance:scope.storeInstance};
        await orca.storage.set(BOT_CREATE_KEY, pending);
      }
      const receipt = await confirmBot(pending, ctx.signal);
      if (!ids.includes(pending.bot)) await orca.storage.set(BOTS_KEY, [...ids, pending.bot]);
      return receipt;
    })),
    orca.panels.handle('dreaming.ackBotCreate', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).join() !== 'bot' || typeof input.bot !== 'string' || !ID.test(input.bot)) {
        throw new Error('VALIDATION');
      }
      const pending = await pendingBotCreate();
      if (!pending || pending.bot !== input.bot || !(await list(BOTS_KEY)).includes(input.bot)) return false;
      const proof = await botCreationProof(pending,ctx.signal);
      if (proof.storeInstance !== pending.storeInstance) throw new Error('BOT_INTENT_STORE_CHANGED');
      if (proof.status !== 'PRESENT') throw new Error('UNVERIFIED_BOT');
      checkContext(ctx);
      await orca.storage.set(BOT_CREATE_KEY, null);
      return true;
    })),
    orca.panels.handle('dreaming.reconcileBotCreate', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      const pending = await pendingBotCreate();
      if (!input || Object.keys(input).join() !== 'bot' || !pending || pending.bot !== input.bot)
        throw new Error('SCOPE_DENIED');
      const proof = await botCreationProof(pending,ctx.signal);
      if (proof.storeInstance === pending.storeInstance) throw new Error('BOT_INTENT_SAME_STORE');
      checkContext(ctx);
      const ids = await list(BOTS_KEY);
      if (proof.status === 'PRESENT' && !ids.includes(pending.bot)) {
        if (ids.length >= 500) throw new Error('CAPACITY');
        await orca.storage.set(BOTS_KEY,[...ids,pending.bot]);
      }
      // This is only the local draft. Never create, delete or reset a Bot in either database.
      await orca.storage.set(BOT_CREATE_KEY,null);
      return {botId:pending.bot,status:proof.status};
    })),
    orca.panels.handle('dreaming.botHistory', async (input, ctx) => {
      checkContext(ctx);
      const fields = input ? Object.keys(input).sort().join() : '';
      const paging = fields === 'before,bot,storeInstance';
      if ((fields !== 'bot' && !paging) ||
          (paging && (typeof input.before !== 'string' || !ID.test(input.before) ||
                      !validStoreInstance(input.storeInstance))) ||
          !(await list(BOTS_KEY)).includes(input.bot)) throw new Error('SCOPE_DENIED');
      const reply = await bridge(cfg,input.bot,'BotHistory',paging ?
        {before:input.before,storeInstance:input.storeInstance} : {},ctx.signal);
      checkContext(ctx);
      if (reply?.botId !== input.bot || !validStoreInstance(reply.storeInstance) ||
          (paging && reply.storeInstance !== input.storeInstance)) throw new Error('INVALID_BRIDGE_RESPONSE');
      return reply;
    }),
    orca.panels.handle('dreaming.botRunOverview', async (input,ctx) => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'bot,run,storeInstance' ||
          typeof input.run !== 'string' || !ID.test(input.run) || !validStoreInstance(input.storeInstance) ||
          !(await list(BOTS_KEY)).includes(input.bot)) throw new Error('SCOPE_DENIED');
      const result = await bridge(cfg,input.bot,'BotRunOverview',{run:input.run,storeInstance:input.storeInstance},ctx.signal);
      checkContext(ctx);
      const ready = result?.phase !== 'UNVERIFIED';
      if (result?.botId !== input.bot || result.run !== input.run ||
          Object.keys(result).sort().join() !== 'acceptedTaskCount,botId,evidenceRecorded,phase,run,sequence,taskCount,wakeEpoch' ||
          !['OPEN','STOPPING','STOPPED','COMPLETED','UNVERIFIED'].includes(result.phase) ||
          typeof result.evidenceRecorded !== 'boolean' || (result.evidenceRecorded && result.phase !== 'COMPLETED') ||
          !Number.isSafeInteger(result.wakeEpoch) || result.wakeEpoch < 1 ||
          (ready ? (!Number.isSafeInteger(result.sequence) || result.sequence < 1 ||
                    ![result.taskCount,result.acceptedTaskCount].every(n=>Number.isSafeInteger(n) && n>=0) ||
                    result.acceptedTaskCount > result.taskCount) :
            [result.sequence,result.taskCount,result.acceptedTaskCount].some(value=>value!==null)))
        throw new Error('INVALID_BRIDGE_RESPONSE');
      return result;
    }),
    orca.panels.handle('dreaming.botMemorySearch', readMemory('BotMemorySearch','query',value=>
      typeof value === 'string' && !!value.trim() && Buffer.byteLength(value) <= 1024)),
    orca.panels.handle('dreaming.botMemoryOpen', readMemory('BotMemoryOpen','recordId',value=>
      typeof value === 'string' && ID.test(value))),
    orca.panels.handle('dreaming.botMemoryCompare', readMemory('BotMemoryCompare','recordId',value=>
      typeof value === 'string' && ID.test(value))),
    orca.panels.handle('dreaming.botMemoryCorrect', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'bot,confirmation,content,recordId' ||
          typeof input.recordId !== 'string' || !ID.test(input.recordId) ||
          typeof input.confirmation !== 'string' || !/^[a-f0-9]{64}$/.test(input.confirmation) ||
          typeof input.content !== 'string' || !input.content.trim() || /\0/.test(input.content) ||
          Buffer.byteLength(input.content,'utf8') > 4096 || cfg.botMemoryManage !== input.bot ||
          !(await list(BOTS_KEY)).includes(input.bot)) throw new Error('SCOPE_DENIED');
      const {bot,...body}=input;
      checkContext(ctx);
      const receipt = await bridge(cfg,bot,'BotMemoryCorrect',body,ctx.signal);
      checkContext(ctx);
      if (receipt?.status !== 'CORRECTED' || receipt.supersedes !== body.recordId ||
          typeof receipt.record_id !== 'string' || !ID.test(receipt.record_id) || receipt.record_id === body.recordId ||
          !validMemoryTime(receipt.effective_at)) throw new Error('INVALID_BRIDGE_RESPONSE');
      return {recordId:receipt.record_id,supersedes:receipt.supersedes,status:'CORRECTED',effectiveAt:receipt.effective_at};
    })),
    orca.panels.handle('dreaming.botMemoryDelete', (input,ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'bot,confirmation,recordId' ||
          typeof input.recordId !== 'string' || !ID.test(input.recordId) ||
          typeof input.confirmation !== 'string' || !/^[a-f0-9]{64}$/.test(input.confirmation) ||
          cfg.botMemoryManage !== input.bot || !(await list(BOTS_KEY)).includes(input.bot)) throw new Error('SCOPE_DENIED');
      const receipt = await bridge(cfg,input.bot,'BotMemoryDelete',
        {recordId:input.recordId,confirmation:input.confirmation},ctx.signal);
      if (receipt?.record_id !== input.recordId || receipt.status !== 'DELETED') throw new Error('INVALID_BRIDGE_RESPONSE');
      return {recordId:receipt.record_id,status:receipt.status};
    })),
    orca.panels.handle('dreaming.botPause', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'bot,enabled,epoch,storeInstance' ||
          !validStoreInstance(input.storeInstance) || typeof input.enabled !== 'boolean' ||
          !Number.isSafeInteger(input.epoch) || input.epoch < 1 ||
          !(await list(BOTS_KEY)).includes(input.bot)) throw new Error('SCOPE_DENIED');
      const {bot,...body} = input;
      return bridge(cfg, bot, 'BotPause', body, ctx.signal);
    })),
    orca.panels.handle('dreaming.botSetBudget', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'bot,budget,epoch,storeInstance' ||
          !validStoreInstance(input.storeInstance) || !validBotBudget(input.budget) || !Number.isSafeInteger(input.epoch) || input.epoch < 1) {
        throw new Error('VALIDATION');
      }
      if (!(await list(BOTS_KEY)).includes(input.bot)) throw new Error('SCOPE_DENIED');
      const {bot,...body} = input;
      return bridge(cfg, bot, 'BotSetBudget', body, ctx.signal);
    })),
    orca.panels.handle('dreaming.botScheduleSetEnabled', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'bot,enabled,generation,storeInstance,triggerId' ||
          !validStoreInstance(input.storeInstance) ||
          typeof input.triggerId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(input.triggerId) ||
          typeof input.enabled !== 'boolean' || !Number.isSafeInteger(input.generation) || input.generation < 1 ||
          !(await list(BOTS_KEY)).includes(input.bot)) throw new Error('SCOPE_DENIED');
      const {bot, ...body} = input;
      return bridge(cfg, bot, 'BotScheduleSetEnabled', body, ctx.signal);
    })),
    orca.panels.handle('dreaming.botSchedulePreview', (input, ctx) => serialize(() => schedulePlan(input, ctx, false))),
    orca.panels.handle('dreaming.botScheduleSave', (input, ctx) => serialize(() => schedulePlan(input, ctx, true))),
    orca.panels.handle('dreaming.stopPeer', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!input || Object.keys(input).sort().join() !== 'attempt,generation,peer,run,storeInstance,taskId' ||
          !(await list()).includes(input.run) || !Number.isSafeInteger(input.attempt) || input.attempt < 1 ||
          !Number.isSafeInteger(input.generation) || input.generation < 1 ||
          typeof input.storeInstance !== 'string' || !/^[a-f0-9]{32}$/.test(input.storeInstance) ||
          typeof input.taskId !== 'string' || !ID.test(input.taskId) ||
          typeof input.peer !== 'string' || !ID.test(input.peer)) throw new Error('SCOPE_DENIED');
      const snapshot = await ownerStoreSnapshot(input.run,{stopPreflight:true},ctx.signal);
      if (snapshot.storeInstance !== input.storeInstance) throw new Error('STORE_INSTANCE_CHANGED');
      const tasks = snapshot.state.tasks;
      const task = Object.hasOwn(tasks, input.taskId) ? tasks[input.taskId] : null;
      if (snapshot.stream !== 'run/' + input.run || snapshot.generation !== input.generation ||
          !task || task.peer !== input.peer || task.attempt !== input.attempt) throw new Error('STALE_PEER_TARGET');
      if (task.status === 'STOPPING') return {status:'STOPPING'};
      if (task.status === 'STOPPED') {
        // Orca's panel transport accepts JSON values only; undefined is not a proof.
        return task.stopProof === undefined ? {status:'STOPPED'} : {status:'STOPPED',proof:task.stopProof};
      }
      const payload = {taskId:input.taskId,peer:input.peer,attempt:input.attempt};
      return (await bridge(cfg,input.run,'OwnerStopPeer',{storeInstance:snapshot.storeInstance,key:'peer-stop-'+input.generation+'-'+input.taskId+'-'+input.attempt,
        version:snapshot.sequence,generation:snapshot.generation,payload},ctx.signal)).data;
    })),
    orca.panels.handle('dreaming.stop', (input, ctx) => serialize(async () => {
      checkContext(ctx);
      if (!validFocusSelection(input) || Object.keys(input).sort().join() !== 'generation,run,sequence,storeInstance' ||
          !Number.isSafeInteger(input.sequence) || input.sequence < 1 || !(await list()).includes(input.run))
        throw new Error('SCOPE_DENIED');
      const snapshot = await ownerStoreSnapshot(input.run,{stopPreflight:true},ctx.signal);
      checkContext(ctx);
      if (snapshot.storeInstance !== input.storeInstance) throw new Error('STORE_INSTANCE_CHANGED');
      if (snapshot.generation !== input.generation || snapshot.sequence !== input.sequence ||
          snapshot.state.stopped || snapshot.state.completed) throw new Error('STALE_RUN_STOP_TARGET');
      return (await bridge(cfg, input.run, 'OwnerStopRun', {storeInstance:input.storeInstance,key: 'stop-' + input.generation,
        version: input.sequence, generation: input.generation, payload: {}}, ctx.signal)).data;
    })),
  ];
}

const DATA_DIRECTORY = 'dreaming-slp-runtime-v1';
function localPath(value) {
  return typeof value === 'string' && value.length <= 4096 && !value.includes('\0') &&
    isAbsolute(value) && (process.platform !== 'win32' || /^[a-z]:[\\/]/i.test(value));
}

async function profileRuntime(orca) {
  try {
    // Only the host's profile path is inherited. The executable is explicitly
    // configured by the local owner through Orca; UI requests cannot select it.
    const profile = process.env.ORCA_USER_DATA_PATH;
    if (!localPath(profile)) return {};
    const python = await orca.settings.get('runtimePython');
    if (!localPath(python) ||
        !/^python(?:3(?:\.[0-9]{1,3})?t?)?(?:\.exe)?$/i.test(basename(python))) return {};
    const source = fileURLToPath(new URL('../runtime/', import.meta.url));
    const root = await realpath(profile);
    if (relative(profile, root) || !(await lstat(root)).isDirectory()) return {};
    const [interpreter, bridge] = await Promise.all([
      stat(python), lstat(resolve(source, 'dreaming_slp', 'bridge.py')),
    ]);
    if (!interpreter.isFile() || !bridge.isFile()) return {};
    const data = resolve(root, DATA_DIRECTORY);
    try { await mkdir(data, {mode:0o700}); }
    catch (error) { if (error.code !== 'EEXIST') return {}; }
    if (relative(root, await realpath(profile)) || relative(data, await realpath(data)) ||
        !(await lstat(data)).isDirectory()) return {};
    const [runbox,codex,quota,memory]=await Promise.all([
      profileRunbox(orca,root,data), profileCodexProbe(orca),profileQuotaPreview(data),profileBotMemorySettings(orca),
    ]);
    return Object.freeze({python, source, data,...runbox,...codex,...quota,...memory,
      memoryReadPolicyFile:resolve(data,'bot-memory-read-sources.json'),
      skillReadPolicyFile:resolve(data,'run-skill-inspection.json')});
  } catch { return {}; }
}

const containsPath = (parent, child) => {
  const rel=relative(parent,child);
  return rel === '' || (!isAbsolute(rel) && rel !== '..' && !/^\.\.[\\/]/.test(rel));
};

async function profileRunbox(orca, profile, data) {
  try {
    // Opt-in host setting, never a path supplied by a panel request. Reading
    // this setting does not inspect Git or allocate a worktree.
    const selected=await orca.settings.get('runboxRepository');
    if (!localPath(selected)) return {};
    const repo=await realpath(selected);
    if (relative(selected,repo) || !(await lstat(repo)).isDirectory() ||
        containsPath(profile,repo) || containsPath(repo,profile)) return {};
    const key=createHash('sha256').update(process.platform==='win32'?repo.toLowerCase():repo).digest('hex');
    const root=resolve(data,'runbox-'+key);
    try { await mkdir(root,{mode:0o700}); }
    catch (error) { if (error.code !== 'EEXIST') return {}; }
    if (relative(data,await realpath(data)) || relative(root,await realpath(root)) ||
        !(await lstat(root)).isDirectory()) return {};
    return {runboxRepo:repo,runboxRoot:root};
  } catch { return {}; }
}

async function profileCodexProbe(orca) {
  try {
    const [codex,expected,sha]=await Promise.all([
      orca.settings.get('codexProbeExecutable'), orca.settings.get('codexProbeVersion'),
      orca.settings.get('codexProbeSha256'),
    ]);
    // Do not run an executable chosen in the profile before the operator
    // independently pins its bytes; the version itself comes from execution.
    if (typeof sha !== 'string' || !/^[a-f0-9]{64}$/.test(sha)) return {};
    if (!localPath(codex) || typeof expected !== 'string' || !SERVER_VERSION.test(expected) ||
        basename(codex) !== (process.platform==='win32'?'codex.exe':'codex')) return {};
    const binary=await realpath(codex);
    if (relative(codex,binary) || !(await lstat(binary)).isFile()) return {};
    // These fields are used only by the isolated probe/model catalog. They
    // are not dispatch authority or evidence of a provider account.
    return {codex:binary,expectedCodexVersion:expected,expectedCodexSha:sha};
  } catch { return {}; }
}

export async function profileBotMemorySettings(orca) {
  // Worker startup only: a panel request never supplies its own grant or source.
  try {
    const bot = await orca.settings.get('botMemoryManage');
    if (typeof bot !== 'string' || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(bot)) return {};
    const correction = await orca.settings.get('botMemoryCorrectionSource');
    return {botMemoryManage:bot, ...(typeof correction === 'string' && ID.test(correction)
      ? {botMemoryCorrectionSource:correction} : {})};
  } catch { return {}; }
}

async function profileQuotaPreview(data) {
  // Creating this file in the plugin's private profile directory is the
  // operator's opt-in. Never discover a policy or credentials outside it.
  const policy=resolve(data,'quota-policy.json');
  try {
    if (relative(policy,await realpath(policy))) return {};
    const file=await lstat(policy);
    if (!file.isFile() || file.nlink !== 1 || file.size > 128*1024) return {};
    // The Python reader rechecks type, size and identity before every preview.
    return {quotaPolicyFile:policy};
  } catch { return {}; }
}

let handles = [];
export default async function activate(orca) {
  handles = register(orca, await profileRuntime(orca));
}
export function deactivate() {
  for (const handle of handles.splice(0)) handle.dispose();
}
