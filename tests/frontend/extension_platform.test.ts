import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, isProxy } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ExtensionSlot from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionSlot.vue'
import ExtensionManager from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionManager.vue'
import { acceptsContextMenuArguments, buildContextMenuArguments, createConnectionState, createExtensionState, extensionRows, extensionStatus, matchesWhen, notifyExtensionsChanged, useConnectionState } from '../../src/ohmymeme/presentation/frontend/shared/extension-state'
import type { ExtensionPlugin } from '../../src/ohmymeme/presentation/frontend/shared/extension-state'
import { readiness } from '../../src/ohmymeme/presentation/frontend/shared/bridge/client'

const id = 'unknown.' + Math.random().toString(36).slice(2)
const inputField = 'field_' + Math.random().toString(36).slice(2)
const secretField = 'secret_' + Math.random().toString(36).slice(2)
const action = 'action_' + Math.random().toString(36).slice(2)
const taskAction = 'task_' + Math.random().toString(36).slice(2)
const path = '/api/extensions/' + encodeURIComponent(id)
const taskId = 'opaque/task?one'
const taskPath = '/api/extensions/tasks/' + encodeURIComponent(taskId)
const wrappers: VueWrapper[] = []

describe('图片右键扩展', () => {
  const schema = { type: 'object', properties: { meme_ids: { type: 'array' }, collection_id: { type: 'integer' } }, additionalProperties: false, required: ['meme_ids'] }
  it('按声明注入目标与可空分组', () => {
    expect(acceptsContextMenuArguments(schema)).toBe(true)
    expect(acceptsContextMenuArguments({ type: 'object' })).toBe(true)
    expect(acceptsContextMenuArguments({ type: 'object', additionalProperties: false })).toBe(false)
    expect(acceptsContextMenuArguments({ ...schema, required: ['other'] })).toBe(false)
    expect(acceptsContextMenuArguments({ ...schema, properties: { meme_ids: { type: 'integer' } } })).toBe(false)
    expect(buildContextMenuArguments(schema, [3, 2], null)).toEqual({ meme_ids: [3, 2] })
    expect(buildContextMenuArguments(schema, [3], 8)).toEqual({ meme_ids: [3], collection_id: 8 })
    expect(buildContextMenuArguments({ type: 'object' }, [3], 8)).toEqual({ meme_ids: [3] })
    expect(buildContextMenuArguments({ ...schema, properties: { collection_id: { type: ['integer', 'null'] } } }, [3], null)).toEqual({ collection_id: null })
  })
  it('核对数组元素、附加属性和当前分组的类型', () => {
    for (const type of ['number', 'integer', ['integer', 'null']]) {
      const ids = { type: ['array', 'null'], items: { type } }
      expect(acceptsContextMenuArguments({ ...schema, properties: { meme_ids: ids } })).toBe(true)
      expect(acceptsContextMenuArguments({ type: 'object', additionalProperties: ids })).toBe(true)
    }
    for (const ids of [{ type: 'string' }, { type: 'array', items: { type: 'string' } }]) {
      expect(acceptsContextMenuArguments({ ...schema, properties: { meme_ids: ids } })).toBe(false)
      expect(acceptsContextMenuArguments({ type: 'object', additionalProperties: ids })).toBe(false)
    }
    const required = { ...schema, required: ['meme_ids', 'collection_id'] }
    expect(acceptsContextMenuArguments(required, null)).toBe(false)
    expect(acceptsContextMenuArguments(required, 3)).toBe(true)
    expect(acceptsContextMenuArguments(schema, null)).toBe(true)
    const withGroup = (type: string | string[]) => ({ ...required, properties: { ...schema.properties, collection_id: { type } } })
    expect(acceptsContextMenuArguments(withGroup(['number', 'null']), null)).toBe(true)
    expect(acceptsContextMenuArguments(withGroup('string'), 3)).toBe(false)
    expect(acceptsContextMenuArguments(withGroup('null'), 3)).toBe(false)
  })
  it.each(['explicit', 'additional'])('按实际选图核验数组长度、枚举与 ID 边界（%s）', mode => {
    const accepts = (array: Record<string, unknown>, ids: number[]) => acceptsContextMenuArguments(
      mode === 'explicit' ? { ...schema, properties: { meme_ids: array } } : { type: 'object', additionalProperties: array }, null, ids)
    const single = { type: 'array', minItems: 1, maxItems: 1, items: { type: 'integer' } }
    expect(accepts(single, [3])).toBe(true)
    expect(accepts(single, [3, 4])).toBe(false)
    expect(accepts(single, [])).toBe(false)
    const pairs = { type: 'array', enum: [[3, 4], [5, 6]] }
    expect(accepts(pairs, [3, 4])).toBe(true)
    expect(accepts(pairs, [4, 3])).toBe(false)
    expect(accepts(pairs, [3])).toBe(false)
    const items = { type: 'number', minimum: 2, maximum: 6, exclusiveMinimum: 1, exclusiveMaximum: 7, enum: [1, 2, 6, 7] }
    expect(accepts({ type: 'array', items }, [2, 6])).toBe(true)
    for (const id of [1, 3, 7]) expect(accepts({ type: 'array', items }, [2, id])).toBe(false)
    for (const bound of [{ minimum: 4 }, { maximum: 2 }, { exclusiveMinimum: 3 }, { exclusiveMaximum: 3 }, { enum: [2, 4] }]) {
      const restricted = { type: 'integer', ...bound }
      expect(accepts({ type: 'array', items: restricted }, [3])).toBe(false)
      expect(acceptsContextMenuArguments({ ...schema, properties: { ...schema.properties, collection_id: restricted } }, 3, [2])).toBe(false)
    }
  })
  it('按右键实际目标数、视图和搜索状态匹配', () => {
    const context = { view: 'collection' as const, selectionCount: 2, searchActive: true }
    expect(matchesWhen(undefined, context)).toBe(true)
    expect(matchesWhen({}, context)).toBe(true)
    expect(matchesWhen({ view: 'collection', has_selection: true, selection_count_gt: 1, search_active: true, plugin_enabled: true }, context)).toBe(true)
    for (const condition of [{ view: 'recent' }, { has_selection: false }, { selection_count_gt: 2 }, { search_active: false }, { plugin_enabled: false }] as const) {
      expect(matchesWhen(condition, context)).toBe(false)
    }
  })
  it('仅接收已启用且声明与投影一致的动作', () => {
    const state = createExtensionState()
    const row = { id: 'inspect', point: 'main.context_menu', label: '检查图片', action, execution: 'task' as const, renderer: 'context_menu' }
    const entry = { id: action, execution: 'task' as const, input_schema: schema }
    state.plugins.value = [{ id, schema_version: 3, can_use: true, descriptor: { actions: [entry], contributes: [row] }, point_projection: { points: [row], diagnostics: [] } }]
    state.canUse = plugin => plugin.can_use
    expect(extensionRows(state, 'context_menu').map(value => value.action?.id)).toEqual([action])
    expect(extensionRows(state, 'menus')).toEqual([])
    expect(extensionRows(state, undefined, id)).toEqual([])
    entry.input_schema = { ...schema, required: ['other'] }
    expect(extensionRows(state, 'context_menu')).toEqual([])
    entry.input_schema = schema
    state.plugins.value[0]!.can_use = false
    expect(extensionRows(state, 'context_menu')).toEqual([])
  })
})

