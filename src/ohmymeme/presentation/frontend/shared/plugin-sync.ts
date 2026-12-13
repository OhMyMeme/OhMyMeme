import { inject, shallowRef, type InjectionKey } from 'vue'
import { api } from '../main/shared/bridge'
import type { SyncPolicy } from '../main/shared/generated/bridge'
import { connectionKey, extensionRequest, isObject, isSyncPolicy, type ExtensionPlugin, type useConnectionState } from './extension-state'
import type { useSyncRun } from './useSyncRun'

export const pluginSyncKey: InjectionKey<{
  connections: ReturnType<typeof useConnectionState>
  run: ReturnType<typeof useSyncRun>
}> = Symbol('pluginSync')

// 策略摘要由宿主生成，插件无法自行确认自动下载或删除。
function summary(policy: SyncPolicy) {
  const options = [
    policy.sync_auto_fetch_index && '启动时获取远端索引',
    policy.sync_auto_sync && '启动时自动下载',
    policy.sync_auto_sync && policy.sync_auto_remove_local && '自动下载时删除本地独有文件（仅单目标）',
    policy.sync_delete_remote && '手动上传时删除远端独有文件',
    policy.sync_remove_local && '手动下载时删除本地独有文件',
  ].filter(Boolean)
  return [`传输并发数 ${policy.sync_threads}`, ...options, '未列出的选项将关闭。'].join('\n')
}

// 仅处理已初始化的设置页会话。目标始终由宿主目录解析。
export function usePluginSync() {
  const host = inject(pluginSyncKey, null)
  const prompt = shallowRef<{ title: string; target: string; detail: string; files?: string[] } | null>(null)
  let resolve: ((accepted: boolean) => void) | undefined
  let pending = false
  let transferring = false

  function answer(accepted: boolean) {
    prompt.value = null
    resolve?.(accepted)
    resolve = undefined
  }

  function close() {
    answer(false)
    if (transferring) host?.run.confirm(false)
  }

  function services(plugin: ExtensionPlugin) {
    if (!host) return []
    return plugin.descriptor?.services?.filter(s => s.protocol === 'object-store' && s.version === 1).map(s => ({
      service_id: s.id,
      policy: host.connections.targets.value.find(row => row.plugin_id === plugin.id && row.service_id === s.id && row.generation === plugin.generation)?.policy,
    })) ?? []
  }

  async function request(plugin: ExtensionPlugin, data: Record<string, unknown>, owns: () => boolean) {
    const operation = data['operation']
    const service = data['service_id']
    if (!host || pending || !owns() || !services(plugin).some(row => row.service_id === service)) throw new Error('sync_unavailable')
    const { connections, run } = host
    pending = true
    try {
      if (operation === 'read') await connections.refresh()
      const current = () => connections.targets.value.find(row => row.plugin_id === plugin.id && row.service_id === service && row.generation === plugin.generation)
      const row = current()
      if (!owns() || !row?.policy || typeof row.generation !== 'number') throw new Error('sync_unavailable')
      const key = connectionKey(row)
      const target = `${row.label}（${plugin.id} / ${row.service_id}）`
      const valid = () => owns() && !!current()
      const approve = async (question: NonNullable<typeof prompt.value>) => {
        if (!valid()) return false
        const accepted = await new Promise<boolean>(done => { resolve = done; prompt.value = question })
        return accepted && valid()
      }
      const cancelled = { message: '已取消操作' }
      if (operation === 'read') return { policy: row.policy }
      if (operation === 'save') {
        const policy = data['policy']
        if (!isSyncPolicy(policy)) throw new Error('invalid_policy')
        if (!await approve({ title: '保存同步策略', target, detail: summary(policy) })) return { ...cancelled, policy: row.policy }
        const result = await extensionRequest('/connections/policy', {
          plugin_id: plugin.id, service_id: service, expected_generation: row.generation, policy,
        })
        if (result['ok'] !== true || !isSyncPolicy(result['policy'])) throw new Error('invalid_policy')
        await connections.refresh()
        return { policy: result['policy'], message: '同步策略已保存' }
      }
      if (run.busy.value) throw new Error('sync_busy')
      if (operation === 'push' || operation === 'pull') {
        transferring = true
        const message = await run.start(operation, [row], valid)
        return { message: message || '请重新检查同步目标' }
      }
      if (operation === 'compare') {
        const result = await api('check_sync_status', key)
        if (!isObject(result) || result['ok'] !== true) throw new Error('compare_failed')
        return { message: `本地 ${result['local_count']} 个，远端 ${result['remote_count']} 个。仅本地 ${result['local_extra'] ?? 0} 个，仅远端 ${result['local_missing'] ?? 0} 个。` }
      }
      if (operation !== 'cleanup') throw new Error('invalid_operation')
      const scan = await api('get_remote_orphans', false, null, key)
      if (!isObject(scan) || !Array.isArray(scan['orphans']) || !scan['orphans'].every(file => typeof file === 'string') ||
        typeof scan['approval'] !== 'string' || !scan['approval']) throw new Error('scan_failed')
      const files = scan['orphans']
      if (!files.length) return { message: '没有发现远端孤儿文件' }
      if (!await approve({ title: '清理远端孤儿文件', target, files, detail: `将删除以下 ${files.length} 个未被远端索引引用的文件。` })) return cancelled
      const result = await api('get_remote_orphans', true, scan['approval'], key)
      if (!isObject(result) || typeof result['removed'] !== 'number') throw new Error('cleanup_failed')
      return { message: `已删除 ${result['removed']} 个，失败 ${result['failed'] ?? 0} 个。${result['error'] ? '请重新扫描。' : ''}` }
    } finally {
      pending = false
      transferring = false
    }
  }
  return { services, request, prompt, answer, close }
}
