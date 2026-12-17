import { reactive, ref } from 'vue'
import type { MainBridgeApi, SettingsData } from '../main/shared/generated/bridge'
import { connectionKey, type ConnectionTarget } from './extension-state'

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
  migration_version?: number
  target_version?: number
  approval: string
  error?: string
  label?: string
  batch?: boolean
}

interface TargetOption { label: string; value: string }
export interface SyncTargetPicker { direction: SyncDirection; options: TargetOption[] }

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
const requestError = '无法读取同步结果，请检查后端连接。'

export function useSyncRun(call: Call, readSettings: () => SyncSettings | Promise<SyncSettings>, onCommit?: () => void) {
  const busy = ref(false)
  const view = reactive({
    preview: null as SyncPreview | null,
    targetPicker: null as SyncTargetPicker | null,
    progressVisible: false, progressTitle: '', progressFile: '', progressValue: 0,
    progressSpeed: '', doneVisible: false, doneTitle: '', doneDetail: '',
  })
  let awaitingConfirmation: ((approved: boolean) => void) | null = null
  let awaitingTargets: ((targets: TargetOption[]) => void) | null = null
  let timer: ReturnType<typeof setInterval> | undefined
  let pollingVersion = 0
  let disposed = false
  let running: (() => void) | undefined
  let showProgress: boolean | undefined

  function confirmTargets(keys: readonly string[]) {
    const picker = view.targetPicker
    if (!picker) return
    const chosen = picker.options.filter(option => keys.includes(option.value))
    if (!chosen.length || (picker.direction === 'pull' && chosen.length !== 1)) return
    finishPicking(chosen)
  }

  function finishPicking(targets: TargetOption[]) {
    const resolve = awaitingTargets
    awaitingTargets = null
    view.targetPicker = null
    resolve?.(targets)
  }

  function cancelTargets() { finishPicking([]) }

  function confirm(approved: boolean) {
    const resolve = awaitingConfirmation
    awaitingConfirmation = null
    view.preview = null
    resolve?.(approved)
  }

  function stopProgress() {
    view.progressVisible = false
    pollingVersion++
    clearInterval(timer)
    timer = undefined
  }

  function hideProgress() {
    showProgress = false
    stopProgress()
  }

  function describeResult(direction: SyncDirection, result: SyncResult) {
    const upload = direction === 'push'
    const action = upload ? '上传' : '下载'
    const outcome = result.outcome ?? 'failed'
    const transferred = result.uploaded ?? result.downloaded
    const counts = transferred === undefined ? '' :
      `${action} ${transferred} 个，跳过 ${result.skipped ?? 0} 个，删除${upload ? '远端' : '本地'} ${result.deleted ?? result.removed_local ?? 0} 个，错误 ${result.errors ?? 0} 项。`
    const index = result.final_manifest_committed === undefined ? '' :
      `${upload ? '远端' : '本地'}索引${result.final_manifest_committed ? '已提交。' : '未完成最终提交。'}`
    const issues = (result.failed_files ?? []).slice(0, 5).map(file => [file.filename, file.error].filter(Boolean).join('：'))
    const next = result.cleanup_pending ? '请重新启动应用，让图库完成恢复，再检查文件。' :
      result.refresh_failed ? '请在主窗口重新搜索以刷新图库。' :
      outcome !== 'completed' && outcome !== 'cancelled' ? '请检查连接或相关文件，再发起同步并查看新的预览。' : ''
    const heartbeat = result.heartbeat_manifest_committed && !result.final_manifest_committed
      ? '远端已收到阶段性索引。' : ''
    const detail = [counts, index, heartbeat, result.error, ...issues,
      result.removal_interrupted ? '删除阶段提前结束。' : '', next].filter(Boolean).join('\n')
    return { title: action + outcomeText[outcome], detail, outcome }
  }

  async function runTarget(direction: SyncDirection, remove: boolean, target: TargetOption | undefined, batch: boolean, ownsRequest?: () => boolean): Promise<SyncResult | null> {
    const upload = direction === 'push'
    const scope = target ? [target.value] : []
    const progressTarget = target ? ` · ${target.label}` : ''
    view.progressTitle = (upload ? '正在准备上传' : '正在准备下载') + progressTarget
    view.progressFile = '正在读取同步预览'
    view.progressValue = 0
    view.progressSpeed = ''
    try {
      const preview = await call('sync_preview', direction, remove, ...scope) as SyncPreview | null
      if (disposed || (ownsRequest && !ownsRequest())) return null
      if (!preview?.approval || preview.direction !== direction) {
        return { error: preview?.error || '无法读取同步预览' }
      }
      if (ownsRequest || preview.migration_version || preview.delete_count > 0 || preview.replace_count > 0 || (!target && remove)) {
        stopProgress()
        const approved = await new Promise<boolean>(resolve => {
          awaitingConfirmation = resolve
          view.preview = { ...preview, ...(target && { label: target.label }), batch }
        })
        if (!approved || disposed || (ownsRequest && !ownsRequest())) return null
      }
      const startedAt = Date.now() / 1000
      const status = upload ? 'uploading' : 'downloading'
      view.progressTitle = (upload ? '正在上传到远端' : '正在从远端下载') + progressTarget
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
      if (showProgress) running()
      const result = await call(upload ? 'sync_push' : 'sync_pull', remove, preview.approval, ...scope) as SyncResult | null
      if (disposed) return null
      if (result?.committed) {
        try { onCommit?.() }
        catch { return { ...result, refresh_failed: true } }
      }
      return result ?? { error: '未收到同步结果' }
    } catch {
      return { error: requestError }
    } finally {
      running = undefined
      stopProgress()
    }
  }

  async function start(direction: SyncDirection, targets?: readonly ConnectionTarget[], ownsRequest?: () => boolean) {
    if (busy.value || disposed) return
    const options = new Map<string, TargetOption>()
    for (const row of targets ?? []) {
      if (!row.can_use) continue
      const value = connectionKey(row)
      const label = targets?.some(other => other.can_use && other.label === row.label && connectionKey(other) !== value)
        ? `${row.label}（${row.plugin_id} / ${row.service_id}）` : row.label
      options.set(value, { label, value })
    }
    let chosen: (TargetOption | undefined)[] = targets ? [...options.values()] : [undefined]
    if (!chosen.length) return
    busy.value = true
    view.doneVisible = false
    const upload = direction === 'push'
    showProgress = undefined
    view.progressTitle = upload ? '正在准备上传' : '正在准备下载'
    view.progressFile = '正在读取同步设置'
    view.progressValue = 0
    view.progressSpeed = ''
    try {
      if (chosen.length > 1) {
        chosen = await new Promise<TargetOption[]>(resolve => {
          awaitingTargets = resolve
          view.targetPicker = { direction, options: [...options.values()] }
        })
        if (disposed || !chosen.length) return
      }
      const settings = await readSettings()
      if (disposed) return
      const showDone = (upload ? settings.show_upload_done : settings.show_download_done) !== false
      showProgress ??= (upload ? settings.show_upload_progress : settings.show_download_progress) !== false
      const batch = chosen.length > 1
      const results = []
      for (const target of chosen) {
        const policy = target ? targets?.find(row => connectionKey(row) === target.value)?.policy : settings
        const remove = (upload ? policy?.sync_delete_remote : policy?.sync_remove_local) === true
        if (ownsRequest && !ownsRequest()) return
        const result = await runTarget(direction, remove, target, batch, ownsRequest)
        if (disposed) return
        if (!result && !batch) return '已取消同步'
        results.push({ target, committed: result?.committed, ...describeResult(direction, result ?? { outcome: 'cancelled' }) })
      }
      const first = results[0]!
      if (batch) {
        view.doneTitle = '多目标上传结果'
        view.doneDetail = results.map(({ target, outcome, detail }) =>
          [`${target?.label} · ${outcomeText[outcome]}`, detail].filter(Boolean).join('\n')
        ).join('\n\n')
        view.doneVisible = showDone || results.some(({ outcome }) => outcome !== 'completed')
      } else {
        view.doneTitle = first.title
        view.doneDetail = [first.target?.label, first.detail].filter(Boolean).join('\n')
        view.doneVisible = showDone || first.outcome === 'failed' || first.outcome === 'partial' ||
          (first.outcome === 'cancelled' && first.committed === true)
      }
      return view.doneTitle
    } catch {
      if (!disposed) {
        view.doneTitle = (upload ? '上传' : '下载') + outcomeText.failed
        view.doneDetail = requestError
        view.doneVisible = true
        return view.doneTitle
      }
    } finally {
      stopProgress()
      busy.value = false
    }
  }

  function reopen() {
    if (busy.value && !view.preview && !view.targetPicker) {
      showProgress = true
      if (running) running()
      else view.progressVisible = true
    } else if (!busy.value && view.doneTitle) view.doneVisible = true
  }

  function dispose() {
    disposed = true
    cancelTargets()
    confirm(false)
    hideProgress()
    view.doneVisible = false
  }

  return { busy, view, start, confirm, confirmTargets, cancelTargets, hideProgress, reopen, dispose }
}
