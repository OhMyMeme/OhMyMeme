<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  ArrowDownRight, ChevronDown, ChevronRight, Clock, Copy, Grip, Heart,
  Images, LayoutGrid, MapPin, Pin, PinOff, Search, Send, ClipboardPaste, X,
} from '@lucide/vue'
import { applyDesignTokens } from '../../../shared/tokens'
import { floatingBridge, floatingSettings, mediaUrl, type FloatingAction, type FloatingGroup, type FloatingGroupState, type FloatingMeme } from './floatingBridge'
import { GRID_GAP, useFloatingGrid } from './useFloatingGrid'

const views = [
  { id: -3, label: '最近使用', icon: Clock },
  { id: -2, label: '收藏夹', icon: Heart },
  { id: null, label: '全部', icon: LayoutGrid },
]
const MAX_FIXED_GROUPS = 1000
const groupRail = ref<HTMLElement | null>(null)
const root = ref<HTMLElement | null>(null)
const scroll = ref<HTMLElement | null>(null)
const search = ref<HTMLInputElement | null>(null)
const groupSearch = ref<HTMLInputElement | null>(null)
const groupToggle = ref<HTMLButtonElement | null>(null)
const menuElement = ref<HTMLElement | null>(null)
const visible = ref(true)
const session = ref<number | null>(null)
const pinned = ref(false)
const windows = ref(false)
const pinPending = ref(false)
const initError = ref(false)
const notice = ref('')
const settings = ref(floatingSettings({}))
const keyword = ref('')
const collection = ref<number | null>(null)
const groups = ref<FloatingGroup[]>([])
const fixedGroups = ref<number[]>([])
const counts = ref<FloatingGroupState['counts']>({})
let lastSession: number | null = null
const groupOpen = ref(false)
const groupKeyword = ref('')
const collapsed = ref(new Set<number>())
const hovered = ref<number | null>(null)
const reduceMotion = ref(false)
const brokenOriginals = ref(new Set<number>())
const grid = useFloatingGrid()
const { total, errors, focused, top, height, width, tile, columns, pitch, rowCount, rows } = grid

const menu = ref<{
  meme: FloatingMeme
  anchor: HTMLElement
  x: number
  y: number
  originX: number
  originY: number
  memberships: number[] | null
  membershipError: boolean
} | null>(null)

let lifetime = 0
let queryGeneration = 0
let previewTimer: ReturnType<typeof setTimeout> | undefined
let searchTimer: ReturnType<typeof setTimeout> | undefined
let previewId = 0
let previewQueue = Promise.resolve()
let searchFocusTarget: HTMLInputElement | null = null
let drag: { id: number; pointer: number; x: number; y: number } | null = null
let dragging = false
let skipPointerClick = false
let resizeObserver: ResizeObserver | undefined
let motion: MediaQueryList | undefined
let pendingGroupSave: (FloatingGroupState & { context: number }) | null = null
let savingGroups = false

function isKnownCollection(id: number | null | undefined): id is number | null {
  return id === null || id === -3 || id === -2 || (id !== undefined && byId.value.has(id))
}

async function savePendingGroups() {
  if (savingGroups) return
  savingGroups = true
  try {
    while (pendingGroupSave) {
      const snapshot = pendingGroupSave
      const { context, fixed, counts, last } = snapshot
      if (context !== lastSession) break
      let saved = false
      try {
        saved = await floatingBridge()?.floating_save_groups(context, fixed, counts, last) === true
      } catch {
        saved = false
      }
      if (pendingGroupSave !== snapshot) continue
      if (!saved) {
        if (context === session.value) notice.value = '无法保存分组偏好，重新选择或固定分组可重试。'
        break
      }
      pendingGroupSave = null
    }
  } finally {
    savingGroups = false
  }
}

function persistGroups(context = session.value) {
  if (context === null) return
  pendingGroupSave = {
    context,
    fixed: [...fixedGroups.value],
    counts: { ...counts.value },
    last: collection.value,
  }
  void savePendingGroups()
}

