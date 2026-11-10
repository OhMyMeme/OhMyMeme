<script setup lang="ts">
import { ref, watch } from 'vue'
import { NButton, NInput, NSelect } from 'naive-ui'
import ExtensionSlot from './ExtensionSlot.vue'
import { installFailureText } from './installFailure'
import { decodeExtensionResponse, extensionPath, extensionRequest, extensionStatus, isObject, notifyExtensionsChanged, useExtensionState } from '../../../shared/extension-state'
import { BridgeError } from '../../../shared/bridge/errors'
import type { ExtensionPlugin } from '../../../shared/extension-state'

const state = useExtensionState()
const { plugins, loading, error } = state
const busy = ref(false)
const message = ref('')
const selected = ref('')
const schemaText = ref('')
const settingsText = ref('')
const migrationRequired = ref<string[]>([])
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
watch(state.revision, () => { editorGeneration++; selected.value = ''; settingsText.value = ''; schemaText.value = ''; migrationRequired.value = [] }, { flush: 'sync' })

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
  const text = value instanceof BridgeError ? value.code : value instanceof Error ? value.message : String(value)
  githubMessage.value = text.includes('github_source_not_authorized')
    ? 'GitHub 导入仅接受应用官方仓库；第三方扩展请使用本地 ZIP。'
    : text.includes('payload_build_required')
    ? '此来源尚无当前平台的完整 SDK3 Release ZIP，需要先构建并发布 payload。当前已安装插件保持不变。'
    : installFailureText(text)
}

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
    const response = await fetch('/api/extensions/install', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/octet-stream' }, body: await file.arrayBuffer() })
    const data = await decodeExtensionResponse(response)
    if (typeof data['plugin'] !== 'string' || typeof data['version'] !== 'string') throw new Error('安装结果格式错误')
    message.value = '已安装：' + data['plugin'] + ' ' + data['version']
  } catch (e) { failure(e instanceof BridgeError ? new Error(installFailureText(e.code)) : e) } finally { busy.value = false; input.value = ''; notifyExtensionsChanged() }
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
  migrationRequired.value = []
  busy.value = true
  try {
    const data = await extensionRequest(extensionPath(plugin.id) + '/settings')
    if (!isObject(data['schema']) || !isObject(data['values']) || !Array.isArray(data['migration_required']) || !data['migration_required'].every((field: unknown) => typeof field === 'string')) throw new Error('配置格式错误')
    const values = settingsDraft(data['schema'], data['values'])
    if (generation !== editorGeneration) return
    schemaText.value = JSON.stringify({ schema: data['schema'], current: data['values'] }, null, 2)
    settingsText.value = JSON.stringify(values, null, 2)
    migrationRequired.value = data['migration_required']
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
  <section aria-label="SDK 3 扩展管理" class="extension-manager">
    <h3>通用扩展（SDK 3）</h3>
    <section class="github-import" aria-label="GitHub Release 导入">
      <h4>从已配置的 GitHub 来源导入</h4>
      <p>仅支持完整 SDK3 平台 ZIP，不下载源码替代包或在本机安装依赖。第三方插件请使用下方本地 ZIP；入口资格由宿主发行配置控制。</p>
      <label>仓库（owner/repo）<NInput v-model:value="githubRepo" aria-label="GitHub 仓库" :disabled="busy" placeholder="owner/repo" /></label>
      <label>插件 ID<NInput v-model:value="githubId" aria-label="GitHub 插件 ID" :disabled="busy" placeholder="输入目标插件 ID" /></label>
      <label>Release ref<NInput v-model:value="githubRef" aria-label="GitHub Release ref" :disabled="busy" placeholder="留空使用宿主当前版本 tag；HEAD 无制品时需先构建" /></label>
      <NButton size="small" :disabled="busy" @click="inspectGithub">读取 Release 制品</NButton>
      <NSelect v-model:value="githubAsset" aria-label="GitHub Release ZIP" :disabled="busy || !githubAssets.length" :options="githubAssets.map(asset => ({ value: asset.name, label: asset.name + ' · ' + asset.size + ' 字节' }))" placeholder="先读取并选择实际平台 ZIP" />
      <NButton size="small" :disabled="busy || !githubQuery || !githubAsset" @click="installGithub">安装所选 Release ZIP</NButton>
      <p v-if="githubMessage" role="status">{{ githubMessage }}</p>
    </section>
    <label>安装 ZIP <input type="file" accept=".zip" :disabled="busy" @change="install" /></label>
    <NButton size="small" :disabled="busy || loading" @click="state.refresh">刷新</NButton>
    <p v-if="loading" role="status">加载中，扩展操作暂不可用</p>
    <p v-if="error" role="alert">{{ error }} <NButton size="small" @click="state.refresh">重试</NButton></p>
    <p v-if="message" role="status">{{ message }}</p>
    <article v-for="plugin in plugins" :key="plugin.id">
      <strong>{{ plugin.label || plugin.id }}</strong> · {{ plugin.id }} · {{ plugin.version }}
      <p role="status">{{ extensionStatus(plugin) }}</p>
      <pre v-if="plugin.runtime_health">{{ JSON.stringify(plugin.runtime_health) }}</pre>
      <NButton size="small" :disabled="busy || loading || !!error || plugin.schema_version !== 3" @click="edit(plugin)">查看 / 编辑配置</NButton>
      <NButton size="small" :disabled="busy || loading || !!error || plugin.schema_version !== 3" @click="toggleEnabled(plugin)">{{ plugin.configured_enabled === false ? '启用' : '禁用' }}（重启生效）</NButton>
      <NButton size="small" :disabled="busy || loading || !!error" @click="uninstall(plugin)">卸载</NButton>
    </article>
    <div v-if="selected">
      <h4>{{ selected }} 配置 schema 与当前状态</h4>
      <p v-if="migrationRequired.length" role="status">以下路径需要在扩展界面中重新选择并授权：{{ migrationRequired.join('、') }}</p>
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
article { margin: 12px 0; padding: 12px; border: 1px solid var(--gray-6); border-radius: 8px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 240px; overflow: auto; }
</style>
