<script lang="ts">
// 写入可在设置关闭后完成，重开时等待写入结束再读取状态。
let pendingGithubTokenUpdate: Promise<Record<string, unknown>> | null = null
</script>

<script setup lang="ts">
import { ref, nextTick, onMounted, onUnmounted } from 'vue'
import { NCheckbox, NSelect, NInput, NButton } from 'naive-ui'
import { X } from '@lucide/vue'
import { extensionRequest } from '../../../shared/extension-state'
import { api } from '../../shared/bridge'
import { settings, markDirty, showToast } from '../../shared/store'

// 快捷键捕获：点击输入框后在捕获阶段监听下一组组合键（契约对齐原 startHotkeyCapture）
const capturing = ref(false)
const hotkeyInput = ref<InstanceType<typeof NInput> | null>(null)

// 清除按钮只修改设置草稿，焦点留在快捷键输入框。
function clearHotkey() {
  stopHotkeyCapture()
  settings.hotkey = 'none'
  markDirty()
  void nextTick(() => hotkeyInput.value?.focus())
}

// 离开输入框时取消录制，不更改原有设置。
function stopHotkeyCapture() {
  capturing.value = false
  window.removeEventListener('keydown', captureHotkey, true)
  window.removeEventListener('keyup', finishEscape, true)
  window.removeEventListener('blur', stopHotkeyCapture)
}

// 清空后等 Esc 松开，防止长按重复事件关闭设置。
function finishEscape(e: KeyboardEvent) {
  if (e.key === 'Escape') stopHotkeyCapture()
}

function startHotkeyCapture() {
  if (capturing.value) return
  capturing.value = true
  window.addEventListener('keydown', captureHotkey, true)
  window.addEventListener('blur', stopHotkeyCapture)
}

// 录制优先于弹窗 Escape 和 Ctrl+Enter，避免关闭设置或触发保存。
function captureHotkey(e: KeyboardEvent) {
  if (!capturing.value && (e.key !== 'Escape' || !e.repeat)) {
    stopHotkeyCapture()
    return
  }
  e.preventDefault()
  e.stopImmediatePropagation()
  if (e.repeat || ['Control', 'Alt', 'Shift', 'Meta'].includes(e.key)) return
  const parts: string[] = []
  if (e.ctrlKey) parts.push('Ctrl')
  if (e.altKey) parts.push('Alt')
  if (e.shiftKey) parts.push('Shift')
  if (e.metaKey) parts.push('Win')
  parts.push(e.key === ' ' ? 'Space' : e.key.length === 1 ? e.key.toUpperCase() : e.key)
  settings.hotkey = e.key === 'Escape' ? 'none' : parts.join('+')
  markDirty()
  if (e.key === 'Escape') {
    capturing.value = false
    window.addEventListener('keyup', finishEscape, true)
  } else stopHotkeyCapture()
}

const copyModeOptions = [
  { label: '不处理，直接复制原图', value: 0 },
  { label: '缩放为 WebP', value: 1 },
  { label: '转换为 GIF', value: 2 },
  { label: '转换为 GIF 并隐写原图（可无损还原）', value: 3 },
]

// 存储位置
const storageStatus = ref('')
const cacheDir = ref('')
const pendingDir = ref<string | null>(null)
const moveFiles = ref(true)
const applying = ref(false)

function formatSize(bytes: number): string {
  if (!bytes) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let v = bytes, i = 0
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++ }
  return v.toFixed(v >= 100 ? 0 : 1) + ' ' + units[i]
}

async function loadStorageInfo() {
  let st: any = null
  try { st = await api('get_storage_info') } catch { st = null }
  if (!st) return
  if (st.cache_dir) cacheDir.value = st.cache_dir
  storageStatus.value = '共 ' + (st.file_count || 0) + ' 个表情包，约 ' + formatSize(st.total_size || 0)
    + (st.custom ? '' : '（默认位置）')
}

async function pickStorageDir() {
  let r: any = null
  try { r = await api('pick_storage_dir') } catch { r = null }
  if (!r || !r.ok) {
    if (!(r && r.cancelled)) storageStatus.value = '无法打开目录选择对话框'
    return
  }
  pendingDir.value = r.path
  storageStatus.value = ''
}

function cancelStoragePick() {
  pendingDir.value = null
  loadStorageInfo()
}

async function applyStorageDir() {
  if (!pendingDir.value) return
  applying.value = true
  try {
    const r = await api('apply_storage_dir', pendingDir.value, moveFiles.value)
    if (!r || !r.ok) {
      storageStatus.value = '应用失败：' + (r && r.error ? r.error : '未知错误')
      return
    }
    pendingDir.value = null
    if (r.cache_dir) cacheDir.value = r.cache_dir
    let msg = '已应用新存储目录'
    if (r.moved > 0) msg += '，已移动 ' + r.moved + ' 个文件'
    if (r.failed && r.failed.length) msg += '，失败 ' + r.failed.length + ' 个：' + r.failed.map((f: any) => f.path || f.name).join('、')
    storageStatus.value = msg
    showToast('存储位置已更新')
  } catch (e: any) {
    storageStatus.value = '应用失败：' + (e && e.message ? e.message : '未知错误')
  } finally {
    applying.value = false
  }
}

