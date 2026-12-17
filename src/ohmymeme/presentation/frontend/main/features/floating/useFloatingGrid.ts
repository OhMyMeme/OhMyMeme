import { computed, shallowReactive, ref } from 'vue'
import { floatingBridge, type FloatingMeme } from './floatingBridge'

export const COLUMNS = 5
export const GRID_GAP = 6
export const SEARCH_PAGE = 50

export function useFloatingGrid() {
  const total = ref<number | null>(null)
  const pages = shallowReactive(new Map<number, FloatingMeme[]>())
  const errors = shallowReactive(new Set<number>())
  const pending = new Map<number, Promise<void>>()
  const focused = ref<number | null>(null)
  const top = ref(0)
  const height = ref(0)
  const width = ref(0)
  const tile = ref(72)
  const pitch = computed(() => Math.min(tile.value, width.value > 0
    ? (width.value - (COLUMNS - 1) * GRID_GAP) / COLUMNS : tile.value) + GRID_GAP)
  const rowCount = computed(() => Math.ceil((total.value ?? 0) / COLUMNS))
  const firstRow = computed(() => Math.max(0, Math.min(rowCount.value - 1, Math.floor(top.value / pitch.value) - 2)))
  const lastRow = computed(() => Math.min(rowCount.value, Math.ceil((top.value + height.value) / pitch.value) + 2))
  const rows = computed(() => {
    const visible = Array.from({ length: Math.max(0, lastRow.value - firstRow.value) }, (_, i) => firstRow.value + i)
    if (focused.value !== null && focused.value < (total.value ?? 0)) {
      const row = Math.floor(focused.value / COLUMNS)
      if (!visible.includes(row)) visible.push(row)
    }
    return visible.sort((a, b) => a - b)
  })
  let query = { keyword: '', collection: null as number | null }
  let generation = 0

  function reset(keyword = '', collection: number | null = null) {
    generation += 1
    query = { keyword, collection }
    total.value = null
    top.value = 0
    focused.value = null
    pages.clear()
    errors.clear()
    pending.clear()
  }

  function pageFor(index: number) {
    return Math.floor(index / SEARCH_PAGE) * SEARCH_PAGE
  }

  function itemAt(index: number) {
    const start = pageFor(index)
    return pages.get(start)?.[index - start]
  }

  function loadPage(start: number): Promise<void> {
    const existing = pending.get(start)
    if (existing) return existing
    if (pages.has(start)) return Promise.resolve()
    const current = generation
    const { keyword, collection } = query
    errors.delete(start)
    const task = Promise.resolve().then(async () => {
      if (current !== generation) return
      try {
        const result = await floatingBridge()?.floating_search(keyword, collection, start, SEARCH_PAGE)
        if (current !== generation) return
        if (!result) throw new Error('Missing floating search response')
        total.value = result.total
        pages.set(start, result.items)
        if (pages.size > 12) {
          const visiblePage = pageFor(firstRow.value * COLUMNS)
          const focusedPage = focused.value === null ? -1 : pageFor(focused.value)
          const ranked = [...pages.keys()].filter(page => page !== start && page !== focusedPage)
            .sort((a, b) => Math.abs(b - visiblePage) - Math.abs(a - visiblePage))
          const furthest = ranked[0]
          if (furthest !== undefined) pages.delete(furthest)
        }
      } catch {
        if (current === generation) errors.add(start)
      } finally {
        if (current === generation) pending.delete(start)
      }
    })
    pending.set(start, task)
    return task
  }

  function loadVisible() {
    if (total.value === null) return
    for (let start = pageFor(firstRow.value * COLUMNS); start < lastRow.value * COLUMNS; start += SEARCH_PAGE) {
      if (!errors.has(start)) void loadPage(start)
    }
  }

  return { total, errors, focused, top, height, width, tile, pitch, rowCount, rows, reset, loadPage, loadVisible, pageFor, itemAt }
}
