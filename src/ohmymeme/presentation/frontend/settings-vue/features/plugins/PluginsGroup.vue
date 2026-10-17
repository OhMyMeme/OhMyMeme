<script setup lang="ts">
import { ref, reactive, computed, onMounted, onUnmounted, watch } from 'vue'
import { NButton, NCheckbox, NInput, NInputNumber, NSelect, NTag, NUpload, useDialog } from 'naive-ui'
import type { UploadFileInfo } from 'naive-ui'
import ExtensionManager from './ExtensionManager.vue'
import { showToast, markDirty, disabledPlugins } from '../../shared/store'
import { usePluginState, notifyPluginStateChanged, pluginStatusText } from '../../../shared/plugin-state'
import type { PluginState } from '../../../shared/plugin-state'
import type {
  PluginIframeInjection,
  PluginInjection,
  PluginInjectionField,
  PluginPanelInjection,
  PluginUIContribution,
} from '../../shared/plugin-ui'

const dialog = useDialog()

// ===== 本地类型（列表/注入投影的运行时形状） =====
interface PluginRow extends PluginState {
  id: string
  label: string
  kind: string
  origin: string
  version: string
  versions?: string[]
  enabled: boolean
  available?: boolean
  official?: boolean
}

interface PanelView {
  injection: PluginPanelInjection
  values: Record<string, string | number | boolean>
  placeholders: Record<string, string>
}

interface FrameView {
  injection: PluginIframeInjection
  loaded: boolean
}

interface PluginDetail {
  panels: PanelView[]
  frames: FrameView[]
}

interface GithubPreview {
  ok?: boolean
  error?: string
  repo: string
  ref: string
  id: string
  name: string
  version: string
  entry: string
  official?: boolean
  tree_sha256: string
}

// 插件列表与其声明式 UI 投影
const plugins = ref<PluginRow[]>([])
const pluginState = usePluginState()
const { error: pluginError } = pluginState
const contributions = ref<PluginUIContribution[]>([])
// 版本回退下拉的当前选择（按插件 id）
const rollbackSel = reactive<Record<string, string>>({})
// 启用状态（按插件 id），save() 由此派生 disabled_plugins
const enabledState = reactive<Record<string, boolean>>({})
// 展开中的详情面板（按 provider）
const openDetails = reactive<Record<string, boolean>>({})
// 已加载的详情数据缓存（panel 配置值 + iframe 挂载标记）
const detailData = reactive<Record<string, PluginDetail>>({})
// NUpload 不自动上传，仅承载本地文件选择
const installFiles = ref<UploadFileInfo[]>([])
// GitHub 导入表单状态与最近一次预览结果
const githubRepo = ref('OhMyMeme/OhMyMeme')
const githubRef = ref('')
const githubPlugin = ref<string | null>(null)
const githubPreview = ref<GithubPreview | null>(null)
const githubBusy = ref(false)

// 官方插件 id 作为 GitHub 导入下拉候选（filterable + tag 允许手输）
const githubOptions = computed<{ label: string; value: string }[]>(() =>
  plugins.value.filter((p) => p.official).map((p) => ({ label: p.id, value: p.id })),
)


const KIND_LABELS: Record<string, string> = { source: '导入来源', sync: '同步', transport: '传输' }

// 统一展示请求错误。
function errMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

// 通用确认框
function confirmDialog(title: string, content: string): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    dialog.warning({
      title, content,
      positiveText: '确定', negativeText: '取消',
      onPositiveClick: () => resolve(true),
      onNegativeClick: () => resolve(false),
      onClose: () => resolve(false),
      onMaskClick: () => resolve(false),
    })
  })
}

// 从 enabledState 派生禁用插件 id 列表并写入共享 ref
function syncDisabled() {
  disabledPlugins.value = [...new Set([
    ...disabledPlugins.value.filter((id) => !(id in enabledState)),
    ...Object.keys(enabledState).filter((id) => !enabledState[id]),
  ])]
}

// 该 provider 的声明式注入项（详情面板/iframe）
function detailInjections(provider: string): PluginInjection[] {
  return contributions.value
    .filter((item) => item.provider === provider)
    .map((item) => item.injection)
    .filter((inj) => inj.point === 'plugin_detail.panel' || inj.point === 'plugin_detail.iframe')
}

// 该 provider 是否有可展开详情
function hasDetail(provider: string): boolean {
  return detailInjections(provider).length > 0
}

