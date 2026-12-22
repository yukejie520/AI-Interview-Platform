<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch, watchEffect } from 'vue'
import { newIdempotencyKey } from '../../api/client'
import { readAssessment, writeAssessment } from '../../api/assessment'
import type { ReceiptAction, ReceiptWorkbench } from '../../api/assessment'

const props = defineProps<{ sessionId: string; version?: number; mode: string }>()
const emit = defineEmits<{gate: [value: {locked: boolean; warning: string; pilot: boolean; actionable: boolean} ]}>()
const data = ref<ReceiptWorkbench>()
const unavailable = ref(false)
const nonPilot = ref(false)
const versionFresh = computed(() => data.value && (props.version === undefined || data.value.sessionVersion === props.version))
const error = ref('')
const busy = ref(false)
const path = ref<'LOCK' | 'NONLOCK'>('LOCK')
const statement = ref('')
const pending = computed(() => data.value?.notice?.pathStatus === 'running' || data.value?.notice?.pathStatus === 'pending')
let control: AbortController | undefined
let timer: ReturnType<typeof setTimeout> | undefined
let disposed = false
type Frozen = { action: ReceiptAction; expectedVersion: number; reference: string; digest?: string; statement?: string }
let uncertain: { id: string; body: Frozen; identity: string; key: string } | undefined
const notice = computed(() => data.value?.notice)
const unresolvedAnswers = computed(() => data.value?.answers.filter(a => !a.confirmed && !a.revoked) ?? [])
const rootsToClose = computed(() => data.value?.roots.filter(root => root.canClose && !root.closed &&
  data.value?.answers.some(a => a.rootIndex === root.index && a.confirmed) &&
  data.value.answers.every(a => a.rootIndex !== root.index || a.confirmed)) ?? [])

const nextAnswer = computed(() => unresolvedAnswers.value[0])
const nextClose = computed(() => rootsToClose.value[0])
const gate = computed(() => {
  if (nonPilot.value) return {locked:false, warning:'', pilot:false, actionable:false}
  if (!versionFresh.value || unavailable.value || !data.value || typeof data.value.allowProvider !== 'boolean')
    return {locked:true, warning:'尚未读到本场最新的评估确认状态。', pilot:true, actionable:true}
  if (!data.value.allowProvider) return {locked:false, warning:'', pilot:true, actionable:false}
  const unclosed = data.value.roots.filter(r => !r.closed).length
  const missing = [unresolvedAnswers.value.length ? String(unresolvedAnswers.value.length)+' 条已受理原话尚未确认' : '',
    unclosed ? String(unclosed)+' 道主问题尚未确认完整作答机会（未答或跳过的题不应补记）' : ''].filter(Boolean)
  return {locked:busy.value || !!nextAnswer.value || !!nextClose.value || !notice.value?.acknowledged,
    warning:missing.join('；'), pilot:true, actionable:!!nextAnswer.value || !!nextClose.value}
})
watchEffect(() => emit('gate', gate.value))

async function refresh() {
  if (disposed) return
  control?.abort()
  if (timer !== undefined) clearTimeout(timer)
  let c: AbortController
  control = c = new AbortController()
  const id = props.sessionId
  try {
    const res = await readAssessment(id, c.signal)
    if (c.signal.aborted || id !== props.sessionId) return
    data.value = res
    unavailable.value = false
    nonPilot.value = false
    // If a write succeeded but its response was lost, reread its exact receipt before proceeding.
    if (uncertain && uncertain.id === id) {
      const b = uncertain.body
      if ((b.action === 'acknowledge' && !!res.notice && res.notice.noticeDigest === b.digest && res.notice.acknowledged)
       || (b.action === 'confirm' && res.answers.some(a => a.messageId === b.reference && a.sha256 === b.digest && a.confirmed))
       || (b.action === 'close' && res.roots.some(r => r.rootId === b.reference && r.closed))
       || (b.action === 'revoke' && res.answers.some(a => a.messageId === b.reference && a.revoked))) {
        uncertain = undefined; error.value = ''
      }
    }
    if (pending.value) timer = setTimeout(() => { void refresh() }, 1100)
  } catch (err) {
    if (!c.signal.aborted && id === props.sessionId) {
      const ordinary = !!err && typeof err === 'object' && 'code' in err && err.code === 'ASSESSMENT_NOT_ENABLED'
      nonPilot.value = ordinary; unavailable.value = !ordinary
      error.value = ordinary ? '' : '没有读到最新评估状态，请刷新记录后继续。'
    }
  }
}
watch(() => props.sessionId, () => { data.value = undefined; uncertain = undefined; statement.value = ''; unavailable.value = false; nonPilot.value = false; error.value = '' })
watch(() => [props.sessionId, props.version], () => { void refresh() }, { immediate: true })
onBeforeUnmount(() => { disposed = true; control?.abort(); if (timer !== undefined) clearTimeout(timer) })

