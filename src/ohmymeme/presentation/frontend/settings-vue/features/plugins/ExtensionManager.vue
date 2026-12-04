<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NInput } from 'naive-ui'
import ExtensionSlot from './ExtensionSlot.vue'
import { installFailureText } from './installFailure'
import { decodeExtensionResponse, extensionPath, extensionRequest, extensionStatus, isObject, notifyExtensionsChanged, useExtensionState } from '../../../shared/extension-state'
import { BridgeError } from '../../../shared/bridge/errors'
import type { ExtensionPlugin } from '../../../shared/extension-state'
import type { GithubCandidate } from '../../../main/shared/generated/bridge'

const state = useExtensionState()
const { plugins, loading, error } = state
const busy = ref(false)
const message = ref('')
const selected = ref('')
const schemaText = ref('')
const settingsText = ref('')
const migrationRequired = ref<string[]>([])
const githubRef = ref('')
const githubPlugin = ref('')
const githubCandidates = ref<GithubCandidate[]>([])
const githubAsset = ref('')
const githubMessage = ref('')
const githubPlugins = computed(() => {
  const names = new Map<string, string | null>()
  for (const candidate of githubCandidates.value) {
    if (!names.get(candidate.plugin_id)) names.set(candidate.plugin_id, candidate.label)
  }
  return Array.from(names, ([value, label]) => ({ value, label: label ? `${label} · ${value}` : value }))
    .sort((first, second) => first.label.localeCompare(second.label))
})
const githubAssets = computed(() => githubCandidates.value.filter(asset => asset.plugin_id === githubPlugin.value))
const selectedGithubAsset = computed(() => githubAssets.value.length === 1
  ? githubAssets.value[0]
  : githubAssets.value.find(asset => asset.name === githubAsset.value))
let editorGeneration = 0

// 刷新时丢弃旧配置编辑会话，避免向已替换或卸载的插件写入。
watch(state.revision, () => { editorGeneration++; selected.value = ''; settingsText.value = ''; schemaText.value = ''; migrationRequired.value = [] }, { flush: 'sync' })

// 展示错误，不把失败操作伪装为已生效。
function failure(e: unknown) { message.value = e instanceof Error ? e.message : String(e) }

// 切换插件需要重新选择该插件的多版本制品。
watch(githubPlugin, () => {
  githubAsset.value = ''
}, { flush: 'sync' })

// 错误提示保留重新读取和本地 ZIP 两种恢复路径。
function githubFailure(value: unknown) {
  const text = value instanceof BridgeError ? value.code : value instanceof Error ? value.message : String(value)
  if (['release_preview_changed', 'asset_not_in_release', 'payload_build_required', 'release_ref_mismatch'].includes(text)) {
    githubCandidates.value = []
    githubPlugin.value = ''
    githubMessage.value = '所选附件已变更或无法安装。请重新查找官方插件，或选择本地 ZIP。'
  } else if (text === 'github_request_failed') {
    githubMessage.value = '暂时无法读取官方 Release。请重试或选择本地 ZIP。'
  } else if (value instanceof BridgeError) {
    const explanation = installFailureText(text)
    githubMessage.value = `${explanation === text ? '官方插件操作失败。' : explanation} 请重试或选择本地 ZIP。`
  } else {
    githubMessage.value = `${text}。请重试或选择本地 ZIP。`
  }
}

// 显式读取当前版本的候选项，读取期间清除上一批选择。
async function discoverGithub() {
  if (busy.value) return
  githubCandidates.value = []
  githubPlugin.value = ''
  githubRef.value = ''
  busy.value = true
  githubMessage.value = '正在查找官方插件…'
  try {
    const data = await extensionRequest('/github/discover', {})
    const { ref: releaseRef, candidates } = data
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
    githubCandidates.value = assets
    githubRef.value = releaseRef
    githubMessage.value = assets.length ? `已读取 ${releaseRef} 的官方插件` : `${releaseRef} 没有适用于当前平台的插件。你仍可选择本地 ZIP。`
  } catch (value) { githubFailure(value) }
  finally { busy.value = false }
}

// 安装提交所选 Release 附件的身份和预览指纹。
async function installGithub() {
  const asset = selectedGithubAsset.value
  if (busy.value || !githubRef.value || !asset) return
  busy.value = true
  githubMessage.value = '正在核对并安装所选插件…'
  state.revoke()
  try {
    const result = await extensionRequest('/github/install', { ref: githubRef.value, plugin_id: asset.plugin_id, asset_name: asset.name, preview: asset.preview })
    if (result['plugin'] !== asset.plugin_id || result['version'] !== asset.version) throw new Error('安装结果与所选插件不一致')
    githubMessage.value = `已安装 ${asset.label || asset.plugin_id} ${asset.version}`
    githubPlugin.value = ''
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
    <section class="github-import" aria-labelledby="official-plugins-heading">
      <h4 id="official-plugins-heading">官方插件</h4>
      <NButton size="small" :disabled="busy" @click="discoverGithub">查找官方插件</NButton>
      <label v-if="githubPlugins.length" class="github-field">
        官方插件名称
        <select v-model="githubPlugin" :disabled="busy">
          <option disabled value="">选择插件</option>
          <option v-for="plugin in githubPlugins" :key="plugin.value" :value="plugin.value">{{ plugin.label }}</option>
        </select>
      </label>
      <label v-if="githubAssets.length > 1" class="github-field">
        插件版本与平台
        <select v-model="githubAsset" :disabled="busy">
          <option disabled value="">选择版本与平台</option>
          <option v-for="asset in githubAssets" :key="asset.name" :value="asset.name">{{ asset.version }} · {{ asset.target_tag }}</option>
        </select>
      </label>
      <p v-if="selectedGithubAsset" class="github-asset">{{ selectedGithubAsset.version }} · {{ selectedGithubAsset.target_tag }} · {{ selectedGithubAsset.size.toLocaleString() }} 字节</p>
      <NButton v-if="githubPlugin" size="small" :disabled="busy || !selectedGithubAsset" @click="installGithub">安装所选插件</NButton>
      <div role="status"><p v-if="githubMessage">{{ githubMessage }}</p></div>
    </section>
    <label>安装本地 ZIP <input type="file" accept=".zip" :disabled="busy" @change="install" /></label>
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
.github-import { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; margin-bottom: 16px; }
.github-import .n-button { justify-self: start; }
.github-field { display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; }
.github-field select {
  min-height: 34px;
  padding-inline: 8px;
  border: 1px solid var(--gray-9);
  border-radius: var(--radius-sm);
  color: var(--gray-12);
  background: var(--gray-3);
  color-scheme: dark;
  font: inherit;
}
.github-field select:disabled { opacity: 0.6; }
.github-field select:focus-visible { outline: 2px solid var(--blue-11); outline-offset: 2px; }
.github-asset, .github-import [role="status"] { overflow-wrap: anywhere; }
article { margin: 12px 0; padding: 12px; border: 1px solid var(--gray-6); border-radius: 8px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 240px; overflow: auto; }
</style>
