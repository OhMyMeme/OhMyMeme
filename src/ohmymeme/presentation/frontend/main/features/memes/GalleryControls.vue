<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, shallowRef, ref, useId, watch } from 'vue'
import { NButton, NPopover, NSwitch } from 'naive-ui'
import { ArrowDownUp, ArrowLeftRight, GripVertical, ListFilter } from '@lucide/vue'
import { defaultGalleryOptions, type GalleryOptions } from './galleryOptions'

type Panel = 'sort' | 'filter'
type Priority = GalleryOptions['priorities'][number]
type FilterField = Exclude<keyof GalleryOptions['filters'], 'formats'>
type Format = GalleryOptions['filters']['formats'][number]

const props = defineProps<{ options: GalleryOptions; recent: boolean; disabled: boolean }>()
const emit = defineEmits<{ change: [options: GalleryOptions]; openChange: [open: boolean] }>()

const panels = [
  { key: 'sort', label: '排序', icon: ArrowDownUp },
  { key: 'filter', label: '筛选', icon: ListFilter },
] as const
const modes = [
  { value: 'custom', label: '自定义顺序' },
  { value: 'time', label: '添加时间' },
  { value: 'name', label: '文件名称' },
  { value: 'size', label: '文件大小' },
] as const
const directions = [
  { value: 'asc', label: '升序' },
  { value: 'desc', label: '降序' },
] as const
const priorityLabels: Record<Priority['field'], readonly [string, string, string]> = {
  animated: ['图片类型', '动图优先', '静图优先'],
  favorite: ['收藏', '收藏优先', '未收藏优先'],
  tagged: ['标签', '有标签优先', '无标签优先'],
  grouped: ['分组', '已分组优先', '未分组优先'],
}
const filterFields = [
  { field: 'animated', title: '图片类型', yes: '动图', no: '静图' },
  { field: 'favorite', title: '收藏', yes: '已收藏', no: '未收藏' },
  { field: 'tagged', title: '标签', yes: '有标签', no: '无标签' },
] as const
const formats = [
  { value: 'gif', label: 'GIF' },
  { value: 'webp', label: 'WebP' },
  { value: 'png', label: 'PNG' },
  { value: 'jpeg', label: 'JPEG' },
  { value: 'other', label: '其他' },
] as const

const id = useId()
const controls = ref<HTMLElement | null>(null)
const panel = ref<Panel | null>(null)
const panelHeight = ref<number>()
const status = ref('')
const drag = shallowRef<{
  handle: HTMLElement
  pointerId: number
  from: number
  to: number
  centerOffset: number
} | null>(null)

const sortingActive = computed(() => !props.recent && (
  props.options.mode !== 'custom' || props.options.priorities.some(rule => rule.enabled)
))
const filteringActive = computed(() => props.options.filters.formats.length > 0 ||
  filterFields.some(({ field }) => props.options.filters[field] !== null))

function panelElement(key: Panel) {
  return document.getElementById(`${id}-${key}`)
}

function updatePanelHeight() {
  const anchor = document.getElementById(`${id}-${panel.value}-trigger`)
  if (!anchor) return
  const { top, bottom } = anchor.getBoundingClientRect()
  panelHeight.value = Math.max(top, window.innerHeight - bottom) - 8
}

function setPanel(next: Panel | null, restoreFocus = false) {
  const previous = panel.value
  if (next === previous) return

  stopDrag()
  status.value = ''
  panel.value = next
  if (!previous) {
    document.addEventListener('keydown', onEscape, true)
    document.addEventListener('focusin', onOutside)
    window.addEventListener('blur', onBlur)
    window.addEventListener('resize', updatePanelHeight)
    emit('openChange', true)
  } else if (!next) {
    document.removeEventListener('keydown', onEscape, true)
    document.removeEventListener('focusin', onOutside)
    window.removeEventListener('blur', onBlur)
    window.removeEventListener('resize', updatePanelHeight)
    emit('openChange', false)
    if (restoreFocus) document.getElementById(`${id}-${previous}-trigger`)?.focus()
  }
  if (next) {
    updatePanelHeight()
    void nextTick(() => {
      if (panel.value === next) panelElement(next)?.focus({ preventScroll: true })
    })
  }
}

function togglePanel(key: Panel) {
  if (!props.disabled) setPanel(panel.value === key ? null : key, true)
}

