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
    { path: '/prepare/:jobId?', name: 'prepare', component: PrepareView, meta: { title: '面试准备' } },
    {
      path: '/interviews/:sessionId?', name: 'interview',
      component: () => import('../views/InterviewWorkspace.vue'),
      meta: { title: '演示面试', workspace: true },
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
  scrollBehavior(to, _from, saved) {
    if (saved) return saved
    if (to.name === 'home' && ['#history', '#practice', '#follow-up', '#evidence', '#growth'].includes(to.hash)) return { el: to.hash, top: 88 }
    return { top: 0 }
  },
})

router.afterEach((to, _from, failure) => {
  if (failure) return
  useJobStore().syncFromRoute(to.params.jobId)
  document.title = `知面 · ${to.meta.title}`
})

export default router
