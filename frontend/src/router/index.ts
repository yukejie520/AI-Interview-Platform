import { createRouter, createWebHistory } from 'vue-router'
import HomeView from '../views/HomeView.vue'
import JobsView from '../views/JobsView.vue'
import PrepareView from '../views/PrepareView.vue'
import { useJobStore } from '../stores/jobs'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'home', component: HomeView, meta: { title: '智能模拟面试与能力提升平台' } },
    { path: '/jobs', name: 'jobs', component: JobsView, meta: { title: '岗位选择' } },
    { path: '/history', name: 'interview-history', component: () => import('../views/HistoryView.vue'),
      meta: { title: '面试记录' } },
    { path: '/prepare/:jobId?', name: 'prepare', component: PrepareView, meta: { title: '面试准备' } },
    {
      path: '/interviews/:sessionId?', name: 'interview',
      component: () => import('../views/InterviewWorkspace.vue'),
      meta: { title: '面试工作台', workspace: true },
    },
    { path: '/interviews/:sessionId/report', name: 'interview-report',
      component: () => import('../views/LiveInterviewReport.vue'), meta: { title: '本场面试复盘' } },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
  scrollBehavior(to, _from, saved) {
    if (saved) return saved
    if (to.name === 'home' && ['#practice', '#follow-up', '#evidence', '#growth'].includes(to.hash)) return { el: to.hash, top: 88 }
    return { top: 0 }
  },
})

router.beforeEach(to => {
  if (to.name === 'home' && to.hash === '#history') return { name: 'interview-history', replace: true }
})

router.afterEach((to, _from, failure) => {
  if (failure) return
  useJobStore().syncFromRoute(to.params.jobId)
  document.title = `知面 · ${to.meta.title}`
})

export default router
