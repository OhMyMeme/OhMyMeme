import { afterEach, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import ExtensionManager from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionManager.vue'
import { installFailureText } from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/installFailure'

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('installs only complete ZIP without probing or enabling local builds', async () => {
  const fetcher = vi.fn(async (url: string) => ({
    ok: true, status: 200,
    json: async () => ({ ok: true, status: 'success', data: url === '/api/extensions' ? { api_version: 3, plugins: [] } : { ok: true, plugin: 'example', version: '1' }, failures: [] }),
  }))
  vi.stubGlobal('fetch', fetcher)
  const wrapper = mount(ExtensionManager, { global: { stubs: {
    ExtensionSlot: true,
    Button: defineComponent({ setup: (_, { slots }) => () => h('button', slots['default']?.()) }),
    Input: true, Select: true,
  } } })
  await flushPromises()
  expect(wrapper.text()).toContain('暂无已安装的插件')
  const input = wrapper.get<HTMLInputElement>('input[type="file"]')
  expect(input.attributes('hidden')).toBeDefined()
  const openPicker = vi.spyOn(input.element, 'click')
  await wrapper.findAll('button').find(button => button.text() === '安装本地 ZIP')!.trigger('click')
  expect(openPicker).toHaveBeenCalledOnce()
  const file = new File(['zip'], 'plugin.zip', { type: 'application/zip' })
  Object.defineProperty(file, 'arrayBuffer', { value: async () => new ArrayBuffer(8) })
  Object.defineProperty(input.element, 'files', { configurable: true, value: [file] })
  await input.trigger('change')
  await flushPromises()
  expect(fetcher.mock.calls.map(call => call[0])).toContain('/api/extensions/install')
  expect(fetcher.mock.calls.every(call => !String(call[0]).includes('dependency-indexes') && !String(call[0]).includes('allow_build'))).toBe(true)
  expect(wrapper.text()).not.toContain('测速')
  expect(wrapper.text()).not.toContain('构建脚本')
  wrapper.unmount()
})

it('explains a missing complete payload without suggesting local builds', () => {
  expect(installFailureText('payload_build_required')).toContain('完整平台包')
  expect(installFailureText('invalid_package')).toContain('无效或已损坏')
})
