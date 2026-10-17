<script setup lang="ts">
import { ref, computed, onUnmounted, watch } from 'vue'
import type { Ref } from 'vue'
import { NCheckbox, NSelect, NInputNumber, NButton, NModal, NProgress } from 'naive-ui'
import { api } from '../../shared/bridge'
import { settings, markDirty, showToast, collectSync, activeGroup } from '../../shared/store'
import { connectionKey, useConnectionState } from '../../../shared/extension-state'

// 解包桥接返回值（api 可能返回 Promise 或同步值）
async function call(method: string, ...args: unknown[]): Promise<any> {
  return await api(method, ...args)
}

// ===== 云端同步 =====
// 只选择插件声明的对象存储服务，详细配置和测试由插件 iframe 提供。
const connections = useConnectionState()
const showSyncExtra = connections.canUse
const selecting = ref(false)
const selectedConnection = computed(() => connections.reference.value ? connectionKey(connections.reference.value) : connections.selected.value === null ? 'unconfigured' : 'none')
const connectionOptions = computed(() => {
  const options: { label: string; value: string; disabled?: boolean }[] = [{ label: '无连接', value: 'none' }]
  if (connections.selected.value === null) options.push({ label: '尚未配置连接', value: 'unconfigured', disabled: true })
  for (const row of connections.connections.value) {
    const available = connections.canUseCandidate(row)
    options.push({ label: row.label + (available ? '' : '（' + (row.reason || '服务不可用') + '）'), value: connectionKey(row), disabled: !available })
  }
  const current = connections.reference.value
  if (current && !options.some(row => row.value === connectionKey(current))) {
    options.push({ label: current.plugin_id + ' / ' + current.service_id + '（' + connections.reason.value + '）', value: connectionKey(current), disabled: true })
  }
  return options
})
async function selectConnection(value: string) {
  if (selecting.value) return
  const row = connections.connections.value.find(candidate => connectionKey(candidate) === value)
  if (value !== 'none' && (!row || !connections.canUseCandidate(row))) return
  selecting.value = true
  const accepted = await connections.select(row ? { plugin_id: row.plugin_id, service_id: row.service_id, arguments: {} } : {})
  selecting.value = false
  if (!accepted) showToast('连接状态未就绪：' + connections.reason.value)
}
const syncStatus = ref('')

// 检查同步状态：真实方法为 check_sync_status，返回同步差异明细
async function checkSyncStatus() {
  if (!showSyncExtra.value) return
  const sync = collectSync()
  await call('save_settings', sync)
  if (!showSyncExtra.value) return
  const r = await call('check_sync_status')
  if (!r || !r.ok) { syncStatus.value = '检查失败: ' + ((r && r.error) || '未知错误'); return }
  if (r.synced) {
    syncStatus.value = '本地云端已同步（本地 ' + r.local_count + ' 个，云端 ' + r.remote_count + ' 个）'
    showToast('本地云端已同步')
    return
  }
  let msg = '本地共 ' + r.local_count + ' 个，云端共 ' + r.remote_count + ' 个'
  if (r.local_extra > 0) msg += '，本地多余 ' + r.local_extra + ' 个'
  if (r.local_missing > 0) msg += '，本地缺少 ' + r.local_missing + ' 个'
  syncStatus.value = msg
  showToast('同步状态：' + msg)
}

// ===== 孤儿文件 =====
let orphanFiles: any[] = []
const orphanStatus = ref('')
const orphanDeleteDisabled = ref(true)

// 仅对可用的选定同步后端扫描孤儿文件。
async function scanOrphans() {
  if (!showSyncExtra.value) return
  orphanStatus.value = '扫描中...'
  const r = await call('get_remote_orphans', false)
  if (!r || !r.ok) { orphanStatus.value = '扫描失败: ' + ((r && r.error) || '未知错误'); return }
  orphanFiles = r.orphans || []
  orphanStatus.value = orphanFiles.length ? '发现 ' + orphanFiles.length + ' 个孤儿文件' : '无孤儿文件'
  orphanDeleteDisabled.value = orphanFiles.length === 0
}

// 仅对可用的选定同步后端删除已扫描孤儿。
async function deleteOrphans() {
  if (!showSyncExtra.value) return
  if (!orphanFiles.length) return
  const r = await call('get_remote_orphans', true)
  if (!r || !r.ok) { orphanStatus.value = '删除失败: ' + ((r && r.error) || '未知错误'); return }
  orphanStatus.value = '已删除 ' + r.removed + ' 个孤儿文件'
  orphanFiles = []
  orphanDeleteDisabled.value = true
}

