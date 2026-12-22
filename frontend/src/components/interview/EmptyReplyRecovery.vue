<script setup lang="ts">
import { ref, watch } from 'vue'
import { requestJson } from '../../api/client'
const props = defineProps<{sessionId: string; generationId: string; busy: boolean; lastMain: boolean}>()
const emit = defineEmits<{action: [action: 'retry'|'continue-plan']}>()
const options = ref<{canRetry:boolean;canContinue:boolean}>()
watch(() => [props.sessionId,props.generationId] as const, async ([sid,gid],_,cleanup) => {
  const controller = new AbortController(); cleanup(() => controller.abort()); options.value = undefined
  try {
    const record = await requestJson<{emptyReplyRecovery?:{canRetry:boolean;canContinue:boolean}}>(
      'interviews/'+encodeURIComponent(sid)+'/generations/'+encodeURIComponent(gid),{signal:controller.signal})
    if (!controller.signal.aborted) options.value = record.emptyReplyRecovery
  } catch { /* keep the original failure; never post on mount or refresh */ }
},{immediate:true})
</script>
<template>
  <section v-if="options?.canContinue" class="recovery" aria-label="模型回复未能使用">
    <strong>回答已保存，本次模型回复未能用于推进面试。</strong>
    <p>可免费继续原定题目，不必重新作答。也可以主动再请求模型一次；失败后仍可继续。</p>
    <div>
      <button type="button" class="btn primary" data-testid="continue-planned-question" :disabled="busy" @click="emit('action','continue-plan')">
        {{ lastMain ? '不生成本次追问，完成本题' : '不生成本次追问，继续下一题' }}
      </button>
      <button v-if="options.canRetry" type="button" class="btn" data-testid="retry-empty-reply" :disabled="busy" @click="emit('action','retry')">再请求模型一次（可能计费）</button>
    </div>
  </section>
</template>
<style scoped>.recovery {padding:12px 16px;border:1px solid var(--border);border-radius:12px}.recovery p{margin:4px 0 8px}.recovery div{display:flex;gap:8px;flex-wrap:wrap}</style>
