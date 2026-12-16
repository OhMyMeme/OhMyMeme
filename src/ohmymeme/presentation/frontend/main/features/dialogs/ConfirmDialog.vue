<script setup lang="ts">
import { ref, nextTick } from 'vue'
import { NModal, NButton, NCheckbox } from 'naive-ui'
import { Folder } from '@lucide/vue'
import { trapTabFocus } from '../../../shared/focus'

const visible = ref(false)
const title = ref('')
const message = ref('')
const folder = ref(false)
const keepImages = ref(false)
const hasChildren = ref(false)
const boxEl = ref<HTMLElement | null>(null)

let resolveFn: ((v: boolean) => void) | null = null

// 打开确认框并返回用户选择
function open(t: string, msg: string, options?: { hasChildren: boolean }): Promise<boolean> {
  if (resolveFn) { resolveFn(false); resolveFn = null }
  folder.value = !!options
  keepImages.value = false
  hasChildren.value = !!options?.hasChildren
  title.value = t
  message.value = msg
  visible.value = true
  // 已在可见状态重复打开时 after-enter 不再触发，这里补一次聚焦
  nextTick(focusCancel)
  return new Promise(resolve => { resolveFn = resolve })
}

// 关闭并结算 Promise：确定 true，取消/Esc/遮罩 false
function close(v: boolean) {
  visible.value = false
  if (resolveFn) { resolveFn(v); resolveFn = null }
}

function focusCancel() {
  boxEl.value?.querySelector<HTMLButtonElement>('.confirm-dialog-cancel')?.focus()
}

// NModal 出现后默认聚焦「取消」，危险操作需显式点「确定」（不响应 Enter 自动确认）
function onAfterEnter() {
  focusCancel()
}

// NModal 遮罩点击等关闭统一按取消处理
function onShowChange(show: boolean) {
  if (!show) close(false)
}

// 每次打开默认永久删除，勾选仅删除分组时保留原图。
async function openFolder(path: string, nested: boolean) {
  const confirmed = await open('删除分组', path, { hasChildren: nested })
  return confirmed ? (keepImages.value ? 'keep' : 'permanent') : null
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
    @after-enter="onAfterEnter"
  >
    <div
      ref="boxEl"
      class="confirm-dialog-box"
      :class="{ 'folder-dialog': folder }"
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-dialog-title"
      aria-describedby="confirm-dialog-message"
      @keydown="trapTabFocus(boxEl, $event)"
      @keydown.esc.stop="close(false)"
    >
      <div id="confirm-dialog-title" class="confirm-dialog-title">{{ title }}</div>
      <div id="confirm-dialog-message" class="confirm-dialog-message">
        <template v-if="folder">
          <div class="folder-path"><Folder :size="17" aria-hidden="true" /><bdi>{{ message }}</bdi></div>
          <div id="folder-effect" aria-live="polite" aria-atomic="true">
            <template v-if="!keepImages">将永久删除{{ hasChildren ? '该分组及子分组' : '该分组' }}中的所有表情和本地原图，<strong>无法撤销。</strong></template>
            <template v-else-if="hasChildren">如需保留表情，请先移出或删除子分组。</template>
            <template v-else>表情将移到上一级目录，原图会保留。</template>
          </div>
        </template>
        <template v-else>{{ message }}</template>
      </div>
      <div class="confirm-dialog-actions">
        <NCheckbox v-if="folder" v-model:checked="keepImages" aria-describedby="folder-effect">仅删除分组</NCheckbox>
        <NButton v-else type="error" @click="close(true)">确定</NButton>
        <NButton class="confirm-dialog-cancel" @click="close(false)">取消</NButton>
        <NButton v-if="folder" :type="keepImages ? 'primary' : 'error'" :disabled="hasChildren && keepImages" @click="close(true)">{{ keepImages ? '仅删除分组' : '永久删除' }}</NButton>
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
  width: 360px;
  box-shadow: var(--shadow-lg);
}

.confirm-dialog-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--gray-12);
  margin-bottom: 8px;
}

.confirm-dialog-message {
  font-size: 13px;
  color: var(--gray-11);
  line-height: 1.6;
  margin-bottom: 16px;
}

.confirm-dialog-actions {
  display: flex;
  gap: 8px;
  justify-content: flex-end;
}

.folder-dialog {
  box-sizing: border-box;
  width: min(416px, calc(100vw - 24px));
  max-height: calc(100vh - 24px);
  overflow: auto;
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
#folder-effect { min-height: 3.2em; text-wrap: pretty; }
#folder-effect strong { color: var(--red-11); font-weight: 500; white-space: nowrap; }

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
