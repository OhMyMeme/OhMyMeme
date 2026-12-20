<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch, watchEffect } from 'vue'
import { NButton, NModal } from 'naive-ui'
import { RefreshCw } from '@lucide/vue'
import { extensionPath, extensionRequest, extensionRows, isObject, useExtensionState } from '../../../shared/extension-state'
import type { ContributionSlot, ExtensionContribution, ExtensionPlugin } from '../../../shared/extension-state'
import { abortMenuTaskReads, acceptTaskSnapshot, backgroundSnapshot, backgroundTask, canStopMenuTask, menuInvocations, menuTaskRunning, menuTasks, menuTaskStatus, readMenuTask, readMenuTaskLogs, refreshBackgroundTasks, rememberBackgroundStart, rememberMenuTask, stopMenuTask } from '../../../shared/extension-menu-tasks'
import { BridgeError } from '../../../shared/bridge/errors'
import type { InvokeBody } from '../../../main/shared/generated/bridge'
import type { MenuTask, MenuTaskLogs } from '../../../shared/extension-menu-tasks'
import { designTokenNames, pluginColors } from '../../../shared/tokens'
import { usePluginSync } from '../../../shared/plugin-sync'

const props = defineProps<{ slot?: ContributionSlot; pluginId?: string; menuOnly?: boolean }>()
const emit = defineEmits<{ feedback: [text: string] }>()
const state = useExtensionState()
const sync = usePluginSync()
const syncPrompt = sync.prompt
const { loading, error } = state
const rows = computed(() => extensionRows(state, props.slot, props.pluginId))
const feedback = ref('')
let disposed = false
const active = shallowRef<{ plugin: ExtensionPlugin; contribution: ExtensionContribution } | null>(null)
const frame = ref<HTMLIFrameElement | null>(null)
const contentHeight = ref<number>()
const settings = ref<Record<string, unknown> | null>(null)
const migrationRequired = ref<string[]>([])
const frameError = ref('')
let session = 0
let frameGeneration: number | undefined
let initializingSession: number | undefined
let lastBackground = ''
const ready = ref(false)
const slow = ref(false)
let loadingTimer: number | undefined
let deadline: number | undefined
let refreshTimedOut = false
const taskPanelOpen = ref(false)
const logTask = ref<MenuTask | null>(null)
const taskLogs = ref<MenuTaskLogs | null>(null)
const logsLoading = ref(false)
const logsError = ref('')
const tasks = new Map<string, Record<string, unknown>>()
const adoptedTasks = new Set<string>()
const requests = new Set<string>()
const frameActions = computed(() => active.value?.plugin.descriptor?.actions.filter(a => active.value?.contribution.actions?.includes(a.id)) ?? [])
const backgroundActions = computed(() => new Set(frameActions.value.filter(a => a.background === true).map(a => a.id)))
const frameUrl = computed(() => active.value?.contribution.view ? '/api/extensions' + extensionPath(active.value.plugin.id) + '/ui/' + active.value.contribution.view.entry.split('/').map(encodeURIComponent).join('/') : '')

// 仅非终态任务需要取消；cancel_requested 不等于完成。
function running(task: Record<string, unknown>) { return !['succeeded', 'completed', 'done', 'failed', 'cancelled', 'error'].includes(String(task['state'])) }
function cancelTask(task: Record<string, unknown>) {
  if (running(task) && task['cancellable'] !== false && !task['cancel_requested'] && typeof task['task_id'] === 'string') void extensionRequest('/tasks/' + encodeURIComponent(task['task_id']) + '/cancel', {}).catch(() => {})
}

function clearFrameTimers() {
  window.clearTimeout(loadingTimer)
  window.clearTimeout(deadline)
  loadingTimer = undefined
  deadline = undefined
}

