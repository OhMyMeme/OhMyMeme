<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import lottie from 'lottie-web/build/player/lottie_light'
import type { AnimationItem } from 'lottie-web'

const props = defineProps<{ visible: boolean; ready: boolean; animationSrc: string; background: string }>()
const emit = defineEmits<{ dismiss: [] }>()
const skipped = ref(false)
const container = ref<HTMLElement | null>(null)
let player: AnimationItem | null = null

function destroyPlayer() {
  player?.destroy()
  player = null
}

watch(() => [props.visible, props.ready, container.value] as const, ([visible, ready]) => {
  if (!visible || !ready || !container.value || player) return
  try {
    player = lottie.loadAnimation({
      container: container.value, renderer: 'svg', loop: false, autoplay: true,
      path: props.animationSrc, rendererSettings: { preserveAspectRatio: 'xMidYMid meet' },
    })
    player.setSubframe(true)
    player.addEventListener('complete', () => emit('dismiss'))
    player.addEventListener('data_failed', () => emit('dismiss'))
    player.addEventListener('error', () => emit('dismiss'))
  } catch {
    destroyPlayer()
    emit('dismiss')
  }
}, { flush: 'post', immediate: true })

onBeforeUnmount(destroyPlayer)

function skipStartup(event: MouseEvent) {
  // 已开始的淡出也要立刻隐藏，避免遮罩继续挡住操作。
  const overlay = event.currentTarget as HTMLElement
  overlay.style.display = 'none'
  skipped.value = true
  destroyPlayer()
  emit('dismiss')
}
</script>

<template>
  <Transition name="startup-fade" :css="!skipped" @after-leave="destroyPlayer">
    <div v-if="visible" id="startup-anim" :style="{ background }" @click="skipStartup">
      <div ref="container" class="startup-animation"></div>
    </div>
  </Transition>
</template>
