<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useVoiceCapture } from '../composables/useVoiceCapture'
import { useQuestionSpeech } from '../composables/useQuestionSpeech'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute } from 'vue-router'
import { ElDialog } from 'element-plus'
import { DArrowRight, List, Tickets } from '@element-plus/icons-vue'
import { useInterviewStore } from '../stores/interview'
import InterviewHeader from '../components/interview/InterviewHeader.vue'
import InterviewProgressRail from '../components/interview/InterviewProgressRail.vue'
import InterviewInfoPanel from '../components/interview/InterviewInfoPanel.vue'
import ConversationPane from '../components/interview/ConversationPane.vue'
import AnswerComposer from '../components/interview/AnswerComposer.vue'
import OperationNotice from '../components/interview/OperationNotice.vue'
import EndInterviewDialog from '../components/interview/EndInterviewDialog.vue'

const store = useInterviewStore()
const route = useRoute()
const conversation = ref<InstanceType<typeof ConversationPane>>()
const ending = ref(false)
const panel = ref<'progress' | 'info'>()
const returning = ref(false)
const capture = useVoiceCapture()
const speech = useQuestionSpeech()

function discardMedia() {
  capture.cancel()
  speech.stop()
}

function interruptMedia() {
  if (capture.state === 'requesting') capture.cancel()
  else if (capture.state === 'recording') capture.stop()
  capture.pausePreview()
  speech.stop()
}

function handleVisibility() {
  if (document.hidden) interruptMedia()
}

watch(ending, visible => { if (visible) interruptMedia() })
watch(() => store.snapshot?.endedAt, ended => { if (ended) ending.value = false })
watch(() => store.snapshot?.turn, discardMedia)
watch(() => store.pendingSync, pending => { if (pending) discardMedia() })
watch(() => store.snapshot?.endedAt, discardMedia)

function locate(index: number, followUp: boolean) {
  panel.value = undefined
  conversation.value?.locate(index, followUp)
}

function skip() {
  if (hasDraft() && !window.confirm('跳过会丢弃本题草稿和录音，确认跳过吗？')) return
  interruptMedia()
  void store.act('skip')
}

const hasDraft = () => !!store.draft.trim() || store.busy || capture.active || !!capture.audio
function beforeUnload(event: BeforeUnloadEvent) {
  if (hasDraft()) {
    event.preventDefault()
    event.returnValue = true
  }
}
const canLeave = () => !hasDraft() || window.confirm('离开后未提交的草稿和录音将丢失，确认离开吗？')
onBeforeRouteLeave(canLeave)
onBeforeRouteUpdate(to => to.path === route.path || canLeave())
onMounted(async () => {
  window.addEventListener('beforeunload', beforeUnload)
  window.addEventListener('pagehide', discardMedia)
  document.addEventListener('visibilitychange', handleVisibility)
  await store.open(String(route.params.sessionId ?? ''))
  if (!returning.value && store.job) document.title = '知面 · ' + store.job.name + ' · 演示面试'
})
onBeforeUnmount(() => {
  returning.value = true
  window.removeEventListener('beforeunload', beforeUnload)
  window.removeEventListener('pagehide', discardMedia)
  document.removeEventListener('visibilitychange', handleVisibility)
  discardMedia()
  store.release()
})
</script>

