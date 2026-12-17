<script setup lang="ts">
import { ref, shallowRef, nextTick, onBeforeUnmount } from 'vue'
import { NModal, NButton, NCheckbox } from 'naive-ui'
import { Folder } from '@lucide/vue'
import { trapTabFocus } from '../../../shared/focus'
import { api } from '../../shared/bridge'
import type { CollectionDeletePreview } from '../../shared/generated/bridge'

const visible = ref(false)
const title = ref('')
const message = ref('')
const affectedPaths = shallowRef<readonly string[] | undefined>()
const folder = shallowRef<{ id: number; path: string } | null>(null)
const keepImages = ref(false)
const preview = ref<CollectionDeletePreview | null>(null)
const folderError = ref('')
const previewing = ref(false)
const confirming = ref(false)
const boxEl = ref<HTMLElement | null>(null)

let resolveFn: ((v: boolean) => void) | null = null

// 打开确认框并返回用户选择
function open(t: string, msg: string, target?: { id: number; path: string }, paths?: readonly string[]): Promise<boolean> {
  if (confirming.value) return Promise.resolve(false)
  close(false)
  folder.value = target ?? null
  affectedPaths.value = paths
  title.value = t
  message.value = msg
  visible.value = true
  // 已在可见状态重复打开时 after-enter 不再触发，这里补一次聚焦
  nextTick(focusCancel)
  return new Promise(resolve => { resolveFn = resolve })
}

// 关闭并结算 Promise：确定 true，取消/Esc/遮罩 false
function close(v: boolean) {
  if (confirming.value) return
  visible.value = false
  if (resolveFn) { resolveFn(v); resolveFn = null }
}

onBeforeUnmount(() => {
  confirming.value = false
  close(false)
})

function focusCancel() {
  if (visible.value && !confirming.value) {
    boxEl.value?.querySelector<HTMLButtonElement>('.confirm-dialog-cancel')?.focus()
  }
}

// 提交期间保留容器焦点，其他状态沿用弹窗内的 Tab 顺序。
function onBoxKeydown(event: KeyboardEvent) {
  if (confirming.value && event.key === 'Tab') event.preventDefault()
  else trapTabFocus(boxEl.value, event)
}

// NModal 遮罩点击等关闭统一按取消处理
function onShowChange(show: boolean) {
  if (!show) close(false)
}

// 以当前弹窗的磁盘预览为准，忽略关闭或替换后返回的旧结果。
async function loadFolderPreview() {
  const target = folder.value
  if (!visible.value || !target || previewing.value || confirming.value) return
  previewing.value = true
  preview.value = null
  folderError.value = ''
  keepImages.value = false
  nextTick(focusCancel)
  const result = await api('preview_collection_delete', target.id, target.path).catch(() => null)
  if (!visible.value || folder.value !== target) return
  previewing.value = false
  if (result?.ok === true) preview.value = result
  else folderError.value = result?.error || '无法预览分组中的文件。'
}

// 提交期间保留弹窗和焦点，失败时撤销旧预览。
async function confirmFolder() {
  const target = folder.value
  const current = preview.value
  const keep = keepImages.value
  if (!visible.value || !target || !current || confirming.value || (keep && current.has_children)) return
  confirming.value = true
  boxEl.value?.focus()
  const result = await api('confirm_collection_delete', target.id, target.path, current.token, keep).catch(() => null)
  if (!visible.value || folder.value !== target) return
  confirming.value = false
  if (result?.ok === true) {
    close(true)
    return
  }
  preview.value = null
  folderError.value = result?.error || '删除分组失败。'
  nextTick(focusCancel)
}

// 每次打开从永久删除开始，成功后返回实际执行的选项。
async function openFolder(id: number, path: string) {
  if (visible.value) return null
  previewing.value = false
  const confirmed = open('删除分组', path, { id, path })
  void loadFolderPreview()
  return (await confirmed) ? (keepImages.value ? 'keep' : 'permanent') : null
}

defineExpose({ open, openFolder })
</script>

