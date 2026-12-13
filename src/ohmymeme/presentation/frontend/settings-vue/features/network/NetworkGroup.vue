<script setup lang="ts">
import { ref, computed, onUnmounted, watch } from 'vue'
import { NCheckbox, NSelect, NSwitch, NInputNumber, NButton, NModal } from 'naive-ui'
import { api } from '../../shared/bridge'
import { settings, markDirty, showToast, activeGroup } from '../../shared/store'
import { connectionKey, useConnectionState } from '../../../shared/extension-state'
import type { ConnectionCandidate } from '../../../shared/extension-state'
import { useSyncRun } from '../../../shared/useSyncRun'
import SyncOverlay from '../../../main/components/SyncOverlay.vue'

const props = defineProps<{ connectionOnly?: boolean }>()

const syncRun = useSyncRun(api, () => settings)
const connections = useConnectionState()
const noSyncPlugins = computed(() => props.connectionOnly && !connections.connections.value.length && !connections.reference.value && !connections.failure.value)
const showSyncExtra = connections.canUse
const hasTargets = computed(() => connections.targets.value.length > 0)
// 刷新期间暂停新操作，已打开的弹窗继续使用最近一次读完的目标集合。
const targetKeys = computed(() => connections.refreshing.value ? null : JSON.stringify(connections.targets.value.map(connectionKey).sort()))
let lastTargetKeys = '[]'
const selecting = ref(false)
const selectedConnection = computed(() => connections.reference.value ? connectionKey(connections.reference.value) : connections.selected.value === null ? 'unconfigured' : 'none')
const connectionOptions = computed(() => {
  const options: { label: string; value: string; disabled?: boolean }[] = [{ label: '无连接', value: 'none' }]
  if (connections.selected.value === null) options.push({ label: '尚未配置连接', value: 'unconfigured', disabled: true })
  for (const row of connections.targets.value) options.push({ label: row.label, value: connectionKey(row) })
  const current = connections.reference.value
  if (current && !options.some(row => row.value === connectionKey(current))) {
    const candidate = connections.connections.value.find(row => connectionKey(row) === connectionKey(current))
    const label = candidate?.label ?? `${current.plugin_id} / ${current.service_id}`
    options.push({ label: `${label}（${connections.reason.value}）`, value: connectionKey(current), disabled: true })
  }
  return options
})

async function selectConnection(value: string) {
  if (controlsBusy.value || !connections.ready.value || value === selectedConnection.value) return
  const row = connections.targets.value.find(candidate => connectionKey(candidate) === value)
  if (value !== 'none' && !row) return
  selecting.value = true
  invalidateScan()
  try {
    const accepted = await connections.select(row ? { plugin_id: row.plugin_id, service_id: row.service_id, arguments: {} } : {})
    if (!accepted) showToast('连接状态未就绪：' + connections.reason.value)
  } catch {
    showToast('切换连接失败，请重试')
  } finally {
    selecting.value = false
  }
}

async function toggleConnection(row: ConnectionCandidate, enabled: boolean) {
  if (controlsBusy.value || !connections.ready.value || (enabled && !connections.canUseCandidate(row))) return
  selecting.value = true
  try {
    if (!await connections.toggle(row, enabled)) showToast('同步目标更新失败：' + connections.reason.value)
  } finally {
    selecting.value = false
  }
}

function startSync(direction: 'push' | 'pull') {
  if (!controlsBusy.value && hasTargets.value) void syncRun.start(direction, connections.targets.value)
}

const comparison = ref('')
const checking = ref(false)

async function checkFilenames() {
  if (!showSyncExtra.value || controlsBusy.value) return
  checking.value = true
  comparison.value = '正在比较文件名'
  const target = selectedConnection.value
  try {
    const result = await api('check_sync_status')
    if (target !== selectedConnection.value) return
    const counts = `本地 ${result.local_count} 个，远端 ${result.remote_count} 个。`
    comparison.value = result.synced ? `本地与远端文件名一致。${counts}` :
      `${counts}仅本地有 ${result.local_extra ?? 0} 个，仅远端有 ${result.local_missing ?? 0} 个。`
  } catch {
    if (target === selectedConnection.value) comparison.value = '无法比较文件名，请检查已保存的连接后重试。'
  } finally {
    checking.value = false
  }
}

interface OrphanScan {
  orphans: string[]
  approval: string
  target: string
}

const orphanScan = ref<OrphanScan | null>(null)
const orphanStatus = ref('')
const orphanBusy = ref(false)
const orphanConfirm = ref(false)
const controlsBusy = computed(() => selecting.value || syncRun.busy.value || checking.value || orphanBusy.value || orphanConfirm.value)
let scanVersion = 0

