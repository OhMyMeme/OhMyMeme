import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import ExtensionToolbar from '../../src/ohmymeme/presentation/frontend/main/components/ExtensionToolbar.vue'

const mocked = vi.hoisted(() => ({ request: vi.fn(), state: { plugins: null as unknown, canUse: vi.fn() }, error: vi.fn(), success: vi.fn() }))
vi.mock('../../src/ohmymeme/presentation/frontend/shared/extension-state', () => ({
  useExtensionState: () => mocked.state,
  isObject: (v: unknown) => v !== null && typeof v === 'object' && !Array.isArray(v),
  extensionPath: (id: string) => '/' + encodeURIComponent(id),
  extensionRequest: mocked.request,
}))
vi.mock('naive-ui', async () => {
  const vue = await import('vue')
  return { NButton: vue.defineComponent({ inheritAttrs: false, setup: (_p, { attrs, slots }) => () => vue.h('button', attrs, slots['icon']?.()) }),
    useMessage: () => ({ error: mocked.error, success: mocked.success }) }
})

describe('扩展工具栏', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocked.state.canUse.mockReturnValue(true)
    mocked.request.mockResolvedValue({ result: {} })
    mocked.state.plugins = ref([{ id: 'example.one', effective_enabled: true, generation: 0,
      descriptor: { actions: [{ id: 'go', execution: 'request' }] },
      point_projection: { points: [
        { id: 'b', point: 'main.toolbar', renderer: 'toolbar', label: '<安全>', action: 'go', execution: 'request', order: 1 },
        { id: 'a', point: 'main.toolbar', renderer: 'toolbar', label: '先', action: 'go', execution: 'request', when: { view: 'all' } },
        { id: 'bad', point: 'main.toolbar', renderer: 'toolbar', label: '拒绝', action: 'other', execution: 'request' },
      ] } }])
  })
  it('仅显示授权点并按顺序调用声明动作', async () => {
    const wrapper = mount(ExtensionToolbar, { props: { view: 'all', selectionCount: 0, searchActive: false } })
    expect(wrapper.findAll('button').map(button => button.attributes('aria-label'))).toEqual(['先', '<安全>'])
    await wrapper.find('button').trigger('click')
    await flushPromises()
    expect(mocked.request).toHaveBeenCalledWith('/example.one/invoke', { action: 'go', arguments: {}, expected_generation: 0 })
    mocked.state.canUse.mockReturnValue(false)
    await wrapper.setProps({ view: 'recent' })
    expect(wrapper.findAll('button')).toHaveLength(0)
    wrapper.unmount()
  })
})
