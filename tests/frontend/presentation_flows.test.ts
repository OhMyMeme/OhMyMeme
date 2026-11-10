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

  it('waits for upload confirmation and executes the selected sync method', async () => {
    mocks.api.mockImplementation(async (method: string) => {
      if (method === 'get_settings') return { sync_delete_remote: true, show_upload_progress: false, show_upload_done: true }
      if (method === 'sync_push') return { ok: true, uploaded: 3 }
      return null
    })
    const synced = vi.fn()
    const sync = useSyncOverlay(synced)
    const run = sync.start('sync_push', '上传中', 'show_upload_progress', 'show_upload_done')
    await vi.waitFor(() => expect(sync.warningVisible.value).toBe(true))
    expect(mocks.api).not.toHaveBeenCalledWith('sync_push')
    await sync.confirmWarning()
    await run
    expect(mocks.api).toHaveBeenCalledWith('sync_push')
    expect(sync.doneVisible.value).toBe(true)
    expect(synced).toHaveBeenCalledOnce()
  })
})
