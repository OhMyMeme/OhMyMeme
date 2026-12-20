<script setup lang="ts">
import { ref, reactive, onMounted, onUnmounted, computed, h, watch, nextTick, provide, type CSSProperties } from 'vue'
import { pluginSyncKey } from '../../shared/plugin-sync'
import { Virtualizer } from 'virtua/vue'
import type { VirtualizerHandle } from 'virtua/vue'
import { useMemes } from '../features/memes/useMemes'
import GalleryControls from '../features/memes/GalleryControls.vue'
import { defaultGalleryOptions, gallerySort, hasGalleryQuery, type GalleryOptions } from '../features/memes/galleryOptions'
import { useDragSort, type DragDirection, type DragDropResult, type PointerSample, type ScrollFrame } from '../features/sorting/useDragSort'
import { applyMarqueeSelection, buildDropOrder, gridSlotIndex, normalizeMarqueeRect, rectIntersects, type GridGeometry, type RectLike } from '../features/sorting/gridInteraction'
import { useContextMenu, type MenuItem, type MenuTrigger } from '../features/dialogs/useContextMenu'
import ContextMenu from '../features/dialogs/ContextMenu.vue'
import CollectionTreeNode from '../features/collections/CollectionTreeNode.vue'
import ConfirmDialog from '../features/dialogs/ConfirmDialog.vue'
import ImportMenu from '../components/ImportMenu.vue'
import { useImportMenu } from '../features/imports/useImportMenu'
import InputDialog from '../features/dialogs/InputDialog.vue'
import SyncOverlay from '../components/SyncOverlay.vue'
import { useSyncOverlay } from '../features/sync/useSyncOverlay'
import ImageInfoDialog from '../features/memes/ImageInfoDialog.vue'
import SearchProviderDialog from '../features/memes/SearchProviderDialog.vue'
import { searchArguments } from '../features/memes/searchProvider'
import UpdateDialog from '../features/updates/UpdateDialog.vue'
import StartupOverlay from '../components/StartupOverlay.vue'
import ExtensionToolbar from '../components/ExtensionToolbar.vue'
import WindowResizeGrip from '../components/WindowResizeGrip.vue'
import WorkspacePanels from '../../settings-vue/app/WorkspacePanels.vue'
import ExtensionSlot from '../../settings-vue/features/plugins/ExtensionSlot.vue'
import type { Meme } from '../shared/types'
import { api } from '../shared/bridge'
import { acceptsContextMenuArguments, buildContextMenuArguments, extensionPath, extensionRequest, extensionRows, matchesWhen, useConnectionState, useExtensionState } from '../../shared/extension-state'
import { menuInvocations, menuTasks, rememberBackgroundStart, rememberMenuTask } from '../../shared/extension-menu-tasks'
import type { InvokeBody } from '../shared/generated/bridge'
import { NButton, NInput, NTag, NSpin, NDropdown, NModal, NSpace, useMessage, type DropdownDividerOption, type DropdownGroupOption, type DropdownOption, type DropdownRenderOption } from 'naive-ui'
import { ListChecks, ArrowUp, ChevronRight, Minus, X, Heart, Folder, ImagePlus, Check, Ellipsis, Cloud, CloudUpload, CloudDownload, RefreshCw, Puzzle, Settings } from '@lucide/vue'

// naive-ui 根入口未导出 DropdownMixedOption（2.45.3），按联合等价声明本地别名
type DropdownMixedOption = DropdownOption | DropdownGroupOption | DropdownDividerOption | DropdownRenderOption

// 后端 evaluate_js 刷新入口（与 main.ts 声明一致；main.ts 不在类型检查范围）
declare global {
  interface Window {
    refreshMemes: () => void
    refreshTags: () => void
    refreshCollections: () => void
    openSettingsPanel?: () => void
  }
}

const { state, search, ensureRange, slot, loadedSlice, setLoadedSlice, pinLoadedRange, invalidateRangeRequests, dispose, setSearch, toggleTag, setActiveCollection, refreshTags, refreshCollections, copyMeme, reorderMemes, canReorder, startNativeDrag, selectAll, clearSelection, loadInitData, retryRange, MEME_PAGE } = useMemes()
const ctx = useContextMenu()
const message = useMessage()
const connectionState = useConnectionState()
const extensions = useExtensionState()
const extensionMenu = ref<InstanceType<typeof ExtensionSlot> | null>(null)
const extensionTools = computed(() => extensionRows(extensions, 'menus'))
const contextMenuExtensions = computed(() => extensionRows(extensions, 'context_menu'))
const searchProviders = computed(() => extensionRows(extensions, 'search_provider'))
const searchProviderDialog = ref<InstanceType<typeof SearchProviderDialog> | null>(null)
const textSearchAvailable = computed(() => !!searchArguments(state.searchQuery, 0))
const menuPanel = ref<string | null>(null)
const extensionToolOpen = computed(() => menuPanel.value !== null || extensionMenu.value?.opened === true || searchProviderDialog.value?.opened === true)
const titleMenuOpen = ref(false)
const canAutoSync = computed(() => connectionState.targets.value.some(row => row.policy?.sync_auto_fetch_index || row.policy?.sync_auto_sync))
const canSyncManually = computed(() => connectionState.targets.value.length > 0)
const activePanel = ref<'settings' | 'plugins' | null>(null)
const dragCountBadge = ref<HTMLElement | null>(null)
const dragCountWidth = ref(0)
const copyToGroup = ref(false)

// ── 虚拟网格：固定卡片尺寸 + 行级 Virtualizer（folder-grid 不虚拟化，作为头块计入 startMargin） ──
// 卡片等宽等高：列数由容器宽按最小卡宽 112px / 间隙 10px 推导，卡高先用几何推导再由真实卡尺寸校准
const MEME_GAP = 10
const MEME_MIN_WIDTH = 112
// border-box 下方图宽度已扣掉左右边框，补回上下等宽边框后，只需加名称高度。
const MEME_NAME_HEIGHT = 28 // 行高 16px + 上下 padding 12px
const RANGE_BUFFER = 200 // 与 Virtualizer bufferSize 一致的视口外缓冲像素
const LAYOUT_SETTLE_MS = 48 // 合并动画连续的宽度通知，终态由最后一次实测决定
const GRID_MOVE_EASING = 'cubic-bezier(0.2, 0, 0, 1)'

const gridWrapRef = ref<HTMLElement | null>(null)
const folderGridRef = ref<HTMLElement | null>(null)
const virtualizerRef = ref<VirtualizerHandle | null>(null)
const virtualReady = ref(true)
const cols = ref(4)
const cardHeight = ref(0)
const measuredCardHeight = ref(0)
const startMargin = ref(0)
const layoutKey = ref(0)
const resizeRows = ref<number[]>()
let layoutEpoch = 0
let layoutRaf = 0
let layoutSettleTimer: ReturnType<typeof setTimeout> | undefined
let observedGridWidth = 0
let layoutAnchor: { slot: number; offset: number; scrollTop: number } | undefined
let rangeRaf = 0
// 组件级卸载门禁：卸载后的异步续体不得再调用 search/ensureRange 等模型操作
let windowUnmounted = false
let gridResizeObserver: ResizeObserver | null = null
let folderResizeObserver: ResizeObserver | null = null
// 「回到顶部」按钮显隐：仅由真实滚动位置驱动（两屏阈值）
const showBackToTop = ref(false)
// 底部错误重试：本地单飞与票号（查询换代/卸载后旧 Promise 不得覆盖新的点击状态）
const retryPending = ref(false)
let retryTicket = 0
const rescanPending = ref(false)
let rescanRequest: Promise<boolean> | null = null
const moveQueryGen = ref<number | null>(null)
const movePending = computed(() => moveQueryGen.value !== null)
const moveAnnouncement = ref('')

interface VirtualRow {
  start: number
  end: number
}
interface RowSlot {
  index: number
  meme: Meme | undefined
}

const rowPitch = computed(() => cardHeight.value + MEME_GAP)
const measuredRowPitch = computed(() => measuredCardHeight.value + MEME_GAP)
const resizingRows = computed(() => rowPitch.value !== measuredRowPitch.value)
const rowCount = computed(() => (state.total > 0 ? Math.ceil(state.total / Math.max(1, cols.value)) : 0))

// 行按全局槽位分段，分页加载和排序只更新行内的卡片。
const rows = computed<VirtualRow[]>(() => {
  const width = Math.max(1, cols.value)
  const count = rowCount.value
  const out: VirtualRow[] = []
  for (let index = 0; index < count; index++) {
    const start = index * width
    const end = Math.min(start + width, state.total)
    out.push({ start, end })
  }
  return out
})

// 单行槽位描述：只在本行渲染时构建，不为 total 复制记录
function rowSlots(row: VirtualRow): RowSlot[] {
  const list: RowSlot[] = []
  for (let i = row.start; i < row.end; i++) list.push({ index: i, meme: slot(i) })
  return list
}

// 宽度过渡中使用实时行距放置卡片。外壳保留已测高度，避免虚拟列表逐帧改写滚动位置。
function rowItemProps({ index }: { index: number }): { style: CSSProperties } {
  const visibility = resizeRows.value && !resizeRows.value.includes(index) ? 'hidden' : 'visible'
  return { style: {
    height: measuredRowPitch.value + 'px',
    ...(resizingRows.value ? { top: index * rowPitch.value + 'px' } : {}),
    visibility,
  } }
}

const gridStyle = computed(() => ({
  '--meme-cols': String(Math.max(1, cols.value)),
  ...(cardHeight.value > 0 ? { '--meme-card-height': cardHeight.value + 'px' } : {}),
}))

// 虚拟化前提：ResizeObserver 与元素滚动方法（缺失时显示不可用提示，不静默挂库）
function finiteNumber(value: string): number {
  const parsed = parseFloat(value)
  return Number.isFinite(parsed) ? parsed : 0
}

// startMargin：虚拟列表起点相对滚动容器的内容坐标（含顶部 padding、folder 头块与祖先布局）
function measureStartMargin(wrap: HTMLElement, grid: HTMLElement): number {
  return Math.max(0, grid.getBoundingClientRect().top - wrap.getBoundingClientRect().top - wrap.clientTop + wrap.scrollTop)
}

// 卡高校准：优先用已挂载真卡的图片 + 名称实际高度加边框推导；否则退回几何估算
function measureCardHeight(container: HTMLElement, fallback: number): number {
  for (const card of Array.from(container.querySelectorAll<HTMLElement>('.meme-card:not(.dragging)'))) {
    const img = card.querySelector('img')
    const name = card.querySelector<HTMLElement>('.meme-name')
    if (!img?.offsetWidth || !name?.offsetHeight) continue
    const style = getComputedStyle(card)
    const borderY = finiteNumber(style.borderTopWidth) + finiteNumber(style.borderBottomWidth)
    // 按方图宽度反推高度，避免过渡期 max-height 被当成终态尺寸。
    return Math.round(img.offsetWidth + name.offsetHeight + borderY)
  }
  return fallback
}

// 固定行距下，使用滚动容器的真实位置覆盖可见行及缓冲区。
function visibleRows(scrollTop: number, viewport: number): [number, number] | null {
  if (rowCount.value === 0 || viewport <= 0) return null
  const start = scrollTop - startMargin.value - RANGE_BUFFER
  const end = scrollTop + viewport + RANGE_BUFFER - startMargin.value
  if (end <= 0) return null
  const first = clampRow(start / rowPitch.value, rowCount.value)
  const last = clampRow(end / rowPitch.value, rowCount.value)
  return [first, last]
}

function retainVisibleRows(scrollTop: number, viewport: number) {
  const range = visibleRows(scrollTop, viewport)
  resizeRows.value = range
    ? Array.from({ length: range[1] - range[0] + 1 }, (_, i) => range[0] + i)
    : undefined
}

// 回顶按钮显示：滚动容器真实滚动超过两屏（恰两屏不显示；0 视口不显示）
function syncBackToTopVisibility() {
  const wrap = gridWrapRef.value
  const visible = !!wrap && wrap.clientHeight > 0 && wrap.scrollTop > 2 * wrap.clientHeight
  if (showBackToTop.value !== visible) showBackToTop.value = visible
}

// 按钮消失时的焦点归宿：按钮曾持有焦点、且焦点确实随按钮丢失（未被用户移走）才交还网格
function restoreFocusFromRemovedButton(button: HTMLElement | null, hadFocus: boolean) {
  if (!hadFocus) return
  void nextTick(() => {
    if (windowUnmounted) return
    if (button && button.isConnected) return
    // 结算期间用户已把焦点移到别处（按钮移除后 activeElement 不再是 body）：不抢焦点
    const active = document.activeElement
    if (active !== null && active !== document.body) return
    gridWrapRef.value?.focus({ preventScroll: true })
  })
}

// 回到顶部：优先 handle.scrollTo(0)（保留 folder 头块）；handle 缺失/异常时只归零仍挂载的滚动容器
function backToTop() {
  if (windowUnmounted || gridActionBusy.value || !virtualReady.value) return
  const wrap = gridWrapRef.value
  if (!wrap || !wrap.isConnected) return
  const button = document.getElementById('back-to-top')
  const handle = virtualizerRef.value
  if (handle) {
    try {
      handle.scrollTo(0)
    } catch (_) {
      wrap.scrollTop = 0
    }
  } else {
    wrap.scrollTop = 0
  }
  syncBackToTopVisibility()
  restoreFocusFromRemovedButton(button, button !== null && document.activeElement === button)
  requestVisibleRange()
}

// 底部错误重试：只重放当前失败目标（不 search/不改选择/回顶），单飞并由票号拦截迟到结算
async function retryFailedRange() {
  if (windowUnmounted || retryDisabled.value) return
  retryPending.value = true
  const ticket = retryTicket
  const button = document.getElementById('grid-retry')
  const buttonHadFocus = button !== null && document.activeElement === button
  try {
    await retryRange()
  } finally {
    if (ticket === retryTicket && !windowUnmounted) {
      retryPending.value = false
      restoreFocusFromRemovedButton(button, buttonHadFocus)
    }
  }
}

// 内容尺寸随宽度实时更新。宽度稳定后才更新列数和 virtua 的测量基准。
function refreshLayout() {
  const wrap = gridWrapRef.value
  const grid = document.getElementById('meme-grid')
  if (windowUnmounted || !wrap || !grid) return
  const style = getComputedStyle(wrap)
  const paddingX = finiteNumber(style.paddingLeft) + finiteNumber(style.paddingRight)
  const contentWidth = Math.max(0, wrap.clientWidth - paddingX)
  syncBackToTopVisibility()
  if (contentWidth <= 0) return
  const widthChanged = contentWidth !== observedGridWidth
  observedGridWidth = contentWidth
  if (widthChanged && cardHeight.value > 0) {
    // 即使列数不变，宽度变化也会使拖拽和框选的起手几何失效。
    if (drag.dragState.memeId != null) cancelGridDrag('layout')
    if (marqueeSession) cancelMarquee('layout')
    clearTimeout(layoutSettleTimer)
    layoutSettleTimer = setTimeout(() => {
      layoutSettleTimer = undefined
      refreshLayout()
    }, LAYOUT_SETTLE_MS)
  }
  // 文件夹头块实时换列。宽度稳定前也要跟进它的高度，避免表情行移出挂载区间。
  const resizing = layoutSettleTimer !== undefined
  const nextCols = resizing ? cols.value : Math.max(1, Math.floor((contentWidth + MEME_GAP) / (MEME_MIN_WIDTH + MEME_GAP)))
  const cellWidth = (contentWidth - (nextCols - 1) * MEME_GAP) / nextCols
  const estimate = Math.max(1, Math.round(cellWidth + MEME_NAME_HEIGHT))
  // 未切换列数时才信任实测卡高：旧列数下的卡高不能用于新布局
  const columnsChanged = nextCols !== cols.value
  const nextCardHeight = resizing || columnsChanged ? estimate : measureCardHeight(grid, estimate)
  const nextStartMargin = measureStartMargin(wrap, grid)
  const layoutChanged = columnsChanged || nextCardHeight !== cardHeight.value
  const remount = !resizing && (columnsChanged || nextCardHeight !== measuredCardHeight.value)
  const marginChanged = nextStartMargin !== startMargin.value
  if (!layoutChanged && !marginChanged && !remount) return
  if (drag.dragState.memeId != null) cancelGridDrag('layout')
  if (marqueeSession) cancelMarquee('layout')
  const scrollTop = wrap.scrollTop
  const relativeTop = scrollTop - startMargin.value
  const firstRow = clampRow(relativeTop / rowPitch.value, rowCount.value)
  let anchor = layoutAnchor?.scrollTop === scrollTop && layoutAnchor.slot < state.total ? layoutAnchor : undefined
  if (!anchor && state.total > 0 && relativeTop >= 0 && scrollTop > 0) {
    anchor = { slot: firstRow * cols.value, offset: relativeTop - firstRow * rowPitch.value, scrollTop }
  }
  const queryGen = state.queryGen
  const view = browseKey.value
  const before = remount && cardHeight.value > 0 ? captureVisibleCards() : undefined
  cols.value = nextCols
  cardHeight.value = nextCardHeight
  startMargin.value = nextStartMargin
  if (remount) {
    measuredCardHeight.value = nextCardHeight
    layoutEpoch += 1
    layoutKey.value += 1
  }
  const target = anchor
    ? nextStartMargin + Math.floor(anchor.slot / nextCols) * rowPitch.value + Math.min(anchor.offset, rowPitch.value - 1)
    : scrollTop
  // 新实例在下一帧才注册 scroll 监听，已相同的 scrollTop 也不会发出事件。
  // 用公开的 keepMounted 让实际可见行覆盖这段间隙。
  retainVisibleRows(target, wrap.clientHeight)
  void nextTick(() => {
    if (windowUnmounted || queryGen !== state.queryGen || view !== browseKey.value) return
    if (target !== wrap.scrollTop) wrap.scrollTop = target
    // 浏览器可能把目标钳制在滚动末尾。记录真实位置，反向调整时仍可找回原槽位。
    layoutAnchor = anchor && { ...anchor, scrollTop: wrap.scrollTop }
    retainVisibleRows(wrap.scrollTop, wrap.clientHeight)
    syncBackToTopVisibility()
    requestVisibleRange()
    if (before?.size) playVisibleFlip(before, undefined, true)
    if (columnsChanged) scheduleLayoutRefresh()
  })
}

