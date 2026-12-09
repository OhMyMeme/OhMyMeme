import { reactive } from 'vue'
import { extensionRequest, isObject } from './extension-state'

interface TaskIdentity { task_id: string; plugin_id: string; action_id: string; generation: string | number }
interface MenuTask {
  identity: TaskIdentity
  label: string
  snapshot: Record<string, unknown>
  reading: { controller: AbortController; timer: ReturnType<typeof setTimeout> } | null
  stopping: boolean
  cancelRequested: boolean
  readFailure: string
  stopFailure: string
}

export const menuTasks = reactive(new Map<string, MenuTask>())
export const menuInvocations = reactive(new Set<string>())
const readTimeoutMs = 5_000

const states = new Map([
  ['pending', '等待运行'], ['running', '运行中'], ['completed', '已完成'],
  ['failed', '已失败'], ['cancelled', '已停止'],
])

export function menuTaskRunning(task: MenuTask) {
  return task.snapshot['state'] === 'pending' || task.snapshot['state'] === 'running'
}

export function menuTaskStatus(task: MenuTask) {
  return menuTaskRunning(task) && task.cancelRequested
    ? '已请求停止，等待任务退出' : states.get(String(task.snapshot['state']))
}

function snapshot(value: unknown, plugin: string, action: string, generation?: string | number) {
  if (!isObject(value) || value['plugin_id'] !== plugin || value['action_id'] !== action
    || typeof value['task_id'] !== 'string' || !value['task_id']
    || !(typeof value['generation'] === 'string' && value['generation'] || Number.isSafeInteger(value['generation']))
    || (generation !== undefined && generation !== value['generation'])
    || typeof value['state'] !== 'string' || !states.has(value['state'])) throw new Error('扩展任务响应无效')
  return value as Record<string, unknown> & TaskIdentity
}

export function rememberMenuTask(value: unknown, plugin: string, action: string, label: string, generation?: string | number) {
  const task = snapshot(value, plugin, action, generation)
  const { task_id, plugin_id, action_id } = task
  const identity = { task_id, plugin_id, action_id, generation: task.generation }
  if (menuTasks.has(task_id)) throw new Error('扩展任务标识重复')
  menuTasks.set(task_id, { identity, label, snapshot: task, reading: null, stopping: false,
    cancelRequested: task['cancel_requested'] === true, readFailure: '', stopFailure: '',
  })
}

export function canStopMenuTask(task: MenuTask) {
  return menuTaskRunning(task) && task.snapshot['cancellable'] !== false && !task.cancelRequested
}

function acceptTaskSnapshot(task: MenuTask, value: unknown) {
  const { task_id, plugin_id, action_id, generation } = task.identity
  const updated = snapshot(value, plugin_id, action_id, generation)
  if (updated.task_id !== task_id) throw new Error('扩展任务标识不匹配')
  if (!menuTaskRunning(task)) return
  task.snapshot = updated
  task.cancelRequested ||= updated['cancel_requested'] === true
}

function releaseRead(task: MenuTask, controller: AbortController, abort: boolean) {
  if (task.reading?.controller !== controller) return
  clearTimeout(task.reading.timer)
  task.reading = null
  if (abort) controller.abort()
}

export function abortMenuTaskReads() {
  for (const task of menuTasks.values()) {
    if (task.reading) releaseRead(task, task.reading.controller, true)
  }
}

export async function readMenuTask(task: MenuTask) {
  if (task.reading || task.stopping || !menuTaskRunning(task)) return
  task.readFailure = ''
  const controller = new AbortController()
  const ownsRead = () => task.reading?.controller === controller
  const timer = setTimeout(() => {
    if (!ownsRead()) return
    task.readFailure = '读取任务状态超时，请重试。'
    releaseRead(task, controller, true)
  }, readTimeoutMs)
  task.reading = { controller, timer }
  try {
    const response = await extensionRequest('/tasks/' + encodeURIComponent(task.identity.task_id), undefined, 'GET', controller.signal)
    if (ownsRead()) acceptTaskSnapshot(task, response['task'])
  } catch (e) {
    if (ownsRead()) task.readFailure = `读取任务状态失败，请重试。${e instanceof Error ? e.message : String(e)}`
  } finally { releaseRead(task, controller, false) }
}

export async function stopMenuTask(task: MenuTask) {
  if (task.stopping || !canStopMenuTask(task)) return
  task.stopping = true
  task.stopFailure = ''
  if (task.reading) releaseRead(task, task.reading.controller, true)
  try {
    const response = await extensionRequest('/tasks/' + encodeURIComponent(task.identity.task_id) + '/cancel', {})
    acceptTaskSnapshot(task, response['task'])
    task.cancelRequested = true
    task.readFailure = ''
  } catch (e) {
    task.stopFailure = `请求停止失败，请重试。${e instanceof Error ? e.message : String(e)}`
  } finally { task.stopping = false }
}
