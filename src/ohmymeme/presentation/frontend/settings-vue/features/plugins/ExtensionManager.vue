<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, useId, watch } from 'vue'
import { NButton, NEmpty, NInput, NModal, NSelect, NSwitch, NTag } from 'naive-ui'
import { ArrowLeft, Boxes, FileArchive, Puzzle, Settings, Store } from '@lucide/vue'
import ExtensionSlot from './ExtensionSlot.vue'
import { installFailureText } from './installFailure'
import { BridgeError } from '../../../shared/bridge/errors'
import { decodeExtensionResponse, extensionPath, extensionRequest, extensionRows, extensionStatus, isObject, notifyExtensionsChanged, useExtensionState } from '../../../shared/extension-state'
import * as repositoryApi from './repositoryApi'
import type { ExtensionPlugin } from '../../../shared/extension-state'
import type { GithubCandidate } from '../../../main/shared/generated/bridge'

const state = useExtensionState()
const { plugins, loading, error } = state
const source = ref('')
const selected = ref('')
const repositories = ref<repositoryApi.Repository[]>([])
const catalogResult = shallowRef<Awaited<ReturnType<typeof repositoryApi.discoverRepository>> | null>(null)
const catalog = computed(() => catalogResult.value?.plugins ?? [])
const repositoryLoading = ref(false)
const repositoryError = ref('')
const catalogLoading = ref(false)
const catalogError = ref('')
const busy = ref(false)
const message = ref('')
const failure = ref('')
const showDetail = ref(false)
const showRepositories = ref(false)
const editingRepository = ref('')
const repositoryUrl = ref('')
const repositoryPreview = ref<Awaited<ReturnType<typeof repositoryApi.previewRepository>> | null>(null)
const githubRelease = shallowRef<{ ref: string; candidates: GithubCandidate[] } | null>(null)
const githubPlugin = ref('')
const githubAsset = ref('')
const installPreview = ref<Awaited<ReturnType<typeof repositoryApi.inspectRepositoryPlugin>> | null>(null)
const updateCheck = shallowRef<{
  state: 'checking' | 'failed' | 'done'; text: string; plugin?: repositoryApi.RepositoryPlugin
} | null>(null)
const confirmation = shallowRef<{ plugin: ExtensionPlugin; action: 'disable' | 'uninstall' } | null>(null)
const advanced = ref(false)
const editorOpen = ref(false)
const schemaText = ref('')
const settingsText = ref('')
const migrationRequired = ref<string[]>([])
const sourcePicker = ref<InstanceType<typeof NSelect> | null>(null)
const zipPicker = ref<HTMLInputElement | null>(null)
const urlId = useId()
const detailHeading = ref<HTMLElement | null>(null)
const previewHeading = ref<HTMLElement | null>(null)
const list = ref<HTMLElement | null>(null)
let catalogGeneration = 0
let repositoryGeneration = 0
let detailGeneration = 0

const currentSource = computed(() => repositories.value.find(row => row.id === source.value))
const official = computed(() => repositories.value.find(row => row.builtin))
const sourceOptions = computed(() => [
  { value: '', label: '已安装' },
  ...repositories.value.map(row => ({ value: row.id, label: `${row.name} · ${row.url}` })),
])
const reading = computed(() => source.value ? catalogLoading.value : loading.value)
const readError = computed(() => source.value ? catalogError.value : error.value)
const rows = computed(() => source.value
  ? catalog.value.map(row => ({ id: row.id, label: row.name, version: row.version }))
  : plugins.value.map(row => ({ id: row.id, label: row.label || row.id, version: row.version })))
