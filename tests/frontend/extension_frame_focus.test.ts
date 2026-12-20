import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick, provide } from 'vue'
import { pluginSyncKey } from '../../src/ohmymeme/presentation/frontend/shared/plugin-sync'
import { useSyncRun } from '../../src/ohmymeme/presentation/frontend/shared/useSyncRun'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ExtensionSlot from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionSlot.vue'
import { createConnectionState, createExtensionState, notifyExtensionsChanged, useExtensionState } from '../../src/ohmymeme/presentation/frontend/shared/extension-state'
import type { ExtensionPlugin } from '../../src/ohmymeme/presentation/frontend/shared/extension-state'
import { menuTasks, rememberMenuTask } from '../../src/ohmymeme/presentation/frontend/shared/extension-menu-tasks'

const id = 'example.unknown'
const syncPolicy = { sync_threads: 4, sync_auto_sync: false, sync_auto_fetch_index: true,
  sync_auto_remove_local: false, sync_remove_local: false, sync_delete_remote: true }
const base = '/api/extensions/' + id
const taskId = 'owned-task'
const taskPath = '/api/extensions/tasks/' + taskId
const wrappers: VueWrapper[] = []
const stubs = {
  Button: defineComponent({ props: ['disabled'], setup: (props, { slots }) => () => h('button', { disabled: props['disabled'] }, slots['default']?.()) }),
  Modal: defineComponent({ props: ['show'], emits: ['update:show'], setup: (props, { slots }) => () => props['show'] ? h('section', { role: 'dialog' }, slots['default']?.()) : null }),
}

// 每次返回独立 JSON 快照，模拟 fetch.json 而非共享可变的服务对象。
function response(data: unknown): { ok: boolean; status: number; json: () => Promise<unknown> } {
  const snapshot: unknown = JSON.parse(JSON.stringify(data))
  return { ok: true, status: 200, json: async () => ({ ok: true, status: 'success', data: snapshot, failures: [] }) }
}
type Reply = ReturnType<typeof response>
function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
function plugin(patch: Partial<ExtensionPlugin> = {}): ExtensionPlugin {
  const result: ExtensionPlugin = {
    id, label: 'Example', version: '1.0', active: 'active-one', generation: 7,
    schema_version: 3, can_use: true, effective_enabled: true, configured_enabled: true,
    available: true, environment_compatible: true, runtime_health: 'untested', pending_restart: false,
    descriptor: {
      actions: [{ id: 'pick', execution: 'request' }, { id: 'listen', execution: 'task' }],
      contributes: [{ id: 'view', point: 'settings.section', label: 'Example view', view: { kind: 'iframe', entry: 'ui/index.html', assets_root: 'ui' }, actions: ['pick', 'listen'] }],
      services: [{ id: 'store', protocol: 'object-store', version: 1 }],
    }, ...patch,
  }
  const renderers: Record<string, string> = { 'import.dialog': 'imports', 'settings.section': 'settings', 'menu.item': 'menus', 'main.toolbar': 'toolbar' }
  if (!patch.point_projection) result.point_projection = { points: result.can_use ? (result.descriptor?.contributes || []).filter(c => !!renderers[c.point]).map(c => ({ ...c, renderer: renderers[c.point]! })) : [], diagnostics: [] }
  return result
}
function task() { return { task_id: taskId, plugin_id: id, action_id: 'listen', generation: 7, state: 'running', cancellable: true, cancel_requested: false } }
function api() {
  const values: {
    snapshot: ExtensionPlugin
    read?: () => Promise<Reply>
    invoke?: (body: Record<string, unknown>) => Promise<Reply>
  } = { snapshot: plugin() }
  const fetcher = vi.fn(async (url: string, options?: RequestInit): Promise<Reply> => {
    if (url === '/api/extensions') return values.read ? values.read() : response({ api_version: 3, plugins: [values.snapshot] })
    if (url === base + '/settings') return response({ ok: true, values: {}, migration_required: ['profile.path'] })
    if (url === base + '/invoke') {
      const body = JSON.parse(String(options?.body)) as Record<string, unknown>
      return values.invoke ? values.invoke(body) : response({ ok: true, result: body['action'] === 'listen' ? task() : { path: 'chosen-file' } })
    }
    if (url === taskPath || url === taskPath + '/cancel') return response({ ok: true, task: task() })
    if (url === '/api/extensions/connections') return response({ ok: true,
      selected: { plugin_id: id, service_id: 'store', arguments: {} },
      connections: [{ plugin_id: id, service_id: 'store', generation: 7, policy: syncPolicy, label: 'Store', can_use: true, reason: '' }],
    })
    throw new Error('unexpected endpoint ' + url)
  })
  vi.stubGlobal('fetch', fetcher)
  return { values, fetcher }
}
function mounted(attachTo?: HTMLElement) {
  let state!: ReturnType<typeof createExtensionState>
  const Harness = defineComponent({ setup() {
    state = useExtensionState()
    return () => h(ExtensionSlot, { slot: 'settings' })
  } })
  const wrapper = mount(Harness, { ...(attachTo ? { attachTo } : {}), global: { stubs } })
  wrappers.push(wrapper)
  return { wrapper, state }
}
function send(source: Window, data: unknown) { window.dispatchEvent(new MessageEvent('message', { source, origin: 'null', data })) }
async function opened(wrapper: VueWrapper, ready = true) {
  await flushPromises()
  await wrapper.get('button.import-row').trigger('click')
  await flushPromises()
  const iframe = wrapper.get('iframe').element as HTMLIFrameElement
  const source = { postMessage: vi.fn() } as unknown as Window
  Object.defineProperty(iframe, 'contentWindow', { configurable: true, value: source })
  if (ready) { send(source, { type: 'ready', sdk: 3 }); await flushPromises() }
  const post = vi.mocked(source.postMessage)
  return { iframe, source, post }
}
async function start(source: Window) { send(source, { type: 'call', request_id: 'start', name: 'listen' }); await flushPromises() }
function replies(post: ReturnType<typeof vi.mocked<Window['postMessage']>>, requestId: string) {
  return post.mock.calls.filter(call => (call[0] as { request_id?: string }).request_id === requestId)
}

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount())
  menuTasks.clear()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('posts a versioned theme to the active iframe and stops theme updates when it closes', async () => {
  const root = document.documentElement
  const original = root.getAttribute('style')
  const motion = Object.assign(new EventTarget(), { matches: false })
  vi.stubGlobal('matchMedia', () => motion)
  api()
  const { wrapper } = mounted()
  try {
    root.style.colorScheme = 'dark'
    root.style.setProperty('--blue-9', '#123456')
    const { post } = await opened(wrapper)
    expect(post.mock.calls[0]?.[0]).toMatchObject({ type: 'init', theme: {
      version: 1, colorScheme: 'dark', tokens: { '--blue-9': '#123456' }, reducedMotion: false,
      colors: { '--blue-9': '#123456' },
    } })
    root.style.colorScheme = 'light'
    await flushPromises()
    expect(post.mock.lastCall?.[0]).toMatchObject({ type: 'theme', sdk: 3, theme: { colorScheme: 'light' } })
    motion.matches = true
    motion.dispatchEvent(new Event('change'))
    expect(post.mock.lastCall?.[0]).toMatchObject({ type: 'theme', theme: { reducedMotion: true } })
    await wrapper.findAll('button').find(button => button.text() === '关闭')!.trigger('click')
    const updates = post.mock.calls.length
    root.style.colorScheme = 'dark'
    await flushPromises()
    expect(post.mock.calls).toHaveLength(updates)
  } finally {
    if (original === null) root.removeAttribute('style')
    else root.setAttribute('style', original)
  }
})

