import { computed, ref, shallowRef } from 'vue'
import { defineStore } from 'pinia'
import { jobs } from './jobs'
import { createDemoAdapter } from '../api/interview/mock'
import type { InterviewAnswer, InterviewMessage, InterviewSnapshot } from '../types/interview'

export const useInterviewStore = defineStore('interview', () => {
  const snapshot = shallowRef<InterviewSnapshot>()
  const messages = shallowRef<InterviewMessage[]>([])
  const job = computed(() => jobs.find(j => j.id === snapshot.value?.jobId))
  const current = computed(() => snapshot.value?.steps[snapshot.value.current])
  const draft = ref('')
  const loading = ref(true)
  const busy = ref(false)
  const error = ref('')
  const pendingSync = ref<'answer' | 'skip' | 'end'>()
  let adapter = createDemoAdapter()
  const capabilities = adapter.capabilities

  function release() {
    adapter = createDemoAdapter()
    snapshot.value = undefined
    messages.value = []
    draft.value = ''
    loading.value = true
    busy.value = false
    error.value = ''
    pendingSync.value = undefined
  }

  async function refresh(id: string) {
    const source = adapter
    const [next, history] = await Promise.all([source.getSnapshot(id), source.getMessages(id)])
    if (source !== adapter) return
    snapshot.value = next
    messages.value = history
  }

  async function open(id: string) {
    const source = adapter
    try {
      await refresh(id)
    } catch {
      if (source === adapter) error.value = '链接无效，或此标签页中没有对应的演示进度。'
    } finally {
      if (source === adapter) loading.value = false
    }
  }

  // Only call this after a demo write has returned successfully. Recovery reads;
  // it never repeats the accepted command or writes an answer a second time.
  async function syncAccepted() {
    const id = snapshot.value?.id
    if (!id || !pendingSync.value || busy.value) return
    const source = adapter
    busy.value = true
    error.value = ''
    try {
      await refresh(id)
      if (source === adapter) pendingSync.value = undefined
    } catch {
      if (source === adapter) error.value = '无法恢复最新进度。操作已接受，请重试同步，不必再次提交。'
    } finally {
      if (source === adapter) busy.value = false
    }
  }

  async function act(action: 'answer' | 'skip' | 'end', voice?: Extract<InterviewAnswer, { modality: 'voice' }>) {
    const session = snapshot.value
    if (!session || busy.value || pendingSync.value || session.endedAt || (action !== 'end' && !current.value)) return
    if (action === 'answer' && !draft.value.trim()) return
    const { id, turn } = session
    const source = adapter
    busy.value = true
    error.value = ''
    try {
      if (action === 'answer') await source.submitAnswer(id, turn, voice ?? {
        modality: 'text', originalText: draft.value, finalText: draft.value,
      })
      else if (action === 'skip') await source.skipQuestion(id, turn)
      else await source.endSession(id, turn)
      if (source !== adapter) return
      pendingSync.value = action
      draft.value = ''
      await refresh(id)
      if (source === adapter) pendingSync.value = undefined
    } catch {
      if (source === adapter) error.value = pendingSync.value
        ? '操作已接受，但未同步到最新进度。请重试同步，不必再次提交。'
        : '无法更新演示进度。请检查会话存储，未提交的草稿仍保留在此页。'
    } finally {
      if (source === adapter) busy.value = false
    }
  }

  return { snapshot, messages, current, job, capabilities, draft, loading, busy, error, pendingSync, open, act, syncAccepted, release }
})
