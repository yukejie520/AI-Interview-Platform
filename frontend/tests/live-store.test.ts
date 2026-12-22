import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createLiveAdapter } from '../src/api/interview/live'
import { createDemoAdapter } from '../src/api/interview/mock'
import { useInterviewStore } from '../src/stores/interview'

const SESSION_ID = 'sess_test123'
const BASE_STEPS = [
  { index: 0, stage: '技术基础', status: 'current', outcome: null, questionType: 'technical', followUpDone: false },
  { index: 1, stage: '项目深挖', status: 'pending', outcome: null, questionType: 'project', followUpDone: false },
  { index: 2, stage: '场景分析', status: 'pending', outcome: null, questionType: 'scenario', followUpDone: false },
  { index: 3, stage: '技术应用', status: 'pending', outcome: null, questionType: 'technical', followUpDone: false },
  { index: 4, stage: '行为沟通', status: 'pending', outcome: null, questionType: 'behavior', followUpDone: false },
]

interface TestSnapshot {
  [key: string]: unknown
  id: string
  jobId: string
  startedAt: number
  endedAt: number | null
  current: number
  dimensions: string[]
  turn: number
  answered: number
  skipped: number
  version: number
  status: string
  currentQuestionId: string
  currentQuestion: string
  currentIsFollowUp: boolean
  generationId: string | null
  lastSeq: number
  reportStatus: string | null
  reportId: string | null
}

interface TestMessage {
  [key: string]: unknown
  messageId: string
  seq: number
  role: string
  text: string
  at: number
  question: number
  questionId: string
  followUp: boolean
  modality?: string
}

function makeSnapshot(overrides: Record<string, unknown> = {}): TestSnapshot {
  return {
    id: SESSION_ID,
    jobId: 'java-backend',
    startedAt: 1000,
    endedAt: null,
    steps: structuredClone(BASE_STEPS),
    current: 0,
    dimensions: ['技术正确性', '知识掌握深度', '逻辑严谨性', '岗位匹配度', '沟通表达能力'],
    turn: 0,
    answered: 0,
    skipped: 0,
    version: 1,
    status: 'awaiting_answer',
    currentQuestionId: 'Q1',
    currentQuestion: '第一道题',
    currentIsFollowUp: false,
    followUpsUsed: 0,
    generationId: null,
    elapsedMs: 0,
    serverTime: 2000,
    lastEventId: 1,
    lastSeq: 1,
    reportStatus: null,
    reportId: null,
    capabilities: {
      mode: 'live',
      supportsSkip: true,
      supportsPause: true,
      supportsStreaming: true,
      supportsReport: true,
      supportsAsr: false,
    },
    ...overrides,
  }
}

function initialMessages(): TestMessage[] {
  return [
    { messageId: 'msg_1', seq: 1, role: 'interviewer', text: '第一道题', at: 1000, question: 0, questionId: 'Q1', followUp: false },
  ]
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function headerOf(init: RequestInit | undefined, name: string): string | null {
  return new Headers(init?.headers).get(name)
}

function methodPath(input: RequestInfo | URL, init?: RequestInit) {
  const url = new URL(String(input), 'http://127.0.0.1')
  return `${(init?.method ?? 'GET').toUpperCase()} ${url.pathname}`
}

interface RecordedRequest {
  method: string
  path: string
  key: string
  body: unknown
  idempotencyKey: string | null
  signal?: AbortSignal | null
}

type Handler = (context: { init?: RequestInit; body: unknown; request: RecordedRequest }) => Response | Promise<Response>

function createMockServer() {
  const handlers: Record<string, Handler> = {}
  const requests: RecordedRequest[] = []
  const state = {
    snapshot: makeSnapshot(),
    messages: initialMessages(),
  }
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const key = methodPath(input, init)
    let body: unknown
    if (typeof init?.body === 'string') {
      try { body = JSON.parse(init.body) } catch { body = init.body }
    }
    const url = new URL(String(input), 'http://127.0.0.1')
    const request: RecordedRequest = {
      method: (init?.method ?? 'GET').toUpperCase(),
      path: url.pathname,
      key,
      body,
      idempotencyKey: headerOf(init, 'Idempotency-Key'),
      signal: init?.signal,
    }
    requests.push(request)
    const custom = handlers[key]
    if (custom) return custom({ init, body, request })
    if (key === 'POST /api/v1/guests') return jsonResponse({ guestId: 'guest_test', expiresAt: 999999 })
    if (key === `GET /api/v1/interviews/${SESSION_ID}`) return jsonResponse(state.snapshot)
    if (key === `GET /api/v1/interviews/${SESSION_ID}/messages`) {
      return jsonResponse({ items: state.messages, nextAfterSeq: state.snapshot.lastSeq, hasMore: false })
    }
    if (key === `GET /api/v1/interviews/${SESSION_ID}/events`) {
      return jsonResponse({ code: 'EVENT_CURSOR_EXPIRED', message: 'stop stream', requestId: 'req_sse', retryable: false }, 410)
    }
    return jsonResponse({ code: 'NOT_FOUND', message: 'unexpected mock route ' + key, requestId: 'req_mock', retryable: false }, 404)
  })
  return { state, handlers, requests, fetch: fetchMock }
}