// 对象存储测试只使用未知插件、未知服务以及可控 HTTP 替身。
function connectionFixture() {
  const reference = { plugin_id: id, service_id: 'unknown-store', arguments: {} }
  const secondary = { ...reference, service_id: 'second-store' }
  const state = { canUse: true, declared: true,
    serviceUsable: true, effectiveEnabled: true, hasSecondary: false }
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (url === '/api/extensions') return response({ api_version: 3, plugins: [plugin({ can_use: state.canUse, effective_enabled: state.effectiveEnabled, descriptor: {
      actions: [], contributes: [], services: [
        ...(state.declared ? [{ id: reference.service_id, protocol: 'object-store', version: 1 }] : []),
        ...(state.hasSecondary ? [{ id: secondary.service_id, protocol: 'object-store', version: 1 }] : []),
      ],
    } })] })
    if (url === '/api/extensions/connections/migrate') {
      return response({ ok: true })
    }
    if (url === '/api/extensions/connections') {
      if (options?.method === 'POST') throw new Error('no global selection')
      return response({ ok: true, connections: [
        { ...reference, label: 'Unknown store', can_use: state.serviceUsable, reason: state.serviceUsable ? '' : 'unavailable' },
        ...(state.hasSecondary ? [{ ...secondary, label: 'Second store', can_use: true, reason: '' }] : []),
      ] })
    }
    throw new Error('unexpected connection endpoint: ' + url)
  })
  vi.stubGlobal('fetch', fetcher)
  const extensions = createExtensionState()
  return { reference, secondary, state, fetcher, extensions, connections: createConnectionState(extensions) }
}

