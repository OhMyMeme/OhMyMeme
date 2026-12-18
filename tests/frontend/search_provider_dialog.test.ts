import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { mount, type VueWrapper } from '@vue/test-utils'
import SearchProviderDialog from '../../src/ohmymeme/presentation/frontend/main/features/memes/SearchProviderDialog.vue'
import { menuTasks } from '../../src/ohmymeme/presentation/frontend/shared/extension-menu-tasks'
import type { ExtensionAction, ExtensionPlugin, ProjectedContribution, extensionRows } from '../../src/ohmymeme/presentation/frontend/shared/extension-state'

const action: ExtensionAction = { id: 'search', execution: 'task', interaction: 'none', task: { cancellable: true } }
const contribution: ProjectedContribution = { id: 'search', point: 'main.search_provider', renderer: 'search_provider', execution: 'task', label: '搜索图片', action: action.id }
const plugin: ExtensionPlugin = { id: 'example.search', schema_version: 3, can_use: true, generation: 1 }
const provider: ReturnType<typeof extensionRows>[number] = { key: 'search', plugin, contribution, action }
const task = { task_id: 'search-task', plugin_id: plugin.id, action_id: action.id, generation: 1, state: 'running', cancel_requested: false, cancellable: true }
const item = { id: 5, name: '猫猫', filename: 'f5.png' }
const completed = { ...task, state: 'completed', result: { version: 1, hits: [{ id: 5, score: 1 }], error_code: '' } }
const wrappers: VueWrapper[] = []

function response(data: unknown) {
  return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}

async function settle(ms = 0) {
  await vi.advanceTimersByTimeAsync(ms)
  await nextTick()
}

function mounted() {
  const wrapper = mount(SearchProviderDialog, { props: { providers: [provider], revision: 1 }, global: { stubs: {
    Modal: defineComponent({ name: 'Modal', props: ['show'], emits: ['update:show'], setup: (props, { slots }) => () => props['show'] ? h('section', slots['default']?.()) : null }),
    Button: defineComponent({ props: ['disabled'], setup: (props, { slots }) => () => h('button', { disabled: props['disabled'] }, slots['default']?.()) }),
    Spin: true,
  } } })
  wrappers.push(wrapper)
  wrapper.vm.open('猫猫')
  return wrapper
}

