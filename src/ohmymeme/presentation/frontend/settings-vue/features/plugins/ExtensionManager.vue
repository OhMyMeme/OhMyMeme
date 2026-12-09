<script setup lang="ts">
import { computed, h, ref, watch } from 'vue'
import { NButton, NInput, NCard, NBadge, NEmpty, NCollapse, NCollapseItem } from 'naive-ui'
import { CircleAlert, CircleCheck, CircleX, Download, Settings, AlertTriangle, Package } from '@lucide/vue'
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

// 分组插件：已安装、需升级、已禁用
const installedPlugins = computed(() => plugins.value.filter(p => p.configured_enabled !== false && p.schema_version === 3))
const upgradablePlugins = computed(() => plugins.value.filter(p => p.schema_version !== 3))
const disabledPlugins = computed(() => plugins.value.filter(p => p.configured_enabled === false))
const hasAnyPlugins = computed(() => plugins.value.length > 0)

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

// 获取插件状态样式
function getPluginStatusBadge(plugin: ExtensionPlugin) {
  if (plugin.schema_version !== 3) return { type: 'warning' as const, text: '需升级到 SDK 3', icon: AlertTriangle }
  if (plugin.configured_enabled === false) return { type: 'default' as const, text: '已禁用', icon: CircleX }
  if (!plugin.can_use) return { type: 'error' as const, text: '不可用', icon: CircleAlert }
  if (plugin.effective_enabled && plugin.runtime_health && typeof plugin.runtime_health === 'object' && (plugin.runtime_health as Record<string, unknown>)['status'] === 'ok') return { type: 'success' as const, text: '运行中', icon: CircleCheck }
  if (plugin.pending_restart) return { type: 'info' as const, text: '等待重启', icon: AlertTriangle }
  return { type: 'default' as const, text: '已就绪', icon: CircleCheck }
}

// 获取插件详细描述
function getPluginDescription(plugin: ExtensionPlugin): string {
  const parts: string[] = []
  
  const contributes: string[] = []
  if (plugin.descriptor?.actions?.length) contributes.push(`${plugin.descriptor.actions.length} 个动作`)
  if (plugin.descriptor?.services?.length) contributes.push(`${plugin.descriptor.services.length} 个服务`)
  if (plugin.descriptor?.contributes?.length) contributes.push(`${plugin.descriptor.contributes.length} 个界面槽位`)
  
  if (contributes.length) {
    parts.push(`提供：${contributes.join('、')}`)
  }
  
  return parts.join(' · ') || '无描述'
}
</script>

