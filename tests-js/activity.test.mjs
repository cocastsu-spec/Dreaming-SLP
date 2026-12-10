import assert from 'node:assert/strict';
import { test } from 'node:test';
import { activityRows, appendTimelinePage, applyObservation, disconnect, emptyTimeline, filterActivityRows, fromKernelSnapshot,
  goalStatusScope, loadAttemptTimeline, loadFileChanges, loadGoalStatus, loadPeerTools, observeTimelineHead, peerActivityObservation, peerActivityScope, reopenLastRun, runStopInput, runboxRepositoryPath, saveInitialRunboxRepository, staleRunReceipt, start, summarizeRun, useSnapshot } from '../orca/src/activity.mjs';

const OWN_STORE = '1'.repeat(32);

const observation = {id: 'peer-A', taskId: 'A', execution: 'RUNNING', connected: true, observedAt: 100, generation: 1};
const snapshot = (state, sequence, agents) => useSnapshot(state, {runId: 'run-A', sequence, agents});
const observed = () => snapshot(start('run-A'), 5, [observation]);
const delta = (state, sequence, agent, runId = 'run-A') => applyObservation(state, {runId, sequence, agent});

test('expired heartbeat and reduced motion both stop the pulse without changing the execution text', () => {
  const live = observed();
  assert.equal(activityRows(live, 102)[0].pulse, true);
  assert.equal(activityRows(live, 102, {reducedMotion: true})[0].pulse, false);
  assert.equal(activityRows(live, 102, {reducedMotion: true})[0].execution, 'RUNNING');
  assert.equal(activityRows(live, 10099)[0].pulse, true);
  assert.equal(activityRows(live, 10100)[0].connectivity, 'DISCONNECTED');
  assert.equal(activityRows(live, 10100)[0].pulse, false);
  assert.equal(activityRows(live, 1000000)[0].connectivity, 'DISCONNECTED');
  assert.equal(activityRows(disconnect(live), 102)[0].pulse, false);
});

test('a gap demands a fresh snapshot and an old update cannot revive a stopped peer', () => {
  const live = observed();
  assert.equal(delta(live, 6, observation, 'run-B'), live);
  const gapped = delta(live, 7, observation);
  assert.equal(gapped.gap, true);
  assert.equal(activityRows(gapped, 102)[0].pulse, false);
  const stopped = snapshot(gapped, 7, [{...observation, generation: 2, execution: 'STOPPED'}]);
  const late = delta(stopped, 8, observation);
  assert.equal(activityRows(late, 102)[0].execution, 'STOPPED');
  assert.equal(snapshot(late, 6, [observation]), late);
});

test('twenty peers keep pulses off until a snapshot covers the highest observed gap', () => {
  const peers=Array.from({length:20}, (_,i) => ({...observation,id:'p'+i,
    execution:['RUNNING','WAITING','IDLE','RECOVERING','STOPPED','COMPLETED'][i%6]}));
  const initial=snapshot(start('run-A'),5,peers);
  assert.equal(activityRows(initial,102).filter(row=>row.pulse).length,4);
  const gap=delta(initial,8,peers[0]);
  assert.equal(delta(gap,99,peers[0],'other'),gap);
  const later=delta(gap,10,peers[4]);
  assert.equal(later.cursor,5);
  assert.equal(snapshot(later,9,peers),later);
  assert.equal(activityRows(later,102).some(row=>row.pulse),false);
  const joined=snapshot(later,10,peers.map(row=>({...row,observedAt:110})));
  assert.equal(joined.gap,false);
  assert.equal(activityRows(joined,111).filter(row=>row.pulse).length,4);
  assert.equal(activityRows(joined,111,{reducedMotion:true}).some(row=>row.pulse),false);
  const stale=snapshot(joined,11,peers.map((row,i)=>i===4 ? {...row,execution:'RUNNING'} : row));
  assert.equal(stale,joined);
  assert.equal(activityRows(joined,50000).some(row=>row.pulse),false);
});

test('a newer cursor cannot turn an older Peer attempt back into the active row', () => {
  const prior={...observation,peer:'Peer',attempt:1};
  const others=Array.from({length:19},(_,i)=>({...observation,id:'neighbor-'+i}));
  const first=snapshot(start('run-A'),5,[prior,...others]);
  const newer={...prior,attempt:2,execution:'WAITING',observedAt:110};
  const active=delta(first,6,newer);
  const late=delta(active,7,{...prior,observedAt:111});
  assert.equal(late.cursor,7);
  assert.equal(late.agents.get(prior.id).attempt,2);
  assert.equal(late.agents.get(prior.id).execution,'WAITING');
  assert.equal(activityRows(late,112).find(row=>row.id===prior.id).pulse,false);
  const withoutAttempt=delta(late,8,{...prior,attempt:undefined,observedAt:112});
  assert.equal(withoutAttempt.cursor,8);
  assert.equal(withoutAttempt.agents.get(prior.id).attempt,2);
  assert.equal(snapshot(late,8,[{...prior,observedAt:112},...others]),late);
  assert.equal(snapshot(late,8,[...others,newer]).agents.size,20);
});

