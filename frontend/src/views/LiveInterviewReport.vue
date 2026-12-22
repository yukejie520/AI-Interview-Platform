<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { newIdempotencyKey, requestJson } from '../api/client'
import { PRACTICE_RUBRIC_VERSION } from '../api/assessment'
import TeachingFeedbackPanel from '../components/report/TeachingFeedback.vue'
import { checkedTeaching, teachingInProgress, type TeachingFeedback } from '../components/report/teaching'
import InterviewReportView from './InterviewReportView.vue'
import DimensionRadar from '../components/report/DimensionRadar.vue'
import type { ReportPresentation, ReportState, Review } from '../components/report/presentation'
import { dimensions } from '../components/report/presentation'
const route = useRoute()
const report = ref<ReportPresentation>()
const practice = ref(false)
const error = ref('')
const boundary = ref('')
const total = ref<number>()
type PartialAtom = { atom: string; questionId: string; label: string; state: 'MET' | 'PARTIAL' | 'INCORRECT'; quote: string }
const partial = ref<PartialAtom[]>([])
type AxisRange = {
  key: string; label: string; status: 'range' | 'official' | 'pending' | 'not_applicable'
  decided: number; required: number | null; substantive: number
  lower: number | null; upper: number | null; reason?: string
}
type Feedback = { items: PartialAtom[]; practiceRanges?: AxisRange[]; teaching?: unknown }
const teaching = ref<TeachingFeedback>()
const retrying = ref(false)
const retryError = ref('')
let retryKey: string | undefined
const TEACHING_POLL_WINDOW = 8 * 60 * 1000
let pollDeadline = 0
let retryAbort: AbortController | undefined
async function retryTeaching() {
  if (retrying.value || teaching.value?.canRetry !== true) return
  const sid=String(route.params.sessionId ?? ''); if(!sid) return
  retryAbort?.abort(); const task=new AbortController();retryAbort=task
  retrying.value=true;retryError.value=''
  try {
    retryKey ??= newIdempotencyKey()
    await requestJson('interviews/'+encodeURIComponent(sid)+'/assessment/teaching/retry',{method:'POST',body:{acknowledgeModelCall:true},idempotencyKey:retryKey, signal:task.signal})
    if (task.signal.aborted) return
    retryKey=undefined; pollDeadline=Date.now()+TEACHING_POLL_WINDOW
    await load()
  } catch {
    if (!task.signal.aborted) { retryError.value='暂未确认重试结果。请先刷新报告状态；重复点击不会以新键重新提交同一次操作。'; await load() }
  } finally { if (!task.signal.aborted) retrying.value=false }
}
const ranges = ref<AxisRange[]>([])
function canDraw(axis: AxisRange) {
  return (axis.status === 'range' || axis.status === 'official') && typeof axis.lower === 'number' && typeof axis.upper === 'number'
    && Number.isFinite(axis.lower) && Number.isFinite(axis.upper)
    && axis.lower >= 0 && axis.upper <= 100 && axis.lower <= axis.upper
}
const partialLabels = { MET: '已说明', PARTIAL: '可进一步补充', INCORRECT: '与该项要求有出入' }
let abort: AbortController | undefined
let timer: ReturnType<typeof setTimeout> | undefined
type Msg = { id?: string; messageId?: string; role: string; text: string; finalText?: string; question?: number | null; questionId: string; followUp?: boolean }
type Report = {
  overallScore: number | null; rubricVersion: string
  dimensions: { key: string; score: number | null; rationale: string; messageIds: string[] }[]
  strengths: string[]; weaknesses: string[]
}
const keys = ['technicalCorrectness','knowledgeDepth','logicalRigor','roleFit','communication']
function coveragePercent(axis: AxisRange): number | null {
  return axis.required !== null && Number.isInteger(axis.required) && axis.required > 0
    && Number.isInteger(axis.decided) && axis.decided >= 0 && axis.decided <= axis.required
    ? (axis.decided / axis.required) * 100 : null
}
const chartIsFormal = computed(() => report.value?.state === 'ready')
function admittedValue(axis: AxisRange): number | null {
  return canDraw(axis) && (chartIsFormal.value ? axis.status === 'official' : axis.status === 'range')
    ? axis.lower : null
}
function fullContour(values: (number | null)[]): number[] | undefined {
  return values.length === 5 && values.every((value): value is number => value !== null) ? values : undefined
}
const achievedContour = computed(() => fullContour(ranges.value.map(admittedValue)))
const coverageContour = computed(() => !chartIsFormal.value && !achievedContour.value
  ? fullContour(ranges.value.map(coveragePercent)) : undefined)
