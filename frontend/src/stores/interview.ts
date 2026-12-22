import { requestJson as recoveryRequest } from '../api/client'
import { computed, ref, shallowRef } from 'vue'
import { defineStore } from 'pinia'
import { jobs } from './jobs'
import { createDemoAdapter } from '../api/interview/mock'
import { createLiveAdapter } from '../api/interview/live'
import { PRACTICE_RUBRIC_VERSION } from '../api/assessment'
import {
  NetworkRequestError,
  newIdempotencyKey,
  PollTimeoutError,
  RequestAbortedError,
  RequestTimeoutError,
} from '../api/client'
import { ApiError } from '../utils/apiError'
import type { InterviewAdapter } from '../api/interview/adapter'
import type {
  BackendErrorInfo,
  GenerationState,
  InterviewActionContext,
  InterviewActionResult,
  InterviewAnswer,
  InterviewCapabilities,
  InterviewEvent,
  InterviewMessage,
  InterviewSnapshot,
  InterviewMode,
  ReportStatusDetail,
  SubmissionState,
} from '../types/interview'

const POLL_INTERVAL_MS = 400
const POLL_TIMEOUT_MS = 45000
const PENDING_STORAGE_PREFIX = 'zhimian.live.pending.v1.'

type WaitOutcome =
  | { kind: 'completed' }
  | { kind: 'failed'; error?: BackendErrorInfo }
  | { kind: 'request-timeout'; error: RequestTimeoutError }
  | { kind: 'poll-timeout'; error: PollTimeoutError }
  | { kind: 'error'; error: unknown }
  | { kind: 'aborted' }

interface FrozenBase {
  turn: number
  version: number
  questionId: string | null
  lastSeq: number
  answered: number
  skipped: number
  status?: string
}

interface FrozenOperation {
  action: 'answer' | 'skip' | 'end'
  sessionId: string
  questionId: string
  turn: number
  expectedVersion: number
  idempotencyKey: string
  answer?: InterviewAnswer
  confirmForTeaching?: true
  base: FrozenBase
}

type PersistedPendingOperation = Omit<FrozenOperation, 'answer'>

function errorText(err: unknown): string {
  if (err instanceof ApiError) {
    const details = [`HTTP ${err.status}`, err.code, err.requestId].filter(Boolean).join(' / ')
    return `${err.message}${details ? `（${details}）` : ''}`
  }
  if (err instanceof Error) return err.message
  return '请求失败，请稍后重试'
}

function liveFailure(prefix: string, err: unknown): string {
  return `${prefix}：${errorText(err)}`
}

function generationFailure(error?: BackendErrorInfo): string {
  if (!error) return '回复生成失败'
  const refs = [error.code, error.requestId].filter(Boolean).join(' / ')
  return `${error.message}${refs ? `（${refs}）` : ''}`
}

function isUncertainTransportError(err: unknown): boolean {
  return err instanceof RequestTimeoutError
    || err instanceof NetworkRequestError
    || err instanceof RequestAbortedError
}

function abortableDelay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(signal.reason instanceof Error ? signal.reason : new DOMException('Aborted', 'AbortError'))
      return
    }
    let timer: ReturnType<typeof setTimeout>
    const onAbort = () => {
      clearTimeout(timer)
      reject(signal.reason instanceof Error ? signal.reason : new DOMException('Aborted', 'AbortError'))
    }
    timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

function pendingStorageKey(sessionId: string): string {
  return PENDING_STORAGE_PREFIX + encodeURIComponent(sessionId)
}

function persistPending(frozen: FrozenOperation) {
  if (typeof sessionStorage === 'undefined') return
  try {
    const metadata: PersistedPendingOperation = {
      action: frozen.action,
      sessionId: frozen.sessionId,
      questionId: frozen.questionId,
      turn: frozen.turn,
      expectedVersion: frozen.expectedVersion,
      idempotencyKey: frozen.idempotencyKey,
      confirmForTeaching: frozen.confirmForTeaching,
      base: frozen.base,
    }
    sessionStorage.setItem(pendingStorageKey(frozen.sessionId), JSON.stringify(metadata))
  } catch {
    // Pending metadata is best-effort; the in-memory frozen operation remains authoritative.
  }
}

