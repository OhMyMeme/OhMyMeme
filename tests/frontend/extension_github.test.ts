import { afterEach, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ExtensionManager from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionManager.vue'

const id = 'vendor.unexpected'
const name = 'OhMyMeme-extension-' + id + '-v1.2.3-py3-none-any.zip'
const wrappers: VueWrapper[] = []
const existing = { id: 'already.installed', label: 'Existing extension', schema_version: 3, version: '1', can_use: false }

// 仅挂载内存展示桩，fetch 全为假响应，不启动浏览器。
const stubs = {
  ExtensionSlot: true,
  Button: defineComponent({ props: ['disabled'], setup: (props, { slots }) => () => h('button', { disabled: props['disabled'] }, slots['default']?.()) }),
  Input: defineComponent({ props: ['value', 'type', 'disabled', 'autosize'], emits: ['update:value'], setup: (props, { emit }) => () => h(props['type'] === 'textarea' ? 'textarea' : 'input', { value: props['value'], disabled: props['disabled'], onInput: (event: Event) => emit('update:value', (event.target as HTMLInputElement).value) }) }),
  Select: defineComponent({ props: ['value', 'options', 'disabled'], emits: ['update:value'], setup: (props, { emit }) => () => h('select', { value: props['value'] || '', disabled: props['disabled'], onChange: (event: Event) => emit('update:value', (event.target as HTMLSelectElement).value) }, [h('option', { value: '' }, '选择 ZIP'), ...((props['options'] || []) as { value: string; label: string }[]).map(option => h('option', { value: option.value }, option.label))]) }),
}

function response(data: unknown, ok = true) { return { ok, status: ok ? 200 : 400, json: async () => ok ? { ok: true, status: 'success', data, failures: [] } : { ok: false, status: 'error', error: { code: (data as { error: string }).error, message: 'failed', retryable: false, details: {} } } } }
function fixture(assets: unknown[] = [{ name, size: 321, version: '1.2.3', target_tag: 'py3-none-any' }]) {
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (url === '/api/extensions') return response({ api_version: 3, plugins: [existing] })
    if (url === '/api/extensions/github/inspect') return response({ ok: true, repo: 'someone/repo', ref: 'v2', plugin_id: id, assets })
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
async function fill(wrapper: VueWrapper) {
  await wrapper.get('input[aria-label="GitHub 仓库"]').setValue('someone/repo')
  await wrapper.get('input[aria-label="GitHub 插件 ID"]').setValue(id)
  await wrapper.get('input[aria-label="GitHub Release ref"]').setValue('v2')
}
async function inspect(wrapper: VueWrapper) { await button(wrapper, '读取 Release 制品').trigger('click'); await flushPromises() }

afterEach(() => { for (const wrapper of wrappers.splice(0)) wrapper.unmount(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('starts without preset repository or identity and never installs on inspect', async () => {
  const { wrapper, fetcher } = fixture()
  await flushPromises()
  expect((wrapper.get('input[aria-label="GitHub 仓库"]').element as HTMLInputElement).value).toBe('')
  expect((wrapper.get('input[aria-label="GitHub 插件 ID"]').element as HTMLInputElement).value).toBe('')
  await fill(wrapper); await inspect(wrapper)
  const call = fetcher.mock.calls.find(([url]) => url.endsWith('/github/inspect'))!
  expect(JSON.parse(String(call[1]?.body))).toEqual({ repo: 'someone/repo', ref: 'v2', plugin_id: id })
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/github/install'))).toBe(false)
  expect(button(wrapper, '安装所选 Release ZIP').attributes('disabled')).toBeDefined()
  expect(wrapper.text()).toContain('Existing extension')
})

it('installs only an explicitly selected actual asset name without a frontend URL', async () => {
  const { wrapper, fetcher } = fixture()
  await flushPromises(); await fill(wrapper); await inspect(wrapper)
  await wrapper.get('select[aria-label="GitHub Release ZIP"]').setValue(name)
  await button(wrapper, '安装所选 Release ZIP').trigger('click'); await flushPromises()
  const call = fetcher.mock.calls.find(([url]) => url.endsWith('/github/install'))!
  expect(JSON.parse(String(call[1]?.body))).toEqual({ repo: 'someone/repo', ref: 'v2', plugin_id: id, asset_name: name })
  expect(wrapper.text()).toContain('已安装：' + id + ' 1.2.3')
  expect(wrapper.text()).toContain('不代表运行时或正式发布已验证')
})

it('clears the asset selection when repository, id or ref changes', async () => {
  const { wrapper, fetcher } = fixture()
  await flushPromises(); await fill(wrapper); await inspect(wrapper)
  await wrapper.get('select[aria-label="GitHub Release ZIP"]').setValue(name)
  await wrapper.get('input[aria-label="GitHub Release ref"]').setValue('other')
  expect(wrapper.findAll('option').some(option => option.text().includes(name))).toBe(false)
  expect(button(wrapper, '安装所选 Release ZIP').attributes('disabled')).toBeDefined()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/github/install'))).toBe(false)
})

it('explains missing payloads in Chinese without changing installed plugin state', async () => {
  const { wrapper, fetcher } = fixture([])
  await flushPromises(); await fill(wrapper); await inspect(wrapper)
  expect(wrapper.text()).toContain('需要先构建并发布 payload')
  expect(wrapper.text()).toContain('当前已安装插件保持不变')
  expect(wrapper.text()).toContain('Existing extension')
  expect(fetcher.mock.calls.filter(([url]) => url === '/api/extensions')).toHaveLength(1)
  expect(button(wrapper, '安装所选 Release ZIP').attributes('disabled')).toBeDefined()
})

it('keeps the current plugin when server revalidation refuses installation', async () => {
  const { wrapper, fetcher } = fixture()
  await flushPromises(); await fill(wrapper); await inspect(wrapper)
  await wrapper.get('select[aria-label="GitHub Release ZIP"]').setValue(name)
  fetcher.mockImplementationOnce(async () => response({ ok: false, error: 'payload_build_required' }, false))
  await button(wrapper, '安装所选 Release ZIP').trigger('click'); await flushPromises()
  expect(wrapper.text()).toContain('当前已安装插件保持不变')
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
  await button(wrapper, '禁用（重启生效）').trigger('click'); await flushPromises()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/enabled'))).toBe(true)
  await button(wrapper, '查看 / 编辑配置').trigger('click'); await flushPromises()
  expect(wrapper.find('textarea[aria-label="扩展配置 JSON"]').exists()).toBe(true)
  expect(fetcher.mock.calls.some(([url]) => url.includes('/api/plugins'))).toBe(false)
})
