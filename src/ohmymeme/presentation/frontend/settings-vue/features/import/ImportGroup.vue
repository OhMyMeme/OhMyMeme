<script setup lang="ts">
import ExtensionSlot from '../plugins/ExtensionSlot.vue'
</script>

<template>
  <div class="section">
    <div class="section-title">导入表情包</div>
    <p style="font-size:12px;color:var(--gray-11)">通过已安装扩展提供的导入功能添加表情包。</p>
    <ExtensionSlot slot="imports" />
  </div>
</template>
