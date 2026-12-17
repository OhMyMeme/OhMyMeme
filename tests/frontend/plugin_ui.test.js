import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { h, nextTick, ref } from 'vue'
// 组件库在收集阶段加载；用例仍重置业务模块，不将首次编译算作交互耗时。
import { NDialogProvider, NMessageProvider } from 'naive-ui'

const wrappers = []
function mockExtensions() {
  globalThis.fetch = vi.fn(async (url) => {
    let body
    if (url === '/api/extensions') body = { api_version: 3, plugins: [] }
    else if (url === '/api/extensions/github/token') body = { ok: true, configured: false }
    else throw new Error('unexpected endpoint: ' + url)
    return { ok: true, json: async () => ({ ok: true, status: 'success', data: body, failures: [] }) }
  })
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
  return { store }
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

beforeEach(() => { vi.useFakeTimers(); mockExtensions() })
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount())
  vi.clearAllTimers()
  vi.useRealTimers()
  delete globalThis.pywebview
  delete globalThis.fetch
})

it('loads, saves and resets the floating window group through the settings shell', async () => {
  const { store } = await loadFresh()
  const defaults = {
    hotkey: 'Ctrl+Alt+N',
    floating_position: 'cursor',
    floating_action: 'paste',
    floating_default: 'recent',
    floating_delay: 350,
    floating_preview: true,
    disable_auto_hide: false,
  }
  const calls = bridgeStub({ get_settings: defaults, reset_settings: defaults })
  const SettingsShell = (await import('../../src/ohmymeme/presentation/frontend/settings-vue/app/SettingsShell.vue')).default
  await store.loadSettings()
  const wrapper = mountTracked(SettingsShell, {
    global: { stubs: ['BaseGroup', 'DangerGroup', 'LogsGroup', 'BackupGroup', 'AboutGroup'] },
  })
  await wrapper.get('[data-group="floating"]').trigger('click')

  const action = wrapper.get('#s-floating-action')
  expect(action.element.value).toBe('paste')
  expect(wrapper.get(`#${action.attributes('aria-describedby')}`).text()).toContain('可能直接发到当前会话')
  await action.setValue('send')
  await wrapper.get('#s-floating-position').setValue('fixed')
  await wrapper.get('#s-floating-delay').setValue('0')
  await wrapper.get('#s-floating-delay').trigger('blur')
  expect(store.dirty.value).toBe(true)
  await clickButton(wrapper, '保存')
  expect(calls.find(row => row.method === 'save_settings')?.args[0]).toMatchObject({
    floating_action: 'send', floating_position: 'fixed', floating_delay: 0,
  })
  expect(store.dirty.value).toBe(false)

  await clickButton(wrapper, '恢复默认')
  expect(action.element.value).toBe('paste')
  expect(wrapper.get('#s-floating-position').element.value).toBe('cursor')
  expect(wrapper.get('#s-floating-delay').element.value).toBe('350')
})