function onOutside(event: Event) {
  if (!panel.value || !(event.target instanceof Node)) return
  if (controls.value?.contains(event.target) || panelElement(panel.value)?.contains(event.target)) return
  setPanel(null)
}

function onBlur() {
  setPanel(null)
}

function onEscape(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.isComposing) return
  event.preventDefault()
  event.stopPropagation()
  if (drag.value) {
    stopDrag()
    status.value = '已取消移动'
  } else if (!event.repeat) {
    setPanel(null, true)
  }
}

function updateSort(patch: Partial<Omit<GalleryOptions, 'filters'>>) {
  if (panel.value !== 'sort' || props.recent || props.disabled || drag.value) return
  emit('change', { ...props.options, ...patch })
}

function resetSort() {
  const { mode, direction, priorities } = defaultGalleryOptions()
  updateSort({ mode, direction, priorities })
}

function updatePriority(field: Priority['field'], patch: Partial<Omit<Priority, 'field'>>) {
  updateSort({ priorities: props.options.priorities.map(rule => rule.field === field ? { ...rule, ...patch } : rule) })
}

function updateFilters(patch: Partial<GalleryOptions['filters']>) {
  if (panel.value !== 'filter' || props.disabled) return
  emit('change', { ...props.options, filters: { ...props.options.filters, ...patch } })
}

function toggleFormat(format: Format) {
  const selected = props.options.filters.formats
  updateFilters({ formats: selected.includes(format) ? selected.filter(value => value !== format) : [...selected, format] })
}

function movePriority(from: number, to: number, handle: HTMLElement) {
  const rule = props.options.priorities[from]
  if (!rule || from === to || to < 0 || to >= props.options.priorities.length) return
  const priorities = props.options.priorities.slice()
  priorities.splice(from, 1)
  priorities.splice(to, 0, rule)
  updateSort({ priorities })
  status.value = `${priorityLabels[rule.field][0]}已移至第 ${to + 1} 项`
  void nextTick(() => {
    if (panel.value === 'sort' && handle.isConnected) handle.focus({ preventScroll: true })
  })
}

function onHandleKeydown(event: KeyboardEvent, index: number) {
  if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return
  event.preventDefault()
  event.stopPropagation()
  if (!drag.value && event.currentTarget instanceof HTMLElement) {
    movePriority(index, index + (event.key === 'ArrowUp' ? -1 : 1), event.currentTarget)
  }
}

function priorityPosition(index: number) {
  const current = drag.value
  if (!current) return index
  const { from, to } = current
  if (index === from) return to
  if (from < index && index <= to) return index - 1
  if (to <= index && index < from) return index + 1
  return index
}

function startDrag(event: PointerEvent, index: number) {
  if (event.button !== 0 || !event.isPrimary || drag.value || props.disabled || props.recent || panel.value !== 'sort') return
  const handle = event.currentTarget as HTMLElement
  const row = handle.closest('li')
  if (!row || typeof handle.setPointerCapture !== 'function') return
  try {
    handle.setPointerCapture(event.pointerId)
  } catch {
    return
  }
  const box = row.getBoundingClientRect()
  drag.value = { handle, pointerId: event.pointerId, from: index, to: index, centerOffset: box.top + box.height / 2 - event.clientY }
}

function previewDrag(event: PointerEvent) {
  const current = drag.value
  if (!current || event.pointerId !== current.pointerId) return
  const rows = current.handle.closest('ol')?.children
  if (!rows) return
  const centers = Array.from(rows, row => {
    const box = row.getBoundingClientRect()
    return box.top + box.height / 2
  }).sort((a, b) => a - b)
  const y = event.clientY + current.centerOffset
  let to = current.to
  while (y < (centers[to - 1] ?? -Infinity)) to--
  while (y > (centers[to + 1] ?? Infinity)) to++
  if (to !== current.to) drag.value = { ...current, to }
}

function stopDrag() {
  const current = drag.value
  if (!current) return
  drag.value = null
  if (current.handle.hasPointerCapture(current.pointerId)) current.handle.releasePointerCapture(current.pointerId)
}

function finishDrag(event: PointerEvent) {
  const current = drag.value
  if (!current || event.pointerId !== current.pointerId) return
  stopDrag()
  if (event.type === 'pointerup') movePriority(current.from, current.to, current.handle)
}

