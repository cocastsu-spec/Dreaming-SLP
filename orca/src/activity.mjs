/** View-only, per-Run sequencing. This module cannot start or stop an agent. */
const STOPPABLE_TASK = new Set(['ASSIGNED', 'IN_PROGRESS', 'REVIEWING', 'REVISION_REQUIRED']);
const STOP_INELIGIBLE = new Set(['STOPPING', 'STOPPED', 'COMPLETED', 'ACCEPTED']);

const VALID = new Set(['RUNNING', 'WAITING', 'IDLE', 'RECOVERING', 'STOPPING', 'STOPPED', 'COMPLETED', 'ACCEPTED', 'ASSIGNED', 'REVIEWING', 'REVISION_REQUIRED', 'STOPPING', 'STOPPED', 'ASSIGNED', 'REVIEWING', 'REVISION_REQUIRED', 'ACCEPTED']);

function verifiedInstance(id) { return typeof id === 'string' && /^[a-f0-9]{32}$/.test(id) ? id : null; }

function validSequence(x) { return Number.isSafeInteger(x) && x >= 0; }

export function runboxRepositoryPath(path) {
  return typeof path === 'string' && path.length <= 4096 && path === path.trim() &&
    !/[\u0000-\u001f\u007f]/.test(path) &&
    /^(?:[a-z]:[\\/][^\\/]|\/(?!\/)[^/])/i.test(path) &&
    !path.split(/[\\/]/).some(part => part === '.' || part === '..');
}

export async function saveInitialRunboxRepository(path, {read, write}) {
  if (!runboxRepositoryPath(path)) return 'INVALID';
  if (await read() !== '') return 'UNCHANGED';
  await write(path);
  return await read() === path ? 'SAVED' : 'UNVERIFIED';
}

export function start(runId) {
  return {runId, cursor: 0, live: false, gap: false, gapThrough: 0, agents: new Map()};
}

function regresses(current, incoming) {
  if (!current) return false;
  if (incoming.generation !== current.generation) return incoming.generation < current.generation;
  if (Number.isSafeInteger(current.attempt) && current.attempt > 0 &&
      (!Number.isSafeInteger(incoming.attempt) || incoming.attempt < current.attempt)) return true;
  if (current.execution === 'STOPPED' || current.execution === 'ACCEPTED')
    return incoming.execution !== current.execution;
  if (current.execution === 'COMPLETED') {
    const newerAttempt = Number.isSafeInteger(current.attempt) && current.attempt > 0 &&
      Number.isSafeInteger(incoming.attempt) && incoming.attempt > current.attempt;
    return !newerAttempt && !['COMPLETED','ACCEPTED','STOPPED'].includes(incoming.execution);
  }
  return false;
}

export function useSnapshot(state, snapshot) {
  if (snapshot.runId !== state.runId || !validSequence(snapshot.sequence) ||
      snapshot.sequence < Math.max(state.cursor, state.gapThrough) || !Array.isArray(snapshot.agents)) return state;
  const agents = new Map();
  for (const agent of snapshot.agents) {
    if (typeof agent?.id !== 'string' || !validSequence(agent.generation) || agents.has(agent.id) ||
        regresses(state.agents.get(agent.id), agent)) return state;
    agents.set(agent.id, Object.freeze({...agent}));
  }
  return {...state, cursor: snapshot.sequence, agents, live: true, gap: false, gapThrough: 0};
}

export function disconnect(state) {
  return {...state, live: false};
}

export function applyObservation(state, event) {
  if (event?.runId !== state.runId || !validSequence(event.sequence) || event.sequence <= state.cursor) return state;
  const needsSnapshot = () => ({...state, gap: true, live: false, gapThrough: Math.max(state.gapThrough,event.sequence)});
  if (!state.live || state.gap || event.sequence !== state.cursor + 1) return needsSnapshot();
  const agent = event.agent;
  if (typeof agent?.id !== 'string' || !validSequence(agent.generation)) return needsSnapshot();
  const current = state.agents.get(agent.id);
  if (regresses(current, agent)) {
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
    const fresh = age !== null && age >= 0 && age < maxAge;
    const connected = state.live && !state.gap && agent.connected === true && fresh;
    const execution = VALID.has(agent.execution) ? agent.execution : 'UNKNOWN';
    return {id: agent.id, runId: state.runId, kernelSequence: state.kernelSequence ?? null, storeInstance: verifiedInstance(state.storeInstance), generation: agent.generation, taskId: agent.taskId ?? null, peer: agent.peer ?? null, attempt: agent.attempt ?? null, execution,
            connectivity: connected ? 'CONNECTED' : seenAt === null ? 'UNVERIFIED' : 'DISCONNECTED',
            attention: typeof agent.attention === 'string' ? agent.attention : null,
            lastSeen: seenAt, pulse: connected && execution === 'RUNNING' && !reducedMotion};
  });
}

