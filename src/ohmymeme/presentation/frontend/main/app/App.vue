<script setup lang="ts">
import { NConfigProvider, NMessageProvider, NDialogProvider, darkTheme, zhCN, dateZhCN } from 'naive-ui'
import MainWindow from './MainWindow.vue'
import FloatingPanel from '../features/floating/FloatingPanel.vue'
import { naiveThemeOverrides } from '../../shared/naive-theme'

const floating = new URLSearchParams(window.location.search).get('window') === 'floating'
</script>

<template>
  <NConfigProvider :theme="darkTheme" :theme-overrides="naiveThemeOverrides" :locale="zhCN" :date-locale="dateZhCN">
    <NMessageProvider placement="bottom">
      <NDialogProvider>
        <FloatingPanel v-if="floating" />
        <MainWindow v-else />
      </NDialogProvider>
    </NMessageProvider>
  </NConfigProvider>
</template>
