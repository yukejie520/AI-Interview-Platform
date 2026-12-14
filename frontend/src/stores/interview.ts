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

  async function act(action: 'answer' | 'skip' | 'end', voice?: Extract<InterviewAnswer, { modality: 'voice' }>) {
    const session = snapshot.value
    if (!session || busy.value || session.endedAt || (action !== 'end' && !current.value)) return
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
      await refresh(id)
      if (source === adapter) draft.value = ''
    } catch {
      if (source === adapter) error.value = '无法更新演示进度，请检查会话存储。草稿仍保留在此页。'
    } finally {
      if (source === adapter) busy.value = false
    }
  }

  return { snapshot, messages, current, job, capabilities, draft, loading, busy, error, open, act, release }
})