// 重开、加载失败或撤销时结束旧 iframe 会话，并尽力取消私有任务。
function resetFrame() {
  session++
  sync.close()
  clearFrameTimers()
  refreshTimedOut = false
  frameGeneration = undefined
  initializingSession = undefined
  ready.value = false
  contentHeight.value = undefined
  slow.value = false
  tasks.forEach(cancelTask)
  tasks.clear()
  adoptedTasks.clear()
  lastBackground = ''
  requests.clear()
  settings.value = null
  migrationRequired.value = []
  frameError.value = ''
}

function close() {
  resetFrame()
  active.value = null
}

function failFrame(message: string) {
  resetFrame()
  frameError.value = message
}

function frameLoadError(event: Event) {
  if (active.value && settings.value && event.currentTarget === frame.value) failFrame('扩展界面加载失败，请重试。')
}

// 用户显式点击后才读取配置并挂载插件代码。
async function open(row: { plugin: ExtensionPlugin; contribution: ExtensionContribution }) {
  const retryRefresh = state.loading.value && refreshTimedOut
  close()
  const current = session
  active.value = row
  loadingTimer = window.setTimeout(() => {
    if (current === session && !ready.value) slow.value = true
  }, 10_000)
  deadline = window.setTimeout(() => {
    if (current === session && !ready.value) {
      const waitingForRefresh = state.loading.value
      failFrame('插件界面加载超时，请重试。')
      refreshTimedOut = waitingForRefresh
    }
  }, 120_000)
  try {
    if (retryRefresh) void state.refresh()
    if (state.loading.value) await state.waitForRefresh()
    if (current !== session) return
    const latest = rows.value.find(item => item.plugin === row.plugin && item.contribution.id === row.contribution.id)
    if (!latest || !state.canUse(latest.plugin)) { close(); return }
    active.value = latest
    const data = await extensionRequest(extensionPath(row.plugin.id) + '/settings')
    if (!isObject(data['values']) || !Array.isArray(data['migration_required']) || !data['migration_required'].every((field: unknown) => typeof field === 'string')) throw new Error('配置格式错误')
    if (current === session) { settings.value = data['values']; migrationRequired.value = data['migration_required'] }
  } catch (e) { if (current === session) failFrame(`读取扩展配置失败，请重试。${e instanceof Error ? e.message : String(e)}`) }
}

async function activate(key: string) {
  const row = rows.value.find(item => item.key === key)
  if (!row || menuInvocations.has(key)) return
  feedback.value = ''
  if (!row.action) { await open(row); return }
  menuInvocations.add(key)
  const revision = state.revision.value
  const generation = row.plugin.generation
  const report = (text: string) => {
    if (disposed || revision !== state.revision.value) return
    feedback.value = text
    emit('feedback', text)
  }
  try {
    const body: InvokeBody = { action: row.action.id, arguments: {} }
    if (typeof generation === 'number') body.expected_generation = generation
    const invoke = () => extensionRequest(extensionPath(row.plugin.id) + '/invoke', body).then(response => response['result'])
    const background = row.action.background === true && typeof generation === 'number'
    const result = await (background
      ? rememberBackgroundStart(invoke, row.plugin.id, row.action.id, row.contribution.label, generation)
      : invoke())
    if (row.action.execution === 'task') {
      if (!background) rememberMenuTask(result, row.plugin.id, row.action.id, row.contribution.label, generation)
      report('扩展任务已启动，可在「更多 → 扩展任务」查看')
    } else report('扩展动作已完成')
  } catch (e) {
    if (e instanceof BridgeError && e.code === 'stale_generation') {
      report('插件版本或运行环境已变化，请重新选择扩展动作。')
      void state.refresh()
    } else report(`扩展动作失败，请重试。${e instanceof Error ? e.message : String(e)}`)
  }
  finally { menuInvocations.delete(key) }
}

function openTasks() { taskPanelOpen.value = true }

function recordValue(value: unknown) {
  return value !== null && typeof value === 'object' ? value as Record<string, unknown> : undefined
}

