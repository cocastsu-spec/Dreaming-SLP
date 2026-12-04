/**
 * Host-only binding to the official @getpaseo/client interface. The trusted host
 * supplies a preconnected client plus the Runbox authority and capability data.
 * No credentials, prompt, path or opaque session are written to public logs.
 */
import { isAbsolute, normalize } from 'node:path';

const KEY = /^[A-Za-z0-9_-]{1,120}$/;
const MODEL = /^(codex|claude|gemini|pi|omp|opencode|copilot)\/[A-Za-z0-9][A-Za-z0-9._:/-]{0,179}$/;
const oid = value => typeof value === 'string' && KEY.test(value);
const pathKey = item => typeof item === 'string' && isAbsolute(item)
  ? (process.platform === 'win32' ? normalize(item).toLowerCase() : normalize(item)) : null;

function ensureBinding(handle, pin) {
  if (!handle || !oid(handle.id) || handle.workspaceId !== pin.workspaceId ||
      pathKey(handle.cwd) !== pathKey(pin.cwd) || handle.address?.serverId !== pin.serverId ||
      (pin.agentId !== undefined && handle.id !== pin.agentId)) throw new Error('PASEO_BINDING_MISMATCH');
}

function nativeId(handle) {
  const value = handle.runtimeInfo?.sessionId;
  return typeof value === 'string' && value.length <= 256 && value && !/[\x00-\x1f]/.test(value) ? value : null;
}

export class PaseoNative {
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

  async create(binding, {providerModel, approvalMode, thinking, operationId}) {
    await this.check(binding,'create');
    const allowed = this.allowedModes.get(providerModel);
    if (!MODEL.test(providerModel) || !allowed?.has(approvalMode) || !oid(operationId) ||
        (thinking !== undefined && !oid(thinking))) throw new Error('PASEO_PROFILE_NOT_APPROVED');
    const workspace = this.client.workspaces.ref(binding.workspaceId);
    if (!await workspace.refresh() || workspace.id !== binding.workspaceId ||
        pathKey(workspace.directory) !== pathKey(binding.cwd)) throw new Error('PASEO_WORKSPACE_MISMATCH');
    await this.check(binding,'create');
    const handle = await workspace.agents.create({
      config: {provider: providerModel, modeId: approvalMode, ...(thinking === undefined ? {} : {thinkingOptionId: thinking})},
      idempotencyKey: operationId,
    });
    ensureBinding(handle, binding);
    return {agentId:handle.id,nativeThread:nativeId(handle),run:binding.run,task:binding.task,peer:binding.peer,
      generation:binding.generation,providerModel, status:'workspace_bound'};
  }

  async send(binding, prompt) {
    await this.check(binding,'send');
    if (!oid(binding.agentId) || typeof binding.nativeThread !== 'string' ||
        typeof prompt !== 'string' || !prompt.trim() || Buffer.byteLength(prompt,'utf8') > 32768) throw new Error('PASEO_VALIDATION');
    const handle = this.client.agents.ref(binding.agentId);
    if (!await handle.refresh()) throw new Error('PASEO_AGENT_MISSING');
    ensureBinding(handle,binding);
    if (nativeId(handle) !== binding.nativeThread) throw new Error('PASEO_NATIVE_THREAD_MISMATCH');
    if (handle.activeTurn || handle.status === 'running') throw new Error('PASEO_TURN_IN_PROGRESS');
    await this.check(binding,'send');
    await handle.send(prompt);
    return {status:'accepted_by_daemon',nativeThreadVerified:false};
  }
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
  const maker = loadClient ?? (async () => (await import('@getpaseo/client')).createPaseoClient);
  let client;
  try {
    const create = await maker();
    const password = await authenticate();
    if (password !== undefined && (typeof password !== 'string' || !password || password.length>4096)) {
      throw new Error('PASEO_NOT_CONFIGURED');
    }
    client = create({url:url.href, ...(password === undefined ? {} : {password}),
      connectTimeoutMs:5000, reconnect:{enabled:false}});
    await client.connect();
  } catch {
    if (client?.close) {try {await client.close();} catch {}}
    throw new Error('PASEO_CONNECT_FAILED');
  }
  return {adapter:new PaseoNative(client,{authorize,allowedModes}), close:() => client.close()};
}
