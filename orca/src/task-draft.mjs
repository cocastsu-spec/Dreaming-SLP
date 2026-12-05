// Panel-local compose state. Pending payloads cannot move between Runs or be edited on retry.
const blank = Object.freeze({goal:'',scope:'',output:'',criterion:'',path:'',extraPaths:Object.freeze([]),nextPath:1,pending:null});
const fields = new Set(['goal','scope','output','criterion','path']);

export function draftFor(drafts, run) {
  return drafts.get(run) ?? blank;
}

export function editDraft(drafts, run, field, value) {
  const draft=draftFor(drafts,run);
  if (draft.pending || !fields.has(field) || typeof value!=='string') return drafts;
  return new Map(drafts).set(run,{...draft,[field]:value});
}

export function changePath(drafts, run, action, id, value) {
  const draft = draftFor(drafts, run);
  if (draft.pending) return drafts;
  const current = draft.extraPaths;
  if (action === 'add') {
    if (current.length >= 15) return drafts;
    return new Map(drafts).set(run, {...draft, nextPath:draft.nextPath + 1,
      extraPaths:[...current, {id:draft.nextPath, value:''}]});
  }
  if (!current.some(row => row.id === id)) return drafts;
  let extraPaths;
  if (action === 'remove') extraPaths = current.filter(row => row.id !== id);
  else if (action === 'edit' && typeof value === 'string') {
    extraPaths = current.map(row => row.id === id ? {...row, value} : row);
  } else return drafts;
  return new Map(drafts).set(run, {...draft, extraPaths});
}

function pathValues(draft) {
  return [draft.path, ...draft.extraPaths.map(row => row.value)];
}

export function draftReady(draft) {
  const fields = [draft.goal,draft.scope,draft.output];
  const paths = pathValues(draft);
  if (!fields.every(value=>value.trim() && value.length<=4096) ||
      !draft.criterion.trim() || draft.criterion.length>512 ||
      !paths.every(path=>path.length<=1024 && !/[\x00-\x1f]/.test(path))) return false;
  // Leave room for the Run ID, request key, and bridge envelope so a draft
  // that cannot be transported is never frozen for an identical retry.
  let bytes = 0;
  for (const char of JSON.stringify({goal:draft.goal,scope:draft.scope,output:draft.output,
    criteria:[draft.criterion],paths:paths.filter(path => path.trim())})) {
    const code = char.codePointAt(0);
    bytes += code < 0x80 ? 1 : code < 0x800 ? 2 : code < 0x10000 ? 3 : 4;
    if (bytes > 60 * 1024) return false;
  }
  return true;
}

export function freezeDraft(drafts, run, requestId) {
  const draft=draftFor(drafts,run);
  if (draft.pending) return drafts;
  if (!draftReady(draft) || !/^[a-f0-9-]{36}$/.test(requestId)) throw new Error('INVALID_DRAFT');
  const pending=Object.freeze({run,requestId,goal:draft.goal,scope:draft.scope,output:draft.output,
    criteria:Object.freeze([draft.criterion]),paths:Object.freeze(pathValues(draft).filter(path => path.trim()))});
  return new Map(drafts).set(run,{...draft,pending});
}

export function restorePendingDraft(drafts, run, payload) {
  if (!payload || payload.run !== run) return drafts;
  const {goal,scope,output,criteria,paths} = payload;
  const extraPaths = paths.slice(1).map((value,index) => ({id:index + 1,value}));
  const pending = Object.freeze({...payload,criteria:Object.freeze([...criteria]),paths:Object.freeze([...paths])});
  return new Map(drafts).set(run,{goal,scope,output,criterion:criteria[0],path:paths[0] ?? '',
    extraPaths,nextPath:extraPaths.length + 1,pending});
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