const githubTokenDraft = ref('')
const githubTokenConfigured = ref<boolean | null>(null)
const githubTokenBusy = ref(false)
const githubTokenError = ref('')
let unmounted = false

// 仅保留服务端返回的配置状态，错误提示也不使用响应内容。
async function requestGithubToken(operation?: 'set' | 'clear') {
  if (githubTokenBusy.value || unmounted) return
  if (operation && (pendingGithubTokenUpdate || githubTokenConfigured.value === null)) return
  const body = operation === 'set' ? { operation, token: githubTokenDraft.value.trim() }
    : operation === 'clear' ? { operation } : undefined
  if (body?.operation === 'set' && !body.token) return

  githubTokenBusy.value = true
  githubTokenError.value = ''
  if (body) githubTokenDraft.value = ''
  try {
    if (!body && pendingGithubTokenUpdate) {
      await pendingGithubTokenUpdate.catch(() => {})
      if (unmounted) return
    }
    const request = extensionRequest('/github/token', body)
    if (body) pendingGithubTokenUpdate = request
    const result = await request
    if (unmounted) return
    const configured = result['configured']
    if (result['ok'] !== true || typeof configured !== 'boolean' || (body && configured !== (operation === 'set'))) {
      throw new Error('Invalid GitHub Token status')
    }
    githubTokenConfigured.value = configured
    if (body) showToast(configured ? 'GitHub Token 已保存' : 'GitHub Token 已清除')
  } catch {
    if (unmounted) return
    githubTokenConfigured.value = null
    githubTokenError.value = operation === 'set' ? '保存 GitHub Token 失败，请重新读取配置状态。'
      : operation === 'clear' ? '清除 GitHub Token 失败，请重新读取配置状态。' : '无法读取 GitHub Token 配置状态。'
  } finally {
    if (body) pendingGithubTokenUpdate = null
    if (!unmounted) githubTokenBusy.value = false
  }
}

onMounted(() => {
  void loadStorageInfo()
  void requestGithubToken()
})
onUnmounted(() => {
  unmounted = true
  githubTokenDraft.value = ''
  stopHotkeyCapture()
})
</script>