describe('基础设置不依赖固定投影或扩展状态', () => {
  const tokenPath = '/api/extensions/github/token'
  const tokenResponse = data => ({ ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) })

  it('saves, replaces and clears the token independently of the settings draft', async () => {
    const { store } = await loadFresh()
    const calls = bridgeStub()
    const BaseGroup = (await import('../../src/ohmymeme/presentation/frontend/settings-vue/features/base/BaseGroup.vue')).default
    const fixture = 'synthetic-token-for-test'
    const replacement = 'synthetic-replacement-for-test'
    const serverOnlyValue = 'synthetic-unexpected-response-field'
    const fetcher = vi.fn()
      .mockResolvedValueOnce(tokenResponse({ ok: true, configured: false }))
      .mockResolvedValueOnce(tokenResponse({ ok: true, configured: true, token: serverOnlyValue }))
      .mockResolvedValueOnce(tokenResponse({ ok: true, configured: true }))
      .mockResolvedValueOnce(tokenResponse({ ok: true, configured: false }))
    globalThis.fetch = fetcher
    const wrapper = mountTracked(BaseGroup)
    await flushPromises()
    const input = wrapper.get('#s-github-token')
    expect(input.attributes('type')).toBe('password')
    expect(input.element.value).toBe('')
    expect(wrapper.text()).toContain('未配置')

    await input.setValue(` ${fixture} `)
    expect(fetcher).toHaveBeenCalledTimes(1)
    await clickButton(wrapper, '保存 Token')
    expect(wrapper.text()).toContain('已配置')
    expect(input.element.value).toBe('')
    expect(wrapper.html()).not.toContain(serverOnlyValue)

    await input.setValue(replacement)
    await clickButton(wrapper, '替换 Token')
    expect(input.element.value).toBe('')
    await clickButton(wrapper, '清除 Token')
    expect(wrapper.text()).toContain('未配置')
    expect(wrapper.findAll('button').some(button => button.text() === '清除 Token')).toBe(false)
    expect(fetcher.mock.calls.map(([url, options]) => [url, options.method, options.body && JSON.parse(options.body)])).toEqual([
      [tokenPath, 'GET', undefined],
      [tokenPath, 'POST', { operation: 'set', token: fixture }],
      [tokenPath, 'POST', { operation: 'set', token: replacement }],
      [tokenPath, 'POST', { operation: 'clear' }],
    ])
    expect(store.dirty.value).toBe(false)
    expect(calls.map(row => row.method)).toEqual(['get_storage_info'])
  })

  it('waits for a pending write across reopen and keeps error details out of the UI', async () => {
    await loadFresh()
    bridgeStub()
    const BaseGroup = (await import('../../src/ohmymeme/presentation/frontend/settings-vue/features/base/BaseGroup.vue')).default
    const fixture = 'synthetic-token-for-error-path'
    let rejectWrite
    const fetcher = vi.fn()
      .mockResolvedValueOnce(tokenResponse({ ok: true, configured: true }))
      .mockImplementationOnce(() => new Promise((_, reject) => { rejectWrite = reject }))
      .mockResolvedValueOnce(tokenResponse({ ok: true, configured: 'true', token: fixture }))
      .mockResolvedValueOnce(tokenResponse({ ok: true, configured: true }))
      .mockRejectedValueOnce(new Error(fixture))
    globalThis.fetch = fetcher
    const open = ref(true)
    const wrapper = mountTracked({ render: () => open.value ? h(BaseGroup) : null })
    await flushPromises()
    const input = wrapper.get('#s-github-token')
    expect(input.element.value).toBe('')
    await input.setValue(fixture)
    const save = wrapper.findAll('button').find(button => button.text() === '替换 Token')
    save.element.click()
    save.element.click()
    wrapper.findAll('button').find(button => button.text() === '清除 Token').element.click()
    await nextTick()
    expect(fetcher).toHaveBeenCalledTimes(2)
    expect(input.element.value).toBe('')
    expect(input.element.disabled).toBe(true)

    open.value = false
    await nextTick()
    open.value = true
    await flushPromises()
    expect(fetcher).toHaveBeenCalledTimes(2)
    rejectWrite(new Error(fixture))
    await flushPromises()
    expect(wrapper.get('[role=alert]').text()).toBe('无法读取 GitHub Token 配置状态。')
    expect(wrapper.html()).not.toContain(fixture)
    await clickButton(wrapper, '重试读取状态')
    expect(wrapper.text()).toContain('已配置')

    await clickButton(wrapper, '清除 Token')
    expect(wrapper.get('[role=alert]').text()).toBe('清除 GitHub Token 失败，请重新读取配置状态。')
    expect(wrapper.html()).not.toContain(fixture)
    expect(wrapper.get('#s-github-token').element.disabled).toBe(true)
  })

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
    expect([...nav.querySelectorAll('[data-group]')].map(row => row.dataset.group)).toEqual(['base', 'floating', 'danger', 'logs', 'backup', 'about'])
    expect(calls.some(row => row.method === 'get_settings')).toBe(true)
    expect(document.querySelector('.workspace-panel').textContent).not.toContain('安装本地 ZIP')
    await store.reset()
    await flushPromises()
    expect(calls.some(row => row.method === 'check_connectivity')).toBe(false)
    expect(fetcher.mock.calls.every(([url]) => url.startsWith('/api/extensions'))).toBe(true)
  })

  it('clears a bound hotkey from the input and shows the button again after rebinding', async () => {
    const { store } = await loadFresh()
    const calls = bridgeStub()
    const WorkspacePanels = (await import('../../src/ohmymeme/presentation/frontend/settings-vue/app/WorkspacePanels.vue')).default
    mountTracked({ render: () => h(NMessageProvider, null, () => h(NDialogProvider, null, () =>
      h(WorkspacePanels, { panel: 'settings' }))) }, { attachTo: document.body, global: { stubs: { Transition: false } } })
    await flushPromises()
    const input = document.querySelector('#s-hotkey')
    const clear = () => document.querySelector('button[aria-label="清除快捷键"]')
    input.focus()
    input.click()
    await nextTick()
    clear().dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }))
    clear().click()
    await flushPromises()
    expect(input.value).toBe('无快捷键')
    expect(clear()).toBeNull()
    expect(document.activeElement).toBe(input)
    expect(store.dirty.value).toBe(true)
    expect(calls.some(c => c.method === 'save_settings')).toBe(false)
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true }))
    await flushPromises()
    expect(calls.find(c => c.method === 'save_settings')?.args[0]).toMatchObject({ hotkey: 'none' })
    input.click()
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))
    await nextTick()
    expect(input.value).toBe('Ctrl+K')
    expect(clear()).not.toBeNull()
  })

  it('uses independent masked panels and routes settings close through the dirty confirmation', async () => {
    const { store } = await loadFresh()
    const calls = bridgeStub()
    const fetcher = globalThis.fetch
    const tokenRequests = () => fetcher.mock.calls.filter(([url]) => url === tokenPath)
    const WorkspacePanels = (await import('../../src/ohmymeme/presentation/frontend/settings-vue/app/WorkspacePanels.vue')).default
    const panel = ref(null)
    const close = vi.fn(() => { panel.value = null })
    const wrapper = mountTracked({ render: () => h(NMessageProvider, null, () => h(NDialogProvider, null, () => [
      h('button', { onClick: () => { panel.value = 'settings' } }, '打开设置'),
      h(WorkspacePanels, { panel: panel.value, onClose: close }),
    ])) }, { attachTo: document.body, global: { stubs: { Transition: false } } })
    expect(tokenRequests()).toHaveLength(0)
    const trigger = wrapper.get('button').element
    trigger.focus()
    trigger.click()
    await flushPromises()

    const settings = document.querySelector('.workspace-panel')
    expect(tokenRequests()).toHaveLength(1)
    expect(settings.getAttribute('aria-modal')).toBe('true')
    expect(document.getElementById(settings.getAttribute('aria-labelledby')).textContent).toBe('设置')
    expect(document.activeElement).toBe(settings.querySelector('[aria-label="关闭设置"]'))
    settings.querySelector('[data-group="danger"]').click()
    await nextTick()
    expect(settings.querySelector('[data-group="danger"]').getAttribute('aria-current')).toBe('true')
    expect(isVisible(settings.querySelector('#s-hotkey'))).toBe(false)
    settings.querySelector('[data-group="base"]').click()
    await nextTick()
    expect(isVisible(settings.querySelector('#s-hotkey'))).toBe(true)
    settings.querySelector('[aria-label="关闭设置"]').focus()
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
    expect(tokenRequests()).toHaveLength(1)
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

  it('edits and saves the four sync prompts without saving legacy sync policy', async () => {
    const { store } = await loadFresh()
    const calls = bridgeStub({ get_settings: {
      hotkey: 'Ctrl+Alt+N',
      sync_connection: { plugin_id: 'test.store', service_id: 'objects', arguments: {} },
      sync_auto_fetch_index: true,
      sync_auto_sync: true,
      sync_auto_remove_local: true,
      sync_delete_remote: true,
      sync_remove_local: true,
      sync_hide_upload_warning: true,
      sync_threads: 5,
      sync_interval_minutes: 15,
      show_upload_done: false,
    } })
    await store.loadSettings()
    const BaseGroup = (await import('../../src/ohmymeme/presentation/frontend/settings-vue/features/base/BaseGroup.vue')).default
    const wrapper = mountTracked(BaseGroup)
    await flushPromises()

    const options = {
      '上传时显示进度条': true,
      '上传完成时显示提示': false,
      '下载时显示进度条': true,
      '下载完成时显示提示': true,
    }
    for (const [label, checked] of Object.entries(options)) {
      const checkbox = wrapper.findAll('[role="checkbox"]').find(row => row.text() === label)
      expect(checkbox.attributes('aria-checked')).toBe(String(checked))
      await checkbox.trigger('click')
      expect(checkbox.attributes('aria-checked')).toBe(String(!checked))
    }
    expect(store.dirty.value).toBe(true)
    expect(calls.some(row => row.method === 'save_settings')).toBe(false)

    await store.save()
    const payload = calls.find(row => row.method === 'save_settings').args[0]
    expect(payload).toMatchObject({
      show_upload_progress: false,
      show_upload_done: true,
      show_download_progress: false,
      show_download_done: false,
    })
    expect(Object.keys(payload).filter(key => key.startsWith('sync_'))).toEqual([])
    expect(store.dirty.value).toBe(false)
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
