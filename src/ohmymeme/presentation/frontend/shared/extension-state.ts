import { computed, onMounted, onUnmounted, ref } from 'vue'
import { decode, readiness, setReadiness } from './bridge/client'
import { BridgeError } from './bridge/errors'

export interface ExtensionAction { id: string; execution: 'request' | 'task'; background?: boolean; [key: string]: unknown }
export interface ExtensionContribution {
  id: string; point: string; label: string
  view?: { kind: 'iframe'; entry: string; assets_root: string }; actions?: string[]; action?: string
}
export interface ProjectedContribution extends ExtensionContribution { renderer: string; execution?: 'request' | 'task'; order?: number }
export interface ExtensionPlugin {
  id: string; label?: string; version?: string; schema_version: number
  can_use: boolean; reason?: string; runtime_health?: unknown
  configured_enabled?: boolean; effective_enabled?: boolean; pending_restart?: boolean
  source?: { kind?: string; repository_url?: string; repository_id?: string; repo?: string } | null
  active?: string; generation?: string | number; available?: boolean; environment_compatible?: boolean
  point_projection?: { points: ProjectedContribution[]; diagnostics: { id: string | null; point: string | null; reason: string }[] }
  descriptor?: { settings?: { schema: Record<string, unknown> }; actions: ExtensionAction[]; contributes: ExtensionContribution[]; services?: ExtensionService[] }
}
export interface ExtensionService { id: string; protocol: string; version: number; open_schema?: Record<string, unknown> }
export interface ConnectionReference { plugin_id: string; service_id: string; arguments: Record<string, unknown> }
export type ConnectionSelection = ConnectionReference | Record<string, never> | null
export interface ConnectionTarget { plugin_id: string; service_id: string; label: string; can_use: boolean; reason: string }
export interface ConnectionCandidate extends ConnectionTarget { enabled: boolean }
export const extensionChangeEvent = 'ohmymeme:extensions-changed'

// 校验 JSON 对象，拒绝数组与空值。
export function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

// HTTP 与桌面桥接使用同一信封解码，拒绝旧原始响应。
export async function decodeExtensionResponse(response: Response): Promise<Record<string, unknown>> {
  const data = decode<unknown>(await response.json())
  if (!response.ok || !isObject(data)) throw new BridgeError('contract_violation', '扩展响应格式错误', false)
  return data
}

export async function extensionRequest(path = '', body?: unknown, method?: string, signal?: AbortSignal): Promise<Record<string, unknown>> {
  const response = await fetch('/api/extensions' + path, {
    credentials: 'same-origin', method: method || (body === undefined ? 'GET' : 'POST'),
    ...(signal ? { signal } : {}),
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  return decodeExtensionResponse(response)
}

// 插件身份按路径段编码，不使用品牌或已知 ID 映射。
export function extensionPath(id: string): string { return '/' + encodeURIComponent(id) }

// 描述符只接受安全相对入口及已声明的动作。
function validPlugin(value: unknown): value is ExtensionPlugin {
  if (!isObject(value) || typeof value['id'] !== 'string' || !value['id'] || typeof value['can_use'] !== 'boolean' || typeof value['schema_version'] !== 'number') return false
  if (value['schema_version'] !== 3 || !value['can_use']) return true
  const d = value['descriptor']
  if (!isObject(d) || !Array.isArray(d['actions']) || !Array.isArray(d['contributes'])) return false
  if (d['services'] !== undefined && (!Array.isArray(d['services']) || !d['services'].every((service: unknown) =>
    isObject(service) && typeof service['id'] === 'string' && !!service['id']
    && typeof service['protocol'] === 'string' && Number.isInteger(service['version'])))) return false
  if (!d['actions'].every((a: unknown) => isObject(a) && typeof a['id'] === 'string'
    && (a['execution'] === 'request' || a['execution'] === 'task')
    && (a['background'] === undefined || (a['execution'] === 'task' && typeof a['background'] === 'boolean')))) return false
  const actions = new Set(d['actions'].map((a: Record<string, unknown>) => a['id']))
  return d['contributes'].every((c: unknown) => {
    if (!isObject(c) || typeof c['id'] !== 'string' || typeof c['label'] !== 'string' || typeof c['point'] !== 'string') return false
    if (c['view'] === undefined) return typeof c['action'] === 'string' && actions.has(c['action'])
    return isObject(c['view']) && c['view']['kind'] === 'iframe'
      && typeof c['view']['entry'] === 'string' && c['view']['entry'].split('/').every((p: string) => /^[a-zA-Z0-9_.-]+$/.test(p) && p !== '.' && p !== '..')
      && typeof c['view']['assets_root'] === 'string' && c['view']['entry'].startsWith(c['view']['assets_root'] + '/')
      && Array.isArray(c['actions']) && c['actions'].every((a: unknown) => typeof a === 'string' && actions.has(a))
  })
}

// 只比较执行资格与描述符；健康、配置意图和显示 metadata 不撤销现有会话。
function authority(plugin: ExtensionPlugin): string {
  return JSON.stringify({ id: plugin.id, schema_version: plugin.schema_version, version: plugin.version,
    active: plugin.active, generation: plugin.generation, effective_enabled: plugin.effective_enabled,
    can_use: plugin.can_use, available: plugin.available, environment_compatible: plugin.environment_compatible,
    descriptor: plugin.descriptor, point_projection: plugin.point_projection }, (_key, value: unknown) => isObject(value)
    ? Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]])) : value)
}

