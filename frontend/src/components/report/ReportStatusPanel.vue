<script setup lang="ts">
import { Check, Clock, Warning } from '@element-plus/icons-vue'
import type { ReportState } from './presentation'

defineProps<{ state: ReportState }>()
const copy: Record<ReportState, [string, string]> = {
  pending: ['报告生成中', '当前没有可查看的成绩，不展示预测值。'],
  failed: ['暂未生成报告', '这不表示作答被删除。本预览没有连接报告服务，不发起重试。'],
  partial: ['部分维度待核验', '已核验且可比较的分项可以查看，缺失项不是零分。'],
  insufficient: ['证据不足', '已确认回答不足以评估，不推断分数、亮点或不足。'],
  ended: ['面试提前结束', '只复盘已确认回答；未完成的题目没有分数。'],
  ready: ['报告可查看', '建议先核对原话及依据，再查看分项评价。'],
}
</script>

<template>
  <section class="report-state" :role="state === 'failed' ? 'alert' : 'status'" :data-report-state="state">
    <component :is="state === 'ready' ? Check : state === 'pending' ? Clock : Warning" aria-hidden="true" />
    <div><strong>{{ copy[state][0] }}</strong><p>{{ copy[state][1] }}</p></div>
  </section>
</template>
<style scoped>
.report-state { display: flex; gap: 12px; align-items: start; padding: 13px 16px; background: var(--brand-soft); border-radius: var(--r-control); }
svg { color: var(--accent); flex: 0 0 18px; margin-top: 4px; }
strong { color: var(--accent); }
p { font-size: 14px; }
</style>