describe('插件同步操作', () => {
  async function syncFrame() {
    const { fetcher } = api()
    const call = vi.fn(async (name: string, ..._args: (string | boolean)[]) => name === 'sync_preview'
      ? { direction: 'push', approval: 'scoped', delete_count: 0, replace_count: 0 }
      : { outcome: 'completed', uploaded: 1 })
    const run = useSyncRun(call, () => ({ show_upload_progress: false }))
    const wrapper = mount(defineComponent({ setup() {
      const connections = createConnectionState(useExtensionState())
      provide(pluginSyncKey, { connections, run })
      void connections.refresh()
      return () => h(ExtensionSlot, { slot: 'settings' })
    } }), { global: { stubs } })
    wrappers.push(wrapper)
    const frame = await opened(wrapper)
    const request = async (operation: string, extra = {}) => {
      send(frame.source, { type: 'sync.request', request_id: operation, service_id: 'store', operation, ...extra })
      await flushPromises()
    }
    return { ...frame, wrapper, request, run, call, fetcher }
  }

  it('binds a transfer to its own service, with host confirmation even when there are no deletions', async () => {
    const { post, request, run, call } = await syncFrame()
    expect(post.mock.calls[0]?.[0]).toMatchObject({ sync_services: [{ service_id: 'store', policy: syncPolicy }] })
    await request('push', { service_id: 'not-declared' })
    expect(call).not.toHaveBeenCalled()
    await request('push', { plugin_id: 'ignored', approved: true })
    const key = JSON.stringify([id, 'store'])
    expect(call.mock.calls).toEqual([['sync_preview', 'push', true, key]])
    run.confirm(true)
    await flushPromises()
    expect(call.mock.calls[1]).toEqual(['sync_push', true, 'scoped', key])
    expect(run.view.doneTitle).toBe('上传完成')
  })

  it('only submits the policy for the authenticated frame after a host confirmation', async () => {
    const { wrapper, request, fetcher } = await syncFrame()
    const policy = { ...syncPolicy, sync_auto_sync: true }
    await request('save', { policy })
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/policy'))).toBe(false)
    fetcher.mockResolvedValueOnce(response({ ok: true, policy }))
    await wrapper.findAll('button').find(button => button.text() === '确认保存')!.trigger('click')
    await flushPromises()
    const save = fetcher.mock.calls.find(([url]) => url.endsWith('/policy'))
    expect(JSON.parse(String(save?.[1]?.body))).toEqual({ plugin_id: id, service_id: 'store', expected_generation: 7, policy })
  })

  it('keeps orphan approval in the host and shows the file list before deletion', async () => {
    const { wrapper, request, post } = await syncFrame()
    const orphans = vi.fn(async (remove: boolean) => ({ ok: true, status: 'success', failures: [], data: remove
      ? { removed: 1 } : { orphans: ['old.png'], approval: 'secret-approval' } }))
    vi.stubGlobal('pywebview', { api: { get_remote_orphans: orphans } })
    await request('cleanup', { approval: 'ignored' })
    expect(wrapper.text()).toContain('old.png')
    expect(orphans).toHaveBeenCalledTimes(1)
    await wrapper.findAll('button').find(button => button.text() === '确认删除')!.trigger('click')
    await flushPromises()
    const key = JSON.stringify([id, 'store'])
    expect(orphans.mock.calls).toEqual([[false, null, key], [true, 'secret-approval', key]])
    expect(JSON.stringify(post.mock.calls)).not.toContain('secret-approval')
  })
})