function taskProgressLines(task: MenuTask) {
  const progress = recordValue(task.snapshot['progress'])
  if (!progress || Object.keys(progress).length === 0) return ['等待插件上报首个进度。']
  const lines: string[] = []
  const processed = progress['processed']
  const total = progress['total']
  if (typeof processed === 'number' && typeof total === 'number') lines.push(`已处理 ${processed}/${total}`)
  for (const [key, label] of [['updated', '更新'], ['skipped', '跳过'], ['failed', '失败']] as const) {
    if (typeof progress[key] === 'number') lines.push(`${label} ${progress[key]}`)
  }
  const current = progress['current_name'] ?? progress['current'] ?? progress['message']
  if (typeof current === 'string' && current) lines.push(current)
  if (!lines.length) lines.push(...Object.entries(progress).map(([key, value]) => `${key}：${typeof value === 'string' ? value : JSON.stringify(value)}`))
  return lines
}

function taskResultLines(task: MenuTask) {
  const result = recordValue(task.snapshot['result'])
  if (!result) return []
  return Object.entries(result).filter(([key]) => key !== 'failed_items').map(([key, value]) => `${key}：${typeof value === 'string' ? value : JSON.stringify(value)}`)
}

async function openTaskLogs(task: MenuTask) {
  logTask.value = task
  taskLogs.value = null
  logsError.value = ''
  logsLoading.value = true
  try { taskLogs.value = await readMenuTaskLogs(task) }
  catch (error) { logsError.value = `读取任务日志失败。${error instanceof Error ? error.message : String(error)}` }
  finally { logsLoading.value = false }
}

// 仅面板可见时轮询。关闭或卸载只解除观察，任务身份保留在共享状态。
const tasksToPoll = () => [...menuTasks.values()].filter(task => menuTaskRunning(task) && !task.readFailure)
watch(() => taskPanelOpen.value && tasksToPoll().length > 0, (polling, _previous, onCleanup) => {
  if (!polling) return
  let timer: ReturnType<typeof setTimeout> | undefined
  onCleanup(() => clearTimeout(timer))
  function poll() {
    for (const task of tasksToPoll()) void readMenuTask(task)
    timer = setTimeout(poll, 800)
  }
  poll()
})
watch(taskPanelOpen, (open, _previous, onCleanup) => {
  if (open) onCleanup(abortMenuTaskReads)
})

defineExpose({ activate, openTasks, opened: computed(() => active.value !== null || taskPanelOpen.value) })

function themeSnapshot(motion?: MediaQueryList) {
  const style = getComputedStyle(document.documentElement)
  const tokens = Object.fromEntries(designTokenNames.map(name => [name, style.getPropertyValue(name).trim()] as const)
    .filter(([, value]) => value))
  const colors = Object.fromEntries(Object.entries(pluginColors).map(([name, fallback]) => {
    const value = tokens[name]
    return [name, value && /^#[\da-f]{6}$/i.test(value) ? value : fallback]
  }))
  return { version: 1, colorScheme: style.colorScheme === 'light' ? 'light' : 'dark', tokens, reducedMotion: motion?.matches ?? false, colors }
}

const motionPreference = () => typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-reduced-motion: reduce)') : undefined

watch(ready, (initialized, _previous, onCleanup) => {
  const target = frame.value?.contentWindow
  if (!initialized || !target) return
  const current = session
  const motion = motionPreference()
  let previous = JSON.stringify(themeSnapshot(motion))
  function update() {
    if (current !== session || !ready.value || target !== frame.value?.contentWindow) return
    const theme = themeSnapshot(motion)
    const serialized = JSON.stringify(theme)
    if (serialized === previous) return
    previous = serialized
    if (target) postFrame(target, { type: 'theme', sdk: 3, theme })
  }
  const observer = new MutationObserver(update)
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'style', 'data-theme'] })
  motion?.addEventListener?.('change', update)
  onCleanup(() => { observer.disconnect(); motion?.removeEventListener?.('change', update) })
}, { flush: 'sync' })

