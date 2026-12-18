import { afterEach, describe, expect, it, vi } from 'vitest'
import { searchArguments, searchHitIds, verifySearchResults } from '../../src/ohmymeme/presentation/frontend/main/features/memes/searchProvider'

afterEach(() => vi.unstubAllGlobals())

describe('搜索提供方 v1 协议', () => {
  it('仅接受单一搜索来源以及长度和 ID 边界', () => {
    expect(searchArguments(' 猫猫 ', 0)).toEqual({ version: 1, query: '猫猫', image_id: 0, limit: 100 })
    expect(searchArguments('', 12)).toEqual({ version: 1, query: '', image_id: 12, limit: 100 })
    expect(searchArguments('x', 12)).toBeNull()
    expect(searchArguments(' ', 0)).toBeNull()
    expect(searchArguments('', -1)).toBeNull()
    expect(searchArguments('', 1.5)).toBeNull()
    expect(searchArguments('😀'.repeat(500), 0)).not.toBeNull()
    expect(searchArguments('😀'.repeat(501), 0)).toBeNull()
  })

  it('严格校验输出并保持去重后的排名', () => {
    const result = { version: 1, error_code: '', hits: [{ id: 3, score: 1.5 }, { id: 1, score: -1 }, { id: 3, score: 0.5 }] }
    expect(searchHitIds(result)).toEqual([3, 1])
    expect(searchHitIds({ ...result, hits: [] })).toEqual([])
    expect(() => searchHitIds(result, 2)).toThrow()
    for (const id of [0, -1, 1.5, '3', Number.MAX_SAFE_INTEGER + 1]) expect(() => searchHitIds({ ...result, hits: [{ id, score: 1 }] })).toThrow()
    for (const score of [NaN, Infinity, -Infinity, '1', null]) expect(() => searchHitIds({ ...result, hits: [{ id: 1, score }] })).toThrow()
    expect(() => searchHitIds({ ...result, error_code: 'unavailable' })).toThrow('搜索未完成，请检查插件设置与授权。')
    expect(() => searchHitIds({ ...result, version: 2 })).toThrow()
    expect(() => searchHitIds({ ...result, extra: true })).toThrow()
  })

  it('仅允许宿主返回请求 ID 的有序子序列', async () => {
    const signal = new AbortController().signal
    for (const ids of [[5, 3], [], [9], [3, 5], [5, 5]]) {
      const items = ids.map(id => ({ id, name: `meme ${id}`, filename: `f${id}.png` }))
      const fetcher = vi.fn(async () => ({ ok: true, json: async () => ({ ok: true, status: 'success', data: { ok: true, items }, failures: [] }) }))
      vi.stubGlobal('fetch', fetcher)
      const result = verifySearchResults([5, 4, 3], signal)
      if (ids.length === 0 || ids[0] === 5 && ids[1] === 3) await expect(result).resolves.toEqual(items)
      else await expect(result).rejects.toThrow('图库搜索结果校验失败')
      expect(fetcher).toHaveBeenCalledWith('/api/extensions/search-results', expect.objectContaining({ method: 'POST', body: '{"ids":[5,4,3]}', signal }))
    }
  })

  it('拒绝旧 ID 响应、缺失字段和非法精简结果，并跳过空命中的请求', async () => {
    const signal = new AbortController().signal
    const item = { id: 5, name: 'meme 5', filename: 'f5.png' }
    for (const data of [
      { ok: true, ids: [5] }, { ok: false, items: [item] }, { ok: true, items: null },
      { ok: true, items: [{ ...item, id: '5' }] }, { ok: true, items: [{ ...item, name: null }] },
      { ok: true, items: [{ id: 5, name: 'meme 5' }] }, { ok: true, items: [{ ...item, filename: '' }] },
      { ok: true, items: [{ ...item, extra: true }] }, { ok: true, items: [null] },
    ]) {
      vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ ok: true, status: 'success', data, failures: [] }) })))
      await expect(verifySearchResults([5], signal)).rejects.toThrow('图库搜索结果校验失败')
    }
    const fetcher = vi.fn()
    vi.stubGlobal('fetch', fetcher)
    await expect(verifySearchResults([], signal)).resolves.toEqual([])
    expect(fetcher).not.toHaveBeenCalled()
  })
})