function invalidateScan() {
  scanVersion++
  orphanScan.value = null
  orphanConfirm.value = false
  orphanStatus.value = ''
}

watch([selectedConnection, showSyncExtra], () => {
  invalidateScan()
  comparison.value = ''
}, { flush: 'sync' })
watch(targetKeys, keys => {
  if (keys === null || keys === lastTargetKeys) return
  lastTargetKeys = keys
  syncRun.cancelTargets()
  syncRun.confirm(false)
})

async function scanOrphans() {
  if (!showSyncExtra.value || controlsBusy.value) return
  invalidateScan()
  const version = scanVersion
  orphanBusy.value = true
  orphanStatus.value = '正在扫描孤儿文件'
  try {
    const result = await api('get_remote_orphans')
    if (version !== scanVersion) return
    if (!result?.approval || !Array.isArray(result.orphans)) {
      orphanStatus.value = result?.error || '扫描失败，请检查连接后重新扫描。'
      return
    }
    orphanScan.value = result
    orphanStatus.value = `${result.target} · 发现 ${result.orphans.length} 个孤儿文件`
  } catch {
    if (version === scanVersion) orphanStatus.value = '扫描失败，请检查连接后重新扫描。'
  } finally {
    orphanBusy.value = false
  }
}

async function deleteOrphans() {
  const scan = orphanScan.value
  if (!showSyncExtra.value || !orphanConfirm.value || orphanBusy.value || !scan?.orphans.length) return
  orphanBusy.value = true
  invalidateScan()
  const version = scanVersion
  orphanStatus.value = `正在复核并清理 ${scan.target} 的孤儿文件`
  try {
    const result = await api('get_remote_orphans', true, scan.approval)
    if (version !== scanVersion) return
    if (!result || (typeof result.removed !== 'number' && !result.error)) {
      orphanStatus.value = '无法读取清理结果，请重新扫描确认剩余文件。'
      return
    }
    const removed = result?.removed ?? 0
    const failures = result?.failed ?? 0
    const summary = `${scan.target} · 已删除 ${removed} 个，失败 ${failures} 个。`
    orphanStatus.value = result?.error || failures ?
      `${summary}${result?.error || '请重新扫描后重试。'}` : summary
  } catch {
    if (version === scanVersion) orphanStatus.value = '无法读取清理结果，请重新扫描确认剩余文件。'
  } finally {
    orphanBusy.value = false
  }
}

onUnmounted(() => {
  syncRun.dispose()
  invalidateScan()
})
</script>