test('a delayed running update cannot relight a completed attempt', () => {
  const running={...observation,attempt:2};
  const initial=snapshot(start('run-A'),5,[running]);
  const completed={...running,execution:'COMPLETED',observedAt:105};
  const done=delta(initial,6,completed);
  const wrong=delta(done,7,{...running,observedAt:106});
  assert.equal(wrong.cursor,7);
  assert.equal(activityRows(wrong,107)[0].execution,'COMPLETED');
  assert.equal(activityRows(wrong,107)[0].pulse,false);
  assert.equal(snapshot(wrong,8,[running]),wrong);
  const accepted=delta(wrong,8,{...completed,execution:'ACCEPTED',observedAt:107});
  assert.equal(activityRows(accepted,107)[0].execution,'ACCEPTED');
  assert.equal(activityRows(delta(accepted,9,completed),108)[0].execution,'ACCEPTED');
  const next=delta(done,7,{...running,attempt:3,observedAt:107});
  assert.equal(activityRows(next,108)[0].pulse,true);
});

test('a kernel task in progress is not provider heartbeat evidence', () => {
  const projected = fromKernelSnapshot({stream: 'run/run-A', sequence: 5, generation: 1, state: {
    tasks: {A: {peer: 'peer-A', status: 'IN_PROGRESS'}}
  }});
  assert.deepEqual(activityRows(projected, 100).map(r => [r.execution, r.connectivity, r.pulse]),
    [['UNKNOWN', 'UNVERIFIED', false]]);
});

test('Run Stop supersedes old Peer activity without claiming unconfirmed cancellation', () => {
  const tasks = {
    active:{peer:'peer-a',status:'IN_PROGRESS',attempt:2},
    cancelling:{peer:'peer-b',status:'STOPPING',attempt:1},
    reviewed:{peer:'peer-c',status:'ACCEPTED',attempt:1},
    alreadyStopped:{peer:'peer-d',status:'STOPPED',attempt:1},
  };
  const base = {stream:'run/run-A', sequence:8, generation:2, storeInstance:OWN_STORE};
  const read = (stopped,stopReceipt) => activityRows(fromKernelSnapshot(
    {...base,state:{stopped,stopReceipt,tasks}}),100).map(row=>[row.taskId,row.execution,row.pulse]);
  const pending = [
    ['active','STOPPING',false], ['cancelling','STOPPING',false],
    ['reviewed','ACCEPTED',false], ['alreadyStopped','STOPPED',false],
  ];
  assert.deepEqual(read(true,undefined),pending);
  assert.deepEqual(read(true,{status:'STOPPING'}),pending);
  assert.deepEqual(read(true,{status:'STOPPED'}),[
    ['active','STOPPED',false], ['cancelling','STOPPED',false],
    ['reviewed','ACCEPTED',false], ['alreadyStopped','STOPPED',false],
  ]);
  assert.equal(read(false,{status:'STOPPED'})[0][1],'UNKNOWN');
  assert.equal(tasks.active.status,'IN_PROGRESS');
});

test('Run overview rejects another Run and separates assignment, review, and acceptance', () => {
  const form={stream:'run/A',sequence:3,state:{lead:'L',supervisor:'S',tasks:{
    first:{dependencies:[],status:'REVIEWING',attempt:1,
      history:[{attempt:1,review:{passed:true,findings:['local details']}}],binding:{thread:'opaque'}},
    next:{dependencies:['first'],status:'READY'},
  }}};
  const view=summarizeRun(form,'A');
  assert.equal(view.lead,'L');
  assert.equal(view.supervisor,'S');
  assert.equal(view.taskRows[0].review,'PASSED');
  assert.deepEqual(view.taskRows[1].waitingOn,['first']);
  assert.equal(view.taskRows[1].status,'WAITING_FOR_DEPENDENCIES');
  assert.doesNotMatch(JSON.stringify(view),/local details|opaque/);
  form.state.tasks.first.attempt=2;
  assert.equal(summarizeRun(form,'A').taskRows[0].review,'NOT_RECORDED');
  form.state.tasks.first.status='ACCEPTED';
  assert.equal(summarizeRun(form,'A').taskRows[1].status,'READY');
  assert.throws(()=>summarizeRun(form,'B'),/RUN_SCOPE_MISMATCH/);
  form.state.tasks.next.dependencies=['missing'];
  assert.throws(()=>summarizeRun(form,'A'),/INVALID_TASK_GRAPH/);
});

test('Run graph shows only declared skill IDs and never infers runtime loading', () => {
  const task = {dependencies:[],status:'READY',requiredSkills:['read-doc', 'index.notes'],
    skillBinding:{digest:'internal-digest',path:'internal-path'}};
  const snapshot = {stream:'run/A',sequence:1,state:{lead:'L',supervisor:'S',tasks:{task}}};
  const first = summarizeRun(snapshot,'A').taskRows[0];
  assert.deepEqual(first.requiredSkills,['read-doc','index.notes']);
  assert.doesNotMatch(JSON.stringify(first),/internal-|verified|loaded/i);
  for (const value of [undefined,null,['duplicate','duplicate'],['../../private'],['x\n'],Array(17).fill('x')]) {
    task.requiredSkills=value;
    assert.equal(summarizeRun(snapshot,'A').taskRows[0].requiredSkills,null);
  }
  task.requiredSkills=[];
  assert.deepEqual(summarizeRun(snapshot,'A').taskRows[0].requiredSkills,[]);
  assert.deepEqual(first.requiredSkills,['read-doc','index.notes']);
});