export function runStopInput(rendered, current, selectedRun) {
  // Whole-Run Stop is confirmed against the exact state the owner reviewed.
  if (!rendered || !current || rendered.runId !== selectedRun || current.runId !== selectedRun ||
      rendered.status !== 'OPEN' || current.status !== 'OPEN' ||
      !verifiedInstance(rendered.storeInstance) || rendered.storeInstance !== current.storeInstance ||
      !Number.isSafeInteger(rendered.generation) || rendered.generation < 1 || rendered.generation !== current.generation ||
      !Number.isSafeInteger(rendered.sequence) || rendered.sequence < 1 || rendered.sequence !== current.sequence) return null;
  return {run:selectedRun,generation:rendered.generation,sequence:rendered.sequence,storeInstance:rendered.storeInstance};
}

export function peerStopInput(row, selection) {
  // The control carries its render-time Run/Task/attempt, never whichever
  // Run happens to be selected later when the click arrives.
  if (!row || !selection || row.runId !== selection.runId || row.generation !== selection.generation ||
      !verifiedInstance(row.storeInstance) || row.storeInstance !== selection.storeInstance ||
      !Number.isSafeInteger(row.generation) || row.generation < 1 ||
      !Number.isSafeInteger(row.attempt) || row.attempt < 1 ||
      typeof row.taskId !== 'string' || !row.taskId || typeof row.peer !== 'string' || !row.peer ||
      STOP_INELIGIBLE.has(row.execution)) return null;
  const task = selection.taskRows.find(current => current.taskId === row.taskId);
  if (selection.status !== 'OPEN' || !task || task.peer !== row.peer ||
      task.attempt !== row.attempt || !STOPPABLE_TASK.has(task.status)) return null;
  return {run: row.runId, generation: row.generation, taskId: row.taskId, peer: row.peer, attempt: row.attempt,
    storeInstance: row.storeInstance};
}

/** Manual check, pinned to the row the owner can see; not authority to Stop. */
export function peerActivityScope(row, selection) {
  const target = peerStopInput(row, selection);
  const task = selection?.taskRows?.find(current => current.taskId === row?.taskId);
  if (!target || row.kernelSequence !== selection.sequence ||
      !Number.isSafeInteger(selection.sequence) || selection.sequence < 1 ||
      !['IN_PROGRESS','REVIEWING'].includes(task?.status)) return null;
  return {...target, sequence: selection.sequence};
}

/** Distinguish observations from unknowns and reject provider data in the view. */
export function peerActivityObservation(reply, scope) {
  if (!reply || !scope || Object.keys(reply).sort().join() !==
      'attempt,generation,nativeActivity,peer,run,sequence,storeInstance,taskId' ||
      Object.keys(scope).some(key => reply[key] !== scope[key])) return null;
  const value = reply.nativeActivity;
  if (!value || value.stopProof !== 'NOT_TESTED') return null;
  const fields = Object.keys(value).sort().join();
  if (fields === 'status,stopProof' && value.status === 'UNAVAILABLE') return 'UNAVAILABLE';
  if (fields !== 'activeTurn,source,status,stopProof' || value.source !== 'TRUSTED_HOST_OBSERVATION') return null;
  if (!['idle','running','closed','initializing','error','unknown'].includes(value.status) ||
      !['reported_active','reported_none','unknown'].includes(value.activeTurn)) return null;
  if (value.status === 'running' && value.activeTurn === 'reported_active') return 'RUNNING';
  if (value.status === 'idle' && value.activeTurn === 'reported_none') return 'IDLE';
  return 'UNAVAILABLE';
}

export function filterActivityRows(rows, selection, mode) {
  if (!selection || !verifiedInstance(selection.storeInstance) || !validSequence(selection.sequence)) return [];
  return rows.filter(row => row.runId === selection.runId && row.storeInstance === selection.storeInstance &&
    row.generation === selection.generation && row.kernelSequence === selection.sequence &&
    (mode === 'stoppable' ? peerStopInput(row, selection) !== null :
      mode === 'attention' ? !!row.attention ||
        (!['ACCEPTED','COMPLETED','STOPPED'].includes(row.execution) && row.connectivity !== 'CONNECTED') ||
        ['WAITING','REVISION_REQUIRED','STOPPING','RECOVERING'].includes(row.execution) : true));
}

