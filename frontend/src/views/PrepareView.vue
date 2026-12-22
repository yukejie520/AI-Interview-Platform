<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { createLiveAdapter } from '../api/interview/live'
import { createPractice, PRACTICE_QUESTION_TYPES, type PracticeQuestionType } from '../api/assessment'
import { newIdempotencyKey } from '../api/client'
import { ApiError } from '../utils/apiError'
import { storeToRefs } from 'pinia'
import { Right, Switch } from '@element-plus/icons-vue'
import { useJobStore } from '../stores/jobs'
import JobIcon from '../components/JobIcon.vue'

const { selectedJob: job } = storeToRefs(useJobStore())
const router = useRouter()
const enteringLive = ref(false)
const liveError = ref('')
const allowProvider = ref(false)
const questionTypes = ref<PracticeQuestionType[]>([])
const questionLabels: Record<PracticeQuestionType, string> = {
  technical: '技术知识', project: '项目深挖', scenario: '场景分析', behavior: '行为沟通',
}
const pendingPractice = ref<{ key: string; role: string; types: PracticeQuestionType[] }>()

function liveErrorMessage(reason: unknown) {
  if (reason instanceof ApiError) {
    const details = [reason.code, reason.requestId].filter(Boolean).join(' / ')
    return `${reason.message}${details ? `（${details}）` : ''}`
  }
  return reason instanceof Error ? reason.message : '无法连接后端服务，请确认后端已启动后重试。'
}

async function enterLive() {
  if (!job.value || !allowProvider.value || enteringLive.value) return
  enteringLive.value = true
  liveError.value = ''
  try {
    await createLiveAdapter().initialize?.()
    if (!pendingPractice.value || pendingPractice.value.role !== job.value.id) {
      const types = PRACTICE_QUESTION_TYPES.filter(type => !questionTypes.value.length || questionTypes.value.includes(type))
      pendingPractice.value = { key: newIdempotencyKey(), role: job.value.id, types }
    }
    const { key, role, types } = pendingPractice.value
    const { id: sessionId } = await createPractice(role, types, key)
    pendingPractice.value = undefined
    await router.push({ name: 'interview', params: { sessionId }, query: { assessment: 'practice' } })
  } catch (reason) {
    if (reason instanceof ApiError && ((reason.status >= 400 && reason.status < 500) || reason.code === 'INTERVIEW_MODEL_NOT_READY')) {
      pendingPractice.value = undefined
    }
    liveError.value = liveErrorMessage(reason)
  } finally {
    enteringLive.value = false
  }
}
</script>

<template>
  <section v-if="job" class="prepare">
    <header>
      <h1>面试准备</h1>
      <RouterLink class="text-link" to="/jobs"><Switch aria-hidden="true" />更换岗位</RouterLink>
    </header>

    <div class="panel">
      <div class="position">
        <JobIcon :id="job.id" />
        <div>
          <h2>{{ job.name }}</h2>
          <p>{{ job.stack.join(' · ') }}</p>
        </div>
      </div>
      <section>
        <h3>岗位介绍</h3>
        <p>{{ job.summary }}</p>
      </section>
      <section>
        <h3>面试须知</h3>
        <p>选一个你参与过的项目，准备讲清你解决的问题、选择方案的理由和验证效果的方法。</p>
        <p>建议复习 {{ job.focus.join('、') }}。</p>
      </section>
      <fieldset class="question-types" :disabled="enteringLive || !!pendingPractice" aria-describedby="question-types-help">
        <legend>选择题型</legend>
        <p id="question-types-help">可选择一种或多种。不选则混合练习，从所选岗位题库抽取 5 道主问题。</p>
        <div class="type-options">
          <label v-for="type in PRACTICE_QUESTION_TYPES" :key="type">
            <input v-model="questionTypes" type="checkbox" :value="type" :data-testid="'practice-type-' + type">
            {{ questionLabels[type] }}
          </label>
        </div>
      </fieldset>
      <section>
        <h3>预计面试流程</h3>
        <ol>
          <li>回答岗位问题</li>
          <li>根据回答与模型互动</li>
          <li>结束并查看本场复盘</li>
        </ol>
      </section>
    </div>

    <footer>
      <div>
        <p>每岗五题，支持文字作答；配置语音服务后也可使用录音转写。</p>
        <label><input v-model="allowProvider" type="checkbox" :disabled="enteringLive || !!pendingPractice" data-testid="practice-consent"> 同意将我提交并确认的回答及必要岗位资料发送给大模型，用于面试追问、逐题解析和五维练习估分。分段复盘按作答与五维估分分别调用模型，本场最多 7 次复盘请求，可能产生费用；模型根据本场已确认的回答估计五维，不是正式成绩。只有你主动确认才补试一次；补估只请求缺失维度，不重算已有分项。</label>
        <p v-if="liveError" role="alert">无法开始面试：{{ liveError }}</p>
        <p v-if="pendingPractice && liveError">如果开始请求的结果尚未确认，再点一次会重用原请求，不会另开一场。</p>
      </div>
      <div class="actions">
        <button class="btn primary" type="button" data-testid="practice-start" :disabled="enteringLive || !allowProvider" @click="enterLive">
          {{ enteringLive ? '正在连接…' : '开始面试' }} <Right aria-hidden="true" />
        </button>
      </div>
    </footer>
  </section>
  <section v-else class="invalid">
    <h1>未找到该岗位</h1>
    <p>准备页链接中的岗位信息缺失或无效，请重新选择岗位。</p>
    <RouterLink class="btn primary" to="/jobs">选择岗位 <Right aria-hidden="true" /></RouterLink>
  </section>