test('timeline refuses cross-Run, stale, missing, and out-of-order pages; resync uses a fresh Run snapshot', () => {
  const row=(sequence,generation=1)=>({sequence,generation,type:'RequestTask'});
  let state=emptyTimeline('A',3);
  const append=(rows,after=state.cursor,runId='A')=>appendTimelinePage(state,{rows,after,runId});
  state=append([row(1)]);
  assert.equal(append([row(2)],1,'B'),state);
  assert.equal(append([row(1)],0),state);
  assert.equal(append([]).gap,true);
  state=append([row(3)]);
  assert.deepEqual(state.rows,[row(1)]);
  assert.equal(state.cursor,1);
  assert.equal(append([row(2)]),state);
  assert.equal(observeTimelineHead(state,'A',2),state);
  state=observeTimelineHead(state,'A',3);
  assert.deepEqual(state,emptyTimeline('A',3));
  state=append([row(1),row(2,2),row(3,2)]);
  assert.equal(append([row(4,1)]).gap,true);
  assert.equal(append([]),state);
  assert.deepEqual(observeTimelineHead(state,'B',8),emptyTimeline('B',8));
});

test('timeline windows keep at most fifty events without losing the page cursor', () => {
  const page=(start,length)=>Array.from({length},(_,i)=>({sequence:start+i,generation:1,type:'RequestTask'}));
  const first=appendTimelinePage(emptyTimeline('A',55),{runId:'A',after:0,rows:page(1,50)});
  const second=appendTimelinePage(first,{runId:'A',after:50,rows:page(51,5)});
  assert.equal(second.rows.length,50);
  assert.equal(second.rows[0].sequence,6);
  assert.equal(second.cursor,55);
  assert.equal(appendTimelinePage(second,{runId:'A',after:55,rows:page(56,51)}).gap,true);
});

test('panel freezes the exact task draft for each Run across navigation and lost acknowledgments', async () => {
  const {ackDraft,draftFor,editDraft,freezeDraft}=await import('../orca/src/task-draft.mjs');
  let drafts=new Map();
  for(const [field,value] of Object.entries({goal:'For A',scope:'local',output:'report',criterion:'correct',path:'C:\\Dữ liệu\\Báo cáo.md'})) {
    drafts=editDraft(drafts,'A',field,value);
  }
  const id='12345678-1234-1234-1234-123456789abc';
  drafts=freezeDraft(drafts,'A',id);
  const payload=draftFor(drafts,'A').pending;
  drafts=editDraft(drafts,'A','goal','Never overwrite frozen payload');
  drafts=editDraft(drafts,'B','goal','For B only');
  assert.equal(draftFor(drafts,'B').pending,null);
  assert.equal(draftFor(drafts,'A').pending,payload);
  assert.deepEqual(payload.paths,['C:\\Dữ liệu\\Báo cáo.md']);
  assert.equal(ackDraft(drafts,'B',id),drafts);
  const after=ackDraft(drafts,'A',id);
  assert.equal(draftFor(after,'A').goal,'');
  assert.equal(draftFor(after,'B').goal,'For B only');
});

test('task path rows preserve literal Windows and Linux refs and never edit a replacement row', async () => {
  const {changePath,draftFor,draftReady,editDraft,freezeDraft} = await import('../orca/src/task-draft.mjs');
  let drafts = new Map();
  const win = String.raw`D:\Dự án thử\đầu vào.md`;
  const linux = '/tmp/Dự án thử/đầu ra.md';
  for (const [field,value] of Object.entries({goal:'A',scope:'local',output:'report',criterion:'correct',path:win})) {
    drafts = editDraft(drafts,'A',field,value);
  }
  drafts = changePath(drafts,'A','add');
  const removed = draftFor(drafts,'A').extraPaths[0].id;
  drafts = changePath(drafts,'A','remove',removed);
  drafts = changePath(drafts,'A','add');
  const current = draftFor(drafts,'A').extraPaths[0].id;
  assert.notEqual(current,removed);
  assert.equal(changePath(drafts,'A','edit',removed,'late edit'),drafts);
  drafts = changePath(drafts,'A','edit',current,linux + '\n');
  assert.equal(draftReady(draftFor(drafts,'A')),false);
  drafts = changePath(drafts,'A','edit',current,linux);
  for (let i=0; i<15; i++) drafts = changePath(drafts,'A','add');
  assert.equal(draftFor(drafts,'A').extraPaths.length,15);
  const frozen = freezeDraft(drafts,'A','12345678-1234-1234-1234-123456789abc');
  assert.deepEqual(draftFor(frozen,'A').pending.paths,[win,linux]);
  assert.equal(changePath(frozen,'A','remove',current),frozen);
  assert.deepEqual(draftFor(frozen,'B').extraPaths,[]);
});

test('refresh reloads only the selected Run, clearing a removed selection without falling back to a neighbor', async () => {
  const {refreshRunSelection} = await import('../orca/src/activity.mjs');
  const calls = [];
  const callbacks = {select: async id => { calls.push(id); }, clear: () => { calls.push('clear'); }};
  await refreshRunSelection('B', ['A','B'], callbacks);
  await refreshRunSelection('B', ['A'], callbacks);
  await refreshRunSelection(null, ['A'], callbacks);
  await assert.rejects(refreshRunSelection('A', {id:'A'}, callbacks), /RUN_INDEX_UNVERIFIED/);
  assert.deepEqual(calls, ['B','clear','clear']);
});

test('Run overview refuses a late snapshot within the same selection, not a lower-sequence different Run', () => {
  const form = {stream:'run/A',sequence:5,state:{lead:'L',supervisor:'S',tasks:{}}};
  const view = summarizeRun(form,'A');
  assert.equal(summarizeRun({...form,sequence:5},'A',view).sequence,5);
  assert.equal(summarizeRun({...form,sequence:6},'A',view).sequence,6);
  assert.throws(()=>summarizeRun({...form,sequence:4},'A',view),/RUN_SNAPSHOT_STALE/);
  assert.equal(summarizeRun({...form,stream:'run/B',sequence:1},'B',view).sequence,1);
});