function clearPersistedPending(sessionId?: string) {
  if (!sessionId || typeof sessionStorage === 'undefined') return
  try {
    sessionStorage.removeItem(pendingStorageKey(sessionId))
  } catch {
    // Storage may be disabled; nothing to clean.
  }
}

function readPersistedPending(sessionId: string): PersistedPendingOperation | undefined {
  if (typeof sessionStorage === 'undefined') return undefined
  try {
    const raw = sessionStorage.getItem(pendingStorageKey(sessionId))
    if (!raw) return undefined
    const value = JSON.parse(raw) as unknown
    if (typeof value !== 'object' || value === null) return undefined
    const record = value as Record<string, unknown>
    const action = record.action
    if (action !== 'answer' && action !== 'skip' && action !== 'end') return undefined
    if (typeof record.sessionId !== 'string' || record.sessionId !== sessionId) return undefined
    if (typeof record.questionId !== 'string' || typeof record.turn !== 'number'
      || typeof record.expectedVersion !== 'number' || typeof record.idempotencyKey !== 'string') return undefined
    const base = record.base
    if (typeof base !== 'object' || base === null) return undefined
    const b = base as Record<string, unknown>
    if (typeof b.turn !== 'number' || typeof b.version !== 'number'
      || (b.questionId !== null && typeof b.questionId !== 'string')
      || typeof b.lastSeq !== 'number' || typeof b.answered !== 'number'
      || typeof b.skipped !== 'number') return undefined
    const metadata: PersistedPendingOperation = {
      action,
      sessionId,
      questionId: record.questionId,
      turn: record.turn,
      expectedVersion: record.expectedVersion,
      idempotencyKey: record.idempotencyKey,
      ...(record.confirmForTeaching === true && action === 'answer' ? { confirmForTeaching: true } : {}),
      base: {
        turn: b.turn,
        version: b.version,
        questionId: b.questionId as string | null,
        lastSeq: b.lastSeq,
        answered: b.answered,
        skipped: b.skipped,
        ...(typeof b.status === 'string' ? { status: b.status } : {}),
      },
    }
    return metadata
  } catch {
    return undefined
  }
}

function frozenContext(frozen: FrozenOperation): InterviewActionContext {
  return {
    questionId: frozen.questionId || undefined,
    expectedVersion: frozen.expectedVersion,
    idempotencyKey: frozen.idempotencyKey,
    confirmForTeaching: frozen.confirmForTeaching,
    reason: frozen.action === 'end' ? (frozen.base.status === 'ready_to_end' ? 'completed' : 'user') : undefined,
  }
}

function classifyFrozen(
  frozen: FrozenOperation,
  next: InterviewSnapshot,
  history: InterviewMessage[],
): 'accepted' | 'not-accepted' | 'unknown' {
  const base = frozen.base
  const noProgress = next.turn === base.turn
    && (next.version ?? base.version) === base.version
    && (next.currentQuestionId ?? null) === (base.questionId ?? null)
    && typeof next.endedAt !== 'number'
    && (base.status === undefined || next.status === base.status)

  if (frozen.action === 'end') {
    if (next.status === 'ended' || typeof next.endedAt === 'number') return 'accepted'
    return noProgress ? 'not-accepted' : 'unknown'
  }

  if (frozen.action === 'answer') {
    const candidateAfter = history.some(message => message.role === 'candidate'
      && typeof message.seq === 'number' && message.seq > base.lastSeq)
    if (frozen.answer) {
      const text = frozen.answer.finalText.trim()
      const matching = history.some(message => message.role === 'candidate'
        && typeof message.seq === 'number' && message.seq > base.lastSeq
        && message.text.trim() === text
        && (message.questionId == null || message.questionId === frozen.questionId))
      if (matching) return 'accepted'
    } else if (candidateAfter && next.turn > base.turn && next.answered > base.answered) {
      return 'accepted'
    }
    if (noProgress && !candidateAfter) return 'not-accepted'
    return 'unknown'
  }

  if (next.turn > base.turn
    && (next.version ?? 0) > base.version
    && next.answered === base.answered
    && next.skipped >= base.skipped) return 'accepted'
  if (noProgress) return 'not-accepted'
  return 'unknown'
}

