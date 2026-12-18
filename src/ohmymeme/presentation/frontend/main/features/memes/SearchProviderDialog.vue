<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { NButton, NModal, NSpin } from 'naive-ui'
import { ImageOff } from '@lucide/vue'
import { extensionPath, extensionRequest, isObject, type extensionRows } from '../../../shared/extension-state'
import { menuTasks, menuTaskRunning, readMenuTask, rememberMenuTask, stopMenuTask } from '../../../shared/extension-menu-tasks'
import { searchArguments, searchHitIds, verifySearchResults, type SearchArguments, type SearchResultItem } from './searchProvider'

type Provider = ReturnType<typeof extensionRows>[number]
type Task = NonNullable<ReturnType<typeof menuTasks.get>>
const props = defineProps<{ providers: Provider[]; revision: number }>()
const emit = defineEmits<{ copy: [id: number, name: string] }>()
const opened = ref(false)
const selected = ref<string | null>(null)
const args = ref<SearchArguments | null>(null)
const sourceName = ref('')
const busy = ref(false)
const cancelPending = ref(false)
const activeTask = shallowRef<Task | null>(null)
const attempted = ref(false)
const error = ref('')
const results = ref<SearchResultItem[]>([])
const missing = ref(new Set<number>())
const options = computed(() => props.providers.map(row => ({
  value: row.key, label: `${row.contribution.label} · ${row.plugin.label || row.plugin.id}`,
})))
const revision = ref(0)
const providerAvailable = computed(() => revision.value === props.revision && options.value.some(item => item.value === selected.value))
const cancelling = computed(() => cancelPending.value || activeTask.value?.cancelRequested === true || activeTask.value?.stopping === true)
const cancelFailed = computed(() => activeTask.value?.cancelRequested ? '' : activeTask.value?.stopFailure || '')
const retryCancel = computed(() => !!cancelFailed.value && !activeTask.value?.stopping && !activeTask.value?.cancelRequested)
let active: { controller: AbortController; task?: Task } | null = null

// 弹窗关闭或代次撤销时解除会话，迟到的启动响应仍由其续体取消。
function detach() {
  const run = active
  active = null
  busy.value = false
  cancelPending.value = false
  activeTask.value = null
  if (!run) return
  run.controller.abort()
  if (run.task) void releaseTask(run.task)
}

// 用户取消时保留任务会话，等待退出或允许重试失败的停止请求。
function requestCancel() {
  const run = active
  if (!run || (cancelling.value && !retryCancel.value)) return
  cancelPending.value = true
  if (!run.task) return
  if (menuTaskRunning(run.task)) void stopMenuTask(run.task)
  else {
    detach()
    error.value = '搜索已停止。'
  }
}

async function releaseTask(task: Task) {
  if (menuTasks.get(task.identity.task_id) !== task) return
  if (menuTaskRunning(task)) await stopMenuTask(task)
  if (!menuTaskRunning(task) && menuTasks.get(task.identity.task_id) === task) menuTasks.delete(task.identity.task_id)
}

// 每次打开固定搜索来源和插件目录代次，用户确认提供方后才发出请求。
function open(query: string, imageId = 0, name = '') {
  const input = searchArguments(query, imageId)
  if (!input || !props.providers.length) return
  detach()
  revision.value = props.revision
  args.value = input
  sourceName.value = name
  selected.value = props.providers[0]!.key
  attempted.value = false
  error.value = ''
  results.value = []
  missing.value = new Set()
  opened.value = true
}

function close() {
  detach()
  opened.value = false
  results.value = []
}

function selectProvider(key: string) {
  if (busy.value || selected.value === key) return
  selected.value = key
  attempted.value = false
  results.value = []
  error.value = ''
}

// 目录撤销或升级后立即清除旧代次的搜索结果并请求停止任务。
watch(() => props.revision, () => {
  if (!opened.value || revision.value === props.revision) return
  detach()
  results.value = []
  error.value = '搜索提供方已变化，请关闭后重新搜索。'
})
onBeforeUnmount(close)

async function runSearch() {
  const row = props.providers.find(provider => provider.key === selected.value)
  const input = args.value
  const generation = row?.plugin.generation
  if (busy.value || !opened.value || !providerAvailable.value || !input || !row?.action
    || typeof generation !== 'number' || !Number.isSafeInteger(generation)) return
  const action = row.action.id
  const run: NonNullable<typeof active> = { controller: new AbortController() }
  active = run
  const current = () => active === run && opened.value && revision.value === props.revision
  busy.value = true
  cancelPending.value = false
  attempted.value = true
  error.value = ''
  results.value = []
  missing.value = new Set()
  try {
    // 不提前中断启动 HTTP，关闭后仍须取得可信任务身份才能取消。
    const response = await extensionRequest(extensionPath(row.plugin.id) + '/invoke', {
      action, arguments: input, expected_generation: generation,
    })
    const value = response['result']
    if (response['ok'] !== true || !isObject(value) || typeof value['task_id'] !== 'string') throw new Error('搜索任务响应无效')
    rememberMenuTask(value, row.plugin.id, action, row.contribution.label, generation)
    const task = menuTasks.get(value['task_id'])!
    run.task = task
    if (!current()) return
    activeTask.value = task
    if (cancelPending.value) void stopMenuTask(task)
    while (menuTaskRunning(task) && current()) {
      await new Promise(resolve => setTimeout(resolve, 300))
      if (!current()) return
      await readMenuTask(task)
      if (!current()) return
      if (!menuTasks.has(task.identity.task_id)) {
        if (cancelling.value) { error.value = '搜索任务已退出。'; return }
        throw new Error('无法读取搜索任务状态')
      }
      if (task.readFailure && !cancelling.value) throw new Error('无法读取搜索任务状态')
    }
    if (!current()) return
    if (cancelling.value || task.snapshot['state'] === 'cancelled') {
      error.value = '搜索任务已退出。'
      return
    }
    if (task.snapshot['state'] !== 'completed' || task.cancelRequested) throw new Error('搜索任务未完成，请重试。')
    const found = await verifySearchResults(searchHitIds(task.snapshot['result'], input.limit), run.controller.signal)
    if (!current()) return
    results.value = found
  } catch (failure) {
    if (current()) error.value = `${failure instanceof Error ? failure.message : '搜索失败'} 请重试或选择其他提供方。`
  } finally {
    if (run.task) void releaseTask(run.task)
    if (current()) { active = null; busy.value = false; cancelPending.value = false; activeTask.value = null }
  }
}

