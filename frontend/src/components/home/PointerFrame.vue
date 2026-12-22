<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

const frame = ref<HTMLElement>()
const motion = ref<HTMLElement>()
let pointerMode: MediaQueryList | undefined
let raf = 0

function reset() {
  cancelAnimationFrame(raf)
  raf = 0
  motion.value?.style.removeProperty('--point-x')
  motion.value?.style.removeProperty('--point-y')
}

function move(event: PointerEvent) {
  if (event.pointerType !== 'mouse' || !pointerMode?.matches) return
  cancelAnimationFrame(raf)
  raf = requestAnimationFrame(() => {
    raf = 0
    const rect = frame.value?.getBoundingClientRect()
    if (!rect?.width || !rect.height || !motion.value) return
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) { reset(); return }
    const offset = (distance: number, span: number) => Math.max(-2, Math.min(2, (distance / span - .5) * 4))
    motion.value.style.setProperty('--point-x', offset(event.clientX - rect.left, rect.width) + 'px')
    motion.value.style.setProperty('--point-y', offset(event.clientY - rect.top, rect.height) + 'px')
  })
}

onMounted(() => {
  pointerMode = matchMedia('(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)')
  pointerMode.addEventListener('change', reset)
})
onBeforeUnmount(() => {
  reset()
  pointerMode?.removeEventListener('change', reset)
})
</script>

<template>
  <div ref="frame" class="pointer-frame" @pointermove="move" @pointerleave="reset" @pointercancel="reset">
    <div ref="motion" class="pointer-motion"><slot /></div>
  </div>
</template>

<style scoped>
.pointer-frame { min-width: 0; }
@media (hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference) {
  .pointer-motion { transform: translate(var(--point-x, 0px), var(--point-y, 0px)); transition: transform var(--ease); }
}
</style>