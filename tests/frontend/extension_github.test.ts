import { afterEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { NSelect } from 'naive-ui'
import ExtensionManager from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionManager.vue'

const id = 'vendor.unexpected'
const name = 'OhMyMeme-extension-' + id + '-v1.2.3-py3-none-any.zip'
const preview = 'a'.repeat(64)
const candidate = { plugin_id: id, label: '示例插件', name, size: 321, version: '1.2.3', target_tag: 'py3-none-any', preview }
const wrappers: VueWrapper[] = []
const existing = { id: 'already.installed', label: 'Existing extension', schema_version: 3, version: '1', can_use: false }

// 仅挂载内存展示桩，fetch 全为假响应，不启动浏览器。
const stubs = { ExtensionSlot: true }
const official = { id: 'official', name: '官方仓库', url: 'https://github.com/OhMyMeme/OhMyMeme-Plugins.git', builtin: true }

function response(data: unknown, ok = true) { return { ok, status: ok ? 200 : 400, json: async () => ok ? { ok: true, status: 'success', data, failures: [] } : { ok: false, status: 'error', error: { code: (data as { error: string }).error, message: 'failed', retryable: false, details: {} } } } }
function githubError(code: string, details: Record<string, unknown> = {}) {
  return { ok: false, status: 403, json: async () => ({
    ok: false, status: 'error', error: { code, message: 'sensitive GitHub response', retryable: true, details },
  }) }
}
function fixture(candidates: unknown[] = [candidate]) {
  let installed = [existing]
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (url === '/api/extensions') return response({ api_version: 3, plugins: installed })
    if (url === '/api/extensions/repositories') return response({ repositories: [official] })
    if (url === '/api/extensions/repositories/discover') return response({ error: 'invalid_repository_index' }, false)
    if (url === '/api/extensions/github/discover') return response({ ok: true, ref: 'v2', candidates })
    if (url === '/api/extensions/github/install') {
      installed = [...installed, { ...existing, id, label: '示例插件', version: '1.2.3' }]
      return response({ ok: true, plugin: id, version: '1.2.3' })
    }
    throw new Error('unexpected endpoint: ' + url + ' ' + String(options?.method))
  })
  vi.stubGlobal('fetch', fetcher)
  const wrapper = mount(ExtensionManager, { global: { stubs } })
  wrappers.push(wrapper)
  return { wrapper, fetcher }
}
function button(wrapper: VueWrapper, text: string) { return wrapper.findAll('button').find(value => value.text() === text) }
async function manageRepositories(wrapper: VueWrapper) {
  await flushPromises()
  await wrapper.get('button[aria-label="管理仓库"]').trigger('click')
}
async function discover(wrapper: VueWrapper) {
  await manageRepositories(wrapper)
  await button(wrapper, '查找官方插件')!.trigger('click')
  await flushPromises()
}
function githubSelects(wrapper: VueWrapper) { return wrapper.findAll('.github-field').map(field => field.findComponent(NSelect)) }
function pluginSelect(wrapper: VueWrapper) { return wrapper.get('.github-field').findComponent(NSelect) }
async function choose(select: ReturnType<typeof pluginSelect>, value: string) {
  select.vm.$emit('update:value', value)
  await flushPromises()
}

