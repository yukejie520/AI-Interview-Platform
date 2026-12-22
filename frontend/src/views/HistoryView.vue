<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { ArrowRight, RefreshRight } from '@element-plus/icons-vue'
import { readInterviewHistory, type HistoryStatus, type InterviewHistoryItem } from '../api/history'
import { ApiError } from '../utils/apiError'

const records = ref<InterviewHistoryItem[]>([])
const state = ref<'loading' | 'ready' | 'unavailable' | 'error'>('loading')
const loadingMore = ref(false)
const moreError = ref(false)
const nextOffset = ref<number | null>(null)
let active: AbortController | undefined

const roles: Record<string, string> = { 'java-backend':'Java 后端', 'web-frontend':'Web 前端' }
const types: Record<string, string> = { technical:'技术知识', project:'项目深挖', scenario:'场景分析', behavior:'行为沟通' }
const teachingLabels: Record<HistoryStatus, string> = {
  ready:'模型反馈已生成', partial:'部分模型反馈可查看', pending:'正在生成模型反馈',
  unavailable:'暂未生成模型反馈', not_requested:'未请求模型反馈',
}
const formalLabels: Record<string, string> = {
  ready:'正式报告已发布', pending:'正式报告处理中', generating:'正式报告处理中', verifying:'正式报告核验中',
  review_required:'正式报告待复核', insufficient_data:'未发布正式报告', failed:'未发布正式报告',
}
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle:'medium', timeStyle:'short' })
function typeLabel(questionTypes: string[]) {
  return [...new Set(questionTypes.flatMap(type => Object.hasOwn(types, type) ? [types[type]] : []))].join(' · ') || '未记录题型'
}

async function load(append = false) {
  const offset = append ? nextOffset.value : 0
  if (append && (offset === null || loadingMore.value || state.value !== 'ready')) return
  active?.abort()
  const current = new AbortController()
  active = current
  if (append) {
    loadingMore.value = true
  } else {
    state.value = 'loading'
    records.value = []
    nextOffset.value = null
  }
  moreError.value = false
  try {
    const page = await readInterviewHistory(offset ?? 0, current.signal)
    if (current.signal.aborted || active !== current) return
    const seen = new Set(append ? records.value.map(row => row.sessionId) : [])
    records.value = [...(append ? records.value : []), ...page.items.filter(row => !seen.has(row.sessionId))]
    nextOffset.value = page.hasMore ? page.nextOffset : null
    state.value = 'ready'
  } catch (error) {
    if (current.signal.aborted || active !== current) return
    if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
      records.value = []
      nextOffset.value = null
      state.value = 'unavailable'
    } else if (append) {
      moreError.value = true
    } else {
      state.value = 'error'
    }
  } finally {
    if (active === current) loadingMore.value = false
  }
}
onMounted(() => { void load() })
onBeforeUnmount(() => active?.abort())
</script>