// 元信息行文案
function metaText(plugin: PluginRow): string {
  const kind = KIND_LABELS[plugin.kind] || plugin.kind
  const origin = plugin.official ? '官方' : '第三方'
  const version = plugin.available === false ? '未安装' : plugin.version
  return [kind, origin, version].filter(Boolean).join(' · ')
}

// 是否显示版本回退控件
function canRollback(plugin: PluginRow): boolean {
  return plugin.available !== false && (plugin.versions || []).length >= 2
}

// 版本下拉选项
function versionOptions(plugin: PluginRow): { label: string; value: string }[] {
  return (plugin.versions || []).map((v) => ({ label: v, value: v }))
}

// 枚举字段下拉选项
function enumOptions(field: PluginInjectionField): { label: string; value: string }[] {
  return (field.options || []).map((option) => ({ label: option, value: option }))
}

// 同步列表并保留尚未保存的启用编辑，不把配置意图当成本进程状态。
function syncPluginRows() {
  const previous = new Map(plugins.value.map((plugin) => [plugin.id, plugin.configured_enabled ?? plugin.enabled]))
  plugins.value = pluginState.plugins.value.map((plugin) => ({
    ...plugin, versions: [...(plugin.versions || [])], missing_modules: [...(plugin.missing_modules || [])],
    label: plugin.label || plugin.id, kind: plugin.kind || '', origin: plugin.origin || '',
    version: plugin.version || '', enabled: plugin.configured_enabled ?? plugin.enabled === true,
  }))
  for (const plugin of plugins.value) {
    if (!(plugin.id in enabledState) || enabledState[plugin.id] === previous.get(plugin.id)) enabledState[plugin.id] = plugin.enabled
    if (canRollback(plugin)) rollbackSel[plugin.id] = plugin.version
  }
  for (const id of Object.keys(openDetails)) {
    if (!pluginState.canUse(id)) { cleanupIframes(id); openDetails[id] = false }
  }
}

// 拉取声明式 UI 投影；失败时不保留旧动作。
async function loadContributions() {
  try {
    const uiResp = await fetch('/api/plugins/ui', { credentials: 'same-origin' })
    const uiData: { contributions?: PluginUIContribution[] } = uiResp.ok ? await uiResp.json() : {}
    contributions.value = uiData.contributions || []
  } catch (_) {
    contributions.value = []
  }
}

// 事务完成后同窗刷新，跨窗通过可见/聚焦重取；重试亦使用此入口。
async function initPanel() {
  cleanupAllIframes()
  Object.keys(openDetails).forEach((key) => delete openDetails[key])
  Object.keys(detailData).forEach((key) => delete detailData[key])
  notifyPluginStateChanged()
  await pluginState.refresh()
  await loadContributions()
}

watch(pluginState.revision, () => { syncPluginRows(); void loadContributions() })

// 启用开关变更：更新派生禁用列表并标脏
function onToggleEnabled(id: string, value: boolean) {
  enabledState[id] = value
  syncDisabled()
  markDirty()
}

// 安装本地 ZIP 插件（选择文件后直接以字节流提交）
async function onPluginFileChange({ file }: { file: UploadFileInfo }) {
  const raw = file?.file
  try {
    if (!raw) return
    const buffer = await raw.arrayBuffer()
    const resp = await fetch('/api/plugins/install', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/octet-stream' }, body: buffer,
    })
    const data: { ok?: boolean; error?: string; plugin?: string; version?: string } = await resp.json()
    if (!resp.ok || !data.ok) throw new Error(data.error || '安装失败')
    showToast('插件已安装：' + data.plugin + ' ' + data.version)
    initPanel()
  } catch (error) {
    showToast('安装失败：' + errMessage(error))
  } finally {
    installFiles.value = []
  }
}

// 调用 GitHub 预览接口，成功时记录结果
async function inspectGithub(): Promise<GithubPreview> {
  if (!githubPlugin.value) throw new Error('请选择插件')
  const resp = await fetch('/api/plugins/github/inspect', {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ repo: githubRepo.value, ref: githubRef.value, plugin: githubPlugin.value }),
  })
  const data: GithubPreview = await resp.json()
  if (!resp.ok || !data.ok) throw new Error(data.error || '预览失败')
  githubPreview.value = data
  return data
}

