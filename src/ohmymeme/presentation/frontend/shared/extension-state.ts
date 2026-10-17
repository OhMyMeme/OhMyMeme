import { onMounted, onUnmounted, ref } from 'vue'

export interface ExtensionAction { id: string; execution: 'request' | 'task'; [key: string]: unknown }
export interface ExtensionContribution {
  id: string; slot: 'imports' | 'settings' | 'menus'; label: string
  view: { kind: 'iframe'; entry: string }; actions: string[]
}
export interface ExtensionPlugin {
  id: string; label?: string; version?: string; schema_version: number
  can_use: boolean; reason?: string; runtime_health?: unknown
  configured_enabled?: boolean; effective_enabled?: boolean; pending_restart?: boolean
  descriptor?: { settings?: { schema: Record<string, unknown> }; actions: ExtensionAction[]; contributes: ExtensionContribution[] }
}
export const extensionChangeEvent = 'ohmymeme:extensions-changed'

// 校验 JSON 对象，拒绝数组与空值。
export function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

// 通用 v2 HTTP 边界，不触发任何旧 provider 路由。
export async function extensionRequest(path = '', body?: unknown, method?: string): Promise<Record<string, unknown>> {
  const response = await fetch('/api/extensions' + path, {
    credentials: 'same-origin', method: method || (body === undefined ? 'GET' : 'POST'),
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  const data: unknown = await response.json()
  if (!response.ok || !isObject(data) || (path ? data['ok'] !== true : data['ok'] === false)) throw new Error(isObject(data) ? String(data['error'] || response.status) : '响应格式错误')
  return data
}

// 插件身份按路径段编码，不使用品牌或已知 ID 映射。
export function extensionPath(id: string): string { return '/' + encodeURIComponent(id) }

// 描述符只接受安全相对入口及已声明的动作。
function validPlugin(value: unknown): value is ExtensionPlugin {
  if (!isObject(value) || typeof value['id'] !== 'string' || !value['id'] || typeof value['can_use'] !== 'boolean' || typeof value['schema_version'] !== 'number') return false
  if (value['schema_version'] !== 2 || !value['can_use']) return true
  const d = value['descriptor']
  if (!isObject(d) || !Array.isArray(d['actions']) || !Array.isArray(d['contributes'])) return false
  if (!d['actions'].every((a: unknown) => isObject(a) && typeof a['id'] === 'string' && (a['execution'] === 'request' || a['execution'] === 'task'))) return false
  const actions = new Set(d['actions'].map((a: Record<string, unknown>) => a['id']))
  return d['contributes'].every((c: unknown) => isObject(c) && typeof c['id'] === 'string' && typeof c['label'] === 'string'
    && (c['slot'] === 'imports' || c['slot'] === 'settings' || c['slot'] === 'menus') && isObject(c['view']) && c['view']['kind'] === 'iframe'
    && typeof c['view']['entry'] === 'string' && c['view']['entry'].split('/').every((p: string) => /^[a-zA-Z0-9_.-]+$/.test(p) && p !== '.' && p !== '..')
    && Array.isArray(c['actions']) && c['actions'].every((a: unknown) => typeof a === 'string' && actions.has(a)))
}

// 每次刷新先撤销使用权限，代次隔离旧 HTTP 回复。
export function createExtensionState() {
  const plugins = ref<ExtensionPlugin[]>([])
  const loading = ref(false)
  const error = ref('')
  const revision = ref(0)
  let generation = 0
  // 磁盘/配置变更开始时即撤销会话，不等事务 HTTP 返回。
  function revoke() {
    loading.value = true
    error.value = ''
    revision.value++
    return ++generation
  }
  async function refresh() {
    const current = revoke()
    try {
      const data = await extensionRequest()
      if (data['api_version'] !== 2 || !Array.isArray(data['plugins']) || !data['plugins'].every(validPlugin)) throw new Error('扩展描述符无效')
      if (current === generation) plugins.value = data['plugins']
    } catch (e) {
      if (current === generation) { plugins.value = []; error.value = e instanceof Error ? e.message : String(e) }
    } finally { if (current === generation) loading.value = false }
  }
  function canUse(plugin: ExtensionPlugin) { return !loading.value && !error.value && plugins.value.includes(plugin) && plugin.schema_version === 2 && plugin.can_use === true }
  return { plugins, loading, error, revision, refresh, revoke, canUse }
}

const state = createExtensionState()
let consumers = 0
// 同窗事务事件、跨窗聚焦/可见时重取，无后台状态轮询。
function refreshState() { void state.refresh() }
function visibleState() { if (document.visibilityState === 'visible') refreshState() }
export function useExtensionState() {
  onMounted(() => {
    if (consumers++ !== 0) return
    window.addEventListener(extensionChangeEvent, refreshState)
    window.addEventListener('focus', refreshState)
    document.addEventListener('visibilitychange', visibleState)
    refreshState()
  })
  onUnmounted(() => {
    if (--consumers !== 0) return
    window.removeEventListener(extensionChangeEvent, refreshState)
    window.removeEventListener('focus', refreshState)
    document.removeEventListener('visibilitychange', visibleState)
  })
  return state
}

// 变更成功后撤销旧会话并刷新所有同窗消费者。
export function notifyExtensionsChanged() { window.dispatchEvent(new Event(extensionChangeEvent)) }

// 管理页保留 SDK1 和 runtime 缺失的可诊断状态。
export function extensionStatus(plugin: ExtensionPlugin): string {
  if (plugin.schema_version !== 2) return 'upgrade_required：需要升级为 SDK 2'
  if (plugin.pending_restart) return (plugin.configured_enabled ? '启用' : '禁用') + '设置已保存，重启后生效'
  if (plugin.reason === 'runtime_missing' || plugin.runtime_health === 'runtime_missing') return 'runtime_missing：运行时未安装'
  return plugin.can_use ? '可用' : String(plugin.reason || '不可用')
}