<template>
  <div class="section">
    <div class="form-group">
      <label for="s-hotkey">全局快捷键</label>
      <NInput
        ref="hotkeyInput"
        readonly
        :value="capturing ? '按下组合键，Esc 清除' : settings.hotkey === 'none' ? '无快捷键' : (settings.hotkey || '')"
        :input-props="{ id: 's-hotkey' }"
        @click="startHotkeyCapture"
        @blur="stopHotkeyCapture"
      >
        <template #suffix>
          <NButton
            v-if="settings.hotkey && settings.hotkey !== 'none'"
            quaternary circle size="tiny" title="清除快捷键" aria-label="清除快捷键"
            @mousedown.stop.prevent @click.stop="clearHotkey"
          ><X :size="16" aria-hidden="true" /></NButton>
        </template>
      </NInput>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.hotkey_show_at_mouse === true" @update:checked="(v) => { settings.hotkey_show_at_mouse = v; markDirty() }">
        通过全局快捷键打开时显示在鼠标位置
      </NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.disable_auto_hide === true" @update:checked="(v) => { settings.disable_auto_hide = v; markDirty() }">
        通过全局快捷键打开后，复制或拖出表情时保持窗口可见
      </NCheckbox>
    </div>
  </div>

  <div class="section">
    <div class="section-title">启动与开机自启</div>
    <div class="check-row">
      <NCheckbox :checked="settings.auto_start === true" @update:checked="(v) => { settings.auto_start = v; markDirty() }">
        开机自启
      </NCheckbox>
    </div>
    <div v-if="settings.auto_start === true" class="check-row">
      <NCheckbox :checked="settings.silent_start === true" @update:checked="(v) => { settings.silent_start = v; markDirty() }">
        开机自启时静默启动（直接托盘运行）
      </NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.show_startup_animation !== false" @update:checked="(v) => { settings.show_startup_animation = v; markDirty() }">
        显示启动动画
      </NCheckbox>
    </div>
  </div>

  <div class="section">
    <div class="section-title">分组显示</div>
    <div class="check-row">
      <NCheckbox :checked="settings.show_uncategorized !== false" @update:checked="(v) => { settings.show_uncategorized = v; markDirty() }">
        显示「未分类」分组
      </NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.record_recent_use !== false" @update:checked="(v) => { settings.record_recent_use = v; markDirty() }">
        记录最近使用
      </NCheckbox>
    </div>
  </div>

  <div class="section">
    <div class="section-title">动图</div>
    <div class="check-row">
      <NCheckbox :checked="settings.auto_play_gif !== false" @update:checked="(v) => { settings.auto_play_gif = v; markDirty() }">
        动图自动播放
      </NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.hover_to_play === true" @update:checked="(v) => { settings.hover_to_play = v; markDirty() }">
        动图悬停播放（性能不足时启用）
      </NCheckbox>
    </div>
  </div>

  <div class="section">
    <div class="section-title">复制处理</div>
    <div class="select-row">
      <span class="select-row-label">复制超限静态图时</span>
      <NSelect
        style="flex:1"
        :value="settings.copy_resize_mode ?? 1"
        :options="copyModeOptions"
        @update:value="(v) => { settings.copy_resize_mode = typeof v === 'number' ? v : 1; markDirty() }"
      />
    </div>
    <p style="font-size:11.5px;color:var(--gray-11);margin-top:4px;line-height:1.6">复制超过尺寸上限的静态图时按此处模式处理；动图不受影响。隐写模式会把原图信息随 GIF 隐藏，接收方可运行解码工具还原，但会显著增大文件体积。</p>
  </div>

  <div class="section">
    <div class="section-title">同步提示</div>
    <div class="check-row">
      <NCheckbox :checked="settings.show_upload_progress !== false" @update:checked="(v) => { settings.show_upload_progress = v; markDirty() }">
        上传时显示进度条
      </NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.show_upload_done !== false" @update:checked="(v) => { settings.show_upload_done = v; markDirty() }">
        上传完成时显示提示
      </NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.show_download_progress !== false" @update:checked="(v) => { settings.show_download_progress = v; markDirty() }">
        下载时显示进度条
      </NCheckbox>
    </div>
    <div class="check-row">
      <NCheckbox :checked="settings.show_download_done !== false" @update:checked="(v) => { settings.show_download_done = v; markDirty() }">
        下载完成时显示提示
      </NCheckbox>
    </div>
  </div>

  <div class="section">
    <div class="section-title">存储位置</div>
    <p style="font-size:11.5px;color:var(--gray-11);margin-bottom:10px;line-height:1.6">表情包图片文件存放目录；数据库与缩略图仍保留在系统数据目录</p>
    <div class="form-group">
      <label>当前存储目录</label>
      <NInput readonly placeholder="加载中..." :value="cacheDir" :input-props="{ id: 's-cache-dir' }" />
    </div>
    <div v-if="pendingDir" style="margin-bottom:10px">
      <div class="form-group">
        <label>新存储目录</label>
        <NInput readonly :value="pendingDir" :input-props="{ id: 's-cache-dir-new' }" />
      </div>
      <div class="check-row" style="margin-bottom:8px">
        <NCheckbox :checked="moveFiles" @update:checked="(v) => moveFiles = v">
          同时把现有表情包移动到新目录
        </NCheckbox>
      </div>
      <div style="display:flex;gap:8px">
        <NButton type="primary" size="small" :disabled="applying" @click="applyStorageDir">应用更改</NButton>
        <NButton size="small" quaternary @click="cancelStoragePick">取消</NButton>
      </div>
      <div style="font-size:11px;color:var(--gray-11);margin-top:6px">点击「应用更改」立即生效，无需保存</div>
    </div>
    <div style="display:flex;gap:8px">
      <NButton size="small" @click="pickStorageDir">更改位置</NButton>
    </div>
    <div v-if="storageStatus" style="font-size:11.5px;color:var(--gray-11);margin-top:6px;line-height:1.6">{{ storageStatus }}</div>
  </div>

  <div class="section">
    <div class="form-group">
      <label for="s-github-token">GitHub Token（可选）</label>
      <NInput
        v-model:value="githubTokenDraft"
        type="password"
        :disabled="githubTokenBusy || githubTokenConfigured === null"
        :input-props="{ id: 's-github-token', autocomplete: 'off', spellcheck: false, 'aria-describedby': 's-github-token-description' }"
      />
    </div>
    <p id="s-github-token-description" class="github-token-note">用于插件仓库的 GitHub API。访问公开仓库无需写权限，配置后请求额度通常从每小时 60 次提高到 5000 次。Token 密文保存，不回显。</p>
    <p v-if="githubTokenError" class="github-token-note" role="alert">{{ githubTokenError }}</p>
    <p v-else class="github-token-note" role="status">
      {{ githubTokenBusy ? '正在处理…' : (githubTokenConfigured ? '已配置' : '未配置') }}
    </p>
    <div class="github-token-actions">
      <NButton
        size="small"
        :disabled="githubTokenBusy || githubTokenConfigured === null || !githubTokenDraft.trim()"
        @click="requestGithubToken('set')"
      >{{ githubTokenConfigured ? '替换 Token' : '保存 Token' }}</NButton>
      <NButton v-if="githubTokenConfigured" size="small" :disabled="githubTokenBusy" @click="requestGithubToken('clear')">清除 Token</NButton>
      <NButton v-if="githubTokenError" size="small" @click="requestGithubToken()">重试读取状态</NButton>
    </div>
    <p class="github-token-note">保存、替换或清除后立即生效。</p>
  </div>
</template>

<style scoped>
.github-token-note {
  margin: 6px 0;
  color: var(--gray-11);
  font-size: 11.5px;
  line-height: 1.6;
}

.github-token-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
</style>