export const useInterviewStore = defineStore('interview', () => {
  const snapshot = shallowRef<InterviewSnapshot>()
  const messages = shallowRef<InterviewMessage[]>([])
  const job = computed(() => jobs.find(j => j.id === snapshot.value?.jobId))
  const current = computed(() => mode.value === 'live' && snapshot.value?.status === 'ready_to_end' ? undefined : snapshot.value?.steps[snapshot.value.current])
  const draft = ref('')
  const loading = ref(true)
  const busy = ref(false)
  const error = ref('')
  const pendingSync = ref<'answer' | 'skip' | 'end'>()
  const mode = ref<InterviewMode>('demo')
  const capabilities = shallowRef<InterviewCapabilities>(createDemoAdapter().capabilities)
  const generationState = ref<GenerationState>('idle')
  const generationError = ref('')
  const reportStatus = ref<ReportStatusDetail>()
  const reportError = ref('')
  const streamError = ref('')
  const submissionState = ref<SubmissionState>('idle')
  const uncertainAction = ref<'answer' | 'skip' | 'end'>()

  let adapter: InterviewAdapter = createDemoAdapter()
  let unsubscribeEvents: (() => void) | undefined
  let refreshSeq = 0
  let generationPoll: AbortController | undefined
  let actionCache: { key: string; fingerprint: string } | undefined
  let frozenOperation: FrozenOperation | undefined

  // Only non-sensitive operation metadata is persisted (never answer text, drafts, cookies or tokens).
  function clearFrozen(removeStored: boolean) {
    const sessionId = frozenOperation?.sessionId
    frozenOperation = undefined
    submissionState.value = 'idle'
    uncertainAction.value = undefined
    if (removeStored) clearPersistedPending(sessionId)
  }

  function stopLiveWork() {
    unsubscribeEvents?.()
    unsubscribeEvents = undefined
    generationPoll?.abort()
    generationPoll = undefined
    refreshSeq += 1
    actionCache = undefined
  }

  function configure(nextMode: InterviewMode) {
    stopLiveWork()
    mode.value = nextMode
    adapter = nextMode === 'live' ? createLiveAdapter() : createDemoAdapter()
    capabilities.value = adapter.capabilities
    snapshot.value = undefined
    messages.value = []
    draft.value = ''
    loading.value = true
    busy.value = false
    error.value = ''
    pendingSync.value = undefined
    generationState.value = 'idle'
    generationError.value = ''
    reportStatus.value = undefined
    reportError.value = ''
    streamError.value = ''
    frozenOperation = undefined
    submissionState.value = 'idle'
    uncertainAction.value = undefined
  }

  function release() {
    configure('demo')
  }

  async function refresh(id: string) {
    const source = adapter
    const seq = ++refreshSeq
    const [next, history] = await Promise.all([source.getSnapshot(id), source.getMessages(id)])
    if (source !== adapter || seq !== refreshSeq) return
    snapshot.value = next
    messages.value = history
    if (next.capabilities) capabilities.value = next.capabilities
  }

  async function refreshReportStatus(source: InterviewAdapter = adapter) {
    if (source !== adapter || mode.value !== 'live') return
    const id = snapshot.value?.id
    if (!id) return
    reportError.value = ''
    try {
      if (source.getReportStatusDetail) {
        const detail = await source.getReportStatusDetail(id)
        if (source !== adapter) return
        reportStatus.value = detail
      } else {
        const status = await source.getReportStatus(id)
        if (source !== adapter || status === 'unsupported') return
        reportStatus.value = { sessionId: id, status }
      }
    } catch (err) {
      if (source === adapter) reportError.value = liveFailure('获取报告状态失败', err)
    }
  }

  async function syncFromServer(id: string) {
    const source = adapter
    try {
      await refresh(id)
      if (source === adapter && mode.value === 'live' && snapshot.value?.endedAt) {
        await refreshReportStatus(source)
      }
    } catch (err) {
      if (source === adapter) streamError.value = liveFailure('实时同步失败', err)
    }
  }

  function handleServerEvent(id: string, event: InterviewEvent) {
    if (mode.value !== 'live') return
    const eventSession = event.data.sessionId
    if (typeof eventSession === 'string' && eventSession !== id) return
    streamError.value = ''
    if (event.event === 'reply.completed' || event.event === 'reply.failed'
      || event.event === 'session.updated' || event.event === 'session.ended') {
      void syncFromServer(id)
    }
  }

  async function waitForGeneration(source: InterviewAdapter, id: string, generationId: string): Promise<WaitOutcome> {
    if (!source.getGeneration) return { kind: 'error', error: new Error('适配器不支持生成状态查询') }
    const controller = new AbortController()
    generationPoll?.abort()
    generationPoll = controller
    const totalTimer = setTimeout(() => {
      controller.abort(new PollTimeoutError(POLL_TIMEOUT_MS))
    }, POLL_TIMEOUT_MS)
    try {
      while (source === adapter && !controller.signal.aborted) {
        const generation = await source.getGeneration(id, generationId, controller.signal)
        if (source !== adapter) return { kind: 'aborted' }
        if (generation.status === 'completed') return { kind: 'completed' }
        if (generation.status === 'failed' || generation.status === 'cancelled') {
          return { kind: 'failed', error: generation.error }
        }
        await abortableDelay(POLL_INTERVAL_MS, controller.signal)
      }
      return { kind: 'aborted' }
    } catch (err) {
      if (controller.signal.aborted) {
        const reason = controller.signal.reason
        if (reason instanceof PollTimeoutError) return { kind: 'poll-timeout', error: reason }
        return { kind: 'aborted' }
      }
      if (err instanceof RequestTimeoutError) return { kind: 'request-timeout', error: err }
      return { kind: 'error', error: err }
    } finally {
      clearTimeout(totalTimer)
      if (generationPoll === controller) generationPoll = undefined
    }
  }

  async function applyGenerationOutcome(source: InterviewAdapter, id: string, outcome: WaitOutcome) {
    if (source !== adapter) return
    if (outcome.kind === 'completed') {
      generationState.value = 'idle'
      await refresh(id)
      if (source === adapter) pendingSync.value = undefined
    } else if (outcome.kind === 'failed') {
      generationState.value = 'failed'
      generationError.value = generationFailure(outcome.error)
      error.value = `生成失败：${generationError.value}`
      pendingSync.value = undefined
      try { await refresh(id) } catch { /* keep the generation error visible */ }
    } else if (outcome.kind === 'request-timeout') {
      error.value = '操作已接受，但查询生成结果超时。请重试同步，不必再次提交。'
    } else if (outcome.kind === 'poll-timeout') {
      error.value = '操作已接受，但等待生成结果超时。请重试同步，不必再次提交。'
    } else if (outcome.kind === 'error') {
      error.value = `操作已接受，但生成结果查询失败：${errorText(outcome.error)}。请重试同步，不必再次提交。`
    }
  }

  async function afterAccepted(
    source: InterviewAdapter,
    id: string,
    action: 'answer' | 'skip' | 'end',
    receipt?: InterviewActionResult | void,
  ) {
    pendingSync.value = action
    if (action === 'end') {
      await refresh(id)
      if (source === adapter) await refreshReportStatus(source)
      if (source === adapter) pendingSync.value = undefined
      return
    }
    const generationId = receipt && typeof receipt === 'object' ? receipt.generationId : undefined
    if (source.getGeneration && generationId) {
      generationState.value = 'generating'
      await refresh(id)
      const outcome = await waitForGeneration(source, id, generationId)
      await applyGenerationOutcome(source, id, outcome)
      return
    }
    await refresh(id)
    if (source === adapter && mode.value === 'live' && snapshot.value?.endedAt) {
      await refreshReportStatus(source)
    }
    if (source === adapter) pendingSync.value = undefined
  }

  async function reconcileUncertain() {
    if (mode.value !== 'live' || busy.value) return
    const frozen = frozenOperation
    if (!frozen) return
    if (submissionState.value !== 'uncertain'
      && submissionState.value !== 'recoverable'
      && submissionState.value !== 'blocked') return
    const source = adapter
    const id = frozen.sessionId
    const seq = ++refreshSeq
    busy.value = true
    error.value = ''
    try {
      const [next, history] = await Promise.all([source.getSnapshot(id), source.getMessages(id)])
      if (source !== adapter || seq !== refreshSeq) return
      snapshot.value = next
      messages.value = history
      if (next.capabilities) capabilities.value = next.capabilities
      const verdict = classifyFrozen(frozen, next, history)
      if (verdict === 'accepted') {
        clearFrozen(true)
        actionCache = undefined
        if (frozen.action === 'answer') draft.value = ''
        generationError.value = ''
        const generationId = typeof next.generationId === 'string' ? next.generationId : undefined
        await afterAccepted(source, id, frozen.action, { generationId })
      } else if (verdict === 'not-accepted') {
        if (frozen.action === 'answer' && !frozen.answer) {
          clearFrozen(true)
          error.value = '上次回答未被服务端接受，原回答内容未保存，请重新作答。'
        } else {
          submissionState.value = 'recoverable'
          error.value = '原操作尚未被服务端接受。已冻结原请求参数与幂等键，可恢复原提交。'
        }
      } else {
        submissionState.value = 'blocked'
        error.value = '无法根据服务端状态确认上次操作结果，已保持阻断。请稍后重新核对或返回准备页。'
      }
    } catch (err) {
      if (source === adapter) {
        if (pendingSync.value) {
          error.value = '操作已接受，但未同步到最新进度。请重试同步，不必再次提交。'
        } else {
          error.value = liveFailure('核对未决操作失败', err)
        }
      }
    } finally {
      if (source === adapter) busy.value = false
    }
  }

  async function recoverUncertain() {
    if (mode.value !== 'live' || busy.value) return
    const frozen = frozenOperation
    if (!frozen || submissionState.value !== 'recoverable') return
    if (frozen.action === 'answer' && !frozen.answer) {
      clearFrozen(true)
      error.value = '原回答内容未保存，无法恢复原提交，请重新作答。'
      return
    }
    const source = adapter
    const id = frozen.sessionId
    const context = frozenContext(frozen)
    busy.value = true
    error.value = ''
    submissionState.value = 'submitting'
    try {
      let receipt: InterviewActionResult | void
      if (frozen.action === 'answer') {
        receipt = await source.submitAnswer(id, frozen.turn, frozen.answer!, context)
      } else if (frozen.action === 'skip') {
        receipt = await source.skipQuestion(id, frozen.turn, context)
      } else {
        receipt = await source.endSession(id, frozen.turn, context)
      }
      if (source !== adapter) return
      clearFrozen(true)
      actionCache = undefined
      if (frozen.action === 'answer') draft.value = ''
      generationError.value = ''
      await afterAccepted(source, id, frozen.action, receipt)
    } catch (err) {
      if (source !== adapter) return
      if (submissionState.value === 'submitting') {
        if (isUncertainTransportError(err)) {
          submissionState.value = 'uncertain'
          error.value = `恢复提交结果仍未确认：${errorText(err)}。已保留原请求，请核对服务端状态，勿重复提交。`
        } else {
          clearFrozen(true)
          actionCache = undefined
          if (err instanceof ApiError && err.status === 409) {
            try { await refresh(id) } catch { /* keep the original failure visible */ }
          }
          error.value = liveFailure('恢复原提交失败', err)
        }
      } else if (pendingSync.value) {
        error.value = '操作已接受，但未同步到最新进度。请重试同步，不必再次提交。'
      } else {
        error.value = liveFailure('恢复原提交失败', err)
      }
    } finally {
      if (source === adapter) busy.value = false
    }
  }

  async function open(id: string) {
    const source = adapter
    loading.value = true
    error.value = ''
    streamError.value = ''
    try {
      await source.initialize?.()
      if (source !== adapter) return
      await refresh(id)
      if (source !== adapter) return
      if (mode.value === 'live') {
        if (source.subscribeEvents) {
          unsubscribeEvents?.()
          unsubscribeEvents = source.subscribeEvents(id, {
            lastEventId: snapshot.value?.lastEventId ?? 0,
            onEvent: event => {
              if (source === adapter) handleServerEvent(id, event)
            },
            onError: err => {
              if (source === adapter) streamError.value = liveFailure('实时事件连接失败', err)
            },
          })
        }
        const pending = readPersistedPending(id)
        if (pending) {
          frozenOperation = { ...pending }
          submissionState.value = 'uncertain'
          uncertainAction.value = pending.action
          await reconcileUncertain()
        } else if (snapshot.value?.endedAt) {
          await refreshReportStatus(source)
        }
      }
    } catch (err) {
      if (source === adapter) {
        error.value = mode.value === 'live'
          ? liveFailure('无法加载面试会话', err)
          : '链接无效，或此标签页中没有对应的演示进度。'
      }
    } finally {
      if (source === adapter) loading.value = false
    }
  }

  async function syncAccepted() {
    const id = snapshot.value?.id
    if (!id || !pendingSync.value || busy.value || submissionState.value !== 'idle') return
    const source = adapter
    busy.value = true
    error.value = ''
    try {
      await refresh(id)
      if (source !== adapter) return
      if (mode.value === 'live' && source.getGeneration && snapshot.value?.generationId) {
        const generationId = snapshot.value.generationId
        generationState.value = 'generating'
        const outcome = await waitForGeneration(source, id, generationId)
        await applyGenerationOutcome(source, id, outcome)
      } else {
        if (mode.value === 'live' && snapshot.value?.endedAt) await refreshReportStatus(source)
        pendingSync.value = undefined
      }
    } catch (err) {
      if (source === adapter) {
        error.value = mode.value === 'live'
          ? liveFailure('无法恢复最新进度', err)
          : '无法恢复最新进度。操作已接受，请重试同步，不必再次提交。'
      }
    } finally {
      if (source === adapter) busy.value = false
    }
  }

  async function recoverEmptyReply(action: 'retry'|'continue-plan') {
    const s=snapshot.value, source=adapter
    if (mode.value!=='live' || busy.value || !s?.generationId || s.version===undefined || s.status!=='generation_failed') return
    const gid=s.generationId, id=s.id
    busy.value=true; error.value=''
    try {
      const r=await recoveryRequest<{generationId:string}>('interviews/'+encodeURIComponent(id)+'/generations/'+encodeURIComponent(gid)+'/'+action,
        {method:'POST',body:{expectedVersion:s.version},idempotencyKey:'generation:'+gid+':'+action})
      if (source!==adapter) return
      pendingSync.value='answer'; generationState.value='generating'; generationError.value=''
      try {
        await refresh(id)
        const result=await waitForGeneration(source,id,r.generationId)
        await applyGenerationOutcome(source,id,result)
      } finally { if(source===adapter && snapshot.value?.status!=='generating') pendingSync.value=undefined }
    } catch (err) {
      if(source===adapter) {
        await refresh(id).catch(()=>undefined)
        if (snapshot.value?.status==='generation_failed' && snapshot.value.generationId===gid)
          error.value=liveFailure('未确认本次操作，可刷新核对，不必再次作答',err)
      }
    } finally { if(source===adapter) busy.value=false }
  }

  function actionFingerprint(action: string, session: InterviewSnapshot) {
    return JSON.stringify({
      action,
      id: session.id,
      turn: session.turn,
      questionId: session.currentQuestionId ?? '',
      version: session.version ?? null,
    })
  }

  async function act(action: 'answer' | 'skip' | 'end', voice?: Extract<InterviewAnswer, { modality: 'voice' }>) {
    const session = snapshot.value
    if (!session || busy.value || pendingSync.value || submissionState.value !== 'idle'
      || session.endedAt || (action !== 'end' && !current.value)) return
    if (action === 'answer' && !draft.value.trim()) return
    if (mode.value === 'live' && action === 'answer' && voice && (!capabilities.value.supportsAsr || !voice.voiceProof)) {
      error.value = '请先完成并核对本题转写，或切换至文字回答。'
      return
    }
    if (mode.value === 'live' && action !== 'end'
      && (session.version === undefined || !session.currentQuestionId)) {
      error.value = '会话信息不完整，请等待快照加载或刷新页面后重试。'
      return
    }
    if (mode.value === 'live' && action === 'end' && session.version === undefined) {
      error.value = '会话信息不完整，请等待快照加载或刷新页面后重试。'
      return
    }
    const { id, turn } = session
    const source = adapter
    const answer: InterviewAnswer | undefined = action === 'answer'
      ? (voice ?? { modality: 'text', originalText: draft.value, finalText: draft.value })
      : undefined
    const fingerprint = actionFingerprint(action, session)
    if (!actionCache || actionCache.fingerprint !== fingerprint) {
      actionCache = { key: newIdempotencyKey(), fingerprint }
    }
    let frozen: FrozenOperation | undefined
    if (mode.value === 'live') {
      const liveAnswer = answer
      frozen = {
        action,
        sessionId: id,
        questionId: session.currentQuestionId ?? '',
        turn,
        expectedVersion: session.version ?? 0,
        idempotencyKey: actionCache.key,
        base: {
          turn: session.turn,
          version: session.version ?? 0,
          questionId: session.currentQuestionId ?? null,
          lastSeq: session.lastSeq ?? 0,
          answered: session.answered,
          skipped: session.skipped,
          ...(session.status !== undefined ? { status: session.status } : {}),
        },
        ...(liveAnswer ? { answer: liveAnswer } : {}),
        ...(action === 'answer' && session.rubricVersion === PRACTICE_RUBRIC_VERSION ? { confirmForTeaching: true } : {}),
      }
      frozenOperation = frozen
      submissionState.value = 'submitting'
      uncertainAction.value = action
      persistPending(frozen)
    }
    busy.value = true
    error.value = ''
    streamError.value = ''
    try {
      let receipt: InterviewActionResult | void
      if (frozen) {
        const context = frozenContext(frozen)
        if (frozen.action === 'answer') receipt = await source.submitAnswer(id, frozen.turn, frozen.answer!, context)
        else if (frozen.action === 'skip') receipt = await source.skipQuestion(id, frozen.turn, context)
        else receipt = await source.endSession(id, frozen.turn, context)
      } else if (action === 'answer') {
        receipt = await source.submitAnswer(id, turn, answer!, {
          questionId: session.currentQuestionId ?? undefined,
          expectedVersion: session.version,
          idempotencyKey: actionCache.key,
        })
      } else if (action === 'skip') {
        receipt = await source.skipQuestion(id, turn, {
          questionId: session.currentQuestionId ?? undefined,
          expectedVersion: session.version,
          idempotencyKey: actionCache.key,
        })
      } else {
        receipt = await source.endSession(id, turn, {
          questionId: session.currentQuestionId ?? undefined,
          expectedVersion: session.version,
          idempotencyKey: actionCache.key,
          reason: 'user',
        })
      }
      if (source !== adapter) return
      actionCache = undefined
      if (frozen) {
        clearFrozen(true)
        generationError.value = ''
      }
      draft.value = ''
      if (mode.value === 'live') {
        await afterAccepted(source, id, action, receipt)
      } else {
        pendingSync.value = action
        await refresh(id)
        if (source === adapter) pendingSync.value = undefined
      }
    } catch (err) {
      if (source !== adapter) return
      if (mode.value === 'live') {
        if (frozenOperation && submissionState.value === 'submitting') {
          if (isUncertainTransportError(err)) {
            actionCache = undefined
            submissionState.value = 'uncertain'
            error.value = `提交结果未确认：${errorText(err)}。已冻结原操作参数与幂等键，请先核对服务端状态，勿重复提交。`
          } else {
            clearFrozen(true)
            if (err instanceof ApiError && (err.status === 409 || err.status === 401 || err.status === 404)) {
              actionCache = undefined
              if (err.status === 409) {
                try { await refresh(id) } catch { /* keep original error */ }
              }
            }
            const label = action === 'answer' ? '提交回答失败' : action === 'skip' ? '跳题失败' : '结束面试失败'
            error.value = liveFailure(label, err)
          }
        } else if (pendingSync.value) {
          error.value = '操作已接受，但未同步到最新进度。请重试同步，不必再次提交。'
        } else {
          const label = action === 'answer' ? '提交回答失败' : action === 'skip' ? '跳题失败' : '结束面试失败'
          error.value = liveFailure(label, err)
        }
      } else {
        error.value = pendingSync.value
          ? '操作已接受，但未同步到最新进度。请重试同步，不必再次提交。'
          : '无法更新演示进度。请检查会话存储，未提交的草稿仍保留在此页。'
      }
    } finally {
      if (source === adapter) busy.value = false
    }
  }

  return {
    snapshot, messages, current, job, capabilities, draft, loading, busy, error, pendingSync,
    mode, generationState, generationError, reportStatus, reportError, streamError,
    submissionState, uncertainAction,
    configure, open, act, recoverEmptyReply, syncAccepted, reconcileUncertain, recoverUncertain, release, refreshReportStatus,
  }
})
