import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import FloatingPanel from '../../src/ohmymeme/presentation/frontend/main/features/floating/FloatingPanel.vue'
import type { FloatingGroupState } from '../../src/ohmymeme/presentation/frontend/main/features/floating/floatingBridge'

enableAutoUnmount(afterEach)

const items = Array.from({ length: 120 }, (_, index) => ({
  id: index + 1,
  filename: `image-${index + 1}.gif`,
  original_name: `表情 ${index + 1}`,
  favorited: false,
  is_animated: true,
}))

function bridge(options: { windows?: boolean; visible?: boolean; settings?: Record<string, unknown> } = {}) {
  const state = {
    session: 20,
    settings: options.settings ?? {},
    pinned: false,
    visible: options.visible ?? true,
    windows: options.windows ?? true,
    group_state: { fixed: [], counts: {} } as Omit<FloatingGroupState, 'last'> & { last?: number | null },
    groups: [
      { id: 41, name: '左', parent_id: null },
      { id: 42, name: '右', parent_id: null },
      { id: 43, name: '同名', parent_id: 41 },
      { id: 44, name: '同名', parent_id: 42 },
    ],
  }
  const api = {
    floating_init: vi.fn(async () => ({ ...state })),
    floating_search: vi.fn(async (_keyword: string, _group: number | null, offset: number, limit: number) => ({
      items: items.slice(offset, offset + limit), total: items.length,
    })),
    floating_action: vi.fn(async (_session: number, _action: string, _id: number, _value: number) => 'ok'),
    floating_memberships: vi.fn(async (_id: number) => [43, 44]),
    floating_save_groups: vi.fn(async (_session: number, fixed: number[], counts: Record<string, number>, last: number | null) => {
      state.group_state = { fixed, counts, last }
      return true
    }),
  }
  Object.defineProperty(window, 'pywebview', { configurable: true, value: { api } })
  return { state, api }
}

async function show() {
  const wrapper = mount(FloatingPanel, { attachTo: document.body })
  await flushPromises()
  return wrapper
}

async function notify(name: string) {
  window.dispatchEvent(new Event(`floating-${name}`))
  await flushPromises()
}

afterEach(() => {
  Reflect.deleteProperty(window, 'pywebview')
  vi.useRealTimers()
})