// 只读刷新临时 fail-closed；只有 authority 变化/失败或显式事务才撤销 Frame。
export function createExtensionState() {
  const plugins = ref<ExtensionPlugin[]>([])
  const loading = ref(false)
  const error = ref('')
  const revision = ref(0)
  let generation = 0
  let pending: Promise<void> | null = null
  let wakePending: (() => void) | null = null
  const mutations = new Set<symbol>()
  // 磁盘/配置变更开始时即撤销会话，不等事务 HTTP 返回。
  function revoke() {
    ++generation
    wakePending?.()
    wakePending = null
    pending = null
    loading.value = true
    setReadiness('extensions', 'loading')
    error.value = ''
    revision.value++
    return generation
  }
  function refresh() {
    if (mutations.size) return Promise.resolve()
    const current = ++generation
    wakePending?.()
    loading.value = true
    setReadiness('extensions', 'loading')
    error.value = ''
    let complete!: () => void
    pending = new Promise<void>(resolve => { complete = resolve })
    wakePending = complete
    return (async () => {
      try {
        const data = await extensionRequest()
        if (data['api_version'] !== 3 || !Array.isArray(data['plugins']) || !data['plugins'].every(validPlugin)
          || new Set(data['plugins'].map(row => row.id)).size !== data['plugins'].length) throw new Error('扩展描述符无效')
        if (current !== generation) return
        const previous = new Map(plugins.value.map(plugin => [plugin.id, plugin]))
        let changed = plugins.value.length !== data['plugins'].length
        plugins.value = data['plugins'].map(row => {
          const existing = previous.get(row.id)
          if (!existing || authority(existing) !== authority(row)) { changed = true; return row }
          // 保留同 authority 的对象身份，canUse 的 includes 和活动 Frame 都继续有效。
          for (const key of Object.keys(existing)) if (!(key in row)) delete (existing as unknown as Record<string, unknown>)[key]
          return Object.assign(existing, row)
        })
        if (changed) revision.value++
        setReadiness('extensions', 'ready')
      } catch (e) {
        if (current === generation) {
          plugins.value = []
          error.value = e instanceof Error ? e.message : String(e)
          revision.value++
          setReadiness('extensions', 'error')
        }
      } finally {
        if (current === generation) { loading.value = false; pending = null; wakePending = null }
        complete()
      }
    })()
  }
  function beginMutation() {
    const token = Symbol()
    mutations.add(token)
    revoke()
    return () => mutations.delete(token) && mutations.size === 0
  }
  // 等待最新只读刷新；被新刷新取代时继续等待，显式 revoke 无 pending 时立即返回。
  async function waitForRefresh() {
    while (pending) await pending
  }
  function canUse(plugin: ExtensionPlugin) { return readiness.extensions === 'ready' && !loading.value && !error.value && plugins.value.includes(plugin) && plugin.schema_version === 3 && plugin.can_use === true }
  return { plugins, loading, error, revision, refresh, revoke, beginMutation, waitForRefresh, canUse }
}