</template>

<style scoped>
.prepare, .invalid { max-width: 860px; margin: var(--s7) auto 0; }
header, footer, .position { display: flex; align-items: center; gap: var(--s4); }
header, footer { justify-content: space-between; }
header h1 { font-size: clamp(28px, 3vw, 36px); }
.text-link svg { width: 18px; }
.panel { padding: var(--s6) 40px; margin-block: var(--s5); }
.position { padding-bottom: var(--s5); border-bottom: 1px solid var(--border); }
.position p, footer p { font-size: var(--small); }
.actions { display: flex; align-items: center; justify-content: flex-end; gap: var(--s3); flex-wrap: wrap; }
.position p { margin-top: var(--s1); }
.panel section { margin-top: var(--s5); }
.question-types { margin: var(--s5) 0 0; padding: 0; border: 0; min-inline-size: 0; }
.question-types legend { margin-bottom: 8px; font-size: 17px; font-weight: 700; }
.question-types p { margin-bottom: 8px; font-size: var(--small); }
.type-options { display: flex; gap: 8px; flex-wrap: wrap; }
.type-options label { padding: 7px 10px; border: 1px solid var(--border); border-radius: var(--r-control); }
.type-options input { accent-color: var(--accent); }
h3 { margin-bottom: var(--s3); font-size: 17px; }
.panel section p, li { font-size: 15px; }
.panel section p + p { margin-top: var(--s2); }
ol { list-style: none; padding: 0; display: flex; gap: var(--s3); }
li { display: flex; align-items: center; gap: var(--s2); counter-increment: step; }
li::before {
  content: counter(step, decimal-leading-zero);
  font-weight: 600; font-size: var(--small); color: var(--secondary);
}
li:not(:last-child) { flex: 1; }
li:not(:last-child)::after { content: ''; flex: 1; height: 1px; background: var(--silver); }
.invalid { text-align: center; }
.invalid p { margin: var(--s4) auto var(--s5); }
@media (max-width: 767px) {
  .prepare { margin-top: var(--s5); }
  .panel { padding: 20px; margin-block: var(--s4); }
  .position { gap: var(--s3); padding-bottom: var(--s4); }
  .position :deep(.job-icon) { flex-shrink: 0; }
  .position h2 { font-size: 18px; }
  .position p { font-size: 13px; text-wrap: balance; }
  .panel section { margin-top: var(--s4); }
  .panel section p { font-size: var(--small); text-wrap: balance; }
  ol, footer { flex-direction: column; }
  li:not(:last-child)::after { display: none; }
  footer { gap: var(--s3); text-align: center; }
  footer button { min-height: 46px; font-size: 15px; }
}
</style>
