<script setup lang="ts">
import { ref, watch } from 'vue'
import { NModal, NButton, NProgress, NCheckbox, NCheckboxGroup, NRadio, NRadioGroup } from 'naive-ui'
import type { SyncPreview, SyncTargetPicker } from '../../shared/useSyncRun'

const props = defineProps<{ progressVisible: boolean; progressTitle: string; progressFile: string; progressValue: number; progressSpeed: string; doneVisible: boolean; doneTitle: string; doneDetail: string; preview: SyncPreview | null; targetPicker?: SyncTargetPicker | null }>()
const emit = defineEmits<{ hideProgress: []; hideDone: []; cancelWarning: []; confirmWarning: []; cancelTargets: []; confirmTargets: [keys: string[]] }>()
const uploadKeys = ref<string[]>([])
const downloadKey = ref<string | null>(null)

watch(() => props.targetPicker, () => {
  uploadKeys.value = []
  downloadKey.value = null
})

function submitTargets() {
  if (props.targetPicker?.direction === 'push') emit('confirmTargets', uploadKeys.value)
  else if (downloadKey.value) emit('confirmTargets', [downloadKey.value])
}
</script>

<template>
  <NModal :show="!!targetPicker" :close-on-esc="false" :mask-closable="false" :theme-overrides="{ boxShadow: 'none' }" @update:show="!$event && $emit('cancelTargets')">
    <div v-if="targetPicker" class="sync-box" role="dialog" aria-modal="true" aria-labelledby="sync-target-title" @keydown.esc.stop="$emit('cancelTargets')">
      <div id="sync-target-title" class="sync-title">{{ targetPicker.direction === 'push' ? '选择上传目标' : '选择下载目标' }}</div>
      <NCheckboxGroup v-if="targetPicker.direction === 'push'" v-model:value="uploadKeys" class="sync-target-list" aria-labelledby="sync-target-title">
        <NCheckbox v-for="option in targetPicker.options" :key="option.value" :value="option.value">{{ option.label }}</NCheckbox>
      </NCheckboxGroup>
      <NRadioGroup v-else v-model:value="downloadKey" class="sync-target-list" aria-labelledby="sync-target-title">
        <NRadio v-for="option in targetPicker.options" :key="option.value" :value="option.value">{{ option.label }}</NRadio>
      </NRadioGroup>
      <div class="sync-warning-actions">
        <NButton v-if="targetPicker.direction === 'push'" class="sync-select-all" :disabled="uploadKeys.length === targetPicker.options.length" @click="uploadKeys = targetPicker.options.map(option => option.value)">全选</NButton>
        <NButton @click="$emit('cancelTargets')">取消</NButton>
        <NButton type="primary" :disabled="targetPicker.direction === 'push' ? !uploadKeys.length : !downloadKey" @click="submitTargets">{{ targetPicker.direction === 'push' ? '继续上传' : '继续下载' }}</NButton>
      </div>
    </div>
  </NModal>
  <NModal :show="progressVisible" :close-on-esc="false" :mask-closable="false" :theme-overrides="{ boxShadow: 'none' }">
    <div id="sync-progress-overlay" class="sync-box" role="dialog" aria-modal="true" aria-labelledby="sync-progress-title" @keydown.esc.stop="$emit('hideProgress')">
      <div id="sync-progress-title" class="sync-title">{{ progressTitle }}</div>
      <div class="sync-file">{{ progressFile }}</div>
      <NProgress class="sync-bar" :aria-label="progressTitle" :percentage="progressValue" :height="8" :show-indicator="false" color="var(--blue-9)" rail-color="var(--gray-1)" />
      <div class="sync-meta"><span>{{ progressValue }}%</span><span style="margin-left:12px">{{ progressSpeed }}</span></div>
      <NButton size="small" @click="$emit('hideProgress')">后台运行</NButton>
    </div>
  </NModal>
  <NModal :show="doneVisible" :close-on-esc="false" :mask-closable="false" :theme-overrides="{ boxShadow: 'none' }">
    <div id="sync-done-overlay" class="sync-box" role="dialog" aria-modal="true" aria-labelledby="sync-done-title" @keydown.esc.stop="$emit('hideDone')">
      <div id="sync-done-title" class="sync-title">{{ doneTitle }}</div>
      <div class="sync-detail" role="status">{{ doneDetail }}</div>
      <NButton type="primary" @click="$emit('hideDone')">关闭</NButton>
    </div>
  </NModal>
  <NModal :show="preview !== null" :close-on-esc="false" :mask-closable="false" :theme-overrides="{ boxShadow: 'none' }" @update:show="!$event && $emit('cancelWarning')">
    <div v-if="preview" class="sync-box" role="dialog" aria-modal="true" aria-labelledby="sync-preview-title" @keydown.esc.stop="$emit('cancelWarning')">
      <div id="sync-preview-title" class="sync-title">{{ preview.direction === 'push' ? '确认上传到远端' : '确认从远端下载' }}</div>
      <div class="sync-warning-text">
        <div>对象存储连接：{{ preview.label || preview.target }}</div>
        <div v-if="preview.migration_version">将先在本机备份远端 v{{ preview.migration_version }} 索引，再升级到 v{{ preview.target_version ?? 5 }}。{{ preview.migration_version < 5 ? '旧版收藏和标签仅保留在备份中。' : '' }}{{ preview.target_version === 6 ? '请先升级其他设备上的客户端，旧版无法读取多分组索引。' : '旧客户端可能无法读取新索引。' }}</div>
        <div>待比较文件 {{ preview.transfer_candidates }} 个</div>
        <div>已知可能覆盖{{ preview.direction === 'push' ? '远端' : '本地' }}文件 {{ preview.replace_count }} 个</div>
        <div>计划删除{{ preview.direction === 'push' ? '远端' : '本地' }}独有文件 {{ preview.delete_count }} 个</div>
      </div>
      <div class="sync-warning-actions"><NButton @click="$emit('cancelWarning')">{{ preview.batch ? '跳过此目标' : '取消' }}</NButton><NButton :type="preview.delete_count > 0 ? 'error' : 'primary'" @click="$emit('confirmWarning')">{{ preview.direction === 'push' ? '继续上传' : '继续下载' }}</NButton></div>
    </div>
  </NModal>
</template>

<style scoped>
.sync-box { background: var(--gray-2); border-radius: var(--radius-lg); padding: 24px 28px; width: min(420px, calc(100vw - 32px)); border: 1px solid var(--gray-6); box-shadow: var(--shadow-lg); text-align: center; }
.sync-title { font-size: 14px; font-weight: 600; color: var(--gray-12); margin-bottom: 4px; }
.sync-file { font-size: 12px; color: var(--gray-11); margin-bottom: 12px; overflow-wrap: anywhere; }
.sync-bar { width: 100%; margin-bottom: 6px; }
.sync-meta { font-size: 11.5px; color: var(--gray-11); margin-bottom: 16px; }
.sync-detail { font-size: 13px; color: var(--gray-11); line-height: 1.6; margin-bottom: 18px; max-height: 50vh; overflow-y: auto; white-space: pre-line; overflow-wrap: anywhere; }
.sync-target-list { display: flex; flex-direction: column; gap: 8px; margin: 12px 0 16px; max-height: 50vh; overflow-y: auto; text-align: left; overflow-wrap: anywhere; }
.sync-select-all { margin-right: auto; }
.sync-warning-text { font-size: 13px; color: var(--gray-11); line-height: 1.6; margin: 8px 0 16px; text-align: left; overflow-wrap: anywhere; }
.sync-warning-actions { display: flex; gap: 8px; justify-content: flex-end; }
</style>
