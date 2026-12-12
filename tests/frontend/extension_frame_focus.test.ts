import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ExtensionSlot from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionSlot.vue'
import { createConnectionState, createExtensionState, notifyExtensionsChanged, useExtensionState } from '../../src/ohmymeme/presentation/frontend/shared/extension-state'
import type { ExtensionPlugin } from '../../src/ohmymeme/presentation/frontend/shared/extension-state'

const id = 'example.unknown'
const base = '/api/extensions/' + id
const taskId = 'owned-task'
const taskPath = '/api/extensions/tasks/' + taskId
const wrappers: VueWrapper[] = []
const stubs = {
  Button: defineComponent({ props: ['disabled'], setup: (props, { slots }) => () => h('button', { disabled: props['disabled'] }, slots['default']?.()) }),
  Modal: defineComponent({ props: ['show'], emits: ['update:show'], setup: (props, { slots }) => () => props['show'] ? h('section', { role: 'dialog' }, slots['default']?.()) : null }),
}

// 每次返回独立 JSON 快照，模拟 fetch.json 而非共享可变的服务对象。
function response(data: unknown) {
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
      connections: [{ plugin_id: id, service_id: 'store', label: 'Store', can_use: true, reason: '' }],
    })
    throw new Error('unexpected endpoint ' + url)
  })
  vi.stubGlobal('fetch', fetcher)
  return { values, fetcher }
}
function mounted() {
  let state!: ReturnType<typeof createExtensionState>
  const Harness = defineComponent({ setup() {
    state = useExtensionState()
    return () => h(ExtensionSlot, { slot: 'settings' })
  } })
  const wrapper = mount(Harness, { global: { stubs } })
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
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('只读快照与显式撤销的区别', () => {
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
    send(frame.source, { type: 'call', request_id: 'queued', name: 'pick' })
    send(frame.source, { type: 'call', request_id: 'queued', name: 'pick' })
    await flushPromises()
    expect(frame.post).not.toHaveBeenCalled()
    expect(f.fetcher.mock.calls.some(([url]) => url.endsWith('/invoke'))).toBe(false)
    read.resolve(response({ api_version: 3, plugins: [plugin()] }))
    await flushPromises()
    expect(frame.post.mock.calls[0]?.[0]).toMatchObject({ type: 'init', sdk: 3, migration_required: ['profile.path'] })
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