const byId = computed(() => new Map(groups.value.map(group => [group.id, group])))
const groupPaths = computed(() => {
  const paths = new Map<number, string>()
  for (const group of groups.value) {
    const parts = [group.name]
    const visited = new Set([group.id])
    let parent = group.parent_id
    while (parent !== null && !visited.has(parent)) {
      const entry = byId.value.get(parent)
      if (!entry) break
      visited.add(parent)
      parts.unshift(entry.name)
      parent = entry.parent_id
    }
    paths.set(group.id, parts.join(' / '))
  }
  return paths
})
const activeGroup = computed(() => collection.value === null ? undefined : byId.value.get(collection.value))
const fixedSet = computed(() => new Set(fixedGroups.value))
// 只调整顶层顺序，同频分组和所有子组沿用图库顺序。
const children = computed(() => {
  const children = new Map<number | null, FloatingGroup[]>()
  for (const group of groups.value) {
    const parent = group.parent_id !== null && byId.value.has(group.parent_id) ? group.parent_id : null
    const siblings = children.get(parent) ?? []
    siblings.push(group)
    children.set(parent, siblings)
  }
  const fixed = new Map(fixedGroups.value.map((id, index) => [id, index]))
  children.get(null)?.sort((a, b) => {
    const priority = (fixed.get(a.id) ?? MAX_FIXED_GROUPS) - (fixed.get(b.id) ?? MAX_FIXED_GROUPS)
    return priority || (counts.value[b.id] ?? 0) - (counts.value[a.id] ?? 0)
  })
  return children
})
const level = computed(() => {
  const current = activeGroup.value
  if (!current) return null
  return children.value.has(current.id) ? current.id : current.parent_id
})
const rail = computed(() => children.value.get(level.value) ?? [])

// 键盘进入子层时聚焦首项，返回时重新定位到原分支。
async function navigateRail(event: MouseEvent, id: number | null, returning = false) {
  const previous = level.value
  selectCollection(id)
  if (event.detail || previous === level.value) return
  await nextTick()
  const selector = returning ? `[data-group-id="${previous}"]` : '.rail-name'
  groupRail.value?.querySelector<HTMLButtonElement>(selector)?.focus()
}

// 切层时回到开头，恢复上次所选叶子时确保按钮在可见区。
watch([level, collection, visible], async () => {
  await nextTick()
  const bar = groupRail.value
  if (!bar) return
  const selected = bar.querySelector<HTMLElement>('[aria-pressed="true"]')
  if (selected) selected.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
  else bar.scrollLeft = 0
})

function rootGroup(group: FloatingGroup | undefined) {
  const seen = new Set<number>()
  while (group && group.parent_id !== null) {
    if (seen.has(group.id)) return undefined
    seen.add(group.id)
    group = byId.value.get(group.parent_id)
  }
  return group?.id
}

const groupRows = computed(() => {
  const filter = groupKeyword.value.trim().toLocaleLowerCase()
  if (filter) return groups.value.filter(group => groupPaths.value.get(group.id)?.toLocaleLowerCase().includes(filter))
    .map(group => ({ group, depth: 0, branch: false }))
  const result: { group: FloatingGroup; depth: number; branch: boolean }[] = []
  function append(parent: number | null, depth: number) {
    for (const group of children.value.get(parent) ?? []) {
      const branch = children.value.has(group.id)
      result.push({ group, depth, branch })
      if (branch && !collapsed.value.has(group.id)) append(group.id, depth + 1)
    }
  }
  append(null, 0)
  return result
})
// 重试栏本身会改变视口高度，失败页保留到重试或切换查询。
const pageErrors = computed(() => [...errors])
const emptyMessage = computed(() => {
  if (keyword.value.trim()) return '没有匹配的表情包'
  if (collection.value === -3) return '还没有最近使用的表情包'
  if (collection.value === -2) return '还没有收藏的表情包'
  if (activeGroup.value) return '这个分组还没有表情包'
  return '图库里还没有表情包'
})

async function action(name: FloatingAction, id = 0, value = 0, context = session.value) {
  if (context === null) return 'failed'
  try {
    const used = ['default', 'copy', 'paste', 'send', 'drag'].includes(name) ? rootGroup(activeGroup.value) : undefined
    const result = await floatingBridge()?.floating_action(context, name, id, value) ?? 'failed'
    // 成功后宿主可能先通知隐藏，再返回动作结果。
    if (used && context === lastSession && ['ok', 'copied', 'pasted'].includes(result)) {
      counts.value[used] = Math.min(Number.MAX_SAFE_INTEGER, (counts.value[used] ?? 0) + 1)
      persistGroups(context)
    }
    return result
  } catch {
    return 'failed'
  }
}

function queuePreview(context: number, id: number) {
  previewQueue = previewQueue.then(async () => {
    if (id === 0 || (session.value === context && previewId === id)) await action('preview', id, 0, context)
  })
}

function stopPreview() {
  clearTimeout(previewTimer)
  hovered.value = null
  if (previewId && session.value !== null) queuePreview(session.value, 0)
  previewId = 0
}