const installed = computed(() => plugins.value.find(row => row.id === selected.value))
const updateRepository = computed(() => repositoryApi.installedRepository(repositories.value, installed.value?.source))
const candidate = computed(() => source.value ? catalog.value.find(row => row.id === selected.value) : undefined)
const current = computed(() => rows.value.find(row => row.id === selected.value))
const contributions = computed(() => extensionRows(state, undefined, installed.value?.id).filter(row => row.plugin.id === selected.value))
const status = computed(() => installed.value ? extensionStatus(installed.value) : '')
const installationSource = computed(() => {
  if (!installed.value) return '尚未安装'
  const source = installed.value.source
  if (source?.repository_url) return source.repository_url
  if (updateRepository.value) return updateRepository.value.url
  if (source?.kind === 'local-zip') return '本地 ZIP'
  if (source?.kind === 'github-release' && source.repo) return `GitHub · ${source.repo}`
  return '未记录'
})
const repositoryMessages = new Map([
  ['duplicate_repository', '该仓库地址已添加。'],
  ['invalid_repo', '请输入有效的 GitHub 仓库地址。'],
  ['invalid_repository_index', '仓库索引格式无效，请检查地址后重新预览。'],
  ['repository_not_found', '仓库已移除，请刷新来源列表。'],
  ['repository_preview_changed', '仓库或附件已变化，请刷新仓库后重试。'],
  ['repository_plugin_not_found', '插件版本已变化，请刷新仓库。'],
  ['repository_version_not_newer', '仓库版本未高于已安装版本。'],
  ['github_request_failed', '暂时无法读取仓库，请重试。'],
  ['github_token_invalid', 'GitHub Token 无效或已过期。请在「设置 → 基础设置」更新 GitHub Token。'],
  ['github_forbidden', 'GitHub 拒绝访问。请检查仓库访问权限及 GitHub Token 的权限。'],
  ['github_token_unavailable', '暂时无法读取 GitHub Token。请在「设置 → 基础设置」重新保存 GitHub Token。'],
])
const timeFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' })
const catalogCacheText = computed(() => {
  const cache = catalogResult.value?.cache
  if (!cache || catalogLoading.value) return ''
  const fetched = timeFormat.format(cache.fetched_at * 1000)
  if (cache.state === 'fresh') return `缓存于 ${fetched}`
  const summary = `正在使用 ${fetched} 的过期缓存。`
  if (cache.reason === 'github_rate_limited') return summary + rateLimitText(cache.retry_at)
  return summary + (cache.reason === 'github_request_failed' ? 'GitHub 请求失败。' : '暂时无法刷新仓库。')
})
const locked = computed(() => busy.value || loading.value || !!error.value)
function pluginCompatibilityIssue(plugin: repositoryApi.RepositoryPlugin) {
  if (!plugin.compatible || !plugin.asset) {
    const reason = installFailureText(plugin.reason)
    return plugin.reason && reason !== plugin.reason ? reason : '此版本不可安装'
  }
  return ''
}
const compatibilityIssue = computed(() => candidate.value ? pluginCompatibilityIssue(candidate.value) : '')
const noUpgrade = computed(() => !!(candidate.value && installed.value?.version && !repositoryApi.isVersionNewer(candidate.value.version, installed.value.version)))
const unavailable = computed(() => !!compatibilityIssue.value || noUpgrade.value)
const githubPlugins = computed(() => {
  const names = new Map<string, string | null>()
  for (const candidate of githubRelease.value?.candidates ?? []) {
    if (!names.get(candidate.plugin_id)) names.set(candidate.plugin_id, candidate.label)
  }
  return Array.from(names, ([id, label]) => ({ id, label: label ? `${label} · ${id}` : id }))
    .sort((first, second) => first.label.localeCompare(second.label))
})
const githubAssets = computed(() => githubRelease.value?.candidates.filter(asset => asset.plugin_id === githubPlugin.value) ?? [])
const selectedGithubAsset = computed(() => githubAssets.value.length === 1
  ? githubAssets.value[0]
  : githubAssets.value.find(asset => asset.name === githubAsset.value))

// Naive UI 的可搜索选择框将 input-props 传给实际接收键盘输入的元素。
function pickerProps(label: string, value: () => string, wide = false) {
  const id = useId()
  const open = ref(false)
  return computed(() => ({
    filterable: true,
    consistentMenuWidth: !wide,
    menuProps: { id, role: 'listbox', style: wide ? { width: 'min(380px, calc(100vw - 32px))' } : {} },
    inputProps: {
      role: 'combobox', 'aria-label': label, 'aria-expanded': open.value,
      'aria-controls': open.value ? id : undefined, 'aria-autocomplete': 'list' as const,
    },
    nodeProps: (option: { value?: unknown; label?: unknown }) => ({
      role: 'option', 'aria-selected': option.value === value(), title: String(option.label),
    }),
    onUpdateShow: (show: boolean) => { open.value = show },
  }))
}
const sourceProps = pickerProps('插件来源', () => source.value, true)
const pluginProps = pickerProps('官方插件名称', () => githubPlugin.value)
const assetProps = pickerProps('插件版本与平台', () => githubAsset.value)

function rateLimitText(retryAt: unknown) {
  const retry = repositoryApi.isUnixTime(retryAt) ? `可在 ${timeFormat.format(retryAt * 1000)} 后重试。` : '请稍后重试。'
  return `GitHub 请求已被限流。${retry}也可在「设置 → 基础设置」配置 GitHub Token。`
}

function describe(value: unknown) {
  if (!(value instanceof BridgeError)) return value instanceof Error ? value.message : String(value)
  const code = value.code
  if (code === 'github_rate_limited') return rateLimitText(value.details['retry_at'])
  const known = repositoryMessages.get(code)
  if (known) return known
  const translated = installFailureText(code)
  return translated === code ? '操作失败，请刷新后重试。' : translated
}

function resetDetail() {
  detailGeneration++
  updateCheck.value = null
  installPreview.value = null
  confirmation.value = null
  advanced.value = false
  editorOpen.value = false
  schemaText.value = ''
  settingsText.value = ''
  migrationRequired.value = []
}

