import { ackDraft, changeCriterion, changePath, draftFor, draftReady, editDraft, freezeDraft, restorePendingDraft, unlockDraft } from './task-draft.mjs'
import { activityRows, appendTimelinePage, emptyTimeline, fileChangesPage, filterActivityRows, fromKernelSnapshot, goalStatusScope, loadAttemptTimeline, loadGoalStatus, loadFileChanges, loadPeerTools, loadRunSelection, loadWorktreeRetention, matchesGoalStatus, matchesWorktreeRetention, observeTimelineHead, peerActivityObservation, peerActivityScope, peerStopInput, runStopInput, runboxRepositoryPath, saveInitialRunboxRepository, refreshRunSelection, reopenLastRun, staleRunReceipt, summarizeRun } from './activity.mjs'
import { atom, Button, Heading, Input, plugin, read, Row, set, settings, Spinner, Stack, Switch, Text } from 'orca'

const goal = atom('')
const pendingCreate = atom<{run: string, objective: string,recovery:'SAME_STORE'|'REPLACED_STORE'|'UNKNOWN'} | null>(null)
const botGoal = atom('')
const botBudget = atom('1')
const budgetDraft = atom<{bot: string, epoch: number, storeInstance: string, raw: string} | null>(null)
const pendingBot = atom<{bot: string, objective: string, budget: number, recovery: 'SAME_STORE'|'REPLACED_STORE'|'UNKNOWN'} | null>(null)
const bots = atom<string[]>([])
type ScheduleSummary = {triggerId: string, generation: number, storeInstance:string, status: 'PAUSED' | 'SCHEDULED' | 'PREVIEW_UNAVAILABLE',
  timezone: string, next: {instant: number, local: string} | null,
  missed?: string, catchUpLimit?: number, graceSeconds?: number,
  pendingCount: number, claimedCount: number, lastSkipped: {count: number, latestInstants: number[]} | null,
  activeRunCount?: number, activeRuns?: {run: string, phase: 'OPEN' | 'STOPPING'}[],
  recentSuppressions?: {instant: number, reason: string}[]}
function savedSchedulePolicy(schedule: ScheduleSummary) {
  const {missed,catchUpLimit,graceSeconds} = schedule
  if (missed === 'coalesce') return 'Chỉ chạy lần gần nhất'
  if (missed === 'skip' && typeof graceSeconds === 'number' && Number.isInteger(graceSeconds) &&
      graceSeconds >= 0 && graceSeconds <= 3600) return 'Bỏ qua sau ' + graceSeconds + ' giây'
  if (missed === 'catch-up' && typeof catchUpLimit === 'number' && Number.isInteger(catchUpLimit) &&
      catchUpLimit >= 1 && catchUpLimit <= 30) return 'Chạy bù tối đa ' + catchUpLimit + ' lần'
  return 'Chưa xác minh chính sách đã lưu'
}
type BotSelection = {botId: string, storeInstance: string, epoch: number, enabled: boolean, consumed: number,
  budget: number, remaining: number, runCount: number, nextBefore: string | null,
  openRunCount: number, stoppingRunCount: number, unverifiedRunCount: number,
  runs: {run: string, wakeOrigin?: string, phase: string}[], schedules: ScheduleSummary[]}
const selectedBot = atom<BotSelection | null>(null)
type BotRunSummary = {botId:string,run:string,wakeEpoch:number,phase:string,sequence:number|null,
  taskCount:number|null,acceptedTaskCount:number|null,evidenceRecorded:boolean}
const botRunSummary = atom<{selection: BotSelection, summary: BotRunSummary} | null>(null)
const scheduleDraft = atom({triggerId: '', timezone: 'UTC', time: '09:00', missed: 'coalesce'})
type ScheduleInput = {bot: string, storeInstance: string, triggerId: string, timezone: string, hour: number, minute: number, missed: string}
const schedulePreview = atom<{input: ScheduleInput, plan: string, ticks: {instant: number, local: string, utc: string}[]} | null>(null)
const runs = atom<string[]>([])
const status = atom('Chưa kiểm tra worker')
const pythonSetup = atom<'hidden' | 'first-run' | 'restart-needed'>('hidden')
const pythonDraft = atom('')
const runboxSetup = atom<'hidden' | 'first-run' | 'restart-needed'>('hidden')
const runboxDraft = atom('')
const validPythonPath = (path: string) => path.length <= 4096 && path === path.trim() &&
  !/[\u0000-\u001f\u007f]/.test(path) && /^(?:[a-z]:[\\/]|\/(?!\/))/i.test(path) &&
  /(?:^|[\\/])python(?:3(?:\.[0-9]{1,3})?t?)?(?:\.exe)?$/i.test(path)
const busy = atom(false)
const orcaHostMethods = {workspaceList:'Danh sách workspace', agentList:'Danh sách agent',
  agentLaunch:'Khởi chạy agent', terminalFocus:'Chuyển đến terminal', workspaceContext:'Đọc workspace đang mở'} as const
type OrcaHostCheck = {api: 'COMPATIBLE_VERSION' | 'UNKNOWN_OR_TOO_OLD',
  methods: Record<keyof typeof orcaHostMethods, 'EXPOSED' | 'NOT_EXPOSED' | 'UNKNOWN'>}
const orcaHostCheck = atom<OrcaHostCheck | null>(null)
const orcaMethodLabels = {EXPOSED:'có trong API', NOT_EXPOSED:'worker không thấy', UNKNOWN:'chưa xác minh'} as const
const selectedRun = atom<string | null>(null)
const runPreferenceNotice = atom('')
const requests = atom<{requestId: string, status: string, goal: string}[]>([])
const taskDrafts = atom(new Map())
const retiredStores = atom(new Set<string>())
const activeStore = atom<string | null>(null)
const taskRecoveryBlocked = atom(false)
const timeline = atom(emptyTimeline(null))
const activity = atom<ReturnType<typeof activityRows>>([])
const filters = {all:'Tất cả Peer', stoppable:'Peer có thể gửi Stop', attention:'Peer cần chú ý'} as const
type ActivityFilter = keyof typeof filters
const activityFilter = atom<ActivityFilter>('all')
const reducedMotion = atom(true)
const peerActivityRead = atom<{selection: ReturnType<typeof summarizeRun>, rowId:string,
  label: string, checkedAt: number} | null>(null)
const stopPeerDraft = atom<ReturnType<typeof activityRows>[number] | null>(null)
type LeadFocusOffer = {view: ReturnType<typeof summarizeRun>, token: string}
const leadLaunchOffer = atom<LeadFocusOffer | null>(null)
const leadFocusLabels: Record<string,string> = {
  HOST_UNCONFIGURED:'Chưa cấu hình nguồn xác minh cửa sổ Lead của host.',
  HOST_INCOMPATIBLE:'Host chưa cung cấp đủ thao tác kiểm tra và mở cửa sổ Lead.',
  LEAD_UNVERIFIED:'Chưa tìm được cửa sổ Lead đã xác minh của Run này.',
  SELECTION_CHANGED:'Run đã đổi. Tải lại trước khi mở Lead.',
  OFFER_UNAVAILABLE:'Lượt mở Lead đã hết hiệu lực. Kiểm tra lại cửa sổ.',
  WORKSPACE_CONFIRMED:'Orca đã báo mở đúng workspace của Lead; chưa xác minh được ô đang nhận bàn phím.',
  UNAVAILABLE:'Cửa sổ Lead không còn khớp. Không chuyển sang cửa sổ khác.',
  NOT_FOCUSED:'Orca không mở được cửa sổ Lead đã chọn.',
  UNVERIFIED:'Chưa xác nhận được kết quả mở cửa sổ Lead.',
}
const leadLaunchLabels: Record<string,string> = {
  HOST_UNCONFIGURED:'Chưa cấu hình nguồn xác minh khởi chạy Lead trên host.',
  HOST_INCOMPATIBLE:'Host chưa cấp thao tác khởi chạy Lead.',
  LEAD_UNVERIFIED:'Chưa xác minh được cấu hình Lead của Run này.',
  SELECTION_CHANGED:'Run đã đổi. Kiểm tra lại trước khi khởi chạy Lead.',
  OFFER_UNAVAILABLE:'Lượt xác nhận đã hết hiệu lực. Kiểm tra lại trước khi bấm.',
  PANE_BINDING_RECORDED:'Đã ghi nhận cửa sổ Lead của Run. Chưa gửi Task.',
  CLAIMED_NOT_SENT:'Run đã đổi trước khi gửi lệnh. Chưa khởi chạy Lead.',
  SEND_UNCERTAIN:'Chưa rõ Orca đã nhận lệnh chưa. Không tự gửi lại.',
  ACK_RECORDED_UNVERIFIED:'Orca đã phản hồi nhưng chưa xác minh được cửa sổ Lead.',
  UNAVAILABLE:'Không còn xác minh được lượt khởi chạy Lead.',
}
const runOverview = atom<ReturnType<typeof summarizeRun> | null>(null)
const stopRunDraft = atom<ReturnType<typeof summarizeRun> | null>(null)
type SupervisorHistory = {run:string,storeInstance:string,sequence:number,generation:number,currentSupervisor:string,more:boolean,
  events:{sequence:number,previous:string,supervisor:string,changedBy:string,reason:string,recordedAt:number}[]}
const supervisorHistory = atom<{selection:ReturnType<typeof summarizeRun>,report:SupervisorHistory} | null>(null)

type RunReceipt = {runId: string, storeInstance: string, sequence: number, observedAt: number, tasks: number, accepted: number}
const lastRunReceipt = atom<RunReceipt | null>(null)
const offlineRun = atom<RunReceipt | null>(null)
type ReconciliationItem = {taskId: string | null, operation: AttemptOperation | 'stop', attempt: number | null}
type GoalStatus = {run: string, storeInstance: string, sequence: number, generation: number, status: string, taskCount: number,
  acceptedTaskCount: number, pendingLeadRequests: number, uncertainEffectCount: number, reconciliation: ReconciliationItem[],
  mcpWrites?: {inFlight: number, unresolved: number}, browserWrites?: {inFlight: number, unresolved: number}, gates: {id: string, status: string}[]}
type BrowserControlView = {run:string; generation:number; sequence:number; storeInstance:string;
  state:'RECORDED' | 'NOT_CONFIGURED'; assignedActor:number; ownerTakeover:number}
type BrowserRegistryEntry = {registry:'DEPENDENCIES_READY'|'DEPENDENCIES_UNAVAILABLE'; blockedDependencies:string[]}
type BrowserRegistryView = {active:BrowserRegistryEntry|null; candidate:BrowserRegistryEntry|null; backend:'NOT_PROBED'; epoch:number}
const browserControl = atom<(BrowserControlView & {pluginRegistry:BrowserRegistryView|null}) | null>(null)
const goalStatus = atom<GoalStatus | null>(null)
const goalViewRevision = atom(0)
type WorktreeChanges = {run: string, taskId: string, sequence: number, generation: number, attempt: number,
  storeInstance: string,
  committed: {path: string, status: string}[], pending: {path: string, index: string, workingTree: string}[]}
const worktreeChanges = atom<WorktreeChanges | null>(null)
type RetentionScope = Omit<WorktreeChanges, 'committed' | 'pending'>
const worktreeRetention = atom<(RetentionScope & {reason: string}) | null>(null)
const retentionLabels: Record<string,string> = {
  worktree_operation_active_or_uncertain:'Giữ worktree: có thao tác đang chạy hoặc chưa đối soát.',
  worktree_head_changed:'Giữ worktree: có commit sau mốc cấp phát.',
  worktree_files_present:'Giữ worktree: còn file thay đổi, file mới hoặc file bị Git ignore.',
  worktree_index_state_unverified:'Giữ worktree: chưa xác minh được trạng thái Git.',
  no_checkout_changes_observed:'Chưa thấy thay đổi trong worktree. Đây không phải quyền dọn.',
  reconciliation_required:'Chưa xác minh được worktree. Cần đối soát trên host.',
  data_preserved_by_policy:'Worktree đã được tháo theo biên nhận; chính sách giữ thư mục dữ liệu.',
}
type PeerToolView = {run:string, taskId:string, peer:string, attempt:number, generation:number, sequence:number, storeInstance:string,
  more:boolean, tools:{server:string, name:string, revision:number, status:string}[]}
const peerTools = atom<PeerToolView | null>(null)
const peerToolsRevision = atom(0)
const revokeToolDraft = atom<{view:PeerToolView,server:string,name:string,revision:number} | null>(null)
const toolStates: Record<string,string> = {REVOKED:'Đã thu hồi', EXPIRED:'Đã hết hạn',
  SCHEMA_CHANGED:'Schema đã đổi', SERVER_DISABLED:'Server đã tắt',
  INVOKE_GRANTED:'Đã cấp quyền gọi', DISCOVERY_ONLY:'Chỉ được tìm'}
const runboxTierLabels = {worktree:'Worktree',process:'Tiến trình',wsl2:'WSL2',container:'Container',vm:'Máy ảo',remote:'Host từ xa'} as const
type RunboxTier = keyof typeof runboxTierLabels
const runboxPreflight = atom<{run:string,storeInstance:string,generation:number,sequence:number,
  requestedTier:RunboxTier, status:string} | null>(null)
const runboxPreflightText: Record<string,string> = {
  NOT_CONFIGURED:'Host chưa cấu hình đường dẫn repo và thư mục Runbox.',
  HOST_PATHS_UNVERIFIED:'Đường dẫn host không hợp lệ hoặc không tách riêng.',
  GIT_UNVERIFIED:'Chưa xác minh được repo và commit hiện tại.',
  WORKTREE_LAYOUT_VERIFIED:'Đã kiểm tra repo, commit và đường dẫn riêng của Runbox.',
  TIER_UNSUPPORTED:'Backend này không hỗ trợ mức cô lập đã chọn; không tự hạ xuống worktree.',
}
const worktreePage = atom(0)
const worktreeViewRevision = atom(0)
type SkillPinView = {run:string,taskId:string,attempt:number,generation:number,sequence:number,storeInstance:string,
  skills:{skillId:string,state:string,version:string|null,digest:string|null,runtime:string|null,
    packageIntegrity?:string,integrityReason?:string,declaredRuntime?:string}[]}
const taskSkillPins = atom<SkillPinView | null>(null)
const skillPinStateLabels: Record<string,string> = {
  PINNED:'Đã ghim cho Run', UNPINNED_DEFAULT:'Có bản mặc định, Run chưa ghim',
  NOT_INSTALLED:'Chưa cài', PACKAGE_MISSING:'Không tìm thấy package',
  REVOKED:'Đã thu hồi', REGISTRY_UNAVAILABLE:'Chưa có registry',
}
type AttemptOperation = 'launch' | 'revise' | 'stop-peer'
type AttemptTimeline = {run:string, taskId:string, attempt:number, through:number, generation:number, legacyUnattributed:number,
  storeInstance:string, candidateEvidence:string, candidateDigest:string | null, candidateGitCommit:string | null,
  currentUncertainOperations: AttemptOperation[] | null,
  currentSkillBlock: string | null,
  migrationOutcomes: {native:number, logical:number, pendingUnconfirmed:number, fenced:number,
    reconciledUnchanged:number, unknown:number, legacyUnattributed:number},
  events:{event:string, sequence:number, passed?:boolean, loadedSkills?:{id:string,digest:string}[],
    configuredProfile?:{revision:number,model:string,effort:string,evidence:string,turnModel:null}}[]}
const candidateEvidenceLabels:Record<string,string> = {
  REVIEW_BOUND:'Biên nhận Review khớp đúng nội dung đã bàn giao.',
  ACCEPTANCE_BOUND:'Biên nhận bàn giao, Review và nghiệm thu khớp cùng nội dung ở lần này.',
  LEGACY_UNVERIFIED:'Biên nhận Review cũ không ghi mã nội dung. Chưa đối chiếu được.',
  CONFLICT:'Biên nhận không khớp. Không dùng lần này làm bằng chứng nghiệm thu.',
}
const attemptTimeline = atom<AttemptTimeline | null>(null)
const attemptViewRevision = atom(0)
const skillBlockLabels: Record<string,string> = {
  SKILL_HOST_UNCONFIGURED:'Host chưa cấu hình nạp skill.',
  SKILL_BINDING_NOT_FOUND:'Chưa ghim phiên bản skill bắt buộc cho Run.',
  SKILL_RUNTIME_UNSUPPORTED:'Runtime được chọn không tương thích.',
  SKILL_REVOKED:'Phiên bản skill đã bị thu hồi.',
  SKILL_INTEGRITY:'Nội dung skill không khớp bản đã ghim.',
  SKILL_PACKAGE_MISSING:'Thiếu gói skill hoặc phụ thuộc.',
  SKILL_DEPENDENCY_CYCLE:'Các skill phụ thuộc lẫn nhau tạo thành vòng.',
  SKILL_DEPENDENCY_CONFLICT:'Các bản skill phụ thuộc không khớp.',
  SKILL_DEPENDENCY_LIMIT:'Các phụ thuộc vượt giới hạn.',
  SKILL_POLICY_DENIED:'Host không có đủ quyền để nạp skill.',
}
const attemptOperationLabels: Record<AttemptOperation,string> = {
  launch:'Khởi chạy agent', revise:'Gửi yêu cầu sửa', 'stop-peer':'Dừng Peer',
}
const attemptLabels: Record<string,string> = {Assign:'Giao Task', ConfirmNativeBinding:'Ghi nhận phiên',
  Handback:'Nộp bằng chứng', Review:'Review', RequestRevision:'Yêu cầu sửa', AcceptTask:'Nghiệm thu Task'}
