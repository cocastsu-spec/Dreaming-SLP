/** Optional local Orca Lead pane focus. Requires a trusted owner-bound launch registry. */
const KEYS = ['run','generation','lead','launchId','hostId','runtimeId','projectId','workspaceId','terminalId','sessionId'];
const OPAQUE = /^[^\u0000-\u001f\u007f]{1,512}$/u;
const available = status => ({status, exactPaneReadback: 'NOT_AVAILABLE'});

/**
 * binding is captured at control render, from the host registry, not panel
 * input. resolveCurrent independently rechecks owner and the current Lead.
 * This function has no fallback to the active workspace or another Lead.
 */
export async function focusLeadPane(orca, binding, resolveCurrent) {
  const valid = value => typeof value === 'string' && OPAQUE.test(value);
  if (!binding || !KEYS.filter(key => key !== 'generation').every(key => valid(binding[key])) ||
      !Number.isSafeInteger(binding.generation) || binding.generation < 1 ||
      binding.hostId !== 'local' || typeof resolveCurrent !== 'function') return available('UNAVAILABLE');
  const exact = Object.freeze(Object.fromEntries(KEYS.map(key => [key,binding[key]])));
  const same = async () => {
    const current = await resolveCurrent();
    return current && KEYS.every(key => exact[key] === current[key]);
  };
  const sameWorkspace = async () => {
    const reply = await orca.host.call('workspace.list',{});
    if (reply?.truncated !== false || !Array.isArray(reply.workspaces) || reply.workspaces.length > 4096) return false;
    const matching = reply.workspaces.filter(row => row?.id === exact.workspaceId);
    return matching.length === 1 && matching[0].hostId === 'local' &&
      matching[0].kind === 'worktree' && matching[0].projectId === exact.projectId;
  };
  const samePane = async () => {
    const list = await orca.host.call('agents.list',{workspaceId:exact.workspaceId});
    if (!Array.isArray(list?.agents) || list.agents.length > 4096) return false;
    const terminals = list.agents.filter(row => row?.terminalId === exact.terminalId);
    const sessions = list.agents.filter(row => row?.sessionId === exact.sessionId);
    return terminals.length === 1 && sessions.length === 1 && terminals[0] === sessions[0];
  };
  let invoked = false;
  try {
    if (orca?.api?.major !== 1 || !Number.isSafeInteger(orca.api.minor) || orca.api.minor < 10 ||
        !['workspace.list','agents.list','terminal.focus','workspace.readContext'].every(method => orca.host.has(method)) ||
        !await same() || !await sameWorkspace() || !await samePane() ||
        !await sameWorkspace() || !await same()) return available('UNAVAILABLE');

    // Do not retry a focus response that was lost or superseded; the person
    // may already have switched to another native pane intentionally.
    invoked = true;
    const reply = await orca.host.call('terminal.focus',{terminalId:exact.terminalId});
    if (reply?.focused === false) return available('NOT_FOCUSED');
    if (reply?.focused !== true) return available('UNVERIFIED');
    const context = await orca.host.call('workspace.readContext',{});
    if (context?.workspaceId !== exact.workspaceId || !Array.isArray(context.terminals) ||
        context.terminals.filter(row => row?.id === exact.terminalId).length !== 1 ||
        !await sameWorkspace() || !await samePane() || !await same()) return available('UNVERIFIED');
    // The pinned API reports which workspace is active and its members,
    // not which pane has keyboard focus. Don't turn vendor ACK into readback.
    return available('WORKSPACE_CONFIRMED');
  } catch {
    return available(invoked ? 'UNVERIFIED' : 'UNAVAILABLE');
  }
}