// ===== 同步进度 =====
const showProgress = ref(false)
const progressTitle = ref('')
const progressFile = ref('')
const progress = ref(0)
const progressSpeed = ref('')
const showDone = ref(false)
const doneTitle = ref('')
const doneDetail = ref('')
let syncPollTimer: ReturnType<typeof setInterval> | null = null
let syncBg = false

function formatSpeed(bytesPerSec: number): string {
  if (bytesPerSec >= 1048576) return (bytesPerSec / 1048576).toFixed(1) + ' MB/s'
  if (bytesPerSec >= 1024) return (bytesPerSec / 1024).toFixed(1) + ' KB/s'
  return bytesPerSec.toFixed(0) + ' B/s'
}

// 上传前确认（仅在删除远端且未勾选不再提醒时；保留「不再提醒」NCheckbox）
const warningShow = ref(false)
const warningHide = ref(false)
let warningResolve: ((v: boolean) => void) | null = null

function showUploadWarning(): Promise<boolean> {
  const sync = collectSync()
  if (!sync.sync_delete_remote) return Promise.resolve(true)
  if (sync.sync_hide_upload_warning) return Promise.resolve(true)
  warningHide.value = false
  warningShow.value = true
  return new Promise<boolean>((resolve) => { warningResolve = resolve })
}

// 用户确认后：勾选不再提醒则持久化 sync_hide_upload_warning，再继续上传
async function confirmUploadWarning() {
  const resolve = warningResolve
  warningResolve = null
  if (warningHide.value) {
    settings.sync_hide_upload_warning = true
    markDirty()
    await call('save_settings', { sync_hide_upload_warning: true })
  }
  warningShow.value = false
  resolve?.(true)
}

function cancelUploadWarning() {
  const resolve = warningResolve
  warningResolve = null
  warningShow.value = false
  resolve?.(false)
}

const pushBusy = ref(false)
const pullBusy = ref(false)

type SyncProgressKey = 'show_upload_progress' | 'show_download_progress'
type SyncDoneKey = 'show_upload_done' | 'show_download_done'

// 带进度的同步执行（push/pull 共用）
async function doSyncWithProgress(
  method: string,
  title: string,
  progressKey: SyncProgressKey,
  doneKey: SyncDoneKey,
  busy: Ref<boolean>,
) {
  if (!showSyncExtra.value) return
  const warnOk = await showUploadWarning()
  if (!warnOk) return
  if (!showSyncExtra.value) return
  await call('save_settings', collectSync())
  if (!showSyncExtra.value) return

  const wantProgress = settings[progressKey] !== false
  const wantDone = settings[doneKey] !== false

  busy.value = true
  syncStatus.value = ''
  syncBg = false

  if (wantProgress) {
    progressTitle.value = title
    progressFile.value = '准备中...'
    progress.value = 0
    progressSpeed.value = ''
    showProgress.value = true
    syncPollTimer = setInterval(async () => {
      const s = await call('get_sync_progress')
      if (!s || s.status === 'idle') return
      progressFile.value = String(s.current_file ?? '')
      progress.value = Number(s.progress ?? 0)
      if (s.speed) progressSpeed.value = formatSpeed(Number(s.speed))
    }, 300)
  }

  const r = await call(method)
  busy.value = false
  if (syncPollTimer) { clearInterval(syncPollTimer); syncPollTimer = null }
  if (wantProgress && !syncBg) showProgress.value = false

  if (r && r.ok) {
    const uploaded = r.uploaded || r.downloaded || 0
    const skipped = r.skipped || 0
    const errors = r.errors || 0
    syncStatus.value = '完成: 成功 ' + uploaded + ', 跳过 ' + skipped + ', 错误 ' + errors
    if (wantDone) {
      doneTitle.value = title + '完成'
      doneDetail.value = '成功 ' + uploaded + ' 个'
      showDone.value = true
    }
  } else {
    let msg = '失败: ' + ((r && r.error) || '未知错误')
    const ff = (r && r.failed_files) || []
    if (ff.length) {
      const errs = ff.filter((f: any) => f.status !== 'unknown')
      const unknowns = ff.filter((f: any) => f.status === 'unknown')
      const parts: string[] = []
      if (errs.length) parts.push('失败 ' + errs.length + ' 个: ' + errs.slice(0, 5).map((f: any) => f.filename || '?').join(', '))
      if (unknowns.length) parts.push(unknowns.length + ' 个删除结果不确定，将在下次同步时复核')
      msg += '（' + parts.join('；') + '）'
    }
    syncStatus.value = msg
  }

  // 刷新主窗口：统一走 shared/bridge.api，禁止直调 pywebview
  api('refresh_memes')
  api('refresh_tags')
  api('refresh_collections')
}