function startPreview(meme: FloatingMeme, event: PointerEvent) {
  if ((event.pointerType && event.pointerType !== 'mouse') || event.buttons || dragging || menu.value) return
  stopPreview()
  hovered.value = meme.id
  if (!settings.value.preview || reduceMotion.value) return
  const context = session.value
  previewTimer = setTimeout(() => {
    if (context === null || context !== session.value || hovered.value !== meme.id) return
    previewId = meme.id
    queuePreview(context, meme.id)
  }, settings.value.delay)
}

function onScroll() {
  top.value = scroll.value?.scrollTop ?? 0
  stopPreview()
}

function measure() {
  if (scroll.value) {
    width.value = scroll.value.clientWidth
    height.value = scroll.value.clientHeight
  }
  positionMenu()
}

watch(scroll, (element) => {
  resizeObserver?.disconnect()
  if (element) resizeObserver?.observe(element)
  measure()
}, { flush: 'post' })
// 连续改变列数时沿用最初的表情，防止反复取整让视口逐行向前漂移。
let resizeAnchor: { index: number; fraction: number; scrollTop: number } | null = null
watch([columns, pitch], async ([count, step], [oldCount, oldStep]) => {
  const element = scroll.value
  if (!element || !total.value) return
  stopPreview()
  const current = element.scrollTop / oldStep
  if (!resizeAnchor || Math.abs(element.scrollTop - resizeAnchor.scrollTop) > 0.5) {
    resizeAnchor = { index: Math.floor(current) * oldCount, fraction: current % 1, scrollTop: element.scrollTop }
  }
  const anchor = resizeAnchor
  const index = element.contains(document.activeElement) ? focused.value : null
  const version = queryGeneration
  await nextTick()
  if (version !== queryGeneration || element !== scroll.value || count !== columns.value || step !== pitch.value) return
  element.scrollTop = (Math.floor(anchor.index / count) + anchor.fraction) * step
  anchor.scrollTop = element.scrollTop
  top.value = element.scrollTop
  if (index !== null && (document.activeElement === document.body || element.contains(document.activeElement))) {
    element.querySelector<HTMLElement>(`[data-index="${index}"]`)?.focus({ preventScroll: true })
  }
})
watch(grid.visiblePages, () => grid.loadVisible(), { flush: 'post' })

function refreshGrid(debounce = false) {
  resizeAnchor = null
  clearTimeout(searchTimer)
  queryGeneration += 1
  stopPreview()
  closeMenu(false)
  drag = null
  if (scroll.value) scroll.value.scrollTop = 0
  grid.reset(keyword.value.trim(), collection.value)
  if (session.value === null) return
  if (debounce) searchTimer = setTimeout(() => void grid.loadPage(0), 130)
  else void grid.loadPage(0)
}

async function initialize() {
  const version = ++lifetime
  initError.value = false
  stopPreview()
  try {
    const api = floatingBridge()
    if (!api) throw new Error('Floating bridge is unavailable')
    const data = await api.floating_init()
    if (version !== lifetime) return
    if (!data.visible) {
      hidePanel()
      return
    }
    const sameSession = session.value === data.session
    settings.value = floatingSettings(data.settings)
    tile.value = settings.value.size
    session.value = data.session
    lastSession = data.session
    groups.value = data.groups
    pinned.value = data.pinned
    windows.value = data.windows
    brokenOriginals.value.clear()
    const unsaved = !sameSession ? pendingGroupSave : null
    const saved = unsaved ?? data.group_state
    if (!sameSession) {
      fixedGroups.value = saved.fixed.map(id => rootGroup(byId.value.get(id))).filter(id => id !== undefined)
      counts.value = { ...saved.counts }
      keyword.value = ''
      collection.value = settings.value.rememberGroup && isKnownCollection(saved.last)
        ? saved.last : settings.value.collection
    } else if (collection.value !== null && collection.value > 0 && !activeGroup.value) {
      collection.value = settings.value.collection
    }
    fixedGroups.value = [...new Set(fixedGroups.value.filter(id => byId.value.has(id)))].slice(0, MAX_FIXED_GROUPS)
    counts.value = Object.fromEntries(Object.entries(counts.value).filter(([id]) => byId.value.get(Number(id))?.parent_id === null))
    if (unsaved) {
      pendingGroupSave = {
        context: data.session,
        fixed: [...fixedGroups.value],
        counts: { ...counts.value },
        last: isKnownCollection(unsaved.last) ? unsaved.last : collection.value,
      }
      void savePendingGroups()
    }
    visible.value = true
    refreshGrid()
    await nextTick()
    measure()
  } catch {
    if (version === lifetime) {
      visible.value = true
      initError.value = true
    }
  }
}