function scheduleLayoutRefresh() {
  if (layoutRaf) return
  layoutRaf = requestAnimationFrame(() => {
    layoutRaf = 0
    refreshLayout()
  })
}

function clampRow(value: number, total: number): number {
  if (!Number.isFinite(value)) return 0
  return Math.max(0, Math.min(total - 1, Math.floor(value)))
}

// 视口 + 200px buffer 覆盖的槽位范围驱动 ensureRange；0 视口/空库/拖拽期间不请求
function requestVisibleRange() {
  if (windowUnmounted) return
  if (rangeRaf) return
  rangeRaf = requestAnimationFrame(() => {
    rangeRaf = 0
    requestVisibleRangeNow()
  })
}

function requestVisibleRangeNow() {
  if (drag.dragState.saving || moveQueryGen.value === state.queryGen) return
  const wrap = gridWrapRef.value
  if (!wrap) return
  const range = visibleRows(wrap.scrollTop, wrap.clientHeight)
  if (!range) return
  const slotStart = range[0] * cols.value
  const slotEnd = Math.min(state.total, (range[1] + 1) * cols.value)
  if (slotEnd <= slotStart) return
  if (drag.dragState.active) {
    // 拖拽中：统一走 ensureDragRange（单飞去重），避免普通视口请求取消预取需求
    if (slotEnd > state.hi) ensureDragRange('forward')
    else if (slotStart < state.lo) ensureDragRange('backward')
    return
  }
  void ensureRange(slotStart, slotEnd)
}

// 视口是否仍落在连续已加载路径内（滚动条远跳的取消判据）
function scrollWithinLoadedPath(): boolean {
  const wrap = gridWrapRef.value
  if (!wrap || !(rowPitch.value > 0) || state.hi <= state.lo) return true
  const width = Math.max(1, cols.value)
  const firstRow = Math.floor(state.lo / width)
  const lastRow = Math.ceil(state.hi / width) - 1
  const contentTop = startMargin.value + firstRow * rowPitch.value
  const contentBottom = startMargin.value + (lastRow + 1) * rowPitch.value
  return wrap.scrollTop + wrap.clientHeight > contentTop && wrap.scrollTop < contentBottom
}

function onVirtualScroll() {
  const wrap = gridWrapRef.value
  if (layoutAnchor?.scrollTop !== wrap?.scrollTop) layoutAnchor = undefined
  if (wrap && resizingRows.value) retainVisibleRows(wrap.scrollTop, wrap.clientHeight)
  else resizeRows.value = undefined
  syncBackToTopVisibility()
  // 框选期间发生任意滚动立即取消（起手坐标失效，按语义恢复起手快照）
  if (marqueeSession) cancelMarquee('scroll')
  if (drag.dragState.memeId != null && !drag.dragState.saving) {
    // 越出连续已加载路径的远跳立即取消；路径内滚动按最新滚动位置重算目标
    if (!scrollWithinLoadedPath()) cancelGridDrag('far-scroll')
    else drag.onScroll()
  }
  requestVisibleRange()
}

// 同条件更新保留容器的实时滚动位置，不在请求结束时写回旧坐标。
function refreshViewport(preserveSelection = false) {
  const top = gridWrapRef.value?.scrollTop ?? 0
  const row = clampRow((top - startMargin.value) / rowPitch.value, rowCount.value)
  return search(row * cols.value, preserveSelection)
}

function onVirtualScrollEnd() {
  requestVisibleRange()
}

function onVirtualResize() {
  const wrap = gridWrapRef.value
  if (wrap && resizeRows.value) retainVisibleRows(wrap.scrollTop, wrap.clientHeight)
  syncBackToTopVisibility()
  requestVisibleRange()
}

// ── 自研可见区框选：空白起手 + 起手快照 XOR 已挂载真卡（滚动/取消按语义回滚） ──
// 会话 idle → armed → selecting：>8px 进入 selecting；单帧用「当前矩形 × 起手快照」重算预览，
// 只命中当前挂载且与模型一致的已加载真卡；滚动立即取消，不做跨视口连续框选与修饰键语义。

const MARQUEE_THRESHOLD = 8
// 旧 WebView 无 PointerEvent 时用 mouse 事件归一成同一会话（两套起手不会同时启动）
const MOUSE_POINTER_ID = 0

type MarqueeOrigin = 'pointer' | 'mouse'

type MarqueePhase = 'armed' | 'selecting'

type MarqueeSession = {
  phase: MarqueePhase
  origin: MarqueeOrigin
  pointerId: number
  startX: number
  startY: number
  lastX: number
  lastY: number
  context: { queryGen: number; browseKey: string; layoutEpoch: number }
  scrollTop: number
  baseSelected: Set<number>
  captured: boolean
  frame: number
}

let marqueeSession: MarqueeSession | null = null
const marqueeBusy = ref(false)
const marqueeBox = reactive({ active: false, x: 0, y: 0, width: 0, height: 0 })

// 工具栏统一忙碌态：活动框选/排序（含保存）期间禁用全选/取消选择/批量删除
const interactionBusy = computed(() => marqueeBusy.value || drag.dragState.active || drag.dragState.saving || movePending.value)

// 窄手势门禁：框选（含 armed）/排序（含保存）期间禁用重试与回顶
const gridActionBusy = computed(() => marqueeBusy.value || drag.dragState.memeId !== null || drag.dragState.saving || movePending.value)
// 重试按钮禁用：本地单飞、请求中与手势期间都不可再次触发
const retryDisabled = computed(() => retryPending.value || gridActionBusy.value || state.loading || state.rangeLoading)

// 两个选择集合是否同内容（避免每帧重复赋值）
function sameSelection(a: Set<number>, b: Set<number>): boolean {
  if (a.size !== b.size) return false
  for (const id of a) if (!b.has(id)) return false
  return true
}

// 骨架 pointer-events:none：用当前骨架矩形做点命中排除，不能只看 event.target
function pointHitsSkeleton(clientX: number, clientY: number): boolean {
  const grid = document.getElementById('meme-grid')
  if (!grid) return false
  for (const card of Array.from(grid.querySelectorAll<HTMLElement>('.meme-card.skeleton'))) {
    const rect = card.getBoundingClientRect()
    if (clientX >= rect.left && clientX <= rect.right && clientY >= rect.top && clientY <= rect.bottom) return true
  }
  return false
}

// 起手点校验：有效客户区（排除边框/滚动条/工具栏覆盖区）与网格内容右边界内，且不在骨架矩形上
function marqueePointAllowed(clientX: number, clientY: number): boolean {
  const frame = getScrollFrame()
  if (!frame) return false
  if (clientX < frame.left || clientX > frame.right || clientY < frame.top || clientY > frame.bottom) return false
  const geometry = interactionGeometry()
  if (geometry && clientX > geometry.originX + geometry.cols * geometry.pitchX) return false
  return !pointHitsSkeleton(clientX, clientY)
}

// 空白起手资格：仅整理模式、主按钮/主指针、非保存、无现有手势、虚拟化就绪且有数据
function marqueeStartable(target: EventTarget | null, button: number, isPrimary?: boolean): boolean {
  if (!sortEnabled.value || !virtualReady.value) return false
  if (drag.dragState.memeId != null || drag.dragState.saving || marqueeSession || movePending.value) return false
  if (button !== 0 || isPrimary === false) return false
  if (state.total <= 0) return false
  const element = target as HTMLElement | null
  if (element && typeof element.closest === 'function'
    && element.closest('.meme-card, .folder-grid, #organize-bar, .grid-foot, #empty, button, a, input, textarea, select, [contenteditable="true"]')) {
    return false
  }
  return true
}

// 旧 WebView 探测：支持 PointerEvent 时只用 pointer 路径
function pointerEventsSupported(): boolean {
  return typeof window !== 'undefined' && typeof window.PointerEvent === 'function'
}

// 会话校验：查询/浏览键/布局/滚动任一变化即取消（查询变化不恢复旧 Set）
function marqueeSessionValid(session: MarqueeSession): boolean {
  if (state.queryGen !== session.context.queryGen) return false
  if (browseKey.value !== session.context.browseKey) return false
  if (layoutEpoch !== session.context.layoutEpoch) return false
  const wrap = gridWrapRef.value
  if (wrap && wrap.scrollTop !== session.scrollTop) return false
  return true
}

// 命中集合：全局槽位窗口（允许一格余量）→ 当前挂载真卡 → 裁入客户区后与框矩形相交（渲染矩形为准）
function marqueeHits(rect: RectLike): Set<number> {
  const hits = new Set<number>()
  const geometry = interactionGeometry()
  const frame = getScrollFrame()
  if (!geometry || !frame) return hits
  if (!(rect.right > rect.left) || !(rect.bottom > rect.top)) return hits
  const width = Math.max(1, geometry.cols)
  const firstRow = Math.max(0, Math.floor((rect.top - geometry.originY) / geometry.pitchY) - 1)
  const lastRow = Math.max(firstRow, Math.floor((rect.bottom - 1 - geometry.originY) / geometry.pitchY) + 1)
  const firstCol = Math.max(0, Math.floor((rect.left - geometry.originX) / geometry.pitchX) - 1)
  const lastCol = Math.min(width - 1, Math.floor((rect.right - 1 - geometry.originX) / geometry.pitchX) + 1)
  const lo = Math.max(0, firstRow * width + firstCol)
  const hi = Math.min(state.total - 1, lastRow * width + lastCol)
  const clip: RectLike = { left: frame.left, top: frame.top, right: frame.right, bottom: frame.bottom }
  for (let index = lo; index <= hi; index++) {
    const card = document.querySelector<HTMLElement>('#meme-grid .meme-card[data-slot-index="' + index + '"]')
    if (!card || !card.isConnected) continue
    const record = slot(index)
    if (!record || card.dataset['memeId'] !== String(record.id)) continue
    const cardRect = card.getBoundingClientRect()
    const visible = normalizeMarqueeRect(cardRect.left, cardRect.top, cardRect.right, cardRect.bottom, clip)
    if (!rectIntersects(rect, visible)) continue
    hits.add(record.id)
  }
  return hits
}

// 单帧命中：当前矩形 × 起手快照做对称差并替换选择（不在上帧结果上累积）
function applyMarqueeFrame(session: MarqueeSession) {
  const frame = getScrollFrame()
  if (!frame) return
  const clip: RectLike = { left: frame.left, top: frame.top, right: frame.right, bottom: frame.bottom }
  const rect = normalizeMarqueeRect(session.startX, session.startY, session.lastX, session.lastY, clip)
  marqueeBox.x = rect.left
  marqueeBox.y = rect.top
  marqueeBox.width = rect.right - rect.left
  marqueeBox.height = rect.bottom - rect.top
  const next = applyMarqueeSelection(session.baseSelected, marqueeHits(rect))
  if (!sameSelection(next, state.selectedIds)) state.selectedIds = next
}

function scheduleMarqueeFrame(session: MarqueeSession) {
  if (session.frame) return
  session.frame = requestAnimationFrame(() => {
    session.frame = 0
    if (marqueeSession !== session || session.phase !== 'selecting') return
    applyMarqueeFrame(session)
  })
}

// 结束会话：清 overlay/帧/捕获；restore 时仅在同一查询内恢复起手快照（查询变化不回填旧 Set）
function endMarquee(restore: boolean): boolean {
  const session = marqueeSession
  if (!session) return false
  const active = session.phase === 'selecting'
  if (session.frame) { cancelAnimationFrame(session.frame); session.frame = 0 }
  marqueeSession = null
  marqueeBusy.value = false
  marqueeBox.active = false
  if (session.captured) {
    const element = getScrollFrame()?.element
    if (element) {
      try {
        if (typeof element.hasPointerCapture === 'function' && element.hasPointerCapture(session.pointerId)) {
          element.releasePointerCapture(session.pointerId)
        }
      } catch (_) {}
    }
  }
  if (restore && state.queryGen === session.context.queryGen && browseKey.value === session.context.browseKey) {
    state.selectedIds = new Set(session.baseSelected)
  }
  return active
}

// 取消（ESC/blur/cancel/滚动/布局/查询/关闭整理/卸载共用）：返回是否吞掉随后 click
function cancelMarquee(reason: string): boolean {
  void reason
  const active = endMarquee(true)
  if (active) ignoreClick = true
  return active
}

// 建立会话：空白起手只记录起点与起手快照（未过门槛不改选择、不画框）
function startMarqueeSession(clientX: number, clientY: number, pointerId: number, origin: MarqueeOrigin): boolean {
  if (marqueeSession) return false
  if (!marqueePointAllowed(clientX, clientY)) return false
  marqueeSession = {
    phase: 'armed',
    origin,
    pointerId,
    startX: clientX,
    startY: clientY,
    lastX: clientX,
    lastY: clientY,
    context: { queryGen: state.queryGen, browseKey: browseKey.value, layoutEpoch },
    scrollTop: gridWrapRef.value?.scrollTop ?? 0,
    baseSelected: new Set(state.selectedIds),
    captured: false,
    frame: 0,
  }
  marqueeBusy.value = true
  return true
}

function onGridBlankPointerDown(e: PointerEvent) {
  if (!marqueeStartable(e.target, e.button, e.isPrimary)) return
  startMarqueeSession(e.clientX, e.clientY, e.pointerId, 'pointer')
}

// 旧 WebView 无 PointerEvent：mousedown 起手（有 PointerEvent 时直接让位给 pointer 路径）
function onGridBlankMouseDown(e: MouseEvent) {
  if (pointerEventsSupported()) return
  if (!marqueeStartable(e.target, e.button)) return
  startMarqueeSession(e.clientX, e.clientY, MOUSE_POINTER_ID, 'mouse')
}

// 标签过多时用鼠标滚轮横向浏览，不显示原生滚动条占用界面空间。
function scrollTagbar(e: WheelEvent) {
  const element = e.currentTarget
  if (!(element instanceof HTMLElement)) return
  const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY
  if (!delta) return
  const max = element.scrollWidth - element.clientWidth
  if (max <= 0) return
  const next = Math.max(0, Math.min(max, element.scrollLeft + delta))
  if (next === element.scrollLeft) return
  e.preventDefault()
  element.scrollLeft = next
}

// 移动：过 8px 门槛进入 selecting（稳定 wrap 捕获指针），随后按需单帧重算
function applyMarqueeMove(session: MarqueeSession, clientX: number, clientY: number, preventDefault: () => void) {
  if (!marqueeSessionValid(session)) { cancelMarquee('invalid'); return }
  session.lastX = clientX
  session.lastY = clientY
  if (session.phase === 'armed') {
    if (Math.hypot(clientX - session.startX, clientY - session.startY) <= MARQUEE_THRESHOLD) return
    session.phase = 'selecting'
    marqueeBox.active = true
    preventDefault()
    if (session.origin === 'pointer') {
      const frame = getScrollFrame()
      if (frame) {
        try {
          frame.element.setPointerCapture(session.pointerId)
          session.captured = true
        } catch (_) {}
      }
    }
  }
  scheduleMarqueeFrame(session)
}

// 抬起：同步完成最后一次命中并保留预览为提交结果；已激活手势吞掉随后 click
function applyMarqueeUp(session: MarqueeSession, clientX: number, clientY: number) {
  // 会话已失效（查询/布局/滚动变化）：只清资源并按语义回滚，不提交
  if (!marqueeSessionValid(session)) { cancelMarquee('invalid'); return }
  session.lastX = clientX
  session.lastY = clientY
  const wasSelecting = session.phase === 'selecting'
  if (wasSelecting) applyMarqueeFrame(session)
  endMarquee(false)
  if (wasSelecting) ignoreClick = true
}

function onMarqueePointerMove(e: PointerEvent) {
  const session = marqueeSession
  if (!session || session.origin !== 'pointer') return
  if (e.pointerId !== session.pointerId) return
  if (e.buttons === 0) { cancelMarquee('buttons'); return }
  applyMarqueeMove(session, e.clientX, e.clientY, () => e.preventDefault())
}

function onMarqueePointerUp(e: PointerEvent) {
  const session = marqueeSession
  if (!session || session.origin !== 'pointer') return
  if (e.pointerId !== session.pointerId) return
  applyMarqueeUp(session, e.clientX, e.clientY)
}

function onMarqueeMouseMove(e: MouseEvent) {
  const session = marqueeSession
  if (!session || session.origin !== 'mouse') return
  if ((e.buttons & 1) === 0) { cancelMarquee('buttons'); return }
  applyMarqueeMove(session, e.clientX, e.clientY, () => e.preventDefault())
}

function onMarqueeMouseUp(e: MouseEvent) {
  const session = marqueeSession
  if (!session || session.origin !== 'mouse') return
  applyMarqueeUp(session, e.clientX, e.clientY)
}

// 指针捕获丢失（非本会话主动释放）：框选或拖拽都取消并清理资源；正常释放与 saving 结算不在此取消
function onGridLostPointerCapture(e: PointerEvent) {
  const marquee = marqueeSession
  if (marquee && marquee.origin === 'pointer' && e.pointerId === marquee.pointerId) {
    cancelMarquee('lost-capture')
    return
  }
  // saving：pointerup 的自动释放捕获不是取消（结算走 RPC 自己的上下文门禁）
  if (drag.dragState.saving) return
  if (drag.dragState.memeId != null && e.pointerId === drag.dragState.pointerId) cancelGridDrag('lost-capture')
}

