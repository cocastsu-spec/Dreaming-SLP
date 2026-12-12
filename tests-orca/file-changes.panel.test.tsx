// Copy into the staged plugin's src/ and run with the pinned Orca CLI.
import { assert, mockHost, mount, test } from 'orca/testing'
import * as panel from './panel'

const ids = ['run-a', 'run-b']
const files = ['dấu riêng A.md', 'dấu riêng B.md']
const common = 'tệp chung.md'
const storeInstance = 'a'.repeat(32)
const scope = run => ({ run, storeInstance, sequence: 3, generation: 1, taskId: 'same-task', attempt: 1 })
const snapshot = ({ run }) => ({
  stream: 'run/' + run, storeInstance, sequence: 3, generation: 1,
  state: {
    objective: run, lead: 'lead-' + run, supervisor: 'supervisor-' + run,
    stopped: false, completed: false, taskRequests: {},
    tasks: { 'same-task': { status: 'ASSIGNED', attempt: 1, dependencies: [], peer: 'peer-' + run } },
  },
})
const modified = path => ({ path, index: ' ', workingTree: 'M' })

test('File Changes are cleared on Run switch and only show the chosen Run', async () => {
  const reads = []
  let aCommitted = false
  const host = mockHost({ requests: {
    'dreaming.health': { backend: 'protocol-ready' },
    'dreaming.runs': ids,
    'dreaming.lastOpenRun': null,
    'dreaming.activityFilter': { mode: 'all' },
    'dreaming.bots': [],
    'dreaming.pendingCreate': null, 'dreaming.pendingBotCreate': null,
    'dreaming.pendingTaskRequest': null,
    'dreaming.snapshot': snapshot,
    'dreaming.rememberOpenRun': ({ run, storeInstance }) => ({ run, storeInstance }),
    'dreaming.worktreeChanges': request => {
      const ix = ids.indexOf(request.run)
      assert.ok(ix >= 0)
      assert.deepEqual(request, scope(ids[ix]))
      reads.push(request.run)
      return { ...request,
        committed: ix === 0 && aCommitted ? [{path: files[0], status: 'A'}, {path: common, status: 'M'}] : [],
        pending: ix === 0 && aCommitted ? [] : [modified(common), {path: files[ix], index: '?', workingTree: '?'}],
      }
    },
  }})
  const view = await mount(panel, { host })
  const find = text => view.find({ type: 'Text', text })
  const pendingMarker = path => '? / ? · ' + path
  const hidden = () => {
    assert.equal(view.find({ type: "Heading", text: "File Changes" }), null)
    for (const path of files) {
      assert.equal(find(pendingMarker(path)), null)
      assert.equal(find('A · ' + path), null)
    }
  }
  const show = async i => {
    await view.press({ text: ids[i] })
    hidden()
    await view.press({ text: 'Xem file thay đổi' })
    const headings = view.findAll({ type: 'Heading' }).map(item => item.text)
    assert.deepEqual(headings.slice(0, 2), ['Dreaming-SLP', 'File Changes'])
    assert.ok(find('Run ' + ids[i] + ' · Task same-task · Lần giao 1'))
    assert.equal(find('Run ' + ids[1-i] + ' · Task same-task · Lần giao 1'), null)
    if (i === 0 && aCommitted) {
      assert.ok(find('Đã commit: 2 · Chưa commit: 0'))
      assert.ok(find('A · ' + files[0]))
      assert.ok(find('M · ' + common))
    } else {
      assert.ok(find('Đã commit: 0 · Chưa commit: 2'))
      assert.ok(find(pendingMarker(files[i])))
      assert.ok(find('– / M · ' + common))
    }
    assert.equal(find(pendingMarker(files[1-i])), null)
    assert.equal(find('A · ' + files[1-i]), null)
  }
  try {
    hidden()
    await show(0)
    assert.equal(view.find({ type: 'Input', label: 'Mục tiêu Run' }), null)
    await view.press({ text: 'Xem file thay đổi' })
    assert.ok(find(pendingMarker(files[0])))
    await view.press({ text: 'Về tổng quan Run' })
    hidden()
    assert.ok(view.find({ type: 'Input', label: 'Mục tiêu Run' }))
    await view.press({ text: 'Xem file thay đổi' })
    assert.ok(find(pendingMarker(files[0])))
    await show(1)
    await show(0)
    aCommitted = true
    await show(1)
    await show(0)
    assert.deepEqual(reads, ['run-a', 'run-a', 'run-a', 'run-b', 'run-a', 'run-b', 'run-a'])
    assert.deepEqual(view.errors, [])
  } finally { await view.unmount() }
})

