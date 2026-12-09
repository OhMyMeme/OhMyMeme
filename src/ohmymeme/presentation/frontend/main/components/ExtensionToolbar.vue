<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, useMessage } from 'naive-ui'
import { Puzzle } from '@lucide/vue'
import { BridgeError } from '../../shared/bridge/errors'
import type { InvokeBody } from '../shared/generated/bridge'
import { extensionPath, extensionRequest, isObject, useExtensionState, type ExtensionPlugin } from '../../shared/extension-state'

const props = defineProps<{ view: string; selectionCount: number; searchActive: boolean }>()
const extensions = useExtensionState()
const message = useMessage()
const busy = ref(new Set<string>())

// 条件只接受协议列出的有限键，缺失或非法字段不放行。
function matches(value: unknown, plugin: ExtensionPlugin): boolean {
  if (value === undefined) return true
  if (!isObject(value)) return false
  return Object.entries(value).every(([key, expected]) => {
    if (key === 'view') return typeof expected === 'string' && expected === props.view
    if (key === 'has_selection') return typeof expected === 'boolean' && expected === (props.selectionCount > 0)
    if (key === 'selection_count_gt') return typeof expected === 'number' && Number.isInteger(expected) && expected >= 0 && props.selectionCount > expected
    if (key === 'search_active') return typeof expected === 'boolean' && expected === props.searchActive
    if (key === 'plugin_enabled') return typeof expected === 'boolean' && expected === (plugin.effective_enabled === true)
    return false
  })
}

const items = computed(() => extensions.plugins.value.flatMap(plugin => {
  if (!extensions.canUse(plugin)) return []
  const projection = (plugin as unknown as Record<string, unknown>)['point_projection']
  if (!isObject(projection) || !Array.isArray(projection['points'])) return []
  return projection['points'].flatMap((row: unknown) => {
    if (!isObject(row) || row['point'] !== 'main.toolbar' || row['renderer'] !== 'toolbar'
      || typeof row['id'] !== 'string' || !row['id'] || typeof row['label'] !== 'string' || !row['label'].trim()
      || typeof row['action'] !== 'string' || (row['execution'] !== 'request' && row['execution'] !== 'task')
      || (row['order'] !== undefined && (typeof row['order'] !== 'number' || !Number.isSafeInteger(row['order'])))
      || !matches(row['when'], plugin)) return []
    const action = plugin.descriptor?.actions.find(a => a.id === row['action'] && a.execution === row['execution'])
    if (!action) return []
    return [{ plugin, id: row['id'], label: row['label'], action: action.id, execution: action.execution, order: (row['order'] as number | undefined) ?? 0 }]
  })
}).sort((a, b) => a.order - b.order || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0)
  || (a.plugin.id < b.plugin.id ? -1 : a.plugin.id > b.plugin.id ? 1 : 0)))

// 请求前重新确认资格；动作始终由宿主再次鉴权和验证参数。
async function invoke(item: typeof items.value[number]) {
  const key = JSON.stringify([item.plugin.id, item.id])
  if (busy.value.has(key) || !extensions.canUse(item.plugin)) return
  busy.value = new Set(busy.value).add(key)
  try {
    const generation = item.plugin.generation
    const body: InvokeBody = { action: item.action, arguments: {} }
    if (typeof generation === 'number') body.expected_generation = generation
    const response = await extensionRequest(extensionPath(item.plugin.id) + '/invoke', body)
    if (item.execution === 'task') {
      const task = response['result']
      if (!isObject(task) || typeof task['task_id'] !== 'string' || task['plugin_id'] !== item.plugin.id || task['action_id'] !== item.action) throw new Error('invalid_task')
      message.success('扩展任务已启动')
    }
  } catch (error) {
    if (error instanceof BridgeError && error.code === 'stale_generation') {
      message.error('插件版本或运行环境已变化，请重新选择扩展动作。')
      void extensions.refresh()
    } else message.error(error instanceof Error ? error.message : String(error))
  } finally {
    const next = new Set(busy.value); next.delete(key); busy.value = next
  }
}
</script>

<template>
  <NButton v-for="item in items" :key="JSON.stringify([item.plugin.id, item.id])" class="icon-btn" quaternary
    :title="item.label" :aria-label="item.label" :disabled="busy.has(JSON.stringify([item.plugin.id, item.id]))" @click="invoke(item)">
    <template #icon><Puzzle :size="16" /></template>
  </NButton>
</template>