function hidePanel() {
  lifetime += 1
  queryGeneration += 1
  stopPreview()
  closeMenu(false)
  clearTimeout(searchTimer)
  grid.reset()
  drag = null
  dragging = false
  skipPointerClick = false
  pinPending.value = false
  searchFocusTarget = null
  groupOpen.value = false
  groupKeyword.value = ''
  notice.value = ''
  session.value = null
  visible.value = false
}

function selectCollection(id: number | null) {
  if (session.value === null) return
  collection.value = id
  persistGroups()
  refreshGrid()
}

function toggleGroupPin(id: number) {
  if (!fixedSet.value.has(id) && fixedGroups.value.length >= MAX_FIXED_GROUPS) {
    notice.value = '最多固定 1000 个分组。取消固定一个分组后可继续。'
    return
  }
  fixedGroups.value = fixedSet.value.has(id) ? fixedGroups.value.filter(group => group !== id) : [...fixedGroups.value, id]
  persistGroups()
}

function toggleBranch(id: number) {
  if (collapsed.value.has(id)) collapsed.value.delete(id)
  else collapsed.value.add(id)
}

async function toggleGroupTree(open = !groupOpen.value) {
  groupOpen.value = open
  groupKeyword.value = ''
  await nextTick()
  if (open && groupOpen.value) groupSearch.value?.focus()
  if (!open && !groupOpen.value) groupToggle.value?.focus()
}

function changeKeyword(value: string, debounce = true) {
  keyword.value = value
  refreshGrid(debounce)
}

async function focusSearch(target: HTMLInputElement | null) {
  if (!target || searchFocusTarget === target || session.value === null) return
  const context = session.value
  searchFocusTarget = target
  const result = await action('focus')
  if (context !== session.value || searchFocusTarget !== target) return
  searchFocusTarget = null
  if (result === 'ok' && target.isConnected) target.focus()
}

async function togglePin() {
  if (pinPending.value) return
  const context = session.value
  const next = !pinned.value
  pinPending.value = true
  const result = await action('pin', 0, Number(next))
  if (context !== session.value) return
  pinPending.value = false
  if (result === 'ok') pinned.value = next
  else notice.value = '无法更改浮窗固定状态，可重试。'
}

async function runAction(name: FloatingAction, id = 0, value = 0) {
  const context = session.value
  stopPreview()
  notice.value = ''
  const result = await action(name, id, value)
  if (context !== session.value) return
  if (result === 'copied') notice.value = '已复制，可手动粘贴。'
  else if (result === 'pasted') notice.value = '已粘贴，请检查原窗口的输入框。'
  else if (result !== 'ok') notice.value = '操作未完成，可重试。'
  else if (name === 'favorite') {
    const scrollTop = scroll.value?.scrollTop ?? 0
    refreshGrid()
    const version = queryGeneration
    await grid.loadPage(0)
    await nextTick()
    if (version === queryGeneration && scroll.value) {
      scroll.value.scrollTop = scrollTop
      top.value = scroll.value.scrollTop
    }
  }
}

function activate(event: MouseEvent | KeyboardEvent, meme: FloatingMeme, middle = false) {
  if (dragging || (event instanceof MouseEvent && event.detail > 0 && skipPointerClick)) return
  if (middle || event.shiftKey) void runAction('copy', meme.id)
  else if (event.ctrlKey) {
    if (windows.value && settings.value.action === 'send') void runAction('send', meme.id, 1)
  } else void runAction('default', meme.id)
}

function startDrag(event: PointerEvent, meme: FloatingMeme) {
  if (event.button !== 0 || dragging) return
  skipPointerClick = false
  stopPreview()
  if (windows.value && event.pointerType !== 'touch' && !event.shiftKey && !event.ctrlKey) {
    drag = { id: meme.id, pointer: event.pointerId, x: event.screenX, y: event.screenY }
  }
}

function moveDrag(event: PointerEvent) {
  if (!drag || drag.pointer !== event.pointerId) return
  if (!(event.buttons & 1)) {
    drag = null
    return
  }
  if (Math.hypot(event.screenX - drag.x, event.screenY - drag.y) <= 8) return
  const { id } = drag
  const context = session.value
  drag = null
  dragging = true
  skipPointerClick = true
  void action('drag', id).finally(() => {
    if (context === session.value) dragging = false
  })
}

function endDrag(event: PointerEvent) {
  if (drag?.pointer === event.pointerId) drag = null
}

function onBlur() {
  drag = null
  stopPreview()
  closeMenu(false)
}