const state = createExtensionState()
let consumers = 0
// 同窗事务事件、跨窗聚焦/可见时重取，无后台状态轮询。
function refreshState() { void state.refresh() }
function changedState() { state.revoke(); refreshState() }
function visibleState() { if (document.visibilityState === 'visible') refreshState() }
export function useExtensionState() {
  onMounted(() => {
    if (consumers++ !== 0) return
    window.addEventListener(extensionChangeEvent, changedState)
    window.addEventListener('focus', refreshState)
    document.addEventListener('visibilitychange', visibleState)
    refreshState()
  })
  onUnmounted(() => {
    if (--consumers !== 0) return
    window.removeEventListener(extensionChangeEvent, changedState)
    window.removeEventListener('focus', refreshState)
    document.removeEventListener('visibilitychange', visibleState)
  })
  return state
}

// 变更成功后撤销旧会话并刷新所有同窗消费者。
export function notifyExtensionsChanged() { window.dispatchEvent(new Event(extensionChangeEvent)) }

export type ContributionSlot = 'imports' | 'settings' | 'menus'

// 宿主已校验 schema 结构。仅检查 SDK3 对空对象实际应用的约束，默认值不会补入参数。
function acceptsEmptyArguments(schema: unknown): boolean {
  if (!isObject(schema)) return false
  const { type, required, minProperties, enum: values } = schema
  return (type === undefined || type === 'object' || (Array.isArray(type) && type.includes('object')))
    && (required === undefined || (Array.isArray(required) && required.length === 0))
    && (minProperties === undefined || minProperties === 0)
    && (values === undefined || (Array.isArray(values) && values.some(value => isObject(value) && Object.keys(value).length === 0)))
}

export function extensionRows(state: ReturnType<typeof createExtensionState>, slot?: ContributionSlot, pluginId?: string) {
  const points = { imports: 'import.dialog', settings: 'settings.section', menus: 'menu.item' }
  return state.plugins.value.filter(plugin => (!pluginId || plugin.id === pluginId) && plugin.effective_enabled !== false && state.canUse(plugin)).flatMap(plugin =>
    (Array.isArray(plugin.point_projection?.points) ? plugin.point_projection.points : []).flatMap(contribution => {
      const renderer = contribution?.renderer as ContributionSlot
      if (!isObject(contribution) || !Object.hasOwn(points, renderer) || (slot && renderer !== slot)
        || contribution.point !== points[renderer] || typeof contribution.id !== 'string' || !contribution.id
        || typeof contribution.label !== 'string' || !contribution.label.trim()) return []
      const declared = plugin.descriptor?.contributes.find(item => item.id === contribution.id && item.point === contribution.point)
      const action = contribution.view ? undefined : plugin.descriptor?.actions.find(item => item.id === contribution.action && item.execution === contribution.execution)
      if (contribution.view) {
        if (!declared?.view || contribution.view.kind !== 'iframe' || declared.view.entry !== contribution.view.entry
          || declared.view.assets_root !== contribution.view.assets_root || !Array.isArray(contribution.actions)
          || !contribution.actions.every(id => declared.actions?.includes(id) && plugin.descriptor?.actions.some(item => item.id === id))) return []
      } else if (renderer !== 'menus' || declared?.view || declared?.action !== contribution.action || !action || !acceptsEmptyArguments(action['input_schema'])) return []
      return [{ key: `extension:${JSON.stringify([plugin.id, contribution.id])}`, plugin, contribution, action }]
    })).sort((a, b) => (a.contribution.order ?? 0) - (b.contribution.order ?? 0) || a.key.localeCompare(b.key))
}