const goalLabels: Record<string,string> = {
  WAITING_TASKS: 'Còn Task chưa được Lead nghiệm thu',
  WAITING_LEAD_REQUESTS: 'Lead còn yêu cầu chưa xử lý',
  NEEDS_EFFECT_RECONCILIATION: 'Chờ đối soát thao tác',
  WAITING_TOOL_WRITE: 'Chờ lượt ghi của công cụ',
  WAITING_ACCOUNT_MOVE: 'Chờ xác minh việc đổi tài khoản',
  NEEDS_VERIFICATION: 'Chờ kiểm thử tích hợp độc lập',
  VERIFICATION_FAILED: 'Kiểm thử tích hợp chưa đạt',
  READY_FOR_LEAD: 'Đã đạt kiểm thử, chờ Lead kết thúc Run',
  COMPLETED: 'Run đã hoàn thành',
  STOPPING: 'Đang chờ xác nhận dừng',
  STOPPED: 'Run đã dừng, không phải hoàn thành',
}
type QuotaRow = {alias: string, source: 'cockpit', state: string, observedAt: number | null,
  ageSeconds: number | null, needsRefresh: boolean, lastCheckFailure?: string,
  windows: {name: string, remainingPercent: number, resetAt: number | null}[]}
const quota = atom<QuotaRow[] | null>(null)
const quotaModel = atom('')
const quotaPolicyPending = atom(false)
type QuotaPolicyView = {status:string, model?:string, selectedAlias?:string|null,
  leaseEvaluation?:string, evaluatedAt?:number,
  reasons?:{alias:string,reason:string,observedAt:number|null,cachedThrough:number|null}[]}
const quotaPolicyView = atom<QuotaPolicyView | null>(null)
const quotaPolicyReasons: Record<string,string> = {
  EXCLUDED:'Bị loại theo chính sách', AUTH_REQUIRED:'Chính sách ghi cần đăng nhập lại',
  MODEL_UNAVAILABLE:'Không có model này', LEASE_UNAVAILABLE:'Đang có lượt giữ hoặc chuyển chưa đối soát',
  OBSERVATION_STALE:'Quan sát cũ hoặc chưa xác minh tài khoản', ALLOWANCE_UNKNOWN:'Chưa rõ lượng còn lại',
  REFRESH_REQUIRED:'Cần đọc mới trước khi dùng', DEPLETED:'Đã hết quota', ELIGIBLE:'Đủ điều kiện theo dữ liệu đã lưu',
}
const quotaPolicyBlocks: Record<string,string> = {
  POLICY_UNCONFIGURED:'Host chưa cấu hình chính sách tài khoản.',
  QUOTA_POLICY_UNAVAILABLE:'Không đọc được chính sách riêng của host.',
  QUOTA_STORE_UNAVAILABLE:'Không đọc được quota đã lưu.',
  VALIDATION:'Chính sách đã lưu không hợp lệ.',
  PREVIEW_UNAVAILABLE:'Chưa đọc được chính sách.',
  PREVIEW_REQUEST_UNCONFIRMED:'Chưa nhận được kết quả kiểm tra model. Hãy thử đọc lại.'
}

type ProviderCell = {state:string, source:string | null, reason:string}
const providerProfiles = atom<{provider:string, state:string, observedAt:number | null, capabilities:Record<string,ProviderCell>,
  observedVersion: string | null, versionPin: string, executablePin: string, isolatedProfile: string}[]>([])

type CodexModelOption = {id: string, model: string, efforts: string[], defaultEffort: string}
const codexModelOptions = atom<{status: string, models: CodexModelOption[]} | null>(null)

type RoleName = 'lead' | 'supervisor' | 'peer'
type RequestedRole = {role: RoleName, revision: number, requested: {provider: 'codex', model: string, effort: string} | null, effective: null}
type RoleView = {run: string, storeInstance: string, generation: number, editable: boolean, roles: RequestedRole[]}
const roleView = atom<RoleView | null>(null)
const roleDraft = atom<{role: RoleName, model: string, effort: string} | null>(null)
const roleProblem = atom('')
const roleNames: Record<RoleName,string> = {lead:'Lead',supervisor:'Supervisor',peer:'Peer'}

type MemoryPreview = {record_id: string, subject: string, source_id: string, source_revision: number,
  effective_at: number, snippet: string, conflict: boolean}
const memoryQuery = atom('')
const memoryDate = atom('')
const memoryResults = atom<{bot:string, storeInstance:string, count:number, items:MemoryPreview[], asOf?:number} | null>(null)
type OpenMemoryRecord = {bot:string, storeInstance:string, recordId:string, subject:string, source_id:string, content:string,
  deleteConfirmation?:string, correctionConfirmation?:string, asOf?:number}
const memoryRecord = atom<OpenMemoryRecord | null>(null)
type MemoryComparison = {record:OpenMemoryRecord,status:string,alternative_count:number,
  alternatives:{record_id:string,source_id:string,source_revision:number,effective_at:number,snippet:string}[]}
const memoryComparison = atom<MemoryComparison | null>(null)
const memoryCorrectionDraft = atom<{record:OpenMemoryRecord,content:string} | null>(null)
const memoryDeleteDraft = atom<OpenMemoryRecord | null>(null)

function clearMemory() {
  set(memoryResults, null)
  set(memoryRecord, null)
  set(memoryComparison, null)
  set(memoryCorrectionDraft,null)
  set(memoryDeleteDraft, null)
}

function clearBotSelection() {
  set(selectedBot,null)
  set(botRunSummary,null)
  set(budgetDraft,null)
  set(schedulePreview,null)
  clearMemory()
}

async function act(action: () => Promise<void>) {
  if (read(busy)) return
  set(busy, true)
  try { await action() }
  catch { set(status, 'Yêu cầu chưa xác nhận. Tải lại trước khi thao tác lại.') }
  finally { set(busy, false) }
}
function clearRunSelection() {
  set(supervisorHistory,null)
  set(runboxPreflight,null)
  set(stopRunDraft,null)
  set(taskSkillPins,null)
  set(roleView,null)
  set(roleDraft,null)
  set(roleProblem,'')
  set(taskRecoveryBlocked,false)
  set(stopPeerDraft,null)
  set(lastRunReceipt, null)
  set(offlineRun, null)
  set(selectedRun, null)
  set(runOverview, null)
  set(activity, [])
  set(requests, [])
  set(timeline, emptyTimeline(null))
  set(goalStatus, null)
  set(browserControl, null)
  set(goalViewRevision, read(goalViewRevision) + 1)
  set(worktreeViewRevision, read(worktreeViewRevision) + 1)
  set(worktreeChanges, null)
  set(worktreeRetention, null)
  set(peerToolsRevision, read(peerToolsRevision) + 1)
  set(peerTools, null)
  set(revokeToolDraft,null)
  set(worktreePage, 0)
  set(attemptViewRevision, read(attemptViewRevision) + 1)
  set(attemptTimeline, null)
  // Keep per-Run drafts: a retry must preserve the original request key.
}
function dropLiveRun(run: string | null, error: unknown) {
  const stale = staleRunReceipt(read(lastRunReceipt),run,error)
  clearRunSelection()
  set(lastRunReceipt,stale)
  set(offlineRun,stale)
}
function retireRunSelection(storeInstance: string) {
  set(retiredStores,new Set(read(retiredStores)).add(storeInstance))
  clearRunSelection()
  set(runPreferenceNotice,'Kho dữ liệu đã đổi. Chọn lại Run muốn xem.')
}
function rejectRunRead(error: unknown, active: () => boolean, storeInstance: string) {
  if (!active()) return null
  if (error instanceof Error && error.message === 'STORE_INSTANCE_CHANGED') {
    retireRunSelection(storeInstance)
    return null
  }
  throw error
}
async function refreshPinnedRun(run: string, storeInstance: string) {
  try {
    await selectRun(run,storeInstance)
    return true
  } catch (error) {
    if (!(error instanceof Error) || error.message !== 'STORE_INSTANCE_CHANGED') throw error
    retireRunSelection(storeInstance)
    return false
  }
}
async function selectRun(run: string, expectedInstance?: string) {
  set(goalStatus,null)
  set(browserControl,null)
  set(goalViewRevision, read(goalViewRevision) + 1)
  set(runPreferenceNotice,'')
  set(stopRunDraft,null)
  set(stopPeerDraft,null)
  set(peerToolsRevision, read(peerToolsRevision) + 1)
  set(attemptViewRevision, read(attemptViewRevision) + 1)
  set(worktreeViewRevision, read(worktreeViewRevision) + 1)
  set(worktreeRetention, null)
  // Migration observations can change without a new Kernel event or generation.
  set(attemptTimeline, null)
  const previous = read(lastRunReceipt)
  const oldStore = read(activeStore)
  let loaded
  try {
    loaded = await loadRunSelection(run,previous ?? {storeInstance:oldStore},read(retiredStores),
      () => plugin.request('dreaming.snapshot',expectedInstance ? {run,storeInstance:expectedInstance} : {run}))
  } catch (err) {
    dropLiveRun(run,err)
    throw err
  }
  const {snapshot,overview,rotated} = loaded
  if (expectedInstance && overview.storeInstance !== expectedInstance) throw new Error('STORE_INSTANCE_CHANGED')
  if (rotated && oldStore) {
    set(retiredStores,new Set(read(retiredStores)).add(oldStore))
    clearRunSelection()
  }
  const storeInstance = overview.storeInstance
  if (!storeInstance) throw new Error('STORE_INSTANCE_UNVERIFIED')
  set(activeStore,storeInstance)
  set(offlineRun,null)
  set(peerTools,null)
  set(revokeToolDraft,null)
  set(lastRunReceipt,{runId:run,storeInstance,sequence:snapshot.sequence,observedAt:Date.now(),
    tasks:overview.taskRows.length,accepted:overview.taskRows.filter(row => row.status === 'ACCEPTED').length})
  const changes = read(worktreeChanges)
  if (changes && (changes.run !== run || changes.storeInstance !== overview.storeInstance || changes.sequence !== snapshot.sequence || changes.generation !== snapshot.generation)) {
    set(worktreeChanges, null)
    set(worktreePage, 0)
  }
  set(timeline, observeTimelineHead(read(timeline), run, snapshot.sequence))
  set(selectedRun, run)
  set(runOverview, overview)
  const draftKey = storeInstance + ":" + run
  const pending = draftFor(read(taskDrafts), draftKey).pending
  if (pending && Object.hasOwn(snapshot.state.taskRequests ?? {}, pending.requestId)) {
    set(taskDrafts, ackDraft(read(taskDrafts), draftKey, pending.requestId))
  }
  // The worker's private submission journal survives renderer and worker restarts.
  // A missing advisory read never clears an unresolved local payload.
  set(taskRecoveryBlocked,false)
  try {
    const recovery = pending
      ? await plugin.request('dreaming.pendingTaskRequest',{run,storeInstance,requestId:pending.requestId})
      : null
    if (pending && recovery?.cancelledRequestId === pending.requestId)
      set(taskDrafts,unlockDraft(read(taskDrafts),draftKey,pending.requestId))
    const saved = pending ? recovery?.pending : await plugin.request('dreaming.pendingTaskRequest',{run,storeInstance})
    if (saved) set(taskDrafts,restorePendingDraft(read(taskDrafts),draftKey,saved,run))
    else if (pending && (snapshot.state.stopped || snapshot.state.completed ||
        Object.keys(snapshot.state.taskRequests ?? {}).length >= 500)) {
      set(taskDrafts,ackDraft(read(taskDrafts),draftKey,pending.requestId))
    }
  } catch (err) {
    if (err instanceof Error && err.message === 'STORE_INSTANCE_CHANGED') set(taskRecoveryBlocked,true)
  }
  set(requests, Object.entries(snapshot.state.taskRequests ?? {}).map(([requestId, row]) => {
    const item = row as {status: string, goal: string}
    return {requestId, status: item.status, goal: item.goal}
  }))
  set(activity, activityRows(fromKernelSnapshot(snapshot), Date.now(), {reducedMotion: true}))
  set(status, rotated ? 'Đã mở dữ liệu vừa khôi phục. Không gửi lại yêu cầu từ bản trước.' :
    snapshot.state.objective + ' · ' + (snapshot.state.stopped ? 'Đã chặn điều phối' : 'Đã lưu mục tiêu'))
}
async function openAndRememberRun(run:string) {
  await selectRun(run)
  const selection=read(runOverview)
  if (!selection?.storeInstance || selection.runId !== run || read(selectedRun) !== run) return
  try {
    const saved = await plugin.request('dreaming.rememberOpenRun',{run,storeInstance:selection.storeInstance})
    if (saved?.run !== run || saved.storeInstance !== selection.storeInstance)
      throw new Error('UNVERIFIED_PREFERENCE')
  } catch (err) {
    if (err instanceof Error && err.message === 'STORE_INSTANCE_CHANGED') {
      retireRunSelection(selection.storeInstance)
      // In the Create flow do not acknowledge an intent from the retired store.
      throw err
    }
    set(runPreferenceNotice,'Đã mở Run nhưng chưa lưu được lựa chọn khi mở lại panel.')
  }
}
async function refresh() {
  // A repository path can be saved without starting Python. The worker
  // validates and binds it separately; never display an existing path here.
  const repository = await settings.get('runboxRepository').catch(() => null)
  set(runboxSetup, repository === '' ? 'first-run' : read(runboxSetup) === 'restart-needed' ? 'restart-needed' : 'hidden')
  let result
  try {
    result = await plugin.request('dreaming.health', {})
  } catch (err) {
    dropLiveRun(read(selectedRun) ?? read(offlineRun)?.runId ?? null,err)
    set(runs,[])
    throw err
  }
  const backend = result.backend === 'protocol-ready' ? 'Bridge đã phản hồi đúng giao thức.'
    : result.backend === 'unconfigured' ? 'Bridge chưa được cấu hình.' : 'Bridge không phản hồi đúng giao thức.'
  set(status, backend + ' Chưa xác minh runtime provider.')
  if (result.backend === 'unconfigured') {
    // Read only whether a choice exists; never put an existing path in the panel.
    const current = await settings.get('runtimePython').catch(() => null)
    set(pythonSetup, current === '' ? 'first-run' : current ? 'restart-needed' : 'hidden')
  } else {
    set(pythonSetup,'hidden')
    set(pythonDraft,'')
  }
  let available: string[]
  try {
    available = await plugin.request('dreaming.runs', {})
    if (!Array.isArray(available) || !available.every(id => typeof id === 'string')) {
      throw new Error('RUN_INDEX_UNVERIFIED')
    }
  } catch (err) {
    set(runs, [])
    clearRunSelection()
    throw err
  }
  set(runs, available)
  const current = read(selectedRun) ?? read(offlineRun)?.runId
  if (current) await refreshRunSelection(current,available,{select:selectRun,clear:clearRunSelection})
  else if (result.backend === 'protocol-ready') {
    const restored = await reopenLastRun(available,{
      readPreference:()=>plugin.request('dreaming.lastOpenRun',{}),
      open:selectRun,
    }).catch(()=>'UNAVAILABLE')
    if (restored === 'REPLACED_STORE' || restored === 'UNAVAILABLE')
      set(runPreferenceNotice,restored === 'REPLACED_STORE' ? 'Kho dữ liệu đã đổi. Chọn lại Run muốn xem.' :
        'Chưa mở được Run xem gần nhất. Chọn Run trong danh sách.')
  }
  try {
    const preference = await plugin.request('dreaming.activityFilter', {})
    if (Object.hasOwn(filters,preference.mode)) set(activityFilter, preference.mode)
  } catch { /* Preferences must not block loading or modify Run state. */ }
  try {
    const preference = await plugin.request('dreaming.reducedMotion', {})
    set(reducedMotion, preference?.enabled !== false)
  } catch { set(reducedMotion,true) }
  set(bots, await plugin.request('dreaming.bots', {}))
  const pending = await plugin.request('dreaming.pendingCreate', {})
  set(pendingCreate, pending)
  if (pending) set(goal, pending.objective)
  await refreshPendingBot()
}
async function refreshPendingBot() {
  const pending = await plugin.request('dreaming.pendingBotCreate', {})
  set(pendingBot, pending)
  if (pending) {
    set(botGoal, pending.objective)
    set(botBudget, String(pending.budget))
  }
}
export function setup() { void act(refresh) }

function renderRunButtons() {
  return read(runs).map(run => <Button key={run} disabled={read(busy)} onPress={() => void act(async () => {
    await openAndRememberRun(run)
  })}>{run}{run === read(selectedRun) ? ' (đang xem)' : ''}</Button>)
}

function renderPeerActivity(row:ReturnType<typeof activityRows>[number], overview:ReturnType<typeof summarizeRun> | null) {
  if (!overview) return null
  const scope = peerActivityScope(row,overview)
  if (!scope) return null
  const current = read(peerActivityRead)
  const last = current?.selection === overview && current.rowId === row.id ? current : null
  const labels:Record<string,string> = {RUNNING:'Runtime báo Peer đang chạy',
    IDLE:'Runtime báo Peer không có lượt đang chạy', UNAVAILABLE:'Chưa xác minh được trạng thái runtime'}
  return <Stack gap="sm">
    {last ? <Text>{`Kiểm tra lúc ${new Date(last.checkedAt).toLocaleString('vi-VN')} (giờ máy): ${labels[last.label]}`}</Text> : null}
    <Button disabled={read(busy)} onPress={() => void act(async () => {
      const active = () => read(runOverview) === overview && read(selectedRun) === scope.run
      if (!active()) return
      set(peerActivityRead,null)
      try {
        const reply = await plugin.request('dreaming.peerActivity',scope)
        if (!active()) return
        const label = peerActivityObservation(reply,scope)
        if (!label) throw new Error('ACTIVITY_UNCONFIRMED')
        set(peerActivityRead,{selection:overview,rowId:row.id,label,checkedAt:Date.now()})
      } catch (err) {
        if (!active()) return
        if (err instanceof Error && err.message === 'STORE_INSTANCE_CHANGED') {
          dropLiveRun(scope.run,err)
          set(status,'Kho dữ liệu đã đổi. Chọn lại Run trước khi kiểm tra Peer.')
          return
        }
        set(peerActivityRead,{selection:overview,rowId:row.id,label:'UNAVAILABLE',checkedAt:Date.now()})
      }
    })}>Kiểm tra Peer đang chạy</Button>
  </Stack>
}