describe('只读快照与显式撤销的区别', () => {
  it('keeps in-flight and remounted consumers revoked until every mutation token settles', async () => {
    const f = api()
    const { wrapper, state } = mounted()
    const frame = await opened(wrapper)
    const old = deferred<Reply>()
    f.values.read = () => old.promise
    const stale = state.refresh()
    const first = state.beginMutation()
    const second = state.beginMutation()
    await flushPromises()
    expect(wrapper.find('iframe').exists()).toBe(false)
    const count = f.fetcher.mock.calls.filter(([url]) => url === '/api/extensions').length
    wrappers.pop()!.unmount()
    const remounted = mounted()
    window.dispatchEvent(new Event('focus'))
    notifyExtensionsChanged()
    old.resolve(response({ api_version: 3, plugins: [plugin({ label: 'Stale' })] }))
    await stale
    await flushPromises()
    expect(f.fetcher.mock.calls.filter(([url]) => url === '/api/extensions')).toHaveLength(count)
    expect(remounted.wrapper.find('button.import-row').exists()).toBe(false)
    expect(frame.post.mock.calls).toHaveLength(1)
    expect(first()).toBe(false)
    expect(first()).toBe(false)
    await state.refresh()
    expect(state.canUse(state.plugins.value[0]!)).toBe(false)
    expect(second()).toBe(true)
    delete f.values.read
    f.values.snapshot = plugin({ generation: 8 })
    notifyExtensionsChanged()
    await flushPromises()
    expect(f.fetcher.mock.calls.filter(([url]) => url === '/api/extensions')).toHaveLength(count + 1)
    expect(state.plugins.value[0]?.generation).toBe(8)
    expect(remounted.wrapper.find('button.import-row').exists()).toBe(true)
  })

  it('retains the same authority object while updating health/label/configured metadata', async () => {
    const f = api()
    const state = createExtensionState()
    await state.refresh()
    const before = state.plugins.value[0]!
    const revision = state.revision.value
    f.values.snapshot = plugin({ runtime_health: 'ready', configured_enabled: false, pending_restart: true, label: 'Updated' })
    // JSON 对象键序改变不等于 descriptor 实际改变。
    const descriptor = f.values.snapshot.descriptor!
    f.values.snapshot.descriptor = { services: descriptor.services!, contributes: descriptor.contributes, actions: descriptor.actions }
    const refreshing = state.refresh()
    expect(state.canUse(before)).toBe(false)
    expect(state.revision.value).toBe(revision)
    await refreshing
    expect(state.plugins.value[0]).toBe(before)
    expect(state.canUse(before)).toBe(true)
    expect(before.runtime_health).toBe('ready')
    expect(before.label).toBe('Updated')
    expect(before.pending_restart).toBe(true)
    expect(state.revision.value).toBe(revision)
  })

  it('waits for the newest refresh without being stranded on a superseded HTTP request', async () => {
    const f = api()
    const state = createExtensionState()
    await state.refresh()
    const before = state.plugins.value[0]!
    const old = deferred<Reply>()
    f.values.read = () => old.promise
    const stale = state.refresh()
    const waiting = state.waitForRefresh()
    delete f.values.read
    await state.refresh()
    await waiting
    expect(state.canUse(before)).toBe(true)
    old.resolve(response({ api_version: 3, plugins: [plugin({ generation: 99 })] }))
    await stale
    expect(state.plugins.value[0]).toBe(before)
    expect(before.generation).toBe(7)
  })

  it('explicit revoke wakes waiters but never pretends an unfinished transaction is usable', async () => {
    const f = api()
    const state = createExtensionState()
    await state.refresh()
    const old = deferred<Reply>()
    f.values.read = () => old.promise
    const stale = state.refresh()
    const waiting = state.waitForRefresh()
    const revision = state.revision.value
    state.revoke()
    await waiting
    await state.waitForRefresh()
    expect(state.loading.value).toBe(true)
    expect(state.canUse(state.plugins.value[0]!)).toBe(false)
    expect(state.revision.value).toBe(revision + 1)
    old.resolve(response({ api_version: 3, plugins: [plugin()] }))
    await stale
    expect(state.loading.value).toBe(true)
  })
})

