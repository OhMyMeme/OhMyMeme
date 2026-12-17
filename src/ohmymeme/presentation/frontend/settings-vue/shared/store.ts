import { reactive, ref } from 'vue'
import type { MessageApi } from 'naive-ui'
import type { SettingsData, SettingsPatch } from '../../main/shared/generated/bridge'
import { api, bridgeReady } from './bridge'
import { setReadiness } from '../../shared/bridge/client'
import { notifyExtensionsChanged } from '../../shared/extension-state'

// 可编辑设置表单：以生成的 SettingsData 为唯一键集合，允许空值以便编辑期过渡
// （不是 Record<string, any>，避免 TS4111 与拼写漂移）
export type SettingsForm = { [K in keyof SettingsData]?: SettingsData[K] | null }

// 设置窗口共享状态只包含公共设置和当前导航。
export const settings = reactive<SettingsForm>({})
export const activeGroup = ref('base')
export const dirty = ref(false)
let draftRevision = 0

// 关闭弹层或继续编辑时，之前发起的请求不能更新当前草稿。
export function invalidateSettingsDraft() {
  draftRevision++
}

export function markDirty() {
  invalidateSettingsDraft()
  dirty.value = true
}

// 应用内消息 API：由弹层在 NMessageProvider 内注册后供全局调用
let messageApi: MessageApi | null = null
export function registerMessage(api: MessageApi) {
  messageApi = api
  return () => { if (messageApi === api) messageApi = null }
}

// 全局提示：走 Naive NMessage，无注册时静默降级
export function showToast(msg: string) { messageApi?.info(msg, { duration: 1600 }) }

// 任意输入转整数（端口等数值字段统一落到 number，避免表单字符串泄漏到载荷）
export function toInt(value: unknown, fallback: number): number {
  const parsed = Number.parseInt(String(value ?? ''), 10)
  return Number.isFinite(parsed) ? parsed : fallback
}

// 用后端返回的完整设置替换响应式状态（先清空旧键，避免残留）
function replaceSettings(data: SettingsData): void {
  for (const key of Object.keys(settings) as (keyof SettingsForm)[]) delete settings[key]
  Object.assign(settings, data)
}

// 组装 save_settings 载荷：从响应式表单读取（而非扫 DOM），键与原实现逐一对齐
export async function save(): Promise<void> {
  if (!bridgeReady()) { showToast('无法连接应用后端'); return }
  const revision = draftRevision
  const s = settings
  const patch: SettingsPatch = {
    hotkey: s.hotkey || 'Ctrl+Alt+N',
    floating_position: s.floating_position ?? null,
    floating_action: s.floating_action ?? null,
    floating_default: s.floating_default ?? null,
    floating_hide_outside: s.floating_hide_outside ?? null,
    disable_auto_hide: s.disable_auto_hide ?? null,
    floating_remember_group: s.floating_remember_group ?? null,
    floating_remember_size: s.floating_remember_size ?? null,
    floating_topmost: s.floating_topmost ?? null,
    floating_size: s.floating_size ?? null,
    floating_opacity: s.floating_opacity ?? null,
    floating_bar: s.floating_bar ?? null,
    floating_preview: s.floating_preview ?? null,
    floating_delay: s.floating_delay ?? null,
    floating_animation: s.floating_animation ?? null,
    auto_play_gif: s.auto_play_gif !== false,
    hover_to_play: s.hover_to_play === true,
    copy_resize_mode: toInt(s.copy_resize_mode, 1),
    auto_start: s.auto_start === true,
    silent_start: s.silent_start === true,
    show_uncategorized: s.show_uncategorized !== false,
    record_recent_use: s.record_recent_use !== false,
    show_startup_animation: s.show_startup_animation !== false,
    show_upload_progress: s.show_upload_progress !== false,
    show_upload_done: s.show_upload_done !== false,
    show_download_progress: s.show_download_progress !== false,
    show_download_done: s.show_download_done !== false,
  }
  const saved = await api('save_settings', patch).catch(() => false)
  if (saved === true) notifyExtensionsChanged()
  if (revision !== draftRevision) return
  if (saved !== true) {
    showToast('保存失败，请重试')
    return
  }
  showToast('设置已保存')
  dirty.value = false
}

// 恢复公共默认设置，不识别或控制具体扩展任务。
export async function reset(): Promise<void> {
  const revision = draftRevision
  const resolved = await api('reset_settings').catch(() => null)
  const valid = resolved && typeof resolved.hotkey === 'string'
  if (valid) notifyExtensionsChanged()
  if (revision !== draftRevision) return
  if (!valid) {
    showToast('恢复默认设置失败，请重试')
    return
  }
  replaceSettings(resolved as SettingsData)
  showToast('已恢复默认设置')
  dirty.value = false
}

// 拉取后端设置并填充共享状态
export async function loadSettings(isCurrent = () => true): Promise<boolean> {
  const resolved = await api('get_settings')
  if (!isCurrent()) return false
  if (!resolved || typeof resolved.hotkey !== 'string') { setReadiness('data', 'error'); return false }
  replaceSettings(resolved as SettingsData)
  dirty.value = false
  return true
}