// 预览 GitHub 仓库插件
async function previewGithub() {
  githubBusy.value = true
  try {
    const data = await inspectGithub()
    showToast('已获取预览：' + data.id + ' ' + data.version)
  } catch (error) {
    githubPreview.value = null
    showToast('预览失败：' + errMessage(error))
  } finally {
    githubBusy.value = false
  }
}

// 从 GitHub 导入插件（无预览时先预览再确认）
async function importGithub() {
  if (!githubPlugin.value) {
    showToast('请选择插件')
    return
  }
  githubBusy.value = true
  try {
    const preview = githubPreview.value && githubPreview.value.id === githubPlugin.value
      ? githubPreview.value
      : await inspectGithub()
    if (!(await confirmDialog('从 GitHub 导入', '将安装 ' + preview.repo + ' 的 ' + preview.id + '（' + preview.version + '），确认？'))) return
    const resp = await fetch('/api/plugins/github/install', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ repo: githubRepo.value, ref: githubRef.value, plugin: githubPlugin.value }),
    })
    const data: { ok?: boolean; error?: string; plugin?: string; version?: string } = await resp.json()
    if (!resp.ok || !data.ok) throw new Error(data.error || '安装失败')
    showToast('插件已安装：' + data.plugin + ' ' + data.version)
    githubPreview.value = null
    initPanel()
  } catch (error) {
    showToast('导入失败：' + errMessage(error))
  } finally {
    githubBusy.value = false
  }
}

// 卸载第三方插件
async function uninstallPlugin(pluginId: string) {
  if (!(await confirmDialog('卸载插件', '确定卸载 ' + pluginId + '？该插件目录会被删除，配置保留。'))) return
  try {
    const resp = await fetch('/api/plugins/uninstall', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: pluginId }),
    })
    const data: { ok?: boolean; error?: string } = await resp.json()
    if (!resp.ok || !data.ok) throw new Error(data.error || '卸载失败')
    showToast('插件已卸载')
    initPanel()
  } catch (error) {
    showToast('卸载失败：' + errMessage(error))
  }
}

// 重载插件（下次使用时按磁盘版本启动）
async function reloadPlugin(pluginId: string) {
  try {
    const resp = await fetch('/api/plugins/reload', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: pluginId }),
    })
    if (!resp.ok) throw new Error(String(resp.status))
    showToast('插件已重载，下次使用时按磁盘版本启动')
    await initPanel()
  } catch (error) {
    showToast('重载失败：' + errMessage(error))
  }
}

// 切换到选定历史版本
async function rollbackPlugin(pluginId: string) {
  const version = rollbackSel[pluginId]
  if (!version) return
  try {
    const resp = await fetch('/api/plugins/rollback', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: pluginId, version }),
    })
    const data: { ok?: boolean; error?: string; version?: string } = await resp.json()
    if (!resp.ok || !data.ok) throw new Error(data.error || '切换失败')
    showToast('已切换到 ' + data.version + '，重启后生效')
    initPanel()
  } catch (error) {
    showToast('切换失败：' + errMessage(error))
  }
}

// 执行声明式动作（详情面板按钮/iframe 调用共用）
async function callDeclaredAction(provider: string, name: string, payload: Record<string, unknown>): Promise<unknown> {
  if (!pluginState.canUse(provider)) throw new Error('插件当前不可用，请查看插件状态')
  const resp = await fetch('/api/plugins/ui/action', {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ provider, name, payload }),
  })
  const data: { ok?: boolean; error?: string; result?: unknown } = await resp.json()
  if (!resp.ok || !data.ok) throw new Error(data.error || '动作失败')
  return data.result
}

// 按字段类型收集详情面板载荷
function collectPanelPayload(
  fields: PluginInjectionField[],
  values: Record<string, string | number | boolean>,
): Record<string, unknown> {
  const payload: Record<string, unknown> = {}
  for (const field of fields || []) {
    const value = values[field.key]
    if (field.type === 'bool') payload[field.key] = value === true
    else if (field.type === 'int') {
      const parsed = Number.parseInt(String(value ?? 0), 10)
      payload[field.key] = Number.isNaN(parsed) ? 0 : parsed
    } else payload[field.key] = value
  }
  return payload
}

// 读取某 provider 已声明的面板配置值
async function loadPanelValues(provider: string): Promise<Record<string, unknown>> {
  try {
    const resp = await fetch('/api/plugins/ui/config?provider=' + encodeURIComponent(provider), { credentials: 'same-origin' })
    if (!resp.ok) return {}
    const data: { values?: Record<string, unknown> } = await resp.json()
    return data.values || {}
  } catch {
    return {}
  }
}

