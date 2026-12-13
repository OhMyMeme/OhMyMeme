import { api } from '../../shared/bridge'
import { useSyncRun } from '../../../shared/useSyncRun'
import type { SettingsData } from '../../shared/generated/bridge'

// 主窗口使用已保存的同步选项。
export function useSyncOverlay(synced: () => void) {
  return useSyncRun(api, async () => {
    const settings = await api('get_settings')
    if (!settings) throw new Error('同步设置不可用')
    return settings as unknown as SettingsData
  }, synced)
}
