/** View-only, per-Run sequencing. This module cannot start or stop an agent. */
const VALID = new Set(['RUNNING', 'WAITING', 'IDLE', 'RECOVERING', 'STOPPING', 'STOPPED', 'COMPLETED', 'ACCEPTED', 'ASSIGNED', 'REVIEWING', 'REVISION_REQUIRED', 'STOPPING', 'STOPPED', 'ASSIGNED', 'REVIEWING', 'REVISION_REQUIRED', 'ACCEPTED']);

function validSequence(x) { return Number.isSafeInteger(x) && x >= 0; }

export function start(runId) {
  return {runId, cursor: 0, live: false, gap: false, agents: new Map()};
}

export function useSnapshot(state, snapshot) {
  if (snapshot.runId !== state.runId || !validSequence(snapshot.sequence) ||
      snapshot.sequence < state.cursor || !Array.isArray(snapshot.agents)) return state;
  const agents = new Map();
  for (const agent of snapshot.agents) {
    if (typeof agent?.id !== 'string' || !validSequence(agent.generation) || agents.has(agent.id)) return state;
    agents.set(agent.id, Object.freeze({...agent}));
  }
  return {...state, cursor: snapshot.sequence, agents, live: true, gap: false};
}

export function disconnect(state) {
  return {...state, live: false};
}

export function applyObservation(state, event) {
  if (event?.runId !== state.runId || !validSequence(event.sequence) || event.sequence <= state.cursor) return state;
  if (!state.live || state.gap || event.sequence !== state.cursor + 1) return {...state, gap: true, live: false};
  const agent = event.agent;
  if (typeof agent?.id !== 'string' || !validSequence(agent.generation)) return {...state, gap: true, live: false};
  const current = state.agents.get(agent.id);
  if (current && (agent.generation < current.generation ||
      (agent.generation === current.generation && current.execution === 'STOPPED' && agent.execution !== 'STOPPED'))) {
    return {...state, cursor: event.sequence};
  }
  const agents = new Map(state.agents);
  agents.set(agent.id, Object.freeze({...agent}));
  return {...state, cursor: event.sequence, agents};
}

export function activityRows(state, now, {maxAge = 10000, reducedMotion = false} = {}) {
  return Array.from(state.agents.values()).map(agent => {
    const seenAt = Number.isFinite(agent.observedAt) ? agent.observedAt : null;
    const age = seenAt !== null && Number.isFinite(now) ? now - seenAt : null;
    const fresh = age !== null && age >= 0 && age <= maxAge;
    const connected = state.live && !state.gap && agent.connected === true && fresh;
    const execution = VALID.has(agent.execution) ? agent.execution : 'UNKNOWN';
    return {id: agent.id, taskId: agent.taskId ?? null, peer: agent.peer ?? null, attempt: agent.attempt ?? null, execution,
            connectivity: connected ? 'CONNECTED' : seenAt === null ? 'UNVERIFIED' : 'DISCONNECTED',
            attention: typeof agent.attention === 'string' ? agent.attention : null,
            lastSeen: seenAt, pulse: connected && execution === 'RUNNING' && !reducedMotion};
  });
}

export function fromKernelSnapshot(snapshot) {
  const runId = snapshot.stream.slice('run/'.length);
  const projected = Object.entries(snapshot.state.tasks).flatMap(([taskId, task]) => {
    if (!task.peer) return [];
    const execution = task.status === 'IN_PROGRESS' ? 'UNKNOWN' : task.status;
    return [{id: task.peer + ':' + taskId, taskId, peer: task.peer, attempt: task.attempt, execution, connected: null,
             observedAt: null, generation: snapshot.generation,
             attention: execution === 'UNKNOWN' ? 'Chưa có tín hiệu runtime đã xác minh' : null}];
  });
  return useSnapshot(start(runId), {runId, sequence: snapshot.sequence, agents: projected});
}