afterEach(() => { for (const wrapper of wrappers.splice(0)) wrapper.unmount(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('loads candidates on demand without manual input or installation', async () => {
  const { wrapper, fetcher } = fixture()
  await flushPromises()
  expect(fetcher.mock.calls.some(([url]) => url.includes('/github/'))).toBe(false)
  expect(button(wrapper, '查找官方插件')).toBeUndefined()
  await manageRepositories(wrapper)
  expect(fetcher.mock.calls.some(([url]) => url.includes('/github/'))).toBe(false)
  await button(wrapper, '查找官方插件')!.trigger('click')
  await flushPromises()
  const call = fetcher.mock.calls.find(([url]) => url.endsWith('/github/discover'))!
  expect(JSON.parse(String(call[1]?.body))).toEqual({})
  expect(pluginSelect(wrapper).props('options')).toContainEqual({ value: id, label: `示例插件 · ${id}` })
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/github/install'))).toBe(false)
  expect(button(wrapper, '安装所选插件')).toBeUndefined()
  expect(wrapper.text()).toContain('Existing extension')
})

it('auto-selects the only asset after plugin selection and installs its preview identity', async () => {
  const { wrapper, fetcher } = fixture()
  await discover(wrapper)
  await choose(pluginSelect(wrapper), id)
  expect(pluginSelect(wrapper).props('value')).toBe(id)
  expect(githubSelects(wrapper)).toHaveLength(1)
  expect(wrapper.text()).toContain('1.2.3 · py3-none-any')
  await button(wrapper, '安装所选插件')!.trigger('click'); await flushPromises()
  const call = fetcher.mock.calls.find(([url]) => url.endsWith('/github/install'))!
  expect(JSON.parse(String(call[1]?.body))).toEqual({ ref: 'v2', plugin_id: id, asset_name: name, preview })
  expect(wrapper.text()).toContain('已安装 示例插件 1.2.3')
  expect(wrapper.get('.plugin-rows').text()).toContain('示例插件')
  expect(fetcher.mock.calls.filter(([url]) => url === '/api/extensions')).toHaveLength(2)
})

it('requires explicit version selection and clears it when switching plugins', async () => {
  const other = 'another.plugin'
  const secondName = name.replace('1.2.3', '2.0.0')
  const { wrapper, fetcher } = fixture([
    candidate,
    { ...candidate, name: secondName, version: '2.0.0' },
    { ...candidate, plugin_id: other, label: null, name: name.replace(id, other) },
  ])
  await discover(wrapper)
  const plugin = pluginSelect(wrapper)
  expect(plugin.props('options')).toContainEqual({ value: other, label: other })
  await choose(plugin, id)
  const versions = githubSelects(wrapper)[1]!
  expect(versions.props('options')).toEqual(expect.arrayContaining([
    { value: name, label: '1.2.3 · py3-none-any' },
    { value: secondName, label: '2.0.0 · py3-none-any' },
  ]))
  expect(button(wrapper, '安装所选插件')!.attributes('disabled')).toBeDefined()
  await choose(versions, name)
  expect(versions.props('value')).toBe(name)
  expect(button(wrapper, '安装所选插件')!.attributes('disabled')).toBeUndefined()
  await choose(plugin, other)
  await choose(plugin, id)
  expect(githubSelects(wrapper)[1]!.props('value') ?? '').toBe('')
  expect(button(wrapper, '安装所选插件')!.attributes('disabled')).toBeDefined()
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/github/install'))).toBe(false)
})

it('explains missing payloads in Chinese without changing installed plugin state', async () => {
  const { wrapper, fetcher } = fixture([])
  await discover(wrapper)
  expect(wrapper.text()).toContain('没有适用于当前平台的插件')
  expect(button(wrapper, '安装本地 ZIP')!.attributes('disabled')).toBeUndefined()
  expect(wrapper.get('input[type="file"]').attributes('disabled')).toBeUndefined()
  expect(wrapper.text()).toContain('Existing extension')
  expect(fetcher.mock.calls.filter(([url]) => url === '/api/extensions')).toHaveLength(1)
  expect(button(wrapper, '安装所选插件')).toBeUndefined()
})

it('keeps the current plugin when server revalidation refuses installation', async () => {
  const { wrapper, fetcher } = fixture()
  await discover(wrapper)
  await choose(pluginSelect(wrapper), id)
  fetcher.mockImplementationOnce(async () => response({ ok: false, error: 'release_preview_changed' }, false))
  await button(wrapper, '安装所选插件')!.trigger('click'); await flushPromises()
  expect(wrapper.text()).toContain('请重新查找官方插件')
  expect(button(wrapper, '安装所选插件')).toBeUndefined()
  expect(wrapper.text()).toContain('Existing extension')
})

it('gives a GitHub rate-limit recovery time and Token settings path during explicit discovery', async () => {
  const { wrapper, fetcher } = fixture()
  await manageRepositories(wrapper)
  const retry_at = 1780003600
  fetcher.mockImplementationOnce(async () => githubError('github_rate_limited', { retry_at, upstream: 'sensitive GitHub detail' }))
  await button(wrapper, '查找官方插件')!.trigger('click')
  await flushPromises()
  const alert = wrapper.get('[role=alert]').text()
  const recovery = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' }).format(retry_at * 1000)
  expect(alert).toContain(`可在 ${recovery} 后重试`)
  expect(alert).toContain('「设置 → 基础设置」配置 GitHub Token')
  expect(alert).not.toContain('sensitive GitHub')
  expect(wrapper.findAll('.github-field')).toHaveLength(0)
})

it('shows a safe error when GitHub refuses the selected attachment and preserves the installed list', async () => {
  const { wrapper, fetcher } = fixture()
  await discover(wrapper)
  await choose(pluginSelect(wrapper), id)
  fetcher.mockImplementationOnce(async () => githubError('github_forbidden'))
  await button(wrapper, '安装所选插件')!.trigger('click')
  await flushPromises()
  const alert = wrapper.get('[role=alert]').text()
  expect(alert).toContain('GitHub 拒绝访问')
  expect(alert).not.toContain('sensitive GitHub response')
  expect(wrapper.get('.plugin-rows').text()).toContain(existing.label)
})

it('keeps index failures visible and only discovers the official Release on request', async () => {
  const { wrapper, fetcher } = fixture()
  await flushPromises()
  const source = wrapper.get('.source-picker').findComponent(NSelect)
  await choose(source, official.id)
  expect(wrapper.get('[role="alert"]').text()).toContain('仓库索引格式无效')
  expect(fetcher.mock.calls.some(([url]) => url.includes('/github/'))).toBe(false)
  await discover(wrapper)
  expect(wrapper.get('[role="alert"]').text()).toContain('仓库索引格式无效')
  expect(source.props('value')).toBe(official.id)
  expect(pluginSelect(wrapper).props('options')).toContainEqual({ value: id, label: `示例插件 · ${id}` })
})

it('rejects malformed or ambiguous attachment previews', async () => {
  const { wrapper, fetcher } = fixture([{ ...candidate, preview: 'invalid' }])
  await discover(wrapper)
  expect(wrapper.get('[role="alert"]').text()).toContain('官方插件列表格式错误')
  expect(wrapper.findAll('.github-field')).toHaveLength(0)
  fetcher.mockImplementationOnce(async () => response({ ok: true, ref: 'v2', candidates: [candidate, candidate] }))
  await button(wrapper, '查找官方插件')!.trigger('click')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('重复附件')
  expect(button(wrapper, '安装所选插件')).toBeUndefined()
})
