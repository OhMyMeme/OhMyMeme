<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { NButton, NInput, NModal } from 'naive-ui'
import { ChevronDown, FileArchive, RefreshCw, Search } from '@lucide/vue'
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
const zipInput = ref<HTMLInputElement | null>(null)
const advanced = ref('')
const confirmation = shallowRef<{ plugin: ExtensionPlugin; action: 'disable' | 'uninstall' } | null>(null)
const actionsDisabled = computed(() => busy.value || loading.value || !!error.value)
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

// 资格变更时丢弃旧的确认和配置编辑会话。
watch(state.revision, () => {
  confirmation.value = null
  editorGeneration++
  selected.value = ''
  settingsText.value = ''
  schemaText.value = ''
  migrationRequired.value = []
}, { flush: 'sync' })

// 列表显示可读状态，原始诊断在高级设置中展开。
function statusLabel(plugin: ExtensionPlugin) {
  if (loading.value) return '正在检查'
  if (plugin.schema_version !== 3) return '需要升级为 SDK 3'
  if (plugin.pending_restart) return extensionStatus(plugin)
  if (plugin.reason === 'runtime_missing' || plugin.runtime_health === 'runtime_missing') return '运行时未安装'
  if (plugin.can_use) return '可用'
  if (plugin.reason === 'provider_disabled') return '已禁用'
  if (plugin.reason === 'dependency_unavailable') return '插件依赖不可用'
  if (plugin.reason === 'activation_failed') return '插件启动失败'
  return '不可用'
}

// 选择文件必须由用户激活按钮，文件字节仍交由原安装入口处理。
function pickZip() {
  if (!busy.value) zipInput.value?.click()
}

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

// 确认期间可能发生刷新，提交前复核目录身份和操作资格。
function confirmChange() {
  const request = confirmation.value
  if (!request || actionsDisabled.value || !plugins.value.includes(request.plugin)) return
  confirmation.value = null
  if (request.action === 'uninstall') void uninstall(request.plugin)
  else if (request.plugin.schema_version === 3 && request.plugin.configured_enabled !== false) void toggleEnabled(request.plugin)
}

