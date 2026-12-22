import { apiPath, errorFromResponse, newIdempotencyKey, requestJson } from '../client'
import type { InterviewAdapter } from './adapter'
import type {
  BackendErrorInfo,
  GenerationResult,
  GenerationStatus,
  InterviewActionContext,
  InterviewActionResult,
  InterviewAnswer,
  InterviewCapabilities,
  InterviewEvent,
  InterviewEventData,
  InterviewEventSubscription,
  InterviewMessage,
  InterviewSnapshot,
  InterviewStep,
  Outcome,
  PublishedReport,
  ReportDimension,
  ReportStatusDetail,
  ReportStatusValue,
  ReportSuggestion,
} from '../../types/interview'
import type { JobId } from '../../types/job'

interface RawCapabilities {
  mode?: string
  supportsSkip?: boolean
  supportsPause?: boolean
  supportsStreaming?: boolean
  supportsReport?: boolean
  supportsAsr?: boolean
}

interface RawStep {
  index: number
  stage: string
  status?: string
  outcome?: string | null
  questionType?: string
  followUpDone?: boolean
}

interface RawSnapshot {
  id: string
  jobId: string
  startedAt: number
  endedAt?: number | null
  steps?: RawStep[]
  current?: number
  dimensions?: string[]
  turn?: number
  answered?: number
  skipped?: number
  version?: number
  status?: string
  currentQuestionId?: string | null
  currentQuestion?: string | null
  currentIsFollowUp?: boolean
  followUpsUsed?: number
  generationId?: string | null
  elapsedMs?: number
  serverTime?: number
  lastEventId?: number
  lastSeq?: number
  reportStatus?: string | null
  reportId?: string | null
  rubricVersion?: string
  capabilities?: RawCapabilities
}

interface RawMessage {
  messageId?: string
  seq?: number
  role: string
  text: string
  at: number
  question?: number | null
  questionId?: string | null
  parentQuestionId?: string | null
  followUp?: boolean
  modality?: string
  answerRevision?: number
  finalTextSha256?: string
}

interface RawMessagePage {
  items?: RawMessage[]
  nextAfterSeq?: number
  hasMore?: boolean
}

interface RawReceipt {
  id?: string
  messageId?: string
  seq?: number
  turn?: number
  version?: number
  status?: string
  generationId?: string
  retryOf?: string
  skipped?: number
  endedAt?: number
  answered?: number
  reportStatus?: string | null
  reportId?: string | null
  snapshotId?: string
  reportTaskId?: string | null
  sessionVersion?: number
  throughSeq?: number
  currentQuestionId?: string
  elapsedMs?: number
  serverTime?: number
}

interface RawGeneration {
  generationId: string
  status: string
  version: number
  decision?: string
  message?: RawMessage
  error?: unknown
}

interface RawReportStatus {
  sessionId: string
  status: string
  reportId?: string
  retryAfterMs?: number
  error?: unknown
}

interface RawReport {
  reportId?: string
  sessionId?: string
  jobId?: string
  sessionVersion?: number | null
  rubricVersion?: string
  generatedAt?: number
  status?: string
  scale?: number
  overallScore?: number | null
  summary?: string
  dimensions?: unknown[]
  strengths?: unknown[]
  weaknesses?: unknown[]
  suggestions?: unknown[]
}

const LIVE_CAPABILITIES: InterviewCapabilities = {
  mode: 'live',
  supportsSkip: true,
  supportsPause: true,
  supportsStreaming: true,
  supportsReport: true,
  supportsAsr: false,
}

const REPORT_STATUSES: readonly ReportStatusDetail['status'][] = [
  'pending',
  'ready',
  'failed',
  'review_required',
  'insufficient_data',
]

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

export function normalizeBackendError(value: unknown): BackendErrorInfo | undefined {
  if (!isRecord(value)) return undefined
  const code = typeof value.code === 'string' && value.code ? value.code : 'UNKNOWN_ERROR'
  const message = typeof value.message === 'string' && value.message ? value.message : '请求失败'
  const requestId = typeof value.requestId === 'string' ? value.requestId : undefined
  const retryable = typeof value.retryable === 'boolean' ? value.retryable : undefined
  return { code, message, requestId, retryable }
}