test('stale Peer Stop controls cannot retarget an identical Task on another Run or generation', async () => {
  const {peerStopInput} = await import('../orca/src/activity.mjs');
  const form = {stream:'run/A',sequence:5,generation:7,storeInstance:OWN_STORE,state:{lead:'L',supervisor:'S',tasks:{
    task:{dependencies:[],peer:'peer-same',attempt:1,status:'ASSIGNED'},
  }}};
  const rows = activityRows(fromKernelSnapshot(form), 100);
  assert.deepEqual(peerStopInput(rows[0], summarizeRun(form,'A')),
    {run:'A',generation:7,taskId:'task',peer:'peer-same',attempt:1,storeInstance:OWN_STORE});
  assert.equal(peerStopInput(rows[0], summarizeRun({...form,stream:'run/B'},'B')), null);
  assert.equal(peerStopInput(rows[0], summarizeRun({...form,generation:8},'A')), null);
  assert.equal(peerStopInput({...rows[0],execution:'STOPPED'}, summarizeRun(form,'A')), null);
  const restored = {...form,storeInstance:'2'.repeat(32)};
  assert.equal(peerStopInput(rows[0], summarizeRun(restored,'A')), null);
  assert.equal(peerStopInput({...rows[0],storeInstance:null}, summarizeRun(form,'A')), null);
  assert.equal(peerStopInput(rows[0], summarizeRun({...form,storeInstance:'bad'},'A')), null);
  assert.equal(peerStopInput(activityRows(fromKernelSnapshot(restored),100)[0],
    summarizeRun(restored,'A')).storeInstance, restored.storeInstance);
});

test('Peer Stop checks current same-Run assignment after refresh without retargeting', async () => {
  const {peerStopInput} = await import('../orca/src/activity.mjs');
  const form = {stream:'run/A',sequence:5,generation:7,storeInstance:OWN_STORE,state:{lead:'L',supervisor:'S',tasks:{
    task:{dependencies:[],peer:'peer-first',attempt:1,status:'IN_PROGRESS'},
    neighbor:{dependencies:[],peer:'peer-neighbor',attempt:1,status:'ASSIGNED'},
  }}};
  const row = activityRows(fromKernelSnapshot(form), 100)[0];
  const current = (update, runState = {}) => summarizeRun({...form,sequence:6,
    state:{...form.state,...runState,tasks:{...form.state.tasks,task:{...form.state.tasks.task,...update}}}},'A');
  assert.equal(peerStopInput(row, current({})).peer, 'peer-first');
  for (const changed of [{attempt:2},{peer:'peer-replacement'},{status:'STOPPING'},
    {status:'STOPPED'},{status:'ACCEPTED'},{status:'READY'},{status:'UNRECOGNIZED'}]) {
    assert.equal(peerStopInput(row, current(changed)), null, JSON.stringify(changed));
  }
  assert.equal(peerStopInput(row, current({}, {stopped:true})), null);
  assert.equal(peerStopInput(row, current({}, {completed:true})), null);
  const replacement = {...row, attempt:2};
  assert.equal(peerStopInput(replacement, current({attempt:2})).attempt, 2);
});

test('File Changes can page past thirty without keeping files from a prior Run, Task, or attempt', async () => {
  const {fileChangesPage} = await import('../orca/src/activity.mjs');
  const scope = {run:'A', taskId:'T', generation:3, sequence:20, attempt:2, storeInstance:OWN_STORE};
  const committed = Array.from({length:31},(_,i)=>({path:'tệp '+i,status:'M'}));
  const pending = [{path:'chưa lưu',index:'?',workingTree:'?'}];
  const receipt = {...scope, committed, pending};
  const first = fileChangesPage(receipt, scope, 0);
  const second = fileChangesPage(receipt, scope, 1);
  assert.equal(first.pages,2);
  assert.equal(first.committed.length,30);
  assert.deepEqual(first.pending,pending);
  assert.deepEqual(second.committed,[committed[30]]);
  assert.deepEqual(second.pending,[]);
  for (const diff of [{run:'B'},{taskId:'Q'},{generation:4},{sequence:21},{attempt:3},{storeInstance:'2'.repeat(32)}]) {
    assert.equal(fileChangesPage(receipt, {...scope,...diff}, 0), null);
  }
  assert.equal(fileChangesPage(receipt, scope, 2),null);
  assert.equal(fileChangesPage({...scope, committed:[], pending:[]}, scope, 0).pages,1);
});

test('File Changes refuses malformed rows instead of rendering a partial or misleading page', async () => {
  const {fileChangesPage, loadFileChanges} = await import('../orca/src/activity.mjs');
  const scope = {run:'A',taskId:'T',generation:3,sequence:20,attempt:2,storeInstance:OWN_STORE};
  const changed = {path:'nhật ký.txt',index:' ',workingTree:'M'};
  const receipt = {...scope,committed:[{path:'mã.js',status:'T'}],pending:[changed]};
  assert.deepEqual(fileChangesPage(receipt,scope,0).pending,[changed]);
  for (const patch of [
    {pending:[null]}, {pending:[{...changed,index:2}]},
    {pending:[{...changed,path:''}]},
    {pending:[...Array(30).fill(changed),{path:'tệp khác',index:'?',workingTree:null}]},
    {pending:[{...changed,body:'not a filename'}]},
    {committed:[{path:'mã.js',status:'unknown'}]},
    {pending:Array(1000).fill(changed)},
  ]) {
    const bad = {...receipt,...patch};
    assert.equal(fileChangesPage(bad,scope,0),null);
    await assert.rejects(loadFileChanges({active:()=>true,observe:async()=>bad,confirm:async()=>scope}),
                        /STALE_WORKTREE_READ/);
  }
});

