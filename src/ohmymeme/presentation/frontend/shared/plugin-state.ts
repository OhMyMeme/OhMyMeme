import { onMounted, onUnmounted, readonly, ref } from 'vue'

export interface PluginState {
  id: string
  label?: string
  kind?: string
  origin?: string
  official?: boolean
  versions?: string[]
  available?: boolean
  enabled?: boolean
  configured_enabled?: boolean
  effective_enabled?: boolean
  pending_restart?: boolean
  compatible?: boolean
  can_use?: boolean
  reason?: string
  missing_modules?: string[]
  version?: string
  generation?: number
}

const CHANGE_EVENT = 'ohmymeme:plugins-changed'

// 创建独立窗口状态；缺字段、未加载和查询失败均不放行业务入口。
export function createPluginState() {
  const plugins = ref<PluginState[]>([])
  const error = ref('')
  const loading = ref(false)
  const revision = ref(0)
  let pending: Promise<boolean> | null = null
  let generation = 0

  // 仅消费后端明确授权的可用状态，不把配置意图视为运行状态。
  function canUse(id: string): boolean {
    return !error.value && plugins.value.some((plugin) => plugin.id === id && plugin.can_use === true)
  }

  // 单飞查询无副作用快照；失败立即撤销旧授权，允许用户重试。
  function refresh(): Promise<boolean> {
    if (pending) return pending
    const ticket = generation
    loading.value = true
    pending = (async () => {
      try {
        const response = await fetch('/api/plugins', { credentials: 'same-origin' })
        if (!response.ok) throw new Error('HTTP ' + response.status)
        const data = await response.json()
        if (!Array.isArray(data?.plugins) || data.plugins.some((p: PluginState) => !p || typeof p.id !== 'string')) throw new Error('插件状态格式无效')
        if (ticket !== generation) return false
        plugins.value = data.plugins
        error.value = ''
        revision.value++
        return true
      } catch {
        if (ticket === generation) {
          plugins.value = []
          error.value = '插件状态加载失败，请重试'
          revision.value++
        }
        return false
      } finally {
        if (ticket === generation) { loading.value = false; pending = null }
      }
    })()
    return pending
  }

  // 变更事件使在途旧快照失效，再读取安装/配置事务后的状态。
  function invalidate(): Promise<boolean> {
    generation++
    pending = null
    plugins.value = []
    return refresh()
  }

  return { plugins: readonly(plugins), error: readonly(error), loading: readonly(loading), revision: readonly(revision), canUse, refresh, invalidate }
}

const state = createPluginState()
let consumers = 0

// 聚焦时重新获取跨窗口变更。
function refreshOnFocus() { void state.refresh() }

// 只在窗口恢复可见时查询，不轮询后台窗口。
function refreshOnVisible() { if (document.visibilityState === 'visible') void state.refresh() }

// 安装、卸载、重载、回退或保存配置后撤销旧快照。
function refreshOnChange() { void state.invalidate() }

// 同一窗口共享监听和快照，两个 WebView 的模块实例互不共享内存。
export function usePluginState() {
  onMounted(() => {
    if (consumers++ === 0) {
      window.addEventListener('focus', refreshOnFocus)
      window.addEventListener(CHANGE_EVENT, refreshOnChange)
      document.addEventListener('visibilitychange', refreshOnVisible)
      void state.refresh()
    }
  })
  onUnmounted(() => {
    if (--consumers === 0) {
      window.removeEventListener('focus', refreshOnFocus)
      window.removeEventListener(CHANGE_EVENT, refreshOnChange)
      document.removeEventListener('visibilitychange', refreshOnVisible)
    }
  })
  return state
}

// 同窗口通知由唯一监听器处理；另一窗口在可见/聚焦时重取。
export function notifyPluginStateChanged() { window.dispatchEvent(new Event(CHANGE_EVENT)) }

// 固定同步类型仅映射到对应 provider，未知类型不放行。
export function syncProvider(syncType: unknown): string {
  return typeof syncType === 'string' && ['ftp', 's3', 'r2', 'webdav'].includes(syncType) ? 'sync.' + syncType : ''
}

// 展示配置意图、本进程状态及依赖失败，避免把可用误写为 worker 已启动。
export function pluginStatusText(plugin: PluginState): string {
  const parts: string[] = []
  if (plugin.pending_restart) parts.push('待重启生效（配置：' + (plugin.configured_enabled === true ? '启用' : '禁用') + '，本进程：' + (plugin.effective_enabled === true ? '启用' : '禁用') + '）')
  if (plugin.missing_modules?.length) parts.push('缺少依赖：' + plugin.missing_modules.join('、'))
  const reasons: Record<string, string> = {
    plugin_missing: '未安装', provider_disabled: '本进程已禁用', provider_incompatible: '插件版本不兼容',
    plugin_load_failed: '插件加载失败', invalid_runtime_modules: '依赖声明无效',
    missing: '未安装', unavailable: '未安装或不可用', provider_unavailable: '插件不可用',
    disabled: '本进程已禁用', incompatible: '插件版本不兼容',
    missing_dependencies: '插件依赖不满足', missing_dependency: '插件依赖不满足',
    dependency_missing: '插件依赖不满足', dependency_unavailable: '插件依赖不可用',
    dependency_check_failed: '依赖检查失败', dependency_error: '依赖检查失败',
  }
  if (plugin.available === false) parts.push('未安装')
  else if (!plugin.can_use && plugin.reason) parts.push(reasons[plugin.reason] || '插件不可用（' + plugin.reason + '）')
  else if (plugin.compatible === false) parts.push('插件版本不兼容')
  else if (!plugin.can_use) parts.push('本进程不可用')
  else parts.push('本进程可用（按需启动）')
  return [...new Set(parts)].join('；')
}
