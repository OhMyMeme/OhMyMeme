import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPluginState, pluginStatusText, syncProvider } from '../../src/ohmymeme/presentation/frontend/shared/plugin-state'

// 创建只有状态快照的响应，不触发插件操作。
function snapshot(plugins: unknown[]) { return { ok: true, json: async () => ({ plugins }) } }

afterEach(() => { vi.unstubAllGlobals() })

describe('共享插件状态门禁', () => {
  it('starts closed, requires explicit can_use and never substitutes another backend', async () => {
    const state = createPluginState()
    expect(state.canUse('sync.ftp')).toBe(false)
    vi.stubGlobal('fetch', vi.fn(async () => snapshot([
      { id: 'sync.ftp', enabled: true, available: true },
      { id: 'sync.s3', enabled: false, configured_enabled: false, effective_enabled: true, can_use: true },
    ])))
    await state.refresh()
    expect(state.canUse('sync.ftp')).toBe(false)
    expect(state.canUse('sync.s3')).toBe(true)
    expect(state.canUse(syncProvider('ftp'))).toBe(false)
    expect(syncProvider('unknown')).toBe('')
  })

  it('coalesces requests, revokes on failure and retries without enabling workers', async () => {
    const state = createPluginState()
    const fetcher = vi.fn().mockResolvedValueOnce(snapshot([{ id: 'source.qqnt', can_use: true }]))
      .mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(snapshot([{ id: 'source.qqnt', can_use: true }]))
    vi.stubGlobal('fetch', fetcher)
    const first = state.refresh()
    expect(state.refresh()).toBe(first)
    await first
    expect(state.canUse('source.qqnt')).toBe(true)
    await state.refresh()
    expect(state.canUse('source.qqnt')).toBe(false)
    expect(state.error.value).toContain('重试')
    await state.refresh()
    expect(state.error.value).toBe('')
    expect(state.canUse('source.qqnt')).toBe(true)
    expect(fetcher.mock.calls.every(call => call[0] === '/api/plugins')).toBe(true)
  })

  it('rejects malformed responses and ignores in-flight snapshots predating a mutation', async () => {
    const state = createPluginState()
    let resolveOld: (value: unknown) => void = () => {}
    vi.stubGlobal('fetch', vi.fn().mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
      .mockResolvedValueOnce(snapshot([{ id: 'sync.ftp', can_use: false }]))
      .mockResolvedValueOnce({ ok: true, json: async () => ({}) }))
    const old = state.refresh()
    await state.invalidate()
    resolveOld(snapshot([{ id: 'sync.ftp', can_use: true }]))
    await old
    expect(state.canUse('sync.ftp')).toBe(false)
    expect(await state.refresh()).toBe(false)
    expect(state.error.value).not.toBe('')
  })

  it('shares same-window refresh events and re-queries on focus/visibility without polling', async () => {
    vi.resetModules()
    const { usePluginState, notifyPluginStateChanged } = await import('../../src/ohmymeme/presentation/frontend/shared/plugin-state')
    let usable = false
    const fetcher = vi.fn(async () => snapshot([{ id: 'sync.ftp', can_use: usable }]))
    vi.stubGlobal('fetch', fetcher)
    const Component = defineComponent({
      setup() { const state = usePluginState(); return () => h('span', String(state.canUse('sync.ftp'))) },
    })
    const one = mount(Component)
    const two = mount(Component)
    await flushPromises()
    expect(fetcher).toHaveBeenCalledTimes(1)
    usable = true
    notifyPluginStateChanged()
    await flushPromises()
    expect(one.text()).toBe('true')
    expect(two.text()).toBe('true')
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(fetcher).toHaveBeenCalledTimes(3)
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(fetcher).toHaveBeenCalledTimes(4)
    one.unmount()
    two.unmount()
    window.dispatchEvent(new Event('focus'))
    expect(fetcher).toHaveBeenCalledTimes(4)
  })

  it('explains pending restart and dependency failures in Chinese without claiming running state', () => {
    expect(pluginStatusText({ id: 'sync.ftp', pending_restart: true, configured_enabled: false, effective_enabled: true, can_use: true })).toContain('待重启生效（配置：禁用，本进程：启用）')
    const missing = pluginStatusText({ id: 'sync.s3', can_use: false, compatible: false, missing_modules: ['boto3'], reason: 'dependency_missing' })
    expect(missing).toContain('缺少依赖：boto3')
    expect(missing).toContain('依赖不满足')
    expect(missing).not.toContain('版本不兼容')
    expect(pluginStatusText({ id: 'sync.ftp', can_use: true })).toBe('本进程可用（按需启动）')
  })
})