test('Peer display filter requires the exact Run, generation, store and Kernel snapshot', () => {
  const selection = {runId:'run-A',generation:2,sequence:9,storeInstance:OWN_STORE,status:'OPEN',taskRows:[
    {taskId:'A',peer:'pA',status:'IN_PROGRESS',attempt:2},
    {taskId:'B',peer:'pB',status:'ACCEPTED',attempt:1},
  ]};
  const active = {id:'pA',runId:'run-A',generation:2,kernelSequence:9,storeInstance:OWN_STORE,taskId:'A',peer:'pA',attempt:2,
    execution:'RUNNING',connectivity:'CONNECTED'};
  const stopped = {...active,id:'pB',taskId:'B',peer:'pB',attempt:1,execution:'ACCEPTED',
    connectivity:'DISCONNECTED'};
  const rows = Object.freeze([Object.freeze(active),Object.freeze(stopped),
    {...active,id:'foreign',runId:'run-B'}, {...active,id:'old-generation',generation:1},
    {...active,id:'old-store',storeInstance:'2'.repeat(32)},
    {...active,id:'old-projection',kernelSequence:8},
    {...active,id:'no-identity',storeInstance:null}]);
  assert.deepEqual(filterActivityRows(rows,selection,'all').map(row => row.id),['pA','pB']);
  assert.deepEqual(filterActivityRows(rows,selection,'stoppable'),[active]);
  assert.deepEqual(filterActivityRows(rows,selection,'attention'),[]);
  const disconnected = {...active,connectivity:'DISCONNECTED'};
  const stopping = {...active,execution:'STOPPING'};
  const followUp = {...stopped,attention:'Follow-up needed'};
  assert.deepEqual(filterActivityRows([disconnected,stopping,followUp],selection,'attention'),
    [disconnected,stopping,followUp]);
  assert.deepEqual(filterActivityRows(rows,{...selection,status:'STOP_FENCED'},'stoppable'),[]);
  assert.deepEqual(filterActivityRows(rows,null,'all'),[]);
});

test('Run receipt survives a known transport failure but not scope or identity loss', () => {
  const receipt = Object.freeze({runId:'A',sequence:9,observedAt:1234,tasks:2,accepted:1});
  assert.equal(staleRunReceipt(receipt,'A',new Error('BRIDGE_UNAVAILABLE')),receipt);
  assert.equal(staleRunReceipt(receipt,'A',new Error('OUTCOME_UNCERTAIN')),receipt);
  assert.equal(staleRunReceipt(receipt,'A',new Error('RUN_SNAPSHOT_STALE')),receipt);
  assert.equal(staleRunReceipt(receipt,'B',new Error('OUTCOME_UNCERTAIN')),null);
  for (const code of ['SCOPE_DENIED','NOT_FOUND','RUN_SCOPE_MISMATCH','INVALID_BRIDGE_RESPONSE',
                      'STORE_INSTANCE_CHANGED','STORE_INSTANCE_UNVERIFIED'])
    assert.equal(staleRunReceipt(receipt,'A',new Error(code)),null);
  assert.equal(staleRunReceipt(null,'A',new Error('OUTCOME_UNCERTAIN')),null);
  assert.throws(() => summarizeRun({stream:'run/A',sequence:8,state:{tasks:{}}},'A',receipt),/RUN_SNAPSHOT_STALE/);
});

test('compose keeps ordered distinct criteria intact across pending restore and cancel', async () => {
  const {changeCriterion,draftFor,draftReady,editDraft,freezeDraft,restorePendingDraft,unlockDraft} =
    await import('../orca/src/task-draft.mjs');
  let drafts=new Map();
  for (const [key,value] of Object.entries({goal:'Task',scope:'local',output:'receipt',criterion:'Kiểm tra đầu ra'})) {
    drafts=editDraft(drafts,'A',key,value);
  }
  drafts=changeCriterion(drafts,'A','add');
  const first=draftFor(drafts,'A').extraCriteria[0].id;
  drafts=changeCriterion(drafts,'A','add');
  const last=draftFor(drafts,'A').extraCriteria[1].id;
  const id='12345678-1234-1234-1234-123456789abc';
  assert.equal(draftReady(draftFor(drafts,'A')),false);
  drafts=changeCriterion(drafts,'A','edit',first,'Kiểm tra đầu ra');
  drafts=changeCriterion(drafts,'A','edit',last,'  Giữ dấu và khoảng trắng  ');
  assert.equal(draftReady(draftFor(drafts,'A')),false);
  drafts=changeCriterion(drafts,'A','remove',first);
  assert.equal(changeCriterion(drafts,'A','edit',first,'stale'),drafts);
  drafts=freezeDraft(drafts,'A',id);
  assert.equal(changeCriterion(drafts,'A','remove',last),drafts);
  const payload=draftFor(drafts,'A').pending;
  assert.deepEqual(payload.criteria,['Kiểm tra đầu ra','  Giữ dấu và khoảng trắng  ']);
  let restored=restorePendingDraft(new Map(),'A',payload);
  assert.deepEqual(draftFor(restored,'A').pending.criteria,payload.criteria);
  assert.deepEqual(draftFor(restored,'B').extraCriteria,[]);
  restored=unlockDraft(restored,'A',id);
  const again=freezeDraft(restored,'A','22345678-1234-1234-1234-123456789abc');
  assert.deepEqual(draftFor(again,'A').pending.criteria,payload.criteria);
});

