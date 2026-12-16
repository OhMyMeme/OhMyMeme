import { enableAutoUnmount, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import GalleryControls from '../../src/ohmymeme/presentation/frontend/main/features/memes/GalleryControls.vue'
import { defaultGalleryOptions, type GalleryOptions } from '../../src/ohmymeme/presentation/frontend/main/features/memes/galleryOptions'

enableAutoUnmount(afterEach)
afterEach(() => vi.restoreAllMocks())

function mountControls(options = defaultGalleryOptions(), recent = false) {
  return mount(GalleryControls, { attachTo: document.body, props: { options, recent, disabled: false } })
}

type Controls = ReturnType<typeof mountControls>

function trigger(wrapper: Controls, label: string) {
  return wrapper.findAll('button').find(button => button.text() === label)!
}

function dialog() {
  return document.querySelector<HTMLElement>('[role="dialog"]')!
}

function button(label: string, root = dialog()) {
  return Array.from(root.querySelectorAll('button')).find(element =>
    element.textContent?.trim() === label || element.getAttribute('aria-label') === label,
  )!
}

function group(label: string) {
  return dialog().querySelector<HTMLElement>(`[role="group"][aria-label="${label}"]`)!
}

function lastChange(wrapper: Controls) {
  return wrapper.emitted<[GalleryOptions]>('change')!.at(-1)![0]
}

async function click(element: HTMLElement) {
  element.click()
  await nextTick()
}

async function key(element: HTMLElement, key: string) {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
  element.dispatchEvent(event)
  await nextTick()
  return event
}

function mockDragGeometry(handle: HTMLButtonElement) {
  const captured = new Set<number>()
  const setPointerCapture = vi.fn((id: number) => captured.add(id))
  const releasePointerCapture = vi.fn((id: number) => captured.delete(id))
  Object.assign(handle, { setPointerCapture, releasePointerCapture, hasPointerCapture: (id: number) => captured.has(id) })
  dialog().querySelectorAll('li').forEach(row => {
    vi.spyOn(row, 'getBoundingClientRect').mockImplementation(() =>
      new DOMRect(0, Number(row.style.order) * 40, 280, 32),
    )
  })
  return { setPointerCapture, releasePointerCapture }
}

async function pointer(handle: HTMLElement, type: string, clientY = 16, pointerId = 7) {
  handle.dispatchEvent(new PointerEvent(type, { bubbles: true, clientY, pointerId, isPrimary: true }))
  await nextTick()
}

describe('GalleryControls', () => {
  it('切换弹层保持打开状态，Esc 消费按键并还原触发器焦点', async () => {
    const wrapper = mountControls()
    await trigger(wrapper, '排序').trigger('click')
    expect(dialog().getAttribute('aria-label')).toBe('排序')
    expect(document.activeElement).toBe(dialog())
    await trigger(wrapper, '筛选').trigger('click')
    expect(dialog().getAttribute('aria-label')).toBe('筛选')
    expect(wrapper.emitted('openChange')).toEqual([[true]])
    expect((await key(dialog(), 'Escape')).defaultPrevented).toBe(true)
    expect(dialog()).toBeNull()
    expect(document.activeElement).toBe(trigger(wrapper, '筛选').element)
    expect(wrapper.emitted('openChange')).toEqual([[true], [false]])
  })

  it('按触发器上下两侧的可用高度限制弹层，窗口变化后重新计算', async () => {
    const wrapper = mountControls()
    const sort = trigger(wrapper, '排序')
    const middle = window.innerHeight / 2
    const anchorRect = vi.spyOn(sort.element, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, middle, 40, 24))
    await sort.trigger('click')
    expect(dialog().style.maxHeight).toBe(`${middle - 8}px`)
    anchorRect.mockReturnValue(new DOMRect(0, 16, 40, 24))
    window.dispatchEvent(new Event('resize'))
    await nextTick()
    expect(dialog().style.maxHeight).toBe(`${window.innerHeight - 48}px`)
  })

  it('切换规则和主顺序，恢复默认排序时保留筛选', async () => {
    const options = defaultGalleryOptions()
    options.filters.tagged = false
    const wrapper = mountControls(options)
    await trigger(wrapper, '排序').trigger('click')
    expect(dialog().querySelectorAll('li')).toHaveLength(4)
    await click(button('改为静图优先'))
    expect(lastChange(wrapper).priorities[0]).toEqual({ field: 'animated', value: false, enabled: false })
    await wrapper.setProps({ options: lastChange(wrapper) })
    await click(dialog().querySelector<HTMLElement>('[role="switch"][aria-label="图片类型优先规则"]')!)
    expect(lastChange(wrapper).priorities[0]).toEqual({ field: 'animated', value: false, enabled: true })
    await wrapper.setProps({ options: lastChange(wrapper) })
    expect(group('同一优先级内的顺序')).toBeTruthy()
    expect(group('排序方向')).toBeNull()
    await click(button('文件大小'))
    expect(lastChange(wrapper).mode).toBe('size')
    await wrapper.setProps({ options: lastChange(wrapper) })
    await click(button('升序'))
    expect(lastChange(wrapper).direction).toBe('asc')
    await wrapper.setProps({ options: lastChange(wrapper) })
    await click(button('恢复默认排序'))
    expect(lastChange(wrapper)).toEqual({ ...defaultGalleryOptions(), filters: options.filters })
    expect(options.priorities[0]).toEqual({ field: 'animated', value: true, enabled: false })
  })

  it('可用键盘移动规则并保持手柄焦点，边界不提交', async () => {
    const wrapper = mountControls()
    await trigger(wrapper, '排序').trigger('click')
    const handle = button('移动图片类型规则')
    handle.focus()
    await key(handle, 'ArrowUp')
    expect(wrapper.emitted('change')).toBeUndefined()
    expect((await key(handle, 'ArrowDown')).defaultPrevented).toBe(true)
    const options = lastChange(wrapper)
    expect(options.priorities.map(rule => rule.field)).toEqual(['favorite', 'animated', 'tagged', 'grouped'])
    expect(options.priorities.every(rule => !rule.enabled)).toBe(true)
    await wrapper.setProps({ options })
    expect(document.activeElement).toBe(handle)
    expect(dialog().querySelector('[role="status"]')?.textContent).toBe('图片类型已移至第 2 项')
  })

  it('手柄捕获指针，移动只预览，匹配的松手提交一次', async () => {
    const wrapper = mountControls()
    await trigger(wrapper, '排序').trigger('click')
    const handle = button('移动图片类型规则')
    const { setPointerCapture, releasePointerCapture } = mockDragGeometry(handle)
    await pointer(handle, 'pointerdown')
    expect(setPointerCapture).toHaveBeenCalledWith(7)
    await pointer(handle, 'pointermove', 145, 8)
    expect(handle.closest('li')?.style.order).toBe('0')
    await pointer(handle, 'pointermove', 145)
    expect(handle.closest('li')?.style.order).toBe('3')
    expect(wrapper.emitted('change')).toBeUndefined()
    await pointer(handle, 'pointerup', 145)
    await pointer(handle, 'lostpointercapture')
    expect(wrapper.emitted('change')).toHaveLength(1)
    expect(lastChange(wrapper).priorities.map(rule => rule.field)).toEqual(['favorite', 'tagged', 'grouped', 'animated'])
    expect(releasePointerCapture).toHaveBeenCalledExactlyOnceWith(7)
  })

  it.each(['Escape', 'pointercancel', 'lostpointercapture'] as const)('用 %s 取消拖动并保留弹层', async reason => {
    const wrapper = mountControls()
    await trigger(wrapper, '排序').trigger('click')
    const handle = button('移动图片类型规则')
    const { releasePointerCapture } = mockDragGeometry(handle)
    await pointer(handle, 'pointerdown')
    await pointer(handle, 'pointermove', 145)
    if (reason === 'Escape') await key(handle, reason)
    else await pointer(handle, reason)
    await pointer(handle, 'pointerup', 145)
    expect(releasePointerCapture).toHaveBeenCalledExactlyOnceWith(7)
    expect(handle.closest('li')?.style.order).toBe('0')
    expect(wrapper.emitted('change')).toBeUndefined()
    expect(wrapper.emitted('openChange')).toEqual([[true]])
  })

  it.each(['outside', 'disabled', 'blur', 'unmount'] as const)('通过 %s 关闭时清理拖动和弹层状态', async reason => {
    const wrapper = mountControls()
    await trigger(wrapper, '排序').trigger('click')
    const handle = button('移动图片类型规则')
    const { releasePointerCapture } = mockDragGeometry(handle)
    await pointer(handle, 'pointerdown')
    await pointer(handle, 'pointermove', 145)
    expect(wrapper.emitted('openChange')).toEqual([[true]])
    if (reason === 'unmount') wrapper.unmount()
    else if (reason === 'disabled') await wrapper.setProps({ disabled: true })
    else if (reason === 'blur') window.dispatchEvent(new Event('blur'))
    else {
      document.body.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }))
      document.body.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
    }
    await nextTick()
    expect(dialog()).toBeNull()
    expect(releasePointerCapture).toHaveBeenCalledExactlyOnceWith(7)
    expect(wrapper.emitted('openChange')?.at(-1)).toEqual([false])
    expect(wrapper.emitted('change')).toBeUndefined()
  })

  it('最近使用暂停排序，筛选可组合、移除和清空', async () => {
    const options = { ...defaultGalleryOptions(), mode: 'name' as const }
    const wrapper = mountControls(options, true)
    await trigger(wrapper, '排序').trigger('click')
    expect(dialog().textContent).toContain('最近使用按使用时间排列')
    expect(dialog().querySelectorAll('button')).toHaveLength(0)
    await trigger(wrapper, '筛选').trigger('click')
    for (const [label, root] of [
      ['静图', '图片类型'], ['已收藏', '收藏'], ['无标签', '标签'],
      ['GIF', '文件格式'], ['WebP', '文件格式'],
    ] as const) {
      await click(button(label, group(root)))
      await wrapper.setProps({ options: lastChange(wrapper) })
    }
    expect(lastChange(wrapper).filters).toEqual({ animated: false, favorite: true, tagged: false, formats: ['gif', 'webp'] })
    await click(button('GIF', group('文件格式')))
    expect(lastChange(wrapper).filters.formats).toEqual(['webp'])
    await wrapper.setProps({ options: lastChange(wrapper) })
    await click(button('不限', group('收藏')))
    expect(lastChange(wrapper).filters.favorite).toBeNull()
    await wrapper.setProps({ options: lastChange(wrapper) })
    await click(button('清空筛选'))
    expect(lastChange(wrapper)).toEqual(options)
  })
})
