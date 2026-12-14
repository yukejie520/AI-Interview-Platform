<script setup lang="ts">
import { ref } from 'vue'
import { ArrowRight, Clock, DataAnalysis, Right } from '@element-plus/icons-vue'
import BaseDialog from '../components/BaseDialog.vue'
import JobIcon from '../components/JobIcon.vue'
import { jobs } from '../stores/jobs'

const showGuide = ref(false)
</script>

<template>
  <section class="hero">
    <div class="welcome">
      <h1>面试，不止于回答<span>。</span></h1>
      <p>让能力被看见，让成长有依据。</p>
      <div class="actions">
        <RouterLink to="/jobs" class="btn primary">开始模拟面试 <Right aria-hidden="true" /></RouterLink>
        <button type="button" class="text-link" aria-haspopup="dialog" @click="showGuide = true">
          了解面试流程 <ArrowRight aria-hidden="true" />
        </button>
      </div>
    </div>
    <div class="art">
      <img src="../assets/conversation-muted-candidate.png" alt="" width="1536" height="1024" fetchpriority="high" />
    </div>
  </section>

  <section aria-labelledby="positions">
    <div class="section-head">
      <h2 id="positions">练习岗位</h2>
      <RouterLink class="text-link" to="/jobs">全部岗位 <ArrowRight aria-hidden="true" /></RouterLink>
    </div>
    <div class="shortcuts">
      <RouterLink v-for="job in jobs" :key="job.id" class="panel interactive-panel shortcut"
        :to="{ name: 'prepare', params: { jobId: job.id } }">
        <JobIcon :id="job.id" />
        <div>
          <h3>{{ job.name }}</h3>
          <p>{{ job.stack.join('\u00a0· ') }}</p>
        </div>
        <span class="arrow"><Right aria-hidden="true" /></span>
      </RouterLink>
    </div>
  </section>

  <section id="history" class="activity" tabindex="-1" aria-label="练习情况">
    <div>
      <h2>最近面试记录</h2>
      <div class="empty">
        <Clock aria-hidden="true" />
        <div><h3>暂无面试记录</h3><p>完成面试后，可在这里回顾每次问答。</p></div>
      </div>
    </div>
    <div>
      <h2>能力概览</h2>
      <div class="empty">
        <DataAnalysis aria-hidden="true" />
        <div><h3>暂无评估数据</h3><p>首份报告生成后，可查看五个维度的表现。</p></div>
      </div>
    </div>
  </section>

  <BaseDialog v-model="showGuide" title="面试流程">
    <ol class="steps">
      <li><strong>选择岗位</strong>查看技术栈和考察重点，确定练习方向。</li>
      <li><strong>多轮问答</strong>当前演示按预设脚本追问，不分析回答内容。</li>
      <li><strong>回顾表现</strong>从技术正确性、知识掌握深度、逻辑严谨性、岗位匹配度和沟通表达能力五个维度查看改进建议。</li>
    </ol>
    <p>选择岗位后可进入演示工作台，使用文字回答或本地录音试听。AI 面试、语音识别和评估报告尚未接入。</p>
  </BaseDialog>
</template>