watch(() => props.disabled, disabled => { if (disabled) setPanel(null) })
watch(() => props.recent, recent => {
  if (!recent || panel.value !== 'sort') return
  stopDrag()
  void nextTick(() => { if (panel.value === 'sort') panelElement('sort')?.focus() })
})
watch(() => props.options.priorities, stopDrag)
onBeforeUnmount(() => setPanel(null))
</script>

<template>
  <div ref="controls" class="gallery-controls">
    <NPopover
      v-for="item in panels"
      :key="item.key"
      trigger="manual"
      placement="bottom-end"
      :show="panel === item.key"
      :show-arrow="false"
      :animated="false"
      :style="{ padding: 0 }"
      @clickoutside="onOutside"
    >
      <template #trigger>
        <NButton
          :id="`${id}-${item.key}-trigger`"
          size="tiny"
          :type="(item.key === 'sort' ? sortingActive : filteringActive) ? 'primary' : 'default'"
          :secondary="panel === item.key || (item.key === 'sort' ? sortingActive : filteringActive)"
          :quaternary="panel !== item.key && !(item.key === 'sort' ? sortingActive : filteringActive)"
          :disabled="disabled"
          :aria-label="item.label"
          :aria-pressed="item.key === 'sort' ? sortingActive : filteringActive"
          aria-haspopup="dialog"
          :aria-expanded="panel === item.key"
          :aria-controls="panel === item.key ? `${id}-${item.key}` : undefined"
          @click="togglePanel(item.key)"
        >
          <template #icon><component :is="item.icon" aria-hidden="true" /></template>
          <span class="gallery-trigger-label">{{ item.label }}</span>
        </NButton>
      </template>

      <div
        :id="`${id}-${item.key}`"
        class="gallery-controls-panel"
        :style="{ maxHeight: `${panelHeight}px` }"
        role="dialog"
        :aria-label="item.label"
        tabindex="-1"
      >
        <template v-if="item.key === 'sort'">
          <p v-if="recent" class="gallery-controls-hint">最近使用按使用时间排列。</p>
          <template v-else>
            <div class="gallery-controls-heading">
              <strong>优先规则</strong>
              <NButton text size="tiny" @click="resetSort">恢复默认排序</NButton>
            </div>
            <p :id="`${id}-drag-help`" class="gallery-controls-hint">越靠上越优先。拖动手柄，或聚焦后按 ↑ / ↓ 移动。</p>
            <ol class="gallery-priorities" aria-label="优先规则">
              <li
                v-for="(rule, index) in options.priorities"
                :key="rule.field"
                class="gallery-priority"
                :class="{ 'is-dragging': drag?.from === index }"
                :style="{ order: priorityPosition(index) }"
              >
                <NButton
                  class="gallery-priority-handle"
                  quaternary
                  size="tiny"
                  :aria-label="`移动${priorityLabels[rule.field][0]}规则`"
                  :aria-describedby="`${id}-drag-help`"
                  @keydown="onHandleKeydown($event, index)"
                  @pointerdown="startDrag($event, index)"
                  @pointermove="previewDrag"
                  @pointerup="finishDrag"
                  @pointercancel="finishDrag"
                  @lostpointercapture="finishDrag"
                >
                  <template #icon><GripVertical aria-hidden="true" /></template>
                </NButton>
                <span>{{ priorityLabels[rule.field][rule.value ? 1 : 2] }}</span>
                <NButton
                  quaternary
                  size="tiny"
                  :aria-label="`改为${priorityLabels[rule.field][rule.value ? 2 : 1]}`"
                  :title="`改为${priorityLabels[rule.field][rule.value ? 2 : 1]}`"
                  @click="updatePriority(rule.field, { value: !rule.value })"
                >
                  <template #icon><ArrowLeftRight aria-hidden="true" /></template>
                </NButton>
                <NSwitch
                  size="small"
                  :aria-label="`${priorityLabels[rule.field][0]}优先规则`"
                  :value="rule.enabled"
                  @update:value="updatePriority(rule.field, { enabled: $event })"
                />
              </li>
            </ol>
            <p class="gallery-controls-status" role="status">{{ status }}</p>

            <div class="gallery-controls-group" role="group" aria-label="同一优先级内的顺序">
              <strong>同一优先级内的顺序</strong>
              <div class="gallery-controls-choices">
                <NButton
                  v-for="mode in modes"
                  :key="mode.value"
                  size="tiny"
                  :type="options.mode === mode.value ? 'primary' : 'default'"
                  :aria-pressed="options.mode === mode.value"
                  secondary
                  @click="updateSort({ mode: mode.value })"
                >{{ mode.label }}</NButton>
              </div>
            </div>
            <div v-if="options.mode !== 'custom'" class="gallery-controls-choices" role="group" aria-label="排序方向">
              <NButton
                v-for="direction in directions"
                :key="direction.value"
                size="tiny"
                :type="options.direction === direction.value ? 'primary' : 'default'"
                :aria-pressed="options.direction === direction.value"
                secondary
                @click="updateSort({ direction: direction.value })"
              >{{ direction.label }}</NButton>
            </div>
          </template>
        </template>

        <template v-else>
          <div class="gallery-controls-heading">
            <strong>筛选条件</strong>
            <NButton text size="tiny" :disabled="!filteringActive" @click="updateFilters(defaultGalleryOptions().filters)">清空筛选</NButton>
          </div>
          <div
            v-for="{ field, title, yes, no } in filterFields"
            :key="field"
            class="gallery-controls-group"
            role="group"
            :aria-label="title"
          >
            <strong>{{ title }}</strong>
            <div class="gallery-controls-choices">
              <NButton
                v-for="choice in [{ value: null, label: '不限' }, { value: true, label: yes }, { value: false, label: no }]"
                :key="choice.label"
                size="tiny"
                :type="options.filters[field] === choice.value ? 'primary' : 'default'"
                :aria-pressed="options.filters[field] === choice.value"
                secondary
                @click="updateFilters({ [field]: choice.value })"
              >{{ choice.label }}</NButton>
            </div>
          </div>
          <div class="gallery-controls-group" role="group" aria-label="文件格式">
            <strong>文件格式（可多选）</strong>
            <div class="gallery-controls-choices">
              <NButton
                v-for="format in formats"
                :key="format.value"
                size="tiny"
                :type="options.filters.formats.includes(format.value) ? 'primary' : 'default'"
                :aria-pressed="options.filters.formats.includes(format.value)"
                secondary
                @click="toggleFormat(format.value)"
              >{{ format.label }}</NButton>
            </div>
          </div>
        </template>
      </div>
    </NPopover>
  </div>