<template>
  <section aria-label="SDK 3 扩展管理" class="extension-manager">
    <div class="header">
      <div class="title-row">
        <h2>插件管理</h2>
        <NButton 
          size="small" 
          :disabled="busy || loading" 
          @click="state.refresh"
          quaternary
        >
          刷新
        </NButton>
      </div>
      <p class="subtitle">扩展 OhMyMeme 的功能，支持更多表情来源和同步方式</p>
    </div>

    <!-- 全局状态提示 -->
    <div v-if="loading" class="status-banner info" role="status">
      加载中，扩展操作暂不可用
    </div>
    <div v-if="error" class="status-banner error" role="alert">
      <span>{{ error }}</span>
      <NButton size="small" @click="state.refresh" text>重试</NButton>
    </div>
    <div v-if="message" class="status-banner success" role="status">
      {{ message }}
    </div>

    <!-- 安装新插件区域 -->
    <NCard class="install-section" size="small" :bordered="false">
      <template #header>
        <div class="section-header">
          <Download :size="18" />
          <span>安装新插件</span>
        </div>
      </template>

      <NCollapse default-expanded-names="github">
        <NCollapseItem title="从官方仓库安装" name="github">
          <div class="github-install">
            <NButton 
              size="small" 
              :disabled="busy" 
              @click="discoverGithub"
              :loading="busy && !githubPlugins.length"
            >
              查找官方插件
            </NButton>

            <div v-if="githubPlugins.length" class="github-select-group">
              <label class="github-field">
                <span>选择插件</span>
                <select v-model="githubPlugin" :disabled="busy" class="plugin-select">
                  <option disabled value="">请选择插件</option>
                  <option v-for="plugin in githubPlugins" :key="plugin.value" :value="plugin.value">
                    {{ plugin.label }}
                  </option>
                </select>
              </label>

              <label v-if="githubAssets.length > 1" class="github-field">
                <span>选择版本与平台</span>
                <select v-model="githubAsset" :disabled="busy" class="plugin-select">
                  <option disabled value="">请选择版本</option>
                  <option v-for="asset in githubAssets" :key="asset.name" :value="asset.name">
                    {{ asset.version }} · {{ asset.target_tag }}
                  </option>
                </select>
              </label>

              <div v-if="selectedGithubAsset" class="asset-info">
                <Package :size="16" />
                <span>{{ selectedGithubAsset.version }} · {{ selectedGithubAsset.target_tag }}</span>
                <span class="size">{{ (selectedGithubAsset.size / 1024 / 1024).toFixed(2) }} MB</span>
              </div>

              <NButton 
                v-if="githubPlugin"
                type="primary"
                size="small"
                :disabled="busy || !selectedGithubAsset"
                :loading="busy && !!selectedGithubAsset"
                @click="installGithub"
              >
                安装所选插件
              </NButton>
            </div>

            <div v-if="githubMessage" class="github-message" role="status">
              {{ githubMessage }}
            </div>
          </div>
        </NCollapseItem>
      </NCollapse>

      <div class="local-install-section">
        <label class="file-upload-label">
          安装本地 ZIP
          <input 
            type="file" 
            accept=".zip" 
            :disabled="busy" 
            @change="install"
          />
        </label>
      </div>
    </NCard>

    <!-- 已安装插件列表 -->
    <div class="plugins-list">
      <h3 class="list-title">已安装的插件</h3>

      <!-- 空状态 -->
      <NEmpty 
        v-if="!hasAnyPlugins && !loading"
        description="还没有安装任何插件"
        class="empty-state"
      >
        <template #extra>
          <NButton size="small" @click="discoverGithub">
            浏览官方插件
          </NButton>
        </template>
      </NEmpty>

      <!-- 需要升级的插件 -->
      <div v-if="upgradablePlugins.length" class="plugin-group">
        <div class="group-header warning">
          <AlertTriangle :size="16" />
          <span>需要升级（{{ upgradablePlugins.length }}）</span>
        </div>
        <article
          v-for="plugin in upgradablePlugins"
          :key="plugin.id"
          class="plugin-card upgrade-required"
        >
          <div class="plugin-header">
            <div class="plugin-info">
              <div class="plugin-title">
                <strong>{{ plugin.label || plugin.id }}</strong>
                <NBadge 
                  :type="getPluginStatusBadge(plugin).type" 
                  :value="getPluginStatusBadge(plugin).text"
                  class="status-badge"
                />
              </div>
              <div class="plugin-meta">
                <span class="plugin-id">{{ plugin.id }}</span>
                <span class="separator">·</span>
                <span class="plugin-version">{{ plugin.version }}</span>
              </div>
              <p class="status-text">upgrade_required：需要升级为 SDK 3</p>
            </div>
            <div class="plugin-actions">
              <NButton 
                size="small" 
                :disabled="busy || loading || !!error || plugin.schema_version !== 3" 
                @click="uninstall(plugin)"
              >
                卸载
              </NButton>
            </div>
          </div>
          <p class="upgrade-notice">此插件需要升级到 SDK 3。请从官方仓库重新安装。</p>
        </article>
      </div>

      <!-- 正常运行的插件 -->
      <div v-if="installedPlugins.length" class="plugin-group">
        <div class="group-header">
          <CircleCheck :size="16" />
          <span>已启用（{{ installedPlugins.length }}）</span>
        </div>
        <article
          v-for="plugin in installedPlugins"
          :key="plugin.id"
          class="plugin-card"
        >
          <div class="plugin-header">
            <div class="plugin-info">
              <div class="plugin-title">
                <strong>{{ plugin.label || plugin.id }}</strong>
                <NBadge 
                  :type="getPluginStatusBadge(plugin).type" 
                  :value="getPluginStatusBadge(plugin).text"
                  class="status-badge"
                />
              </div>
              <div class="plugin-meta">
                <span class="plugin-id">{{ plugin.id }}</span>
                <span class="separator">·</span>
                <span class="plugin-version">{{ plugin.version }}</span>
              </div>
              <p class="plugin-description">{{ getPluginDescription(plugin) }}</p>
              <p v-if="plugin.schema_version !== 3" class="status-text">upgrade_required：需要升级为 SDK 3</p>
              <p v-else-if="plugin.reason === 'runtime_missing' || plugin.runtime_health === 'runtime_missing'" class="status-text">runtime_missing：运行时未安装</p>
              <p v-else-if="!plugin.can_use" class="status-text">{{ plugin.reason || '不可用' }}</p>
            </div>
            <div class="plugin-actions">
              <NButton 
                v-if="plugin.schema_version === 3"
                size="small" 
                :disabled="busy || loading || !!error" 
                @click="edit(plugin)"
              >
                查看 / 编辑配置
              </NButton>
              <NButton 
                v-if="plugin.schema_version === 3"
                size="small" 
                :disabled="busy || loading || !!error" 
                @click="toggleEnabled(plugin)"
              >
                {{ plugin.configured_enabled === false ? '启用' : '禁用' }}（重启生效）
              </NButton>
              <NButton 
                size="small" 
                :disabled="busy || loading || !!error" 
                @click="uninstall(plugin)"
              >
                卸载
              </NButton>
            </div>
          </div>
          <div v-if="plugin.runtime_health && typeof plugin.runtime_health === 'object' && (plugin.runtime_health as Record<string, unknown>)['status'] !== 'ok'" class="runtime-health">
            <CircleAlert :size="14" />
            <span>运行状态：{{ JSON.stringify(plugin.runtime_health) }}</span>
          </div>
        </article>
      </div>

      <!-- 已禁用的插件 -->
      <div v-if="disabledPlugins.length" class="plugin-group">
        <div class="group-header disabled">
          <CircleX :size="16" />
          <span>已禁用（{{ disabledPlugins.length }}）</span>
        </div>
        <article
          v-for="plugin in disabledPlugins"
          :key="plugin.id"
          class="plugin-card disabled"
        >
          <div class="plugin-header">
            <div class="plugin-info">
              <div class="plugin-title">
                <strong>{{ plugin.label || plugin.id }}</strong>
                <NBadge 
                  type="default"
                  value="已禁用"
                  class="status-badge"
                />
              </div>
              <div class="plugin-meta">
                <span class="plugin-id">{{ plugin.id }}</span>
                <span class="separator">·</span>
                <span class="plugin-version">{{ plugin.version }}</span>
              </div>
            </div>
            <div class="plugin-actions">
              <NButton 
                v-if="plugin.schema_version === 3"
                size="small" 
                :disabled="busy || loading || !!error" 
                @click="toggleEnabled(plugin)"
              >
                启用（重启生效）
              </NButton>
              <NButton 
                size="small" 
                :disabled="busy || loading || !!error" 
                @click="uninstall(plugin)"
              >
                卸载
              </NButton>
            </div>
          </div>
        </article>
      </div>
    </div>

    <!-- 配置编辑器 -->
    <NCard v-if="selected" class="config-editor" size="small" :bordered="false">
      <template #header>
        <div class="section-header">
          <Settings :size="18" />
          <span>{{ selected }} 配置</span>
        </div>
      </template>

      <div v-if="migrationRequired.length" class="migration-notice">
        <AlertTriangle :size="16" />
        <span>以下路径需要在扩展界面中重新选择并授权：{{ migrationRequired.join('、') }}</span>
      </div>

      <details class="schema-details">
        <summary>查看 Schema 和当前状态</summary>
        <pre class="schema-text">{{ schemaText }}</pre>
      </details>

      <div class="config-form">
        <p class="config-hint">
          提交 JSON 对象。秘密字段：<code>{"operation":"keep"}</code> 保持；<code>{"operation":"clear"}</code> 清除；<code>{"operation":"set","value":"新值"}</code> 设置。
        </p>
        <NInput 
          v-model:value="settingsText" 
          type="textarea" 
          aria-label="扩展配置 JSON"
          placeholder="输入 JSON 配置"
          :autosize="{ minRows: 8, maxRows: 20 }"
          :input-props="{ spellcheck: 'false' }"
          class="config-input"
        />
        <div class="config-actions">
          <NButton 
            type="primary"
            :disabled="busy || loading || !!error" 
            @click="save"
          >
            保存配置
          </NButton>
          <NButton 
            @click="selected = ''"
          >
            取消
          </NButton>
        </div>
      </div>
    </NCard>

    <!-- 扩展槽位 -->
    <ExtensionSlot slot="settings" />
    <ExtensionSlot slot="menus" />
  </section>
