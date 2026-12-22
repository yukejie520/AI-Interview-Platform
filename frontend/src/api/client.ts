import { ApiError } from '../utils/apiError'

const API_PREFIX = '/api/v1/'
const DEFAULT_TIMEOUT_MS = 15000

export interface ApiRequestOptions extends RequestInit {
  timeoutMs?: number
  idempotencyKey?: string
}

export interface JsonRequestOptions {
  method?: string
  body?: unknown
  idempotencyKey?: string
  signal?: AbortSignal
  timeoutMs?: number
}

export class RequestTimeoutError extends Error {
  readonly kind = 'request-timeout' as const
  constructor(readonly timeoutMs: number) {
    super(`请求超时（${timeoutMs}ms）`)
    this.name = 'RequestTimeoutError'
  }
}

export class PollTimeoutError extends Error {
  readonly kind = 'poll-timeout' as const
  constructor(readonly timeoutMs: number) {
    super(`等待生成结果超时（${timeoutMs}ms）`)
    this.name = 'PollTimeoutError'
  }
}

export class NetworkRequestError extends Error {
  readonly kind = 'network' as const
  constructor(message = '网络连接失败，请检查网络后重试', options?: { cause?: unknown }) {
    super(message)
    this.name = 'NetworkRequestError'
    if (options && 'cause' in options) this.cause = options.cause
  }
}

export class RequestAbortedError extends Error {
  readonly kind = 'aborted' as const
  constructor(message = '请求已取消') {
    super(message)
    this.name = 'AbortError'
  }
}

export function newIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return `op-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export function apiPath(path: string, query?: Record<string, string | number | undefined | null>): string {
  const normalized = path.replace(/^\/+/, '')
  const origin = typeof window !== 'undefined' ? window.location.origin : 'http://127.0.0.1'
  const url = new URL(API_PREFIX + normalized, origin)
  if (!url.pathname.startsWith(API_PREFIX)) throw new TypeError('接口路径无效')
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null) url.searchParams.set(key, String(value))
    }
  }
  return url.pathname + url.search
}

export async function errorFromResponse(response: Response, fallback = '请求失败，请稍后重试'): Promise<ApiError> {
  const payload = await response.json().catch(() => null) as Record<string, unknown> | null
  const message = typeof payload?.message === 'string' ? payload.message : fallback
  const code = typeof payload?.code === 'string' ? payload.code : undefined
  const requestId = typeof payload?.requestId === 'string'
    ? payload.requestId
    : response.headers.get('X-Request-Id') ?? undefined
  const retryable = typeof payload?.retryable === 'boolean' ? payload.retryable : undefined
  const currentVersion = typeof payload?.currentVersion === 'number' ? payload.currentVersion : undefined
  const retryAfterMs = typeof payload?.retryAfterMs === 'number' ? payload.retryAfterMs : undefined
  return new ApiError(message, response.status, code, requestId, { retryable, currentVersion, retryAfterMs })
}

function abortReason(signal: AbortSignal): Error {
  const reason = signal.reason
  if (reason instanceof Error) return reason
  if (typeof reason === 'string' && reason) return new RequestAbortedError(reason)
  return new RequestAbortedError()
}

// 仅请求同源 /api/v1 下的 JSON 接口。外部取消信号与内部单请求超时同时生效。
export async function request<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, idempotencyKey, signal: externalSignal, ...init } = options
  const target = apiPath(path)
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json')
  if (idempotencyKey) headers.set('Idempotency-Key', idempotencyKey)
  if (init.body !== undefined && init.body !== null
    && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  if (externalSignal?.aborted) throw abortReason(externalSignal)

  const controller = new AbortController()
  let timeoutError: RequestTimeoutError | undefined
  const timer = setTimeout(() => {
    timeoutError = new RequestTimeoutError(timeoutMs)
    controller.abort(timeoutError)
  }, timeoutMs)
  const onExternalAbort = () => {
    controller.abort(abortReason(externalSignal!))
  }
  externalSignal?.addEventListener('abort', onExternalAbort, { once: true })

  try {
    const response = await fetch(target, {
      ...init,
      headers,
      credentials: 'include',
      signal: controller.signal,
    })
    if (!response.ok) throw await errorFromResponse(response)
    if (response.status === 204) return undefined as T
    if (!response.headers.get('Content-Type')?.includes('json')) {
      const requestId = response.headers.get('X-Request-Id') ?? undefined
      throw new ApiError('接口未返回 JSON 数据', response.status, 'INVALID_RESPONSE', requestId)
    }
    try {
      return await response.json() as T
    } catch (error) {
      throw new NetworkRequestError('接口返回的 JSON 无法解析', { cause: error })
    }
  } catch (error) {
    if (timeoutError && controller.signal.aborted && controller.signal.reason === timeoutError) {
      throw timeoutError
    }
    if (externalSignal?.aborted) throw abortReason(externalSignal)
    if (controller.signal.aborted) {
      const reason = controller.signal.reason
      if (reason instanceof Error) throw reason
      throw new RequestAbortedError()
    }
    if (error instanceof ApiError) throw error
    if (error instanceof RequestTimeoutError || error instanceof NetworkRequestError || error instanceof RequestAbortedError) {
      throw error
    }
    if (error instanceof DOMException && error.name === 'AbortError') throw new RequestAbortedError()
    throw new NetworkRequestError('网络连接失败，请检查网络后重试', { cause: error })
  } finally {
    clearTimeout(timer)
    externalSignal?.removeEventListener('abort', onExternalAbort)
  }
}

export function requestJson<T>(
  path: string,
  options: JsonRequestOptions = {},
): Promise<T> {
  const { method = 'GET', body, ...rest } = options
  return request<T>(path, {
    ...rest,
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
}