const imageInfo = ref<InstanceType<typeof ImageInfoDialog> | null>(null)
const updateDialog = ref<InstanceType<typeof UpdateDialog> | null>(null)
const inputDialog = ref<InstanceType<typeof InputDialog> | null>(null)
const confirmDialog = ref<InstanceType<typeof ConfirmDialog> | null>(null)

// 统一确认对话框（替代原生 confirm，风格与重构主题一致）
async function confirmAsk(title: string, message: string, paths?: readonly string[]): Promise<boolean> {
  return !!(await confirmDialog.value?.open(title, message, undefined, paths))
}

// check_update 结果形状（桥接对象按运行时字段读取；卸载后不再弹窗）
interface UpdateInfo {
  pending?: boolean
  has_update?: boolean
  current?: string
  latest?: string
  download_url?: string
  notes?: string
}

function asUpdateInfo(value: unknown): UpdateInfo | null {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return null
  return value as UpdateInfo
}

// 检查更新并弹窗：首次 force 发起后台检查；pending 时以非 force 轮询取结果
async function checkUpdateAndPrompt() {
  const upd = asUpdateInfo(await api('check_update', false, true))
  if (windowUnmounted) return
  if (upd?.pending) {
    setTimeout(checkUpdateResult, 2000)
  } else {
    maybeShowUpdate(upd)
  }
}

// 轮询最近一次后台检查结果（非 force，避免重复触发新检查造成永久 pending）
async function checkUpdateResult() {
  if (windowUnmounted) return
  const upd = asUpdateInfo(await api('check_update', false, false))
  if (windowUnmounted) return
  if (upd?.pending) {
    setTimeout(checkUpdateResult, 2000)
  } else {
    maybeShowUpdate(upd)
  }
}

function maybeShowUpdate(upd: UpdateInfo | null) {
  try {
    if (upd && upd.has_update) {
      updateDialog.value?.show(upd.current ?? '', upd.latest ?? '', upd.download_url ?? '', upd.notes ?? '')
    }
  } catch (_) {}
}

const sortEnabled = ref(false)
const galleryOpen = ref(false)
// 卡片和拖拽预览共用动画格式标识。
function animationLabel(meme: Meme) {
  if (meme.is_gif) return 'GIF'
  return /\.a?png$/i.test(meme.filename) ? 'APNG' : 'WebP'
}

const animationProgress = ref('')
const animationRetry = ref(false)
const animationRefreshPending = ref(false)
const selectingAll = ref(false)
const needsAnimation = computed(() => state.gallery.filters.animated !== null ||
  (state.activeCollection !== -3 && state.gallery.priorities.some(rule => rule.enabled && rule.field === 'animated')))
let animationTimer: ReturnType<typeof setTimeout> | undefined
let animationRequest = 0
let savingSort = Promise.resolve()

// 新条件替换整个快照，旧页和延迟完成的全选无法混入新结果。
function changeGallery(options: GalleryOptions) {
  if (gridActionBusy.value || windowUnmounted) return
  const sort = gallerySort(options)
  const save = JSON.stringify(gallerySort(state.gallery)) !== JSON.stringify(sort)
  state.gallery = { ...sort, filters: { ...options.filters, formats: [...options.filters.formats] } }
  clearTimeout(searchTimer)
  void search()
  if (save) {
    savingSort = savingSort.then(async () => {
      const ok = await api('save_gallery_sort', sort).catch(() => false)
      if (!ok && !windowUnmounted) message.warning('排序仅在本次打开时生效，未能保存到本机。')
    })
  }
}

// 仅在需要动画属性时启动补齐，完成后重取当前视口。
async function updateAnimationIndex(start: boolean) {
  clearTimeout(animationTimer)
  const ticket = ++animationRequest
  animationRetry.value = false
  if (!needsAnimation.value || !state.ready || windowUnmounted) {
    animationProgress.value = ''
    return
  }
  const status = await api('animation_index_status', start).catch(() => null)
  if (windowUnmounted || ticket !== animationRequest || !needsAnimation.value) return
  if (!status || typeof status !== 'object' || Array.isArray(status)) {
    animationProgress.value = '动图识别失败'
    animationRetry.value = true
    return
  }
  if (status['running']) {
    animationProgress.value = `正在识别动图，还剩 ${status['remaining']} 项`
    animationTimer = setTimeout(() => void updateAnimationIndex(false), 750)
    return
  }
  animationProgress.value = Number(status['remaining']) > 0 ? `${status['remaining']} 项未能识别` : ''
  animationRetry.value = Number(status['remaining']) > 0
  if (Number(status['processed']) > 0) animationRefreshPending.value = true
}

watch([needsAnimation, () => state.ready], () => void updateAnimationIndex(true))

// 标签逐项清除，格式保留同组中的其他选择。
const filterChips = computed(() => {
  const filters = state.gallery.filters
  const chips: { label: string; remove: () => void }[] = []
  const labels = { animated: ['静图', '动图'], favorite: ['未收藏', '已收藏'], tagged: ['无标签', '有标签'] } as const
  for (const key of ['animated', 'favorite', 'tagged'] as const) {
    if (filters[key] === null) continue
    chips.push({ label: labels[key][filters[key] ? 1 : 0], remove: () => changeGallery({ ...state.gallery, filters: { ...filters, [key]: null } }) })
  }
  for (const format of filters.formats) {
    const label = format === 'other' ? '其他格式' : format === 'webp' ? 'WebP' : format.toUpperCase()
    chips.push({ label, remove: () => changeGallery({ ...state.gallery, filters: { ...filters, formats: filters.formats.filter(f => f !== format) } }) })
  }
  return chips
})

// 清空会话条件时保持排序规则、搜索词与分组。
function clearGalleryFilters() {
  changeGallery({ ...state.gallery, filters: defaultGalleryOptions().filters })
}
const selectedSlot = computed(() => {
  if (state.selectedIds.size !== 1) return -1
  const { start, items } = loadedSlice()
  const index = items.findIndex(item => state.selectedIds.has(item.id))
  return index < 0 ? -1 : start + index
})

// 按绝对槽位判断边界，未加载的相邻页在移动时补齐。
function canMoveSelected(step: -1 | 1): boolean {
  const index = selectedSlot.value
  return sortEnabled.value && canReorder() && !gridActionBusy.value && !state.loading
    && index >= 0 && index + step >= 0 && index + step < state.total
}

// 收藏列表沿用全库排序，最近使用按使用时间排序，普通分组独立排序。
function orderScope(collectionId: number | null): number | null {
  return collectionId !== null && (collectionId > 0 || collectionId === -3) ? collectionId : null
}

// 只提交互换的相邻 ID，确认持久化后更新已加载窗口。
async function moveSelected(step: -1 | 1) {
  if (windowUnmounted || !canMoveSelected(step)) return
  const source = selectedSlot.value
  const destination = source + step
  const record = slot(source)
  if (!record) return
  const { queryGen, total } = state
  const query = browseKey.value
  const scope = orderScope(state.activeCollection)
  const stillCurrent = () => !windowUnmounted && queryGen === state.queryGen && query === browseKey.value
  moveQueryGen.value = queryGen
  moveAnnouncement.value = ''
  const releaseExtension = pinLoadedRange({ allowExtension: true })
  let releaseSave: (() => void) | undefined
  try {
    if (!slot(destination)) {
      await ensureRange(Math.min(source, destination), Math.max(source, destination) + 1, step < 0 ? 'backward' : 'forward')
    }
    if (!stillCurrent() || state.selectedIds.size !== 1 || !state.selectedIds.has(record.id)) return
    const neighbor = slot(destination)
    if (!neighbor || state.total !== total || slot(source)?.id !== record.id) {
      showToast('无法加载相邻表情，请重试')
      return
    }
    const baseline = loadedSlice()
    const order = buildDropOrder(baseline, record.id, destination)
    if (!order) return
    invalidateRangeRequests()
    releaseSave = pinLoadedRange()
    const ids = step < 0 ? [record.id, neighbor.id] : [neighbor.id, record.id]
    const saved = await reorderMemes(ids).catch(() => false)
    if (!stillCurrent()) {
      // 返回原排序作用域时，新查询可能早于本次提交读取了旧顺序。
      if (!windowUnmounted && scope === orderScope(state.activeCollection)) await search()
      return
    }
    if (!saved || !applyWindowOrder(baseline.start, order)) {
      showToast(saved ? '顺序已保存，正在重新加载图库' : '无法确认顺序已保存，正在重新加载图库')
      await search()
      return
    }
    const focused = document.activeElement as HTMLElement | null
    if (focused?.dataset['memeId'] === String(record.id)) {
      void nextTick(() => {
        if (!stillCurrent() || (document.activeElement !== focused && document.activeElement !== document.body)) return
        const card = gridWrapRef.value?.querySelector<HTMLElement>(`[data-meme-id="${record.id}"]`)
        const target = card ?? gridWrapRef.value
        target?.focus({ preventScroll: true })
      })
    }
    moveAnnouncement.value = `${record.name}已${step < 0 ? '前移' : '后移'}到第 ${destination + 1} 位`
  } catch {
    if (!stillCurrent()) return
    showToast(releaseSave ? '无法确认顺序已保存，正在重新加载图库' : '无法加载相邻表情，请重试')
    if (releaseSave) await search()
  } finally {
    releaseSave?.()
    releaseExtension()
    if (!windowUnmounted) {
      moveQueryGen.value = null
      if (stillCurrent()) restoreViewportBudget()
    }
  }
}

// ── 整理拖拽接线：全局槽位数学 + 连续扩展窗口（引擎持有手势/基准/持久化门禁与 rAF） ──

// 指针事件 → 窄样本（引擎不接收 DOM 事件对象）
function toPointerSample(e: PointerEvent): PointerSample {
  return {
    pointerId: e.pointerId,
    button: e.button,
    buttons: e.buttons,
    clientX: e.clientX,
    clientY: e.clientY,
    isPrimary: e.isPrimary,
  }
}

// 客户区几何：唯一滚动容器 + 工具栏覆盖后的有效底边（自动滚动触发区）
function getScrollFrame(): ScrollFrame | null {
  const wrap = gridWrapRef.value
  if (!wrap) return null
  const rect = wrap.getBoundingClientRect()
  const top = rect.top + wrap.clientTop
  let bottom = rect.top + wrap.clientTop + wrap.clientHeight
  const bar = document.getElementById('organize-bar')
  if (bar) {
    const barRect = bar.getBoundingClientRect()
    // 底部工具栏有覆盖时把有效底边提升到工具栏顶部，避免必须穿过按钮才触发
    if (barRect.height > 0 && barRect.top < bottom && barRect.bottom > top) bottom = Math.min(bottom, barRect.top)
  }
  return {
    element: wrap,
    left: rect.left + wrap.clientLeft,
    right: rect.left + wrap.clientLeft + wrap.clientWidth,
    top,
    bottom,
    scrollTop: wrap.scrollTop,
    maxScrollTop: Math.max(0, wrap.scrollHeight - wrap.clientHeight),
  }
}

// 全局槽位几何：未变换卡宽/步距与滚动后的内容原点（scale/rotate 不进入数学）
function interactionGeometry(): GridGeometry | null {
  const wrap = gridWrapRef.value
  const grid = document.getElementById('meme-grid')
  if (!wrap || !grid || !(rowPitch.value > 0)) return null
  const wrapStyle = getComputedStyle(wrap)
  const paddingX = finiteNumber(wrapStyle.paddingLeft) + finiteNumber(wrapStyle.paddingRight)
  const width = Math.max(1, cols.value)
  const contentWidth = Math.max(0, wrap.clientWidth - paddingX)
  const sample = grid.querySelector<HTMLElement>('.meme-card[data-meme-id]')
  const measured = sample ? sample.offsetWidth : 0
  const cardWidth = measured > 0 ? measured : Math.max(1, (contentWidth - (width - 1) * MEME_GAP) / width)
  const gridRect = grid.getBoundingClientRect()
  const wrapRect = wrap.getBoundingClientRect()
  const gridStyle = getComputedStyle(grid)
  return {
    originX: gridRect.left + grid.clientLeft + finiteNumber(gridStyle.paddingLeft),
    originY: wrapRect.top + wrap.clientTop + startMargin.value - wrap.scrollTop,
    pitchX: cardWidth + MEME_GAP,
    pitchY: rowPitch.value,
    cols: width,
  }
}

// 当前落点：全局槽位 → 必须是有效客户区内当前挂载且与模型一致的已加载真卡
function getDragTarget(clientX: number, clientY: number): number | null {
  const frame = getScrollFrame()
  if (frame && (clientX < frame.left || clientX > frame.right || clientY < frame.top || clientY > frame.bottom)) return null
  const geometry = interactionGeometry()
  if (!geometry) return null
  // 网格内容右边界之外（最后一列后的 pitch 间隙）不是有效目标
  if (clientX > geometry.originX + geometry.cols * geometry.pitchX) return null
  const target = gridSlotIndex(geometry, clientX, clientY, state.total)
  if (target === null) return null
  const card = document.querySelector<HTMLElement>('#meme-grid .meme-card[data-slot-index="' + target + '"]')
  if (!card || !card.isConnected || card.classList.contains('skeleton')) return null
  const record = slot(target)
  if (!record || card.dataset['memeId'] !== String(record.id)) return null
  return target
}

// 建议滚动增量后指针所在槽位是否已加载（未加载则不写该步 scrollTop，交由单飞扩页推进）
function pointerSlotLoadedAfter(delta: number, clientX: number, clientY: number): boolean {
  const geometry = interactionGeometry()
  if (!geometry) return true
  const shifted: GridGeometry = { ...geometry, originY: geometry.originY - delta }
  const index = gridSlotIndex(shifted, clientX, clientY, state.total)
  return index !== null && slot(index) !== undefined
}

// 已加载可推进边界：拖拽自动滚动不得把未加载行推进可见区（加载前沿门禁）
function loadedScrollFrontier(frame: ScrollFrame): { min: number; max: number } | null {
  if (!(rowPitch.value > 0) || state.total === 0 || state.hi <= state.lo) return null
  const width = Math.max(1, cols.value)
  const firstRow = Math.floor(state.lo / width)
  const lastRow = Math.ceil(state.hi / width) - 1
  return {
    min: startMargin.value + firstRow * rowPitch.value,
    max: startMargin.value + (lastRow + 1) * rowPitch.value - (frame.bottom - frame.top),
  }
}

// 拖拽滚动：只操作 #grid-wrap，clamp 到物理边界与加载前沿，返回实际滚动差值
function scrollDragBy(delta: number, clientX: number, clientY: number): number {
  const wrap = gridWrapRef.value
  if (!wrap) return 0
  const before = wrap.scrollTop
  const frame = getScrollFrame()
  if (!frame) return 0
  let next = before + delta
  const frontier = loadedScrollFrontier(frame)
  // 已越界：只阻止继续向未加载方向推进（不强制回跳）；未越界：按边界收口
  if (frontier) {
    if (delta > 0) next = before >= frontier.max ? before : Math.min(next, frontier.max)
    else if (delta < 0) next = before <= frontier.min ? before : Math.max(next, frontier.min)
  }
  next = Math.max(0, Math.min(frame.maxScrollTop, next))
  if (next === before) return 0
  // 建议滚动后指针不得落在未加载槽位：不写该步，交由单飞扩页推进
  if (!pointerSlotLoadedAfter(next - before, clientX, clientY)) return 0
  wrap.scrollTop = next
  return wrap.scrollTop - before
}

const cardMoves = new Set<Animation>()
const collectionEnters = new Set<Animation>()
let collectionExit: { layer: HTMLElement; animation: Animation } | undefined
let pendingCollectionEnter: { view: string; queryGen: number } | undefined

