import { afterEach, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { NSelect } from 'naive-ui'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ExtensionManager from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionManager.vue'
import { isVersionNewer } from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/repositoryApi'
import exampleIndex from '../../schemas/plugin-repository/index.example.json'

const base = '/api/extensions/repositories'
const preview = 'a'.repeat(64)
const { assets, ...example } = exampleIndex.plugins[0]!
const { name, tag, ref } = assets[0]!
const { id } = example
const asset = { name, tag, ref }
const candidate = { ...example, compatible: true, reason: '', asset }
const legacy = { id, label: '旧插件', schema_version: 1, version: '0.9.0', can_use: false }
const official = { id: 'official', name: '官方仓库', url: 'https://github.com/OhMyMeme/OhMyMeme-Plugins.git', builtin: true }
const other = { id: 'b'.repeat(32), name: '另一个仓库', url: exampleIndex.repository.url, builtin: false }
const newId = 'c'.repeat(32)
const wrappers: VueWrapper[] = []
const Modal = defineComponent({
  props: { show: Boolean },
  setup: (props, { slots }) => () => props.show ? h('section', { role: 'dialog' }, [slots['default']?.(), slots['footer']?.()]) : null,
})

type MockResponse = { ok: boolean; json: () => Promise<unknown> }
function response(data: unknown): MockResponse { return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) } }
function failed(code: string, details: Record<string, unknown> = {}): MockResponse {
  return { ok: false, json: async () => ({ ok: false, status: 'error', error: { code, message: 'sensitive server message', retryable: false, details } }) }
}

function fixture(installed: (typeof legacy & { configured_enabled?: boolean; source?: { kind: string; repository_url?: string; repository_id?: string } })[] = [legacy]) {
  let sources = [official, other]
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    const body = options?.body ? JSON.parse(String(options.body)) : {}
    const repository = sources.find(row => row.id === body.repository_id) ?? official
    if (url === '/api/extensions') return response({ api_version: 3, plugins: installed })
    if (url === `/api/extensions/${id}/enabled`) {
      installed = installed.map(plugin => plugin.id === id ? { ...plugin, configured_enabled: body.enabled } : plugin)
      return response({ ok: true })
    }
    if (url === `/api/extensions/${id}/uninstall`) {
      installed = installed.filter(plugin => plugin.id !== id)
      return response({ ok: true })
    }
    if (url === base && options?.method === 'GET') return response({ repositories: sources })
    if (url === base + '/discover') return response({ repository, plugins: [{ ...candidate, name: repository.name + '插件' }] })
    if (url === base + '/inspect') {
      const current = installed.find(plugin => plugin.id === body.plugin_id)
      const requires_source_confirmation = !!(current && current.source?.repository_url?.toLowerCase() !== repository.url.toLowerCase())
      return response({ repository, plugin: candidate, asset: { ...asset, size: 51000, sha256: assets[0]!.sha256 }, preview, requires_source_confirmation })
    }
    if (url === base + '/install') return response({ ok: true, plugin: id, version: candidate.version })
    if (url === base + '/preview') return response({ repository: { id: '', name: '预览仓库', url: body.url, builtin: false }, plugins: [candidate], preview })
    if (url === base && options?.method === 'POST') {
      const saved = { ...other, id: body.repository_id ?? newId, name: '预览仓库', url: body.url }
      sources = [...sources.filter(row => row.id !== saved.id), saved]
      return response({ repository: saved })
    }
    if (url === base + '/remove') { sources = sources.filter(row => row.id !== body.repository_id); return response({ ok: true }) }
    throw new Error(`Unexpected endpoint ${url}`)
  })
  vi.stubGlobal('fetch', fetcher)
  const wrapper = mount(ExtensionManager, { global: { stubs: { ExtensionSlot: true, Modal } } })
  wrappers.push(wrapper)
  const button = (text: string) => wrapper.findAll('button').find(value => value.text() === text)
  const source = () => wrapper.get('.source-picker').findComponent(NSelect)
  const requests = (path: string) => fetcher.mock.calls.filter(([url, options]) => url === base + path && options?.method === 'POST').map(([, options]) => JSON.parse(String(options?.body)))
  const click = async (text: string) => { await button(text)!.trigger('click'); await flushPromises() }
  const choose = async (value: string) => { source().vm.$emit('update:value', value); await flushPromises() }
  return { wrapper, fetcher, source, button, requests, click, choose }
}