// 展开/收起某 provider 的详情；展开时拉取 panel 配置
async function toggleDetail(provider: string) {
  if (!pluginState.canUse(provider)) return
  if (openDetails[provider]) {
    cleanupIframes(provider)
    openDetails[provider] = false
    return
  }
  const injections = detailInjections(provider)
  const panels: PanelView[] = []
  const frames: FrameView[] = []
  for (const inj of injections) {
    if (inj.point === 'plugin_detail.panel') {
      const raw = await loadPanelValues(provider)
      const fieldValues: Record<string, string | number | boolean> = {}
      const placeholders: Record<string, string> = {}
      for (const field of inj.fields || []) {
        const v = raw[field.key]
        if (field.type === 'bool') fieldValues[field.key] = v === true
        else if (field.type === 'int') {
          fieldValues[field.key] = typeof v === 'number' ? v : Number(v ?? field.default ?? 0)
        } else if (field.type === 'enum') {
          fieldValues[field.key] = v !== undefined && v !== null
            ? String(v)
            : (field.options?.[0] || '')
        } else if (field.type === 'secret') {
          const configured = typeof v === 'object' && v !== null && 'configured' in v && v.configured === true
          fieldValues[field.key] = ''
          placeholders[field.key] = configured ? '已配置（留空保持不变）' : (field.placeholder || '')
        } else {
          fieldValues[field.key] = (v !== undefined && v !== null)
            ? String(v)
            : ((field.default !== undefined && field.default !== null) ? String(field.default) : '')
        }
      }
      panels.push({ injection: inj, values: fieldValues, placeholders })
    } else if (inj.point === 'plugin_detail.iframe') {
      frames.push({ injection: inj, loaded: false })
    }
  }
  detailData[provider] = { panels, frames }
  openDetails[provider] = true
}

// 保存详情面板配置
async function savePanel(provider: string, panel: PanelView) {
  try {
    const resp = await fetch('/api/plugins/ui/config', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider, values: collectPanelPayload(panel.injection.fields, panel.values) }),
    })
    const data: { ok?: boolean; error?: string } = await resp.json()
    if (!resp.ok || !data.ok) throw new Error(data.error || '保存失败')
    showToast('配置已保存')
  } catch (error) {
    showToast('保存失败：' + errMessage(error))
  }
}

// 详情面板声明式动作
function runPanelAction(provider: string, panel: PanelView, action: { name: string; label: string }) {
  callDeclaredAction(provider, action.name, collectPanelPayload(panel.injection.fields, panel.values)).then(
    () => showToast('已执行：' + action.label),
    (error: unknown) => showToast('执行失败：' + errMessage(error)),
  )
}

// iframe 的 postMessage 监听器集合（用于清理）
const iframeListeners: Record<string, Array<(e: MessageEvent) => void>> = {}

// 挂载沙箱 iframe：固定 postMessage 协议 + 速率/体积限制 + 动作 allowlist
function mountIframe(provider: string, frame: FrameView, holder: HTMLElement) {
  if (!pluginState.canUse(provider)) return
  if (frame.loaded) return
  frame.loaded = true
  const injection = frame.injection
  const el = document.createElement('iframe')
  el.className = 'plugin-ui-frame'
  el.setAttribute('sandbox', 'allow-scripts')
  el.style.height = (injection.height || 360) + 'px'
  const rate = { start: Date.now(), count: 0 }
  const entry = injection.entry.split('/').map((part: string) => encodeURIComponent(part)).join('/')
  const onMessage = (event: MessageEvent) => {
    if (event.source !== el.contentWindow) return
    const data: any = event.data
    if (!data || typeof data !== 'object') return
    if (data.type === 'ready') {
      el.contentWindow?.postMessage({ type: 'init', provider }, '*')
      return
    }
    if (data.type !== 'call' || typeof data.name !== 'string') return
    const now = Date.now()
    if (now - rate.start > 1000) { rate.start = now; rate.count = 0 }
    rate.count += 1
    if (rate.count > 20) return
    let size = 0
    try { size = JSON.stringify(data).length } catch (_) { return }
    if (size > 65536) return
    callDeclaredAction(provider, data.name, data.payload || {}).then(
      (result) => el.contentWindow?.postMessage({ type: 'result', id: data.id, result }, '*'),
      (error: unknown) => el.contentWindow?.postMessage({ type: 'error', id: data.id, error: errMessage(error) }, '*'),
    )
  }
  window.addEventListener('message', onMessage)
  ;(iframeListeners[provider] = iframeListeners[provider] || []).push(onMessage)
  el.src = '/api/plugins/' + encodeURIComponent(provider) + '/ui/' + entry
  holder.appendChild(el)
}

