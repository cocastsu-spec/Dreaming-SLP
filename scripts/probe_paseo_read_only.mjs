// Credential-free diagnostic for an explicitly prepared, disposable local daemon.
import { isAbsolute, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { localPaseo, PaseoModelNotConfirmed } from '../orca/worker/paseo-native.mjs';

const key = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,120}$/.test(value);
const fields = ['purpose','endpoint','cwd','serverId','workspaceId','providerModel','operationId'];
const allowed = new Set(['inspect','inspect-provider','probe-read-only-codex']);
const base = Object.freeze({classification:'DISPOSABLE_DAEMON_ONLY',installedAcceptance:'NOT_RUN',
  providerAuth:'not_tested',nativeTurn:'not_tested'});

export async function runProbe(input, {connect = localPaseo} = {}) {
  if (!input || typeof input !== 'object' || Array.isArray(input) ||
      Object.keys(input).length !== fields.length || fields.some(k=>!Object.hasOwn(input,k)) ||
      input.purpose !== 'disposable-read-only' ||
      typeof input.endpoint !== 'string' || input.endpoint.length > 256 ||
      ![input.serverId,input.workspaceId,input.operationId].every(key) ||
      typeof input.cwd !== 'string' || !isAbsolute(input.cwd) || /[\x00-\x1f\x7f]/.test(input.cwd) ||
      typeof input.providerModel !== 'string' || !/^codex\/[A-Za-z0-9][A-Za-z0-9._:/-]{0,179}$/.test(input.providerModel)) {
    return {...base,status:'INVALID_INPUT'};
  }
  const binding = Object.freeze({run:'disposable-probe',task:'read-only-setting',peer:'probe',generation:1,
    cwd:input.cwd,serverId:input.serverId,workspaceId:input.workspaceId});
  let host, phase='TRANSPORT';
  let diagnostic;
  try {
    host=await connect({endpoint:input.endpoint,authenticate:async()=>undefined,
      authorize:async(candidate,action)=>candidate===binding && allowed.has(action),
      allowedModes:new Map()});
    phase='WORKSPACE';
    await host.adapter.inspectWorkspace(binding);
    phase='DISCOVERY';
    const d=await host.adapter.inspectProvider(binding,input.providerModel);
    if (d.discovery!=='ready' || d.modelListed!==true) {
      diagnostic={...base,status:'MODEL_NOT_CONFIRMED',workspace:'verified',modelListed:d.modelListed===false?false:null};
    } else {
      phase='RECORD';
      const result=await host.adapter.probeReadOnlyCodex(binding,{
        providerModel:input.providerModel,operationId:input.operationId,
      });
      diagnostic={...base,status:'READ_ONLY_SETTING_OBSERVED',workspace:'verified',modelListed:true,
        nativeHandle:result.nativeHandle==='observed'?'observed':'unverified',
        nativeSandboxEnforcement:'not_tested'};
    }
  } catch (error) {
    if (phase==='RECORD' && error instanceof PaseoModelNotConfirmed) {
      diagnostic={...base,status:'MODEL_NOT_CONFIRMED',workspace:'verified',modelListed:null};
    } else {
      diagnostic={...base,status:phase==='RECORD'?'RECORD_OUTCOME_UNCERTAIN':phase+'_BLOCKED'};
    }
  }
  if (host) {
    try { await host.close(); } catch { return {...diagnostic,transportCleanup:'unconfirmed'}; }
  }
  return diagnostic;
}

async function cli() {
  if (process.argv.length!==2) {
    console.log(JSON.stringify({...base,status:'INVALID_INPUT'}));
    process.exitCode=2;
    return;
  }
  const timer=setTimeout(()=>{
    console.log(JSON.stringify({...base,status:'DEADLINE_OUTCOME_UNCERTAIN'}));
    process.exit(1);
  },30000);
  let report;
  try {
    let data='';
    process.stdin.setEncoding('utf8');
    for await (const chunk of process.stdin) {
      data+=chunk;
      if (Buffer.byteLength(data,'utf8')>8192) throw new Error('invalid packet');
    }
    report=await runProbe(JSON.parse(data));
  } catch {
    report={...base,status:'INVALID_INPUT'};
  } finally {
    clearTimeout(timer);
  }
  console.log(JSON.stringify(report));
  process.exitCode=report.status==='READ_ONLY_SETTING_OBSERVED' && !report.transportCleanup?0:1;
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href===import.meta.url) await cli();
