<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { NButton, NModal } from 'naive-ui'
import { ChevronRight, ImagePlus, RefreshCw, Settings2, PanelsTopLeft } from '@lucide/vue'
import { extensionPath, extensionRequest, isObject, useExtensionState } from '../../../shared/extension-state'
import type { ExtensionContribution, ExtensionPlugin } from '../../../shared/extension-state'
import { pluginColors } from '../../../shared/tokens'

const props = defineProps<{ slot: 'imports' | 'settings' | 'menus'; heading?: string }>()
const state = useExtensionState()
const { loading, error } = state
const rows = computed(() => state.plugins.value.filter(state.canUse).flatMap(plugin =>
  (Array.isArray(plugin.point_projection?.points) ? plugin.point_projection.points : []).filter(contribution => {
    if (!isObject(contribution) || contribution.renderer !== props.slot || typeof contribution.id !== 'string' || typeof contribution.label !== 'string' || !isObject(contribution.view) || !Array.isArray(contribution.actions)) return false
    const declared = plugin.descriptor?.contributes.find(item => item.id === contribution.id && item.point === contribution.point)
    if (!declared?.view || !Array.isArray(declared.actions) || declared.view.entry !== contribution.view.entry || declared.view.assets_root !== contribution.view.assets_root) return false
    return contribution.actions.every(action => declared.actions?.includes(action) && plugin.descriptor?.actions.some(item => item.id === action))
  }).map(contribution => ({ plugin, contribution }))))
const active = shallowRef<{ plugin: ExtensionPlugin; contribution: ExtensionContribution } | null>(null)
const frame = ref<HTMLIFrameElement | null>(null)
const contentHeight = ref<number>()
const settings = ref<Record<string, unknown> | null>(null)
const migrationRequired = ref<string[]>([])
const frameError = ref('')
let session = 0
const ready = ref(false)
const slow = ref(false)
let loadingTimer: number | undefined
let deadline: number | undefined
let refreshTimedOut = false
const tasks = new Map<string, Record<string, unknown>>()
const requests = new Set<string>()
const frameUrl = computed(() => active.value?.contribution.view ? '/api/extensions' + extensionPath(active.value.plugin.id) + '/ui/' + active.value.contribution.view.entry.split('/').map(encodeURIComponent).join('/') : '')

// 仅非终态任务需要取消；cancel_requested 不等于完成。
function running(task: Record<string, unknown>) { return !['succeeded', 'completed', 'done', 'failed', 'cancelled', 'error'].includes(String(task['state'])) }
function cancelTask(task: Record<string, unknown>) {
  if (running(task) && task['cancellable'] !== false && !task['cancel_requested'] && typeof task['task_id'] === 'string') void extensionRequest('/tasks/' + encodeURIComponent(task['task_id']) + '/cancel', {}).catch(() => {})
}

// 显式撤销/authority 变化时移除旧 frame，并尽力取消其活动任务。
function close() {
  session++
  window.clearTimeout(loadingTimer)
  window.clearTimeout(deadline)
  refreshTimedOut = false
  ready.value = false
  contentHeight.value = undefined
  slow.value = false
  tasks.forEach(cancelTask)
  tasks.clear()
  requests.clear()
  active.value = null
  settings.value = null
  migrationRequired.value = []
  frameError.value = ''
}

// 用户显式点击后才读取配置并挂载插件代码。
async function open(row: { plugin: ExtensionPlugin; contribution: ExtensionContribution }) {
  const retryRefresh = state.loading.value && refreshTimedOut
  close()
  const current = session
  active.value = row
  loadingTimer = window.setTimeout(() => {
    if (current === session && !ready.value) slow.value = true
  }, 10000)
  deadline = window.setTimeout(() => {
    if (current === session && !ready.value && !frameError.value) {
      refreshTimedOut = state.loading.value
      frameError.value = '插件界面加载超时，请重试。'
    }
  }, 120000)
  try {
    if (retryRefresh) void state.refresh()
    if (state.loading.value) await state.waitForRefresh()
    if (current !== session || frameError.value) return
    const latest = rows.value.find(item => item.plugin === row.plugin && item.contribution.id === row.contribution.id)
    if (!latest || !state.canUse(latest.plugin)) { close(); return }
    active.value = latest
    const data = await extensionRequest(extensionPath(row.plugin.id) + '/settings')
    if (!isObject(data['values']) || !Array.isArray(data['migration_required']) || !data['migration_required'].every((field: unknown) => typeof field === 'string')) throw new Error('配置格式错误')
    if (current === session && !frameError.value) { settings.value = data['values']; migrationRequired.value = data['migration_required'] }
  } catch (e) { if (current === session && !frameError.value) frameError.value = e instanceof Error ? e.message : String(e) }
}