// 收起详情时移除该 provider 的所有 iframe 监听
function cleanupIframes(provider: string) {
  const listeners = iframeListeners[provider] || []
  listeners.forEach((fn) => window.removeEventListener('message', fn))
  iframeListeners[provider] = []
}

// 刷新/销毁时清理所有 provider 的 iframe 监听
function cleanupAllIframes() {
  Object.keys(iframeListeners).forEach((provider) => cleanupIframes(provider))
}

onMounted(() => { syncPluginRows(); void loadContributions() })
onUnmounted(cleanupAllIframes)
defineExpose({ initPanel })

// 用户点击「加载自定义界面」后挂载 iframe（需显式触发）
function loadIframe(provider: string, frame: FrameView, ev: Event) {
  const btn = ev.currentTarget as HTMLElement | null
  const holder = btn?.closest('.plugin-config')?.querySelector('.plugin-ui-holder') as HTMLElement | null
  if (!holder || frame.loaded) return
  mountIframe(provider, frame, holder)
}

// 面板字段值写入（保持 [] 动态键访问，避免属性访问误判）
function setFieldValue(panel: PanelView, key: string, value: string | number | boolean) {
  panel.values[key] = value
}
</script>

<template>
  <div class="section">
    <div class="section-title">插件</div>
    <p style="font-size:11.5px;color:var(--gray-11);margin-bottom:10px;line-height:1.6">官方插件不随应用分发，可从 GitHub 仓库或本地 ZIP 导入；第三方插件仅支持本地 ZIP。可用插件在使用时按需启动独立进程。启用/禁用需保存并<b>重启应用</b>生效，本进程有效状态见各插件说明。重载会停止旧进程，下次使用时按磁盘版本启动。</p>
    <div v-if="pluginError" role="alert">{{ pluginError }} <NButton size="small" @click="initPanel">重试</NButton></div>
    <div style="display:flex;gap:8px;margin-bottom:8px;align-items:center">
      <NUpload
        v-model:file-list="installFiles"
        :show-file-list="false"
        :default-upload="false"
        accept=".zip,.omplugin"
        @change="onPluginFileChange"
      >
        <NButton size="small">选择插件安装包</NButton>
      </NUpload>
    </div>

    <div class="section-title" style="font-size:12px;margin:10px 0 6px">从 GitHub 导入</div>
    <div style="display:flex;gap:8px;margin-bottom:6px;align-items:center;flex-wrap:wrap">
      <NInput size="small" style="width:180px" placeholder="owner/repo" :value="githubRepo" @update:value="(v) => githubRepo = v" />
      <NInput size="small" style="width:180px" placeholder="留空默认匹配当前版本 tag" :value="githubRef" @update:value="(v) => githubRef = v" />
      <NSelect
        size="small"
        style="width:180px"
        filterable
        tag
        placeholder="插件 ID"
        :value="githubPlugin"
        :options="githubOptions"
        @update:value="(v) => { githubPlugin = v ? String(v) : null; githubPreview = null }"
      />
      <NButton size="small" :loading="githubBusy" @click="previewGithub">预览</NButton>
      <NButton size="small" type="primary" :loading="githubBusy" @click="importGithub">导入</NButton>
    </div>
    <div v-if="githubPreview" style="font-size:11.5px;color:var(--gray-11);margin-bottom:8px">
      预览：{{ githubPreview.id }} · {{ githubPreview.version }} · {{ githubPreview.entry }} · {{ githubPreview.ref }} · {{ githubPreview.tree_sha256.slice(0, 7) }}
    </div>

    <div v-if="!plugins.length" style="font-size:12px;color:var(--gray-11)">暂无插件</div>
    <div v-else id="plugin-list" style="display:flex;flex-direction:column;gap:6px">
      <template v-for="plugin in plugins" :key="plugin.id">
        <div class="plugin-row">
          <span class="plugin-info">
            <span class="plugin-name">{{ plugin.label }}</span>
            <span class="plugin-meta">{{ plugin.id }} · {{ metaText(plugin) }}</span>
            <span class="plugin-meta" role="status">{{ pluginStatusText(plugin) }}</span>
          </span>
          <span class="plugin-actions">
            <NButton v-if="hasDetail(plugin.id) && pluginState.canUse(plugin.id)" size="small" @click="toggleDetail(plugin.id)">{{ openDetails[plugin.id] ? '收起' : '详情' }}</NButton>
            <template v-if="plugin.available !== false">
              <template v-if="canRollback(plugin)">
                <NSelect
                  size="small"
                  class="plugin-version"
                  :value="rollbackSel[plugin.id] ?? plugin.version"
                  :options="versionOptions(plugin)"
                  @update:value="(v) => rollbackSel[plugin.id] = String(v ?? '')"
                />
                <NButton size="small" @click="rollbackPlugin(plugin.id)">切换</NButton>
              </template>
              <NButton size="small" type="error" tertiary @click="uninstallPlugin(plugin.id)">卸载</NButton>
              <NButton size="small" @click="reloadPlugin(plugin.id)">重载</NButton>
              <NCheckbox :checked="enabledState[plugin.id] === true" aria-label="启用插件" @update:checked="(v) => onToggleEnabled(plugin.id, v)" />
            </template>
            <NTag v-else size="small">未安装</NTag>
          </span>
        </div>

        <div v-if="openDetails[plugin.id]" class="plugin-detail" style="display:flex">
          <div v-for="(panel, pi) in (detailData[plugin.id]?.panels || [])" :key="'p' + pi" class="plugin-config">
            <div class="section-title">{{ panel.injection.label }}</div>
            <div class="import-injected-fields">
              <div v-for="field in panel.injection.fields" :key="field.key" class="injected-field">
                <label v-if="field.type !== 'bool'" :for="'plugin-field-' + plugin.id + '-' + pi + '-' + field.key">{{ field.label }}{{ field.required ? ' *' : '' }}</label>
                <NSelect
                  v-if="field.type === 'enum'"
                  size="small"
                  :aria-label="field.label"
                  :value="String(panel.values[field.key] ?? '')"
                  :options="enumOptions(field)"
                  @update:value="(v) => setFieldValue(panel, field.key, String(v ?? ''))"
                />
                <NCheckbox
                  v-else-if="field.type === 'bool'"
                  :checked="panel.values[field.key] === true"
                  @update:checked="(v) => setFieldValue(panel, field.key, v)"
                >{{ field.label }}</NCheckbox>
                <NInputNumber
                  v-else-if="field.type === 'int'"
                  size="small"
                  :show-button="false"
                  :input-props="{ id: 'plugin-field-' + plugin.id + '-' + pi + '-' + field.key, 'aria-label': field.label }"
                  :value="Number(panel.values[field.key] ?? 0)"
                  @update:value="(v) => setFieldValue(panel, field.key, v ?? 0)"
                />
                <NInput
                  v-else
                  size="small"
                  :type="field.type === 'secret' ? 'password' : 'text'"
                  :input-props="{ id: 'plugin-field-' + plugin.id + '-' + pi + '-' + field.key, 'aria-label': field.label }"
                  :placeholder="panel.placeholders[field.key] || field.placeholder || ''"
                  :value="String(panel.values[field.key] ?? '')"
                  @update:value="(v) => setFieldValue(panel, field.key, v)"
                />
              </div>
            </div>
            <div class="plugin-actions">
              <NButton size="small" type="primary" @click="savePanel(plugin.id, panel)">保存配置</NButton>
              <NButton v-for="action in (panel.injection.actions || [])" :key="action.name" size="small" @click="runPanelAction(plugin.id, panel, action)">{{ action.label }}</NButton>
            </div>
          </div>
          <div v-for="(frame, fi) in (detailData[plugin.id]?.frames || [])" :key="'f' + fi" class="plugin-config">
            <div class="section-title">{{ frame.injection.label || '自定义界面' }}</div>
            <NButton size="small" :disabled="frame.loaded" @click="loadIframe(plugin.id, frame, $event)">{{ frame.loaded ? '已加载' : '加载自定义界面' }}</NButton>
            <div class="plugin-ui-holder"></div>
          </div>
        </div>
      </template>
    </div>
  </div>
  <ExtensionManager />
</template>