</template>

<style scoped>
.extension-manager {
  max-width: 900px;
  margin: 0 auto;
  padding: 24px;
}

/* 头部 */
.header {
  margin-bottom: 24px;
}

.title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.title-row h2 {
  margin: 0;
  font-size: 24px;
  font-weight: 600;
  color: var(--gray-12);
}

.subtitle {
  margin: 0;
  color: var(--gray-11);
  font-size: 14px;
}

/* 状态横幅 */
.status-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  margin-bottom: 16px;
  border-radius: var(--radius-md);
  font-size: 14px;
}

.status-banner.info {
  background: var(--blue-3);
  color: var(--blue-11);
  border: 1px solid var(--blue-6);
}

.status-banner.success {
  background: var(--green-3);
  color: var(--green-11);
  border: 1px solid var(--green-6);
}

.status-banner.error {
  background: var(--red-3);
  color: var(--red-11);
  border: 1px solid var(--red-6);
}

/* 安装区域 */
.install-section {
  margin-bottom: 32px;
  background: var(--gray-2);
  border: 1px solid var(--gray-6);
}

.section-header {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 500;
  color: var(--gray-12);
}

.github-install {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.github-select-group {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px;
  background: var(--gray-3);
  border-radius: var(--radius-sm);
  border: 1px solid var(--gray-6);
}

.github-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
  color: var(--gray-11);
}

