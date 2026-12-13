import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { h, nextTick, ref } from 'vue'
// 组件库在收集阶段加载；用例仍重置业务模块，不将首次编译算作交互耗时。
import { NDialogProvider, NMessageProvider } from 'naive-ui'

const wrappers = []
const reference = { plugin_id: 'community.remote', service_id: 'objects', arguments: {} }
const secondary = { ...reference, service_id: 'second-objects' }
const ModalStub = { name: 'NModal', props: ['show'], template: '<section v-if="show"><slot /></section>' }

// 只使用通用对象存储服务目录，禁止请求任何固定平台投影。
function mockConnections(overrides = {}) {
  const state = { usable: true, selected: reference, installed: true, enabled: true, secondaryEnabled: false, hasSecondary: false, ...overrides }
  const fetcher = vi.fn(async (url, options) => {
    let body
    if (url === '/api/extensions') body = { api_version: 3, plugins: state.installed ? [{
      id: reference.plugin_id, schema_version: 3, can_use: state.usable, descriptor: { actions: [], contributes: [], services: [
        { id: reference.service_id, protocol: 'object-store', version: 1 },
        ...(state.hasSecondary ? [{ id: secondary.service_id, protocol: 'object-store', version: 1 }] : []),
      ] },
    }] : [] }
    else if (url === '/api/extensions/connections') {
      if (options?.method === 'POST') state.selected = JSON.parse(options.body).connection
      const available = state.installed && state.usable
      body = { ok: true, selected: state.selected, connections: [
        ...(state.installed || state.enabled ? [{ ...reference, label: 'Opaque store', can_use: available, reason: available ? '' : 'unavailable', enabled: state.enabled }] : []),
        ...(state.hasSecondary ? [{ ...secondary, label: 'Another store', can_use: available, reason: available ? '' : 'unavailable', enabled: state.secondaryEnabled }] : []),
      ] }
    } else if (url === '/api/extensions/connections/toggle' && options?.method === 'POST') {
      const { service_id, enabled } = JSON.parse(options.body)
      const first = !state.enabled && !state.secondaryEnabled
      if (service_id === reference.service_id) state.enabled = enabled
      if (service_id === secondary.service_id) state.secondaryEnabled = enabled
      if (enabled && first && state.selected === null) state.selected = service_id === reference.service_id ? reference : secondary
      if (!enabled && state.selected?.service_id === service_id) state.selected = {}
      body = { ok: true, selected: state.selected }
    } else throw new Error('unexpected endpoint: ' + url)
    return { ok: true, json: async () => ({ ok: true, status: 'success', data: body, failures: [] }) }
  })
  globalThis.fetch = fetcher
  return { state, fetcher }
}

// 记录公共 Bridge 调用，不运行窗口、扩展进程或网络。
function bridgeStub(results = {}) {
  const calls = []
  globalThis.pywebview = { api: new Proxy({}, { get: (_, method) => (...args) => {
    calls.push({ method, args })
    const data = Object.hasOwn(results, method) ? (typeof results[method] === 'function' ? results[method](...args) : results[method])
      : method === 'save_settings' ? true : method === 'get_settings' || method === 'reset_settings' ? { hotkey: 'Ctrl+Alt+N', sync_connection: {} } : { ok: true }
    return Promise.resolve(data).then(value => ({ ok: true, status: 'success', data: value, failures: [] }))
  } }) }
  return calls
}

async function loadFresh() {
  vi.resetModules()
  const store = await import('../../src/ohmymeme/presentation/frontend/settings-vue/shared/store')
  const state = await import('../../src/ohmymeme/presentation/frontend/shared/extension-state')
  const NetworkGroup = (await import('../../src/ohmymeme/presentation/frontend/settings-vue/features/network/NetworkGroup.vue')).default
  return { store, ...state, NetworkGroup }
}
function mountTracked(component, options) {
  const wrapper = mount(component, options)
  wrappers.push(wrapper)
  return wrapper
}
function isVisible(element) {
  for (let node = element; node?.nodeType === 1; node = node.parentElement) {
    if (node.hasAttribute('hidden') || node.style?.display === 'none') return false
  }
  return !!element
}
async function clickButton(wrapper, text) {
  const button = wrapper.findAll('button').find(row => row.text().includes(text) && isVisible(row.element))
  expect(button).toBeTruthy()
  await button.trigger('click')
  await flushPromises()
}