test('Browser status separates a blocked staged dependency from recorded tab control', async () => {
  const host=mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[], 'dreaming.reducedMotion':{enabled:true},
    'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
    'dreaming.snapshot':snapshot, 'dreaming.rememberOpenRun':request=>request,
    'dreaming.browserControlOverview':request=>({...request,source:'RECORDED_CONTROL_ONLY',state:'RECORDED',
      assignedActor:1,ownerTakeover:0,nativeProcess:'NOT_TESTED',pluginRegistry:{epoch:1,backend:'NOT_PROBED',
        active:{registry:'DEPENDENCIES_READY',blockedDependencies:[]},
        candidate:{registry:'DEPENDENCIES_UNAVAILABLE',blockedDependencies:['slp-runbox']}}}),
  }})
  const view=await mount(panel,{host})
  const find=text=>view.find({type:'Text',text})
  const blocked='Bản chờ bật: Thành phần chưa sẵn sàng: slp-runbox.'
  try {
    await view.press({text:'run-a'})
    assert.equal(find(blocked),null)
    await view.press({text:'Đọc trạng thái trình duyệt của Run'})
    assert.ok(find(blocked))
    assert.ok(find('Bản đang bật: Đủ thành phần phụ thuộc trong sổ đăng ký.'))
    assert.ok(find('Chưa xác minh trình duyệt đang chạy.'))
    await view.press({text:'run-b'})
    assert.equal(find(blocked),null)
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('Read-only views discard the selected Run when its store is explicitly replaced', async () => {
  for (const [button,operation] of [['Xem file thay đổi','dreaming.worktreeChanges'],
                                   ['Đọc trạng thái nghiệm thu','dreaming.goalStatus'],
                                   ['Đọc trạng thái trình duyệt của Run','dreaming.browserControlOverview'],
                                   ['Xem quyền MCP đã lưu','dreaming.mcpPeerTools'],
                                   ['Kiểm tra lý do giữ worktree','dreaming.worktreeRetention'],
                                   ['Xem lịch sử lần làm 1','dreaming.attemptTimeline']]) {
    let instance=storeInstance
    let reads=0
    const host=mockHost({requests:{
      'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
      'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[], 'dreaming.reducedMotion':{enabled:true},
      'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
      'dreaming.snapshot':({run})=>({...snapshot({run}),storeInstance:instance}),
      'dreaming.rememberOpenRun':request=>request,
      [operation]:request=>{
        assert.equal(request.storeInstance,storeInstance)
        reads++
        throw new Error('STORE_INSTANCE_CHANGED')
      },
    }})
    const view=await mount(panel,{host})
    const selected=()=>view.find({type:'Button',text:'run-a (đang xem)'})
    try {
      await view.press({text:'run-a'})
      assert.ok(selected())
      await view.press({text:button})
      assert.equal(reads,1)
      assert.equal(selected(),null)
      assert.equal(view.find({type:'Button',text:'Dừng toàn bộ Run'}),null)
      assert.ok(view.find({type:'Text',text:'Kho dữ liệu đã đổi. Chọn lại Run muốn xem.'}))
      await view.press({text:'run-a'})
      assert.equal(selected(),null)
      instance='b'.repeat(32)
      await view.press({text:'run-a'})
      assert.ok(selected())
      assert.equal(reads,1)
      assert.deepEqual(view.errors,[])
    } finally { await view.unmount() }
  }
})

test('Run timeline retires a replaced store on page read, confirmation or gap recovery', async () => {
  for (const failure of ['page','confirmation','gap']) {
    let instance=storeInstance
    let events=0
    let pinnedSnapshots=0
    const host=mockHost({requests:{
      'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
      'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[],
      'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
      'dreaming.snapshot':({run,storeInstance:expected})=>{
        if (expected) {
          pinnedSnapshots++
          assert.equal(expected,storeInstance)
          if (failure !== 'gap' || pinnedSnapshots === 2) throw new Error('STORE_INSTANCE_CHANGED')
        }
        return {...snapshot({run}),storeInstance:instance}
      },
      'dreaming.rememberOpenRun':request=>request,
      'dreaming.events':request=>{
        assert.deepEqual(request,{run:'run-a',storeInstance,after:0})
        events++
        if (failure === 'gap') return []
        if (failure === 'confirmation') return [{type:'CreateRun',sequence:1,generation:1}]
        throw new Error('STORE_INSTANCE_CHANGED')
      },
    }})
    const view=await mount(panel,{host})
    const selected=()=>view.find({type:'Button',text:'run-a (đang xem)'})
    try {
      await view.press({text:'run-a'})
      assert.ok(selected())
      await view.press({text:'Đọc hoạt động mới'})
      if (failure === 'gap') await view.press({text:'Tải lại trạng thái Run'})
      assert.equal(events,1)
      assert.equal(pinnedSnapshots,failure === 'gap' ? 2 : failure === 'confirmation' ? 1 : 0)
      assert.equal(selected(),null)
      assert.equal(view.find({type:'Text',text:'#1 · CreateRun · thế hệ 1'}),null)
      assert.ok(view.find({type:'Text',text:'Kho dữ liệu đã đổi. Chọn lại Run muốn xem.'}))
      await view.press({text:'run-a'})
      assert.equal(selected(),null)
      instance='b'.repeat(32)
      await view.press({text:'run-a'})
      assert.ok(selected())
      assert.equal(events,1)
      assert.deepEqual(view.errors,[])
    } finally { await view.unmount() }
  }
})

test('Stop never adopts a replacement store without a new explicit selection', async () => {
  for (const [start,confirm,operation,acknowledged] of [
    ['Stop Peer','Xác nhận dừng Peer','dreaming.stopPeer'],
    ['Dừng toàn bộ Run','Xác nhận dừng toàn bộ Run','dreaming.stop'],
    ['Dừng toàn bộ Run','Xác nhận dừng toàn bộ Run','dreaming.stop',true],
  ]) {
    let instance=storeInstance
    let snapshots=0
    const replacement='b'.repeat(32)
    const requests=[]
    const host=mockHost({requests:{
      'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
      'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[], 'dreaming.reducedMotion':{enabled:true},
      'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
      'dreaming.snapshot':({run,storeInstance:expected})=>{
        snapshots++
        if (expected && expected !== instance) throw new Error('STORE_INSTANCE_CHANGED')
        return {...snapshot({run}),storeInstance:instance}
      },
      'dreaming.rememberOpenRun':request=>request,
      [operation]:request=>{
        requests.push(request)
        instance=replacement
        if (acknowledged) return {status:'STOPPED'}
        throw new Error('STORE_INSTANCE_CHANGED')
      },
    }})
    const view=await mount(panel,{host})
    const find=text=>view.find({type:'Button',text})
    try {
      await view.press({text:'run-a'})
      await view.press({text:start})
      const beforeConfirm=snapshots
      await view.press({text:confirm})
      assert.equal(requests.length,1)
      assert.equal(requests[0].storeInstance,storeInstance)
      assert.equal(snapshots,beforeConfirm+(acknowledged ? 1 : 0))
      assert.equal(find('run-a (đang xem)'),null)
      assert.equal(find(confirm),null)
      assert.ok(view.find({type:'Text',text:'Kho dữ liệu đã đổi. Chọn lại Run muốn xem.'}))
      await view.press({text:'run-a'})
      assert.ok(find('run-a (đang xem)'))
      assert.ok(snapshots>beforeConfirm+(acknowledged ? 1 : 0))
      assert.equal(requests.length,1)
      assert.equal(find(confirm),null)
      assert.deepEqual(view.errors,[])
    } finally { await view.unmount() }
  }
})

test('manual Peer observation stays separate from durable status and resets on Run switch', async () => {
  const calls = []
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[],
    'dreaming.reducedMotion':{enabled:true},
    'dreaming.setReducedMotion': ({enabled}) => ({enabled}),
    'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
    'dreaming.rememberOpenRun':({run,storeInstance})=>({run,storeInstance}),
    'dreaming.snapshot':({run})=>{
      const row = snapshot({run})
      row.state.tasks['same-task'].status='IN_PROGRESS'
      return row
    },
    'dreaming.peerActivity': input=>{
      assert.deepEqual(input,{...scope(input.run),peer:'peer-'+input.run})
      calls.push(input.run)
      return {...input,nativeActivity:input.run==='run-a'
        ? {status:'running',activeTurn:'reported_active',source:'TRUSTED_HOST_OBSERVATION',stopProof:'NOT_TESTED'}
        : {status:'UNAVAILABLE',stopProof:'NOT_TESTED'}}
    },
  }})
  const view=await mount(panel,{host})
  const textEndingWith = ending => view.findAll({type:'Text'}).filter(row =>
    row.text?.startsWith('Kiểm tra lúc ') && row.text.endsWith('(giờ máy): '+ending)).map(row=>row.text)
  const running='Runtime báo Peer đang chạy'
  const unavailable='Chưa xác minh được trạng thái runtime'
  try {
    await view.press({text:'run-a'})
    assert.deepEqual(textEndingWith(running),[])
    await view.press({text:'Kiểm tra Peer đang chạy'})
    const timeLabel = textEndingWith(running)
    assert.equal(timeLabel.length,1)
    await new Promise(resolve => setTimeout(resolve,1100))
    await view.toggle({label:'Giảm chuyển động'})
    assert.deepEqual(textEndingWith(running),timeLabel)
    await view.press({text:'run-b'})
    assert.deepEqual(textEndingWith(running),[])
    await view.press({text:'Kiểm tra Peer đang chạy'})
    assert.equal(textEndingWith(unavailable).length,1)
    await view.press({text:'run-a'})
    assert.deepEqual(textEndingWith(unavailable),[])
    assert.deepEqual(textEndingWith(running),[])
    assert.deepEqual(calls,['run-a','run-b'])
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})