// sandbox 的 null origin 不作认证；始终绑定当前 contentWindow 与会话。
async function receive(event: MessageEvent) {
  const row = active.value
  const target = frame.value?.contentWindow
  if (!row || !target || event.source !== target || !isObject(event.data)) return
  const data = event.data
  const current = session
  const initializing = data['type'] === 'ready' && data['sdk'] === 3
  const ownsFrame = () => current === session && !frameError.value && active.value === row && target === frame.value?.contentWindow
  if (data['type'] === 'ui.resize') {
    const height = data['height']
    if (ready.value && ownsFrame() && data['sdk'] === 3 && typeof height === 'number' && Number.isSafeInteger(height) && height > 0) {
      contentHeight.value = Math.min(540, Math.max(160, height))
    }
    return
  }
  if (!initializing) {
    if ((!ready.value && !state.loading.value) || typeof data['request_id'] !== 'string' || requests.has(data['request_id'])) return
    if (data['type'] !== 'call' && data['type'] !== 'task.get' && data['type'] !== 'task.cancel') return
    requests.add(data['request_id'])
  }
  // SDK3: call(name, arguments), task.get/task.cancel(task_id), 均回传原 request_id。
  try {
    if (state.loading.value) await state.waitForRefresh()
    if (!ownsFrame()) return
    if (!state.canUse(row.plugin)) throw new Error(state.loading.value ? 'state_refreshing' : 'state_unavailable')
    if (initializing) {
      // JSON 协议快照去掉深层 Vue Proxy，不能只对顶层对象 toRaw。
      const payload = JSON.parse(JSON.stringify({ type: 'init', sdk: 3, plugin: row.plugin, contribution: row.contribution, settings: settings.value, migration_required: migrationRequired.value,
        actions: row.plugin.descriptor?.actions.filter(a => row.contribution.actions?.includes(a.id)),
        theme: { colorScheme: getComputedStyle(document.documentElement).colorScheme || 'dark', colors: pluginColors } }))
      target.postMessage(payload, '*')
      window.clearTimeout(loadingTimer)
      window.clearTimeout(deadline)
      ready.value = true
      return
    }
    if (!ready.value) throw new Error('frame_not_ready')
    let result: unknown
    if (data['type'] === 'call') {
      if (typeof data['name'] !== 'string' || !row.contribution.actions?.includes(data['name'])) throw new Error('action_not_allowed')
      const action = row.plugin.descriptor?.actions.find(a => a.id === data['name'])
      if (!action || (data['arguments'] !== undefined && !isObject(data['arguments']))) throw new Error('invalid_arguments')
      const response = await extensionRequest(extensionPath(row.plugin.id) + '/invoke', { action: data['name'], arguments: data['arguments'] || {} })
      result = response['result']
      if (action.execution === 'task') {
        if (!isObject(result) || typeof result['task_id'] !== 'string' || result['plugin_id'] !== row.plugin.id || result['action_id'] !== action.id) throw new Error('invalid_task')
        if (!ownsFrame()) { cancelTask(result); return }
        tasks.set(result['task_id'], result)
      }
    } else {
      const id = data['task_id'] ?? (isObject(data['arguments']) ? data['arguments']['task_id'] : undefined)
      if (typeof id !== 'string' || !tasks.has(id)) throw new Error('task_not_owned')
      const owned = tasks.get(id)!
      const response = await extensionRequest('/tasks/' + encodeURIComponent(id) + (data['type'] === 'task.cancel' ? '/cancel' : ''), data['type'] === 'task.cancel' ? {} : undefined)
      const task = response['task']
      if (!isObject(task) || task['task_id'] !== id || task['plugin_id'] !== row.plugin.id || task['action_id'] !== owned['action_id'] || task['generation'] !== owned['generation']) throw new Error('invalid_task')
      result = task
      if (current === session) tasks.set(id, task)
    }
    if (state.loading.value) await state.waitForRefresh()
    if (!ownsFrame()) return
    if (!state.canUse(row.plugin)) throw new Error(state.loading.value ? 'state_refreshing' : 'state_unavailable')
    target.postMessage({ type: 'result', request_id: data['request_id'], result }, '*')
  } catch (e) {
    if (ownsFrame()) target.postMessage({ type: 'error', request_id: data['request_id'], error: e instanceof Error ? e.message : String(e) }, '*')
  } finally { if (current === session && typeof data['request_id'] === 'string') requests.delete(data['request_id']) }
}