export function fromKernelSnapshot(snapshot) {
  const runId = snapshot.stream.slice('run/'.length);
  const runStop = snapshot.state.stopped === true
    ? (snapshot.state.stopReceipt?.status === 'STOPPED' ? 'STOPPED' : 'STOPPING') : null;
  const projected = Object.entries(snapshot.state.tasks).flatMap(([taskId, task]) => {
    if (!task.peer) return [];
    const terminal = ['STOPPED','COMPLETED','ACCEPTED'].includes(task.status);
    const execution = runStop && !terminal ? runStop : task.status === 'IN_PROGRESS' ? 'UNKNOWN' : task.status;
    return [{id: task.peer + ':' + taskId, taskId, peer: task.peer, attempt: task.attempt, execution, connected: null,
             observedAt: null, generation: snapshot.generation,
             attention: execution === 'UNKNOWN' ? 'Chưa có tín hiệu runtime đã xác minh' : null}];
  });
  return useSnapshot({...start(runId),storeInstance:verifiedInstance(snapshot.storeInstance),kernelSequence:snapshot.sequence}, {runId, sequence: snapshot.sequence, agents: projected});
}

function orderTaskGraph(rows) {
  const outstanding = new Map(rows.map(row=>[row.taskId,row.dependencies.length]));
  const dependents = new Map(rows.map(row=>[row.taskId,[]]));
  const byId = new Map(rows.map(row=>[row.taskId,row]));
  for (const row of rows) {
    for (const dep of row.dependencies) dependents.get(dep).push(row.taskId);
  }
  let cohort=rows.filter(row=>row.dependencies.length===0).map(row=>row.taskId);
  const ordered=[];
  let level=1;
  while (cohort.length) {
    const next=[];
    for (const id of cohort.sort()) {
      ordered.push({...byId.get(id),dependencyLevel:level});
      for (const successor of dependents.get(id)) {
        const count=outstanding.get(successor)-1;
        outstanding.set(successor,count);
        if (count===0) next.push(successor);
      }
    }
    cohort=next;
    level++;
  }
  if (ordered.length!==rows.length) throw new Error('INVALID_TASK_GRAPH');
  return ordered;
}

export function summarizeRun(snapshot, runId, previous = null) {
  if (!snapshot || snapshot.stream !== 'run/' + runId || !validSequence(snapshot.sequence) ||
      !snapshot.state?.tasks || typeof snapshot.state.tasks !== 'object' || Array.isArray(snapshot.state.tasks)) {
    throw new Error('RUN_SCOPE_MISMATCH');
  }
  if (verifiedInstance(previous?.storeInstance) &&
      snapshot.storeInstance !== previous.storeInstance) throw new Error('STORE_INSTANCE_CHANGED');
  if (previous?.runId === runId && snapshot.sequence < previous.sequence) {
    throw new Error('RUN_SNAPSHOT_STALE');
  }
  const {tasks, lead, supervisor, stopped, completed} = snapshot.state;
  if (![lead, supervisor].every(id => typeof id === 'string' && id.length > 0) || lead === supervisor) {
    throw new Error('INVALID_RUN_TEAM');
  }
  const taskRows = Object.entries(tasks).map(([taskId, task]) => {
    if (!task || !Array.isArray(task.dependencies) ||
        new Set(task.dependencies).size !== task.dependencies.length ||
        task.dependencies.some(dep => typeof dep !== 'string' || dep === taskId || !Object.hasOwn(tasks, dep))) {
      throw new Error('INVALID_TASK_GRAPH');
    }
    const declared = task.requiredSkills;
    const requiredSkills = Array.isArray(declared) && declared.length <= 16 &&
      new Set(declared).size === declared.length &&
      [...declared].every(name => typeof name === 'string' &&
        /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(name))
      ? [...declared] : null;
    const waitingOn = task.dependencies.filter(dep => tasks[dep]?.status !== 'ACCEPTED');
    const status = task.status === 'READY' && waitingOn.length ? 'WAITING_FOR_DEPENDENCIES' :
      (VALID.has(task.status) || ['READY', 'IN_PROGRESS'].includes(task.status) ? task.status : 'UNKNOWN');
    const latest = Array.isArray(task.history) ? task.history.at(-1) : null;
    const review = latest?.attempt === task.attempt ? latest?.review : null;
    return {taskId, peer: typeof task.peer === 'string' ? task.peer : null, attempt: Number.isSafeInteger(task.attempt) ? task.attempt : 0, status, dependencies: [...task.dependencies], waitingOn, requiredSkills,
      review: review?.passed === true ? 'PASSED' : review?.passed === false ? 'FAILED' : 'NOT_RECORDED'};
  });
  return {runId, storeInstance:verifiedInstance(snapshot.storeInstance), generation: snapshot.generation, sequence: snapshot.sequence, lead, supervisor, taskRows:orderTaskGraph(taskRows),
    status: stopped === true ? 'STOP_FENCED' : completed === true ? 'COMPLETED' : 'OPEN'};
}