// JSON 协议在发送边界统一去掉嵌套 Vue Proxy，避免结构化克隆失败。
function postFrame(target: Window, message: Record<string, unknown>) {
  target.postMessage(JSON.parse(JSON.stringify(message)), '*')
}

// 仅向已握手且仍有效的当前 iframe 投递变更后的完整快照。
watchEffect(() => {
  const row = active.value
  const target = frame.value?.contentWindow
  if (!ready.value || frameGeneration === undefined || !row || !target || !state.canUse(row.plugin)) return
  const snapshot = backgroundSnapshot(row.plugin.id, frameGeneration, backgroundActions.value)
  const serialized = JSON.stringify(snapshot)
  if (serialized === lastBackground) return
  lastBackground = serialized
  for (const task of snapshot.background_tasks) adoptedTasks.add(task.task_id)
  postFrame(target, { type: 'background.tasks', sdk: 3, ...snapshot })
})

// sandbox 的 null origin 不作认证；始终绑定当前 contentWindow 与会话。
async function receive(event: MessageEvent) {
  const row = active.value
  const target = frame.value?.contentWindow
  if (!row || !settings.value || frameError.value || !target || event.source !== target || !isObject(event.data)) return
  const data = event.data
  const current = session
  const initializing = data['type'] === 'ready' && data['sdk'] === 3
  const ownsFrame = () => current === session && active.value === row && target === frame.value?.contentWindow
  if (data['type'] === 'ui.resize') {
    const height = data['height']
    if (ready.value && ownsFrame() && data['sdk'] === 3 && typeof height === 'number' && Number.isSafeInteger(height) && height > 0) {
      contentHeight.value = Math.min(540, Math.max(160, height))
    }
    return
  }
  if (initializing) {
    if (ready.value || initializingSession === current) return
    initializingSession = current
  } else {
    if ((!ready.value && !state.loading.value) || typeof data['request_id'] !== 'string' || requests.has(data['request_id'])) return
    if (data['type'] !== 'call' && data['type'] !== 'task.get' && data['type'] !== 'task.cancel' && data['type'] !== 'sync.request') return
    requests.add(data['request_id'])
  }
  // SDK3: call(name, arguments), task.get/task.cancel(task_id), 均回传原 request_id。
  try {
    if (state.loading.value) await state.waitForRefresh()
    if (!ownsFrame()) return
    if (!state.canUse(row.plugin)) throw new Error(state.loading.value ? 'state_refreshing' : 'state_unavailable')
    if (initializing) {
      const generation = row.plugin.generation
      if (typeof generation !== 'number' || !Number.isSafeInteger(generation) || generation < 0) {
        failFrame('无法确认扩展运行代次，请刷新后重试。')
        return
      }
      const background = backgroundSnapshot(row.plugin.id, generation, backgroundActions.value)
      lastBackground = JSON.stringify(background)
      for (const task of background.background_tasks) adoptedTasks.add(task.task_id)
      postFrame(target, { type: 'init', sdk: 3, plugin: row.plugin, contribution: row.contribution, settings: settings.value, migration_required: migrationRequired.value,
        actions: frameActions.value, ...background,
        ...(row.contribution.point === 'settings.section' && { sync_services: sync.services(row.plugin) }),
        theme: themeSnapshot(motionPreference()) })
      frameGeneration = generation
      ready.value = true
      clearFrameTimers()
      refreshBackgroundTasks(row.plugin.id, generation, backgroundActions.value)
      return
    }
    const generation = frameGeneration
    if (!ready.value || generation === undefined) throw new Error('frame_not_ready')
    let result: unknown
    if (data['type'] === 'sync.request') {
      if (row.contribution.point !== 'settings.section') throw new Error('sync_unavailable')
      result = await sync.request(row.plugin, data, () => ownsFrame() && ready.value && state.canUse(row.plugin) && frameGeneration === generation)
    } else if (data['type'] === 'call') {
      if (typeof data['name'] !== 'string' || !row.contribution.actions?.includes(data['name'])) throw new Error('action_not_allowed')
      const action = row.plugin.descriptor?.actions.find(a => a.id === data['name'])
      if (!action || (data['arguments'] !== undefined && !isObject(data['arguments']))) throw new Error('invalid_arguments')
      const invoke = () => extensionRequest(extensionPath(row.plugin.id) + '/invoke', {
        action: action.id, arguments: data['arguments'] || {}, expected_generation: generation,
      }).then(response => response['result'])
      result = await (action.background === true
        ? rememberBackgroundStart(invoke, row.plugin.id, action.id, row.contribution.label, generation)
        : invoke())
      if (action.execution === 'task') {
        if (!isObject(result) || typeof result['task_id'] !== 'string' || result['plugin_id'] !== row.plugin.id || result['action_id'] !== action.id || result['generation'] !== generation) throw new Error('invalid_task')
        if (action.background === true) {
          if (ownsFrame()) adoptedTasks.add(result['task_id'])
        } else {
          if (!ownsFrame()) { cancelTask(result); return }
          tasks.set(result['task_id'], result)
        }
      }
    } else {
      const id = data['task_id'] ?? (isObject(data['arguments']) ? data['arguments']['task_id'] : undefined)
      if (typeof id !== 'string') throw new Error('task_not_owned')
      const owned = tasks.get(id)
      const adopted = adoptedTasks.has(id) ? backgroundTask(id, row.plugin.id, generation, backgroundActions.value) : undefined
      if (!owned && !adopted) throw new Error('task_not_owned')
      const cancel = data['type'] === 'task.cancel'
      if (adopted && cancel) {
        result = await stopMenuTask(adopted)
        if (!result) throw new Error('task_cancel_failed')
      } else {
        const response = await extensionRequest('/tasks/' + encodeURIComponent(id) + (cancel ? '/cancel' : ''), cancel ? {} : undefined)
        const task = response['task']
        if (adopted) {
          acceptTaskSnapshot(adopted, task)
          result = adopted.snapshot
        } else {
          if (!isObject(task) || task['task_id'] !== id || task['plugin_id'] !== row.plugin.id || task['action_id'] !== owned?.['action_id'] || task['generation'] !== generation) throw new Error('invalid_task')
          result = task
          if (ownsFrame()) tasks.set(id, task)
        }
      }
    }
    if (state.loading.value) await state.waitForRefresh()
    if (!ownsFrame()) return
    if (!state.canUse(row.plugin)) throw new Error(state.loading.value ? 'state_refreshing' : 'state_unavailable')
    postFrame(target, { type: 'result', request_id: data['request_id'], result })
  } catch (e) {
    if (ownsFrame()) {
      if (initializing) failFrame('扩展界面初始化失败，请重试。')
      else if (data['type'] === 'sync.request') {
        postFrame(target, { type: 'error', request_id: data['request_id'], error: '同步操作失败，请检查已保存的连接和服务状态后重试。' })
      }
      else if (data['type'] === 'call' && e instanceof BridgeError && e.code === 'stale_generation') {
        postFrame(target, { type: 'error', request_id: data['request_id'], error: e.code })
        close()
        feedback.value = '插件版本或运行环境已变化，请重新打开扩展界面。'
        emit('feedback', feedback.value)
        void state.refresh()
      } else postFrame(target, { type: 'error', request_id: data['request_id'], error: e instanceof Error ? e.message : String(e) })
    }
  } finally {
    if (initializing && initializingSession === current) initializingSession = undefined
    if (current === session && typeof data['request_id'] === 'string') requests.delete(data['request_id'])
  }
}

