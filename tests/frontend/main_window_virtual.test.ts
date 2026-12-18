import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { h, nextTick } from 'vue'
import { mount, type VueWrapper } from '@vue/test-utils'
import { NDialogProvider, NMessageProvider } from 'naive-ui'
import type { Meme } from '../../src/ohmymeme/presentation/frontend/main/shared/types'
vi.mock('lottie-web/build/player/lottie_light', () => ({ default: { loadAnimation: vi.fn() } }))

// MainWindow 虚拟网格拖拽/框选接线桩：mock virtua 行窗口；jsdom 无布局，
// 滚动容器/行/卡矩形与滚动位置由可控 harness 提供；rAF 走显式队列（stepAnimationFrame），
// 不用 runAllTimers 驱动持续自排队的引擎 pump。
// 覆盖：全局槽位数学（非 0 起点）、越界取消、saving 冻结、旧查询不回滚、丢捕获取消、
// 静止指针自动滚动、加载前沿暂停与恢复、跨新页 drop、扩展窗口 drop、取消保留新页、
// 同代次失败重同步，以及自研框选（快照 XOR/四方向/离屏保留/骨架排除/取消回滚/关闭清空/键盘替代）。
// 手势用例显式指定挂载区间。布局用例用自动区间模拟 virtua 挂载时从零起算、随后由原生 scroll 更新。

const mockVirtua = vi.hoisted(() => ({
  range: [0, 0] as [number, number],
  // 桩开关：false 时不 expose 滚动方法（模拟暂时重挂/暂未就绪的 handle）
  hasHandle: true,
  automaticRange: false,
  mounts: 0,
  scrollToCalls: [] as number[],
  scrollToIndexCalls: [] as number[],
}))
const scrollState = vi.hoisted(() => ({ value: 0 }))
const rafQueue = vi.hoisted(() => ({
  callbacks: new Map<number, FrameRequestCallback>(),
  nextId: 1,
  now: 0,
}))
const geomCard = vi.hoisted(() => ({ width: 112, height: 141 }))

const GEOM_TOP = 100
const GEOM_WRAP_WIDTH = 480
const GEOM_WRAP_HEIGHT = 600
const GEOM_GAP = 10

vi.mock('virtua/vue', async () => {
  const { defineComponent, h, onMounted, onBeforeUnmount, ref } = await import('vue')
  return {
    Virtualizer: defineComponent({
      name: 'Virtualizer',
      props: {
        data: { type: Array, default: () => [] },
        bufferSize: Number,
        itemSize: Number,
        shift: Boolean,
        startMargin: Number,
        scrollRef: Object,
        itemProps: Function,
        keepMounted: Array,
        cache: Object,
      },
      emits: ['scroll', 'scrollEnd', 'resize'],
      setup(props: any, { slots, expose, emit }: any) {
        // 转发滚动容器原生 scroll（真实行为：virtua 由 scrollRef 触发 @scroll）
        const observedOffset = ref(0)
        const forwardScroll = () => {
          observedOffset.value = scrollElement()?.scrollTop ?? 0
          emit('scroll')
        }
        const scrollElement = (): HTMLElement | null => {
          const raw = props.scrollRef as unknown
          if (raw && typeof (raw as HTMLElement).addEventListener === 'function') return raw as HTMLElement
          const inner = (raw as { value?: unknown } | null)?.value
          return inner && typeof (inner as HTMLElement).addEventListener === 'function' ? (inner as HTMLElement) : null
        }
        onMounted(() => {
          mockVirtua.mounts += 1
          scrollElement()?.addEventListener('scroll', forwardScroll)
        })
        onBeforeUnmount(() => { scrollElement()?.removeEventListener('scroll', forwardScroll) })
        // 与真实 handle 同形的读数方法始终提供；滚动方法由 hasHandle 控制，
        // scrollTo(number) 写 scrollRef 元素并发送 scroll（不做真实的行卸载/测量伪装）
        const exposed: Record<string, unknown> = {
          cache: null,
          scrollOffset: 0,
          scrollSize: 0,
          viewportSize: 0,
          findItemIndex(offset: number) {
            const size = Number(props.itemSize) || 1
            const total = (props.data as unknown[]).length
            if (!total) return 0
            const margin = Number(props.startMargin) || 0
            return Math.max(0, Math.min(total - 1, Math.floor((offset - margin) / size)))
          },
          getItemOffset(index: number) {
            return (Number(props.startMargin) || 0) + index * (Number(props.itemSize) || 0)
          },
          getItemSize() {
            return Number(props.itemSize) || 0
          },
        }
        if (mockVirtua.hasHandle) {
          exposed['scrollTo'] = (offset: number) => {
            mockVirtua.scrollToCalls.push(offset)
            const element = scrollElement()
            if (element) {
              element.scrollTop = offset
              element.dispatchEvent(new Event('scroll'))
            }
          }
          exposed['scrollToIndex'] = (index: number) => { mockVirtua.scrollToIndexCalls.push(index) }
          exposed['scrollBy'] = () => {}
        }
        expose(exposed)
        return () => {
          const data = props.data as unknown[]
          let [from, to] = mockVirtua.range
          const mounted = new Set<number>()
          if (mockVirtua.automaticRange) {
            const relative = observedOffset.value - props.startMargin
            from = Math.max(0, Math.floor((relative - props.bufferSize) / props.itemSize))
            to = Math.floor((relative + GEOM_WRAP_HEIGHT + props.bufferSize) / props.itemSize)
            for (const row of props.keepMounted ?? []) mounted.add(row)
          }
          for (let index = from; index <= Math.min(to, data.length - 1); index++) {
            mounted.add(index)
          }
          const rows = [...mounted].sort((a, b) => a - b).map(index => {
            const args = { item: data[index], index }
            const slot = slots.default?.(args)
            return mockVirtua.automaticRange ? h('div', props.itemProps?.(args), slot) : slot
          })
          return h('div', { class: 'mock-virtualizer' }, rows)
        }
      },
    }),
  }
})

const CHILD_STUBS = {
  CollectionTreeNode: true,
  ConfirmDialog: true,
  ContextMenu: true,
  ImportMenu: true,
  InputDialog: true,
  SyncOverlay: true,
  TransitionGroup: false,
  UpdateDialog: true,
}

type Deferred<T> = { promise: Promise<T>; resolve: (value: T) => void }

function deferred<T>(): Deferred<T> {
  let resolve: (value: T) => void = () => {}
  const promise = new Promise<T>(r => { resolve = r })
  return { promise, resolve }
}

function makeRange(startId: number, count: number): Meme[] {
  return Array.from({ length: count }, (_, index) => ({
    id: startId + index,
    filename: `f${startId + index}.png`,
    name: `meme ${startId + index}`,
    file_hash: `h${startId + index}`,
    width: 16,
    height: 16,
    mime_type: 'image/png',
  }))
}

type BridgeHandler = (args: unknown[]) => unknown
type Call = { method: string; args: unknown[] }

// 全局 pywebview 桩：bridge.ts 直接读 globalThis.pywebview，避免 mock 模块
function installBridge(handlers: Record<string, BridgeHandler>): Call[] {
  const calls: Call[] = []
  ;(globalThis as any).pywebview = {
    api: new Proxy(
      {},
      {
        get: (_target, method) => (...args: unknown[]) => {
          const name = String(method)
          calls.push({ method: name, args })
          const handler = handlers[name]
          return Promise.resolve(handler ? handler(args) : null).then(data => ({ ok: true, status: 'success', data, failures: [] }))
        },
      },
    ),
  }
  return calls
}

async function flush(rounds = 4): Promise<void> {
  for (let i = 0; i < rounds; i++) {
    await vi.advanceTimersByTimeAsync(32)
    await nextTick()
  }
}

// 可控 rAF：一次 step 只执行当前队列（引擎 pump 的自排队回调留给下一次 step）
async function stepAnimationFrame(ms = 16): Promise<void> {
  rafQueue.now += ms
  const pending = Array.from(rafQueue.callbacks.entries())
  rafQueue.callbacks.clear()
  for (const [, callback] of pending) callback(rafQueue.now)
  await nextTick()
}

function fakeRect(left: number, top: number, width: number, height: number): DOMRect {
  return {
    left,
    top,
    right: left + width,
    bottom: top + height,
    width,
    height,
    x: left,
    y: top,
    toJSON: () => ({}),
  } as DOMRect
}

interface Geometry {
  cols: number
  cardWidth: number
  cardHeight: number
  rowPitch: number
  colPitch: number
  startMargin: number
  rowTop: (index: number) => number
  colLeft: (index: number) => number
}

// 挂载后安装滚动几何：卡宽/列距分离（112 + 10），行/卡矩形随滚动位置动态计算
function installGeometry(): Geometry {
  const wrap = document.getElementById('grid-wrap') as HTMLElement
  const grid = document.getElementById('meme-grid') as HTMLElement
  const cols = Math.max(1, Number(grid.style.getPropertyValue('--meme-cols')) || 1)
  const cardHeight = Math.max(1, Math.round(parseFloat(grid.style.getPropertyValue('--meme-card-height')) || 141))
  const cardWidth = 112
  const rowPitch = cardHeight + GEOM_GAP
  const colPitch = cardWidth + GEOM_GAP
  geomCard.width = cardWidth
  geomCard.height = cardHeight
  Object.defineProperty(wrap, 'scrollTop', {
    configurable: true,
    get: () => scrollState.value,
    set: (value: number) => { scrollState.value = Math.max(0, value) },
  })
  const rowRect = (index: number) => fakeRect(0, GEOM_TOP + index * rowPitch - scrollState.value, GEOM_WRAP_WIDTH, rowPitch)
  const cardRect = (index: number, col: number) => fakeRect(col * colPitch, GEOM_TOP + index * rowPitch - scrollState.value, cardWidth, cardHeight)
  for (const row of Array.from(grid.querySelectorAll<HTMLElement>('.virtual-meme-row'))) {
    Object.defineProperty(row, 'getBoundingClientRect', {
      configurable: true,
      value: () => rowRect(Math.max(0, Math.floor(Number(row.dataset['rowStart']) / cols))),
    })
    for (const card of Array.from(row.querySelectorAll<HTMLElement>('.meme-card'))) {
      Object.defineProperty(card, 'getBoundingClientRect', {
        configurable: true,
        value: () => {
          const slot = Number(card.dataset['slotIndex'])
          if (!Number.isInteger(slot)) return cardRect(Math.floor(Number(row.dataset['rowStart']) / cols), 0)
          return cardRect(Math.floor(slot / cols), slot % cols)
        },
      })
    }
  }
  return {
    cols,
    cardWidth,
    cardHeight,
    rowPitch,
    colPitch,
    startMargin: GEOM_TOP,
    rowTop: (index: number) => GEOM_TOP + index * rowPitch - scrollState.value,
    colLeft: (index: number) => index * colPitch,
  }
}

function cardOf(id: number): HTMLElement {
  return document.querySelector<HTMLElement>(`#meme-grid .meme-card[data-meme-id="${id}"]`) as HTMLElement
}

function slotCard(slot: number): HTMLElement {
  return document.querySelector<HTMLElement>(`#meme-grid .meme-card[data-slot-index="${slot}"]`) as HTMLElement
}

function pointerEvent(type: string, init: Partial<MouseEventInit> & { pointerId?: number }): MouseEvent {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, button: 0, ...init })
  Object.defineProperty(event, 'pointerId', { value: init.pointerId ?? 1 })
  return event
}

async function setupMainWindow(
  handlers: Record<string, BridgeHandler>,
  range: [number, number],
  startupDelay = 300,
  realFolders = false,
): Promise<{ wrapper: VueWrapper; state: any; model: any; calls: Call[] }> {
  mockVirtua.range = range
  const calls = installBridge(handlers)
  vi.resetModules()
  const model = (await import('../../src/ohmymeme/presentation/frontend/main/features/memes/useMemes')).useMemes()
  const MainWindow = (await import('../../src/ohmymeme/presentation/frontend/main/app/MainWindow.vue')).default
  const stubs: Record<string, boolean> = { ...CHILD_STUBS }
  if (realFolders) {
    delete stubs['CollectionTreeNode']
    delete stubs['ConfirmDialog']
    delete stubs['InputDialog']
    stubs['transition'] = false
  }
  const wrapper = mount(
    { render: () => h(NMessageProvider, null, { default: () => h(NDialogProvider, null, { default: () => h(MainWindow as any) }) }) },
    {
      attachTo: document.body,
      global: {
        stubs,
      },
    },
  )
  // 启动流程：init 数据 → 300ms 降级后台（rescan → auto_sync → search）
  await vi.advanceTimersByTimeAsync(startupDelay)
  await flush()
  return { wrapper, state: model.state, model, calls }
}

function baseHandlers(items: () => Meme[], reorder?: BridgeHandler): Record<string, BridgeHandler> {
  return {
    get_init_data: () => ({
      memes: items(),
      tags: [],
      collections: [],
      show_startup_animation: false,
      startup_bg_color: '#000000',
    }),
    count_memes: () => items().length,
    search_memes: (args) => {
      const offset = args[3] as number
      const limit = args[4] as number
      return items().slice(offset, offset + limit)
    },
    get_tags: () => [],
    get_collections: () => [],
    rescan_cache: () => true,
    run_auto_sync: () => true,
    check_update: () => ({ pending: false, has_update: false }),
    reorder_memes: reorder ?? (() => true),
  }
}

// 分页挂起桩：按 offset 返回可手动 resolve 的 Promise
function holdPage() {
  const waits = new Map<number, Deferred<Meme[] | null>>()
  const get = (offset: number): Deferred<Meme[] | null> => {
    let wait = waits.get(offset)
    if (!wait) {
      wait = deferred<Meme[] | null>()
      waits.set(offset, wait)
    }
    return wait
  }
  return {
    handler: (args: unknown[]): Promise<Meme[] | null> => get(args[3] as number).promise,
    resolve: (offset: number, value: Meme[] | null): void => {
      const wait = get(offset)
      waits.delete(offset)
      wait.resolve(value)
    },
  }
}

// 分页请求的 offset 调用计数
function offsetCalls(calls: Call[], offset: number): number {
  return calls.filter(call => call.method === 'search_memes' && call.args[3] === offset).length
}

const wrappers: VueWrapper[] = []
let gridWidth = GEOM_WRAP_WIDTH
let gridTop = GEOM_TOP
let notifyGridResize: () => void

function mockGridAnimations() {
  const animate = vi.fn(function (this: HTMLElement, _frames: Keyframe[], _options: KeyframeAnimationOptions) {
    return { element: this, cancel: vi.fn(), onfinish: null as (() => void) | null }
  })
  Object.defineProperty(HTMLElement.prototype, 'animate', { configurable: true, value: animate })
  return animate
}

