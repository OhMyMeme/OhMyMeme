import type { Meme } from '../../shared/types'

export const MEME_PAGE = 200
export const CACHE_BUDGET = 2000
export type CacheDirection = 'forward' | 'backward' | 'jump'

// 校验记录及页内唯一性。
export function isValidRecord(value: unknown): value is Meme {
  return !!value && typeof value === 'object' && Number.isInteger((value as Meme).id)
}

export function normalizeItems(value: unknown): Meme[] | null {
  if (!Array.isArray(value)) return null
  const ids = new Set<number>()
  for (const item of value) {
    if (!isValidRecord(item) || ids.has(item.id)) return null
    ids.add(item.id)
  }
  return value as Meme[]
}

// 页范围和长度计算不依赖响应式状态。
export function expectedLen(page: number, total: number): number {
  return Math.max(0, Math.min(MEME_PAGE, total - page * MEME_PAGE))
}

export function pageRange(lo: number, hi: number): { loPage: number; hiPage: number } {
  return { loPage: Math.floor(lo / MEME_PAGE), hiPage: Math.ceil(hi / MEME_PAGE) }
}

export function rangesTouch(a: { loPage: number; hiPage: number }, b: { loPage: number; hiPage: number }): boolean {
  return a.loPage <= b.hiPage && b.loPage <= a.hiPage
}

export function pageRangeContains(outer: { loPage: number; hiPage: number }, inner: { loPage: number; hiPage: number }): boolean {
  return outer.loPage <= inner.loPage && inner.hiPage <= outer.hiPage
}

// 保留受保护范围，按滚动方向裁剪预算。
export function trimWindow(lo: number, hi: number, hold: { direction: CacheDirection; protectLo: number; protectHi: number }): [number, number] {
  if (hi - lo <= CACHE_BUDGET) return [lo, hi]
  const protectLo = Math.max(lo, Math.min(hold.protectLo, hi))
  const protectHi = Math.max(protectLo, Math.min(hold.protectHi, hi))
  let wLo = lo
  let wHi = hi
  let steps = 0
  while (wHi - wLo > CACHE_BUDGET && steps < 4096) {
    steps += 1
    const trimHead = () => {
      const next = Math.min(Math.ceil((wLo + 1) / MEME_PAGE) * MEME_PAGE, protectLo)
      if (next <= wLo) return false
      wLo = next
      return true
    }
    const trimTail = () => {
      const next = Math.max(Math.floor((wHi - 1) / MEME_PAGE) * MEME_PAGE, protectHi)
      if (next >= wHi) return false
      wHi = next
      return true
    }
    const preferred = hold.direction === 'backward' ? trimTail : trimHead
    const fallback = hold.direction === 'backward' ? trimHead : trimTail
    if (!preferred() && !fallback()) break
  }
  if (wHi <= wLo) return [lo, hi]
  return [wLo, wHi]
}