export default function Panel() {
  const overview = read(runOverview)
  const fileView = renderSelectedWorktreeChanges(overview)
  if (fileView) return <Stack gap="md">
    <Heading>Dreaming-SLP</Heading>
    {fileView}
    {read(runPreferenceNotice) ? <Text>{read(runPreferenceNotice)}</Text> : null}
    {renderRunButtons()}
  </Stack>
  const offline = read(offlineRun)
  const mode = read(activityFilter)
  const visibleActivity = filterActivityRows(read(activity),overview,mode)
  return <Stack gap="md">
    <Heading>Dreaming-SLP</Heading>
    <Text>{read(status)}</Text>
    <Switch label="Giảm chuyển động" checked={read(reducedMotion)} disabled={read(busy)}
      onChange={enabled => void act(async () => {
        const reply = await plugin.request('dreaming.setReducedMotion',{enabled})
        if (reply?.enabled !== enabled) throw new Error('PREFERENCE_NOT_CONFIRMED')
        set(reducedMotion,enabled)
      })} />
    {read(busy) ? <Row gap="sm">
      {read(reducedMotion) ? null : <Spinner label="Đang xử lý yêu cầu" labelHidden />}
      <Text>Đang xử lý yêu cầu…</Text>
    </Row> : null}
    {read(pythonSetup) === 'first-run' ? <Stack gap="sm">
      <Text>Chọn tệp Python 3.12+ mà bạn tin cậy. Orca sẽ chạy tệp này sau khi worker khởi động lại.</Text>
      <Input label="Đường dẫn Python cục bộ" value={read(pythonDraft)}
        onChange={value => { if (!read(busy) && value.length <= 4096) set(pythonDraft,value) }} />
      <Button disabled={read(busy) || !validPythonPath(read(pythonDraft))} onPress={() => void act(async () => {
        const path = read(pythonDraft)
        if (!validPythonPath(path) || await settings.get('runtimePython') !== '') return
        await settings.set('runtimePython',path)
        if (await settings.get('runtimePython') !== path) throw new Error('PYTHON_SETTING_UNVERIFIED')
        set(pythonDraft,'')
        set(pythonSetup,'restart-needed')
        set(status,'Đã lưu Python cho profile này. Khởi động lại worker để kiểm tra kết nối.')
      })}>Dùng Python này</Button>
    </Stack> : read(pythonSetup) === 'restart-needed' ?
      <Text>Cấu hình Python đã có. Khởi động lại worker, hoặc kiểm tra Local Python executable trong cài đặt plugin.</Text> : null}
    {read(runboxSetup) === 'first-run' ? <Stack gap="sm">
      <Text>Chọn kho Git cục bộ cho worktree và danh sách file thay đổi. Mỗi Run giữ phần việc riêng.</Text>
      <Input label="Đường dẫn kho Git cho Runbox" value={read(runboxDraft)}
        onChange={value => { if (!read(busy) && value.length <= 4096) set(runboxDraft,value) }} />
      <Button disabled={read(busy) || !runboxRepositoryPath(read(runboxDraft))} onPress={() => void act(async () => {
        const outcome = await saveInitialRunboxRepository(read(runboxDraft), {
          read: () => settings.get('runboxRepository'),
          write: (path: string) => settings.set('runboxRepository',path),
        })
        set(runboxDraft,'')
        if (outcome === 'SAVED') {
          set(runboxSetup,'restart-needed')
          set(status,'Đã lưu đường dẫn kho Git. Khởi động lại worker để kiểm tra kho.')
        } else if (outcome === 'UNCHANGED') {
          set(runboxSetup,'hidden')
          set(status,'Kho Git đã được đặt trong cài đặt plugin. Không ghi đè.')
        } else {
          set(status,'Chưa xác minh được cài đặt kho Git.')
        }
      })}>Dùng kho Git này</Button>
    </Stack> : read(runboxSetup) === 'restart-needed' ?
      <Text>Đã lưu đường dẫn kho Git. Chưa xác minh kho; hãy khởi động lại worker.</Text> : null}
    {offline ? <Stack gap="sm">
      <Text>Không xác minh được trạng thái Run {offline.runId}. Chỉ xem bản ghi trước đó.</Text>
      <Text>{new Date(offline.observedAt).toLocaleString()} · Sự kiện #{offline.sequence} · {offline.accepted}/{offline.tasks} Task đã nghiệm thu</Text>
    </Stack> : null}
    {overview ? <Stack gap="sm">
      <Text>Bộ lọc Peer của Run đang chọn: {filters[mode]}</Text>
      <Row gap="sm">{(Object.keys(filters) as ActivityFilter[]).map(value =>
        <Button key={value} disabled={read(busy) || value === mode} onPress={() => void act(async () => {
          const reply = await plugin.request('dreaming.setActivityFilter',{mode:value})
          if (reply.mode !== value) throw new Error('PREFERENCE_NOT_CONFIRMED')
          set(stopPeerDraft,null)
          set(activityFilter,value)
        })}>{filters[value]}</Button>)}</Row>
      {!visibleActivity.length ? <Text>Không có Peer trong bộ lọc này.</Text> : null}
    </Stack> : null}
    {visibleActivity.map(row => <Stack key={row.storeInstance + ":" + row.runId + ":" + row.id} gap="sm">
      <Text>{row.id}: {row.execution} · {row.connectivity}{row.attention ? ' · ' + row.attention : ''}</Text>
      {renderPeerActivity(row,overview)}
      {peerStopInput(row, overview) && read(stopPeerDraft) === row ? <Stack gap="sm">
        <Text>Dừng riêng Peer {row.peer} của Task {row.taskId} trong Run {row.runId}, lần giao {row.attempt}?</Text>
        <Row gap="sm">
          <Button disabled={read(busy)} onPress={() => void act(async () => {
            if (read(stopPeerDraft) !== row) return
            set(stopPeerDraft,null)
            const target = peerStopInput(row, read(runOverview))
            if (!target || target.run !== read(selectedRun)) {
              set(status, 'Run hoặc phiên đã đổi. Tải lại rồi chọn đúng Peer.')
              return
            }
            let reply
            try { reply = await plugin.request('dreaming.stopPeer', target) }
            catch (err) {
              if (err instanceof Error && err.message === 'STORE_INSTANCE_CHANGED') {
                retireRunSelection(target.storeInstance)
                return
              }
              if (!(err instanceof Error) || err.message !== 'STALE_PEER_TARGET') throw err
              if (await refreshPinnedRun(target.run,target.storeInstance))
                set(status, 'Dữ liệu hoặc lần giao đã đổi. Chưa dừng Peer. Chọn lại nếu vẫn cần dừng.')
              return
            }
            if (!await refreshPinnedRun(target.run,target.storeInstance)) return
            set(status, reply.proof === 'UNSENT_LAUNCH' ? 'Đã chặn Peer trước khi gửi lệnh khởi chạy.' :
              reply.status === 'STOPPED' ? 'Đã xác nhận dừng Peer.' : 'Đã gửi lệnh Stop Peer; chờ provider xác nhận.')
          })}>Xác nhận dừng Peer</Button>
          <Button disabled={read(busy)} onPress={() => set(stopPeerDraft,null)}>Hủy</Button>
        </Row>
      </Stack> : peerStopInput(row, overview) ?
        <Button disabled={read(busy)} onPress={() => {
          if (!read(busy) && peerStopInput(row,read(runOverview))) {
            set(stopRunDraft,null)
            set(stopPeerDraft,row)
          }
        }}>Stop Peer</Button> : null}
    </Stack>)}
    <Input label="Mục tiêu Run" value={read(goal)} onChange={v => { if (!read(pendingCreate) && !read(busy)) set(goal, v) }} />
    {read(pendingCreate)?.recovery === 'SAME_STORE' ? <Text>Có mục tiêu chưa xác nhận. Gửi lại sẽ dùng đúng mã Run.</Text> : null}
    {read(pendingCreate)?.recovery === 'UNKNOWN' ? <Text>Chưa kiểm tra được bản nháp Run. Tải lại trước khi gửi.</Text> : null}
    {read(pendingCreate)?.recovery === 'REPLACED_STORE' ? <>
      <Text>Bản nháp không gắn với kho hiện tại. Có thể đối chiếu Run nếu còn; nếu không, chỉ bỏ bản nháp.</Text>
      <Button disabled={read(busy)} onPress={() => void act(async () => {
        const pending = read(pendingCreate)
        if (!pending || pending.recovery !== 'REPLACED_STORE') return
        const result = await plugin.request('dreaming.reconcileRunCreate',{run:pending.run})
        if (result?.run !== pending.run || !['PRESENT','ABSENT'].includes(result.status)) throw new Error('UNVERIFIED_RUN')
        set(pendingCreate, null)
        set(runs, await plugin.request('dreaming.runs',{}))
        set(status, result.status === 'PRESENT' ? 'Đã đối chiếu Run trong kho hiện tại.' : 'Đã bỏ bản nháp cũ. Không tạo Run.')
      })}>Đối chiếu bản nháp Run</Button>
    </> : null}
    <Row gap="sm">
      <Button disabled={read(busy) || (read(pendingCreate) !== null && read(pendingCreate)?.recovery !== 'SAME_STORE') || !read(goal).trim()} onPress={() => void act(async () => {
        let run: string
        try {
          run = await plugin.request('dreaming.create', {objective: read(goal)})
          set(runs, await plugin.request('dreaming.runs', {}))
          await openAndRememberRun(run)
          if (await plugin.request('dreaming.ackCreate', {run}) !== true) throw new Error('UNVERIFIED_RUN')
        } catch (err) {
          const pending = await plugin.request('dreaming.pendingCreate', {})
          set(pendingCreate, pending)
          if (pending) set(goal, pending.objective)
          throw err
        }
        set(pendingCreate, null)
        set(goal, '')
        set(status, 'Đã lưu mục tiêu Run ' + run + '. Chưa khởi chạy provider.')
      })}>{read(pendingCreate) ? 'Xác nhận lại mục tiêu Run' : 'Tạo mục tiêu'}</Button>
      <Button disabled={read(busy)} onPress={() => void act(refresh)}>Tải lại</Button>
    </Row>
    {read(runPreferenceNotice) ? <Text>{read(runPreferenceNotice)}</Text> : null}
    {renderRunButtons()}
    {renderRunOverview()}
    {renderRunStop()}
    {renderRoleProfiles()}
    {renderTaskRequest()}
    {renderTimeline()}
    <Heading>Kiểm tra runtime cục bộ</Heading>
    <Button disabled={read(busy)} onPress={() => void act(async () => {
      set(orcaHostCheck, null)
      const info = await plugin.request('dreaming.orcaHostReadiness', {})
      if (info?.scope !== 'DECLARATIONS_ONLY' ||
          !['COMPATIBLE_VERSION','UNKNOWN_OR_TOO_OLD'].includes(info.api) ||
          Object.keys(orcaHostMethods).some(id => !Object.hasOwn(orcaMethodLabels,info.methods?.[id])))
        throw new Error('UNVERIFIED_ORCA_HOST')
      set(orcaHostCheck, {api:info.api,methods:info.methods})
    })}>Kiểm tra khả năng của Orca</Button>
    {renderOrcaHostCheck()}
    <Button disabled={read(busy)} onPress={() => void act(async () => {
      set(providerProfiles, [])
      const report = await plugin.request('dreaming.providerDiagnostics', {})
      if (!Array.isArray(report?.profiles)) throw new Error('UNVERIFIED_PROVIDER')
      set(providerProfiles, report.profiles)
    })}>Xem khả năng từng runtime</Button>
    {read(providerProfiles).map(profile => <Stack key={profile.provider} gap="sm">
      <Text>{profile.provider}: {profile.state === 'not_wired_in_panel' ? 'Chưa nối vào bảng này' :
        profile.state === 'unconfigured' ? 'Chưa cấu hình kiểm tra' : 'Đã kiểm tra kết nối cục bộ, chưa chạy model'}</Text>
      {profile.observedVersion ? <Text>Phiên bản do runtime báo: {profile.observedVersion}</Text> : null}
      {profile.executablePin === 'mismatch' || profile.executablePin === 'unverifiable'
        ? <Text>Không xác minh được tệp thực thi đã đặt; không dùng kết quả dò phiên.</Text> : null}
      {profile.versionPin === 'mismatch' || profile.versionPin === 'unverifiable'
        ? <Text>Chưa khớp phiên bản đã đặt, không thử tạo phiên.</Text> : null}
      {profile.observedAt !== null ? <Text>Thời điểm kiểm tra: {new Date(profile.observedAt * 1000).toLocaleString()}</Text> : null}
      <Text>Kết nối: {profile.capabilities.transport.state === 'unknown' ? 'Chưa xác minh' : profile.capabilities.transport.reason}</Text>
      <Text>Phiên tạm: {profile.capabilities.ephemeralStart.state === 'unknown' ? 'Chưa xác minh' : profile.capabilities.ephemeralStart.reason}</Text>
      {profile.isolatedProfile === 'empty_verified' ? <Text>Đã kiểm tra hồ sơ thử trống, không dùng tài khoản thật.</Text> :
        ['home_unconfirmed','account_unconfirmed'].includes(profile.isolatedProfile) ?
          <Text>Không xác minh được hồ sơ thử trống. Không tạo phiên thử.</Text> : null}
      <Text>Tài khoản, lượng sử dụng và agent con: chưa xác minh.</Text>
    </Stack>)}
    <Button disabled={read(busy)} onPress={() => void act(async () => {
      set(codexModelOptions, null)
      const report = await plugin.request('dreaming.codexModelOptions', {})
      if (report?.source !== 'LOCAL_OFFLINE_CATALOG' ||
          !['OBSERVED','NOT_CONFIGURED','UNCONFIRMED'].includes(report.status) || !Array.isArray(report.models))
        throw new Error('UNVERIFIED_PROVIDER')
      set(codexModelOptions, {status:report.status,models:report.models})
    })}>Đọc model và mức suy luận từ Codex</Button>
    {read(codexModelOptions)?.status === 'OBSERVED' ?
      <Text>Danh sách cục bộ, chưa xác minh tài khoản nào chạy được các model này.</Text> :
      read(codexModelOptions) ? <Text>Chưa đọc được danh sách từ bản Codex đã đặt.</Text> : null}
    {read(codexModelOptions)?.models.map(row => <Text key={row.id}>{row.model}: {row.efforts.join(', ')} (mặc định: {row.defaultEffort})</Text>)}
    {renderQuota()}
    <Heading>Bot Factory</Heading>
    <Input label="Mục tiêu Bot" value={read(botGoal)} onChange={v => { if (!read(pendingBot) && !read(busy)) set(botGoal, v) }} />
    <Input label="Giới hạn số Run" value={read(botBudget)} onChange={v => { if (!read(pendingBot) && !read(busy)) set(botBudget, v) }} />
    {read(pendingBot)?.recovery === 'SAME_STORE' ? <Text>Có một Bot chưa xác nhận. Gửi lại sẽ dùng cùng mã Bot.</Text> : null}
    {read(pendingBot)?.recovery === 'UNKNOWN' ? <Text>Chưa đọc được hồ sơ Bot để kiểm tra bản nháp.</Text> : null}
    {read(pendingBot)?.recovery === 'REPLACED_STORE' ? <>
      <Text>Bản nháp không gắn với kho hiện tại. Có thể đối chiếu Bot nếu đã tồn tại; nếu không, chỉ bỏ bản nháp, không tự tạo Bot.</Text>
      <Button disabled={read(busy)} onPress={() => void act(async () => {
        const pending = read(pendingBot)
        if (!pending || pending.recovery !== 'REPLACED_STORE') return
        const result = await plugin.request('dreaming.reconcileBotCreate',{bot:pending.bot})
        if (result?.botId !== pending.bot || !['PRESENT','ABSENT'].includes(result.status)) throw new Error('UNVERIFIED_BOT')
        await refreshPendingBot()
        set(bots, await plugin.request('dreaming.bots',{}))
        set(status, result.status === 'PRESENT' ? 'Đã đối chiếu Bot trong kho hiện tại.' : 'Không có Bot trong kho hiện tại. Đã bỏ bản nháp cũ, chưa tạo Bot.')
      })}>Đối chiếu bản nháp với kho hiện tại</Button>
    </> : null}
    <Button disabled={read(busy) || (read(pendingBot) !== null && read(pendingBot)?.recovery !== 'SAME_STORE') || !read(botGoal).trim() || !/^\d{1,5}$/.test(read(botBudget)) || Number(read(botBudget)) > 10000}
      onPress={() => void act(async () => {
        let bot: string
        try {
          const result = await plugin.request('dreaming.botCreate', {objective: read(botGoal), budget: Number(read(botBudget))})
          bot = result.botId
          set(bots, await plugin.request('dreaming.bots', {}))
          if (await plugin.request('dreaming.ackBotCreate', {bot}) !== true) throw new Error('UNVERIFIED_BOT')
        } catch (err) {
          await refreshPendingBot()
          throw err
        }
        set(pendingBot, null)
        set(botGoal, '')
        set(botBudget, '1')
        set(status, 'Đã lưu Bot ' + bot + '.')
      })}>{read(pendingBot) ? 'Xác nhận lại Bot' : 'Tạo Bot'}</Button>
    {read(bots).map(bot => <Button key={bot} disabled={read(busy)} onPress={() => void act(async () => {
      const previous = read(selectedBot)
      if (previous?.botId !== bot) clearBotSelection()
      else clearMemory()
      set(memoryQuery, '')
      set(memoryDate, '')
      try {
        const view = await plugin.request('dreaming.botHistory', {bot})
        if (view?.botId !== bot || typeof view.storeInstance !== 'string' ||
            !/^[a-f0-9]{32}$/.test(view.storeInstance)) throw new Error('UNVERIFIED_BOT')
        if (previous?.storeInstance !== view.storeInstance) clearBotSelection()
        set(selectedBot, view)
      } catch (error) {
        clearBotSelection()
        throw error
      }
    })}>{bot}</Button>)}
    {renderBot()}
  </Stack>
}