export function mapMessage(raw: RawMessage): InterviewMessage {
  const role = raw.role === 'interviewer' || raw.role === 'candidate' || raw.role === 'system'
    ? raw.role
    : 'system'
  const message: InterviewMessage = {
    role,
    text: raw.text,
    at: raw.at,
    followUp: Boolean(raw.followUp),
  }
  if (typeof raw.question === 'number') message.question = raw.question
  if (raw.messageId) message.messageId = raw.messageId
  if (typeof raw.seq === 'number') message.seq = raw.seq
  if (raw.questionId !== undefined) message.questionId = raw.questionId
  if (raw.parentQuestionId !== undefined) message.parentQuestionId = raw.parentQuestionId
  if (raw.modality === 'text' || raw.modality === 'voice') message.modality = raw.modality
  if (typeof raw.answerRevision === 'number') message.answerRevision = raw.answerRevision
  if (raw.finalTextSha256) message.finalTextSha256 = raw.finalTextSha256
  return message
}

export function mapCapabilities(raw?: RawCapabilities): InterviewCapabilities {
  return {
    mode: 'live',
    supportsSkip: Boolean(raw?.supportsSkip),
    supportsPause: Boolean(raw?.supportsPause),
    supportsStreaming: Boolean(raw?.supportsStreaming),
    supportsReport: Boolean(raw?.supportsReport),
    supportsAsr: Boolean(raw?.supportsAsr),
  }
}

export function mapSnapshot(raw: RawSnapshot): InterviewSnapshot {
  const steps: InterviewStep[] = (raw.steps ?? [])
    .slice()
    .sort((a, b) => a.index - b.index)
    .map(step => {
      const outcome: Outcome | undefined = step.outcome === 'answered' || step.outcome === 'skipped'
        ? step.outcome
        : undefined
      const current = typeof raw.current === 'number' ? raw.current : 0
      const result: InterviewStep = { stage: step.stage }
      if (outcome) result.outcome = outcome
      if (raw.currentIsFollowUp && step.index === current) result.followUp = 'current'
      result.index = step.index
      if (step.status) result.status = step.status
      if (step.questionType) result.questionType = step.questionType
      if (step.followUpDone !== undefined) result.followUpDone = Boolean(step.followUpDone)
      return result
    })
  const snapshot: InterviewSnapshot = {
    id: raw.id,
    jobId: raw.jobId as JobId,
    startedAt: raw.startedAt,
    steps,
    current: typeof raw.current === 'number' ? raw.current : 0,
    dimensions: Array.isArray(raw.dimensions) ? raw.dimensions.filter((item): item is string => typeof item === 'string') : [],
    turn: typeof raw.turn === 'number' ? raw.turn : 0,
    answered: typeof raw.answered === 'number' ? raw.answered : 0,
    skipped: typeof raw.skipped === 'number' ? raw.skipped : 0,
  }
  if (typeof raw.endedAt === 'number') snapshot.endedAt = raw.endedAt
  if (typeof raw.version === 'number') snapshot.version = raw.version
  if (raw.status) snapshot.status = raw.status
  if (raw.currentQuestionId !== undefined) snapshot.currentQuestionId = raw.currentQuestionId
  if (raw.currentQuestion !== undefined) snapshot.currentQuestion = raw.currentQuestion
  if (raw.currentIsFollowUp !== undefined) snapshot.currentIsFollowUp = Boolean(raw.currentIsFollowUp)
  if (typeof raw.followUpsUsed === 'number') snapshot.followUpsUsed = raw.followUpsUsed
  if (raw.generationId !== undefined) snapshot.generationId = raw.generationId
  if (typeof raw.elapsedMs === 'number') snapshot.elapsedMs = raw.elapsedMs
  if (typeof raw.serverTime === 'number') snapshot.serverTime = raw.serverTime
  if (typeof raw.lastEventId === 'number') snapshot.lastEventId = raw.lastEventId
  if (typeof raw.lastSeq === 'number') snapshot.lastSeq = raw.lastSeq
  if (raw.reportStatus !== undefined) snapshot.reportStatus = raw.reportStatus
  if (raw.reportId !== undefined) snapshot.reportId = raw.reportId
  if (typeof raw.rubricVersion === 'string') snapshot.rubricVersion = raw.rubricVersion
  if (raw.capabilities) snapshot.capabilities = mapCapabilities(raw.capabilities)
  return snapshot
}

