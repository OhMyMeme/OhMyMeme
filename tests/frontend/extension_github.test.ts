import { afterEach, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ExtensionManager from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionManager.vue'

const id = 'vendor.unexpected'
const name = 'OhMyMeme-extension-' + id + '-v1.2.3-py3-none-any.zip'
const preview = 'a'.repeat(64)
const candidate = { plugin_id: id, label: '示例插件', name, size: 321, version: '1.2.3', target_tag: 'py3-none-any', preview }
const wrappers: VueWrapper[] = []
const existing = { id: 'already.installed', label: 'Existing extension', schema_version: 3, version: '1', can_use: false }

// 仅挂载内存展示桩，fetch 全为假响应，不启动浏览器。
const stubs = {
  ExtensionSlot: true,
  Modal: defineComponent({ props: ['show'], setup: (props, { slots }) => () => props['show'] ? h('section', { role: 'dialog' }, [slots['default']?.(), slots['footer']?.()]) : null }),
  Button: defineComponent({ props: ['disabled'], setup: (props, { slots }) => () => h('button', { disabled: props['disabled'] }, slots['default']?.()) }),
  Input: defineComponent({ props: ['value', 'type', 'disabled', 'autosize'], emits: ['update:value'], setup: (props, { emit }) => () => h(props['type'] === 'textarea' ? 'textarea' : 'input', { value: props['value'], disabled: props['disabled'], onInput: (event: Event) => emit('update:value', (event.target as HTMLInputElement).value) }) }),
}

function response(data: unknown, ok = true) { return { ok, status: ok ? 200 : 400, json: async () => ok ? { ok: true, status: 'success', data, failures: [] } : { ok: false, status: 'error', error: { code: (data as { error: string }).error, message: 'failed', retryable: false, details: {} } } } }
function fixture(candidates: unknown[] = [candidate]) {
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (url === '/api/extensions') return response({ api_version: 3, plugins: [existing] })
    if (url === '/api/extensions/github/discover') return response({ ok: true, ref: 'v2', candidates })
    if (url === '/api/extensions/github/install' || url === '/api/extensions/install') return response({ ok: true, plugin: id, version: '1.2.3' })
    if (url.endsWith('/enabled')) return response({ ok: true })
    if (url.endsWith('/settings')) return response({ ok: true, schema: { type: 'object', properties: {} }, values: {}, migration_required: [] })
    throw new Error('unexpected endpoint: ' + url + ' ' + String(options?.method))
  })
  vi.stubGlobal('fetch', fetcher)
  const wrapper = mount(ExtensionManager, { global: { stubs } })
  wrappers.push(wrapper)
  return { wrapper, fetcher }
}
function button(wrapper: VueWrapper, text: string) { return wrapper.findAll('button').find(value => value.text() === text)! }
async function discover(wrapper: VueWrapper) { await button(wrapper, '查找官方插件').trigger('click'); await flushPromises() }
function pluginSelect(wrapper: VueWrapper) { return wrapper.get('.github-field select') }

