<script setup lang="ts">
import { useRouter } from 'vue-router'
import { Check, Right } from '@element-plus/icons-vue'
import JobIcon from '../components/JobIcon.vue'
import { jobs, useJobStore } from '../stores/jobs'

const store = useJobStore()
const router = useRouter()

function prepare() {
  if (!store.selectedJob) return
  router.push({ name: 'prepare', params: { jobId: store.selectedJob.id } })
}
</script>

<template>
  <header class="intro">
    <h1>选择面试岗位</h1>
    <p>了解不同岗位的技术栈与考察重点，选择你想练习的方向。</p>
  </header>
  <form @submit.prevent="prepare">
    <fieldset>
      <legend class="sr-only">选择一个面试岗位</legend>
      <div class="choices">
        <label v-for="job in jobs" :key="job.id">
          <input v-model="store.selectedId" class="sr-only" type="radio" name="job" :value="job.id"
            :aria-label="job.name" :aria-describedby="job.id + '-summary'" />
          <span class="choice panel interactive-panel">
            <span class="top">
              <JobIcon :id="job.id" />
              <span class="indicator" aria-hidden="true">
                {{ store.selectedId === job.id ? '已选择' : '' }}
                <span class="radio"><Check v-if="store.selectedId === job.id" /></span>
              </span>
            </span>
            <strong class="job-name">{{ job.name }}</strong>
            <span class="summary" :id="job.id + '-summary'">{{ job.summary }}</span>
            <strong class="caption">核心技术栈</strong>
            <span class="stack"><span v-for="item in job.stack" :key="item">{{ item }}</span></span>
            <strong class="caption">面试考察重点</strong>
            <span class="point" v-for="item in job.focus" :key="item">{{ item }}</span>
          </span>
        </label>
      </div>
    </fieldset>
    <div class="selection">
      <p role="status">{{ store.selectedJob ? '已选择 ' + store.selectedJob.name : '请选择一个岗位' }}</p>
      <button class="btn primary" type="submit" :disabled="!store.selectedJob">
        下一步：面试准备 <Right aria-hidden="true" />
      </button>
    </div>
  </form>
</template>

<style scoped>
.intro { margin: 56px 0 38px; text-align: center; }
.intro p { margin-top: var(--s3); text-wrap: balance; }
form { max-width: 1040px; margin: auto; }
fieldset { min-width: 0; }
.choices { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--s5); }
.choice { display: flex; flex-direction: column; height: 100%; padding: clamp(24px, 2.6vw, 36px); }
@media (hover: hover) {
  .choice { transition: border-color var(--card-ease); }
  .choice:hover { border-color: var(--muted); }
  input:checked + .choice { transition: none; }
}
input:checked + .choice { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
.top, .indicator, .selection { display: flex; align-items: center; justify-content: space-between; }
.indicator { gap: var(--s2); font-weight: 600; font-size: var(--small); color: var(--accent); }
.radio { display: grid; place-items: center; width: 24px; height: 24px; border-radius: 50%; border: 1.5px solid var(--muted); }
input:checked + .choice .radio { background: var(--accent); color: var(--on-accent); border-color: var(--accent); }
.radio svg { width: 17px; stroke: currentColor; stroke-width: 42px; }
.job-name { font-size: clamp(21px, 2vw, 26px); letter-spacing: -.02em; margin-top: 18px; }
.summary { color: var(--secondary); font-size: 15px; margin-top: 5px; text-wrap: pretty; }
.caption { margin: 24px 0 10px; font-size: 15px; }
.stack { display: flex; flex-wrap: wrap; gap: 7px; }
.stack span { color: var(--tag-text); background: var(--bg); border-radius: 8px; font-size: 14px; padding: 4px 10px; }
.point { display: flex; align-items: baseline; gap: 10px; color: var(--secondary); font-size: 15px; }
.point + .point { margin-top: 6px; }
.point::before { content: ''; background: var(--muted); width: 5px; height: 5px; border-radius: 50%; transform: translateY(-3px); flex-shrink: 0; }
.selection { margin-top: 28px; gap: 16px; }
.selection p { font-size: 15px; }
@media (min-width: 1024px) and (max-height: 840px) {
  .intro { margin: 32px 0 26px; }
  .choice { padding: 26px 30px; }
  .caption { margin-top: 18px; }
  .selection { margin-top: 22px; }
}
@media (min-width: 768px) and (max-width: 1023px) {
  .choices { gap: 16px; }
  .stack { gap: 5px; }
  .stack span { padding: 4px 7px; font-size: 13px; }
  .summary { min-height: 48px; }
}
@media (max-width: 767px) {
  .intro { margin: 26px 0 20px; }
  .intro p { font-size: 15px; }
  .choices { grid-template-columns: 1fr; gap: 16px; }
  .choice { display: grid; grid-template-columns: auto 1fr auto; column-gap: 10px; align-items: center; padding: 18px; }
  .top { display: contents; }
  .top :deep(.job-icon) { grid-area: 1 / 1; width: 42px; }
  .job-name { grid-area: 1 / 2; margin: 0; font-size: clamp(15px, 4.55vw, 20px); }
  .indicator { grid-area: 1 / 3; font-size: 0; gap: 0; }
  .summary, .caption, .stack, .point { grid-column: 1 / -1; }
  .summary { margin-top: 12px; font-size: 14px; }
  .caption { margin: 14px 0 6px; font-size: 14px; }
  .stack { gap: 5px; }
  .stack span { padding: 3px 6px; font-size: 13px; }
  .point { font-size: 14px; }
  .point + .point { margin-top: 3px; }
  .selection { margin-top: 20px; padding-bottom: env(safe-area-inset-bottom); }
  .selection p { font-size: 13px; }
  .selection .btn { padding: 0 18px; font-size: 15px; min-height: 46px; }
  label { scroll-margin-block: 80px 110px; }
}
</style>