function gridMotionEnabled() {
  return typeof HTMLElement.prototype.animate === 'function'
    && !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

function gridViewport(wrap: HTMLElement) {
  const bounds = wrap.getBoundingClientRect()
  const left = bounds.left + wrap.clientLeft
  const top = bounds.top + wrap.clientTop
  return { left, top, right: left + wrap.clientWidth, bottom: top + wrap.clientHeight }
}

// 只读取滚动视口内已挂载的真卡，排除骨架与暂时隐藏的保留行。
function visibleGridCards(wrap: HTMLElement, selector: string) {
  const viewport = gridViewport(wrap)
  return Array.from(wrap.querySelectorAll<HTMLElement>(selector)).flatMap(card => {
    const rect = card.getBoundingClientRect()
    return rect.width > 0 && rect.height > 0 && rectIntersects(rect, viewport)
      && card.parentElement?.parentElement?.style.visibility !== 'hidden' ? [{ card, rect }] : []
  })
}

const MEME_MOTION_SELECTOR = '#meme-grid .meme-card[data-meme-id]'

function captureVisibleCards() {
  const wrap = gridWrapRef.value
  return new Map<number, DOMRect>(wrap && gridMotionEnabled()
    ? visibleGridCards(wrap, MEME_MOTION_SELECTOR).map(({ card, rect }) => [Number(card.dataset['memeId']), rect])
    : [])
}

function clearCardMoves() {
  for (const animation of cardMoves) animation.cancel()
  cardMoves.clear()
}

function clearCollectionFade() {
  collectionExit?.animation.cancel()
  collectionExit?.layer.remove()
  collectionExit = undefined
  for (const animation of collectionEnters) animation.cancel()
  collectionEnters.clear()
}

// 旧分组只留视口内的视觉副本，查询、滚动复位和新卡交互照常执行。
function fadeOutCollection() {
  const wrap = gridWrapRef.value
  if (!wrap?.parentElement) return
  const viewport = gridViewport(wrap)
  const cards = visibleGridCards(wrap, `${MEME_MOTION_SELECTOR}, .folder-grid .folder-card`)
  if (!cards.length) return
  const layer = document.createElement('div')
  layer.className = 'grid-fade-copy'
  layer.setAttribute('aria-hidden', 'true')
  layer.setAttribute('inert', '')
  Object.assign(layer.style, {
    left: `${viewport.left}px`, top: `${viewport.top}px`,
    width: `${viewport.right - viewport.left}px`, height: `${viewport.bottom - viewport.top}px`,
  })
  for (const { card, rect } of cards) {
    const copy = card.cloneNode(true) as HTMLElement
    delete copy.dataset['memeId']
    delete copy.dataset['slotIndex']
    delete copy.dataset['folderId']
    copy.querySelectorAll('[id]').forEach(element => element.removeAttribute('id'))
    Object.assign(copy.style, {
      left: `${rect.left - viewport.left}px`, top: `${rect.top - viewport.top}px`,
      width: `${rect.width}px`, height: `${rect.height}px`,
    })
    layer.append(copy)
  }
  wrap.parentElement.append(layer)
  const animation = layer.animate([{ opacity: 1 }, { opacity: 0 }], {
    duration: 120, easing: 'cubic-bezier(0.3, 0, 1, 1)', fill: 'both',
  })
  collectionExit = { layer, animation }
  animation.onfinish = () => {
    layer.remove()
    if (collectionExit?.animation === animation) collectionExit = undefined
  }
}

function fadeInCollection() {
  for (const grid of [folderGridRef.value, document.getElementById('meme-grid')]) {
    if (!grid?.firstElementChild) continue
    const animation = grid.animate([{ opacity: 0.18 }, { opacity: 1 }], { duration: 180, easing: GRID_MOVE_EASING })
    collectionEnters.add(animation)
    animation.onfinish = () => collectionEnters.delete(animation)
  }
}

// 从屏幕上的上一帧续接。独立 translate/scale 与整理模式的 transform/rotate 共存。
function playVisibleFlip(before: Map<number, DOMRect>, draggedIds?: ReadonlySet<number>, resize = false) {
  const wrap = gridWrapRef.value
  if (!wrap || !gridMotionEnabled()) return
  clearCardMoves()
  for (const { card, rect } of visibleGridCards(wrap, MEME_MOTION_SELECTOR)) {
    const id = Number(card.dataset['memeId'])
    const previous = before.get(id)
    if (!previous || draggedIds?.has(id)) continue
    const dx = previous.left + previous.width / 2 - rect.left - rect.width / 2
    const dy = previous.top + previous.height / 2 - rect.top - rect.height / 2
    const sx = resize ? previous.width / rect.width : 1
    const sy = resize ? previous.height / rect.height : 1
    if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5 && Math.abs(sx - 1) < 0.005 && Math.abs(sy - 1) < 0.005) continue
    const animation = card.animate([
      { translate: `${dx}px ${dy}px`, ...(resize ? { scale: `${sx} ${sy}` } : {}) },
      { translate: '0px 0px', ...(resize ? { scale: '1 1' } : {}) },
    ], { duration: resize ? 240 : 200, easing: GRID_MOVE_EASING })
    cardMoves.add(animation)
    animation.onfinish = () => cardMoves.delete(animation)
  }
}

let orderMotionRevision = 0

// 跨行卡片同步移除并插入，渲染后只有 FLIP 负责位移动画。
function applyWindowOrder(start: number, items: Meme[]): boolean {
  const before = captureVisibleCards()
  const draggedIds = drag.dragState.ids
  const gen = state.queryGen
  const layout = layoutEpoch
  if (!setLoadedSlice(start, items)) return false
  const revision = ++orderMotionRevision
  void nextTick(() => {
    if (windowUnmounted || state.queryGen !== gen || layoutEpoch !== layout || orderMotionRevision !== revision) return
    playVisibleFlip(before, draggedIds)
  })
  return true
}

// 单飞扩页：以已提交 hi/lo 为锚只扩一页；相同前沿不重复请求，失败不每帧重启（交给 useMemes 有限退避）
let dragRangeKey = ''
let dragRangePending = false
let dragRangeGen = 0

function resetDragRange() {
  dragRangeGen += 1
  dragRangeKey = ''
  dragRangePending = false
}

function ensureDragRange(direction: DragDirection) {
  if (windowUnmounted || !drag.dragState.active || drag.dragState.preparing) return
  if (state.total === 0) return
  const anchor = direction === 'forward' ? state.hi : state.lo
  const key = state.queryGen + ':' + direction + ':' + anchor
  if (dragRangePending || dragRangeKey === key) return
  const start = direction === 'forward' ? anchor : Math.max(0, anchor - MEME_PAGE)
  const end = direction === 'forward' ? Math.min(state.total, anchor + MEME_PAGE) : anchor
  if (end <= start) return
  dragRangeKey = key
  dragRangePending = true
  const gen = dragRangeGen
  void ensureRange(start, end, direction).finally(() => {
    if (gen === dragRangeGen) dragRangePending = false
  })
}

// 补齐已选离屏卡片，只扩展连续缓存，保留整批移动涉及的绝对槽位。
async function loadDragSelection(ids: ReadonlySet<number>, isCurrent: () => boolean) {
  const missing = new Set(ids)
  const initialLo = state.lo
  const initialHi = state.hi
  for (const record of loadedSlice().items) missing.delete(record.id)
  while (missing.size && isCurrent() && (state.lo > 0 || state.hi < state.total)) {
    const { lo, hi, total } = state
    const backward = lo > 0 && (hi === total || initialLo - lo <= hi - initialHi)
    const start = backward ? Math.max(0, lo - MEME_PAGE) : hi
    const end = backward ? lo : Math.min(total, hi + MEME_PAGE)
    const loaded = await ensureRange(start, end, backward ? 'backward' : 'forward')
    if (!loaded || !isCurrent() || state.lo > start || state.hi < end) return false
    for (let index = state.lo; index < lo; index++) {
      const record = slot(index)
      if (record) missing.delete(record.id)
    }
    for (let index = hi; index < state.hi; index++) {
      const record = slot(index)
      if (record) missing.delete(record.id)
    }
  }
  return isCurrent() && missing.size === 0
}

// 指针由网格捕获，按实际坐标查找侧栏行。停在长列表边缘时继续滚动。
function collectionAt(x: number, y: number, elapsed: number) {
  if (sidebarCollapsed.value || activePanel.value || extensionToolOpen.value) return null
  const tree = document.getElementById('tree')
  if (!tree) return null
  const rect = tree.getBoundingClientRect()
  if (x < rect.left || x >= rect.right || y < rect.top || y >= rect.bottom) return null
  if (elapsed && tree.scrollHeight > tree.clientHeight) {
    const edge = Math.min(24, rect.height / 3)
    const delta = Math.max(0, edge + y - rect.bottom) - Math.max(0, edge + rect.top - y)
    if (delta) tree.scrollTop += delta * elapsed / 60
  }
  const row = document.elementFromPoint?.(x, y)?.closest<HTMLElement>('[data-collection-id]')
  const id = Number(row?.dataset['collectionId'])
  if (!row || !tree.contains(row) || !Number.isSafeInteger(id) || id <= 0) return null
  // 父组视图也包含子组成员，可拖到当前父组成为直接成员。
  if (id === state.activeCollection && !findCollectionNode(state.collections, id)?.children?.length) return null
  return id
}

// 鼠标停在分组上时也即时切换提示，最终操作以松手时的 Ctrl 为准。
function onDragModifier(event: KeyboardEvent) {
  if (event.key === 'Control' && drag.dragState.memeId !== null) copyToGroup.value = event.ctrlKey
}

// 在聚焦的分组上用键盘提交当前选择，避免 Enter 同时打开分组。
function onCollectionShortcut(event: KeyboardEvent) {
  if (!sortEnabled.value || !state.selectedIds.size || event.key !== 'Enter' || !event.ctrlKey) return
  const id = Number((event.target as HTMLElement).dataset['collectionId'])
  if (!Number.isSafeInteger(id) || id <= 0) return
  event.preventDefault()
  event.stopPropagation()
  if (!event.repeat && !gridActionBusy.value) void transferToGroup({ id, ids: [...state.selectedIds] }, true)
}

const groupProgress = ref<{ name: string; count: number; label: string; done: number; total: number } | null>(null)
let groupTimer: ReturnType<typeof setTimeout> | undefined

// 快速操作无需额外请求。慢批次串行读取进度，丢弃写入结束后的迟到回复。
function trackCollectionAdd(id: number, count: number, action: string) {
  const batch = reactive({ name: findCollectionNode(state.collections, id)?.name ?? '目标分组', count, label: `正在准备${action}`, done: 0, total: 0 })
  groupProgress.value = batch
  async function poll() {
    const status = await api('collection_add_progress').catch(() => null)
    if (groupProgress.value !== batch) return
    if (status?.['collection_id'] === id) {
      const stage = status['stage']
      const done = Number(status['done'])
      const total = Number(status['total'])
      if (stage === 'moving' && total > 0 && done >= 0 && done <= total) {
        Object.assign(batch, { label: '正在移动原图', done, total })
      } else if (stage === 'saving' || stage === 'manifest' || stage === 'rollback') {
        batch.total = 0
        batch.label = { saving: '正在保存分组', manifest: '正在更新图库索引', rollback: '正在撤销本次更改' }[stage]
      }
    }
    groupTimer = setTimeout(poll, 150)
  }
  groupTimer = setTimeout(poll, 150)
  return batch
}

// 固定提交时的源分组。聚合视图由后端逐张解析原图归属。
async function transferToGroup({ id, ids }: NonNullable<DragDropResult['collectionDrop']>, copy: boolean) {
  const generation = state.queryGen
  const source = Math.max(0, state.activeCollection ?? 0)
  const action = copy ? '复制' : '移动'
  moveQueryGen.value = generation
  const batch = trackCollectionAdd(id, ids.length, action)
  try {
    await nextTick()
    if (windowUnmounted) return
    const changed = await (copy
      ? api('batch_add_to_collection', ids, id)
      : api('batch_move_to_collection', ids, source, id)).catch(() => null)
    clearTimeout(groupTimer)
    if (windowUnmounted) return
    if (typeof changed !== 'number' || changed < 0) {
      showToast(`${action}失败，请重试`)
      return
    }
    if (!changed) return showToast(copy ? '没有新增表情' : '没有需要移动的表情')
    groupProgress.value = { ...batch, label: '正在刷新图库', total: 0 }
    if (generation === state.queryGen) {
      const remaining = new Set(state.selectedIds)
      for (const item of ids) remaining.delete(item)
      state.selectedIds = remaining
    }
    // 写入时可能已切到父组或其他筛选视图，按当前查询刷新并保留新选择。
    const refreshed = await Promise.allSettled([
      refreshCollections(),
      refreshViewport(true).then(ok => ok || !state.loadError),
    ])
    if (!windowUnmounted) {
      const ok = refreshed.every(result => result.status === 'fulfilled' && result.value)
      showToast(`已将 ${changed} 张表情${action}到「${batch.name}」${ok ? '' : '，图库刷新失败，请重试'}`)
    }
  } finally {
    clearTimeout(groupTimer)
    groupProgress.value = null
    moveQueryGen.value = null
    restoreViewportBudget()
  }
}

const drag = useDragSort({
  collectionAt,
  getWindow: () => loadedSlice(),
  setWindow: applyWindowOrder,
  getContext: () => ({ queryGen: state.queryGen, total: state.total, layoutEpoch, browseKey: browseKey.value }),
  canReorder,
  getSortEnabled: () => sortEnabled.value,
  getTarget: getDragTarget,
  getScrollFrame,
  scrollBy: scrollDragBy,
  ensureDragRange,
  getSelectedIds: () => state.selectedIds,
  loadSelection: loadDragSelection,
  loadDropRange: ensureRange,
  acquireExtensionPin: () => pinLoadedRange({ allowExtension: true }),
  freezeForPersist: () => pinLoadedRange(),
  invalidateRequests: invalidateRangeRequests,
  persistFn: (ids: number[]) => reorderMemes(ids),
  onSelectionUnavailable: () => {
    ignoreClick = true
    showToast('无法加载排序所需的表情，请重试')
    restoreViewportBudget()
  },
  onPersistFail: () => {
    if (windowUnmounted) return
    showToast('排序保存失败')
    void search()
  },
})

const dropAction = computed(() => drag.collectionTarget.value === null ? '' : copyToGroup.value ? '复制' : '移动')
watch([dragCountBadge, dropAction], ([badge]) => { dragCountWidth.value = badge?.offsetWidth ?? 0 }, { flush: 'post' })

// 手势结束后的预算恢复：发一次普通视口范围请求（数据层缓存命中分支会按视口裁剪超长窗口）
function restoreViewportBudget() {
  if (windowUnmounted) return
  void nextTick(() => {
    if (windowUnmounted) return
    requestVisibleRangeNow()
  })
}

// 取消拖拽后吞掉随后 click，恢复分页门禁与视口缓存预算。
function cancelGridDrag(reason: string): boolean {
  const active = drag.cancel(reason)
  if (active) ignoreClick = true
  resetDragRange()
  if (active) restoreViewportBudget()
  return active
}

const sidebarCollapsed = ref(false)
// 未分类没有成员时隐藏条目，保留其他集合的显示规则。
const fixedCollections = computed(() => [-2, -3, -4].flatMap(id => state.collections.filter(c => c.id === id)))
const customCollections = computed(() => state.collections.filter(c => c.id > 0))
const dragOver = ref(false)
let dragCounter = 0
let nativeDragActive = false
let floatingDragActive = false

// 选择器拖回主窗口时忽略本图库的文件投递。
function onFloatingDrag(event: Event) {
  floatingDragActive = (event as CustomEvent<boolean>).detail === true
}
let windowDrag: { sx: number; sy: number; x: number; y: number; pending: boolean; released: boolean } | null = null
let movingWindow = false
let updateInterval: ReturnType<typeof setInterval> | null = null

// 启动动画：仅页面首次加载（启动）时播放一次，快捷键呼出不重载页面故不重复播放
const startupAnim = ref(true)
const startupAnimationReady = ref(false)
const startupAnimationSrc = '/resources/OhMyMeme.json'
let startupAnimTimer: ReturnType<typeof setTimeout> | null = null
function dismissStartupAnim() {
  startupAnim.value = false
  if (startupAnimTimer) { clearTimeout(startupAnimTimer); startupAnimTimer = null }
}

let locateRequest = 0
// 以原文件名收窄范围，再按身份聚焦，避免同名图片定位到错误条目。
async function locateFloatingMeme(event: Event) {
  const id = (event as CustomEvent<number>).detail
  if (!Number.isSafeInteger(id) || id <= 0) return
  if (gridActionBusy.value || sortEnabled.value || activePanel.value) {
    showToast('请先结束整理或关闭弹窗，再定位表情')
    return
  }
  const request = ++locateRequest
  const generation = state.queryGen
  const path = await api('get_meme_path', id)
  if (windowUnmounted || request !== locateRequest || generation !== state.queryGen || gridActionBusy.value || sortEnabled.value || activePanel.value) return
  const filename = typeof path === 'string' && path.split(/[\\/]/).pop()
  if (!filename) return showToast('找不到这张表情')
  clearTimeout(searchTimer)
  state.activeCollection = null
  state.activeTags.clear()
  state.gallery.filters = defaultGalleryOptions().filters
  setSearch(filename)
  if (!await search()) return
  await nextTick()
  if (request !== locateRequest || windowUnmounted || state.searchQuery !== filename) return
  const card = gridWrapRef.value?.querySelector<HTMLElement>(`[data-meme-id="${id}"]`)
  if (card) card.focus()
  else showToast('未在当前结果中找到这张表情')
}

const floatingRefreshPending = ref(false)
// 整理结束后再更新列表，不能在拖拽中使槽位失效。
watch([floatingRefreshPending, gridActionBusy, sortEnabled], ([pending, busy, sorting]) => {
  if (!pending || busy || sorting) return
  floatingRefreshPending.value = false
  void refreshViewport(true)
})

// 悬浮窗写入最近使用或收藏时保留主窗口的整理状态。
function onFloatingChange(event: Event) {
  const detail = (event as CustomEvent<{ id: number; favorited?: boolean }>).detail
  if (typeof detail.favorited === 'boolean') {
    const meme = loadedSlice().items.find(item => item.id === detail.id)
    if (meme) meme.favorited = detail.favorited
  }
  void refreshCollections()
  const dependsOnFavorite = state.activeCollection === -2 || state.gallery.filters.favorite !== null ||
    state.gallery.priorities.some(rule => rule.enabled && rule.field === 'favorite')
  if (state.activeCollection === -3 || (detail.favorited !== undefined && dependsOnFavorite)) {
    floatingRefreshPending.value = true
  }
}

onMounted(() => {
  window.addEventListener('floating-locate', locateFloatingMeme)
  window.addEventListener('floating-change', onFloatingChange)
  window.addEventListener('floating-drag', onFloatingDrag)
  // 兜底：动画未完成时最多 6s 后移除遮罩，避免卡死界面
  startupAnimTimer = setTimeout(dismissStartupAnim, 6000)
  // 后端 evaluate_js 刷新入口（设置保存/同步后由 webui.py 调用）
  window.refreshMemes = () => { void refreshViewport(); void updateAnimationIndex(true) }
  window.refreshTags = refreshTags
  window.refreshCollections = refreshCollections
  window.openSettingsPanel = () => openPanel('settings')
})

// 当前分组（正 ID）下的子分组列表，用于网格顶部显示文件夹卡片
const folderCards = computed(() => {
  if (!state.activeCollection || state.activeCollection < 0) return []
  const find = (items: any[]): any[] => {
    for (const c of items) {
      if (c.id === state.activeCollection) return c.children || []
      if (c.children && c.children.length) {
        const r = find(c.children)
        if (r.length) return r
      }
    }
    return []
  }
  return find(state.collections)
})

