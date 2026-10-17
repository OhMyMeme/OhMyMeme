<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { NConfigProvider, NMessageProvider, NDialogProvider, darkTheme, zhCN, dateZhCN } from 'naive-ui'
import { naiveThemeOverrides } from '../../shared/naive-theme'
import SettingsShell from './SettingsShell.vue'
import { loadSettings } from '../shared/store'

// 初始化状态：公共设置拉取成功后挂载 SettingsShell，
// 避免后端未就绪时注册 DOM 交互或触发子组件的 mounted 桥接调用
const ready = ref(false)
const failure = ref('')
let retries = 0
let retryTimer: ReturnType<typeof setTimeout> | null = null
let disposed = false

// 基础页面只依赖公共设置，扩展状态由各自通用容器加载。
async function init() {
  if (disposed) return
  let ok = false
  try {
    ok = await loadSettings()
  } catch (error) {
    console.error(error)
    ok = false
  }
  if (ok) {
    if (disposed) return
    failure.value = ''
    ready.value = true
    return
  }
  scheduleRetry('无法连接应用后端')
}

// 原 20 次 / 200ms 重试；超限给出可读失败文案，不再注册任何交互
function scheduleRetry(reason: string) {
  if (disposed || ready.value) return
  retries++
  if (retries < 20) {
    retryTimer = setTimeout(init, 200)
    return
  }
  failure.value = reason + '，请重启应用后重试'
}

onMounted(init)
onUnmounted(() => {
  disposed = true
  if (retryTimer) clearTimeout(retryTimer)
})

defineExpose({ ready, failure, init })
</script>

<template>
  <NConfigProvider :theme="darkTheme" :theme-overrides="naiveThemeOverrides" :locale="zhCN" :date-locale="dateZhCN">
    <NMessageProvider placement="bottom">
      <NDialogProvider>
        <SettingsShell v-if="ready" />
        <div v-else-if="failure" class="settings-load-failed" role="alert">{{ failure }}</div>
      </NDialogProvider>
    </NMessageProvider>
  </NConfigProvider>
</template>
