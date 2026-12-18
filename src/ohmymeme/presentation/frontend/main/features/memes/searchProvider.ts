import { isObject, extensionRequest } from '../../../shared/extension-state'
import type { SearchResultItem } from '../../shared/generated/bridge'

export type { SearchResultItem }

export const SEARCH_LIMIT = 100

export interface SearchArguments {
  version: 1
  query: string
  image_id: number
  limit: number
}

// 固定 v1 输入只接受单一搜索来源，按 Unicode 字符限制文本长度。
export function searchArguments(query: string, imageId: number): SearchArguments | null {
  const text = query.trim()
  if (!Number.isSafeInteger(imageId) || imageId < 0 || Boolean(text) === (imageId > 0)
    || [...text].length > 500) return null
  return { version: 1, query: text, image_id: imageId, limit: SEARCH_LIMIT }
}

// 插件返回的任何无效条目都会拒绝整份结果，重复 ID 仅保留首次出现位置。
export function searchHitIds(value: unknown, limit = SEARCH_LIMIT): number[] {
  if (!isObject(value) || Object.keys(value).length !== 3 || value['version'] !== 1
    || typeof value['error_code'] !== 'string' || !Array.isArray(value['hits'])
    || value['hits'].length > limit) throw new Error('搜索结果格式无效')
  const ids = new Set<number>()
  for (const hit of value['hits']) {
    if (!isObject(hit) || Object.keys(hit).length !== 2 || typeof hit['id'] !== 'number'
      || !Number.isSafeInteger(hit['id']) || hit['id'] <= 0 || typeof hit['score'] !== 'number'
      || !Number.isFinite(hit['score'])) throw new Error('搜索结果格式无效')
    ids.add(hit['id'])
  }
  if (value['error_code']) throw new Error('搜索未完成，请检查插件设置与授权。')
  return [...ids]
}

// 宿主只允许返回原 ID 的有序子序列及缩略图所需字段。
export async function verifySearchResults(ids: number[], signal: AbortSignal): Promise<SearchResultItem[]> {
  if (!ids.length) return []
  const response = await extensionRequest('/search-results', { ids }, undefined, signal)
  const items = response['items']
  if (response['ok'] !== true || Object.keys(response).length !== 2 || !Array.isArray(items)) throw new Error('图库搜索结果校验失败')
  const verified: SearchResultItem[] = []
  let previous = -1
  for (const item of items) {
    if (!isObject(item) || Object.keys(item).length !== 3 || typeof item['id'] !== 'number'
      || !Number.isSafeInteger(item['id']) || item['id'] <= 0 || typeof item['name'] !== 'string'
      || typeof item['filename'] !== 'string' || !item['filename']) throw new Error('图库搜索结果校验失败')
    const index = ids.indexOf(item['id'])
    if (index <= previous) throw new Error('图库搜索结果校验失败')
    previous = index
    verified.push({ id: item['id'], name: item['name'], filename: item['filename'] })
  }
  return verified
}