test('Task graph shows prerequisite layers and refuses a cycle instead of partial controls', () => {
  const tasks={
    'A-final':{dependencies:['Y-prepare','B-verify'],status:'READY'},
    'B-verify':{dependencies:['Z-root'],status:'REVIEWING',attempt:1,history:[{attempt:1,review:{passed:true}}]},
    'Y-prepare':{dependencies:[],status:'ACCEPTED'},
    'Z-root':{dependencies:[],status:'ACCEPTED'},
  };
  const source={stream:'run/A',sequence:2,generation:1,state:{lead:'L',supervisor:'S',tasks}};
  const view=summarizeRun(source,'A');
  assert.deepEqual(view.taskRows.map(row=>[row.taskId,row.dependencyLevel]),[
    ['Y-prepare',1],['Z-root',1],['B-verify',2],['A-final',3],
  ]);
  assert.deepEqual(view.taskRows.at(-1).waitingOn,['B-verify']);
  assert.equal(view.taskRows.at(-1).status,'WAITING_FOR_DEPENDENCIES');
  tasks['B-verify'].status='ACCEPTED';
  assert.deepEqual(summarizeRun(source,'A').taskRows.at(-1).waitingOn,[]);
  tasks['Z-root'].dependencies=['A-final'];
  assert.throws(()=>summarizeRun(source,'A'),/INVALID_TASK_GRAPH/);
});

test('late File Changes replies cannot replace the second visit to an unchanged Task sequence', async () => {
  const deferred = () => {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return {promise, resolve};
  };
  const scope = run => ({run,taskId:'same-task',generation:1,sequence:99,attempt:1,storeInstance:OWN_STORE});
  const receipt = (run, path) => ({...scope(run),committed:[],pending:[{path,index:'?',workingTree:'?'}]});
  const oldA = deferred(), oldB = deferred(), oldConfirmationA = deferred();
  let revision = 0, selection = null, display = null, confirmations = 0;
  const visit = (run, observe, confirm = async () => scope(run)) => {
    selection = run;
    const token = ++revision;
    const active = () => selection === run && revision === token;
    return loadFileChanges({active, observe, confirm: async () => { confirmations++; return confirm(); }})
      .then(result => { if (result && active()) display = result.pending[0].path; });
  };
  const waitingA = visit('A', () => oldA.promise);
  const waitingConfirmation = visit('A', async () => receipt('A','lần-cũ.md'), () => oldConfirmationA.promise);
  await Promise.resolve();
  assert.equal(confirmations,1);
  const waitingB = visit('B', () => oldB.promise);
  await visit('A', async () => receipt('A','tệp-mới.md'));
  assert.equal(display,'tệp-mới.md');
  oldB.resolve(receipt('B','tệp-khác.md'));
  await waitingB;
  assert.equal(display,'tệp-mới.md');
  oldA.resolve(receipt('A','tệp-cũ.md'));
  await waitingA;
  assert.equal(display,'tệp-mới.md');
  oldConfirmationA.resolve(scope('A'));
  await waitingConfirmation;
  assert.equal(display,'tệp-mới.md');
  assert.equal(confirmations,2);
});

test('attempt timeline requires the current Run generation and never applies after a view change', async () => {
  const scope={run:'A',taskId:'T',attempt:1,generation:2,sequence:6,storeInstance:OWN_STORE};
  const row={run:'A',taskId:'T',attempt:1,generation:2,through:6,storeInstance:OWN_STORE,currentUncertainOperations:['launch']};
  const load=(observation, active=()=>true, confirm=async()=>scope) =>
    loadAttemptTimeline({observe:async()=>observation, active, confirm});
  assert.equal(await load(row),row);
  for (const different of [{generation:1},{attempt:2},{taskId:'Other'},{run:'B'},{through:5},{storeInstance:'4'.repeat(32)}]) {
    await assert.rejects(load({...row,...different}),/STALE_ATTEMPT_TIMELINE/);
  }
  let visible=true;
  assert.equal(await load(row,()=>visible,async()=>{ visible=false; return scope; }),null);
});

test('MCP permission view cannot publish an old assignment or arm a stale view', async () => {
  const scope={run:'R',taskId:'T',peer:'peer',attempt:3,generation:2,sequence:7,storeInstance:OWN_STORE};
  const receipt={...scope,tools:[{name:'fixture',revision:1,status:'INVOKE_GRANTED'}]};
  const verify=(row, confirmed=scope)=>loadPeerTools({
    active:()=>true, observe:async()=>row, confirm:async()=>confirmed,
  });
  assert.equal(await verify(receipt),receipt);
  for (const different of [{peer:'other'},{taskId:'other'},{attempt:2},{generation:1},{sequence:6},{run:'B'},{storeInstance:'3'.repeat(32)}]) {
    await assert.rejects(verify(receipt,{...scope,...different}),/MCP_ASSIGNMENT_UNVERIFIED/);
  }
  let active=true;
  const stale=loadPeerTools({
    active:()=>active, observe:async()=>receipt, confirm:async()=>{ active=false; return scope; },
  });
  assert.equal(await stale,null);
});