.plugin-select {
  min-height: 36px;
  padding: 0 12px;
  border: 1px solid var(--gray-7);
  border-radius: var(--radius-sm);
  background: var(--gray-1);
  color: var(--gray-12);
  font: inherit;
  transition: all 0.2s;
}

.plugin-select:hover:not(:disabled) {
  border-color: var(--gray-8);
}

.plugin-select:focus {
  outline: 2px solid var(--blue-9);
  outline-offset: 1px;
  border-color: var(--blue-9);
}

.plugin-select:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.asset-info {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  background: var(--gray-2);
  border-radius: var(--radius-sm);
  font-size: 13px;
  color: var(--gray-11);
}

.asset-info .size {
  margin-left: auto;
  font-weight: 500;
  color: var(--gray-12);
}

.github-message {
  padding: 10px 12px;
  background: var(--blue-3);
  border: 1px solid var(--blue-6);
  border-radius: var(--radius-sm);
  font-size: 13px;
  color: var(--blue-11);
  line-height: 1.5;
}

.local-install-section {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--gray-6);
}

.file-upload-label {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  color: var(--gray-12);
  cursor: pointer;
}

.file-upload-label input[type="file"] {
  flex: 1;
  min-width: 0;
  font: inherit;
  color: var(--gray-12);
}

.file-upload-label input[type="file"]:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* 插件列表 */
.plugins-list {
  margin-top: 32px;
}