const radarValues = computed(() => achievedContour.value ?? coverageContour.value)
// Incomplete axes use the original radar geometry and labels without fabricating
// a vertex or connecting uncertified values into a filled polygon.
const positions = [[145,21],[259,86],[215,199],[75,199],[31,86]]
function point(fraction: number, i: number) {
  const angle = i * Math.PI * 2 / 5 - Math.PI / 2
  return { x: 145 + 78 * fraction * Math.cos(angle), y: 112 + 78 * fraction * Math.sin(angle) }
}
const rings = [.25,.5,.75,1].map(level => ({
  level, points: positions.map((_, i) => { const a = point(level, i); return a.x + ',' + a.y }).join(' '),
}))
const spokes = computed(() => ranges.value.map((axis, i) => {
  const value = admittedValue(axis)
  return { axis, end: point(1, i), label: positions[i]!, mark: value === null ? null : point(value/100, i) }
}))
function reviews(msgs: Msg[]): Review[] {
  const roots = new Map<number, Review>()
  for (const msg of msgs) {
    const mid = msg.id ?? msg.messageId
    if (!mid || typeof msg.question !== 'number' || !Number.isInteger(msg.question) || msg.question < 0) continue
    if (msg.role === 'interviewer' && !msg.followUp) {
      roots.set(msg.question, { ref: mid, question: msg.text, outcome: 'unanswered', followUps: [] })
      continue
    }
    const root = roots.get(msg.question)
    if (!root) continue
    if (msg.role === 'interviewer' && msg.followUp) root.followUps.push({ question: msg.text })
    if (msg.role === 'candidate') {
      const answer = { ref: mid, text: msg.finalText ?? msg.text }
      if (msg.followUp) {
        const follow = root.followUps.at(-1)
        if (follow) follow.answer = answer
      } else { root.outcome = 'answered'; root.answer = answer }
    }
  }
  return [...roots.values()]
}
function readFeedback(path: string, signal: AbortSignal) {
  return requestJson<Feedback>(path + '/assessment/feedback', { signal }).catch((): Feedback => ({
    items: [], teaching: { status: 'unavailable', reason: 'READ_FAILED' },
  }))
}
function pollPractice(path: string, current: AbortController) {
  if (!teachingInProgress(teaching.value) || Date.now() >= pollDeadline || current.signal.aborted) return
  // A progress refresh never resubmits answers, starts the model, or repeats historical reads.
  timer = setTimeout(async () => {
    const feedback = await readFeedback(path, current.signal)
    if (current.signal.aborted || current !== abort) return
    teaching.value = checkedTeaching(feedback.teaching)
    pollPractice(path, current)
  }, 2500)
}

