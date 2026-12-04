import { activityRows, fromKernelSnapshot } from './activity.mjs'
import { atom, Button, Heading, Input, plugin, read, Row, set, Stack, Text } from 'orca'

const goal = atom('')
const botGoal = atom('')
const botBudget = atom('1')
const bots = atom<string[]>([])
const selectedBot = atom<{botId: string, epoch: number, enabled: boolean, consumed: number, runs: {run: string}[]} | null>(null)
const runs = atom<string[]>([])
const status = atom('Chưa kiểm tra worker')
const busy = atom(false)
const activity = atom<ReturnType<typeof activityRows>>([])

async function act(action: () => Promise<void>) {
  if (read(busy)) return
  set(busy, true)
  try { await action() }
  catch { set(status, 'Yêu cầu chưa xác nhận. Tải lại trước khi thao tác lại.') }
  finally { set(busy, false) }
}
async function refresh() {
  const result = await plugin.request('dreaming.health', {})
  set(status, 'Worker đã đăng ký; backend: ' + result.backend + '. Chưa xác minh runtime provider.')
  set(runs, await plugin.request('dreaming.runs', {}))
  set(bots, await plugin.request('dreaming.bots', {}))
}
export function setup() { void act(refresh) }

export default function Panel() {
  return <Stack gap="md">
    <Heading>Dreaming-SLP</Heading>
    <Text>{read(status)}</Text>
    {read(activity).map(row => <Text key={row.id}>{row.id}: {row.execution} · {row.connectivity}
      {row.attention ? ' · ' + row.attention : ''}</Text>)}
    <Input label="Mục tiêu Run" value={read(goal)} onChange={v => set(goal, v)} />
    <Row gap="sm">
      <Button disabled={read(busy) || !read(goal).trim()} onPress={() => void act(async () => {
        const run = await plugin.request('dreaming.create', {objective: read(goal)})
        set(goal, '')
        await refresh()
        set(status, 'Đã lưu mục tiêu Run ' + run + '. Chưa khởi chạy provider.')
      })}>Tạo mục tiêu</Button>
      <Button disabled={read(busy)} onPress={() => void act(refresh)}>Tải lại</Button>
    </Row>
    {read(runs).map(run => <Row key={run} gap="sm">
      <Button disabled={read(busy)} onPress={() => void act(async () => {
        const snapshot = await plugin.request('dreaming.snapshot', {run})
        set(activity, activityRows(fromKernelSnapshot(snapshot), Date.now(), {reducedMotion: true}))
        set(status, snapshot.state.objective + ' · ' + (snapshot.state.stopped ? 'Đã chặn điều phối' : 'Đã lưu mục tiêu'))
      })}>{run}</Button>
      <Button disabled={read(busy)} onPress={() => void act(async () => {
        await plugin.request('dreaming.stop', {run})
        set(activity, [])
        set(status, 'Đã ghi yêu cầu dừng; chưa có xác nhận provider.')
      })}>Stop</Button>
    </Row>)}
    <Heading>Bot Factory</Heading>
    <Input label="Mục tiêu Bot" value={read(botGoal)} onChange={v => set(botGoal, v)} />
    <Input label="Giới hạn số Run" value={read(botBudget)} onChange={v => set(botBudget, v)} />
    <Button disabled={read(busy) || !read(botGoal).trim() || !/^\d{1,5}$/.test(read(botBudget))}
      onPress={() => void act(async () => {
        const result = await plugin.request('dreaming.botCreate', {objective: read(botGoal), budget: Number(read(botBudget))})
        set(botGoal, '')
        await refresh()
        set(status, 'Bot ' + result.botId + ' đang ngủ. Chưa chạy provider.')
      })}>Tạo Bot</Button>
    {read(bots).map(bot => <Button key={bot} disabled={read(busy)} onPress={() => void act(async () => {
      set(selectedBot, await plugin.request('dreaming.botHistory', {bot}))
    })}>{bot}</Button>)}
    {renderBot()}
  </Stack>
}

function renderBot() {
  const bot = read(selectedBot)
  if (!bot) return null
  return <Stack gap="sm">
    <Text>{bot.botId}: {bot.enabled ? 'Được bật' : 'Đã pause'} · {bot.consumed} Run</Text>
    {bot.runs.map(r => <Text key={r.run}>{r.run}</Text>)}
    <Button disabled={read(busy)} onPress={() => void act(async () => {
      await plugin.request('dreaming.botPause', {bot: bot.botId, enabled: !bot.enabled, epoch: bot.epoch})
      set(selectedBot, await plugin.request('dreaming.botHistory', {bot: bot.botId}))
    })}>{bot.enabled ? 'Pause Bot' : 'Bật lại Bot'}</Button>
  </Stack>
}