test('Peer Stop stays pinned when 20 Peer rows reorder and unrelated attempts advance', async () => {
  const {peerStopInput} = await import('../orca/src/activity.mjs');
  const tasks = Object.fromEntries(Array.from({length:20},(_,i)=>['T'+i,
    {dependencies:[],peer:'Peer'+i,attempt:1,status:'IN_PROGRESS'}]));
  const form = {stream:'run/A',generation:4,sequence:40,storeInstance:OWN_STORE,
    state:{lead:'L',supervisor:'S',tasks}};
  const rows = activityRows(fromKernelSnapshot(form),100);
  const clicked = rows[16];
  const reversed = Object.fromEntries(Object.entries(tasks).reverse());
  reversed.T8 = {...tasks.T8,attempt:2};
  const next = {...form,sequence:41,state:{...form.state,tasks:reversed}};
  const latest = summarizeRun(next,'A');
  assert.notEqual(activityRows(fromKernelSnapshot(next),100)[16].taskId,clicked.taskId);
  assert.deepEqual(peerStopInput(clicked, latest),{
    run:'A', generation:4, storeInstance:OWN_STORE, taskId:'T16', attempt:1, peer:'Peer16',
  });
  reversed.T16 = {...tasks.T16,attempt:2};
  assert.equal(peerStopInput(clicked,summarizeRun(next,'A')),null);
});

test('only confirmed store replacement can reset the sequence floor', async () => {
  const {loadRunSelection} = await import('../orca/src/activity.mjs');
  const original = {stream:'run/A',sequence:50,storeInstance:OWN_STORE,
    state:{lead:'L',supervisor:'S',tasks:{}}};
  const previous = summarizeRun(original,'A');
  const restored = {...original,sequence:12,storeInstance:'2'.repeat(32)};
  assert.throws(()=>summarizeRun(restored,'A',previous),/STORE_INSTANCE_CHANGED/);
  await assert.rejects(loadRunSelection('A',previous,new Set(),async()=>({...original,sequence:12})),
    /RUN_SNAPSHOT_STALE/);
  const samples = [restored, {...restored,sequence:13}];
  const verified = await loadRunSelection('A',previous,new Set(),async()=>samples.shift());
  assert.equal(samples.length,0);
  assert.equal(verified.rotated,true);
  assert.equal(verified.overview.sequence,13);
  assert.equal(verified.overview.storeInstance,restored.storeInstance);
  const race = [restored,original];
  await assert.rejects(loadRunSelection('A',previous,new Set(),async()=>race.shift()),/STORE_INSTANCE_CHANGED/);
  const regressed = [restored,{...restored,sequence:11}];
  await assert.rejects(loadRunSelection('A',previous,new Set(),async()=>regressed.shift()),/RUN_SNAPSHOT_STALE/);
  await assert.rejects(loadRunSelection('A',verified.overview,new Set([OWN_STORE]),async()=>original),
    /STORE_INSTANCE_UNVERIFIED/);
});

test('a task draft keyed by database stays private and only emits the Run id on submission', async () => {
  const {draftFor,editDraft,freezeDraft,restorePendingDraft} = await import('../orca/src/task-draft.mjs');
  const first=OWN_STORE+':A', second='2'.repeat(32)+':A';
  let drafts=new Map();
  for (const key of ['goal','scope','output','criterion']) drafts=editDraft(drafts,first,key,key);
  drafts=freezeDraft(drafts,first,'12345678-1234-1234-1234-123456789abc','A');
  const payload=draftFor(drafts,first).pending;
  assert.equal(payload.run,'A');
  assert.equal(draftFor(drafts,second).pending,null);
  assert.equal(draftFor(drafts,second).goal,'');
  assert.equal(restorePendingDraft(drafts,second,{...payload,run:'B'},'A'),drafts);
  assert.equal(draftFor(restorePendingDraft(drafts,second,payload,'A'),second).pending.run,'A');
});

test('whole-Run confirmation stays pinned to selected Run, exact state and store', () => {
  const shown={runId:'run-A',status:'OPEN',generation:3,sequence:10,storeInstance:OWN_STORE};
  assert.deepEqual(runStopInput(shown,shown,'run-A'),{run:'run-A',generation:3,sequence:10,storeInstance:OWN_STORE});
  assert.equal(runStopInput(shown,shown,'run-B'),null);
  for (const change of [{generation:4}, {sequence:11}, {storeInstance:'a'.repeat(32)}, {status:'STOP_FENCED'},
    {status:'COMPLETED'}, {runId:'run-B'}]) {
    assert.equal(runStopInput(shown,{...shown,...change},'run-A'),null);
  }
});

test('remembered Run reopens only its indexed identity and never falls back to another Run', async () => {
  const calls=[];
  const run={run:'B',storeInstance:OWN_STORE};
  const open=async (...args)=>{calls.push(args);};
  assert.equal(await reopenLastRun(['A','B'],{readPreference:async()=>run,open}),'OPENED');
  assert.deepEqual(calls,[['B',OWN_STORE]]);
  assert.equal(await reopenLastRun(['A'],{readPreference:async()=>run,open}),'NO_PREFERENCE');
  assert.equal(await reopenLastRun(['A','B'],{readPreference:async()=>({...run,storeInstance:'invalid'}),open}),'NO_PREFERENCE');
  assert.deepEqual(calls,[['B',OWN_STORE]]);
  assert.equal(await reopenLastRun(['A','B'],{readPreference:async()=>run,open:async (...args)=>{
    assert.deepEqual(args,['B',OWN_STORE]);
    throw new Error('STORE_INSTANCE_CHANGED');
  }}),'REPLACED_STORE');
});


