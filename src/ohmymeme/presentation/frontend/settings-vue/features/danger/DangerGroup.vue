<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { NModal, NInput, NButton } from 'naive-ui'
import { api } from '../../shared/bridge'
import { showToast } from '../../shared/store'
import { connectionKey, useConnectionState } from '../../../shared/extension-state'

// 危险操作确认弹窗状态
const show = ref(false)
const target = ref<'local' | 'cloud' | ''>('')
const input1 = ref('')
const input2 = ref('')
const executing = ref(false)
const selectedConnection = ref('')
const connections = useConnectionState().targets
const selectedTarget = computed(() => connections.value.find(row => connectionKey(row) === selectedConnection.value))
watch(connections, rows => {
  if (selectedConnection.value && !rows.some(row => connectionKey(row) === selectedConnection.value)) selectedConnection.value = ''
}, { flush: 'sync' })

// 弹窗标题（按目标区分本地/云端）
const title = computed(() => target.value === 'local' ? '删除本地所有表情包' : '删除云端所有表情包')

// 弹窗描述（按目标区分本地/云端）
const desc = computed(() => target.value === 'local'
  ? '将永久删除全部表情包文件、缩略图及元数据，此操作不可撤销。'
  : '将永久删除远端服务器上的全部表情包文件，本地文件不受影响。')

// 两个输入框都等于 confirm 才允许确认
const matched = computed(() => input1.value === 'confirm' && input2.value === 'confirm')

// 打开指定目标的确认弹窗（NModal autoFocus 默认聚焦首个输入框）
function showConfirm(t: 'local' | 'cloud') {
  target.value = t
  input1.value = ''
  input2.value = ''
  selectedConnection.value = ''
  executing.value = false
  show.value = true
}

// 关闭弹窗并重置目标
function cancel() {
  show.value = false
  target.value = ''
}

// 执行删除操作并提示结果
async function exec() {
  if (!target.value || !matched.value || executing.value) return
  const connection = target.value === 'cloud' ? selectedTarget.value : undefined
  if (target.value === 'cloud' && !connection) {
    showToast('所选服务不可用，请重新选择')
    return
  }
  executing.value = true
  const r = connection ? await api('delete_all_cloud', connectionKey(connection)) : await api('delete_all_local')
  executing.value = false
  cancel()
  if (r && r.ok) {
    showToast('操作已完成')
  } else {
    showToast('操作失败: ' + ((r && r.error) || '未知错误'))
  }
}
</script>

<template>
  <div class="section" style="border-color:var(--blue-a3)">
    <div class="section-title" style="color:var(--red-11)">危险操作</div>
    <p style="font-size:11.5px;color:var(--gray-11);margin-bottom:12px;line-height:1.6">以下操作不可撤销，请谨慎使用</p>
    <div style="display:flex;gap:8px">
      <NButton type="error" tertiary style="flex:1" @click="showConfirm('local')">删除本地所有表情包</NButton>
      <NButton v-if="connections.length" type="error" tertiary style="flex:1" @click="showConfirm('cloud')">删除云端所有表情包</NButton>
    </div>

    <NModal
      v-model:show="show"
      preset="card"
      :title="title"
      style="width:420px"
      :mask-closable="false"
    >
      <p style="font-size:13px;color:var(--gray-11);line-height:1.6;margin-bottom:12px">{{ desc }}</p>
      <div v-if="target === 'cloud'" class="form-group">
        <label for="danger-connection">选择云端服务</label>
        <select id="danger-connection" v-model="selectedConnection">
          <option value="" disabled>请选择服务</option>
          <option v-for="connection in connections" :key="connectionKey(connection)" :value="connectionKey(connection)">
            {{ connection.label }}（{{ connection.plugin_id }} / {{ connection.service_id }}）
          </option>
        </select>
        <p v-if="selectedTarget">删除目标：{{ selectedTarget.label }}（{{ selectedTarget.plugin_id }} / {{ selectedTarget.service_id }}）</p>
      </div>
      <p id="danger-confirm-hint" style="font-size:11.5px;color:var(--gray-11);margin-bottom:8px;line-height:1.6">请在下方两个输入框中输入 confirm 以确认</p>
      <div class="form-group">
        <label for="danger-input-1">第一次确认</label>
        <NInput v-model:value="input1" :input-props="{ id: 'danger-input-1', 'aria-describedby': 'danger-confirm-hint' }" />
      </div>
      <div class="form-group">
        <label for="danger-input-2">第二次确认</label>
        <NInput v-model:value="input2" :input-props="{ id: 'danger-input-2', 'aria-describedby': 'danger-confirm-hint' }" />
      </div>
      <template #footer>
        <div style="display:flex;justify-content:flex-end;gap:8px">
          <NButton @click="cancel">取消</NButton>
          <NButton type="error" :disabled="!matched || executing || (target === 'cloud' && !selectedTarget)" @click="exec">{{ executing ? '执行中...' : '确认执行' }}</NButton>
        </div>
      </template>
    </NModal>
  </div>
</template>