watch(state.revision, close, { flush: 'sync' })
watch(() => props.slot, close)
onMounted(() => window.addEventListener('message', receive))
onUnmounted(() => { close(); window.removeEventListener('message', receive) })
</script>

<template>
  <div v-show="!heading || rows.length || active" class="extension-slot" :data-extension-slot="slot"
    :role="heading && rows.length ? 'region' : undefined" :aria-label="rows.length ? heading : undefined">
    <h3 v-if="heading && rows.length">{{ heading }}</h3>
    <template v-if="slot === 'imports'">
      <p v-if="loading" role="status">正在加载导入来源…</p>
      <p v-else-if="error" role="alert">{{ error }} <NButton size="small" @click="state.refresh">重试</NButton></p>
      <p v-else-if="!rows.length" class="empty" role="status">暂无可用来源。请在「插件」中查看导入插件的安装和启用状态。</p>
    </template>
    <NButton v-for="row in rows" :key="row.plugin.id + ':' + row.contribution.id" class="import-row" :bordered="false" aria-haspopup="dialog" @click="open(row)">
      <component :is="slot === 'imports' ? ImagePlus : slot === 'settings' ? Settings2 : PanelsTopLeft" class="entry-icon" :size="17" aria-hidden="true" />
      <span class="entry-label">{{ row.contribution.label }}</span>
      <ChevronRight class="entry-arrow" :size="16" aria-hidden="true" />
    </NButton>
    <NModal :show="!!active" preset="card" size="small" :title="active?.contribution.label || ''"
      style="width: min(720px, calc(100vw - 32px)); max-height: calc(100vh - 32px)"
      :content-style="{ display: 'flex', flexDirection: 'column', minHeight: 0, overflow: 'auto' }"
      :mask-closable="false" @update:show="(show: boolean) => { if (!show) close() }">
      <template v-if="active">
        <p v-if="migrationRequired.length" role="status">以下路径需要在扩展界面中重新选择并授权：{{ migrationRequired.join('、') }}</p>
        <p v-if="frameError" role="alert">{{ frameError }} <NButton @click="open(active)">重试</NButton></p>
        <div v-else class="frame-body" :aria-busy="!ready" :style="contentHeight ? { maxHeight: `${contentHeight}px` } : undefined">
          <p v-if="!ready" role="status">{{ slow ? '加载时间较长，可继续等待或重新加载。' : loading ? '正在检查插件状态…' : settings ? '正在加载插件界面…' : '正在读取插件配置…' }}</p>
          <iframe v-if="settings" :key="session" ref="frame" :class="{ pending: !ready }" :src="frameUrl" :title="active.contribution.label" sandbox="allow-scripts" referrerpolicy="no-referrer" @error="frameError = '扩展界面加载失败'" />
        </div>
        <div class="frame-actions">
          <NButton v-if="(ready || slow) && !frameError" size="small" quaternary title="重新加载扩展界面" @click="open(active)">
            <template #icon><RefreshCw :size="15" aria-hidden="true" /></template>
            重新加载
          </NButton>
          <NButton size="small" @click="close">关闭</NButton>
        </div>
      </template>
    </NModal>
  </div>
</template>

<style scoped>
.extension-slot h3 { margin: 0 0 8px; font-size: 13px; font-weight: 600; }
.entry-label { min-width: 0; white-space: normal; overflow-wrap: anywhere; }
.entry-icon, .entry-arrow { flex: none; color: var(--gray-11); }
.entry-arrow { margin-left: auto; }
.import-row:hover .entry-icon, .import-row:focus-visible .entry-icon { color: var(--blue-11); }
.import-row:focus-visible { outline: 2px solid var(--blue-11); outline-offset: 2px; }
.empty { color: var(--gray-11); font-size: 13px; }
.frame-body { position: relative; height: min(540px, calc(100vh - 156px)); min-height: 120px; }
.frame-body p { position: absolute; inset: 0; display: grid; place-items: center; color: var(--gray-11); }
iframe { display: block; width: 100%; height: 100%; border: 0; color-scheme: dark; }
iframe.pending { visibility: hidden; }
.frame-actions { display: flex; align-items: center; gap: 8px; flex: none; padding-top: 12px; border-top: 1px solid var(--gray-6); }
.frame-actions > :last-child { margin-left: auto; }
</style>
