<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { NButton, NCheckbox, NInput, NSelect, NSwitch } from 'naive-ui'
import ExtensionSlot from './ExtensionSlot.vue'
import { installFailureText } from './installFailure'
import { api } from '../../shared/bridge'
import { markDirty, save as saveSettings, settings } from '../../shared/store'
import { extensionPath, extensionRequest, extensionStatus, isObject, notifyExtensionsChanged, useExtensionState } from '../../../shared/extension-state'
import type { ExtensionPlugin } from '../../../shared/extension-state'

const state = useExtensionState()
const { plugins, loading, error } = state
const busy = ref(false)
const message = ref('')
const selected = ref('')
const schemaText = ref('')
const settingsText = ref('')
interface DependencyIndex { id: string; name: string; url: string }
interface DependencyProbe { latency?: number; error?: string }
const allowBuild = ref(false)
const indexText = ref('')
const indexMessage = ref('')
const indexSaving = ref(false)
const dependencyIndexes = ref<DependencyIndex[]>([])
const dependencyProbes = ref<Record<string, DependencyProbe>>({})
const dependencyLoading = ref(false)
const dependencyMessage = ref('')
interface GithubQuery { repo: string; ref: string; plugin_id: string }
interface GithubAsset { name: string; size: number; version?: string; target_tag?: string }
const githubRepo = ref('')
const githubRef = ref('')
const githubId = ref('')
const githubAssets = ref<GithubAsset[]>([])
const githubAsset = ref<string | null>(null)
const githubQuery = ref<GithubQuery | null>(null)
const githubMessage = ref('')
let githubGeneration = 0
let editorGeneration = 0

// 刷新时丢弃旧配置编辑会话，避免向已替换或卸载的插件写入。
watch(state.revision, () => { editorGeneration++; selected.value = ''; settingsText.value = ''; schemaText.value = '' }, { flush: 'sync' })

// 展示错误，不把失败操作伪装为已生效。
function failure(e: unknown) { message.value = e instanceof Error ? e.message : String(e) }

// 更改来源即撤销预览，旧 HTTP 回复不能重新开放安装按钮。
watch([githubRepo, githubRef, githubId], () => {
  githubGeneration++
  githubAssets.value = []
  githubAsset.value = null
  githubQuery.value = null
  githubMessage.value = ''
}, { flush: 'sync' })

// 无制品不是安装成功；不改变当前已安装的扩展。
function githubFailure(value: unknown) {
  const text = value instanceof Error ? value.message : String(value)
  githubMessage.value = text.includes('github_source_not_authorized')
    ? 'GitHub 导入仅接受应用官方仓库；第三方扩展请使用本地 ZIP。'
    : text.includes('payload_build_required')
    ? '此来源尚无当前平台的完整 SDK2 Release ZIP，需要先构建并发布 payload。当前已安装插件保持不变。'
    : installFailureText(text)
}

// 依赖声明与物化状态分开显示，不把声明误报为可用。
function dependencyState(plugin: ExtensionPlugin): string {
  const dependencies = plugin.dependencies
  if (!dependencies?.declared) return ''
  return dependencies.materialized ? '依赖已就绪' : '依赖尚未安装，请重新安装该插件的完整 ZIP。'
}

// 只接受规范化后的只读镜像行；默认镜像与自定义条目由宿主统一投影。
function readIndexRows(value: unknown): DependencyIndex[] {
  if (!Array.isArray(value)) throw new Error('依赖镜像列表格式错误')
  return value.map(row => {
    if (!isObject(row) || typeof row['url'] !== 'string' || !row['url']) throw new Error('依赖镜像列表格式错误')
    return {
      id: typeof row['id'] === 'string' ? row['id'] : row['url'],
      name: typeof row['name'] === 'string' ? row['name'] : row['url'],
      url: row['url'],
    }
  })
}