// 管理页保留 SDK1 和 runtime 缺失的可诊断状态。
export function extensionStatus(plugin: ExtensionPlugin): string {
  if (plugin.schema_version !== 3) return 'upgrade_required：需要升级为 SDK 3'
  if (plugin.pending_restart) return (plugin.configured_enabled ? '启用' : '禁用') + '设置已保存，重启后生效'
  if (plugin.effective_enabled === false || plugin.reason === 'provider_disabled') return '已禁用'
  if (plugin.reason === 'runtime_missing' || plugin.runtime_health === 'runtime_missing') return 'runtime_missing：运行时未安装'
  return plugin.can_use ? '可用' : String(plugin.reason || '不可用')
}

// 空对象是明确停用，null 是尚未配置；不解释任何协议别名。
export function isConnectionSelection(value: unknown): value is ConnectionSelection {
  return value === null || (isObject(value) && (Object.keys(value).length === 0 || (
    Object.keys(value).length === 3 && typeof value['plugin_id'] === 'string' && !!value['plugin_id']
    && typeof value['service_id'] === 'string' && !!value['service_id'] && isObject(value['arguments'])
  )))
}
export function connectionReference(value: ConnectionSelection): ConnectionReference | null {
  return isObject(value) && 'plugin_id' in value ? value as unknown as ConnectionReference : null
}
export function connectionKey(value: Pick<ConnectionReference, 'plugin_id' | 'service_id'>): string {
  return JSON.stringify([value.plugin_id, value.service_id])
}

