<script setup lang="ts">
import { computed, ref } from 'vue'
import AppearanceMenu from '../components/AppearanceMenu.vue'
import OperationNotice from '../components/interview/OperationNotice.vue'
import InterviewReportView from '../views/InterviewReportView.vue'
import { fixture, scenarios } from './reportFixtures'
import type { ReportState } from '../components/report/presentation'
const state = ref<ReportState>('ready')
const role = ref<'web' | 'java'>('web')
const operation = ref<'none' | 'waiting' | 'failed'>('none')
const report = computed(() => fixture(state.value, role.value === 'web'))
</script>

<template>
  <header class="dev-header">
    <div class="dev-title">知面 <span>ZHIMIAN · 开发预览</span></div>
    <div class="controls">
      <label>岗位 <select aria-label="岗位" v-model="role"><option value="web">Web 前端</option><option value="java">Java 后端</option></select></label>
      <label>报告状态 <select aria-label="报告状态" v-model="state"><option v-for="option in scenarios" :key="option.value" :value="option.value">{{ option.label }}</option></select></label>
      <AppearanceMenu />
    </div>
  </header>
  <p class="banner">开发预览 · 虚构测试数据 · 不产生真实评价、不访问模型或报告 API</p>
  <details class="panel operation-fixture">
    <summary>异步状态展示测试</summary>
    <label>问答等待状态（测试替身）
      <select aria-label="问答等待状态（测试替身）" v-model="operation"><option value="none">空闲</option><option value="waiting">等待问答结果</option><option value="failed">生成失败</option></select>
    </label>
    <OperationNotice fixture :accepted="operation !== 'none'" :busy="operation === 'waiting'"
      :error="operation === 'failed' ? '测试替身 · 结果生成失败，已接受的回答不重复提交。' : ''" @retry="operation = 'waiting'" />
  </details>
  <InterviewReportView :report="report" />
</template>

<style scoped>
.dev-header { background: var(--surface); border-bottom: 1px solid var(--border); padding: 10px var(--gutter); display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; }
.dev-title { font-weight: 750; align-self: center; font-size: 18px; }
.dev-title span { font-size: 12px; color: var(--accent); padding-inline-start: 7px; }
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
label { font-size: 13px; }
select { min-height: 38px; padding: 4px 7px; border: 1px solid var(--border); border-radius: var(--r-control); background: var(--surface); }
.banner { background: var(--brand-soft); color: var(--accent); padding: 9px var(--gutter); text-align: center; font-size: 13px; }
.operation-fixture { margin: 12px auto 0; padding: 8px 14px; width: min(1180px, 100% - 2 * var(--gutter)); }
summary { cursor: pointer; }
</style>