afterEach(() => { for (const wrapper of wrappers.splice(0)) wrapper.unmount(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('lists installed plugins initially and discovers sources explicitly, keeping identical IDs distinct across sources', async () => {
  const { wrapper, source, requests, choose, button } = fixture()
  await flushPromises()
  expect(requests('/discover')).toEqual([])
  expect(source().props('value')).toBe('')
  expect(source().props('options')).toEqual([
    { value: '', label: '已安装' },
    { value: official.id, label: `${official.name} · ${official.url}` },
    { value: other.id, label: `${other.name} · ${other.url}` },
  ])
  expect(wrapper.get('.plugin-detail h2').text()).toBe(legacy.label)
  expect(button('卸载')!.attributes('disabled')).toBeUndefined()
  await choose(official.id)
  expect(wrapper.get('.plugin-detail h2').text()).toBe('官方仓库插件')
  await choose(other.id)
  expect(wrapper.get('.plugin-detail h2').text()).toBe('另一个仓库插件')
  expect(requests('/discover')).toEqual([{ repository_id: official.id }, { repository_id: other.id }])
  expect(requests('/inspect')).toEqual([])
  expect(requests('/install')).toEqual([])
})

it('checks the recorded installation repository online and reuses the upgrade confirmation', async () => {
  const installed = { ...legacy, schema_version: 3, source: { kind: 'plugin-repository', repository_id: other.id, repository_url: other.url } }
  const { wrapper, source, requests, click } = fixture([installed])
  await flushPromises()
  expect(requests('/discover')).toEqual([])

  await click('检查更新')

  expect(source().props('value')).toBe('')
  expect(requests('/discover')).toEqual([{ repository_id: other.id, force: true }])
  expect(wrapper.get('.plugin-detail [role=status]').text()).toBe(`可升级至 ${candidate.version}`)
  expect(requests('/inspect')).toEqual([])
  await click('升级')
  expect(requests('/inspect')).toEqual([{ repository_id: other.id, plugin_id: id, version: candidate.version }])
  expect(wrapper.get('[role=dialog] dl').text()).toContain(`${legacy.version} → ${candidate.version}`)
  expect(requests('/install')).toEqual([])
  await click('确认升级')
  expect(requests('/install')).toEqual([{ repository_id: other.id, plugin_id: id, version: candidate.version, preview }])
})

it.each([
  { repository_id: other.id },
  { repository_url: other.url.replace(/\.git$/, '/').toUpperCase() },
  { repository_id: official.id, repository_url: other.url },
])('matches an installation by ID or canonical URL without following a repointed ID (%j)', async metadata => {
  const { wrapper, requests, click, button } = fixture([
    { ...legacy, version: candidate.version, source: { kind: 'plugin-repository', ...metadata } },
  ])
  await flushPromises()
  await click('检查更新')
  expect(requests('/discover')).toEqual([{ repository_id: other.id, force: true }])
  expect(wrapper.get('.plugin-detail [role=status]').text()).toBe('已是最新版本')
  expect(button('升级')).toBeUndefined()
})

it.each([
  undefined,
  { kind: 'local-zip' },
  { kind: 'plugin-repository', repository_id: official.id, repository_url: 'https://github.com/example-org/removed.git' },
])('offers manual source selection when the recorded repository cannot be resolved (%j)', async source => {
  const { wrapper, requests, click } = fixture([{ ...legacy, ...(source && { source }) }])
  await flushPromises()
  await click('检查更新')
  expect(wrapper.get('.plugin-detail [role=alert]').text()).toContain('手动选择')
  expect(requests('/discover')).toEqual([])
})

it('reports failed checks without offering an upgrade from stale cache or an incompatible release', async () => {
  const { wrapper, fetcher, requests, click, button } = fixture([
    { ...legacy, source: { kind: 'plugin-repository', repository_id: other.id } },
  ])
  await flushPromises()
  fetcher.mockImplementationOnce(async () => failed('github_request_failed'))
  await click('检查更新')
  expect(wrapper.get('.plugin-detail [role=alert]').text()).toContain('请重试')
  expect(button('升级')).toBeUndefined()

  fetcher.mockImplementationOnce(async () => response({ repository: other, plugins: [candidate],
    cache: { state: 'stale', fetched_at: 1780000000, reason: 'github_rate_limited' },
  }))
  await click('检查更新')
  expect(wrapper.get('.plugin-detail [role=alert]').text()).toContain('请求已被限流')
  expect(button('升级')).toBeUndefined()

  fetcher.mockImplementationOnce(async () => response({ repository: other, plugins: [{ ...candidate, compatible: false, asset: null }] }))
  await click('检查更新')
  expect(wrapper.get('.plugin-detail [role=status]').text()).toContain(`仓库版本 ${candidate.version} 当前不可升级`)
  expect(button('升级')).toBeUndefined()
  expect(requests('/discover')).toEqual(Array.from({ length: 3 }, () => ({ repository_id: other.id, force: true })))
})

it('keeps a pending check scoped to the selected plugin even when the user switches away and back', async () => {
  const { wrapper, fetcher, click, button, requests } = fixture([
    { ...legacy, source: { kind: 'plugin-repository', repository_id: other.id } },
    { ...legacy, id: 'second.plugin', label: '第二项' },
  ])
  await flushPromises()
  let resolve!: (result: MockResponse) => void
  fetcher.mockImplementationOnce(() => new Promise(done => { resolve = done }))
  await click('检查更新')
  expect(wrapper.get('.plugin-detail [role=status]').text()).toBe('正在检查更新…')
  await click('检查更新')
  expect(requests('/discover')).toHaveLength(1)

  await wrapper.findAll('.plugin-row')[1]!.trigger('click')
  await wrapper.findAll('.plugin-row')[0]!.trigger('click')
  resolve(response({ repository: other, plugins: [candidate] }))
  await flushPromises()
  expect(wrapper.get('.plugin-detail [role=status]').text()).toBe('')
  expect(button('升级')).toBeUndefined()
})

it('revokes a pending upgrade preview when a refresh changes the installed source metadata', async () => {
  const installed = { ...legacy, source: { kind: 'plugin-repository', repository_url: other.url } }
  const { wrapper, fetcher, click, button, requests } = fixture([installed])
  await flushPromises()
  await click('检查更新')
  let resolve!: (result: MockResponse) => void
  fetcher.mockImplementationOnce(() => new Promise(done => { resolve = done }))
  await click('升级')
  fetcher.mockImplementationOnce(async () => response({ api_version: 3, plugins: [
    { ...installed, source: { ...installed.source, repository_url: official.url } },
  ] }))
  window.dispatchEvent(new Event('focus'))
  await flushPromises()
  resolve(response({ repository: other, plugin: candidate, asset: { ...asset, size: 51000, sha256: assets[0]!.sha256 },
    preview, requires_source_confirmation: false,
  }))
  await flushPromises()

  expect(wrapper.find('[role=dialog]').exists()).toBe(false)
  expect(button('升级')).toBeUndefined()
  await click('检查更新')
  expect(requests('/discover')).toEqual([{ repository_id: other.id, force: true }, { repository_id: official.id, force: true }])
})

it('browses the built-in repository only after clicking its empty-state action', async () => {
  const { wrapper, source, fetcher, requests, click } = fixture([])
  const discoveryRequests = () => fetcher.mock.calls.filter(([url]) => url.endsWith('/discover'))
  document.body.append(wrapper.element)
  await flushPromises()
  expect(wrapper.text()).toContain('尚未安装插件')
  expect(wrapper.find('.plugin-detail').exists()).toBe(false)
  expect(wrapper.get('input[role="combobox"]').attributes('aria-label')).toBe('插件来源')
  expect(source().props('value')).toBe('')
  expect(discoveryRequests()).toEqual([])

  await click('浏览官方插件')

  expect(source().element.contains(document.activeElement)).toBe(true)
  expect(source().props('value')).toBe(official.id)
  expect(requests('/discover')).toEqual([{ repository_id: official.id }])
  expect(discoveryRequests().map(([url]) => url)).toEqual([base + '/discover'])
  expect(wrapper.get('.plugin-detail h2').text()).toBe('官方仓库插件')
})

it('requires confirmation to disable or uninstall and reloads the installed state', async () => {
  const { wrapper, fetcher, click } = fixture([{ ...legacy, schema_version: 3, configured_enabled: true }])
  await flushPromises()
  const mutations = () => fetcher.mock.calls.filter(([url]) => url.endsWith('/enabled') || url.endsWith('/uninstall'))

  await wrapper.get('[aria-label="启用插件"]').trigger('click')
  expect(wrapper.get('[role="dialog"]').text()).toContain(legacy.label)
  expect(mutations()).toEqual([])
  await click('取消')
  expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  expect(mutations()).toEqual([])

  await wrapper.get('[aria-label="启用插件"]').trigger('click')
  await click('确认禁用')
  expect(mutations()).toEqual([[`/api/extensions/${id}/enabled`, expect.objectContaining({ method: 'POST', body: '{"enabled":false}' })]])
  expect(wrapper.get('[aria-label="启用插件"]').attributes('aria-checked')).toBe('false')

  await click('卸载')
  expect(wrapper.get('[role="dialog"]').text()).toContain(legacy.label)
  expect(mutations()).toHaveLength(1)
  await click('确认卸载')
  expect(mutations()[1]).toEqual([`/api/extensions/${id}/uninstall`, expect.objectContaining({ method: 'POST', body: '{}' })])
  expect(wrapper.text()).toContain('尚未安装插件')
})

it('shows only the plugin switch for an object-storage plugin and leaves connection settings to the settings panel', async () => {
  const descriptor = { actions: [], contributes: [], services: [{ id: 'store', protocol: 'object-store', version: 1 }] }
  const plugin = { ...legacy, schema_version: 3, configured_enabled: true, can_use: true, descriptor }
  const { wrapper, fetcher } = fixture([plugin])
  await flushPromises()
  expect(wrapper.findAll('[role=switch]').map(row => row.attributes('aria-label'))).toEqual(['启用插件'])
  expect(wrapper.find('[aria-label="公共同步连接"]').exists()).toBe(false)
  expect(fetcher.mock.calls.some(([url]) => url.startsWith('/api/extensions/connections'))).toBe(false)
})

it('dismisses uninstall confirmation if a refresh replaces the installed revision', async () => {
  const { wrapper, fetcher, click } = fixture()
  await flushPromises()
  await click('卸载')
  expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
  fetcher.mockImplementationOnce(async () => response({ api_version: 3, plugins: [{ ...legacy, version: '1.0.0' }] }))
  window.dispatchEvent(new Event('focus'))
  await flushPromises()
  expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  expect(wrapper.get('.plugin-detail').text()).toContain('1.0.0')
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/uninstall'))).toBe(false)
})

it('rechecks the enabled intent when the installed revision stays the same', async () => {
  const plugin = { ...legacy, schema_version: 3, configured_enabled: true }
  const { wrapper, fetcher, click } = fixture([plugin])
  await flushPromises()
  await wrapper.get('[aria-label="启用插件"]').trigger('click')
  fetcher.mockImplementationOnce(async () => response({ api_version: 3, plugins: [{ ...plugin, configured_enabled: false }] }))
  window.dispatchEvent(new Event('focus'))
  await flushPromises()
  expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
  await click('确认禁用')
  expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  expect(wrapper.get('[aria-label="启用插件"]').attributes('aria-checked')).toBe('false')
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/enabled'))).toBe(false)
})

it('checks before opening the install dialog, hides technical details and requires explicit confirmation', async () => {
  const { wrapper, requests, choose, click } = fixture([])
  await flushPromises()
  await choose(official.id)
  await click('安装')
  const dialog = wrapper.get('[role=dialog]')
  expect(dialog.attributes('aria-label')).toBe(`确认安装 ${candidate.name}？`)
  const summary = dialog.get('dl').text()
  for (const field of [candidate.version, 'OhMyMeme 官方仓库', 'Windows 64 位', '51 KB', '兼容']) expect(summary).toContain(field)
  const details = dialog.get('details')
  expect(details.attributes('open')).toBeUndefined()
  for (const field of [official.url, tag, ref, name, assets[0]!.sha256]) {
    expect(details.text()).toContain(field)
    expect(summary).not.toContain(field)
  }
  await click('取消')
  expect(wrapper.find('[role=dialog]').exists()).toBe(false)
  expect(requests('/install')).toEqual([])
  await click('安装')
  expect(requests('/inspect')).toHaveLength(2)
  await click('确认安装')
  expect(requests('/install')).toEqual([{ repository_id: official.id, plugin_id: id, version: candidate.version, preview }])
})

it('requires a separate source and attachment confirmation before upgrading a legacy installation', async () => {
  const { wrapper, requests, choose, click } = fixture()
  await flushPromises()
  await choose(other.id)
  await click('升级')
  expect(requests('/inspect')).toEqual([{ repository_id: other.id, plugin_id: id, version: candidate.version }])
  expect(requests('/install')).toEqual([])
  expect(wrapper.get('[role=dialog] dl').text()).toContain(`${legacy.version} → ${candidate.version}`)
  expect(wrapper.get('[role=dialog] dl').text()).toContain('example-org/example-plugins')
  expect(wrapper.text()).toContain(asset.name)
  expect(wrapper.text()).toContain('来源未知')
  await click('确认升级')
  expect(requests('/install')).toEqual([{ repository_id: other.id, plugin_id: id, version: candidate.version, preview, confirm_source: true }])
})

it.each([true, false])('shows a recorded source and only submits source confirmation for a cross-repository upgrade (%s)', async crosses => {
  const installed = { ...legacy, schema_version: 3, source: { kind: 'plugin-repository', repository_url: official.url } }
  const { wrapper, requests, choose, click } = fixture([installed])
  await flushPromises()
  expect(wrapper.get('.plugin-detail').text()).toContain(official.url)
  await choose(crosses ? other.id : official.id)
  await click('升级')
  expect(requests('/install')).toEqual([])
  expect(wrapper.text().includes('确认后将改用上方仓库')).toBe(crosses)
  await click('确认升级')
  expect(requests('/install')).toEqual([{ repository_id: crosses ? other.id : official.id, plugin_id: id,
    version: candidate.version, preview, ...(crosses ? { confirm_source: true } : {}),
  }])
})

it('reports failed install revalidation, clears the stale confirmation and preserves the installed version', async () => {
  const { wrapper, fetcher, choose, click, button } = fixture()
  await flushPromises()
  await choose(official.id)
  await click('升级')
  fetcher.mockImplementationOnce(async () => failed('repository_preview_changed'))
  await click('确认升级')
  expect(wrapper.get('[role=alert]').text()).toContain('请刷新仓库后重试')
  expect(button('确认升级')).toBeUndefined()
  expect(wrapper.get('.plugin-detail').text()).toContain(legacy.version)
})

it('ignores an older discovery response after changing source and preserves the selected plugin on refresh', async () => {
  const { wrapper, fetcher, choose } = fixture()
  await flushPromises()
  let resolve!: (value: ReturnType<typeof response>) => void
  fetcher.mockImplementationOnce(() => new Promise(done => { resolve = done }))
  await choose(official.id)
  await choose(other.id)
  resolve(response({ repository: official, plugins: [candidate], cache: { state: 'stale', fetched_at: 1780000000, reason: 'github_rate_limited' } }))
  await flushPromises()
  expect(wrapper.text()).not.toContain('过期缓存')
  expect(wrapper.get('.plugin-detail h2').text()).toBe('另一个仓库插件')
  const plugin = { ...candidate, id: 'second.plugin', name: '第二项' }
  const fallback = fetcher.getMockImplementation()!
  fetcher.mockImplementation((url, options) => url === base + '/discover' ? Promise.resolve(response({ repository: other, plugins: [candidate, plugin] })) : fallback(url, options))
  const refresh = (wrapper.vm as unknown as { refresh: () => Promise<void> }).refresh
  await refresh()
  await wrapper.findAll('.plugin-row')[1]!.trigger('click')
  await refresh()
  expect(wrapper.get('.plugin-detail h2').text()).toBe('第二项')
})

it('uses the server cache on source changes and replaces stale cache notices after a forced refresh', async () => {
  const { wrapper, fetcher, choose, requests } = fixture()
  await flushPromises()
  const fetched_at = 1780000000
  const retry_at = fetched_at + 3600
  const normal = fetcher.getMockImplementation()!
  let attempts = 0
  fetcher.mockImplementation((url, options) => {
    if (url !== base + '/discover' || JSON.parse(String(options?.body)).repository_id !== official.id) return normal(url, options)
    const cache = [
      { state: 'fresh', fetched_at },
      { state: 'stale', fetched_at, reason: 'github_rate_limited', retry_at },
      { state: 'stale', fetched_at, reason: 'github_request_failed' },
    ][attempts++]
    return Promise.resolve(response({ repository: official, plugins: [candidate], ...(cache && { cache }) }))
  })
  const format = (seconds: number) => new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' }).format(seconds * 1000)
  await choose(official.id)
  expect(wrapper.text()).toContain(`缓存于 ${format(fetched_at)}`)
  await choose(other.id)
  expect(wrapper.text()).not.toContain('缓存于')
  await choose(official.id)
  expect(wrapper.text()).toContain(`${format(fetched_at)} 的过期缓存`)
  expect(wrapper.text()).toContain(`GitHub 请求已被限流。可在 ${format(retry_at)} 后重试`)
  expect(wrapper.text()).toContain('设置 → 基础设置')

  const refresh = (wrapper.vm as unknown as { refresh: () => Promise<void> }).refresh
  await refresh()
  expect(wrapper.text()).toContain(`${format(fetched_at)} 的过期缓存。GitHub 请求失败。`)
  expect(wrapper.text()).not.toContain(format(retry_at))
  await refresh()
  expect(wrapper.text()).not.toContain('缓存')
  expect(requests('/discover')).toEqual([
    { repository_id: official.id }, { repository_id: other.id }, { repository_id: official.id },
    { repository_id: official.id, force: true }, { repository_id: official.id, force: true },
  ])
})

it('rejects invalid cache metadata and forces discovery on retry', async () => {
  const { wrapper, fetcher, choose, click, requests } = fixture()
  await flushPromises()
  fetcher.mockImplementationOnce(async () => response({ repository: official, plugins: [candidate], cache: { state: 'stale', fetched_at: 'invalid' } }))
  await choose(official.id)
  expect(wrapper.get('[role=alert]').text()).toContain('仓库响应格式无效')
  expect(wrapper.find('.plugin-row').exists()).toBe(false)
  await click('重试')
  expect(wrapper.find('[role=alert]').exists()).toBe(false)
  expect(wrapper.find('.plugin-row').exists()).toBe(true)
  expect(requests('/discover')).toEqual([{ repository_id: official.id }, { repository_id: official.id, force: true }])
})

it('revokes the old catalog and install preview when the selected repository ID gets a new URL', async () => {
  const { wrapper, fetcher, choose, click, button, requests } = fixture()
  await flushPromises()
  await choose(other.id)
  await click('升级')
  expect(button('确认升级')).toBeTruthy()
  const updated = { ...other, url: 'https://github.com/example-org/renamed.git' }
  let resolve!: (value: MockResponse) => void
  const discovery = new Promise<MockResponse>(done => { resolve = done })
  const normal = fetcher.getMockImplementation()!
  fetcher.mockImplementation((url, options) => {
    if (url === base && options?.method === 'GET') return Promise.resolve(response({ repositories: [official, updated] }))
    if (url === base + '/discover') return discovery
    return normal(url, options)
  })
  const refresh = (wrapper.vm as unknown as { refresh: () => Promise<void> }).refresh
  await refresh()
  await flushPromises()
  expect(requests('/discover')).toEqual([{ repository_id: other.id }, { repository_id: other.id, force: true }])
  expect(button('确认升级')).toBeUndefined()
  expect(wrapper.find('.plugin-row').exists()).toBe(false)
  expect(wrapper.text()).toContain('正在读取插件')
  resolve(response({ repository: updated, plugins: [{ ...candidate, name: '新地址插件' }] }))
  await flushPromises()
  expect(wrapper.get('.plugin-detail h2').text()).toBe('新地址插件')
  expect(wrapper.get('.plugin-detail').text()).toContain(updated.url)
})

it('reloads repository identities on repository_not_found and recovers through installed or another source', async () => {
  const { wrapper, fetcher, choose, source } = fixture()
  await flushPromises()
  const normal = fetcher.getMockImplementation()!
  let removed = false
  fetcher.mockImplementation((url, options) => {
    if (url === base + '/discover' && JSON.parse(String(options?.body)).repository_id === other.id) {
      removed = true
      return Promise.resolve(failed('repository_not_found'))
    }
    if (url === base && options?.method === 'GET' && removed) return Promise.resolve(response({ repositories: [official] }))
    return normal(url, options)
  })
  await choose(other.id)
  expect(source().props('value')).toBe('')
  expect(source().props('options')).toEqual([
    { value: '', label: '已安装' },
    { value: official.id, label: `${official.name} · ${official.url}` },
  ])
  expect(wrapper.text()).toContain('当前仓库已移除')
  expect(wrapper.get('.plugin-detail h2').text()).toBe(legacy.label)
  await choose(official.id)
  expect(wrapper.get('.plugin-detail h2').text()).toBe('官方仓库插件')
})

it('keeps one toolbar ZIP picker across empty, failed and retried catalogs', async () => {
  const { wrapper, fetcher, choose, click } = fixture([])
  await flushPromises()
  const install = wrapper.get('.plugin-tools [aria-label="安装本地 ZIP"]').element
  const checkPicker = () => {
    const buttons = wrapper.findAll('button').filter(button => button.text() === '安装本地 ZIP')
    expect(buttons).toHaveLength(1)
    expect(buttons[0]!.element).toBe(install)
    expect(buttons[0]!.attributes('disabled')).toBeUndefined()
  }
  checkPicker()
  fetcher.mockImplementationOnce(async () => failed('github_request_failed'))
  await choose(official.id)
  expect(wrapper.get('[role=alert]').text()).toContain('暂时无法读取仓库')
  expect(wrapper.text()).not.toContain('此仓库暂无插件')
  checkPicker()
  const normal = fetcher.getMockImplementation()!
  fetcher.mockImplementation((url, options) => url === base + '/discover' ? Promise.resolve(response({ repository: official, plugins: [] })) : normal(url, options))
  await click('重试')
  expect(wrapper.text()).toContain('此仓库暂无插件')
  checkPicker()
  await click('管理仓库')
  checkPicker()
})

it.each([
  ['repository_platform_unavailable', '仓库未提供当前平台的 ZIP'],
  ['repository_python_abi_mismatch', '仓库提供了当前平台的 ZIP，但其 Python ABI 与独立运行时不匹配'],
  ['runtime_missing', '当前安装缺少插件所需的独立 Python 运行时'],
  ['runtime_invalid', '当前安装的独立 Python 运行时不可用'],
  ['incompatible_host', '当前宿主版本不兼容'],
])('shows the repository block reason %s and keeps the local ZIP picker available', async (reason, message) => {
  const { wrapper, fetcher, choose, button } = fixture([])
  await flushPromises()
  const normal = fetcher.getMockImplementation()!
  fetcher.mockImplementation((url, options) => url === base + '/discover' ? Promise.resolve(response({ repository: official, plugins: [{ ...candidate, asset: null, compatible: false, reason }] })) : normal(url, options))
  await choose(official.id)
  expect(wrapper.text()).toContain(message)
  expect(button('安装')).toBeUndefined()
  expect(button('升级')).toBeUndefined()
  expect(button('安装本地 ZIP')!.attributes('disabled')).toBeUndefined()
  expect(wrapper.get('input[type=file]').attributes('disabled')).toBeUndefined()
})

it('adds and edits a previewed repository, then removes the source without uninstalling plugins', async () => {
  const { wrapper, fetcher, requests, click, button } = fixture()
  await flushPromises()
  await wrapper.get('[aria-label="管理仓库"]').trigger('click')
  expect(button('移除 官方仓库')).toBeUndefined()
  const url = wrapper.get('input[type="url"][name="repository-url"]')
  const first = 'https://github.com/sample/repo.git'
  const next = 'https://github.com/sample/edited.git'
  await url.setValue(first)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(requests('/preview')).toEqual([{ url: first }])
  await url.setValue(next)
  expect(button('添加仓库')).toBeUndefined()
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  await click('添加仓库')
  expect(requests('')).toEqual([{ url: next, preview }])
  await click('编辑 预览仓库')
  await url.setValue(first)
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  await click('保存仓库')
  expect(requests('').at(-1)).toEqual({ repository_id: newId, url: first, preview })
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  await click('移除 预览仓库')
  expect(requests('/remove')).toEqual([{ repository_id: newId }])
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/uninstall'))).toBe(false)
  expect(wrapper.text()).toContain(legacy.label)
})

it('shows typed GitHub errors during repository preview, attachment preview and installation', async () => {
  const { wrapper, fetcher, choose, click, button } = fixture()
  await flushPromises()
  await click('管理仓库')
  await wrapper.get('input[name="repository-url"]').setValue(other.url)
  fetcher.mockImplementationOnce(async () => failed('github_token_invalid'))
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(wrapper.get('[role=alert]').text()).toContain('GitHub Token 无效或已过期')
  expect(wrapper.text()).not.toContain('sensitive server message')
  expect(button('添加仓库')).toBeUndefined()

  await choose(official.id)
  fetcher.mockImplementationOnce(async () => failed('github_forbidden'))
  await click('升级')
  expect(wrapper.get('[role=alert]').text()).toContain('GitHub 拒绝访问')
  expect(button('确认升级')).toBeUndefined()
  await click('升级')
  fetcher.mockImplementationOnce(async () => failed('github_token_unavailable'))
  await click('确认升级')
  expect(wrapper.get('[role=alert]').text()).toContain('暂时无法读取 GitHub Token')
  expect(wrapper.text()).not.toContain('sensitive server message')
  expect(wrapper.get('.plugin-detail').text()).toContain(legacy.version)
})

it('compares stable, prerelease and old unrecognized plugin versions', () => {
  expect(isVersionNewer('1.2.0', '1.2')).toBe(false)
  expect(isVersionNewer('1.2.0', '1.2.0-beta.10')).toBe(true)
  expect(isVersionNewer('1.2.0-beta.9', '1.2.0-beta.10')).toBe(false)
  expect(isVersionNewer('1', '0.999999999999999999999999.0')).toBe(true)
  expect(isVersionNewer('1.0.0+build2', '1.0.0+build1')).toBe(false)
  expect(isVersionNewer('1.0.0', 'legacy-foo')).toBe(true)
})
