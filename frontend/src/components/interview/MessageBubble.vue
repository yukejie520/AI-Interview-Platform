<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { CopyDocument } from '@element-plus/icons-vue'
import { useInterviewStore } from '../../stores/interview'
import type { InterviewMessage } from '../../types/interview'

const props = defineProps<{ message: InterviewMessage; current?: boolean }>()
const store = useInterviewStore()
const modality = computed(() => props.message.modality ?? props.message.answer?.modality)
const isVoice = computed(() => modality.value === 'voice')
const voiceLabel = computed(() => {
  const answer = props.message.answer
  if (answer?.modality === 'voice') return answer.transcription.status === 'ready' ? '转写已确认' : '手动填写'
  return '语音回答'
})
const time = computed(() => new Date(props.message.at))
const feedback = ref('')
let timer: number
async function copy() {
  try {
    await navigator.clipboard.writeText(props.message.text)
    feedback.value = '已复制'
  } catch {
    feedback.value = '请选中文本复制'
  }
  window.clearTimeout(timer)
  timer = window.setTimeout(() => { feedback.value = '' }, 2000)
}
onUnmounted(() => window.clearTimeout(timer))

// 只识别独立成行、成对的三反引号。所有文本均由 Vue 转义。
const blocks = computed(() => {
  const parts: { code: boolean; language?: string; text: string }[] = []
  const lines = props.message.text.split('\n')
  let start = 0
  for (let i = 0; i < lines.length; i++) {
    const fence = lines[i]!.match(/^```([\w+#.-]*)\s*$/)
    if (!fence) continue
    const end = lines.indexOf('```', i + 1)
    if (end < 0) break
    if (i > start) parts.push({ code: false, text: lines.slice(start, i).join('\n') })
    parts.push({ code: true, language: fence[1], text: lines.slice(i + 1, end).join('\n') })
    start = end + 1
    i = end
  }
  if (start < lines.length) parts.push({ code: false, text: lines.slice(start).join('\n') })
  return parts
})
</script>

<template>
  <p v-if="message.role === 'system'" class="status">{{ message.text }}</p>
  <article v-else :class="[message.role, { current }]" :data-question="message.question" :data-follow="message.followUp">
    <div class="meta">
      <span v-if="message.role === 'interviewer'" class="avatar" aria-hidden="true"></span>
      <strong>{{ message.role === 'interviewer' ? (store.mode === 'live' ? '面试官' : '演示面试官') : '已提交 · 我' }}</strong>
      <span v-if="isVoice">
        录音 · {{ voiceLabel }}
      </span>
      <span v-if="message.question !== undefined" class="label">
        主问题 {{ message.question + 1 }}{{ message.followUp ? (store.mode === 'live' ? ' · 追问' : ' · 预设追问') : '' }}
      </span>
      <span v-if="current" class="active-label">当前问题</span>
      <time :datetime="time.toISOString()" :title="time.toLocaleString()">
        {{ time.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false }) }}
      </time>
      <button type="button" aria-label="复制消息" title="复制消息" @click="copy">
        <CopyDocument aria-hidden="true" />
      </button>
      <span v-if="feedback" class="feedback" role="status">{{ feedback }}</span>
    </div>
    <div class="body">
      <template v-for="(block, index) in blocks" :key="index">
        <div v-if="block.code" class="code">
          <div v-if="block.language" class="language">{{ block.language }}</div>
          <pre tabindex="0"><code>{{ block.text }}</code></pre>
        </div>
        <div v-else class="text">{{ block.text }}</div>
      </template>
    </div>
  </article>
</template>

<style scoped>
.status { text-align: center; font-size: 13px; }
article { min-width: 0; scroll-margin: 16px; }
.meta { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; color: var(--secondary); font-size: 13px; }
strong { color: var(--text); font-size: 15px; }
.avatar { width: 28px; height: 28px; background: var(--accent); mask: url('../../assets/voice.svg') center / contain no-repeat; }
.meta button { width: 32px; height: 32px; display: grid; place-items: center; font-size: 16px; border-radius: 8px; }
.meta button:hover { background: var(--hover); color: var(--text); }
.body { line-height: 1.7; margin-top: 6px; overflow-wrap: anywhere; }
.text { white-space: pre-wrap; }
.interviewer .body { margin-left: 38px; }
.current { border: 1px solid var(--border); border-inline-start: 3px solid var(--accent); background: var(--surface); border-radius: var(--r-control); padding: clamp(10px, 1.5vw, 18px); }
.current .body { margin-left: 0; font-size: 17px; }
.active-label { color: var(--accent); font-weight: 650; }
.candidate { margin-left: auto; width: fit-content; max-width: 78%; }
.candidate .meta { justify-content: end; }
.candidate .body { background: var(--bg); padding: 12px 18px; border-radius: 16px 4px 16px 16px; }
.code { background: var(--bg); border: 1px solid var(--border); border-radius: var(--r-control); margin-block: 12px; }
.language { color: var(--secondary); font-size: 13px; padding: 6px 16px; border-bottom: 1px solid var(--border); }
pre { margin: 0; padding: 14px 16px; overflow-x: auto; font: 14px/1.65 ui-monospace, Consolas, monospace; }
@media (max-width: 767px) {
  .meta { gap: 6px; }
  .interviewer .body { margin-left: 0; }
  .candidate { max-width: 90%; }
  pre { font-size: 13px; padding: 10px; }
}
</style>