function hangUntilAborted({ init }: { init?: RequestInit }) {
  return new Promise<Response>((_resolve, reject) => {
    const signal = init?.signal
    if (!signal) return
    const fail = () => reject(signal.reason instanceof Error ? signal.reason : new DOMException('Aborted', 'AbortError'))
    if (signal.aborted) fail()
    else signal.addEventListener('abort', fail, { once: true })
  })
}

function attachSse(server: ReturnType<typeof createMockServer>) {
  let controller: ReadableStreamDefaultController<Uint8Array> | undefined
  let closed = false
  const stream = new ReadableStream<Uint8Array>({
    start(c) { controller = c },
    cancel() { closed = true },
  })
  const sse = {
    response: new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } }),
    push(event: string, data: Record<string, unknown>) {
      if (closed || !controller) return
      const payload = { sessionId: SESSION_ID, ...data }
      controller.enqueue(new TextEncoder().encode(`id: ${String(data.eventId)}\nevent: ${event}\ndata: ${JSON.stringify(payload)}\n\n`))
    },
    close() {
      if (closed) return
      closed = true
      try { controller?.close() } catch { /* already closed */ }
    },
  }
  server.handlers[`GET /api/v1/interviews/${SESSION_ID}/events`] = ({ init }) => {
    init?.signal?.addEventListener('abort', () => {
      closed = true
      try { controller?.error(new DOMException('Aborted', 'AbortError')) } catch { /* already closed */ }
    }, { once: true })
    return sse.response
  }
  return sse
}

async function flushFakeTimers(count = 8) {
  for (let i = 0; i < count; i += 1) {
    await vi.advanceTimersByTimeAsync(0)
    await Promise.resolve()
  }
}

