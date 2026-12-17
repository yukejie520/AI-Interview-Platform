<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { createDemoAdapter } from '../api/interview/mock'
import { storeToRefs } from 'pinia'
import { Right, Switch } from '@element-plus/icons-vue'
import { useJobStore } from '../stores/jobs'
import JobIcon from '../components/JobIcon.vue'
import BaseDialog from '../components/BaseDialog.vue'

const { selectedJob: job } = storeToRefs(useJobStore())
const showNotice = ref(false)
const router = useRouter()
const entering = ref(false)
const error = ref(false)

async function enterDemo() {
  if (!job.value || entering.value) return
  entering.value = true
  error.value = false
  try {
    const sessionId = await createDemoAdapter().createSession(job.value.id)
    await router.push({ name: 'interview', params: { sessionId } })
  } catch {
    error.value = true
  } finally {
    entering.value = false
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
      <section>
        <h3>预计面试流程</h3>
        <ol>
          <li>回答岗位问题</li>
          <li>查看预设追问</li>
          <li>结束并回顾问答进度</li>
        </ol>
      </section>
    </div>

    <footer>
      <div>
        <p>演示使用固定问题和追问，不调用 AI，不生成评分。</p>
        <p>刷新或离开后只保留演示进度，不保留回答正文。</p>
        <p v-if="error" role="alert">无法进入演示，请检查浏览器是否允许会话存储后重试。</p>
      </div>
      <button class="text-link" type="button" aria-label="查看正式面试开放说明" aria-describedby="pending"
        aria-haspopup="dialog" @click="showNotice = true">
        正式面试<span id="pending" class="pending">暂未接入</span>
      </button>
      <button class="btn primary" type="button" :disabled="entering" @click="enterDemo">
        进入演示工作台 <Right aria-hidden="true" />
      </button>
    </footer>
    <BaseDialog v-model="showNotice" title="AI 面试尚未接入">
      「{{ job.name }}」暂未开放 AI 面试，不会生成记录或评分。
    </BaseDialog>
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
.pending { font-size: 12px; background: var(--hover); border-radius: var(--pill); padding: 2px 8px; }
.position p { margin-top: var(--s1); }
.panel section { margin-top: var(--s5); }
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
