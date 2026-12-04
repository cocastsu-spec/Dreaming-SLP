// Panel-local compose state. Pending payloads cannot move between Runs or be edited on retry.
const blank = Object.freeze({goal:'',scope:'',output:'',criterion:'',path:'',pending:null});
const fields = new Set(['goal','scope','output','criterion','path']);

export function draftFor(drafts, run) {
  return drafts.get(run) ?? blank;
}

export function editDraft(drafts, run, field, value) {
  const draft=draftFor(drafts,run);
  if (draft.pending || !fields.has(field) || typeof value!=='string') return drafts;
  return new Map(drafts).set(run,{...draft,[field]:value});
}

export function draftReady(draft) {
  return [draft.goal,draft.scope,draft.output].every(value=>value.trim() && value.length<=4096) &&
    !!draft.criterion.trim() && draft.criterion.length<=512 &&
    draft.path.length<=1024 && !/[\x00-\x1f]/.test(draft.path);
}

export function freezeDraft(drafts, run, requestId) {
  const draft=draftFor(drafts,run);
  if (draft.pending) return drafts;
  if (!draftReady(draft) || !/^[a-f0-9-]{36}$/.test(requestId)) throw new Error('INVALID_DRAFT');
  const pending=Object.freeze({run,requestId,goal:draft.goal,scope:draft.scope,output:draft.output,
    criteria:Object.freeze([draft.criterion]),paths:Object.freeze(draft.path.trim() ? [draft.path] : [])});
  return new Map(drafts).set(run,{...draft,pending});
}

export function ackDraft(drafts, run, requestId) {
  if (draftFor(drafts,run).pending?.requestId!==requestId) return drafts;
  const next=new Map(drafts);
  next.delete(run);
  return next;
}