<template>
  <div class="workspace">
    <InterviewHeader @end="ending = true" />
    <main v-if="store.snapshot && store.job" class="columns">
      <aside class="left">
        <InterviewProgressRail :session="store.snapshot" @locate="locate" />
      </aside>
      <section class="dialogue panel" aria-label="演示面试">
        <div class="toolbar">
          <button type="button" class="text-link progress" aria-haspopup="dialog" @click="panel = 'progress'">
            <List aria-hidden="true" />进度
          </button>
          <h2 v-if="store.snapshot.endedAt">演示已结束</h2>
          <h2 v-else-if="store.current">
            <span class="question-count">主问题 {{ store.snapshot.current + 1 }} / {{ store.snapshot.steps.length }}</span>
            <span>{{ store.current.stage }}</span>
            <b v-if="store.current.followUp === 'current'">当前为追问</b>
          </h2>
          <h2 v-else>已完成全部问题</h2>
          <button v-if="store.current && !store.snapshot.endedAt && store.capabilities.supportsSkip"
            type="button" class="text-link skip-question" :disabled="store.busy || !!store.pendingSync" @click="skip">
            跳过<span>{{ store.current.followUp ? '追问' : '本题' }}</span><DArrowRight aria-hidden="true" />
          </button>
          <button type="button" class="text-link info" aria-haspopup="dialog" @click="panel = 'info'">
            <Tickets aria-hidden="true" />信息
          </button>
        </div>
        <ConversationPane ref="conversation" />
        <footer>
          <OperationNotice v-if="!ending" :busy="store.busy" :accepted="!!store.pendingSync" :error="store.error" @retry="store.syncAccepted()" />
          <div v-if="store.snapshot.endedAt" class="summary">
            <p>已回答 {{ store.snapshot.answered }} 题，跳过 {{ store.snapshot.skipped }} 题（含追问）。不生成评分或报告。</p>
            <RouterLink class="btn" :to="{ name: 'prepare', params: { jobId: store.job.id } }">返回面试准备</RouterLink>
          </div>
          <AnswerComposer v-else-if="store.current" :capture="capture" :speech="speech" />
          <button v-else-if="!store.pendingSync" class="btn primary" type="button" @click="ending = true">完成演示</button>
        </footer>
      </section>
      <aside class="right">
        <InterviewInfoPanel :job="store.job" :dimensions="store.snapshot.endedAt ? [] : store.snapshot.dimensions" />
      </aside>
      <ElDialog :model-value="!!panel" class="notice-dialog interview-panel"
        :title="panel === 'progress' ? '面试流程' : '面试信息'" width="min(340px, calc(100% - 32px))"
        append-to-body align-center destroy-on-close @update:model-value="panel = undefined">
        <InterviewProgressRail v-if="panel === 'progress'" compact :session="store.snapshot" @locate="locate" />
        <InterviewInfoPanel v-else-if="panel === 'info'" compact :job="store.job"
          :dimensions="store.snapshot.endedAt ? [] : store.snapshot.dimensions" />
      </ElDialog>
      <EndInterviewDialog v-model="ending" :has-audio="capture.active || !!capture.audio" />
    </main>
    <main v-else class="empty">
      <p v-if="store.loading" role="status">正在恢复演示进度…</p>
      <template v-else>
        <h2>未找到演示会话</h2>
        <p>{{ store.error }}</p>
        <RouterLink class="btn primary" to="/jobs">返回岗位选择</RouterLink>
      </template>
    </main>
  </div>
</template>

<style scoped>
.workspace {
  height: 100vh; height: 100dvh; min-height: 380px; display: grid;
  grid-template-rows: auto minmax(0, 1fr);
}
.empty { margin: auto; padding: 24px; text-align: center; }
.empty p { margin-block: 16px 24px; }
.columns {
  display: grid; grid-template-columns: clamp(204px, 15vw, 248px) minmax(0, 1fr) clamp(236px, 17.3vw, 280px);
  width: min(1600px, 100% - 48px); margin-inline: auto; padding-block: clamp(16px, 2.6vh, 30px);
}
aside { overflow: auto; padding-block: 20px; }
.left { padding-right: clamp(16px, 1.6vw, 28px); }
.right { padding-left: clamp(20px, 2vw, 32px); }
.dialogue {
  --inset: clamp(24px, 3vw, 44px);
  min-height: 0; display: grid; grid-template-rows: auto minmax(0, 1fr) auto;
  grid-template-columns: minmax(0, 1fr); overflow: hidden;
}
.toolbar { display: flex; align-items: center; gap: 16px; min-height: 56px; border-bottom: 1px solid var(--border); padding: 0 28px; }
h2 { font-size: 16px; margin-right: auto; }
h2 span { margin-left: 5px; }
.question-count { color: var(--accent); font-variant-numeric: tabular-nums; }
h2 b { display: inline-block; margin-left: 8px; background: var(--brand-soft); color: var(--accent); border-radius: 7px; font-size: 13px; padding: 3px 7px; }
.text-link { gap: 5px; }
.skip-question { gap: 0; }
.skip-question svg { margin-left: 4px; }
.progress, .info { display: none; }
footer { padding: 8px var(--inset) 22px; text-align: center; }
footer > * { margin: auto; max-width: 760px; }
.summary { display: flex; gap: 12px; justify-content: space-between; align-items: center; flex-wrap: wrap; font-size: 14px; }
.summary .btn { min-height: 44px; }
:global(.interview-panel.el-dialog) { max-height: 75dvh; overflow-y: auto; }
@media (max-width: 1279px) {
  .columns { grid-template-columns: 204px minmax(0, 1fr); }
  .right { display: none; }
  .info { display: inline-flex; }
}
@media (max-width: 1023px) {
  .columns { grid-template-columns: minmax(0, 1fr); }
  .left { display: none; }
  .progress { display: inline-flex; }
}
@media (max-width: 767px) {
  .columns { width: 100%; padding: 0; }
  .dialogue { --inset: 16px; border: 0; border-radius: 0; }
  .toolbar { padding-inline: 16px; min-height: 46px; gap: 10px; flex-wrap: wrap; }
  h2 { font-size: 14px; }
  h2 span { margin-left: 0; }
  h2 b { margin-left: 3px; padding: 2px 4px; }
  .text-link { font-size: 13px; }
  .skip-question span, .skip-question svg { display: none; }
  footer { padding-block: 6px max(12px, env(safe-area-inset-bottom)); }
  .summary { justify-content: center; }
  :global(.interview-panel.el-dialog) {
    align-self: end; margin-bottom: 0; border-radius: 20px 20px 0 0; width: 100%; max-height: 70dvh;
  }
}
</style>