function renderQuota() {
  const rows = read(quota)
  return <Stack gap="sm">
    <Heading>Quota tài khoản</Heading>
    <Text>Chỉ đọc quan sát đã lưu. Không truy vấn provider hay chuyển tài khoản.</Text>
    <Button disabled={read(busy) || read(quotaPolicyPending)} onPress={() => void act(async () => {
      if (read(quotaPolicyPending)) return
      const result = await plugin.request('dreaming.quotaOverview',{})
      if (!Array.isArray(result)) throw new Error('INVALID_QUOTA_VIEW')
      set(quota,result)
      set(quotaPolicyView,null)
    })}>Đọc lại quota đã lưu</Button>
    {rows && !rows.length ? <Text>Chưa có quan sát quota.</Text> : null}
    {rows?.map(row => <Stack key={row.alias} gap="sm">
      <Text>{row.alias} · Cockpit · {row.state === 'available' ? 'Có quan sát' :
        row.state === 'partial' ? 'Thiếu cửa sổ quota, chưa thể chọn tài khoản' :
        row.state === 'stale' ? 'Dữ liệu đã cũ' : row.state === 'account_unverified' ?
          'Chưa xác minh lại tài khoản cho dữ liệu đã lưu' : row.state === 'refresh_required' ?
          'Đã đến mốc cần đọc lại nguồn quota' : 'Chưa rõ độ mới'}</Text>
      {row.observedAt !== null ? <Text>Quan sát lúc {new Date(row.observedAt*1000).toISOString()}
        {row.ageSeconds !== null ? ' · ' + row.ageSeconds + ' giây trước khi đọc' : ''}</Text> : null}
      {row.windows.map(window => <Text key={window.name}>{window.name === 'hourly' ? 'Cửa sổ giờ' : 'Cửa sổ tuần'}:
        {' '}{window.remainingPercent}% còn lại tại lúc quan sát
        {window.resetAt !== null ? ' · mốc reset ' + new Date(window.resetAt*1000).toISOString() : ''}</Text>)}
      {row.lastCheckFailure ? <Text>Lần đọc gần nhất không xác nhận được quota: {row.lastCheckFailure}.
        Các số trên là quan sát đã lưu trước đó.</Text> : null}
      {row.needsRefresh ? <Text>Cần quan sát mới từ nguồn. Không tự đặt lại quota.</Text> : null}
    </Stack>)}
    {renderQuotaPolicy()}
  </Stack>
}

function renderQuotaPolicy() {
  const model = read(quotaModel)
  const result = read(quotaPolicyView)
  return <Stack gap="sm">
    <Heading>Xem trước chính sách tài khoản Codex</Heading>
    <Text>Chỉ dùng danh sách của host và quota đã lưu. Không đăng nhập, đặt chỗ hay chuyển tài khoản.</Text>
    <Input label="Model cần kiểm tra" value={model} onChange={value => {
      if (!read(busy) && !read(quotaPolicyPending)) { set(quotaModel,value); set(quotaPolicyView,null) }
    }} />
    <Button disabled={read(busy) || read(quotaPolicyPending) || !/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$/.test(model)}
      onPress={async () => {
        // This cache-only read must not lock Run selection or Stop.
        if (read(busy) || read(quotaPolicyPending) || read(quotaModel) !== model ||
            !/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$/.test(model)) return
        set(quotaPolicyPending,true)
        set(quotaPolicyView,null)
        let result: QuotaPolicyView = {status:'PREVIEW_REQUEST_UNCONFIRMED'}
        try {
          const reply = await plugin.request('dreaming.quotaPolicyPreview',{model})
          if (reply?.status === 'PREVIEW' ? reply.model === model :
              typeof reply?.status === 'string' && Object.hasOwn(quotaPolicyBlocks,reply.status)) {
            result = reply
          }
        } catch {
          // This action reads cache only. Keep an unconfirmed outcome next to
          // the initiating control instead of letting it look like no action.
        } finally {
          if (read(quotaModel) === model) set(quotaPolicyView,result)
          set(quotaPolicyPending,false)
        }
      }}>Xem tài khoản đủ điều kiện</Button>
    {read(quotaPolicyPending) || result ? <Text>{'Giao diện đã nhận yêu cầu xem trước cho model: ' + model}</Text> : null}
    {read(quotaPolicyPending) ? <Text>Đang đọc quota đã lưu…</Text> : null}
    {result?.status === 'PREVIEW' && result.model === model ? <Stack gap="sm">
      <Text>{'Model: ' + result.model}</Text>
      <Text>{result.selectedAlias ? 'Ưu tiên tại thời điểm kiểm tra: ' + result.selectedAlias :
        'Không có tài khoản đủ điều kiện tại thời điểm kiểm tra.'}</Text>
      {result.evaluatedAt !== undefined ? <Text>Đối chiếu lúc {new Date(result.evaluatedAt*1000).toLocaleString()}.</Text> : null}
      {result.leaseEvaluation === 'NO_LEASE_LEDGER' ? <Text>Chưa có sổ giữ tài khoản để đối chiếu.</Text> : null}
      {result.reasons?.map(row => <Stack key={row.alias} gap="sm">
        <Text>{row.alias}: {quotaPolicyReasons[row.reason] ?? 'Chưa rõ'}</Text>
        {row.observedAt !== null ? <Text>Quan sát gốc: {new Date(row.observedAt*1000).toLocaleString()}.</Text> : null}
        {row.cachedThrough !== null ?
          <Text>Dữ liệu này chỉ còn đủ mới tối đa tới {new Date(row.cachedThrough*1000).toLocaleString()}; không giữ chỗ tài khoản.</Text> : null}
      </Stack>)}
      <Text>Chưa xác minh đăng nhập hoặc chuyển phiên với provider.</Text>
    </Stack> : result ? <Text>{quotaPolicyBlocks[result.status] ?? 'Chưa đọc được chính sách.'}</Text> : null}
  </Stack>
}

function renderLeadLaunch(view: ReturnType<typeof summarizeRun>) {
  if (view.status !== 'OPEN' || !view.storeInstance) return null
  const scope = {run:view.runId,generation:view.generation,sequence:view.sequence,storeInstance:view.storeInstance}
  const active = () => read(runOverview) === view && read(selectedRun) === view.runId
  const offer = read(leadLaunchOffer)
  return <Row gap="sm">
    <Button disabled={read(busy)} onPress={() => void act(async () => {
      if (!active()) return
      set(leadLaunchOffer,null)
      const reply = await plugin.request('dreaming.prepareLeadLaunch',scope)
      if (!active()) return
      if (reply?.status === 'READY' && typeof reply.token === 'string' && /^[a-f0-9-]{36}$/.test(reply.token)) {
        set(leadLaunchOffer,{view,token:reply.token})
        set(status,'Đã xác minh cấu hình Lead. Chưa khởi chạy.')
      } else set(status,leadLaunchLabels[reply?.status] ?? leadLaunchLabels.UNAVAILABLE)
    })}>Kiểm tra khởi chạy Lead</Button>
    {offer?.view === view ? <Button disabled={read(busy)} onPress={() => void act(async () => {
      if (!active() || read(leadLaunchOffer) !== offer) return
      set(leadLaunchOffer,null)
      const reply = await plugin.request('dreaming.launchLead',{...scope,token:offer.token})
      if (active()) set(status,leadLaunchLabels[reply?.status] ?? leadLaunchLabels.UNAVAILABLE)
    })}>Khởi chạy Lead</Button> : null}
  </Row>
}

function renderLeadFocus(view: ReturnType<typeof summarizeRun>) {
  if (view.status !== 'OPEN' || !view.storeInstance) return null
  const scope = {run:view.runId,generation:view.generation,storeInstance:view.storeInstance}
  const active = () => read(runOverview) === view && read(selectedRun) === view.runId
  return <Button disabled={read(busy)} onPress={() => void act(async () => {
    if (!active()) return
    const offer = await plugin.request('dreaming.leadFocusStatus',scope)
    if (!active()) return
    if (offer?.status !== 'BOUND' || !/^[a-f0-9-]{36}$/.test(offer.token)) {
      set(status,leadFocusLabels[offer?.status] ?? leadFocusLabels.UNVERIFIED)
      return
    }
    const reply = await plugin.request('dreaming.focusLead',{...scope,token:offer.token})
    if (active()) set(status,leadFocusLabels[reply?.status] ?? leadFocusLabels.UNVERIFIED)
  })}>Mở cửa sổ Lead</Button>
}

function renderRunStop() {
  const shown = read(runOverview)
  const draft = read(stopRunDraft)
  if (!shown || !runStopInput(shown,shown,read(selectedRun))) return null
  if (!draft) return <Button disabled={read(busy)} onPress={() => {
    if (!read(busy) && runStopInput(shown,read(runOverview),read(selectedRun))) {
      set(stopPeerDraft,null)
      set(stopRunDraft,shown)
    }
  }}>Dừng toàn bộ Run</Button>
  return <Stack gap="sm">
    <Text>Dừng toàn bộ Run {draft.runId}? Run sẽ không nhận thêm điều phối. Đây không phải Stop một Peer.</Text>
    <Row gap="sm">
      <Button disabled={read(busy)} onPress={() => void act(async () => {
        if (read(stopRunDraft) !== draft) return
        set(stopRunDraft,null)
        const input = runStopInput(draft,read(runOverview),read(selectedRun))
        if (!input) {
          set(status,'Run đã đổi. Chưa gửi lệnh dừng.')
          return
        }
        let reply
        try { reply = await plugin.request('dreaming.stop',input) }
        catch (error) {
          if (error instanceof Error && error.message === 'STORE_INSTANCE_CHANGED') {
            retireRunSelection(input.storeInstance)
            return
          }
          if (!(error instanceof Error) || !['STALE_RUN_STOP_TARGET','VERSION_CONFLICT','STALE_GENERATION'].includes(error.message)) throw error
          if (await refreshPinnedRun(input.run,input.storeInstance))
            set(status,'Trạng thái Run đã đổi. Chưa xác nhận dừng; chọn lại nếu vẫn cần.')
          return
        }
        if (!['STOPPED','STOPPING'].includes(reply?.status)) throw new Error('UNVERIFIED_STOP')
        if (!await refreshPinnedRun(input.run,input.storeInstance)) return
        set(status, reply.proof === 'NO_NATIVE_LAUNCH' ? 'Đã chặn Run; không có lệnh khởi chạy cần hủy.' :
          reply.status === 'STOPPED' ? 'Đã xác nhận dừng toàn bộ Run.' : 'Đã ghi yêu cầu dừng Run; chưa có xác nhận provider.')
      })}>Xác nhận dừng toàn bộ Run</Button>
      <Button disabled={read(busy)} onPress={() => set(stopRunDraft,null)}>Hủy</Button>
    </Row>
  </Stack>
}

function renderRunboxPreflight(view: ReturnType<typeof summarizeRun>) {
  const report = read(runboxPreflight)
  const current = report?.run === view.runId && report?.storeInstance === view.storeInstance &&
    report?.generation === view.generation && report?.sequence === view.sequence
  return <Stack gap="sm">
    <Heading>Runbox của Run đang chọn</Heading>
    <Text>Kiểm tra backend theo mức cô lập yêu cầu. Worktree chỉ tách thư mục mã, không phải sandbox.</Text>
    {(Object.keys(runboxTierLabels) as RunboxTier[]).map(tier => <Button key={tier} disabled={read(busy) || !view.storeInstance}
      onPress={() => void act(async () => {
        if (read(runOverview) !== view || read(selectedRun) !== view.runId || !view.storeInstance) return
        set(runboxPreflight,null)
        const next = await plugin.request('dreaming.runboxPreflight',{run:view.runId,storeInstance:view.storeInstance,tier})
        if (read(runOverview) !== view || read(selectedRun) !== view.runId) return
        if (next?.run !== view.runId || next.storeInstance !== view.storeInstance || next.requestedTier !== tier ||
            next.generation !== view.generation || next.sequence !== view.sequence || next.processIsolation !== false ||
            !Object.hasOwn(runboxPreflightText,next.status)) throw new Error('UNVERIFIED_RUNBOX_PREFLIGHT')
        set(runboxPreflight,next)
      })}>Kiểm tra {runboxTierLabels[tier]}</Button>)}
    {current && report ? <Text>{runboxTierLabels[report.requestedTier]}: {runboxPreflightText[report.status]} Chưa cấp phát hay chạy thử workload.</Text> : null}
  </Stack>
}

function renderSupervisorHistory(view: ReturnType<typeof summarizeRun>) {
  const active = () => read(runOverview) === view && read(selectedRun) === view.runId
  const state = read(supervisorHistory)
  const report = state?.selection === view ? state.report : null
  return <Stack gap="sm">
    <Button disabled={read(busy) || !view.storeInstance} onPress={() => void act(async () => {
      if (!active() || !view.storeInstance) return
      set(supervisorHistory,null)
      const scope = {run:view.runId,storeInstance:view.storeInstance,sequence:view.sequence,generation:view.generation}
      const next = await plugin.request('dreaming.supervisorHistory',scope) as SupervisorHistory
      if (!active()) return
      if (!next || next.run !== scope.run || next.storeInstance !== scope.storeInstance ||
          next.sequence !== scope.sequence || next.generation !== scope.generation || next.currentSupervisor !== view.supervisor ||
          !Array.isArray(next.events)) throw new Error('UNVERIFIED_SUPERVISOR_HISTORY')
      set(supervisorHistory,{selection:view,report:next})
    })}>Xem lịch sử bàn giao Supervisor</Button>
    {report ? <Stack gap="sm">
      {!report.events.length ? <Text>Chưa có lần bàn giao nào được ghi nhận.</Text> : null}
      {report.events.map(event => <Stack key={String(event.sequence)} gap="sm">
        <Text>{`#${event.sequence} · ${event.previous} → ${event.supervisor}`}</Text>
        <Text>{event.changedBy} · {new Date(event.recordedAt * 1000).toISOString().slice(0,16).replace('T',' ')} UTC</Text>
        <Text>{event.reason}</Text>
      </Stack>)}
      {report.more ? <Text>Chỉ hiển thị 10 lần bàn giao gần nhất.</Text> : null}
      <Text>Chỉ đọc lịch sử đã lưu; không chuyển Supervisor hay mở agent.</Text>
    </Stack> : null}
  </Stack>
}

