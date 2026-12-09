export type Json = null | boolean | number | string | Json[] | { [key: string]: Json }
export type JsonObject = { [key: string]: Json }

export const FRAME_SDK = 3
export const THEME_VERSION = 1

export interface ThemeSnapshot {
  version: 1
  colorScheme: 'light' | 'dark'
  tokens?: Readonly<Record<string, string>>
  reducedMotion?: boolean
}

export interface FrameBackgroundTask {
  task_id: string
  plugin_id: string
  action_id: string
  generation: number
  state: 'pending' | 'running'
  cancellable: boolean
  cancel_requested: boolean
}

export interface FrameBackgroundSnapshot {
  background_tasks: FrameBackgroundTask[]
  background_starting: string[]
}

export interface FrameInit extends FrameBackgroundSnapshot {
  plugin: Record<string, unknown>
  contribution: Record<string, unknown>
  settings: JsonObject
  migration_required: string[]
  actions: { id: string; background?: boolean }[]
  theme: ThemeSnapshot
}

export class FrameError extends Error {}

function record(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function backgroundTask(value: unknown): value is FrameBackgroundTask {
  return record(value) && typeof value.task_id === 'string' && !!value.task_id
    && typeof value.plugin_id === 'string' && typeof value.action_id === 'string'
    && typeof value.generation === 'number' && Number.isSafeInteger(value.generation) && value.generation >= 0
    && (value.state === 'pending' || value.state === 'running')
    && typeof value.cancellable === 'boolean' && typeof value.cancel_requested === 'boolean'
}

function backgroundSnapshot(data: Record<string, unknown>, legacy = false): FrameBackgroundSnapshot | undefined {
  const tasks = legacy && data.background_tasks === undefined ? [] : data.background_tasks
  const starting = legacy && data.background_starting === undefined ? [] : data.background_starting
  if (!Array.isArray(tasks) || !tasks.every(backgroundTask)
    || !Array.isArray(starting) || !starting.every(id => typeof id === 'string' && !!id)) return
  return { background_tasks: tasks, background_starting: starting }
}

function themeSnapshot(value: unknown, legacy = false): ThemeSnapshot | undefined {
  if (!record(value)) return
  const unversioned = legacy && value.version === undefined
  if (value.version !== THEME_VERSION && !unversioned) return
  const colorScheme = value.colorScheme === 'light' ? 'light' : value.colorScheme === 'dark' || unversioned ? 'dark' : undefined
  if (!colorScheme) return
  const tokens: Record<string, string> = {}
  if (record(value.tokens)) {
    for (const [key, token] of Object.entries(value.tokens)) {
      if (/^--(?:(?:gray|blue|red|green|amber)-(?:a)?(?:[1-9]|1[0-2]))$/.test(key)
        && typeof token === 'string' && /^#[\da-f]{6}(?:[\da-f]{2})?$/i.test(token)) tokens[key] = token
    }
  }
  return { version: THEME_VERSION, colorScheme, tokens, reducedMotion: value.reducedMotion === true }
}

export function createFrameClient({ frame = window, timeoutMs = 30_000 }: { frame?: Window; timeoutMs?: number } = {}) {
  const parent = frame.parent
  const pending = new Map<string, { resolve: (value: unknown) => void; reject: (error: Error) => void; timer: number }>()
  const themeListeners = new Set<(theme: ThemeSnapshot) => void>()
  const backgroundListeners = new Set<(background: FrameBackgroundSnapshot) => void>()
  let snapshot: FrameInit | undefined
  let origin: string | undefined
  let closed = false
  let sequence = 0
  const bytes = frame.crypto.getRandomValues(new Uint32Array(4))
  const session = Array.from(bytes, value => value.toString(16).padStart(8, '0')).join('')
  let resolveInit!: (data: FrameInit) => void
  let rejectInit!: (error: Error) => void
  const ready = new Promise<FrameInit>((resolve, reject) => { resolveInit = resolve; rejectInit = reject })
  void ready.catch(() => {})
  const timer = frame.setTimeout(() => close(new FrameError('初始化超时，请关闭后重新打开插件界面。')), timeoutMs)

  function close(error = new FrameError('插件界面已关闭。')) {
    if (closed) return
    closed = true
    frame.clearTimeout(timer)
    frame.removeEventListener('message', receive)
    frame.removeEventListener('pagehide', pagehide)
    rejectInit(error)
    for (const request of pending.values()) {
      frame.clearTimeout(request.timer)
      request.reject(error)
    }
    pending.clear()
    themeListeners.clear()
    backgroundListeners.clear()
  }

  function pagehide() { close() }

  function receive(event: MessageEvent) {
    if (closed || event.source !== parent || !record(event.data) || (origin !== undefined && event.origin !== origin)) return
    const data = event.data
    if (!snapshot) {
      if (data.type === 'error' && data.request_id === undefined) return close(new FrameError(String(data.error ?? '初始化失败')))
      if (data.type !== 'init' || data.sdk !== FRAME_SDK) return
      const theme = themeSnapshot(data.theme, true)
      const background = backgroundSnapshot(data, true)
      if (!record(data.plugin) || !record(data.contribution) || !record(data.settings) || !theme || !background
        || !Array.isArray(data.actions) || !data.actions.every(action => record(action) && typeof action.id === 'string')
        || !Array.isArray(data.migration_required) || !data.migration_required.every(field => typeof field === 'string')) {
        return close(new FrameError('宿主返回的初始化数据无效。'))
      }
      origin = event.origin
      snapshot = { plugin: data.plugin, contribution: data.contribution, settings: data.settings as JsonObject,
        actions: data.actions, migration_required: data.migration_required, theme, ...background }
      frame.clearTimeout(timer)
      resolveInit(snapshot)
      themeListeners.forEach(listener => listener(theme))
      backgroundListeners.forEach(listener => listener(background))
      return
    }
    if (data.type === 'background.tasks' && data.sdk === FRAME_SDK) {
      const background = backgroundSnapshot(data)
      if (background) {
        snapshot = { ...snapshot, ...background }
        backgroundListeners.forEach(listener => listener(background))
      }
      return
    }
    if (data.type === 'theme' && data.sdk === FRAME_SDK) {
      const theme = themeSnapshot(data.theme)
      if (theme) {
        snapshot = { ...snapshot, theme }
        themeListeners.forEach(listener => listener(theme))
      }
      return
    }
    if ((data.type !== 'result' && data.type !== 'error') || typeof data.request_id !== 'string') return
    const request = pending.get(data.request_id)
    if (!request) return
    pending.delete(data.request_id)
    frame.clearTimeout(request.timer)
    if (data.type === 'result') request.resolve(data.result)
    else request.reject(new FrameError(typeof data.error === 'string' ? data.error : '插件操作失败。'))
  }

  function request<T>(type: 'call' | 'task.get' | 'task.cancel', data: Record<string, unknown>): Promise<T> {
    if (closed || !snapshot || !origin) return Promise.reject(new FrameError('插件界面当前不可用。'))
    const targetOrigin = origin === 'null' ? '*' : origin
    const requestId = `${session}:${++sequence}`
    return new Promise((resolve, reject) => {
      const timer = frame.setTimeout(() => {
        pending.delete(requestId)
        reject(new FrameError('插件操作超时，请查看宿主中的任务状态。'))
      }, timeoutMs)
      pending.set(requestId, { resolve: value => resolve(value as T), reject, timer })
      try {
        parent.postMessage({ type, request_id: requestId, ...data }, targetOrigin)
      } catch (error) {
        frame.clearTimeout(timer)
        pending.delete(requestId)
        reject(error)
      }
    })
  }

  frame.addEventListener('message', receive)
  frame.addEventListener('pagehide', pagehide, { once: true })
  if (parent === frame) close(new FrameError('请从 OhMyMeme 打开此插件界面。'))
  else {
    try { parent.postMessage({ type: 'ready', sdk: FRAME_SDK }, '*') }
    catch { close(new FrameError('无法连接宿主。')) }
  }

  return {
    ready, close: () => close(),
    call<T = unknown>(name: string, args: JsonObject = {}) {
      if (!snapshot?.actions.some(action => action.id === name)) return Promise.reject(new FrameError('动作未授权。'))
      return request<T>('call', { name, arguments: args })
    },
    getTask<T = unknown>(taskId: string) { return request<T>('task.get', { task_id: taskId }) },
    cancelTask<T = unknown>(taskId: string) { return request<T>('task.cancel', { task_id: taskId }) },
    onTheme(listener: (theme: ThemeSnapshot) => void) {
      if (!closed) {
        themeListeners.add(listener)
        if (snapshot) listener(snapshot.theme)
      }
      return () => { themeListeners.delete(listener) }
    },
    onBackgroundTasks(listener: (background: FrameBackgroundSnapshot) => void) {
      if (!closed) {
        backgroundListeners.add(listener)
        if (snapshot) {
          const { background_tasks, background_starting } = snapshot
          listener({ background_tasks, background_starting })
        }
      }
      return () => { backgroundListeners.delete(listener) }
    },
  }
}

export type FrameClient = ReturnType<typeof createFrameClient>