beforeEach(() => { vi.useFakeTimers(); mockConnections() })
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount())
  vi.clearAllTimers()
  vi.useRealTimers()
  delete globalThis.pywebview
  delete globalThis.fetch
})

describe('通用连接与公共同步面板', () => {
  it('shows only no connection and plugin guidance without installed extensions', async () => {
    const ui = await loadFresh()
    const calls = bridgeStub()
    const fixture = mockConnections({ installed: false, enabled: false, selected: {} })
    const wrapper = mountTracked(ui.NetworkGroup)
    await flushPromises()
    expect(wrapper.findComponent({ name: 'Select' }).props('options')).toEqual([{ label: '无连接', value: 'none' }])
    expect(wrapper.text()).toContain('管理插件')
    expect(wrapper.findAll('button').filter(row => isVisible(row.element)).map(row => row.text())).not.toContain('上传到远端')
    const before = fixture.fetcher.mock.calls.length
    await vi.advanceTimersByTimeAsync(10000)
    expect(fixture.fetcher).toHaveBeenCalledTimes(before)
    expect(calls).toEqual([])
  })

  it('retains an unavailable original choice without substituting another service', async () => {
    const ui = await loadFresh()
    bridgeStub()
    const fixture = mockConnections({ installed: false })
    const wrapper = mountTracked(ui.NetworkGroup)
    await flushPromises()
    const select = wrapper.findComponent({ name: 'Select' })
    expect(select.props('value')).toBe(JSON.stringify([reference.plugin_id, reference.service_id]))
    expect(select.props('options')[1].disabled).toBe(true)
    expect(wrapper.text()).toContain('原选择不会自动替换')
    expect(fixture.fetcher.mock.calls.every(([, options]) => options?.method !== 'POST')).toBe(true)
    const toggle = wrapper.get('[role=switch]')
    expect(toggle.attributes('aria-checked')).toBe('true')
    expect(toggle.attributes('disabled')).toBeUndefined()
    await toggle.trigger('click')
    await flushPromises()
    expect(fixture.state.enabled).toBe(false)
    expect(fixture.state.selected).toEqual({})
  })

  it('revokes common actions when the selected service becomes unavailable', async () => {
    const ui = await loadFresh()
    bridgeStub()
    const fixture = mockConnections()
    const wrapper = mountTracked(ui.NetworkGroup)
    await flushPromises()
    expect(wrapper.findComponent({ name: 'Select' }).props('options')[1].disabled).toBeUndefined()
    fixture.state.usable = false
    ui.notifyExtensionsChanged()
    await flushPromises()
    expect(wrapper.findComponent({ name: 'Select' }).props('options')[1].disabled).toBe(true)
    expect(fixture.state.selected).toEqual(reference)
  })

  it('keeps connection testing in plugin UI and displays common sync diffs', async () => {
    const ui = await loadFresh()
    const calls = bridgeStub({ check_sync_status: { ok: true, synced: false, local_count: 5, remote_count: 3, local_extra: 2, local_missing: 0 } })
    const wrapper = mountTracked(ui.NetworkGroup, { global: { stubs: { Modal: ModalStub } } })
    await flushPromises()
    expect(wrapper.findAll('button').some(row => row.text() === '测试连接')).toBe(false)
    await clickButton(wrapper, '检查文件名差异')
    expect(wrapper.find('#s-sync-status').text()).toBe('本地 5 个，远端 3 个。仅本地有 2 个，仅远端有 0 个。')
    expect(calls.some(row => row.method === 'sync_test')).toBe(false)
  })

  it('streams public sync progress to enabled targets without a default connection', async () => {
    const ui = await loadFresh()
    const fixture = mockConnections({ selected: {}, hasSecondary: true, secondaryEnabled: true })
    let finish
    const calls = bridgeStub({
      sync_preview: { direction: 'push', approval: 'fixture', replace_count: 0 },
      get_sync_progress: () => ({ status: 'uploading', start_time: Date.now() / 1000, current_file: 'one.webp', progress: 41, speed: 123 }),
      sync_push: new Promise(resolve => { finish = resolve }),
    })
    const wrapper = mountTracked(ui.NetworkGroup, { global: { stubs: { Modal: ModalStub } } })
    await flushPromises()
    expect(wrapper.findAll('button').some(row => row.text() === '检查文件名差异' && isVisible(row.element))).toBe(false)
    await clickButton(wrapper, '上传到远端')
    expect(wrapper.get('#sync-target-title').text()).toBe('选择上传目标')
    const target = wrapper.findAll('.sync-target-list [role=checkbox]').find(row => row.text() === 'Another store')
    await target.trigger('click')
    const fetch = fixture.fetcher.getMockImplementation()
    let finishRefresh
    fixture.fetcher.mockImplementationOnce((...args) => new Promise(resolve => { finishRefresh = () => resolve(fetch(...args)) }))
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.get('#sync-target-title').text()).toBe('选择上传目标')
    finishRefresh()
    await flushPromises()
    await clickButton(wrapper, '继续上传')
    await vi.advanceTimersByTimeAsync(300)
    const key = JSON.stringify([secondary.plugin_id, secondary.service_id])
    expect(calls.find(row => row.method === 'sync_preview')?.args).toEqual(['push', false, key])
    expect(calls.find(row => row.method === 'sync_push')?.args).toEqual([false, 'fixture', key])
    expect(wrapper.findComponent({ name: 'Progress' }).props('percentage')).toBe(41)
    expect(wrapper.text()).toContain('one.webp')
    finish({ ok: true, uploaded: 1 })
    await flushPromises()
  })

  it('retains a download confirmation on unchanged focus refresh and closes it when the target is disabled', async () => {
    const ui = await loadFresh()
    const fixture = mockConnections({ selected: {} })
    const calls = bridgeStub({ sync_preview: { direction: 'pull', approval: 'fixture', replace_count: 1 } })
    const wrapper = mountTracked(ui.NetworkGroup, { global: { stubs: { Modal: ModalStub } } })
    await flushPromises()
    await clickButton(wrapper, '从远端下载')
    expect(wrapper.get('#sync-preview-title').text()).toBe('确认从远端下载')
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.get('#sync-preview-title').text()).toBe('确认从远端下载')

    fixture.state.enabled = false
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.find('#sync-preview-title').exists()).toBe(false)
    expect(calls.some(row => row.method === 'sync_pull')).toBe(false)
  })

  it('explains how to add a sync target when the plugin panel has none', async () => {
    const ui = await loadFresh()
    bridgeStub()
    mockConnections({ installed: false, enabled: false, selected: {} })
    const wrapper = mountTracked(ui.NetworkGroup, { props: { connectionOnly: true } })
    await flushPromises()
    expect(wrapper.text()).toContain('图库上传和下载')
    expect(wrapper.text()).toContain('安装同步插件')
    expect(wrapper.findComponent({ name: 'Select' }).exists()).toBe(false)
  })

  it('lets the plugins panel select none without showing the removed sync settings group', async () => {
    const ui = await loadFresh()
    const calls = bridgeStub()
    const fixture = mockConnections({ hasSecondary: true, secondaryEnabled: true })
    const wrapper = mountTracked(ui.NetworkGroup, { props: { connectionOnly: true } })
    await flushPromises()
    expect(wrapper.text()).not.toContain('上传到远端')
    expect(wrapper.text()).not.toContain('管理插件')
    wrapper.findComponent({ name: 'Select' }).vm.$emit('update:value', 'none')
    await flushPromises()
    expect(fixture.state.selected).toEqual({})
    expect(wrapper.findAll('[role=switch]').map(row => row.attributes('aria-checked'))).toEqual(['true', 'true'])
    const posted = fixture.fetcher.mock.calls.filter(([, options]) => options?.method === 'POST')
    expect(posted.map(([url, options]) => [url, JSON.parse(options.body)])).toEqual([['/api/extensions/connections', { connection: {} }]])
    expect(calls.some(row => row.method === 'save_settings')).toBe(false)
    expect(wrapper.text()).toContain('立即生效')
  })

  it('independently switches each service and offers only usable enabled defaults', async () => {
    const ui = await loadFresh()
    bridgeStub()
    const fixture = mockConnections({ selected: null, enabled: false, hasSecondary: true })
    const wrapper = mountTracked(ui.NetworkGroup, { props: { connectionOnly: true } })
    await flushPromises()
    const select = wrapper.findComponent({ name: 'Select' })
    const switches = wrapper.findAll('[role=switch]')
    expect(select.props('options').map(row => row.label)).toEqual(['无连接', '尚未配置连接'])
    await switches[0].trigger('click')
    await flushPromises()
    expect(switches.map(row => row.attributes('aria-checked'))).toEqual(['true', 'false'])
    expect(fixture.state.selected).toEqual(reference)
    await switches[1].trigger('click')
    await flushPromises()
    expect(select.props('options').map(row => row.label)).toEqual(['无连接', 'Opaque store', 'Another store'])
    await switches[0].trigger('click')
    await flushPromises()
    expect(switches.map(row => row.attributes('aria-checked'))).toEqual(['false', 'true'])
    expect(select.props('options').map(row => row.label)).toEqual(['无连接', 'Another store'])
    expect(select.props('value')).toBe('none')
  })
})