describe('通用对象存储连接选择', () => {
  it('starts closed and requires both the selected plugin and its exact declared service', async () => {
    const f = connectionFixture()
    expect(f.connections.canUse.value).toBe(false)
    expect(f.connections.targets.value).toEqual([])
    await f.connections.refreshAll()
    expect(f.connections.canUse.value).toBe(true)
    expect(f.connections.targets.value.map(row => row.service_id)).toEqual([f.reference.service_id])
    f.state.declared = false
    await f.connections.refreshAll()
    expect(f.connections.canUse.value).toBe(false)
    expect(f.connections.targets.value).toEqual([])
    f.state.declared = true
    f.state.effectiveEnabled = false
    await f.connections.refreshAll()
    expect(f.connections.targets.value).toEqual([])
    expect(f.fetcher.mock.calls.every(([, options]) => options?.method === 'GET')).toBe(true)
  })

  it('offers available targets independently of default selection and refreshes after each change', async () => {
    const f = connectionFixture()
    f.state.hasSecondary = true
    await f.connections.refreshAll()
    const targets = [
      { plugin_id: id, service_id: f.reference.service_id, label: 'Unknown store', can_use: true, reason: '' },
      { plugin_id: id, service_id: f.secondary.service_id, label: 'Second store', can_use: true, reason: '' },
    ]
    expect(f.connections.targets.value).toEqual(targets)
    expect(await f.connections.migrate()).toBe(true)
    expect(f.connections.targets.value).toEqual(targets)
    expect(f.fetcher.mock.calls.filter(([, options]) => options?.method === 'POST').map(([url]) => url)).toEqual(['/api/extensions/connections/migrate'])
    expect(f.connections.canUse.value).toBe(true)
  })

  it('keeps other available services usable when one service is unavailable', async () => {
    const f = connectionFixture()
    f.state.serviceUsable = false
    f.state.hasSecondary = true
    await f.connections.refreshAll()
    expect(f.connections.canUse.value).toBe(true)
    expect(f.connections.targets.value.map(row => row.service_id)).toEqual([f.secondary.service_id])
  })

  it('revokes on refresh errors and discards an older service list', async () => {
    const f = connectionFixture()
    await f.connections.refreshAll()
    f.fetcher.mockRejectedValueOnce(new Error('offline'))
    const failed = f.connections.refresh()
    expect(f.connections.canUse.value).toBe(false)
    expect(f.connections.targets.value).toEqual([])
    await failed
    expect(readiness.connection).toBe('error')
    expect(f.connections.error.value).toContain('offline')
    let resolveOld: (value: ReturnType<typeof response>) => void = () => {}
    f.fetcher.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
    const old = f.connections.refresh()
    f.state.hasSecondary = true
    await f.connections.refreshAll()
    expect(readiness.connection).toBe('ready')
    resolveOld(response({ ok: true, connections: [] }))
    await old
    expect(f.connections.targets.value).toHaveLength(2)
  })

  it('rejects raw catalog responses and recovers on a valid retry', async () => {
    const f = connectionFixture()
    f.fetcher.mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ api_version: 3, plugins: [plugin()] }) } as unknown as ReturnType<typeof response>)
    await f.extensions.refresh()
    expect(readiness.extensions).toBe('error')
    expect(f.extensions.canUse(plugin())).toBe(false)
    await f.extensions.refresh()
    expect(readiness.extensions).toBe('ready')
    expect(f.extensions.canUse(f.extensions.plugins.value[0]!)).toBe(true)
  })

  it('refreshes mounted connection consumers on same-window changes and cross-window focus', async () => {
    const f = connectionFixture()
    const component = defineComponent({ setup() {
      const connection = useConnectionState()
      return () => h('div', { 'data-can-use': String(connection.canUse.value) })
    } })
    const wrapper = mount(component)
    wrappers.push(wrapper)
    await flushPromises()
    expect(wrapper.attributes('data-can-use')).toBe('true')
    f.state.canUse = false
    notifyExtensionsChanged()
    await flushPromises()
    expect(wrapper.attributes('data-can-use')).toBe('false')
    f.state.canUse = true
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.attributes('data-can-use')).toBe('true')
  })
})

// 使用原生元素替代 Naive 展示外壳，不启动浏览器或 HTTP。
const stubs = {
  Button: defineComponent({ props: ['disabled'], setup: (props, { slots }) => () => h('button', { disabled: props['disabled'] }, slots['default']?.()) }),
  Modal: defineComponent({ props: ['show'], emits: ['update:show'], setup: (props, { slots }) => () => props['show'] ? h('section', { role: 'dialog' }, [slots['default']?.(), slots['footer']?.()]) : null }),
  Input: defineComponent({ props: ['value'], emits: ['update:value'], setup: (props, { emit }) => () => h('textarea', { value: props['value'], onInput: (e: Event) => emit('update:value', (e.target as HTMLTextAreaElement).value) }) }),
}

// 每个测试使用随机未知身份及输入字段，证明没有固定 provider 消费。
function plugin(overrides: Partial<ExtensionPlugin> = {}): ExtensionPlugin {
  const result: ExtensionPlugin = {
    id, label: 'Unknown extension', version: '2.3', schema_version: 3, can_use: true, generation: 9,
    descriptor: {
      settings: { schema: { type: 'object', properties: { [inputField]: { type: 'string' }, [secretField]: { type: 'string', 'x-secret': true } } } },
      actions: [{ id: action, execution: 'request' }, { id: taskAction, execution: 'task' }, { id: 'not_contributed', execution: 'request' }],
      contributes: [{ id: 'arbitrary-view', point: 'import.dialog', label: 'Unknown contribution', view: { kind: 'iframe', entry: 'ui/index.html', assets_root: 'ui' }, actions: [action, taskAction] }],
    }, ...overrides,
  }
  const renderers: Record<string, string> = { 'import.dialog': 'imports', 'settings.section': 'settings', 'menu.item': 'menus', 'main.toolbar': 'toolbar' }
  if (!overrides.point_projection) result.point_projection = { points: result.can_use ? (result.descriptor?.contributes || []).filter(c => !!renderers[c.point]).map(c => ({ ...c, renderer: renderers[c.point]! })) : [], diagnostics: [] }
  return result
}