// 面包屑和删除确认共用从顶层到目标分组的完整路径。
function collectionTrail(id: number) {
  const walk = (items: any[], target: number, trail: any[]): any[] | null => {
    for (const c of items) {
      if (c.id === target) return [...trail, c]
      if (c.children && c.children.length) {
        const r = walk(c.children, target, [...trail, c])
        if (r) return r
      }
    }
    return null
  }
  return walk(state.collections, id, []) ?? []
}

const breadcrumb = computed(() => {
  const root = { id: null, name: '全部' }
  return [root, ...(state.activeCollection ? collectionTrail(state.activeCollection) : [])]
})

function onBreadcrumbClick(id: number | null) {
  setActiveCollection(id)
}

function onFolderCardClick(childId: number) {
  setActiveCollection(childId)
}

function onFolderCardContext(e: MouseEvent, childId: number, childName: string) {
  e.preventDefault()
  e.stopPropagation()
  ctx.show([
    { action: 'delete-folder', label: '删除小分组', danger: true },
  ], { folderId: childId, folderName: childName, isFolder: true }, e.clientX, e.clientY)
}

async function handleCopy(meme: Meme) {
  const ok = await copyMeme(meme.id)
  if (ok) showToast(`${meme.name} 已复制`)
  else showToast('复制失败')
}

// 卡片点击/回车：整理模式=勾选切换；普通模式=复制（拖拽/框选手势后的首次点击由 ignoreClick 吞掉）
function onCardClick(meme: Meme, pointer = true) {
  if (ctx.visible.value) return
  if (pointer && ignoreClick) { ignoreClick = false; return }
  if (interactionBusy.value) return
  if (sortEnabled.value) { toggleSelected(meme.id); return }
  void handleCopy(meme)
}

// 整理模式勾选：替换 Set 触发响应式（与 search 清空选择同一模式）
function toggleSelected(id: number) {
  const next = new Set(state.selectedIds)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  state.selectedIds = next
}

// 消息提示：走 Naive NMessage，保留原 toast 的 1600ms 时长
function showToast(msg: string) {
  message.info(msg, { duration: 1600 })
}

// 卡片悬停快速收藏（右键菜单外的一键入口）
async function quickFavorite(meme: Meme) {
  if (sortEnabled.value) return
  const ok = (await api('toggle_favorite', meme.id)) as boolean | null
  if (ok === null || ok === undefined) return
  meme.favorited = ok
  await refreshCollections()
  if (state.gallery.filters.favorite !== null || state.gallery.priorities.some(rule => rule.enabled && rule.field === 'favorite')) void refreshViewport()
  if (!ok && state.activeCollection === -2) {
    const fav = state.collections.find((c: any) => c.id === -2)
    if (!fav || fav.count === 0) setActiveCollection(-4)
  }
  showToast(ok ? '已收藏' : '已取消收藏')
}

// 搜索框输入：同步关键字并防抖触发搜索
function onSearchInput(value: string) {
  locateRequest++
  setSearch(value)
  debounceSearch()
}

function clearSearch() {
  locateRequest++
  document.getElementById('search')?.focus()
  setSearch('')
  search()
}

let searchTimer: ReturnType<typeof setTimeout>
function debounceSearch() {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => search(), 300)
}

// Naive Modal 通过打开前的焦点恢复菜单按钮，遮罩不会关闭页面。
function openPanel(panel: 'settings' | 'plugins') {
  if (activePanel.value) return
  ctx.hide()
  document.getElementById('title-more')?.focus()
  dragCounter = 0
  dragOver.value = false
  activePanel.value = panel
}

async function openProjectPage() {
  const opened = await api('open_project_page').catch(() => false)
  if (!opened) showToast('无法打开 GitHub 项目页')
}
function toggleSidebar(event: MouseEvent) {
  const button = event.currentTarget as HTMLButtonElement
  if (!sidebarCollapsed.value && document.activeElement?.closest('#tree')) button.focus()
  sidebarCollapsed.value = !sidebarCollapsed.value
}

function toggleSort() {
  if (movePending.value) return
  sortEnabled.value = !sortEnabled.value
  moveAnnouncement.value = ''
  if (sortEnabled.value) drag.enable()
  else {
    cancelGridDrag('sort-off')
    // 关闭整理以 clearSelection 为最终结果（框选会话不再回滚起手快照）
    endMarquee(false)
    drag.disable()
    clearSelection()
  }
}

const { visible: importVisible, pending: importPending, makeGroup: importMakeGroup, open: openImport, close: closeImport, importLocal, importFolder, importClipboard } = useImportMenu(onImportDone)

function showImportMenu() {
  openImport()
}

function onImportDone() {
  void updateAnimationIndex(true)
  search()
  refreshTags()
  refreshCollections()
}

const syncRun = useSyncOverlay(onSyncDone)
provide(pluginSyncKey, { connections: connectionState, run: syncRun })

const hasSyncStatus = computed(() => syncRun.busy.value || !!syncRun.view.doneTitle)
const showSyncPanel = computed(() => canSyncManually.value || hasSyncStatus.value || !!connectionState.failure.value)

// 同一插件只占一个菜单位置，面板内保留原有贡献顺序和调用身份。
const toolPanels = computed(() => {
  const groups = new Map<string, typeof extensionTools.value>()
  for (const row of extensionTools.value) {
    const key = `panel:${row.plugin.id}`
    const rows = groups.get(key)
    if (rows) rows.push(row)
    else groups.set(key, [row])
  }
  const panels = Array.from(groups, ([key, rows]) => {
    const plugin = rows[0]!.plugin
    const name = plugin.label?.trim() || plugin.id
    return { key, rows, id: plugin.id, label: name.endsWith('面板') ? name : `${name}面板` }
  })
  return panels.map(panel => ({ ...panel, label: panel.label === '同步面板' || panels.some(other => other !== panel && other.label === panel.label)
    ? `${panel.label}（${panel.id}）` : panel.label }))
})
const currentToolPanel = computed(() => toolPanels.value.find(panel => panel.key === menuPanel.value))
const menuPanelTitle = computed(() => menuPanel.value === 'sync_panel' ? '同步面板' : currentToolPanel.value?.label ?? '扩展面板')

// 切换到后续弹窗之前关闭入口面板，执行时复核当前可用动作。
function runPanelAction(key: string) {
  const sync = menuPanel.value === 'sync_panel'
  if (!sync && !currentToolPanel.value?.rows.some(row => row.key === key)) return
  menuPanel.value = null
  if (!sync) void extensionMenu.value?.activate(key)
  else if (key === 'retry') void connectionState.refreshAll()
  else if (key === 'status') syncRun.reopen()
  else if ((key === 'push' || key === 'pull') && canSyncManually.value) void syncRun.start(key, connectionState.targets.value)
}

// 菜单打开时由 NDropdown 接管键盘事件，卡片不抢占 Enter 或 Space。
function onCardKeydown(event: KeyboardEvent, meme: Meme) {
  if (ctx.visible.value || event.defaultPrevented) return
  event.preventDefault()
  onCardClick(meme, false)
}

// 显式进入扩展搜索，普通关键词输入和防抖搜索不调用插件。
function openTextProviderSearch() {
  if (!textSearchAvailable.value || !searchProviders.value.length || interactionBusy.value) return
  searchProviderDialog.value?.open(state.searchQuery)
}

async function copyProviderResult(id: number, name: string) {
  const ok = await copyMeme(id).catch(() => false)
  if (!windowUnmounted) showToast(ok ? `${name} 已复制` : '复制失败')
}

function onSyncDone() {
  void updateAnimationIndex(true)
  refreshViewport()
  refreshTags()
  refreshCollections()
}

// 启动与手动入口共享在途扫描，结算后允许发起下一次。
function requestRescan(): Promise<boolean> {
  return rescanRequest ??= api('rescan_cache')
    .then(result => result === true, () => false)
    .finally(() => { rescanRequest = null })
}

async function rescanCache() {
  if (windowUnmounted || rescanPending.value) return
  rescanPending.value = true
  try {
    const scanned = await requestRescan()
    if (windowUnmounted) return
    if (scanned !== true) {
      showToast('重新扫描失败，请重试')
      return
    }
    void updateAnimationIndex(true)
    const refreshed = await Promise.allSettled([refreshViewport(), refreshCollections(), refreshTags()])
    if (windowUnmounted) return
    const complete = refreshed.every(result => result.status === 'fulfilled' && result.value !== false)
    showToast(complete ? '重新扫描完成' : '扫描已完成，图库刷新失败，请重试')
  } catch {
    if (!windowUnmounted) showToast('重新扫描失败，请重试')
  } finally {
    if (!windowUnmounted) rescanPending.value = false
  }
}

// 标题栏「更多」菜单：同步 / 维护 / 应用三类，非同类之间以分割线分隔
const titleMenuOptions = computed<DropdownMixedOption[]>(() => [
  { label: '导入表情包', key: 'import', icon: () => h(ImagePlus, { size: 16 }) },
  ...(toolPanels.value.length ? [{ label: '扩展工具', key: 'extension-tools', icon: () => h(Puzzle, { size: 16 }),
    children: toolPanels.value.map(({ key, label }) => ({ key, label })),
  }] : []),
  ...(menuTasks.size ? [{ label: '扩展任务', key: 'extension-tasks' }] : []),
  ...(showSyncPanel.value ? [
    { label: '同步面板', key: 'sync_panel', icon: () => h(Cloud, { size: 16 }) },
    { type: 'divider' as const, key: 'menu-divider-sync' },
  ] : []),
  { label: rescanPending.value ? '正在扫描…' : '重新扫描', key: 'rescan', disabled: rescanPending.value, icon: () => h(RefreshCw, { size: 16 }) },
  { type: 'divider', key: 'menu-divider-rescan' },
  { label: '插件', key: 'plugins', icon: () => h(Puzzle, { size: 16 }) },
  { label: '设置', key: 'settings', icon: () => h(Settings, { size: 16 }) },
])

function onTitleMenuSelect(key: string | number) {
  titleMenuOpen.value = false
  const action = String(key)
  if (action === 'sync_panel' || action.startsWith('panel:')) {
    const panel = toolPanels.value.find(item => item.key === action)
    if (!panel && !(action === 'sync_panel' && showSyncPanel.value)) return
    document.getElementById('title-more')?.focus()
    const only = panel?.rows.length === 1 ? panel.rows[0] : undefined
    if (only?.contribution.view) void extensionMenu.value?.activate(only.key)
    else menuPanel.value = action
  }
  else if (action === 'rescan') rescanCache()
  else if (action === 'import') showImportMenu()
  else if (action === 'plugins' || action === 'settings') openPanel(action)
  else if (action === 'extension-tasks') {
    document.getElementById('title-more')?.focus()
    extensionMenu.value?.openTasks()
  }
}

function closeTitleMenuOnEscape(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !titleMenuOpen.value || modalOpen) return
  event.preventDefault()
  event.stopPropagation()
  titleMenuOpen.value = false
  document.getElementById('title-more')?.focus()
}

// 保留系统任务栏入口，失败时让用户在原窗口重试。
async function minimizeWindow() {
  const ok = await api('minimize_window').catch(() => false)
  if (!ok && !windowUnmounted) showToast('窗口最小化失败，请重试')
}

function hideWindow() {
  api('hide_window')
}

// 窗外松键可能没有 mouseup，新按下即使落在搜索框也应结束旧拖动。
function resetWindowDragOnPress(e: MouseEvent) {
  if (e.button === 0) windowDrag = null
}

// WebView2 原生标题栏直接接收按下，只有送达页面的手势才需要探测回退。
async function onTitlebarMouseDown(e: MouseEvent) {
  if (e.button !== 0) return
  if ((e.target as HTMLElement).closest('button, .title-btn, .icon-btn, #search-wrap, .logo, [role="button"]')) return
  e.preventDefault()
  const session = { sx: e.screenX, sy: e.screenY, x: e.screenX, y: e.screenY, pending: true, released: false }
  windowDrag = session
  let fallback = false
  try {
    fallback = await api('start_window_drag', 1, e.screenX, e.screenY) === false
  } catch (_) {}
  if (windowDrag !== session) return
  if (!fallback) {
    windowDrag = null
    return
  }
  session.pending = false
  void flushWindowMove()
}

// 同时只发送一次位移，等待期间合并到最新屏幕位置。
async function flushWindowMove() {
  if (movingWindow) return
  movingWindow = true
  try {
    while (windowDrag && !windowDrag.pending) {
      const session = windowDrag
      const dx = session.x - session.sx
      const dy = session.y - session.sy
      if (!dx && !dy) {
        if (session.released) windowDrag = null
        break
      }
      session.sx = session.x
      session.sy = session.y
      try {
        await api('move_window', dx, dy)
      } catch {
        if (windowDrag === session) windowDrag = null
      }
    }
  } finally {
    movingWindow = false
  }
}

// 跨出窗口后可能收不到 mouseup，按键状态也要核对。
function onWindowMouseMove(e: MouseEvent) {
  if (!windowDrag || windowDrag.released) return
  if (!(e.buttons & 1)) {
    windowDrag = null
    return
  }
  windowDrag.x = e.screenX
  windowDrag.y = e.screenY
  if (!windowDrag.pending) void flushWindowMove()
}

// 回退移动只排空已收到的位移，尚未完成的原生探测直接作废。
function onWindowMouseUp(e: MouseEvent) {
  if (e.button !== 0 || !windowDrag) return
  if (windowDrag.pending) windowDrag = null
  else {
    windowDrag.released = true
    void flushWindowMove()
  }
}

// 工具栏和右键菜单共用同一视图标识。
function currentView() {
  const id = state.activeCollection
  return id === -4 ? 'uncategorized' : id === -3 ? 'recent' : id === -2 ? 'favorites' : id && id > 0 ? 'collection' : 'all'
}

// 打开菜单时固定右键目标，后续选择变化不改变本次操作。
function onMemeRightClick(e: MouseEvent | KeyboardEvent, meme: Meme) {
  if (!('clientX' in e) && !searchProviders.value.length) return
  e.preventDefault()
  e.stopPropagation()
  const target = { collectionId: state.activeCollection, queryGen: state.queryGen, browseKey: browseKey.value }
  const bounds = (e.currentTarget as HTMLElement).getBoundingClientRect()
  const posX = 'clientX' in e ? e.clientX : bounds.left + 8
  const posY = 'clientY' in e ? e.clientY : bounds.top + 8
  const items: MenuItem[] = [
    { action: 'rename', label: '重命名' },
    { action: 'favorite', label: meme.favorited ? '取消收藏' : '收藏' },
    { action: 'image-info', label: '图片信息' },
  ]
  if (searchProviders.value.length) items.push({ action: 'search-by-image', label: '以图搜图', disabled: interactionBusy.value })
  if (sortEnabled.value && canReorder() && state.selectedIds.size === 1 && state.selectedIds.has(meme.id)) {
    items.unshift(
      { action: 'move-previous', label: '前移一位', disabled: !canMoveSelected(-1) },
      { action: 'move-next', label: '后移一位', disabled: !canMoveSelected(1) },
    )
  }
  if (state.activeCollection && state.activeCollection > 0) {
    items.push({ action: 'remove-collection', label: '移出该分组' })
  }
  if (state.activeCollection === -3) {
    items.push({ action: 'remove-recent', label: '从最近使用中删除' })
  }
  const memeIds = state.selectedIds.has(meme.id) ? [...state.selectedIds] : [meme.id]
  const matches = contextMenuExtensions.value.filter(row =>
    acceptsContextMenuArguments(row.action?.['input_schema'], target.collectionId, memeIds)
    && matchesWhen(row.contribution.when, {
      view: currentView(), selectionCount: memeIds.length, searchActive: Boolean(state.searchQuery.trim() || state.activeTags.size),
    }))
  if (matches.length) {
    items.push({ action: 'divider-extensions', label: '', divider: true })
    for (const row of matches) items.push({ action: row.key, label: row.contribution.label, disabled: menuInvocations.has(row.key) })
  }
  items.push({ action: 'delete', label: target.collectionId && target.collectionId > 0 ? '从当前分组删除' : '从全库删除', danger: true })
  ctx.show(items, { ...target, memeIds, extensionRevision: extensions.revision.value, memeId: meme.id, filename: meme.filename, memeName: meme.name, favorited: meme.favorited }, posX, posY)
}

// 只有顶层分组支持手动新建子分组。
function onFolderRightClick(e: MouseEvent, folderId: number, folderName: string) {
  e.preventDefault()
  e.stopPropagation()
  const posX = e.clientX
  const posY = e.clientY
  const items: MenuItem[] = [{ action: 'rename-collection', label: '重命名' }]
  if (folderId === -3) {
    items.push({ action: 'clear-recent', label: '清空最近使用', danger: true })
  } else if (folderId > 0) {
    if (state.collections.some(group => group.id === folderId)) {
      items.push({ action: 'new-subcollection', label: '新建子分组' })
    }
    items.push({ action: 'delete-collection', label: '删除', danger: true })
  }
  ctx.show(items, { folderId, folderName, isFolder: true }, posX, posY)
}

// 空白区菜单始终创建顶层分组，键盘打开时靠近分组树左上角。
function onSidebarContext(event: MouseEvent | KeyboardEvent) {
  const bounds = (event.currentTarget as HTMLElement).getBoundingClientRect()
  const x = 'clientX' in event ? event.clientX : bounds.left + 8
  const y = 'clientY' in event ? event.clientY : bounds.top + 8
  ctx.show([{ action: 'new-collection', label: '新建分组' }], {}, x, y)
}