describe('基础设置不依赖固定投影或扩展状态', () => {
  it('keeps settings edits when reset is rejected', async () => {
    const { store } = await loadFresh()
    const reset = vi.fn().mockRejectedValueOnce(new Error('reset failed'))
      .mockResolvedValueOnce({ hotkey: 'Ctrl+Alt+N' })
    bridgeStub({ reset_settings: reset })
    const info = vi.fn()
    store.registerMessage({ info })
    store.settings.hotkey = 'Ctrl+Shift+X'
    store.markDirty()

    await store.reset()
    expect(store.settings.hotkey).toBe('Ctrl+Shift+X')
    expect(store.dirty.value).toBe(true)
    expect(info).toHaveBeenLastCalledWith('恢复默认设置失败，请重试', expect.anything())

    await store.reset()
    expect(store.settings.hotkey).toBe('Ctrl+Alt+N')
    expect(store.dirty.value).toBe(false)
    expect(info).toHaveBeenLastCalledWith('已恢复默认设置', expect.anything())
  })

  it('keeps rejected hotkey edits dirty until a successful save', async () => {
    const ui = await loadFresh()
    const save = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true)
    bridgeStub({ save_settings: save })
    const info = vi.fn()
    ui.store.registerMessage({ info })
    ui.store.settings.hotkey = 'Ctrl+Shift+X'
    ui.store.markDirty()

    await ui.store.save()
    expect(ui.store.dirty.value).toBe(true)
    expect(info).toHaveBeenLastCalledWith('保存失败，请重试', expect.anything())

    await ui.store.save()
    expect(ui.store.dirty.value).toBe(false)
    expect(info).toHaveBeenLastCalledWith('设置已保存', expect.anything())
  })

  it('mounts the base shell after settings load even when extension queries fail', async () => {
    const { store } = await loadFresh()
    const calls = bridgeStub()
    const fetcher = vi.fn(async () => { throw new Error('extension unavailable') })
    globalThis.fetch = fetcher
    const App = (await import('../../src/ohmymeme/presentation/frontend/settings-vue/app/App.vue')).default
    mountTracked(App)
    await flushPromises()
    const nav = document.querySelector('#settings-nav')
    expect([...nav.querySelectorAll('[data-group]')].map(row => row.dataset.group)).toEqual(['base', 'danger', 'logs', 'backup', 'about'])
    expect(calls.some(row => row.method === 'get_settings')).toBe(true)
    expect(document.querySelector('.workspace-panel').textContent).not.toContain('安装本地 ZIP')
    await store.reset()
    await flushPromises()
    expect(calls.some(row => row.method === 'check_connectivity')).toBe(false)
    expect(fetcher.mock.calls.every(([url]) => url.startsWith('/api/extensions'))).toBe(true)
  })

  it('uses independent masked panels and routes settings close through the dirty confirmation', async () => {
    const { store } = await loadFresh()
    const calls = bridgeStub()
    const WorkspacePanels = (await import('../../src/ohmymeme/presentation/frontend/settings-vue/app/WorkspacePanels.vue')).default
    const panel = ref(null)
    const close = vi.fn(() => { panel.value = null })
    const wrapper = mountTracked({ render: () => h(NMessageProvider, null, () => h(NDialogProvider, null, () => [
      h('button', { onClick: () => { panel.value = 'settings' } }, '打开设置'),
      h(WorkspacePanels, { panel: panel.value, onClose: close }),
    ])) }, { attachTo: document.body, global: { stubs: { Transition: false } } })
    const trigger = wrapper.get('button').element
    trigger.focus()
    trigger.click()
    await flushPromises()

    const settings = document.querySelector('.workspace-panel')
    expect(settings.getAttribute('aria-modal')).toBe('true')
    expect(document.getElementById(settings.getAttribute('aria-labelledby')).textContent).toBe('设置')
    expect(document.activeElement).toBe(settings.querySelector('[aria-label="关闭设置"]'))
    const mask = document.querySelector('.n-modal-mask')
    for (const type of ['mousedown', 'mouseup', 'click']) mask.dispatchEvent(new MouseEvent(type, { bubbles: true }))
    expect(close).not.toHaveBeenCalled()

    const escape = () => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true, cancelable: true }))
    store.markDirty()
    escape()
    await nextTick()
    expect(document.querySelector('.settings-discard-dialog')).toBeTruthy()
    expect(document.activeElement.textContent.trim()).toBe('取消')
    escape()
    await nextTick()
    expect(close).not.toHaveBeenCalled()
    expect(document.activeElement).toBe(settings.querySelector('[aria-label="关闭设置"]'))

    settings.querySelector('.workspace-panel-close').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true, cancelable: true }))
    await flushPromises()
    expect(calls.filter(row => row.method === 'save_settings')).toHaveLength(1)
    expect(store.dirty.value).toBe(false)

    store.markDirty()
    settings.querySelector('[aria-label="关闭设置"]').click()
    await nextTick()
    expect(close).not.toHaveBeenCalled()
    document.querySelector('.settings-discard-dialog button:last-child').click()
    await flushPromises()
    expect(close).toHaveBeenCalledTimes(1)
    expect(document.activeElement).toBe(trigger)

    panel.value = 'plugins'
    await flushPromises()
    const plugins = document.querySelector('.workspace-panel')
    expect(document.getElementById(plugins.getAttribute('aria-labelledby')).textContent).toBe('插件')
    expect(plugins.textContent).toContain('安装本地 ZIP')
    expect(plugins.querySelector('#settings-nav')).toBeNull()
    expect(calls.filter(row => row.method === 'get_settings')).toHaveLength(1)
    expect(store.dirty.value).toBe(false)
    plugins.querySelector('[aria-label="关闭插件"]').click()
    await nextTick()
    expect(close).toHaveBeenCalledTimes(2)
  })

  it('saves and resets only public settings without stale extension enablement or source calls', async () => {
    const ui = await loadFresh()
    const calls = bridgeStub()
    ui.store.settings.hotkey = 'Ctrl+Shift+X'
    ui.store.settings.disabled_plugins = ['arbitrary.old-intent']
    await ui.store.save()
    const payload = calls.find(row => row.method === 'save_settings').args[0]
    expect(payload.hotkey).toBe('Ctrl+Shift+X')
    expect(payload).not.toHaveProperty('disabled_plugins')
    expect(payload).not.toHaveProperty('sync_connection')
    expect(payload).not.toHaveProperty('try_original_image')
    calls.length = 0
    await ui.store.reset()
    expect(calls.map(row => row.method)).toEqual(['reset_settings'])
  })

  it.each([
    ['save', 'save_settings', true],
    ['reset', 'reset_settings', { hotkey: 'Ctrl+Alt+N' }],
  ])('keeps a reopened settings draft after a delayed %s', async (action, method, result) => {
    const { store } = await loadFresh()
    let complete
    bridgeStub({ [method]: new Promise(resolve => { complete = resolve }) })
    const WorkspacePanels = (await import('../../src/ohmymeme/presentation/frontend/settings-vue/app/WorkspacePanels.vue')).default
    const panel = ref('settings')
    mountTracked({ render: () => h(NMessageProvider, null, () => h(NDialogProvider, null, () =>
      h(WorkspacePanels, { panel: panel.value })
    )) }, { attachTo: document.body })
    await flushPromises()

    const saving = store[action]()
    panel.value = null
    await nextTick()
    panel.value = 'settings'
    await flushPromises()
    store.settings.hotkey = 'Ctrl+Shift+X'
    store.markDirty()
    complete(result)
    await saving
    expect(store.settings.hotkey).toBe('Ctrl+Shift+X')
    expect(store.dirty.value).toBe(true)
  })
})