// 列表只读规范化配置，不触发网络探测。
async function loadDependencyIndexes() {
  dependencyLoading.value = true
  dependencyMessage.value = ''
  try {
    const data = await extensionRequest('/dependency-indexes')
    dependencyIndexes.value = readIndexRows(data['indexes'])
  } catch (e) {
    dependencyIndexes.value = []
    dependencyMessage.value = e instanceof Error ? e.message : String(e)
  } finally { dependencyLoading.value = false }
}

// 测速只在显式点击时联网；结果按 url 对齐只读行。
async function probeDependencyIndexes() {
  if (dependencyLoading.value) return
  dependencyLoading.value = true
  dependencyMessage.value = ''
  try {
    const data = await extensionRequest('/dependency-indexes/probe', {})
    if (!Array.isArray(data['indexes'])) throw new Error('依赖镜像探测结果格式错误')
    const probes: Record<string, DependencyProbe> = {}
    for (const row of data['indexes']) {
      if (!isObject(row) || typeof row['url'] !== 'string') throw new Error('依赖镜像探测结果格式错误')
      probes[row['url']] = typeof row['latency'] === 'number'
        ? { latency: row['latency'] }
        : { error: typeof row['error'] === 'string' ? row['error'] : 'network_failed' }
    }
    dependencyProbes.value = probes
  } catch (e) {
    dependencyProbes.value = {}
    dependencyMessage.value = e instanceof Error ? e.message : String(e)
  } finally { dependencyLoading.value = false }
}

// 探测结果显示毫秒延迟，失败显示后端原因码。
function probeText(probe: DependencyProbe | undefined): string {
  if (!probe) return ''
  return typeof probe.latency === 'number' ? Math.round(probe.latency * 1000) + ' ms' : '错误：' + String(probe.error || 'network_failed')
}

// 自动测速是通用设置，勾选即置脏，由公共保存统一写入。
function setProbeAuto(value: boolean) {
  settings.dependency_probe = value
  markDirty()
}

