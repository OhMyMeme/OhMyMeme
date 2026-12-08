import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({ api: vi.fn(), info: vi.fn() }))
vi.mock('../../src/ohmymeme/presentation/frontend/main/shared/bridge', () => ({ api: mocks.api }))
vi.mock('naive-ui', () => ({ useMessage: () => ({ info: mocks.info }) }))

import { useImportMenu } from '../../src/ohmymeme/presentation/frontend/main/features/imports/useImportMenu'
import { useSyncOverlay } from '../../src/ohmymeme/presentation/frontend/main/features/sync/useSyncOverlay'

beforeEach(() => { mocks.api.mockReset(); mocks.info.mockReset() })

describe('presentation feature flows', () => {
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
})
