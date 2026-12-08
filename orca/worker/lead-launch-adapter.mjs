/** Optional host-side Lead launch behind an explicit trusted-host offer. */
import {readLeadLaunch} from './lead-launch-readback.mjs';

const keys = ['run','generation','lead','launchId','runtimeId','projectId','workspaceId','agent','hostId'];
const valid = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}(?![\s\S])/u.test(value);
const exact = (a,b) => b && keys.every(k=>a[k]===b[k]);
const status = value => ({status:value});
const ready = orca => orca?.api?.major === 1 && Number.isSafeInteger(orca.api.minor) && orca.api.minor >= 10;

async function localWorkspace(orca, target) {
  const list = await orca.host.call('workspace.list',{});
  if (list?.truncated !== false || !Array.isArray(list.workspaces) || list.workspaces.length > 4096) return false;
  const matches = list.workspaces.filter(row=>row?.id===target.workspaceId);
  return matches.length===1 && matches[0].hostId==='local' && matches[0].projectId===target.projectId &&
    matches[0].kind==='worktree';
}

/**
 * intent comes from a trusted local Run planner, never the panel. The journal
 * methods wrap authenticated local SQLite transitions and resolvePlan reads
 * the current owner, Run generation, runtime instance, and workspace plan.
 * The caller must deliberately request launch; there is no repair timer.
 */
export async function launchLeadOnce(orca, intent, {journal,resolvePlan} = {}) {
  if (!intent || !keys.filter(k=>k!=='generation').every(k=>valid(intent[k])) ||
      intent.hostId!=='local' || !Number.isSafeInteger(intent.generation) ||
      intent.generation<1 || intent.generation>2**31-1 ||
      typeof resolvePlan!=='function' ||
      !['begin','acknowledge','readAck','register'].every(k=>typeof journal?.[k]==='function')) {
    return status('UNAVAILABLE');
  }
  const target = Object.freeze(Object.fromEntries(keys.map(k=>[k,intent[k]])));
  const samePlan = async () => exact(target,await resolvePlan());
  let consumed = false;
  let started = false;
  let recordedAck = false;
  try {
    if (!ready(orca) || !['workspace.list','agents.list'].every(k=>orca.host.has(k)) ||
        !await samePlan() || !await localWorkspace(orca,target) || !await samePlan())
      return status('UNAVAILABLE');
    let ack = await journal.readAck(target);
    if (!ack) {
      if (!orca.host.has('agent.launch')) return status('UNAVAILABLE');
      const begin = await journal.begin(target);
      if (begin==='SEND_UNCERTAIN') return status('SEND_UNCERTAIN');
      if (begin==='ACKNOWLEDGED') {
        ack = await journal.readAck(target);
      } else if (begin==='SEND_ONCE') {
        consumed = true;
        if (!await samePlan() || !await localWorkspace(orca,target) || !await samePlan())
          return status('CLAIMED_NOT_SENT');
        // No prompt, argument, command or environment from panel or registry.
        started = true;
        const reply = await orca.host.call('agent.launch',{workspaceId:target.workspaceId,agent:target.agent});
        if (!valid(reply?.terminalId)) return status('SEND_UNCERTAIN');
        await journal.acknowledge(target,reply.terminalId);
        recordedAck = true;
        ack = await journal.readAck(target);
        if (ack?.terminalId !== reply.terminalId) return status('ACK_RECORDED_UNVERIFIED');
      } else return status('UNAVAILABLE');
    }
    if (!exact(target,ack) || !valid(ack.terminalId)) return status('ACK_RECORDED_UNVERIFIED');
    recordedAck = true;
    const expected = Object.freeze({...target,terminalId:ack.terminalId});
    const verified = await readLeadLaunch(orca,expected,async () => {
      if (!await samePlan()) return null;
      const currentAck = await journal.readAck(target);
      return await samePlan() ? currentAck : null;
    });
    if (verified.status!=='PANE_BINDING_OBSERVED') return status('ACK_RECORDED_UNVERIFIED');
    await journal.register(verified.binding);
    return status('PANE_BINDING_RECORDED');
  } catch {
    if (recordedAck) return status('ACK_RECORDED_UNVERIFIED');
    if (started) return status('SEND_UNCERTAIN');
    return status(consumed ? 'CLAIMED_NOT_SENT' : 'UNAVAILABLE');
  }
}