watch(state.revision, close, { flush: 'sync' })
watch(() => [props.slot, props.pluginId], () => { close(); feedback.value = '' }, { flush: 'sync' })
onMounted(() => window.addEventListener('message', receive))
onUnmounted(() => { disposed = true; close(); window.removeEventListener('message', receive) })
</script>

<template>
  <div class="extension-slot" :data-extension-slot="slot" :hidden="menuOnly">
    <template v-if="!menuOnly">
      <p v-if="loading && !pluginId" role="status">正在加载扩展</p>
      <p v-else-if="error && !pluginId" role="alert">{{ error }} <NButton size="small" @click="state.refresh">重试</NButton></p>
      <div v-if="rows.length" class="extension-actions">
        <NButton v-for="row in rows" :key="row.key" class="import-row" :aria-haspopup="row.action ? undefined : 'dialog'" :disabled="menuInvocations.has(row.key)" @click="activate(row.key)">{{ row.contribution.label }}</NButton>
      </div>
      <p v-if="feedback" role="status">{{ feedback }}</p>
    </template>
    <NModal :show="!!active" preset="card" size="small" :title="active?.contribution.label || ''"
      style="width: min(720px, calc(100vw - 32px)); max-height: calc(100vh - 32px)"
      :content-style="{ display: 'flex', flexDirection: 'column', minHeight: 0, overflow: 'auto' }"
      :mask-closable="false" @update:show="(show: boolean) => { if (!show) close() }">
      <template v-if="active">
        <p v-if="migrationRequired.length" role="status">以下路径需要在扩展界面中重新选择并授权：{{ migrationRequired.join('、') }}</p>
        <p v-if="frameError" role="alert">{{ frameError }} <NButton @click="open(active)">重试</NButton></p>
        <div v-else class="frame-body" :aria-busy="!ready" :style="contentHeight ? { maxHeight: `${contentHeight}px` } : undefined">
          <p v-if="!ready" role="status">{{ slow ? '加载时间较长，可继续等待或重新加载。' : loading ? '正在检查插件状态…' : settings ? '正在初始化扩展界面' : '正在读取插件配置…' }}</p>
          <iframe v-if="settings" :key="session" ref="frame" :class="{ pending: !ready }" :src="frameUrl" :title="active.contribution.label" sandbox="allow-scripts" referrerpolicy="no-referrer" @error="frameLoadError" />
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
    <NModal v-if="syncPrompt" :show="true" preset="card" size="small" :mask-closable="false" :title="syncPrompt.title" :aria-label="syncPrompt.title"
      style="width: min(440px, 95vw); overflow-wrap: anywhere" @update:show="!$event && sync.answer(false)">
      <template v-if="syncPrompt">
        <strong>{{ syncPrompt.target }}</strong>
        <p style="white-space: pre-line">{{ syncPrompt.detail }}</p>
        <ul v-if="syncPrompt.files" tabindex="0" aria-label="待删除的孤儿文件" style="max-height: 30vh; overflow: auto">
          <li v-for="file in syncPrompt.files" :key="file">{{ file }}</li>
        </ul>
        <div class="frame-actions">
          <NButton size="small" @click="sync.answer(false)">取消</NButton>
          <NButton size="small" :type="syncPrompt.files ? 'error' : 'primary'" @click="sync.answer(true)">{{ syncPrompt.files ? '确认删除' : '确认保存' }}</NButton>
        </div>
      </template>
    </NModal>
    <NModal v-if="menuOnly" v-model:show="taskPanelOpen" preset="card" title="扩展任务" :mask-closable="false" style="width: min(560px, 95vw)">
      <ul class="extension-task-list">
        <li v-for="task in menuTasks.values()" :key="task.identity.task_id">
           <div class="task-heading"><strong>{{ task.label }}</strong><span>{{ task.identity.plugin_id }}</span><NButton size="tiny" quaternary @click="openTaskLogs(task)">查看日志</NButton></div>
           <p class="task-status" role="status">{{ menuTaskStatus(task) }}</p>
           <div class="task-progress"><span v-for="line in taskProgressLines(task)" :key="line">{{ line }}</span></div>
           <p class="task-help">进度由插件按阶段上报。显示“等待插件上报首个进度”表示当前还没有可读字段，不代表任务失败。</p>
           <div v-if="taskResultLines(task).length" class="task-result"><span v-for="line in taskResultLines(task)" :key="line">{{ line }}</span></div>
           <p v-if="task.snapshot['error']" role="alert">{{ task.snapshot['error'] }}</p>
          <p v-if="task.readFailure" role="alert">{{ task.readFailure }} <NButton size="small" :disabled="task.stopping" @click="readMenuTask(task)">刷新任务</NButton></p>
          <p v-if="task.stopFailure" role="alert">{{ task.stopFailure }}</p>
          <NButton v-if="canStopMenuTask(task)" size="small" :disabled="task.stopping" @click="stopMenuTask(task)">停止任务</NButton>
        </li>
      </ul>
    </NModal>
    <NModal v-if="logTask" :show="true" preset="card" title="任务日志" :mask-closable="false" style="width: min(680px, 95vw)" @update:show="!$event && (logTask = null)">
      <p class="task-log-caption">{{ logTask.label }} · {{ logTask.identity.task_id }}</p>
      <p v-if="logsLoading" role="status">正在读取日志…</p>
      <p v-else-if="logsError" role="alert">{{ logsError }}</p>
      <div v-else-if="taskLogs" class="task-log-list">
        <p v-if="!taskLogs.entries.length" class="task-help">当前任务没有日志记录。</p>
        <div v-for="(entry, index) in taskLogs.entries" :key="`${index}-${entry.message}`" class="task-log-entry" :data-level="entry.level">
          <span class="task-log-level">{{ entry.level }}</span><span>{{ entry.message }}</span>
        </div>
        <p v-if="taskLogs.dropped" class="task-help">较早的 {{ taskLogs.dropped }} 条日志因容量限制已丢弃。</p>
      </div>
      <div class="frame-actions"><NButton size="small" @click="logTask = null">关闭</NButton></div>
    </NModal>
  </div>