function renderRunOverview() {
  const view = read(runOverview)
  if (!view || view.runId !== read(selectedRun)) return null
  return <Stack gap="sm">
    <Heading>Đội ngũ Run</Heading>
    <Text>Lead: {view.lead} · Supervisor: {view.supervisor}</Text>
    <Text>Phân vai đã ghi nhận. Chưa xác minh phiên provider.</Text>
    {renderSupervisorHistory(view)}
    {renderLeadLaunch(view)}
    {renderLeadFocus(view)}
    {renderRunboxPreflight(view)}
    <Heading>Đồ thị Task</Heading>
    <Text>{`Trạng thái Run: ${view.status} · Sự kiện #${view.sequence}`}</Text>
    {renderGoalStatus(view.runId)}
    {renderBrowserControl(view)}
    {!view.taskRows.length ? <Text>Chưa có Task được Lead duyệt.</Text> : null}
    {view.taskRows.map(row => <Stack key={row.taskId} gap="sm">
      <Text>Tầng phụ thuộc {row.dependencyLevel} · {row.taskId} · {row.status} · Review: {row.review}</Text>
      {row.requiredSkills === null ? <Text>Chưa xác nhận danh sách skill bắt buộc.</Text>
        : row.requiredSkills.length ? <Text>Skill bắt buộc: {row.requiredSkills.join(', ')}. Chưa xác nhận runtime đã nạp.</Text>
        : null}
      {row.requiredSkills?.length && view.storeInstance ? <Button disabled={read(busy)}
        onPress={() => void act(async () => {
          const active = () => read(selectedRun) === view.runId && read(runOverview) === view
          const storeInstance = view.storeInstance
          if (!active() || !storeInstance) return
          set(taskSkillPins,null)
          try {
            const report = await plugin.request('dreaming.taskSkillPins',{run:view.runId,taskId:row.taskId,
              attempt:row.attempt,generation:view.generation,sequence:view.sequence,storeInstance:view.storeInstance})
            if (!active()) return
            if (report?.taskId !== row.taskId || report?.run !== view.runId ||
                report?.storeInstance !== view.storeInstance || report?.attempt !== row.attempt ||
                report?.generation !== view.generation || report?.sequence !== view.sequence ||
                !Array.isArray(report.skills)) throw new Error('UNVERIFIED_SKILL_PINS')
            set(taskSkillPins,report)
          } catch (error) {
            if (!active()) return
            rejectSkillPinRead(error,active,storeInstance)
          }
        })}>Xem phiên bản skill của Task</Button> : null}
      {renderTaskSkillPins(view,row.taskId,row.attempt)}
      {row.peer && view.storeInstance ? <Button disabled={read(busy)} onPress={() => void act(async () => {
        if (read(selectedRun) !== view.runId || read(runOverview) !== view || !view.storeInstance) return
        const instance = view.storeInstance
        const revision = read(peerToolsRevision) + 1
        set(peerToolsRevision,revision)
        set(peerTools,null)
        set(revokeToolDraft,null)
        const active = () => read(peerToolsRevision) === revision && read(runOverview) === view
        const report = await loadPeerTools({
          active,
          observe: () => plugin.request('dreaming.mcpPeerTools',{run:view.runId,taskId:row.taskId,storeInstance:instance}),
          confirm: async () => {
            const snapshot = await plugin.request('dreaming.snapshot',{run:view.runId,storeInstance:instance})
            const confirmed = summarizeRun(snapshot,view.runId,read(lastRunReceipt))
            const assigned = confirmed.taskRows.find(task => task.taskId === row.taskId)
            if (!assigned || row.peer !== assigned.peer || row.attempt !== assigned.attempt ||
                confirmed.sequence !== view.sequence || confirmed.generation !== view.generation ||
                confirmed.storeInstance !== view.storeInstance) return null
            return {run:confirmed.runId,taskId:assigned.taskId,peer:assigned.peer,attempt:assigned.attempt,
              generation:confirmed.generation,sequence:confirmed.sequence,storeInstance:confirmed.storeInstance}
          },
        }).catch(error => rejectRunRead(error,active,instance))
        if (report && active()) set(peerTools,report)
      })}>Xem quyền MCP đã lưu</Button> : null}
      {renderPeerTools(view.runId,row.taskId)}
      <Button disabled={read(busy)} onPress={() => void act(() => readTaskFileChanges(view,row))}>Xem file thay đổi</Button>
      {view.storeInstance && row.attempt > 0 ? renderRetention({run:view.runId,taskId:row.taskId,sequence:view.sequence,
        generation:view.generation,attempt:row.attempt,storeInstance:view.storeInstance}, view) : null}
      {row.attempt > 0 ? renderAttemptTimeline(view.runId,row.taskId,row.attempt) : null}
      {row.dependencies.length ? <Text>Phụ thuộc: {row.dependencies.join(', ')}</Text> : null}
      {row.waitingOn.length ? <Text>Chưa được nghiệm thu: {row.waitingOn.join(', ')}</Text> : null}
    </Stack>)}
  </Stack>
}

function renderPeerTools(run: string, taskId: string) {
  const report = read(peerTools)
  if (!report || report.run !== run || report.taskId !== taskId) return null
  const confirmation = read(revokeToolDraft)
  const selection = read(runOverview)
  const task = selection?.taskRows.find(row => row.taskId === taskId)
  const canRevoke = selection?.status === 'OPEN' && selection.storeInstance === report.storeInstance && task &&
    ['ASSIGNED','IN_PROGRESS','REVIEWING','REVISION_REQUIRED'].includes(task.status)
  return <Stack gap="sm">
    <Text>{`Quyền MCP đã lưu cho ${report.peer} lúc đọc. Chưa xác minh runtime.`}</Text>
    {!report.tools.length ? <Text>Chưa có bản ghi cấp quyền.</Text> : null}
    {report.tools.map(tool => <Row key={tool.server + '/' + tool.name} gap="sm">
      <Text>{`${tool.server}/${tool.name}: ${toolStates[tool.status] ?? 'Chưa rõ'} · phiên bản quyền ${tool.revision}`}</Text>
      {canRevoke && tool.status !== 'REVOKED' ? <Button disabled={read(busy)} onPress={() => {
        if (!read(busy) && read(peerTools) === report)
          set(revokeToolDraft,{view:report,server:tool.server,name:tool.name,revision:tool.revision})
      }}>{`Thu hồi quyền ${tool.server}/${tool.name}`}</Button> : null}
    </Row>)}
    {canRevoke && confirmation?.view === report ? <Stack gap="sm">
      <Text>{`Thu hồi ${confirmation.server}/${confirmation.name} cho ${report.peer} trong cả Run này, không chỉ Task đang xem.`}</Text>
      <Row gap="sm">
        <Button disabled={read(busy)} onPress={() => void act(async () => {
          if (read(revokeToolDraft) !== confirmation || read(peerTools) !== report ||
              read(selectedRun) !== report.run || read(runOverview) !== selection) return
          set(revokeToolDraft,null)
          set(peerTools,null)
          const {run, taskId, peer, attempt, generation, sequence, storeInstance} = report
          const {server,name,revision} = confirmation
          const reply = await plugin.request('dreaming.mcpRevokePeerTool',
            {run,taskId,peer,attempt,generation,sequence,server,name,revision,storeInstance})
          if (reply.run !== run || reply.taskId !== taskId || reply.peer !== peer || reply.server !== server ||
              reply.name !== name || reply.revision !== revision+1 || reply.status !== 'REVOKED' ||
              !Number.isSafeInteger(reply.queuedDenied) || reply.queuedDenied < 0)
            throw new Error('MCP_REVOKE_UNVERIFIED')
          set(status,'Đã thu hồi quyền MCP và chặn ' + reply.queuedDenied +
            ' yêu cầu còn trong hàng đợi. Không xác nhận dừng yêu cầu đã gửi.')
        })}>Xác nhận thu hồi</Button>
        <Button disabled={read(busy)} onPress={() => set(revokeToolDraft,null)}>Hủy</Button>
      </Row>
    </Stack> : null}
    {report.more ? <Text>Chỉ hiện 50 bản ghi đầu.</Text> : null}
  </Stack>
}

async function readTaskFileChanges(view: ReturnType<typeof summarizeRun>,
                                  row: ReturnType<typeof summarizeRun>['taskRows'][number]) {
  const selected = read(runOverview)
  if (selected?.runId !== view.runId || selected.sequence !== view.sequence ||
      selected.generation !== view.generation || !view.storeInstance ||
      selected.storeInstance !== view.storeInstance || read(selectedRun) !== view.runId) return
  const revision = read(worktreeViewRevision) + 1
  set(worktreePage,0)
  set(worktreeViewRevision,revision)
  const active = () => read(worktreeViewRevision) === revision && read(selectedRun) === view.runId
  try {
    const result = await loadFileChanges({
      active,
      observe: () => plugin.request('dreaming.worktreeChanges',{run:view.runId,taskId:row.taskId,
        sequence:view.sequence,generation:view.generation,attempt:row.attempt,storeInstance:view.storeInstance}),
      confirm: async () => {
        const snapshot = await plugin.request('dreaming.snapshot',{run:view.runId})
        const confirmed = summarizeRun(snapshot,view.runId,read(lastRunReceipt))
        const task = confirmed.taskRows.find(t => t.taskId === row.taskId)
        if (!task || confirmed.sequence !== view.sequence || confirmed.generation !== view.generation ||
            task.attempt !== row.attempt || confirmed.storeInstance !== view.storeInstance) return null
        return {run:confirmed.runId,taskId:task.taskId,sequence:confirmed.sequence,
          storeInstance:confirmed.storeInstance,
          generation:confirmed.generation,attempt:task.attempt}
      },
    })
    if (active()) set(worktreeChanges,result)
  } catch (error) {
    if (!active()) return
    if (error instanceof Error && error.message === 'STORE_INSTANCE_CHANGED') {
      retireRunSelection(view.storeInstance)
      return
    }
    set(worktreeChanges,null)
    set(status,error instanceof Error && error.message === 'STALE_WORKTREE_READ'
      ? 'Dữ liệu của Run đã đổi. Tải lại trước khi đọc file.'
      : error instanceof Error && error.message === 'WORKTREE_INDEX_STATE_UNVERIFIED'
      ? 'Git có thể đang ẩn chỉnh sửa trong worktree này. Chưa thể xác minh danh sách file.'
      : error instanceof Error && error.message === 'CHANGE_LIST_LIMIT'
      ? 'Danh sách thay đổi vượt giới hạn. Không hiển thị danh sách thiếu.'
      : 'Chưa đọc được worktree của Task. Kiểm tra cấu hình host rồi thử lại.')
  }
}

function renderSelectedWorktreeChanges(view: ReturnType<typeof summarizeRun> | null) {
  const current = read(worktreeChanges)
  if (!current || !view?.storeInstance || read(selectedRun) !== view.runId) return null
  const row = view.taskRows.find(task => task.taskId === current.taskId)
  if (!row) return null
  const scope = {run: view.runId, taskId: row.taskId, sequence: view.sequence,
    generation: view.generation, attempt: row.attempt, storeInstance: view.storeInstance}
  const revision = read(worktreeViewRevision)
  const page = fileChangesPage(current, scope, read(worktreePage))
  if (!page) return null
  function navigate(next: number) {
    // A click queued from a prior Task or refresh cannot page the new result.
    if (read(worktreeViewRevision) === revision && fileChangesPage(read(worktreeChanges), scope, next)) {
      set(worktreePage, next)
    }
  }
  return <Stack gap="sm">
    <Heading>File Changes</Heading>
    <Text>{`Run ${scope.run} · Task ${scope.taskId} · Lần giao ${scope.attempt}`}</Text>
    <Text>{`Đã commit: ${current.committed.length} · Chưa commit: ${current.pending.length}`}</Text>
    <Text>{read(busy) ? 'Đang xử lý. Danh sách bên dưới là lần đọc gần nhất.' :
      'Danh sách tại lần đọc Git. Bấm xem lại để cập nhật.'}</Text>
    {page.committed.map(row => <Text key={'commit:'+row.path}>{`${row.status} · ${row.path}`}</Text>)}
    {page.pending.map(row => <Text key={'pending:'+row.path}>{
      `${row.index.trim() || '–'} / ${row.workingTree.trim() || '–'} · ${row.path}`}</Text>)}
    {page.pages > 1 ? <Row gap="sm">
      <Button disabled={read(busy) || page.page === 0} onPress={() => navigate(page.page - 1)}>Trang trước</Button>
      <Text>Trang {page.page + 1}/{page.pages}</Text>
      <Button disabled={read(busy) || page.page + 1 === page.pages} onPress={() => navigate(page.page + 1)}>Trang sau</Button>
    </Row> : null}
    <Row gap="sm">
      <Button disabled={read(busy)} onPress={() => void act(() => readTaskFileChanges(view,row))}>Xem file thay đổi</Button>
      <Button disabled={read(busy)} onPress={() => {
        if (read(worktreeViewRevision) !== revision) return
        set(worktreeViewRevision,revision + 1)
        set(worktreeChanges,null)
        set(worktreePage,0)
      }}>Về tổng quan Run</Button>
    </Row>
  </Stack>
}

function renderRetention(scope: RetentionScope, selection: ReturnType<typeof summarizeRun>) {
  const current = read(worktreeRetention)
  return <Stack gap="sm">
    <Button disabled={read(busy)} onPress={() => void act(async () => {
      const active = () => read(runOverview) === selection && read(selectedRun) === scope.run
      if (!active()) return
      set(worktreeRetention,null)
      const {run, taskId} = scope
      const observation = await loadWorktreeRetention({
        active,
        observe: () => plugin.request('dreaming.worktreeRetention',scope),
        confirm: async () => {
          const latest = summarizeRun(await plugin.request('dreaming.snapshot',{run,storeInstance:scope.storeInstance}),run,read(lastRunReceipt))
          const task = latest.taskRows.find(row => row.taskId === taskId)
          return task && latest.sequence === scope.sequence && latest.generation === scope.generation &&
            task.attempt === scope.attempt && latest.storeInstance === scope.storeInstance ? scope : null
        },
      }).catch(error => rejectRunRead(error,active,scope.storeInstance))
      if (observation && active()) set(worktreeRetention,observation)
    })}>Kiểm tra lý do giữ worktree</Button>
    {current && matchesWorktreeRetention(current,scope) ? <Stack gap="sm">
      <Text>{retentionLabels[current.reason]}</Text>
      <Text>Chỉ đọc lần này. Chưa xác nhận xuất artifact hoặc dừng tiến trình.</Text>
    </Stack> : null}
  </Stack>
}

function renderAttemptTimeline(run:string, taskId:string, latest:number) {
  const loaded = read(attemptTimeline)
  const overview = read(runOverview)
  const current = loaded?.run === run && loaded.taskId === taskId &&
    loaded.storeInstance === overview?.storeInstance && loaded.generation === overview?.generation &&
    loaded.through === overview?.sequence ? loaded : null
  const load = (attempt:number) => void act(async () => {
    const selected = read(runOverview)
    if (selected?.runId !== run || !selected.storeInstance || read(selectedRun) !== run || attempt > latest ||
        selected.taskRows.find(task => task.taskId === taskId)?.attempt !== latest) return
    const instance = selected.storeInstance
    const revision = read(attemptViewRevision) + 1
    set(attemptViewRevision,revision)
    set(attemptTimeline,null)
    const active = () => read(attemptViewRevision) === revision && read(runOverview) === selected && read(selectedRun) === run
    const result = await loadAttemptTimeline({
      active,
      observe: () => plugin.request('dreaming.attemptTimeline',{run,taskId,attempt,storeInstance:instance}),
      confirm: async () => {
        const snapshot = await plugin.request('dreaming.snapshot',{run,storeInstance:instance})
        const confirmed = summarizeRun(snapshot,run,read(lastRunReceipt))
        if (confirmed.sequence !== selected.sequence || confirmed.generation !== selected.generation ||
            confirmed.storeInstance !== selected.storeInstance ||
            confirmed.taskRows.find(task => task.taskId === taskId)?.attempt !== latest) return null
        return {run,taskId,attempt,sequence:confirmed.sequence,generation:confirmed.generation,storeInstance:confirmed.storeInstance}
      },
    }).catch(error => rejectRunRead(error,active,instance))
    if (result && active()) set(attemptTimeline,result)
  })
  return <Stack gap="sm">
    <Button disabled={read(busy)} onPress={() => load(latest)}>Xem lịch sử lần làm {latest}</Button>
    {current ? <Stack gap="sm">
      <Text>Lần làm {current.attempt} · nguồn: nhật ký SLP</Text>
      {candidateEvidenceLabels[current.candidateEvidence] ? <Text>{candidateEvidenceLabels[current.candidateEvidence]}</Text> : null}
      {current.candidateGitCommit ? <Text>Commit Git đã đối chiếu: {current.candidateGitCommit}</Text> : null}
      {current.candidateDigest ? <Text>Mã nội dung đối chiếu (SHA-256): {current.candidateDigest}</Text> : null}
      {current.attempt === latest && current.currentSkillBlock
        ? <Text>Lần kiểm tra skill gần nhất chưa cho chạy: {skillBlockLabels[current.currentSkillBlock]} Tải lại sau khi sửa.</Text>
        : null}
      {current.attempt === latest && current.currentUncertainOperations?.length
        ? <Text>Lần đọc gần nhất chưa xác minh được: {current.currentUncertainOperations.map(
          operation => attemptOperationLabels[operation]).join(', ')}. Hệ thống không tự gửi lại.</Text> : null}
      {current.events.map(row => <Stack key={row.sequence} gap="sm">
        <Text>#{row.sequence} · {attemptLabels[row.event] ?? row.event}
          {row.passed === true && current.candidateEvidence !== 'CONFLICT' ? ': Review ghi đạt' : row.passed === false ? ': Review ghi chưa đạt' : ''}</Text>
        {row.event === 'ConfirmNativeBinding' && row.configuredProfile?.evidence === 'NATIVE_CONFIGURATION_READBACK'
          ? <Text>Cấu hình adapter xác nhận: {row.configuredProfile.model} / {row.configuredProfile.effort}. Chưa xác nhận model thực chạy.</Text> : null}
        {row.event === 'ConfirmNativeBinding' && row.loadedSkills?.length
          ? <Text>Skill adapter báo đã nạp lúc đó: {row.loadedSkills.map(
            (skill:{id:string,digest:string}) => skill.id + ' · SHA-256 ' + skill.digest).join(', ')}</Text>
          : null}
      </Stack>)}
      {current.legacyUnattributed ? <Text>Bản ghi cũ chưa xác định được lần làm: {current.legacyUnattributed}</Text> : null}
      {current.migrationOutcomes && Object.values(current.migrationOutcomes).some(n => n>0) ? <Stack gap="sm">
        <Text>Chuyển tài khoản tại lần đọc gần nhất: cùng phiên {current.migrationOutcomes.native},
          {' '}nối tiếp logic {current.migrationOutcomes.logical}, chưa xác nhận {current.migrationOutcomes.pendingUnconfirmed}.</Text>
        <Text>Đã chặn {current.migrationOutcomes.fenced}, đối soát không đổi {current.migrationOutcomes.reconciledUnchanged},
          {' '}chưa phân loại {current.migrationOutcomes.unknown + current.migrationOutcomes.legacyUnattributed}.</Text>
      </Stack> : null}
      {current.attempt > 1 ? <Button disabled={read(busy)} onPress={() => load(current.attempt-1)}>Xem lần trước</Button> : null}
    </Stack> : null}
  </Stack>
}

