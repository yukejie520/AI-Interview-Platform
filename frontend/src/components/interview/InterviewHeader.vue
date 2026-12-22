<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { Monitor, Timer } from '@element-plus/icons-vue'
import AppearanceMenu from '../AppearanceMenu.vue'
import { useInterviewStore } from '../../stores/interview'

const store = useInterviewStore()
defineEmits<{ end: [] }>()
const live = computed(() => store.mode === 'live')
const now = ref(Date.now())
const tick = window.setInterval(() => { now.value = Date.now() }, 1000)
onUnmounted(() => window.clearInterval(tick))
const elapsed = computed(() => {
  const s = store.snapshot
  if (!s) return ''
  const seconds = Math.max(0, Math.floor(((s.endedAt ?? now.value) - s.startedAt) / 1000))
  const parts = [Math.floor(seconds / 60) % 60, seconds % 60]
  if (seconds >= 3600) parts.unshift(Math.floor(seconds / 3600))
  return parts.map(part => String(part).padStart(2, '0')).join(':')
})
</script>

<template>
  <header>
    <div class="bar">
      <RouterLink class="brand" to="/" aria-label="知面 首页"><span></span>知面</RouterLink>
      <h1>{{ store.job?.name ?? '面试工作台' }}</h1>
      <span class="badge">{{ live ? '正式面试 · 真实服务' : '演示模式 · 预设内容' }}</span>
      <span class="connection"><Monitor aria-hidden="true" />{{ live ? (store.snapshot ? '本地后端' : '连接后端') : '本地演示' }}</span>
      <span v-if="elapsed" class="clock" role="timer" :title="live ? '本地累计用时' : '本地演示累计用时'">
        <Timer aria-hidden="true" /><span class="sr-only">{{ live ? '累计用时' : '本地累计用时' }}</span>{{ elapsed }}
      </span>
      <AppearanceMenu />
      <button v-if="store.snapshot && !store.snapshot.endedAt" type="button" class="btn"
        aria-haspopup="dialog" :disabled="store.busy || !!store.pendingSync || store.submissionState !== 'idle'" @click="$emit('end')">结束面试</button>
      <span v-else-if="store.snapshot">已结束</span>
    </div>
  </header>
</template>

<style scoped>
header { z-index: 4; background: var(--content); border-bottom: 1px solid var(--border); }
.bar, .brand, .clock, .connection { display: flex; align-items: center; }
.bar {
  margin: auto; width: min(1600px, 100% - 48px); min-height: clamp(60px, 4.4vw, 68px);
  gap: 16px; font-size: 14px;
}
.brand { gap: 8px; font-size: 20px; font-weight: 700; letter-spacing: -.6px; }
.brand span { width: 32px; aspect-ratio: 1; background: var(--accent); mask: url('../../assets/voice.svg') center / contain no-repeat; }
h1 { border-left: 1px solid var(--silver); padding-left: 18px; font-size: 16px; font-weight: 600; }
.badge { color: var(--accent); background: var(--brand-soft); border-radius: var(--pill); padding: 4px 11px; font-weight: 550; font-size: 13px; }
.connection, .clock { gap: 6px; color: var(--secondary); }
.connection { margin-left: auto; }
.clock { font-variant-numeric: tabular-nums; color: var(--text); font-weight: 550; }
svg { width: 17px; }
.btn { padding-inline: 18px; min-height: 38px; font-size: 14px; font-weight: 500; }
.btn:hover { color: var(--accent); border-color: currentColor; }
@media (max-width: 900px) {
  .bar { gap: 8px; }
  h1 { font-size: 14px; padding-left: 10px; }
  .connection { font-size: 13px; }
}
@media (max-width: 767px) {
  .bar { width: calc(100% - 32px); padding-block: 6px 10px; flex-wrap: wrap; gap: 4px 8px; font-size: 13px; }
  .brand { font-size: 17px; gap: 4px; }
  .brand span { width: 25px; }
  .connection, .clock { gap: 4px; }
  .connection svg, .clock svg { display: none; }
  .btn { min-height: 36px; padding-inline: 11px; font-size: 13px; }
  h1 { order: 1; border: 0; padding: 0; flex: 1 0 48%; }
  .badge { order: 2; font-size: 12px; padding: 3px 8px; }
}
</style>
