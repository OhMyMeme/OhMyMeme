<script setup lang="ts">
import { NModal, NButton, NProgress, NCheckbox } from 'naive-ui'
defineProps<{ progressVisible: boolean; progressTitle: string; progressFile: string; progressValue: number; progressPct: string; progressSpeed: string; doneVisible: boolean; doneTitle: string; doneDetail: string; warningVisible: boolean; warnHide: boolean }>()
defineEmits<{ hideProgress: []; hideDone: []; cancelWarning: []; confirmWarning: []; 'update:warnHide': [value: boolean] }>()
</script>

<template>
  <NModal :show="progressVisible" :close-on-esc="false" :mask-closable="false" :theme-overrides="{ boxShadow: 'none' }" transform-origin="center">
    <div id="sync-progress-overlay" class="sync-box" role="dialog" aria-modal="true" @keydown.esc.stop="$emit('hideProgress')">
      <div class="sync-title">{{ progressTitle }}</div>
      <div class="sync-file">{{ progressFile }}</div>
      <NProgress class="sync-bar" :percentage="progressValue" :height="8" :border-radius="4" :fill-border-radius="4" :show-indicator="false" color="var(--blue-9)" rail-color="var(--gray-1)" />
      <div class="sync-meta"><span>{{ progressPct }}</span><span style="margin-left: 12px">{{ progressSpeed }}</span></div>
      <NButton size="small" @click="$emit('hideProgress')">后台运行</NButton>
    </div>
  </NModal>
  <NModal :show="doneVisible" :close-on-esc="false" :mask-closable="false" :theme-overrides="{ boxShadow: 'none' }" transform-origin="center">
    <div id="sync-done-overlay" class="sync-box" role="dialog" aria-modal="true" @keydown.esc.stop="$emit('hideDone')">
      <div class="sync-title">{{ doneTitle }}</div>
      <div class="sync-detail">{{ doneDetail }}</div>
      <NButton type="primary" @click="$emit('hideDone')">关闭</NButton>
    </div>
  </NModal>
  <NModal :show="warningVisible" :close-on-esc="false" :theme-overrides="{ boxShadow: 'none' }" transform-origin="center" @update:show="!$event && $emit('cancelWarning')">
    <div class="sync-box" role="dialog" aria-modal="true" @keydown.esc.stop="$emit('cancelWarning')">
      <div class="sync-title">上传确认</div>
      <p class="sync-warning-text">上传会将本地的完整状态同步到远端，包括新增、更新和删除操作。远程文件将被覆盖，建议先下载备份。</p>
      <div class="sync-warning-label"><NCheckbox :checked="warnHide" @update:checked="$emit('update:warnHide', $event)">不再提醒</NCheckbox></div>
      <div class="sync-warning-actions"><NButton @click="$emit('cancelWarning')">取消</NButton><NButton type="primary" @click="$emit('confirmWarning')">继续上传</NButton></div>
    </div>
  </NModal>
</template>

<style scoped>
.sync-box { background: var(--gray-2); border-radius: var(--radius-lg); padding: 24px 28px; width: 420px; border: 1px solid var(--gray-6); box-shadow: var(--shadow-lg); text-align: center; }
.sync-title { font-size: 14px; font-weight: 600; color: var(--gray-12); margin-bottom: 4px; }
.sync-file { font-size: 12px; color: var(--gray-11); margin-bottom: 12px; word-break: break-all; }
.sync-bar { width: 100%; margin-bottom: 6px; }
.sync-meta { font-size: 11.5px; color: var(--gray-11); margin-bottom: 16px; }
.sync-detail { font-size: 13px; color: var(--gray-11); line-height: 1.6; margin-bottom: 18px; }
.sync-warning-text { font-size: 13px; color: var(--gray-11); line-height: 1.6; margin: 8px 0 16px; }
.sync-warning-label { display: flex; align-items: center; justify-content: center; font-size: 12.5px; color: var(--gray-11); margin-bottom: 16px; user-select: none; }
.sync-warning-actions { display: flex; gap: 8px; justify-content: flex-end; }
</style>
