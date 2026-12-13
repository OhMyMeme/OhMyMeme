<script setup lang="ts">
import { ref } from 'vue'
import { NConfigProvider, NMessageProvider, NDialogProvider, darkTheme, zhCN, dateZhCN } from 'naive-ui'
import { naiveThemeOverrides } from '../../shared/naive-theme'
import WorkspacePanels from './WorkspacePanels.vue'

const panel = ref<'settings' | null>('settings')
</script>

<template>
  <NConfigProvider :theme="darkTheme" :theme-overrides="naiveThemeOverrides" :locale="zhCN" :date-locale="dateZhCN">
    <NMessageProvider placement="bottom">
      <NDialogProvider>
        <WorkspacePanels :panel="panel" @close="panel = null" />
      </NDialogProvider>
    </NMessageProvider>
  </NConfigProvider>
</template>