// 弹窗确认真实文件预览后，刷新受影响的分组和图库视图。
async function deleteFolder(id: number) {
  const trail = collectionTrail(id)
  const node = trail.at(-1)
  if (id <= 0 || !node) return
  const path = trail.map(item => item.name).join('/')
  const choice = await confirmDialog.value?.openFolder(id, path)
  if (!choice || windowUnmounted) return
  const refreshed = await refreshCollections().catch(() => false)
  if (windowUnmounted) return
  if (findCollectionNode([node], state.activeCollection)) {
    // 按侧栏顺序切换，列表刷新失败时也不能重新选中已删除的顶层分组。
    state.activeCollection = customCollections.value.find(group => group.id !== id)?.id ?? null
    await search()
  } else {
    await refreshViewport()
  }
  if (choice === 'permanent') await refreshTags().catch(() => false)
  if (!refreshed) message.warning('分组已删除，请重新扫描以刷新分组列表')
}

// 复核贡献身份，任务与更多菜单共用启动保护和进度记录。
async function invokeContextExtensionAction(key: string, trigger: MenuTrigger) {
  const row = contextMenuExtensions.value.find(item => item.key === key)
  const ids = trigger.memeIds ?? (trigger.memeId ? [trigger.memeId] : [])
  const collectionId = trigger.collectionId ?? null
  if (!row?.action || trigger.extensionRevision !== extensions.revision.value
    || !ids.length || !acceptsContextMenuArguments(row.action['input_schema'], collectionId, ids)) {
    showToast('扩展已变化，请重新打开右键菜单')
    return
  }
  if (menuInvocations.has(key)) return
  menuInvocations.add(key)
  const generation = row.plugin.generation
  const label = row.contribution.label
  try {
    const body: InvokeBody = { action: row.action.id, arguments: buildContextMenuArguments(row.action['input_schema'], ids, collectionId) }
    if (typeof generation === 'number') body.expected_generation = generation
    const invoke = () => extensionRequest(extensionPath(row.plugin.id) + '/invoke', body).then(response => response['result'])
    if (row.action.execution === 'task') {
      if (row.action.background === true && typeof generation === 'number') {
        await rememberBackgroundStart(invoke, row.plugin.id, row.action.id, label, generation)
      } else rememberMenuTask(await invoke(), row.plugin.id, row.action.id, label, generation)
      showToast(`已启动：${label}，可在「更多 → 扩展任务」查看`)
    } else {
      await invoke()
      showToast(`已完成：${label}`)
    }
  } catch (error) {
    showToast(`${label} 失败：${error instanceof Error ? error.message : String(error)}，请重试`)
  } finally { menuInvocations.delete(key) }
}

async function onCtxAction(action: string) {
  ctx.hide()
  const t = ctx.trigger.value
  if (action.startsWith('extension:')) return invokeContextExtensionAction(action, t)
  if (action === 'search-by-image') {
    if (t.extensionRevision !== extensions.revision.value || !searchProviders.value.length || interactionBusy.value
      || !t.memeId || t.queryGen !== state.queryGen || t.browseKey !== browseKey.value) return
    searchProviderDialog.value?.open('', t.memeId, t.memeName)
    return
  }
  // 触发上下文可选字段统一窄化，避免把 undefined 传入桥接参数
  const memeId = t.memeId ?? 0
  const memeName = t.memeName ?? ''
  const folderId = t.folderId ?? 0
  const folderName = t.folderName ?? ''
  switch (action) {
    case 'new-collection': {
      const name = await inputDialog.value?.open('新建分组', '', '输入分组名称')
      if (!name?.trim()) break
      const result = await api('set_collection_members_new', name.trim(), []) as { ok?: boolean; id?: number; error?: string } | null
      if (result?.ok && typeof result.id === 'number') {
        await refreshCollections()
        setActiveCollection(result.id)
      } else {
        showToast(result?.error || '新建分组失败')
      }
      break
    }
    case 'move-previous':
    case 'move-next': {
      if (state.selectedIds.has(memeId)) await moveSelected(action === 'move-previous' ? -1 : 1)
      break
    }
    case 'rename': {
      const name = await inputDialog.value?.open('重命名', memeName)
      if (name && name !== memeName) { await api('rename_meme', memeId, name); refreshViewport() }
      break
    }
    case 'favorite': {
      const ok = await api('toggle_favorite', memeId)
      if (ok !== null) {
        await refreshCollections()
        if (!ok && state.activeCollection === -2) {
          const fav = state.collections.find((c: any) => c.id === -2)
          if (!fav || fav.count === 0) setActiveCollection(-4)
        }
        refreshViewport()
      }
      break
    }
    case 'image-info': {
      void imageInfo.value?.open(memeId)
      break
    }
    case 'new-subcollection': {
      if (folderId <= 0) break
      const name = await inputDialog.value?.open('新建子分组', '', '输入子分组名称')
      if (!name?.trim()) break
      const result = await api('create_subcollection', name.trim(), folderId) as { ok?: boolean; error?: string } | null
      if (result?.ok) await refreshCollections()
      else showToast(result?.error || '新建子分组失败')
      break
    }
    case 'remove-collection': {
      const removedFrom = state.activeCollection
      const ok = await api('remove_from_collection', memeId, removedFrom)
      if (ok) {
        // 从子分组移除时加回上层大分组
        const parent = findParentCollection(state.collections, removedFrom)
        if (parent) await api('add_to_existing_collection', memeId, parent.id)
        await refreshCollections()
        // 递归查找分组节点（子分组不在顶层），据此判断是否清空后再删
        const c = findCollectionNode(state.collections, removedFrom)
        if (!c || c.count === 0) {
          if (removedFrom !== null && removedFrom > 0) await api('delete_collection', removedFrom)
          setActiveCollection(parent ? parent.id : -4)
        }
        search()
      }
      break
    }
    case 'remove-recent': {
      await api('remove_from_recent', memeId)
      search()
      break
    }
    case 'delete': {
      if (t.collectionId === state.activeCollection && t.queryGen === state.queryGen && t.browseKey === browseKey.value) {
        await deleteMemes([memeId], t.collectionId, false)
      }
      break
    }
    case 'rename-collection': {
      const name = await inputDialog.value?.open('重命名分组', folderName)
      if (name && name !== folderName) { await api('rename_collection', folderId, name); refreshCollections() }
      break
    }
    case 'delete-collection':
    case 'delete-folder': {
      await deleteFolder(folderId)
      break
    }
    case 'clear-recent': {
      if (await confirmAsk('清空最近使用', '确定清空最近使用记录吗？')) {
        await api('clear_recent')
        search()
      }
      break
    }
    default:
      showToast(`${action} 功能开发中`)
  }
}

// 先移除已消失的筛选标签，再按当前搜索条件重取可见图片。
async function refreshImageInfo() {
  const tagsUpdated = await refreshTags().catch(() => false)
  if (windowUnmounted) return
  if (tagsUpdated) {
    for (const tag of state.activeTags) if (!state.allTags.includes(tag)) state.activeTags.delete(tag)
  }
  const updated = await refreshViewport().catch(() => false)
  if (!windowUnmounted) showToast(tagsUpdated && (updated || !state.loadError) ? '图片信息已保存' : '图片信息已保存，请刷新图库')
}

// 全选及手选都使用当前查询已选中的完整 ID 集合。
function batchDelete() {
  return deleteMemes([...state.selectedIds], state.activeCollection, true)
}

// 删除失败时保留恢复指引，供用户主动关闭。
function deletionError(text: string) {
  message.error(text, { duration: 0, closable: true })
}

let deleting = false
// 等待预览和确认时绑定原查询、分组与选择，绝不将分组失败转为全库删除。
async function deleteMemes(ids: number[], collectionId: number | null, batch: boolean) {
  if (deleting || selectingAll.value || gridActionBusy.value || !ids.length || ids.some(id => id <= 0)) return
  const gen = state.queryGen
  const view = browseKey.value
  const selected = new Set(ids)
  const current = () => !windowUnmounted && state.queryGen === gen && browseKey.value === view
    && state.activeCollection === collectionId && (!batch || sameSelection(selected, state.selectedIds))
  const grouped = collectionId !== null && collectionId > 0
  const groupPath = () => grouped ? collectionTrail(collectionId).map(item => item.name).join('/') : ''
  const path = groupPath()
  if (grouped && !path) return deletionError('找不到当前分组，请刷新后重试')
  deleting = true
  let deleted = ids.length
  try {
    if (grouped) {
      if (!await confirmAsk('从当前分组删除', `从「${path}」删除 ${ids.length} 个表情包？其他分组仍在使用的原图会保留。仅存放在当前分组且没有其他引用的原图将永久删除。`)) return
      if (!current() || groupPath() !== path) return deletionError('分组或选择已变化，请重新确认')
      if (await api('delete_collection_memes', collectionId, ids) !== true) return deletionError('从当前分组删除失败，请刷新后重试')
    } else {
      const paths = await api('get_meme_collection_paths', ids)
      if (!current()) return
      if (!paths) return deletionError('无法查询受影响的分组，请重试')
      if (!await confirmAsk('从全库永久删除', `将从整个图库和所有分组删除 ${ids.length} 个表情包及其原图。此操作无法撤销。`, paths)) return
      if (!current()) return deletionError('视图或选择已变化，请重新确认')
      const result = await api('delete_memes_confirmed', ids, [...paths]) as { ok?: boolean; deleted?: number; changed?: boolean } | null
      if (result?.changed) return deletionError('删除范围已变化，请重新确认')
      if (!result?.ok || !result.deleted) return deletionError('删除失败，请刷新后重试')
      deleted = result.deleted
    }
  } catch {
    if (!windowUnmounted) deletionError('删除失败，请刷新后重试')
    return
  } finally {
    deleting = false
  }
  if (windowUnmounted) return
  showToast(deleted ? `已${grouped ? '从当前分组' : '从全库'}删除 ${deleted} 个表情包` : '没有删除任何表情包')
  await Promise.allSettled([refreshViewport(!current()), refreshCollections(), refreshTags()])
}

// 全选：按当前查询全量选择（仅取 id 集合，失败不改动现有选择）
async function selectAllResults() {
  if (state.total === 0 || selectingAll.value) return
  selectingAll.value = true
  const ok = await selectAll().finally(() => { selectingAll.value = false })
  if (ok) showToast(`已全选 ${state.selectedIds.size} 项`)
  else showToast('全选失败，请重试')
}

// 在 collections 树中查找 target 的父分组
function findParentCollection(items: any[], target: number | null): any | null {
  for (const c of items) {
    if (c.children) {
      for (const ch of c.children) {
        if (ch.id === target) return c
      }
      const r = findParentCollection(c.children, target)
      if (r) return r
    }
  }
  return null
}

// 递归查找分组节点（含子分组）
function findCollectionNode(items: any[], target: number | null): any | null {
  for (const c of items) {
    if (c.id === target) return c
    if (c.children && c.children.length) {
      const r = findCollectionNode(c.children, target)
      if (r) return r
    }
  }
  return null
}

const hoverTimers = new Map<number, ReturnType<typeof setTimeout>>()

// 与原始实现一致：auto_play_gif && !hover_to_play 时网格直接播原图；
// hover_to_play 开启时显示缩略图，悬停切原图
function memeSrc(meme: Meme): string {
  if (meme.is_animated && meme.auto_play_gif && !meme.hover_to_play) {
    return `/api/original/${meme.id}/${encodeURIComponent(meme.filename)}`
  }
  return `/api/thumb/${meme.id}/${encodeURIComponent(meme.filename)}`
}

function onCardMouseEnter(meme: Meme) {
  if (!meme.is_animated || !meme.hover_to_play) return
  const timer = setTimeout(() => {
    const img = document.querySelector(`.meme-card[data-meme-id="${meme.id}"] img`) as HTMLImageElement
    if (img) { img.dataset['thumb'] = img.src; img.src = `/api/original/${meme.id}/${encodeURIComponent(meme.filename)}` }
  }, 150)
  hoverTimers.set(meme.id, timer)
}

function onCardMouseLeave(meme: Meme) {
  const timer = hoverTimers.get(meme.id)
  if (timer) { clearTimeout(timer); hoverTimers.delete(meme.id) }
  if (!meme.is_animated || !meme.hover_to_play) return
  const img = document.querySelector(`.meme-card[data-meme-id="${meme.id}"] img`) as HTMLImageElement
  const thumb = img?.dataset['thumb']
  if (img && thumb) img.src = thumb
}

let nativeDragStart: { x: number; y: number; memeId: number } | null = null
let ignoreClick = false

function onCardPointerDown(e: PointerEvent, meme: Meme, card: HTMLElement) {
  ignoreClick = false
  // 整理模式接管指针：只从当前挂载且已加载的真卡发起（源行卸载由独立预览承担）
  if (sortEnabled.value) {
    if (drag.dragState.saving || marqueeSession || movePending.value) return
    if (e.button !== 0 || e.isPrimary === false) return
    const slotIndex = Number(card.dataset['slotIndex'])
    const record = Number.isInteger(slotIndex) ? state.slots[slotIndex] : undefined
    if (!record || record.id !== meme.id) return
    clearCardMoves()
    const rect = card.getBoundingClientRect()
    copyToGroup.value = e.ctrlKey
    drag.onPointerDown(toPointerSample(e), meme.id, {
      slot: slotIndex,
      width: card.offsetWidth || rect.width,
      height: card.offsetHeight || rect.height,
      rect: { left: rect.left, top: rect.top, width: rect.width, height: rect.height },
    })
    return
  }
  if (e.button !== 0) return
  nativeDragStart = { x: e.clientX, y: e.clientY, memeId: meme.id }
}

function onDocPointerMove(e: PointerEvent) {
  if (marqueeSession) { onMarqueePointerMove(e); return }
  if (drag.dragState.memeId != null) {
    if (drag.dragState.saving) return
    if (e.isPrimary !== false) copyToGroup.value = e.ctrlKey
    drag.onPointerMove(toPointerSample(e))
    return
  }
  if (!nativeDragStart || sortEnabled.value) return
  const dist = Math.hypot(e.clientX - nativeDragStart.x, e.clientY - nativeDragStart.y)
  if (dist > 8) {
    const id = nativeDragStart.memeId
    nativeDragStart = null
    // 原生拖拽进行中置标志，回拖到窗口视为取消（不触发 drop 导入）
    nativeDragActive = true
    startNativeDrag(id).then((ok) => {
      nativeDragActive = false
      ignoreClick = true
      if (!ok) showToast('拖拽失败：本地文件不存在')
    }).catch(() => { nativeDragActive = false })
  }
}

async function onDocPointerUp(e: PointerEvent) {
  if (marqueeSession) { onMarqueePointerUp(e); return }
  if (drag.dragState.saving) return
  if (drag.dragState.memeId != null) {
    let result: DragDropResult = { active: false, cancelled: false, failed: false, contextLive: true }
    try {
      result = await drag.onPointerUp(toPointerSample(e))
    } catch (_) {
      // 引擎结算异常：清掉手势状态，避免会话/门禁悬挂
      drag.cancel('up-error')
    }
    if (result.active) ignoreClick = true
    if (result.collectionDrop) return transferToGroup(result.collectionDrop, e.ctrlKey)
    // 保存期间被取消：仅当原会话上下文仍有效时才按数据库重同步（旧代次不 search、不清空新查询）
    if (result.cancelled && !result.failed && result.contextLive && !windowUnmounted) void search()
    // 成功/取消结束都补一次视口请求，触发数据层缓存命中裁剪恢复预算
    restoreViewportBudget()
    return
  }
  nativeDragStart = null
}

function onDocPointerCancel(event: Event) {
  windowDrag = null
  if (event.type === 'pointercancel') {
    const id = (event as PointerEvent).pointerId
    if (marqueeSession && marqueeSession.pointerId !== id) return
    if (drag.dragState.memeId !== null && drag.dragState.pointerId !== id) return
  }
  if (marqueeSession) cancelMarquee('pointer-cancel')
  if (drag.dragState.memeId != null || drag.dragState.saving) cancelGridDrag('pointer-cancel')
  nativeDragStart = null
}

function onVisibilityChange() {
  if (!document.hidden) return
  windowDrag = null
  if (marqueeSession) cancelMarquee('visibility')
  if (drag.dragState.memeId != null || drag.dragState.saving) cancelGridDrag('visibility')
}

// 页面内图片的默认 HTML5 拖拽会与整理/原生文件拖拽竞争：网格内图片的 dragstart 一律阻止
function onDocDragStart(e: DragEvent) {
  const target = e.target as HTMLElement | null
  if (target && typeof target.closest === 'function' && target.closest('#meme-grid img, .meme-card img')) e.preventDefault()
}

function onDragEnter(e: DragEvent) {
  e.preventDefault()
  if (nativeDragActive || floatingDragActive || activePanel.value || extensionToolOpen.value) return
  dragCounter++
  dragOver.value = true
}

function onDragOver(e: DragEvent) {
  e.preventDefault()
  if (nativeDragActive) return
}

function onDragLeave(e: DragEvent) {
  e.preventDefault()
  if (nativeDragActive || floatingDragActive || activePanel.value || extensionToolOpen.value) return
  dragCounter--
  if (dragCounter <= 0) { dragCounter = 0; dragOver.value = false }
}