watch([source, selected, state.revision], resetDetail, { flush: 'sync' })
watch(() => {
  if (source.value) return ''
  const recorded = installed.value?.source
  const repository = updateRepository.value
  return JSON.stringify([recorded?.kind, recorded?.repository_id, recorded?.repository_url, repository?.id, repository?.url])
}, () => { if (!source.value) resetDetail() }, { flush: 'sync' })
watch(repositoryUrl, () => { repositoryPreview.value = null }, { flush: 'sync' })
watch(githubPlugin, () => { githubAsset.value = '' }, { flush: 'sync' })
// 主窗口可能已经载入目录，首屏与后续刷新使用同一选择规则。
function syncSelection() {
  if (!(source.value ? catalogLoading.value || catalogError.value : loading.value || error.value) && !rows.value.some(row => row.id === selected.value)) {
    selected.value = rows.value[0]?.id ?? ''
    if (!selected.value) showDetail.value = false
  }
}
onMounted(syncSelection)
watch([rows, catalogLoading, catalogError, loading, error], syncSelection)

async function loadRepositories(forceSource?: string) {
  const generation = ++repositoryGeneration
  repositoryLoading.value = true
  repositoryError.value = ''
  try {
    const result = await repositoryApi.listRepositories()
    if (generation !== repositoryGeneration) return
    const previousUrl = currentSource.value?.url
    repositories.value = result
    if (source.value && !currentSource.value) {
      chooseSource('')
      message.value = '当前仓库已移除，已切换至已安装插件。'
    } else if (currentSource.value?.url !== previousUrl) {
      resetCatalog(forceSource === source.value)
    }
  } catch (e) {
    if (generation === repositoryGeneration) repositoryError.value = describe(e)
  } finally {
    if (generation === repositoryGeneration) repositoryLoading.value = false
  }
}

async function loadCatalog(force = false) {
  const generation = ++catalogGeneration
  const repository = currentSource.value
  catalogError.value = ''
  catalogLoading.value = !!repository
  if (!repository) { catalogResult.value = null; return }
  try {
    const result = await repositoryApi.discoverRepository(repository, force)
    if (generation === catalogGeneration) catalogResult.value = result
  } catch (e) {
    if (generation !== catalogGeneration) return
    catalogResult.value = null
    catalogError.value = describe(e)
    if (e instanceof BridgeError && e.code === 'repository_not_found') await loadRepositories()
  } finally {
    if (generation === catalogGeneration) catalogLoading.value = false
  }
}

// 来源地址也是目录权威的一部分。同 ID 的地址变更使旧结果和预览立即失效。
function resetCatalog(force = false) {
  resetDetail()
  catalogResult.value = null
  void loadCatalog(force)
}
watch(source, () => resetCatalog(), { flush: 'sync' })

function chooseSource(id: string) {
  if (id === source.value) return
  source.value = id
  showDetail.value = false
  showRepositories.value = false
  failure.value = ''
  message.value = ''
}

// 空态操作会移除当前按钮，切换后将焦点交给常驻的来源选择器。
async function browseSource(id: string) {
  chooseSource(id)
  await nextTick()
  sourcePicker.value?.focus()
}

async function refresh() {
  if (busy.value) return
  resetDetail()
  resetGithubDiscovery()
  repositoryPreview.value = null
  failure.value = ''
  const previousCatalog = catalogGeneration
  const previousSource = source.value
  const refreshingPlugins = state.refresh()
  await loadRepositories(previousSource)
  if (previousSource && previousCatalog === catalogGeneration) await loadCatalog(true)
  await refreshingPlugins
}

async function selectPlugin(id: string) {
  if (id !== selected.value) { failure.value = ''; message.value = '' }
  selected.value = id
  showDetail.value = true
  showRepositories.value = false
  await nextTick()
  detailHeading.value?.focus()
}