function renderBrowserControl(view: ReturnType<typeof summarizeRun>) {
  const scope = goalStatusScope(view, view.runId)
  if (!scope) return null
  const result = read(browserControl)
  const same = (item:BrowserControlView) => item.run === scope.run && item.storeInstance === scope.storeInstance &&
    item.sequence === scope.sequence && item.generation === scope.generation
  return <Stack gap="sm">
    <Heading>Quyền điều khiển trình duyệt đã ghi</Heading>
    <Button disabled={read(busy)} onPress={() => void act(async () => {
      if (read(runOverview) !== view) return
      set(browserControl,null)
      const active = () => read(runOverview) === view
      const reply = await plugin.request('dreaming.browserControlOverview',scope)
        .catch(error => rejectRunRead(error,active,scope.storeInstance))
      if (active() && reply && same(reply)) set(browserControl,reply)
    })}>Đọc trạng thái trình duyệt của Run</Button>
    {result && same(result) ? <Stack gap="sm">
      <Text>{result.state === 'NOT_CONFIGURED' ? 'Chưa có kho trạng thái trình duyệt.' :
        `Agent giữ quyền: ${result.assignedActor} tab. Chủ hồ sơ giữ quyền: ${result.ownerTakeover} tab.`}</Text>
      {([[result.pluginRegistry?.active, 'Bản đang bật'], [result.pluginRegistry?.candidate, 'Bản chờ bật']] as const)
        .map(([entry,label]) => entry ? <Text key={label}>{entry.registry === 'DEPENDENCIES_READY' ?
          `${label}: Đủ thành phần phụ thuộc trong sổ đăng ký.` :
          `${label}: Thành phần chưa sẵn sàng: ${entry.blockedDependencies.join(', ')}.`}</Text> : null)}
      <Text>Chưa xác minh trình duyệt đang chạy.</Text>
    </Stack> : null}
  </Stack>
}

function renderGoalStatus(run: string) {
  const scope = goalStatusScope(read(runOverview),run)
  const latest = read(goalStatus)
  const current = matchesGoalStatus(latest,scope) ? latest : null
  return <Stack gap="sm">
    <Heading>Nghiệm thu mục tiêu</Heading>
    <Button disabled={!scope || read(busy)} onPress={() => void act(async () => {
      if (!scope || !matchesGoalStatus(scope,goalStatusScope(read(runOverview),read(selectedRun) ?? ""))) return
      const revision = read(goalViewRevision) + 1
      set(goalViewRevision,revision)
      set(goalStatus,null)
      const active = () => read(goalViewRevision) === revision &&
        matchesGoalStatus(scope,goalStatusScope(read(runOverview),read(selectedRun) ?? ""))
      const result = await loadGoalStatus({
        active,
        observe: () => plugin.request('dreaming.goalStatus',scope),
        confirm: async () => {
          const snapshot = await plugin.request('dreaming.snapshot',{run,storeInstance:scope.storeInstance})
          return {run,storeInstance:snapshot.storeInstance,generation:snapshot.generation,sequence:snapshot.sequence}
        },
      }).catch(error => rejectRunRead(error,active,scope.storeInstance))
      if (!result || !active()) return
      if (result.run !== run || !Object.hasOwn(goalLabels,result.status) || !Array.isArray(result.gates) ||
          !Number.isSafeInteger(result.uncertainEffectCount) || result.uncertainEffectCount < 0 ||
          [result.mcpWrites,result.browserWrites].some(writes => writes !== undefined && (!writes ||
            !Number.isSafeInteger(writes.inFlight) || writes.inFlight < 0 ||
            !Number.isSafeInteger(writes.unresolved) || writes.unresolved < 0)) ||
          !Array.isArray(result.reconciliation) || result.reconciliation.length !== Math.min(result.uncertainEffectCount,20) ||
          result.reconciliation.some((row: ReconciliationItem) => !row || (row.operation === 'stop'
            ? row.taskId !== null || row.attempt !== null
            : !Object.hasOwn(attemptOperationLabels,row.operation) || typeof row.taskId !== 'string' ||
              !/^[A-Za-z0-9_-]{1,80}$/.test(row.taskId) || !Number.isSafeInteger(row.attempt) || (row.attempt ?? 0) < 1))) {
        throw new Error('UNVERIFIED_GOAL_STATUS')
      }
      set(goalStatus,result)
    })}>Đọc trạng thái nghiệm thu</Button>
    {current ? <Stack gap="sm">
      <Text>{goalLabels[current.status]} · Sự kiện #{current.sequence}</Text>
      <Text>Task đã nghiệm thu: {current.acceptedTaskCount}/{current.taskCount} · Yêu cầu chờ Lead: {current.pendingLeadRequests}</Text>
      {current.uncertainEffectCount > 0
        ? <Text>Thao tác chưa xác minh: {current.uncertainEffectCount}. Hệ thống không tự gửi lại.</Text> : null}
      {current.mcpWrites && current.mcpWrites.inFlight > 0
        ? <Text>Lượt ghi MCP đang chờ phản hồi: {current.mcpWrites.inFlight}.</Text> : null}
      {current.mcpWrites && current.mcpWrites.unresolved > 0
        ? <Text>Lượt ghi MCP cần đối soát: {current.mcpWrites.unresolved}. Hệ thống không tự gửi lại.</Text> : null}
      {current.browserWrites && current.browserWrites.inFlight > 0
        ? <Text>Form trình duyệt đang chờ phản hồi: {current.browserWrites.inFlight}.</Text> : null}
      {current.browserWrites && current.browserWrites.unresolved > 0
        ? <Text>Form trình duyệt cần đối soát: {current.browserWrites.unresolved}. Hệ thống không tự gửi lại.</Text> : null}
      {current.reconciliation.map(row => <Text key={`${row.taskId ?? ''}:${row.operation}`}>
        {row.operation === 'stop' ? 'Dừng Run' : `Task ${row.taskId}, lần ${row.attempt}: ${attemptOperationLabels[row.operation]}`}
      </Text>)}
      {current.uncertainEffectCount > current.reconciliation.length
        ? <Text>Còn {current.uncertainEffectCount - current.reconciliation.length} thao tác chưa hiển thị.</Text> : null}
      {current.gates.map(gate => <Text key={gate.id}>{gate.id}: {gate.status === 'PASS' ?
        'Đạt' : gate.status === 'FAIL' ? 'Chưa đạt' : 'Chưa xác minh'}</Text>)}
    </Stack> : null}
  </Stack>
}

const wakeOriginLabels: Record<string,string> = {schedule:'Theo lịch', webhook:'Tín hiệu webhook',
  local_event:'Sự kiện nội bộ', handoff:'Bot khác bàn giao', local:'Kích hoạt cục bộ', unknown:'Chưa rõ nguồn kích hoạt'}

const botRunLabels: Record<string,string> = {OPEN:'Run đang mở', STOPPING:'Chờ xác nhận dừng',
  STOPPED:'Đã dừng', COMPLETED:'Đã hoàn thành', UNVERIFIED:'Chưa rõ trạng thái'}

const suppressionLabels: Record<string,string> = {
  BOT_PAUSED:'Bot đang tạm dừng', BUDGET_EXHAUSTED:'Hết lượt Run',
  BOT_POLICY_CHANGED:'Cấu hình Bot đã đổi', BOT_POLICY_UNKNOWN:'Chưa xác minh cấu hình Bot',
  RETRY_EXHAUSTED:'Đã hết số lần thử lại', RECOVERY_FENCED:'Đã chặn khi khôi phục',
  SCHEDULE_CHANGED:'Đã chặn vì lịch đổi trạng thái',
  UNVERIFIED:'Chưa xác minh lý do',
}

function renderBot() {
  const bot = read(selectedBot)
  if (!bot) return null
  const draft = read(budgetDraft)
  const edit = draft?.bot === bot.botId && draft.epoch === bot.epoch && draft.storeInstance === bot.storeInstance ? draft : null
  const scope = {bot:bot.botId,epoch:bot.epoch,storeInstance:bot.storeInstance}
  const clearReplacedSelection = () => {
    if (read(selectedBot) !== bot) return
    clearBotSelection()
    set(status,'Kho Bot đã thay đổi. Hãy chọn lại Bot trước khi thao tác.')
  }
  const nextBudget = edit && /^(?:0|[1-9]\d{0,3}|10000)$/.test(edit.raw) ? Number(edit.raw) : null
  return <Stack gap="sm">
    <Text>{bot.botId}: {bot.enabled ? 'Được bật' : 'Đã pause'}</Text>
    <Text>Ngân sách Run: đã dùng {bot.consumed}/{bot.budget} · Còn {bot.remaining}</Text>
    <Input label="Giới hạn Run mới (0–10000)" value={edit?.raw ?? String(bot.budget)} onChange={raw => {
      if (!read(busy)) set(budgetDraft, {...scope,raw})
    }} />
    {nextBudget !== null && nextBudget < bot.consumed
      ? <Text>Giới hạn mới không hoàn lượt đã dùng. Bot sẽ không mở Run mới.</Text> : null}
    <Button disabled={read(busy) || nextBudget === null || nextBudget === bot.budget}
      onPress={() => void act(async () => {
        if (nextBudget === null || !bot.storeInstance || read(selectedBot) !== bot) return
        try {
          const receipt = await plugin.request('dreaming.botSetBudget',{...scope,budget:nextBudget})
          if (receipt.botId !== bot.botId || receipt.storeInstance !== bot.storeInstance || receipt.budget !== nextBudget || receipt.epoch !== bot.epoch+1)
            throw new Error('UNVERIFIED_BOT')
          const view = await plugin.request('dreaming.botHistory',{bot:bot.botId})
          if (read(selectedBot) !== bot) return
          if (view.storeInstance !== bot.storeInstance) return clearReplacedSelection()
          if (view.botId !== bot.botId || view.epoch !== receipt.epoch || view.budget !== nextBudget)
            throw new Error('UNVERIFIED_BOT')
          set(selectedBot,view)
          set(budgetDraft,null)
          set(status,'Đã lưu giới hạn Run. Không dừng các Run đã mở.')
        } catch (err) {
          if (err instanceof Error && err.message === 'STORE_INSTANCE_CHANGED') return clearReplacedSelection()
          if (!(err instanceof Error) || !err.message.includes('STALE_GENERATION')) throw err
          const current = await plugin.request('dreaming.botHistory',{bot:bot.botId})
          if (read(selectedBot) !== bot) return
          if (current.storeInstance !== bot.storeInstance) return clearReplacedSelection()
          if (current.botId !== bot.botId) throw new Error('UNVERIFIED_BOT')
          set(selectedBot,current)
          set(budgetDraft,null)
          set(status,'Giới hạn hoặc trạng thái Bot đã thay đổi. Hãy xem lại trước khi lưu.')
        }
      })}>Lưu giới hạn Run{nextBudget === null ? '' : ': ' + nextBudget}</Button>
    <Text>Đang xem {bot.runs.length} trong {bot.runCount} Run lưu được.</Text>
    <Text>Đang mở: {bot.openRunCount} · Chờ dừng: {bot.stoppingRunCount}
      {bot.unverifiedRunCount ? ' · Chưa rõ: ' + bot.unverifiedRunCount : ''}</Text>
    {bot.runs.map(r => <Row key={r.run} gap="sm">
      <Text>{r.run} · {wakeOriginLabels[r.wakeOrigin ?? 'unknown'] ?? wakeOriginLabels.unknown}
        {' · '}{botRunLabels[r.phase] ?? botRunLabels.UNVERIFIED}</Text>
      <Button disabled={read(busy)} onPress={() => void act(() => inspectBotRun(bot,r.run))}>Xem tóm tắt Run</Button>
    </Row>)}
    {renderBotRunSummary(bot)}
    {bot.nextBefore ? <Button disabled={read(busy) || !bot.storeInstance} onPress={() => void act(async () => {
      if (read(selectedBot) !== bot || !bot.storeInstance) return
      try {
        const view = await plugin.request('dreaming.botHistory', {bot: bot.botId, before: bot.nextBefore, storeInstance:bot.storeInstance})
        if (read(selectedBot) !== bot) return
        if (view?.storeInstance !== bot.storeInstance) return clearReplacedSelection()
        if (view.botId !== bot.botId) throw new Error('UNVERIFIED_BOT')
        set(selectedBot,view)
      } catch (err) {
        if (err instanceof Error && err.message === 'STORE_INSTANCE_CHANGED') return clearReplacedSelection()
        throw err
      }
    })}>Xem các Run cũ hơn</Button> : null}
    {(bot.schedules ?? []).map(schedule => <Stack key={schedule.triggerId} gap="sm">
      <Text>{schedule.triggerId} · {schedule.timezone} · {schedule.status === 'PAUSED' ? 'Lịch đang tạm dừng' :
        schedule.next ? 'Giờ dự kiến: ' + schedule.next.local : 'Chưa xem được mốc tiếp theo'}</Text>
      {schedule.status === 'SCHEDULED' && schedule.next && Number.isSafeInteger(schedule.next.instant) &&
        schedule.next.instant >= 0 && schedule.next.instant <= 253370764799 ?
        <Text>Mốc tiếp theo (UTC): {new Date(schedule.next.instant * 1000).toISOString()}</Text> : null}
      <Text>Quy tắc đã lưu khi lỡ lịch: {savedSchedulePolicy(schedule)}</Text>
      {schedule.pendingCount > 0 || schedule.claimedCount > 0
        ? <Text>Chờ xử lý: {schedule.pendingCount} · Worker đã nhận: {schedule.claimedCount}</Text> : null}
      {schedule.activeRuns?.length ? <Stack gap="sm">
        <Text>Run đang mở hoặc chờ dừng từ lịch này: {schedule.activeRunCount}. Hiện {schedule.activeRuns.length} Run gần nhất.</Text>
        {schedule.activeRuns.map(({run,phase}) => <Button key={run} disabled={read(busy)}
          onPress={() => void act(() => inspectBotRun(bot,run))}>
          Xem tóm tắt Run {run} · {botRunLabels[phase] ?? botRunLabels.UNVERIFIED}
        </Button>)}
      </Stack> : null}
      {schedule.recentSuppressions?.length ? <Stack gap="sm">
        <Text>Các mốc lịch bị chặn gần nhất (tối đa 3, UTC):</Text>
        {schedule.recentSuppressions.map(({instant,reason}) =>
          <Text key={instant}>{new Date(instant * 1000).toISOString()} · {suppressionLabels[reason] ?? suppressionLabels.UNVERIFIED}</Text>)}
      </Stack> : null}
      {schedule.lastSkipped ? <Stack gap="sm">
        <Text>Đợt bỏ qua gần nhất: {schedule.lastSkipped.count} mốc, tối đa 3 mốc gần nhất (UTC).</Text>
        {schedule.lastSkipped.latestInstants.map(instant => <Text key={instant}>{new Date(instant * 1000).toISOString()}</Text>)}
      </Stack> : null}
      <Button disabled={read(busy) || !bot.storeInstance || schedule.storeInstance !== bot.storeInstance} onPress={() => void act(async () => {
        if (read(selectedBot) !== bot || !bot.storeInstance || schedule.storeInstance !== bot.storeInstance) return
        const enabled = schedule.status === 'PAUSED'
        try {
          const reply = await plugin.request('dreaming.botScheduleSetEnabled', {
            bot: bot.botId, triggerId: schedule.triggerId, generation: schedule.generation, storeInstance: schedule.storeInstance, enabled,
          })
          if (reply.triggerId !== schedule.triggerId || reply.enabled !== enabled ||
              !Number.isSafeInteger(reply.generation) || reply.generation !== schedule.generation+1)
            throw new Error('UNVERIFIED_SCHEDULE')
          const view: BotSelection = await plugin.request('dreaming.botHistory', {bot: bot.botId})
          if (read(selectedBot) !== bot) return
          if (view?.storeInstance !== bot.storeInstance) return clearReplacedSelection()
          const updated = view.schedules?.find(item => item.triggerId === schedule.triggerId)
          if (view.botId !== bot.botId || updated?.storeInstance !== bot.storeInstance ||
              updated.generation !== reply.generation ||
              (enabled ? !['SCHEDULED','PREVIEW_UNAVAILABLE'].includes(updated.status) : updated.status !== 'PAUSED'))
            throw new Error('UNVERIFIED_SCHEDULE')
          set(selectedBot,view)
          set(status, enabled ? 'Đã bật lịch. Không chạy bù thời gian đã tạm dừng.' :
            'Đã tạm dừng lịch. Các Run đã mở vẫn tiếp tục.')
        } catch (error) {
          if (error instanceof Error && error.message === 'STORE_INSTANCE_CHANGED') return clearReplacedSelection()
          throw error
        }
      })}>{schedule.status === 'PAUSED' ? 'Bật lịch ' + schedule.triggerId : 'Tạm dừng lịch ' + schedule.triggerId}</Button>
    </Stack>)}
    <Button disabled={read(busy) || !bot.storeInstance} onPress={() => void act(async () => {
      if (read(selectedBot) !== bot) return
      const enabled = !bot.enabled
      try {
        const reply = await plugin.request('dreaming.botPause', {...scope,enabled})
        if (reply.botId !== bot.botId || reply.storeInstance !== bot.storeInstance ||
            reply.state !== (enabled ? 'SLEEPING' : 'PAUSED')) throw new Error('UNVERIFIED_BOT')
        const view = await plugin.request('dreaming.botHistory', {bot: bot.botId})
        if (read(selectedBot) !== bot) return
        if (view.storeInstance !== bot.storeInstance) return clearReplacedSelection()
        if (view.botId !== bot.botId || view.enabled !== enabled || view.epoch !== reply.epoch) throw new Error('UNVERIFIED_BOT')
        set(selectedBot, view)
        set(status, enabled ? 'Đã bật lại Bot.' : 'Đã Pause Bot. Thao tác này không dừng các Run đã mở.')
      } catch (err) {
        if (err instanceof Error && err.message === 'STORE_INSTANCE_CHANGED') return clearReplacedSelection()
        throw err
      }
    })}>{bot.enabled ? 'Pause Bot' : 'Bật lại Bot'}</Button>
    {renderBotMemory(bot.botId,clearReplacedSelection)}
    {renderScheduleDraft(bot,clearReplacedSelection)}
  </Stack>
}

