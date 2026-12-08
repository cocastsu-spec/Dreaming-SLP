// Panel-local compose state. Pending payloads cannot move between Runs or be edited on retry.
const blank = Object.freeze({goal:'',scope:'',output:'',criterion:'',extraCriteria:Object.freeze([]),nextCriterion:1,path:'',extraPaths:Object.freeze([]),nextPath:1,pending:null});
const fields = new Set(['goal','scope','output','criterion','path']);

export function draftFor(drafts, run) {
  return drafts.get(run) ?? blank;
}

export function editDraft(drafts, run, field, value) {
  const draft=draftFor(drafts,run);
  if (draft.pending || !fields.has(field) || typeof value!=='string') return drafts;
  return new Map(drafts).set(run,{...draft,[field]:value});
}

function changeRows(drafts,run,rows,nextId,limit,action,id,value) {
  const draft = draftFor(drafts, run);
  if (draft.pending) return drafts;
  const current = draft[rows];
  if (action === 'add') {
    if (current.length >= limit) return drafts;
    return new Map(drafts).set(run, {...draft, [nextId]:draft[nextId] + 1,
      [rows]:[...current, {id:draft[nextId], value:''}]});
  }
  if (!current.some(row => row.id === id)) return drafts;
  let changed;
  if (action === 'remove') changed = current.filter(row => row.id !== id);
  else if (action === 'edit' && typeof value === 'string') {
    changed = current.map(row => row.id === id ? {...row, value} : row);
  } else return drafts;
  return new Map(drafts).set(run, {...draft, [rows]:changed});
}

export function changePath(drafts,run,action,id,value) {
  return changeRows(drafts,run,'extraPaths','nextPath',15,action,id,value);
}

export function changeCriterion(drafts,run,action,id,value) {
  return changeRows(drafts,run,'extraCriteria','nextCriterion',99,action,id,value);
}

function criteriaValues(draft) {
  return [draft.criterion,...draft.extraCriteria.map(row=>row.value)];
}

function pathValues(draft) {
  return [draft.path, ...draft.extraPaths.map(row => row.value)];
}

// Count the same Unicode code points as the Kernel and reject lone UTF-16 surrogates.
function taskTextWithin(value, max) {
  return typeof value === 'string' && !/[\ud800-\udfff]/u.test(value) && Array.from(value).length <= max;
}

function hasTaskText(value) {
  // JavaScript trim misses these whitespace characters recognized by Python strip.
  return /[^\s\x1c-\x1f\x85]/u.test(value);
}

export function validTaskText(value, max) {
  return taskTextWithin(value,max) && hasTaskText(value);
}

export function draftReady(draft) {
  const fields = [draft.goal,draft.scope,draft.output];
  const paths = pathValues(draft);
  const criteria = criteriaValues(draft);
  if (!fields.every(value=>validTaskText(value,4096)) ||
      !criteria.every(value=>validTaskText(value,512)) ||
      new Set(criteria).size!==criteria.length ||
      !paths.every(path=>taskTextWithin(path,1024) && !/[\x00-\x1f]/.test(path))) return false;
  // Leave room for the Run ID, request key, and bridge envelope so a draft
  // that cannot be transported is never frozen for an identical retry.
  let bytes = 0;
  for (const char of JSON.stringify({goal:draft.goal,scope:draft.scope,output:draft.output,
    criteria,paths:paths.filter(hasTaskText)})) {
    const code = char.codePointAt(0);
    bytes += code < 0x80 ? 1 : code < 0x800 ? 2 : code < 0x10000 ? 3 : 4;
    if (bytes > 60 * 1024) return false;
  }
  return true;
}

export function freezeDraft(drafts, run, requestId, targetRun = run) {
  const draft=draftFor(drafts,run);
  if (draft.pending) return drafts;
  if (!draftReady(draft) || !/^[a-f0-9-]{36}$/.test(requestId)) throw new Error('INVALID_DRAFT');
  const pending=Object.freeze({run:targetRun,requestId,goal:draft.goal,scope:draft.scope,output:draft.output,
    criteria:Object.freeze(criteriaValues(draft)),paths:Object.freeze(pathValues(draft).filter(hasTaskText))});
  return new Map(drafts).set(run,{...draft,pending});
}

export function restorePendingDraft(drafts, run, payload, targetRun = run) {
  if (!payload || payload.run !== targetRun) return drafts;
  const {goal,scope,output,criteria,paths} = payload;
  const extraCriteria = criteria.slice(1).map((value,index) => ({id:index + 1,value}));
  const extraPaths = paths.slice(1).map((value,index) => ({id:index + 1,value}));
  const pending = Object.freeze({...payload,criteria:Object.freeze([...criteria]),paths:Object.freeze([...paths])});
  return new Map(drafts).set(run,{goal,scope,output,criterion:criteria[0],path:paths[0] ?? '',
    extraCriteria,nextCriterion:extraCriteria.length + 1,extraPaths,nextPath:extraPaths.length + 1,pending});
}

export function ackDraft(drafts, run, requestId) {
  if (draftFor(drafts,run).pending?.requestId!==requestId) return drafts;
  const next=new Map(drafts);
  next.delete(run);
  return next;
}

export function unlockDraft(drafts, run, requestId) {
  const draft = draftFor(drafts,run);
  if (draft.pending?.requestId !== requestId) return drafts;
  return new Map(drafts).set(run,{...draft,pending:null});
}