<style scoped>
.hero { display: grid; grid-template-columns: 55% 45%; align-items: center; padding: 50px 0 56px; }
.welcome h1 { font-size: var(--display); letter-spacing: -.025em; font-weight: 500; line-height: 1.2; }
.welcome h1 span { color: var(--accent); }
.welcome p { margin-top: var(--s4); font-size: clamp(16px, 1.4vw, 19px); }
.actions { display: flex; align-items: center; gap: var(--s6); margin-top: 34px; }
.actions .text-link { font-size: 15px; color: var(--text); }
.actions .text-link:hover { color: var(--accent-hover); }
.actions .text-link svg { width: 13px; }
.art { position: relative; }
.art::before {
  content: ''; position: absolute; bottom: -3%; left: 15%; width: 65%; height: 10%;
  border-radius: 50%; background: var(--art-shadow); filter: blur(14px);
}
.art img { position: relative; width: 96%; height: auto; display: block; }
.section-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: var(--s4); }
.shortcuts, .activity { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--s5); }
.shortcut {
  display: grid; grid-template-columns: auto 1fr auto; align-items: center; gap: 20px;
  padding: 30px;
  border-radius: var(--r-shortcut);
  border-color: var(--shortcut-edge);
  transition: transform var(--card-ease), border-color var(--card-ease), box-shadow var(--card-ease);
}
.shortcut p { margin-top: 6px; font-size: var(--small); }
.arrow {
  display: grid; place-items: center; width: 38px; height: 38px; border-radius: 50%;
  background: var(--bg); transition: background-color var(--ease), color var(--ease);
}
.arrow svg { width: 20px; transition: transform var(--card-ease); }
.shortcut:focus-visible .arrow { color: var(--accent); background: var(--brand-soft); }
@media (hover: hover) {
  .shortcut:hover { border-color: var(--silver); box-shadow: var(--shadow-hover); }
  .shortcut:hover .arrow { color: var(--accent-hover); background: var(--brand-soft); }
}
@media (hover: hover) and (prefers-reduced-motion: no-preference) {
  .shortcut:hover { transform: translateY(-2px); }
  .shortcut:hover .arrow svg { transform: translateX(2px); }
}
.activity { margin-top: var(--s7); }
.activity h2 { font-size: clamp(19px, 1.6vw, 22px); }
.empty { display: flex; gap: var(--s4); align-items: center; margin-top: var(--s4); padding: var(--s5) 0; border-top: 1px solid var(--border); }
.empty svg {
  flex: none; width: 48px; height: 48px; padding: 12px; color: var(--secondary);
  background: var(--surface); border: 1px solid var(--border); border-radius: 50%;
}
.empty h3 { font-size: var(--body); font-weight: 500; }
.empty p { margin-top: var(--s1); font-size: var(--small); text-wrap: pretty; }
.steps { padding-left: 20px; }
.steps li { padding-left: 5px; margin-bottom: 14px; }
.steps strong { display: block; color: var(--text); }
@media (max-width: 1100px) {
  .shortcut { padding: 22px 18px; gap: 14px; }
  .shortcut p { font-size: 13px; }
  .shortcut h3 { font-size: 17px; }
  .actions { gap: 20px; }
}
@media (min-width: 768px) and (max-width: 960px) {
  .hero { padding: 64px 0; }
  .shortcut { grid-template-columns: auto 1fr; }
  .shortcut .arrow { display: none; }
  .shortcut p { text-wrap: balance; }
  .shortcut :deep(.job-icon) { width: 48px; }
  .welcome p { text-wrap: balance; }
}
@media (max-width: 767px) {
  .hero { grid-template-columns: 1fr; text-align: center; gap: 26px; padding: 36px 0 28px; }
  .welcome p { margin: 12px auto 0; font-size: 15px; text-wrap: balance; }
  .actions { justify-content: center; gap: 16px; margin-top: 22px; }
  .actions .btn { min-height: 46px; font-size: 15px; padding: 0 18px; }
  .actions .text-link { font-size: 14px; gap: 4px; }
  .art { width: min(73%, 310px); margin: auto; }
  .art img { width: 100%; }
  .shortcuts, .activity { grid-template-columns: 1fr; gap: 12px; }
  .section-head { margin-bottom: 10px; }
  .shortcut { padding: 20px 14px; gap: 10px; }
  .shortcut h3 { font-size: 16px; }
  .shortcut p { text-wrap: balance; word-spacing: -.08em; }
  .arrow { width: 22px; height: 28px; background: none; }
  .activity { margin-top: 32px; }
  .empty { gap: var(--s3); margin-top: var(--s3); padding: 18px 0; }
  .empty svg { width: 40px; height: 40px; padding: 9px; }
}
@media (max-width: 374px) {
  .shortcut { grid-template-columns: auto 1fr; }
  .arrow { display: none; }
  .actions { flex-wrap: wrap; gap: 6px; }
}
</style>
