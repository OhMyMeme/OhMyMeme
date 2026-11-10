import { ref, computed } from 'vue'
import { useMessage } from 'naive-ui'
import { api } from '../../shared/bridge'
import type { SettingsData } from '../../shared/generated/bridge'

// 同步执行、轮询及确认状态由 feature 持有。
export function useSyncOverlay(synced: () => void) {
  const message = useMessage()
  const progressVisible = ref(false)
  const progressTitle = ref('同步中...')
  const progressFile = ref('准备中')
  const progressPct = ref('0%')
  const progressSpeed = ref('')
  const progressBar = ref('0%')
  const doneVisible = ref(false)
  const doneTitle = ref('同步完成')
  const doneDetail = ref('')
  const warningVisible = ref(false)
  const warningResolve = ref<((ok: boolean) => void) | null>(null)
  const warnHide = ref(false)
  let pollTimer: ReturnType<typeof setInterval> | null = null
  const progressValue = computed(() => { const n = parseFloat(progressBar.value); return Number.isFinite(n) ? n : 0 })
  function formatSpeed(bytesPerSec: number) {
    if (bytesPerSec >= 1048576) return (bytesPerSec / 1048576).toFixed(1) + ' MB/s'
    if (bytesPerSec >= 1024) return (bytesPerSec / 1024).toFixed(1) + ' KB/s'
    return bytesPerSec.toFixed(0) + ' B/s'
  }
  function showToast(msg: string) { message.info(msg, { duration: 1600 }) }
  async function showUploadWarning(): Promise<boolean> {
    const s = await api('get_settings') as unknown as Pick<SettingsData, 'sync_delete_remote' | 'sync_hide_upload_warning'> | null
    if (!s || !s.sync_delete_remote || s.sync_hide_upload_warning) return true
    return new Promise(resolve => { warningResolve.value = resolve; warnHide.value = false; warningVisible.value = true })
  }
  async function confirmWarning() {
    if (warnHide.value) await api('save_settings', { sync_hide_upload_warning: true })
    warningVisible.value = false
    warningResolve.value?.(true)
    warningResolve.value = null
  }
  function cancelWarning() {
    warningVisible.value = false
    warningResolve.value?.(false)
    warningResolve.value = null
  }
  async function start(method: string, title: string, progressSetting: string, doneSetting: string) {
    const s = await api('get_settings') as unknown as { [key: string]: boolean | undefined } | null
    const showProgress = s ? s[progressSetting] !== false : true
    const showDone = s ? s[doneSetting] !== false : true
    if (!await showUploadWarning()) return
    if (showProgress) {
      progressTitle.value = title
      progressFile.value = '准备中...'
      progressPct.value = '0%'
      progressSpeed.value = ''
      progressBar.value = '0%'
      progressVisible.value = true
      if (pollTimer) clearInterval(pollTimer)
      pollTimer = setInterval(async () => {
        const p = await api('get_sync_progress') as unknown as { status?: string; current_file?: string; progress?: number; speed?: number } | null
        if (!p || p.status === 'idle') return
        progressFile.value = p.current_file || ''
        progressPct.value = (p.progress || 0) + '%'
        progressBar.value = (p.progress || 0) + '%'
        if (p.speed) progressSpeed.value = formatSpeed(p.speed)
      }, 300)
    }
    const r = await api(method) as unknown as { ok?: boolean; uploaded?: number; downloaded?: number; error?: string } | null
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
    if (showProgress) progressVisible.value = false
    if (r && r.ok) {
      const cnt = r.uploaded || r.downloaded || 0
      showToast('完成: ' + cnt + ' 个')
      if (showDone) { doneTitle.value = title + '完成'; doneDetail.value = '成功 ' + cnt + ' 个'; doneVisible.value = true }
      synced()
    } else showToast('失败: ' + ((r && r.error) || '未知错误'))
  }
  function hideProgress() { progressVisible.value = false; if (pollTimer) { clearInterval(pollTimer); pollTimer = null } }
  function hideDone() { doneVisible.value = false }
  return { progressVisible, progressTitle, progressFile, progressPct, progressSpeed, progressValue, doneVisible, doneTitle, doneDetail, warningVisible, warnHide, start, hideProgress, hideDone, confirmWarning, cancelWarning }
}