function acceptAnswer(server: ReturnType<typeof createMockServer>, text: string, nextQuestion = false) {
  const seq = server.state.snapshot.lastSeq + 1
  server.state.messages.push({
    messageId: 'msg_candidate',
    seq,
    role: 'candidate',
    text,
    at: 2100,
    question: server.state.snapshot.current,
    questionId: server.state.snapshot.currentQuestionId,
    followUp: Boolean(server.state.snapshot.currentIsFollowUp),
    modality: 'text',
  })
  const next = nextQuestion
    ? {
        version: server.state.snapshot.version + 2,
        turn: server.state.snapshot.turn + 1,
        answered: server.state.snapshot.answered + 1,
        status: 'awaiting_answer',
        currentQuestionId: 'Q2',
        currentQuestion: '下一道题',
        currentIsFollowUp: false,
        generationId: null,
        lastSeq: seq,
      }
    : {
        version: server.state.snapshot.version + 1,
        turn: server.state.snapshot.turn + 1,
        answered: server.state.snapshot.answered + 1,
        status: 'generating',
        generationId: 'gen_1',
        lastSeq: seq,
      }
  server.state.snapshot = { ...server.state.snapshot, ...next }
  if (nextQuestion) {
    server.state.messages.push({
      messageId: 'msg_next',
      seq: seq + 1,
      role: 'interviewer',
      text: '下一道题',
      at: 2200,
      question: 0,
      questionId: 'Q2',
      followUp: false,
    })
    server.state.snapshot = { ...server.state.snapshot, lastSeq: seq + 1 }
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.stubGlobal('sessionStorage', undefined)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('Live and Demo regression', () => {
  it('completes Live G1/S1/S2/C3/C1/C4/C2/C4/S5/R1 flow with frozen request parameters', async () => {
    const server = createMockServer()
    server.handlers['POST /api/v1/interviews'] = ({ body }) => jsonResponse({
      id: SESSION_ID,
      jobId: (body as { jobId: string }).jobId,
      status: 'awaiting_answer',
      version: 1,
      currentQuestionId: 'Q1',
      startedAt: 1000,
    }, 201)
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = ({ body }) => {
      expect(body).toEqual({
        questionId: 'Q1',
        turn: 0,
        expectedVersion: 1,
        modality: 'text',
        originalText: '正常回答',
        finalText: '正常回答',
      })
      acceptAnswer(server, '正常回答')
      return jsonResponse({
        messageId: 'msg_candidate',
        seq: 2,
        version: 2,
        turn: 1,
        status: 'generating',
        generationId: 'gen_1',
      }, 202)
    }
    let gen1Calls = 0
    server.handlers[`GET /api/v1/interviews/${SESSION_ID}/generations/gen_1`] = () => {
      gen1Calls += 1
      if (gen1Calls === 1) return jsonResponse({ generationId: 'gen_1', status: 'pending', version: 2 })
      server.state.snapshot = {
        ...server.state.snapshot,
        version: 3,
        status: 'awaiting_answer',
        currentQuestionId: 'Q2',
        currentQuestion: '下一道题',
        generationId: null,
      }
      return jsonResponse({ generationId: 'gen_1', status: 'completed', version: 3, decision: 'follow_up' })
    }
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/skip`] = ({ body }) => {
      expect(body).toEqual({ questionId: 'Q2', turn: 1, expectedVersion: 3 })
      server.state.snapshot = {
        ...server.state.snapshot,
        version: 4,
        turn: 2,
        status: 'generating',
        generationId: 'gen_2',
      }
      return jsonResponse({ turn: 2, skipped: 0, version: 4, status: 'generating', generationId: 'gen_2' }, 202)
    }
    server.handlers[`GET /api/v1/interviews/${SESSION_ID}/generations/gen_2`] = () => {
      server.state.snapshot = {
        ...server.state.snapshot,
        version: 5,
        status: 'awaiting_answer',
        currentQuestionId: 'Q3',
        currentQuestion: '第三题',
        generationId: null,
      }
      return jsonResponse({ generationId: 'gen_2', status: 'completed', version: 5, decision: 'next_question' })
    }
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/end`] = ({ body }) => {
      expect(body).toEqual({ expectedVersion: 5, reason: 'user' })
      server.state.snapshot = {
        ...server.state.snapshot,
        status: 'ended',
        endedAt: 6000,
        version: 6,
        reportStatus: 'pending',
        reportId: 'rep_1',
      }
      return jsonResponse({
        id: SESSION_ID,
        status: 'ended',
        endedAt: 6000,
        version: 6,
        answered: 1,
        skipped: 0,
        reportStatus: 'pending',
        reportId: 'rep_1',
      })
    }
    server.handlers[`GET /api/v1/interviews/${SESSION_ID}/report/status`] = () => jsonResponse({
      sessionId: SESSION_ID,
      status: 'ready',
      reportId: 'rep_1',
    })
    vi.stubGlobal('fetch', server.fetch)

    const live = createLiveAdapter()
    expect(await live.createSession('java-backend')).toBe(SESSION_ID)
    const store = useInterviewStore()
    store.configure('live')
    await store.open(SESSION_ID)
    expect(store.mode).toBe('live')
    expect(store.snapshot?.currentQuestionId).toBe('Q1')
    expect(store.capabilities.supportsReport).toBe(true)

    store.draft = '正常回答'
    await store.act('answer')
    expect(server.requests.some(r => r.key === `POST /api/v1/interviews/${SESSION_ID}/answers` && r.idempotencyKey)).toBe(true)
    expect(store.submissionState).toBe('idle')
    expect(store.busy).toBe(false)
    expect(store.pendingSync).toBeUndefined()
    expect(store.draft).toBe('')
    expect(store.snapshot?.currentQuestionId).toBe('Q2')
    expect(store.messages.some(m => m.role === 'candidate' && m.text === '正常回答')).toBe(true)

    await store.act('skip')
    expect(store.snapshot?.currentQuestionId).toBe('Q3')
    expect(store.pendingSync).toBeUndefined()

    await store.act('end')
    expect(store.snapshot?.endedAt).toBe(6000)
    expect(store.reportStatus?.status).toBe('ready')
    expect(store.reportStatus?.reportId).toBe('rep_1')
    expect(store.busy).toBe(false)
    store.release()
  })

  it('keeps Demo mode working without HTTP requests', async () => {
    const storage = new Map<string, string>()
    vi.stubGlobal('sessionStorage', {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => { storage.set(key, String(value)) },
      removeItem: (key: string) => { storage.delete(key) },
      clear: () => { storage.clear() },
    })
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const demo = createDemoAdapter()
    const id = await demo.createSession('java-backend')
    const store = useInterviewStore()
    store.configure('demo')
    await store.open(id)
    expect(store.mode).toBe('demo')
    expect(store.submissionState).toBe('idle')
    store.draft = '演示回答'
    await store.act('answer')
    expect(store.messages.some(m => m.role === 'candidate' && m.text === '演示回答')).toBe(true)
    await store.act('skip')
    await store.act('end')
    expect(store.snapshot?.endedAt).toBeTypeOf('number')
    expect(fetchMock).not.toHaveBeenCalled()
    store.release()
  })
})

describe('P1-02 uncertain write state machine', () => {
  it('freezes C1 accepted response timeout, blocks stale draft on SSE next question, and reconciles as accepted', async () => {
    vi.useFakeTimers()
    const server = createMockServer()
    const sse = attachSse(server)
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = ({ init }) => {
      acceptAnswer(server, '旧草稿')
      return hangUntilAborted({ init })
    }
    vi.stubGlobal('fetch', server.fetch)
    const store = useInterviewStore()
    store.configure('live')
    await store.open(SESSION_ID)
    store.draft = '旧草稿'
    const acting = store.act('answer')
    await flushFakeTimers()
    await vi.advanceTimersByTimeAsync(15000)
    await acting

    expect(store.submissionState).toBe('uncertain')
    expect(store.busy).toBe(false)
    expect(store.draft).toBe('旧草稿')
    expect(store.error).toContain('提交结果未确认')
    expect(server.requests.filter(r => r.key === `POST /api/v1/interviews/${SESSION_ID}/answers`)).toHaveLength(1)

    // SSE advances to the next question while the old operation remains uncertain.
    server.state.snapshot = {
      ...server.state.snapshot,
      version: 3,
      status: 'awaiting_answer',
      currentQuestionId: 'Q2',
      currentQuestion: '下一道题',
      generationId: null,
    }
    server.state.messages.push({
      messageId: 'msg_next',
      seq: 3,
      role: 'interviewer',
      text: '下一道题',
      at: 3000,
      question: 0,
      questionId: 'Q2',
      followUp: false,
    })
    server.state.snapshot = { ...server.state.snapshot, lastSeq: 3 }
    sse.push('reply.completed', { eventId: 3, version: 3, generationId: 'gen_1' })
    await flushFakeTimers(20)
    expect(store.snapshot?.currentQuestionId).toBe('Q2')
    expect(store.draft).toBe('旧草稿')
    expect(store.submissionState).toBe('uncertain')

    // Clicking submit again must not submit the stale draft to the new question.
    await store.act('answer')
    expect(server.requests.filter(r => r.key === `POST /api/v1/interviews/${SESSION_ID}/answers`)).toHaveLength(1)

    // Reconcile with S2/C3: original answer is accepted, old draft is cleared.
    await store.reconcileUncertain()
    expect(store.submissionState).toBe('idle')
    expect(store.draft).toBe('')
    expect(store.busy).toBe(false)
    expect(store.pendingSync).toBeUndefined()
    expect(store.snapshot?.currentQuestionId).toBe('Q2')
    expect(server.requests.filter(r => r.key === `POST /api/v1/interviews/${SESSION_ID}/answers`)).toHaveLength(1)
    store.release()
    sse.close()
  })

  it('recovers a confirmed-not-accepted C1 with the exact frozen payload and idempotency key', async () => {
    const server = createMockServer()
    let answerAttempts = 0
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = () => {
      answerAttempts += 1
      if (answerAttempts === 1) return Promise.reject(new TypeError('connection reset'))
      acceptAnswer(server, '恢复回答', true)
      return jsonResponse({
        messageId: 'msg_candidate',
        seq: 2,
        version: 2,
        turn: 1,
        status: 'generating',
        generationId: 'gen_recover',
      }, 202)
    }
    server.handlers[`GET /api/v1/interviews/${SESSION_ID}/generations/gen_recover`] = () => jsonResponse({
      generationId: 'gen_recover',
      status: 'completed',
      version: 3,
      decision: 'next_question',
    })
    vi.stubGlobal('fetch', server.fetch)
    const store = useInterviewStore()
    store.configure('live')
    await store.open(SESSION_ID)
    store.draft = '恢复回答'
    await store.act('answer')
    expect(store.submissionState).toBe('uncertain')
    expect(store.draft).toBe('恢复回答')
    expect(answerAttempts).toBe(1)

    await store.act('answer')
    expect(answerAttempts).toBe(1)

    await store.reconcileUncertain()
    expect(store.submissionState).toBe('recoverable')
    expect(store.draft).toBe('恢复回答')
    expect(store.error).toContain('尚未被服务端接受')

    await store.recoverUncertain()
    expect(answerAttempts).toBe(2)
    const answerRequests = server.requests.filter(r => r.key === `POST /api/v1/interviews/${SESSION_ID}/answers`)
    expect(answerRequests).toHaveLength(2)
    expect(answerRequests[0]?.idempotencyKey).toBeTruthy()
    expect(answerRequests[0]?.idempotencyKey).toBe(answerRequests[1]?.idempotencyKey)
    expect(answerRequests[0]?.body).toEqual(answerRequests[1]?.body)
    expect(answerRequests[1]?.body).toEqual({
      questionId: 'Q1',
      turn: 0,
      expectedVersion: 1,
      modality: 'text',
      originalText: '恢复回答',
      finalText: '恢复回答',
    })
    expect(store.submissionState).toBe('idle')
    expect(store.pendingSync).toBeUndefined()
    expect(store.busy).toBe(false)
    expect(store.draft).toBe('')
    expect(store.snapshot?.currentQuestionId).toBe('Q2')
    store.release()
  })

  it('keeps the correct state when a network error is followed by a 409 during recovery', async () => {
    const server = createMockServer()
    let answerAttempts = 0
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = () => {
      answerAttempts += 1
      if (answerAttempts === 1) return Promise.reject(new TypeError('connection reset'))
      server.state.snapshot = { ...server.state.snapshot, version: 4 }
      return jsonResponse({
        code: 'STALE_TURN',
        message: '问题或版本已改变',
        requestId: 'req_409',
        retryable: false,
        currentVersion: 4,
      }, 409)
    }
    vi.stubGlobal('fetch', server.fetch)
    const store = useInterviewStore()
    store.configure('live')
    await store.open(SESSION_ID)
    store.draft = '冲突回答'
    await store.act('answer')
    expect(store.submissionState).toBe('uncertain')

    await store.reconcileUncertain()
    expect(store.submissionState).toBe('recoverable')

    await store.recoverUncertain()
    expect(answerAttempts).toBe(2)
    expect(store.submissionState).toBe('idle')
    expect(store.busy).toBe(false)
    expect(store.pendingSync).toBeUndefined()
    expect(store.error).toContain('HTTP 409')
    expect(store.error).toContain('STALE_TURN')
    expect(store.snapshot?.version).toBe(4)
    expect(server.requests.filter(r => r.key === `POST /api/v1/interviews/${SESSION_ID}/answers`)).toHaveLength(2)
    store.release()
  })

  it('treats a direct 409 response as a definite rejection rather than uncertain', async () => {
    const server = createMockServer()
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = () => {
      server.state.snapshot = { ...server.state.snapshot, version: 5 }
      return jsonResponse({
        code: 'STALE_TURN',
        message: '问题或版本已改变',
        requestId: 'req_409',
        retryable: false,
        currentVersion: 5,
      }, 409)
    }
    vi.stubGlobal('fetch', server.fetch)
    const store = useInterviewStore()
    store.configure('live')
    await store.open(SESSION_ID)
    store.draft = '直接冲突'
    await store.act('answer')
    expect(store.submissionState).toBe('idle')
    expect(store.busy).toBe(false)
    expect(store.pendingSync).toBeUndefined()
    expect(store.error).toContain('HTTP 409')
    expect(store.error).toContain('STALE_TURN')
    expect(store.snapshot?.version).toBe(5)
    store.release()
  })

  it('stays blocked without guessing when server state is insufficient', async () => {
    const server = createMockServer()
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = () =>
      Promise.reject(new TypeError('connection reset'))
    vi.stubGlobal('fetch', server.fetch)
    const store = useInterviewStore()
    store.configure('live')
    await store.open(SESSION_ID)
    store.draft = '我的回答'
    await store.act('answer')
    expect(store.submissionState).toBe('uncertain')

    // Server shows a different answer was accepted while this client's response was lost.
    server.state.snapshot = {
      ...server.state.snapshot,
      version: 5,
      turn: 2,
      answered: 1,
      status: 'awaiting_answer',
      currentQuestionId: 'Q2',
      currentQuestion: '下一道题',
    }
    server.state.messages.push({
      messageId: 'msg_other',
      seq: 2,
      role: 'candidate',
      text: '其他回答',
      at: 2200,
      question: 0,
      questionId: 'Q1',
      followUp: false,
      modality: 'text',
    })
    await store.reconcileUncertain()
    expect(store.submissionState).toBe('blocked')
    expect(store.error).toContain('无法根据服务端状态确认')
    expect(store.draft).toBe('我的回答')
    const before = server.requests.length
    await store.act('answer')
    await store.recoverUncertain()
    expect(server.requests.length).toBe(before)
    expect(store.submissionState).toBe('blocked')
    store.release()
  })

  it('persists only non-sensitive pending metadata and restores an accepted answer on re-entry', async () => {
    const storage = new Map<string, string>()
    vi.stubGlobal('sessionStorage', {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => { storage.set(key, String(value)) },
      removeItem: (key: string) => { storage.delete(key) },
      clear: () => { storage.clear() },
    })
    const server = createMockServer()
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = () => {
      acceptAnswer(server, '敏感回答内容', true)
      return Promise.reject(new TypeError('connection reset'))
    }
    vi.stubGlobal('fetch', server.fetch)
    const first = useInterviewStore()
    first.configure('live')
    await first.open(SESSION_ID)
    first.draft = '敏感回答内容'
    await first.act('answer')
    expect(first.submissionState).toBe('uncertain')
    const key = `zhimian.live.pending.v1.${encodeURIComponent(SESSION_ID)}`
    const persisted = storage.get(key)
    expect(persisted).toBeTruthy()
    expect(persisted).not.toContain('敏感回答内容')
    expect(persisted).not.toMatch(/cookie|secret|token/i)
    first.release()
    expect(storage.has(key)).toBe(true)

    // Re-enter the same live session with a fresh store.
    setActivePinia(createPinia())
    const second = useInterviewStore()
    second.configure('live')
    await second.open(SESSION_ID)
    expect(second.submissionState).toBe('idle')
    expect(second.draft).toBe('')
    expect(second.snapshot?.currentQuestionId).toBe('Q2')
    expect(storage.has(key)).toBe(false)
    second.release()
  })
})

describe('P1-03 C4 polling timeout and cancellation', () => {
  it('times out a single C4 request, releases busy, and allows recovery sync', async () => {
    vi.useFakeTimers()
    const server = createMockServer()
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = () => {
      acceptAnswer(server, '轮询回答')
      return jsonResponse({
        messageId: 'msg_candidate',
        seq: 2,
        version: 2,
        turn: 1,
        status: 'generating',
        generationId: 'gen_1',
      }, 202)
    }
    server.handlers[`GET /api/v1/interviews/${SESSION_ID}/generations/gen_1`] = ({ init }) => hangUntilAborted({ init })
    vi.stubGlobal('fetch', server.fetch)
    const store = useInterviewStore()
    store.configure('live')
    await store.open(SESSION_ID)
    store.draft = '轮询回答'
    const acting = store.act('answer')
    for (let i = 0; i < 30 && !server.requests.some(r => r.key.includes('/generations/gen_1')); i += 1) {
      await flushFakeTimers(1)
    }
    const c4Request = server.requests.find(r => r.key === `GET /api/v1/interviews/${SESSION_ID}/generations/gen_1`)
    expect(c4Request).toBeTruthy()
    await vi.advanceTimersByTimeAsync(15000)
    await acting
    expect(store.submissionState).toBe('idle')
    expect(store.busy).toBe(false)
    expect(store.pendingSync).toBe('answer')
    expect(store.error).toContain('查询生成结果超时')
    expect(c4Request?.signal?.aborted).toBe(true)

    server.state.snapshot = {
      ...server.state.snapshot,
      version: 3,
      status: 'awaiting_answer',
      currentQuestionId: 'Q2',
      currentQuestion: '下一道题',
      generationId: null,
    }
    await store.syncAccepted()
    expect(store.pendingSync).toBeUndefined()
    expect(store.busy).toBe(false)
    expect(store.error).toBe('')
    expect(store.snapshot?.currentQuestionId).toBe('Q2')
    store.release()
  })

  it('enforces the overall polling timeout and aborts an in-flight C4 fetch', async () => {
    vi.useFakeTimers()
    const server = createMockServer()
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = () => {
      acceptAnswer(server, '总超时回答')
      return jsonResponse({
        messageId: 'msg_candidate',
        seq: 2,
        version: 2,
        turn: 1,
        status: 'generating',
        generationId: 'gen_1',
      }, 202)
    }
    let c4Requests = 0
    server.handlers[`GET /api/v1/interviews/${SESSION_ID}/generations/gen_1`] = () => {
      c4Requests += 1
      return jsonResponse({ generationId: 'gen_1', status: 'pending', version: 2 })
    }
    vi.stubGlobal('fetch', server.fetch)
    const store = useInterviewStore()
    store.configure('live')
    await store.open(SESSION_ID)
    store.draft = '总超时回答'
    const acting = store.act('answer')
    await flushFakeTimers(20)
    await vi.advanceTimersByTimeAsync(45000)
    await acting
    expect(c4Requests).toBeGreaterThan(1)
    expect(store.busy).toBe(false)
    expect(store.pendingSync).toBe('answer')
    expect(store.submissionState).toBe('idle')
    expect(store.error).toContain('等待生成结果超时')

    server.state.snapshot = {
      ...server.state.snapshot,
      version: 3,
      status: 'awaiting_answer',
      currentQuestionId: 'Q2',
      currentQuestion: '下一道题',
      generationId: null,
    }
    await store.syncAccepted()
    expect(store.pendingSync).toBeUndefined()
    expect(store.busy).toBe(false)
    expect(store.error).toBe('')
    expect(store.snapshot?.currentQuestionId).toBe('Q2')
    store.release()
  })

  it('aborts an in-flight C4 request on external cancellation and cleans store state', async () => {
    const server = createMockServer()
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = () => {
      acceptAnswer(server, '取消回答')
      return jsonResponse({
        messageId: 'msg_candidate',
        seq: 2,
        version: 2,
        turn: 1,
        status: 'generating',
        generationId: 'gen_1',
      }, 202)
    }
    server.handlers[`GET /api/v1/interviews/${SESSION_ID}/generations/gen_1`] = ({ init }) => hangUntilAborted({ init })
    vi.stubGlobal('fetch', server.fetch)
    const store = useInterviewStore()
    store.configure('live')
    await store.open(SESSION_ID)
    store.draft = '取消回答'
    const acting = store.act('answer')
    for (let i = 0; i < 30 && !server.requests.some(r => r.key.includes('/generations/gen_1')); i += 1) {
      await new Promise(resolve => setTimeout(resolve, 0))
    }
    const c4Request = server.requests.find(r => r.key === `GET /api/v1/interviews/${SESSION_ID}/generations/gen_1`)
    expect(c4Request).toBeTruthy()
    store.release()
    await acting
    expect(c4Request?.signal?.aborted).toBe(true)
    expect(store.mode).toBe('demo')
    expect(store.busy).toBe(false)
    expect(store.submissionState).toBe('idle')
  })

  it('distinguishes a C4 server error from timeout and keeps sync recovery available', async () => {
    const server = createMockServer()
    server.handlers[`POST /api/v1/interviews/${SESSION_ID}/answers`] = () => {
      acceptAnswer(server, '服务端错误回答')
      return jsonResponse({
        messageId: 'msg_candidate',
        seq: 2,
        version: 2,
        turn: 1,
        status: 'generating',
        generationId: 'gen_1',
      }, 202)
    }
    server.handlers[`GET /api/v1/interviews/${SESSION_ID}/generations/gen_1`] = () => jsonResponse({
      code: 'SERVICE_UNAVAILABLE',
      message: '服务暂时不可用',
      requestId: 'req_503',
      retryable: true,
    }, 503)
    vi.stubGlobal('fetch', server.fetch)
    const store = useInterviewStore()
    store.configure('live')
    await store.open(SESSION_ID)
    store.draft = '服务端错误回答'
    await store.act('answer')
    expect(store.busy).toBe(false)
    expect(store.pendingSync).toBe('answer')
    expect(store.error).toContain('HTTP 503')
    expect(store.error).toContain('SERVICE_UNAVAILABLE')
    expect(store.error).not.toContain('超时')
    store.release()
  })
})