// 对象存储连接状态只消费通用 HTTP 和描述符，状态读取不执行迁移。
export function createConnectionState(extensions: ReturnType<typeof createExtensionState>) {
  const connections = ref<ConnectionCandidate[]>([])
  const selected = ref<ConnectionSelection>(null)
  const loading = ref(true)
  const error = ref('')
  let generation = 0
  let changing = false
  const reference = computed(() => connectionReference(selected.value))
  const refreshing = computed(() => loading.value || extensions.loading.value)
  const ready = computed(() => readiness.connection === 'ready' && readiness.extensions === 'ready'
    && !refreshing.value && !error.value && !extensions.error.value)
  function canUseCandidate(candidate: ConnectionCandidate) {
    const plugin = extensions.plugins.value.find(row => row.id === candidate.plugin_id)
    return candidate.can_use === true && !!plugin && extensions.canUse(plugin)
      && plugin.descriptor?.services?.some(service => service.id === candidate.service_id && service.protocol === 'object-store' && service.version === 1) === true
  }
  const targets = computed<ConnectionTarget[]>(() => ready.value ? connections.value
    .filter(candidate => candidate.enabled && canUseCandidate(candidate))
    .map(({ plugin_id, service_id, label, can_use, reason }) => ({ plugin_id, service_id, label, can_use, reason })) : [])
  const canUse = computed(() => {
    const current = reference.value
    return !!current && targets.value.some(candidate => connectionKey(candidate) === connectionKey(current))
  })
  const reason = computed(() => {
    if (error.value) return error.value
    if (refreshing.value) return '连接状态加载中'
    if (extensions.error.value) return extensions.error.value
    if (!reference.value) return selected.value === null ? '尚未配置连接' : '无连接'
    if (canUse.value) return ''
    const candidate = connections.value.find(row => row.plugin_id === reference.value?.plugin_id && row.service_id === reference.value?.service_id)
    return candidate?.reason || '所选对象存储服务不可用'
  })
  const failure = computed(() => error.value || extensions.error.value)
  function revoke() { loading.value = true; error.value = ''; setReadiness('connection', 'loading'); return ++generation }
  async function loadConnections() {
    const current = revoke()
    try {
      const data = await extensionRequest('/connections')
      if (!Array.isArray(data['connections']) || !isConnectionSelection(data['selected'])
        || !data['connections'].every((row: unknown) => isObject(row) && typeof row['plugin_id'] === 'string' && !!row['plugin_id']
          && typeof row['service_id'] === 'string' && !!row['service_id'] && typeof row['label'] === 'string'
          && typeof row['can_use'] === 'boolean' && typeof row['reason'] === 'string'
          && (row['enabled'] === undefined || typeof row['enabled'] === 'boolean'))) throw new Error('连接状态无效')
      if (current === generation) {
        const defaultConnection = connectionReference(data['selected'])
        const defaultKey = defaultConnection && connectionKey(defaultConnection)
        connections.value = data['connections'].map(({ plugin_id, service_id, label, can_use, reason, enabled }) => ({
          plugin_id, service_id, label, can_use, reason,
          enabled: enabled ?? (connectionKey({ plugin_id, service_id }) === defaultKey),
        }))
        selected.value = data['selected']
        setReadiness('connection', 'ready')
      }
    } catch (e) {
      if (current === generation) { connections.value = []; error.value = e instanceof Error ? e.message : String(e); setReadiness('connection', 'error') }
    } finally { if (current === generation) loading.value = false }
  }
  async function refresh() { if (!changing) await loadConnections() }
  async function refreshAll() { if (!changing) await Promise.all([extensions.refresh(), loadConnections()]) }
  async function change(path: string, body: unknown) {
    if (changing) return false
    changing = true
    const current = revoke()
    try {
      const data = await extensionRequest(path, body)
      if (data['ok'] !== true || !isConnectionSelection(data['selected'])) throw new Error('连接选择无效')
      selected.value = data['selected']
      await Promise.all([extensions.refresh(), loadConnections()])
      await extensions.waitForRefresh()
      return ready.value
    } catch (e) {
      if (current === generation) { error.value = e instanceof Error ? e.message : String(e); loading.value = false; setReadiness('connection', 'error') }
      return false
    } finally {
      changing = false
    }
  }
  async function select(connection: Exclude<ConnectionSelection, null>) {
    if (!ready.value || connection === null || !isConnectionSelection(connection)) return false
    const candidate = connectionReference(connection)
    if (candidate && !targets.value.some(row => connectionKey(row) === connectionKey(candidate))) return false
    return change('/connections', { connection })
  }
  // 不可用的连接仍可关闭。开启前以最新目录复核精确服务身份。
  async function toggle(candidate: Pick<ConnectionCandidate, 'plugin_id' | 'service_id'>, enabled: boolean) {
    if (!ready.value) return false
    const row = connections.value.find(item => connectionKey(item) === connectionKey(candidate))
    if (!row || row.enabled === enabled || (enabled && !canUseCandidate(row))) return false
    return change('/connections/toggle', { plugin_id: row.plugin_id, service_id: row.service_id, enabled })
  }
  async function migrate() { return change('/connections/migrate', {}) }
  return { connections, selected, reference, targets, loading, refreshing, ready, error, failure, reason, canUse, canUseCandidate, refresh, refreshAll, select, toggle, migrate }
}

const connectionState = createConnectionState(state)
let connectionConsumers = 0
// 与扩展变更/跨窗聚焦同步，永不进行连接状态高频轮询。
function refreshConnections() { void connectionState.refresh() }
function visibleConnections() { if (document.visibilityState === 'visible') refreshConnections() }
export function useConnectionState() {
  useExtensionState()
  onMounted(() => {
    if (connectionConsumers++ !== 0) return
    window.addEventListener(extensionChangeEvent, refreshConnections)
    window.addEventListener('focus', refreshConnections)
    document.addEventListener('visibilitychange', visibleConnections)
    refreshConnections()
  })
  onUnmounted(() => {
    if (--connectionConsumers !== 0) return
    window.removeEventListener(extensionChangeEvent, refreshConnections)
    window.removeEventListener('focus', refreshConnections)
    document.removeEventListener('visibilitychange', visibleConnections)
  })
  return connectionState
}
