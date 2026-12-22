<script setup lang="ts">
import type { SubmissionState } from '../../types/interview'

defineProps<{
  busy?: boolean
  accepted?: boolean
  error?: string
  fixture?: boolean
  live?: boolean
  submissionState?: SubmissionState
}>()
defineEmits<{ retry: []; reconcile: []; recover: [] }>()
</script>
<template>
  <div v-if="busy || error || accepted || (submissionState && submissionState !== 'idle')" class="operation">
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="fixture" role="status">测试替身 · 等待问答结果，不重复提交…</p>
    <p v-else-if="accepted" role="status">{{ live ? '操作已接受，正在同步服务端进度…' : '操作已接受，正在同步演示进度…' }}</p>
    <p v-else-if="submissionState === 'uncertain'" role="status">提交结果待确认，请核对服务端状态，勿重复提交。</p>
    <p v-else-if="submissionState === 'submitting'" role="status">{{ live ? '正在提交请求…' : '正在处理演示操作…' }}</p>
    <p v-else-if="submissionState === 'recoverable'" role="status">原操作尚未被服务端接受，可恢复原提交。</p>
    <p v-else-if="submissionState === 'blocked'" role="status">操作结果待核对，已保持阻断。</p>
    <p v-else role="status">{{ live ? '正在处理请求…' : '正在处理演示操作…' }}</p>
    <div class="actions">
      <button v-if="submissionState === 'uncertain' || submissionState === 'blocked'" class="text-link" type="button"
        :disabled="busy" @click="$emit('reconcile')">核对服务端状态</button>
      <button v-if="submissionState === 'recoverable'" class="text-link" type="button"
        :disabled="busy" @click="$emit('recover')">恢复原提交</button>
      <button v-if="submissionState === 'recoverable'" class="text-link" type="button"
        :disabled="busy" @click="$emit('reconcile')">重新核对</button>
      <button v-if="accepted && error && (!submissionState || submissionState === 'idle')" class="text-link" type="button"
        :disabled="busy" @click="$emit('retry')">
        {{ fixture ? '重试等待状态样例' : '重试同步' }}
      </button>
    </div>
  </div>
</template>
<style scoped>
.operation { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:4px 12px; padding:4px 0; font-size:13px; text-align:start; }
.actions { display:flex; flex-wrap:wrap; gap:4px 12px; align-items:center; }
.operation button { color:var(--accent); }
</style>
