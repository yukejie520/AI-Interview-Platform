<script setup lang="ts">
import { computed } from 'vue'
import DimensionRadar from './DimensionRadar.vue'
import { comparableValue, dimensions, supported } from './presentation'
import type { Answer, ReportPresentation } from './presentation'

const props = defineProps<{ report: ReportPresentation; answers: Map<string, Answer> }>()
const emit = defineEmits<{ locate: [ref: string] }>()
const rows = computed(() => dimensions.map(name => {
  const entries = props.report.dimensions.filter(d => d.name === name)
  const item = entries.length === 1 ? entries[0] : undefined
  const backed = !!item && supported(item, props.answers)
  return { name, item, backed, score: item ? comparableValue(item, props.report, props.answers) : undefined }
}))
const scores = computed(() => rows.value.flatMap(row => row.score === undefined ? [] : [row.score]))
</script>

<template>
  <section class="panel report-section ratings">
    <h2>五维能力总览</h2>
    <p class="detail">分项评价有依据才展示；本页不推算综合分。</p>
    <div class="rating-grid" :class="{ 'has-chart': scores.length === 5 }">
      <DimensionRadar v-if="scores.length === 5" :values="scores" :maximum="report.maximum" />
      <table aria-label="五维能力评价">
        <thead><tr><th scope="col">能力维度</th><th scope="col">分项评价</th></tr></thead>
        <tbody><tr v-for="row in rows" :key="row.name">
          <th scope="row">{{ row.name }}</th>
          <td v-if="row.score !== undefined">
            <strong>{{ row.score }} / {{ report.maximum }}</strong>
            <p>{{ row.item?.rationale }}</p>
            <button v-if="row.item?.answerRef" type="button" class="text-link" @click="emit('locate', row.item.answerRef)">定位原话</button>
          </td>
          <td v-else>{{ row.item?.state === 'pending' ? '待核验' : row.backed ? '暂无可比较数值' : '证据不足' }}</td>
        </tr></tbody>
      </table>
    </div>
    <p v-if="scores.length !== 5" class="detail">部分维度没有有效可比值，暂不绘制闭合雷达。</p>
  </section>
</template>
<style scoped>
.ratings { background: radial-gradient(ellipse at top right, var(--brand-soft), transparent 67%), var(--surface); }
.rating-grid { margin-top: 14px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; align-items: center; }
.rating-grid.has-chart { grid-template-columns: minmax(175px, .72fr) minmax(0, 1fr); }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th, td { text-align: left; padding: 9px 5px; border-bottom: 1px solid var(--border); vertical-align: top; overflow-wrap: anywhere; }
tbody th { min-width: 7em; }
thead { color: var(--secondary); }
td p { font-size: 13px; }
.text-link { min-height: 36px; color: var(--accent); }
@media (max-width: 650px) { .rating-grid.has-chart { grid-template-columns: minmax(0, 1fr); } }
</style>