async function load() {
  abort?.abort()
  if (timer !== undefined) clearTimeout(timer)
  const current = new AbortController()
  abort = current
  error.value = ''
  boundary.value = ''
  partial.value = []
  ranges.value = []
  const sid = encodeURIComponent(String(route.params.sessionId ?? ''))
  const path = `interviews/${sid}`
  const signal = current.signal
  try {
    type ReportStatus = { status: string; reportId?: string; error?: { message?: string } }
    const [snapshot, status] = await Promise.all([
      requestJson<{rubricVersion?: string}>(path, { signal }).catch(() => ({rubricVersion: undefined})),
      requestJson<ReportStatus>(path+'/report/status', { signal }).catch((): ReportStatus =>
        ({status:'failed',error:{message:'正式报告状态暂时不可读，模型教学反馈单独读取。'}})),
    ])
    if (signal.aborted) return
    practice.value = snapshot.rubricVersion === PRACTICE_RUBRIC_VERSION
    let rs = status
    let data: Report | undefined
    if (!practice.value && rs.status === 'ready' && rs.reportId) {
      try {
        const issued = await requestJson<Report>(path+'/reports/'+encodeURIComponent(rs.reportId), { signal })
        if (issued.rubricVersion === 'v1.2.1') data=issued
        else rs={status:'failed',error:{message:'不是已批准的正式报告版本，不展示旧评分。'}}
      } catch { if(signal.aborted) return; rs={status:'failed',error:{message:'正式分项暂时不可读，模型练习结果单独显示。'}} }
    }
    const history = await requestJson<{ items: Msg[] }>(path+'/messages?limit=100', { signal }).catch(() => ({items:[] as Msg[]}))
    const feedback = await readFeedback(path, signal)
    if (signal.aborted) return
    teaching.value = checkedTeaching(feedback.teaching)
    partial.value = feedback.items
    ranges.value = data ? dimensions.map((label, i) => {
      const score = data.dimensions.find(item => item.key === keys[i])?.score
      const valid = typeof score === 'number' && Number.isFinite(score) && score >= 0 && score <= 100
      return { key: keys[i]!, label, status: valid ? 'official' : 'pending', lower: valid ? score : null,
        upper: valid ? score : null, decided: 0, required: null, substantive: 0 }
    }) : Array.isArray(feedback.practiceRanges) && feedback.practiceRanges.length === 5 ? feedback.practiceRanges : []
    const state: ReportState = data ? 'ready' : rs.status === 'pending' ? 'pending' : rs.status === 'failed' ? 'failed' : 'insufficient'
    total.value = typeof data?.overallScore === 'number' ? data.overallScore : undefined
    boundary.value = practice.value ? '' : rs.error?.message ?? (!data && rs.status !== 'pending' ? '未达到正式成绩发布条件。模型教学反馈独立展示，不替代正式成绩。' : '')
    report.value = {
      state, role: practice.value ? '本场练习 · 知面' : '正式试点 · 知面', occurred: '本场面试', coverage: data ? '冻结量表 v1.2.1' : '未发布正式分数', comparison: 'v1.2.1', maximum: 100,
      reviews: reviews(history.items), insights: [],
      dimensions: dimensions.map((name, i) => {
        const d = data?.dimensions.find(entry => entry.key === keys[i])
        return { name, state: d && d.score !== null ? 'supported' : 'insufficient', value: d?.score ?? undefined,
          comparison: 'v1.2.1', answerRef: d?.messageIds[0], rationale: d?.rationale ?? '' }
      }),
    }
    if (practice.value) pollPractice(path, current)
    else if ((rs.status === 'pending' || teachingInProgress(teaching.value)) && Date.now() < pollDeadline)
      timer = setTimeout(() => { void load() }, 2500)
  } catch (e) {
    if (!signal.aborted) { report.value = undefined; total.value = undefined; error.value = e instanceof Error ? e.message : '暂时无法查看报告。' }
  }
}
function manualRead() { pollDeadline=Date.now()+TEACHING_POLL_WINDOW; void load() }
watch(() => route.params.sessionId, () => { retryAbort?.abort();retryKey=undefined;retrying.value=false;retryError.value='';teaching.value=undefined;practice.value=false;report.value=undefined;total.value=undefined;manualRead() }, { immediate: true })
onBeforeUnmount(() => { retryAbort?.abort(); abort?.abort(); if (timer !== undefined) clearTimeout(timer) })
</script>
<template>
  <div class="report-head-tools">
    <RouterLink class="text-link" :to="{ name: 'interview', params: { sessionId: route.params.sessionId }, query: { assessment: practice ? 'practice' : 'pilot' } }">返回本场面试</RouterLink>
    <button type="button" class="text-link" @click="manualRead">刷新报告状态</button>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="boundary" role="status">{{ boundary }}</p>
    <p v-if="total !== undefined && report?.state === 'ready'"><strong>本场面试任务表现：{{ total }} / 100</strong>，不代表总体岗位胜任力。</p>
  </div>
  <TeachingFeedbackPanel v-if="teaching" :feedback="teaching" :retrying="retrying" @retry="retryTeaching"/>
  <p v-if="retryError" class="report-head-tools" role="alert">{{retryError}}</p>
  <section v-if="!practice && teaching?.status === 'ready' && chartIsFormal && ranges.length" class="practice-ranges">
    <h2>后端发布的正式分项</h2><ul><li v-for="axis in ranges" :key="axis.key">{{axis.label}}：{{admittedValue(axis) ?? '未发布'}}</li></ul>
  </section>
  <section v-if="!practice && ranges.length && teaching?.status !== 'ready'" class="practice-ranges" aria-labelledby="practice-ranges-title">
    <h2 id="practice-ranges-title">{{ report?.state === 'ready' ? '正式五维评估' : '本场五维即时反馈' }}</h2>
    <p v-if="chartIsFormal">各维显示本场已发布的正式分项。</p>
    <p v-else>达成值只计入已核验的贡献，不是正式评分。未核验的要点不等于答错，达成值为 0 也不代表能力为 0。</p>
    <div class="feedback-layout">
      <figure class="classic-feedback-radar">
        <DimensionRadar v-if="radarValues" :values="radarValues" :maximum="100" />
        <svg v-else class="radar-unclosed" viewBox="0 0 290 225" aria-hidden="true">
          <polygon v-for="ring in rings" :key="ring.level" :points="ring.points" class="radar-ring" />
          <g v-for="spoke in spokes" :key="spoke.axis.key">
            <line x1="145" y1="112" :x2="spoke.end.x" :y2="spoke.end.y" class="radar-axis"
              :class="{ 'axis-pending': !spoke.mark }" />
            <circle v-if="spoke.mark" :cx="spoke.mark.x" :cy="spoke.mark.y" r="3" class="radar-mark" />
            <text :x="spoke.label[0]" :y="spoke.label[1]" class="radar-label">{{ spoke.axis.label }}</text>
            <text v-if="!spoke.mark" :x="spoke.label[0]" :y="(spoke.label[1] ?? 0) + 13" class="radar-note">
              {{ spoke.axis.status === 'not_applicable' ? '不适用' : '待核验' }}
            </text>
          </g>
        </svg>
        <figcaption v-if="chartIsFormal">正式五维评分</figcaption>
        <figcaption v-else-if="coverageContour">证据覆盖率轮廓（非评分）</figcaption>
        <figcaption v-else>已核验达成值（非评分）</figcaption>
      </figure>
    <ul class="range-list" aria-label="各维数值和证据覆盖">
      <li v-for="axis in ranges" :key="axis.key">
        <div class="range-label">
          <strong>{{ axis.label }}</strong>
          <span v-if="admittedValue(axis) !== null">{{ admittedValue(axis) }} / 100</span>
          <span v-else>{{ axis.status === 'not_applicable' ? '不适用' : '待核验' }}</span>
        </div>
        <small v-if="coveragePercent(axis) !== null">证据覆盖 {{ Math.round(coveragePercent(axis) ?? 0) }}% · {{ axis.decided }}/{{ axis.required }} 项</small>
        <small v-if="axis.reason">{{ axis.reason }}</small>
      </li>
    </ul>
    </div>
  </section>
  <section v-if="!practice && partial.length" class="report-head-tools" aria-label="已核验局部反馈">
    <div>
      <h2>已核验局部反馈</h2>
      <p>仅展示已有证据的评分项；综合分未发布。</p>
      <ul>
        <li v-for="item in partial" :key="item.atom">
          <strong>{{ item.label }}（{{ partialLabels[item.state] }}）</strong>
          <blockquote>{{ item.quote }}</blockquote>
        </li>
      </ul>
    </div>
  </section>
  <InterviewReportView v-if="report && !practice" :report="report" hide-dimension-summary />
  <details v-else-if="report" class="practice-history-link" :open="teaching?.status !== 'ready'">
    <summary>查看本场完整问答</summary>
    <InterviewReportView :report="report" practice-history hide-dimension-summary />
  </details>