function renderBotMemory(bot: string, clearReplacedSelection: () => void) {
  const query = read(memoryQuery)
  const date = read(memoryDate).trim()
  const dateMs = /^\d{4}-\d{2}-\d{2}$/.test(date) ? Date.parse(date + 'T23:59:59Z') : NaN
  const validDate = Number.isFinite(dateMs) && dateMs >= 0 && new Date(dateMs).toISOString().slice(0,10) === date
  const asOf = validDate ? dateMs / 1000 : undefined
  const selection = read(selectedBot)
  const storeInstance = selection?.botId === bot ? selection.storeInstance : null
  const active = () => !!storeInstance && read(selectedBot) === selection
  async function readMemoryView<T>(observe: () => Promise<T>): Promise<T | undefined> {
    try {
      const reply = await observe()
      if (!active()) return
      if (reply == null) throw new Error('UNVERIFIED_MEMORY')
      return reply
    } catch (error) {
      if (!active()) return
      if (error instanceof Error && error.message === 'STORE_INSTANCE_CHANGED') {
        clearReplacedSelection()
        return
      }
      throw error
    }
  }
  const results = read(memoryResults)
  const openedRecord = read(memoryRecord)
  const record = openedRecord?.bot === bot && openedRecord.storeInstance === storeInstance ? openedRecord : null
  const comparison = read(memoryComparison)
  const exactComparison = comparison && comparison.record === record ? comparison : null
  const correctionDraft = read(memoryCorrectionDraft)
  const correction = correctionDraft && correctionDraft.record === record ? correctionDraft : null
  return <Stack gap="sm">
    <Heading>Bộ nhớ riêng của Bot</Heading>
    <Text>Chỉ truy cập nguồn đã cấp quyền. Ghi chú không phải lệnh cho Bot.</Text>
    <Input label="Từ khóa" value={query} onChange={value => {
      if (read(busy)) return
      clearMemory()
      set(memoryQuery, value)
    }} />
    <Input label="Xem đến cuối ngày (UTC, YYYY-MM-DD; bỏ trống để xem hiện tại)" value={read(memoryDate)} onChange={value => {
      if (read(busy)) return
      clearMemory()
      set(memoryDate, value)
    }} />
    {date && !validDate ? <Text>Ngày không hợp lệ. Ví dụ: 2026-12-05.</Text> : null}
    <Button disabled={!storeInstance || read(busy) || !query.trim() || query.length > 1024 || (!!date && !validDate)}
      onPress={() => void act(async () => {
        if (!storeInstance || !active()) return
        clearMemory()
        try {
          const input = {bot,query,storeInstance}
          const view = await readMemoryView(() => plugin.request('dreaming.botMemorySearch', asOf === undefined ? input : {...input,asOf}))
          if (view === undefined) return
          if (view.storeInstance !== storeInstance || !Array.isArray(view.items) || !Number.isSafeInteger(view.count) ||
              (asOf !== undefined && view.as_of !== asOf)) throw new Error('UNVERIFIED_MEMORY')
          if (active()) set(memoryResults, {bot,storeInstance,count:view.count,items:view.items,asOf})
        } catch (err) {
          if (err instanceof Error && err.message.includes('MEMORY_HOST_UNCONFIGURED')) {
            set(status, 'Bot này chưa được cấp nguồn bộ nhớ trên máy chạy Orca.')
          } else throw err
        }
      })}>Tìm trong bộ nhớ</Button>
    {results?.bot === bot && results.storeInstance === storeInstance ? <Stack gap="sm">
      <Text>Kết quả: {results.count}{results.count > results.items.length ? ' · Hiển thị tối đa 20 mục' : ''}</Text>
      {results.items.map(item => <Stack key={item.record_id} gap="sm">
        <Text>{item.subject} · Nguồn: {item.source_id} · Phiên bản {item.source_revision}{item.conflict ? ' · Chưa thống nhất' : ''}</Text>
        {Number.isSafeInteger(item.effective_at) && item.effective_at >= 0 && item.effective_at <= 253402300799
          ? <Text>Có hiệu lực từ {new Date(item.effective_at * 1000).toISOString().slice(0,10)} UTC</Text> : null}
        <Text>{item.snippet}</Text>
        <Button disabled={read(busy)} onPress={() => void act(async () => {
          if (!active() || read(memoryResults) !== results) return
          clearMemory()
          const input = {bot,recordId:item.record_id,storeInstance:results.storeInstance}
          const opened = await readMemoryView(() => plugin.request('dreaming.botMemoryOpen',
            results.asOf === undefined ? input : {...input,asOf:results.asOf}))
          if (opened === undefined) return
          if (opened.storeInstance !== results.storeInstance || opened.record_id !== item.record_id || opened.scope !== 'bot/' + bot ||
              opened.content_trust !== 'untrusted-data') throw new Error('UNVERIFIED_MEMORY')
          if (active()) set(memoryRecord, {
            bot, storeInstance:results.storeInstance, recordId:opened.record_id, subject:opened.subject, source_id:opened.source_id, content:opened.content,
            asOf:results.asOf,
            correctionConfirmation:typeof opened.correction_confirmation === 'string' &&
              /^[a-f0-9]{64}$/.test(opened.correction_confirmation) ? opened.correction_confirmation : undefined,
            deleteConfirmation:typeof opened.delete_confirmation === 'string' &&
              /^[a-f0-9]{64}$/.test(opened.delete_confirmation) ? opened.delete_confirmation : undefined,
          })
        })}>Mở và kiểm lại quyền</Button>
      </Stack>)}
    </Stack> : null}
    {record?.bot === bot ? <Stack gap="sm">
      <Text>{record.subject} · Nguồn: {record.source_id}</Text>
      <Text>{record.content}</Text>
      <Button disabled={read(busy) || !!correction || read(memoryDeleteDraft) === record} onPress={() => void act(async () => {
        if (read(memoryRecord) !== record || !active()) return
        set(memoryComparison,null)
        const input = {bot,recordId:record.recordId,storeInstance:record.storeInstance}
        let view
        try {
          view = await readMemoryView(() => plugin.request('dreaming.botMemoryCompare',
            record.asOf === undefined ? input : {...input,asOf:record.asOf}))
          if (view === undefined) return
        } catch (error) {
          if (read(memoryRecord) === record && error instanceof Error &&
              /NOT_FOUND|SCOPE_DENIED|MEMORY_HOST_UNCONFIGURED|MEMORY_STORE_UNAVAILABLE/.test(error.message)) {
            clearMemory()
            set(status,'Ghi chú không còn khả dụng với quyền hiện tại.')
            return
          }
          throw error
        }
        if (view?.storeInstance !== record.storeInstance || view.record_id !== record.recordId || view.content_trust !== 'untrusted-data' ||
            !['CONFLICT','HISTORICAL_RECORD','NO_VISIBLE_CONFLICT'].includes(view.status) ||
            (record.asOf !== undefined && view.as_of !== record.asOf) ||
            !Number.isSafeInteger(view.alternative_count) || view.alternative_count < 0 ||
            !Array.isArray(view.alternatives) || view.alternatives.length !== Math.min(view.alternative_count,10))
          throw new Error('UNVERIFIED_MEMORY')
        if (read(memoryRecord) === record && active())
          set(memoryComparison,{record,status:view.status,alternative_count:view.alternative_count,alternatives:view.alternatives})
      })}>So sánh các ghi chú cùng chủ đề</Button>
      {exactComparison ? <Stack gap="sm">
        <Text>{exactComparison.status === 'HISTORICAL_RECORD' ? 'Đây là phiên bản lịch sử ở mốc đã chọn.' :
          exactComparison.status === 'NO_VISIBLE_CONFLICT' ? 'Không thấy mâu thuẫn trong các nguồn được cấp quyền.' :
          'Có ' + exactComparison.alternative_count + ' nội dung khác trong nguồn được cấp quyền. Chưa xác định nội dung đúng.'}</Text>
        {exactComparison.alternatives.map(row => <Stack key={row.record_id} gap="sm">
          <Text>Nguồn: {row.source_id} · Phiên bản {row.source_revision}</Text>
          {Number.isSafeInteger(row.effective_at) && row.effective_at >= 0 && row.effective_at <= 253402300799
            ? <Text>Có hiệu lực từ {new Date(row.effective_at * 1000).toISOString().slice(0,10)} UTC</Text> : null}
          <Text>{row.snippet}</Text>
        </Stack>)}
      </Stack> : null}
      {record.correctionConfirmation && !correction && read(memoryDeleteDraft) !== record ?
        <Button disabled={read(busy)} onPress={() => {
          if (read(memoryRecord) === record && active())
            set(memoryCorrectionDraft,{record,content:''})
        }}>Đính chính ghi chú…</Button> : null}
      {record.correctionConfirmation && correction ? <Stack gap="sm">
        <Text>Ghi nội dung mới từ nguồn đính chính đã cấp quyền. Bản cũ vẫn có trong lịch sử.</Text>
        <Input label="Nội dung đính chính" value={correction.content} onChange={content => {
          if (!read(busy) && read(memoryRecord) === record && active())
            set(memoryCorrectionDraft,{record,content})
        }} />
        <Button disabled={read(busy) || !correction.content.trim() ||
          correction.content.length > 4096} onPress={() => void act(async () => {
          if (read(memoryRecord) !== record || read(memoryCorrectionDraft) !== correction ||
              !active() || !record.correctionConfirmation) return
          let reply
          try {
            reply = await plugin.request('dreaming.botMemoryCorrect',{bot,recordId:record.recordId,
              confirmation:record.correctionConfirmation,content:correction.content})
          } catch (error) {
            if (active() && read(memoryRecord) === record && error instanceof Error &&
                /\b(?:NOT_FOUND|SCOPE_DENIED|MEMORY_HOST_UNCONFIGURED|MEMORY_STORE_UNAVAILABLE|MEMORY_CONFIRMATION_CHANGED|MEMORY_CORRECTION_SOURCE_UNAVAILABLE)\b/.test(error.message)) {
              clearMemory()
              set(status,'Không thể đính chính ghi chú này. Tìm lại để kiểm tra nội dung và quyền hiện tại.')
              return
            }
            throw error
          }
          if (reply?.status !== 'CORRECTED' || reply.supersedes !== record.recordId ||
              typeof reply.recordId !== 'string' || reply.recordId === record.recordId) throw new Error('UNVERIFIED_MEMORY')
          clearMemory()
          set(status,'Đã lưu bản đính chính. Tìm lại để đọc bản mới.')
        })}>Lưu bản đính chính</Button>
        <Button disabled={read(busy)} onPress={() => set(memoryCorrectionDraft,null)}>Hủy đính chính</Button>
      </Stack> : null}
      {record.deleteConfirmation && !correction && read(memoryDeleteDraft) !== record ?
        <Button disabled={read(busy)} onPress={() => {
          if (read(memoryRecord) === record && active()) set(memoryDeleteDraft,record)
        }}>Xóa ghi chú này…</Button> : null}
      {record.deleteConfirmation && read(memoryDeleteDraft) === record ? <Stack gap="sm">
        <Text>Xóa ghi chú này khỏi bộ nhớ Bot. Sau khi xác nhận, tìm kiếm sẽ không còn trả lại ghi chú này.</Text>
        <Button disabled={read(busy)} onPress={() => void act(async () => {
          if (read(memoryRecord) !== record || read(memoryDeleteDraft) !== record ||
              !active() || !record.deleteConfirmation) return
          clearMemory()
          const reply = await plugin.request('dreaming.botMemoryDelete',
            {bot,recordId:record.recordId,confirmation:record.deleteConfirmation})
          if (reply?.status !== 'DELETED' || reply.recordId !== record.recordId) throw new Error('UNVERIFIED_MEMORY')
          set(status,'Đã xóa ghi chú khỏi bộ nhớ Bot.')
        })}>Xác nhận xóa</Button>
        <Button disabled={read(busy)} onPress={() => set(memoryDeleteDraft,null)}>Hủy xóa</Button>
      </Stack> : null}
      <Button disabled={read(busy)} onPress={clearMemory}>Đóng ghi chú</Button>
    </Stack> : null}
  </Stack>
}

async function inspectBotRun(selection: BotSelection, run:string) {
  if (read(selectedBot) !== selection) return
  set(botRunSummary,null)
  const summary = await plugin.request('dreaming.botRunOverview',{bot:selection.botId,run,storeInstance:selection.storeInstance})
  if (summary.botId !== selection.botId || summary.run !== run) throw new Error('UNVERIFIED_BOT_RUN')
  if (read(selectedBot) === selection) set(botRunSummary,{selection,summary})
}