function startWindowGesture(event: PointerEvent, name: 'move' | 'resize') {
  if (event.button !== 0) return
  event.preventDefault()
  void runAction(name)
}

async function openMenu(meme: FloatingMeme, anchor: HTMLElement, x: number, y: number) {
  if (dragging) return
  stopPreview()
  const context = session.value
  menu.value = { meme, anchor, x, y, originX: x, originY: y, memberships: null, membershipError: false }
  const opened = menu.value
  await nextTick()
  if (menu.value !== opened || !menuElement.value) return
  positionMenu()
  menuElement.value.querySelector('button')?.focus()
  try {
    const ids = await floatingBridge()?.floating_memberships(meme.id)
    if (menu.value === opened && session.value === context) {
      if (ids) opened.memberships = ids
      else opened.membershipError = true
    }
  } catch {
    if (menu.value === opened) opened.membershipError = true
  }
  await nextTick()
  if (menu.value === opened) positionMenu()
}

function positionMenu() {
  const opened = menu.value
  const element = menuElement.value
  const bounds = root.value?.getBoundingClientRect()
  if (!opened || !element || !bounds) return
  opened.x = Math.max(bounds.left + 6, Math.min(opened.originX, bounds.right - element.offsetWidth - 6))
  opened.y = Math.max(bounds.top + 6, Math.min(opened.originY, bounds.bottom - element.offsetHeight - 6))
}

function showContext(event: MouseEvent, meme: FloatingMeme) {
  const anchor = event.currentTarget as HTMLElement
  const rect = anchor.getBoundingClientRect()
  void openMenu(meme, anchor, event.clientX || rect.left, event.clientY || rect.bottom)
}

function closeMenu(restore = true) {
  const anchor = menu.value?.anchor
  menu.value = null
  if (restore) anchor?.focus({ preventScroll: true })
}

function menuAction(name: FloatingAction, id: number) {
  closeMenu()
  void runAction(name, id)
}

function onOutsidePress(event: PointerEvent) {
  if (menu.value && !menuElement.value?.contains(event.target as Node)) closeMenu(false)
}

function menuKeydown(event: KeyboardEvent) {
  if (event.key === 'Tab') {
    event.preventDefault()
    closeMenu()
    return
  }
  if (!['ArrowDown', 'ArrowUp'].includes(event.key) || !menuElement.value) return
  const buttons = [...menuElement.value.querySelectorAll('button')]
  const index = buttons.findIndex(button => button === document.activeElement)
  const delta = event.key === 'ArrowUp' ? -1 : 1
  if (!buttons.length) return
  event.preventDefault()
  buttons[(index + delta + buttons.length) % buttons.length]?.focus()
}

function scrollGroupRail(event: WheelEvent) {
  if (event.ctrlKey || event.shiftKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return
  const rail = event.currentTarget as HTMLElement
  if (rail.scrollWidth <= rail.clientWidth) return
  const step = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? rail.clientWidth : 1
  rail.scrollLeft += event.deltaY * step
  event.preventDefault()
}

async function focusCard(index: number) {
  if (index < 0 || index >= (total.value ?? 0)) return
  const version = queryGeneration
  focused.value = index
  const scroller = scroll.value
  if (scroller) {
    const y = Math.floor(index / columns.value) * pitch.value
    if (y < top.value) scroller.scrollTop = y
    if (y + pitch.value > top.value + height.value) scroller.scrollTop = y + pitch.value - height.value
    top.value = scroller.scrollTop
  }
  await grid.loadPage(grid.pageFor(index))
  await nextTick()
  if (version !== queryGeneration || focused.value !== index) return
  const target = scroll.value?.querySelector<HTMLElement>(`[data-index="${index}"]`)
  if (target) target.focus({ preventScroll: true })
  else search.value?.focus()
}

let enterPress: KeyboardEvent | null = null

// 松开回车再请求粘贴，避免原生发送保护将本次击键识别为干扰。
function cardEnterReleased(event: KeyboardEvent, meme: FloatingMeme) {
  const pressed = enterPress
  enterPress = null
  if (pressed && pressed.target === event.target) activate(pressed, meme)
}

function cardKeydown(event: KeyboardEvent, meme: FloatingMeme, index: number) {
  const offsets: Record<string, number> = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -columns.value, ArrowDown: columns.value }
  const offset = offsets[event.key]
  if (offset !== undefined || event.key === 'Home' || event.key === 'End') {
    event.preventDefault()
    const last = (total.value ?? 1) - 1
    const target = offset !== undefined ? index + offset : event.key === 'Home' ? 0 : last
    void focusCard(Math.max(0, Math.min(last, target)))
  } else if (event.key === 'ContextMenu' || (event.key === 'F10' && event.shiftKey)) {
    event.preventDefault()
    const anchor = event.currentTarget as HTMLElement
    const rect = anchor.getBoundingClientRect()
    void openMenu(meme, anchor, rect.left, rect.bottom)
  } else if (event.key === 'Enter') {
    event.preventDefault()
    if (!event.repeat && !event.isComposing) enterPress = event
  } else if (event.key === ' ' && (event.shiftKey || event.ctrlKey)) {
    event.preventDefault()
    if (!event.repeat) activate(event, meme)
  }
}

function panelKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.isComposing) return
  event.preventDefault()
  if (menu.value) closeMenu()
  else if (groupOpen.value) void toggleGroupTree(false)
  else void runAction('hide')
}

function usesOriginal(meme: FloatingMeme) {
  return meme.is_animated && !reduceMotion.value && !brokenOriginals.value.has(meme.id) &&
    (settings.value.animation === 'always' || (settings.value.animation === 'hover' && hovered.value === meme.id))
}

function motionChanged() {
  reduceMotion.value = motion?.matches ?? false
  if (reduceMotion.value) stopPreview()
}

onMounted(() => {
  applyDesignTokens()
  if (typeof ResizeObserver !== 'undefined') resizeObserver = new ResizeObserver(measure)
  if (scroll.value) resizeObserver?.observe(scroll.value)
  motion = window.matchMedia?.('(prefers-reduced-motion: reduce)')
  motion?.addEventListener('change', motionChanged)
  motionChanged()
  window.addEventListener('floating-show', initialize)
  window.addEventListener('floating-refresh', initialize)
  window.addEventListener('floating-hide', hidePanel)
  window.addEventListener('pywebviewready', initialize)
  window.addEventListener('pointerdown', onOutsidePress, true)
  window.addEventListener('pointermove', moveDrag)
  window.addEventListener('pointerup', endDrag)
  window.addEventListener('pointercancel', endDrag)
  window.addEventListener('blur', onBlur)
  window.addEventListener('resize', measure)
  if (floatingBridge()) void initialize()
})

onUnmounted(() => {
  hidePanel()
  resizeObserver?.disconnect()
  motion?.removeEventListener('change', motionChanged)
  window.removeEventListener('floating-show', initialize)
  window.removeEventListener('floating-refresh', initialize)
  window.removeEventListener('floating-hide', hidePanel)
  window.removeEventListener('pywebviewready', initialize)
  window.removeEventListener('pointerdown', onOutsidePress, true)
  window.removeEventListener('pointermove', moveDrag)
  window.removeEventListener('pointerup', endDrag)
  window.removeEventListener('pointercancel', endDrag)
  window.removeEventListener('blur', onBlur)
  window.removeEventListener('resize', measure)
})
</script>