</template>

<style scoped>
.extension-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.extension-task-list { max-height: 60vh; overflow: auto; overscroll-behavior: contain; padding-inline-start: 20px; overflow-wrap: anywhere; }
.extension-task-list pre { white-space: pre-wrap; }
.extension-task-list li { list-style: none; margin: 0 0 16px; padding: 12px; border: 1px solid var(--gray-6); border-radius: 8px; }
.task-heading { display: flex; align-items: center; gap: 8px; }
.task-heading span { color: var(--gray-11); font-size: 12px; margin-right: auto; }
.task-status { margin: 8px 0 4px; font-weight: 600; }
.task-progress, .task-result { display: flex; flex-wrap: wrap; gap: 6px 12px; color: var(--gray-12); font-size: 13px; }
.task-progress span, .task-result span { white-space: pre-wrap; }
.task-help, .task-log-caption { color: var(--gray-11); font-size: 12px; }
.task-log-list { max-height: 55vh; overflow: auto; border: 1px solid var(--gray-6); border-radius: 6px; padding: 8px; }
.task-log-entry { display: grid; grid-template-columns: 64px 1fr; gap: 8px; padding: 5px 0; white-space: pre-wrap; overflow-wrap: anywhere; font: 12px/1.5 ui-monospace, SFMono-Regular, Consolas, monospace; }
.task-log-level { color: var(--gray-11); }
.task-log-entry[data-level="error"] .task-log-level { color: var(--red-11); }
.task-log-entry[data-level="warning"] .task-log-level { color: var(--amber-11); }
.import-row:focus-visible { outline: 2px solid var(--blue-11); outline-offset: 2px; }
.frame-body { position: relative; height: min(540px, calc(100vh - 156px)); min-height: 120px; }
.frame-body p { position: absolute; inset: 0; display: grid; place-items: center; color: var(--gray-11); }
iframe { display: block; width: 100%; height: 100%; border: 0; }
iframe.pending { visibility: hidden; }
.frame-actions { display: flex; align-items: center; gap: 8px; flex: none; padding-top: 12px; border-top: 1px solid var(--gray-6); }
.frame-actions > :last-child { margin-left: auto; }
</style>
