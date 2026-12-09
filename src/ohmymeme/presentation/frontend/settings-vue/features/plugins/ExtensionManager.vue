<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, useId, watch } from 'vue'
import { NButton, NInput, NTag } from 'naive-ui'
import { Settings } from '@lucide/vue'
import ExtensionSlot from './ExtensionSlot.vue'
import { installFailureText } from './installFailure'
import { BridgeError } from '../../../shared/bridge/errors'
import { decodeExtensionResponse, extensionPath, extensionRequest, extensionRows, extensionStatus, isObject, notifyExtensionsChanged, useExtensionState } from '../../../shared/extension-state'
import NetworkGroup from '../network/NetworkGroup.vue'
import * as repositoryApi from './repositoryApi'

const state = useExtensionState()
const { plugins, loading, error } = state
const source = ref('')
const selected = ref('')
const repositories = ref<repositoryApi.Repository[]>([])
const catalog = ref<repositoryApi.RepositoryPlugin[]>([])
const repositoryLoading = ref(false)
const repositoryError = ref('')
const catalogLoading = ref(false)
const catalogError = ref('')
const busy = ref(false)
const message = ref('')
const failure = ref('')
const showDetail = ref(false)
const showRepositories = ref(false)
const showConnections = ref(false)
const editingRepository = ref('')
const repositoryUrl = ref('')
const repositoryPreview = ref<Awaited<ReturnType<typeof repositoryApi.previewRepository>> | null>(null)
const installPreview = ref<Awaited<ReturnType<typeof repositoryApi.inspectRepositoryPlugin>> | null>(null)
const editorOpen = ref(false)
const schemaText = ref('')
const settingsText = ref('')
const migrationRequired = ref<string[]>([])
const sourceId = useId()
const urlId = useId()
const detailHeading = ref<HTMLElement | null>(null)
const previewHeading = ref<HTMLElement | null>(null)
const list = ref<HTMLElement | null>(null)
let catalogGeneration = 0
let repositoryGeneration = 0
let detailGeneration = 0

const currentSource = computed(() => repositories.value.find(row => row.id === source.value))
const rows = computed(() => source.value
  ? catalog.value.map(row => ({ id: row.id, label: row.name, version: row.version }))
  : plugins.value.map(row => ({ id: row.id, label: row.label || row.id, version: row.version })))
const installed = computed(() => plugins.value.find(row => row.id === selected.value))
const candidate = computed(() => source.value ? catalog.value.find(row => row.id === selected.value) : undefined)
const current = computed(() => rows.value.find(row => row.id === selected.value))
const contributions = computed(() => extensionRows(state, undefined, installed.value?.id).filter(row => row.plugin.id === selected.value))
const status = computed(() => installed.value ? extensionStatus(installed.value) : '')
const installationSource = computed(() => {
  if (!installed.value) return '尚未安装'
  const source = installed.value.source
  if (source?.repository_url) return source.repository_url
  if (source?.kind === 'local-zip') return '本地 ZIP'
  if (source?.kind === 'github-release' && source.repo) return `GitHub · ${source.repo}`
  return '未记录'
})
const repositoryMessages = new Map([
  ['duplicate_repository', '该仓库地址已添加。'],
  ['invalid_repo', '请输入有效的 GitHub 仓库地址。'],
  ['invalid_repository_index', '仓库索引格式无效，请检查地址后重新预览。'],
  ['repository_not_found', '仓库已移除，请刷新来源列表。'],
  ['repository_preview_changed', '仓库或附件已变化，请重新预览。'],
  ['repository_plugin_not_found', '插件版本已变化，请刷新仓库。'],
  ['repository_version_not_newer', '仓库版本未高于已安装版本。'],
  ['github_request_failed', '暂时无法读取仓库，请重试。'],
])
const locked = computed(() => busy.value || loading.value || !!error.value)
const compatibilityIssue = computed(() => {
  const plugin = candidate.value
  if (!plugin) return ''
  if (plugin.reason === 'incompatible_host') return '当前宿主版本不兼容'
  if (!plugin.asset) return '仓库未提供当前平台的 ZIP'
  if (!plugin.compatible) return '此版本不可安装'
  return ''
})
const noUpgrade = computed(() => !!(candidate.value && installed.value?.version && !repositoryApi.isVersionNewer(candidate.value.version, installed.value.version)))
const unavailable = computed(() => !!compatibilityIssue.value || noUpgrade.value)