async function backToList() {
  resetDetail()
  showDetail.value = false
  showRepositories.value = false
  await nextTick()
  const target = list.value?.querySelector<HTMLElement>('[aria-pressed="true"]')
  if (target) target.focus()
  else sourcePicker.value?.focus()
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
  editRepository()
  resetDetail()
  await nextTick()
  if (showRepositories.value) detailHeading.value?.focus()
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

// 主动刷新或附件失效时撤销旧 Release 选择。
function resetGithubDiscovery() {
  githubRelease.value = null
  githubPlugin.value = ''
}

// 只有显式点击才调用官方 Release 发现入口。
async function discoverGithub() {
  if (busy.value) return
  resetGithubDiscovery()
  await run(async () => {
    const { ref: releaseRef, candidates } = await extensionRequest('/github/discover', {})
    if (typeof releaseRef !== 'string' || !releaseRef || !Array.isArray(candidates)) throw new Error('官方插件列表格式错误')
    const assets: GithubCandidate[] = []
    for (const candidate of candidates) {
      if (!isObject(candidate)) throw new Error('官方插件列表格式错误')
      const { plugin_id, label, name, version, target_tag, size, preview } = candidate
      if (typeof plugin_id !== 'string' || !plugin_id || (label !== null && typeof label !== 'string') ||
          typeof name !== 'string' || !name || typeof version !== 'string' || !version ||
          typeof target_tag !== 'string' || !target_tag || typeof size !== 'number' ||
          !Number.isSafeInteger(size) || size <= 0 || typeof preview !== 'string' || !/^[a-f0-9]{64}$/.test(preview)) {
        throw new Error('官方插件列表格式错误')
      }
      assets.push({ plugin_id, label, name, version, target_tag, size, preview })
    }
    if (new Set(assets.map(asset => asset.name)).size !== assets.length) throw new Error('官方插件列表包含重复附件')
    githubRelease.value = { ref: releaseRef, candidates: assets }
  })
}

// 提交所选 Release 附件的身份和预览指纹，由宿主复核。
async function installGithub() {
  const release = githubRelease.value
  const asset = selectedGithubAsset.value
  if (locked.value || !release || !asset) return
  await run(async () => {
    try {
      const result = await extensionRequest('/github/install', { ref: release.ref, plugin_id: asset.plugin_id, asset_name: asset.name, preview: asset.preview })
      if (result['plugin'] !== asset.plugin_id || result['version'] !== asset.version) throw new Error('安装结果与所选插件不一致')
      message.value = `已安装 ${asset.label || asset.plugin_id} ${asset.version}`
      githubPlugin.value = ''
    } catch (value) {
      if (value instanceof BridgeError && ['release_preview_changed', 'asset_not_in_release', 'payload_build_required', 'release_ref_mismatch'].includes(value.code)) {
        resetGithubDiscovery()
        throw new Error('所选附件已变更或无法安装。请重新查找官方插件，或选择本地 ZIP。')
      }
      throw value
    }
  }, true)
}

// 将安装包平台标签转为系统和架构名称，完整标签保留在技术详情。
function platformLabel(tag: string) {
  const platform = tag.split('-').at(-1) || ''
  if (platform === 'any') return '跨平台'
  if (platform === 'win_amd64') return 'Windows 64 位'
  if (platform === 'win_arm64') return 'Windows ARM64'
  if (platform === 'win32') return 'Windows 32 位'
  if (platform.startsWith('macosx_')) {
    if (platform.endsWith('_arm64') || platform.endsWith('_aarch64')) return 'macOS（Apple 芯片）'
    if (platform.endsWith('_x86_64')) return 'macOS（Intel）'
    return 'macOS'
  }
  if (platform.includes('linux')) {
    if (platform.endsWith('_aarch64')) return 'Linux ARM64'
    if (platform.endsWith('_x86_64')) return 'Linux x86-64'
    return 'Linux'
  }
  return '当前平台'
}

// 小包按字节或 KB 显示，避免四舍五入成零。
function downloadSize(bytes: number) {
  if (bytes < 1000) return `${bytes} B`
  const mb = bytes >= 1_000_000
  return `${Number((bytes / (mb ? 1_000_000 : 1000)).toFixed(1))} ${mb ? 'MB' : 'KB'}`
}

const inspecting = ref(false)
const installTitle = computed(() => `确认${installed.value ? '升级' : '安装'} ${installPreview.value?.plugin.name ?? ''}？`)
const installSelection = computed(() => source.value
  ? { repository: currentSource.value, plugin: candidate.value, blocked: unavailable.value || catalogLoading.value || !!catalogError.value }
  : { repository: updateRepository.value, plugin: updateCheck.value?.plugin, blocked: !!repositoryError.value })

// 只使用安装记录指向的仓库。强刷请求失败时，旧索引不参与判断。
async function checkForUpdate() {
  const plugin = installed.value
  if (!plugin || source.value || locked.value || repositoryLoading.value || updateCheck.value?.state === 'checking') return
  const repository = updateRepository.value
  if (repositoryError.value || !repository) {
    updateCheck.value = {
      state: 'failed',
      text: repositoryError.value ? '无法读取仓库列表。请重试读取仓库，再检查更新。'
        : plugin.source?.kind === 'plugin-repository'
          ? '安装来源未在仓库列表中。请在「管理仓库」重新添加原仓库，或手动选择插件来源。'
          : '此插件没有关联仓库。可在「插件来源」手动选择仓库，查看是否有可用版本。',
    }
    return
  }

  const generation = detailGeneration
  updateCheck.value = { state: 'checking', text: '正在检查更新…' }
  try {
    const result = await repositoryApi.discoverRepository(repository, true)
    if (generation !== detailGeneration) return
    if (result.cache) {
      const text = result.cache.reason === 'github_rate_limited' ? rateLimitText(result.cache.retry_at) : '暂时无法读取仓库，请重试。'
      updateCheck.value = { state: 'failed', text }
      return
    }
    const release = result.plugins.find(row => row.id === plugin.id)
    if (!release) {
      updateCheck.value = { state: 'failed', text: '安装来源未列出此插件。可稍后重试，或手动选择插件来源。' }
    } else if (plugin.version && !repositoryApi.isVersionNewer(release.version, plugin.version)) {
      updateCheck.value = { state: 'done', text: '已是最新版本' }
    } else {
      const issue = pluginCompatibilityIssue(release)
      updateCheck.value = issue
        ? { state: 'done', text: `仓库版本 ${release.version} 当前不可升级。${issue}` }
        : { state: 'done', text: `可升级至 ${release.version}`, plugin: release }
    }
  } catch (e) {
    if (generation !== detailGeneration) return
    const text = e instanceof BridgeError && e.code === 'repository_not_found'
      ? '安装来源已被移除。请在「管理仓库」重新添加原仓库，再检查更新。' : describe(e)
    updateCheck.value = { state: 'failed', text }
  }
}

// 仅为当前选择打开已在线核对的安装确认框。
async function inspect() {
  const { repository, plugin, blocked } = installSelection.value
  if (!repository || !plugin || blocked || locked.value || installPreview.value) return
  const generation = detailGeneration
  inspecting.value = true
  try {
    await run(async () => {
      try {
        const preview = await repositoryApi.inspectRepositoryPlugin(repository, plugin)
        if (generation === detailGeneration && !loading.value && !error.value) installPreview.value = preview
      } catch (e) {
        if (generation === detailGeneration) throw e
      }
    })
  } finally { inspecting.value = false }
}

async function installFromRepository() {
  const preview = installPreview.value
  if (!preview || locked.value || installSelection.value.blocked) return
  installPreview.value = null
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

// 只为当前已安装插件打开确认弹窗。
function requestChange(action: 'disable' | 'uninstall') {
  const plugin = installed.value
  if (!plugin || locked.value) return
  confirmation.value = { plugin, action }
}

// 只读刷新可能原位更新插件配置，提交时复核身份及最新启用意图。
function confirmChange() {
  const request = confirmation.value
  if (!request || locked.value) return
  confirmation.value = null
  if (installed.value === request.plugin) void changeInstalled(request.action)
}

// 变更开始即撤销旧会话，并在结束后刷新目录。
async function changeInstalled(action: 'enable' | 'disable' | 'uninstall') {
  const plugin = installed.value
  if (!plugin || locked.value) return
  const enabled = action === 'enable'
  if (action !== 'uninstall' && (plugin.schema_version !== 3 || enabled !== (plugin.configured_enabled === false))) return
  await run(async () => {
    const path = extensionPath(plugin.id)
    if (action === 'uninstall') {
      await extensionRequest(path + '/uninstall', {})
      message.value = '已卸载插件'
    } else {
      await extensionRequest(path + '/enabled', { enabled })
      message.value = '启停意图已保存，重启后生效'
    }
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

onMounted(() => loadRepositories())
onUnmounted(() => { catalogGeneration++; repositoryGeneration++; detailGeneration++ })
defineExpose({ refresh })
</script>

<template>
  <section class="extension-manager" aria-label="插件管理">
    <div class="plugin-tools">
      <div class="source-picker">
        <NSelect ref="sourcePicker" size="small" :value="source" :options="sourceOptions"
          v-bind="sourceProps" placeholder="搜索插件来源" :loading="repositoryLoading" :disabled="busy"
          @update:value="chooseSource" />
      </div>
      <div class="tool-actions">
        <NButton size="small" quaternary aria-label="管理仓库" title="管理仓库" :aria-expanded="showRepositories" :disabled="busy" @click="manageRepositories">
          <Boxes :size="15" aria-hidden="true" /><span>管理仓库</span>
        </NButton>
        <NButton size="small" secondary aria-label="安装本地 ZIP" title="安装本地 ZIP" :disabled="busy" @click="zipPicker?.click()">
          <FileArchive :size="15" aria-hidden="true" /><span>安装本地 ZIP</span>
        </NButton>
      </div>
      <input ref="zipPicker" type="file" hidden accept=".zip" :disabled="busy" @change="installLocal" />
    </div>
    <p v-if="catalogCacheText" class="operation-status metadata" role="status">{{ catalogCacheText }}</p>
    <p v-if="repositoryError" class="operation-status failure" role="alert">{{ repositoryError }} <NButton text :disabled="busy" @click="loadRepositories()">重试读取仓库</NButton></p>
    <div v-if="failure || message || busy || (readError && showRepositories)" class="operation-status">
      <p v-if="readError && showRepositories" class="failure" role="alert">{{ readError }} <NButton text :disabled="busy" @click="refresh">重试</NButton></p>
      <p v-if="failure" class="failure" role="alert">{{ failure }}</p>
      <p v-if="message" role="status">{{ message }}</p>
      <p v-if="busy" role="status">正在处理，请稍候</p>
    </div>
    <div v-if="!rows.length && !showRepositories" class="plugin-empty">
      <p v-if="reading" role="status">正在读取插件…</p>
      <p v-else-if="readError" role="alert">{{ readError }} <NButton size="small" @click="refresh">重试</NButton></p>
      <NEmpty v-else size="large">
        <template #icon><Puzzle class="empty-puzzle" :size="42" :stroke-width="1.5" aria-hidden="true" /></template>
        <h2>{{ source ? '此仓库暂无插件' : '尚未安装插件' }}</h2>
        <p>{{ source ? '可以切换插件来源，或从本地安装。' : '安装插件后，可以导入更多表情或同步图库。' }}</p>
        <template #extra>
          <div class="empty-actions">
            <NButton v-if="!source && official" type="primary" :disabled="busy" @click="browseSource(official.id)">
              <template #icon><Store :size="16" aria-hidden="true" /></template>浏览官方插件
            </NButton>
            <NButton v-if="source" :disabled="busy" @click="browseSource('')">返回已安装</NButton>
          </div>
        </template>
      </NEmpty>
    </div>
    <div v-else class="workbench" :class="{ 'show-detail': showDetail || showRepositories, 'without-list': !rows.length }">
      <aside v-if="rows.length" ref="list" class="plugin-list" aria-label="插件列表">
        <p v-if="reading" role="status">正在读取插件</p>
        <p v-if="readError && !showRepositories" role="alert">{{ readError }} <NButton text @click="refresh">重试</NButton></p>
        <ul class="plugin-rows">
          <li v-for="row in rows" :key="row.id">
            <NButton quaternary block class="plugin-row" :aria-pressed="row.id === selected && !showRepositories" :disabled="busy" @click="selectPlugin(row.id)">
              <strong>{{ row.label }}</strong>
              <span class="row-meta">{{ row.id }}<template v-if="row.version"> · {{ row.version }}</template></span>
            </NButton>
          </li>
        </ul>
      </aside>

      <div class="plugin-detail">
        <NButton class="back-to-list" size="small" quaternary :disabled="busy" @click="backToList"><template #icon><ArrowLeft :size="15" /></template>返回插件列表</NButton>

        <template v-if="showRepositories">
          <h2 ref="detailHeading" tabindex="-1">仓库管理</h2>
          <section class="official-release" aria-label="官方稳定 Release">
            <NButton size="small" :disabled="busy" @click="discoverGithub">查找官方插件</NButton>
            <template v-if="githubRelease">
              <p v-if="!githubPlugins.length" role="status">{{ githubRelease.ref }} 没有适用于当前平台的插件。你仍可选择本地 ZIP。</p>
              <template v-else>
                <p role="status">已读取 {{ githubRelease.ref }} 的官方稳定 Release</p>
                <label class="github-field">
                  官方插件名称
                  <NSelect size="small" :value="githubPlugin || null" :disabled="busy" placeholder="选择插件"
                    v-bind="pluginProps" :options="githubPlugins.map(plugin => ({ label: plugin.label, value: plugin.id }))"
                    @update:value="githubPlugin = $event" />
                </label>
                <label v-if="githubAssets.length > 1" class="github-field">
                  插件版本与平台
                  <NSelect size="small" :value="githubAsset || null" :disabled="busy" placeholder="选择版本与平台"
                    v-bind="assetProps" :options="githubAssets.map(asset => ({ value: asset.name, label: `${asset.version} · ${asset.target_tag}` }))"
                    @update:value="githubAsset = $event" />
                </label>
                <p v-if="selectedGithubAsset">{{ selectedGithubAsset.version }} · {{ selectedGithubAsset.target_tag }} · {{ selectedGithubAsset.size.toLocaleString() }} 字节</p>
                <NButton v-if="githubPlugin" size="small" type="primary" :disabled="locked || !selectedGithubAsset" @click="installGithub">安装所选插件</NButton>
              </template>
            </template>
          </section>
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
            <NInput v-model:value="repositoryUrl" size="small" :maxlength="240" placeholder="https://github.com/owner/repository" :disabled="busy"
              :input-props="{ id: urlId, name: 'repository-url', type: 'url', required: true }" />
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

        <template v-else-if="current">
          <div class="detail-title">
            <h2 ref="detailHeading" tabindex="-1">{{ current.label }}</h2>
            <NTag v-if="installed" size="small" :bordered="false" :type="installed.can_use ? 'success' : 'warning'">{{ status }}</NTag>
          </div>
          <p class="metadata">{{ current.id }}</p>
          <template v-if="installed?.schema_version === 3">
            <div class="plugin-switch">
              <span>启用插件 <small class="metadata">重启后生效</small></span>
              <NSwitch size="small" aria-label="启用插件" :value="installed.configured_enabled !== false" :disabled="locked"
                @update:value="enabled => enabled ? changeInstalled('enable') : requestChange('disable')" />
            </div>
          </template>
          <p v-if="candidate">{{ candidate.description }}</p>
          <div v-if="installed" :class="{ 'plugin-contributions': contributions.length }">
            <h3 v-if="contributions.length">插件入口</h3>
            <ExtensionSlot :key="selected" :plugin-id="selected" />
          </div>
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
          <p v-if="noUpgrade" class="metadata">仓库版本未高于已安装版本。</p>
          <p v-if="installed?.runtime_health === 'failed'" class="failure">插件最近一次运行失败，可重开插件入口重试。</p>

          <template v-if="installed && !source">
            <div class="actions">
              <NButton size="small" :aria-disabled="updateCheck?.state === 'checking' || undefined" :disabled="locked || repositoryLoading || !!installPreview" @click="checkForUpdate">检查更新</NButton>
              <NButton v-if="updateCheck?.plugin" size="small" type="primary" aria-haspopup="dialog"
                :disabled="locked || installSelection.blocked || !!installPreview" @click="inspect">升级</NButton>
            </div>
            <p v-if="updateCheck?.state === 'failed'" class="failure" role="alert">{{ updateCheck.text }}</p>
            <div role="status">{{ updateCheck?.state === 'failed' ? '' : updateCheck?.text }}</div>
          </template>
          <div class="actions">
            <NButton v-if="candidate && !unavailable" size="small" type="primary" aria-haspopup="dialog" :loading="inspecting" :disabled="locked || catalogLoading || !!catalogError || !!installPreview" @click="inspect">{{ inspecting ? '正在检查…' : installed ? '升级' : '安装' }}</NButton>
            <template v-if="installed">
              <NButton v-if="installed.schema_version === 3" size="small" :aria-expanded="advanced" :disabled="locked" @click="advanced = !advanced"><template #icon><Settings :size="14" /></template>高级设置</NButton>
              <NButton size="small" type="error" secondary :disabled="locked" aria-haspopup="dialog" @click="requestChange('uninstall')">卸载</NButton>
            </template>
          </div>

          <div v-if="advanced && installed" class="confirmation">
            <p v-if="isObject(installed.runtime_health)" class="metadata">运行状态：{{ JSON.stringify(installed.runtime_health) }}</p>
            <NButton v-if="!editorOpen" size="small" :disabled="locked" @click="editSettings">查看 / 编辑配置</NButton>
          </div>
          <div v-if="advanced && editorOpen" class="settings-editor">
            <p v-if="migrationRequired.length" class="failure">路径仍需在扩展界面中重新选择并授权：{{ migrationRequired.join('、') }}</p>
            <details><summary>查看 Schema 和当前状态</summary><pre>{{ schemaText }}</pre></details>
            <p>密钥操作使用 keep 保留、clear 清除、set 设置。</p>
            <NInput v-model:value="settingsText" type="textarea" aria-label="扩展配置 JSON" :autosize="{ minRows: 6, maxRows: 14 }" :input-props="{ 'aria-label': '扩展配置 JSON', spellcheck: 'false' }" />
            <div class="actions">
              <NButton type="primary" :disabled="locked" @click="saveSettings">保存配置</NButton>
              <NButton @click="resetDetail">取消</NButton>
            </div>
          </div>

        </template>
      </div>
    </div>
    <NModal :show="!!installPreview" preset="card" size="small" :mask-closable="false"
      :title="installTitle" :aria-label="installTitle"
      style="width: min(420px, calc(100vw - 32px)); overflow-wrap: anywhere"
      @update:show="(show: boolean) => { if (!show) installPreview = null }">
      <div v-if="installPreview" class="install-summary">
        <dl>
          <dt>插件版本</dt><dd><template v-if="installed">{{ installed.version || '未知' }} → </template>{{ installPreview.plugin.version }}</dd>
          <dt>来源</dt><dd>{{ installPreview.repository.builtin ? 'OhMyMeme 官方仓库' : installPreview.repository.url.replace(/^https:\/\/github\.com\//, '').replace(/\.git$/, '') }}</dd>
          <dt>适用平台</dt><dd>{{ platformLabel(installPreview.asset.tag) }}</dd>
          <dt>下载大小</dt><dd>{{ downloadSize(installPreview.size) }}</dd>
          <dt>兼容状态</dt><dd class="compatible">兼容</dd>
        </dl>
        <p v-if="installPreview.confirmSource" class="failure">
          {{ installationSource === '未记录' ? '已安装版本的来源未知。' : `当前安装来自 ${installationSource}。` }}确认后将改用上方仓库。
        </p>
        <details>
          <summary>查看技术详情</summary>
          <dl>
            <dt>仓库地址</dt><dd>{{ installPreview.repository.url }}</dd>
            <dt>平台标签</dt><dd>{{ installPreview.asset.tag }}</dd>
            <dt>发行标签</dt><dd>{{ installPreview.asset.ref }}</dd>
            <dt>安装包</dt><dd>{{ installPreview.asset.name }}</dd>
            <dt>预期 SHA-256</dt><dd><code>{{ installPreview.sha256 }}</code></dd>
          </dl>
        </details>
      </div>
      <template #footer>
        <div class="confirmation-actions">
          <NButton size="small" @click="installPreview = null">取消</NButton>
          <NButton size="small" type="primary" :disabled="locked || installSelection.blocked" @click="installFromRepository">{{ installed ? '确认升级' : '确认安装' }}</NButton>
        </div>
      </template>
    </NModal>
    <NModal :show="!!confirmation" preset="card" size="small" :mask-closable="false"
      :title="confirmation?.action === 'uninstall' ? '卸载插件' : '禁用插件'"
      style="width: min(400px, calc(100vw - 32px)); overflow-wrap: anywhere"
      @update:show="(show: boolean) => { if (!show) confirmation = null }">
      <template v-if="confirmation">
        <p>确定{{ confirmation.action === 'uninstall' ? '卸载' : '禁用' }} <strong>{{ confirmation.plugin.label || confirmation.plugin.id }}</strong>？</p>
        <p v-if="confirmation.action === 'disable'">重启后生效。</p>
      </template>
      <template #footer>
        <div class="confirmation-actions">
          <NButton size="small" @click="confirmation = null">取消</NButton>
          <NButton size="small" type="error" :disabled="locked" @click="confirmChange">
            {{ confirmation?.action === 'uninstall' ? '确认卸载' : '确认禁用' }}
          </NButton>
        </div>
      </template>
    </NModal>
  </section>
</template>

<style scoped>
.plugin-switch { display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 32px; overflow-wrap: anywhere; }
.extension-manager { height: 100%; display: flex; flex-direction: column; container-type: inline-size; font-size: 13px; font-weight: 400; overflow: auto; }
.plugin-tools { box-sizing: border-box; flex: none; min-height: var(--panel-bar-height, 44px); display: flex; align-items: center; gap: 8px; padding: 6px 12px; border-bottom: 1px solid var(--gray-6); }
.source-picker { flex: 1; min-width: 0; max-width: 204px; }
.tool-actions, .empty-actions, .detail-title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.tool-actions { margin-left: auto; gap: 4px; }
.tool-actions span { margin-left: 6px; }
.tool-actions [aria-expanded='true'] { background: var(--blue-a3); color: var(--blue-11); }
.plugin-empty { display: grid; place-items: center; text-align: center; flex: 1; padding: 16px; color: var(--gray-11); }
.empty-puzzle { color: var(--blue-11); fill: var(--blue-a3); }
.plugin-empty h2 { font-size: 16px; line-height: 1.4; color: var(--gray-12); margin: 0; }
.plugin-empty p { font-size: 13px; line-height: 1.5; margin: 4px 0 0; color: var(--gray-11); }
.empty-actions { justify-content: center; margin-top: 4px; }
.workbench { flex: 1; min-height: 120px; display: grid; grid-template-columns: 210px minmax(0, 1fr); }
.workbench.without-list { grid-template-columns: minmax(0, 1fr); }
.operation-status { margin: 0; padding: 6px 12px; overflow-wrap: anywhere; border-bottom: 1px solid var(--gray-6); }
.operation-status p { margin: 0; }
.plugin-list, .plugin-detail { min-width: 0; overflow: auto; overscroll-behavior: contain; padding: 12px 16px 20px; overflow-wrap: anywhere; }
.plugin-list { padding: 6px; background: var(--gray-1); border-inline-end: 1px solid var(--gray-6); }
.official-release { margin-block: 10px; }
.github-field, .source-form { display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; margin-block: 8px; }
.plugin-rows, .repository-list { list-style: none; margin: 0; padding: 0; }
.plugin-list .plugin-row { height: auto; padding: 6px 10px; text-align: start; border-radius: var(--radius-sm); }
.plugin-row :deep(.n-button__content) { display: grid; width: 100%; grid-template-columns: minmax(0, 1fr); gap: 1px; line-height: 1.4; }
.plugin-row strong, .row-meta { text-overflow: ellipsis; white-space: nowrap; overflow: hidden; }
.plugin-row strong { font-size: 13px; font-weight: 500; }
.plugin-list .plugin-row[aria-pressed='true'] { background: var(--blue-a3); color: var(--blue-11); }
.metadata, .row-meta, dt { font-size: 12px; color: var(--gray-11); }
.plugin-detail h2 { font-size: 16px; line-height: 1.4; margin: 0; }
.plugin-detail p { margin: 4px 0 8px; }
.plugin-detail dl { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 4px 12px; margin: 12px 0; }
.plugin-detail dd { margin: 0; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-block: 12px; }
.confirmation-actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; }
.install-summary { max-height: min(360px, 55vh); overflow: auto; overscroll-behavior: contain; font-size: 13px; }
.install-summary dl { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 6px 16px; margin: 0; align-items: baseline; }
.install-summary dd { margin: 0; user-select: text; }
.install-summary .compatible { color: var(--green-11); }
.install-summary details { margin-top: 12px; border-top: 1px solid var(--gray-6); }
.install-summary summary { padding: 10px 2px 2px; cursor: pointer; color: var(--blue-11); }
.install-summary details dl { margin-top: 8px; font-size: 12px; }
.source-form .actions { margin: 4px 0; }
.repository-list li, .confirmation { border-top: 1px solid var(--gray-6); padding-block: 10px; }
.plugin-contributions { border-bottom: 1px solid var(--gray-6); padding-block: 4px 12px; }
.plugin-detail h3 { font-size: .875rem; margin: 0 0 8px; }
.failure { color: var(--red-11); }
pre { white-space: pre-wrap; max-height: 220px; overflow: auto; }
.back-to-list { display: none; }
@container (max-width: 540px) {
  .tool-actions span { display: none; }
  .tool-actions .n-button { width: 28px; padding: 0; }
  .workbench { grid-template-columns: minmax(0, 1fr); }
  .plugin-list { border: 0; }
  .workbench:not(.show-detail) .plugin-detail, .workbench.show-detail .plugin-list { display: none; }
  .back-to-list { display: inline-flex; margin-bottom: 12px; }
}
@container (max-width: 260px) {
  .plugin-tools { flex-wrap: wrap; padding: 6px; }
  .source-picker { flex-basis: 100%; max-width: none; }
  .tool-actions { margin: 0; }
}
</style>
