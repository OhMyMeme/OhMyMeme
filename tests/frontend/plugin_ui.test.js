import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
// 组件库在收集阶段加载；用例仍重置业务模块，不将首次编译算作交互耗时。
import 'naive-ui'

const wrappers = []
const reference = { plugin_id: 'community.remote', service_id: 'objects', arguments: {} }
const ModalStub = { name: 'NModal', props: ['show'], template: '<section v-if="show"><slot /></section>' }

// 只使用通用对象存储服务目录，禁止请求任何固定平台投影。
function mockConnections(overrides = {}) {
  const state = { usable: true, selected: reference, installed: true, ...overrides }
  const fetcher = vi.fn(async (url, options) => {
    let body
    if (url === '/api/extensions') body = { api_version: 3, plugins: state.installed ? [{ id: reference.plugin_id, schema_version: 3, can_use: state.usable, descriptor: { actions: [], contributes: [], services: [{ id: reference.service_id, protocol: 'object-store', version: 1 }] } }] : [] }
    else if (url === '/api/extensions/connections') {
      if (options?.method === 'POST') state.selected = JSON.parse(options.body).connection
      body = { ok: true, selected: state.selected, connections: state.installed ? [{ ...reference, label: 'Opaque store', can_use: state.usable, reason: state.usable ? '' : 'unavailable' }] : [] }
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
    const fixture = mockConnections({ installed: false, selected: {} })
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
    const fixture = mockConnections({ usable: false })
    const wrapper = mountTracked(ui.NetworkGroup)
    await flushPromises()
    const select = wrapper.findComponent({ name: 'Select' })
    expect(select.props('value')).toBe(JSON.stringify([reference.plugin_id, reference.service_id]))
    expect(select.props('options')[1].disabled).toBe(true)
    expect(wrapper.text()).toContain('原选择不会自动替换')
    expect(fixture.fetcher.mock.calls.every(([, options]) => options?.method !== 'POST')).toBe(true)
  })

  it('revokes common actions when the selected service becomes unavailable', async () => {
    const ui = await loadFresh()
    bridgeStub()
    const fixture = mockConnections()
    const wrapper = mountTracked(ui.NetworkGroup)
    await flushPromises()
    expect(wrapper.findComponent({ name: 'Select' }).props('options')[1].disabled).toBe(false)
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
    await clickButton(wrapper, '检查同步状态')
    expect(wrapper.find('#s-sync-status').text()).toContain('本地共 5 个，云端共 3 个，本地多余 2 个')
    expect(calls.some(row => row.method === 'sync_test')).toBe(false)
  })

  it('streams public sync progress without fixed plugin projection data', async () => {
    const ui = await loadFresh()
    let finish
    const calls = bridgeStub({
      get_sync_progress: { status: 'uploading', current_file: 'one.webp', progress: 41, speed: 123 },
      sync_push: new Promise(resolve => { finish = resolve }),
    })
    const wrapper = mountTracked(ui.NetworkGroup, { global: { stubs: { Modal: ModalStub } } })
    await flushPromises()
    await clickButton(wrapper, '上传到远端')
    await vi.advanceTimersByTimeAsync(300)
    expect(calls.some(row => row.method === 'sync_push')).toBe(true)
    expect(wrapper.findComponent({ name: 'Progress' }).props('percentage')).toBe(41)
    expect(wrapper.text()).toContain('one.webp')
    finish({ ok: true, uploaded: 1 })
    await flushPromises()
  })

  it('selects none immediately through HTTP without saving root plugin fields', async () => {
    const ui = await loadFresh()
    const calls = bridgeStub()
    const fixture = mockConnections()
    const wrapper = mountTracked(ui.NetworkGroup)
    await flushPromises()
    wrapper.findComponent({ name: 'Select' }).vm.$emit('update:value', 'none')
    await flushPromises()
    expect(fixture.state.selected).toEqual({})
    const posted = fixture.fetcher.mock.calls.filter(([, options]) => options?.method === 'POST')
    expect(posted.map(([url, options]) => [url, JSON.parse(options.body)])).toEqual([['/api/extensions/connections', { connection: {} }]])
    expect(calls.some(row => row.method === 'save_settings')).toBe(false)
    expect(wrapper.text()).toContain('立即生效')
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
    const wrapper = mountTracked(App)
    await flushPromises()
    expect(wrapper.vm.ready).toBe(true)
    expect(calls.some(row => row.method === 'get_settings')).toBe(true)
    expect(wrapper.text()).not.toContain('浏览器来源尝试获取原图')
    await store.reset()
    await flushPromises()
    expect(calls.some(row => row.method === 'check_connectivity')).toBe(false)
    expect(fetcher.mock.calls.every(([url]) => url.startsWith('/api/extensions'))).toBe(true)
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
})
