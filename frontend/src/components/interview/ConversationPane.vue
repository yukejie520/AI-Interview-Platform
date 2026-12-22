<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { ArrowDown } from '@element-plus/icons-vue'
import { useInterviewStore } from '../../stores/interview'
import MessageBubble from './MessageBubble.vue'

const store = useInterviewStore()
const activeQuestion = computed(() => store.snapshot?.endedAt || !store.current ? undefined : [...store.messages].reverse().find(m => m.role === 'interviewer'))
const log = ref<HTMLElement>()
const away = ref(false)
const unread = ref(false)
let lastHeight = 0
let lastTop = 0

function track() {
  const el = log.value
  if (!el) return
  // 录音区展开、输入框增高时，滚动事件可能先于 ResizeObserver 到达。
  // 仍停留在原位置的读者应跟随底部，主动向上滚动才切换到历史阅读。
  const shrinking = el.clientHeight < lastHeight && el.scrollTop >= lastTop
  lastTop = el.scrollTop
  lastHeight = el.clientHeight
  if (shrinking && !away.value) return
  away.value = el.scrollHeight - el.scrollTop - el.clientHeight > 64
  if (!away.value) unread.value = false
}
function bottom() {
  if (log.value) log.value.scrollTop = log.value.scrollHeight
  track()
}
function locate(index: number, followUp: boolean) {
  const target = log.value?.querySelector('[data-question="' + index + '"][data-follow="' + followUp + '"]')
  target?.scrollIntoView({ block: 'start' })
  track()
}
defineExpose({ locate })
watch(() => store.messages, async () => {
  // Read the prior scroll intent before the new question changes the log height.
  if (away.value) { unread.value = true; return }
  await nextTick()
  bottom()
})
const observer = new ResizeObserver(() => {
  if (!away.value) bottom()
  else track()
})
onMounted(() => {
  if (log.value) observer.observe(log.value)
  bottom()
})
onUnmounted(() => observer.disconnect())
</script>

<template>
  <div class="pane">
    <div ref="log" class="log" tabindex="0" role="log" aria-label="面试对话" @scroll="track">
      <div class="thread">
        <p>{{ store.mode === 'live' ? '问题和追问由服务端生成，提交前请确认回答内容。' : '问题和追问均为预设内容，不会分析你的回答。' }}</p>
        <MessageBubble v-for="(message, index) in store.messages" :key="index" :message="message" :current="activeQuestion === message" />
      </div>
    </div>
    <button v-if="away" class="btn" type="button" @click="bottom">
      <ArrowDown aria-hidden="true" />{{ unread ? '有新消息 · 回到底部' : '回到底部' }}
    </button>
  </div>
</template>

<style scoped>
.pane { position: relative; min-height: 0; }
.log { overflow: auto; height: 100%; overscroll-behavior: contain; padding: 0 var(--inset); }
.log:focus-visible { outline-offset: -4px; }
.thread { margin: auto; max-width: 760px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 24px; padding-block: 20px 28px; }
p { text-align: center; font-size: 13px; }
.btn {
  position: absolute; bottom: 12px; left: 50%; translate: -50% 0; background: var(--elevated);
  box-shadow: var(--shadow-popup); min-height: 38px; padding-inline: 16px; font-size: 13px;
}
.btn svg { width: 14px; }
@media (max-width: 767px) { .thread { gap: 16px; padding-block: 14px 20px; } }
</style>
