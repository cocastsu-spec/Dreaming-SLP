/**
 * Host-only binding to the official @getpaseo/client interface. The trusted host
 * supplies a preconnected client plus the Runbox authority and capability data.
 * No credentials, prompt, path or opaque session are written to public logs.
 */
import { posix, win32 } from 'node:path';
import { randomUUID } from 'node:crypto';

const KEY = /^[A-Za-z0-9_-]{1,120}$/;
const MODEL = /^(codex|claude|gemini|pi|omp|opencode|copilot)\/[A-Za-z0-9][A-Za-z0-9._:/-]{0,179}$/;
const quietLogger = Object.freeze({debug(){}, info(){}, warn(){}, error(){}});
const oid = value => typeof value === 'string' && KEY.test(value);
/** Compare the spelling of an already-authorized path, not aliases or realpaths. */
export function workspacePathKey(item, platform=process.platform) {
  if (typeof item !== 'string' || !item.length || item.length > 32767 ||
      /[\x00-\x1f\x7f]/.test(item)) return null;
  if (platform === 'win32') {
    const value = item.replaceAll('/',String.fromCharCode(92));
    // Only anchored drive paths or ordinary UNC paths. Reject device namespaces,
    // drive-relative paths, ADS and dot/trailing-space alias spellings.
    const drive = /^[A-Za-z]:\\/.test(value);
    const parts = value.split(String.fromCharCode(92));
    const unc = parts[0] === '' && parts[1] === '' && !!parts[2] && !!parts[3];
    if (!drive && !unc) return null;
    if (parts.slice(drive ? 1 : 2).some(part=>part && (/[ .]$/.test(part) || /[<>:"|?*]/.test(part)))) return null;
    const normalized = win32.normalize(value);
    // A Windows directory may have case sensitivity enabled. Do not fold any
    // directory or UNC endpoint component when checking the daemon readback.
    return drive ? normalized[0].toUpperCase()+normalized.slice(1) : normalized;
  }
  if (!posix.isAbsolute(item) || item.startsWith('//') ||
      item.split('/').some(part=>part==='.' || part==='..')) return null;
  return posix.normalize(item);
}

const pathKey = item => workspacePathKey(item);
const sameWorkspacePath = (observed, expected) => {
  const key = pathKey(expected);
  return key !== null && pathKey(observed) === key;
};

function ensureBinding(handle, pin) {
  if (!handle || !oid(handle.id) || handle.workspaceId !== pin.workspaceId ||
      !sameWorkspacePath(handle.cwd,pin.cwd) || handle.address?.serverId !== pin.serverId ||
      (pin.agentId !== undefined && handle.id !== pin.agentId)) throw new Error('PASEO_BINDING_MISMATCH');
}

function ensureSnapshot(snapshot, handle, pin) {
  if (!snapshot || snapshot.id!==handle.id || snapshot.workspaceId!==pin.workspaceId ||
      !sameWorkspacePath(snapshot.cwd,pin.cwd)) throw new Error('PASEO_BINDING_MISMATCH');
}

const validNativeId = value => typeof value === 'string' && value.length > 0 &&
  value.length <= 256 && !/[\x00-\x1f\x7f]/.test(value);

function nativeId(snapshot, provider) {
  if (!snapshot || snapshot.provider !== provider) return null;
  if (provider === 'codex') {
    const persistence = snapshot.persistence;
    const id = persistence?.nativeHandle;
    return persistence?.provider === 'codex' && validNativeId(id) && persistence.sessionId === id ? id : null;
  }
  const runtime = snapshot.runtimeInfo;
  return runtime?.provider === provider && validNativeId(runtime.sessionId) ? runtime.sessionId : null;
}

function configuredCodexMatch(binding, snapshot) {
  const choice = binding.configuredProfile;
  if (!choice || typeof choice !== 'object' || Array.isArray(choice) ||
      Object.keys(choice).sort().join() !== 'effort,model,provider,revision' ||
      choice.provider !== 'codex' || typeof choice.model !== 'string' ||
      binding.providerModel !== 'codex/'+choice.model || !MODEL.test(binding.providerModel) ||
      !Number.isSafeInteger(choice.revision) || choice.revision < 1 ||
      typeof choice.effort !== 'string' || !/^[a-z][a-z0-9_-]{0,31}$/.test(choice.effort) ||
      /\s/.test(choice.effort)) return 'invalid_pin';
  const info = snapshot.runtimeInfo;
  // Daemon-level selected model/thinking can echo agent creation settings.
  // Only runtimeInfo correlated to the exact native session counts here.
  if (!info || info.provider !== 'codex' || info.sessionId !== binding.nativeThread ||
      typeof info.model !== 'string' || !info.model || typeof info.thinkingOptionId !== 'string' ||
      !info.thinkingOptionId) return 'runtime_unverified';
  return info.model === choice.model && info.thinkingOptionId === choice.effort ? 'matches' : 'mismatch';
}

export class PaseoModelNotConfirmed extends Error {
  constructor() { super('PASEO_MODEL_NOT_CONFIRMED'); }
}

export class PaseoNative {
  #sending = new Set();

  constructor(client, {authorize, allowedModes}) {
    if (!client?.workspaces || !client?.agents || typeof authorize !== 'function' ||
        !(allowedModes instanceof Map)) throw new Error('PASEO_NOT_CONFIGURED');
    this.client = client;
    this.authorize = authorize;
    this.allowedModes = allowedModes;
  }

  async check(binding, action) {
    if (!binding || !['run','task','peer','workspaceId','serverId'].every(k => oid(binding[k])) ||
        !pathKey(binding.cwd) || !Number.isSafeInteger(binding.generation) || binding.generation < 1 ||
        await this.authorize(binding, action) !== true) throw new Error('PASEO_SCOPE_DENIED');
  }

  checkHost(binding) {
    if (this.client.getConnectionState?.()?.status !== 'connected' ||
        this.client.getServerId?.() !== binding.serverId) {
      throw new Error('PASEO_DAEMON_MISMATCH');
    }
  }

  async workspace(binding) {
    this.checkHost(binding);
    const workspace = this.client.workspaces.ref(binding.workspaceId);
    const observed = await workspace?.refresh();
    // A truthy refresh does not prove the handle's cached identity. The SDK's
    // fresh workspace row and handle must both agree with the authorized pin.
    if (!observed || typeof observed !== 'object' || Array.isArray(observed) ||
        observed.id !== binding.workspaceId || !sameWorkspacePath(observed.workspaceDirectory,binding.cwd) ||
        workspace.id !== binding.workspaceId || !sameWorkspacePath(workspace.directory,binding.cwd)) {
      throw new Error('PASEO_WORKSPACE_MISMATCH');
    }
    this.checkHost(binding);
    return workspace;
  }

  async inspectWorkspace(binding) {
    await this.check(binding,'inspect');
    await this.workspace(binding);
    await this.check(binding,'inspect');
    this.checkHost(binding);
    return {workspace:'verified',providerAuth:'not_tested',nativeTurn:'not_tested'};
  }

  async inspectProvider(binding, providerModel) {
    return this.#discoverProvider(binding,providerModel,'inspect-provider');
  }

  async #discoverProvider(binding, providerModel, action) {
    await this.check(binding,action);
    if (typeof providerModel !== 'string' || !MODEL.test(providerModel) ||
        typeof this.client.providers?.waitForReady !== 'function') {
      throw new Error('PASEO_PROFILE_NOT_APPROVED');
    }
    await this.workspace(binding);
    await this.check(binding,action);
    this.checkHost(binding);
    const separator=providerModel.indexOf('/');
    const provider=providerModel.slice(0,separator), model=providerModel.slice(separator+1);
    let snapshot;
    try {
      snapshot = await this.client.providers.waitForReady({cwd:binding.cwd,timeoutMs:5000});
    } catch {
      throw new Error('PASEO_PROVIDER_DISCOVERY_UNAVAILABLE');
    }
    await this.check(binding,action);
    this.checkHost(binding);
    // Discovery and workspace reads are separate daemon requests.
    // Confirm the workspace again before attributing this result to the Run.
    await this.workspace(binding);
    await this.check(binding,action);
    this.checkHost(binding);
    const matches = Array.isArray(snapshot?.entries) ? snapshot.entries.filter(row=>row?.provider===provider) : [];
    const row = matches.length===1 ? matches[0] : null;
    const status = row?.enabled === false ? 'disabled'
      : ['ready','loading','error','unavailable'].includes(row?.status) ? row.status : 'unknown';
    let modelListed = null;
    if (status==='ready' && Array.isArray(row.models) && row.models.length <= 1000) {
      const exact = row.models.filter(item=>item?.id===model).length;
      modelListed = exact <= 1 ? exact===1 : null;
    }
    return {discovery:status,modelListed,providerAuth:'not_tested',nativeTurn:'not_tested'};
  }

  /** Host-authorized test only: no prompt, mode override, or raw handle leaves this call. */
  async probeReadOnlyCodex(binding, {providerModel, operationId}) {
    await this.check(binding,'probe-read-only-codex');
    if (typeof providerModel !== 'string' || !providerModel.startsWith('codex/') ||
        !MODEL.test(providerModel) || !oid(operationId) || binding.agentId !== undefined) {
      throw new Error('PASEO_PROFILE_NOT_APPROVED');
    }
    const discovery = await this.#discoverProvider(binding,providerModel,'probe-read-only-codex');
    if (discovery.discovery !== 'ready' || discovery.modelListed !== true) throw new PaseoModelNotConfirmed();
    const workspace=await this.workspace(binding);
    await this.check(binding,'probe-read-only-codex');
    this.checkHost(binding);
    const handle=await workspace.agents.create({
      idempotencyKey:operationId,config:{provider:providerModel,options:{sandbox_mode:'read-only'}},
    });
    await this.check(binding,'probe-read-only-codex');
    this.checkHost(binding);
    ensureBinding(handle,binding);
    const snapshot=(await handle.refresh())?.agent;
    await this.check(binding,'probe-read-only-codex');
    this.checkHost(binding);
    ensureBinding(handle,binding);
    ensureSnapshot(snapshot,handle,binding);
    if (snapshot.provider!=='codex') throw new Error('PASEO_PROVIDER_MISMATCH');
    if (snapshot.options?.sandbox_mode!=='read-only') throw new Error('PASEO_SANDBOX_SETTING_UNVERIFIED');
    return {agentRecord:'observed',readOnlySetting:true,
      nativeHandle:nativeId(snapshot,'codex')===null ? 'unverified' : 'observed',
      nativeSandboxEnforcement:'not_tested',providerAuth:'not_tested',nativeTurn:'not_tested'};
  }

  async create(binding, {providerModel, approvalMode, thinking, operationId}) {
    await this.check(binding,'create');
    const allowed = this.allowedModes.get(providerModel);
    if (!MODEL.test(providerModel) || !allowed?.has(approvalMode) || !oid(operationId) ||
        (thinking !== undefined && !oid(thinking))) throw new Error('PASEO_PROFILE_NOT_APPROVED');
    const discovery = await this.#discoverProvider(binding,providerModel,'create');
    if (discovery.discovery !== 'ready' || discovery.modelListed !== true) throw new PaseoModelNotConfirmed();
    const workspace = await this.workspace(binding);
    await this.check(binding,'create');
    this.checkHost(binding);
    const handle = await workspace.agents.create({
      config: {provider: providerModel, modeId: approvalMode, ...(thinking === undefined ? {} : {thinkingOptionId: thinking})},
      idempotencyKey: operationId,
    });
    await this.check(binding,'create');
    this.checkHost(binding);
    ensureBinding(handle,binding);
    const provider = providerModel.slice(0,providerModel.indexOf('/'));
    // The cached create response alone can describe an old/forked record.
    // Only the exact agent's subsequent daemon readback can bind the result.
    const snapshot = (await handle.refresh())?.agent;
    await this.check(binding,'create');
    this.checkHost(binding);
    ensureBinding(handle,binding);
    ensureSnapshot(snapshot,handle,binding);
    if (snapshot.provider !== provider) throw new Error('PASEO_PROVIDER_MISMATCH');
    if (snapshot.currentModeId !== approvalMode) throw new Error('PASEO_MODE_UNVERIFIED');
    return {agentId:handle.id,nativeThread:nativeId(snapshot,provider),run:binding.run,task:binding.task,peer:binding.peer,
      generation:binding.generation,providerModel,approvalMode,status:'workspace_bound'};
  }

  async freshAgent(binding, action) {
    await this.check(binding,action);
    if (!oid(binding.agentId) || typeof binding.providerModel !== 'string' ||
        !MODEL.test(binding.providerModel) || !validNativeId(binding.nativeThread)) throw new Error('PASEO_VALIDATION');
    this.checkHost(binding);
    const handle = this.client.agents.ref(binding.agentId);
    const snapshot = (await handle.refresh())?.agent;
    await this.check(binding,action);
    this.checkHost(binding);
    if (!snapshot) throw new Error('PASEO_AGENT_MISSING');
    ensureBinding(handle,binding);
    ensureSnapshot(snapshot,handle,binding);
    const provider = binding.providerModel.slice(0,binding.providerModel.indexOf('/'));
    if (snapshot.provider!==provider) throw new Error('PASEO_PROVIDER_MISMATCH');
    const id=nativeId(snapshot,provider);
    return {handle,snapshot,status:id===null ? 'unverified' : id===binding.nativeThread ? 'same' : 'changed'};
  }

  async inspectCodexThread(binding) {
    if (typeof binding?.providerModel !== 'string' || !binding.providerModel.startsWith('codex/')) {
      throw new Error('PASEO_PROVIDER_MISMATCH');
    }
    const {status,snapshot} = await this.freshAgent(binding,'inspect-thread');
    const activity = ['idle','running','closed','initializing','error'].includes(snapshot.status) ? snapshot.status : 'unknown';
    return {nativeThread:status,threadActivity:activity,accountTransition:'not_tested',nativeTurn:'not_tested'};
  }

  /** Inspect only the already-bound session. Never attest a turn or account. */
  async inspectCodexConfiguration(binding) {
    const {status,snapshot} = await this.freshAgent(binding,'inspect-codex-configuration');
    if (status !== 'same') throw new Error('PASEO_NATIVE_THREAD_MISMATCH');
    const configuration = configuredCodexMatch(binding,snapshot);
    if (configuration === 'invalid_pin') throw new Error('PASEO_PROFILE_NOT_APPROVED');
    return {source:'paseo_runtime_info',configuration,providerAuth:'not_tested',turnModel:'not_tested'};
  }

  /** Daemon observation, not an idle/Stop receipt or proof of provider auth. */
  async observeActivity(binding) {
    const first = await this.freshAgent(binding,'observe-activity');
    if (first.status !== 'same') throw new Error('PASEO_NATIVE_THREAD_MISMATCH');
    // Read primitives before awaiting queue I/O; the SDK may update its snapshot in place.
    const turnIdentity = snapshot => snapshot.activeTurn === null ? null
      : validNativeId(snapshot.activeTurn?.turnId) ? snapshot.activeTurn.turnId : undefined;
    const priorStatus = first.snapshot.status, priorTurn = turnIdentity(first.snapshot);
    let queue;
    try {
      if (typeof first.handle.queue?.list === 'function') {
        const value = await first.handle.queue.list({timeout:3000});
        if (value && Array.isArray(value.items) && typeof value.held === 'boolean') {
          queue = {pending:value.items.length,held:value.held};
        }
      }
    } catch {
      // A capability gap or transient RPC failure is not an empty queue.
    }
    const latest = await this.freshAgent(binding,'observe-activity');
    if (latest.status !== 'same') throw new Error('PASEO_NATIVE_THREAD_MISMATCH');
    const {snapshot} = latest;
    const turn = turnIdentity(snapshot);
    // A queue observed for a different operation phase does not describe this view.
    if (snapshot.status !== priorStatus || turn !== priorTurn) queue = undefined;
    const flag = name => snapshot.capabilities?.[name] === true ? 'reported_supported'
      : snapshot.capabilities?.[name] === false ? 'reported_unsupported' : 'unknown';
    const count = value => Number.isSafeInteger(value) && value >= 0 ? value : null;
    const background = snapshot.backgroundWork;
    const running = count(background?.runningCount), total = count(background?.count);
    return {
      source:'paseo_daemon', nativeThread:'same',
      status:['idle','running','closed','initializing','error'].includes(snapshot.status) ? snapshot.status : 'unknown',
      activeTurn:turn === null ? 'reported_none' : turn === undefined ? 'unknown' : 'reported_active',
      pendingPermissions:Array.isArray(snapshot.pendingPermissions) ? snapshot.pendingPermissions.length : null,
      queue:queue ?? null,
      backgroundWork:total !== null && (running === null || running <= total) ? {total,running} : null,
      capabilities:{
        streaming:flag('supportsStreaming'),
        persistence:flag('supportsSessionPersistence'),
        mcp:flag('supportsMcpServers'),
        tools:flag('supportsToolInvocations'),
      },
      // A provider or the daemon may turn up activity independently of SLP.
      // A retained session ID also survives provider runtime replacement.
      dispatchAttribution:'unverified',
      liveProcessContinuity:'not_tested',
      stopProof:'not_tested',
    };
  }

  async send(binding, prompt) {
    if (typeof prompt !== 'string' || !prompt.trim() || Buffer.byteLength(prompt,'utf8') > 32768) {
      throw new Error('PASEO_VALIDATION');
    }
    // A retained agent may still echo its old directory after the daemon
    // workspace record is replaced. Resolve the current workspace first.
    await this.check(binding,'send');
    if (!oid(binding.agentId)) throw new Error('PASEO_VALIDATION');
    // The SDK may still report idle while another Send is entering the
    // daemon. Host persistence must still deduplicate across restarts.
    const key = binding.serverId + '/' + binding.agentId;
    if (this.#sending.has(key)) throw new Error('PASEO_SEND_IN_PROGRESS');
    this.#sending.add(key);
    try {
      await this.workspace(binding);
      const {handle,snapshot,status}=await this.freshAgent(binding,'send');
      if (!this.allowedModes.get(binding.providerModel)?.has(binding.approvalMode) ||
          snapshot.currentModeId!==binding.approvalMode) throw new Error('PASEO_MODE_UNVERIFIED');
      if (status!=='same') throw new Error('PASEO_NATIVE_THREAD_MISMATCH');
      if (Object.hasOwn(binding,'configuredProfile') && configuredCodexMatch(binding,snapshot) !== 'matches')
        throw new Error('PASEO_CONFIGURATION_UNVERIFIED');
      if (snapshot.status === 'closed') throw new Error('PASEO_NATIVE_THREAD_CLOSED');
      if (snapshot.activeTurn || snapshot.status === 'running') throw new Error('PASEO_TURN_IN_PROGRESS');
      // A retained session ID alone does not establish a live, ready thread.
      // Do not ask the SDK to implicitly resume/restart an unknown or closed agent.
      if (snapshot.status !== 'idle' || snapshot.activeTurn !== null) throw new Error('PASEO_THREAD_READINESS_UNVERIFIED');
      try {
        await handle.send(prompt);
        await this.check(binding,'send');
        this.checkHost(binding);
      } catch {
        // The adapter was entered. Failure or lost attribution is not proof
        // that nothing started; keep the caller from inferring safe replay.
        throw new Error('PASEO_SEND_OUTCOME_UNCERTAIN');
      }
      return {status:'accepted_by_daemon',nativeThreadVerified:false};
    } finally {
      this.#sending.delete(key);
    }
  }
}

async function loadNodePaseo() {
  const [{createPaseoApi},{createHostClient}] = await Promise.all([
    import('@getpaseo/client'), import('@getpaseo/client/node'),
  ]);
  return ({url,...config}) => {
    const client = createHostClient(url,{...config,clientType:'cli',clientId:randomUUID()});
    const api = createPaseoApi(client);
    return {...api, connect:()=>client.connect(), getConnectionState:()=>client.getConnectionState(),
      getServerId:()=>client.getLastServerInfoMessage()?.serverId,
      async close(){try {await api.dispose();} finally {await client.close();}}};
  };
}

/** Explicit local SDK setup. Not called by panel initialization or a wake event. */
export async function localPaseo({endpoint, authenticate, authorize, allowedModes, loadClient}) {
  if (typeof endpoint !== 'string' || typeof authenticate !== 'function' ||
      typeof authorize !== 'function' || !(allowedModes instanceof Map)) throw new Error('PASEO_NOT_CONFIGURED');
  let url;
  try {url = new URL(endpoint);} catch {throw new Error('PASEO_INVALID_ENDPOINT');}
  if (url.protocol !== 'ws:' || !['127.0.0.1','[::1]'].includes(url.hostname) ||
      url.username || url.password || url.search || url.hash || url.pathname !== '/ws') {
    throw new Error('PASEO_LOCAL_ENDPOINT_REQUIRED');
  }
  const maker = loadClient ?? loadNodePaseo;
  let client;
  try {
    const create = await maker();
    const password = await authenticate();
    if (password !== undefined && (typeof password !== 'string' || !password || password.length>4096)) {
      throw new Error('PASEO_NOT_CONFIGURED');
    }
    client = create({url:url.href, ...(password === undefined ? {} : {password}),
      connectTimeoutMs:5000, reconnect:{enabled:false}, logger:quietLogger});
    await client.connect();
  } catch {
    if (client?.close) {try {await client.close();} catch {}}
    throw new Error('PASEO_CONNECT_FAILED');
  }
  return {adapter:new PaseoNative(client,{authorize,allowedModes}), close:() => client.close()};
}

/** Read-only handshake of an explicitly configured daemon, never a provider turn. */
export async function probeLocalPaseo({endpoint, loadClient}) {
  const result = {transport:'not_tested', providerAuth:'not_tested', nativeTurn:'not_tested'};
  const load = loadClient ?? loadNodePaseo;
  let host;
  try {
    host = await localPaseo({
      endpoint,
      authenticate: async () => undefined,
      authorize: async () => false,
      allowedModes: new Map(),
      loadClient: async () => {
        try {
          const create = await load();
          if (typeof create !== 'function') throw new Error('bad export');
          return create;
        } catch {
          result.transport = 'sdk_unavailable';
          throw new Error('sdk unavailable');
        }
      },
    });
    if (host.adapter.client.getConnectionState?.()?.status === 'connected') {
      result.transport = 'daemon_connected';
    } else {
      result.transport = 'daemon_unconfirmed';
    }
  } catch (error) {
    if (result.transport === 'not_tested') {
      result.transport = ['PASEO_INVALID_ENDPOINT','PASEO_LOCAL_ENDPOINT_REQUIRED'].includes(error.message)
        ? 'invalid_endpoint' : 'connection_unavailable';
    }
  } finally {
    if (host) {
      try { await host.close(); } catch { result.transport = 'cleanup_unconfirmed'; }
    }
  }
  return result;
}