// 保存走设置窗口公共通道；空行忽略，空列表回落默认镜像。
// 后端同义原因为 dependency_indexes_invalid，这里只按最终文案提示。
const indexInvalid = '镜像地址无效，仅支持 https 地址'
async function saveDependencyIndexes() {
  if (indexSaving.value) return
  const lines = indexText.value.split('\n').map(line => line.trim()).filter(Boolean)
  if (!lines.every(line => /^https:\/\//i.test(line))) { indexMessage.value = indexInvalid; return }
  const indexes = lines.length ? lines : null
  indexSaving.value = true
  indexMessage.value = ''
  try {
    settings.dependency_indexes = indexes
    markDirty()
    await saveSettings()
    // 公共保存通道返回 void，回读已生效配置以区分后端拒绝与成功。
    const applied = await api('get_settings')
    const stored = isObject(applied) ? applied['dependency_indexes'] : undefined
    if (isObject(applied) && JSON.stringify(stored ?? null) !== JSON.stringify(indexes)) {
      indexMessage.value = indexInvalid
      return
    }
    indexMessage.value = '镜像设置已保存'
    await loadDependencyIndexes()
  } catch (e) {
    indexMessage.value = e instanceof Error ? e.message : String(e)
  } finally { indexSaving.value = false }
}

// 初始读取只读列表；编辑框从公共设置同步，避免旧草稿覆盖新配置。
onMounted(() => {
  indexText.value = Array.isArray(settings.dependency_indexes) ? settings.dependency_indexes.join('\n') : ''
  void loadDependencyIndexes()
})
watch(() => settings.dependency_indexes, value => {
  indexText.value = Array.isArray(value) ? value.join('\n') : ''
})

// 只接受服务端返回的资产名，前端不允许输入下载 URL。
async function inspectGithub() {
  if (busy.value) return
  const query = { repo: githubRepo.value.trim(), ref: githubRef.value.trim(), plugin_id: githubId.value.trim() }
  githubAssets.value = []
  githubAsset.value = null
  githubQuery.value = null
  if (!query.repo || !query.plugin_id) { githubMessage.value = '请填写 owner/repo 和插件 ID'; return }
  const generation = ++githubGeneration
  busy.value = true
  githubMessage.value = '正在读取 Release 元数据…'
  try {
    const data = await extensionRequest('/github/inspect', query)
    if (generation !== githubGeneration) return
    if (data['repo'] !== query.repo || data['plugin_id'] !== query.plugin_id || !Array.isArray(data['assets'])) throw new Error('GitHub 制品列表身份或格式错误')
    const assets: GithubAsset[] = []
    for (const value of data['assets']) {
      if (!isObject(value) || typeof value['name'] !== 'string' || !value['name'] || typeof value['size'] !== 'number' || !Number.isSafeInteger(value['size']) || value['size'] <= 0) throw new Error('GitHub 制品列表格式错误')
      assets.push({ name: value['name'], size: value['size'], ...(typeof value['version'] === 'string' ? { version: value['version'] } : {}), ...(typeof value['target_tag'] === 'string' ? { target_tag: value['target_tag'] } : {}) })
    }
    if (!assets.length) { githubFailure('payload_build_required'); return }
    if (new Set(assets.map(asset => asset.name)).size !== assets.length) throw new Error('GitHub 制品列表包含重复项')
    githubAssets.value = assets
    githubQuery.value = query
    githubMessage.value = '请选择实际 Release 平台 ZIP。元数据和摘要匹配不代表运行时或正式发布已经验证。'
  } catch (value) { if (generation === githubGeneration) githubFailure(value) }
  finally { busy.value = false }
}

// 安装仅发送已预览的身份和资产名，服务端再次证明 Release 归属。
async function installGithub() {
  const query = githubQuery.value
  const name = githubAsset.value
  if (busy.value || !query || !name || !githubAssets.value.some(asset => asset.name === name)) return
  busy.value = true
  state.revoke()
  try {
    const result = await extensionRequest('/github/install', { ...query, asset_name: name })
    message.value = '已安装：' + String(result['plugin']) + ' ' + String(result['version'])
    githubMessage.value = '已交给宿主安装事务处理；不代表运行时或正式发布已验证。'
    githubAssets.value = []
    githubAsset.value = null
    githubQuery.value = null
  } catch (value) { githubFailure(value) }
  finally { busy.value = false; notifyExtensionsChanged() }
}

// 只读取用户实际选择的 ZIP 字节，不访问其他本地文件。
async function install(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file || busy.value) return
  busy.value = true
  state.revoke()
  try {
    // 构建脚本默认不运行，只有显式勾选时才请求；勾选状态不持久化。
    const url = '/api/extensions/install' + (allowBuild.value ? '?allow_build=1' : '')
    const response = await fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/octet-stream' }, body: await file.arrayBuffer() })
    const data = await response.json()
    if (!response.ok || data.ok !== true) throw new Error(installFailureText(data.error))
    message.value = '已安装：' + data.plugin + ' ' + data.version
  } catch (e) { failure(e) } finally { busy.value = false; input.value = ''; notifyExtensionsChanged() }
}

// 卸载前明确确认，并同步撤销已打开的扩展会话。
async function uninstall(plugin: ExtensionPlugin) {
  if (!window.confirm('确定卸载 ' + (plugin.label || plugin.id) + '？')) return
  busy.value = true
  state.revoke()
  try {
    await extensionRequest(extensionPath(plugin.id) + '/uninstall', {})
    editorGeneration++
    selected.value = ''
    message.value = '已卸载'
  } catch (e) { failure(e) } finally { busy.value = false; notifyExtensionsChanged() }
}

// 保存重启生效的启停意图，不把配置保存误报为运行时热切换。
async function toggleEnabled(plugin: ExtensionPlugin) {
  busy.value = true
  state.revoke()
  try {
    await extensionRequest(extensionPath(plugin.id) + '/enabled', { enabled: plugin.configured_enabled === false })
    message.value = '启停设置已保存，重启后生效'
  } catch (e) { failure(e) } finally { busy.value = false; notifyExtensionsChanged() }
}

// JSON 编辑器显示真实 schema；秘密只显示配置状态并默认 keep。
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

// 草稿按 schema 递归生成，不把嵌套的 configured 标记当作秘密写操作。
async function edit(plugin: ExtensionPlugin) {
  const generation = ++editorGeneration
  selected.value = ''
  busy.value = true
  try {
    const data = await extensionRequest(extensionPath(plugin.id) + '/settings')
    if (!isObject(data['schema']) || !isObject(data['values'])) throw new Error('配置格式错误')
    const values = settingsDraft(data['schema'], data['values'])
    if (generation !== editorGeneration) return
    schemaText.value = JSON.stringify({ schema: data['schema'], current: data['values'] }, null, 2)
    settingsText.value = JSON.stringify(values, null, 2)
    selected.value = plugin.id
  } catch (e) { failure(e) } finally { busy.value = false }
}

// 服务端按 schema 验证 patch，秘密操作明确使用 set/clear/keep。
async function save() {
  busy.value = true
  let changed = false
  try {
    const patch: unknown = JSON.parse(settingsText.value)
    if (!isObject(patch)) throw new Error('配置必须为 JSON 对象')
    const id = selected.value
    changed = true
    state.revoke()
    await extensionRequest(extensionPath(id) + '/settings', patch)
    selected.value = ''
    settingsText.value = ''
    message.value = '配置已保存'
  } catch (e) { failure(e) } finally { busy.value = false; if (changed) notifyExtensionsChanged() }
}
</script>

<template>
  <section aria-label="SDK 2 扩展管理" class="extension-manager">
    <h3>通用扩展（SDK 2）</h3>
    <section class="github-import" aria-label="GitHub Release 导入">
      <h4>从已配置的 GitHub 来源导入</h4>
      <p>仅支持完整 SDK2 平台 ZIP，不下载源码替代包或在本机安装依赖。第三方插件请使用下方本地 ZIP；入口资格由宿主发行配置控制。</p>
      <label>仓库（owner/repo）<NInput v-model:value="githubRepo" aria-label="GitHub 仓库" :disabled="busy" placeholder="owner/repo" /></label>
      <label>插件 ID<NInput v-model:value="githubId" aria-label="GitHub 插件 ID" :disabled="busy" placeholder="输入目标插件 ID" /></label>
      <label>Release ref<NInput v-model:value="githubRef" aria-label="GitHub Release ref" :disabled="busy" placeholder="留空使用宿主当前版本 tag；HEAD 无制品时需先构建" /></label>
      <NButton size="small" :disabled="busy" @click="inspectGithub">读取 Release 制品</NButton>
      <NSelect v-model:value="githubAsset" aria-label="GitHub Release ZIP" :disabled="busy || !githubAssets.length" :options="githubAssets.map(asset => ({ value: asset.name, label: asset.name + ' · ' + asset.size + ' 字节' }))" placeholder="先读取并选择实际平台 ZIP" />
      <NButton size="small" :disabled="busy || !githubQuery || !githubAsset" @click="installGithub">安装所选 Release ZIP</NButton>
      <p v-if="githubMessage" role="status">{{ githubMessage }}</p>
    </section>
    <label>安装 ZIP <input type="file" accept=".zip" :disabled="busy" @change="install" /></label>
    <div class="build-row">
      <NCheckbox :checked="allowBuild" :disabled="busy" @update:checked="(value: boolean) => { allowBuild = value }">
        允许在本机运行插件的构建脚本（需要再次确认；仅在安装缺少预编译依赖的插件时使用）
      </NCheckbox>
    </div>
    <section aria-label="依赖镜像" class="dependency-indexes">
      <h4>依赖镜像</h4>
      <p>插件缺少当前平台的预编译依赖时，宿主会从这些镜像下载 wheel 并按锁校验；列表只读，官方 PyPI 始终最后回退。</p>
      <ul>
        <li v-for="row in dependencyIndexes" :key="row.url">
          <span>{{ row.name }} · {{ row.url }}</span>
          <span v-if="dependencyProbes[row.url]" class="probe">{{ probeText(dependencyProbes[row.url]) }}</span>
        </li>
      </ul>
      <NButton size="small" :disabled="busy || dependencyLoading" @click="probeDependencyIndexes">测速</NButton>
      <p v-if="dependencyMessage" role="status">{{ dependencyMessage }}</p>
      <p class="field-label">自定义镜像（每行一个 https 地址，留空使用默认）</p>
      <NInput
        :value="indexText"
        type="textarea"
        aria-label="自定义依赖镜像"
        :input-props="{ 'aria-label': '自定义依赖镜像' }"
        placeholder="每行一个 https 地址，留空使用默认镜像"
        :autosize="{ minRows: 3, maxRows: 6 }"
        :disabled="busy"
        @update:value="(value: string) => { indexText = value }"
      />
      <NButton size="small" :disabled="busy || indexSaving" @click="saveDependencyIndexes">保存镜像</NButton>
      <p v-if="indexMessage" role="status">{{ indexMessage }}</p>
      <label class="probe-row">
        <NSwitch :value="settings.dependency_probe !== false" :disabled="busy" @update:value="setProbeAuto" />
        <span>安装时自动测速择优</span>
      </label>
    </section>
    <NButton size="small" :disabled="busy || loading" @click="state.refresh">刷新</NButton>
    <p v-if="loading" role="status">加载中，扩展操作暂不可用</p>
    <p v-if="error" role="alert">{{ error }} <NButton size="small" @click="state.refresh">重试</NButton></p>
    <p v-if="message" role="status">{{ message }}</p>
    <article v-for="plugin in plugins" :key="plugin.id">
      <strong>{{ plugin.label || plugin.id }}</strong> · {{ plugin.id }} · {{ plugin.version }}
      <p role="status">{{ extensionStatus(plugin) }}</p>
      <p v-if="dependencyState(plugin)" role="status">{{ dependencyState(plugin) }}</p>
      <pre v-if="plugin.runtime_health">{{ JSON.stringify(plugin.runtime_health) }}</pre>
      <NButton size="small" :disabled="busy || loading || !!error || plugin.schema_version !== 2" @click="edit(plugin)">查看 / 编辑配置</NButton>
      <NButton size="small" :disabled="busy || loading || !!error || plugin.schema_version !== 2" @click="toggleEnabled(plugin)">{{ plugin.configured_enabled === false ? '启用' : '禁用' }}（重启生效）</NButton>
      <NButton size="small" :disabled="busy || loading || !!error" @click="uninstall(plugin)">卸载</NButton>
    </article>
    <div v-if="selected">
      <h4>{{ selected }} 配置 schema 与当前状态</h4>
      <pre>{{ schemaText }}</pre>
      <p>提交 JSON 对象。秘密字段：{"operation":"keep"} 保持；{"operation":"clear"} 清除；{"operation":"set","value":"新值"} 设置。</p>
      <NInput v-model:value="settingsText" type="textarea" aria-label="扩展配置 JSON" :input-props="{ 'aria-label': '扩展配置 JSON' }" :autosize="{ minRows: 6, maxRows: 18 }" />
      <NButton :disabled="busy || loading || !!error" @click="save">保存配置</NButton>
    </div>
    <ExtensionSlot slot="settings" />
    <ExtensionSlot slot="menus" />
  </section>
</template>

<style scoped>
.extension-manager { margin-top: 16px; }
.github-import { display: grid; gap: 8px; margin-bottom: 16px; }
.dependency-indexes { display: grid; gap: 8px; margin: 16px 0; }
.dependency-indexes ul { margin: 0; padding-left: 18px; }
.dependency-indexes .probe { margin-left: 8px; color: var(--gray-11); }
.dependency-indexes .field-label { margin: 0; font-size: 11.5px; color: var(--gray-11); }
.probe-row { display: flex; align-items: center; gap: 8px; }
article { margin: 12px 0; padding: 12px; border: 1px solid var(--gray-6); border-radius: 8px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 240px; overflow: auto; }
</style>
