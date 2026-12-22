import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import type { Job, JobId } from '../types/job'

// 本地岗位说明，仅用于选择方向。题库、评分细则由服务端提供。
export const jobs: readonly Job[] = [
  {
    id: 'java-backend',
    name: 'Java 后端开发工程师',
    summary: '从接口到数据库，练习如何设计稳定、高效的服务。',
    stack: ['Java', 'Spring Boot', 'MySQL', 'Redis'],
    focus: ['Java 集合、并发编程与 JVM', '数据库索引、事务与缓存一致性', '接口设计及项目中的性能优化'],
  },
  {
    id: 'web-frontend',
    name: 'Web 前端开发工程师',
    summary: '从页面到交互，练习如何实现流畅、易用的 Web 应用。',
    stack: ['HTML / CSS', 'JavaScript', 'TypeScript', 'Vue'],
    focus: ['浏览器渲染机制与事件循环', '组件设计、响应式原理与状态管理', '页面性能优化与跨设备适配'],
  },
]

export const useJobStore = defineStore('jobs', () => {
  const selectedId = ref<JobId>()
  const selectedJob = computed(() => jobs.find(job => job.id === selectedId.value))

  // 岗位选择页的临时选择不跨页面沿用。准备页只接受岗位清单中的 ID。
  function syncFromRoute(jobId: unknown) {
    selectedId.value = jobs.find(job => job.id === jobId)?.id
  }

  return { selectedId, selectedJob, syncFromRoute }
})