async function onDrop(e: DragEvent) {
  e.preventDefault()
  dragCounter = 0
  dragOver.value = false
  if (nativeDragActive || floatingDragActive || activePanel.value || extensionToolOpen.value) return
  const dt = e.dataTransfer
  if (!dt) return
  let uri = ''
  let file: File | null = null
  if (!uri) { try { uri = dt.getData('text/uri-list') || '' } catch (_) {} }
  if (!uri) { try { uri = dt.getData('text/plain') || '' } catch (_) {} }
  uri = uri.trim()
  if (!uri) {
    try {
      if (dt.items?.length) {
        for (let i = 0; i < dt.items.length; i++) {
          const item = dt.items[i]
          if (!item) continue
          if (item.kind === 'string' && item.type === 'text/html') {
            const html = await new Promise<string>(res => item.getAsString(res))
            if (!html) continue
            const text = html.replace(/<[^>]+>/g, '').trim()
            if (text.startsWith('file://')) { uri = text; break }
          }
        }
      }
    } catch (_) {}
  }
  if (!uri) { try { const picked = dt.files?.[0]; if (picked) file = picked } catch (_) {} }
  if (!uri && !file) {
    try {
      if (dt.items?.length) {
        for (let i = 0; i < dt.items.length; i++) {
          const it = dt.items[i]
          if (!it) continue
          if (it.kind === 'file') { file = it.getAsFile(); if (file) break }
        }
      }
    } catch (_) {}
  }
  if (uri) {
    try {
      const r = (await api('download_original_image', uri)) as { ok?: boolean; error?: string } | null
      if (r?.ok) { showToast('导入成功'); onImportDone(); return }
      showToast(r?.error || '导入失败')
      return
    } catch (_) {
      showToast('导入失败')
      return
    }
  }
  if (file) {
    let b64: string
    try {
      b64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => {
          const raw = typeof reader.result === 'string' ? reader.result : ''
          resolve(raw.split(',')[1] ?? '')
        }
        reader.onerror = () => reject(reader.error)
        reader.readAsDataURL(file!)
      })
    } catch (_) {
      showToast('导入失败：无法读取文件')
      return
    }
    try {
      const res = await fetch('/api/upload/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ files: [{ name: file.name, data: b64 }] }) })
      if (res.ok) { showToast('导入成功'); onImportDone() }
      else { showToast('导入失败：服务器返回错误') }
    } catch (_) {
      showToast('导入失败：网络或服务异常')
    }
    return
  }
  showToast('未识别到可导入的内容')
}

// Naive UI 将弹层传送到 body，关闭后可能保留空容器。
let modalOpen = false
let modalObserver: MutationObserver | undefined
let syncingModal = false
let modalRetry: ReturnType<typeof setTimeout> | undefined
// 只处理弹窗节点的增删，跳过图库虚拟行和进度文本更新。
function modalChanged(record: MutationRecord) {
  if (record.target === document.body || (record.target instanceof Element && record.target.matches('dialog'))) return true
  for (const nodes of [record.addedNodes, record.removedNodes]) {
    for (const node of nodes) {
      if (node instanceof Element && node.matches('.n-modal-mask, .n-modal-container, dialog')) return true
    }
  }
  return false
}

function syncModalState(force = false) {
  const opened = !windowUnmounted && !!(galleryOpen.value || activePanel.value || importVisible.value || extensionToolOpen.value || document.querySelector('.n-modal-mask, dialog[open]'))
  if (!force && modalOpen === opened) return
  modalOpen = opened
  void publishModalState()
}

// 立即发送首次变化，等待期间合并到最新状态，通信失败时只重试当前状态。
async function publishModalState(attempt = 0) {
  if (syncingModal) return
  clearTimeout(modalRetry)
  syncingModal = true
  const opened = modalOpen
  try {
    await api('set_modal_open', opened)
  } catch {
    if (!windowUnmounted && opened === modalOpen && attempt < 3) {
      modalRetry = setTimeout(() => void publishModalState(attempt + 1), 200 * (attempt + 1))
    } else if (!windowUnmounted && opened === modalOpen) console.warn('弹窗快捷键状态同步失败')
  } finally {
    syncingModal = false
    if (opened !== modalOpen) void publishModalState()
  }
}

// 设置等主面板在挂载遮罩之前就暂停热键，退场期间仍由遮罩保护。
watch([galleryOpen, activePanel, importVisible, extensionToolOpen], () => syncModalState(), { flush: 'sync' })

// ESC：右键菜单 → 活动框选/排序手势 → 整理模式 → 隐藏窗口。
function onDocKeydown(e: KeyboardEvent) {
  if (modalOpen || activePanel.value || importVisible.value || extensionToolOpen.value || e.defaultPrevented) return
  if (ctx.visible.value) {
    if (e.key === 'Escape' && !e.repeat) ctx.hide()
    return
  }
  if (sortEnabled.value && e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')
    && e.target instanceof Element && e.target.closest('#grid-wrap')) {
    e.preventDefault()
    void moveSelected(e.key === 'ArrowUp' ? -1 : 1)
    return
  }
  if (e.key !== 'Escape' || e.repeat) return
  if (marqueeSession) { cancelMarquee('esc'); return }
  if (drag.dragState.active || drag.dragState.saving) { cancelGridDrag('esc'); return }
  if (sortEnabled.value) { toggleSort(); return }
  hideWindow()
}

onMounted(() => {
  modalObserver = new MutationObserver(records => {
    if (records.some(modalChanged)) syncModalState()
  })
  modalObserver.observe(document.body, { childList: true, subtree: true, attributeFilter: ['open'] })
  document.addEventListener('dragstart', onDocDragStart)
  document.addEventListener('dragenter', onDragEnter)
  document.addEventListener('dragover', onDragOver)
  document.addEventListener('dragleave', onDragLeave)
  document.addEventListener('drop', onDrop)
  document.addEventListener('mousedown', resetWindowDragOnPress, true)
  document.addEventListener('mousemove', onWindowMouseMove)
  document.addEventListener('mouseup', onWindowMouseUp)
  document.addEventListener('pointermove', onDocPointerMove)
  document.addEventListener('pointerup', onDocPointerUp)
  document.addEventListener('pointercancel', onDocPointerCancel)
  // 旧 WebView 无 PointerEvent 时的框选 mouse 回退（有 PointerEvent 时不会启动）
  document.addEventListener('mousemove', onMarqueeMouseMove)
  document.addEventListener('mouseup', onMarqueeMouseUp)
  document.addEventListener('keydown', onDocKeydown)
  document.addEventListener('keydown', onDragModifier, true)
  document.addEventListener('keyup', onDragModifier, true)
  document.addEventListener('keydown', closeTitleMenuOnEscape, true)
  document.addEventListener('visibilitychange', onVisibilityChange)
  window.addEventListener('blur', onDocPointerCancel)
  // 框选/拖拽丢失指针捕获即取消（正常释放时状态已复位）
  gridWrapRef.value?.addEventListener('lostpointercapture', onGridLostPointerCapture)
  // 虚拟化前提：ResizeObserver + 元素滚动方法；缺失时显示不可用提示，不静默挂库
  const wrap = gridWrapRef.value
  const hasScrollMethods = !!wrap && typeof wrap.scrollTo === 'function' && typeof wrap.scrollBy === 'function'
  virtualReady.value = typeof ResizeObserver !== 'undefined' && hasScrollMethods
  if (virtualReady.value && wrap) {
    gridResizeObserver = new ResizeObserver(refreshLayout)
    gridResizeObserver.observe(wrap)
    observeFolderGrid()
    refreshLayout()
    requestVisibleRange()
    syncBackToTopVisibility()
  }
})

// folder 头块高度变化（分组切换/子分组增删）时重测 startMargin
function observeFolderGrid() {
  folderResizeObserver?.disconnect()
  const folder = folderGridRef.value
  if (!virtualReady.value || !folder || typeof ResizeObserver === 'undefined') return
  // 头块已在此帧换列，立即测量才能在绘制前保留正确的表情行。
  if (!folderResizeObserver) folderResizeObserver = new ResizeObserver(refreshLayout)
  folderResizeObserver.observe(folder)
}

onUnmounted(() => {
  window.removeEventListener('floating-locate', locateFloatingMeme)
  window.removeEventListener('floating-change', onFloatingChange)
  window.removeEventListener('floating-drag', onFloatingDrag)
  syncRun.dispose()
  if (startupAnimTimer) { clearTimeout(startupAnimTimer); startupAnimTimer = null }
  // 先置卸载门禁：阻止进行中的异步续体再触碰模型（search/ensureRange 会重建生命周期）
  windowUnmounted = true
  clearTimeout(groupTimer)
  groupProgress.value = null
  clearTimeout(animationTimer)
  modalObserver?.disconnect()
  clearTimeout(modalRetry)
  syncModalState()
  windowDrag = null
  retryTicket += 1
  window.refreshMemes = () => {}
  window.refreshTags = () => {}
  window.refreshCollections = () => {}
  delete window.openSettingsPanel
  document.removeEventListener('dragstart', onDocDragStart)
  document.removeEventListener('dragenter', onDragEnter)
  document.removeEventListener('dragover', onDragOver)
  document.removeEventListener('dragleave', onDragLeave)
  document.removeEventListener('drop', onDrop)
  document.removeEventListener('mousedown', resetWindowDragOnPress, true)
  document.removeEventListener('mousemove', onWindowMouseMove)
  document.removeEventListener('mouseup', onWindowMouseUp)
  document.removeEventListener('pointermove', onDocPointerMove)
  document.removeEventListener('pointerup', onDocPointerUp)
  document.removeEventListener('pointercancel', onDocPointerCancel)
  document.removeEventListener('mousemove', onMarqueeMouseMove)
  document.removeEventListener('mouseup', onMarqueeMouseUp)
  document.removeEventListener('keydown', onDocKeydown)
  document.removeEventListener('keydown', onDragModifier, true)
  document.removeEventListener('keyup', onDragModifier, true)
  document.removeEventListener('keydown', closeTitleMenuOnEscape, true)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  window.removeEventListener('blur', onDocPointerCancel)
  gridWrapRef.value?.removeEventListener('lostpointercapture', onGridLostPointerCapture)
  if (updateInterval) { clearInterval(updateInterval); updateInterval = null }
  hoverTimers.forEach(t => clearTimeout(t))
  hoverTimers.clear()
  drag.cancel('unmount')
  endMarquee(false)
  resetDragRange()
  clearCardMoves()
  clearCollectionFade()
  if (layoutRaf) { cancelAnimationFrame(layoutRaf); layoutRaf = 0 }
  clearTimeout(layoutSettleTimer)
  if (rangeRaf) { cancelAnimationFrame(rangeRaf); rangeRaf = 0 }
  gridResizeObserver?.disconnect()
  gridResizeObserver = null
  folderResizeObserver?.disconnect()
  folderResizeObserver = null
  dispose()
})

// 桥接调用失败记录：控制台 + 后端日志（生产无 devtools，靠日志导出排查）
function logBridgeIssue(method: string, detail = '') {
  const msg = 'bridge ' + method + ' failed' + (detail ? ': ' + detail : '')
  console.error(msg)
  void api('log', msg, 'warning')
}

;(async () => {
  const initOk = await loadInitData()
  if (windowUnmounted) return
  syncModalState(true)
  if (!initOk) {
    logBridgeIssue('get_init_data', '初始化数据重试后仍失败')
    showToast('数据加载失败，可点击「刷新」重试')
  }
  // 动画开启时：播放期间即加载后续内容（动画天然覆盖桥接稳定时间），去除 300ms 延时；
  // 动画关闭时：不播放动画，降级为 300ms 延时
  const runBackground = async () => {
    if (windowUnmounted) return
    const scanned = await requestRescan()
    if (windowUnmounted) return
    if (!scanned) logBridgeIssue('rescan_cache')
    await connectionState.migrate()
    if (windowUnmounted) return
    const autoSync = scanned && canAutoSync.value ? await api('run_auto_sync') : null
    if (windowUnmounted) return
    if (autoSync && typeof autoSync === 'object' && !Array.isArray(autoSync)) {
      const error = (autoSync as Record<string, unknown>)['error']
      if (error) {
        logBridgeIssue('run_auto_sync', String(error))
        showToast(`启动同步未全部完成。${String(error)}`)
      }
    }
    // 初始化失败时跳过后台 search：它会清掉 init 失败描述与错误入口，改为等待用户点击重试走 loadInitData
    if (initOk) {
      void updateAnimationIndex(true)
      await refreshViewport()
    }
    if (windowUnmounted) return
    await refreshTags()
    if (windowUnmounted) return
    await refreshCollections()
  }
  const prefersReducedMotion = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)
  if (state.showStartupAnimation && !prefersReducedMotion) {
    // 启动遮罩背景与页面背景保持一致。
    document.documentElement.style.background = state.startupBgColor
    document.body.style.background = state.startupBgColor
    startupAnimationReady.value = true
    runBackground()
  } else {
    dismissStartupAnim()
    setTimeout(runBackground, 300)
  }
  // 每日更新检测（完整弹窗 + 下载安装，与原始实现一致）
  await checkUpdateAndPrompt()
  if (windowUnmounted) return
  updateInterval = setInterval(checkUpdateAndPrompt, 24 * 60 * 60 * 1000)
})()

// 后台识别不打断框选、全选和批量操作。
watch([animationRefreshPending, gridActionBusy, selectingAll, needsAnimation], () => {
  if (!animationRefreshPending.value || gridActionBusy.value || selectingAll.value) return
  animationRefreshPending.value = false
  if (needsAnimation.value && !windowUnmounted) void refreshViewport(true)
})

// 切换浏览条件时滚动复位，窗口缓存换代不触发。
const browseKey = computed(() => JSON.stringify([state.activeCollection, state.searchQuery, [...state.activeTags].sort(), state.gallery]))
watch([() => state.searchQuery, () => [...state.activeTags].sort().join(',')], () => {
  clearCollectionFade()
  pendingCollectionEnter = undefined
})
watch(() => state.activeCollection, () => {
  clearCollectionFade()
  pendingCollectionEnter = undefined
  if (!gridMotionEnabled()) return
  fadeOutCollection()
  pendingCollectionEnter = { view: browseKey.value, queryGen: state.queryGen + 1 }
}, { flush: 'sync' })

watch([browseKey, () => state.queryGen, () => state.loading], () => {
  const pending = pendingCollectionEnter
  if (!pending) return
  if (pending.view !== browseKey.value || pending.queryGen !== state.queryGen) {
    pendingCollectionEnter = undefined
    return
  }
  if (state.loading) return
  pendingCollectionEnter = undefined
  if (gridMotionEnabled()) fadeInCollection()
}, { flush: 'post' })

watch(browseKey, () => {
  layoutAnchor = undefined
  resizeRows.value = undefined
  if (gridWrapRef.value) gridWrapRef.value.scrollTop = 0
})

// 刷新也要取消旧手势、请求和重试，只有新查询需要复位滚动。
watch(() => state.queryGen, () => {
  clearCardMoves()
  layoutAnchor = undefined
  resizeRows.value = undefined
  // 新查询立即复位重试 UI 状态，并让旧重试 Promise 的结算失效
  retryTicket += 1
  retryPending.value = false
  moveAnnouncement.value = ''
  cancelGridDrag('query')
  cancelMarquee('query')
  if (state.refreshPage === null && gridWrapRef.value) gridWrapRef.value.scrollTop = 0
  syncBackToTopVisibility()
  hoverTimers.forEach(t => clearTimeout(t))
  hoverTimers.clear()
  void nextTick(() => { refreshLayout(); requestVisibleRange() })
})

// 活动拖拽结束后复位单飞扩页门禁。
watch(() => drag.dragState.active, (now, was) => {
  if (was && !now) resetDragRange()
})

// 刷新或重试替换整批数据时，即使缓存边界未变，也需补齐等待期间滚到的新视口。
watch([() => state.lo, () => state.hi, () => state.total, () => state.slots], () => {
  if (drag.dragState.active) drag.syncWindow()
  void nextTick(requestVisibleRange)
}, { flush: 'post' })

// folder 头块出现/消失/改行数时重测 startMargin
watch(folderCards, () => {
  void nextTick(() => { observeFolderGrid(); refreshLayout() })
})
</script>