describe('MainWindow 虚拟网格拖拽接线', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ plugins: [] }) })))
    document.body.innerHTML = ''
    mockVirtua.range = [0, 0]
    mockVirtua.hasHandle = true
    mockVirtua.automaticRange = false
    mockVirtua.mounts = 0
    mockVirtua.scrollToCalls.length = 0
    mockVirtua.scrollToIndexCalls.length = 0
    scrollState.value = 0
    rafQueue.callbacks.clear()
    rafQueue.nextId = 1
    rafQueue.now = 0
    vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
      const id = rafQueue.nextId++
      rafQueue.callbacks.set(id, callback)
      return id
    })
    vi.stubGlobal('cancelAnimationFrame', (id: number) => { rafQueue.callbacks.delete(id) })
    gridWidth = GEOM_WRAP_WIDTH
    gridTop = GEOM_TOP
    ;(globalThis as any).ResizeObserver = class {
      constructor(private callback: () => void) {}
      observe(element: HTMLElement) {
        if (element.id === 'grid-wrap') notifyGridResize = this.callback
      }
      unobserve() {}
      disconnect() {}
    }
    // jsdom 无布局：挂载前就给出滚动容器/网格尺寸与矩形（startMargin 首测即得 100）
    Object.defineProperty(HTMLElement.prototype, 'clientWidth', {
      configurable: true,
      get(this: HTMLElement) {
        return this.id === 'grid-wrap' || this.id === 'meme-grid' ? gridWidth : 0
      },
    })
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
      configurable: true,
      get(this: HTMLElement) {
        return this.id === 'grid-wrap' ? GEOM_WRAP_HEIGHT : 0
      },
    })
    Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
      configurable: true,
      get(this: HTMLElement) {
        return this.id === 'grid-wrap' ? 100000 : 0
      },
    })
    Object.defineProperty(HTMLElement.prototype, 'getBoundingClientRect', {
      configurable: true,
      value(this: HTMLElement) {
        if (this.id === 'grid-wrap') return fakeRect(0, 0, GEOM_WRAP_WIDTH, GEOM_WRAP_HEIGHT)
        if (this.id === 'meme-grid') return fakeRect(0, gridTop - scrollState.value, GEOM_WRAP_WIDTH, 100000)
        // 重渲染后新建的卡：按 data-slot-index 与固定几何回放矩形（与 installGeometry 同一数学）
        if (this.classList && this.classList.contains('meme-card')) {
          const slot = Number(this.dataset['slotIndex'])
          const grid = document.getElementById('meme-grid')
          const cols = Math.max(1, Number(grid?.style.getPropertyValue('--meme-cols')) || 4)
          if (Number.isInteger(slot)) {
            const pitchX = geomCard.width + GEOM_GAP
            const pitchY = geomCard.height + GEOM_GAP
            return fakeRect(
              (slot % cols) * pitchX,
              gridTop + Math.floor(slot / cols) * pitchY - scrollState.value,
              geomCard.width,
              geomCard.height,
            )
          }
        }
        return fakeRect(0, 0, 0, 0)
      },
    })
    // 卡片的未变换布局尺寸：不依赖实例安装，重渲染后的新卡同样可用
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', {
      configurable: true,
      get(this: HTMLElement) {
        return this.classList && this.classList.contains('meme-card') ? geomCard.width : 0
      },
    })
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', {
      configurable: true,
      get(this: HTMLElement) {
        return this.classList && this.classList.contains('meme-card') ? geomCard.height : 0
      },
    })
    if (typeof Element.prototype.scrollTo !== 'function') (Element.prototype as any).scrollTo = () => {}
    if (typeof Element.prototype.scrollBy !== 'function') (Element.prototype as any).scrollBy = () => {}
    if (typeof Element.prototype.setPointerCapture !== 'function') (Element.prototype as any).setPointerCapture = () => {}
    if (typeof Element.prototype.releasePointerCapture !== 'function') (Element.prototype as any).releasePointerCapture = () => {}
    if (typeof Element.prototype.hasPointerCapture !== 'function') (Element.prototype as any).hasPointerCapture = () => false
  })

  afterEach(() => {
    for (const wrapper of wrappers.splice(0)) wrapper.unmount()
    Reflect.deleteProperty(HTMLElement.prototype, 'animate')
    delete (globalThis as any).pywebview
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('locates the exact picker result and keeps independent favorites in sync', async () => {
    const handlers = baseHandlers(() => makeRange(1, 3))
    handlers['get_meme_path'] = () => 'C:\\gallery\\shared.png'
    const { wrapper, state } = await setupMainWindow(handlers, [0, 1])
    wrappers.push(wrapper)
    window.dispatchEvent(new CustomEvent('floating-locate', { detail: 2 }))
    await flush()
    expect(state.searchQuery).toBe('shared.png')
    expect(document.activeElement?.getAttribute('data-meme-id')).toBe('2')
    window.dispatchEvent(new CustomEvent('floating-change', { detail: { id: 2, favorited: true } }))
    await flush()
    expect(state.slots[1].favorited).toBe(true)
  })

  it('restores priority order and scopes selection to temporary gallery filters', async () => {
    const { defaultGalleryOptions, gallerySort } = await import('../../src/ohmymeme/presentation/frontend/main/features/memes/galleryOptions')
    const options = defaultGalleryOptions()
    options.priorities.reverse()
    options.priorities.forEach(rule => { rule.enabled = rule.field === 'animated' })
    const handlers = baseHandlers(() => makeRange(1, 3))
    handlers['get_init_data'] = () => ({ memes: makeRange(1, 3), collections: [], tags: [], gallery_sort: gallerySort(options), show_startup_animation: false })
    const index = deferred<unknown>()
    handlers['animation_index_status'] = () => index.promise
    handlers['save_gallery_sort'] = () => true
    handlers['search_memes'] = args => (args[5] as typeof options)?.filters.animated ? makeRange(3, 1) : makeRange(1, 3)
    handlers['count_memes'] = args => (args[3] as typeof options)?.filters.animated ? 1 : 3
    const { wrapper, calls, state, model } = await setupMainWindow(handlers, [0, 1])
    wrappers.push(wrapper)
    const controls = wrapper.getComponent({ name: 'GalleryControls' })
    expect(state.gallery).toEqual(options)
    expect(model.canReorder()).toBe(false)
    expect(calls.some(call => call.method === 'animation_index_status' && call.args[0] === true)).toBe(true)
    controls.vm.$emit('change', { ...options, filters: { ...options.filters, animated: true } })
    await flush()
    expect(wrapper.get('.grid-status').text()).toContain('1 / 3')
    await model.selectAll()
    expect([...state.selectedIds]).toEqual([3])
    const generation = state.queryGen
    index.resolve({ running: false, remaining: 0, processed: 2 })
    await flush()
    expect(state.queryGen).toBe(generation + 1)
    expect([...state.selectedIds]).toEqual([3])
    await wrapper.get('[aria-label="移除筛选 动图"]').trigger('click')
    await flush()
    expect(state.total).toBe(3)
    expect(calls.some(call => call.method === 'save_gallery_sort')).toBe(false)
    controls.vm.$emit('change', defaultGalleryOptions())
    await flush()
    expect(model.canReorder()).toBe(true)
    expect(calls.filter(call => call.method === 'save_gallery_sort').map(call => call.args)).toEqual([[gallerySort(defaultGalleryOptions())]])
  })

  it('edits image info, keeps failed drafts and reads the saved details on reopen', async () => {
    const handlers = baseHandlers(() => makeRange(50, 1))
    const info = { ...makeRange(50, 1)[0], description: '', tags: ['旧'], groups: ['动物/猫'], file_size: 2048, mime_type: 'image/png' }
    handlers['get_meme_info'] = () => info
    handlers['save_meme_info'] = () => false
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 1])
    wrappers.push(wrapper)
    const open = async () => {
      await wrapper.get('.meme-card[data-meme-id="50"]').trigger('contextmenu')
      const menu = wrapper.getComponent({ name: 'ContextMenu' })
      expect(menu.props('items')).toContainEqual({ action: 'image-info', label: '图片信息' })
      menu.vm.$emit('action', 'image-info')
      await flush()
    }
    await open()
    expect(document.querySelector('.image-info')?.textContent).toContain('动物/猫')
    const field = (id: string) => document.querySelector<HTMLInputElement>(`#image-${id}`)!
    const button = (selector: string) => document.querySelector<HTMLButtonElement>(`.image-info ${selector}`)!
    field('name').value = '小\t猫'
    field('name').dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    button('.save-info').click()
    await flush()
    expect(document.querySelector('.image-info [role="alert"]')?.textContent).toContain('制表符')
    expect(calls.some(call => call.method === 'save_meme_info')).toBe(false)
    for (const [key, value] of Object.entries({ name: '小猫', description: '趴键盘', tag: '困' })) {
      field(key).value = value
      field(key).dispatchEvent(new Event('input', { bubbles: true }))
      await nextTick()
    }
    button('[aria-label="移除标签 旧"]').click()
    field('tag').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    button('.save-info').click()
    await flush()
    expect(calls.find(call => call.method === 'save_meme_info')?.args).toEqual([50, 'h50', '小猫', '趴键盘', ['困']])
    expect(document.querySelector('.image-info [role="alert"]')).toBeTruthy()
    expect(field('description').value).toBe('趴键盘')
    handlers['save_meme_info'] = () => {
      Object.assign(info, { name: '小猫', description: '趴键盘', tags: ['困'] })
      return true
    }
    button('.save-info').click()
    await flush()
    await open()
    expect(field('name').value).toBe('小猫')
    expect(button('[aria-label="移除标签 困"]')).toBeTruthy()
    button('[aria-label="关闭图片信息"]').click()
    await flush()
    expect(calls.filter(call => call.method === 'save_meme_info')).toHaveLength(2)
  })

  it('keeps image grouping out of context menus and creates empty subgroups under the clicked folder', async () => {
    const handlers = baseHandlers(() => makeRange(50, 1))
    handlers['get_collections'] = () => [{ id: 4, name: '宠物', count: 1, children: [{ id: 5, name: '小猫', count: 1 }] }]
    handlers['create_subcollection'] = () => ({ ok: true, id: 6 })
    const { wrapper, state, calls } = await setupMainWindow(handlers, [0, 1], 300, true)
    wrappers.push(wrapper)
    const menu = wrapper.getComponent({ name: 'ContextMenu' })
    for (const id of [null, 5]) {
      state.activeCollection = id
      await flush()
      await wrapper.get('.meme-card[data-meme-id="50"]').trigger('contextmenu')
      expect(menu.props('items').map((item: { action: string }) => item.action)).toEqual([
        'rename', 'favorite', 'image-info', ...(id ? ['remove-collection'] : []), 'delete',
      ])
      menu.vm.$emit('close')
    }
    await wrapper.get('[data-collection-id="4"]').trigger('contextmenu')
    expect(menu.props('items')).toContainEqual({ action: 'new-subcollection', label: '新建子分组' })
    menu.vm.$emit('action', 'new-subcollection')
    await flush()
    const input = document.querySelector<HTMLInputElement>('.input-dialog-box input')!
    input.value = '小狗'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await flush()
    expect(calls.filter(call => ['create_subcollection', 'get_child_collections', 'add_to_existing_collection', 'add_to_collection'].includes(call.method)))
      .toEqual([{ method: 'create_subcollection', args: ['小狗', 4] }])
  })

  it.each(['single', 'failure', 'stale menu', 'stale confirmation', 'filtered batch', 'changed selection', 'global', 'global batch', 'changed paths', 'preview failed'])('meme deletion scope: %s', async choice => {
    const handlers = baseHandlers(() => makeRange(50, 3))
    const grouped = ['single', 'failure', 'stale menu', 'stale confirmation', 'filtered batch', 'changed selection'].includes(choice)
    const batch = ['filtered batch', 'changed selection', 'global batch'].includes(choice)
    handlers['get_collections'] = () => [{ id: 4, name: '宠物', children: [{ id: 5, name: '小猫', count: 3 }] }]
    handlers['delete_collection_memes'] = () => choice !== 'failure'
    handlers['delete_memes_confirmed'] = () => choice === 'changed paths'
      ? { ok: false, deleted: 0, changed: true } : { ok: true, deleted: batch ? 2 : 1 }
    handlers['get_meme_collection_paths'] = () => choice === 'preview failed' ? null : ['宠物/小猫', '旅行']
    handlers['search_memes'] = args => args[0] === '猫' ? makeRange(51, 2) : makeRange(50, 3)
    handlers['count_memes'] = args => args[0] === '猫' ? 2 : 3
    const { wrapper, state, model, calls } = await setupMainWindow(handlers, [0, 1], 300, true)
    wrappers.push(wrapper)
    state.activeCollection = grouped ? 5 : choice === 'global batch' ? -2 : null
    if (batch) state.searchQuery = '猫'
    await model.search()
    await flush()
    calls.length = 0
    if (batch) {
      await enableSortMode(wrapper)
      const buttons = wrapper.get('#organize-bar').findAll('button')
      await buttons[0]!.trigger('click')
      await flush()
      expect([...state.selectedIds]).toEqual([51, 52])
      await buttons[2]!.trigger('click')
    } else {
      await wrapper.get('.meme-card[data-meme-id="50"]').trigger('contextmenu')
      await flush()
      if (choice === 'stale menu') state.activeCollection = null
      wrapper.getComponent({ name: 'ContextMenu' }).vm.$emit('action', 'delete')
    }
    await flush()
    const box = document.querySelector<HTMLElement>('.confirm-dialog-box')
    if (choice === 'stale menu' || choice === 'preview failed') expect(box).toBeNull()
    else {
      expect(box!.textContent).toContain('宠物/小猫')
      expect(box!.textContent).toContain(grouped ? '其他分组' : '从全库永久删除')
      expect(box!.textContent).toContain(grouped ? '没有其他引用的原图将永久删除' : '旅行')
      if (choice === 'stale confirmation') state.activeCollection = null
      if (choice === 'changed selection') state.selectedIds = new Set([51])
      const confirm = box!.querySelector<HTMLButtonElement>('button:not(.confirm-dialog-cancel)')!
      expect(confirm.textContent).toContain(grouped ? '从当前分组删除' : '从全库永久删除')
      if (!grouped) expect(box!.querySelectorAll('.affected-paths li')).toHaveLength(2)
      confirm.click()
      await flush()
    }
    if (grouped) expect(calls.some(call => call.method === 'get_meme_collection_paths')).toBe(false)
    const expected = ['failure', 'single', 'filtered batch'].includes(choice)
      ? [{ method: 'delete_collection_memes', args: [5, batch ? [51, 52] : [50]] }]
      : ['global', 'global batch', 'changed paths'].includes(choice)
        ? [{ method: 'delete_memes_confirmed', args: [batch ? [51, 52] : [50], ['宠物/小猫', '旅行']] }] : []
    expect(calls.filter(call => call.method.startsWith('delete_'))).toEqual(expected)
  })

  it.each(['cancel', 'keep', 'permanent', 'active', 'other', 'failure', 'preview failure'])('sidebar folder deletion: %s', async choice => {
    const handlers = baseHandlers(() => makeRange(50, 1))
    const child = { id: 5, name: '小猫', count: 1 }
    const parent = { id: 4, name: '宠物', count: 1, children: [child] }
    const first = { id: 9, name: '风景', count: 1 }
    const last = { id: 2, name: '旅行', count: 1 }
    const fixed = { id: -2, name: '收藏夹', count: 1 }
    handlers['get_collections'] = () => [parent, first, last]
    const nested = ['permanent', 'active', 'other'].includes(choice)
    const target = nested ? [4, '宠物'] : [5, '宠物/小猫']
    const confirmation = deferred<{ ok: boolean; error?: string }>()
    const scan = deferred<unknown>()
    const scanned = { ok: true, total: 8, unregistered: 3, removed_members: 5, preserved_originals: 2, deleted_files: 6, token: 'scope', has_children: nested }
    handlers['preview_collection_delete'] = () => scan.promise
    handlers['confirm_collection_delete'] = () => confirmation.promise
    const { wrapper, state, calls } = await setupMainWindow(handlers, [0, 0], 300, true)
    wrappers.push(wrapper)
    state.activeCollection = choice === 'active' ? 4 : choice === 'other' ? 2 : 5
    await flush()
    calls.length = 0
    await wrapper.get(nested ? '#tree .tree-row' : '#tree .tree-children .tree-row').trigger('contextmenu')
    await flush()
    const menu = wrapper.getComponent({ name: 'ContextMenu' })
    expect(menu.props('items')).toContainEqual(expect.objectContaining({ action: 'delete-collection' }))
    menu.vm.$emit('action', 'delete-collection')
    await flush()
    const box = document.querySelector<HTMLElement>('.confirm-dialog-box')!
    expect(box.querySelector('.folder-path')?.textContent).toBe(nested ? '宠物' : '宠物/小猫')
    const confirm = box.querySelector<HTMLButtonElement>('button:not(.confirm-dialog-cancel)')!
    const cancel = box.querySelector<HTMLButtonElement>('.confirm-dialog-cancel')!
    expect(calls.filter(call => call.method === 'preview_collection_delete')).toEqual([
      { method: 'preview_collection_delete', args: target },
    ])
    expect(box.textContent).toContain('正在检查目录中的图片文件')
    expect(confirm.disabled).toBe(true)
    expect(document.activeElement).toBe(cancel)
    if (choice === 'preview failure') {
      scan.resolve({ ok: false, error: '目录中有无法处理的文件。' })
      await flush()
      expect(box.querySelector('[role="alert"]')?.textContent).toBe('目录中有无法处理的文件。')
      expect(box.textContent).toContain('重新预览')
      expect(calls.some(call => call.method === 'confirm_collection_delete')).toBe(false)
      return
    }
    scan.resolve(scanned)
    await flush()
    const checkbox = box.querySelector<HTMLElement>('.n-checkbox')!
    expect(checkbox.textContent).toContain('仅删除分组')
    expect(checkbox.getAttribute('aria-checked')).toBe('false')
    expect(checkbox.getAttribute('aria-disabled')).toBe(nested ? 'true' : 'false')
    expect(confirm.disabled).toBe(false)
    expect(confirm.textContent).toContain('永久删除')
    expect(box.textContent).toContain('无法撤销')
    expect(box.textContent).toContain('实际有 8 张图片，其中 3 张未入库（如重复或超尺寸的图片）')
    expect(box.textContent).toContain('其他分组仍在使用的原图会保留')
    expect(box.textContent).toContain('移除 5 条分组关系，保留 2 张原图，永久删除 6 个图片文件')
    if (choice === 'keep' || choice === 'cancel') {
      checkbox.click()
      await nextTick()
      expect(confirm.textContent).toContain('仅删除分组')
      expect(box.textContent).toContain('原图会保留')
    }
    if (choice === 'cancel') {
      cancel.click()
    } else {
      confirm.click()
      confirm.click()
      await flush()
      expect(confirm.disabled).toBe(true)
      expect(cancel.disabled).toBe(true)
      expect(box.querySelector('[role="status"]')?.textContent).toBe('正在处理删除请求…')
      box.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
      await flush()
      expect(document.querySelector('.confirm-dialog-box')).toBe(box)
      if (choice === 'failure') {
        confirmation.resolve({ ok: false, error: '目录内容已变化，请重新预览。' })
      } else {
        handlers['get_collections'] = () => choice === 'permanent' ? [fixed]
          : choice === 'keep' ? [fixed, { ...parent, children: [] }, first, last] : [fixed, first, last]
        handlers['search_memes'] = args => makeRange(Number(args[2] ?? 1) * 10, 1)
        confirmation.resolve({ ok: true })
      }
    }
    await flush()
    expect(calls.filter(call => call.method === 'confirm_collection_delete')).toEqual(choice === 'cancel' ? [] : [
      { method: 'confirm_collection_delete', args: [...target, 'scope', choice === 'keep'] },
    ])
    expect(calls.some(call => call.method.startsWith('delete_'))).toBe(false)
    expect(calls.some(call => call.method === 'add_to_existing_collection')).toBe(false)
    const selected = new Map<string, number | null>([
      ['active', first.id], ['other', last.id], ['permanent', null], ['keep', parent.id],
    ])
    const expected = selected.has(choice) ? selected.get(choice) : child.id
    expect(state.activeCollection).toBe(expected)
    if (selected.has(choice)) {
      expect(calls.filter(call => call.method === 'search_memes').map(call => call.args[2])).toEqual([expected])
      expect(slotCard(0)?.dataset['memeId']).toBe(String((expected ?? 1) * 10))
      const active = [first, last, parent].find(group => group.id === expected)
      if (active) expect(wrapper.get('#tree .tree-row.active').text()).toContain(active.name)
    }
    if (choice === 'failure') {
      expect(box.querySelector('[role="alert"]')?.textContent).toBe('目录内容已变化，请重新预览。')
      handlers['preview_collection_delete'] = () => ({ ...scanned, token: 'fresh' })
      box.querySelector<HTMLButtonElement>('button:not(.confirm-dialog-cancel)')!.click()
      await flush()
      expect(box.textContent).toContain('永久删除')
      expect(calls.filter(call => call.method === 'preview_collection_delete')).toHaveLength(2)
      expect(calls.filter(call => call.method === 'confirm_collection_delete')).toHaveLength(1)
    }
  })

  it('keeps the scrolled grid mounted while width changes and restores the same slot after reversal', async () => {
    mockVirtua.automaticRange = true
    const items = makeRange(1, 240)
    const { wrapper, calls } = await setupMainWindow(baseHandlers(() => items), [0, 0])
    wrappers.push(wrapper)
    const grid = wrapper.get<HTMLElement>('#meme-grid').element
    const wrap = wrapper.get<HTMLElement>('#grid-wrap').element
    const geometry = installGeometry()
    const originalRow = 19
    const slot = originalRow * geometry.cols
    wrap.scrollTop = GEOM_TOP + originalRow * geometry.rowPitch + 13
    wrap.dispatchEvent(new Event('scroll'))
    await stepAnimationFrame()
    await flush()
    expect(slotCard(slot)?.dataset['memeId']).toBe(String(slot + 1))
    const initialTop = wrap.scrollTop
    const initialMounts = mockVirtua.mounts
    const initialRequests = calls.filter(call => call.method === 'search_memes').length
    const scrollDuringResize = vi.fn()
    wrap.addEventListener('scroll', scrollDuringResize)

    for (const width of [454, 420, 390, 356]) {
      gridWidth = width
      notifyGridResize()
      await stepAnimationFrame()
      await vi.advanceTimersByTimeAsync(16)
      expect(mockVirtua.mounts).toBe(initialMounts)
      const livePitch = parseFloat(grid.style.getPropertyValue('--meme-card-height')) + GEOM_GAP
      expect(livePitch).toBeLessThan(geometry.rowPitch)
      expect(wrap.scrollTop).toBe(GEOM_TOP + originalRow * livePitch + 13)
      expect(slotCard(slot)).toBeTruthy()
      const outer = slotCard(slot).closest('.virtual-meme-row')?.parentElement
      expect(outer?.style.height).toBe(`${geometry.rowPitch}px`)
      expect(outer?.style.top).toBe(`${originalRow * livePitch}px`)
    }

    await vi.advanceTimersByTimeAsync(48)
    await stepAnimationFrame()
    expect(mockVirtua.mounts).toBe(initialMounts + 1)
    const narrowedCols = Number(grid.style.getPropertyValue('--meme-cols'))
    const narrowedPitch = parseFloat(grid.style.getPropertyValue('--meme-card-height')) + GEOM_GAP
    expect(narrowedCols).toBe(3)
    expect(wrap.scrollTop).toBe(GEOM_TOP + Math.floor(slot / narrowedCols) * narrowedPitch + 13)
    expect(slotCard(slot)?.dataset['memeId']).toBe(String(slot + 1))
    expect(slotCard(slot).closest('.virtual-meme-row')?.parentElement?.style.visibility).toBe('visible')
    expect(slotCard(0)?.closest('.virtual-meme-row')?.parentElement?.style.visibility).toBe('hidden')

    // 无过渡事件，最后一次宽度测量直接回到原布局。
    gridWidth = GEOM_WRAP_WIDTH
    notifyGridResize()
    await stepAnimationFrame()
    await vi.advanceTimersByTimeAsync(48)
    await stepAnimationFrame()
    expect(mockVirtua.mounts).toBe(initialMounts + 2)
    expect(wrap.scrollTop).toBe(initialTop)
    expect(slotCard(slot)?.dataset['memeId']).toBe(String(slot + 1))
    expect(calls.filter(call => call.method === 'search_memes')).toHaveLength(initialRequests)
    expect(scrollDuringResize).not.toHaveBeenCalled()
  }, 12_000)

  it('measures the latest width and keeps the new query at the top when a sidebar resize is pending', async () => {
    mockVirtua.automaticRange = true
    let items = makeRange(1, 300)
    const { wrapper, model, state } = await setupMainWindow(baseHandlers(() => items), [0, 0])
    wrappers.push(wrapper)
    const wrap = wrapper.get<HTMLElement>('#grid-wrap').element
    installGeometry()
    wrap.scrollTop = GEOM_TOP + 2000
    wrap.dispatchEvent(new Event('scroll'))
    await stepAnimationFrame()
    const initialGeneration = state.queryGen
    const initialMounts = mockVirtua.mounts
    gridWidth = 356
    notifyGridResize()
    await stepAnimationFrame()
    items = makeRange(1000, 300)
    await model.search()
    expect(state.queryGen).toBeGreaterThan(initialGeneration)

    gridWidth = 620
    notifyGridResize()
    await stepAnimationFrame()
    await vi.advanceTimersByTimeAsync(48)
    await stepAnimationFrame()
    expect(mockVirtua.mounts).toBe(initialMounts + 1)
    expect(wrapper.get<HTMLElement>('#meme-grid').element.style.getPropertyValue('--meme-cols')).toBe('5')
    expect(wrap.scrollTop).toBe(0)
    expect(slotCard(0)?.dataset['memeId']).toBe('1000')
  })

  it('moves cards shared by both column layouts with independent translate and scale', async () => {
    const animate = mockGridAnimations()
    const { wrapper } = await setupMainWindow(baseHandlers(() => makeRange(1, 80)), [0, 5])
    wrappers.push(wrapper)
    installGeometry()

    gridWidth = 356
    notifyGridResize()
    await nextTick()
    expect(animate).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(48)

    const calls = animate.mock.results.map(({ value }, index) => ({
      element: value.element,
      frames: animate.mock.calls[index]?.[0],
      options: animate.mock.calls[index]?.[1],
    }))
    const moved = calls.find(({ element }) => element.dataset['memeId'] === '7')
    expect(moved).toBeDefined()
    expect(moved?.frames?.[0]?.['translate']).toMatch(/^-?\d.*px -?\d.*px$/)
    expect(moved?.frames?.[0]?.['translate']).not.toBe('0px 0px')
    expect(moved?.frames?.[1]).toEqual({ translate: '0px 0px', scale: '1 1' })
    expect(moved?.options?.easing).toBe('cubic-bezier(0.2, 0, 0, 1)')
    expect(calls.every(({ element }) => element.matches('#meme-grid [data-meme-id]'))).toBe(true)
  })

  it('fades only a collection change and keeps the outgoing copy inert', async () => {
    const animate = mockGridAnimations()
    let items = makeRange(1, 40)
    const { wrapper, model } = await setupMainWindow(baseHandlers(() => items), [0, 4])
    wrappers.push(wrapper)
    installGeometry()

    items = makeRange(100, 40)
    model.setActiveCollection(-4)
    const copy = wrapper.get('.grid-fade-copy')
    expect(copy.attributes()).toMatchObject({ 'aria-hidden': 'true', inert: '' })
    expect(copy.find('[data-meme-id]').exists()).toBe(false)
    await flush()
    expect(cardOf(100)).toBeTruthy()
    expect(animate.mock.results.map(({ value }) => value.element)).toContain(wrapper.get('#meme-grid').element)
    animate.mock.results[0]?.value.onfinish?.()
    expect(wrapper.find('.grid-fade-copy').exists()).toBe(false)

    animate.mockClear()
    model.setSearch('test')
    await model.search()
    await flush()
    expect(animate).not.toHaveBeenCalled()

    vi.stubGlobal('matchMedia', () => ({ matches: true }))
    model.setActiveCollection(null)
    await flush()
    expect(animate).not.toHaveBeenCalled()
  })

  it('tracks a changing folder header while retaining the current virtualizer', async () => {
    mockVirtua.automaticRange = true
    gridTop = 1500
    const { wrapper } = await setupMainWindow(baseHandlers(() => makeRange(1, 140)), [0, 0])
    wrappers.push(wrapper)
    const wrap = wrapper.get<HTMLElement>('#grid-wrap').element
    const { cols, rowPitch } = installGeometry()
    const slot = 5 * cols
    wrap.scrollTop = gridTop + 5 * rowPitch + 13
    wrap.dispatchEvent(new Event('scroll'))
    await stepAnimationFrame()
    const initialMounts = mockVirtua.mounts

    gridWidth = 530
    gridTop = 300
    notifyGridResize()
    await nextTick()

    expect(mockVirtua.mounts).toBe(initialMounts)
    const livePitch = parseFloat(wrapper.get<HTMLElement>('#meme-grid').element.style.getPropertyValue('--meme-card-height')) + GEOM_GAP
    expect(livePitch).toBeGreaterThan(rowPitch)
    expect(wrap.scrollTop).toBe(gridTop + 5 * livePitch + 13)
    expect(slotCard(slot)?.dataset['memeId']).toBe(String(slot + 1))
    expect(slotCard(slot).closest('.virtual-meme-row')?.parentElement?.style.visibility).toBe('visible')
  })

  it('restores the original slot on reversal after the browser clamps the scroll position', async () => {
    mockVirtua.automaticRange = true
    const items = makeRange(1, 100)
    const { wrapper } = await setupMainWindow(baseHandlers(() => items), [0, 0])
    wrappers.push(wrapper)
    const grid = wrapper.get<HTMLElement>('#meme-grid').element
    const wrap = wrapper.get<HTMLElement>('#grid-wrap').element
    const { cols, rowPitch } = installGeometry()
    const initialTop = GEOM_TOP + 21 * rowPitch + 3
    wrap.scrollTop = initialTop
    wrap.dispatchEvent(new Event('scroll'))
    await stepAnimationFrame()
    Object.defineProperty(wrap, 'scrollTop', {
      configurable: true,
      get: () => scrollState.value,
      set(value: number) {
        const activeCols = Number(grid.style.getPropertyValue('--meme-cols'))
        const activePitch = parseFloat(grid.style.getPropertyValue('--meme-card-height')) + GEOM_GAP
        const max = GEOM_TOP + Math.ceil(items.length / activeCols) * activePitch - GEOM_WRAP_HEIGHT
        scrollState.value = Math.max(0, Math.min(value, max))
      },
    })

    gridWidth = 752
    notifyGridResize()
    await stepAnimationFrame()
    await vi.advanceTimersByTimeAsync(48)
    const wideCols = Number(grid.style.getPropertyValue('--meme-cols'))
    const widePitch = parseFloat(grid.style.getPropertyValue('--meme-card-height')) + GEOM_GAP
    const anchorRow = Math.floor(21 * cols / wideCols)
    expect(wrap.scrollTop).toBeLessThan(GEOM_TOP + anchorRow * widePitch + 3)
    wrap.dispatchEvent(new Event('scroll'))

    gridWidth = GEOM_WRAP_WIDTH
    notifyGridResize()
    await stepAnimationFrame()
    await vi.advanceTimersByTimeAsync(48)
    expect(wrap.scrollTop).toBe(initialTop)
    expect(slotCard(21 * cols)?.dataset['memeId']).toBe(String(21 * cols + 1))
  })

  it('collapses only the sidebar and keeps the titlebar search interactive', async () => {
    const handlers = baseHandlers(() => makeRange(1, 2))
    handlers['start_window_drag'] = () => true
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    expect(wrapper.get('#titlebar').classes()).not.toContain('has-search-providers')
    expect(wrapper.find('.search-provider-button').exists()).toBe(false)
    const tree = wrapper.get('#tree').element
    const toggle = wrapper.get<HTMLButtonElement>('.sidebar-toggle')
    expect(toggle.attributes('aria-expanded')).toBe('true')

    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    expect(toggle.attributes('aria-label')).toBe('展开侧边栏')
    expect(wrapper.get('.sidebar-viewport').attributes()).toHaveProperty('inert')
    expect(wrapper.get('#tree').element).toBe(tree)

    const search = wrapper.get<HTMLInputElement>('#titlebar #search')
    await search.trigger('mousedown')
    await search.setValue('meme')
    await vi.advanceTimersByTimeAsync(300)
    expect(calls.some(call => call.method === 'start_window_drag')).toBe(false)
    expect(calls.some(call => call.method === 'search_memes' && call.args[0] === 'meme')).toBe(true)
    await wrapper.get('.search-clear').trigger('click')
    expect(search.element.value).toBe('')
    expect(document.activeElement).toBe(search.element)

    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('true')
    expect(wrapper.get('.sidebar-viewport').attributes()).not.toHaveProperty('inert')
    expect(wrapper.get('#tree').element).toBe(tree)
  })

  it('clears the hotkey with Escape without closing settings and blocks toggles through nested dialogs', async () => {
    const handlers = baseHandlers(() => [])
    handlers['get_settings'] = () => ({ hotkey: 'Ctrl+Alt+N' })
    handlers['save_settings'] = () => true
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    const modalStates = () => calls.filter(c => c.method === 'set_modal_open').map(c => c.args[0])
    window.openSettingsPanel?.()
    await flush()
    expect(modalStates()).toEqual([false, true])
    const input = document.querySelector<HTMLInputElement>('#s-hotkey')!
    input.focus()
    input.click()
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true, cancelable: true }))
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', repeat: true, bubbles: true, cancelable: true }))
    input.dispatchEvent(new KeyboardEvent('keyup', { key: 'Escape', code: 'Escape', bubbles: true }))
    await flush()
    expect(input.value).toBe('无快捷键')
    expect(document.querySelector('.settings-discard-dialog')).toBeNull()
    const close = document.querySelector<HTMLButtonElement>('.workspace-panel-close')!
    close.click()
    await flush()
    document.querySelector<HTMLButtonElement>('.settings-discard-dialog button')!.click()
    await flush()
    expect(document.querySelectorAll('.n-modal-mask')).toHaveLength(1)
    expect(modalStates()).toEqual([false, true])
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true }))
    await flush()
    expect(calls.find(c => c.method === 'save_settings')?.args[0]).toMatchObject({ hotkey: 'none' })
    handlers['set_modal_open'] = vi.fn().mockRejectedValueOnce(new Error('temporary')).mockResolvedValue(null)
    close.click()
    await flush()
    expect(document.querySelectorAll('.n-modal-mask')).toHaveLength(0)
    await vi.advanceTimersByTimeAsync(250)
    expect(modalStates()).toEqual([false, true, false, false])
    expect(calls.some(c => c.method === 'hide_window')).toBe(false)
  })

  it('minimizes from the titlebar without hiding the window', async () => {
    const handlers = baseHandlers(() => makeRange(1, 2))
    handlers['minimize_window'] = () => true
    handlers['hide_window'] = () => null
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    await wrapper.get('#titlebar [aria-label="最小化窗口"]').trigger('click')
    await flush()
    const actions = () => calls.filter(c => ['minimize_window', 'hide_window'].includes(c.method)).map(c => c.method)
    expect(actions()).toEqual(['minimize_window'])
    await wrapper.get('#titlebar [aria-label="隐藏窗口"]').trigger('click')
    expect(actions()).toEqual(['minimize_window', 'hide_window'])
  })

  it('opens settings and plugins in the main view and dispatches the fixed project link', async () => {
    const handlers = baseHandlers(() => makeRange(1, 2))
    handlers['get_settings'] = () => ({ hotkey: 'Ctrl+Alt+N' })
    handlers['open_project_page'] = () => true
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    const { NDropdown } = await import('naive-ui')
    const menu = wrapper.findComponent(NDropdown)
    expect(menu.props('options')?.slice(-2).map(option => option.key)).toEqual(['plugins', 'settings'])
    await wrapper.get('.logo').trigger('dblclick')
    expect(calls.filter(call => call.method === 'open_project_page')).toEqual([{ method: 'open_project_page', args: [] }])
    window.openSettingsPanel?.()
    await flush()
    expect(document.querySelector('.workspace-panel h1')?.textContent).toBe('设置')
    expect(document.querySelector('#settings-nav [data-group="base"]')?.getAttribute('aria-current')).toBe('true')
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true }))
    await flush()
    expect(calls.some(call => call.method === 'hide_window')).toBe(false)
    menu.vm.$emit('select', 'plugins')
    await flush()
    expect(document.querySelector('.workspace-panel h1')?.textContent).toBe('插件')
    const headerButtons = document.querySelectorAll('.workspace-panel header button')
    expect(Array.from(headerButtons, button => button.getAttribute('aria-label'))).toEqual(['刷新插件来源', '关闭插件'])
    expect(calls.every(call => call.method !== 'open_settings')).toBe(true)
  })

  it('图片右键动作固定打开时的选图和代次，仅向声明的动作传参', async () => {
    const action = { id: 'inspect', execution: 'request', input_schema: { type: 'object', additionalProperties: false,
      properties: { meme_ids: { type: 'array' } }, required: ['meme_ids'] } }
    const row = { id: 'inspect', point: 'main.context_menu', label: '检查选图', action: action.id, when: { selection_count_gt: 1 } }
    const plugin = { id: 'example.inspect', schema_version: 3, can_use: true, effective_enabled: true, generation: 4,
      descriptor: { actions: [action], contributes: [row] }, point_projection: { points: [{ ...row, renderer: 'context_menu', execution: 'request' }] } }
    const fetcher = vi.fn(async (url: string, _options?: RequestInit) => {
      const data = url === '/api/extensions' ? { api_version: 3, plugins: [plugin] } : url.endsWith('/invoke') ? { result: 'ok' } : { connections: [] }
      return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) }
    })
    vi.stubGlobal('fetch', fetcher)
    const { wrapper, state } = await setupMainWindow(baseHandlers(() => makeRange(50, 3)), [0, 1], 300, true)
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    state.selectedIds = new Set([51, 52])
    const menu = wrapper.getComponent({ name: 'ContextMenu' })
    await wrapper.get('.meme-card[data-meme-id="50"]').trigger('contextmenu')
    expect(menu.props('items')).not.toContainEqual(expect.objectContaining({ label: row.label }))
    await wrapper.get('.meme-card[data-meme-id="51"]').trigger('contextmenu')
    const key = `extension:${JSON.stringify([plugin.id, row.id])}`
    expect(menu.props('items').slice(-3)).toEqual([expect.objectContaining({ divider: true }),
      { action: key, label: row.label, disabled: false }, expect.objectContaining({ action: 'delete' })])
    state.selectedIds.clear()
    menu.vm.$emit('action', key)
    menu.vm.$emit('action', key)
    await flush()
    const requests = fetcher.mock.calls.filter(([url]) => url === '/api/extensions/example.inspect/invoke')
    expect(requests).toHaveLength(1)
    expect(JSON.parse(String(requests[0]?.[1]?.body))).toEqual({ action: action.id, arguments: { meme_ids: [51, 52] }, expected_generation: 4 })
  })

  it('扩展搜索仅响应显式提交，按所选提供方及宿主复核后的排名展示并复制图片', async () => {
    const action = { id: 'search', execution: 'task', interaction: 'none', task: { cancellable: true } }
    const row = { id: 'search', point: 'main.search_provider', label: '搜索图片', action: action.id }
    const plugins = ['example.a', 'example.b'].map(id => ({ id, schema_version: 3, can_use: true, generation: 4,
      descriptor: { actions: [action], contributes: [row] }, point_projection: { points: [{ ...row, renderer: 'search_provider', execution: 'task' }] } }))
    const task = { plugin_id: 'example.b', action_id: 'search', task_id: 'search-task', generation: 4, state: 'running' }
    let pluginError = ''
    const fetcher = vi.fn(async (url: string, _options?: RequestInit) => {
      const data = url === '/api/extensions' ? { api_version: 3, plugins }
        : url.endsWith('/invoke') ? { ok: true, result: task }
        : url.endsWith('/search-results') ? { ok: true, items: [
          { id: 52, name: 'meme 52', filename: 'f52.png' }, { id: 50, name: 'meme 50', filename: 'f50.png' },
        ] }
        : url.endsWith('/search-task') ? { task: { ...task, state: 'completed', result: { version: 1,
          hits: [{ id: 52, score: 0.9 }, { id: 999, score: 0.8 }, { id: 50, score: 0.7 }], error_code: pluginError } } }
        : { connections: [] }
      return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) }
    })
    vi.stubGlobal('fetch', fetcher)
    const handlers = baseHandlers(() => makeRange(50, 3))
    handlers['copy_meme'] = () => ({ ok: true })
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 1])
    wrappers.push(wrapper)
    expect(wrapper.get('#titlebar').classes()).toContain('has-search-providers')
    await wrapper.get('#search').setValue('猫猫')
    await flush(12)
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/invoke'))).toBe(false)
    await wrapper.get('.search-provider-button').trigger('click')
    await flush()
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/invoke'))).toBe(false)
    const select = document.querySelector<HTMLSelectElement>('#search-provider-select')!
    select.value = `extension:${JSON.stringify(['example.b', row.id])}`
    select.dispatchEvent(new Event('change', { bubbles: true }))
    await flush()
    document.querySelector<HTMLButtonElement>('.provider-controls button')!.click()
    await flush(15)
    const invocation = fetcher.mock.calls.find(([url]) => url.endsWith('/invoke'))!
    expect(invocation[0]).toBe('/api/extensions/example.b/invoke')
    expect(JSON.parse(String(invocation[1]?.body))).toEqual({ action: 'search', arguments: { version: 1, query: '猫猫', image_id: 0, limit: 100 }, expected_generation: 4 })
    expect(JSON.parse(String(fetcher.mock.calls.find(([url]) => url.endsWith('/search-results'))?.[1]?.body))).toEqual({ ids: [52, 999, 50] })
    expect(calls.filter(call => call.method === 'get_meme_info')).toHaveLength(0)
    expect(Array.from(document.querySelectorAll('.provider-hit img'), img => img.getAttribute('src'))).toEqual(['/api/thumb/52/f52.png', '/api/thumb/50/f50.png'])
    document.querySelector<HTMLButtonElement>('.provider-hit')!.click()
    await flush()
    expect(calls).toContainEqual({ method: 'copy_meme', args: [52] })
    pluginError = 'provider_specific_failure'
    document.querySelector<HTMLButtonElement>('.provider-controls button')!.click()
    await flush(15)
    expect(document.querySelector('.provider-status')?.textContent).toContain('搜索未完成，请检查插件设置与授权')
    expect(document.querySelector('.provider-status')?.textContent).not.toContain(pluginError)
    expect(document.querySelectorAll('.provider-hit')).toHaveLength(0)
    expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/search-results'))).toHaveLength(1)
  })

  it('以图搜图固定右键图片，关闭后取消迟到的启动任务', async () => {
    const action = { id: 'search', execution: 'task', interaction: 'none', task: { cancellable: true } }
    const row = { id: 'search', point: 'main.search_provider', label: '搜索图片', action: action.id }
    const plugin = { id: 'example.image', schema_version: 3, can_use: true, generation: 2,
      descriptor: { actions: [action], contributes: [row] }, point_projection: { points: [{ ...row, renderer: 'search_provider', execution: 'task' }] } }
    const task = { plugin_id: plugin.id, action_id: action.id, task_id: 'late-task', generation: 2, state: 'running' }
    const start = deferred<unknown>()
    const fetcher = vi.fn(async (url: string, _options?: RequestInit) => {
      const data = url === '/api/extensions' ? { api_version: 3, plugins: [plugin] }
        : url.endsWith('/invoke') ? await start.promise
        : url.endsWith('/cancel') ? { task: { ...task, state: 'cancelled', cancel_requested: true } }
        : { connections: [] }
      return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) }
    })
    vi.stubGlobal('fetch', fetcher)
    const { wrapper } = await setupMainWindow(baseHandlers(() => makeRange(50, 3)), [0, 1])
    wrappers.push(wrapper)
    const menu = wrapper.getComponent({ name: 'ContextMenu' })
    await wrapper.get('.meme-card[data-meme-id="51"]').trigger('contextmenu')
    expect(menu.props('items')).toContainEqual(expect.objectContaining({ action: 'search-by-image' }))
    menu.vm.$emit('action', 'search-by-image')
    await flush()
    expect(document.querySelector('.provider-source')?.textContent).toContain('meme 51')
    document.querySelector<HTMLButtonElement>('.provider-controls button')!.click()
    await flush()
    expect(JSON.parse(String(fetcher.mock.calls.find(([url]) => url.endsWith('/invoke'))?.[1]?.body))).toEqual({ action: 'search', arguments: { version: 1, query: '', image_id: 51, limit: 100 }, expected_generation: 2 })
    const { NModal } = await import('naive-ui')
    wrapper.getComponent({ name: 'SearchProviderDialog' }).getComponent(NModal).vm.$emit('update:show', false)
    start.resolve({ ok: true, result: task })
    await flush()
    expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/cancel'))).toHaveLength(1)
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/search-results'))).toBe(false)
  })

  it('Shift+F10 打开图片菜单后 Enter 与 Space 交给菜单，关闭后才允许复制或勾选', async () => {
    const action = { id: 'search', execution: 'task', interaction: 'none', task: { cancellable: true } }
    const row = { id: 'search', point: 'main.search_provider', label: '搜索图片', action: action.id }
    const plugin = { id: 'example.image', schema_version: 3, can_use: true, generation: 2,
      descriptor: { actions: [action], contributes: [row] }, point_projection: { points: [{ ...row, renderer: 'search_provider', execution: 'task' }] } }
    vi.stubGlobal('fetch', async (url: string) => ({ ok: true, json: async () => ({ ok: true, status: 'success',
      data: url === '/api/extensions' ? { api_version: 3, plugins: [plugin] } : { connections: [] }, failures: [] }) }))
    const handlers = baseHandlers(() => makeRange(50, 3))
    handlers['copy_meme'] = () => ({ ok: true })
    const { wrapper, state, calls } = await setupMainWindow(handlers, [0, 1])
    wrappers.push(wrapper)
    const card = wrapper.get<HTMLElement>('.meme-card[data-meme-id="51"]')
    const menu = wrapper.getComponent({ name: 'ContextMenu' })
    const propagated: KeyboardEvent[] = []
    const capture = (event: KeyboardEvent) => propagated.push(event)
    document.addEventListener('keydown', capture)
    try {
      card.element.focus()
      await card.trigger('keydown', { key: 'F10', shiftKey: true })
      expect(menu.props('visible')).toBe(true)
      expect(menu.props('items')).toContainEqual(expect.objectContaining({ action: 'search-by-image' }))
      for (const key of ['Enter', ' ']) await card.trigger('keydown', { key })
      expect(propagated.map(event => [event.key, event.defaultPrevented])).toEqual([['Enter', false], [' ', false]])
      expect(calls.filter(call => call.method === 'copy_meme')).toHaveLength(0)
      await card.trigger('keydown', { key: 'Escape' })
      expect(menu.props('visible')).toBe(false)
      await card.trigger('keydown', { key: 'Enter' })
      expect(calls).toContainEqual({ method: 'copy_meme', args: [51] })
      await enableSortMode(wrapper)
      await card.trigger('keydown', { key: 'F10', shiftKey: true })
      expect(menu.props('visible')).toBe(true)
      await card.trigger('keydown', { key: 'Enter' })
      await card.trigger('keydown', { key: ' ' })
      expect(state.selectedIds.size).toBe(0)
      await card.trigger('keydown', { key: 'Escape' })
      await card.trigger('keydown', { key: ' ' })
      expect(state.selectedIds.has(51)).toBe(true)
      expect(calls.filter(call => call.method === 'copy_meme')).toHaveLength(1)
    } finally { document.removeEventListener('keydown', capture) }
  })

  it('图片右键单选可调用限一张的动作，多选隐藏并阻止旧菜单调用', async () => {
    const ids = { type: 'array', maxItems: 1, items: { type: 'integer' } }
    const actions = [{ properties: { meme_ids: ids } }, { additionalProperties: ids }].map((schema, index) => ({
      id: `single${index}`, execution: 'request', input_schema: { type: 'object', ...schema },
    }))
    const rows = actions.map(({ id }) => ({ id, label: id, action: id, point: 'main.context_menu' }))
    const plugin = { id: 'example.single', schema_version: 3, can_use: true, effective_enabled: true, generation: 7,
      descriptor: { actions, contributes: rows }, point_projection: { points: rows.map(row => ({ ...row, renderer: 'context_menu', execution: 'request' })) } }
    const requests: unknown[] = []
    vi.stubGlobal('fetch', async (url: string, options?: RequestInit) => {
      if (url.endsWith('/invoke')) requests.push(JSON.parse(String(options?.body)))
      const data = url === '/api/extensions' ? { api_version: 3, plugins: [plugin] } : url.endsWith('/invoke') ? { result: 'ok' } : { connections: [] }
      return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) }
    })
    const { wrapper, state } = await setupMainWindow(baseHandlers(() => makeRange(50, 3)), [0, 1], 300, true)
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    state.selectedIds = new Set([51])
    const card = wrapper.get('.meme-card[data-meme-id="51"]')
    const menu = wrapper.getComponent({ name: 'ContextMenu' })
    const keys = rows.map(row => `extension:${JSON.stringify([plugin.id, row.id])}`)
    for (const key of keys) {
      await card.trigger('contextmenu')
      expect(menu.props('items')).toContainEqual(expect.objectContaining({ action: key, disabled: false }))
      menu.vm.$emit('action', key)
      await flush()
    }
    expect(requests).toEqual(rows.map(row => ({ action: row.id, arguments: { meme_ids: [51] }, expected_generation: 7 })))
    state.selectedIds.add(52)
    await card.trigger('contextmenu')
    for (const key of keys) {
      expect(menu.props('items')).not.toContainEqual(expect.objectContaining({ action: key }))
      menu.vm.$emit('action', key)
      await flush()
    }
    expect(requests).toHaveLength(2)
  })

  it('图片右键隐藏不兼容动作，后台任务启动失败后允许重新点击', async () => {
    const ids = { type: 'array', items: { type: 'integer' } }
    const actions = [
      { properties: { meme_ids: ids } },
      { properties: { meme_ids: { type: 'array', items: { type: 'string' } } } },
      { additionalProperties: { type: 'string' } },
      { properties: { meme_ids: ids, collection_id: { type: 'integer' } }, required: ['collection_id'] },
    ].map((schema, index) => ({ id: `action${index}`, execution: 'task', background: true, input_schema: { type: 'object', ...schema } }))
    const rows = actions.map(({ id }) => ({ id, label: id, action: id, point: 'main.context_menu' }))
    const plugin = { id: 'example.retry', schema_version: 3, can_use: true, effective_enabled: true, generation: 5,
      descriptor: { actions, contributes: rows }, point_projection: { points: rows.map(row => ({ ...row, renderer: 'context_menu', execution: 'task' })) } }
    const task = { plugin_id: plugin.id, action_id: 'action0', task_id: 'context-retry', generation: 5, state: 'running' }
    let attempts = 0
    vi.stubGlobal('fetch', async (url: string) => {
      if (url.endsWith('/invoke') && ++attempts === 1) throw new Error('启动失败')
      const data = url === '/api/extensions' ? { api_version: 3, plugins: [plugin] } : url.endsWith('/invoke') ? { result: task } : { connections: [] }
      return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) }
    })
    const { wrapper } = await setupMainWindow(baseHandlers(() => makeRange(50, 1)), [0, 1])
    const { menuInvocations, menuTasks } = await import('../../src/ohmymeme/presentation/frontend/shared/extension-menu-tasks')
    wrappers.push(wrapper)
    const menu = wrapper.getComponent({ name: 'ContextMenu' })
    const key = `extension:${JSON.stringify([plugin.id, task.action_id])}`
    try {
      for (let attempt = 1; attempt <= 2; attempt++) {
        await wrapper.get('.meme-card[data-meme-id="50"]').trigger('contextmenu')
        const items = menu.props('items').filter((item: { action: string }) => item.action.startsWith('extension:'))
        expect(items).toEqual([{ action: key, label: task.action_id, disabled: false }])
        menu.vm.$emit('action', key)
        expect(menuInvocations.has(key)).toBe(true)
        await flush()
        expect(menuInvocations.has(key)).toBe(false)
        expect(attempts).toBe(attempt)
        expect(menuTasks.get(task.task_id)?.background).toBe(attempt === 2 ? true : undefined)
      }
    } finally { menuTasks.delete(task.task_id) }
  })

  it('dispatches same-named extension menu actions and views using their active plugin identity', async () => {
    const action = { id: 'run', execution: 'request', input_schema: { type: 'object', additionalProperties: false } }
    const required = { id: 'needs-input', execution: 'request', input_schema: { type: 'object', properties: { name: { type: 'string', default: 'example' } }, required: ['name'] } }
    const command = { id: 'tool', point: 'menu.item', label: '同名工具', action: action.id }
    const notEligible = { id: 'required', point: 'menu.item', label: '需要输入参数', action: required.id }
    const view = { id: 'tool', point: 'menu.item', label: '同名工具', view: { kind: 'iframe', entry: 'ui/index.html', assets_root: 'ui' }, actions: [] }
    const commands = [command, { ...command, id: 'another', label: '另一个工具' }, notEligible]
    const first = { id: 'first.tool', label: '工具', schema_version: 3, version: '1', can_use: true, effective_enabled: true,
      descriptor: { actions: [action, required], contributes: commands }, point_projection: { points: commands.map(row => ({ ...row, renderer: 'menus', execution: 'request' })) } }
    const second = { id: 'second.tool', label: '工具面板', schema_version: 3, version: '1', can_use: true, effective_enabled: true, generation: 1,
      descriptor: { actions: [], contributes: [view] }, point_projection: { points: [{ ...view, renderer: 'menus' }] } }
    let plugins = [first, second, { ...first, id: 'third.tool', label: '同步' }]
    const fetcher = vi.fn(async (url: string, _options?: RequestInit) => {
      const data = url === '/api/extensions' ? { api_version: 3, plugins }
        : url.endsWith('/settings') ? { values: {}, migration_required: [] }
          : url.endsWith('/invoke') ? { result: 'ok' } : { selected: {}, connections: [] }
      return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) }
    })
    vi.stubGlobal('fetch', fetcher)
    const { wrapper, calls } = await setupMainWindow(baseHandlers(() => makeRange(1, 2)), [0, 0])
    wrappers.push(wrapper)
    const { NDropdown } = await import('naive-ui')
    const menu = wrapper.findComponent(NDropdown)
    const tools = () => menu.props('options')?.find(option => option.key === 'extension-tools')?.['children'] as { label: string; key: string }[] | undefined
    expect(tools()?.map(row => row.label)).toEqual(['工具面板（first.tool）', '工具面板（second.tool）', '同步面板（third.tool）'])
    await enableSortMode(wrapper)
    const more = wrapper.get('#title-more')
    const pressKey = (target: EventTarget, key: string, repeat = false) => target.dispatchEvent(new KeyboardEvent('keydown', { key, repeat, bubbles: true, cancelable: true }))
    const escapeFromMenu = async (navigate: boolean) => {
      await more.trigger('click')
      await flush()
      expect(more.attributes('aria-expanded')).toBe('true')
      const submenuEntry = [...document.querySelectorAll('.n-dropdown-option-body')].find(el => el.textContent?.trim() === '扩展工具')
      expect(submenuEntry).toBeTruthy()
      if (navigate) {
        pressKey(more.element, 'ArrowDown')
        pressKey(more.element, 'ArrowDown')
        await flush()
        expect(submenuEntry!.classList.contains('n-dropdown-option-body--pending')).toBe(true)
      }
      // 从实际传送到 body 的下拉节点发送原生事件，覆盖 document 捕获与冒泡顺序。
      pressKey(submenuEntry!, 'Escape')
      await flush()
      expect(more.attributes('aria-expanded')).toBe('false')
      expect(document.activeElement).toBe(more.element)
      pressKey(more.element, 'Escape', true)
    }
    await escapeFromMenu(true)
    expect(wrapper.get('button[title="整理模式"]').attributes('aria-pressed')).toBe('true')
    pressKey(more.element, 'Escape')
    await flush()
    expect(wrapper.get('button[title="整理模式"]').attributes('aria-pressed')).toBe('false')
    await escapeFromMenu(false)
    expect(calls.some(call => call.method === 'hide_window')).toBe(false)

    const [firstTool, secondTool] = tools()!
    menu.vm.$emit('select', firstTool!.key)
    await flush()
    const buttons = [...document.querySelectorAll<HTMLButtonElement>('.menu-panel-actions button')]
    expect(buttons.map(button => button.textContent?.trim())).toEqual(['另一个工具', '同名工具'])
    expect(fetcher.mock.calls.some(([url]) => url.endsWith('/invoke'))).toBe(false)
    buttons[1]!.click()
    await flush()
    expect(fetcher.mock.calls.find(([url]) => url === '/api/extensions/first.tool/invoke')?.[1]?.body).toBe(JSON.stringify({ action: 'run', arguments: {} }))
    menu.vm.$emit('select', secondTool!.key)
    await flush()
    expect(document.querySelector('iframe[title="同名工具"]')?.getAttribute('src')).toBe('/api/extensions/second.tool/ui/ui/index.html')
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true }))
    await flush()
    expect(calls.some(call => call.method === 'hide_window')).toBe(false)
    expect(document.querySelector('iframe[title="同名工具"]')).toBeNull()
    menu.vm.$emit('select', secondTool!.key)
    await flush()
    expect(document.querySelector('iframe[title="同名工具"]')).toBeTruthy()
    plugins = [{ ...first, version: '2', descriptor: { actions: [], contributes: [] }, point_projection: { points: [] } }]
    window.dispatchEvent(new Event('ohmymeme:extensions-changed'))
    await flush()
    expect(tools()).toBeUndefined()
    expect(document.querySelector('iframe[title="同名工具"]')).toBeNull()
    menu.vm.$emit('select', firstTool!.key)
    await flush()
    expect(fetcher.mock.calls.filter(([url]) => url.endsWith('/invoke'))).toHaveLength(1)
  })

  it.each(['mouseup', 'blur', 'native', 'lost-button', 'new-press', 'bridge-error'])('stops titlebar movement on %s', async reason => {
    const native = deferred<boolean>()
    const handlers = baseHandlers(() => makeRange(1, 2))
    handlers['start_window_drag'] = async () => {
      const handled = await native.promise
      if (reason === 'bridge-error') throw new Error('lost reply')
      return handled
    }
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    await wrapper.get('#titlebar').trigger('mousedown', { button: 0, screenX: 10 })
    document.dispatchEvent(new MouseEvent('mousemove', { buttons: 1, screenX: 20 }))
    if (reason === 'mouseup') document.dispatchEvent(new MouseEvent('mouseup'))
    if (reason === 'blur') window.dispatchEvent(new Event('blur'))
    if (reason === 'lost-button') document.dispatchEvent(new MouseEvent('mousemove', { buttons: 0 }))
    if (reason === 'new-press') await wrapper.get('#search').trigger('mousedown', { button: 0 })
    native.resolve(reason === 'native')
    await flush()
    document.dispatchEvent(new MouseEvent('mousemove', { buttons: 1, screenX: 40 }))
    expect(calls.filter(call => call.method === 'start_window_drag')).toHaveLength(1)
    expect(calls.some(call => call.method === 'move_window')).toBe(false)
  })

  it('serializes fallback moves and drains only the last held position after release', async () => {
    const first = deferred<null>()
    const handlers = baseHandlers(() => makeRange(1, 2))
    handlers['start_window_drag'] = () => false
    handlers['move_window'] = () => first.promise
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    await wrapper.get('#titlebar').trigger('mousedown', { button: 0, screenX: -50, screenY: 30 })
    await flush()
    const moves = () => calls.filter(call => call.method === 'move_window').map(call => call.args)
    for (const screenX of [-40, -30, 15]) {
      document.dispatchEvent(new MouseEvent('mousemove', { buttons: 1, screenX, screenY: 25 }))
    }
    document.dispatchEvent(new MouseEvent('mouseup'))
    document.dispatchEvent(new MouseEvent('mousemove', { screenX: 999 }))
    expect(moves()).toEqual([[10, -5]])
    first.resolve(null)
    await flush()
    expect(moves()).toEqual([[10, -5], [55, 0]])
  })

  it('coalesces the latest window size while a fallback resize is in flight', async () => {
    const firstResize = deferred<boolean>()
    const handlers = baseHandlers(() => makeRange(1, 2))
    handlers['start_window_resize'] = () => false
    handlers['resize_main_window'] = () => firstResize.promise
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    const grip = wrapper.get('.window-resize-grip').element
    const width = window.innerWidth
    const height = window.innerHeight
    grip.dispatchEvent(pointerEvent('pointerdown', { screenX: 200, screenY: 200 }))
    await flush()
    grip.dispatchEvent(pointerEvent('pointermove', { screenX: 210, screenY: 225 }))
    grip.dispatchEvent(pointerEvent('pointermove', { screenX: 215, screenY: 235 }))
    grip.dispatchEvent(pointerEvent('pointermove', { screenX: 230, screenY: 240 }))
    grip.dispatchEvent(pointerEvent('pointerup', { screenX: 230, screenY: 240 }))
    expect(calls.filter(call => call.method === 'resize_main_window').map(call => call.args)).toEqual([[width + 10, height + 25]])
    firstResize.resolve(true)
    await flush()
    expect(calls.filter(call => call.method === 'resize_main_window').map(call => call.args)).toEqual([[width + 10, height + 25], [width + 30, height + 40]])
  })

  it('applies a completed resize gesture after native resize reports unavailable', async () => {
    const nativeResize = deferred<boolean>()
    const handlers = baseHandlers(() => makeRange(1, 2))
    handlers['start_window_resize'] = () => nativeResize.promise
    handlers['resize_main_window'] = () => true
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    const grip = wrapper.get('.window-resize-grip').element
    grip.dispatchEvent(pointerEvent('pointerdown', { screenX: 200, screenY: 200 }))
    grip.dispatchEvent(pointerEvent('pointerup', { screenX: 230, screenY: 240 }))
    grip.dispatchEvent(pointerEvent('lostpointercapture', {}))
    expect(calls.some(call => call.method === 'resize_main_window')).toBe(false)
    nativeResize.resolve(false)
    await flush()
    expect(calls.filter(call => call.method === 'resize_main_window').map(call => call.args)).toEqual([[window.innerWidth + 30, window.innerHeight + 40]])
  })

  it('shows immediate feedback and actual file progress for a large sidebar batch', async () => {
    let items = makeRange(1, 420)
    const handlers = baseHandlers(() => items)
    const pending = deferred<number>()
    const late = deferred<unknown>()
    handlers['get_collections'] = () => [
      { id: 20, name: '动物', count: 0, children: [{ id: 21, name: '猫猫', count: 0 }] },
      { id: 22, name: '来源', count: 420 },
    ]
    handlers['batch_move_to_collection'] = () => pending.promise
    handlers['collection_add_progress'] = vi.fn()
      .mockResolvedValueOnce({ collection_id: 21, stage: 'moving', done: 64, total: 320 })
      .mockResolvedValueOnce({ collection_id: 21, stage: 'manifest', done: 0, total: 0 })
      .mockReturnValue(late.promise)
    const { wrapper, state, calls, model } = await setupMainWindow(handlers, [0, 3], 300, true)
    wrappers.push(wrapper)
    model.setActiveCollection(22)
    await flush()
    await enableSortMode(wrapper)
    state.selectedIds = new Set(Array.from({ length: 420 }, (_, i) => i + 1))
    const geometry = installGeometry()
    const tree = wrapper.get('#tree').element
    Object.defineProperty(tree, 'getBoundingClientRect', { value: () => fakeRect(-180, 0, 180, 600) })
    const target = wrapper.get('[data-collection-id="21"]').element
    const previous = Object.getOwnPropertyDescriptor(document, 'elementFromPoint')
    Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => target })
    try {
      cardOf(5).dispatchEvent(pointerEvent('pointerdown', { clientX: 20, clientY: geometry.rowTop(1) + 25, buttons: 1 }))
      document.dispatchEvent(pointerEvent('pointermove', { clientX: -80, clientY: 120, buttons: 1 }))
      document.dispatchEvent(pointerEvent('pointerup', { clientX: -80, clientY: 120, buttons: 0 }))
      await vi.advanceTimersByTimeAsync(0)
    } finally {
      if (previous) Object.defineProperty(document, 'elementFromPoint', previous)
      else Reflect.deleteProperty(document, 'elementFromPoint')
    }
    expect(calls.find(call => call.method === 'batch_move_to_collection')?.args[0]).toHaveLength(420)
    expect(wrapper.get('.group-progress').text()).toContain('猫猫420 张')
    expect(wrapper.get('.group-progress').text()).toContain('正在准备')
    await vi.advanceTimersByTimeAsync(160)
    expect(wrapper.get('.group-progress').text()).toContain('64 / 320')
    expect((wrapper.get('progress').element as HTMLProgressElement).position).toBe(0.2)
    await vi.advanceTimersByTimeAsync(160)
    expect(wrapper.get('.group-progress').text()).toContain('正在更新图库索引')
    expect(wrapper.get('progress').element.hasAttribute('value')).toBe(false)
    await vi.advanceTimersByTimeAsync(160)
    // 保存期间切到目标父组，先读到旧结果；完成后应保留新视图并重新取数。
    items = makeRange(421, 1)
    model.setActiveCollection(20)
    await flush()
    state.selectedIds = new Set([421])
    items = makeRange(1, 421)
    pending.resolve(420)
    await flush()
    late.resolve({ collection_id: 21, stage: 'moving', done: 128, total: 320 })
    await flush(10)
    expect(wrapper.find('.group-progress').exists()).toBe(false)
    expect(calls.filter(call => call.method === 'collection_add_progress')).toHaveLength(3)
    expect(state.activeCollection).toBe(20)
    expect(state.total).toBe(421)
    expect([...state.selectedIds]).toEqual([421])
  })

  it.each(['batch', 'favorite', 'cancel', 'virtual', 'failed', 'keyboard', 'uncategorized', 'offscreen', 'move', 'copy', 'release', 'same', 'parent'])('drops onto a sidebar subgroup without sorting: %s', async mode => {
    let items = makeRange(1, mode === 'offscreen' ? 430 : 40)
    const handlers = baseHandlers(() => items)
    if (mode === 'offscreen') {
      const search = handlers['search_memes']!
      handlers['search_memes'] = args => args[3] === 200 ? null : search(args)
    }
    handlers['get_collections'] = () => [
      { id: -2, name: '收藏夹', count: 40 },
      { id: 20, name: '父组', count: 0, children: [{ id: 21, name: '子组', count: 0 }] },
      { id: 22, name: '来源', count: 40 },
    ]
    handlers['batch_add_to_collection'] = () => 1
    handlers['batch_move_to_collection'] = ([ids]) => {
      if (mode === 'failed') return null
      if (['move', 'release', 'uncategorized'].includes(mode)) {
        items = items.filter(item => !(ids as number[]).includes(item.id))
      }
      return (ids as number[]).length
    }
    const { wrapper, state, calls, model } = await setupMainWindow(handlers, [0, 3], 300, true)
    wrappers.push(wrapper)
    expect(wrapper.get('#breadcrumb .grid-status + button').text()).toBe('整理')
    expect(wrapper.find('#titlebar button[title="整理模式"]').exists()).toBe(false)
    const source = ['move', 'copy', 'release'].includes(mode) ? 22 : mode === 'same' ? 21 : mode === 'parent' ? 20 : 0
    if (mode === 'favorite' || mode === 'uncategorized' || source) {
      model.setActiveCollection(source || (mode === 'favorite' ? -2 : -4))
      await flush()
    }
    await enableSortMode(wrapper)
    const batch = mode === 'offscreen' ? [5, 205] : [5, 6]
    state.selectedIds = new Set(mode === 'favorite' ? [6] : batch)
    const geometry = installGeometry()
    const tree = wrapper.get('#tree').element
    Object.defineProperty(tree, 'getBoundingClientRect', { value: () => fakeRect(-180, 0, 180, 600) })
    const targetId = mode === 'parent' ? 20 : 21
    const target = wrapper.get(`[data-collection-id="${targetId}"]`)
    if (mode === 'keyboard') {
      await target.trigger('keydown', { key: 'Enter', ctrlKey: true })
      await flush()
      expect(calls.find(call => call.method === 'batch_add_to_collection')?.args).toEqual([[5, 6], 21])
      expect(state.activeCollection).toBeNull()
      return
    }
    const queryGen = state.queryGen
    let hit = target.get('.tree-label').element
    const previous = Object.getOwnPropertyDescriptor(document, 'elementFromPoint')
    Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => hit })
    try {
      const y = geometry.rowTop(1) + 25
      cardOf(5).dispatchEvent(pointerEvent('pointerdown', { clientX: 20, clientY: y, buttons: 1 }))
      document.dispatchEvent(pointerEvent('pointermove', { clientX: 270, clientY: y, buttons: 1 }))
      if (mode === 'offscreen') await flush(10)
      document.dispatchEvent(pointerEvent('pointermove', { clientX: -80, clientY: 120, buttons: 1 }))
      await nextTick()
      expect(target.classes().includes('drop-target')).toBe(mode !== 'same')
      if (mode === 'copy' || mode === 'release') {
        expect(document.querySelector('.drag-count')?.textContent).toBe('移动 2 张')
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Control', ctrlKey: true }))
        await nextTick()
        expect(document.querySelector('.drag-count')?.textContent).toBe('复制 2 张')
        if (mode === 'release') {
          document.dispatchEvent(new KeyboardEvent('keyup', { key: 'Control' }))
          await nextTick()
          expect(document.querySelector('.drag-count')?.textContent).toBe('移动 2 张')
        }
      }
      if (mode === 'virtual') hit = wrapper.get('#tree .tree-row').element
      document.dispatchEvent(pointerEvent(mode === 'cancel' ? 'pointercancel' : 'pointerup', { clientX: -80, clientY: 120, buttons: 0, ctrlKey: mode === 'copy' }))
      await flush(10)
      const submitted = calls.filter(call => ['batch_move_to_collection', 'batch_add_to_collection'].includes(call.method))
      expect(wrapper.find('.group-progress').exists()).toBe(false)
      expect(calls.some(call => call.method === 'collection_add_progress')).toBe(false)
      expect(submitted).toEqual(['virtual', 'cancel', 'same'].includes(mode) ? [] : mode === 'copy'
        ? [{ method: 'batch_add_to_collection', args: [batch, 21] }]
        : [{ method: 'batch_move_to_collection', args: [mode === 'favorite' ? [5] : batch, source, targetId] }])
      expect(calls.some(call => call.method.startsWith('reorder_'))).toBe(false)
      const removed = ['move', 'release', 'uncategorized'].includes(mode)
      expect(state.slots[4].id).toBe(removed ? 7 : 5)
      if (removed || mode === 'copy') expect(state.total).toBe(removed ? 38 : 40)
      const saved = ['batch', 'uncategorized', 'offscreen', 'move', 'copy', 'release', 'parent'].includes(mode)
      expect([...state.selectedIds]).toEqual(saved ? [] : mode === 'favorite' ? [6] : [5, 6])
      if (saved) expect(state.queryGen).toBeGreaterThan(queryGen)
      expect(wrapper.find('.drop-target').exists()).toBe(false)
    } finally {
      if (previous) Object.defineProperty(document, 'elementFromPoint', previous)
      else Reflect.deleteProperty(document, 'elementFromPoint')
    }
  })

  // 切到整理模式后才能发起拖拽
  async function enableSortMode(wrapper: VueWrapper) {
    const button = wrapper.find('button[title="整理模式"]')
    expect(button.exists()).toBe(true)
    await button.trigger('click')
    await nextTick()
  }

  function moveByKey(wrapper: VueWrapper, key: 'ArrowUp' | 'ArrowDown') {
    wrapper.get('#grid-wrap').element.dispatchEvent(new KeyboardEvent('keydown', {
      key, altKey: true, bubbles: true, cancelable: true,
    }))
  }

  function stubUsableSync() {
    const reference = { plugin_id: 'arbitrary.remote', service_id: 'objects', arguments: {} }
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      const data = url.endsWith('/connections/migrate') ? { ok: true, selected: reference }
        : url.endsWith('/connections') ? { connections: [{ ...reference, label: 'Opaque store', can_use: true, reason: '', policy: { sync_threads: 3, sync_auto_sync: true, sync_auto_fetch_index: false, sync_auto_remove_local: false, sync_delete_remote: false, sync_remove_local: false } }] }
          : { api_version: 3, plugins: [{ id: reference.plugin_id, schema_version: 3, can_use: true, descriptor: { actions: [], contributes: [], services: [{ id: reference.service_id, protocol: 'object-store', version: 1 }] } }] }
      return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) }
    }))
  }

  it('refreshes the last visible page after a delayed startup scan without jumping to the top', async () => {
    mockVirtua.automaticRange = true
    const items = makeRange(1, 2550)
    const pending = deferred<boolean>()
    const handlers = baseHandlers(() => items)
    handlers['get_init_data'] = () => ({ memes: items.slice(0, 200), collections: [], show_startup_animation: false })
    handlers['rescan_cache'] = () => pending.promise
    const { wrapper, calls, model } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    const wrap = wrapper.get<HTMLElement>('#grid-wrap').element
    const { cols, rowPitch } = installGeometry()
    const bottom = GEOM_TOP + Math.ceil(items.length / cols) * rowPitch - GEOM_WRAP_HEIGHT
    wrap.scrollTop = bottom
    wrap.dispatchEvent(new Event('scroll'))
    await stepAnimationFrame()
    await flush(12)
    expect(slotCard(2549)?.dataset['memeId']).toBe('2550')
    const before = calls.length
    items[2549] = makeRange(9999, 1)[0]!
    pending.resolve(true)
    await flush(12)
    await stepAnimationFrame()
    expect(wrap.scrollTop).toBe(bottom)
    expect(slotCard(2549)?.dataset['memeId']).toBe('9999')
    expect(offsetCalls(calls.slice(before), 0)).toBe(0)
    model.setActiveCollection(12)
    await flush()
    expect(wrap.scrollTop).toBe(0)
    expect(offsetCalls(calls.slice(before), 0)).toBe(1)
  })

  it('fills the latest viewport when scrolling during a refresh and clamps after the last page disappears', async () => {
    mockVirtua.automaticRange = true
    const items = makeRange(1, 950)
    const handlers = baseHandlers(() => items)
    const { wrapper, state } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    const wrap = wrapper.get<HTMLElement>('#grid-wrap').element
    const { cols, rowPitch } = installGeometry()
    const bottom = () => GEOM_TOP + Math.ceil(state.total / cols) * rowPitch - GEOM_WRAP_HEIGHT
    // 模拟浏览器在内容变短时自动限制滚动位置。
    Object.defineProperty(wrap, 'scrollTop', {
      configurable: true,
      get: () => Math.min(scrollState.value, bottom()),
      set: (value: number) => { scrollState.value = value },
    })
    const pending = deferred<Meme[]>()
    const original = handlers['search_memes']!
    handlers['search_memes'] = () => pending.promise
    window.refreshMemes()
    await flush()
    wrap.scrollTop = bottom()
    wrap.dispatchEvent(new Event('scroll'))
    await stepAnimationFrame()
    handlers['search_memes'] = original
    pending.resolve(items.slice(0, 200))
    await flush(12)
    await stepAnimationFrame()
    await flush(12)
    expect(wrap.scrollTop).toBe(bottom())
    expect(state.slots[949]?.id).toBe(950)
    items.splice(550)
    window.refreshMemes()
    await flush(12)
    await stepAnimationFrame()
    await flush(12)
    expect(state.total).toBe(550)
    expect(wrap.scrollTop).toBe(bottom())
    expect(state.slots[549]?.id).toBe(550)
  })

  it.each(['manual first', 'startup first'])('shares the delayed rescan with %s', async (first) => {
    stubUsableSync()
    const pending = deferred<boolean>()
    const handlers = baseHandlers(() => makeRange(1, 12))
    handlers['rescan_cache'] = () => pending.promise
    handlers['run_auto_sync'] = () => ({ fetched: false, synced: false, error: '' })
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 1], first === 'manual first' ? 0 : 300)
    wrappers.push(wrapper)
    const { NDropdown } = await import('naive-ui')
    const menu = wrapper.findComponent(NDropdown)
    expect(calls.filter(call => call.method === 'rescan_cache')).toHaveLength(first === 'manual first' ? 0 : 1)
    menu.vm.$emit('select', 'rescan')
    menu.vm.$emit('select', 'rescan')
    await vi.advanceTimersByTimeAsync(300)
    expect(calls.filter(call => call.method === 'rescan_cache')).toHaveLength(1)
    expect(calls.some(call => ['run_auto_sync', 'search_memes', 'get_tags', 'get_collections'].includes(call.method))).toBe(false)
    pending.resolve(true)
    await flush()
    expect(calls.filter(call => call.method === 'run_auto_sync')).toHaveLength(1)
    expect(calls.filter(call => call.method === 'search_memes')).toHaveLength(2)
    menu.vm.$emit('select', 'rescan')
    await flush()
    expect(calls.filter(call => call.method === 'rescan_cache')).toHaveLength(2)
  })

  it.each([false, 'throw'] as const)('skips startup sync after rescan returns %s and keeps local search available', async (failure) => {
    stubUsableSync()
    const handlers = baseHandlers(() => makeRange(1, 12))
    handlers['rescan_cache'] = () => {
      if (failure === 'throw') throw new Error('scan failed')
      return failure
    }
    const { wrapper, calls, state } = await setupMainWindow(handlers, [0, 1])
    wrappers.push(wrapper)
    const { NDropdown } = await import('naive-ui')
    expect((wrapper.findComponent(NDropdown).props('options') as { key?: string }[]).some(option => option.key === 'sync_panel')).toBe(true)
    expect(calls.some(call => call.method === 'run_auto_sync')).toBe(false)
    expect(calls.map(call => call.method)).toEqual(expect.arrayContaining(['rescan_cache', 'search_memes', 'get_tags', 'get_collections']))
    expect(state.total).toBe(12)
    expect(state.loading).toBe(false)
  })

  it.each([false, 'throw'] as const)('retries manual rescan after %s without refreshing before success', async (failure) => {
    const pending = deferred<boolean>()
    let scanCount = 0
    const handlers = baseHandlers(() => makeRange(1, 12))
    handlers['rescan_cache'] = () => {
      scanCount += 1
      if (scanCount === 1) return true
      if (scanCount === 2) {
        if (failure === 'throw') throw new Error('scan failed')
        return failure
      }
      return pending.promise
    }
    const { wrapper, model, calls } = await setupMainWindow(handlers, [0, 1])
    wrappers.push(wrapper)
    model.setActiveCollection(7)
    await flush()
    const { NDropdown } = await import('naive-ui')
    const menu = wrapper.findComponent(NDropdown)
    const scanOption = () => (menu.props('options') as { key?: string; disabled?: boolean }[]).find(option => option.key === 'rescan')
    const start = calls.length
    menu.vm.$emit('select', 'rescan')
    await flush()
    expect(calls.slice(start).map(call => call.method)).toEqual(['rescan_cache'])
    expect(document.body.textContent).toContain('重新扫描失败，请重试')
    expect(scanOption()?.disabled).toBe(false)

    menu.vm.$emit('select', 'rescan')
    menu.vm.$emit('select', 'rescan')
    await nextTick()
    expect(scanOption()?.disabled).toBe(true)
    expect(calls.slice(start).map(call => call.method)).toEqual(['rescan_cache', 'rescan_cache'])
    pending.resolve(true)
    await flush()
    const refreshes = calls.slice(start + 2).map(call => call.method)
    expect(refreshes).toEqual(['count_memes', 'search_memes', 'get_collections', 'get_tags'])
    expect(calls[start + 3]?.args[2]).toBe(7)
    expect(document.body.textContent).toContain('重新扫描完成')
    expect(scanOption()?.disabled).toBe(false)
  })

  it('ignores successful manual rescan after unmount', async () => {
    const pending = deferred<boolean>()
    const handlers = baseHandlers(() => makeRange(1, 12))
    let startup = true
    handlers['rescan_cache'] = () => {
      if (!startup) return pending.promise
      startup = false
      return true
    }
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 1])
    const { NDropdown } = await import('naive-ui')
    const start = calls.length
    wrapper.findComponent(NDropdown).vm.$emit('select', 'rescan')
    wrapper.unmount()
    pending.resolve(true)
    await flush()
    expect(calls.slice(start).map(call => call.method)).toEqual(['rescan_cache'])
    expect(document.body.textContent).not.toContain('重新扫描完成')
  })

  it.each(['query', 'rescan'])('shows a usable grid retry when the active %s count throws', async (entry) => {
    let failCount = false
    const handlers = baseHandlers(() => makeRange(1, 12))
    handlers['count_memes'] = () => {
      if (failCount) throw new Error('count failed')
      return 12
    }
    const { wrapper, model, state, calls } = await setupMainWindow(handlers, [0, 1])
    wrappers.push(wrapper)
    failCount = true
    if (entry === 'rescan') {
      const { NDropdown } = await import('naive-ui')
      wrapper.findComponent(NDropdown).vm.$emit('select', 'rescan')
    } else {
      model.setActiveCollection(7)
    }
    await flush()
    expect(state.loading).toBe(false)
    expect(state.loadError).toBe(true)
    const retry = wrapper.find<HTMLButtonElement>('#grid-retry')
    expect(retry.element.disabled).toBe(false)
    if (entry === 'rescan') expect(document.body.textContent).toContain('扫描已完成，图库刷新失败，请重试')

    failCount = false
    const gen = state.queryGen
    const start = calls.length
    await retry.trigger('click')
    await flush()
    expect(calls.slice(start).map(call => call.method)).toEqual(['count_memes', 'search_memes'])
    expect(state.queryGen).toBe(gen)
    expect(state.loadError).toBe(false)
    expect(state.loading).toBe(false)
    expect(state.total).toBe(12)
  })

  it('moves one selected meme across the unloaded frontier with keyboard shortcuts', async () => {
    const pending = deferred<boolean>()
    let first = true
    const handlers = baseHandlers(() => makeRange(1, 240), () => {
      if (!first) return true
      first = false
      return pending.promise
    })
    const { wrapper, state, calls } = await setupMainWindow(handlers, [49, 49])
    wrappers.push(wrapper)
    expect(state.hi).toBe(200)
    expect(cardOf(201)).toBeNull()
    await enableSortMode(wrapper)
    cardOf(200).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))
    await nextTick()
    expect(wrapper.get('#organize-bar').findAll('button').map(button => button.text())).toEqual(['全选', '取消选择', '批量删除'])
    const start = calls.length
    cardOf(200).focus()
    moveByKey(wrapper, 'ArrowDown')
    await flush()
    expect(calls.slice(start).map(call => [call.method, call.method === 'search_memes' ? call.args[3] : call.args])).toEqual([
      ['search_memes', 200], ['reorder_memes', [[201, 200]]],
    ])
    expect(state.slots[199].id).toBe(200)
    moveByKey(wrapper, 'ArrowUp')
    moveByKey(wrapper, 'ArrowDown')
    expect(calls.filter(call => call.method === 'reorder_memes')).toHaveLength(1)

    pending.resolve(true)
    await flush()
    expect(document.activeElement).toBe(wrapper.get('#grid-wrap').element)
    expect(state.slots[200].id).toBe(200)
    expect([...state.selectedIds]).toEqual([200])
    expect(wrapper.find('.sort-announcement').text()).toContain('后移到第 201 位')
    moveByKey(wrapper, 'ArrowDown')
    await flush()
    moveByKey(wrapper, 'ArrowUp')
    await flush()
    expect(calls.filter(call => call.method === 'reorder_memes').map(call => call.args)).toEqual([
      [[201, 200]], [[202, 200]], [[200, 202]],
    ])
    expect(state.slots[200].id).toBe(200)
    expect(wrapper.find('.sort-announcement').text()).toContain('前移到第 201 位')
  })

  it.each([false, true])('persists the adjacent pair in a group and ignores late result %s in another scope', async (saved) => {
    const pending = deferred<boolean>()
    const handlers = baseHandlers(() => makeRange(1, 12))
    handlers['reorder_collection_members'] = () => pending.promise
    const { wrapper, state, model, calls } = await setupMainWindow(handlers, [0, 2])
    wrappers.push(wrapper)
    model.setActiveCollection(7)
    await flush()
    await enableSortMode(wrapper)
    cardOf(1).click()
    await nextTick()
    moveByKey(wrapper, 'ArrowUp')
    expect(calls.some(call => call.method.startsWith('reorder_'))).toBe(false)
    cardOf(2).click()
    await nextTick()
    moveByKey(wrapper, 'ArrowDown')
    expect(calls.some(call => call.method.startsWith('reorder_'))).toBe(false)
    cardOf(2).click()
    await nextTick()
    moveByKey(wrapper, 'ArrowDown')
    await flush()
    expect(calls.filter(call => call.method.startsWith('reorder_'))).toEqual([
      { method: 'reorder_collection_members', args: [7, [2, 1]] },
    ])
    model.setActiveCollection(-2)
    await flush()
    expect(cardOf(1).hasAttribute('aria-keyshortcuts')).toBe(false)
    const afterSwitch = calls.length
    pending.resolve(saved)
    await flush()
    expect(calls.slice(afterSwitch)).toEqual([])
    expect(state.slots[0].id).toBe(1)
    expect(document.body.textContent).not.toContain('无法确认顺序已保存')
  })

  it.each([
    [7, 7, 'success'],
    [null, -4, 'throw'],
    [null, -2, 'success'],
  ] as const)('re-reads scope %s after returning to view %s before a late %s', async (from, back, outcome) => {
    const pending = deferred<boolean>()
    const oldItems = makeRange(1, 12)
    let items = oldItems
    const persist = async () => {
      await pending.promise
      const [first, second, ...rest] = oldItems
      items = [second!, first!, ...rest]
      if (outcome === 'throw') throw new Error('response lost after commit')
      return true
    }
    const handlers = baseHandlers(() => items, persist)
    handlers['reorder_collection_members'] = persist
    const { wrapper, state, model, calls } = await setupMainWindow(handlers, [0, 2])
    wrappers.push(wrapper)
    if (from !== null) {
      model.setActiveCollection(from)
      await flush()
    }
    await enableSortMode(wrapper)
    cardOf(1).click()
    await nextTick()
    moveByKey(wrapper, 'ArrowDown')
    await flush()
    model.setActiveCollection(8)
    await flush()
    model.setSearch('meme')
    model.setActiveCollection(back)
    await flush()
    expect(state.slots[0].id).toBe(1)
    const beforeSettle = calls.length
    pending.resolve(true)
    await flush()
    expect(calls.slice(beforeSettle).map(call => [call.method, call.args.slice(0, 3)])).toEqual([
      ['count_memes', ['meme', [], back]], ['search_memes', ['meme', [], back]],
    ])
    expect(calls.filter(call => call.method.startsWith('reorder_'))).toHaveLength(1)
    expect(state.slots[0].id).toBe(2)
  })

  it('keeps the old order and re-reads the current query when saving a move fails', async () => {
    const { wrapper, state, calls } = await setupMainWindow(baseHandlers(() => makeRange(1, 12), () => false), [0, 2])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    cardOf(2).click()
    await nextTick()
    const start = calls.length
    moveByKey(wrapper, 'ArrowUp')
    await flush()
    expect(calls.slice(start).map(call => call.method)).toEqual(['reorder_memes', 'count_memes', 'search_memes'])
    expect(state.slots.slice(0, 3).map((item: Meme) => item.id)).toEqual([1, 2, 3])
    expect(document.body.textContent).toContain('无法确认顺序已保存')
  })

  it.each([[false, true], [true, true], [true, false]])('gates remote menu and startup by plugin=%s and declared service=%s', async (usable, declared) => {
    const reference = { plugin_id: 'arbitrary.remote', service_id: 'objects', arguments: {} }
    let rescanned = false
    let migrated = false
    const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith('/connections/migrate')) {
        expect(rescanned).toBe(true)
        expect(options?.method).toBe('POST')
        migrated = true
        return { ok: true, json: async () => ({ ok: true, status: 'success', data: { ok: true, selected: reference }, failures: [] }) }
      }
      if (url.endsWith('/connections')) return { ok: true, json: async () => ({ ok: true, status: 'success', data: { ok: true, connections: [{ ...reference, label: 'Opaque store', can_use: usable, reason: '', policy: { sync_threads: 3, sync_auto_sync: false, sync_auto_fetch_index: true, sync_auto_remove_local: false, sync_delete_remote: false, sync_remove_local: false } }] }, failures: [] }) }
      return { ok: true, json: async () => ({ ok: true, status: 'success', data: { api_version: 3, plugins: [{ id: reference.plugin_id, schema_version: 3, can_use: usable, descriptor: { actions: [], contributes: [], services: declared ? [{ id: reference.service_id, protocol: 'object-store', version: 1 }] : [] } }] }, failures: [] }) }
    })
    vi.stubGlobal('fetch', fetcher)
    const handlers = baseHandlers(() => [])
    handlers['rescan_cache'] = () => { rescanned = true; return true }
    handlers['run_auto_sync'] = () => { expect(migrated).toBe(true); return { fetched: false, synced: false, error: '' } }
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    const { NDropdown } = await import('naive-ui')
    const menu = wrapper.findComponent(NDropdown)
    const keys = (menu.props('options') as { key?: string }[]).map(option => option.key)
    expect(keys.filter(key => key?.startsWith('sync_'))).toEqual(usable && declared ? ['sync_panel'] : [])
    expect(calls.some(call => call.method === 'run_auto_sync')).toBe(usable && declared)
    expect(calls.some(call => call.method === 'rescan_cache')).toBe(true)
  })

  it('binds manual upload to an available target even without a startup default', async () => {
    const target = { plugin_id: 'manual.remote', service_id: 'objects', label: 'Manual store', can_use: true, reason: '' }
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      const data = url.endsWith('/connections/migrate') ? { ok: true, selected: {} }
        : url.endsWith('/connections') ? { selected: {}, connections: [target] }
          : { api_version: 3, plugins: [{ id: target.plugin_id, schema_version: 3, can_use: true, descriptor: { actions: [], contributes: [], services: [{ id: target.service_id, protocol: 'object-store', version: 1 }] } }] }
      return { ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) }
    }))
    const handlers = baseHandlers(() => [])
    handlers['get_settings'] = () => ({ show_upload_progress: false })
    handlers['sync_preview'] = () => ({ direction: 'push', approval: 'bound', replace_count: 0 })
    handlers['sync_push'] = () => ({ outcome: 'completed', uploaded: 1 })
    const { wrapper, calls } = await setupMainWindow(handlers, [0, 0])
    wrappers.push(wrapper)
    const { NDropdown } = await import('naive-ui')
    const menu = wrapper.findComponent(NDropdown)
    expect(menu.props('options')).toContainEqual(expect.objectContaining({ key: 'sync_panel', label: '同步面板' }))
    expect(calls.some(call => call.method === 'run_auto_sync')).toBe(false)

    menu.vm.$emit('select', 'sync_panel')
    await flush()
    const actions = () => [...document.querySelectorAll<HTMLButtonElement>('.menu-panel-actions button')]
    expect(actions().map(button => button.textContent?.trim())).toEqual(['上传到远端', '从远端下载'])
    expect(calls.some(call => call.method.startsWith('sync_'))).toBe(false)
    actions()[0]!.click()
    await flush()
    const key = JSON.stringify([target.plugin_id, target.service_id])
    expect(calls.filter(call => call.method.startsWith('sync_'))).toEqual([
      { method: 'sync_preview', args: ['push', false, key] }, { method: 'sync_push', args: [false, 'bound', key] },
    ])
    expect(menu.props('options')?.filter(option => String(option.key).startsWith('sync_'))).toHaveLength(1)
    menu.vm.$emit('select', 'sync_panel')
    await flush()
    expect(actions().at(-1)?.textContent).toContain('查看上次同步结果')
  })

  it('moves a mounted card to an absolute slot and persists the full window', async () => {
    const animate = mockGridAnimations()
    const items = () => makeRange(1, 40)
    const reorderCalls: number[][] = []
    const handlers = baseHandlers(items, (args) => {
      reorderCalls.push((args[0] as number[]).slice())
      return true
    })
    const { wrapper, state } = await setupMainWindow(handlers, [1, 2])
    wrappers.push(wrapper)
    expect(state.lo).toBe(0)
    expect(state.hi).toBe(40)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    const dragged = cardOf(5)
    const sourceRow = dragged.closest('.virtual-meme-row')
    const nextRow = cardOf(9).closest('.virtual-meme-row')
    expect(dragged.dataset['slotIndex']).toBe('4')
    dragged.dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(1) + 30, buttons: 1 }))
    // 目标 = 行 2 列 3 = 全局槽位 11（非局部偏移）
    document.dispatchEvent(pointerEvent('pointermove', {
      clientX: geometry.colLeft(3) + 20,
      clientY: geometry.rowTop(2) + geometry.rowPitch / 2,
      buttons: 1,
    }))
    await flush()
    expect(state.slots[3]?.id).toBe(4)
    expect(state.slots[4]?.id).toBe(6)
    expect(state.slots[10]?.id).toBe(12)
    expect(state.slots[11]?.id).toBe(5)
    expect(state.slots[12]?.id).toBe(13)
    expect(Array.from(sourceRow?.children ?? [], card => (card as HTMLElement).dataset['memeId'])).toEqual(['6', '7', '8', '9'])
    expect(Array.from(nextRow?.children ?? [], card => (card as HTMLElement).dataset['memeId'])).toEqual(['10', '11', '12', '5'])
    const movingIds = animate.mock.results.map(({ value }) => value.element.dataset['memeId'])
    expect(movingIds).toContain('6')
    expect(movingIds.filter(id => id === '9')).toHaveLength(1)
    expect(movingIds).not.toContain('5')
    expect(animate.mock.calls[0]?.[1].easing).toBe('cubic-bezier(0.2, 0, 0, 1)')
    expect(animate.mock.calls[0]?.[0][1]).toEqual({ translate: '0px 0px' })
    // 源卡原位占位；预览 ghost 是独立固定层且不带 id/按钮/tabindex
    expect(document.querySelector<HTMLElement>('#meme-grid .meme-card.drag-placeholder')?.dataset['memeId']).toBe('5')
    expect(document.querySelectorAll('#meme-grid .meme-card.dragging').length).toBe(0)
    const ghost = document.querySelector<HTMLElement>('.drag-ghost')
    expect(ghost?.getAttribute('aria-hidden')).toBe('true')
    expect(ghost?.hasAttribute('data-meme-id')).toBe(false)
    expect(ghost?.querySelectorAll('button, [tabindex]').length).toBe(0)
    expect(ghost?.style.transform).toContain('scale(0.95)')
    expect(document.querySelector('.drag-count')).toBeNull()
    document.dispatchEvent(pointerEvent('pointerup', {
      clientX: geometry.colLeft(3) + 20,
      clientY: geometry.rowTop(2) + geometry.rowPitch / 2,
      buttons: 0,
    }))
    await flush(8)
    expect(reorderCalls.length).toBe(1)
    const submitted = reorderCalls[0] ?? []
    expect(submitted.length).toBe(40)
    expect(submitted[3]).toBe(4)
    expect(submitted[11]).toBe(5)
    expect(submitted[12]).toBe(13)
    expect(document.querySelector('.drag-ghost')).toBeNull()
    expect(document.querySelector('#meme-grid .meme-card.drag-placeholder')).toBeNull()
    expect(cardOf(9).closest('.virtual-meme-row')).toBe(sourceRow)
    expect(cardOf(5).closest('.virtual-meme-row')).toBe(nextRow)
  })

  it.each([false, true])('moves the selected cards as an ordered block (reduced motion: %s)', async reducedMotion => {
    vi.stubGlobal('matchMedia', () => ({ matches: reducedMotion }))
    const items = makeRange(1, 40)
    const { wrapper, state, calls } = await setupMainWindow(baseHandlers(() => items), [1, 3])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    state.selectedIds = new Set([14, 10, 7, 5])
    await nextTick()
    const geometry = installGeometry()
    const rowY = geometry.rowTop(1) + 30
    const targetY = geometry.rowTop(2) + 30
    cardOf(7).dispatchEvent(pointerEvent('pointerdown', { clientX: geometry.colLeft(2) + 20, clientY: rowY, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: geometry.colLeft(1) + 20, clientY: targetY, buttons: 1 }))
    await nextTick()
    await stepAnimationFrame()

    const previews = () => [...document.querySelectorAll<HTMLElement>('.drag-ghost')]
    expect(previews().map(card => card.querySelector('.meme-name')?.textContent)).toEqual([items[6]?.name, items[4]?.name, items[9]?.name])
    expect(previews()[0]?.querySelector('.select-badge')).toBeTruthy()
    expect(document.querySelector('.drag-count')?.textContent).toBe('4 张')
    expect(wrapper.findAll('[data-meme-id].drag-placeholder')).toHaveLength(4)
    const position = (card: HTMLElement | undefined) => Number(card?.style.transform.match(/translate\(([-.\d]+)px/)?.[1])
    const initial = previews().map(position)
    const x = geometry.colLeft(3) + 20
    document.dispatchEvent(pointerEvent('pointermove', { clientX: x, clientY: targetY, buttons: 1 }))
    await nextTick()
    await stepAnimationFrame()
    const [lead, near, far] = previews().map((card, i) => position(card) - (initial[i] ?? 0))
    if (reducedMotion) {
      expect(lead).toBeCloseTo(near!)
      expect(lead).toBeCloseTo(far!)
    } else {
      expect(lead).toBeGreaterThan(near!)
      expect(near).toBeGreaterThan(far!)
    }

    document.dispatchEvent(pointerEvent('pointerup', { clientX: x, clientY: targetY, buttons: 0 }))
    await flush(8)
    const ordered = calls.find(call => call.method === 'reorder_memes')?.args[0] as number[]
    expect(ordered.slice(8, 15)).toEqual([12, 13, 5, 7, 10, 14, 15])
    expect(state.selectedIds).toEqual(new Set([5, 7, 10, 14]))
    expect(previews()).toHaveLength(0)
    expect(document.querySelector('.drag-count')).toBeNull()
  })

  it.each(['drop', 'cancel', 'cancel after release'])('handles an offscreen selection on batch %s', async action => {
    const items = makeRange(1, 430)
    const page = deferred<Meme[]>()
    const handlers = baseHandlers(() => items)
    const originalSearch = handlers['search_memes']!
    handlers['search_memes'] = args => args[3] === 200 ? page.promise : originalSearch(args)
    const { wrapper, state, calls } = await setupMainWindow(handlers, [0, 3])
    wrappers.push(wrapper)
    expect(state.hi).toBe(200)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    const source = { clientX: 20, clientY: geometry.rowTop(1) + 30 }
    if (action === 'drop') {
      cardOf(5).dispatchEvent(pointerEvent('pointerdown', { ...source, buttons: 1 }))
      document.dispatchEvent(pointerEvent('pointermove', { clientX: 20, clientY: 20, buttons: 1 }))
      document.dispatchEvent(pointerEvent('pointerup', { clientX: 20, clientY: 20 }))
      await flush()
    }
    state.selectedIds = new Set([5, 205])
    await nextTick()
    const x = geometry.colLeft(2) + 20
    cardOf(5).dispatchEvent(pointerEvent('pointerdown', { ...source, buttons: 1 }))
    if (action === 'drop') {
      document.dispatchEvent(pointerEvent('pointermove', { clientX: x, clientY: 590, buttons: 1 }))
      await stepAnimationFrame()
      await stepAnimationFrame()
      expect(wrapper.get<HTMLElement>('#grid-wrap').element.scrollTop).toBeGreaterThan(0)
    }
    const y = geometry.rowTop(2) + 30
    document.dispatchEvent(pointerEvent('pointermove', { clientX: x, clientY: y, buttons: 1 }))
    await nextTick()
    expect(document.querySelector('.drag-count')?.textContent).toBe('2 张')
    expect(document.querySelectorAll('.drag-ghost')).toHaveLength(2)
    expect(document.querySelector('.drag-ghost-missing')).toBeTruthy()
    document.dispatchEvent(pointerEvent('pointercancel', { pointerId: 2 }))
    await nextTick()
    expect(document.querySelector('.drag-count')?.textContent).toBe('2 张')
    document.dispatchEvent(pointerEvent(action === 'cancel' ? 'pointercancel' : 'pointerup', { clientX: x, clientY: y, buttons: 0 }))
    if (action === 'cancel after release') {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    }
    expect(calls.some(call => call.method === 'reorder_memes')).toBe(false)
    cardOf(5).click()
    expect(state.selectedIds).toEqual(new Set([5, 205]))
    page.resolve(items.slice(200, 400))
    await flush(8)
    const ordered = calls.find(call => call.method === 'reorder_memes')?.args[0] as number[] | undefined
    if (action === 'drop') expect(ordered?.slice(9, 13)).toEqual([11, 5, 205, 12])
    else expect(ordered).toBeUndefined()
    expect(document.querySelector('.drag-ghost')).toBeNull()
    expect(document.querySelector('.drag-count')).toBeNull()
    cardOf(5).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    expect(state.selectedIds).toEqual(new Set([205]))
  })

  it('extends the cached edge to keep the anchor on the requested batch drop slot', async () => {
    const items = makeRange(1, 430)
    const page = deferred<Meme[]>()
    const handlers = baseHandlers(() => items)
    const originalSearch = handlers['search_memes']!
    handlers['search_memes'] = args => args[3] === 200 ? page.promise : originalSearch(args)
    const { wrapper, state, calls } = await setupMainWindow(handlers, [48, 49])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    state.selectedIds = new Set([193, 195])
    await nextTick()
    const geometry = installGeometry()
    wrapper.get<HTMLElement>('#grid-wrap').element.scrollTop = geometry.rowTop(47)
    const target = { clientX: geometry.colLeft(3) + 20, clientY: geometry.rowTop(49) + 30 }
    cardOf(193).dispatchEvent(pointerEvent('pointerdown', { clientX: 20, clientY: geometry.rowTop(48) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { ...target, buttons: 1 }))
    await nextTick()
    expect(state.slots[199]?.id).toBe(200)
    document.dispatchEvent(pointerEvent('pointerup', target))
    expect(calls.some(call => call.method === 'reorder_memes')).toBe(false)
    page.resolve(items.slice(200, 400))
    await flush(8)
    const ordered = calls.find(call => call.method === 'reorder_memes')?.args[0] as number[] | undefined
    expect(ordered?.slice(198, 202)).toEqual([201, 193, 195, 202])
  })

  it('cancels without persisting when the pointer up leaves the grid frame', async () => {
    const items = () => makeRange(1, 40)
    const reorderCalls: number[][] = []
    const handlers = baseHandlers(items, (args) => {
      reorderCalls.push((args[0] as number[]).slice())
      return true
    })
    const { wrapper, state } = await setupMainWindow(handlers, [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    const previewAndDrop = async (upX: number, upY: number) => {
      cardOf(1).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(0) + 30, buttons: 1 }))
      document.dispatchEvent(pointerEvent('pointermove', {
        clientX: geometry.colLeft(1) + 20,
        clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
        buttons: 1,
      }))
      await flush()
      expect(state.slots[1]?.id).toBe(1)
      document.dispatchEvent(pointerEvent('pointerup', { clientX: upX, clientY: upY, buttons: 0 }))
      await flush(8)
    }
    // 纵向越界（有效客户区上方）
    await previewAndDrop(56, -10)
    expect(reorderCalls.length).toBe(0)
    expect(state.slots[0]?.id).toBe(1)
    expect(state.slots[1]?.id).toBe(2)
    expect(document.querySelector('.drag-ghost')).toBeNull()
    // 横向越界（有效客户区右侧）
    await previewAndDrop(900, geometry.rowTop(0) + geometry.rowPitch / 2)
    expect(reorderCalls.length).toBe(0)
    expect(state.slots[0]?.id).toBe(1)
    expect(state.slots[1]?.id).toBe(2)
  })

  it('freezes the session while the order persist is in flight', async () => {
    const items = () => makeRange(1, 40)
    const persist = deferred<boolean>()
    const reorderCalls: number[][] = []
    const handlers = baseHandlers(items, (args) => {
      reorderCalls.push((args[0] as number[]).slice())
      return persist.promise
    })
    const { wrapper, state } = await setupMainWindow(handlers, [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    cardOf(1).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(0) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', {
      clientX: geometry.colLeft(1) + 20,
      clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
      buttons: 1,
    }))
    await flush()
    expect(state.slots[0]?.id).toBe(2)
    document.dispatchEvent(pointerEvent('pointerup', {
      clientX: geometry.colLeft(1) + 20,
      clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
      buttons: 0,
    }))
    await flush()
    expect(reorderCalls.length).toBe(1)
    const order = () => state.slots.slice(0, 4).map((record: Meme | undefined) => record?.id)
    const submitted = order()
    expect(submitted[0]).toBe(2)
    // saving：视觉与占位已收起，新的按压/移动不得改动已提交顺序
    expect(document.querySelector('.drag-ghost')).toBeNull()
    expect(document.querySelector('#meme-grid .meme-card.drag-placeholder')).toBeNull()
    cardOf(4).dispatchEvent(pointerEvent('pointerdown', { clientX: geometry.colLeft(3) + 20, clientY: geometry.rowTop(0) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', {
      clientX: geometry.colLeft(3) + 20,
      clientY: geometry.rowTop(3) + geometry.rowPitch / 2,
      buttons: 1,
    }))
    await flush(8)
    expect(order()).toEqual(submitted)
    persist.resolve(true)
    await flush(8)
    expect(order()).toEqual(submitted)
    expect(reorderCalls[0]?.length).toBe(40)
  })

  it('does not restore a stale snapshot over a newer generation', async () => {
    const orderA = makeRange(1, 40)
    const orderB = makeRange(101, 40)
    let current = orderA
    const persist = deferred<boolean>()
    const reorderCalls: number[][] = []
    const handlers = baseHandlers(() => current, (args) => {
      reorderCalls.push((args[0] as number[]).slice())
      return persist.promise
    })
    const { wrapper, state, calls } = await setupMainWindow(handlers, [0, 9])
    wrappers.push(wrapper)
    expect(state.slots[0]?.id).toBe(1)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    cardOf(1).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(0) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', {
      clientX: geometry.colLeft(1) + 20,
      clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
      buttons: 1,
    }))
    await flush()
    document.dispatchEvent(pointerEvent('pointerup', {
      clientX: geometry.colLeft(1) + 20,
      clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
      buttons: 0,
    }))
    await flush()
    expect(reorderCalls.length).toBe(1)
    expect((reorderCalls[0] ?? [])[0]).toBe(2)
    // 保存期间发生新查询：新代次数据落地
    current = orderB
    ;(globalThis as unknown as { refreshMemes: () => void }).refreshMemes()
    await flush(8)
    expect(state.slots[0]?.id).toBe(101)
    // 保存失败结算：不得用旧快照覆盖新代次，也不得为旧会话触发新查询的 search/选择清空
    state.selectedIds = new Set([101])
    const countsBeforeResult = calls.filter(call => call.method === 'count_memes').length
    persist.resolve(false)
    await flush(8)
    expect(state.slots[0]?.id).toBe(101)
    expect(state.slots[4]?.id).toBe(105)
    expect(state.selectedIds.size).toBe(1)
    expect(state.selectedIds.has(101)).toBe(true)
    expect(calls.filter(call => call.method === 'count_memes').length).toBe(countsBeforeResult)
  })

  it('restores the baseline and re-syncs when a same-context persist fails', async () => {
    const items = () => makeRange(1, 40)
    const persist = deferred<boolean>()
    const reorderCalls: number[][] = []
    const handlers = baseHandlers(items, (args) => {
      reorderCalls.push((args[0] as number[]).slice())
      return persist.promise
    })
    const { wrapper, state, calls } = await setupMainWindow(handlers, [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    cardOf(1).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(0) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', {
      clientX: geometry.colLeft(1) + 20,
      clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
      buttons: 1,
    }))
    await flush()
    document.dispatchEvent(pointerEvent('pointerup', {
      clientX: geometry.colLeft(1) + 20,
      clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
      buttons: 0,
    }))
    await flush()
    expect(reorderCalls.length).toBe(1)
    // 同代次失败：恢复基准顺序并按数据库重同步（count 重新读取）
    const countsBeforeResult = calls.filter(call => call.method === 'count_memes').length
    persist.resolve(false)
    await flush(8)
    expect(state.slots[0]?.id).toBe(1)
    expect(state.slots[1]?.id).toBe(2)
    expect(calls.filter(call => call.method === 'count_memes').length).toBeGreaterThan(countsBeforeResult)
  })

  it('keeps auto-scrolling while the pointer stays still in the bottom edge', async () => {
    const items = () => makeRange(1, 200)
    const handlers = baseHandlers(items, () => true)
    const { wrapper, state, calls } = await setupMainWindow(handlers, [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    cardOf(1).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(0) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 56, clientY: 590, buttons: 1 }))
    await flush()
    // 目标为已挂载真卡：行 3 列 0 = 槽位 12
    expect(state.slots[12]?.id).toBe(1)
    const before = wrap.scrollTop
    const callsBefore = calls.length
    // 不再发送任何 pointermove：静止指针由 rAF pump 持续滚动（视口内仍在已加载路径）
    for (let i = 0; i < 10; i++) await stepAnimationFrame(16)
    expect(wrap.scrollTop).toBeGreaterThan(before)
    expect(calls.length).toBe(callsBefore)
    // 松手结束：pump 停止，后续帧不再滚动
    document.dispatchEvent(pointerEvent('pointerup', { clientX: 56, clientY: 590, buttons: 0 }))
    await flush(8)
    const settled = wrap.scrollTop
    for (let i = 0; i < 5; i++) await stepAnimationFrame(16)
    expect(wrap.scrollTop).toBe(settled)
  })

  // 尾部短窗口夹具：total 1040、已加载 [1000,1040)（10 行）、视口对齐已加载首行，backward 页挂起
  interface TailHarness {
    wrapper: VueWrapper
    state: any
    model: any
    calls: Call[]
    reorderCalls: number[][]
    pages: ReturnType<typeof holdPage>
    wrap: HTMLElement
    geometry: Geometry
  }

  async function setupTailHarness(): Promise<TailHarness> {
    const total = 1040
    const pages = holdPage()
    const reorderCalls: number[][] = []
    const handlers: Record<string, BridgeHandler> = {
      ...baseHandlers(() => makeRange(1, 200), (args) => {
        reorderCalls.push((args[0] as number[]).slice())
        return true
      }),
      count_memes: () => total,
      search_memes: (args) => {
        const offset = args[3] as number
        const limit = args[4] as number
        if (offset === 0) return makeRange(1, 200)
        if (offset === 800) return pages.handler(args)
        return makeRange(offset + 1, Math.max(0, Math.min(limit, total - offset)))
      },
    }
    const { wrapper, state, model, calls } = await setupMainWindow(handlers, [245, 260])
    wrappers.push(wrapper)
    await model.ensureRange(1000, 1040, 'jump')
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    scrollState.value = geometry.startMargin + 250 * geometry.rowPitch
    return { wrapper, state, model, calls, reorderCalls, pages, wrap, geometry }
  }

  // 按下已加载卡（行 250 列 1 = 槽位 1001）并把指针移到上边缘：起手即位于 backward 前沿
  async function startTailDrag(harness: TailHarness) {
    const { geometry } = harness
    const card = slotCard(1001)
    expect(card?.dataset['memeId']).toBe('1002')
    card.dispatchEvent(pointerEvent('pointerdown', { clientX: geometry.colLeft(1) + 20, clientY: geometry.rowTop(250) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 56, clientY: 10, buttons: 1 }))
    await flush()
  }

  it('pauses at the loaded frontier, extends one page, then resumes scrolling', async () => {
    const harness = await setupTailHarness()
    const { state, calls, pages, wrap } = harness
    await startTailDrag(harness)
    expect(state.lo).toBe(1000)
    expect(state.hi).toBe(1040)
    expect(state.slots[1000]?.id).toBe(1002)
    const anchor = wrap.scrollTop
    // 指针静止在上边缘：前沿暂停不越入未加载行，单飞扩页只请求一次
    for (let i = 0; i < 12; i++) await stepAnimationFrame(16)
    expect(wrap.scrollTop).toBe(anchor)
    expect(offsetCalls(calls, 800)).toBe(1)
    // 邻页提交：窗口向前扩展，预览保留，滚动恢复；未到下一前沿前不再请求更前一页
    pages.resolve(800, makeRange(801, 200))
    await flush(8)
    expect(state.lo).toBe(800)
    expect(state.hi).toBe(1040)
    expect(state.slots[800]?.id).toBe(801)
    expect(state.slots[1000]?.id).toBe(1002)
    expect(offsetCalls(calls, 600)).toBe(0)
    for (let i = 0; i < 10; i++) await stepAnimationFrame(16)
    expect(wrap.scrollTop).toBeLessThan(anchor)
    expect(offsetCalls(calls, 800)).toBe(1)
  })

  it('submits the full extended window when dropping across the loaded edge', async () => {
    const harness = await setupTailHarness()
    const { state, reorderCalls, pages, geometry } = harness
    await startTailDrag(harness)
    for (let i = 0; i < 6; i++) await stepAnimationFrame(16)
    pages.resolve(800, makeRange(801, 200))
    await flush(8)
    expect(state.lo).toBe(800)
    expect(state.hi).toBe(1040)
    // 落点 = 行 251 列 2 = 槽位 1006（扩展窗口内的当前挂载真卡）
    document.dispatchEvent(pointerEvent('pointermove', {
      clientX: geometry.colLeft(2) + 20,
      clientY: geometry.rowTop(251) + 30,
      buttons: 1,
    }))
    await flush()
    expect(state.slots[1006]?.id).toBe(1002)
    document.dispatchEvent(pointerEvent('pointerup', {
      clientX: geometry.colLeft(2) + 20,
      clientY: geometry.rowTop(251) + 30,
      buttons: 0,
    }))
    await flush(8)
    expect(reorderCalls.length).toBe(1)
    const submitted = reorderCalls[0] ?? []
    expect(submitted.length).toBe(240)
    expect(submitted[0]).toBe(801)
    expect(submitted[206]).toBe(1002)
    expect(submitted[239]).toBe(1040)
    expect(state.lo).toBe(800)
    expect(state.hi).toBe(1040)
  })

  it('cancels back to the extended baseline and keeps the newly loaded page', async () => {
    const harness = await setupTailHarness()
    const { state, reorderCalls, pages } = harness
    await startTailDrag(harness)
    for (let i = 0; i < 6; i++) await stepAnimationFrame(16)
    expect(state.lo).toBe(1000)
    pages.resolve(800, makeRange(801, 200))
    await flush(8)
    expect(state.lo).toBe(800)
    expect(state.slots[1000]?.id).toBe(1002)
    // 取消：恢复扩展后的基准顺序（新页保留），不提交
    document.dispatchEvent(pointerEvent('pointercancel', { buttons: 0 }))
    await flush(8)
    expect(state.lo).toBe(800)
    expect(state.hi).toBe(1040)
    expect(state.slots[800]?.id).toBe(801)
    expect(state.slots[1000]?.id).toBe(1001)
    expect(state.slots[1001]?.id).toBe(1002)
    expect(reorderCalls.length).toBe(0)
    expect(document.querySelector('.drag-ghost')).toBeNull()
    expect(document.querySelector('#meme-grid .meme-card.drag-placeholder')).toBeNull()
  })

  // ── 自研可见区框选：空白起手 + 起手快照 XOR + 取消回滚 ──

  // 框选区：行 0 两张卡（x 2..238 / y 96..244，起止点都落在卡间隙与行间隙内）
  const MARQUEE_BOX: [number, number, number, number] = [2, 96, 238, 244]

  function sorted(ids: Set<number>): number[] {
    return [...ids].sort((a, b) => a - b)
  }

  async function marqueeCommit(start: [number, number], end: [number, number]) {
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    wrap.dispatchEvent(pointerEvent('pointerdown', { clientX: start[0], clientY: start[1], buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: end[0], clientY: end[1], buttons: 1 }))
    await stepAnimationFrame(16)
    document.dispatchEvent(pointerEvent('pointerup', { clientX: end[0], clientY: end[1], buttons: 0 }))
    await flush()
  }

  it('selects mounted cards from a blank marquee and keeps off-screen ids', async () => {
    const items = () => makeRange(1, 40)
    const { wrapper, state } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    installGeometry()
    // 框外离屏 id 保留：起手快照与命中集合做对称差
    state.selectedIds = new Set([999])
    await marqueeCommit([MARQUEE_BOX[0], MARQUEE_BOX[1]], [MARQUEE_BOX[2], MARQUEE_BOX[3]])
    expect(sorted(state.selectedIds)).toEqual([1, 2, 999])
    expect(wrapper.find('#organize-bar .count').text()).toContain('已选 3 项')
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    // 已激活框选吞掉随后一次 click（抬起落在卡上也不误触勾选）
    cardOf(3).dispatchEvent(new MouseEvent('click', { bubbles: true }))
    expect(sorted(state.selectedIds)).toEqual([1, 2, 999])
    // 同一区域再框一次：反选命中的 1/2，离屏 999 保留
    await marqueeCommit([2, 96], [238, 244])
    expect(sorted(state.selectedIds)).toEqual([999])
  })

  it('normalizes four marquee directions to the same selection', async () => {
    const items = () => makeRange(1, 40)
    const { wrapper, state } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    installGeometry()
    const corners: Array<[number, number, number, number]> = [
      [2, 96, 238, 244],
      [238, 244, 2, 96],
      [238, 96, 2, 244],
      [2, 244, 238, 96],
    ]
    for (const [sx, sy, ex, ey] of corners) {
      state.selectedIds = new Set<number>()
      await marqueeCommit([sx, sy], [ex, ey])
      expect(sorted(state.selectedIds)).toEqual([1, 2])
    }
  })

  it('does not clear on a blank click and never starts a marquee from a card', async () => {
    const items = () => makeRange(1, 40)
    const { wrapper, state } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    installGeometry()
    state.selectedIds = new Set([1])
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    // 空白点击（未过 8px 门槛）：不清空选择、不出现 overlay
    wrap.dispatchEvent(pointerEvent('pointerdown', { clientX: 2, clientY: 96, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 5, clientY: 99, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointerup', { clientX: 5, clientY: 99, buttons: 0 }))
    await flush()
    expect(sorted(state.selectedIds)).toEqual([1])
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    expect(document.querySelector('.drag-ghost')).toBeNull()
    // 卡片起手走拖拽仲裁：不出现框选 overlay，也不改动选择
    cardOf(1).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: 130, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 300, clientY: 300, buttons: 1 }))
    await flush()
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    expect(document.querySelector('.drag-ghost')).not.toBeNull()
    expect(sorted(state.selectedIds)).toEqual([1])
    document.dispatchEvent(pointerEvent('pointerup', { clientX: 300, clientY: 300, buttons: 0 }))
    await flush(8)
  })

  it('never selects skeleton slots inside the marquee', async () => {
    const total = 240
    const handlers: Record<string, BridgeHandler> = {
      ...baseHandlers(() => makeRange(1, 200)),
      count_memes: () => total,
      search_memes: (args) => {
        const offset = args[3] as number
        const limit = args[4] as number
        if (offset === 0) return makeRange(1, 200)
        return makeRange(offset + 1, Math.max(0, Math.min(limit, total - offset)))
      },
    }
    const { wrapper, state } = await setupMainWindow(handlers, [49, 51])
    wrappers.push(wrapper)
    expect(state.hi).toBe(200)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    // 视口对齐第 49 行：其下两行为未加载骨架，框选不得命中
    scrollState.value = geometry.startMargin + 49 * geometry.rowPitch - 20
    const startY = geometry.rowTop(49) - 4
    const endY = geometry.rowTop(51) + geometry.cardHeight - 4
    await marqueeCommit([4, startY], [470, endY])
    expect(sorted(state.selectedIds)).toEqual([197, 198, 199, 200])
  })

  it('cancels the marquee on Escape, pointercancel and scroll with the start snapshot', async () => {
    const items = () => makeRange(1, 40)
    const { wrapper, state } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    const startGesture = async () => {
      state.selectedIds = new Set([3])
      wrap.dispatchEvent(pointerEvent('pointerdown', { clientX: 2, clientY: 96, buttons: 1 }))
      document.dispatchEvent(pointerEvent('pointermove', { clientX: 238, clientY: 244, buttons: 1 }))
      await stepAnimationFrame(16)
      expect(document.querySelector('.marquee-overlay')).not.toBeNull()
      expect(state.selectedIds.has(1)).toBe(true)
    }
    // ESC：取消手势并回滚起手快照，第一次不退出整理
    await startGesture()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flush()
    expect(sorted(state.selectedIds)).toEqual([3])
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    expect(wrapper.find('#organize-bar').exists()).toBe(true)
    // pointercancel：同样回滚
    await startGesture()
    document.dispatchEvent(pointerEvent('pointercancel', { buttons: 0 }))
    await flush()
    expect(sorted(state.selectedIds)).toEqual([3])
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    // blur：同样回滚
    await startGesture()
    window.dispatchEvent(new Event('blur'))
    await flush()
    expect(sorted(state.selectedIds)).toEqual([3])
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    // 滚动：立即取消并回滚
    await startGesture()
    scrollState.value += 40
    wrap.dispatchEvent(new Event('scroll'))
    await flush()
    expect(sorted(state.selectedIds)).toEqual([3])
    expect(document.querySelector('.marquee-overlay')).toBeNull()
  })

  it('clears on sort-off and never restores an old set across queries', async () => {
    const items = () => makeRange(1, 40)
    const { wrapper, state } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    // 查询变化：取消手势且不回填旧 Set（search 自行清空选择）
    state.selectedIds = new Set([3])
    wrap.dispatchEvent(pointerEvent('pointerdown', { clientX: 2, clientY: 96, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 238, clientY: 244, buttons: 1 }))
    await stepAnimationFrame(16)
    expect(state.selectedIds.has(1)).toBe(true)
    ;(globalThis as unknown as { refreshMemes: () => void }).refreshMemes()
    await flush(8)
    expect(state.selectedIds.size).toBe(0)
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    // 关闭整理：以 clearSelection 为最终结果，不保留框选会话
    state.selectedIds = new Set([2])
    wrap.dispatchEvent(pointerEvent('pointerdown', { clientX: 2, clientY: 96, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 238, clientY: 244, buttons: 1 }))
    await stepAnimationFrame(16)
    expect(document.querySelector('.marquee-overlay')).not.toBeNull()
    await wrapper.find('button[title="整理模式"]').trigger('click')
    await flush()
    expect(state.selectedIds.size).toBe(0)
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    expect(wrapper.find('#organize-bar').exists()).toBe(false)
  })

  it('keeps Enter/Space as the keyboard toggle in sort mode', async () => {
    const items = () => makeRange(1, 40)
    const { wrapper, state } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    installGeometry()
    const card = cardOf(1)
    card.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await flush()
    expect(sorted(state.selectedIds)).toEqual([1])
    card.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true }))
    await flush()
    expect(state.selectedIds.size).toBe(0)
  })

  it('ignores the capture release of a normal pointerup while saving', async () => {
    const items = () => makeRange(1, 40)
    const persist = deferred<boolean>()
    const reorderCalls: number[][] = []
    const handlers = baseHandlers(items, (args) => {
      reorderCalls.push((args[0] as number[]).slice())
      return persist.promise
    })
    const { wrapper, state, calls } = await setupMainWindow(handlers, [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    cardOf(1).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(0) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', {
      clientX: geometry.colLeft(1) + 20,
      clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
      buttons: 1,
    }))
    await flush()
    document.dispatchEvent(pointerEvent('pointerup', {
      clientX: geometry.colLeft(1) + 20,
      clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
      buttons: 0,
    }))
    await flush()
    expect(reorderCalls.length).toBe(1)
    // 真实时序：pointerup 后浏览器自动释放捕获触发 lostpointercapture（RPC 仍挂起）
    state.selectedIds = new Set([5])
    const countsBeforeResult = calls.filter(call => call.method === 'count_memes').length
    const scrollBeforeResult = (document.getElementById('grid-wrap') as HTMLElement).scrollTop
    ;(document.getElementById('grid-wrap') as HTMLElement).dispatchEvent(pointerEvent('lostpointercapture', { pointerId: 1 }))
    await flush()
    // RPC 成功结算：不得 search、不清选择、不回顶，也不得重复提交
    persist.resolve(true)
    await flush(8)
    expect(reorderCalls.length).toBe(1)
    expect(state.selectedIds.size).toBe(1)
    expect(state.selectedIds.has(5)).toBe(true)
    expect(calls.filter(call => call.method === 'count_memes').length).toBe(countsBeforeResult)
    expect((document.getElementById('grid-wrap') as HTMLElement).scrollTop).toBe(scrollBeforeResult)
    expect(state.slots[0]?.id).toBe(2)
  })

  // ── 捕获丢失、跨新页 drop、前沿挂起与卸载清队列 ──

  it('cancels an active drag when its pointer capture is lost', async () => {
    const items = () => makeRange(1, 40)
    const reorderCalls: number[][] = []
    const handlers = baseHandlers(items, (args) => {
      reorderCalls.push((args[0] as number[]).slice())
      return true
    })
    const { wrapper, state } = await setupMainWindow(handlers, [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    const dryRun = async () => {
      cardOf(1).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(0) + 30, buttons: 1 }))
      document.dispatchEvent(pointerEvent('pointermove', {
        clientX: geometry.colLeft(1) + 20,
        clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
        buttons: 1,
      }))
      await flush()
      expect(state.slots[0]?.id).toBe(2)
    }
    // 丢捕获：取消并回滚基准，清理预览/占位/帧，且不提交
    await dryRun()
    wrap.dispatchEvent(pointerEvent('lostpointercapture', { pointerId: 1 }))
    await flush()
    expect(state.slots[0]?.id).toBe(1)
    expect(state.slots[1]?.id).toBe(2)
    expect(document.querySelector('.drag-ghost')).toBeNull()
    expect(document.querySelector('#meme-grid .meme-card.drag-placeholder')).toBeNull()
    expect(reorderCalls.length).toBe(0)
    const scrollAfterCancel = wrap.scrollTop
    for (let i = 0; i < 4; i++) await stepAnimationFrame(16)
    expect(state.slots[0]?.id).toBe(1)
    expect(wrap.scrollTop).toBe(scrollAfterCancel)
    // 正常完成一次 drop 后再收到迟到的 lostpointercapture：不得误取消/回滚
    await dryRun()
    document.dispatchEvent(pointerEvent('pointerup', {
      clientX: geometry.colLeft(1) + 20,
      clientY: geometry.rowTop(0) + geometry.rowPitch / 2,
      buttons: 0,
    }))
    await flush(8)
    expect(reorderCalls.length).toBe(1)
    const submitted = state.slots.slice(0, 2).map((record: Meme | undefined) => record?.id)
    expect(submitted).toEqual([2, 1])
    wrap.dispatchEvent(pointerEvent('lostpointercapture', { pointerId: 1 }))
    await flush(8)
    expect(state.slots.slice(0, 2).map((record: Meme | undefined) => record?.id)).toEqual([2, 1])
    expect(reorderCalls.length).toBe(1)
  })

  it('drops onto a slot from a page loaded during the same drag', async () => {
    const total = 400
    const reorderCalls: number[][] = []
    const handlers: Record<string, BridgeHandler> = {
      ...baseHandlers(() => makeRange(1, 200)),
      count_memes: () => total,
      search_memes: (args) => {
        const offset = args[3] as number
        const limit = args[4] as number
        return makeRange(offset + 1, Math.max(0, Math.min(limit, total - offset)))
      },
      reorder_memes: (args) => {
        reorderCalls.push((args[0] as number[]).slice())
        return true
      },
    }
    const { wrapper, state, calls } = await setupMainWindow(handlers, [48, 52])
    wrappers.push(wrapper)
    expect(state.hi).toBe(200)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    // 视口停在向前前沿前 10px：行 49 的已加载卡可用，下方两行仍是骨架
    const frontierTop = geometry.startMargin + 50 * geometry.rowPitch - GEOM_WRAP_HEIGHT
    scrollState.value = frontierTop - 10
    cardOf(197).dispatchEvent(pointerEvent('pointerdown', {
      clientX: 56,
      clientY: geometry.rowTop(49) + 30,
      buttons: 1,
    }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 56, clientY: 590, buttons: 1 }))
    await flush()
    for (let i = 0; i < 30; i++) await stepAnimationFrame(16)
    await flush(4)
    // 邻页自动加载：窗口扩到 400，前沿随之推进
    expect(offsetCalls(calls, 200)).toBe(1)
    expect(state.hi).toBe(400)
    expect(wrap.scrollTop).toBeGreaterThan(frontierTop)
    // 落到新页已加载真卡（行 51 列 0 = 槽位 204，≥ 旧窗口 hi）
    document.dispatchEvent(pointerEvent('pointermove', {
      clientX: 56,
      clientY: geometry.rowTop(51) + 30,
      buttons: 1,
    }))
    await flush()
    expect(state.slots[204]?.id).toBe(197)
    document.dispatchEvent(pointerEvent('pointerup', {
      clientX: 56,
      clientY: geometry.rowTop(51) + 30,
      buttons: 0,
    }))
    await flush(8)
    expect(reorderCalls.length).toBe(1)
    const submitted = reorderCalls[0] ?? []
    expect(submitted.length).toBe(400)
    expect(submitted[204]).toBe(197)
    expect(state.hi).toBe(400)
  })

  it('stops at the frontier and never drops onto skeleton slots while the next page is pending', async () => {
    const total = 400
    const pages = holdPage()
    const reorderCalls: number[][] = []
    const handlers: Record<string, BridgeHandler> = {
      ...baseHandlers(() => makeRange(1, 200)),
      count_memes: () => total,
      search_memes: (args) => {
        const offset = args[3] as number
        if (offset === 200) return pages.handler(args)
        const limit = args[4] as number
        return makeRange(offset + 1, Math.max(0, Math.min(limit, total - offset)))
      },
      reorder_memes: (args) => {
        reorderCalls.push((args[0] as number[]).slice())
        return true
      },
    }
    const { wrapper, state, calls } = await setupMainWindow(handlers, [48, 52])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    const frontierTop = geometry.startMargin + 50 * geometry.rowPitch - GEOM_WRAP_HEIGHT
    scrollState.value = frontierTop - 10
    cardOf(197).dispatchEvent(pointerEvent('pointerdown', {
      clientX: 56,
      clientY: geometry.rowTop(49) + 30,
      buttons: 1,
    }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 56, clientY: 590, buttons: 1 }))
    await flush()
    for (let i = 0; i < 12; i++) await stepAnimationFrame(16)
    await flush(4)
    // 邻页挂起：前沿暂停（不越过骨架）且只请求一次，不自动填充
    expect(wrap.scrollTop).toBe(frontierTop)
    expect(state.hi).toBe(200)
    expect(offsetCalls(calls, 200)).toBe(1)
    for (let i = 0; i < 6; i++) await stepAnimationFrame(16)
    await flush(4)
    expect(wrap.scrollTop).toBe(frontierTop)
    expect(offsetCalls(calls, 200)).toBe(1)
    // 骨架槽位（行 50 = 槽位 200）不是合法目标：松手不提交、不改顺序
    document.dispatchEvent(pointerEvent('pointerup', { clientX: 56, clientY: 600, buttons: 0 }))
    await flush(8)
    expect(reorderCalls.length).toBe(0)
    expect(state.slots[0]?.id).toBe(1)
    expect(state.slots[196]?.id).toBe(197)
    expect(document.querySelector('.drag-ghost')).toBeNull()
    expect(document.querySelector('#meme-grid .meme-card.drag-placeholder')).toBeNull()
  })

  it('drops pending gesture frames and requests on unmount', async () => {
    const items = () => makeRange(1, 200)
    const handlers = baseHandlers(items, () => true)
    const { wrapper, state, calls } = await setupMainWindow(handlers, [0, 9])
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    await flush()
    const baselineFrames = rafQueue.callbacks.size
    cardOf(1).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(0) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 56, clientY: 590, buttons: 1 }))
    await flush()
    expect(state.slots[12]?.id).toBe(1)
    wrapper.unmount()
    // 卸载：手势帧被取消（不超过进入前的队列），不再新增请求或滚动
    expect(rafQueue.callbacks.size).toBeLessThanOrEqual(baselineFrames)
    const scrollAfterUnmount = wrap.scrollTop
    const callsAfterUnmount = calls.length
    for (let i = 0; i < 4; i++) await stepAnimationFrame(16)
    expect(wrap.scrollTop).toBe(scrollAfterUnmount)
    expect(calls.length).toBe(callsAfterUnmount)
    expect(rafQueue.callbacks.size).toBe(0)
  })

  // ── S4 体验收尾：footer 重试 / 回到顶部 ──

  // 分页失败/挂起夹具：offset 200/400 由 mode 控制（fail → null；hold → 手动 resolve；ok → 正常返回）
  function failingPageHandlers(
    total: number,
    pages: ReturnType<typeof holdPage>,
    mode: () => 'fail' | 'hold' | 'ok',
  ): Record<string, BridgeHandler> {
    return {
      ...baseHandlers(() => makeRange(1, 200)),
      count_memes: () => total,
      search_memes: (args) => {
        const offset = args[3] as number
        const limit = args[4] as number
        if (offset === 0) return makeRange(1, 200)
        if (offset === 200 || offset === 400) {
          const now = mode()
          if (now === 'fail') return null
          if (now === 'hold') return pages.handler(args)
          return makeRange(offset + 1, 200)
        }
        return makeRange(offset + 1, Math.max(0, Math.min(limit, total - offset)))
      },
    }
  }

  it('footerRetriesFailedRange', async () => {
    const total = 530
    const pages = holdPage()
    let mode: 'fail' | 'hold' | 'ok' = 'fail'
    const { wrapper, state, model, calls } = await setupMainWindow(failingPageHandlers(total, pages, () => mode), [0, 9])
    wrappers.push(wrapper)
    installGeometry()
    expect(state.hi).toBe(200)
    await expect(model.ensureRange(200, 400)).resolves.toBe(false)
    expect(state.loadError).toBe(true)
    expect(offsetCalls(calls, 200)).toBe(1)
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    scrollState.value = 120
    const queryGen = state.queryGen
    const countCalls = calls.filter(call => call.method === 'count_memes').length
    // 非空选择在重试期间保持（重放不做 search、不漂白选择）
    state.selectedIds = new Set([1, 2])
    // 失败入口可见且带可访问名称与精确文案
    const retry = wrapper.find('.grid-retry')
    expect(retry.exists()).toBe(true)
    expect(retry.text()).toContain('加载失败，点击重试')
    expect(retry.attributes('aria-label')).toBe('重新加载表情包')
    expect(retry.attributes('disabled')).toBeUndefined()
    // 点击：仅重放该 offset；挂起期间单飞并显示加载中
    mode = 'hold'
    await retry.trigger('click')
    await flush()
    expect(offsetCalls(calls, 200)).toBe(2)
    expect(wrapper.find('.grid-foot').text()).toContain('加载中')
    expect(wrapper.find('.grid-retry').exists()).toBe(false)
    expect(state.selectedIds.size).toBe(2)
    // 在途不重复请求；旧退避计时器已被提前清除
    await vi.advanceTimersByTimeAsync(3000)
    await flush()
    expect(offsetCalls(calls, 200)).toBe(2)
    // 成功：恢复总数、不新增 count、不换代、不重排滚动、不动选择
    pages.resolve(200, makeRange(201, 200))
    await flush(8)
    expect(state.hi).toBe(400)
    expect(state.loadError).toBe(false)
    expect(state.queryGen).toBe(queryGen)
    expect(calls.filter(call => call.method === 'count_memes').length).toBe(countCalls)
    expect(wrapper.find('.grid-foot').text()).toContain('共 530 项')
    expect(wrapper.find('.grid-retry').exists()).toBe(false)
    expect(wrap.scrollTop).toBe(120)
    expect(state.selectedIds.size).toBe(2)
    expect(state.selectedIds.has(1)).toBe(true)
    expect(state.selectedIds.has(2)).toBe(true)
  })

  it('footerKeepsFailureAfterRetryFails', async () => {
    const total = 530
    const pages = holdPage()
    let mode: 'fail' | 'hold' | 'ok' = 'fail'
    const { wrapper, state, model, calls } = await setupMainWindow(failingPageHandlers(total, pages, () => mode), [0, 9])
    wrappers.push(wrapper)
    await expect(model.ensureRange(200, 400)).resolves.toBe(false)
    expect(state.loadError).toBe(true)
    expect(offsetCalls(calls, 200)).toBe(1)
    // 提前点击：先清掉 1s 退避计时器，再重放一次
    mode = 'hold'
    await wrapper.find('.grid-retry').trigger('click')
    await flush()
    expect(offsetCalls(calls, 200)).toBe(2)
    await vi.advanceTimersByTimeAsync(999)
    await flush()
    expect(offsetCalls(calls, 200)).toBe(2)
    // 再次失败：错误入口保留、已有缓存保留
    mode = 'fail'
    pages.resolve(200, null)
    await flush(8)
    expect(state.loadError).toBe(true)
    expect(state.hi).toBe(200)
    expect(state.slots[0]?.id).toBe(1)
    expect(wrapper.find('.grid-retry').exists()).toBe(true)
    // 自动退避仍按原预算收敛（1s/2s/3s 各一次后停止，不无限 pump）
    await vi.advanceTimersByTimeAsync(1000)
    await flush()
    expect(offsetCalls(calls, 200)).toBe(3)
    await vi.advanceTimersByTimeAsync(2000)
    await flush()
    expect(offsetCalls(calls, 200)).toBe(4)
    await vi.advanceTimersByTimeAsync(3000)
    await flush()
    expect(offsetCalls(calls, 200)).toBe(5)
    await vi.advanceTimersByTimeAsync(10000)
    await flush()
    expect(offsetCalls(calls, 200)).toBe(5)
    expect(wrapper.find('.grid-retry').exists()).toBe(true)
  })

  it('gridActionsAreBlockedDuringGesturesAndSaving', async () => {
    const total = 530
    const pages = holdPage()
    let mode: 'fail' | 'hold' | 'ok' = 'fail'
    const persist = deferred<boolean>()
    const reorderCalls: number[][] = []
    const handlers: Record<string, BridgeHandler> = {
      ...failingPageHandlers(total, pages, () => mode),
      reorder_memes: (args) => {
        reorderCalls.push((args[0] as number[]).slice())
        return persist.promise
      },
    }
    const { wrapper, state, model, calls } = await setupMainWindow(handlers, [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    const geometry = installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    await expect(model.ensureRange(200, 400)).resolves.toBe(false)
    expect(state.loadError).toBe(true)
    // 滚动超过两屏 → 回顶按钮可见（后续手势阶段不推进计时器，避免触发原退避）
    scrollState.value = 1300
    wrap.dispatchEvent(new Event('scroll'))
    await nextTick()
    expect(wrapper.find('#back-to-top').exists()).toBe(true)
    const pageCalls = () => calls.filter(call => call.method === 'search_memes').length
    // 手势期间：重试/回顶都显示禁用态，且 handler 守卫让点击无任何副作用
    const clickBothBlocked = async (expectedScroll: number) => {
      const pageCallsBefore = pageCalls()
      const retry = wrapper.find('.grid-retry')
      expect(retry.exists()).toBe(true)
      expect((retry.element as HTMLButtonElement).disabled).toBe(true)
      await retry.trigger('click')
      const top = wrapper.find('#back-to-top')
      expect(top.exists()).toBe(true)
      expect((top.element as HTMLButtonElement).disabled).toBe(true)
      await top.trigger('click')
      await nextTick()
      expect(pageCalls()).toBe(pageCallsBefore)
      expect(offsetCalls(calls, 200)).toBe(1)
      expect(wrap.scrollTop).toBe(expectedScroll)
    }
    const slotsAt = (from: number) => state.slots.slice(from, from + 4).map((record: Meme | undefined) => record?.id)
    // A. 框选 armed→selecting：不取消会话、不改选择
    const selectedBefore = sorted(state.selectedIds)
    wrap.dispatchEvent(pointerEvent('pointerdown', { clientX: 360, clientY: 155, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 430, clientY: 250, buttons: 1 }))
    await nextTick()
    expect(document.querySelector('.marquee-overlay')).not.toBeNull()
    await clickBothBlocked(1300)
    expect(document.querySelector('.marquee-overlay')).not.toBeNull()
    expect(sorted(state.selectedIds)).toEqual(selectedBefore)
    document.dispatchEvent(pointerEvent('pointerup', { clientX: 430, clientY: 250, buttons: 0 }))
    await nextTick()
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    // B. 排序 armed（未过门槛）：不取消会话、不改数组
    cardOf(33).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(8) + 30, buttons: 1 }))
    await nextTick()
    const armedSlots = slotsAt(32)
    await clickBothBlocked(1300)
    expect(slotsAt(32)).toEqual(armedSlots)
    document.dispatchEvent(pointerEvent('pointercancel', { buttons: 0 }))
    await nextTick()
    // C. 排序 active（已过门槛、预览已生成）：不取消手势、不改预览
    cardOf(33).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(8) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: geometry.colLeft(3) + 20, clientY: geometry.rowTop(8) + 30, buttons: 1 }))
    await nextTick()
    expect(document.querySelector('.drag-ghost')).not.toBeNull()
    const previewSlots = slotsAt(32)
    await clickBothBlocked(1300)
    expect(document.querySelector('.drag-ghost')).not.toBeNull()
    expect(slotsAt(32)).toEqual(previewSlots)
    document.dispatchEvent(pointerEvent('pointercancel', { buttons: 0 }))
    await nextTick()
    expect(document.querySelector('.drag-ghost')).toBeNull()
    // C 结束：手势取消后的视口补发请求命中缓存区，按数据层语义撤销了旧失败与错误入口；
    // D 阶段验证的是"存在未解决失败时重试入口可见且禁用"，这里重新制造一次分页失败
    await nextTick()
    await expect(model.ensureRange(400, 600)).resolves.toBe(false)
    expect(state.loadError).toBe(true)
    // D. saving（RPC 挂起）：不取消保存、不重复提交
    cardOf(33).dispatchEvent(pointerEvent('pointerdown', { clientX: 56, clientY: geometry.rowTop(8) + 30, buttons: 1 }))
    document.dispatchEvent(pointerEvent('pointermove', { clientX: geometry.colLeft(3) + 20, clientY: geometry.rowTop(8) + 30, buttons: 1 }))
    await nextTick()
    document.dispatchEvent(pointerEvent('pointerup', { clientX: geometry.colLeft(3) + 20, clientY: geometry.rowTop(8) + 30, buttons: 0 }))
    await nextTick()
    expect(reorderCalls.length).toBe(1)
    expect((reorderCalls[0] ?? [])[35]).toBe(33)
    await clickBothBlocked(1300)
    persist.resolve(true)
    await flush(8)
    expect(reorderCalls.length).toBe(1)
    expect(state.slots[35]?.id).toBe(33)
  })

  it('backToTopUsesTwoViewportThreshold', async () => {
    const items = () => makeRange(1, 200)
    const { wrapper, state } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    const scrollTo = async (value: number) => {
      scrollState.value = value
      wrap.dispatchEvent(new Event('scroll'))
      await nextTick()
    }
    await scrollTo(1199)
    expect(wrapper.find('#back-to-top').exists()).toBe(false)
    await scrollTo(1200)
    expect(wrapper.find('#back-to-top').exists()).toBe(false)
    await scrollTo(1201)
    expect(wrapper.find('#back-to-top').exists()).toBe(true)
    await scrollTo(1200)
    expect(wrapper.find('#back-to-top').exists()).toBe(false)
    // 视口高度变化后按新阈值重算（resize 触发）
    await scrollTo(700)
    expect(wrapper.find('#back-to-top').exists()).toBe(false)
    Object.defineProperty(wrap, 'clientHeight', { configurable: true, get: () => 300 })
    wrapper.findComponent({ name: 'Virtualizer' }).vm.$emit('resize')
    await nextTick()
    expect(wrapper.find('#back-to-top').exists()).toBe(true)
    // 0 视口不显示
    Object.defineProperty(wrap, 'clientHeight', { configurable: true, get: () => 0 })
    wrapper.findComponent({ name: 'Virtualizer' }).vm.$emit('resize')
    await nextTick()
    expect(wrapper.find('#back-to-top').exists()).toBe(false)
    // 空库不显示
    state.total = 0
    await nextTick()
    expect(wrapper.find('#back-to-top').exists()).toBe(false)
    // 虚拟化不可用不显示（ResizeObserver 缺失 → 不挂库）
    vi.stubGlobal('ResizeObserver', undefined)
    const noVirtual = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(noVirtual.wrapper)
    scrollState.value = 5000
    document.getElementById('grid-wrap')?.dispatchEvent(new Event('scroll'))
    await nextTick()
    expect(noVirtual.wrapper.find('#back-to-top').exists()).toBe(false)
    expect(noVirtual.wrapper.find('.grid-foot').text()).toContain('当前环境不支持虚拟滚动')
  })

  it('backToTopIncludesFolderHeader', async () => {
    const items = () => makeRange(1, 200)
    const { wrapper, state, calls } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    // 当前分组为正 ID：网格顶部渲染 folder 头块，startMargin 含头块
    state.collections = [{ id: 1, name: '大分组', count: 2, children: [{ id: 2, name: '小分组', count: 1 }] }]
    state.activeCollection = 1
    await nextTick()
    await flush()
    expect(document.querySelector('.folder-grid')).not.toBeNull()
    await enableSortMode(wrapper)
    scrollState.value = 1300
    wrap.dispatchEvent(new Event('scroll'))
    await flush()
    const button = wrapper.find('#back-to-top')
    expect(button.exists()).toBe(true)
    expect(button.element.tagName).toBe('BUTTON')
    expect(button.attributes('title')).toBe('回到顶部')
    expect(button.attributes('aria-label')).toBe('回到顶部')
    expect(button.classes()).toContain('with-organize-bar')
    expect((button.element as HTMLButtonElement).disabled).toBe(false)
    state.selectedIds = new Set([1, 2])
    const pageCalls = calls.filter(call => call.method === 'search_memes').length
    await button.trigger('click')
    await flush()
    for (let i = 0; i < 3; i++) await stepAnimationFrame(16)
    // scrollTo(0) 而不是 scrollToIndex(0)：命中容器最顶部（含 folder 头块）
    expect(mockVirtua.scrollToCalls).toEqual([0])
    expect(mockVirtua.scrollToIndexCalls).toEqual([])
    expect(wrap.scrollTop).toBe(0)
    expect(state.selectedIds.size).toBe(2)
    expect(state.hi).toBe(200)
    expect(calls.filter(call => call.method === 'search_memes').length).toBe(pageCalls)
  })

  it('backToTopFallsBackWithoutHandle', async () => {
    const items = () => makeRange(1, 200)
    mockVirtua.hasHandle = false
    const { wrapper, state, calls } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    scrollState.value = 1300
    wrap.dispatchEvent(new Event('scroll'))
    await flush()
    expect(wrapper.find('#back-to-top').exists()).toBe(true)
    const pageCalls = calls.filter(call => call.method === 'search_memes').length
    // 滚动方法缺失/调用异常：只归零仍连接的 wrap，不发 search
    await wrapper.find('#back-to-top').trigger('click')
    await flush()
    expect(mockVirtua.scrollToCalls).toEqual([])
    expect(mockVirtua.scrollToIndexCalls).toEqual([])
    expect(wrap.scrollTop).toBe(0)
    expect(wrapper.find('#back-to-top').exists()).toBe(false)
    expect(calls.filter(call => call.method === 'search_memes').length).toBe(pageCalls)
    // 宿主刷新保留滚动位置，无虚拟列表句柄时仍可手动回顶。
    scrollState.value = 1300
    wrap.dispatchEvent(new Event('scroll'))
    await flush()
    expect(wrapper.find('#back-to-top').exists()).toBe(true)
    ;(globalThis as unknown as { refreshMemes: () => void }).refreshMemes()
    await flush(8)
    expect(wrap.scrollTop).toBe(1300)
    await wrapper.get('#back-to-top').trigger('click')
    await flush()
    expect(wrap.scrollTop).toBe(0)
    expect(wrapper.find('#back-to-top').exists()).toBe(false)
    expect(state.loadError).toBe(false)
  })

  it('gridActionsIgnoreLateSettlementAfterUnmountOrQuery', async () => {
    const total = 530
    let mode: 'fail' | 'hold' | 'ok' = 'fail'
    // 逐请求持有的队列：旧请求与新请求各自独立 resolve，模拟迟到结算
    const held: Array<Deferred<Meme[] | null>> = []
    const handlers: Record<string, BridgeHandler> = {
      ...baseHandlers(() => makeRange(1, 200)),
      count_memes: () => total,
      search_memes: (args) => {
        const offset = args[3] as number
        const limit = args[4] as number
        if (offset === 0) return makeRange(1, 200)
        if (offset === 200 || offset === 400) {
          if (mode === 'fail') return null
          if (mode === 'hold') {
            const wait = deferred<Meme[] | null>()
            held.push(wait)
            return wait.promise
          }
          return makeRange(offset + 1, 200)
        }
        return makeRange(offset + 1, Math.max(0, Math.min(limit, total - offset)))
      },
    }
    const { wrapper, state, model, calls } = await setupMainWindow(handlers, [0, 9])
    wrappers.push(wrapper)
    await expect(model.ensureRange(200, 400)).resolves.toBe(false)
    mode = 'hold'
    await wrapper.find('.grid-retry').trigger('click')
    await flush()
    expect(offsetCalls(calls, 200)).toBe(2)
    expect(held.length).toBe(1)
    // 新查询换代：本地 pending 复位，旧重放结算不得复活错误/按钮/需求
    ;(globalThis as unknown as { refreshMemes: () => void }).refreshMemes()
    await flush(8)
    expect(state.loadError).toBe(false)
    expect(wrapper.find('.grid-retry').exists()).toBe(false)
    // 新查询下再次失败并开始新一轮重试（挂起）：旧结算不得改动新重试的 pending/错误态
    mode = 'fail'
    await expect(model.ensureRange(200, 400)).resolves.toBe(false)
    expect(state.loadError).toBe(true)
    expect(offsetCalls(calls, 200)).toBe(3)
    mode = 'hold'
    await wrapper.find('.grid-retry').trigger('click')
    await flush()
    expect(offsetCalls(calls, 200)).toBe(4)
    expect(held.length).toBe(2)
    expect(wrapper.find('.grid-foot').text()).toContain('加载中')
    const settledCalls = calls.length
    held[0]?.resolve(null)
    await flush(8)
    await vi.advanceTimersByTimeAsync(10000)
    await flush()
    expect(calls.length).toBe(settledCalls)
    expect(state.loadError).toBe(true)
    expect(state.hi).toBe(200)
    expect(wrapper.find('.grid-foot').text()).toContain('加载中')
    // 新重试 resolve 后正常提交（旧结算未打断它）
    held[1]?.resolve(makeRange(201, 200))
    await flush(8)
    expect(state.hi).toBe(400)
    expect(state.loadError).toBe(false)
    expect(state.selectedIds.size).toBe(0)
    // 卸载时挂起的重试：结算不得新增请求
    mode = 'fail'
    await expect(model.ensureRange(400, 600)).resolves.toBe(false)
    expect(state.loadError).toBe(true)
    mode = 'hold'
    await wrapper.find('.grid-retry').trigger('click')
    await flush()
    expect(held.length).toBe(3)
    const beforeUnmount = calls.length
    wrapper.unmount()
    held[2]?.resolve(null)
    await flush(8)
    await vi.advanceTimersByTimeAsync(10000)
    await flush()
    expect(calls.length).toBe(beforeUnmount)
  })

  it('backToTopSupportsKeyboardFocus', async () => {
    const items = () => makeRange(1, 200)
    const { wrapper } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    const showButtonAt = async (top: number) => {
      scrollState.value = top
      wrap.dispatchEvent(new Event('scroll'))
      await nextTick()
    }
    await showButtonAt(1300)
    const button = wrapper.find('#back-to-top')
    expect(button.exists()).toBe(true)
    const el = button.element as HTMLButtonElement
    expect(el.tagName).toBe('BUTTON')
    expect(el.getAttribute('aria-label')).toBe('回到顶部')
    expect(el.disabled).toBe(false)
    expect(el.tabIndex).toBeGreaterThanOrEqual(0)
    // 原生 button 不重复绑键：keydown 本身不触发操作（浏览器 Enter 默认行为留人工）
    el.focus()
    expect(document.activeElement).toBe(el)
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await nextTick()
    expect(mockVirtua.scrollToCalls).toEqual([])
    // 点击后按钮消失：焦点从按钮交还网格
    await button.trigger('click')
    await nextTick()
    expect(wrapper.find('#back-to-top').exists()).toBe(false)
    expect((document.activeElement as HTMLElement | null)?.id).toBe('grid-wrap')
    // 其他控件焦点不被抢
    await showButtonAt(1300)
    const input = document.getElementById('search') as HTMLInputElement
    input.focus()
    expect(document.activeElement).toBe(input)
    await wrapper.find('#back-to-top').trigger('click')
    await nextTick()
    expect(wrapper.find('#back-to-top').exists()).toBe(false)
    expect(document.activeElement).toBe(input)
  })

  it('keepsTheMarqueeArmedWithoutBoxOrSelectionUntilThreshold', async () => {
    const items = () => makeRange(1, 40)
    const { wrapper, state } = await setupMainWindow(baseHandlers(items), [0, 9])
    wrappers.push(wrapper)
    await enableSortMode(wrapper)
    installGeometry()
    const wrap = document.getElementById('grid-wrap') as HTMLElement
    state.selectedIds = new Set([7])
    // 起手仅 armed：不画框、不改选择
    wrap.dispatchEvent(pointerEvent('pointerdown', { clientX: 2, clientY: 96, buttons: 1 }))
    await nextTick()
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    expect(sorted(state.selectedIds)).toEqual([7])
    // 8px 门槛内移动仍为 armed
    document.dispatchEvent(pointerEvent('pointermove', { clientX: 6, clientY: 100, buttons: 1 }))
    await nextTick()
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    expect(sorted(state.selectedIds)).toEqual([7])
    // 抬起：结束会话但未激活，不吞掉随后 click
    document.dispatchEvent(pointerEvent('pointerup', { clientX: 6, clientY: 100, buttons: 0 }))
    await flush()
    expect(document.querySelector('.marquee-overlay')).toBeNull()
    expect(sorted(state.selectedIds)).toEqual([7])
    cardOf(1).dispatchEvent(new MouseEvent('click', { bubbles: true }))
    expect(sorted(state.selectedIds)).toEqual([1, 7])
  })

  it('footerRetryDoesNotStealFocusMovedDuringRequest', async () => {
    const total = 530
    const pages = holdPage()
    let mode: 'fail' | 'hold' | 'ok' = 'fail'
    const { wrapper, state, model } = await setupMainWindow(failingPageHandlers(total, pages, () => mode), [0, 9])
    wrappers.push(wrapper)
    await expect(model.ensureRange(200, 400)).resolves.toBe(false)
    expect(state.loadError).toBe(true)
    const retry = wrapper.find('.grid-retry')
    const retryEl = retry.element as HTMLButtonElement
    retryEl.focus()
    expect(document.activeElement).toBe(retryEl)
    // 挂起期间用户把焦点移到搜索框：结算不得抢回网格
    mode = 'hold'
    await retry.trigger('click')
    await flush()
    const input = document.getElementById('search') as HTMLInputElement
    input.focus()
    expect(document.activeElement).toBe(input)
    pages.resolve(200, makeRange(201, 200))
    await flush(8)
    expect(state.loadError).toBe(false)
    expect(wrapper.find('.grid-retry').exists()).toBe(false)
    expect(document.activeElement).toBe(input)
    // 焦点未被移走时：成功结算仍把焦点从已消失的按钮交还网格
    mode = 'fail'
    await expect(model.ensureRange(400, 600)).resolves.toBe(false)
    expect(state.loadError).toBe(true)
    const retry2 = wrapper.find('.grid-retry')
    const retry2El = retry2.element as HTMLButtonElement
    retry2El.focus()
    expect(document.activeElement).toBe(retry2El)
    mode = 'hold'
    await retry2.trigger('click')
    await flush()
    pages.resolve(400, makeRange(401, 200))
    await flush(8)
    expect(wrapper.find('.grid-retry').exists()).toBe(false)
    expect((document.activeElement as HTMLElement | null)?.id).toBe('grid-wrap')
  })

  it('initFailureKeepsRetryEntryAndRecoversViaLoadInitData', async () => {
    const gate = deferred<unknown>()
    let mode: 'fail' | 'hold' = 'fail'
    const initPayload = () => ({
      memes: makeRange(1, 200),
      tags: ['标签A'],
      collections: [{ id: 1, name: '分组A', count: 3 }],
      show_startup_animation: false,
      startup_bg_color: '#101010',
    })
    const handlers: Record<string, BridgeHandler> = {
      ...baseHandlers(() => makeRange(1, 200)),
      get_init_data: () => (mode === 'fail' ? null : gate.promise),
    }
    const { wrapper, state, calls } = await setupMainWindow(handlers, [0, 9])
    wrappers.push(wrapper)
    // 三次初始化尝试全部失败
    await flush()
    await vi.advanceTimersByTimeAsync(500)
    await flush()
    await vi.advanceTimersByTimeAsync(1000)
    await flush()
    await vi.advanceTimersByTimeAsync(1500)
    await flush()
    expect(calls.filter(call => call.method === 'get_init_data').length).toBe(3)
    expect(state.loadError).toBe(true)
    // 后台流程完成但跳过 search：保留 init 重试入口（否则描述被清、入口消失）
    await flush(8)
    expect(calls.filter(call => call.method === 'search_memes').length).toBe(0)
    expect(calls.filter(call => call.method === 'count_memes').length).toBe(0)
    const retry = wrapper.find('.grid-retry')
    expect(retry.exists()).toBe(true)
    // 点击重试：走 loadInitData（而不是 seed 重放）；空库挂起期间也显示加载中
    mode = 'hold'
    await retry.trigger('click')
    await nextTick()
    expect(state.loadError).toBe(false)
    expect(wrapper.find('.grid-foot').text()).toContain('加载中')
    gate.resolve(initPayload())
    await flush(8)
    expect(calls.filter(call => call.method === 'get_init_data').length).toBe(4)
    expect(state.allTags).toEqual(['标签A'])
    expect(state.collections.length).toBe(1)
    expect(state.total).toBe(200)
    expect(state.hi).toBe(200)
    expect(state.loadError).toBe(false)
    expect(wrapper.find('.grid-foot').text()).toContain('共 200 项')
    expect(wrapper.find('.grid-retry').exists()).toBe(false)
  })
})