async function apply(action: ReceiptAction, reference: string, digest?: string, bodyText?: string) {
  if (!data.value || busy.value || unavailable.value || !versionFresh.value || !data.value.allowProvider) return
  const id = props.sessionId
  const identity = JSON.stringify([action, reference, digest ?? null, bodyText ?? null])
  if (uncertain && uncertain.id === id && uncertain.identity !== identity) {
    error.value = '上一项确认还未收到明确结果。请使用同一个按钮重试。'
    return
  }
  const sent = uncertain?.id === id ? uncertain : {
    id, identity, key: newIdempotencyKey(),
    body: { action, expectedVersion: data.value.sessionVersion, reference, digest, statement: bodyText },
  }
  busy.value = true
  error.value = ''
  try {
    await writeAssessment(sent.id, sent.body, sent.key)
    uncertain = undefined
    await refresh()
  } catch (e) {
    const status = typeof e === 'object' && e && 'status' in e ? Number(e.status) : 0
    uncertain = status >= 400 && status < 500 ? undefined : sent
    error.value = e instanceof Error ? e.message : '确认未完成。'
    await refresh()
  } finally { busy.value = false }
}
</script>

<template>
  <section v-if="!nonPilot" class="receipt-panel" aria-label="本场评估确认" aria-live="polite">
    <p v-if="error" role="alert">{{ error }} <button type="button" class="text-link" @click="refresh">刷新记录</button></p>
    <p v-if="!versionFresh || unavailable || !data || typeof data.allowProvider !== 'boolean'" role="status">正在核对当前题目与记录。<button type="button" class="text-link" @click="refresh">重新读取</button></p>
    <p v-else-if="!data.allowProvider" class="quiet">本场未授权模型评估，可正常练习；不会生成正式成绩。</p>
    <template v-else>
    <div v-if="nextAnswer" class="step" data-testid="receipt-answer-panel">
      <b>确认刚才提交的原话 · 第 {{nextAnswer.rootIndex+1}} 题</b>
      <p class="verbatim">{{nextAnswer.text}}</p>
      <p>这版回答已被系统受理。请核对原文；确认后用于本场已授权的模型教学反馈与评估；仅上传录音或提交草稿不算原话确认。</p>
      <button type="button" data-testid="receipt-confirm" class="btn primary" :disabled="busy" @click="apply('confirm', nextAnswer.messageId, nextAnswer.sha256)">确认这版原话用于评估</button>
    </div>
    <div v-else-if="nextClose" class="step">
      <b>第 {{nextClose.index+1}} 题作答已结束</b>
      <p>服务端已结束本题及相应追问。只有确实获得充分作答机会且已答完时才确认。</p>
      <button type="button" data-testid="receipt-close" class="btn primary" :disabled="busy" @click="apply('close', nextClose.rootId)">确认本题及追问均有充分机会且已作答，继续</button>
    </div>
    <div v-else-if="notice && !notice.acknowledged" class="step">
      <b>开始作答前 · 本题完整提示</b>
      <p>{{ notice.question }}</p><p>{{ notice.additionalPrompt }}</p>
      <div v-if="notice.questionId === 'JAVA_025' && !notice.branch && !notice.acknowledged" class="step">
        <p v-if="pending">独立核验路线中。请等核验后再确认提示；也可以继续本场无路线评分环节。</p>
        <p v-else-if="notice.pathStatus === 'failed'">未核定技术路线，继续面试不意味着本题可以出分。</p>
        <template v-else>
          <label>我采用的主要保护边界
            <select v-model="path">
              <option value="LOCK">应用分布式锁</option><option value="NONLOCK">数据库或其他非锁方案</option>
            </select>
          </label>
          <textarea v-model="statement" rows="2" maxlength="1000" placeholder="请写明主要保护机制、保护什么，以及你的职责。" />
          <button type="button" class="text-link" :disabled="busy || statement.trim().length < 10" @click="apply('path', path, undefined, statement.trim())">提交路线，等待独立核验</button>
        </template>
      </div>
      <p v-if="notice.branch" role="status">当前已核定：{{ notice.branch === 'LOCK' ? '应用锁方案' : '非锁方案' }}</p>
      <button type="button" data-testid="receipt-ack" class="btn primary" :disabled="busy" @click="apply('acknowledge', notice.noticeDigest, notice.noticeDigest)">已读完整题面，开始作答</button>
    </div>
    <p v-else-if="notice" class="quiet">已确认本题提示。提交后，请核对原文，再继续面试。</p>
    <button v-if="data?.answers.some(a => a.confirmed)" type="button" class="text-link" :disabled="busy"
      @click="data && apply('revoke', data.answers.filter(a=>a.confirmed).slice(-1)[0]!.messageId, data.answers.filter(a=>a.confirmed).slice(-1)[0]!.sha256)">撤回最近确认的回答证据</button>
    </template>
  </section>
</template>
<style scoped>
.receipt-panel { display: grid; gap: 8px; margin-block: 8px; max-height: min(42dvh,340px); overflow: auto; }
.quiet { color: var(--secondary); font-size: 13px; }
.step { text-align:left; display: grid; gap: 5px; border: 1px solid var(--line); padding: 7px; border-radius: 9px; }
.step :is(textarea, select) { color: inherit; background: var(--surface); }
.verbatim { white-space: pre-wrap; max-height: 6em; overflow: auto; }
</style>