// 模拟冻结的 v2 API 响应。
function response(data: unknown) { return { ok: true, status: 200, json: async () => ({ ok: true, status: 'success', data, failures: [] }) } }
function task(state = 'running', cancelRequested = false) { return { task_id: taskId, plugin_id: id, action_id: taskAction, generation: 9, state, cancel_requested: cancelRequested, progress: {}, result: null, error: null } }
function mockApi(plugins = [plugin()]) {
  const fetcher = vi.fn(async (url: string, options?: RequestInit): Promise<ReturnType<typeof response>> => {
    if (url === '/api/extensions') return response({ api_version: 3, plugins })
    if (url === '/api/extensions/repositories') return response({ repositories: [] })
    if (url === path + '/settings') return response({ ok: true, schema: plugin().descriptor!.settings!.schema, values: { [inputField]: 'sample', [secretField]: { configured: true } }, migration_required: [] })
    if (url === path + '/invoke') {
      const body = JSON.parse(String(options?.body))
      return response({ ok: true, result: body.action === taskAction ? task() : { [inputField]: body.arguments[inputField] } })
    }
    if (url === taskPath || url === taskPath + '/cancel') return response({ ok: true, task: task('running', url.endsWith('/cancel')) })
    if (url === '/api/extensions/install' || url === path + '/uninstall') return response({ ok: true, plugin: id, version: '2.3' })
    throw new Error('unexpected endpoint: ' + url)
  })
  vi.stubGlobal('fetch', fetcher)
  return fetcher
}

// 挂载组件并确保最终清理全局事件。
function slot() {
  const wrapper = mount(ExtensionSlot, { props: { slot: 'imports' }, global: { stubs } })
  wrappers.push(wrapper)
  return wrapper
}

// 模拟当前 frame 的消息，null origin 不承担身份认证。
function send(source: Window, data: unknown) { window.dispatchEvent(new MessageEvent('message', { source, origin: 'null', data })) }
// 脱离文档的 jsdom iframe 没有 contentWindow，提供独立窗口身份桩。
function mockFrame(iframe: HTMLIFrameElement) {
  const source = { postMessage: vi.fn((message: unknown) => { structuredClone(message) }) } as unknown as Window
  Object.defineProperty(iframe, 'contentWindow', { configurable: true, value: source })
  return { source, post: vi.mocked(source.postMessage) }
}
async function opened(wrapper: VueWrapper) {
  await flushPromises()
  await wrapper.get('button.import-row').trigger('click')
  await flushPromises()
  const iframe = wrapper.get('iframe').element as HTMLIFrameElement
  const { source, post } = mockFrame(iframe)
  send(source, { type: 'ready', sdk: 3 })
  await flushPromises()
  return { iframe, source, post }
}

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount())
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('通用 v2 扩展状态', () => {
  it('renders only the three projected view renderers and never falls back to raw contributions', async () => {
    const base = plugin()
    const view = { kind: 'iframe' as const, entry: 'ui/index.html', assets_root: 'ui' }
    const contributions = [
      { id: 'import', point: 'import.dialog', label: 'Import', view, actions: [action] },
      { id: 'settings', point: 'settings.section', label: 'Settings', view, actions: [action] },
      { id: 'menu', point: 'menu.item', label: 'Menu', view, actions: [action] },
      { id: 'toolbar', point: 'main.toolbar', label: 'Toolbar', action },
      { id: 'proposed', point: 'main.panel', label: 'Proposed', view, actions: [action] },
      { id: 'unknown', point: 'thirdparty.unknown', label: 'Unknown', view, actions: [action] },
    ]
    const eligible = plugin({ descriptor: { ...base.descriptor!, contributes: contributions } })
    expect(eligible.point_projection?.points.map(item => item.renderer)).toEqual(['imports', 'settings', 'menus', 'toolbar'])
    mockApi([eligible])
    for (const [kind, expected] of [['imports', 'Import'], ['settings', 'Settings'], ['menus', 'Menu']] as const) {
      const wrapper = mount(ExtensionSlot, { props: { slot: kind }, global: { stubs } })
      wrappers.push(wrapper)
      await flushPromises()
      expect(wrapper.findAll('button.import-row').map(button => button.text())).toEqual([expected])
    }
    mockApi([plugin({ descriptor: { ...base.descriptor!, contributes: contributions }, point_projection: { points: [], diagnostics: [{ id: 'proposed', point: 'main.panel', reason: 'proposed_point' }, { id: 'unknown', point: 'thirdparty.unknown', reason: 'unknown_point' }] } })])
    const closed = slot()
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(closed.findAll('button.import-row')).toHaveLength(0)
    const missing = plugin({ descriptor: { ...base.descriptor!, contributes: contributions } })
    delete missing.point_projection
    mockApi([missing])
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(closed.findAll('button.import-row')).toHaveLength(0)
    mockApi([plugin({ can_use: false, descriptor: { ...base.descriptor!, contributes: contributions } })])
    const disabled = slot()
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(disabled.findAll('button.import-row')).toHaveLength(0)
  })

  it('fails closed during refresh/errors, retries and rejects stale snapshots', async () => {
    const state = createExtensionState()
    expect(state.canUse(plugin())).toBe(false)
    // 未加载时也必须保持关闭。
    let resolveOld: (value: ReturnType<typeof response>) => void = () => {}
    const fetcher = vi.fn().mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
      .mockResolvedValueOnce(response({ api_version: 3, plugins: [plugin({ can_use: false })] }))
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(response({ api_version: 3, plugins: [plugin()] }))
    vi.stubGlobal('fetch', fetcher)
    const old = state.refresh()
    expect(state.canUse(plugin())).toBe(false)
    await state.refresh()
    resolveOld(response({ api_version: 3, plugins: [plugin()] }))
    await old
    expect(state.plugins.value[0]?.can_use).toBe(false)
    await state.refresh()
    expect(state.error.value).toBe('offline')
    expect(state.canUse(plugin())).toBe(false)
    await state.refresh()
    expect(state.canUse(state.plugins.value[0]!)).toBe(true)
  })

  it('lists SDK1/runtime_missing without allowing contributed UI', async () => {
    mockApi([plugin({ can_use: false, reason: 'runtime_missing' }), plugin({ id: 'other', schema_version: 1 })])
    const wrapper = slot()
    await flushPromises()
    expect(wrapper.find('button.import-row').exists()).toBe(false)
    expect(extensionStatus(plugin({ schema_version: 1 }))).toContain('upgrade_required')
    expect(extensionStatus(plugin({ reason: 'runtime_missing', can_use: false }))).toContain('runtime_missing')
  })

  it('rejects malformed descriptors, wrong API versions and unsafe frame entries', async () => {
    const bad = plugin()
    bad.descriptor!.contributes[0]!.view!.entry = '../escape.html'
    const fetcher = vi.fn().mockResolvedValueOnce(response({ api_version: 3, plugins: [bad] }))
      .mockResolvedValueOnce(response({ api_version: 1, plugins: [plugin()] }))
    vi.stubGlobal('fetch', fetcher)
    const state = createExtensionState()
    await state.refresh()
    expect(state.error.value).toContain('无效')
    await state.refresh()
    expect(state.plugins.value).toEqual([])
  })
})