function describe(value: unknown) {
  if (!(value instanceof BridgeError)) return value instanceof Error ? value.message : String(value)
  const code = value.code
  const known = repositoryMessages.get(code)
  if (known) return known
  const translated = installFailureText(code)
  return translated === code ? `${value.message || code}。请刷新后重试。` : translated
}

function resetDetail() {
  detailGeneration++
  installPreview.value = null
  editorOpen.value = false
  schemaText.value = ''
  settingsText.value = ''
  migrationRequired.value = []
}

watch([source, selected, state.revision], resetDetail, { flush: 'sync' })
watch(repositoryUrl, () => { repositoryPreview.value = null }, { flush: 'sync' })
watch([rows, catalogLoading, catalogError, loading, error], () => {
  if (!(source.value ? catalogLoading.value || catalogError.value : loading.value || error.value) && !rows.value.some(row => row.id === selected.value)) {
    selected.value = rows.value[0]?.id ?? ''
    if (!selected.value) showDetail.value = false
  }
})

async function loadRepositories() {
  const generation = ++repositoryGeneration
  repositoryLoading.value = true
  repositoryError.value = ''
  try {
    const result = await repositoryApi.listRepositories()
    if (generation !== repositoryGeneration) return
    repositories.value = result
    if (source.value && !currentSource.value) {
      chooseSource('')
      message.value = '当前仓库已移除，已切换至已安装插件。'
    }
  } catch (e) {
    if (generation === repositoryGeneration) repositoryError.value = describe(e)
  } finally {
    if (generation === repositoryGeneration) repositoryLoading.value = false
  }
}

async function loadCatalog() {
  const generation = ++catalogGeneration
  const repository = currentSource.value
  catalogError.value = ''
  catalogLoading.value = !!repository
  if (!repository) { catalog.value = []; return }
  try {
    const result = await repositoryApi.discoverRepository(repository)
    if (generation === catalogGeneration) catalog.value = result
  } catch (e) {
    if (generation !== catalogGeneration) return
    catalog.value = []
    catalogError.value = describe(e)
    if (e instanceof BridgeError && e.code === 'repository_not_found') await loadRepositories()
  } finally {
    if (generation === catalogGeneration) catalogLoading.value = false
  }
}

// 来源地址也是目录权威的一部分。同 ID 的地址变更使旧结果和预览立即失效。
watch([source, () => currentSource.value?.url], () => {
  resetDetail()
  catalog.value = []
  void loadCatalog()
}, { flush: 'sync' })

function chooseSource(id: string) {
  if (id === source.value) return
  source.value = id
  showDetail.value = false
  showRepositories.value = false
  showConnections.value = false
  failure.value = ''
  message.value = ''
}

async function refresh() {
  if (busy.value) return
  resetDetail()
  repositoryPreview.value = null
  failure.value = ''
  const previousCatalog = catalogGeneration
  const previousSource = source.value
  const refreshingPlugins = state.refresh()
  await loadRepositories()
  if (previousSource && previousCatalog === catalogGeneration) await loadCatalog()
  await refreshingPlugins
}

async function selectPlugin(id: string) {
  if (id !== selected.value) { failure.value = ''; message.value = '' }
  selected.value = id
  showDetail.value = true
  showRepositories.value = false
  showConnections.value = false
  await nextTick()
  detailHeading.value?.focus()
}

async function backToList() {
  showDetail.value = false
  showConnections.value = false
  showRepositories.value = false
  await nextTick()
  const target = list.value?.querySelector<HTMLElement>('[aria-pressed="true"]') ?? list.value?.querySelector('select')
  target?.focus()
}

function editRepository(repository?: repositoryApi.Repository) {
  editingRepository.value = repository?.id ?? ''
  repositoryUrl.value = repository?.url ?? ''
  repositoryPreview.value = null
  failure.value = ''
  message.value = ''
}

async function manageRepositories() {
  showRepositories.value = !showRepositories.value
  showConnections.value = false
  editRepository()
  resetDetail()
  await nextTick()
  if (showRepositories.value) detailHeading.value?.focus()
}

async function manageConnections() {
  showConnections.value = true
  showRepositories.value = false
  resetDetail()
  await nextTick()
  detailHeading.value?.focus()
}

