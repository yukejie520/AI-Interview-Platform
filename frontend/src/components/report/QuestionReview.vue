<script setup lang="ts">
import { computed } from 'vue'
import { supported } from './presentation'
import type { Answer, PublicSource, Review } from './presentation'

const props = defineProps<{ item: Review; answers: Map<string, Answer> }>()
const emit = defineEmits<{ locate: [ref: string]; source: [ref: PublicSource] }>()
const evaluation = computed(() => {
  const review = props.item
  if (review.outcome !== 'answered' || !review.evaluation || !supported(review.evaluation, props.answers)) return undefined
  return [review.answer, ...review.followUps.map(f => f.answer)].some(a => a?.ref === review.evaluation?.answerRef)
    ? review.evaluation : undefined
})
</script>

<template>
  <details class="review">
    <summary><span>{{ item.question }}</span>
      <small v-if="item.outcome === 'skipped'">已跳过</small><small v-else-if="item.outcome === 'unanswered'">未作答</small>
    </summary>
    <p v-if="item.outcome === 'skipped'">没有确认回答。跳过不记为错误，不打零分。</p>
    <p v-else-if="item.outcome === 'unanswered'">未收到确认回答，不推算能力分。</p>
    <template v-else>
      <h3>候选人确认回答</h3>
      <blockquote v-if="item.answer && answers.has(item.answer.ref)" tabindex="-1" :data-answer-ref="item.answer.ref">{{ item.answer.text }}</blockquote>
      <p v-else>没有可展示的确认回答。</p>
      <template v-for="(follow, i) in item.followUps" :key="i">
        <h3>追问 {{ i + 1 }}</h3><p>{{ follow.question }}</p>
        <blockquote v-if="follow.answer && answers.has(follow.answer.ref)" tabindex="-1" :data-answer-ref="follow.answer.ref">{{ follow.answer.text }}</blockquote>
        <p v-else>追问未收到确认回答。</p>
      </template>
      <div v-if="evaluation" class="reason" data-supported-assessment>
        <h3>评价依据</h3><p>{{ evaluation.rationale }}</p>
        <button v-if="evaluation.answerRef" class="text-link" type="button" @click="emit('locate', evaluation.answerRef)">定位对应原话</button>
        <div v-if="item.reference">
          <h3>参考思路</h3><p>{{ item.reference.label }}</p>
          <button v-if="item.reference.source?.visibility === 'public'" class="text-link" type="button" @click="emit('source', item.reference.source)">查看知识来源</button>
          <p v-else>没有可展示的知识来源。</p>
        </div>
      </div>
      <p v-else class="reason">{{ item.evaluation?.state === 'pending' ? '评价待核验。' : '本题暂无独立核验通过的正式评价。' }}</p>
    </template>
  </details>
</template>
<style scoped>
.review { border-top: 1px solid var(--border); padding: 8px 0; overflow-wrap: anywhere; }
summary { cursor: pointer; display: list-item; min-height: 44px; padding: 8px 0; font-weight: 650; }
small { color: var(--accent); background: var(--brand-soft); padding: 2px 8px; border-radius: var(--pill); margin-inline-start: 7px; white-space: nowrap; }
h3 { font-size: 15px; margin: 8px 0 4px; }
blockquote { margin: 7px 0 12px; background: var(--bg); padding: 12px 14px; border-inline-start: 2px solid var(--accent); white-space: pre-wrap; }
blockquote:focus { outline: 2px solid var(--accent); outline-offset: 2px; background: var(--brand-soft); }
.reason { background: var(--bg); padding: 12px; margin: 10px 0; border-radius: var(--r-control); }
.text-link { color: var(--accent); }
</style>