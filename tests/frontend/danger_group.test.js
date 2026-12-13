import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, h, nextTick, ref } from 'vue'

const mocks = vi.hoisted(() => ({ api: vi.fn(), toast: vi.fn(), state: { targets: null } }))
vi.mock('../../src/ohmymeme/presentation/frontend/settings-vue/shared/bridge', () => ({ api: mocks.api }))
vi.mock('../../src/ohmymeme/presentation/frontend/settings-vue/shared/store', () => ({ showToast: mocks.toast }))
vi.mock('../../src/ohmymeme/presentation/frontend/shared/extension-state', () => ({
  useConnectionState: () => mocks.state,
  connectionKey: row => JSON.stringify([row.plugin_id, row.service_id]),
}))
vi.mock('naive-ui', () => ({
  NModal: defineComponent({ props: ['show'], setup: (props, { slots }) => () => props.show ? h('div', [slots.default?.(), slots.footer?.()]) : null }),
  NButton: defineComponent({ setup: (_, { slots, attrs }) => () => h('button', attrs, slots.default?.()) }),
  NInput: defineComponent({ props: ['value', 'inputProps'], emits: ['update:value'], setup: (props, { emit }) => () => h('input', { ...props.inputProps, value: props.value, onInput: event => emit('update:value', event.target.value) }) }),
}))
import DangerGroup from '../../src/ohmymeme/presentation/frontend/settings-vue/features/danger/DangerGroup.vue'

const service = { plugin_id: 'sync.example', service_id: 'store', label: '示例服务', can_use: true }
const key = JSON.stringify([service.plugin_id, service.service_id])
const button = (wrapper, text) => wrapper.findAll('button').find(item => item.text() === text)

beforeEach(() => {
  mocks.state.targets = ref([])
  mocks.api.mockReset().mockResolvedValue({ ok: true })
  mocks.toast.mockReset()
})

describe('危险操作', () => {
  it('没有可用服务时隐藏云端删除，本地删除仍可执行', async () => {
    const wrapper = mount(DangerGroup)
    expect(button(wrapper, '删除云端所有表情包')).toBeUndefined()
    await button(wrapper, '删除本地所有表情包').trigger('click')
    await wrapper.get('#danger-input-1').setValue('confirm')
    await wrapper.get('#danger-input-2').setValue('confirm')
    await button(wrapper, '确认执行').trigger('click')
    expect(mocks.api).toHaveBeenCalledWith('delete_all_local')
    wrapper.unmount()
  })

  it('必须明确选择服务并展示身份，确认后传递该服务', async () => {
    mocks.state.targets.value = [service]
    const wrapper = mount(DangerGroup)
    await button(wrapper, '删除云端所有表情包').trigger('click')
    await wrapper.get('#danger-input-1').setValue('confirm')
    await wrapper.get('#danger-input-2').setValue('confirm')
    expect(button(wrapper, '确认执行').attributes('disabled')).toBeDefined()
    await wrapper.get('#danger-connection').setValue(key)
    expect(wrapper.text()).toContain('删除目标：示例服务（sync.example / store）')
    await button(wrapper, '确认执行').trigger('click')
    expect(mocks.api).toHaveBeenCalledWith('delete_all_cloud', key)
    await button(wrapper, '删除云端所有表情包').trigger('click')
    expect(wrapper.get('#danger-connection').element.value).toBe('')
    wrapper.unmount()
  })

  it('确认前服务失去资格时禁止删除', async () => {
    mocks.state.targets.value = [service]
    const wrapper = mount(DangerGroup)
    await button(wrapper, '删除云端所有表情包').trigger('click')
    await wrapper.get('#danger-connection').setValue(key)
    await wrapper.get('#danger-input-1').setValue('confirm')
    await wrapper.get('#danger-input-2').setValue('confirm')
    mocks.state.targets.value = []
    await nextTick()
    expect(button(wrapper, '确认执行').attributes('disabled')).toBeDefined()
    await button(wrapper, '确认执行').trigger('click')
    expect(mocks.api).not.toHaveBeenCalled()
    mocks.state.targets.value = [service]
    await nextTick()
    expect(wrapper.get('#danger-connection').element.value).toBe('')
    expect(button(wrapper, '确认执行').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
})
