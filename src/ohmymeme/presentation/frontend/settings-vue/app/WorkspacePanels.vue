<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, useId, watch } from 'vue'
import { NButton, NModal, useMessage } from 'naive-ui'
import { RefreshCw, X } from '@lucide/vue'
import { activeGroup, dirty, invalidateSettingsDraft, loadSettings, registerMessage, save } from '../shared/store'
import ExtensionManager from '../features/plugins/ExtensionManager.vue'
import SettingsShell from './SettingsShell.vue'
import panelStyles from './style.css?inline'

const props = defineProps<{ panel: 'settings' | 'plugins' | null }>()
const emit = defineEmits<{ close: [] }>()

const unregisterMessage = registerMessage(useMessage())
onUnmounted(unregisterMessage)

const displayedPanel = ref<'settings' | 'plugins'>('settings')
const title = computed(() => displayedPanel.value === 'settings' ? '设置' : '插件')
const titleId = useId()
const discardTitleId = useId()
const discardDescriptionId = useId()
const discardOpen = ref(false)
const ready = ref(false)
const failed = ref(false)
const extensionManager = ref<InstanceType<typeof ExtensionManager> | null>(null)

// 每次打开都从持久配置加载，关闭后丢弃尚未返回的响应。
watch(() => props.panel, (panel, _previous, onCleanup) => {
  discardOpen.value = false
  if (!panel) return
  displayedPanel.value = panel
  activeGroup.value = 'base'
  ready.value = false
  failed.value = false
  if (panel === 'plugins') { ready.value = true; return }

  let current = true
  let retryTimer: ReturnType<typeof setTimeout> | undefined
  let attempts = 0
  onCleanup(() => {
    current = false
    if (panel === 'settings') invalidateSettingsDraft()
    clearTimeout(retryTimer)
  })

  async function initialize() {
    const ok = await loadSettings(() => current).catch(() => false)
    if (!current) return
    if (ok) {
      ready.value = true
    } else if (++attempts < 20) {
      retryTimer = setTimeout(initialize, 200)
    } else {
      failed.value = true
    }
  }
  void initialize()
}, { immediate: true })

function requestClose() {
  if (props.panel === 'settings' && ready.value && dirty.value) {
    discardOpen.value = true
  } else if (props.panel) {
    emit('close')
  }
}

async function discardAndClose() {
  discardOpen.value = false
  dirty.value = false
  await nextTick()
  emit('close')
}

function saveFromShortcut(event: KeyboardEvent) {
  if (event.key !== 'Enter' || !event.ctrlKey) return
  if (props.panel !== 'settings' || !ready.value || discardOpen.value || event.defaultPrevented || event.isComposing) return
  event.preventDefault()
  if (!event.repeat) void save()
}
</script>

<template>
  <Teleport to="head"><component :is="'style'" v-text="panelStyles" /></Teleport>

  <NModal :show="panel !== null" :mask-closable="false" transform-origin="center" @update:show="!$event && requestClose()">
    <div class="workspace-panel" role="dialog" aria-modal="true" :aria-labelledby="titleId" @keydown.capture="saveFromShortcut">
      <header class="workspace-panel-header">
        <h1 :id="titleId">{{ title }}</h1>
        <div class="workspace-panel-actions">
          <NButton v-if="displayedPanel === 'plugins'" quaternary class="workspace-panel-close" aria-label="刷新插件来源" title="刷新插件来源" @click="extensionManager?.refresh()">
            <RefreshCw :size="16" aria-hidden="true" />
          </NButton>
          <NButton quaternary class="workspace-panel-close" :aria-label="`关闭${title}`" @click="requestClose">
            <X :size="18" aria-hidden="true" />
          </NButton>
        </div>
      </header>
      <template v-if="ready">
        <SettingsShell v-if="displayedPanel === 'settings'" @close="requestClose" />
        <div v-else-if="panel === 'plugins'" class="plugins-panel-content"><ExtensionManager ref="extensionManager" /></div>
      </template>
      <p v-else-if="failed" class="workspace-panel-status" role="alert">无法连接应用后端，请关闭后重试。</p>
      <p v-else class="workspace-panel-status" role="status">正在加载{{ title }}…</p>
    </div>
  </NModal>

  <NModal v-model:show="discardOpen" :mask-closable="false" transform-origin="center">
    <div class="settings-discard-dialog" role="dialog" aria-modal="true" :aria-labelledby="discardTitleId" :aria-describedby="discardDescriptionId">
      <h2 :id="discardTitleId">有未保存的更改</h2>
      <p :id="discardDescriptionId">关闭设置将放弃当前未保存的更改。</p>
      <div class="settings-discard-actions">
        <NButton @click="discardOpen = false">取消</NButton>
        <NButton type="warning" @click="discardAndClose">放弃并关闭</NButton>
      </div>
    </div>
  </NModal>
</template>