test('one Jump click uses only the selected Run token and never treats workspace ACK as pane focus', async () => {
  const calls = []
  const token = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'
  const target = run => ({run,generation:1,storeInstance})
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[],
    'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
    'dreaming.rememberOpenRun':({run,storeInstance})=>({run,storeInstance}),
    'dreaming.snapshot':snapshot,
    'dreaming.leadFocusStatus':scope=>{
      assert.deepEqual(scope,target(scope.run))
      calls.push(['prepare',scope.run])
      return scope.run==='run-b' ? {status:'BOUND',token} : {status:'HOST_UNCONFIGURED'}
    },
    'dreaming.focusLead':scope=>{
      assert.deepEqual(scope,{...target('run-b'),token})
      calls.push(['focus',scope.run])
      return {status:'WORKSPACE_CONFIRMED',exactPaneReadback:'NOT_AVAILABLE'}
    },
  }})
  const view = await mount(panel,{host})
  try {
    await view.press({text:'run-a'})
    assert.ok(view.find({type:'Button',text:'Mở cửa sổ Lead'}))
    assert.equal(view.find({type:'Button',text:'Kiểm tra cửa sổ Lead'}),null)
    await view.press({text:'Mở cửa sổ Lead'})
    assert.deepEqual(calls,[['prepare','run-a']])
    assert.ok(view.find({type:'Text',text:'Chưa cấu hình nguồn xác minh cửa sổ Lead của host.'}))
    await view.press({text:'run-b'})
    await view.press({text:'Mở cửa sổ Lead'})
    assert.deepEqual(calls,[['prepare','run-a'],['prepare','run-b'],['focus','run-b']])
    assert.ok(view.find({type:'Text',
      text:'Orca đã báo mở đúng workspace của Lead; chưa xác minh được ô đang nhận bàn phím.'}))
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('Reduced motion changes only after confirmation and survives panel reopen', async () => {
  let saved = true;
  let refuse = true;
  const writes = [];
  const host = mockHost({requests:{
    'dreaming.health': {backend:'protocol-ready'},
    'dreaming.runs': [],
    'dreaming.activityFilter': {mode:'all'},
    'dreaming.reducedMotion': () => ({enabled:saved}),
    'dreaming.setReducedMotion': request => {
      assert.deepEqual(request,{enabled:false})
      writes.push(request)
      if (refuse) return {enabled:true}
      saved=false
      return {enabled:saved}
    },
    'dreaming.bots': [], 'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
  }})
  const control = {label:'Giảm chuyển động'}
  const panelView = await mount(panel,{host})
  assert.equal(panelView.valueOf(control),true)
  await panelView.toggle(control)
  assert.equal(panelView.valueOf(control),true)
  assert.ok(panelView.find({type:'Text',text:'Yêu cầu chưa xác nhận. Tải lại trước khi thao tác lại.'}))
  refuse=false
  await panelView.toggle(control)
  assert.equal(panelView.valueOf(control),false)
  const reopened = await mount(panel,{host})
  assert.equal(reopened.valueOf(control),false)
  assert.deepEqual(writes,[{enabled:false},{enabled:false}])
})

test('Cached quota keeps the original observation and model changes clear old eligibility', async () => {
  const observedAt = 1780000000
  let reads = 0
  const requested = []
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':[],
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.reducedMotion':{enabled:true},
    'dreaming.bots':[], 'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
    'dreaming.quotaOverview': input => {
      assert.deepEqual(input,{})
      return [{alias:'fixture-cache',source:'cockpit',state:'stale',observedAt,
        ageSeconds:600 + 6 * reads++,windows:[{name:'hourly',remainingPercent:10,resetAt:null}],
        needsRefresh:true}]
    },
    'dreaming.quotaPolicyPreview': ({model}) => {
      requested.push(model)
      if (model === 'fixture-bridge-failed') throw new Error('private fixture detail')
      if (model === 'fixture-malformed') return null
      return {status:'PREVIEW',model,selectedAlias:model==='supported-model' ? 'fixture-ready' : null,
        reasons:[{alias:'fixture-ready',reason:model==='supported-model' ? 'ELIGIBLE' : 'MODEL_UNAVAILABLE',
          observedAt:null,cachedThrough:null}]}
    },
  }})
  const view = await mount(panel,{host})
  const find = text => view.find({type:'Text',text})
  const quotaButton = {text:'Đọc lại quota đã lưu'}
  const model = {label:'Model cần kiểm tra'}
  const preview = {text:'Xem tài khoản đủ điều kiện'}
  const time = new Date(observedAt*1000).toISOString()
  try {
    assert.equal(reads,0)
    await view.press(quotaButton)
    assert.ok(find('fixture-cache · Cockpit · Dữ liệu đã cũ'))
    assert.ok(find('Quan sát lúc '+time+' · 600 giây trước khi đọc'))
    await view.press(quotaButton)
    assert.ok(find('Quan sát lúc '+time+' · 606 giây trước khi đọc'))
    assert.equal(find('Quan sát lúc '+time+' · 600 giây trước khi đọc'),null)
    await view.type(model,'supported-model',{replace:true})
    await view.press(preview)
    assert.ok(find('Ưu tiên tại thời điểm kiểm tra: fixture-ready'))
    assert.ok(find('Model: supported-model'))
    await view.type(model,'unsupported-model',{replace:true})
    assert.equal(find('Ưu tiên tại thời điểm kiểm tra: fixture-ready'),null)
    assert.equal(find('Model: supported-model'),null)
    assert.equal(find('Model: unsupported-model'),null)
    assert.deepEqual(requested,['supported-model'])
    await view.press(preview)
    assert.ok(find('fixture-ready : Không có model này'))
    assert.ok(find('Model: unsupported-model'))
    assert.ok(find('Không có tài khoản đủ điều kiện tại thời điểm kiểm tra.'))
    assert.equal(view.valueOf(model),'unsupported-model')
    assert.deepEqual(requested,['supported-model','unsupported-model'])
    const unconfirmed = 'Chưa nhận được kết quả kiểm tra model. Hãy thử đọc lại.'
    for (const modelName of ['fixture-bridge-failed','fixture-malformed']) {
      await view.type(model,modelName,{replace:true})
      assert.equal(find(unconfirmed),null)
      assert.equal(find('Không có tài khoản đủ điều kiện tại thời điểm kiểm tra.'),null)
      await view.press(preview)
      assert.ok(find(unconfirmed))
      assert.equal(find('Model: '+modelName),null)
      assert.equal(find('private fixture detail'),null)
    }
    assert.deepEqual(requested,['supported-model','unsupported-model','fixture-bridge-failed','fixture-malformed'])
    assert.equal(reads,2)
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('A replaced store during save clears the Run while an unavailable preference does not', async () => {
  let failure = 'BRIDGE_UNAVAILABLE'
  let activeInstance = storeInstance
  let created = 0
  let acknowledged = 0
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids,
    'dreaming.lastOpenRun':null, 'dreaming.activityFilter':{mode:'all'},
    'dreaming.reducedMotion':{enabled:true}, 'dreaming.bots':[],
    'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
    'dreaming.pendingTaskRequest':null,
    'dreaming.snapshot':request=>({...snapshot(request),storeInstance:activeInstance}),
    'dreaming.rememberOpenRun':request=>{
      if (failure) throw new Error(failure)
      return request
    },
    'dreaming.create':()=>{created++; return ids[0]},
    'dreaming.ackCreate':()=>{acknowledged++; return true},
  }})
  const view = await mount(panel,{host})
  const selected = run=>view.find({type:'Button',text:run+' (đang xem)'})
  const text = value=>view.find({type:'Text',text:value})
  try {
    await view.press({text:ids[0]})
    assert.ok(selected(ids[0]))
    assert.ok(text('Đã mở Run nhưng chưa lưu được lựa chọn khi mở lại panel.'))
    failure = 'STORE_INSTANCE_CHANGED'
    await view.press({text:ids[1]})
    assert.equal(selected(ids[1]),null)
    assert.equal(view.find({type:'Button',text:'Dừng toàn bộ Run'}),null)
    assert.ok(text('Kho dữ liệu đã đổi. Chọn lại Run muốn xem.'))
    failure = ''
    await view.press({text:ids[0]})
    assert.equal(selected(ids[0]),null)
    activeInstance = 'b'.repeat(32)
    await view.press({text:ids[0]})
    assert.ok(selected(ids[0]))
    failure = 'STORE_INSTANCE_CHANGED'
    await view.type({label:'Mục tiêu Run'},'Synthetic create during replacement',{replace:true})
    await view.press({text:'Tạo mục tiêu'})
    assert.equal(created,1)
    assert.equal(acknowledged,0)
    assert.equal(selected(ids[0]),null)
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('Peer filter persists across panel reopen without carrying a Stop draft between Runs', async () => {
  let mode = 'all'
  let lastRun = null
  let reads = 0
  let stops = 0
  const writes = []
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids,
    'dreaming.lastOpenRun':()=>lastRun,
    'dreaming.rememberOpenRun':request=>{ lastRun=request; return request },
    'dreaming.activityFilter':()=>{ reads++; return {mode} },
    'dreaming.setActivityFilter':request=>{ writes.push(request); mode=request.mode; return {mode} },
    'dreaming.reducedMotion':{enabled:true}, 'dreaming.bots':[],
    'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
    'dreaming.snapshot':request=>{
      const row=snapshot(request)
      row.state.tasks.done={status:'ACCEPTED',attempt:1,dependencies:[],peer:'done-'+request.run}
      return row
    },
    'dreaming.stopPeer':()=>{ stops++; throw new Error('Unexpected Stop dispatch') },
  }})
  let view = await mount(panel,{host})
  const text = value=>view.findAll({type:'Text'}).find(row=>row.text?.replace(/\s+:/g,':').replace(/\s+/g,' ')===value) ?? null
  const confirm = ()=>view.find({type:'Button',text:'Xác nhận dừng Peer'})
  const rows = (run, done) => {
    const other=ids.find(id=>id!==run)
    assert.ok(text('peer-'+run+':same-task: ASSIGNED · UNVERIFIED'))
    assert.equal(!!text('done-'+run+':done: ACCEPTED · UNVERIFIED'),done)
    assert.equal(text('peer-'+other+':same-task: ASSIGNED · UNVERIFIED'),null)
    assert.equal(text('done-'+other+':done: ACCEPTED · UNVERIFIED'),null)
  }
  try {
    await view.press({text:'run-a'})
    rows('run-a',true)
    await view.press({text:'Peer có thể gửi Stop'})
    assert.ok(text('Bộ lọc Peer của Run đang chọn: Peer có thể gửi Stop'))
    rows('run-a',false)
    await view.press({text:'Stop Peer'})
    assert.ok(confirm())
    await view.press({text:'run-b'})
    rows('run-b',false)
    assert.equal(confirm(),null)
    await view.unmount()
    const beforeReopen=reads
    view=await mount(panel,{host})
    assert.ok(reads>beforeReopen)
    assert.ok(text('Bộ lọc Peer của Run đang chọn: Peer có thể gửi Stop'))
    rows('run-b',false)
    assert.equal(confirm(),null)
    await view.press({text:'Tất cả Peer'})
    rows('run-b',true)
    assert.deepEqual(view.errors,[])
    await view.unmount()
    // A fresh read must override the last locally rendered choice.
    mode='attention'
    view=await mount(panel,{host})
    assert.ok(text('Bộ lọc Peer của Run đang chọn: Peer cần chú ý'))
    assert.deepEqual(writes,[{mode:'stoppable'},{mode:'all'}])
    assert.equal(stops,0)
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('Offline Run summary hides actions and rejects older or unauthorized readback', async () => {
  let online=true
  let allowed=ids
  let sequence=3
  let replaced=false
  const reads=[]
  const host=mockHost({requests:{
    'dreaming.health':()=>{
      if (!online) throw new Error('BRIDGE_UNAVAILABLE')
      return {backend:'protocol-ready'}
    },
    'dreaming.runs':()=>allowed,
    'dreaming.lastOpenRun':null, 'dreaming.activityFilter':{mode:'all'},
    'dreaming.reducedMotion':{enabled:true}, 'dreaming.bots':[],
    'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
    'dreaming.rememberOpenRun':request=>request,
    'dreaming.snapshot':request=>{
      reads.push(request.run)
      if (replaced) throw new Error('STORE_INSTANCE_CHANGED')
      return {...snapshot(request),sequence}
    },
    'dreaming.worktreeChanges':request=>({...request,committed:[],pending:[modified(files[0])]}),
  }})
  const view=await mount(panel,{host})
  const button=text=>view.find({type:'Button',text})
  const text=value=>view.findAll({type:'Text'}).find(row=>row.text?.replace(/\s+([.])/g,'$1').replace(/\s+/g,' ')===value) ?? null
  const summary='Không xác minh được trạng thái Run run-a. Chỉ xem bản ghi trước đó.'
  const observeOnly=()=>{
    assert.ok(text(summary))
    assert.equal(button('Stop Peer'),null)
    assert.equal(button('Xem file thay đổi'),null)
    assert.equal(view.find({type:'Heading',text:'Gửi yêu cầu Task cho Lead'}),null)
    assert.equal(text('– / M · '+files[0]),null)
  }
  try {
    await view.press({text:'run-a'})
    assert.ok(button('Stop Peer'))
    await view.press({text:'Xem file thay đổi'})
    assert.ok(text('– / M · '+files[0]))
    await view.press({text:'Về tổng quan Run'})
    online=false
    await view.press({text:'Tải lại'})
    observeOnly()
    online=true
    sequence=2
    await view.press({text:'Tải lại'})
    observeOnly()
    sequence=4
    await view.press({text:'Tải lại'})
    assert.equal(text(summary),null)
    assert.ok(button('Stop Peer'))
    assert.equal(text('– / M · '+files[0]),null)
    online=false
    await view.press({text:'Tải lại'})
    observeOnly()
    online=true
    allowed=['run-b']
    const readsBeforeRemoval=[...reads]
    await view.press({text:'Tải lại'})
    assert.equal(text(summary),null)
    assert.equal(button('run-a'),null)
    assert.equal(button('Stop Peer'),null)
    assert.deepEqual(reads,readsBeforeRemoval)
    assert.deepEqual(new Set(reads),new Set(['run-a']))

    allowed=ids
    await view.press({text:'Tải lại'})
    await view.press({text:'run-a'})
    assert.ok(button('Stop Peer'))
    replaced=true
    await view.press({text:'Tải lại'})
    assert.equal(text(summary),null)
    assert.equal(button('Stop Peer'),null)
    assert.equal(view.find({type:'Heading',text:'Gửi yêu cầu Task cho Lead'}),null)
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('Schedule pause never adopts a replacement Bot store or claims mismatched readback', async () => {
  const botId='fixture-bot'
  const triggerId='daily-fixture'
  for (const outcome of ['rejected','replaced-after-ack','verified','resumed-without-preview']) {
    const resuming=outcome==='resumed-without-preview'
    const verified=outcome==='verified' || resuming
    let reads=0
    const writes=[]
    const host=mockHost({requests:{
      'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':[],
      'dreaming.activityFilter':{mode:'all'}, 'dreaming.reducedMotion':{enabled:true},
      'dreaming.bots':[botId], 'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
      'dreaming.botHistory':request=>{
        assert.deepEqual(request,{bot:botId})
        const first=reads++===0
        const instance=first || verified ? storeInstance : 'b'.repeat(32)
        return {botId,storeInstance:instance,epoch:1,enabled:true,consumed:0,budget:2,remaining:2,
          runCount:0,nextBefore:null,openRunCount:0,stoppingRunCount:0,unverifiedRunCount:0,runs:[],
          schedules:[{triggerId,storeInstance:instance,status:first?(resuming?'PAUSED':'SCHEDULED'):(resuming?'PREVIEW_UNAVAILABLE':'PAUSED'),
            generation:first?1:2,timezone:'UTC',next:null,pendingCount:0,claimedCount:0,lastSkipped:null,
            recentSuppressions:first?[]:[{instant:1765281600,reason:'SCHEDULE_CHANGED'}]}]}
      },
      'dreaming.botScheduleSetEnabled':request=>{
        writes.push(request)
        if (outcome==='rejected') throw new Error('STORE_INSTANCE_CHANGED')
        return {triggerId,enabled:resuming,generation:2}
      },
    }})
    const view=await mount(panel,{host})
    const button=text=>view.find({type:'Button',text})
    const text=value=>view.find({type:'Text',text:value})
    try {
      await view.press({text:botId})
      await view.press({text:(resuming?'Bật lịch ':'Tạm dừng lịch ')+triggerId})
      assert.deepEqual(writes,[{bot:botId,triggerId,generation:1,storeInstance,enabled:resuming}])
      assert.equal(!!button('Bật lịch '+triggerId),outcome==='verified',outcome)
      assert.equal(!!button('Tạm dừng lịch '+triggerId),resuming,outcome)
      assert.equal(!!text('Đã bật lịch. Không chạy bù thời gian đã tạm dừng.'),resuming,outcome)
      assert.equal(!!text('Đã tạm dừng lịch. Các Run đã mở vẫn tiếp tục.'),outcome==='verified',outcome)
      assert.equal(!!text('2025-12-09T12:00:00.000Z · Đã chặn vì lịch đổi trạng thái'),verified,outcome)
      if (!verified) assert.ok(text('Kho Bot đã thay đổi. Hãy chọn lại Bot trước khi thao tác.'),outcome)
      assert.equal(reads,outcome==='rejected'?1:2,outcome)
      assert.deepEqual(view.errors,[])
    } finally { await view.unmount() }
  }
})

test('Older Bot Runs remain bound to the selected store', async () => {
  const botId='history-bot'
  for (const outcome of ['rejected','mismatched-page','verified']) {
    const requests=[]
    const host=mockHost({requests:{
      'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':[],
      'dreaming.activityFilter':{mode:'all'}, 'dreaming.reducedMotion':{enabled:true},
      'dreaming.bots':[botId], 'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
      'dreaming.botHistory':request=>{
        requests.push(request)
        const older=!!request.before
        if (older && outcome==='rejected') throw new Error('STORE_INSTANCE_CHANGED')
        const instance=older && outcome==='mismatched-page' ? 'b'.repeat(32) : storeInstance
        return {botId,storeInstance:instance,epoch:1,enabled:true,consumed:0,budget:2,remaining:2,
          runCount:2,nextBefore:older?null:'recent-run',openRunCount:2,stoppingRunCount:0,unverifiedRunCount:0,
          runs:[{run:older?'older-run':'recent-run',phase:'OPEN'}],schedules:[]}
      },
    }})
    const view=await mount(panel,{host})
    const button=text=>view.find({type:'Button',text})
    const hasRun=run=>view.findAll({type:'Text'}).some(row=>row.text?.startsWith(run+' ·'))
    try {
      await view.press({text:botId})
      assert.ok(hasRun('recent-run'))
      await view.press({text:'Xem các Run cũ hơn'})
      assert.deepEqual(requests,[{bot:botId},{bot:botId,before:'recent-run',storeInstance}])
      assert.equal(hasRun('recent-run'),false,outcome)
      assert.equal(hasRun('older-run'),outcome==='verified',outcome)
      assert.equal(!!button('Pause Bot'),outcome==='verified',outcome)
      assert.equal(button('Xem các Run cũ hơn'),null,outcome)
      if (outcome!=='verified')
        assert.ok(view.find({type:'Text',text:'Kho Bot đã thay đổi. Hãy chọn lại Bot trước khi thao tác.'}),outcome)
      assert.deepEqual(view.errors,[])
    } finally { await view.unmount() }
  }
})

test('Schedule preview and save stay bound to the selected Bot store', async () => {
  const botId='plan-fixture-bot', triggerId='plan-fixture-daily', plan='c'.repeat(64)
  for (const outcome of ['stale-preview','replaced-after-save','verified']) {
    const requests=[]
    let saved=false
    const host=mockHost({requests:{
      'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':[],
      'dreaming.activityFilter':{mode:'all'}, 'dreaming.reducedMotion':{enabled:true},
      'dreaming.bots':[botId], 'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
      'dreaming.botHistory':()=> {
        const instance=saved && outcome==='replaced-after-save' ? 'b'.repeat(32) : storeInstance
        return {botId,storeInstance:instance,enabled:true,epoch:1,budget:1,consumed:0,remaining:1,
          runs:[],runCount:0,openRunCount:0,stoppingRunCount:0,unverifiedRunCount:0,schedules:saved?
            [{triggerId,storeInstance:instance,status:'SCHEDULED',generation:1,timezone:'UTC',next:null}]:[]}
      },
      'dreaming.botSchedulePreview':request=>{
        requests.push(request)
        if (outcome==='stale-preview') throw new Error('STORE_INSTANCE_CHANGED')
        return {status:'PREVIEW',triggerId,plan,ticks:[1,2,3].map(instant=>({instant,local:'fixture',utc:'fixture'}))}
      },
      'dreaming.botScheduleSave':request=>{
        requests.push(request)
        saved=true
        return {status:'SAVED',triggerId}
      },
    }})
    const view=await mount(panel,{host})
    const button=text=>view.find({type:'Button',text})
    try {
      await view.press({text:botId})
      await view.type({label:'Mã lịch duy nhất'},triggerId,{replace:true})
      await view.press({text:'Xem trước 3 lần chạy'})
      const expected={bot:botId,storeInstance,triggerId,timezone:'UTC',hour:9,minute:0,missed:'coalesce'}
      if (outcome==='stale-preview') {
        assert.equal(button('Lưu lịch đã xem trước'),null)
        assert.deepEqual(requests,[expected])
      } else {
        await view.press({text:'Lưu lịch đã xem trước'})
        assert.deepEqual(requests,[expected,{...expected,plan}])
      }
      assert.equal(!!button('Tạm dừng lịch '+triggerId),outcome==='verified',outcome)
      assert.equal(!!view.find({type:'Text',text:'Đã lưu lịch cho Bot.'}),outcome==='verified',outcome)
      if (outcome!=='verified')
        assert.ok(view.find({type:'Text',text:'Kho Bot đã thay đổi. Hãy chọn lại Bot trước khi thao tác.'}),outcome)
      assert.deepEqual(view.errors,[])
    } finally { await view.unmount() }
  }
})

test('Memory reads clear the selected Bot when its store was replaced', async () => {
  const botId='memory-fixture-bot', recordId='fixture-note', content='Synthetic note body'
  for (const failing of ['Search','Open','Compare']) {
    let instance=storeInstance
    const calls=[]
    function read(method,result) {
      return request=>{
        calls.push(method)
        assert.equal(request.storeInstance,storeInstance)
        if (method===failing) throw new Error('STORE_INSTANCE_CHANGED')
        return result
      }
    }
    const host=mockHost({requests:{
      'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':[],
      'dreaming.activityFilter':{mode:'all'}, 'dreaming.reducedMotion':{enabled:true},
      'dreaming.bots':[botId], 'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
      'dreaming.botHistory':()=>({botId,storeInstance:instance,enabled:true,epoch:1,budget:1,consumed:0,remaining:1,
        runs:[],runCount:0,openRunCount:0,stoppingRunCount:0,unverifiedRunCount:0,schedules:[]}),
      'dreaming.botMemorySearch':read('Search',{storeInstance,count:1,items:[
        {record_id:recordId,subject:'Fixture subject',source_id:'fixture',source_revision:1,snippet:content}]}),
      'dreaming.botMemoryOpen':read('Open',{storeInstance,record_id:recordId,scope:'bot/'+botId,
        subject:'Fixture subject',source_id:'fixture',content,content_trust:'untrusted-data'}),
      'dreaming.botMemoryCompare':read('Compare',null),
    }})
    const view=await mount(panel,{host})
    try {
      await view.press({text:botId})
      await view.type({label:'Từ khóa'},'fixture',{replace:true})
      await view.press({text:'Tìm trong bộ nhớ'})
      if (failing!=='Search') await view.press({text:'Mở và kiểm lại quyền'})
      if (failing==='Compare') await view.press({text:'So sánh các ghi chú cùng chủ đề'})
      assert.deepEqual(calls,['Search','Open','Compare'].slice(0,['Search','Open','Compare'].indexOf(failing)+1))
      assert.equal(view.find({type:'Button',text:'Pause Bot'}),null)
      assert.equal(view.findAll({type:'Text',text:content}).length,0)
      assert.ok(view.find({type:'Text',text:'Kho Bot đã thay đổi. Hãy chọn lại Bot trước khi thao tác.'}))
      instance='b'.repeat(32)
      await view.press({text:botId})
      assert.ok(view.find({type:'Button',text:'Pause Bot'}))
      assert.equal(view.findAll({type:'Text',text:content}).length,0)
      assert.deepEqual(view.errors,[])
    } finally { await view.unmount() }
  }
})

test('A rejected memory correction closes the stale record and draft without retrying', async () => {
  const botId='memory-fixture-bot', recordId='fixture-note', content='Synthetic note body'
  for (const denial of ['NOT_FOUND','MEMORY_CONFIRMATION_CHANGED','MEMORY_STORE_UNAVAILABLE']) {
    const calls=[]
    const host=mockHost({requests:{
      'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':[],
      'dreaming.activityFilter':{mode:'all'}, 'dreaming.reducedMotion':{enabled:true},
      'dreaming.bots':[botId], 'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
      'dreaming.botHistory':()=>({botId,storeInstance,enabled:true,epoch:1,budget:1,consumed:0,remaining:1,
        runs:[],runCount:0,openRunCount:0,stoppingRunCount:0,unverifiedRunCount:0,schedules:[]}),
      'dreaming.botMemorySearch':()=>({storeInstance,count:1,items:[
        {record_id:recordId,subject:'Fixture subject',source_id:'fixture',source_revision:1,snippet:content}]}),
      'dreaming.botMemoryOpen':()=>({storeInstance,record_id:recordId,scope:'bot/'+botId,
        subject:'Fixture subject',source_id:'fixture',content,content_trust:'untrusted-data',
        correction_confirmation:'c'.repeat(64)}),
      'dreaming.botMemoryCorrect':request=>{
        calls.push(request)
        throw new Error(denial)
      },
    }})
    const view=await mount(panel,{host})
    try {
      await view.press({text:botId})
      await view.type({label:'Từ khóa'},'fixture',{replace:true})
      await view.press({text:'Tìm trong bộ nhớ'})
      await view.press({text:'Mở và kiểm lại quyền'})
      assert.ok(view.find({type:'Text',text:content}))
      await view.press({text:'Đính chính ghi chú…'})
      await view.type({label:'Nội dung đính chính'},'Synthetic correction',{replace:true})
      await view.press({text:'Lưu bản đính chính'})
      assert.deepEqual(calls,[{bot:botId,recordId,confirmation:'c'.repeat(64),content:'Synthetic correction'}])
      assert.equal(view.findAll({type:'Text',text:content}).length,0)
      assert.equal(view.find({type:'Button',text:'Lưu bản đính chính'}),null)
      assert.ok(view.find({type:'Text',text:'Không thể đính chính ghi chú này. Tìm lại để kiểm tra nội dung và quyền hiện tại.'}))
      assert.ok(view.find({type:'Button',text:'Tìm trong bộ nhớ'}))
      assert.deepEqual(view.errors,[])
    } finally { await view.unmount() }
  }
})

test('Git review commit is shown only in its matching Run attempt', async () => {
  const commit = 'd'.repeat(40)
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[], 'dreaming.pendingCreate':null,
    'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
    'dreaming.snapshot':snapshot,
    'dreaming.rememberOpenRun':({run,storeInstance})=>({run,storeInstance}),
    'dreaming.attemptTimeline':input=>({...input,through:3,generation:1,legacyUnattributed:0,
      candidateEvidence:'REVIEW_BOUND',candidateDigest:'c'.repeat(64),
      candidateGitCommit:input.run===ids[0]?commit:null,events:[]}),
  }})
  const view=await mount(panel,{host})
  const label=()=>view.find({type:'Text',text:'Commit Git đã đối chiếu: '+commit})
  try {
    await view.press({text:ids[0]})
    await view.press({text:'Xem lịch sử lần làm 1'})
    assert.ok(label())
    await view.press({text:ids[1]})
    assert.equal(label(),null)
    await view.press({text:'Xem lịch sử lần làm 1'})
    assert.equal(label(),null)
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('Twenty Peer rows keep Stop bound to the refreshed attempt after reorder and Run switch', async () => {
  const calls = []
  const target = 'task-13'
  const original = Array.from({length:20},(_,i)=>'task-'+i)
  const targetPeer = 'peer-a-13'
  let mode = 'all', attempt = 1, sequence = 21, stopped = false
  const expected = () => ({run:ids[0],generation:1,storeInstance,taskId:target,peer:targetPeer,attempt})
  const peerData = key => {
    const i = Number(key.slice(5))
    return {peer:'peer-a-'+i,attempt:key===target?attempt:1,dependencies:[],
      status:key===target?(stopped?'STOPPED':'ASSIGNED'):(i%2?'ACCEPTED':'STOPPED')}
  }
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids,
    'dreaming.lastOpenRun':null, 'dreaming.rememberOpenRun':request=>request,
    'dreaming.activityFilter':()=>({mode}),
    'dreaming.setActivityFilter':request=>{ mode=request.mode; return request },
    'dreaming.reducedMotion':{enabled:true}, 'dreaming.bots':[],
    'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
    'dreaming.pendingTaskRequest':null,
    'dreaming.snapshot': ({run}) => {
      const state = snapshot({run})
      if (run===ids[0]) {
        state.sequence=sequence
        const order = attempt===1 ? original : [...original].reverse()
        state.state.tasks=Object.fromEntries(order.map(key=>[key,peerData(key)]))
      }
      return state
    },
    'dreaming.stopPeer':request=>{
      assert.deepEqual(request,expected())
      calls.push(request)
      stopped=true
      sequence++
      return {status:'STOPPED',proof:'UNSENT_LAUNCH'}
    },
  }})
  const view = await mount(panel,{host})
  const button = text => view.find({type:'Button',text})
  const rows = () => view.findAll({type:'Text'}).map(row=>row.text?.replace(/\s+:/g,':').replace(/\s+/g,' '))
    .filter(text=>text?.startsWith('peer-a-') && text.includes(' · UNVERIFIED'))
  const labels = order => order.map(k => {
    const d=peerData(k)
    return d.peer+':'+k+': '+d.status+' · UNVERIFIED'
  })
  try {
    await view.press({text:ids[0]})
    assert.deepEqual(rows(),labels(original))
    await view.press({text:'Peer cần chú ý'})
    assert.deepEqual(rows(),labels([target]))
    await view.press({text:'Peer có thể gửi Stop'})
    assert.deepEqual(rows(),labels([target]))
    await view.press({text:'Stop Peer'})
    assert.ok(button('Xác nhận dừng Peer'))
    attempt=2
    sequence++
    await view.press({text:'Tải lại'})
    assert.equal(button('Xác nhận dừng Peer'),null)
    assert.deepEqual(calls,[])
    await view.press({text:'Stop Peer'})
    await view.press({text:ids[1]})
    assert.deepEqual(rows(),[])
    assert.equal(button('Xác nhận dừng Peer'),null)
    await view.press({text:ids[0]})
    await view.press({text:'Tất cả Peer'})
    assert.deepEqual(rows(),labels([...original].reverse()))
    await view.press({text:'Stop Peer'})
    await view.press({text:'Xác nhận dừng Peer'})
    assert.deepEqual(calls,[expected()])
    assert.deepEqual(rows(),labels([...original].reverse()))
    assert.equal(button('Stop Peer'),null)
    await view.press({text:'Peer cần chú ý'})
    assert.deepEqual(rows(),[])
    await view.press({text:'Tất cả Peer'})
    assert.deepEqual(rows(),labels([...original].reverse()))
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('A pending cache-only quota preview does not block an exact Stop in another Run', async () => {
  const calls=[]
  const model='supported-fixture-model'
  let release
  const pending=new Promise(resolve=>{release=resolve})
  let stopped=false
  const host=mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[], 'dreaming.pendingCreate':null,
    'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
    'dreaming.rememberOpenRun':request=>request,
    'dreaming.snapshot':request=>{
      const row=snapshot(request)
      if (stopped && request.run===ids[1]) {
        row.sequence++
        row.state.tasks['same-task'].status='STOPPED'
      }
      return row
    },
    'dreaming.quotaPolicyPreview':request=>{
      calls.push(request)
      return pending
    },
    'dreaming.stopPeer':request=>{
      calls.push(request)
      stopped=true
      return {status:'STOPPED',proof:'UNSENT_LAUNCH'}
    },
  }})
  const view=await mount(panel,{host})
  const preview='Xem tài khoản đủ điều kiện'
  const noAccount='Không có tài khoản đủ điều kiện tại thời điểm kiểm tra.'
  const text=t=>view.find({type:'Text',text:t})
  const presses=[], pressErrors=[]
  const overlap = t => presses.push(view.press({text:t}).catch(error=>{pressErrors.push(error)}))
  const waitFor = async (predicate,label) => {
    for (let i=0; i<40 && !predicate() && !pressErrors.length; i++)
      await new Promise(resolve=>setTimeout(resolve,10))
    assert.equal(pressErrors.length,0,label+': an unrelated action was unavailable')
    assert.ok(predicate(),label)
  }
  try {
    await view.press({text:ids[0]})
    await view.type({label:'Model cần kiểm tra'},model,{replace:true})
    overlap(preview)
    await waitFor(()=>calls.length===1,'quota request sent')
    assert.deepEqual(calls,[{model}])
    assert.equal(text(noAccount),null)
    overlap(ids[1])
    await waitFor(()=>view.find({type:'Button',text:ids[1]+' (đang xem)'}),'select Run B while quota is pending')
    overlap('Stop Peer')
    await waitFor(()=>view.find({type:'Button',text:'Xác nhận dừng Peer'}),'open exact Stop confirmation')
    overlap('Xác nhận dừng Peer')
    await waitFor(()=>text('Đã chặn Peer trước khi gửi lệnh khởi chạy.'),'confirm Stop while quota is pending')
    assert.deepEqual(calls,[{model},{run:ids[1],taskId:'same-task',peer:'peer-'+ids[1],attempt:1,generation:1,storeInstance}])
    assert.ok(text('Đã chặn Peer trước khi gửi lệnh khởi chạy.'))
    assert.equal(text(noAccount),null)
    release({status:'PREVIEW',model,selectedAlias:null,reasons:[]})
    for (let i=0; !text(noAccount) && i<30; i++) await new Promise(resolve=>setTimeout(resolve,10))
    assert.ok(text(noAccount))
    assert.equal(calls.length,2)
    assert.deepEqual(view.errors,[])
  } finally {
    release({status:'PREVIEW_UNAVAILABLE'})
    await Promise.all(presses)
    await view.unmount()
  }
})

test('Goal Status shows browser write uncertainty only for the selected Run', async () => {
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids,
    'dreaming.lastOpenRun':null, 'dreaming.activityFilter':{mode:'all'},
    'dreaming.bots':[], 'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
    'dreaming.pendingTaskRequest':null, 'dreaming.snapshot':snapshot,
    'dreaming.rememberOpenRun': ({run,storeInstance})=>({run,storeInstance}),
    'dreaming.goalStatus': ({run,generation,sequence,storeInstance})=>({
      run,generation,sequence,storeInstance, status:run===ids[0]?'NEEDS_EFFECT_RECONCILIATION':'READY_FOR_LEAD',
      taskCount:1,acceptedTaskCount:1,pendingLeadRequests:0,uncertainEffectCount:0,reconciliation:[],gates:[],
      ...(run===ids[0]?{browserWrites:{inFlight:0,unresolved:1}}:{}),
    }),
  }})
  const view = await mount(panel,{host})
  const message = 'Form trình duyệt cần đối soát: 1. Hệ thống không tự gửi lại.'
  const visible = () => view.findAll({type:'Text'}).find(row=>row.text?.replace(/\s+([.])/g,'$1').replace(/\s+/g,' ')===message) ?? null
  try {
    await view.press({text:ids[0]})
    await view.press({text:'Đọc trạng thái nghiệm thu'})
    assert.ok(visible())
    await view.press({text:ids[1]})
    await view.press({text:'Đọc trạng thái nghiệm thu'})
    assert.equal(visible(),null)
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('Skill pin inspection drops obsolete evidence after revocation or store replacement', async () => {
  const skillId='fixture-skill', digest='c'.repeat(64)
  for (const failure of ['SKILL_HOST_UNCONFIGURED','STORE_INSTANCE_CHANGED']) {
    const calls=[]
    const host=mockHost({requests:{
      'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
      'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[],
      'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
      'dreaming.snapshot':request=>{
        const row=snapshot(request)
        return {...row,state:{...row.state,tasks:{'same-task':{
          ...row.state.tasks['same-task'],requiredSkills:[skillId],
        }}}}
      },
      'dreaming.rememberOpenRun':({run,storeInstance})=>({run,storeInstance}),
      'dreaming.taskSkillPins':request=>{
        calls.push(request)
        if (calls.length===3) throw new Error(failure)
        return {...request,skills:[{skillId,state:'PINNED',version:'1.0.0',digest,runtime:'codex',
          packageIntegrity:request.verifySkill?'VERIFIED':'NOT_TESTED'}]}
      },
    }})
    const view=await mount(panel,{host})
    const find=text=>view.find({type:'Text',text})
    try {
      await view.press({text:ids[0]})
      await view.press({text:'Xem phiên bản skill của Task'})
      await view.press({text:'Kiểm tra package '+skillId})
      assert.ok(find('SHA-256 và gói phụ thuộc khớp.'))
      await view.press({text:'Kiểm tra package '+skillId})
      assert.deepEqual(calls,[scope(ids[0]),...Array(2).fill({...scope(ids[0]),verifySkill:skillId,verifyDigest:digest})])
      assert.equal(find('SHA-256 và gói phụ thuộc khớp.'),null,failure)
      assert.equal(find('SHA-256 '+digest),null,failure)
      if (failure==='STORE_INSTANCE_CHANGED') {
        assert.ok(find('Kho dữ liệu đã đổi. Chọn lại Run muốn xem.'))
        assert.equal(view.find({type:'Button',text:'Xem phiên bản skill của Task'}),null)
      } else {
        assert.ok(find('Host chưa cấp registry skill cho Run này.'))
        assert.ok(view.find({type:'Button',text:'Xem phiên bản skill của Task'}))
      }
      assert.deepEqual(view.errors,[])
    } finally { await view.unmount() }
  }
})

test('Saved Bot schedules show their configured missed-tick policy and UTC, not form defaults', async () => {
  const bots=['schedule-bot-a','schedule-bot-b']
  const host=mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':[],
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':bots,
    'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
    'dreaming.botHistory':({bot})=>({botId:bot,storeInstance,epoch:1,enabled:true,consumed:0,budget:2,remaining:2,
      runs:[],runCount:0,openRunCount:0,stoppingRunCount:0,unverifiedRunCount:0,
      schedules:[{triggerId:'saved',storeInstance,generation:1,status:'SCHEDULED',pendingCount:0,claimedCount:0,lastSkipped:null,
        ...(bot===bots[0]?{missed:'catch-up',catchUpLimit:7,timezone:'Asia/Ho_Chi_Minh',
          next:{instant:1765504800,local:'2025-12-12T09:00:00+07:00'}}:
          {missed:'skip',graceSeconds:12,timezone:'UTC',next:null})}],
    }),
  }})
  const view=await mount(panel,{host})
  const find=text=>view.find({type:'Text',text})
  try {
    await view.press({text:bots[0]})
    assert.ok(find('saved · Asia/Ho_Chi_Minh · Giờ dự kiến: 2025-12-12T09:00:00+07:00'))
    assert.ok(find('Mốc tiếp theo (UTC): 2025-12-12T02:00:00.000Z'))
    assert.ok(find('Quy tắc đã lưu khi lỡ lịch: Chạy bù tối đa 7 lần'))
    assert.equal(find('Quy tắc đã lưu khi lỡ lịch: Bỏ qua sau 12 giây'),null)
    await view.press({text:bots[1]})
    assert.ok(find('Quy tắc đã lưu khi lỡ lịch: Bỏ qua sau 12 giây'))
    assert.equal(find('Quy tắc đã lưu khi lỡ lịch: Chạy bù tối đa 7 lần'),null)
    assert.equal(find('Mốc tiếp theo (UTC): 2025-12-12T02:00:00.000Z'),null)
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('An unconfirmed Bot selection hides prior Bot controls until a new exact read', async () => {
  const a='fence-bot-a', b='fence-bot-b'
  for (const issue of ['unavailable','wrong-bot','same-bot-unavailable']) {
    const reads=[]
    let failing=false
    let writes=0
    const host=mockHost({requests:{
      'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':[],
      'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[a,b],
      'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null,
      'dreaming.botHistory':({bot})=>{
        reads.push(bot)
        if (failing && issue!=='wrong-bot') throw new Error('BOT_HISTORY_UNAVAILABLE')
        return {botId:failing?a:bot,storeInstance,epoch:1,enabled:true,budget:bot===a?1:2,consumed:0,
          remaining:bot===a?1:2,runs:[],runCount:0,openRunCount:0,stoppingRunCount:0,unverifiedRunCount:0,
          schedules:[{triggerId:'saved-'+bot,storeInstance,generation:1,status:'SCHEDULED',
            timezone:'UTC',next:null,pendingCount:0,claimedCount:0,lastSkipped:null}]}
      },
      'dreaming.botSetEnabled':()=>{writes++; throw new Error('UNEXPECTED_WRITE')},
    }})
    const view=await mount(panel,{host})
    const schedule=bot=>view.find({type:'Button',text:'Tạm dừng lịch saved-'+bot})
    try {
      await view.press({text:a})
      assert.ok(schedule(a))
      assert.ok(view.find({type:'Button',text:'Pause Bot'}))
      failing=true
      const requested=issue==='same-bot-unavailable'?a:b
      await view.press({text:requested})
      assert.equal(schedule(a),null,issue)
      assert.equal(schedule(b),null,issue)
      assert.equal(view.find({type:'Button',text:'Pause Bot'}),null,issue)
      assert.equal(view.find({type:'Button',text:'Tìm trong bộ nhớ'}),null,issue)
      failing=false
      await view.press({text:b})
      assert.ok(schedule(b))
      assert.equal(schedule(a),null)
      assert.deepEqual(reads,[a,requested,b])
      assert.equal(writes,0)
      assert.deepEqual(view.errors,[])
    } finally { await view.unmount() }
  }
})

test('Switching quota models clears the first preview and sends exactly one new read', async () => {
  const supported='supported-fixture-model', unsupported='unsupported-fixture-model'
  const oldReason='fixture-quota: Quan sát cũ hoặc chưa xác minh tài khoản', newReason='fixture-quota: Không có model này'
  const ack=model=>'Giao diện đã nhận yêu cầu xem trước cho model: '+model
  const calls=[]
  const host=mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':[], 'dreaming.lastOpenRun':null,
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[], 'dreaming.pendingCreate':null,
    'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
    'dreaming.quotaPolicyPreview':request=>{
      calls.push(request)
      const reason=request.model===supported ? 'OBSERVATION_STALE' : 'MODEL_UNAVAILABLE'
      return {status:'PREVIEW',model:request.model,selectedAlias:null,
        reasons:[{alias:'fixture-quota',reason,observedAt:null,cachedThrough:null}]}
    },
  }})
  const view=await mount(panel,{host})
  const text=t=>view.findAll({type:'Text'}).find(row=>row.text?.replace(/\s+:/g,':').replace(/\s+/g,' ').trim()===t) ?? null
  const edit=model=>view.type({label:'Model cần kiểm tra'},model,{replace:true})
  const preview=()=>view.press({text:'Xem tài khoản đủ điều kiện'})
  try {
    await edit(supported)
    assert.equal(text(ack(supported)),null)
    await preview()
    assert.ok(text(ack(supported)))
    assert.ok(text('Model: '+supported))
    assert.ok(text(oldReason))
    assert.equal(text(newReason),null)
    await edit(unsupported)
    assert.equal(text(ack(supported)),null)
    assert.equal(text(ack(unsupported)),null)
    assert.equal(text('Model: '+supported),null)
    assert.equal(text(oldReason),null)
    assert.equal(text('Model: '+unsupported),null)
    assert.deepEqual(calls,[{model:supported}])
    await preview()
    assert.deepEqual(calls,[{model:supported},{model:unsupported}])
    assert.ok(text(ack(unsupported)))
    assert.ok(text('Model: '+unsupported))
    assert.ok(text(newReason))
    assert.equal(text(oldReason),null)
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('Run journal page actions preserve exact cursors across A to B to A', async () => {
  const first = '#1 · CreateRun · thế hệ 1'
  const second = '#2 · ReplaceSupervisor · thế hệ 1'
  const boundary = '#50 · ReplaceSupervisor · thế hệ 1'
  const last = '#51 · AddTask · thế hệ 1'
  const calls = []
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[], 'dreaming.pendingCreate':null,
    'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
    'dreaming.rememberOpenRun':request=>request,
    'dreaming.snapshot':({run})=>({...snapshot({run}),sequence:run==='run-a' ? 51 : 1}),
    'dreaming.events':({run,storeInstance:instance,after})=>{
      assert.equal(instance,storeInstance)
      calls.push([run,after])
      assert.ok(after === 0 || (run === 'run-a' && after === 50))
      const head = run === 'run-a' ? (after === 0 ? 50 : 51) : 1
      return Array.from({length:head-after},(_,index)=>{
        const sequence=after+index+1
        return {sequence,generation:1,type:sequence===1?'CreateRun':sequence===51?'AddTask':'ReplaceSupervisor'}
      })
    },
  }})
  const view=await mount(panel,{host})
  const text=label=>view.find({type:'Text',text:label})
  const expect=(present, absent)=>{
    for (const label of present) assert.ok(text(label),label)
    for (const label of absent) assert.equal(text(label),null)
  }
  try {
    for (const run of ['run-a','run-b','run-a']) {
      await view.press({text:run})
      expect([],[first,second,boundary,last])
      await view.press({text:'Đọc hoạt động mới'})
      if (run==='run-b') {
        expect([first],[second,boundary,last])
      } else {
        expect([first,second,boundary],[last])
        await view.press({text:'Đọc hoạt động mới'})
        expect([second,boundary,last],[first])
      }
    }
    assert.deepEqual(calls,[['run-a',0],['run-a',50],['run-b',0],['run-a',0],['run-a',50]])
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('Supervisor handoff history keeps exact event labels on the selected Run', async () => {
  const button = 'Xem lịch sử bàn giao Supervisor'
  const row = run => '#3 · previous-' + run + ' → supervisor-' + run
  const calls = []
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[], 'dreaming.pendingCreate':null,
    'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
    'dreaming.rememberOpenRun':request=>request, 'dreaming.snapshot':snapshot,
    'dreaming.supervisorHistory':request=>{
      const {run} = request
      assert.deepEqual(request,{run,storeInstance,sequence:3,generation:1})
      calls.push(run)
      return {...request,currentSupervisor:'supervisor-'+run,more:false,events:[{
        sequence:3,previous:'previous-'+run,supervisor:'supervisor-'+run,
        changedBy:'fixture-owner',recordedAt:1780000000,reason:'Scoped test handoff',
      }]}
    },
  }})
  const view=await mount(panel,{host})
  const text=label=>view.find({type:'Text',text:label})
  try {
    for (const run of ['run-a','run-b','run-a']) {
      const neighbor = run==='run-a' ? 'run-b' : 'run-a'
      await view.press({text:run})
      assert.equal(text(row(run)),null)
      assert.equal(text(row(neighbor)),null)
      await view.press({text:button})
      assert.ok(text(row(run)))
      assert.equal(text(row(neighbor)),null)
    }
    assert.deepEqual(calls,['run-a','run-b','run-a'])
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('MCP buttons name the exact server and Cancel never revokes its same-named neighbor', async () => {
  const run=ids[0], calls=[]
  const button=server=>'Thu hồi quyền '+server+'/read'
  const host=mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'},'dreaming.runs':ids,'dreaming.lastOpenRun':null,
    'dreaming.activityFilter':{mode:'all'},'dreaming.bots':[],'dreaming.pendingCreate':null,
    'dreaming.pendingBotCreate':null,'dreaming.pendingTaskRequest':null,
    'dreaming.snapshot':snapshot,'dreaming.rememberOpenRun':request=>request,
    'dreaming.mcpPeerTools':()=>({...scope(run),peer:'peer-'+run,more:false,tools:
      ['fixture-primary','fixture-neighbor'].map(server=>({server,name:'read',status:'INVOKE_GRANTED',revision:1}))}),
    'dreaming.mcpRevokePeerTool':request=>{
      calls.push(request)
      return {...request,status:'REVOKED',revision:2,queuedDenied:1}
    },
  }})
  const view=await mount(panel,{host})
  const draft=server=>'Thu hồi '+server+'/read cho peer-'+run+' trong cả Run này, không chỉ Task đang xem.'
  const find=text=>view.find({type:'Text',text})
  try {
    await view.press({text:run})
    await view.press({text:'Xem quyền MCP đã lưu'})
    await view.press({text:button('fixture-neighbor')})
    assert.ok(find(draft('fixture-neighbor')))
    await view.press({text:'Hủy'})
    assert.equal(find(draft('fixture-neighbor')),null)
    assert.deepEqual(calls,[])
    await view.press({text:button('fixture-primary')})
    assert.ok(find(draft('fixture-primary')))
    await view.press({text:'Xác nhận thu hồi'})
    assert.deepEqual(calls,[{...scope(run),peer:'peer-'+run,server:'fixture-primary',name:'read',revision:1}])
    assert.ok(find('Đã thu hồi quyền MCP và chặn 1 yêu cầu còn trong hàng đợi. Không xác nhận dừng yêu cầu đã gửi.'))
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})