/** Only a fresh selection may adopt a replacement database; projections may not. */
export async function loadRunSelection(runId, previous, retired, readSnapshot) {
  let snapshot = await readSnapshot();
  let overview = summarizeRun(snapshot,runId);
  if (!overview.storeInstance || retired.has(overview.storeInstance)) throw new Error('STORE_INSTANCE_UNVERIFIED');
  const rotated = !!verifiedInstance(previous?.storeInstance) && previous.storeInstance !== overview.storeInstance;
  if (rotated) {
    // A delayed response must not reset the UI or unlock a stale cursor. Require
    // a second read of the new token at a nonregressing sequence.
    snapshot = await readSnapshot();
    overview = summarizeRun(snapshot,runId,overview);
  } else {
    overview = summarizeRun(snapshot,runId,previous);
  }
  return {snapshot,overview,rotated};
}

/** Keep a noninteractive, content-free receipt only for a known transport interruption. */
export function staleRunReceipt(receipt, requestedRun, error) {
  if (!receipt || receipt.runId !== requestedRun ||
      !['BRIDGE_UNAVAILABLE','OUTCOME_UNCERTAIN','RUN_SNAPSHOT_STALE'].includes(error?.message)) return null;
  return receipt;
}

/** Page one already-authorized advisory observation, without a new Git read. */
export function fileChangesPage(observation, scope, requestedPage) {
  if (!matchesWorktreeRetention(observation,scope) ||
      !Array.isArray(observation.committed) || !Array.isArray(observation.pending) ||
      !Number.isSafeInteger(requestedPage) || requestedPage < 0) return null;
  if (observation.committed.length + observation.pending.length > 1000) return null;
  const hasPath = row => row && typeof row.path === 'string' && row.path.length > 0 && !row.path.includes('\0');
  const marker = value => typeof value === 'string' && value.length === 1 && ' MTADRCU?!'.includes(value);
  if (!observation.committed.every(row => hasPath(row) && Object.keys(row).sort().join() === 'path,status' &&
        typeof row.status === 'string' && row.status.length === 1 && 'ACDMRTUXB'.includes(row.status)) ||
      !observation.pending.every(row => hasPath(row) && Object.keys(row).sort().join() === 'index,path,workingTree' &&
        marker(row.index) && marker(row.workingTree))) return null;
  const size = 30;
  const pages = Math.max(1, Math.ceil(Math.max(observation.committed.length, observation.pending.length) / size));
  if (requestedPage >= pages) return null;
  const start = requestedPage * size;
  return {page: requestedPage, pages, committed: observation.committed.slice(start, start + size),
    pending: observation.pending.slice(start, start + size)};
}

/** Return an observation only if its requesting view survives both awaits. */
async function readConfirmed({active, observe, confirm, matches, stale}) {
  if (!active()) return null;
  try {
    const observation = await observe();
    if (!active()) return null;
    const scope = await confirm();
    if (!active()) return null;
    if (!matches(observation, scope)) throw new Error(stale);
    return observation;
  } catch (error) {
    if (!active()) return null;
    throw error;
  }
}

/** Verify a Git observation without reselecting its Run after an asynchronous read. */
export function loadFileChanges(request) {
  return readConfirmed({...request, matches: (observation, scope) => fileChangesPage(observation, scope, 0),
    stale:'STALE_WORKTREE_READ'});
}

export function matchesWorktreeRetention(row, scope) {
  return !!row && !!scope && !!verifiedInstance(scope.storeInstance) &&
    ['run','taskId','attempt','generation','sequence','storeInstance'].every(key=>row[key]===scope[key]);
}