function markMissing(id: number) {
  missing.value = new Set([...missing.value, id])
}

function copyResult(item: SearchResultItem) {
  if (opened.value && providerAvailable.value
    && results.value.includes(item)) emit('copy', item.id, item.name)
}

defineExpose({ open, opened })
</script>

<template>
  <NModal :show="opened" preset="card" title="扩展搜索" aria-label="扩展搜索" :mask-closable="false" closable
    style="width: min(620px, 94vw)" @update:show="!$event && close()">
    <div class="provider-search">
      <div v-if="args" class="provider-source">{{ args.image_id ? `以图搜图：${sourceName}` : `搜索：${args.query}` }}</div>
      <label for="search-provider-select">搜索提供方</label>
      <div class="provider-controls">
        <select id="search-provider-select" :value="selected" :disabled="busy || revision !== props.revision || !options.length"
          @change="selectProvider(($event.target as HTMLSelectElement).value)">
          <option v-for="option in options" :key="option.value" :value="option.value">{{ option.label }}</option>
        </select>
        <NButton v-if="busy" :disabled="cancelling && !retryCancel" @click="requestCancel">{{ retryCancel ? '重试取消' : cancelling ? '停止中…' : '取消搜索' }}</NButton>
        <NButton v-else type="primary" :disabled="!providerAvailable" @click="runSearch">搜索</NButton>
      </div>
      <div class="provider-status" role="status">
        <template v-if="busy && cancelFailed">{{ cancelFailed }}</template>
        <template v-else-if="busy && cancelling"><NSpin class="provider-spinner" size="small" /> {{ activeTask?.readFailure || '正在停止搜索，等待任务退出…' }}</template>
        <template v-else-if="busy"><NSpin class="provider-spinner" size="small" /> 正在搜索…</template>
        <template v-else-if="error">{{ error }}</template>
        <template v-else-if="!providerAvailable">搜索提供方暂不可用，等待目录刷新后重试。</template>
        <template v-else-if="attempted && !results.length">没有找到匹配的表情包，可选择其他提供方。</template>
        <template v-else-if="results.length">共 {{ results.length }} 项，选择图片复制</template>
      </div>
      <template v-if="!busy && !error && results.length">
        <div class="provider-grid">
          <button v-for="item in results" :key="item.id" type="button" class="meme-card provider-hit" :disabled="!providerAvailable"
            :title="`复制 ${item.name}`" :aria-label="`复制 ${item.name}`" @click="copyResult(item)">
            <div class="provider-image">
              <ImageOff v-if="missing.has(item.id)" :size="24" />
              <img v-else :src="`/api/thumb/${item.id}/${encodeURIComponent(item.filename)}`" :alt="item.name" loading="lazy" @error="markMissing(item.id)" />
            </div>
            <span>{{ item.name }}</span>
          </button>
        </div>
      </template>
    </div>
  </NModal>
</template>

<style scoped>
.provider-search { display: flex; flex-direction: column; gap: 10px; max-height: 70vh; overflow: auto; overscroll-behavior: contain; }
.provider-source { overflow-wrap: anywhere; color: var(--gray-11); user-select: text; }
.provider-controls { display: flex; flex-wrap: wrap; gap: 8px; }
.provider-controls select {
  flex: 1 1 160px;
  min-width: 0;
  max-width: 100%;
  min-height: 34px;
  padding-inline: 10px;
  border: 1px solid var(--gray-9);
  border-radius: var(--radius-sm);
  background: var(--gray-3);
  color: var(--gray-12);
  color-scheme: dark;
  font: inherit;
}
.provider-status { display: flex; align-items: center; gap: 8px; min-height: 32px; color: var(--gray-11); overflow-wrap: anywhere; }
.provider-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(96px, 100%), 1fr)); gap: 10px; padding: 4px; }
.provider-hit { display: flex; flex-direction: column; min-width: 0; color: var(--gray-12); font: inherit; padding: 0; }
.provider-hit:disabled { cursor: default; opacity: 0.65; transform: none; }
.provider-image { width: 100%; aspect-ratio: 1; display: grid; place-items: center; }
.provider-image img { width: 100%; height: 100%; object-fit: scale-down; }
.provider-hit span { display: block; width: 100%; overflow-wrap: anywhere; padding: 6px; }
@media (prefers-reduced-motion: reduce) {
  .provider-spinner { display: none; }
  .provider-hit { transition: none; }
  .provider-hit:active { transform: none; }
}
</style>
