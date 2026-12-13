import { afterEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ExtensionManager from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionManager.vue'
import { installFailureText } from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/installFailure'

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('installs only complete ZIP without probing or enabling local builds', async () => {
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    let data: unknown
    if (url === '/api/extensions') data = { api_version: 3, plugins: [] }
    else if (url === '/api/extensions/connections' && options?.method === 'GET') data = { ok: true, connections: [], selected: null }
    else if (url === '/api/extensions/repositories') data = { repositories: [] }
    else if (url === '/api/extensions/install') data = { ok: true, plugin: 'example', version: '1' }
    else throw new Error(`Unexpected endpoint ${url} (${options?.method})`)
    return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) }
  })
  vi.stubGlobal('fetch', fetcher)
  const wrapper = mount(ExtensionManager, { global: { stubs: {
    ExtensionSlot: true, NetworkGroup: true,
  } } })
  await flushPromises()
  expect(wrapper.text()).toContain('尚未安装插件')
  const input = wrapper.get<HTMLInputElement>('input[type="file"]')
  expect(input.attributes('accept')).toBe('.zip')
  const openFile = vi.spyOn(input.element, 'click').mockImplementation(() => {})
  const install = wrapper.findAll('button').find(button => button.text() === '安装本地 ZIP')!
  await install.trigger('click')
  expect(openFile).toHaveBeenCalledOnce()
  expect(fetcher.mock.calls.some(([url]) => url === '/api/extensions/install')).toBe(false)
  const file = new File(['zip'], 'plugin.zip', { type: 'application/zip' })
  Object.defineProperty(file, 'arrayBuffer', { value: async () => new ArrayBuffer(8) })
  Object.defineProperty(input.element, 'files', { configurable: true, value: [file] })
  await input.trigger('change')
  await flushPromises()
  const uploads = fetcher.mock.calls.filter(([url]) => url === '/api/extensions/install')
  expect(uploads).toEqual([['/api/extensions/install', expect.objectContaining({ method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: new ArrayBuffer(8) })]])
  expect([...new Set(fetcher.mock.calls.map(([url]) => url))].sort()).toEqual(['/api/extensions', '/api/extensions/connections', '/api/extensions/install', '/api/extensions/repositories'])
  expect(fetcher.mock.calls.filter(([url]) => url === '/api/extensions/connections').every(([, options]) => options?.method === 'GET')).toBe(true)
  expect(wrapper.text()).toContain('已安装 example 1')
  expect(wrapper.text()).not.toContain('测速')
  expect(wrapper.text()).not.toContain('构建脚本')
  wrapper.unmount()
})

it('explains a missing complete payload without suggesting local builds', () => {
  expect(installFailureText('payload_build_required')).toContain('完整平台包')
  expect(installFailureText('invalid_package')).toContain('无效或已损坏')
})
