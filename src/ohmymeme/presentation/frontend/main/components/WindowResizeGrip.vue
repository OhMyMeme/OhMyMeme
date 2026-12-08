<script setup lang="ts">
import { onMounted, onUnmounted } from 'vue'
import { api } from '../shared/bridge'

type Size = [width: number, height: number]
interface ResizeGesture {
  pointerId: number
  handle: HTMLElement
  x: number
  y: number
  width: number
  height: number
  latest: Size
  local: boolean
  released: boolean
}

let gesture: ResizeGesture | undefined
let pending: Size | undefined
let resizing = false
let disposed = false

// 合并指针移动，窗口原生调用按最新绝对尺寸串行提交。
async function flushSize() {
  if (resizing || disposed) return
  resizing = true
  try {
    while (pending && !disposed) {
      const [width, height] = pending
      pending = undefined
      await api('resize_main_window', Math.max(200, Math.round(width)), Math.max(100, Math.round(height))).catch(() => null)
    }
  } finally {
    resizing = false
  }
}

function submitSize(size: Size) {
  pending = size
  void flushSize()
}

// 优先交给支持边缘拖动的合成器，否则用 WebView 的绝对尺寸接口。
async function start(event: PointerEvent) {
  if (event.button !== 0 || gesture) return
  event.preventDefault()
  const handle = event.currentTarget as HTMLElement
  const width = window.innerWidth
  const height = window.innerHeight
  const current: ResizeGesture = {
    pointerId: event.pointerId, handle, x: event.screenX, y: event.screenY,
    width, height, latest: [width, height], local: false, released: false,
  }
  gesture = current
  try { handle.setPointerCapture?.(event.pointerId) } catch {}
  const native = await api('start_window_resize', 1, Math.round(current.x), Math.round(current.y)).catch(() => false)
  if (gesture !== current) return
  if (native) {
    stop()
    return
  }
  current.local = true
  if (current.latest[0] !== width || current.latest[1] !== height) submitSize(current.latest)
  if (current.released) stop()
}

function move(event: PointerEvent) {
  const current = gesture
  if (!current || current.released || current.pointerId !== event.pointerId) return
  const width = current.width + event.screenX - current.x
  const height = current.height + event.screenY - current.y
  if (width === current.latest[0] && height === current.latest[1]) return
  current.latest = [width, height]
  if (current.local) submitSize(current.latest)
}

// 松手后仍允许尚未返回的原生探测提交最后一次回退尺寸。
function finish(event: PointerEvent) {
  const current = gesture
  if (!current || current.pointerId !== event.pointerId) return
  move(event)
  current.released = true
  if (current.local) stop(event)
}

function captureLost(event: PointerEvent) {
  if (!gesture?.released) stop(event)
}

function stop(event?: PointerEvent) {
  const current = gesture
  if (!current || (event && event.pointerId !== current.pointerId)) return
  gesture = undefined
  if (current.handle.hasPointerCapture?.(current.pointerId)) current.handle.releasePointerCapture(current.pointerId)
}

function resizeWithKey(event: KeyboardEvent) {
  const dx = event.key === 'ArrowRight' ? 24 : event.key === 'ArrowLeft' ? -24 : 0
  const dy = event.key === 'ArrowDown' ? 24 : event.key === 'ArrowUp' ? -24 : 0
  if (!dx && !dy) return
  event.preventDefault()
  submitSize([window.innerWidth + dx, window.innerHeight + dy])
}

onMounted(() => window.addEventListener('blur', stopOnBlur))
function stopOnBlur() { stop() }
onUnmounted(() => {
  disposed = true
  pending = undefined
  stop()
  window.removeEventListener('blur', stopOnBlur)
})
</script>

<template>
  <button
    type="button"
    class="window-resize-grip"
    aria-label="调整窗口大小"
    aria-keyshortcuts="ArrowUp ArrowDown ArrowLeft ArrowRight"
    title="拖动调整窗口大小"
    @pointerdown="start"
    @pointermove="move"
    @pointerup="finish"
    @pointercancel="stop"
    @lostpointercapture="captureLost"
    @keydown="resizeWithKey"
  ></button>
</template>

<style scoped>
.window-resize-grip {
  position: fixed;
  right: 0;
  bottom: 0;
  z-index: 30;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  color: var(--gray-10);
  background: transparent;
  cursor: se-resize;
  touch-action: none;
}

.window-resize-grip::before,
.window-resize-grip::after {
  content: '';
  position: absolute;
  right: 3px;
  bottom: 3px;
  width: 5px;
  height: 5px;
  border-right: 1px solid currentColor;
  border-bottom: 1px solid currentColor;
}

.window-resize-grip::after { width: 9px; height: 9px; }
.window-resize-grip:hover { color: var(--gray-12); }
.window-resize-grip:focus-visible { outline-offset: -2px; }
</style>
