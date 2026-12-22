import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  NetworkRequestError,
  PollTimeoutError,
  RequestAbortedError,
  RequestTimeoutError,
  requestJson,
} from '../src/api/client'
import { ApiError } from '../src/utils/apiError'

function hangingFetch() {
  return vi.fn((_input: RequestInfo | URL, init?: RequestInit) => new Promise<Response>((_resolve, reject) => {
    const signal = init?.signal
    if (!signal) return
    const rejectAbort = () => {
      reject(signal.reason instanceof Error ? signal.reason : new DOMException('Aborted', 'AbortError'))
    }
    if (signal.aborted) rejectAbort()
    else signal.addEventListener('abort', rejectAbort, { once: true })
  }))
}

describe('P1-03 client request timeout behavior', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('keeps the default single-request timeout even when an external AbortSignal is supplied', async () => {
    const fetchMock = hangingFetch()
    vi.stubGlobal('fetch', fetchMock)
    const external = new AbortController()
    const settled = requestJson('/slow', { signal: external.signal }).catch(error => error)
    await vi.advanceTimersByTimeAsync(15000)
    const error = await settled
    expect(error).toBeInstanceOf(RequestTimeoutError)
    expect((error as RequestTimeoutError).timeoutMs).toBe(15000)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const fetchSignal = (fetchMock.mock.calls[0]?.[1] as RequestInit).signal as AbortSignal
    expect(fetchSignal.aborted).toBe(true)
    expect(external.signal.aborted).toBe(false)
  })

  it('supports external cancellation and cleans up its timeout', async () => {
    const fetchMock = hangingFetch()
    vi.stubGlobal('fetch', fetchMock)
    const external = new AbortController()
    const reason = new RequestAbortedError('用户取消')
    const settled = requestJson('/slow', { signal: external.signal, timeoutMs: 5000 }).catch(error => error)
    external.abort(reason)
    const error = await settled
    expect(error).toBe(reason)
    const fetchSignal = (fetchMock.mock.calls[0]?.[1] as RequestInit).signal as AbortSignal
    expect(fetchSignal.aborted).toBe(true)
    await vi.advanceTimersByTimeAsync(6000)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('distinguishes single-request timeout from total polling timeout when they overlap', async () => {
    vi.stubGlobal('fetch', hangingFetch())

    const externalFirst = new AbortController()
    const first = requestJson('/overlap-a', { signal: externalFirst.signal, timeoutMs: 100 }).catch(error => error)
    externalFirst.abort(new PollTimeoutError(100))
    await vi.advanceTimersByTimeAsync(100)
    expect(await first).toBeInstanceOf(PollTimeoutError)

    const internalFirst = new AbortController()
    const second = requestJson('/overlap-b', { signal: internalFirst.signal, timeoutMs: 100 }).catch(error => error)
    await vi.advanceTimersByTimeAsync(100)
    internalFirst.abort(new PollTimeoutError(100))
    expect(await second).toBeInstanceOf(RequestTimeoutError)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('maps HTTP errors to ApiError and transport failures to NetworkRequestError', async () => {
    vi.useRealTimers()
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({
      code: 'STALE_TURN',
      message: '会话版本已变化',
      requestId: 'req_409',
      retryable: false,
      currentVersion: 4,
    }), { status: 409, headers: { 'Content-Type': 'application/json' } })))
    const serverError = await requestJson('/conflict', { method: 'POST', body: {} }).catch(error => error)
    expect(serverError).toBeInstanceOf(ApiError)
    expect((serverError as ApiError).code).toBe('STALE_TURN')
    expect((serverError as ApiError).currentVersion).toBe(4)

    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    const networkError = await requestJson('/network').catch(error => error)
    expect(networkError).toBeInstanceOf(NetworkRequestError)
  })
})