async function run(operation: () => Promise<void>, mutatesPlugins = false) {
  if (busy.value) return
  busy.value = true
  failure.value = ''
  message.value = ''
  const finishMutation = mutatesPlugins ? state.beginMutation() : undefined
  try { await operation() }
  catch (e) {
    failure.value = describe(e)
    if (e instanceof BridgeError && e.code === 'repository_not_found') void loadRepositories()
  }
  finally {
    if (finishMutation?.()) notifyExtensionsChanged()
    busy.value = false
  }
}

async function inspect() {
  const repository = currentSource.value
  const plugin = candidate.value
  if (!repository || !plugin || unavailable.value || catalogLoading.value || catalogError.value || locked.value) return
  const generation = detailGeneration
  await run(async () => {
    const preview = await repositoryApi.inspectRepositoryPlugin(repository, plugin)
    if (generation === detailGeneration && !loading.value && !error.value) installPreview.value = preview
  })
  await nextTick()
  previewHeading.value?.focus()
}

async function installFromRepository() {
  const preview = installPreview.value
  if (!preview || locked.value || catalogLoading.value || unavailable.value) return
  await run(async () => {
    await repositoryApi.installRepositoryPlugin(preview)
    message.value = `已安装 ${preview.plugin.name} ${preview.plugin.version}`
  }, true)
}