<template>
  <main v-if="visible" ref="root" class="floating-panel" aria-label="表情包浮窗" @keydown="panelKeydown">
    <div class="floating-tools">
      <button type="button" class="icon-button move-handle" aria-label="拖动浮窗" title="拖动浮窗"
        @pointerdown="startWindowGesture($event, 'move')" @click="!$event.detail && runAction('move')">
        <Grip :size="17" aria-hidden="true" />
      </button>
      <div class="meme-search">
        <Search :size="16" aria-hidden="true" />
        <input ref="search" type="search" maxlength="1024" aria-label="按名称、描述或标签搜索表情包" placeholder="搜索名称、描述或标签"
          :value="keyword" :disabled="session === null || initError" @click="focusSearch(search)" @keydown.enter="focusSearch(search)"
          @input="changeKeyword(($event.target as HTMLInputElement).value)"
          @keydown.down.prevent="focusCard(0)" />
        <button v-if="keyword" type="button" class="icon-button" aria-label="清除搜索"
          @click="changeKeyword('', false); search?.focus()"><X :size="14" aria-hidden="true" /></button>
      </div>
      <button ref="groupToggle" type="button" class="view-button group-toggle" :aria-expanded="groupOpen"
        :disabled="session === null || initError" title="搜索或固定分组" @click="toggleGroupTree()">分组</button>
      <button type="button" class="icon-button" :aria-pressed="pinned" :disabled="session === null || pinPending"
        :aria-label="pinned ? '取消固定浮窗' : '固定浮窗'" :title="pinned ? '取消固定浮窗' : '固定浮窗，保持打开'" @click="togglePin">
        <PinOff v-if="pinned" :size="17" aria-hidden="true" />
        <Pin v-else :size="17" aria-hidden="true" />
      </button>
      <button type="button" class="icon-button" aria-label="打开主图库" title="打开主图库"
        :disabled="session === null" @click="runAction('main')"><Images :size="17" aria-hidden="true" /></button>
    </div>

    <section v-if="groupOpen" class="group-browser" aria-label="全部分组">
      <div class="group-search">
        <Search :size="14" aria-hidden="true" />
        <input ref="groupSearch" v-model="groupKeyword" type="search" aria-label="搜索分组路径" placeholder="搜索分组路径"
          @click="focusSearch(groupSearch)" @keydown.enter="focusSearch(groupSearch)" />
      </div>
      <ul v-if="groupRows.length" class="group-rows">
        <li v-for="{ group, depth, branch } in groupRows" :key="group.id" class="group-row"
          :style="{ paddingInlineStart: `${Math.min(depth, 5) * 10}px` }">
          <button v-if="branch" type="button" class="icon-button branch-button" :aria-expanded="!collapsed.has(group.id)"
            :aria-label="`${collapsed.has(group.id) ? '展开' : '折叠'} ${groupPaths.get(group.id)}`" @click="toggleBranch(group.id)">
            <ChevronRight v-if="collapsed.has(group.id)" :size="14" aria-hidden="true" />
            <ChevronDown v-else :size="14" aria-hidden="true" />
          </button>
          <span v-else class="branch-space" aria-hidden="true" />
          <button type="button" class="group-name" :title="groupPaths.get(group.id)" :aria-pressed="collection === group.id"
            @click="selectCollection(group.id); toggleGroupTree(false)">{{ groupPaths.get(group.id) }}</button>
          <button v-if="group.parent_id === null" type="button" class="icon-button" :aria-pressed="fixedSet.has(group.id)"
            :aria-label="`${fixedSet.has(group.id) ? '取消固定' : '固定'} ${groupPaths.get(group.id)}`"
            :title="fixedSet.has(group.id) ? '取消固定分组' : '固定分组'" @click="toggleGroupPin(group.id)">
            <PinOff v-if="fixedSet.has(group.id)" :size="14" aria-hidden="true" />
            <Pin v-else :size="14" aria-hidden="true" />
          </button>
        </li>
      </ul>
      <p v-else class="group-empty" role="status">{{ groupKeyword.trim() ? '没有匹配的分组' : '图库里还没有分组' }}</p>
    </section>

    <div ref="scroll" class="floating-scroll" @scroll.passive="onScroll" :aria-busy="total === null && !initError && !errors.has(0)">
      <div v-if="initError || (total === null && errors.has(0))" class="floating-state">
        <p role="alert">{{ initError ? '无法连接浮窗' : '无法加载表情包' }}</p>
        <button type="button" class="view-button" @click="initError ? initialize() : grid.loadPage(0)">重试</button>
      </div>
      <div v-else-if="total === null" class="floating-state"><p role="status">正在加载表情包…</p></div>
      <div v-else-if="total === 0" class="floating-state">
        <Images :size="25" aria-hidden="true" />
        <p role="status">{{ !keyword.trim() && activeGroup && children.has(activeGroup.id) && settings.bar ? '请在底栏选择子分组' : emptyMessage }}</p>
        <button v-if="keyword.trim()" type="button" class="view-button" @click="changeKeyword('', false); search?.focus()">清除搜索</button>
        <button v-else-if="collection !== null" type="button" class="view-button" @click="selectCollection(null)">查看全部</button>
        <button v-else type="button" class="view-button" @click="runAction('main')">打开主图库</button>
      </div>
      <div v-else class="grid-space" :style="{ height: `${rowCount * pitch - GRID_GAP}px`, '--columns': columns, '--tile': `${pitch - GRID_GAP}px`, '--gap': `${GRID_GAP}px` }">
        <div v-for="row in rows" :key="row" class="meme-row" :style="{ top: `${row * pitch}px` }">
          <template v-for="index in Math.min(columns, total - row * columns)" :key="index">
            <template v-for="entry in [grid.itemAt(row * columns + index - 1)]" :key="entry?.id ?? index">
              <button v-if="entry" type="button" class="meme-tile" :data-index="row * columns + index - 1"
                :tabindex="(focused ?? (rows[0] ?? 0) * columns) === row * columns + index - 1 ? 0 : -1"
                :aria-label="`${entry.original_name || entry.filename}${entry.favorited ? '，已收藏' : ''}`"
                :title="entry.original_name || entry.filename"
                @focus="focused = row * columns + index - 1" @keydown="cardKeydown($event, entry, row * columns + index - 1)"
                @keyup.enter.prevent="cardEnterReleased($event, entry)" @focusout="enterPress = null"
                @pointerenter="startPreview(entry, $event)" @pointerleave="hovered === entry.id && stopPreview()"
                @pointerdown="startDrag($event, entry)" @mousedown.middle.prevent @click="activate($event, entry)"
                @auxclick.middle.prevent="activate($event, entry, true)" @contextmenu.prevent="showContext($event, entry)">
                <img :src="mediaUrl(entry, usesOriginal(entry))" alt="" draggable="false"
                  @error="usesOriginal(entry) && brokenOriginals.add(entry.id)" />
                <Heart v-if="entry.favorited" class="meme-favorite" :size="12" aria-hidden="true" />
              </button>
              <span v-else class="meme-skeleton" aria-hidden="true" />
            </template>
          </template>
        </div>
      </div>
    </div>

    <div v-if="pageErrors.length && total !== null" class="floating-status">
      <span role="alert">部分表情包加载失败</span>
      <button type="button" class="view-button" @click="pageErrors.forEach(grid.loadPage)">重试</button>
    </div>
    <div class="floating-notice" role="status">{{ notice }}</div>

    <footer class="floating-footer">
      <nav class="floating-views" aria-label="图库视图">
        <button v-for="view in views" :key="view.label" type="button" class="icon-button" :aria-pressed="collection === view.id"
          :aria-label="view.label" :title="view.label" :disabled="session === null || initError" @click="selectCollection(view.id)">
          <component :is="view.icon" :size="16" aria-hidden="true" />
        </button>
      </nav>
      <button v-if="settings.bar && level !== null" type="button" class="rail-back" aria-label="返回上一级"
        :title="`返回上一级 · ${groupPaths.get(level)}`" @click="navigateRail($event, byId.get(level)?.parent_id ?? null, true)">
        &lt; <bdi>{{ byId.get(level)?.name }}</bdi>
      </button>
      <nav v-if="settings.bar && rail.length" ref="groupRail" class="group-rail" aria-label="分组" @wheel="scrollGroupRail">
        <button v-for="group in rail" :key="group.id" type="button" class="rail-name" :data-group-id="group.id"
          :aria-description="children.has(group.id) ? '进入子分组' : undefined"
          :aria-pressed="collection === group.id" :aria-label="groupPaths.get(group.id)" :title="groupPaths.get(group.id)"
          @click="navigateRail($event, group.id)">
          <bdi>{{ group.name }}</bdi><span v-if="children.has(group.id)" aria-hidden="true">&gt;</span>
        </button>
      </nav>
      <button type="button" class="icon-button resize-handle" aria-label="调整浮窗大小" title="调整浮窗大小"
        @pointerdown="startWindowGesture($event, 'resize')" @click="!$event.detail && runAction('resize')">
        <ArrowDownRight :size="16" aria-hidden="true" />
      </button>
    </footer>

    <section v-if="menu" ref="menuElement" class="floating-menu" role="group" aria-label="表情包操作"
      :style="{ left: `${menu.x}px`, top: `${menu.y}px` }" @keydown="menuKeydown">
      <button type="button" @click="menuAction('copy', menu.meme.id)"><Copy :size="15" aria-hidden="true" />复制</button>
      <button v-if="windows" type="button" @click="menuAction('paste', menu.meme.id)"><ClipboardPaste :size="15" aria-hidden="true" />粘贴到原窗口</button>
      <button v-if="windows" type="button" @click="menuAction('send', menu.meme.id)"><Send :size="15" aria-hidden="true" />立即发送</button>
      <button type="button" @click="menuAction('favorite', menu.meme.id)"><Heart :size="15" aria-hidden="true" />{{ menu.meme.favorited ? '取消收藏' : '收藏' }}</button>
      <button type="button" @click="menuAction('main', menu.meme.id)"><MapPin :size="15" aria-hidden="true" />在主图库定位</button>
      <div class="memberships">
        <span>所属分组</span>
        <span v-if="menu.membershipError" role="status">无法加载，重新打开操作菜单可重试。</span>
        <span v-else-if="menu.memberships === null" role="status">正在加载…</span>
        <template v-else>
          <span v-if="!menu.memberships.some(id => byId.has(id))">未加入分组</span>
          <button v-for="id in menu.memberships.filter(id => byId.has(id))" :key="id" type="button"
            @click="closeMenu(); selectCollection(id)">{{ groupPaths.get(id) }}</button>
        </template>
      </div>
    </section>
  </main>
</template>

<style scoped src="./floatingPanel.css"></style>
