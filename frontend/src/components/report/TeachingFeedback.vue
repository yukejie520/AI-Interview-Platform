<script setup lang="ts">
import { computed } from 'vue'
import DimensionRadar from './DimensionRadar.vue'
import { dimensions } from './presentation'
import { teachingAxes, teachingInProgress, type TeachingFeedback } from './teaching'
const props = defineProps<{ feedback: TeachingFeedback; retrying?: boolean }>()
const emit = defineEmits<{ retry: [] }>()
const axes = computed(() => teachingAxes(props.feedback))
const hasScores = computed(() => axes.value.some(axis => axis.score !== null))
const waiting = computed(() => teachingInProgress(props.feedback))
const dimensionsRetry = computed(() => props.feedback.parts?.retryScope === 'dimensions')
const questionProgress = computed(() => {
  const units = props.feedback.parts?.questions ?? []
  return {
    completed:units.filter(item => item.status === 'ready').length, total:units.length,
    pending:units.filter(item => item.status === 'pending').length, failed:units.filter(item => item.status === 'failed').length,
  }
})
const stage = {pending:'待生成',ready:'已生成',partial:'部分可用',failed:'暂未生成'}
const plot = computed(() => {
  const values = axes.value.map(a => a.score)
  return values.every((s): s is number => s !== null) ? values : undefined
})
function dot(i: number, ratio: number) { const a=i*Math.PI*2/5-Math.PI/2; return [145+78*ratio*Math.cos(a),112+78*ratio*Math.sin(a)] as const }
const rings = [.25,.5,.75,1].map(r=>dimensions.map((_,i)=>dot(i,r).join(',')).join(' '))
const labels = [[145,21],[259,86],[215,199],[75,199],[31,86]]
const copy: Record<string,string> = {
  NOT_AUTHORIZED:'本场未授权模型教学反馈，不会把回答发给模型。',
  NO_CONFIRMED_ANSWERS:'没有可用于本场教学复盘的已确认回答，不生成点评，也不把未作答算作零分。',
  NOT_CONFIGURED:'教学模型未配置，未生成逐题解析和练习估分。',
  AUTHORITY_CHANGED:'有效回答或授权状态已改变，不展示旧的模型反馈。',
  NOT_GENERATED:'本场未生成模型教学反馈。',
  MODEL_FAILED:'模型未能完成本次教学请求。你已经提交的回答仍然保留，无需再答一遍。',
  MODEL_INCOMPLETE:'模型返回的教学内容不完整，没有以固定点评或默认分数替代。',
  READ_FAILED:'暂时无法读取教学反馈，请用「刷新报告状态」重新读取；刷新不会重新调用模型。'
}
</script>
<template>
<section class="teach panel" aria-labelledby="teach-title" data-testid="teaching-panel" :data-state="feedback.status">
  <p class="kicker">ZHIMIAN · 练习复盘</p>
  <h2 id="teach-title">本场模型练习反馈</h2>
  <p class="sub">逐题点评与五维估分基于本场已确认的回答，供练习参考，不是独立核验的正式成绩。</p>
  <div v-if="feedback.parts" data-testid="teaching-progress" class="part-progress" role="status">
    <span>逐题解析 {{ questionProgress.completed }} / {{ questionProgress.total }} 条</span>
    <span v-if="questionProgress.pending">{{ questionProgress.pending }} 条处理中</span>
    <span v-if="questionProgress.failed">{{ questionProgress.failed }} 条未生成</span>
    <span>五维练习估分：{{ stage[feedback.parts.dimensions] }}</span>
  </div>
  <template v-if="feedback.status === 'ready'">
    <div v-if="hasScores" class="axis-layout">
      <figure data-testid="teaching-radar">
        <DimensionRadar v-if="plot" :values="plot" :maximum="100"/>
        <svg v-else viewBox="0 0 290 225" class="partial" aria-hidden="true">
          <polygon v-for="ring in rings" :key="ring" :points="ring"/>
          <g v-for="(axis,i) in axes" :key="axis.key">
            <line x1="145" y1="112" :x2="dot(i,1)[0]" :y2="dot(i,1)[1]"/>
            <circle v-if="axis.score !== null" :cx="dot(i,axis.score/100)[0]" :cy="dot(i,axis.score/100)[1]" r="3"/>
            <text :x="labels[i]?.[0]" :y="labels[i]?.[1]">{{axis.label}}</text>
          </g>
        </svg>
        <figcaption>模型练习估分 · 满分 100</figcaption>
      </figure>
      <dl class="axes"><div v-for="axis in axes" :key="axis.key"><dt>{{axis.label}}</dt><dd>{{ axis.score === null ? '模型未给出有效估分' : axis.score + ' / 100' }}</dd></div></dl>
    </div>
    <h3 v-if="feedback.questions.length">逐题解析 · {{feedback.questions.length}} 条</h3>
    <p v-if="feedback.reason === 'MODEL_INCOMPLETE'" role="status">部分题目未生成解析，或模型未给出某些维度的估分。缺失维度不计零分。</p>
    <details v-for="(q,i) in feedback.questions" :key="q.messageId" :open="i === 0" class="q" data-testid="teaching-question">
      <summary>{{ q.question }}</summary>
      <h4>你的回答</h4><blockquote>{{q.answer}}</blockquote>
      <h4>回答点评</h4><p>{{q.explanation}}</p>
      <h4>参考思路</h4><p>{{q.referenceApproach}}</p>
      <h4>下次怎么答</h4><p>{{q.nextStep}}</p>
    </details>
  </template>
  <p v-if="waiting" class="part-note">已完成的内容会先显示。你可以离开后回来查看，无需重新提交回答。</p>
  <p v-else-if="feedback.status === 'unavailable'" role="status">{{copy[feedback.reason ?? ''] ?? '本场没有可展示的模型练习反馈。'}}</p>
  <p v-if="feedback.canRetry && !waiting && dimensionsRetry" class="part-note">补估只请求缺失维度，已经生成的估分会保留。</p>
  <button v-if="feedback.canRetry && !waiting" type="button" class="btn retry" data-testid="teaching-retry"
    :disabled="retrying" @click="emit('retry')">{{ dimensionsRetry ? '仅补缺失维度' : feedback.parts ? '仅重试未完成反馈' : '重新请求模型教学反馈' }}（可能产生调用费用）</button>
