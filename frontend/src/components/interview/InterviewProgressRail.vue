<script setup lang="ts">
import { computed } from 'vue'
import { Check, DArrowRight } from '@element-plus/icons-vue'
import type { InterviewSnapshot } from '../../types/interview'

const props = defineProps<{ session: InterviewSnapshot; compact?: boolean }>()
defineEmits<{ locate: [index: number, followUp: boolean] }>()
const processed = computed(() => props.session.steps.filter(step => step.outcome).length)
const labels = { answered: '已回答', skipped: '已跳过', current: '进行中' }
</script>

<template>
  <section :class="{ compact }">
    <h2 v-if="!compact">面试流程</h2>
    <p>主问题已处理 {{ processed }} / {{ session.steps.length }}</p>
    <ol>
      <li v-for="(step, i) in session.steps" :key="step.stage"
        :aria-current="i === session.current && !session.endedAt ? 'step' : undefined">
        <button type="button" :disabled="i > session.current" @click="$emit('locate', i, false)">
          <span class="number">
            <Check v-if="step.outcome === 'answered'" aria-hidden="true" />
            <DArrowRight v-else-if="step.outcome === 'skipped'" aria-hidden="true" />
            <template v-else>{{ i + 1 }}</template>
          </span>
          <span>{{ step.stage }}</span>
          <span v-if="step.outcome" class="state">{{ labels[step.outcome] }}</span>
          <span v-else-if="i === session.current && !session.endedAt" class="state">当前</span>
        </button>
        <button v-if="step.followUp || step.followUpDone" type="button" class="follow" @click="$emit('locate', i, true)">
          追问 · {{ step.followUp ? (step.followUp === 'current' && session.endedAt ? '未回答' : labels[step.followUp]) : '已完成' }}
        </button>
      </li>
    </ol>
  </section>
</template>

<style scoped>
h2 { color: var(--text); font-size: 17px; }
p, .follow, .state { font-size: 13px; font-weight: 400; color: var(--secondary); }
p { margin-top: 6px; }
ol { list-style: none; padding: 0; margin-top: 22px; }
li { position: relative; padding-bottom: 16px; }
li:not(:last-child)::before {
  content: ''; width: 1px; background: var(--silver); position: absolute; left: 14px;
  top: 39px; height: calc(100% - 34px);
}
button { display: flex; align-items: center; gap: 10px; width: 100%; min-height: 44px; font-size: 15px; color: var(--text); }
button:disabled { cursor: default; color: var(--secondary); }
button:enabled:hover { color: var(--accent-hover); }
.number {
  border: 1px solid var(--silver); border-radius: 50%; width: 29px; height: 29px;
  display: grid; place-items: center; font-size: 14px; font-variant-numeric: tabular-nums;
}
[aria-current] button { color: var(--accent); font-weight: 600; }
.compact [aria-current] button { color: var(--text); }
[aria-current] .number, [aria-current] .state { background: var(--brand-soft); border-color: transparent; color: var(--accent); }
[aria-current] .state { padding: 1px 7px; border-radius: var(--pill); }
.follow { margin-left: 40px; width: auto; min-height: 32px; }
</style>
