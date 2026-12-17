<script setup lang="ts">
import { ElDialog } from 'element-plus'
import { ref } from 'vue'
import { useInterviewStore } from '../../stores/interview'

const visible = defineModel<boolean>({ required: true })
defineProps<{ hasAudio: boolean }>()
const resume = ref<HTMLButtonElement>()
const store = useInterviewStore()
async function finish() {
  await store.act('end')
  if (store.snapshot?.endedAt) visible.value = false
}
</script>

<template>
  <ElDialog v-model="visible" title="结束这场演示面试？" width="min(460px, calc(100% - 32px))"
    align-center append-to-body :show-close="false" class="notice-dialog" @opened="resume?.focus()">
    <template v-if="store.snapshot">
      <p>以下统计包含主问题和追问。</p>
      <dl>
        <div><dt>已处理</dt><dd>{{ store.snapshot.turn }}</dd></div>
        <div><dt>已回答</dt><dd>{{ store.snapshot.answered }}</dd></div>
        <div><dt>已跳过</dt><dd>{{ store.snapshot.skipped }}</dd></div>
      </dl>
      <template v-if="store.draft.trim()">
        <strong>未提交的草稿将在结束后丢弃</strong>
        <div class="draft">{{ store.draft }}</div>
      </template>
      <p v-else-if="!hasAudio">没有未提交的草稿。</p>
      <p v-if="hasAudio">录音已停止，确认结束将丢弃本题录音。</p>
      <p>结束后不能继续作答，不生成评分或报告。</p>
      <p v-if="store.error" role="alert">{{ store.error }}</p>
      <p v-else-if="store.busy" role="status">{{ store.pendingSync ? '结束已接受，正在同步进度…' : '正在处理结束操作…' }}</p>
    </template>
    <template #footer>
      <div class="buttons">
        <button ref="resume" type="button" class="btn" :disabled="store.busy" @click="visible = false">继续面试</button>
        <button v-if="store.pendingSync" type="button" class="btn primary" :disabled="store.busy" @click="store.syncAccepted()">重试同步</button>
        <button v-else type="button" class="btn primary" :disabled="store.busy" @click="finish">确认结束</button>
      </div>
    </template>
  </ElDialog>
</template>

<style scoped>
dl { display: flex; background: var(--bg); padding: 12px; border-radius: var(--r-control); }
dl div { flex: 1; text-align: center; }
dd { margin: 0; font-size: 22px; font-weight: 600; color: var(--text); }
.draft { max-height: 18dvh; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; margin: 8px 0 12px; }
strong { color: var(--text); }
.buttons { display: flex; justify-content: end; gap: 10px; }
.btn { padding-inline: 17px; }
</style>
