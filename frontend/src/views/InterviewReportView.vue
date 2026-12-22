<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import ReportStatusPanel from '../components/report/ReportStatusPanel.vue'
import DimensionSummary from '../components/report/DimensionSummary.vue'
import QuestionReview from '../components/report/QuestionReview.vue'
import EvidenceDrawer from '../components/report/EvidenceDrawer.vue'
import PracticeNext from '../components/report/PracticeNext.vue'
import { publicAnswers, reportForDisplay, supported } from '../components/report/presentation'
import type { PublicSource, ReportPresentation } from '../components/report/presentation'

const props = defineProps<{ report: ReportPresentation; hideDimensionSummary?: boolean; practiceHistory?: boolean }>()
const content = ref<HTMLElement>()
const showSource = ref(false)
const source = ref<PublicSource>()
const visibleReport = computed(() => reportForDisplay(props.report))
const answers = computed(() => publicAnswers(visibleReport.value.reviews))
const displayReview = computed(() => props.practiceHistory || (props.report.state !== 'pending' && props.report.state !== 'failed'))
const insights = computed(() => visibleReport.value.insights.filter(i => supported(i, answers.value)))
const practice = computed(() => {
  const item = visibleReport.value.practice
  return item && supported(item, answers.value) && item.action.trim() && item.check.trim() ? item : undefined
})
watch(() => props.report, () => { showSource.value = false; source.value = undefined })
function locate(ref: string) {
  if (!answers.value.has(ref)) return
  const anchor = [...(content.value?.querySelectorAll<HTMLElement>('[data-answer-ref]') ?? [])]
    .find(element => element.dataset.answerRef === ref)
  if (!anchor) return
  const disclosure = anchor.closest('details')
  if (disclosure) disclosure.open = true
  anchor.scrollIntoView({ block: 'nearest', behavior: 'instant' })
  anchor.focus({ preventScroll: true })
}
function openSource(next: PublicSource) {
  if (next.visibility !== 'public') return
  source.value = next
  showSource.value = true
}
</script>

<template>
  <main ref="content" class="report">
    <header v-if="!practiceHistory" class="report-header">
      <p class="report-kicker">ZHIMIAN · EVIDENCE REVIEW</p>
      <h1>先看依据，再看分数。</h1>
      <p>{{ report.role }} · {{ report.occurred }} · {{ report.coverage }}</p>
    </header>
    <ReportStatusPanel v-if="!practiceHistory" :state="report.state" />
    <div v-if="displayReview" :class="practiceHistory ? 'practice-history' : 'report-columns'">
      <div class="stack">
        <DimensionSummary v-if="!hideDimensionSummary" :report="visibleReport" :answers="answers" @locate="locate" />
        <section class="panel report-section">
          <h2>{{ practiceHistory ? '本场问答记录' : '逐题复盘' }}</h2>
          <p v-if="!visibleReport.reviews.length">没有可复盘的确认回答。</p>
          <QuestionReview v-for="item in visibleReport.reviews" :key="item.ref" :item="item" :answers="answers" @locate="locate" @source="openSource" />
        </section>
      </div>
      <aside v-if="!practiceHistory" class="stack">
        <PracticeNext v-if="practice" :practice="practice" />
        <section v-if="insights.length" class="panel report-section" data-insights>
          <h2>亮点与不足</h2>
          <div v-for="(item, i) in insights" :key="i" class="insight" data-supported-assessment>
            <strong>{{ item.tag === 'strength' ? '亮点' : '不足' }}</strong><p>{{ item.rationale }}</p>
            <button v-if="item.answerRef" type="button" class="text-link" @click="locate(item.answerRef)">定位原话</button>
          </div>
        </section>
        <section v-if="!practice && !insights.length" class="panel report-section">
          <h2>暂不显示正式评价</h2><p>正式报告尚无足够依据展示这部分结论。</p>
        </section>
      </aside>
    </div>
    <EvidenceDrawer v-model="showSource" :source="source" />
  </main>
</template>

<style scoped>
.report { width: min(1180px, 100% - 2 * var(--gutter)); margin: auto; padding-block: clamp(20px, 5vw, 54px); }
.report-header { margin-bottom: 18px; }
.report h1 { margin-bottom: 7px; font-size: clamp(30px, 4vw, 54px); letter-spacing: -.055em; }
.report :deep(.report-kicker) { color: var(--accent); font-size: 12px; font-weight: 750; letter-spacing: .14em; }
.report :deep(.report-section) { padding: clamp(15px, 2.4vw, 28px); min-width: 0; }
.report :deep(.report-section h2) { font-size: clamp(19px, 2vw, 24px); margin-bottom: 8px; }
.report :deep(.detail) { font-size: 13px; margin: 8px 0; }
.report-columns { margin-top: 14px; display: grid; grid-template-columns: minmax(0, 1fr) minmax(220px, .36fr); gap: 14px; }
.stack { display: grid; gap: 14px; align-content: start; min-width: 0; }
.insight { border-top: 1px solid var(--border); padding-top: 8px; margin-top: 9px; }
.insight strong, .insight button { color: var(--accent); }
@media(max-width: 900px) { .report-columns { grid-template-columns: minmax(0, 1fr); } }
</style>