</template>
<style scoped>.practice-history-link { width: min(1180px, 100% - 2 * var(--gutter)); margin: 14px auto; }
.practice-history-link summary { cursor: pointer; font-weight: 600; }
.report-head-tools { width: min(1180px, 100% - 2 * var(--gutter)); margin: 14px auto; display:flex; gap:12px; flex-wrap:wrap; }
.practice-ranges{width:min(1180px,100% - 2 * var(--gutter));margin:16px auto;padding:16px;border:1px solid var(--border);border-radius:14px}
.practice-ranges h2{margin:0 0 6px}.practice-ranges p{margin-bottom:10px}
  .feedback-layout{display:grid;grid-template-columns:minmax(0,.9fr) minmax(235px,1.1fr);align-items:center;gap:20px}
.classic-feedback-radar{display:grid;justify-items:center;margin:0;text-align:center;color:var(--secondary)}
.classic-feedback-radar figcaption{font-size:13px;font-weight:650}
.radar-unclosed{width:100%;max-width:320px;height:auto}
.radar-ring,.radar-axis{fill:none;stroke:var(--silver)}
.axis-pending{stroke:currentColor;stroke-opacity:.45;stroke-dasharray:3 4}
.radar-label,.radar-note{fill:var(--secondary);font-size:10px;text-anchor:middle}
.radar-note{font-size:9px}
.radar-mark{fill:var(--accent)}
.range-list{list-style:none;margin:0;padding:0;display:grid;gap:0}
.range-list li{padding:7px 0;border-bottom:1px solid var(--border,#d8d9de)}
.range-list li:last-child{border-bottom:0}
.range-label{display:flex;justify-content:space-between;gap:10px;margin-bottom:3px;font-variant-numeric:tabular-nums}
.range-list small{display:inline-block;margin-right:8px}
@media (max-width:680px){.feedback-layout{grid-template-columns:minmax(0,1fr);gap:4px}.radar-label{font-size:14px}}
</style>