describe('搜索提供方结果弹窗', () => {
  beforeEach(() => { vi.useFakeTimers(); menuTasks.clear() })
  afterEach(() => {
    for (const wrapper of wrappers.splice(0)) wrapper.unmount()
    menuTasks.clear()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it.each([false, true])('取消请求保持忙碌直到任务退出，失败时允许重试（首次失败=%s）', async firstFailure => {
    let cancelCalls = 0
    let snapshot = { ...task }
    const fetcher = vi.fn(async (url: string) => {
      if (url.endsWith('/invoke')) return response({ ok: true, result: task })
      if (url.endsWith('/cancel')) {
        if (++cancelCalls === 1 && firstFailure) throw new Error('cancel failed')
        snapshot = { ...task, cancel_requested: true }
      }
      return response({ task: snapshot })
    })
    vi.stubGlobal('fetch', fetcher)
    const wrapper = mounted()
    await settle()
    await wrapper.get('.provider-controls button').trigger('click')
    await settle()
    await wrapper.get('.provider-controls button').trigger('click')
    await settle()
    if (firstFailure) {
      expect(wrapper.get('.provider-status').text()).toContain('请求停止失败')
      expect(wrapper.get('.provider-controls button').text()).toBe('重试取消')
      expect(wrapper.get<HTMLButtonElement>('.provider-controls button').element.disabled).toBe(false)
      expect(wrapper.get<HTMLSelectElement>('#search-provider-select').element.disabled).toBe(true)
      await wrapper.get('.provider-controls button').trigger('click')
      await settle()
    }
    expect(wrapper.get('.provider-status').text()).toContain('等待任务退出')
    expect(wrapper.get<HTMLButtonElement>('.provider-controls button').element.disabled).toBe(true)
    expect(wrapper.get<HTMLSelectElement>('#search-provider-select').element.disabled).toBe(true)
    await settle(300)
    expect(wrapper.get('.provider-status').text()).toContain('等待任务退出')
    expect(cancelCalls).toBe(firstFailure ? 2 : 1)
    snapshot = { ...snapshot, state: 'cancelled' }
    await settle(300)
    expect(wrapper.get('.provider-status').text()).toContain('搜索任务已退出')
    expect(wrapper.get('.provider-controls button').text()).toBe('搜索')
    expect(wrapper.get<HTMLButtonElement>('.provider-controls button').element.disabled).toBe(false)
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/search-results'))).toBe(false)
  })

  it('取消请求超时后恢复轮询并允许重试，不把超时视为任务退出', async () => {
    let cancellations = 0
    let reads = 0
    vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
      if (url.endsWith('/invoke')) return response({ ok: true, result: task })
      if (url.endsWith('/cancel')) {
        if (++cancellations === 1) return new Promise((_, reject) => {
          options.signal!.addEventListener('abort', () => reject(new Error('aborted')), { once: true })
        })
        return response({ task: { ...task, state: 'cancelled', cancel_requested: true } })
      }
      reads++
      return response({ task })
    })
    const wrapper = mounted()
    await settle()
    const button = () => wrapper.get<HTMLButtonElement>('.provider-controls button')
    await button().trigger('click')
    await settle()
    await button().trigger('click')
    await settle(5300)
    expect(reads).toBeGreaterThan(0)
    expect(wrapper.get('.provider-status').text()).toContain('超时')
    expect(button().text()).toBe('重试取消')
    expect(button().element.disabled).toBe(false)
    await button().trigger('click')
    await settle(300)
    expect(cancellations).toBe(2)
    expect(wrapper.get('.provider-status').text()).toContain('搜索任务已退出')
  })

  it('关闭后迟到的取消失败不覆盖重新打开的搜索会话', async () => {
    const cancellation = deferred<ReturnType<typeof response>>()
    vi.stubGlobal('fetch', async (url: string) => url.endsWith('/invoke') ? response({ ok: true, result: task })
      : url.endsWith('/cancel') ? cancellation.promise : response({ task }))
    const wrapper = mounted()
    await settle()
    await wrapper.get('.provider-controls button').trigger('click')
    await settle()
    await wrapper.get('.provider-controls button').trigger('click')
    await settle()
    wrapper.getComponent({ name: 'Modal' }).vm.$emit('update:show', false)
    wrapper.vm.open('新搜索')
    cancellation.resolve(response({ task }))
    await settle(300)
    expect(wrapper.get('.provider-source').text()).toContain('新搜索')
    expect(wrapper.get('.provider-controls button').text()).toBe('搜索')
    expect(wrapper.get('.provider-status').text()).not.toContain('失败')
  })

  it('目录刷新暂时禁用已有结果，同代次恢复后可复制，旧代次结果立即作废', async () => {
    vi.stubGlobal('fetch', async (url: string) => url.endsWith('/invoke') ? response({ ok: true, result: completed }) : response({ ok: true, items: [item] }))
    const wrapper = mounted()
    await settle()
    await wrapper.get('.provider-controls button').trigger('click')
    await settle()
    const result = wrapper.get<HTMLButtonElement>('.provider-hit')
    expect(result.element.disabled).toBe(false)
    await wrapper.setProps({ providers: [] })
    expect(result.element.disabled).toBe(true)
    expect(wrapper.get('.provider-status').text()).toContain('暂不可用')
    await result.trigger('click')
    expect(wrapper.emitted('copy')).toBeUndefined()
    await wrapper.setProps({ providers: [provider] })
    expect(result.element.disabled).toBe(false)
    await result.trigger('click')
    expect(wrapper.emitted('copy')).toEqual([[5, '猫猫']])
    await wrapper.setProps({ revision: 2 })
    expect(wrapper.find('.provider-hit').exists()).toBe(false)
    expect(wrapper.get('.provider-status').text()).toContain('搜索提供方已变化')
    expect(wrapper.get<HTMLButtonElement>('.provider-controls button').element.disabled).toBe(true)
  })

  it('目录代次变化后不接受迟到的图库复核结果', async () => {
    const results = deferred<ReturnType<typeof response>>()
    const fetcher = vi.fn(async (url: string) => url.endsWith('/invoke') ? response({ ok: true, result: completed }) : results.promise)
    vi.stubGlobal('fetch', fetcher)
    const wrapper = mounted()
    await settle()
    await wrapper.get('.provider-controls button').trigger('click')
    await settle()
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/search-results'))).toBe(true)
    await wrapper.setProps({ revision: 2 })
    results.resolve(response({ ok: true, items: [item] }))
    await settle()
    expect(wrapper.find('.provider-hit').exists()).toBe(false)
    expect(wrapper.get('.provider-status').text()).toContain('搜索提供方已变化')
  })
})