function renderBotRunSummary(selection: BotSelection) {
  const view = read(botRunSummary)
  if (!view || view.selection !== selection) return null
  const row = view.summary
  return <Stack gap="sm">
    <Text>{row.run} · {botRunLabels[row.phase] ?? botRunLabels.UNVERIFIED} · Lượt đánh thức {row.wakeEpoch}</Text>
    {row.sequence === null ? <Text>Không đọc được tiến độ Run.</Text> :
      <Text>Sự kiện #{row.sequence} · Lead đã nghiệm thu {row.acceptedTaskCount}/{row.taskCount} Task.</Text>}
    {row.phase === 'COMPLETED' ?
      <Text>{row.evidenceRecorded ? 'Bot đã lưu xác nhận nghiệm thu của Run.' : 'Bot chưa lưu xác nhận nghiệm thu.'}</Text> : null}
    <Text>Chỉ đọc. Không mở Task, gửi lại yêu cầu hay dừng Run.</Text>
    <Button disabled={read(busy)} onPress={() => set(botRunSummary,null)}>Đóng tóm tắt Run</Button>
  </Stack>
}

function renderScheduleDraft(selection: BotSelection, clearReplacedSelection: () => void) {
  const {botId:bot,storeInstance} = selection
  const active = () => !!storeInstance && read(selectedBot) === selection
  const draft = read(scheduleDraft)
  const preview = read(schedulePreview)
  const confirmedDraft = preview?.input.bot === bot && preview.input.storeInstance === storeInstance ? preview : null
  const edit = (field: 'triggerId' | 'timezone' | 'time' | 'missed', value: string) => {
    if (!read(busy)) {
      set(scheduleDraft, {...read(scheduleDraft), [field]: value})
      set(schedulePreview, null)
    }
  }
  const ready = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(draft.triggerId) &&
    draft.timezone.length > 0 && draft.timezone.length <= 128 && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(draft.time)
  return <Stack gap="sm">
    <Heading>Thêm lịch hằng ngày cho Bot</Heading>
    <Text>Lưu lịch không khởi động bộ chạy lịch hay provider.</Text>
    <Input label="Mã lịch duy nhất" value={draft.triggerId} onChange={v => edit('triggerId',v)} />
    <Input label="Múi giờ IANA (ví dụ Asia/Ho_Chi_Minh)" value={draft.timezone} onChange={v => edit('timezone',v)} />
    <Input label="Giờ địa phương HH:MM" value={draft.time} onChange={v => edit('time',v)} />
    <Text>Khi lỡ lịch: {draft.missed === 'skip' ? 'Bỏ qua sau 60 giây' :
      draft.missed === 'coalesce' ? 'Chỉ chạy lần gần nhất' : 'Chạy bù tối đa 3 lần'}</Text>
    <Row gap="sm">
      <Button disabled={read(busy)} onPress={() => edit('missed','skip')}>Bỏ qua</Button>
      <Button disabled={read(busy)} onPress={() => edit('missed','coalesce')}>Lần gần nhất</Button>
      <Button disabled={read(busy)} onPress={() => edit('missed','catch-up')}>Chạy bù tối đa 3</Button>
    </Row>
    <Text>Nếu giờ bị khuyết do đổi giờ mùa hè, lịch bỏ qua ngày đó. Nếu giờ lặp, chỉ dùng lần đầu.</Text>
    <Button disabled={read(busy) || !ready || !storeInstance} onPress={() => void act(async () => {
      if (!active()) return
      set(schedulePreview, null)
      const [hour,minute] = draft.time.split(':').map(Number)
      const input = {bot,storeInstance,triggerId:draft.triggerId,timezone:draft.timezone,hour,minute,missed:draft.missed}
      try {
        const report = await plugin.request('dreaming.botSchedulePreview',input)
        if (!active()) return
        if (report.status !== 'PREVIEW' || report.triggerId !== input.triggerId || !Array.isArray(report.ticks) ||
            report.ticks.length !== 3 || !/^[a-f0-9]{64}$/.test(report.plan)) throw new Error('UNVERIFIED_SCHEDULE')
        set(schedulePreview, {input,plan:report.plan,ticks:report.ticks})
        set(status, 'Đã xem trước lịch, chưa lưu.')
      } catch (err) {
        if (err instanceof Error && err.message === 'STORE_INSTANCE_CHANGED') return clearReplacedSelection()
        throw err
      }
    })}>Xem trước 3 lần chạy</Button>
    {confirmedDraft ? <Stack gap="sm">
      {confirmedDraft.ticks.map(tick => <Text key={tick.instant}>{tick.local} · UTC: {tick.utc}</Text>)}
      <Button disabled={read(busy)} onPress={() => void act(async () => {
        if (!active() || read(schedulePreview) !== confirmedDraft) return
        try {
          const reply = await plugin.request('dreaming.botScheduleSave', {...confirmedDraft.input,plan:confirmedDraft.plan})
          if (!active()) return
          if (reply.triggerId !== confirmedDraft.input.triggerId || !['SAVED','ALREADY_SAVED'].includes(reply.status))
            throw new Error('UNVERIFIED_SCHEDULE')
          set(schedulePreview,null)
          const view: BotSelection = await plugin.request('dreaming.botHistory', {bot})
          if (!active()) return
          if (view?.storeInstance !== storeInstance) return clearReplacedSelection()
          if (view.botId !== bot || !view.schedules?.some(row =>
            row.triggerId === confirmedDraft.input.triggerId && row.storeInstance === storeInstance))
            throw new Error('UNVERIFIED_SCHEDULE')
          set(selectedBot,view)
          set(scheduleDraft, {...read(scheduleDraft),triggerId:''})
          set(status, 'Đã lưu lịch cho Bot.')
        } catch (err) {
          if (err instanceof Error && err.message === 'STORE_INSTANCE_CHANGED') return clearReplacedSelection()
          if (!(err instanceof Error) || !err.message.includes('SCHEDULE_PREVIEW_CHANGED')) throw err
          set(schedulePreview,null)
          set(status,'Mốc chạy, chính sách Bot hoặc kho lịch đã thay đổi. Hãy xem trước lịch lại.')
        }
      })}>Lưu lịch đã xem trước</Button>
    </Stack> : null}
  </Stack>
}

function renderOrcaHostCheck() {
  const report = read(orcaHostCheck)
  if (!report) return null
  return <Stack gap="sm">
    <Text>{report.api === 'COMPATIBLE_VERSION' ? 'Phiên bản API phù hợp.' : 'Chưa xác minh phiên bản API cần thiết.'}</Text>
    {(Object.keys(orcaHostMethods) as (keyof typeof orcaHostMethods)[]).map(id =>
      <Text key={id}>{orcaHostMethods[id]}: {orcaMethodLabels[report.methods[id]]}</Text>)}
    <Text>Chỉ kiểm tra API khả dụng. Chưa xác minh runtime, quyền mở cửa sổ hay khởi chạy.</Text>
  </Stack>
}

function rejectSkillPinRead(error: unknown, active: () => boolean, storeInstance: string) {
  if (!active()) return
  if (error instanceof Error && error.message === 'STORE_INSTANCE_CHANGED') {
    retireRunSelection(storeInstance)
    return
  }
  set(taskSkillPins,null)
  if (error instanceof Error && error.message.includes('SKILL_HOST_UNCONFIGURED')) {
    set(status,'Host chưa cấp registry skill cho Run này.')
    return
  }
  throw error
}

function renderTaskSkillPins(view: ReturnType<typeof summarizeRun>, taskId: string, attempt: number) {
  const report = read(taskSkillPins)
  if (!report || report.run !== view.runId || report.taskId !== taskId || report.attempt !== attempt ||
      report.generation !== view.generation || report.sequence !== view.sequence ||
      report.storeInstance !== view.storeInstance) return null
  return <Stack gap="sm">
    <Text>Bản ghi registry. Kiểm tra package không xác nhận runtime đã nạp skill.</Text>
    {report.skills.map(row => <Stack key={row.skillId} gap="sm">
      <Text>{row.skillId} · {skillPinStateLabels[row.state] ?? 'Chưa xác minh'}
        {row.version ? ' · ' + row.version : ''}{row.runtime ? ' · ' + row.runtime : ''}</Text>
      {row.digest ? <Text>SHA-256 {row.digest}</Text> : null}
      {row.packageIntegrity === 'VERIFIED' ?
        <Text>SHA-256 và gói phụ thuộc khớp.{row.declaredRuntime === 'UNSUPPORTED'
          ? ' Package không khai báo hỗ trợ runtime đã ghim.' : ''}</Text> :
        row.packageIntegrity === 'FAILED' ? <Text>Package không đạt: {row.integrityReason ?? 'chưa xác minh'}.</Text> : null}
      {row.state === 'PINNED' && row.digest ? <Button disabled={read(busy)}
        onPress={() => void act(async () => {
          const active = () => read(selectedRun) === report.run && read(runOverview) === view && read(taskSkillPins) === report
          if (!active() || !row.digest) return
          const input = {run:report.run,taskId,attempt,generation:report.generation,
            sequence:report.sequence,storeInstance:report.storeInstance,verifySkill:row.skillId,verifyDigest:row.digest}
          try {
            const checked = await plugin.request('dreaming.taskSkillPins',input)
            if (!active()) return
            if (checked?.verifySkill !== input.verifySkill || checked?.verifyDigest !== input.verifyDigest ||
                checked?.run !== input.run || checked?.taskId !== taskId || checked?.attempt !== attempt ||
                checked?.generation !== input.generation || checked?.storeInstance !== input.storeInstance ||
                checked?.sequence !== input.sequence || !Array.isArray(checked.skills))
              throw new Error('UNVERIFIED_SKILL_PINS')
            set(taskSkillPins,checked)
          } catch (error) {
            rejectSkillPinRead(error,active,report.storeInstance)
          }
        })}>Kiểm tra package {row.skillId}</Button> : null}
    </Stack>)}
  </Stack>
}

function renderRoleProfiles() {
  const run = read(selectedRun), instance = read(runOverview)?.storeInstance
  if (!run || !instance) return null
  const same = () => read(selectedRun) === run && read(runOverview)?.storeInstance === instance
  const current = read(roleView)
  const view = current?.run === run && current.storeInstance === instance ? current : null
  const draft = view ? read(roleDraft) : null
  const match = draft ? view?.roles.find(row => row.role === draft.role) : null
  const models = read(codexModelOptions)?.models ?? []
  const offers = models.find(row => row.model === draft?.model)?.efforts
  const unsupported = !!draft?.model && !!draft?.effort && models.length > 0 && !offers?.includes(draft.effort)
  const refresh = async () => {
    const result = await plugin.request('dreaming.readRoleProfiles',{run})
    if (!same()) return
    if (result?.run !== run || result?.storeInstance !== instance || !Number.isSafeInteger(result.generation) ||
        !Array.isArray(result.roles) || result.roles.length !== 3) throw new Error('PROFILE_CHANGED')
    if (!view) set(roleDraft,null)
    set(roleView,result)
    set(roleProblem,'')
  }
  return <Stack gap="sm">
    <Heading>Model và mức suy luận theo vai trò</Heading>
    <Button disabled={read(busy)} onPress={() => void act(refresh)}>Đọc cấu hình Run này</Button>
    {view?.roles.map(row => <Row key={row.role} gap="sm">
      <Text>{roleNames[row.role]}: {row.requested ? row.requested.model + ' / ' + row.requested.effort : 'Chưa chọn'}</Text>
      {view.editable ? <Button disabled={read(busy)} onPress={() => {
        if (!same() || read(roleView) !== view) return
        set(roleDraft,{role:row.role,model:row.requested?.model ?? '',effort:row.requested?.effort ?? ''})
        set(roleProblem,'')
      }}>Chỉnh {roleNames[row.role]}</Button> : null}
    </Row>)}
    {view ? <Text>Không đổi Agent đang chạy. Peer mới có lựa chọn riêng cần adapter xác nhận đúng cấu hình.</Text> : null}
    {view?.editable && draft && match ? <Stack gap="sm">
      <Input label={'Model Codex cho ' + roleNames[draft.role]} value={draft.model}
        onChange={model => {if (!read(busy) && same()) set(roleDraft,{...draft,model})}} />
      <Input label="Mức suy luận" value={draft.effort}
        onChange={effort => {if (!read(busy) && same()) set(roleDraft,{...draft,effort})}} />
      {offers ? <Text>Mức Codex báo: {offers.join(', ')}</Text> : null}
      {unsupported ? <Text>Danh sách vừa đọc không hỗ trợ cặp model và mức suy luận này.</Text> : null}
      <Button disabled={read(busy) || unsupported || !draft.model || !draft.effort} onPress={() => void act(async () => {
        if (!same() || read(roleView) !== view || read(roleDraft) !== draft) return
        set(roleProblem,'')
        try {
          const row = await plugin.request('dreaming.saveRoleProfile',{run,storeInstance:instance,
            generation:view.generation,revision:match.revision,...draft})
          if (!same() || read(roleView) !== view) return
          if (row?.role !== draft.role || row.requested?.provider !== 'codex' ||
              row.requested?.model !== draft.model || row.requested?.effort !== draft.effort ||
              ![match.revision,match.revision+1].includes(row.revision) || row.effective !== null)
            throw new Error('PROFILE_ACK_UNCONFIRMED')
          set(roleView,{...view,roles:view.roles.map(old=>old.role===row.role ? row : old)})
          set(roleDraft,null)
        } catch (error) {
          if (!same() || read(roleView) !== view) return
          const code = error instanceof Error ? error.message : ''
          set(roleProblem,code.includes('MODEL_EFFORT_UNSUPPORTED') ? 'Codex không hỗ trợ cặp này. Đã giữ lựa chọn cũ.' :
            code.includes('MODEL_CATALOG_UNCONFIRMED') ? 'Chưa xác minh được danh sách model. Đã giữ lựa chọn cũ.' :
            'Chưa xác nhận được thay đổi. Đọc lại cấu hình trước khi thử lại.')
        }
      })}>Lưu lựa chọn</Button>
      {match.requested ? <Button disabled={read(busy)} onPress={() => void act(async () => {
        if (!same() || read(roleView) !== view || read(roleDraft) !== draft) return
        const row = await plugin.request('dreaming.saveRoleProfile',{run,storeInstance:instance,
          generation:view.generation,revision:match.revision,role:draft.role,model:null,effort:null})
        if (!same() || read(roleView) !== view) return
        if (row?.role !== draft.role || row.requested !== null || row.effective !== null ||
            row.revision !== match.revision+1) throw new Error('PROFILE_ACK_UNCONFIRMED')
        set(roleView,{...view,roles:view.roles.map(old=>old.role===row.role ? row : old)})
        set(roleDraft,null)
        set(roleProblem,'')
      })}>Bỏ lựa chọn riêng của {roleNames[draft.role]}</Button> : null}
    </Stack> : null}
    {view && read(roleProblem) ? <Text>{read(roleProblem)}</Text> : null}
  </Stack>
}

function renderTaskRequest() {
  const run = read(selectedRun)
  const storeInstance = read(runOverview)?.storeInstance
  if (!run || !storeInstance) return null
  if (read(taskRecoveryBlocked)) return <Text>Chưa thể đối soát yêu cầu Task từ dữ liệu trước. Không tự gửi lại.</Text>
  const draftKey = storeInstance + ":" + run
  const draft = draftFor(read(taskDrafts), draftKey)
  const sameSelection = () => read(selectedRun) === run && read(runOverview)?.storeInstance === storeInstance
  const canEdit = () => sameSelection() && !read(busy)
  const edit = (field: string, value: string) => {
    if (canEdit()) set(taskDrafts, editDraft(read(taskDrafts), draftKey, field, value))
  }
  const pathAction = (action: string, id?: number, value?: string) => {
    if (canEdit()) set(taskDrafts, changePath(read(taskDrafts), draftKey, action, id, value))
  }
  const criterionAction = (action: string, id?: number, value?: string) => {
    if (canEdit()) set(taskDrafts,changeCriterion(read(taskDrafts),draftKey,action,id,value))
  }
  return <Stack gap="sm">
    <Heading>Gửi yêu cầu Task cho Lead</Heading>
    <Input label="Mục tiêu Task" value={draft.goal} onChange={v => edit('goal', v)} />
    <Input label="Phạm vi" value={draft.scope} onChange={v => edit('scope', v)} />
    <Input label="Đầu ra" value={draft.output} onChange={v => edit('output', v)} />
    <Input label="Tiêu chí" value={draft.criterion} onChange={v => edit('criterion', v)} />
    {draft.extraCriteria.map((row: {id:number,value:string}, index:number) => <Row key={'criterion-' + row.id} gap="sm">
      <Input label={'Tiêu chí ' + (index + 2)} value={row.value}
        onChange={v => criterionAction('edit', row.id, v)} />
      <Button disabled={read(busy) || !!draft.pending}
        onPress={() => criterionAction('remove', row.id)}>{'Bỏ tiêu chí ' + (index + 2)}</Button>
    </Row>)}
    <Button disabled={read(busy) || !!draft.pending || draft.extraCriteria.length >= 99}
      onPress={() => criterionAction('add')}>Thêm tiêu chí</Button>
    <Input label="Đường dẫn tài liệu 1 (tùy chọn)" value={draft.path} onChange={v => edit('path', v)} />
    {draft.extraPaths.map((row: {id:number,value:string}, index:number) => <Row key={row.id} gap="sm">
      <Input label={'Đường dẫn tài liệu ' + (index + 2)} value={row.value}
        onChange={v => pathAction('edit', row.id, v)} />
      <Button disabled={read(busy) || !!draft.pending}
        onPress={() => pathAction('remove', row.id)}>{'Bỏ đường dẫn ' + (index + 2)}</Button>
    </Row>)}
    <Button disabled={read(busy) || !!draft.pending || draft.extraPaths.length >= 15}
      onPress={() => pathAction('add')}>Thêm đường dẫn</Button>
    {draft.pending ? <Text>Đang chờ xác nhận. Gửi lại sẽ dùng đúng yêu cầu đã lưu của Run này.</Text> : null}
    {draft.pending ? <Button disabled={read(busy)} onPress={() => void act(async () => {
      const key = draft.pending.requestId
      if (!sameSelection() || draftFor(read(taskDrafts),draftKey).pending?.requestId !== key) return
      try {
        const receipt = await plugin.request('dreaming.cancelTaskRequest',{run,storeInstance,requestId:key})
        if (receipt.requestId !== key || receipt.status !== 'CANCELLED') throw new Error('UNVERIFIED_CANCELLATION')
        set(taskDrafts,unlockDraft(read(taskDrafts),draftKey,key))
        set(status,'Đã bỏ lượt gửi chưa tới Lead. Nội dung vẫn còn để sửa.')
      } catch (err) {
        if (!(err instanceof Error) || err.message !== 'TASK_ALREADY_SUBMITTED') throw err
        await selectRun(run)
        set(status,'Lead đã nhận yêu cầu này. Bỏ bản nháp không thu hồi yêu cầu đã gửi.')
      }
    })}>Bỏ lượt gửi và sửa bản nháp</Button> : null}
    <Button disabled={read(busy) || (!draft.pending && !draftReady(draft))}
      onPress={() => void act(async () => {
        if (!sameSelection()) return
        if (!draftFor(read(taskDrafts), draftKey).pending) {
          const requestId = await plugin.request('dreaming.requestTaskId', {})
          if (!sameSelection()) return
          set(taskDrafts, freezeDraft(read(taskDrafts), draftKey, requestId,run))
        }
        const pending = draftFor(read(taskDrafts), draftKey).pending
        if (!pending || pending.run !== run) return
        const reply = await plugin.request('dreaming.requestTask', {...pending,storeInstance})
        if (reply.requestId !== pending.requestId) throw new Error('UNVERIFIED_REQUEST')
        set(taskDrafts, ackDraft(read(taskDrafts), draftKey, pending.requestId))
        await selectRun(run)
        set(status, 'Đã gửi yêu cầu. Chờ Lead duyệt; chưa giao Peer.')
      })}>{draft.pending ? 'Gửi lại đúng yêu cầu' : 'Gửi cho Lead'}</Button>
    {read(requests).map(row => <Text key={row.requestId}>{row.goal} · {row.status}</Text>)}
  </Stack>
}


function renderTimeline() {
  const run = read(selectedRun)
  const overview = read(runOverview)
  const storeInstance = overview?.storeInstance
  if (!run || !storeInstance || overview?.runId !== run) return null
  const sameSelection = () => read(selectedRun) === run && read(runOverview) === overview
  const view = read(timeline)
  return <Stack gap="sm">
    <Heading>Hoạt động Run</Heading>
    {view.gap ? <Text>Timeline thiếu sự kiện. Các dòng cũ chỉ để tham khảo.</Text> : null}
    <Button disabled={read(busy)} onPress={() => void act(async () => {
      const current = read(timeline)
      if (!sameSelection() || current.runId !== run) return
      if (current.gap) {
        await refreshPinnedRun(run, storeInstance)
        return
      }
      try {
        const rows = await plugin.request('dreaming.events', {run, storeInstance, after: current.cursor})
        if (!sameSelection()) return
        // A page may have finished just before the store was replaced.
        const snapshot = await plugin.request('dreaming.snapshot',{run,storeInstance})
        if (!sameSelection()) return
        const confirmed = summarizeRun(snapshot,run,read(lastRunReceipt))
        if (confirmed.storeInstance !== storeInstance || confirmed.generation !== overview.generation ||
            confirmed.sequence < overview.sequence ||
            (Array.isArray(rows) && rows.some(row => row?.sequence > confirmed.sequence))) throw new Error('RUN_SNAPSHOT_STALE')
        set(timeline, appendTimelinePage(read(timeline), {runId: run, after: current.cursor, rows}))
      } catch (err) {
        rejectRunRead(err,sameSelection,storeInstance)
      }
    })}>{view.gap ? 'Tải lại trạng thái Run' : 'Đọc hoạt động mới'}</Button>
    {view.rows.map(row => <Text key={row.sequence}>{`#${row.sequence} · ${row.type} · thế hệ ${row.generation}`}</Text>)}
  </Stack>
}