<template>
  <div id="app">
    <header id="titlebar" :class="{ 'has-search-providers': searchProviders.length }" @mousedown="onTitlebarMouseDown">
      <div class="titlebar__left">
        <button type="button" class="logo" aria-label="OhMyMeme GitHub 项目页" title="双击打开 GitHub 项目页" @dblclick="openProjectPage" @keydown.enter.prevent="openProjectPage" @keydown.space.prevent="openProjectPage">OhMy<span>Meme</span></button>
      </div>
      <div id="search-wrap" :class="{ 'has-search-providers': searchProviders.length }">
        <NInput
          class="search-input"
          size="medium"
          :value="state.searchQuery"
          :input-props="{ id: 'search', 'aria-label': '搜索表情包', autocomplete: 'off', spellcheck: 'false', style: `padding-right:${searchProviders.length ? 104 : 32}px` }"
          placeholder="搜索名称、描述或标签"
          autofocus
          @input="onSearchInput"
        />
        <NButton v-if="state.searchQuery" class="search-clear" quaternary circle size="tiny" title="清除搜索" aria-label="清除搜索" @click="clearSearch"><X :size="16" /></NButton>
        <NButton v-if="searchProviders.length" class="search-provider-button" quaternary size="tiny"
          title="扩展搜索（输入 1–500 个字符）" :disabled="!textSearchAvailable || interactionBusy" @click="openTextProviderSearch">扩展搜索</NButton>
      </div>
      <div class="titlebar__actions">
        <div class="titlebar__extensions">
          <ExtensionToolbar :view="currentView()" :selection-count="state.selectedIds.size" :search-active="!!state.searchQuery" />
        </div>
        <NDropdown v-model:show="titleMenuOpen" trigger="click" placement="bottom-end" :options="titleMenuOptions" @select="onTitleMenuSelect">
          <NButton id="title-more" class="icon-btn" quaternary title="更多操作" aria-label="更多操作" aria-haspopup="menu" :aria-expanded="titleMenuOpen">
            <template #icon>
              <Ellipsis :size="16" />
            </template>
          </NButton>
        </NDropdown>
        <NButton class="title-btn" quaternary title="最小化" aria-label="最小化窗口" @click="minimizeWindow"><Minus :size="16" aria-hidden="true" /></NButton>
        <NButton class="title-btn close-btn" quaternary title="隐藏窗口" aria-label="隐藏窗口" @click="hideWindow()"><X :size="16" /></NButton>
      </div>
    </header>

    <div id="content">
      <aside id="sidebar" :class="{ collapsed: sidebarCollapsed }">
        <button
          type="button"
          class="sidebar-toggle"
          :title="sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'"
          :aria-label="sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'"
          :aria-expanded="!sidebarCollapsed"
          aria-controls="tree"
          @click="toggleSidebar"
        ><ChevronRight :size="10" aria-hidden="true" /></button>
        <div class="sidebar-viewport" :inert="sidebarCollapsed || undefined">
          <div id="tree" role="tree" aria-label="分组" tabindex="0" @keydown.capture="onCollectionShortcut" @contextmenu.self.prevent="onSidebarContext" @keydown.shift.f10.self.prevent="onSidebarContext" @keydown.context-menu.self.prevent="onSidebarContext">
            <template v-for="(group, index) in [fixedCollections, customCollections]" :key="index">
              <div v-if="index === 1 && fixedCollections.length && group.length" class="tree-divider" aria-hidden="true"></div>
              <CollectionTreeNode
                v-for="c in group"
                :key="c.id"
                :node="c"
                :drop-id="drag.collectionTarget.value"
                :copy-drop="copyToGroup"
                :active-id="state.activeCollection"
                :depth="0"
                @select="setActiveCollection"
                @folder-context="onFolderRightClick"
              />
            </template>
          </div>
        </div>
      </aside>

      <div id="main">
        <div id="breadcrumb">
          <nav class="breadcrumb-trail" aria-label="当前位置">
            <template v-for="(crumb, idx) in breadcrumb" :key="crumb.id ?? 'all'">
              <span v-if="idx > 0" class="crumb-sep" aria-hidden="true">›</span>
              <span v-if="idx === breadcrumb.length - 1" class="crumb current" aria-current="page">{{ crumb.name }}</span>
              <NButton v-else class="crumb" quaternary size="tiny" @click="onBreadcrumbClick(crumb.id)">{{ crumb.name }}</NButton>
            </template>
          </nav>
          <div v-if="virtualReady" class="grid-foot grid-status" aria-live="polite" role="status" aria-atomic="true">
            <template v-if="state.loading || state.rangeLoading">加载中…</template>
            <NButton v-else-if="state.loadError" id="grid-retry" class="grid-retry" text size="small" aria-label="重新加载表情包" :disabled="retryDisabled" @click="retryFailedRange">加载失败，点击重试</NButton>
            <template v-else-if="filterChips.length && state.unfilteredTotal !== null">{{ state.total }} / {{ state.unfilteredTotal }} 项</template>
            <template v-else>共 {{ state.total }} 项</template>
          </div>
          <NButton size="tiny" :secondary="sortEnabled" :quaternary="!sortEnabled" :type="sortEnabled ? 'primary' : 'default'"
            title="整理模式" :aria-pressed="sortEnabled" :disabled="movePending" @click="toggleSort">
            <template #icon><ListChecks :size="15" aria-hidden="true" /></template>
            整理
          </NButton>
          <GalleryControls :options="state.gallery" :recent="state.activeCollection === -3" :disabled="!state.ready || gridActionBusy" @change="changeGallery" @open-change="galleryOpen = $event" />
        </div>
        <div v-if="filterChips.length || animationProgress || (sortEnabled && hasGalleryQuery(state.gallery))" class="gallery-conditions">
          <NButton v-for="chip in filterChips" :key="chip.label" size="tiny" secondary type="primary" :disabled="gridActionBusy" :aria-label="`移除筛选 ${chip.label}`" @click="chip.remove">
            {{ chip.label }}<X :size="12" aria-hidden="true" />
          </NButton>
          <NButton v-if="filterChips.length" text size="tiny" :disabled="gridActionBusy" @click="clearGalleryFilters">清空筛选</NButton>
          <span v-if="animationProgress" role="status">{{ animationProgress }}</span>
          <NButton v-if="animationRetry" text size="tiny" @click="updateAnimationIndex(true)">重新识别</NButton>
        <span v-if="sortEnabled && hasGalleryQuery(state.gallery)">可拖到左侧分组。恢复默认排序并清空筛选后可在网格内手动排序。</span>
        </div>

        <div v-if="state.allTags.length" id="tagbar" @wheel="scrollTagbar">
          <NTag
            v-for="tag in state.allTags"
            :key="tag"
            class="tag"
            checkable
            round
            size="small"
            role="button"
            tabindex="0"
            :checked="state.activeTags.has(tag)"
            :aria-pressed="state.activeTags.has(tag)"
            @update:checked="toggleTag(tag)"
            @keydown.enter.prevent="toggleTag(tag)"
            @keydown.space.prevent="toggleTag(tag)"
          >{{ tag }}</NTag>
        </div>

        <div id="grid-wrap" ref="gridWrapRef" tabindex="-1" @pointerdown="onGridBlankPointerDown" @mousedown="onGridBlankMouseDown">
          <div v-if="folderCards.length" ref="folderGridRef" class="meme-grid folder-grid">
            <div
              v-for="child in folderCards"
              :key="'folder-' + child.id"
              class="meme-card folder-card"
              :data-folder-id="child.id"
              role="button"
              tabindex="0"
              :aria-label="'打开分组 ' + child.name"
              @click="onFolderCardClick(child.id)"
              @contextmenu="onFolderCardContext($event, child.id, child.name)"
              @keydown.enter.prevent="onFolderCardClick(child.id)"
              @keydown.space.prevent="onFolderCardClick(child.id)"
            >
              <div class="folder-preview">
                <Folder :size="32" :stroke-width="1.5" />
                <span class="folder-name">{{ child.name }}</span>
              </div>
            </div>
          </div>

          <div
            id="meme-grid"
            class="meme-grid"
            :class="{ 'sort-enabled': sortEnabled && canReorder(), 'select-enabled': sortEnabled, 'drag-active': drag.dragState.active }"
            :style="gridStyle"
          >
            <Virtualizer
              v-if="virtualReady && state.total > 0 && gridWrapRef"
              ref="virtualizerRef"
              :key="layoutKey"
              :data="rows"
              :scroll-ref="gridWrapRef as HTMLElement"
              :start-margin="startMargin"
               :item-size="measuredRowPitch"
               :style="resizingRows ? { height: rowCount * rowPitch + 'px', overflow: 'clip' } : undefined"
              :buffer-size="200"
              :shift="false"
              v-bind="resizeRows ? { keepMounted: resizeRows } : {}"
              :item-props="rowItemProps"
              @scroll="onVirtualScroll"
              @resize="onVirtualResize"
              @scroll-end="onVirtualScrollEnd"
            >
              <template #default="{ item: row }">
                <div
                  :key="state.queryGen + ':' + row.start"
                  class="virtual-meme-row"
                  :data-row-start="row.start"
                >
                  <template v-for="entry in rowSlots(row)" :key="entry.meme ? 'm' + entry.meme.id : 's' + entry.index">
                    <div
                      v-if="entry.meme"
                      class="meme-card"
                      :class="{ 'drag-placeholder': drag.dragState.active && drag.dragState.ids.has(entry.meme.id), selected: state.selectedIds.has(entry.meme.id) }"
                      :data-slot-index="entry.index"
                      :data-meme-id="entry.meme.id"
                      role="button"
                      tabindex="0"
                      :aria-pressed="sortEnabled ? state.selectedIds.has(entry.meme.id) : undefined"
                       :aria-label="entry.meme.name"
                       :aria-keyshortcuts="[sortEnabled && canReorder() ? 'Alt+ArrowUp Alt+ArrowDown' : '', searchProviders.length ? 'Shift+F10' : ''].filter(Boolean).join(' ') || undefined"
                       @click="onCardClick(entry.meme)"
                       @contextmenu="onMemeRightClick($event, entry.meme)"
                       @keydown.shift.f10.self="onMemeRightClick($event, entry.meme)"
                       @keydown.context-menu.self="onMemeRightClick($event, entry.meme)"
                      @pointerdown="onCardPointerDown($event, entry.meme, $event.currentTarget as HTMLElement)"
                      @mouseenter="onCardMouseEnter(entry.meme)"
                      @mouseleave="onCardMouseLeave(entry.meme)"
                      @keydown.enter.self="onCardKeydown($event, entry.meme)"
                      @keydown.space.self="onCardKeydown($event, entry.meme)"
                    >
                      <img :src="memeSrc(entry.meme)" :alt="entry.meme.name" loading="lazy" draggable="false">
                      <span v-if="state.selectedIds.has(entry.meme.id)" class="select-badge"><Check :size="12" /></span>
                      <NButton
                        v-if="!sortEnabled"
                        class="fav-btn"
                        :class="{ active: entry.meme.favorited }"
                        quaternary
                        circle
                        size="tiny"
                        :aria-label="entry.meme.favorited ? '取消收藏' : '收藏'"
                        :title="entry.meme.favorited ? '取消收藏' : '收藏'"
                        @click.stop="quickFavorite(entry.meme)"
                        @pointerdown.stop
                      >
                        <template #icon>
                          <Heart :size="14" />
                        </template>
                      </NButton>
                      <span v-if="entry.meme.from_stego" class="gif-badge stego-badge">隐写导入</span>
                      <span v-else-if="entry.meme.is_animated" class="gif-badge">{{ animationLabel(entry.meme) }}</span>
                      <span class="meme-name">{{ entry.meme.name }}</span>
                    </div>
                    <div v-else class="meme-card skeleton" aria-hidden="true"></div>
                  </template>
                </div>
              </template>
            </Virtualizer>
          </div>

          <div v-if="!virtualReady" class="grid-foot">当前环境不支持虚拟滚动（需要 ResizeObserver 与元素滚动方法）</div>

          <div v-if="virtualReady && state.total === 0 && state.ready && !state.loading && !state.loadError" id="empty">
            <svg class="empty-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
              <path d="M3 7a2 2 0 0 1 2-2h4l2 3h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/>
              <path d="M8.5 13.5h7M8.5 16.5h4.5"/>
            </svg>
            <template v-if="filterChips.length">
              <div class="text">没有符合条件的表情包</div>
              <NButton type="primary" @click="clearGalleryFilters">清空筛选</NButton>
            </template>
            <template v-else>
              <div class="text">还没有表情包</div>
              <NButton class="btn btn-primary" type="primary" @click="showImportMenu()">导入表情包</NButton>
            </template>
          </div>

        </div>

        <div v-if="sortEnabled" id="organize-bar" :class="{ 'with-back-to-top': !groupProgress && virtualReady && state.total > 0 && showBackToTop }" role="toolbar" aria-label="整理模式工具栏">
          <div v-if="groupProgress" class="group-progress" role="status" aria-live="polite" aria-atomic="true">
            <div class="group-progress-header">
              <bdi :title="groupProgress.name">{{ groupProgress.name }}</bdi>
              <span>{{ groupProgress.count }} 张</span>
            </div>
            <div>{{ groupProgress.label }}<span v-if="groupProgress.total"> {{ groupProgress.done }} / {{ groupProgress.total }}</span>…</div>
            <progress :aria-label="groupProgress.label" :max="groupProgress.total || 1" :value="groupProgress.total ? groupProgress.done : undefined" />
          </div>
          <template v-else>
          <span class="count">已选 {{ state.selectedIds.size }} 项</span>
          <NButton class="btn btn-sm" size="small" :disabled="state.total === 0 || interactionBusy" @click="selectAllResults">全选</NButton>
          <NButton class="btn btn-sm btn-secondary" size="small" :disabled="state.selectedIds.size === 0 || interactionBusy" @click="clearSelection">取消选择</NButton>
          <NButton class="btn btn-sm btn-danger" size="small" type="error" :disabled="state.selectedIds.size === 0 || interactionBusy" @click="batchDelete">批量删除</NButton>
          <span class="sort-announcement" role="status" aria-live="polite">{{ moveAnnouncement }}</span>
          </template>
        </div>

        <NButton
          v-if="!groupProgress && virtualReady && state.total > 0 && showBackToTop"
          id="back-to-top"
          :class="{ 'with-organize-bar': sortEnabled }"
          :disabled="gridActionBusy"
          title="回到顶部"
          aria-label="回到顶部"
          @click="backToTop"
        >
          <template #icon>
            <ArrowUp :size="16" />
          </template>
        </NButton>
      </div>
    </div>
  </div>

  <WindowResizeGrip />
  <WorkspacePanels :panel="activePanel" @close="activePanel = null" />
  <SearchProviderDialog ref="searchProviderDialog" :providers="searchProviders" :revision="extensions.revision.value" @copy="copyProviderResult" />
  <ImportMenu v-model:make-group="importMakeGroup" :visible="importVisible" :pending="importPending" @close="closeImport" @local="importLocal" @folder="importFolder" @clipboard="importClipboard" />
  <NModal :show="menuPanel !== null" preset="card" :title="menuPanelTitle" :aria-label="menuPanelTitle" style="width: min(360px, 95vw)" @update:show="!$event && (menuPanel = null)">
    <NSpace vertical class="menu-panel-actions" style="max-height: 65vh; overflow: auto">
      <template v-if="menuPanel === 'sync_panel'">
        <template v-if="canSyncManually">
          <NButton block :disabled="syncRun.busy.value" @click="runPanelAction('push')"><template #icon><CloudUpload :size="16" /></template>上传到远端</NButton>
          <NButton block :disabled="syncRun.busy.value" @click="runPanelAction('pull')"><template #icon><CloudDownload :size="16" /></template>从远端下载</NButton>
        </template>
        <NButton v-if="hasSyncStatus" block @click="runPanelAction('status')">{{ syncRun.busy.value ? '查看同步进度' : '查看上次同步结果' }}</NButton>
        <NButton v-if="connectionState.failure.value" block @click="runPanelAction('retry')">连接状态加载失败，重试</NButton>
        <span v-if="!showSyncPanel">暂无可用连接，请检查插件设置。</span>
      </template>
      <template v-else-if="currentToolPanel">
        <NButton v-for="row in currentToolPanel.rows" :key="row.key" block @click="runPanelAction(row.key)">
          {{ row.contribution.label }}<template v-if="currentToolPanel.rows.some(other => other !== row && other.contribution.label === row.contribution.label)">（{{ row.contribution.id }}）</template>
        </NButton>
      </template>
      <span v-else>插件已不可用，请关闭面板后重新选择。</span>
    </NSpace>
  </NModal>
  <ExtensionSlot ref="extensionMenu" slot="menus" menu-only @feedback="showToast" />
  <SyncOverlay v-bind="syncRun.view" @hide-progress="syncRun.hideProgress" @hide-done="syncRun.view.doneVisible = false" @cancel-warning="syncRun.confirm(false)" @confirm-warning="syncRun.confirm(true)" @cancel-targets="syncRun.cancelTargets" @confirm-targets="syncRun.confirmTargets" />
  <ImageInfoDialog ref="imageInfo" @saved="refreshImageInfo" />
  <UpdateDialog ref="updateDialog" />
  <InputDialog ref="inputDialog" />
  <ConfirmDialog ref="confirmDialog" />

  <ContextMenu
    :visible="ctx.visible.value" :x="ctx.x.value" :y="ctx.y.value"
    :items="ctx.items.value" :trigger="ctx.trigger.value"
    @action="onCtxAction" @close="ctx.hide"
  />

  <template v-if="drag.ghost.visible">
    <div
      v-for="(layer, depth) in drag.ghost.layers"
      :key="depth"
      class="drag-ghost meme-card dragging"
      :class="{ 'drag-ghost-rear': depth > 0, 'drag-ghost-missing': !layer.meme, 'over-collection': drag.collectionTarget.value !== null }"
      aria-hidden="true"
      :style="{
        width: drag.ghost.width + 'px', height: drag.ghost.height + 'px', zIndex: 18 - depth,
        transform: `translate(${layer.x}px, ${layer.y}px) scale(${drag.ghost.scale})`,
      }"
    >
      <template v-if="layer.meme">
        <img :src="memeSrc(layer.meme)" alt="" draggable="false">
        <span v-if="state.selectedIds.has(layer.meme.id)" class="select-badge"><Check :size="12" /></span>
        <span v-if="layer.meme.from_stego" class="gif-badge stego-badge">隐写导入</span>
        <span v-else-if="layer.meme.is_animated" class="gif-badge">{{ animationLabel(layer.meme) }}</span>
        <span class="meme-name">{{ layer.meme.name }}</span>
      </template>
    </div>
    <span
      v-if="dropAction || drag.dragState.ids.size > 1"
      ref="dragCountBadge"
      class="drag-count"
      :class="{
        'drag-count-near-top': drag.ghost.pointerY < 36,
        'drag-count-near-left': drag.ghost.pointerX < (dragCountWidth || 72) + 16,
      }"
      role="status"
      :style="{ '--drag-x': `${drag.ghost.pointerX}px`, '--drag-y': `${drag.ghost.pointerY}px` }"
    >{{ dropAction ? `${dropAction} ` : '' }}{{ drag.dragState.ids.size }} 张</span>
  </template>

  <div
    v-if="marqueeBox.active"
    class="marquee-overlay"
    aria-hidden="true"
    :style="{ left: marqueeBox.x + 'px', top: marqueeBox.y + 'px', width: marqueeBox.width + 'px', height: marqueeBox.height + 'px' }"
  ></div>

  <div id="drop-overlay" :class="{ 'drag-over': dragOver }">
    <div class="drop-content">
      <div class="drop-icon">
        <ImagePlus :size="56" :stroke-width="1.5" />
      </div>
      <div class="drop-text">拖放图片到此处导入</div>
    </div>
  </div>

  <div id="loading" :class="{ show: state.loading }"><NSpin :size="32" /></div>

  <StartupOverlay :visible="startupAnim" :ready="startupAnimationReady" :animation-src="startupAnimationSrc" :background="state.startupBgColor" @dismiss="dismissStartupAnim" />
</template>
