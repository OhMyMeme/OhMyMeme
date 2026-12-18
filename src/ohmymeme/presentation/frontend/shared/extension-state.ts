import { computed, onMounted, onUnmounted, ref } from 'vue'
import { decode, readiness, setReadiness } from './bridge/client'
import { BridgeError } from './bridge/errors'
import type { SyncPolicy } from '../main/shared/generated/bridge'

export interface ExtensionAction { id: string; execution: 'request' | 'task'; background?: boolean; [key: string]: unknown }
export interface ExtensionContribution {
  id: string; point: string; label: string
  when?: { view?: 'all' | 'uncategorized' | 'collection' | 'recent' | 'favorites'; has_selection?: boolean; selection_count_gt?: number; search_active?: boolean; plugin_enabled?: boolean }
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
export interface ConnectionTarget { plugin_id: string; service_id: string; label: string; can_use: boolean; reason: string; policy?: SyncPolicy; generation?: number }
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

export type ContributionSlot = 'imports' | 'settings' | 'menus' | 'context_menu' | 'search_provider'

// SDK 支持单一类型和联合类型，整数也满足 number。
function permitsType(type: unknown, expected: string): boolean {
  return type === expected || (Array.isArray(type) && type.includes(expected))
}

function permitsId(type: unknown): boolean {
  return permitsType(type, 'integer') || permitsType(type, 'number')
}

// 图片与分组 ID 共用 SDK 数值边界，空分组只检查类型和枚举。
function acceptsIdValue(schema: Record<string, unknown>, value: number | null): boolean {
  const { type, enum: values, minimum, maximum, exclusiveMinimum, exclusiveMaximum } = schema
  if (values !== undefined && (!Array.isArray(values) || !values.includes(value))) return false
  if (value === null) return type === undefined || permitsType(type, 'null')
  return Number.isSafeInteger(value) && (type === undefined || permitsId(type))
    && (minimum === undefined || (typeof minimum === 'number' && value >= minimum))
    && (maximum === undefined || (typeof maximum === 'number' && value <= maximum))
    && (exclusiveMinimum === undefined || (typeof exclusiveMinimum === 'number' && value > exclusiveMinimum))
    && (exclusiveMaximum === undefined || (typeof exclusiveMaximum === 'number' && value < exclusiveMaximum))
}

// 目录投影只核验类型，打开和点击菜单时按实际选图逐项核验。
function acceptsIds(schema: unknown, ids?: readonly number[]): boolean {
  if (!isObject(schema) || !permitsType(schema['type'], 'array')) return false
  const { items, minItems, maxItems, enum: values } = schema
  if (items !== undefined && (!isObject(items) || !permitsId(items['type']))) return false
  if (ids === undefined) return true
  if (minItems !== undefined && (typeof minItems !== 'number' || ids.length < minItems)) return false
  if (maxItems !== undefined && (typeof maxItems !== 'number' || ids.length > maxItems)) return false
  if (values !== undefined && (!Array.isArray(values) || !values.some(candidate =>
    Array.isArray(candidate) && candidate.length === ids.length && ids.every((id, index) => candidate[index] === id)))) return false
  return items === undefined || ids.every(id => acceptsIdValue(items, id))
}

// 目录投影先校验类型，菜单打开时再按实际分组核验必填值。
export function acceptsContextMenuArguments(schema: unknown, collectionId?: number | null, memeIds?: readonly number[]): boolean {
  if (!isObject(schema) || schema['type'] !== 'object') return false
  const { properties, required, additionalProperties } = schema
  if (required !== undefined && (!Array.isArray(required) || required.some(key => key !== 'meme_ids' && key !== 'collection_id'))) return false
  if (properties !== undefined && !isObject(properties)) return false
  const collection = properties?.['collection_id']
  const needsCollection = required?.includes('collection_id')
  if (collection === undefined) {
    if (needsCollection) return false
  } else {
    if (!isObject(collection)) return false
    const type = collection['type']
    if (type !== undefined && !permitsId(type) && !permitsType(type, 'null')) return false
    if (collectionId !== undefined && (collectionId !== null || needsCollection) && !acceptsIdValue(collection, collectionId)) return false
  }
  const ids = properties?.['meme_ids']
  if (ids !== undefined) return acceptsIds(ids, memeIds)
  return additionalProperties === undefined || additionalProperties === true || acceptsIds(additionalProperties, memeIds)
}

// 按声明注入参数，不向封闭对象增加未知字段。
export function buildContextMenuArguments(schema: unknown, memeIds: number[], collectionId: number | null): Record<string, number[] | number | null> {
  if (!isObject(schema)) return {}
  const properties = isObject(schema['properties']) ? schema['properties'] : {}
  const args: Record<string, number[] | number | null> = {}
  if (Object.hasOwn(properties, 'meme_ids') || schema['additionalProperties'] !== false) args['meme_ids'] = memeIds
  const collection = properties['collection_id']
  if (isObject(collection) && acceptsIdValue(collection, collectionId)) args['collection_id'] = collectionId
  return args
}

// 已启用插件的条件只能引用当前视图、目标选择和搜索状态。
export function matchesWhen(when: ExtensionContribution['when'], context: {
  view: NonNullable<ExtensionContribution['when']>['view']; selectionCount: number; searchActive: boolean
}): boolean {
  if (when === undefined) return true
  return isObject(when) && Object.entries(when).every(([key, value]) => {
    if (key === 'view') return value === context.view
    if (key === 'has_selection') return value === (context.selectionCount > 0)
    if (key === 'selection_count_gt') return typeof value === 'number' && Number.isInteger(value) && value >= 0 && context.selectionCount > value
    if (key === 'search_active') return value === context.searchActive
    return key === 'plugin_enabled' && value === true
  })
}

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
  const points = { imports: 'import.dialog', settings: 'settings.section', menus: 'menu.item', context_menu: 'main.context_menu', search_provider: 'main.search_provider' }
  return state.plugins.value.filter(plugin => (!pluginId || plugin.id === pluginId) && plugin.effective_enabled !== false && state.canUse(plugin)).flatMap(plugin =>
    (Array.isArray(plugin.point_projection?.points) ? plugin.point_projection.points : []).flatMap(contribution => {
      const renderer = contribution?.renderer as ContributionSlot
      if (!isObject(contribution) || !Object.hasOwn(points, renderer) || (slot && renderer !== slot)
        || contribution.point !== points[renderer] || typeof contribution.id !== 'string' || !contribution.id
        || typeof contribution.label !== 'string' || !contribution.label.trim()) return []
      const declared = plugin.descriptor?.contributes.find(item => item.id === contribution.id && item.point === contribution.point)
      const action = contribution.view ? undefined : plugin.descriptor?.actions.find(item => item.id === contribution.action && item.execution === contribution.execution)
      if (renderer === 'context_menu') {
        // 插件详情的通用入口没有图片上下文，不能用空参数启动右键动作。
        if (slot !== 'context_menu' || !declared || declared.view || declared.action !== contribution.action || !action || !acceptsContextMenuArguments(action['input_schema'])) return []
      } else if (renderer === 'search_provider') {
        if (slot !== 'search_provider' || !declared || declared.view || contribution.view
          || declared.action !== contribution.action || action?.execution !== 'task'
          || action.background === true || action['interaction'] !== 'none'
          || !isObject(action['task']) || action['task']['cancellable'] !== true
          || typeof plugin.generation !== 'number' || !Number.isSafeInteger(plugin.generation) || plugin.generation < 0) return []
      } else if (contribution.view) {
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

// 仅接受完整策略，跨 iframe 传递时不能夹带额外参数。
export function isSyncPolicy(value: unknown): value is SyncPolicy {
  if (!isObject(value) || Object.keys(value).length !== 6) return false
  const count = value['sync_threads']
  return typeof count === 'number' && Number.isInteger(count) && count >= 1 && count <= 8 &&
    ['sync_auto_fetch_index', 'sync_auto_sync', 'sync_auto_remove_local', 'sync_delete_remote', 'sync_remove_local']
      .every(key => typeof value[key] === 'boolean')
}
export function connectionKey(value: Pick<ConnectionTarget, 'plugin_id' | 'service_id'>): string {
  return JSON.stringify([value.plugin_id, value.service_id])
}

// 对象存储连接状态只消费通用 HTTP 和描述符，状态读取不执行迁移。
export function createConnectionState(extensions: ReturnType<typeof createExtensionState>) {
  const connections = ref<ConnectionTarget[]>([])
  const loading = ref(true)
  const error = ref('')
  let generation = 0
  let changing = false
  const refreshing = computed(() => loading.value || extensions.loading.value)
  const ready = computed(() => readiness.connection === 'ready' && readiness.extensions === 'ready'
    && !refreshing.value && !error.value && !extensions.error.value)
  function canUseCandidate(candidate: ConnectionTarget) {
    const plugin = extensions.plugins.value.find(row => row.id === candidate.plugin_id)
    return candidate.can_use === true && !!plugin && plugin.effective_enabled !== false && extensions.canUse(plugin)
      && plugin.descriptor?.services?.some(service => service.id === candidate.service_id && service.protocol === 'object-store' && service.version === 1) === true
  }
  const targets = computed(() => ready.value ? connections.value.filter(canUseCandidate) : [])
  const canUse = computed(() => targets.value.length > 0)
  const failure = computed(() => error.value || extensions.error.value)
  function revoke() { loading.value = true; error.value = ''; setReadiness('connection', 'loading'); return ++generation }
  async function loadConnections() {
    const current = revoke()
    try {
      const data = await extensionRequest('/connections')
      if (!Array.isArray(data['connections'])
        || !data['connections'].every((row: unknown) => isObject(row) && typeof row['plugin_id'] === 'string' && !!row['plugin_id']
          && typeof row['service_id'] === 'string' && !!row['service_id'] && typeof row['label'] === 'string'
          && (row['policy'] === undefined || isSyncPolicy(row['policy']))
          && (row['generation'] === undefined || Number.isSafeInteger(row['generation']))
          && typeof row['can_use'] === 'boolean' && typeof row['reason'] === 'string')) throw new Error('连接状态无效')
      if (current === generation) {
        connections.value = data['connections'].map(({ plugin_id, service_id, label, can_use, reason, policy, generation }) => ({
          plugin_id, service_id, label, can_use, reason, policy, generation,
        }))
        setReadiness('connection', 'ready')
      }
    } catch (e) {
      if (current === generation) { connections.value = []; error.value = e instanceof Error ? e.message : String(e); setReadiness('connection', 'error') }
    } finally { if (current === generation) loading.value = false }
  }
  async function refresh() { if (!changing) await loadConnections() }
  async function refreshAll() { if (!changing) await Promise.all([extensions.refresh(), loadConnections()]) }
  async function migrate() {
    if (changing) return false
    changing = true
    const current = revoke()
    try {
      const data = await extensionRequest('/connections/migrate', {})
      if (data['ok'] !== true) throw new Error('无法迁移旧连接')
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
  return { connections, targets, loading, refreshing, ready, error, failure, canUse, refresh, refreshAll, migrate }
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
