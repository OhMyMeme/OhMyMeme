<script setup lang="ts">
import { ref } from 'vue'
import { NButton } from 'naive-ui'
import { activeGroup, save, reset } from '../shared/store'
import BaseGroup from '../features/base/BaseGroup.vue'
import FloatingGroup from '../features/floating/FloatingGroup.vue'
import LogsGroup from '../features/logs/LogsGroup.vue'
import BackupGroup from '../features/backup/BackupGroup.vue'
import DangerGroup from '../features/danger/DangerGroup.vue'
import AboutGroup from '../features/about/AboutGroup.vue'

defineEmits<{ close: [] }>()

const content = ref<HTMLElement | null>(null)
const groups = [
  { id: 'base', label: '基础设置', component: BaseGroup },
  { id: 'floating', label: '悬浮窗', component: FloatingGroup },
  { id: 'danger', label: '危险操作', component: DangerGroup },
  { id: 'logs', label: '日志', component: LogsGroup },
  { id: 'backup', label: '备份与恢复', component: BackupGroup },
  { id: 'about', label: '关于', component: AboutGroup },
]

function switchGroup(id: string) {
  activeGroup.value = id
  if (content.value) content.value.scrollTop = 0
}
</script>

<template>
  <div class="settings-panel-body">
    <nav id="settings-nav" aria-label="设置分组">
      <NButton
        v-for="group in groups"
        :key="group.id"
        quaternary
        class="nav-item"
        :class="{ active: activeGroup === group.id, danger: group.id === 'danger' }"
        :aria-current="activeGroup === group.id ? 'true' : undefined"
        :data-group="group.id"
        @click="switchGroup(group.id)"
      >{{ group.label }}</NButton>
    </nav>
    <div id="settings-content" ref="content">
      <div v-for="group in groups" v-show="activeGroup === group.id" :key="group.id">
        <component :is="group.component" />
      </div>
    </div>
  </div>
  <footer class="settings-panel-actions">
    <NButton size="small" quaternary @click="reset">恢复默认</NButton>
    <NButton @click="$emit('close')">取消</NButton>
    <NButton type="primary" @click="save">保存</NButton>
  </footer>
</template>