describe('握手等待与菜单任务', () => {
  it('adopts a late background start across actual iframe removal and lets the new window retry stop', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const f = api()
    const descriptor = f.values.snapshot.descriptor!
    descriptor.actions[1]!.background = true
    descriptor.actions.push({ id: 'private', execution: 'task' }, { id: 'other', execution: 'task', background: true })
    descriptor.contributes[0]!.actions!.push('private')
    const launching = deferred<Reply>()
    const saving = deferred<Reply>()
    const privateTask = { ...task(), task_id: 'private-task', action_id: 'private' }
    const privateCancelPath = '/api/extensions/tasks/private-task/cancel'
    f.values.invoke = body => {
      if (body['action'] === 'private') return Promise.resolve(response({ result: privateTask }))
      if (body['action'] === 'pick') return saving.promise
      expect(body['expected_generation']).toBe(7)
      return launching.promise
    }
    const baseFetch = f.fetcher.getMockImplementation()!
    const richTask = { ...task(), progress: { details: 'private progress' }, result: { credentials: 'private result' } }
    let cancelled = false
    let stopFails = true
    f.fetcher.mockImplementation((url, options) => {
      if (url === taskPath) return Promise.resolve(response({ task: cancelled ? { ...task(), state: 'cancelled', cancel_requested: true } : richTask }))
      if (url === privateCancelPath) return Promise.resolve(response({ task: { ...privateTask, cancel_requested: true } }))
      if (url === taskPath + '/cancel') {
        if (stopFails) return Promise.reject(new Error('temporary failure'))
        cancelled = true
        return Promise.resolve(response({ task: { ...task(), cancel_requested: true } }))
      }
      return baseFetch(url, options)
    })
    rememberMenuTask({ ...task(), task_id: 'other-plugin', plugin_id: 'example.other' }, 'example.other', 'listen', '另一个插件', 7, true)
    rememberMenuTask({ ...task(), task_id: 'old-generation', generation: 6 }, id, 'listen', '旧代次', 6, true)
    rememberMenuTask({ ...task(), task_id: 'other-contribution', action_id: 'other' }, id, 'other', '其他贡献', 7, true)
    const { wrapper } = mounted(document.body)
    await flushPromises()
    async function connect() {
      await wrapper.get('button.import-row').trigger('click')
      await flushPromises()
      const iframe = wrapper.get('iframe').element as HTMLIFrameElement
      const source = iframe.contentWindow!
      const post = vi.spyOn(source, 'postMessage')
      send(source, { type: 'ready', sdk: 3 })
      await flushPromises()
      return { iframe, source, post }
    }
    const close = () => wrapper.findAll('button').find(button => button.text() === '关闭')!.trigger('click')
    const old = await connect()
    send(old.source, { type: 'call', request_id: 'save', name: 'pick' })
    await vi.advanceTimersByTimeAsync(6_000)
    saving.resolve(response({ result: {} }))
    await flushPromises()
    expect(replies(old.post, 'save')).toHaveLength(1)
    send(old.source, { type: 'call', request_id: 'private', name: 'private' })
    send(old.source, { type: 'call', request_id: 'pending', name: 'listen', arguments: { secret: 'never in init' } })
    await flushPromises()
    const invokes = () => f.fetcher.mock.calls.filter(([url]) => url === base + '/invoke')
    expect(invokes()).toHaveLength(3)
    await close()
    expect(old.iframe.isConnected).toBe(false)
    expect(f.fetcher.mock.calls.filter(([url]) => url === privateCancelPath)).toHaveLength(1)
    const fresh = await connect()
    expect(fresh.iframe.isConnected).toBe(true)
    expect(fresh.source === old.source).toBe(false)
    expect(fresh.post).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ type: 'init', background_tasks: [], background_starting: ['listen'] }), '*')
    send(fresh.source, { type: 'call', name: 'listen', request_id: 'duplicate' })
    await flushPromises()
    expect(invokes()).toHaveLength(3)
    expect(fresh.post).toHaveBeenLastCalledWith({ type: 'error', request_id: 'duplicate', error: 'background_start_pending' }, '*')
    await vi.advanceTimersByTimeAsync(31_000)
    expect(fresh.iframe.isConnected).toBe(true)
    launching.resolve(response({ result: richTask }))
    await flushPromises()
    expect(replies(old.post, 'pending')).toHaveLength(0)
    expect(fresh.post).toHaveBeenLastCalledWith({ type: 'background.tasks', sdk: 3, background_starting: [], background_tasks: [task()] }, '*')
    expect(JSON.stringify(fresh.post.mock.calls)).not.toMatch(/never in init|private progress|private result/)
    send(fresh.source, { type: 'task.get', request_id: 'running', task_id: taskId })
    await flushPromises()
    expect(fresh.post).toHaveBeenLastCalledWith({ type: 'result', request_id: 'running', result: richTask }, '*')
    expect(f.fetcher.mock.calls.some(([url]) => url === taskPath + '/cancel')).toBe(false)
    send(old.source, { type: 'task.cancel', request_id: 'stale', task_id: taskId })
    for (const forbidden of [privateTask.task_id, 'other-plugin', 'old-generation', 'other-contribution']) {
      send(fresh.source, { type: 'task.cancel', request_id: forbidden, task_id: forbidden })
      expect(fresh.post).toHaveBeenLastCalledWith({ type: 'error', request_id: forbidden, error: 'task_not_owned' }, '*')
    }
    expect(f.fetcher.mock.calls.filter(([url]) => url.endsWith('/cancel'))).toHaveLength(1)
    send(fresh.source, { type: 'task.cancel', request_id: 'try-stop', task_id: taskId })
    await flushPromises()
    expect(menuTasks.get(taskId)?.cancelRequested).toBe(false)
    expect(fresh.post).toHaveBeenLastCalledWith({ type: 'error', request_id: 'try-stop', error: 'task_cancel_failed' }, '*')
    stopFails = false
    send(fresh.source, { type: 'task.cancel', request_id: 'retry-stop', task_id: taskId })
    await flushPromises()
    expect(fresh.post).toHaveBeenLastCalledWith({ type: 'result', request_id: 'retry-stop', result: { ...task(), cancel_requested: true } }, '*')
    await close()
    const previousFetch = f.fetcher.getMockImplementation()!
    rememberMenuTask({ ...task(), task_id: 'pruned' }, id, 'listen', '已淘汰任务', 7, true)
    f.fetcher.mockImplementation((url, options) => url.endsWith('/tasks/pruned')
      ? Promise.resolve({ ok: false, status: 404, json: async () => ({ ok: false, status: 'error', error: {
        code: 'not_found', message: 'Missing', retryable: false, details: {},
      } }) })
      : previousFetch(url, options))
    const finalFrame = await connect()
    expect(finalFrame.post).toHaveBeenLastCalledWith({ type: 'background.tasks', sdk: 3, background_starting: [], background_tasks: [] }, '*')
    expect(menuTasks.get(taskId)?.snapshot['state']).toBe('cancelled')
    send(finalFrame.source, { type: 'task.get', request_id: 'terminal', task_id: taskId })
    await flushPromises()
    expect(finalFrame.post).toHaveBeenLastCalledWith({ type: 'result', request_id: 'terminal', result: { ...task(), state: 'cancelled', cancel_requested: true } }, '*')
    // jsdom 的 postMessage 不强制结构化克隆，逐条复核真实发送的消息。
    for (const [message] of [...fresh.post.mock.calls, ...finalFrame.post.mock.calls]) {
      expect(() => structuredClone(message)).not.toThrow()
    }
    expect(menuTasks.has('pruned')).toBe(false)
  })

  it('clears rejected starts after reopening and keeps superseded starts out of the new generation', async () => {
    const f = api()
    const declaration = plugin().descriptor!
    declaration.actions[1]!.background = true
    f.values.snapshot = plugin({ descriptor: declaration })
    const { wrapper, state } = mounted()
    const initial = await opened(wrapper)
    const denied = deferred<Reply>()
    f.values.invoke = () => denied.promise
    await start(initial.source)
    const reopened = await opened(wrapper)
    expect(reopened.post).toHaveBeenLastCalledWith(expect.objectContaining({ type: 'init', background_starting: ['listen'] }), '*')
    denied.resolve({ ok: false, status: 400, json: async () => ({ ok: false, status: 'error', error: {
      code: 'invalid_request', message: 'Cancelled', retryable: false, details: {},
    } }) })
    await flushPromises()
    expect(reopened.post).toHaveBeenLastCalledWith({ type: 'background.tasks', sdk: 3, background_starting: [], background_tasks: [] }, '*')
    const obsolete = deferred<Reply>()
    f.values.invoke = () => obsolete.promise
    await start(reopened.source)
    f.values.snapshot = plugin({ descriptor: declaration, generation: 8 })
    await state.refresh()
    const fresh = await opened(wrapper)
    expect(fresh.post).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ type: 'init', background_starting: [], background_tasks: [] }), '*')
    obsolete.resolve(response({ result: task() }))
    await flushPromises()
    expect(fresh.post).toHaveBeenCalledTimes(1)
    send(fresh.source, { type: 'task.cancel', request_id: 'obsolete', task_id: taskId })
    expect(fresh.post).toHaveBeenLastCalledWith({ type: 'error', request_id: 'obsolete', error: 'task_not_owned' }, '*')
  })

  it('pins iframe calls to the handshake generation after the host replaces an action with the same ID', async () => {
    const f = api()
    const { wrapper } = mounted()
    const old = await opened(wrapper)
    expect(old.post).toHaveBeenCalledWith(expect.objectContaining({ type: 'init', plugin: expect.objectContaining({ generation: 7 }) }), '*')
    f.values.snapshot = plugin({ generation: 8, version: '2.0', active: 'active-two' })
    const starts: number[] = []
    f.values.invoke = async body => {
      if (body['expected_generation'] !== f.values.snapshot.generation) {
        return { ok: false, status: 409, json: async () => ({ ok: false, status: 'error', error: {
          code: 'stale_generation', message: 'Extension request failed', retryable: true, details: {},
        } }) }
      }
      starts.push(Number(body['expected_generation']))
      return response({ result: { ...task(), generation: 8 } })
    }
    send(old.source, { type: 'call', name: 'listen', request_id: 'old-listen', generation: 8, expected_generation: 8 })
    await flushPromises()
    expect(old.post).toHaveBeenLastCalledWith({ type: 'error', request_id: 'old-listen', error: 'stale_generation' }, '*')
    const invokes = () => f.fetcher.mock.calls.filter(([url]) => url === base + '/invoke')
    expect(JSON.parse(String(invokes()[0]?.[1]?.body))).toEqual({ action: 'listen', arguments: {}, expected_generation: 7 })
    expect(starts).toEqual([])
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(wrapper.text()).toContain('请重新打开扩展界面')
    send(old.source, { type: 'call', name: 'listen', request_id: 'late-listen' })
    await flushPromises()
    expect(invokes()).toHaveLength(1)
    const fresh = await opened(wrapper)
    send(fresh.source, { type: 'call', name: 'listen', request_id: 'fresh-listen', expected_generation: 7 })
    await flushPromises()
    expect(starts).toEqual([8])
    expect(fresh.post).toHaveBeenLastCalledWith(expect.objectContaining({ type: 'result', request_id: 'fresh-listen' }), '*')
  })

  it('sends the generation shown at click time and never retries a stale action automatically', async () => {
    const f = api()
    const action = { id: 'listen', execution: 'task' as const, input_schema: { type: 'object' } }
    const contribution = { id: 'menu', point: 'menu.item', label: '监听任务', action: action.id }
    const projection = { points: [{ ...contribution, renderer: 'menus', execution: 'task' as const }], diagnostics: [] }
    f.values.snapshot = plugin({ descriptor: { actions: [action], contributes: [contribution] }, point_projection: projection })
    f.values.invoke = async body => {
      // 模拟 HTTP 到达 host 准入前代次已切换。
      f.values.snapshot = { ...f.values.snapshot, generation: 8, descriptor: { actions: [], contributes: [] }, point_projection: { points: [], diagnostics: [] } }
      expect(body).toEqual({ action: 'listen', arguments: {}, expected_generation: 7 })
      return { ok: false, status: 409, json: async () => ({ ok: false, status: 'error', error: {
        code: 'stale_generation', message: 'Extension request failed', retryable: true, details: {},
      } }) }
    }
    const launcher = mount(ExtensionSlot, { props: { slot: 'menus' }, global: { stubs } })
    wrappers.push(launcher)
    await flushPromises()
    await launcher.get('button.import-row').trigger('click')
    await flushPromises()
    expect(launcher.text()).toContain('插件版本或运行环境已变化')
    expect(launcher.find('button.import-row').exists()).toBe(false)
    expect(f.fetcher.mock.calls.filter(([url]) => url.endsWith('/invoke'))).toHaveLength(1)
    expect(menuTasks.size).toBe(0)
  })

  it('polls other tasks and sends stop while a GET is stuck, aborting old reads and ignoring late replies', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const f = api()
    const stuck = deferred<Reply>()
    const stopping = deferred<Reply>()
    const other = { ...task(), task_id: 'another-task' }
    const anotherPath = '/api/extensions/tasks/' + other.task_id
    rememberMenuTask(task(), id, 'listen', '缓慢任务', 7)
    rememberMenuTask(other, id, 'listen', '第二任务', 7)
    let otherReads = 0
    let slowSignal: AbortSignal | null | undefined
    const baseFetch = f.fetcher.getMockImplementation()!
    f.fetcher.mockImplementation((url, options) => {
      if (url === taskPath + '/cancel') return stopping.promise
      if (url === taskPath) { slowSignal = options?.signal; return stuck.promise }
      if (url === anotherPath) {
        otherReads++
        if (otherReads > 2) return new Promise<Reply>(() => {})
        return Promise.resolve(response({ task: { ...other, progress: { done: otherReads } } }))
      }
      return baseFetch(url, options)
    })
    const observer = mount(ExtensionSlot, { props: { slot: 'menus', menuOnly: true }, global: { stubs } })
    wrappers.push(observer)
    observer.vm.openTasks()
    await flushPromises()
    await vi.advanceTimersByTimeAsync(800)
    expect(otherReads).toBe(2)
    expect(slowSignal?.aborted).toBe(false)
    const stop = observer.findAll('button').find(button => button.text() === '停止任务')!.element as HTMLButtonElement
    stop.click()
    stop.click()
    expect(slowSignal?.aborted).toBe(true)
    expect(f.fetcher.mock.calls.filter(([url]) => url === taskPath + '/cancel')).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(800)
    expect(otherReads).toBe(3)
    stopping.resolve(response({ task: { ...task(), state: 'cancelled', cancel_requested: true } }))
    await flushPromises()
    stuck.resolve(response({ task: { ...task(), progress: { done: 99 } } }))
    await flushPromises()
    expect(menuTasks.get(taskId)?.snapshot['state']).toBe('cancelled')
    expect(observer.text()).not.toContain('"done": 99')
    const otherSignal = f.fetcher.mock.calls.filter(([url]) => url === anotherPath).at(-1)?.[1]?.signal
    await vi.advanceTimersByTimeAsync(5_000)
    expect(otherSignal?.aborted).toBe(true)
    expect(observer.text()).toContain('读取任务状态超时')
    expect(menuTasks.get(other.task_id)?.reading).toBeNull()
    expect(vi.getTimerCount()).toBe(0)
    await observer.findAll('button').find(button => button.text() === '刷新任务')!.trigger('click')
    await flushPromises()
    const pendingSignal = f.fetcher.mock.calls.filter(([url]) => url === anotherPath).at(-1)?.[1]?.signal
    wrappers.pop()!.unmount()
    expect(pendingSignal?.aborted).toBe(true)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('times out a frame that never sends ready and accepts only the retried SDK3 handshake', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    api()
    const { wrapper } = mounted()
    const first = await opened(wrapper, false)
    expect(wrapper.text()).toContain('正在初始化扩展界面')
    await vi.advanceTimersByTimeAsync(119_999)
    expect(wrapper.find('iframe').exists()).toBe(true)
    await vi.advanceTimersByTimeAsync(1)
    expect(wrapper.get('[role=alert]').text()).toContain('加载超时')
    expect(wrapper.find('iframe').exists()).toBe(false)
    send(first.source, { type: 'ready', sdk: 3 })
    expect(first.post).not.toHaveBeenCalled()
    await wrapper.get('[role=alert] button').trigger('click')
    await flushPromises()
    const retried = wrapper.get('iframe')
    const target = { postMessage: vi.fn() } as unknown as Window
    Object.defineProperty(retried.element, 'contentWindow', { configurable: true, value: target })
    send(target, { type: 'ready', sdk: 2 })
    send(target, { type: 'ready', sdk: 3 })
    await flushPromises()
    expect(target.postMessage).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ type: 'init', sdk: 3 }), '*')
    expect(vi.getTimerCount()).toBe(0)
    expect(wrapper.find('[role=alert]').exists()).toBe(false)
  })

  it('clears the handshake deadline on iframe load error, re-open, revocation and unmount', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    api()
    const { wrapper, state } = mounted()
    await opened(wrapper, false)
    await wrapper.get('iframe').trigger('error')
    expect(wrapper.get('[role=alert]').text()).toContain('界面加载失败')
    expect(vi.getTimerCount()).toBe(0)
    await wrapper.get('[role=alert] button').trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(10_000)
    await wrapper.get('[title="重新加载扩展界面"]').trigger('click')
    await flushPromises()
    expect(vi.getTimerCount()).toBe(2)
    state.revoke()
    await flushPromises()
    expect(vi.getTimerCount()).toBe(0)
    await state.refresh()
    await opened(wrapper, false)
    wrappers.pop()!.unmount()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('retains menu task identity after the launch view unmounts and reopens progress and stop', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const f = api()
    const action = { id: 'listen', execution: 'task' as const, input_schema: { type: ['object', 'null'], enum: [{}], minProperties: 0 } }
    const contribution = { id: 'listen-menu', point: 'menu.item', label: '监听任务', action: action.id }
    f.values.snapshot = plugin({ descriptor: { actions: [action], contributes: [contribution] },
      point_projection: { points: [{ ...contribution, renderer: 'menus', execution: 'task' }], diagnostics: [] },
    })
    const launching = deferred<Reply>()
    f.values.invoke = () => launching.promise
    const launcher = mount(ExtensionSlot, { props: { slot: 'menus' }, global: { stubs } })
    await flushPromises()
    await launcher.get('button.import-row').trigger('click')
    launcher.unmount()
    launching.resolve(response({ result: task() }))
    await flushPromises()
    const observer = mount(ExtensionSlot, { props: { slot: 'menus', menuOnly: true }, global: { stubs } })
    wrappers.push(observer)
    let cancelled = false
    let wrongGeneration = true
    const baseFetch = f.fetcher.getMockImplementation()!
    f.fetcher.mockImplementation((url, options) => {
      if (url === taskPath + '/cancel') {
        cancelled = true
        return Promise.resolve(response({ task: { ...task(), cancel_requested: true } }))
      }
      if (url === taskPath) return Promise.resolve(response({ task: { ...task(), generation: wrongGeneration ? 8 : 7, state: cancelled ? 'cancelled' : 'running', progress: { done: 3 } } }))
      return baseFetch(url, options)
    })
    observer.vm.openTasks()
    await flushPromises()
    expect(observer.get('[role=alert]').text()).toContain('扩展任务响应无效')
    expect(observer.text()).not.toContain('"done": 3')
    wrongGeneration = false
    await observer.findAll('button').find(button => button.text() === '刷新任务')!.trigger('click')
    await flushPromises()
    expect(observer.text()).toContain('运行中')
    expect(observer.text()).toContain('done：3')
    observer.findAllComponents(stubs.Modal).at(-1)!.vm.$emit('update:show', false)
    await flushPromises()
    expect(f.fetcher.mock.calls.filter(([url]) => url.endsWith('/cancel'))).toHaveLength(0)
    expect(vi.getTimerCount()).toBe(0)
    observer.vm.openTasks()
    await flushPromises()
    await observer.findAll('button').find(button => button.text() === '停止任务')!.trigger('click')
    await flushPromises()
    expect(observer.text()).toContain('已请求停止，等待任务退出')
    await vi.advanceTimersByTimeAsync(800)
    expect(observer.text()).toContain('已停止')
    expect(observer.findAll('button').some(button => button.text() === '停止任务')).toBe(false)
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe('原生对话框返回与 Frame focus', () => {
  it('revokes queued calls on reload and honours close during refresh', async () => {
    const f = api()
    const { wrapper } = mounted()
    const { source } = await opened(wrapper)
    const refresh = deferred<Reply>()
    f.values.read = () => refresh.promise
    window.dispatchEvent(new Event('focus'))
    send(source, { type: 'call', request_id: 'queued', name: 'pick' })
    await wrapper.get('[title="重新加载扩展界面"]').trigger('click')
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(wrapper.text()).toContain('正在检查插件状态')
    await wrapper.get('.frame-actions button').trigger('click')
    refresh.resolve(response({ api_version: 3, plugins: [plugin()] }))
    await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(f.fetcher.mock.calls.filter(([path]) => path === base + '/settings')).toHaveLength(1)
    expect(f.fetcher.mock.calls.some(([path]) => path === base + '/invoke')).toBe(false)
  })

  it('times out a stalled refresh and retries with a fresh catalog', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const f = api()
    const { wrapper } = mounted()
    await opened(wrapper)
    const stalled = deferred<Reply>()
    f.values.read = () => stalled.promise
    window.dispatchEvent(new Event('focus'))
    await wrapper.get('[title="重新加载扩展界面"]').trigger('click')
    await vi.advanceTimersByTimeAsync(120000)
    expect(wrapper.get('[role="alert"]').text()).toContain('加载超时')
    delete f.values.read
    await wrapper.get('[role="alert"] button').trigger('click')
    await flushPromises()
    const frame = wrapper.get('iframe').element
    stalled.resolve(response({ api_version: 3, plugins: [] }))
    await flushPromises()
    expect(wrapper.get('iframe').element).toBe(frame)
  })

  it('expires a silent frame and waits for focus refresh before retrying', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const f = api()
    const { wrapper } = mounted()
    const { source, post } = await opened(wrapper, false)
    await vi.advanceTimersByTimeAsync(10000)
    expect(wrapper.text()).toContain('加载时间较长')
    await vi.advanceTimersByTimeAsync(110000)
    expect(wrapper.get('[role="alert"]').text()).toContain('加载超时')
    expect(wrapper.find('iframe').exists()).toBe(false)
    const refresh = deferred<Reply>()
    f.values.read = () => refresh.promise
    window.dispatchEvent(new Event('focus'))
    await wrapper.get('[role="alert"] button').trigger('click')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
    refresh.resolve(response({ api_version: 3, plugins: [plugin()] }))
    await flushPromises()
    expect(wrapper.get('iframe').attributes('sandbox')).toBe('allow-scripts')
    send(source, { type: 'ready', sdk: 3 })
    await flushPromises()
    expect(post).not.toHaveBeenCalled()
    expect(wrapper.get('.frame-body').attributes('aria-busy')).toBe('true')
  })

  it('delivers the pending pick result after an unchanged focus refresh without closing the iframe', async () => {
    const f = api()
    const { wrapper, state } = mounted()
    const frame = await opened(wrapper)
    const picked = deferred<Reply>()
    f.values.invoke = () => picked.promise
    send(frame.source, { type: 'call', request_id: 'pick-one', name: 'pick' })
    await flushPromises()
    const read = deferred<Reply>()
    f.values.read = () => read.promise
    const revision = state.revision.value
    window.dispatchEvent(new Event('focus'))
    expect(state.canUse(state.plugins.value[0]!)).toBe(false)
    picked.resolve(response({ ok: true, result: { path: 'chosen-file' } }))
    await flushPromises()
    expect(replies(frame.post, 'pick-one')).toHaveLength(0)
    expect(wrapper.get('iframe').element).toBe(frame.iframe)
    read.resolve(response({ api_version: 3, plugins: [plugin({ runtime_health: 'ready' })] }))
    await flushPromises()
    expect(wrapper.get('iframe').element).toBe(frame.iframe)
    expect(frame.post).toHaveBeenLastCalledWith({ type: 'result', request_id: 'pick-one', result: { path: 'chosen-file' } }, '*')
    expect(state.revision.value).toBe(revision)
    expect(f.fetcher.mock.calls.some(([url]) => url.endsWith('/cancel'))).toBe(false)
  })

  it('keeps a long-lived task on focus/visibility and metadata-only updates', async () => {
    const f = api()
    const { wrapper } = mounted()
    const frame = await opened(wrapper)
    await start(frame.source)
    f.values.snapshot = plugin({ runtime_health: 'ready', configured_enabled: false, pending_restart: true, label: 'New label' })
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(wrapper.get('iframe').element).toBe(frame.iframe)
    expect(f.fetcher.mock.calls.some(([url]) => url.endsWith('/cancel'))).toBe(false)
    send(frame.source, { type: 'task.get', request_id: 'still-owned', task_id: taskId })
    await flushPromises()
    expect(frame.post).toHaveBeenLastCalledWith({ type: 'result', request_id: 'still-owned', result: task() }, '*')
  })

  it('queues ready and call during refresh, without losing or duplicating the request', async () => {
    const f = api()
    const { wrapper } = mounted()
    const frame = await opened(wrapper, false)
    expect(wrapper.text()).toContain('profile.path')
    expect(wrapper.text()).toContain('重新选择并授权')
    const read = deferred<Reply>()
    f.values.read = () => read.promise
    window.dispatchEvent(new Event('focus'))
    send(frame.source, { type: 'ready', sdk: 3 })
    send(frame.source, { type: 'ready', sdk: 3 })
    send(frame.source, { type: 'call', request_id: 'queued', name: 'pick' })
    send(frame.source, { type: 'call', request_id: 'queued', name: 'pick' })
    await flushPromises()
    expect(frame.post).not.toHaveBeenCalled()
    expect(f.fetcher.mock.calls.some(([url]) => url.endsWith('/invoke'))).toBe(false)
    read.resolve(response({ api_version: 3, plugins: [plugin()] }))
    await flushPromises()
    expect(frame.post.mock.calls[0]?.[0]).toMatchObject({ type: 'init', sdk: 3, migration_required: ['profile.path'] })
    expect(frame.post.mock.calls.filter(([message]) => message.type === 'init')).toHaveLength(1)
    expect(replies(frame.post, 'queued')).toHaveLength(1)
    expect(f.fetcher.mock.calls.filter(([url]) => url.endsWith('/invoke'))).toHaveLength(1)
  })

  it('queues task.get during refresh and rechecks task ownership before replying', async () => {
    const f = api()
    const { wrapper } = mounted()
    const frame = await opened(wrapper)
    await start(frame.source)
    const read = deferred<Reply>()
    f.values.read = () => read.promise
    window.dispatchEvent(new Event('focus'))
    send(frame.source, { type: 'task.get', request_id: 'queued-get', task_id: taskId })
    await flushPromises()
    expect(f.fetcher.mock.calls.some(([url]) => url === taskPath)).toBe(false)
    read.resolve(response({ api_version: 3, plugins: [plugin()] }))
    await flushPromises()
    expect(frame.post).toHaveBeenLastCalledWith({ type: 'result', request_id: 'queued-get', result: task() }, '*')
  })

  it('replies state_refreshing instead of spinning or dropping requests when no read is pending', async () => {
    const f = api()
    const { wrapper, state } = mounted()
    const frame = await opened(wrapper)
    // 覆盖 fail-closed 且无只读 Promise 的防御路径；正常 revoke 还会同步关闭 Frame。
    state.loading.value = true
    send(frame.source, { type: 'call', request_id: 'blocked', name: 'pick' })
    await flushPromises()
    expect(frame.post).toHaveBeenLastCalledWith({ type: 'error', request_id: 'blocked', error: 'state_refreshing' }, '*')
    expect(f.fetcher.mock.calls.some(([url]) => url.endsWith('/invoke'))).toBe(false)
    state.loading.value = false
  })

  it.each<Partial<ExtensionPlugin>>([
    { active: 'other-active' }, { version: '2.0' }, { generation: 8 },
    { can_use: false, effective_enabled: false }, { id: 'different.identity' },
    { descriptor: { actions: [], contributes: [], services: [] } },
  ])('closes and cancels when authority actually changes: %j', async patch => {
    const f = api()
    const { wrapper } = mounted()
    const frame = await opened(wrapper)
    await start(frame.source)
    f.values.snapshot = plugin(patch)
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(f.fetcher.mock.calls.filter(([url]) => url === taskPath + '/cancel')).toHaveLength(1)
  })

  it('closes on refresh failure, cancels the owned task and never sends a stale result', async () => {
    const f = api()
    const { wrapper } = mounted()
    const frame = await opened(wrapper)
    await start(frame.source)
    const picked = deferred<Reply>()
    f.values.invoke = () => picked.promise
    send(frame.source, { type: 'call', request_id: 'old-pick', name: 'pick' })
    f.values.read = async () => { throw new Error('read failed') }
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    picked.resolve(response({ ok: true, result: { path: 'stale' } }))
    await flushPromises()
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(f.fetcher.mock.calls.some(([url]) => url === taskPath + '/cancel')).toBe(true)
    expect(replies(frame.post, 'old-pick')).toHaveLength(0)
  })

  it('cancels a task whose start reply arrives after a generation change', async () => {
    const f = api()
    const { wrapper } = mounted()
    const frame = await opened(wrapper)
    const started = deferred<Reply>()
    f.values.invoke = () => started.promise
    send(frame.source, { type: 'call', request_id: 'late-start', name: 'listen' })
    f.values.snapshot = plugin({ generation: 8 })
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    started.resolve(response({ ok: true, result: task() }))
    await flushPromises()
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(f.fetcher.mock.calls.some(([url]) => url === taskPath + '/cancel')).toBe(true)
    expect(replies(frame.post, 'late-start')).toHaveLength(0)
  })

  it('explicit revoke closes immediately without waiting for a transaction or spinning on no pending refresh', async () => {
    const f = api()
    const { wrapper, state } = mounted()
    const frame = await opened(wrapper)
    await start(frame.source)
    state.revoke()
    expect(f.fetcher.mock.calls.some(([url]) => url === taskPath + '/cancel')).toBe(true)
    await state.waitForRefresh()
    await nextTick()
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(state.loading.value).toBe(true)
  })

  it('explicit change notification revokes even if the next snapshot is identical', async () => {
    const f = api()
    const { wrapper } = mounted()
    const frame = await opened(wrapper)
    await start(frame.source)
    const read = deferred<Reply>()
    f.values.read = () => read.promise
    notifyExtensionsChanged()
    await nextTick()
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(f.fetcher.mock.calls.some(([url]) => url === taskPath + '/cancel')).toBe(true)
    read.resolve(response({ api_version: 3, plugins: [plugin()] }))
    await flushPromises()
  })

  it('connection refreshAll preserves an unchanged frame and the exact-service gate', async () => {
    const f = api()
    const { wrapper, state } = mounted()
    const frame = await opened(wrapper)
    await start(frame.source)
    const connections = createConnectionState(state)
    await connections.refreshAll()
    expect(connections.canUse.value).toBe(true)
    expect(wrapper.get('iframe').element).toBe(frame.iframe)
    expect(f.fetcher.mock.calls.some(([url]) => url === taskPath + '/cancel')).toBe(false)
  })
})
