<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ChatLineSquare, Microphone, Top } from '@element-plus/icons-vue'
import { useInterviewStore } from '../../stores/interview'
import type { VoiceCapture } from '../../composables/useVoiceCapture'
import type { QuestionSpeech } from '../../composables/useQuestionSpeech'
import VoiceControls from './VoiceControls.vue'
import LiveVoiceAnswer from './LiveVoiceAnswer.vue'
import QuestionPlayback from './QuestionPlayback.vue'

const props = defineProps<{ capture: VoiceCapture; speech: QuestionSpeech; live?: boolean; practice?: boolean }>()
const store = useInterviewStore()
const voice = ref(false)
const locked = computed(() => store.busy || !!store.pendingSync || store.submissionState !== 'idle')
const review = computed(() => props.capture.state === 'ready' && props.capture.transcription.status !== 'pending')
const editable = computed(() => !voice.value || (!props.live && review.value))
const question = computed(() => store.messages.at(-1)?.text ?? '')

function readQuestion() {
  props.capture.pausePreview()
  props.speech.play(question.value)
}

function switchMode(next: boolean) {
  if (props.live && next && !store.capabilities.supportsAsr) return
  if (voice.value === next) return
  if (!next) {
    if (props.capture.state === 'recording') props.capture.stop()
    else if (props.capture.state === 'requesting') props.capture.cancel()
    props.capture.pausePreview()
  }
  voice.value = next
}

watch(() => props.capture.transcription, result => {
  if (result.status !== 'ready') return
  if (!store.draft.trim() || window.confirm('要用转写结果替换当前文字草稿吗？')) store.draft = result.text
})
watch(() => store.snapshot?.turn, () => { voice.value = false })
const input = ref<HTMLTextAreaElement>()
const touch = window.matchMedia('(max-width: 767px), (pointer: coarse)')
const composing = ref(false)

function resize() {
  const el = input.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = el.scrollHeight + 'px'
}
watch([() => store.draft, editable], resize, { flush: 'post' })
onMounted(resize)

function send() {
  if (composing.value || locked.value || !store.draft.trim() || !editable.value) return
  if (voice.value) {
    const { audio, transcription } = props.capture
    if (!audio) return
    void store.act('answer', {
      modality: 'voice', audio, transcription,
      originalText: transcription.text ?? store.draft, finalText: store.draft,
    })
  } else {
    if (props.capture.audio && !window.confirm('提交文字后会丢弃本题录音，确认提交吗？')) return
    void store.act('answer')
  }
}

function onKey(event: KeyboardEvent) {
  if (voice.value || event.key !== 'Enter' || event.shiftKey || event.isComposing || composing.value
    || event.keyCode === 229 || touch.matches) return
  event.preventDefault()
  if (!event.repeat) send()
}
</script>

<template>
  <div class="editor">
    <div class="tools">
      <div class="modes" role="group" aria-label="回答方式">
        <button type="button" :aria-pressed="!voice" :disabled="locked" @click="switchMode(false)">
          <ChatLineSquare aria-hidden="true" />文字回答
        </button>
        <button type="button" :aria-pressed="voice" :disabled="locked || (live && !store.capabilities.supportsAsr)"
          :title="live && !store.capabilities.supportsAsr ? '服务端未启用语音识别，可使用文字回答' : undefined" @click="switchMode(true)">
          <Microphone aria-hidden="true" />语音回答
        </button>
      </div>
      <QuestionPlayback :speech="speech" :locked="capture.active || locked" @play="readQuestion" />
    </div>
    <LiveVoiceAnswer v-if="voice && live" :capture="capture" :locked="locked" :practice="practice" @silence="speech.stop()" @fallback="switchMode(false)" />
    <fieldset v-else-if="voice" class="voice-lock" :disabled="locked" aria-label="录音操作"><VoiceControls :capture="capture" @start="speech.stop(); capture.start()"
      @preview="speech.stop(); capture.listen()" @fallback="switchMode(false)" /></fieldset>
    <p v-if="editable" class="draft-note" id="answer-scope">{{ store.pendingSync === 'answer' ? '回答已接受 · 等待进度同步' : practice ? '提交即确认本版回答用于本场复盘。未提交草稿仅保留在此页。' : '未提交草稿 · 只在当前页面保留' }}</p>
    <textarea v-if="editable" aria-describedby="answer-scope" ref="input" v-model="store.draft" aria-label="输入回答" rows="2" autocomplete="off"
      :placeholder="voice ? '填写或编辑要提交的回答…' : '在这里输入你的回答…'" :readonly="locked" @keydown="onKey"
      @compositionstart="composing = true" @compositionend="composing = false"></textarea>
    <div v-if="editable" class="actions">
      <span v-if="!voice" class="keys">{{ practice ? 'Enter 提交并确认' : 'Enter 发送' }}<span aria-hidden="true">　·　</span>Shift + Enter 换行</span>
      <button class="btn primary" type="button" :data-testid="practice ? 'practice-submit' : undefined" :disabled="!store.draft.trim() || locked" @click="send">
        {{ store.busy ? '提交中' : practice ? '提交并确认回答' : voice ? '确认并提交回答' : '发送回答' }}<Top aria-hidden="true" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.editor {
  border: 1px solid var(--silver); background: var(--elevated); border-radius: 18px;
  padding: 10px 16px 12px; box-shadow: var(--shadow);
  max-height: 52dvh; overflow-y: auto;
}
.voice-lock { min-width: 0; border: 0; margin: 0; padding: 0; }
.tools, .modes, .modes button { display: flex; align-items: center; }
.tools { justify-content: space-between; flex-wrap: wrap; gap: 4px; margin-bottom: 8px; }
.modes { padding: 3px; gap: 2px; border-radius: 12px; background: var(--bg); }
.modes button { gap: 5px; padding: 0 11px; color: var(--secondary); font-size: 13px; min-height: 31px; border-radius: 9px; }
.modes [aria-pressed="true"] { background: var(--surface); color: var(--text); font-weight: 600; box-shadow: var(--shadow); }
.modes [aria-pressed="true"] svg { color: var(--accent-hover); }
.modes svg { width: 16px; }
.modes button:hover { color: var(--accent-hover); }
.editor:focus-within { border-color: var(--accent); }
textarea {
  display: block; width: 100%; border: 0; background: none; padding: 0; resize: none;
  line-height: 1.55; font-size: 16px; max-height: min(28dvh, 155px); outline: none;
}
textarea::placeholder { color: var(--secondary); }
.actions { display: flex; align-items: center; gap: 10px; margin-top: 6px; }
.draft-note { text-align: start; font-size: 12px; color: var(--secondary); margin-bottom: 5px; }
.keys { font-size: 13px; color: var(--secondary); }
.btn { margin-left: auto; min-height: 38px; padding-inline: 18px; font-size: 14px; }
.btn svg { width: 16px; }
@media (max-width: 767px), (pointer: coarse) {
  .keys { display: none; }
  .btn { min-height: 44px; }
  .editor { padding: 10px 12px; }
  .modes button { min-height: 36px; padding-inline: 7px; gap: 3px; }
  .tools { margin-bottom: 5px; }
}
@media (max-height: 520px) {
  textarea { max-height: 18dvh; }
  .editor { padding-block: 6px; }
  .actions { margin-top: 0; }
}
</style>