test('Retention distinguishes stopped dirty Run from clean sibling with the same Task ID', async () => {
  const storeInstance = 'a'.repeat(32)
  const ids = ['run-a','run-b']
  const observed = []
  let stopped = false
  let released = false
  const meta = run => ({
    run, storeInstance, sequence:run==='run-a' && stopped ? 4 : 3, generation:run==='run-a' && stopped ? 2 : 1, taskId:'same-task', attempt:1,
  })
  const host = mockHost({requests:{
    'dreaming.health':{backend:'protocol-ready'}, 'dreaming.runs':ids, 'dreaming.lastOpenRun':null,
    'dreaming.activityFilter':{mode:'all'}, 'dreaming.bots':[], 'dreaming.reducedMotion':{enabled:true},
    'dreaming.pendingCreate':null, 'dreaming.pendingBotCreate':null, 'dreaming.pendingTaskRequest':null,
    'dreaming.snapshot':({run})=>({
      stream:'run/'+run, storeInstance, sequence:meta(run).sequence, generation:meta(run).generation,
      state:{
        objective:run, lead:'lead-'+run, supervisor:'supervisor-'+run,
        stopped:run==='run-a' && stopped, completed:false, taskRequests:{},
        tasks:{'same-task':{status:'ASSIGNED',attempt:1,dependencies:[],peer:'peer-'+run}},
      },
    }),
    'dreaming.rememberOpenRun':request=>request,
    'dreaming.stop':request=>{
      assert.equal(request.run,'run-a')
      assert.equal(request.storeInstance,storeInstance)
      assert.equal(stopped,false)
      stopped=true
      return {status:'STOPPED',proof:'NO_NATIVE_LAUNCH'}
    },
    'dreaming.worktreeRetention':request=>{
      assert.deepEqual(request,meta(request.run))
      observed.push([request.run,request.sequence,request.generation])
      if (request.run==='run-a') return {...request,status:'retained',reason:'worktree_files_present'}
      return released ? {...request,status:'released',reason:'data_preserved_by_policy'} :
        {...request,status:'present',reason:'no_checkout_changes_observed'}
    },
  }})
  const view = await mount(panel,{host})
  const text = text => view.find({type:'Text',text})
  const labels = ['Giữ worktree: còn file thay đổi, file mới hoặc file bị Git ignore.',
    'Chưa thấy thay đổi trong worktree. Đây không phải quyền dọn.',
    'Worktree đã được tháo theo biên nhận; chính sách giữ thư mục dữ liệu.']
  const read = async expected => {
    await view.press({text:'Kiểm tra lý do giữ worktree'})
    for (const [i,label] of labels.entries()) assert.equal(Boolean(text(label)),i===expected)
    assert.ok(text('Chỉ đọc lần này. Chưa xác nhận xuất artifact hoặc dừng tiến trình.'))
  }
  try {
    await view.press({text:'run-a'})
    await read(0)
    await view.press({text:'Dừng toàn bộ Run'})
    await view.press({text:'Xác nhận dừng toàn bộ Run'})
    assert.equal(text(labels[0]),null)
    await read(0)
    await view.press({text:'run-b'})
    assert.equal(text(labels[0]),null)
    await read(1)
    released=true
    await read(2)
    await view.press({text:'run-a'})
    assert.equal(text(labels[2]),null)
    await read(0)
    assert.deepEqual(observed,[['run-a',3,1],['run-a',4,2],['run-b',3,1],['run-b',3,1],['run-a',4,2]])
    assert.deepEqual(view.errors,[])
  } finally { await view.unmount() }
})
