<script setup lang="ts">
defineProps<{ visible: boolean; videoReady: boolean; videoSrc: string; background: string }>()
defineEmits<{ dismiss: [] }>()
</script>

<template>
  <Transition name="startup-fade">
    <div v-if="visible" id="startup-anim" :style="{ background }" @click="$emit('dismiss')">
      <video v-if="videoReady" :src="videoSrc" autoplay muted playsinline @ended="$emit('dismiss')"></video>
    </div>
  </Transition>
</template>