afterEach(() => { for (const wrapper of wrappers.splice(0)) wrapper.unmount(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('loads candidates on demand without manual input or installation', async () => {
  const { wrapper, fetcher } = fixture()
  await flushPromises()
  expect(fetcher.mock.calls.some(([url]) => url.includes('/github/'))).toBe(false)
  expect(wrapper.find('input:not([type="file"])').exists()).toBe(false)
  await discover(wrapper)
  const call = fetcher.mock.calls.find(([url]) => url.endsWith('/github/discover'))!
  expect(JSON.parse(String(call[1]?.body))).toEqual({})
  expect(pluginSelect(wrapper).text()).toContain('示例插件')
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/github/install'))).toBe(false)
  expect(button(wrapper, '安装所选插件')).toBeUndefined()
  expect(wrapper.text()).toContain('Existing extension')
})

it('auto-selects the only asset after plugin selection and installs its preview identity', async () => {
  const { wrapper, fetcher } = fixture()
  await discover(wrapper)
  await pluginSelect(wrapper).setValue(id)
  expect(wrapper.findAll('.github-field select')).toHaveLength(1)
  expect(wrapper.text()).toContain('1.2.3 · py3-none-any')
  await button(wrapper, '安装所选插件').trigger('click'); await flushPromises()
  const call = fetcher.mock.calls.find(([url]) => url.endsWith('/github/install'))!
  expect(JSON.parse(String(call[1]?.body))).toEqual({ ref: 'v2', plugin_id: id, asset_name: name, preview })
  expect(wrapper.text()).toContain('已安装 示例插件 1.2.3')
})

it('requires explicit version selection and clears it when switching plugins', async () => {
  const other = 'another.plugin'
  const { wrapper, fetcher } = fixture([
    candidate,
    { ...candidate, name: name.replace('1.2.3', '2.0.0'), version: '2.0.0' },
    { ...candidate, plugin_id: other, label: null, name: name.replace(id, other) },
  ])
  await discover(wrapper)
  const plugin = pluginSelect(wrapper)
  expect(plugin.text()).toContain(other)
  await plugin.setValue(id)
  const versions = wrapper.findAll('.github-field select')[1]!
  expect(versions.text()).toContain('2.0.0 · py3-none-any')
  expect(button(wrapper, '安装所选插件').attributes('disabled')).toBeDefined()
  await versions.setValue(name)
  expect(button(wrapper, '安装所选插件').attributes('disabled')).toBeUndefined()
  await plugin.setValue(other)
  await plugin.setValue(id)
  expect(button(wrapper, '安装所选插件').attributes('disabled')).toBeDefined()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/github/install'))).toBe(false)
})

it('explains missing payloads in Chinese without changing installed plugin state', async () => {
  const { wrapper, fetcher } = fixture([])
  await discover(wrapper)
  expect(wrapper.text()).toContain('没有适用于当前平台的插件')
  expect(wrapper.get('input[type="file"]').attributes('disabled')).toBeUndefined()
  expect(wrapper.text()).toContain('Existing extension')
  expect(fetcher.mock.calls.filter(([url]) => url === '/api/extensions')).toHaveLength(1)
  expect(button(wrapper, '安装所选插件')).toBeUndefined()
})

it('keeps the current plugin when server revalidation refuses installation', async () => {
  const { wrapper, fetcher } = fixture()
  await discover(wrapper)
  await pluginSelect(wrapper).setValue(id)
  fetcher.mockImplementationOnce(async () => response({ ok: false, error: 'release_preview_changed' }, false))
  await button(wrapper, '安装所选插件').trigger('click'); await flushPromises()
  expect(wrapper.text()).toContain('请重新查找官方插件')
  expect(button(wrapper, '安装所选插件')).toBeUndefined()
  expect(wrapper.text()).toContain('Existing extension')
})

it('preserves local ZIP upload and existing enable/config actions', async () => {
  const { wrapper, fetcher } = fixture()
  await flushPromises()
  const file = new File(['unit-only'], 'local.zip', { type: 'application/zip' })
  Object.defineProperty(file, 'arrayBuffer', { value: async () => new ArrayBuffer(8) })
  const input = wrapper.get('input[type="file"]')
  Object.defineProperty(input.element, 'files', { configurable: true, value: [file] })
  await input.trigger('change'); await flushPromises()
  expect(fetcher.mock.calls.some(([url]) => url === '/api/extensions/install')).toBe(true)
  await wrapper.get('button[aria-expanded]').trigger('click')
  await button(wrapper, '禁用（重启生效）').trigger('click'); await flushPromises()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/enabled'))).toBe(false)
  await button(wrapper, '取消').trigger('click')
  expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  await button(wrapper, '禁用（重启生效）').trigger('click')
  await button(wrapper, '确认禁用').trigger('click'); await flushPromises()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/enabled'))).toBe(true)
  await button(wrapper, '查看 / 编辑配置').trigger('click'); await flushPromises()
  expect(wrapper.find('textarea[aria-label="扩展配置 JSON"]').exists()).toBe(true)
  expect(fetcher.mock.calls.some(([url]) => url.includes('/api/plugins'))).toBe(false)
})