function mapReceipt(raw: RawReceipt): InterviewActionResult {
  const receipt: InterviewActionResult = {}
  if (raw.id !== undefined) receipt.id = raw.id
  if (raw.messageId !== undefined) receipt.messageId = raw.messageId
  if (raw.seq !== undefined) receipt.seq = raw.seq
  if (raw.turn !== undefined) receipt.turn = raw.turn
  if (raw.version !== undefined) receipt.version = raw.version
  if (raw.status !== undefined) receipt.status = raw.status
  if (raw.generationId !== undefined) receipt.generationId = raw.generationId
  if (raw.retryOf !== undefined) receipt.retryOf = raw.retryOf
  if (raw.skipped !== undefined) receipt.skipped = raw.skipped
  if (raw.endedAt !== undefined) receipt.endedAt = raw.endedAt
  if (raw.answered !== undefined) receipt.answered = raw.answered
  if (raw.reportStatus !== undefined) receipt.reportStatus = raw.reportStatus
  if (raw.reportId !== undefined) receipt.reportId = raw.reportId
  if (raw.snapshotId !== undefined) receipt.snapshotId = raw.snapshotId
  if (raw.reportTaskId !== undefined) receipt.reportTaskId = raw.reportTaskId
  if (raw.sessionVersion !== undefined) receipt.sessionVersion = raw.sessionVersion
  if (raw.throughSeq !== undefined) receipt.throughSeq = raw.throughSeq
  if (raw.currentQuestionId !== undefined) receipt.currentQuestionId = raw.currentQuestionId
  if (raw.elapsedMs !== undefined) receipt.elapsedMs = raw.elapsedMs
  if (raw.serverTime !== undefined) receipt.serverTime = raw.serverTime
  return receipt
}

function mapGeneration(raw: RawGeneration): GenerationResult {
  const status: GenerationStatus = raw.status === 'pending' || raw.status === 'running'
    || raw.status === 'completed' || raw.status === 'failed' || raw.status === 'cancelled'
    ? raw.status
    : 'failed'
  const result: GenerationResult = {
    generationId: raw.generationId,
    status,
    version: raw.version,
  }
  if (raw.decision) result.decision = raw.decision
  if (raw.message) result.message = mapMessage(raw.message)
  const error = normalizeBackendError(raw.error)
  if (error) result.error = error
  return result
}

function mapReportStatus(raw: RawReportStatus): ReportStatusDetail {
  if (!REPORT_STATUSES.includes(raw.status as ReportStatusDetail['status'])) {
    throw new Error(`未知报告状态：${raw.status}`)
  }
  const detail: ReportStatusDetail = {
    sessionId: raw.sessionId,
    status: raw.status as ReportStatusDetail['status'],
  }
  if (raw.reportId) detail.reportId = raw.reportId
  if (typeof raw.retryAfterMs === 'number') detail.retryAfterMs = raw.retryAfterMs
  const error = normalizeBackendError(raw.error)
  if (error) detail.error = error
  return detail
}

function mapReportDimension(value: unknown): ReportDimension | undefined {
  if (!isRecord(value)) return undefined
  const key = typeof value.key === 'string' ? value.key : ''
  const label = typeof value.label === 'string' ? value.label : ''
  if (!key || !label) return undefined
  return {
    key,
    label,
    score: typeof value.score === 'number' ? value.score : null,
    rationale: typeof value.rationale === 'string' ? value.rationale : '',
    messageIds: Array.isArray(value.messageIds) ? value.messageIds.filter((x): x is string => typeof x === 'string') : [],
    evidenceIds: Array.isArray(value.evidenceIds) ? value.evidenceIds.filter((x): x is string => typeof x === 'string') : [],
  }
}

function mapReportSuggestion(value: unknown): ReportSuggestion | undefined {
  if (!isRecord(value)) return undefined
  return {
    dimension: typeof value.dimension === 'string' ? value.dimension : '',
    action: typeof value.action === 'string' ? value.action : '',
    acceptance: typeof value.acceptance === 'string' ? value.acceptance : '',
  }
}