export function loadWorktreeRetention(request) {
  return readConfirmed({...request,matches:matchesWorktreeRetention,stale:'STALE_WORKTREE_READ'});
}

export function goalStatusScope(selection, run) {
  if (!selection || selection.runId !== run || !verifiedInstance(selection.storeInstance) ||
      !Number.isSafeInteger(selection.generation) || selection.generation < 1 ||
      !Number.isSafeInteger(selection.sequence) || selection.sequence < 1) return null;
  return {run, generation:selection.generation, sequence:selection.sequence, storeInstance:selection.storeInstance};
}

export function matchesGoalStatus(row, scope) {
  return !!row && !!scope && !!verifiedInstance(scope.storeInstance) &&
    ['run','generation','sequence','storeInstance'].every(key=>row[key]===scope[key]);
}

export function loadGoalStatus(request) {
  return readConfirmed({...request,matches:matchesGoalStatus,stale:'STALE_GOAL_STATUS'});
}

export function loadAttemptTimeline(request) {
  return readConfirmed({...request, matches: (row, scope) => (
    row && scope && row.run === scope.run && row.taskId === scope.taskId && row.attempt === scope.attempt &&
    row.generation === scope.generation && row.through === scope.sequence &&
    verifiedInstance(row.storeInstance) && row.storeInstance === scope.storeInstance
  ), stale:'STALE_ATTEMPT_TIMELINE'});
}

export function loadPeerTools(request) {
  return readConfirmed({...request, matches: (row, scope) => (
    row && scope && verifiedInstance(row.storeInstance) && ['run','taskId','peer','attempt','generation','sequence','storeInstance'].every(key => row[key] === scope[key]) &&
    Array.isArray(row.tools)
  ), stale:'MCP_ASSIGNMENT_UNVERIFIED'});
}

export async function reopenLastRun(available, {readPreference, open}) {
  // A preference is a hint, not new authority to attach sessions or operate
  // on restored data. Only an owner's explicit selection may adopt a new store.
  const hint = await readPreference();
  if (!hint || typeof hint.run !== 'string' || !available.includes(hint.run) ||
      !verifiedInstance(hint.storeInstance)) return 'NO_PREFERENCE';
  try {
    await open(hint.run,hint.storeInstance);
    return 'OPENED';
  } catch (error) {
    return error?.message === 'STORE_INSTANCE_CHANGED' ? 'REPLACED_STORE' : 'UNAVAILABLE';
  }
}

/** Refresh only the selected Run; an authoritative list may remove it. */
export async function refreshRunSelection(runId, available, {select, clear}) {
  if (!runId) return;
  if (!Array.isArray(available) || !available.every(id => typeof id === 'string')) {
    clear();
    throw new Error('RUN_INDEX_UNVERIFIED');
  }
  if (!available.includes(runId)) {
    clear();
    return;
  }
  await select(runId);
}

export function emptyTimeline(runId, knownHead = 0) {
  return {runId, cursor: 0, knownHead, gap: false, rows: []};
}

export function observeTimelineHead(state, runId, sequence) {
  if (!validSequence(sequence)) return state;
  if (state.runId !== runId) return emptyTimeline(runId, sequence);
  if (state.gap) return sequence < state.knownHead ? state : emptyTimeline(runId, sequence);
  return {...state, knownHead: Math.max(state.knownHead, sequence)};
}

export function appendTimelinePage(state, {runId, after, rows}) {
  // A stale reply from a different selection or page cannot reset a good cursor.
  if (runId !== state.runId || after !== state.cursor || state.gap) return state;
  if (!Array.isArray(rows) || rows.length > 50 || (!rows.length && state.knownHead > after)) {
    return {...state, gap: true};
  }
  let generation = state.rows.at(-1)?.generation ?? 0;
  for (const [index, row] of rows.entries()) {
    if (!row || row.sequence !== after + index + 1 || !validSequence(row.sequence) ||
        !validSequence(row.generation) || row.generation < generation ||
        typeof row.type !== 'string' || !/^[a-z][a-z0-9_]{0,79}$/i.test(row.type)) {
      return {...state, gap: true};
    }
    generation = row.generation;
  }
  if (!rows.length) return state;
  const cursor = rows.at(-1).sequence;
  return {...state, cursor, knownHead: Math.max(state.knownHead, cursor), rows: [...state.rows, ...rows].slice(-50)};
}
