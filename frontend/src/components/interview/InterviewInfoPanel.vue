<script setup lang="ts">
import { Aim } from '@element-plus/icons-vue'
import JobIcon from '../JobIcon.vue'
import type { Job } from '../../types/job'

defineProps<{ job: Job; dimensions: string[]; compact?: boolean; live?: boolean }>()
</script>

<template>
  <section>
    <h2 v-if="!compact">面试信息</h2>
    <div class="role"><JobIcon :id="job.id" />{{ job.name }}</div>
    <div class="stack"><span v-for="item in job.stack" :key="item">{{ item }}</span></div>
    <template v-if="dimensions.length">
      <h3>本题考察</h3>
      <div v-for="item in dimensions" :key="item" class="dimension"><Aim aria-hidden="true" />{{ item }}</div>
    </template>
    <h3>面试规则</h3>
    <p>共 5 道主问题，每题最多追问一次。跳过主问题就不再追问。</p>
    <p v-if="live">离开后计时继续；回答由服务端保存。</p>
    <p v-else>离开后继续计时。刷新或离开后不保留回答正文。</p>
    <p v-if="live">面试结束后可查看可用的模型教学点评和五维练习估分，不作为正式成绩。</p>
    <p v-else>不调用 AI，不生成评分或报告。</p>
  </section>
</template>

<style scoped>
section { color: var(--text); font-size: 14px; }
h2 { font-size: 17px; }
h3 { font-size: 15px; margin: 24px 0 12px; border-top: 1px solid var(--border); padding-top: 24px; }
.role, .dimension, .stack { display: flex; align-items: center; gap: 8px; }
.role { font-weight: 600; margin-block: 20px 14px; }
.role :deep(.job-icon) { width: 36px; height: 36px; border-radius: 11px; }
.role :deep(svg) { width: 22px; height: 22px; }
.stack { flex-wrap: wrap; gap: 6px; }
.stack span { background: var(--hover); border-radius: 7px; padding: 3px 9px; color: var(--tag-text); font-size: 13px; }
.dimension { margin-top: 8px; }
.dimension svg { color: var(--secondary); width: 16px; }
p { line-height: 1.75; text-wrap: pretty; }
p + p { margin-top: 10px; }
</style>