.list-title {
  margin: 0 0 16px;
  font-size: 18px;
  font-weight: 600;
  color: var(--gray-12);
}

.empty-state {
  padding: 48px 24px;
}

.plugin-group {
  margin-bottom: 24px;
}

.group-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  padding: 8px 12px;
  background: var(--gray-3);
  border-radius: var(--radius-sm);
  font-size: 13px;
  font-weight: 500;
  color: var(--gray-11);
}

.group-header.warning {
  background: var(--amber-3);
  color: var(--amber-11);
}

.group-header.disabled {
  background: var(--gray-3);
  color: var(--gray-10);
}

/* 插件卡片 */
.plugin-card {
  margin-bottom: 8px;
  padding: 16px;
  background: var(--gray-1);
  border: 1px solid var(--gray-6);
  border-radius: var(--radius-md);
  transition: all 0.2s;
}

.plugin-card:hover {
  border-color: var(--gray-7);
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.1);
}

.plugin-card.upgrade-required {
  border-color: var(--amber-6);
  background: var(--amber-2);
}

.plugin-card.disabled {
  opacity: 0.6;
}

.plugin-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}

.plugin-info {
  flex: 1;
  min-width: 0;
}

.plugin-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}

.plugin-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.plugin-title strong {
  font-size: 15px;
  font-weight: 600;
  color: var(--gray-12);
}

.status-badge {
  font-size: 11px;
}

.plugin-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--gray-10);
}

.plugin-id {
  font-family: var(--font-mono);
}

.separator {
  color: var(--gray-8);
}

.plugin-version {
  font-weight: 500;
}

.plugin-description {
  margin: 0;
  font-size: 13px;
  color: var(--gray-11);
  line-height: 1.5;
}

.status-text {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--gray-10);
  font-family: var(--font-mono);
}

.upgrade-notice {
  margin: 12px 0 0;
  padding: 10px 12px;
  background: var(--amber-4);
  border: 1px solid var(--amber-6);
  border-radius: var(--radius-sm);
  font-size: 13px;
  color: var(--amber-11);
  line-height: 1.5;
}

.runtime-health {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 12px;
  padding: 8px 12px;
  background: var(--red-3);
  border: 1px solid var(--red-6);
  border-radius: var(--radius-sm);
  font-size: 12px;
  color: var(--red-11);
}

/* 配置编辑器 */
.config-editor {
  margin-top: 24px;
  background: var(--gray-2);
  border: 1px solid var(--gray-6);
}

.migration-notice {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 12px;
  margin-bottom: 16px;
  background: var(--amber-3);
  border: 1px solid var(--amber-6);
  border-radius: var(--radius-sm);
  font-size: 13px;
  color: var(--amber-11);
  line-height: 1.5;
}

.schema-details {
  margin-bottom: 16px;
  border: 1px solid var(--gray-6);
  border-radius: var(--radius-sm);
  overflow: hidden;
}

.schema-details summary {
  padding: 10px 12px;
  background: var(--gray-3);
  cursor: pointer;
  font-size: 13px;
  font-weight: 500;
  color: var(--gray-11);
  user-select: none;
}

.schema-details summary:hover {
  background: var(--gray-4);
}

.schema-text {
  margin: 0;
  padding: 12px;
  background: var(--gray-1);
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.6;
  color: var(--gray-12);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 300px;
  overflow: auto;
}

.config-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.config-hint {
  margin: 0;
  padding: 10px 12px;
  background: var(--blue-3);
  border: 1px solid var(--blue-6);
  border-radius: var(--radius-sm);
  font-size: 13px;
  color: var(--blue-11);
  line-height: 1.5;
}

.config-hint code {
  padding: 2px 6px;
  background: var(--blue-4);
  border-radius: 3px;
  font-family: var(--font-mono);
  font-size: 12px;
}

.config-input {
  font-family: var(--font-mono);
  font-size: 13px;
}

.config-actions {
  display: flex;
  gap: 8px;
}
</style>
