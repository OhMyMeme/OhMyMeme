<script setup lang="ts">
import { NModal, NButton, NCheckbox } from 'naive-ui'
import ExtensionSlot from '../../settings-vue/features/plugins/ExtensionSlot.vue'
defineProps<{ visible: boolean; pending: boolean; makeGroup: boolean }>()
defineEmits<{ close: []; local: []; folder: []; clipboard: []; 'update:makeGroup': [value: boolean] }>()
</script>

<template>
  <NModal :show="visible" :close-on-esc="false" :theme-overrides="{ boxShadow: 'none' }" transform-origin="center" @update:show="!$event && $emit('close')">
    <div class="import-box" role="dialog" aria-modal="true" aria-label="选择导入方式" @keydown.esc.stop="$emit('close')">
      <div class="import-title">选择导入方式</div>
      <NButton type="primary" block :disabled="pending" @click="$emit('local')">本地导入</NButton>
      <NButton type="primary" block :disabled="pending" @click="$emit('folder')">导入文件夹</NButton>
      <NButton type="primary" block :disabled="pending" @click="$emit('clipboard')">从剪贴板导入</NButton>
      <div class="import-group-label">
        <NCheckbox :checked="makeGroup" @update:checked="$emit('update:makeGroup', $event)">导入文件夹时自动创建分组</NCheckbox>
      </div>
      <ExtensionSlot slot="imports" />
      <NButton quaternary size="small" @click="$emit('close')">取消</NButton>
    </div>
  </NModal>
</template>

<style scoped>
.import-box { background: var(--gray-2); border-radius: var(--radius-lg); padding: 20px 24px; width: 280px; border: 1px solid var(--gray-6); box-shadow: var(--shadow-lg); display: flex; flex-direction: column; gap: 8px; }
.import-title { font-size: 14px; font-weight: 600; color: var(--gray-12); margin-bottom: 6px; }
.import-group-label { display: flex; align-items: center; justify-content: center; margin-top: 4px; font-size: 12px; color: var(--gray-11); user-select: none; }
.import-box :deep(.extension-slot) { display: flex; flex-wrap: wrap; gap: 6px; }
.import-box :deep(.extension-slot:empty) { display: none; }
</style>