</section>
</template>
<style scoped>
.teach{width:min(1180px,100% - 2 * var(--gutter));margin:16px auto;padding:clamp(16px,3vw,32px);overflow-wrap:anywhere}.kicker{font-size:.78rem;letter-spacing:.08em;color:var(--accent);font-weight:700}.teach h2{margin:4px 0}.sub,figcaption{color:var(--secondary)}.axis-layout{display:grid;grid-template-columns:minmax(200px,.9fr) minmax(200px,1.1fr);align-items:center;gap:1.5rem}.axes{margin:0}.axes div{display:flex;justify-content:space-between;gap:1rem;padding:.5rem 0;border-bottom:1px solid var(--border)}.axes dd{font-weight:650;text-align:right}.teach figure{margin:0;text-align:center}.partial{width:100%;max-width:320px}.partial line,.partial polygon{fill:none;stroke:var(--silver)}.partial circle{fill:var(--accent)}.partial text{fill:var(--secondary);font-size:10px;text-anchor:middle}.teach h3{margin-top:1.7rem}.q{border-top:1px solid var(--border);padding:.5rem 0}.q summary{cursor:pointer;font-weight:650;padding:.6rem 0}.q h4{margin:.85rem 0 .2rem}.q p,.q blockquote{margin:0;white-space:pre-wrap}.q blockquote{padding:.5rem .8rem;border-inline-start:2px solid var(--accent);background:var(--bg)}@media(max-width:680px){.axis-layout{grid-template-columns:1fr;gap:.4rem}}
 .part-progress { display:flex; flex-wrap:wrap; gap:6px 14px; background:var(--brand-soft); border-radius:var(--r-control); padding:8px 12px; margin-block:10px; font-size:14px; }
.part-note { color:var(--secondary); margin-top:12px; }
.retry { margin-top:14px; }
</style>