<template>
  <div class="section">
    <div v-if="!connectionOnly" class="section-title">云端同步</div>
    <p>开启图库上传和下载使用的同步目标。自动下载、文件名比较和孤儿文件清理使用默认连接。<template v-if="connectionOnly">服务器地址和账号请在对应插件中配置。</template></p>
    <div v-if="!connectionOnly && showSyncExtra" class="check-row">
      <NCheckbox :checked="settings.sync_auto_fetch_index === true" @update:checked="(v) => { settings.sync_auto_fetch_index = v; markDirty() }">启动时自动获取远端索引</NCheckbox>
    </div>
    <div v-if="!connectionOnly && showSyncExtra" class="check-row">
      <NCheckbox :checked="settings.sync_auto_sync === true" @update:checked="(v) => { settings.sync_auto_sync = v; markDirty() }">启动时自动从远端下载</NCheckbox>
    </div>
    <div v-if="!connectionOnly && showSyncExtra" class="check-row" style="margin-bottom:12px">
      <NCheckbox :checked="settings.sync_auto_remove_local === true" :disabled="settings.sync_auto_sync !== true" @update:checked="(v) => { settings.sync_auto_remove_local = v; markDirty() }">启动下载时删除本地独有文件</NCheckbox>
      <span v-if="settings.sync_auto_remove_local !== true" style="font-size:12px;color:var(--gray-11)">默认保留</span>
    </div>

    <p v-if="noSyncPlugins" role="status">
      {{ connections.loading.value ? '正在读取同步插件…' : '暂无同步插件。请先从插件仓库或本地 ZIP 安装同步插件。' }}
    </p>
    <template v-else>
      <div v-if="connections.connections.value.length" class="form-group">
        <label id="sync-targets-label">同步目标 <span class="immediate-hint">立即生效</span></label>
        <div role="group" aria-labelledby="sync-targets-label">
          <div v-for="row in connections.connections.value" :key="connectionKey(row)" class="check-row">
            <NSwitch :value="row.enabled" :aria-label="'同步目标 ' + row.label" :disabled="controlsBusy || !connections.ready.value || (!row.enabled && !connections.canUseCandidate(row))" @update:value="(enabled) => toggleConnection(row, enabled)" />
            <span>{{ row.label }}<template v-if="!row.can_use">（{{ row.reason || '服务不可用' }}）</template></span>
          </div>
        </div>
      </div>
      <div class="form-group">
        <label id="sync-connection-label">默认连接 <span class="immediate-hint">立即生效</span></label>
        <NSelect filterable aria-labelledby="sync-connection-label" :input-props="{ 'aria-labelledby': 'sync-connection-label' }" :value="selectedConnection" :options="connectionOptions" :loading="connections.loading.value || selecting" :disabled="controlsBusy || !connections.ready.value" @update:value="selectConnection" />
      </div>
    </template>
    <p v-if="!showSyncExtra && !noSyncPlugins" role="status">{{ connections.reason.value }}。原选择不会自动替换。</p>
    <p v-if="!connectionOnly" style="font-size:12px;color:var(--gray-11)">连接配置与测试由插件提供。<NButton text @click="activeGroup = 'plugins'">管理插件</NButton></p>
    <NButton v-if="connections.failure.value" size="small" @click="connections.refreshAll">重试连接状态</NButton>

    <div v-if="!connectionOnly" v-show="hasTargets">
      <div class="form-group"><label for="sync-threads">传输并发数 <span>保存后生效</span></label><NInputNumber :input-props="{ id: 'sync-threads' }" :value="settings.sync_threads ?? 3" :min="1" :max="8" @update:value="(v) => { settings.sync_threads = v ?? 3; markDirty() }" /></div>
      <div class="check-row">
        <NCheckbox :checked="settings.sync_delete_remote === true" @update:checked="(v) => { settings.sync_delete_remote = v; markDirty() }">手动上传时删除远端独有文件</NCheckbox>
      </div>
      <div class="check-row" style="margin-bottom:12px">
        <NCheckbox :checked="settings.sync_remove_local === true" @update:checked="(v) => { settings.sync_remove_local = v; markDirty() }">手动下载时删除本地独有文件</NCheckbox>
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

      <div style="display:flex;gap:8px;margin-top:14px;flex-wrap:wrap">
        <NButton size="small" type="primary" :disabled="controlsBusy" @click="startSync('push')">上传到远端</NButton>
        <NButton size="small" type="primary" :disabled="controlsBusy" @click="startSync('pull')">从远端下载</NButton>
      </div>
    </div>

    <div v-if="!connectionOnly" v-show="showSyncExtra">
      <div style="display:flex;gap:8px;margin-top:12px;align-items:center;flex-wrap:wrap">
        <NButton size="small" :disabled="controlsBusy" :loading="checking" @click="checkFilenames">检查文件名差异</NButton>
        <NButton size="small" :disabled="controlsBusy" :loading="orphanBusy" @click="scanOrphans">扫描云端孤儿文件</NButton>
        <NButton size="small" type="error" tertiary :disabled="controlsBusy || !orphanScan?.orphans.length" @click="orphanConfirm = true">确认清理范围</NButton>
        <span role="status" style="font-size:12px;color:var(--gray-11);overflow-wrap:anywhere">{{ orphanStatus }}</span>
      </div>
      <div id="s-sync-status" role="status">{{ comparison }}</div>
    </div>

    <div v-if="!connectionOnly && (syncRun.busy.value || syncRun.view.doneTitle)" style="margin-top:12px">
      <NButton size="small" @click="syncRun.reopen">查看同步进度或结果</NButton>
      <p role="status">{{ syncRun.busy.value ? '同步请求处理中' : syncRun.view.doneTitle }}</p>
    </div>
  </div>

  <SyncOverlay v-if="!connectionOnly" v-bind="syncRun.view" @hide-progress="syncRun.hideProgress" @hide-done="syncRun.view.doneVisible = false" @cancel-warning="syncRun.confirm(false)" @confirm-warning="syncRun.confirm(true)" @cancel-targets="syncRun.cancelTargets" @confirm-targets="syncRun.confirmTargets" />
  <NModal v-if="!connectionOnly" v-model:show="orphanConfirm" preset="dialog" title="清理云端孤儿文件" aria-label="清理云端孤儿文件" :mask-closable="false">
    <div v-if="orphanScan" style="overflow-wrap:anywhere">
      <p>对象存储连接：{{ orphanScan.target }}</p>
      <p>将删除以下 {{ orphanScan.orphans.length }} 个未被远端索引记录的文件。</p>
      <ul aria-label="待删除的孤儿文件" tabindex="0" style="max-height:30vh;overflow:auto;padding-inline-start:24px">
        <li v-for="file in orphanScan.orphans" :key="file">{{ file }}</li>
      </ul>
    </div>
    <template #action>
      <NButton @click="orphanConfirm = false">取消</NButton>
      <NButton type="error" @click="deleteOrphans">删除已列出的文件</NButton>
    </template>
  </NModal>
</template>
