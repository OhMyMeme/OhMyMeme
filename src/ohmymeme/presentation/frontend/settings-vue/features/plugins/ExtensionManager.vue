<script setup lang="ts">
import { ref, watch } from 'vue'
import { NButton, NInput } from 'naive-ui'
import ExtensionSlot from './ExtensionSlot.vue'
import { extensionPath, extensionRequest, extensionStatus, isObject, notifyExtensionsChanged, useExtensionState } from '../../../shared/extension-state'
import type { ExtensionPlugin } from '../../../shared/extension-state'

const state = useExtensionState()
const { plugins, loading, error } = state
const busy = ref(false)
const message = ref('')
const selected = ref('')
const schemaText = ref('')
const settingsText = ref('')
let editorGeneration = 0

// 刷新时丢弃旧配置编辑会话，避免向已替换或卸载的插件写入。
watch(state.revision, () => { editorGeneration++; selected.value = ''; settingsText.value = ''; schemaText.value = '' }, { flush: 'sync' })

// 展示错误，不把失败操作伪装为已生效。
function failure(e: unknown) { message.value = e instanceof Error ? e.message : String(e) }

// 只读取用户实际选择的 ZIP 字节，不访问其他本地文件。
async function install(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file || busy.value) return
  busy.value = true
  state.revoke()
  try {
    const response = await fetch('/api/extensions/install', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/octet-stream' }, body: await file.arrayBuffer() })
    const data = await response.json()
    if (!response.ok || data.ok !== true) throw new Error(String(data.error || '安装失败'))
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
async function edit(plugin: ExtensionPlugin) {
  const generation = ++editorGeneration
  selected.value = ''
  busy.value = true
  try {
    const data = await extensionRequest(extensionPath(plugin.id) + '/settings')
    if (!isObject(data['schema']) || !isObject(data['values'])) throw new Error('配置格式错误')
    const values = { ...data['values'] }
    const properties = isObject(data['schema']['properties']) ? data['schema']['properties'] : {}
    for (const [key, field] of Object.entries(properties)) {
      if (isObject(field) && field['x-secret'] === true) values[key] = { operation: 'keep' }
    }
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
    <label>安装 ZIP <input type="file" accept=".zip" :disabled="busy" @change="install" /></label>
    <NButton size="small" :disabled="busy || loading" @click="state.refresh">刷新</NButton>
    <p v-if="loading" role="status">加载中，扩展操作暂不可用</p>
    <p v-if="error" role="alert">{{ error }} <NButton size="small" @click="state.refresh">重试</NButton></p>
    <p v-if="message" role="status">{{ message }}</p>
    <article v-for="plugin in plugins" :key="plugin.id">
      <strong>{{ plugin.label || plugin.id }}</strong> · {{ plugin.id }} · {{ plugin.version }}
      <p role="status">{{ extensionStatus(plugin) }}</p>
      <pre v-if="plugin.runtime_health">{{ JSON.stringify(plugin.runtime_health) }}</pre>
      <NButton size="small" :disabled="busy || loading || !!error || plugin.schema_version !== 2" @click="edit(plugin)">查看 / 编辑配置</NButton>
      <NButton size="small" :disabled="busy || loading || !!error || plugin.schema_version !== 2" @click="toggleEnabled(plugin)">{{ plugin.configured_enabled === false ? '启用' : '禁用' }}（重启生效）</NButton>
      <NButton size="small" :disabled="busy || loading || !!error" @click="uninstall(plugin)">卸载</NButton>
    </article>
    <div v-if="selected">
      <h4>{{ selected }} 配置 schema 与当前状态</h4>
      <pre>{{ schemaText }}</pre>
      <p>提交 JSON 对象。秘密字段：{"operation":"keep"} 保持；{"operation":"clear"} 清除；{"operation":"set","value":"新值"} 设置。</p>
      <NInput v-model:value="settingsText" type="textarea" aria-label="扩展配置 JSON" :autosize="{ minRows: 6, maxRows: 18 }" />
      <NButton :disabled="busy || loading || !!error" @click="save">保存配置</NButton>
    </div>
    <ExtensionSlot slot="settings" />
    <ExtensionSlot slot="menus" />
  </section>
</template>

<style scoped>
.extension-manager { margin-top: 16px; }
article { margin: 12px 0; padding: 12px; border: 1px solid var(--gray-6); border-radius: 8px; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 240px; overflow: auto; }
</style>