<template>
  <NModal
    :show="visible"
    :auto-focus="!folder"
    :close-on-esc="false"
    :theme-overrides="{ boxShadow: 'none' }"
    transform-origin="center"
    @update:show="onShowChange"
    @after-enter="focusCancel"
  >
    <div
      ref="boxEl"
      class="confirm-dialog-box"
      :class="{ 'folder-dialog': folder }"
      role="dialog"
      tabindex="-1"
      aria-modal="true"
      aria-labelledby="confirm-dialog-title"
      aria-describedby="confirm-dialog-message"
      @keydown="onBoxKeydown"
      @keydown.esc.stop="close(false)"
    >
      <div id="confirm-dialog-title" class="confirm-dialog-title">{{ title }}</div>
      <div id="confirm-dialog-message" class="confirm-dialog-message">
        <template v-if="folder">
          <div class="folder-path"><Folder :size="17" aria-hidden="true" /><bdi>{{ message }}</bdi></div>
          <div id="folder-effect" aria-live="polite" aria-atomic="true">
            <div v-if="previewing">正在检查目录中的图片文件…</div>
            <template v-if="preview">
              <div class="folder-count">
                {{ preview.has_children ? '本目录及子目录' : '本目录' }}实际有 {{ preview.total }} 张图片，其中 {{ preview.unregistered }} 张未入库<span v-if="preview.unregistered">（如重复或超尺寸的图片）</span>。
              </div>
              <div v-if="keepImages">原图会保留并移到上一级目录。</div>
              <div v-else>将移除 {{ preview.removed_members }} 条分组关系，保留 {{ preview.preserved_originals }} 张原图，永久删除 {{ preview.deleted_files }} 个图片文件。其他分组仍在使用的原图会保留。<strong>无法撤销。</strong></div>
              <div v-if="preview.has_children">如需保留全部原图，请先处理子分组。</div>
            </template>
          </div>
          <div role="status">{{ confirming ? '正在处理删除请求…' : '' }}</div>
          <div class="folder-error" role="alert">{{ folderError }}</div>
        </template>
        <template v-else>
          {{ message }}
          <template v-if="affectedPaths">
            <div v-if="!affectedPaths.length">没有受影响的分组。</div>
            <template v-else>
              <div id="affected-title">受影响的分组（{{ affectedPaths.length }}）</div>
              <ul class="affected-paths" tabindex="0" aria-labelledby="affected-title">
                <li v-for="path in affectedPaths" :key="path"><bdi>{{ path }}</bdi></li>
              </ul>
            </template>
          </template>
        </template>
      </div>
      <div class="confirm-dialog-actions">
        <NCheckbox
          v-if="preview && folder"
          v-model:checked="keepImages"
          :disabled="preview.has_children || confirming"
          :aria-disabled="preview.has_children || confirming"
          aria-describedby="folder-effect"
        >仅删除分组</NCheckbox>
        <NButton class="confirm-dialog-cancel" :disabled="confirming" @click="close(false)">取消</NButton>
        <NButton v-if="!folder" type="error" @click="close(true)">{{ title }}</NButton>
        <NButton v-if="folderError && folder" @click="loadFolderPreview">重新预览</NButton>
        <NButton v-else-if="folder" :type="keepImages ? 'primary' : 'error'" :disabled="!preview || confirming" @click="confirmFolder">{{ keepImages ? '仅删除分组' : '永久删除' }}</NButton>
      </div>
    </div>
  </NModal>
</template>

<style scoped>
.confirm-dialog-box {
  background: var(--gray-2);
  border: 1px solid var(--gray-6);
  border-radius: var(--radius-lg);
  padding: 20px 24px;
  box-sizing: border-box;
  width: min(408px, calc(100vw - 24px));
  max-height: calc(100vh - 24px);
  overflow: auto;
  overscroll-behavior: contain;
  box-shadow: var(--shadow-lg);
}

.confirm-dialog-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--gray-12);
  margin-bottom: 8px;
}

.confirm-dialog-message {
  overflow-wrap: anywhere;
  font-size: 13px;
  color: var(--gray-11);
  line-height: 1.6;
  margin-bottom: 16px;
}

.affected-paths {
  max-height: 32vh;
  overflow: auto;
  overscroll-behavior: contain;
  margin: 4px 0 0;
  padding-inline-start: 20px;
  color: var(--gray-12);
}

.confirm-dialog-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: flex-end;
}

.folder-dialog {
  width: min(416px, calc(100vw - 24px));
  padding: 20px;
}

.folder-dialog .confirm-dialog-title {
  font-size: 17px;
  line-height: 24px;
  margin-bottom: 14px;
}

.folder-path {
  display: grid;
  grid-template-columns: 17px minmax(0, 1fr);
  align-items: start;
  gap: 9px;
  padding: 10px 12px;
  margin-bottom: 12px;
  background: var(--gray-3);
  border-radius: 6px;
  font-size: 14px;
  line-height: 21px;
}

.folder-path svg { margin-top: 2px; }
.folder-path bdi { color: var(--gray-12); overflow-wrap: anywhere; }
#folder-effect { text-wrap: pretty; }
#folder-effect strong { color: var(--red-11); font-weight: 500; white-space: nowrap; }
.folder-count { margin-bottom: 6px; font-variant-numeric: tabular-nums; }
.folder-error { color: var(--red-11); overflow-wrap: anywhere; }

.folder-dialog .confirm-dialog-actions {
  align-items: center;
  flex-wrap: wrap;
  padding-top: 16px;
  border-top: 1px solid var(--gray-6);
}

.folder-dialog .n-checkbox { margin-right: auto; }

@media (max-width: 380px) {
  .folder-dialog .n-checkbox { flex-basis: 100%; margin-bottom: 6px; }
}
</style>