describe('通用贡献 iframe 协议', () => {
  it('bounds content size hints from the initialized iframe', async () => {
    mockApi()
    const wrapper = slot()
    const { source } = await opened(wrapper)
    const frame = wrapper.get('.frame-body').element as HTMLElement
    const resize = (height: unknown) => ({ type: 'ui.resize', sdk: 3, height })
    send(source, resize(228))
    send(window, resize(300))
    send(source, resize('420'))
    await flushPromises()
    expect(frame.style.maxHeight).toBe('228px')
    send(source, resize(10000))
    await flushPromises()
    expect(frame.style.maxHeight).toBe('540px')
  })

  it('posts a cloneable init snapshot rather than Vue proxies at any depth', async () => {
    mockApi()
    const wrapper = slot()
    const { post } = await opened(wrapper)
    const payload = post.mock.calls[0]?.[0]
    expect(post).toHaveBeenLastCalledWith(expect.objectContaining({ type: 'init', sdk: 3 }), '*')
    expect(() => structuredClone(payload)).not.toThrow()
    expect(isProxy(payload.plugin)).toBe(false)
    expect(isProxy(payload.contribution)).toBe(false)
    expect(isProxy(payload.settings)).toBe(false)
    expect(isProxy(payload.actions[0])).toBe(false)
    expect(payload.theme.colors).toMatchObject({ '--gray-1': '#111111', '--blue-9': '#0090ff' })
    expect(Object.values(payload.theme.colors).every(value => /^#[a-f0-9]{6}$/i.test(String(value)))).toBe(true)
    expect(payload.settings).toEqual({ [inputField]: 'sample', [secretField]: { configured: true } })
  })

  it('loads no plugin code initially; explicit click initializes SDK3 and invokes declared unknown actions', async () => {
    const fetcher = mockApi()
    const wrapper = slot()
    await flushPromises()
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(fetcher.mock.calls.map(call => call[0])).toEqual(['/api/extensions'])
    const { iframe, source, post } = await opened(wrapper)
    expect(iframe.getAttribute('sandbox')).toBe('allow-scripts')
    expect(iframe.getAttribute('src')).toBe(path + '/ui/ui/index.html')
    expect(post).toHaveBeenCalledWith(expect.objectContaining({ type: 'init', sdk: 3, settings: { [inputField]: 'sample', [secretField]: { configured: true } }, actions: expect.arrayContaining([expect.objectContaining({ id: action })]) }), '*')
    send(source, { type: 'call', request_id: 'one', name: action, arguments: { [inputField]: 'new' } })
    await flushPromises()
    expect(JSON.parse(String(fetcher.mock.calls.find(call => call[0] === path + '/invoke')?.[1]?.body))).toEqual({ action, arguments: { [inputField]: 'new' }, expected_generation: 9 })
    expect(post).toHaveBeenLastCalledWith({ type: 'result', request_id: 'one', result: { [inputField]: 'new' } }, '*')
  })

  it('rejects a foreign window, pre-handshake calls and actions outside contribution allowlist', async () => {
    const fetcher = mockApi()
    const wrapper = slot()
    await flushPromises()
    await wrapper.get('button.import-row').trigger('click')
    await flushPromises()
    const { source, post } = mockFrame(wrapper.get('iframe').element as HTMLIFrameElement)
    send(source, { type: 'call', request_id: 'early', name: action })
    send(window, { type: 'ready', sdk: 3 })
    expect(post).not.toHaveBeenCalled()
    send(source, { type: 'ready', sdk: 1 })
    expect(post).not.toHaveBeenCalled()
    send(source, { type: 'ready', sdk: 3 })
    send(source, { type: 'call', request_id: 'bad', name: 'not_contributed' })
    send(window, { type: 'call', request_id: 'foreign', name: action })
    await flushPromises()
    expect(post).toHaveBeenLastCalledWith({ type: 'error', request_id: 'bad', error: 'action_not_allowed' }, '*')
    expect(fetcher.mock.calls.some(call => call[0].endsWith('/invoke'))).toBe(false)
  })

  it('owns only tasks started in this frame; cancel remains nonterminal and close never accepts old tasks', async () => {
    const fetcher = mockApi()
    const wrapper = slot()
    const first = await opened(wrapper)
    send(first.source, { type: 'task.get', request_id: 'foreign-task', task_id: taskId })
    await flushPromises()
    expect(first.post).toHaveBeenLastCalledWith(expect.objectContaining({ type: 'error', error: 'task_not_owned' }), '*')
    send(first.source, { type: 'call', request_id: 'start', name: taskAction, arguments: {} })
    await flushPromises()
    send(first.source, { type: 'task.cancel', request_id: 'cancel', task_id: taskId })
    await flushPromises()
    expect(first.post).toHaveBeenLastCalledWith({ type: 'result', request_id: 'cancel', result: task('running', true) }, '*')
    send(first.source, { type: 'task.get', request_id: 'get', arguments: { task_id: taskId } })
    await flushPromises()
    expect(fetcher.mock.calls.some(call => call[0] === taskPath)).toBe(true)
    await wrapper.findAll('.frame-actions button').find(button => button.text() === '关闭')!.trigger('click')
    expect(fetcher.mock.calls.filter(call => call[0] === taskPath + '/cancel')).toHaveLength(2)
    const second = await opened(wrapper)
    send(second.source, { type: 'task.get', request_id: 'old', task_id: taskId })
    await flushPromises()
    expect(second.post).toHaveBeenLastCalledWith(expect.objectContaining({ error: 'task_not_owned' }), '*')
  })

  it('cancels late-started tasks and suppresses replies after close or refresh', async () => {
    const fetcher = mockApi()
    const wrapper = slot()
    const { source, post } = await opened(wrapper)
    let finish: (value: ReturnType<typeof response>) => void = () => {}
    fetcher.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    send(source, { type: 'call', request_id: 'late', name: taskAction })
    await wrapper.findAll('.frame-actions button').find(button => button.text() === '关闭')!.trigger('click')
    finish(response({ ok: true, result: task() }))
    await flushPromises()
    expect(fetcher.mock.calls.some(call => call[0] === taskPath + '/cancel')).toBe(true)
    expect(post.mock.calls.some(call => (call[0] as { request_id?: string }).request_id === 'late')).toBe(false)
    const next = await opened(wrapper)
    send(next.source, { type: 'call', request_id: 'active', name: taskAction })
    await flushPromises()
    notifyExtensionsChanged()
    await flushPromises()
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(fetcher.mock.calls.filter(call => call[0] === taskPath + '/cancel')).toHaveLength(2)
  })

  it('isolates two concurrent frames even when they belong to the same plugin', async () => {
    mockApi()
    const one = slot()
    const two = slot()
    const first = await opened(one)
    const second = await opened(two)
    send(first.source, { type: 'call', request_id: 'start', name: taskAction })
    await flushPromises()
    send(second.source, { type: 'task.cancel', request_id: 'steal', task_id: taskId })
    await flushPromises()
    expect(second.post).toHaveBeenLastCalledWith(expect.objectContaining({ error: 'task_not_owned' }), '*')
    expect(first.post.mock.calls.some(call => (call[0] as { request_id?: string }).request_id === 'steal')).toBe(false)
  })

  it('refreshes on focus/visibility without timers and preserves unchanged frames', async () => {
    const fetcher = mockApi()
    const wrapper = slot()
    await opened(wrapper)
    const before = fetcher.mock.calls.length
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.find('iframe').exists()).toBe(true)
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(fetcher.mock.calls.length).toBe(before + 2)
  })

  it('retries failed settings without mounting code, and rejects task generations replaced by the server', async () => {
    const fetcher = mockApi()
    const wrapper = slot()
    await flushPromises()
    fetcher.mockRejectedValueOnce(new Error('settings unavailable'))
    await wrapper.get('button.import-row').trigger('click')
    await flushPromises()
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(wrapper.get('[role=alert]').text()).toContain('settings unavailable')
    await wrapper.get('[role=alert] button').trigger('click')
    await flushPromises()
    const { source, post } = mockFrame(wrapper.get('iframe').element as HTMLIFrameElement)
    send(source, { type: 'ready', sdk: 3 })
    send(source, { type: 'call', request_id: 'start', name: taskAction })
    await flushPromises()
    fetcher.mockResolvedValueOnce(response({ ok: true, task: { ...task(), generation: 10 } }))
    send(source, { type: 'task.get', request_id: 'replaced', task_id: taskId })
    await flushPromises()
    expect(post).toHaveBeenLastCalledWith({ type: 'error', request_id: 'replaced', error: 'invalid_task' }, '*')
  })

  it('does not cancel completed tasks, and modal dismissal revokes pending request replies', async () => {
    const fetcher = mockApi()
    const wrapper = slot()
    const { source, post } = await opened(wrapper)
    fetcher.mockResolvedValueOnce(response({ ok: true, result: task('completed') }))
    send(source, { type: 'call', request_id: 'finished', name: taskAction })
    await flushPromises()
    let finish: (value: ReturnType<typeof response>) => void = () => {}
    fetcher.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    send(source, { type: 'call', request_id: 'pending', name: action })
    wrapper.findComponent(stubs.Modal).vm.$emit('update:show', false)
    await flushPromises()
    finish(response({ ok: true, result: 'late' }))
    await flushPromises()
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(post.mock.calls.some(call => (call[0] as { request_id?: string }).request_id === 'pending')).toBe(false)
    expect(fetcher.mock.calls.some(call => call[0] === taskPath + '/cancel')).toBe(false)
  })
})

describe('通用扩展管理实际入口', () => {
  it('closes a pending uninstall confirmation when the catalog changes', async () => {
    const fetcher = mockApi()
    const manager = mount(ExtensionManager, { global: { stubs } })
    wrappers.push(manager)
    await flushPromises()
    await manager.findAll('button').find(button => button.text() === '卸载')!.trigger('click')
    expect(manager.text()).toContain('确认卸载')

    fetcher.mockResolvedValueOnce(response({ api_version: 3, plugins: [] }))
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(manager.text()).not.toContain('确认卸载')
    expect(manager.find('.plugin-row').exists()).toBe(false)
    expect(fetcher.mock.calls.some(call => call[0] === path + '/uninstall')).toBe(false)
  })

  it('only shows the selected installed plugin contributions and mounts the same iframe on explicit activation', async () => {
    const primary = plugin({ configured_enabled: false, effective_enabled: true, pending_restart: true })
    const secondary = plugin({ id: 'other.extension', can_use: false, effective_enabled: false })
    const fetcher = mockApi([primary, secondary])
    const wrapper = mount(ExtensionManager, { global: { stubs } })
    wrappers.push(wrapper)
    await flushPromises()
    expect(wrapper.text()).toContain('禁用设置已保存，重启后生效')
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/settings') || url.endsWith('/invoke'))).toBe(false)
    await wrapper.get('.extension-actions button').trigger('click')
    await flushPromises()
    expect(wrapper.get('iframe').attributes('src')).toBe(`${path}/ui/ui/index.html`)
    await wrapper.findAll('.plugin-row')[1]!.trigger('click')
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(wrapper.find('.extension-actions').exists()).toBe(false)
  })

  it.each([true, false])('keeps entry points revoked during uninstall until it settles (success: %s)', async success => {
    const fetcher = mockApi()
    const wrapper = slot()
    const manager = mount(ExtensionManager, { global: { stubs } })
    wrappers.push(manager)
    const { source } = await opened(wrapper)
    send(source, { type: 'call', request_id: 'start', name: taskAction })
    await flushPromises()
    let finish: (value: ReturnType<typeof response>) => void = () => {}
    let reject!: (reason: Error) => void
    const base = fetcher.getMockImplementation()!
    let didUninstall = false
    fetcher.mockImplementation((url, options) => url === path + '/uninstall' ? new Promise((resolve, fail) => { finish = resolve; reject = fail })
      : success && didUninstall && url === '/api/extensions' ? Promise.resolve(response({ api_version: 3, plugins: [] })) : base(url, options))
    await manager.findAll('button').find(button => button.text() === '卸载')!.trigger('click')
    expect(wrapper.find('iframe').exists()).toBe(true)
    expect(fetcher.mock.calls.some(call => call[0] === path + '/uninstall')).toBe(false)
    await manager.findAll('button').find(button => button.text() === '确认卸载')!.trigger('click')
    expect(wrapper.find('iframe').exists()).toBe(false)
    expect(manager.text()).not.toContain('已卸载')
    expect(fetcher.mock.calls.some(call => call[0] === taskPath + '/cancel')).toBe(true)
    const catalogReads = fetcher.mock.calls.filter(([url]) => url === '/api/extensions').length
    window.dispatchEvent(new Event('focus'))
    const remounted = slot()
    await flushPromises()
    expect(fetcher.mock.calls.filter(([url]) => url === '/api/extensions')).toHaveLength(catalogReads)
    expect(remounted.find('button.import-row').exists()).toBe(false)
    didUninstall = success
    if (success) finish(response({ ok: true }))
    else reject(new Error('卸载失败'))
    await flushPromises()
    expect(fetcher.mock.calls.filter(([url]) => url === '/api/extensions')).toHaveLength(catalogReads + 1)
    expect(remounted.find('button.import-row').exists()).toBe(!success)
    expect(manager.text()).toContain(success ? '已卸载插件' : '卸载失败')
  })

  it('keeps SDK1 and broken-runtime packages visible and still offers real ZIP installation', async () => {
    const old = plugin({ id: 'legacy.' + id, schema_version: 1, can_use: false })
    delete old.label
    delete old.descriptor
    const missing = plugin({ can_use: false, reason: 'runtime_missing', runtime_health: { state: 'untested' } })
    delete missing.descriptor
    mockApi([old, missing])
    const wrapper = mount(ExtensionManager, { global: { stubs } })
    wrappers.push(wrapper)
    await flushPromises()
    expect(wrapper.text()).toContain('需要升级为 SDK 3')
    expect(wrapper.findAll('.plugin-row')).toHaveLength(2)
    expect(wrapper.findAll('button').find(button => button.text() === '卸载')!.attributes('disabled')).toBeUndefined()
    expect(wrapper.findAll('button').some(button => button.text() === '查看 / 编辑配置')).toBe(false)
    await wrapper.findAll('.plugin-row')[1]!.trigger('click')
    expect(wrapper.text()).toContain('运行时未安装')
    expect(wrapper.text()).not.toContain('"state":"untested"')
    await wrapper.findAll('button').find(button => button.text() === '高级设置')!.trigger('click')
    expect(wrapper.text()).toContain('"state":"untested"')
    expect((wrapper.get('input[type=file]').element as HTMLInputElement).disabled).toBe(false)
  })

  it('installs ZIP bytes, edits schema JSON with secret operations, refreshes and uninstalls', async () => {
    const fetcher = mockApi([plugin({ can_use: false, reason: 'runtime_missing' })])
    const wrapper = mount(ExtensionManager, { global: { stubs } })
    wrappers.push(wrapper)
    await flushPromises()
    expect(wrapper.text()).toContain('运行时未安装')
    const bytes = new Uint8Array([80, 75, 3, 4]).buffer
    const file = new File(['zip'], 'unknown.zip', { type: 'application/zip' })
    Object.defineProperty(file, 'arrayBuffer', { value: vi.fn(async () => bytes) })
    const input = wrapper.get('input[type=file]')
    Object.defineProperty(input.element, 'files', { configurable: true, value: [file] })
    await input.trigger('change')
    await flushPromises()
    expect(fetcher.mock.calls.find(call => call[0] === '/api/extensions/install')?.[1]?.body).toBe(bytes)
    await wrapper.findAll('button').find(button => button.text() === '高级设置')!.trigger('click')
    await wrapper.findAll('button').find(button => button.text() === '查看 / 编辑配置')!.trigger('click')
    await flushPromises()
    const editor = wrapper.get('textarea[aria-label="扩展配置 JSON"]')
    expect(JSON.parse((editor.element as HTMLTextAreaElement).value)).toEqual({ [inputField]: 'sample', [secretField]: { operation: 'keep' } })
    expect(wrapper.text()).toContain('configured')
    await editor.setValue(JSON.stringify({ [inputField]: 'changed', [secretField]: { operation: 'set', value: 'new-secret' } }))
    await wrapper.findAll('button').find(button => button.text() === '保存配置')!.trigger('click')
    await flushPromises()
    const save = fetcher.mock.calls.find(call => call[0] === path + '/settings' && call[1]?.method === 'POST')
    expect(JSON.parse(String(save?.[1]?.body))).toEqual({ [inputField]: 'changed', [secretField]: { operation: 'set', value: 'new-secret' } })
    expect(wrapper.find('textarea[aria-label="扩展配置 JSON"]').exists()).toBe(false)
    await wrapper.findAll('button').find(button => button.text() === '卸载')!.trigger('click')
    await wrapper.findAll('button').find(button => button.text() === '确认卸载')!.trigger('click')
    await flushPromises()
    expect(fetcher.mock.calls.some(call => call[0] === path + '/uninstall')).toBe(true)
    expect(fetcher.mock.calls.every(call => call[0].startsWith('/api/extensions'))).toBe(true)
  })
})
