<script setup lang="ts">
import { ref } from 'vue'

defineProps<{ visible: boolean; videoReady: boolean; videoSrc: string; background: string }>()
const emit = defineEmits<{ dismiss: [] }>()
const skipped = ref(false)

function skipStartup(event: MouseEvent) {
  // 已开始的淡出也要立刻隐藏，避免遮罩继续挡住操作。
  const overlay = event.currentTarget as HTMLElement
  overlay.style.display = 'none'
  skipped.value = true
  emit('dismiss')
}
</script>

<template>
  <Transition name="startup-fade" :css="!skipped">
    <div v-if="visible" id="startup-anim" :style="{ background }" @click="skipStartup">
      <video v-if="videoReady" :src="videoSrc" autoplay muted playsinline @ended="$emit('dismiss')"></video>
    </div>
  </Transition>
</template>
