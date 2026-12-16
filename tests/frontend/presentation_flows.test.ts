import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({ api: vi.fn(), info: vi.fn() }))
vi.mock('../../src/ohmymeme/presentation/frontend/main/shared/bridge', () => ({ api: mocks.api }))
vi.mock('naive-ui', () => ({ useMessage: () => ({ info: mocks.info }) }))

import { useImportMenu } from '../../src/ohmymeme/presentation/frontend/main/features/imports/useImportMenu'
import { useSyncOverlay } from '../../src/ohmymeme/presentation/frontend/main/features/sync/useSyncOverlay'
import { connectionKey } from '../../src/ohmymeme/presentation/frontend/shared/extension-state'

const targets = ['甲', '乙', '丙'].map((label, index) => ({
  plugin_id: `store.${index}`, service_id: 'objects', label, can_use: true, reason: '',
}))
const keys = targets.map(connectionKey)

beforeEach(() => { mocks.api.mockReset(); mocks.info.mockReset() })

describe('presentation feature flows', () => {
  it('requires confirmation for migration even without deletions or replacements', async () => {
    mocks.api.mockImplementation(async (method: string) => method === 'sync_preview'
      ? { direction: 'push', approval: 'bound', migration_version: 3, delete_count: 0, replace_count: 0 } : {})
    const sync = useSyncOverlay(vi.fn())
    const run = sync.start('push', targets.slice(0, 1))
    await vi.waitFor(() => expect(sync.view.preview?.migration_version).toBe(3))
    sync.confirm(false)
    await run
    expect(mocks.api.mock.calls.some(([method]) => method === 'sync_push')).toBe(false)
  })

  it('passes the selected folder grouping option and refreshes on success', async () => {
    mocks.api.mockResolvedValue({ ok: true, imported: 2 })
    const imported = vi.fn()
    const menu = useImportMenu(imported)
    menu.open()
    menu.makeGroup.value = false
    await menu.importFolder()
    expect(mocks.api).toHaveBeenCalledWith('import_folder', false)
    expect(menu.visible.value).toBe(false)
    expect(menu.pending.value).toBe(false)
    expect(imported).toHaveBeenCalledOnce()
  })

  it.each(['push', 'pull'] as const)('confirms the %s direction and binds the deletion option despite the old preference', async direction => {
    mocks.api.mockImplementation(async (method: string) => {
      if (method === 'get_settings') return { sync_delete_remote: direction === 'push', sync_remove_local: direction === 'pull', sync_hide_upload_warning: true, show_upload_progress: false, show_download_progress: false }
      if (method === 'sync_preview') return { direction, approval: 'bound', target: 'test', delete_count: 2 }
      if (method === `sync_${direction}`) return { outcome: 'completed', committed: true, [direction === 'push' ? 'uploaded' : 'downloaded']: 3 }
      return null
    })
    const synced = vi.fn()
    const sync = useSyncOverlay(synced)
    const run = sync.start(direction)
    await vi.waitFor(() => expect(sync.view.preview?.direction).toBe(direction))
    expect(mocks.api).toHaveBeenCalledWith('sync_preview', direction, true)
    await sync.start(direction)
    expect(mocks.api.mock.calls.filter(([method]) => method === 'sync_preview')).toHaveLength(1)
    sync.confirm(true)
    await run
    expect(mocks.api).toHaveBeenCalledWith(`sync_${direction}`, true, 'bound')
    expect(sync.view.doneVisible).toBe(true)
    expect(synced).toHaveBeenCalledOnce()
  })

  it('keeps partial and cancelled results available after a rejection and can start again', async () => {
    let attempt = 0
    mocks.api.mockImplementation(async (method: string) => {
      if (method === 'get_settings') return { show_download_done: false }
      if (method === 'sync_preview') return { direction: 'pull', approval: 'bound', replace_count: 0 }
      if (method === 'sync_pull') {
        attempt++
        if (attempt === 1) throw new Error('disconnected')
        if (attempt === 2) return { outcome: 'partial', committed: true, downloaded: 3, skipped: 1, errors: 1, final_manifest_committed: false }
        return { outcome: 'cancelled', committed: true, downloaded: 2, removed_local: 1, final_manifest_committed: true }
      }
      return null
    })
    const refresh = vi.fn()
    const sync = useSyncOverlay(refresh)
    await sync.start('pull')
    expect(sync.view.doneTitle).toBe('下载失败')
    expect(sync.busy.value).toBe(false)
    expect(sync.view.progressVisible).toBe(false)
    await sync.start('pull')
    expect(sync.view.doneTitle).toBe('下载部分完成')
    expect(sync.view.doneDetail).toContain('下载 3 个，跳过 1 个')
    expect(sync.view.doneDetail).toContain('本地索引未完成最终提交')
    await sync.start('pull')
    expect(sync.view.doneVisible).toBe(true)
    sync.view.doneVisible = false
    sync.reopen()
    expect(sync.view.doneVisible).toBe(true)
    expect(sync.view.doneTitle).toBe('下载已取消')
    expect(sync.view.doneDetail).toContain('删除本地 1 个')
    expect(refresh).toHaveBeenCalledTimes(2)
  })

  it('ignores a late poll after backgrounding and reopens running progress', async () => {
    let finishTransfer!: (value: unknown) => void
    let finishPoll!: (value: unknown) => void
    mocks.api.mockImplementation(async (method: string) => {
      if (method === 'get_settings') return {}
      if (method === 'sync_preview') return { direction: 'push', approval: 'bound', replace_count: 0 }
      if (method === 'get_sync_progress') return new Promise(resolve => { finishPoll = resolve })
      return new Promise(resolve => { finishTransfer = resolve })
    })
    const sync = useSyncOverlay(vi.fn())
    const run = sync.start('push')
    await vi.waitFor(() => expect(finishPoll).toBeTypeOf('function'))
    sync.hideProgress()
    sync.reopen()
    expect(sync.view.progressVisible).toBe(true)
    finishPoll({ status: 'uploading', start_time: Date.now() / 1000, progress: 88 })
    await Promise.resolve()
    expect(sync.view.progressValue).toBe(0)
    finishTransfer({ outcome: 'completed' })
    await run
    expect(sync.view.progressVisible).toBe(false)
  })

  it('binds each queued upload to a fresh preview and records failures and skipped targets', async () => {
    let finishFirst!: (value: unknown) => void
    mocks.api.mockImplementation(async (method: string, direction: unknown, option: unknown, key: unknown) => {
      if (method === 'get_settings') return { show_upload_progress: false, show_upload_done: false }
      if (method === 'sync_preview') return { direction, approval: `approval:${key}`, replace_count: 1 }
      if (method === 'sync_push' && key === keys[0]) return new Promise(resolve => { finishFirst = resolve })
      if (method === 'sync_push') return { outcome: 'completed', uploaded: 2, committed: true }
      throw new Error(`Unexpected ${method} ${option}`)
    })
    const committed = vi.fn()
    const sync = useSyncOverlay(committed)
    const run = sync.start('push', targets)
    expect(sync.view.targetPicker?.options.map(option => option.value)).toEqual(keys)
    expect(mocks.api).not.toHaveBeenCalled()
    sync.confirmTargets([...keys].reverse())
    await vi.waitFor(() => expect(sync.view.preview?.label).toBe('甲'))
    sync.confirm(true)
    await vi.waitFor(() => expect(finishFirst).toBeTypeOf('function'))
    expect(mocks.api.mock.calls).toEqual([
      ['get_settings'], ['sync_preview', 'push', false, keys[0]], ['sync_push', false, `approval:${keys[0]}`, keys[0]],
    ])
    finishFirst({ error: '预览已过期' })
    await vi.waitFor(() => expect(sync.view.preview?.label).toBe('乙'))
    sync.confirm(false)
    await vi.waitFor(() => expect(sync.view.preview?.label).toBe('丙'))
    sync.confirm(true)
    await run
    expect(mocks.api.mock.calls.slice(3)).toEqual([
      ['sync_preview', 'push', false, keys[1]], ['sync_preview', 'push', false, keys[2]], ['sync_push', false, `approval:${keys[2]}`, keys[2]],
    ])
    expect(sync.view.doneVisible).toBe(true)
    expect(sync.view.doneDetail).toMatch(/甲 · 失败[\s\S]*预览已过期[\s\S]*乙 · 已取消[\s\S]*丙 · 完成[\s\S]*上传 2 个/)
    expect(committed).toHaveBeenCalledOnce()
  })

  it('allows only one download, closes the picker without starting, and passes a lone target directly', async () => {
    mocks.api.mockImplementation(async (method: string) => {
      if (method === 'get_settings') return { show_download_progress: false }
      if (method === 'sync_preview') return { direction: 'pull', approval: 'approved', replace_count: 0 }
      return { outcome: 'completed', downloaded: 2 }
    })
    const sync = useSyncOverlay(vi.fn())
    const cancelled = sync.start('pull', targets)
    sync.confirmTargets(keys)
    expect(sync.view.targetPicker?.direction).toBe('pull')
    sync.cancelTargets()
    await cancelled
    expect(mocks.api).not.toHaveBeenCalled()

    const selected = sync.start('pull', targets)
    sync.confirmTargets(keys.slice(1, 2))
    await selected
    expect(mocks.api.mock.calls.slice(1)).toEqual([
      ['sync_preview', 'pull', false, keys[1]], ['sync_pull', false, 'approved', keys[1]],
    ])
    mocks.api.mockClear()
    const single = sync.start('pull', targets.slice(0, 1))
    expect(sync.view.targetPicker).toBeNull()
    await single
    expect(mocks.api.mock.calls.slice(1)).toEqual([
      ['sync_preview', 'pull', false, keys[0]], ['sync_pull', false, 'approved', keys[0]],
    ])
  })

  it('applies each service policy independently during a multi-target upload', async () => {
    mocks.api.mockImplementation(async (method: string, _direction: string, _remove: boolean, key: string) => {
      if (method === 'get_settings') return { show_upload_progress: false, sync_delete_remote: true }
      if (method === 'sync_preview') return { direction: 'push', approval: `approval:${key}`, delete_count: 0, replace_count: 0 }
      return { outcome: 'completed', uploaded: 1 }
    })
    const sync = useSyncOverlay(vi.fn())
    const run = sync.start('push', targets.map((row, index) => ({ ...row, policy: {
      sync_delete_remote: index === 0, sync_remove_local: false, sync_auto_fetch_index: false,
      sync_auto_sync: false, sync_auto_remove_local: false, sync_threads: 3,
    } })))
    sync.confirmTargets(keys.slice(0, 2))
    await vi.waitFor(() => expect(sync.busy.value).toBe(false))
    await run
    expect(sync.view.preview).toBeNull()
    expect(mocks.api.mock.calls.slice(1)).toEqual([
      ['sync_preview', 'push', true, keys[0]], ['sync_push', true, `approval:${keys[0]}`, keys[0]],
      ['sync_preview', 'push', false, keys[1]], ['sync_push', false, `approval:${keys[1]}`, keys[1]],
    ])
  })

  it('drops the rest of the queue and ignores a late completion after disposal', async () => {
    let finishTransfer!: (value: unknown) => void
    mocks.api.mockImplementation(async (method: string) => {
      if (method === 'get_settings') return {}
      if (method === 'sync_preview') return { direction: 'push', approval: 'bound', replace_count: 0 }
      return new Promise(resolve => { finishTransfer = resolve })
    })
    const committed = vi.fn()
    const sync = useSyncOverlay(committed)
    const run = sync.start('push', targets)
    sync.confirmTargets(keys)
    await vi.waitFor(() => expect(finishTransfer).toBeTypeOf('function'))
    sync.dispose()
    finishTransfer({ outcome: 'completed', committed: true })
    await run
    expect(mocks.api.mock.calls.filter(([method]) => method === 'sync_preview')).toEqual([
      ['sync_preview', 'push', false, keys[0]],
    ])
    expect(committed).not.toHaveBeenCalled()
    expect(sync.view.progressVisible).toBe(false)
    expect(sync.view.doneVisible).toBe(false)
    expect(sync.busy.value).toBe(false)
  })
})