async function installLocal(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file || busy.value) return
  try {
    await run(async () => {
      const data = await decodeExtensionResponse(await fetch('/api/extensions/install', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/octet-stream' }, body: await file.arrayBuffer() }))
      if (typeof data['plugin'] !== 'string' || typeof data['version'] !== 'string') throw new Error('安装结果格式错误')
      chooseSource('')
      selected.value = data['plugin']
      message.value = `已安装 ${data['plugin']} ${data['version']}`
    }, true)
  } finally { input.value = '' }
}

async function changeInstalled(command: 'enabled' | 'uninstall') {
  const plugin = installed.value
  if (!plugin || locked.value) return
  if (command === 'uninstall' && !window.confirm(`确认卸载 ${plugin.label || plugin.id}？`)) return
  await run(async () => {
    await extensionRequest(extensionPath(plugin.id) + '/' + command, command === 'enabled' ? { enabled: plugin.configured_enabled === false } : {})
    message.value = command === 'enabled' ? '启停意图已保存，重启后生效' : '已卸载插件'
  }, true)
}

function settingsDraft(schema: Record<string, unknown>, value: unknown): unknown {
  if (schema['x-secret'] === true) return { operation: 'keep' }
  if (Array.isArray(value)) {
    const items = isObject(schema['items']) ? schema['items'] : {}
    return value.map(item => settingsDraft(items, item))
  }
  if (!isObject(value)) return value
  const properties = isObject(schema['properties']) ? schema['properties'] : {}
  return Object.fromEntries(Object.entries(value).map(([key, item]) => [key,
    settingsDraft(isObject(properties[key]) ? properties[key] : {}, item)]))
}

async function editSettings() {
  const plugin = installed.value
  if (!plugin || locked.value) return
  const generation = detailGeneration
  await run(async () => {
    const data = await extensionRequest(extensionPath(plugin.id) + '/settings')
    if (generation !== detailGeneration) return
    if (!isObject(data['schema']) || !isObject(data['values']) || !Array.isArray(data['migration_required'])
      || !data['migration_required'].every((field: unknown) => typeof field === 'string')) throw new Error('配置格式错误')
    schemaText.value = JSON.stringify({ schema: data['schema'], current: data['values'] }, null, 2)
    settingsText.value = JSON.stringify(settingsDraft(data['schema'], data['values']), null, 2)
    migrationRequired.value = data['migration_required']
    editorOpen.value = true
  })
}

async function saveSettings() {
  const plugin = installed.value
  if (!plugin || locked.value || !editorOpen.value) return
  let patch: unknown
  try { patch = JSON.parse(settingsText.value) }
  catch { failure.value = '配置 JSON 格式错误，请修改后重试。'; return }
  if (!isObject(patch)) { failure.value = '配置必须为 JSON 对象。'; return }
  await run(async () => {
    await extensionRequest(extensionPath(plugin.id) + '/settings', patch)
    message.value = '配置已保存'
  }, true)
}

async function previewSource() {
  const url = repositoryUrl.value.trim()
  if (!url) { failure.value = '请输入仓库地址。'; return }
  repositoryPreview.value = null
  await run(async () => { repositoryPreview.value = await repositoryApi.previewRepository(url) })
  await nextTick()
  previewHeading.value?.focus()
}

async function saveSource() {
  const preview = repositoryPreview.value
  if (!preview) return
  await run(async () => {
    const saved = await repositoryApi.saveRepository(preview, editingRepository.value)
    editRepository()
    message.value = '仓库已保存'
    const generation = catalogGeneration
    await loadRepositories()
    if (source.value === saved.id && generation === catalogGeneration) await loadCatalog()
  })
}

async function removeSource(repository: repositoryApi.Repository) {
  if (busy.value || repository.builtin || !window.confirm(`确认移除仓库 ${repository.name}？已安装插件会保留。`)) return
  await run(async () => {
    await repositoryApi.removeRepository(repository.id)
    if (source.value === repository.id) { chooseSource(''); showRepositories.value = true }
    editRepository()
    message.value = '仓库已移除'
    await loadRepositories()
  })
}

onMounted(loadRepositories)
onUnmounted(() => { catalogGeneration++; repositoryGeneration++; detailGeneration++ })
defineExpose({ refresh })
</script>

<template>
  <section class="extension-manager" aria-label="插件管理">
    <div v-if="failure || message || busy" class="operation-status">
      <p v-if="failure" class="failure" role="alert">{{ failure }}</p>
      <p v-if="message" role="status">{{ message }}</p>
      <p v-if="busy" role="status">正在处理，请稍候</p>
    </div>
    <div class="workbench" :class="{ 'show-detail': showDetail || showRepositories || showConnections }">
      <aside ref="list" class="plugin-list" aria-label="插件列表">
        <div class="source-picker">
          <label :for="sourceId">来源</label>
          <select :id="sourceId" :value="source" :disabled="busy" @change="chooseSource(($event.target as HTMLSelectElement).value)">
            <option value="">已安装</option>
            <option v-for="repository in repositories" :key="repository.id" :value="repository.id">{{ repository.name }} · {{ repository.url }}</option>
          </select>
          <NButton quaternary size="small" aria-label="管理仓库" :aria-expanded="showRepositories" :disabled="busy" @click="manageRepositories">
            <Settings :size="16" aria-hidden="true" />
          </NButton>
        </div>
        <p v-if="repositoryLoading" role="status">正在读取仓库</p>
        <p v-if="repositoryError" role="alert">{{ repositoryError }} <NButton text :disabled="busy" @click="loadRepositories">重试读取仓库</NButton></p>
        <p v-if="source ? catalogLoading : loading" role="status">正在读取插件</p>
        <p v-if="source ? catalogError : error" role="alert">{{ source ? catalogError : error }} <NButton text @click="refresh">重试</NButton></p>
        <p v-else-if="!rows.length && !(source ? catalogLoading : loading)">{{ source ? '此仓库暂无插件' : '尚未安装插件' }}</p>
        <ul class="plugin-rows">
          <li v-for="row in rows" :key="row.id">
            <button type="button" class="plugin-row" :aria-pressed="row.id === selected && !showRepositories" :disabled="busy" @click="selectPlugin(row.id)">
              <strong>{{ row.label }}</strong>
              <span>{{ row.id }}<template v-if="row.version"> · {{ row.version }}</template></span>
            </button>
          </li>
        </ul>
        <label class="local-install">安装本地 ZIP<input type="file" accept=".zip" :disabled="busy" @change="installLocal" /></label>
        <NButton class="connections-button" size="small" :disabled="busy" @click="manageConnections">公共同步连接</NButton>
      </aside>

      <div class="plugin-detail">
        <NButton class="back-to-list" size="small" quaternary :disabled="busy" @click="backToList">返回插件列表</NButton>

        <template v-if="showRepositories">
          <h2 ref="detailHeading" tabindex="-1">仓库管理</h2>
          <ul class="repository-list">
            <li v-for="repository in repositories" :key="repository.id">
              <strong>{{ repository.name }}<template v-if="repository.builtin">（内置）</template></strong>
              <div class="metadata">{{ repository.url }}</div>
              <div v-if="!repository.builtin" class="actions">
                <NButton size="small" :disabled="busy" @click="editRepository(repository)">编辑 {{ repository.name }}</NButton>
                <NButton size="small" type="error" secondary :disabled="busy" @click="removeSource(repository)">移除 {{ repository.name }}</NButton>
              </div>
            </li>
          </ul>
          <form class="source-form" @submit.prevent="previewSource">
            <label :for="urlId">{{ editingRepository ? '编辑仓库地址' : '添加仓库地址' }}</label>
            <input :id="urlId" v-model="repositoryUrl" type="url" name="repository-url" maxlength="240" required placeholder="https://github.com/owner/repository" :disabled="busy" />
            <div class="actions">
              <NButton attr-type="submit" size="small" :disabled="busy">预览仓库</NButton>
              <NButton v-if="editingRepository || repositoryPreview" size="small" :disabled="busy" @click="editRepository()">取消</NButton>
            </div>
          </form>
          <div v-if="repositoryPreview" class="confirmation">
            <h3 ref="previewHeading" tabindex="-1">{{ repositoryPreview.repository.name }}</h3>
            <p>{{ repositoryPreview.repository.url }}</p>
            <p>{{ repositoryPreview.plugins.length }} 个插件</p>
            <NButton size="small" type="primary" :disabled="busy" @click="saveSource">{{ editingRepository ? '保存仓库' : '添加仓库' }}</NButton>
          </div>
        </template>

        <template v-else-if="showConnections">
          <h2 ref="detailHeading" tabindex="-1">公共同步连接</h2>
          <NetworkGroup connection-only />
        </template>
        <template v-else-if="current">
          <h2 ref="detailHeading" tabindex="-1">{{ current.label }}</h2>
          <p class="metadata">{{ current.id }}</p>
          <p v-if="candidate">{{ candidate.description }}</p>
          <dl>
            <template v-if="installed"><dt>已安装版本</dt><dd>{{ installed.version || '未知' }}</dd></template>
            <dt>安装来源</dt><dd>{{ installationSource }}</dd>
            <template v-if="candidate && currentSource">
              <dt>仓库版本</dt><dd>{{ candidate.version }}</dd>
              <dt>仓库来源</dt><dd>{{ currentSource.name }} · {{ currentSource.url }}</dd>
              <dt>宿主版本要求</dt><dd>{{ candidate.engine }}</dd>
              <dt>兼容状态</dt><dd>{{ compatibilityIssue || '兼容当前宿主和平台' }}</dd>
            </template>
          </dl>
          <p v-if="installed"><NTag size="small" :type="installed.can_use ? 'success' : 'warning'">{{ status }}</NTag></p>
          <p v-if="noUpgrade" class="metadata">仓库版本未高于已安装版本。</p>
          <p v-if="installed?.runtime_health === 'failed'" class="failure">插件最近一次运行失败，可重开插件入口重试。</p>
          <p v-if="isObject(installed?.runtime_health) && installed.runtime_health['status'] !== 'ok'" class="metadata">运行状态：{{ JSON.stringify(installed.runtime_health) }}</p>

          <div class="actions">
            <NButton v-if="candidate && !unavailable" size="small" type="primary" :disabled="locked || catalogLoading || !!catalogError || !!installPreview" @click="inspect">{{ installed ? '预览升级' : '预览安装' }}</NButton>
            <template v-if="installed">
              <NButton v-if="installed.schema_version === 3" size="small" :disabled="locked" @click="editSettings">查看 / 编辑配置</NButton>
              <NButton v-if="installed.schema_version === 3" size="small" :disabled="locked" @click="changeInstalled('enabled')">{{ installed.configured_enabled === false ? '启用' : '禁用' }}（重启后生效）</NButton>
              <NButton size="small" type="error" secondary :disabled="locked" @click="changeInstalled('uninstall')">卸载</NButton>
            </template>
          </div>
          <div v-if="installPreview" class="confirmation">
            <h3 ref="previewHeading" tabindex="-1">{{ installPreview.plugin.name }} {{ installPreview.plugin.version }}</h3>
            <p>{{ installPreview.repository.url }}</p>
            <p>{{ installPreview.asset.tag }} · {{ installPreview.asset.ref }} · {{ installPreview.asset.name }} · {{ (installPreview.size / 1048576).toFixed(2) }} MiB</p>
            <p v-if="installPreview.confirmSource" class="failure">
              {{ installationSource === '未记录' ? '已安装版本的来源未知。' : `当前安装来自 ${installationSource}。` }}确认后将改用上方仓库。
            </p>
            <div class="actions">
              <NButton type="primary" size="small" :disabled="locked" @click="installFromRepository">{{ installed ? '确认升级' : '确认安装' }}</NButton>
              <NButton size="small" @click="installPreview = null">取消</NButton>
            </div>
          </div>

          <div v-if="editorOpen" class="confirmation">
            <p v-if="migrationRequired.length" class="failure">路径仍需在扩展界面中重新选择并授权：{{ migrationRequired.join('、') }}</p>
            <details><summary>查看 Schema 和当前状态</summary><pre>{{ schemaText }}</pre></details>
            <p>密钥操作使用 keep 保留、clear 清除、set 设置。</p>
            <NInput v-model:value="settingsText" type="textarea" aria-label="扩展配置 JSON" :autosize="{ minRows: 6, maxRows: 14 }" :input-props="{ 'aria-label': '扩展配置 JSON', spellcheck: 'false' }" />
            <div class="actions">
              <NButton type="primary" :disabled="locked" @click="saveSettings">保存配置</NButton>
              <NButton @click="resetDetail">取消</NButton>
            </div>
          </div>

          <div v-if="installed" :class="{ 'plugin-contributions': contributions.length }">
            <h3 v-if="contributions.length">插件入口</h3>
            <ExtensionSlot :key="selected" :plugin-id="selected" />
          </div>
        </template>
        <p v-else class="metadata">选择插件查看详情。</p>
      </div>
    </div>
  </section>
</template>

<style scoped>
.extension-manager { height: 100%; display: flex; flex-direction: column; container-type: inline-size; }
.workbench { flex: 1; min-height: 0; display: grid; grid-template-columns: minmax(200px, 32%) minmax(0, 1fr); }
.operation-status { padding: 8px 16px; overflow-wrap: anywhere; border-bottom: 1px solid var(--gray-6); }
.operation-status p { margin: 0; }
.plugin-list, .plugin-detail { min-width: 0; overflow: auto; overscroll-behavior: contain; padding: 16px; overflow-wrap: anywhere; }
.plugin-list { background: var(--gray-1); border-inline-end: 1px solid var(--gray-6); }
.source-picker { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px; align-items: end; }
.source-picker label { grid-column: 1 / -1; }
.source-picker select, .source-form input { min-width: 0; min-height: 30px; padding: 4px 8px; font: inherit; color: var(--gray-12); background: var(--gray-2); border: 1px solid var(--gray-9); border-radius: var(--radius-sm); }
.plugin-rows, .repository-list { list-style: none; margin: 12px 0; padding: 0; }
.plugin-row { display: grid; gap: 4px; width: 100%; min-height: 42px; padding: 8px; text-align: start; background: transparent; border: 0; border-radius: var(--radius-sm); color: var(--gray-12); font: inherit; cursor: pointer; }
@media (hover: hover) { .plugin-row[aria-pressed='false']:not(:disabled):hover { background: var(--gray-3); } }
.plugin-row[aria-pressed='true'] { background: var(--blue-a3); color: var(--blue-11); }
.metadata, .plugin-row span, dt { font-size: .75rem; color: var(--gray-11); }
.plugin-detail h2 { font-size: 1.125rem; line-height: 1.4; margin: 0; }
.plugin-detail p { margin: 8px 0; }
.plugin-detail dl { display: grid; grid-template-columns: minmax(76px, auto) minmax(0, 1fr); gap: 6px 12px; margin: 16px 0; }
.plugin-detail dd { margin: 0; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-block: 12px; }
.local-install, .source-form { display: grid; gap: 6px; }
.local-install input { width: 100%; color: var(--gray-11); font: inherit; }
.connections-button { margin-top: 12px; }
.repository-list li, .plugin-contributions, .confirmation { border-top: 1px solid var(--gray-6); padding-block: 12px; margin-top: 12px; }
.plugin-detail h3 { font-size: .875rem; margin: 0 0 8px; }
.failure { color: var(--red-11); }
pre { white-space: pre-wrap; max-height: 220px; overflow: auto; }
.back-to-list { display: none; }
@container (max-width: 540px) {
  .workbench { grid-template-columns: minmax(0, 1fr); }
  .plugin-list { border: 0; }
  .workbench:not(.show-detail) .plugin-detail, .workbench.show-detail .plugin-list { display: none; }
  .back-to-list { display: inline-flex; margin-bottom: 12px; }
}
</style>
