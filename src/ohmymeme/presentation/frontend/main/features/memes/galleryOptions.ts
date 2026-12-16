export type GalleryOptions = {
  mode: 'custom' | 'time' | 'name' | 'size'
  direction: 'asc' | 'desc'
  priorities: { field: 'animated' | 'favorite' | 'tagged' | 'grouped'; value: boolean; enabled: boolean }[]
  filters: {
    animated: boolean | null
    favorite: boolean | null
    tagged: boolean | null
    formats: ('gif' | 'webp' | 'png' | 'jpeg' | 'other')[]
  }
}

// 每次重置都返回独立的规则和会话条件。
export function defaultGalleryOptions(): GalleryOptions {
  return {
    mode: 'custom', direction: 'desc',
    priorities: (['animated', 'favorite', 'tagged', 'grouped'] as const).map(field => ({ field, value: true, enabled: false })),
    filters: { animated: null, favorite: null, tagged: null, formats: [] },
  }
}

// 只持久化排序，筛选留在本次会话。
export function gallerySort({ mode, direction, priorities }: GalleryOptions) {
  return { mode, direction, priorities: priorities.map(rule => ({ ...rule })) }
}

// 默认浏览不附加查询参数，允许继续使用原来的手动排序。
export function hasGalleryQuery(options: GalleryOptions) {
  return options.mode !== 'custom' || options.priorities.some(rule => rule.enabled) || hasFilters(options.filters)
}

// 同维度多选仍视为一组筛选。
export function hasFilters(filters: GalleryOptions['filters']) {
  return filters.formats.length > 0 || filters.animated !== null || filters.favorite !== null || filters.tagged !== null
}