<template>
  <section class="history" aria-labelledby="history-title" data-testid="history-page">
    <header class="top">
      <div>
        <p class="kicker">ZHIMIAN · 练习回顾</p>
        <h1 id="history-title">面试记录</h1>
        <p>查看当前访客已结束的面试和本场复盘。</p>
      </div>
      <button type="button" class="btn refresh" data-testid="history-refresh" :disabled="state === 'loading'" @click="load()">
        <RefreshRight aria-hidden="true" />刷新
      </button>
    </header>
    <div :aria-busy="state === 'loading' || loadingMore">
      <p v-if="state === 'loading'" class="panel message" data-testid="history-loading" role="status">正在读取面试记录…</p>
      <div v-else-if="state === 'unavailable'" class="panel message" data-testid="history-unavailable">
        <h2>当前访客记录不可用</h2>
        <p>如果你已有记录，请用开始面试时的浏览器和访问地址。访客会话过期或网站数据被清除后，原记录无法在这里读取。</p>
        <RouterLink class="btn primary" to="/jobs">选择岗位</RouterLink>
      </div>
      <div v-else-if="state === 'error'" class="panel message" data-testid="history-error" role="alert">
        <h2>暂时无法读取面试记录</h2><p>请检查服务连接后刷新。刷新只读取记录，不会触发模型。</p>
      </div>
      <div v-else-if="!records.length" class="panel message" data-testid="history-empty">
        <h2>还没有已结束的面试</h2><p>完成或提前结束一场面试后，就能在这里回看复盘。</p>
        <RouterLink class="btn primary" to="/jobs">选择岗位</RouterLink>
      </div>
      <template v-else>
        <ul class="records" aria-label="已结束的面试">
          <li v-for="item in records" :key="item.sessionId" class="record panel" data-testid="history-row">
            <div class="identity">
              <h2>{{ Object.hasOwn(roles, item.jobId) ? roles[item.jobId] : '未记录岗位' }}</h2>
              <p>{{ typeLabel(item.questionTypes) }}</p>
            </div>
            <div class="meta">
              <time v-if="item.endedAt !== null" :datetime="new Date(item.endedAt).toISOString()">{{ dateFormat.format(item.endedAt) }}</time>
              <span v-else class="status">结束时间未记录</span>
              <div class="flags">
                <span class="status" :data-status="item.teachingStatus">{{ teachingLabels[item.teachingStatus] }}</span>
                <span v-if="item.endedEarly" class="status">提前结束</span>
                <span v-if="item.formalReportStatus && Object.hasOwn(formalLabels, item.formalReportStatus)" class="status">
                  {{ formalLabels[item.formalReportStatus] }}
                </span>
              </div>
            </div>
            <RouterLink class="btn review" data-testid="history-open-report"
              :to="{ name: 'interview-report', params: { sessionId: item.sessionId } }">查看复盘 <ArrowRight aria-hidden="true" /></RouterLink>
          </li>
        </ul>
        <div v-if="nextOffset !== null" class="more">
          <p v-if="moreError" role="alert">下一页暂时无法读取，已显示的记录不受影响。</p>
          <button type="button" class="btn" data-testid="history-load-more" :disabled="loadingMore" @click="load(true)">
            {{ loadingMore ? '读取中…' : moreError ? '重试加载更多' : '加载更多' }}
          </button>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
.history { width: min(100%, 1050px); margin: clamp(28px, 6vw, 76px) auto 48px; }
.top { display: flex; align-items: end; justify-content: space-between; gap: 14px; margin-bottom: clamp(20px, 4vw, 36px); }
.kicker { font-size: 12px; color: var(--accent); font-weight: 720; letter-spacing: .12em; }
h1 { font-size: clamp(38px, 5vw, 64px); margin-block: 4px 6px; letter-spacing: -.035em; }
.top p:not(.kicker), .identity p, time, .message p { color: var(--secondary); }
.btn { flex-shrink: 0; white-space: nowrap; }
.btn svg { width: 16px; height: 16px; }
.records { display: grid; gap: 10px; list-style: none; margin: 0; padding: 0; }
.record { display: grid; grid-template-columns: minmax(165px, 1fr) minmax(232px, 1.3fr) auto; align-items: center; gap: 12px 24px; padding: 16px clamp(16px, 2.7vw, 28px); }
.record h2, .message h2 { font-size: 18px; }
.identity p, time, .status { font-size: 13px; }
.meta { min-width: 0; }
.flags { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 6px; }
.status { display: inline-flex; padding: 2px 7px; border-radius: var(--pill); color: var(--secondary); background: var(--hover); }
.status[data-status='ready'], .status[data-status='partial'] { color: var(--accent); background: var(--brand-soft); }
.review { justify-self: end; }
.message { padding: clamp(20px, 5vw, 40px); }
.message p { margin-top: 8px; max-width: 50ch; }
.message .btn { margin-top: 14px; }
.more { margin-top: 18px; display: grid; justify-items: center; gap: 8px; }
@media (max-width: 640px) {
  .top { align-items: start; }
  .record { grid-template-columns: minmax(0,1fr) auto; gap: 8px; }
  .meta { grid-column: 1/-1; grid-row: 2; }
  .review { grid-column: 2; grid-row: 1; padding-inline: 10px; min-height: 44px; }
  .refresh { padding-inline: 11px; min-height: 44px; }
}
@media (max-width: 360px) { .top { align-items: end; } .review svg { display: none; } }
</style>