// 卸载开始即撤销已打开的扩展会话。
async function uninstall(plugin: ExtensionPlugin) {
  busy.value = true
  state.revoke()
  try {
    await extensionRequest(extensionPath(plugin.id) + '/uninstall', {})
    editorGeneration++
    selected.value = ''
    advanced.value = ''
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
  <section aria-label="插件管理" class="extension-manager">
    <div v-show="plugins.length" class="plugin-entries">
      <section aria-labelledby="plugin-settings-heading">
        <h3 id="plugin-settings-heading">插件设置</h3>
        <ExtensionSlot slot="settings" />
      </section>
      <section aria-labelledby="plugin-menus-heading">
        <h3 id="plugin-menus-heading">插件功能</h3>
        <ExtensionSlot slot="menus" />
      </section>
    </div>

    <div class="toolbar" role="group" aria-label="管理插件">
      <NButton size="small" secondary type="primary" :disabled="busy" @click="discoverGithub">
        <template #icon><Search :size="15" aria-hidden="true" /></template>
        查找官方插件
      </NButton>
      <NButton size="small" :disabled="busy" @click="pickZip">
        <template #icon><FileArchive :size="15" aria-hidden="true" /></template>
        安装本地 ZIP
      </NButton>
      <input ref="zipInput" type="file" accept=".zip" hidden :disabled="busy" @change="install" />
      <NButton size="small" quaternary :disabled="busy || loading" @click="state.refresh">
        <template #icon><RefreshCw :size="15" aria-hidden="true" /></template>
        刷新
      </NButton>
    </div>

    <section v-if="githubMessage" class="github-import" aria-label="官方插件查找结果">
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
      <p class="feedback" role="status">{{ githubMessage }}</p>
    </section>
    <p v-if="message" class="feedback" role="status">{{ message }}</p>

    <section class="installed-plugins" aria-labelledby="installed-plugins-heading" :aria-busy="loading">
      <h3 id="installed-plugins-heading">已安装插件</h3>
      <p v-if="loading" class="feedback" role="status">正在读取插件状态…</p>
      <div v-else-if="error" class="toolbar" role="alert">
        <span class="feedback">{{ error }}</span>
        <NButton size="small" :disabled="busy" @click="state.refresh">重试</NButton>
      </div>
      <p v-else-if="!plugins.length" class="empty">暂无已安装的插件。可查找官方插件或安装本地 ZIP。</p>
      <article v-for="plugin in plugins" :key="plugin.id" class="plugin">
        <div class="plugin-row">
          <div class="plugin-summary">
            <div class="plugin-identity">
              <strong>{{ plugin.label || plugin.id }}</strong>
              <span v-if="plugin.version" class="version">{{ plugin.version }}</span>
            </div>
            <p class="plugin-status" :class="{ available: statusLabel(plugin) === '可用' }">{{ statusLabel(plugin) }}</p>
          </div>
          <NButton size="small" quaternary :aria-expanded="advanced === plugin.id"
            :aria-label="`高级设置：${plugin.label || plugin.id}`" @click="advanced = advanced === plugin.id ? '' : plugin.id">
            <template #icon><ChevronDown class="disclosure" :size="15" aria-hidden="true" /></template>
            高级设置
          </NButton>
        </div>
        <div v-if="advanced === plugin.id" class="advanced">
          <dl class="diagnostics">
            <dt>插件 ID</dt><dd><code>{{ plugin.id }}</code></dd>
            <dt>描述符版本</dt><dd>SDK {{ plugin.schema_version }}</dd>
            <template v-if="plugin.reason">
              <dt>状态代码</dt><dd><code>{{ plugin.reason }}</code></dd>
            </template>
            <template v-if="plugin.runtime_health !== undefined">
              <dt>运行时健康</dt><dd><pre>{{ JSON.stringify(plugin.runtime_health, null, 2) }}</pre></dd>
            </template>
          </dl>
          <div class="toolbar">
            <NButton v-if="selected !== plugin.id" size="small" :disabled="actionsDisabled || plugin.schema_version !== 3" @click="edit(plugin)">查看 / 编辑配置</NButton>
            <NButton v-if="plugin.configured_enabled === false" size="small" :disabled="actionsDisabled || plugin.schema_version !== 3" @click="toggleEnabled(plugin)">启用（重启生效）</NButton>
            <NButton v-else size="small" :disabled="actionsDisabled || plugin.schema_version !== 3" aria-haspopup="dialog"
              @click="confirmation = { plugin, action: 'disable' }">禁用（重启生效）</NButton>
            <NButton size="small" quaternary type="error" :disabled="actionsDisabled" aria-haspopup="dialog"
              @click="confirmation = { plugin, action: 'uninstall' }">卸载</NButton>
          </div>
          <div v-if="selected === plugin.id" class="editor">
            <h4>配置结构与当前状态</h4>
            <p v-if="migrationRequired.length" class="feedback" role="status">以下路径需要在扩展界面中重新选择并授权：{{ migrationRequired.join('、') }}</p>
            <pre tabindex="0" aria-label="配置结构与当前状态">{{ schemaText }}</pre>
            <p class="feedback">提交 JSON 对象。秘密字段可用 <code>{"operation":"keep"}</code> 保持、<code>{"operation":"clear"}</code> 清除或 <code>{"operation":"set","value":"新值"}</code> 设置。</p>
            <NInput v-model:value="settingsText" type="textarea" aria-label="扩展配置 JSON" :input-props="{ 'aria-label': '扩展配置 JSON' }" :autosize="{ minRows: 6, maxRows: 12 }" />
            <NButton size="small" type="primary" :disabled="actionsDisabled" @click="save">保存配置</NButton>
          </div>
        </div>
      </article>
    </section>

    <NModal :show="!!confirmation" preset="card" size="small" :mask-closable="false"
      :title="confirmation?.action === 'uninstall' ? '卸载插件' : '禁用插件'"
      style="width: min(400px, calc(100vw - 32px)); overflow-wrap: anywhere"
      @update:show="(show: boolean) => { if (!show) confirmation = null }">
      <template v-if="confirmation">
        <p>确定{{ confirmation.action === 'uninstall' ? '卸载' : '禁用' }} <strong>{{ confirmation.plugin.label || confirmation.plugin.id }}</strong>？</p>
        <p v-if="confirmation.action === 'disable'" class="feedback">重启后生效。</p>
      </template>
      <template #footer>
        <div class="confirmation-actions">
          <NButton size="small" @click="confirmation = null">取消</NButton>
          <NButton size="small" type="error" :disabled="actionsDisabled" @click="confirmChange">
            {{ confirmation?.action === 'uninstall' ? '确认卸载' : '确认禁用' }}
          </NButton>
        </div>
      </template>
    </NModal>
  </section>
</template>

<style scoped>
.extension-manager { display: grid; gap: 12px; padding-top: 4px; }
.extension-manager h3, .extension-manager h4 { margin: 0; font-size: 13px; font-weight: 600; }
.plugin-entries { display: grid; gap: 10px; padding-bottom: 10px; border-bottom: 1px solid var(--gray-6); }
.plugin-entries h3 { margin-bottom: 4px; }
.toolbar, .confirmation-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.confirmation-actions { justify-content: flex-end; }
.github-import, .editor { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; }
.github-import { padding: 10px; border: 1px solid var(--gray-6); border-radius: var(--radius-sm); }
.github-import .n-button { justify-self: start; }
.github-field { display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; color: var(--gray-11); font-size: 12px; }
.github-field select {
  min-height: 28px;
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
.installed-plugins > h3 { margin-bottom: 6px; }
.feedback, .empty, .version, .plugin-status, .github-asset { color: var(--gray-11); font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; }
.empty { padding: 10px 0; border-top: 1px solid var(--gray-6); }
.plugin { border-top: 1px solid var(--gray-6); }
.plugin:last-child { border-bottom: 1px solid var(--gray-6); }
.plugin-row { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 8px; padding: 8px 0; }
.plugin-summary { flex: 1 1 12rem; min-width: 0; }
.plugin-identity { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 8px; overflow-wrap: anywhere; }
.plugin-status.available { color: var(--green-11); }
[aria-expanded="true"] .disclosure { transform: rotate(180deg); }
.advanced { display: grid; gap: 8px; padding: 8px 10px; margin-bottom: 8px; border-radius: var(--radius-sm); background: var(--gray-3); }
.diagnostics { display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: baseline; gap: 4px 10px; margin: 0; }
.diagnostics dt { color: var(--gray-11); }
.diagnostics dd { margin: 0; overflow-wrap: anywhere; }
.editor .n-button { justify-self: start; }
pre { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 160px; overflow: auto; }
.editor pre { padding: 6px 8px; border: 1px solid var(--gray-6); border-radius: var(--radius-sm); background: var(--gray-2); }
pre:focus-visible { outline: 2px solid var(--blue-11); outline-offset: 2px; }
</style>