</template>

<style scoped>
.gallery-controls {
  display: flex;
  flex: 0 0 auto;
  gap: 2px;
}

.gallery-controls :deep([aria-pressed='true']) { font-weight: 600; }
@media (max-width: 480px) {
  .gallery-trigger-label { display: none; }
}

.gallery-controls-panel {
  box-sizing: border-box;
  display: grid;
  gap: 8px;
  width: min(316px, calc(100vw - 16px));
  padding: 12px;
  overflow: auto;
  overscroll-behavior: contain;
  border: 1px solid var(--gray-6);
  border-radius: var(--radius);
  background: var(--gray-2);
  color: var(--gray-12);
}

.gallery-controls-panel:focus-visible {
  outline: 2px solid var(--blue-9);
  outline-offset: -2px;
}

.gallery-controls :deep(.n-button:focus-visible),
.gallery-controls-panel :deep(.n-button:focus-visible),
.gallery-controls-panel :deep(.n-switch:focus-visible) {
  outline: 2px solid var(--blue-9);
  outline-offset: 1px;
}

.gallery-controls-choices :deep([aria-pressed='true']) {
  font-weight: 600;
}

.gallery-controls-heading,
.gallery-controls-choices {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 6px;
}

.gallery-controls-heading { justify-content: space-between; }
.gallery-controls-group { display: grid; gap: 5px; }

.gallery-controls-hint {
  margin: 0;
  color: var(--gray-11);
  font-size: 12px;
}

.gallery-priorities {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.gallery-priority {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto auto;
  align-items: center;
  gap: 4px;
  min-height: 32px;
  padding: 3px 5px 3px 3px;
  border: 1px solid var(--gray-6);
  border-radius: var(--radius-sm);
}

.gallery-priority.is-dragging {
  background: var(--blue-4);
  border-color: var(--blue-8);
}

.gallery-priority-handle {
  touch-action: none;
  user-select: none;
  cursor: grab;
}

.is-dragging .gallery-priority-handle { cursor: grabbing; }

.gallery-controls-status {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}

@media (max-width: 320px) {
  .gallery-controls-panel { padding: 8px; }
  .gallery-controls { flex-wrap: wrap; }
}
</style>
