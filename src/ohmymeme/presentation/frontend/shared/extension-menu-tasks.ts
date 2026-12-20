import { reactive } from 'vue'
import { extensionRequest, isObject } from './extension-state'
import { BridgeError } from './bridge/errors'

interface TaskIdentity { task_id: string; plugin_id: string; action_id: string; generation: string | number }
export interface MenuTask {
  identity: TaskIdentity
  background: boolean
  label: string
  snapshot: Record<string, unknown>
  reading: { controller: AbortController; timer: ReturnType<typeof setTimeout> } | null
  stopping: boolean
  cancelRequested: boolean
  readFailure: string
  stopFailure: string
}

export interface MenuTaskLogEntry {
  task_id: string | null
  level: 'debug' | 'info' | 'warning' | 'error'
  message: string
}

export interface MenuTaskLogs {
  entries: MenuTaskLogEntry[]
  bytes: number
  dropped: number
}

export const menuTasks = reactive(new Map<string, MenuTask>())
export const menuInvocations = reactive(new Set<string>())
const backgroundStarts = reactive(new Map<string, Omit<TaskIdentity, 'task_id'>>())
const taskRequestTimeoutMs = 5_000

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

export function rememberMenuTask(value: unknown, plugin: string, action: string, label: string, generation?: string | number, background = false) {
  const task = snapshot(value, plugin, action, generation)
  const { task_id, plugin_id, action_id } = task
  const identity = { task_id, plugin_id, action_id, generation: task.generation }
  if (menuTasks.has(task_id)) throw new Error('扩展任务标识重复')
  menuTasks.set(task_id, { identity, label, background, snapshot: task, reading: null, stopping: false,
    cancelRequested: task['cancel_requested'] === true, readFailure: '', stopFailure: '',
  })
}

// 请求前登记未决启动，关闭面板后仍可完成接管。
export async function rememberBackgroundStart(start: () => Promise<unknown>, plugin: string, action: string, label: string, generation: number) {
  const key = JSON.stringify([plugin, action, generation])
  if (backgroundStarts.has(key)) throw new Error('background_start_pending')
  backgroundStarts.set(key, { plugin_id: plugin, action_id: action, generation })
  try {
    const value = await start()
    rememberMenuTask(value, plugin, action, label, generation, true)
    return value
  } finally { backgroundStarts.delete(key) }
}

function matchesBackground(identity: Omit<TaskIdentity, 'task_id'>, plugin: string, generation: number, actions: ReadonlySet<string>) {
  return identity.plugin_id === plugin && identity.generation === generation && actions.has(identity.action_id)
}

export function backgroundTask(id: string, plugin: string, generation: number, actions: ReadonlySet<string>) {
  const task = menuTasks.get(id)
  if (task?.background && matchesBackground(task.identity, plugin, generation, actions)) return task
}

function runningBackgroundTasks(plugin: string, generation: number, actions: ReadonlySet<string>) {
  return [...menuTasks.values()].filter(task => task.background && matchesBackground(task.identity, plugin, generation, actions) && menuTaskRunning(task))
}

export function backgroundSnapshot(plugin: string, generation: number, actions: ReadonlySet<string>) {
  const matches = (identity: Omit<TaskIdentity, 'task_id'>) => matchesBackground(identity, plugin, generation, actions)
  return {
    background_starting: [...backgroundStarts.values()].filter(matches).map(identity => identity.action_id),
    background_tasks: runningBackgroundTasks(plugin, generation, actions).map(task => ({
      ...task.identity, state: task.snapshot['state'], cancellable: task.snapshot['cancellable'] !== false,
      cancel_requested: task.cancelRequested,
    })),
  }
}

export function refreshBackgroundTasks(plugin: string, generation: number, actions: ReadonlySet<string>) {
  for (const task of runningBackgroundTasks(plugin, generation, actions)) void readMenuTask(task)
}

export function canStopMenuTask(task: MenuTask) {
  return menuTaskRunning(task) && task.snapshot['cancellable'] !== false && !task.cancelRequested
}

export function acceptTaskSnapshot(task: MenuTask, value: unknown) {
  const { task_id, plugin_id, action_id, generation } = task.identity
  const updated = snapshot(value, plugin_id, action_id, generation)
  if (updated.task_id !== task_id) throw new Error('扩展任务标识不匹配')
  if (!menuTaskRunning(task)) return
  task.cancelRequested ||= updated['cancel_requested'] === true
  task.snapshot = { ...updated, cancel_requested: task.cancelRequested }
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
  }, taskRequestTimeoutMs)
  task.reading = { controller, timer }
  try {
    const response = await extensionRequest('/tasks/' + encodeURIComponent(task.identity.task_id), undefined, 'GET', controller.signal)
    if (ownsRead()) acceptTaskSnapshot(task, response['task'])
  } catch (e) {
    if (ownsRead()) {
      // 协调器只淘汰已排空的记录，旧任务 ID 不再参与重开接管。
      if (e instanceof BridgeError && e.code === 'not_found') menuTasks.delete(task.identity.task_id)
      else task.readFailure = `读取任务状态失败，请重试。${e instanceof Error ? e.message : String(e)}`
    }
  } finally { releaseRead(task, controller, false) }
}

export async function readMenuTaskLogs(task: MenuTask): Promise<MenuTaskLogs> {
  const response = await extensionRequest('/tasks/' + encodeURIComponent(task.identity.task_id) + '/logs', undefined, 'GET')
  const value = response['logs']
  if (!isObject(value) || !Array.isArray(value['entries'])) throw new Error('扩展任务日志响应无效')
  const entries = value['entries'].filter((entry): entry is MenuTaskLogEntry => isObject(entry)
    && (entry['task_id'] === null || typeof entry['task_id'] === 'string')
    && (entry['level'] === 'debug' || entry['level'] === 'info' || entry['level'] === 'warning' || entry['level'] === 'error')
    && typeof entry['message'] === 'string')
  return {
    entries,
    bytes: typeof value['bytes'] === 'number' ? value['bytes'] : 0,
    dropped: typeof value['dropped'] === 'number' ? value['dropped'] : 0,
  }
}

export async function stopMenuTask(task: MenuTask) {
  if (task.stopping) return
  if (!canStopMenuTask(task)) return task.snapshot
  task.stopping = true
  task.stopFailure = ''
  if (task.reading) releaseRead(task, task.reading.controller, true)
  // 只限制取消回执的等待时间，任务是否退出仍由后续快照决定。
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), taskRequestTimeoutMs)
  try {
    const response = await extensionRequest('/tasks/' + encodeURIComponent(task.identity.task_id) + '/cancel', {}, 'POST', controller.signal)
    acceptTaskSnapshot(task, response['task'])
    if (menuTaskRunning(task) && !task.cancelRequested) throw new Error('宿主尚未接受停止请求')
    task.readFailure = ''
    return task.snapshot
  } catch (e) {
    if (controller.signal.aborted) task.stopFailure = '请求停止超时，请重试。'
    else if (e instanceof BridgeError && e.code === 'not_found') menuTasks.delete(task.identity.task_id)
    else task.stopFailure = `请求停止失败，请重试。${e instanceof Error ? e.message : String(e)}`
  } finally {
    clearTimeout(timer)
    task.stopping = false
  }
}
