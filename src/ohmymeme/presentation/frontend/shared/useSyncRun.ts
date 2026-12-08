import { reactive, ref } from 'vue'
import type { MainBridgeApi, SettingsData } from '../main/shared/generated/bridge'

export type SyncDirection = 'push' | 'pull'
type SyncSettings = { [K in keyof SettingsData]?: SettingsData[K] | null }
type SyncMethods = Pick<MainBridgeApi, 'sync_preview' | 'sync_push' | 'sync_pull' | 'get_sync_progress'>
type Call = (method: keyof SyncMethods, ...args: (string | boolean)[]) => Promise<unknown>

export interface SyncPreview {
  direction: SyncDirection
  target: string
  transfer_candidates: number
  delete_count: number
  replace_count: number
  approval: string
  error?: string
}

interface SyncResult {
  outcome?: 'completed' | 'partial' | 'cancelled' | 'failed'
  uploaded?: number
  downloaded?: number
  skipped?: number
  deleted?: number
  removed_local?: number
  errors?: number
  committed?: boolean
  final_manifest_committed?: boolean
  heartbeat_manifest_committed?: boolean
  cleanup_pending?: boolean
  refresh_failed?: boolean
  removal_interrupted?: boolean
  error?: string
  failed_files?: { filename: string; error: string }[]
}

const outcomeText = { completed: '完成', partial: '部分完成', cancelled: '已取消', failed: '失败' }

export function useSyncRun(call: Call, readSettings: () => SyncSettings | Promise<SyncSettings>, onCommit?: () => void) {
  const busy = ref(false)
  const view = reactive({
    preview: null as SyncPreview | null,
    progressVisible: false, progressTitle: '', progressFile: '', progressValue: 0,
    progressSpeed: '', doneVisible: false, doneTitle: '', doneDetail: '',
  })
  let awaitingConfirmation: ((approved: boolean) => void) | null = null
  let timer: ReturnType<typeof setInterval> | undefined
  let pollingVersion = 0
  let disposed = false
  let running: (() => void) | undefined

  function confirm(approved: boolean) {
    const resolve = awaitingConfirmation
    awaitingConfirmation = null
    view.preview = null
    resolve?.(approved)
  }

  function hideProgress() {
    view.progressVisible = false
    pollingVersion++
    clearInterval(timer)
    timer = undefined
  }

  function showResult(direction: SyncDirection, result: SyncResult, open: boolean) {
    const upload = direction === 'push'
    const action = upload ? '上传' : '下载'
    const outcome = result.outcome ?? 'failed'
    view.doneTitle = action + outcomeText[outcome]
    const transferred = result.uploaded ?? result.downloaded
    const counts = transferred === undefined ? '' :
      `${action} ${transferred} 个，跳过 ${result.skipped ?? 0} 个，删除${upload ? '远端' : '本地'} ${result.deleted ?? result.removed_local ?? 0} 个，错误 ${result.errors ?? 0} 项。`
    const index = result.final_manifest_committed === undefined ? '' :
      `${upload ? '远端' : '本地'}索引${result.final_manifest_committed ? '已提交。' : '未完成最终提交。'}`
    const issues = (result.failed_files ?? []).slice(0, 5).map(file => [file.filename, file.error].filter(Boolean).join('：'))
    const next = result.cleanup_pending ? '请重新启动应用，让图库完成恢复，再检查文件。' :
      result.refresh_failed ? '请在主窗口重新搜索以刷新图库。' :
      outcome !== 'completed' ? '请检查连接或相关文件，再发起同步并查看新的预览。' : ''
    const heartbeat = result.heartbeat_manifest_committed && !result.final_manifest_committed
      ? '远端已收到阶段性索引。' : ''
    view.doneDetail = [counts, index, heartbeat, result.error, ...issues,
      result.removal_interrupted ? '删除阶段提前结束。' : '', next].filter(Boolean).join('\n')
    view.doneVisible = open || outcome === 'failed' || outcome === 'partial' ||
      (outcome === 'cancelled' && result.committed === true)
  }

  async function start(direction: SyncDirection) {
    if (busy.value || disposed) return
    busy.value = true
    view.doneVisible = false
    const upload = direction === 'push'
    view.progressTitle = upload ? '正在准备上传' : '正在准备下载'
    view.progressFile = '正在读取同步预览'
    view.progressValue = 0
    view.progressSpeed = ''
    try {
      const settings = await readSettings()
      if (disposed) return
      const remove = (upload ? settings.sync_delete_remote : settings.sync_remove_local) === true
      const showDone = (upload ? settings.show_upload_done : settings.show_download_done) !== false
      const preview = await call('sync_preview', direction, remove) as SyncPreview | null
      if (disposed) return
      if (!preview?.approval || preview.direction !== direction) {
        showResult(direction, { error: preview?.error || '无法读取同步预览' }, true)
        return
      }
      if (remove || preview.replace_count > 0) {
        hideProgress()
        view.preview = preview
        if (!await new Promise<boolean>(resolve => { awaitingConfirmation = resolve })) return
        if (disposed) return
      }
      const startedAt = Date.now() / 1000
      const status = upload ? 'uploading' : 'downloading'
      view.progressTitle = upload ? '正在上传到远端' : '正在从远端下载'
      view.progressFile = '正在准备传输'
      view.progressValue = 0
      view.progressSpeed = ''
      running = () => {
        view.progressVisible = true
        if (timer !== undefined) return
        const version = ++pollingVersion
        let pending = false
        timer = setInterval(async () => {
          if (pending) return
          pending = true
          try {
            const state = await call('get_sync_progress') as { status?: string; start_time?: number; progress?: number; current_file?: string; speed?: number } | null
            if (version !== pollingVersion || state?.status !== status || (state.start_time ?? 0) < startedAt) return
            view.progressValue = state.progress ?? 0
            view.progressFile = state.current_file || '正在准备传输'
            view.progressSpeed = state.speed ? `${(state.speed / 1024).toFixed(1)} KB/s` : ''
          } catch {
            if (version === pollingVersion) view.progressFile = '暂时无法读取进度，正在等待同步结果'
          } finally {
            pending = false
          }
        }, 300)
      }
      if (view.progressVisible || (upload ? settings.show_upload_progress : settings.show_download_progress) !== false) running()
      const result = await call(upload ? 'sync_push' : 'sync_pull', remove, preview.approval) as SyncResult | null
      if (disposed) return
      if (result?.committed) {
        try { onCommit?.() }
        catch { result.refresh_failed = true }
      }
      showResult(direction, result ?? { error: '未收到同步结果' }, showDone)
    } catch {
      if (!disposed) showResult(direction, { error: '无法读取同步结果，请检查后端连接。' }, true)
    } finally {
      confirm(false)
      running = undefined
      hideProgress()
      busy.value = false
    }
  }

  function reopen() {
    if (running) running()
    else if (busy.value && !view.preview) view.progressVisible = true
    else if (!busy.value && view.doneTitle) view.doneVisible = true
  }

  function dispose() {
    disposed = true
    confirm(false)
    hideProgress()
  }

  return { busy, view, start, confirm, hideProgress, reopen, dispose }
}