test('goal status drops replies after selection moves and rejects a new store or Run version', async () => {
  const selection = {runId:'run-A',storeInstance:OWN_STORE,generation:3,sequence:7};
  const scope = goalStatusScope(selection,'run-A');
  assert.deepEqual(scope,{run:'run-A',storeInstance:OWN_STORE,generation:3,sequence:7});
  assert.equal(goalStatusScope(selection,'run-B'),null);
  const observation = {...scope, status:'NEEDS_EFFECT_RECONCILIATION'};
  assert.equal(await loadGoalStatus({active:()=>true,observe:async()=>observation,confirm:async()=>scope}),observation);
  for (const changed of [{storeInstance:'2'.repeat(32)}, {sequence:8}, {generation:4}, {run:'run-B'}])
    await assert.rejects(loadGoalStatus({active:()=>true,observe:async()=>observation,
      confirm:async()=>({...scope,...changed})}),/^Error: STALE_GOAL_STATUS$/);
  let active = true;
  assert.equal(await loadGoalStatus({active:()=>active,observe:async()=>observation,
    confirm:async()=>{active=false;return scope;}}),null);
  assert.equal(await loadGoalStatus({active:()=>active,observe:async()=>assert.fail('stale view should not read'),
    confirm:async()=>assert.fail('stale view should not read')}),null);
});

test('Task draft counts Unicode code points and never freezes invalid text', async () => {
  const {draftFor,draftReady,editDraft,freezeDraft} = await import('../orca/src/task-draft.mjs');
  const goal = '🧪'.repeat(4096);
  const path = '🧪'.repeat(1024);
  let drafts = new Map();
  for (const [key,value] of Object.entries({goal,scope:'local',output:'receipt',criterion:'Đúng',path})) {
    drafts = editDraft(drafts,'A',key,value);
  }
  assert.equal(draftReady(draftFor(drafts,'A')),true);
  for (const [field,invalid] of [['goal',goal+'x'],['path',path+'x'],['scope','\u0085\u001c'],
    ['criterion','\u0085'],['goal','abc\ud800'],['path','file\udfff']]) {
    assert.equal(draftReady(draftFor(editDraft(drafts,'A',field,invalid),'A')),false,field);
  }
  drafts = editDraft(drafts,'A','path','\u0085');
  assert.deepEqual(draftFor(freezeDraft(drafts,'A','12345678-1234-1234-1234-123456789abc'),'A').pending.paths,[]);
});

test('first-run Runbox setup accepts literal local roots and refuses nonlocal or ambiguous paths', () => {
  for (const path of [String.raw`D:\Kho thử\Dự án`, '/home/test/Kho thử']) {
    assert.equal(runboxRepositoryPath(path), true)
  }
  for (const path of ['', '/', 'D:/', 'D:relative', String.raw`\\server\share`,
    '//server/share', '/a/../b', '/a/./b', ' /tmp/repo', '/tmp/repo\n', '/tmp/\0repo', '/'+'a'.repeat(4096), null]) {
    assert.equal(runboxRepositoryPath(path), false)
  }
})

test('first-run Runbox setup reads back exactly and does not rewrite an existing or unavailable setting', async () => {
  const path = '/tmp/Kho thử'
  for (const [before, readback, expected, writes] of [
    ['',path,'SAVED',[path]], ['',null,'UNVERIFIED',[path]],
    ['/other',path,'UNCHANGED',[]], [null,path,'UNCHANGED',[]],
  ]) {
    let reads = 0
    const saved = []
    assert.equal(await saveInitialRunboxRepository(path, {read: async () => reads++ ? readback : before,
                     write: async value => { saved.push(value) }}), expected)
    assert.deepEqual(saved,writes)
    assert.equal(reads,writes.length ? 2 : 1)
  }
  assert.equal(await saveInitialRunboxRepository('relative', {
    read: async () => assert.fail('invalid path read a setting'), write: async () => assert.fail('invalid path written'),
  }), 'INVALID')
})

test('manual Peer observation cannot promote old, neighbor, or unscoped runtime data', () => {
  const task = {dependencies:[],status:'IN_PROGRESS',attempt:2,peer:'peer'};
  const snapshot = {stream:'run/A',storeInstance:OWN_STORE,sequence:7,generation:1,
    state:{lead:'L',supervisor:'S',stopped:false,tasks:{T:task}}};
  const overview = summarizeRun(snapshot,'A');
  const [row] = activityRows(fromKernelSnapshot(snapshot),100);
  const scope = peerActivityScope(row,overview);
  assert.equal(row.execution,'UNKNOWN');
  assert.deepEqual(scope,{run:'A',taskId:'T',peer:'peer',attempt:2,generation:1,sequence:7,storeInstance:OWN_STORE});
  const nativeActivity={source:'TRUSTED_HOST_OBSERVATION',status:'running',activeTurn:'reported_active',stopProof:'NOT_TESTED'};
  assert.equal(peerActivityObservation({...scope,nativeActivity},scope),'RUNNING');
  assert.equal(peerActivityObservation({...scope,nativeActivity:{...nativeActivity,status:'idle',activeTurn:'reported_none'}},scope),'IDLE');
  assert.equal(peerActivityObservation({...scope,nativeActivity:{status:'UNAVAILABLE',stopProof:'NOT_TESTED'}},scope),'UNAVAILABLE');
  assert.equal(peerActivityObservation({...scope,nativeActivity:{...nativeActivity,status:'idle'}},scope),'UNAVAILABLE');
  assert.equal(peerActivityObservation({...scope,run:'B',nativeActivity},scope),null);
  assert.equal(peerActivityObservation({...scope,sequence:6,nativeActivity},scope),null);
  assert.equal(peerActivityObservation({...scope,nativeActivity:{...nativeActivity,thread:'private'}},scope),null);
  assert.equal(peerActivityScope({...row,kernelSequence:6},overview),null);
});