export function mapReport(raw: RawReport): PublishedReport {
  if (!raw.reportId || !raw.sessionId) throw new Error('报告响应缺少必要标识')
  if (raw.jobId !== 'java-backend' && raw.jobId !== 'web-frontend') throw new Error('报告岗位无效')
  return {
    reportId: raw.reportId,
    sessionId: raw.sessionId,
    jobId: raw.jobId,
    sessionVersion: typeof raw.sessionVersion === 'number' ? raw.sessionVersion : null,
    rubricVersion: typeof raw.rubricVersion === 'string' ? raw.rubricVersion : '',
    generatedAt: typeof raw.generatedAt === 'number' ? raw.generatedAt : 0,
    status: typeof raw.status === 'string' ? raw.status : '',
    scale: typeof raw.scale === 'number' ? raw.scale : 100,
    overallScore: typeof raw.overallScore === 'number' ? raw.overallScore : null,
    summary: typeof raw.summary === 'string' ? raw.summary : '',
    dimensions: (raw.dimensions ?? []).map(mapReportDimension).filter((item): item is ReportDimension => Boolean(item)),
    strengths: (raw.strengths ?? []).filter((item): item is string => typeof item === 'string'),
    weaknesses: (raw.weaknesses ?? []).filter((item): item is string => typeof item === 'string'),
    suggestions: (raw.suggestions ?? []).map(mapReportSuggestion).filter((item): item is ReportSuggestion => Boolean(item)),
  }
}

function parseEventBlock(block: string): InterviewEvent | null {
  let id: number | undefined
  let event = 'message'
  const dataLines: string[] = []
  for (const line of block.split(/\r?\n/)) {
    if (!line || line.startsWith(':')) continue
    const colon = line.indexOf(':')
    const field = colon < 0 ? line : line.slice(0, colon)
    let value = colon < 0 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'id') {
      const parsed = Number(value)
      if (Number.isSafeInteger(parsed) && parsed >= 0) id = parsed
    } else if (field === 'event') {
      event = value || 'message'
    } else if (field === 'data') {
      dataLines.push(value)
    }
  }
  if (!dataLines.length) return null
  try {
    const parsed = JSON.parse(dataLines.join('\n')) as unknown
    if (!isRecord(parsed) || typeof parsed.eventId !== 'number' || typeof parsed.version !== 'number') return null
    const data = parsed as InterviewEventData
    if (data.eventId === undefined) return null
    void id
    return { event, data }
  } catch {
    return null
  }
}

function abortableDelay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException('Aborted', 'AbortError'))
      return
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(timer)
      reject(new DOMException('Aborted', 'AbortError'))
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

