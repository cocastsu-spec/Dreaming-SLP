/** Read-only projection of pinned Orca 1.4.290 agent state, not a provider heartbeat. */
const STATES = new Set(['working', 'waiting', 'blocked', 'done']);
const OPAQUE = /^[^\u0000-\u001f\u007f]{1,512}$/u;
const valid = value => typeof value === 'string' && OPAQUE.test(value);
const clockValid = value => Number.isSafeInteger(value) && value >= 0;
const unknown = () => ({status: 'UNAVAILABLE', stopProof: 'NOT_TESTED'});

export async function readOrcaActivity(orca, binding, resolveCurrent, clock = Date.now) {
  // The caller must resolve this owner-bound selection from an exact launch receipt,
  // never panel parameters, path guesses, focused workspace, or an agent title.
  if (!binding || !['run','task','peer','workspaceId','terminalId','sessionId'].every(key => valid(binding[key])) ||
      !['generation','attempt'].every(key => Number.isSafeInteger(binding[key]) && binding[key] > 0) ||
      binding.hostId !== 'local' || typeof resolveCurrent !== 'function') return unknown();
  const exact = Object.freeze({...binding});
  const keys = ['run','task','peer','generation','attempt','hostId','workspaceId','terminalId','sessionId'];
  const same = async () => {
    const current = await resolveCurrent();
    return current && keys.every(key => exact[key] === current[key]);
  };
  try {
    const minor = orca?.api?.minor;
    if (orca?.api?.major !== 1 || !Number.isSafeInteger(minor) || minor < 10 ||
        !await same() || !orca.host.has('agents.list')) return unknown();
    const response = await orca.host.call('agents.list', {workspaceId: exact.workspaceId});
    if (!Array.isArray(response?.agents) || response.agents.length > 4096) return unknown();
    // Ambiguous terminal rows are not repaired by picking the apparently correct one.
    const rows = response.agents.filter(row => row?.terminalId === exact.terminalId);
    const row = rows.length === 1 ? rows[0] : null;
    const readAt = clock();
    if (!row || row.sessionId !== exact.sessionId || !STATES.has(row.state) ||
        !clockValid(row.stateStartedAt) || !clockValid(readAt) || row.stateStartedAt > readAt ||
        !await same()) return unknown();
    return {status:'OBSERVED', source:'ORCA_AGENT_LIST', state:row.state,
      stateStartedAt:row.stateStartedAt, readAt, heartbeatAt:null, stopProof:'NOT_TESTED'};
  } catch {
    // The host may not expose or permit explicit workspace reads on this installation.
    return unknown();
  }
}