describe('FloatingPanel', () => {
  it('跨页加载失败后，重试栏压缩视口仍可重试', async () => {
    const { api } = bridge()
    const wrapper = await show()
    const scroll = wrapper.get('.floating-scroll').element
    Object.defineProperty(scroll, 'clientWidth', { value: 618 })
    Object.defineProperty(scroll, 'clientHeight', { configurable: true, value: 245 })
    window.dispatchEvent(new Event('resize'))
    await flushPromises()
    api.floating_search.mockRejectedValueOnce(new Error('offline'))
    scroll.scrollTop = 545
    await wrapper.get('.floating-scroll').trigger('scroll')
    await flushPromises()
    expect(wrapper.find('.floating-status button').exists()).toBe(true)
    Object.defineProperty(scroll, 'clientHeight', { value: 217 })
    window.dispatchEvent(new Event('resize'))
    await flushPromises()
    await wrapper.get('.floating-status button').trigger('click')
    await flushPromises()
    expect(wrapper.find('.floating-status button').exists()).toBe(false)
  })

  it('默认直接加载动图，悬停和静止模式按设置切换，原图失败回退缩略图', async () => {
    const { state } = bridge()
    const wrapper = await show()
    const source = () => wrapper.get('.meme-tile img').attributes('src')
    expect(source()).toContain('/api/original/')
    await wrapper.get('.meme-tile img').trigger('error')
    expect(source()).toContain('/api/thumb/')
    for (const mode of ['hover', 'never']) {
      state.settings = { floating_animation: mode }
      await notify('refresh')
      const card = wrapper.get('.meme-tile')
      expect(source()).toContain('/api/thumb/')
      await card.trigger('pointerenter')
      expect(source()).toContain(mode === 'hover' ? '/api/original/' : '/api/thumb/')
      await card.trigger('pointerleave')
      expect(source()).toContain('/api/thumb/')
    }
  })

  it('调整窗口宽度时重新分列，保留可见项并使用新列数导航和跨页加载', async () => {
    const { api } = bridge()
    const wrapper = await show()
    const scroll = wrapper.get('.floating-scroll').element
    Object.defineProperty(scroll, 'clientHeight', { value: 150 })
    async function resize(width: number, count: number) {
      Object.defineProperty(scroll, 'clientWidth', { configurable: true, value: width })
      window.dispatchEvent(new Event('resize'))
      await flushPromises()
      const style = (wrapper.get('.grid-space').element as HTMLElement).style
      const size = parseFloat(style.getPropertyValue('--tile'))
      expect(size).toBeGreaterThanOrEqual(64)
      expect(size).toBeLessThanOrEqual(80)
      expect(wrapper.get('.meme-row').findAll('.meme-tile')).toHaveLength(count)
    }
    await resize(306, 4)
    await resize(384, 5)
    scroll.scrollTop = 9 * 78
    await wrapper.get('.floating-scroll').trigger('scroll')
    await flushPromises()
    expect(api.floating_search).toHaveBeenCalledWith('', -3, 50, 50)
    await resize(618, 8)
    expect(scroll.scrollTop).toBe(5 * 78)
    await resize(384, 5)
    expect(scroll.scrollTop).toBe(9 * 78)
    await resize(618, 8)
    await wrapper.get('[data-index="45"]').trigger('keydown', { key: 'ArrowDown' })
    await flushPromises()
    expect(document.activeElement?.getAttribute('data-index')).toBe('53')
  })

  it('隐藏预载不查询，显示时初始化，远跳只装载目标附近的行', async () => {
    const { api, state } = bridge({ visible: false })
    const wrapper = await show()
    expect(wrapper.find('main').exists()).toBe(false)
    expect(api.floating_search).not.toHaveBeenCalled()
    state.visible = true
    await notify('show')
    expect(api.floating_search).toHaveBeenCalledWith('', -3, 0, 50)
    expect(wrapper.findAll('.meme-tile').length).toBeLessThan(20)
    await wrapper.get('.meme-tile').trigger('keydown', { key: 'End' })
    await flushPromises()
    expect(api.floating_search).toHaveBeenCalledWith('', -3, 100, 50)
    expect(document.activeElement?.getAttribute('data-index')).toBe('119')
    expect(wrapper.findAll('.meme-tile').length).toBeLessThan(30)
    await notify('hide')
    expect(wrapper.find('main').exists()).toBe(false)
  })

  it('默认、Shift、中键和 Ctrl 使用各自的动作，菜单发送不等待 Ctrl', async () => {
    const { api } = bridge({ settings: { floating_action: 'send' } })
    const wrapper = await show()
    const card = wrapper.get('.meme-tile')
    await card.trigger('click')
    await card.trigger('click', { shiftKey: true })
    await card.trigger('auxclick', { button: 1 })
    api.floating_action.mockResolvedValueOnce('pasted')
    await card.trigger('click', { ctrlKey: true })
    await flushPromises()
    expect(api.floating_action.mock.calls).toEqual([
      [20, 'default', 1, 0], [20, 'copy', 1, 0], [20, 'copy', 1, 0], [20, 'send', 1, 1],
    ])
    expect(wrapper.get('.floating-notice').text()).toContain('检查原窗口的输入框')
    await card.trigger('keydown', { key: 'F10', shiftKey: true })
    await flushPromises()
    const menu = wrapper.get('.floating-menu')
    expect(menu.text()).toContain('左 / 同名')
    expect(menu.text()).toContain('右 / 同名')
    await menu.findAll('button').find(button => button.text() === '立即发送')!.trigger('click')
    expect(api.floating_action).toHaveBeenLastCalledWith(20, 'send', 1, 0)
  })

  it('回车松开后才提交一次，保留按下时的 Ctrl 发送意图', async () => {
    const { api } = bridge({ settings: { floating_action: 'send' } })
    const wrapper = await show()
    const card = wrapper.get('.meme-tile')
    await card.trigger('keydown', { key: 'Enter', ctrlKey: true })
    await card.trigger('keydown', { key: 'Enter', repeat: true })
    expect(api.floating_action).not.toHaveBeenCalled()
    await card.trigger('keyup', { key: 'Enter' })
    expect(api.floating_action.mock.calls).toEqual([[20, 'send', 1, 1]])
  })

  it('非 Windows 隐藏粘贴和发送，只有显式操作搜索框才向宿主请求焦点', async () => {
    const { api } = bridge({ windows: false, settings: { floating_action: 'send' } })
    const wrapper = await show()
    const card = wrapper.get('.meme-tile')
    await card.trigger('click', { ctrlKey: true })
    await card.trigger('contextmenu')
    await flushPromises()
    const menu = wrapper.get('.floating-menu')
    expect(menu.text()).not.toMatch(/立即发送|粘贴/)
    await menu.trigger('keydown', { key: 'Escape' })
    expect(document.activeElement).toBe(card.element)
    expect(api.floating_action).not.toHaveBeenCalled()
    await wrapper.get('.meme-search input').trigger('click')
    expect(api.floating_action).toHaveBeenCalledWith(20, 'focus', 0, 0)
  })

  it('越过拖拽阈值后抑制同一指针的点击，随后可正常复制', async () => {
    const { api } = bridge()
    const wrapper = await show()
    const card = wrapper.get('.meme-tile')
    card.element.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, buttons: 1, pointerId: 1 }))
    window.dispatchEvent(new PointerEvent('pointermove', { buttons: 1, pointerId: 1, screenX: 8 }))
    expect(api.floating_action).not.toHaveBeenCalled()
    window.dispatchEvent(new PointerEvent('pointermove', { buttons: 1, pointerId: 1, screenX: 9 }))
    await flushPromises()
    card.element.dispatchEvent(new MouseEvent('click', { bubbles: true, detail: 1 }))
    expect(api.floating_action.mock.calls).toEqual([[20, 'drag', 1, 0]])
    card.element.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, buttons: 1, pointerId: 2 }))
    card.element.dispatchEvent(new MouseEvent('click', { bubbles: true, shiftKey: true, detail: 1 }))
    expect(api.floating_action).toHaveBeenLastCalledWith(20, 'copy', 1, 0)
  })

  it('底栏仅三个固定视图有图标，子组用图只累计到顶层，返回后按次数排序', async () => {
    const { api, state } = bridge()
    state.groups.push({ id: 45, name: '末组', parent_id: 42 }, { id: 46, name: '独立', parent_id: null })
    const wrapper = await show()
    const names = () => wrapper.findAll('.rail-name').map(button => button.text())
    expect(wrapper.findAll('.floating-footer .floating-views svg')).toHaveLength(3)
    expect(wrapper.find('.group-rail img, .group-rail svg').exists()).toBe(false)
    expect(names()).toEqual(['左>', '右>', '独立'])
    expect(wrapper.get('.rail-name[aria-label="右"]').attributes('aria-description')).toBe('进入子分组')
    await wrapper.get('.rail-name[aria-label="右"]').trigger('click')
    expect(names()).toEqual(['同名', '末组'])
    expect(document.activeElement).toBe(wrapper.get('.rail-name').element)
    await wrapper.get('.rail-name[aria-label="右 / 末组"]').trigger('click')
    api.floating_action.mockResolvedValueOnce('failed')
    await wrapper.get('.meme-tile').trigger('click')
    await flushPromises()
    expect(state.group_state.counts).toEqual({})
    await wrapper.get('.meme-tile').trigger('click', { shiftKey: true })
    await flushPromises()
    expect(state.group_state.counts).toEqual({ 42: 1 })
    expect(names()).toEqual(['同名', '末组'])
    await wrapper.get('.rail-back').trigger('click')
    expect(names()).toEqual(['右>', '左>', '独立'])
    expect(document.activeElement?.getAttribute('aria-label')).toBe('右')
    await wrapper.get('.rail-name[aria-label="左"]').trigger('click')
    await wrapper.get('.rail-back').trigger('click')
    expect(names()).toEqual(['右>', '左>', '独立'])
  })

  it('自动收起先于复制回执时仍记录本次顶层使用次数', async () => {
    const { api, state } = bridge()
    const wrapper = await show()
    await wrapper.get('.rail-name[aria-label="右"]').trigger('click')
    api.floating_action.mockImplementationOnce(async () => {
      window.dispatchEvent(new Event('floating-hide'))
      return 'ok'
    })
    await wrapper.get('.meme-tile').trigger('click')
    await flushPromises()
    expect(state.group_state.counts).toEqual({ 42: 1 })
  })

  it('离开或隐藏关闭悬停预览，新会话恢复记忆的分组和层级', async () => {
    const { api, state } = bridge({ settings: { floating_remember_group: true, floating_delay: 5 } })
    const wrapper = await show()
    await wrapper.get('.group-toggle').trigger('click')
    await wrapper.get('.group-search input').setValue('右 / 同名')
    await wrapper.get('.group-name').trigger('click')
    await flushPromises()
    expect(api.floating_search).toHaveBeenLastCalledWith('', 44, 0, 50)
    expect(api.floating_save_groups).toHaveBeenLastCalledWith(20, [], {}, 44)
    expect(wrapper.get('.rail-name[aria-pressed="true"]').attributes('aria-label')).toBe('右 / 同名')
    vi.useFakeTimers()
    const card = wrapper.get('.meme-tile')
    card.element.dispatchEvent(new PointerEvent('pointerenter', { pointerType: 'mouse' }))
    await vi.advanceTimersByTimeAsync(5)
    expect(card.get('img').attributes('src')).toContain('/api/original/')
    expect(api.floating_action).toHaveBeenLastCalledWith(20, 'preview', 1, 0)
    window.dispatchEvent(new Event('floating-hide'))
    await vi.advanceTimersByTimeAsync(0)
    expect(api.floating_action).toHaveBeenLastCalledWith(20, 'preview', 0, 0)
    vi.useRealTimers()
    state.session = 21
    await notify('show')
    expect(api.floating_search).toHaveBeenLastCalledWith('', 44, 0, 50)
  })

  it('串行保存分组偏好，快速切换仅跟进最新快照，并恢复宿主记录的固定视图', async () => {
    const { api, state } = bridge({ settings: { floating_remember_group: true } })
    let release!: (saved: boolean) => void
    api.floating_save_groups.mockImplementationOnce(() => new Promise<boolean>(resolve => { release = resolve }))
    const wrapper = await show()
    await wrapper.get('.group-toggle').trigger('click')
    await wrapper.get('button[aria-label="固定 右"]').trigger('click')
    expect(wrapper.get('.rail-name').text()).toBe('右>')
    await wrapper.get('.rail-name').trigger('click')
    await wrapper.get('button[aria-label="收藏夹"]').trigger('click')
    await notify('refresh')
    expect(api.floating_save_groups.mock.calls).toEqual([[20, [42], {}, -3]])
    release(true)
    await flushPromises()
    expect(api.floating_save_groups.mock.calls).toEqual([[20, [42], {}, -3], [20, [42], {}, -2]])
    expect(state.group_state).toEqual({ fixed: [42], counts: {}, last: -2 })
    await notify('hide')
    state.session = 21
    await notify('show')
    expect(api.floating_search).toHaveBeenLastCalledWith('', -2, 0, 50)
    await wrapper.get('button[aria-label="固定浮窗"]').trigger('click')
    expect(api.floating_action).toHaveBeenLastCalledWith(21, 'pin', 0, 1)
    expect(wrapper.get('button[aria-label="取消固定浮窗"]').attributes('aria-pressed')).toBe('true')
  })
})
