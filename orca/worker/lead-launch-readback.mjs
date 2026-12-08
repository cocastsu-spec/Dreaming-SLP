/** Read-only corroboration of a persisted local Orca agent.launch receipt. */
const ID = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}(?![\s\S])/u;
const valid = value => typeof value === 'string' && ID.test(value);
const fields = ['run','generation','lead','launchId','runtimeId','projectId','workspaceId','terminalId','agent'];
const opaqueResult = status => ({status,binding:null});

/**
 * ack: a trusted local launch journal entry with the terminal ID from the
 * vendor ACK. resolveCurrent must revalidate that journal entry, local runtime,
 * owner and generation, not synthesize them from the panel's current values.
 * A missing ACK is not recoverable here by listing candidate panes.
 */
export async function readLeadLaunch(orca, ack, resolveCurrent) {
  if (!ack || typeof resolveCurrent !== 'function' ||
      !fields.filter(key => key !== 'generation').every(key => valid(ack[key])) ||
      !Number.isSafeInteger(ack.generation) || ack.generation < 1 || ack.generation > 2**31-1 ||
      ack.hostId !== 'local') return opaqueResult('UNAVAILABLE');
  const exact = Object.freeze(Object.fromEntries(fields.map(key => [key,ack[key]])));
  const same = async () => {
    const next = await resolveCurrent();
    return next?.hostId === 'local' && fields.every(key => next[key] === exact[key]);
  };
  const sameWorkspace = async () => {
    const reply = await orca.host.call('workspace.list',{});
    if (reply?.truncated !== false || !Array.isArray(reply.workspaces) || reply.workspaces.length > 4096) return false;
    const rows = reply.workspaces.filter(row => row?.id === exact.workspaceId);
    return rows.length === 1 && rows[0].hostId === 'local' &&
      rows[0].kind === 'worktree' && rows[0].projectId === exact.projectId;
  };
  try {
    if (orca?.api?.major !== 1 || !Number.isSafeInteger(orca.api.minor) || orca.api.minor < 10 ||
        !['workspace.list','agents.list'].every(method => orca.host.has(method)) ||
        !await same() || !await sameWorkspace() || !await same()) return opaqueResult('UNAVAILABLE');
    const reply = await orca.host.call('agents.list',{workspaceId:exact.workspaceId});
    if (!Array.isArray(reply?.agents) || reply.agents.length > 4096) return opaqueResult('UNAVAILABLE');
    const rows = reply.agents.filter(row => row?.terminalId === exact.terminalId);
    const sessionId = rows[0]?.sessionId;
    if (rows.length !== 1 || rows[0].agent !== exact.agent || !valid(sessionId) ||
        reply.agents.filter(row => row?.sessionId === sessionId).length !== 1 ||
        !await sameWorkspace() || !await same() ||
        rows[0].sessionId !== sessionId) return opaqueResult('UNAVAILABLE');

    // No title, path, prompt, account or provider-thread data leaves this
    // boundary. This is a host correlation, not focus or native readiness.
    const {projectId,agent,...selection} = exact;
    return {status:'PANE_BINDING_OBSERVED',binding:{...selection,hostId:'local',sessionId}};
  } catch {
    return opaqueResult('UNAVAILABLE');
  }
}