export function createLiveAdapter(): InterviewAdapter {
  let guestReady: Promise<void> | undefined

  async function ensureGuest(): Promise<void> {
    if (!guestReady) {
      guestReady = requestJson<{ guestId: string; expiresAt: number }>('guests', {
        method: 'POST',
        body: { reuse: true },
        idempotencyKey: newIdempotencyKey(),
      }).then(() => undefined).catch((error: unknown) => {
        guestReady = undefined
        throw error
      })
    }
    return guestReady
  }

  async function getMessages(id: string): Promise<InterviewMessage[]> {
    const all: InterviewMessage[] = []
    let afterSeq = 0
    for (let page = 0; page < 100; page += 1) {
      const raw = await requestJson<RawMessagePage>(
        `interviews/${encodeURIComponent(id)}/messages?afterSeq=${afterSeq}&limit=100`,
      )
      const items = raw.items ?? []
      for (const item of items) all.push(mapMessage(item))
      if (!raw.hasMore) break
      const next = typeof raw.nextAfterSeq === 'number' ? raw.nextAfterSeq : afterSeq
      if (next <= afterSeq) break
      afterSeq = next
    }
    return all
  }

  async function getReportStatusDetail(id: string): Promise<ReportStatusDetail> {
    const raw = await requestJson<RawReportStatus>(`interviews/${encodeURIComponent(id)}/report/status`)
    return mapReportStatus(raw)
  }

  function subscribeEvents(id: string, options: InterviewEventSubscription): () => void {
    const controller = new AbortController()
    let stopped = false
    let cursor = options.lastEventId ?? 0

    async function readStream(body: ReadableStream<Uint8Array>): Promise<boolean> {
      const reader = body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      let terminal = false
      try {
        while (!stopped && !controller.signal.aborted) {
          const { value, done } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          let boundary = buffer.indexOf('\n\n')
          while (boundary >= 0) {
            const block = buffer.slice(0, boundary)
            buffer = buffer.slice(boundary + 2)
            const event = parseEventBlock(block)
            if (event) {
              cursor = Math.max(cursor, event.data.eventId)
              if (event.event === 'session.ended') terminal = true
              options.onEvent(event)
            }
            boundary = buffer.indexOf('\n\n')
          }
        }
      } finally {
        reader.releaseLock()
      }
      return terminal
    }

    async function connect(): Promise<void> {
      while (!stopped && !controller.signal.aborted) {
        try {
          const headers = new Headers({ Accept: 'text/event-stream' })
          if (cursor > 0) headers.set('Last-Event-ID', String(cursor))
          const response = await fetch(apiPath(`interviews/${encodeURIComponent(id)}/events`, { afterEventId: cursor }), {
            headers,
            credentials: 'include',
            cache: 'no-store',
            signal: controller.signal,
          })
          if (!response.ok) {
            const error = await errorFromResponse(response, '实时事件连接失败')
            if (error.status === 401 || error.status === 403 || error.status === 404 || error.status === 410) {
              options.onError?.(error)
              return
            }
            throw error
          }
          if (!response.body) throw new Error('实时事件响应没有可读流')
          const terminal = await readStream(response.body)
          if (terminal) return
        } catch (error) {
          if (stopped || controller.signal.aborted) return
          options.onError?.(error)
        }
        if (stopped || controller.signal.aborted) return
        try {
          await abortableDelay(1500, controller.signal)
        } catch {
          return
        }
      }
    }

    void connect()
    return () => {
      stopped = true
      controller.abort()
    }
  }

  return {
    capabilities: LIVE_CAPABILITIES,
    initialize: ensureGuest,
    async createSession(jobId) {
      await ensureGuest()
      const created = await requestJson<RawReceipt>('interviews', {
        method: 'POST',
        body: { jobId },
        idempotencyKey: newIdempotencyKey(),
      })
      if (!created.id) throw new Error('创建面试响应缺少会话标识')
      return created.id
    },
    async getSnapshot(id) {
      const raw = await requestJson<RawSnapshot>(`interviews/${encodeURIComponent(id)}`)
      return mapSnapshot(raw)
    },
    getMessages,
    async submitAnswer(
      id: string,
      turn: number,
      answer: InterviewAnswer,
      context?: InterviewActionContext,
    ): Promise<InterviewActionResult> {
      if (!context?.questionId || context.expectedVersion === undefined) {
        throw new Error('缺少当前题目或会话版本，请刷新会话后重试。')
      }
      // V4 and C1 are distinct logical writes; keep both keys stable across transport retries.
      const key=context.idempotencyKey ?? newIdempotencyKey()
      let confirmationId: string | undefined
      if (answer.modality==='voice') {
        const p=answer.voiceProof
        if (!p || p.sessionId!==id || p.questionId!==context.questionId || p.turn!==turn ||
            p.expectedVersion!==context.expectedVersion || answer.transcription.status!=='ready') throw new Error('转写不属于当前题目或会话版本。')
        const c=await requestJson<{confirmationId:string;taskId:string;audioId:string;revision:number;finalText:string}>(
          `interviews/${encodeURIComponent(id)}/transcriptions/${encodeURIComponent(p.taskId)}/confirmations`,{
            method:'POST',idempotencyKey:key+'-voice-confirm',
            body:{questionId:p.questionId,turn,expectedVersion:p.expectedVersion,revision:p.revision,finalText:answer.finalText}})
        if (!c.confirmationId || c.taskId!==p.taskId || c.audioId!==answer.audio.id || c.revision!==p.revision ||
            c.finalText!==answer.finalText) throw new Error('服务端确认回执不匹配，未提交回答。')
        confirmationId=c.confirmationId
      }
      const raw = await requestJson<RawReceipt>(`interviews/${encodeURIComponent(id)}/answers`, {
        method: 'POST',
        body: {
          questionId: context.questionId,
          turn,
          expectedVersion: context.expectedVersion,
          modality: answer.modality,
          ...(confirmationId ? {confirmationId} : {}),
          ...(context.confirmForTeaching === true ? { confirmForTeaching: true } : {}),
          originalText: answer.originalText,
          finalText: answer.finalText,
        },
        idempotencyKey: key,
      })
      return mapReceipt(raw)
    },
    async skipQuestion(
      id: string,
      turn: number,
      context?: InterviewActionContext,
    ): Promise<InterviewActionResult> {
      if (!context?.questionId || context.expectedVersion === undefined) {
        throw new Error('缺少当前题目或会话版本，请刷新会话后重试。')
      }
      const raw = await requestJson<RawReceipt>(`interviews/${encodeURIComponent(id)}/skip`, {
        method: 'POST',
        body: {
          questionId: context.questionId,
          turn,
          expectedVersion: context.expectedVersion,
        },
        idempotencyKey: context.idempotencyKey ?? newIdempotencyKey(),
      })
      return mapReceipt(raw)
    },
    async pause(id, expectedVersion, idempotencyKey) {
      if (expectedVersion === undefined) throw new Error('缺少当前会话版本，请刷新会话后重试。')
      const raw = await requestJson<RawReceipt>(`interviews/${encodeURIComponent(id)}/pause`, {
        method: 'POST',
        body: { expectedVersion },
        idempotencyKey: idempotencyKey ?? newIdempotencyKey(),
      })
      return mapReceipt(raw)
    },
    async resume(id, expectedVersion, idempotencyKey) {
      if (expectedVersion === undefined) throw new Error('缺少当前会话版本，请刷新会话后重试。')
      const raw = await requestJson<RawReceipt>(`interviews/${encodeURIComponent(id)}/resume`, {
        method: 'POST',
        body: { expectedVersion },
        idempotencyKey: idempotencyKey ?? newIdempotencyKey(),
      })
      return mapReceipt(raw)
    },
    async endSession(
      id: string,
      turn: number,
      context?: InterviewActionContext,
    ): Promise<InterviewActionResult> {
      if (context?.expectedVersion === undefined) {
        throw new Error('缺少当前会话版本，请刷新会话后重试。')
      }
      void turn
      const raw = await requestJson<RawReceipt>(`interviews/${encodeURIComponent(id)}/end`, {
        method: 'POST',
        body: {
          expectedVersion: context.expectedVersion,
          reason: context.reason ?? 'user',
        },
        idempotencyKey: context.idempotencyKey ?? newIdempotencyKey(),
      })
      return mapReceipt(raw)
    },
    async getReportStatus(id): Promise<ReportStatusValue> {
      return (await getReportStatusDetail(id)).status
    },
    getReportStatusDetail,
    async getReport(id, reportId): Promise<PublishedReport> {
      const raw = await requestJson<RawReport>(
        `interviews/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}`,
      )
      return mapReport(raw)
    },
    async getGeneration(id, generationId, signal): Promise<GenerationResult> {
      const raw = await requestJson<RawGeneration>(
        `interviews/${encodeURIComponent(id)}/generations/${encodeURIComponent(generationId)}`,
        { signal },
      )
      return mapGeneration(raw)
    },
    async retryGeneration(id, generationId, expectedVersion, idempotencyKey) {
      const raw = await requestJson<RawReceipt>(
        `interviews/${encodeURIComponent(id)}/generations/${encodeURIComponent(generationId)}/retry`,
        {
          method: 'POST',
          body: { expectedVersion },
          idempotencyKey: idempotencyKey ?? newIdempotencyKey(),
        },
      )
      return mapReceipt(raw)
    },
    subscribeEvents,
  }
}

export const liveMapping = {
  mapSnapshot,
  mapMessage,
  mapCapabilities,
  mapGeneration,
  mapReport,
  mapReportStatus,
  mapReceipt,
  normalizeBackendError,
}