function syncPush() { doSyncWithProgress('sync_push', '上传中...', 'show_upload_progress', 'show_upload_done', pushBusy) }
function syncPull() { doSyncWithProgress('sync_pull', '下载中...', 'show_download_progress', 'show_download_done', pullBusy) }

// 后台运行：隐藏进度弹窗、停止轮询
function hideSyncProgress() {
  syncBg = true
  showProgress.value = false
  if (syncPollTimer) { clearInterval(syncPollTimer); syncPollTimer = null }
}

// 完成弹窗关闭后重载窗口（与原 hideSyncDone 一致）
function hideSyncDone() {
  showDone.value = false
  location.reload()
}

// 同步能力撤销后停止该面板的进度轮询，不继续调用旧后端。
watch(showSyncExtra, (available) => {
  if (!available && syncPollTimer) { clearInterval(syncPollTimer); syncPollTimer = null }
})
onUnmounted(() => {
  if (syncPollTimer) clearInterval(syncPollTimer)
  cancelUploadWarning()
})
</script>

<template>
  <div class="section">
    <div class="section-title">云端同步</div>
    <div v-if="showSyncExtra" class="check-row">
      <NCheckbox :checked="settings.sync_auto_fetch_index === true" @update:checked="(v) => { settings.sync_auto_fetch_index = v; markDirty() }">启动时自动获取远端索引</NCheckbox>
    </div>
    <div v-if="showSyncExtra" class="check-row" style="margin-bottom:12px">
      <NCheckbox :checked="settings.sync_auto_sync === true" @update:checked="(v) => { settings.sync_auto_sync = v; markDirty() }">启动时自动同步</NCheckbox>
    </div>

    <div class="form-group">
      <label>对象存储连接 <span class="immediate-hint">立即生效</span></label>
      <NSelect :value="selectedConnection" :options="connectionOptions" :loading="connections.loading.value || selecting" :disabled="selecting" @update:value="selectConnection" />
    </div>
    <p v-if="!showSyncExtra" role="status">{{ connections.reason.value }}。原选择不会自动替换。</p>
    <p style="font-size:12px;color:var(--gray-11)">连接配置与测试由插件提供。<NButton text @click="activeGroup = 'plugins'">管理插件</NButton></p>
    <NButton v-if="connections.failure.value" size="small" @click="connections.refreshAll">重试连接状态</NButton>

    <div v-show="showSyncExtra">
      <div class="form-group"><label>传输并发数</label><NInputNumber :value="settings.sync_threads ?? 3" :min="1" :max="8" @update:value="(v) => { settings.sync_threads = v ?? 3; markDirty() }" /></div>
      <div class="check-row">
        <NCheckbox :checked="settings.sync_delete_remote === true" @update:checked="(v) => { settings.sync_delete_remote = v; markDirty() }">上传时删除远端文件</NCheckbox>
      </div>
      <div class="check-row">
        <NCheckbox :checked="settings.sync_remove_local === true" @update:checked="(v) => { settings.sync_remove_local = v; markDirty() }">下载时删除本地多余文件</NCheckbox>
      </div>
      <div class="check-row" style="margin-bottom:12px">
        <NCheckbox :checked="settings.sync_hide_upload_warning === true" @update:checked="(v) => { settings.sync_hide_upload_warning = v; markDirty() }">上传前不再提醒</NCheckbox>
      </div>
      <div class="check-row">
        <NCheckbox :checked="settings.show_upload_progress !== false" @update:checked="(v) => { settings.show_upload_progress = v; markDirty() }">上传时显示进度条</NCheckbox>
      </div>
      <div class="check-row">
        <NCheckbox :checked="settings.show_upload_done !== false" @update:checked="(v) => { settings.show_upload_done = v; markDirty() }">上传完毕显示提示</NCheckbox>
      </div>
      <div class="check-row">
        <NCheckbox :checked="settings.show_download_progress !== false" @update:checked="(v) => { settings.show_download_progress = v; markDirty() }">下载时显示进度条</NCheckbox>
      </div>
      <div class="check-row">
        <NCheckbox :checked="settings.show_download_done !== false" @update:checked="(v) => { settings.show_download_done = v; markDirty() }">下载完毕显示提示</NCheckbox>
      </div>
    </div>

    <div v-show="showSyncExtra">
      <div style="display:flex;gap:8px;margin-top:14px">
        <NButton size="small" style="flex:1" @click="checkSyncStatus">检查同步状态</NButton>
        <NButton size="small" type="primary" style="flex:1" :loading="pushBusy" @click="syncPush">上传到远端</NButton>
        <NButton size="small" type="primary" style="flex:1" :loading="pullBusy" @click="syncPull">从远端下载</NButton>
      </div>
      <div id="s-sync-status">{{ syncStatus }}</div>
      <div style="display:flex;gap:8px;margin-top:12px;align-items:center;flex-wrap:wrap">
        <span style="font-size:12px;color:var(--gray-11)">云端孤儿文件</span>
        <NButton size="small" @click="scanOrphans">扫描</NButton>
        <NButton size="small" type="error" tertiary :disabled="orphanDeleteDisabled" @click="deleteOrphans">删除孤儿</NButton>
        <span style="font-size:11.5px;color:var(--gray-11)">{{ orphanStatus }}</span>
      </div>
    </div>
  </div>

  <NModal :show="warningShow" :mask-closable="false" @update:show="(v) => { if (!v && warningResolve) cancelUploadWarning() }">
    <div style="background:var(--gray-2);border-radius:var(--radius-lg);padding:24px 28px;width:380px;border:1px solid var(--gray-6);box-shadow:var(--shadow-lg)">
      <div style="font-size:15px;font-weight:600;color:var(--gray-12);margin-bottom:8px">上传确认</div>
      <p style="font-size:13px;color:var(--gray-11);line-height:1.6;margin-bottom:16px">上传会将本地的完整状态同步到远端，包括新增、更新和删除操作。远程文件将被覆盖，建议先下载备份。</p>
      <div class="check-row" style="margin-bottom:16px">
        <NCheckbox :checked="warningHide" @update:checked="(v) => warningHide = v">不再提醒</NCheckbox>
      </div>
      <div style="display:flex;gap:8px;justify-content:flex-end">
        <NButton @click="cancelUploadWarning">取消</NButton>
        <NButton type="primary" @click="confirmUploadWarning">继续上传</NButton>
      </div>
    </div>
  </NModal>

  <NModal :show="showProgress" :mask-closable="false" :closable="false" @update:show="(v) => { if (!v) hideSyncProgress() }">
    <div style="background:var(--gray-2);border-radius:var(--radius-lg);padding:24px 28px;width:420px;border:1px solid var(--gray-6);box-shadow:var(--shadow-lg);text-align:center">
      <div style="font-size:14px;font-weight:600;color:var(--gray-12);margin-bottom:4px">{{ progressTitle }}</div>
      <div style="font-size:12px;color:var(--gray-11);margin-bottom:12px;word-break:break-all">{{ progressFile }}</div>
      <NProgress type="line" :percentage="progress" :show-indicator="false" :height="8" />
      <div style="font-size:11.5px;color:var(--gray-11);margin-bottom:16px;margin-top:6px"><span>{{ progress }}%</span><span style="margin-left:12px">{{ progressSpeed }}</span></div>
      <NButton size="small" @click="hideSyncProgress">后台运行</NButton>
    </div>
  </NModal>

  <NModal :show="showDone" :mask-closable="false" :closable="false" @update:show="(v) => { if (!v) showDone = false }">
    <div style="background:var(--gray-2);border-radius:var(--radius-lg);padding:24px 28px;width:380px;border:1px solid var(--gray-6);box-shadow:var(--shadow-lg);text-align:center">
      <div style="font-size:14px;font-weight:600;color:var(--gray-12);margin-bottom:8px">{{ doneTitle }}</div>
      <div style="font-size:13px;color:var(--gray-11);line-height:1.6;margin-bottom:18px">{{ doneDetail }}</div>
      <NButton type="primary" @click="hideSyncDone">关闭</NButton>
    </div>
  </NModal>
</template>
