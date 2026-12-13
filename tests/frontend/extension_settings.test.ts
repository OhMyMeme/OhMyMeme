import { afterEach, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import ExtensionManager from '../../src/ohmymeme/presentation/frontend/settings-vue/features/plugins/ExtensionManager.vue'

let wrapper: VueWrapper | null = null
afterEach(() => { wrapper?.unmount(); wrapper = null; vi.unstubAllGlobals() })

it('generates explicit keep operations for nested and array secrets', async () => {
  const id = 'unforeseen.settings'
  const endpoint = '/api/extensions/' + id + '/settings'
  const schema = { type: 'object', properties: {
    profile: { type: 'object', properties: { credential: { type: 'string', 'x-secret': true } } },
    accounts: { type: 'array', items: { type: 'object', properties: { credential: { type: 'string', 'x-secret': true }, name: { type: 'string' } } } },
  } }
  const values = { profile: { credential: { configured: true } }, accounts: [{ name: 'first', credential: { configured: false } }] }
  const requests: Record<string, unknown>[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    if (url === '/api/extensions') return { ok: true, json: async () => ({ ok: true, status: 'success', data: { api_version: 3, plugins: [{ id, label: 'Custom settings', schema_version: 3, can_use: false, reason: 'runtime_missing' }] }, failures: [] }) }
    if (url === '/api/extensions/repositories') return { ok: true, json: async () => ({ ok: true, status: 'success', data: { repositories: [] }, failures: [] }) }
    if (url === endpoint) {
      if (options?.method === 'POST') requests.push(JSON.parse(String(options.body)))
      return { ok: true, json: async () => ({ ok: true, status: 'success', data: { ok: true, schema, values, migration_required: ['profile.path'] }, failures: [] }) }
    }
    throw new Error('unexpected request')
  }))
  const Button = defineComponent({ props: ['disabled'], setup: (props, { slots }) => () => h('button', { disabled: props['disabled'] }, slots['default']?.()) })
  const Input = defineComponent({ inheritAttrs: false, props: ['value', 'type'], emits: ['update:value'], setup: (props, { attrs, emit }) => () => h(props['type'] === 'textarea' ? 'textarea' : 'input', {
    ...attrs, value: props['value'], onInput: (event: Event) => emit('update:value', (event.target as HTMLInputElement).value),
  }) })
  wrapper = mount(ExtensionManager, { global: { stubs: { Button, Input, ExtensionSlot: true, NetworkGroup: true } } })
  await flushPromises()
  await wrapper.get('.plugin-row').trigger('click')
  await wrapper.findAll('button').find(button => button.text() === '高级设置')!.trigger('click')
  await wrapper.findAll('button').find(button => button.text() === '查看 / 编辑配置')!.trigger('click')
  await flushPromises()
  const editor = wrapper.get('textarea[aria-label="扩展配置 JSON"]')
  expect(wrapper.text()).toContain('profile.path')
  expect(wrapper.text()).toContain('重新选择并授权')
  const expected = { profile: { credential: { operation: 'keep' } }, accounts: [{ name: 'first', credential: { operation: 'keep' } }] }
  expect(JSON.parse((editor.element as HTMLTextAreaElement).value)).toEqual(expected)
  await wrapper.findAll('button').find(button => button.text() === '保存配置')!.trigger('click')
  await flushPromises()
  expect(requests).toEqual([expected])
  expect(wrapper.find('textarea').exists()).toBe(false)
  expect(wrapper.text()).toContain('配置已保存')
})
