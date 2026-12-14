import { ApiError } from '../utils/apiError'

// 仅请求同源 /api/v1 下的 JSON 接口。业务调用方可以传入 AbortSignal 取消请求。
export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const url = new URL('/api/v1/' + path.replace(/^\/+/, ''), window.location.origin)
  if (!url.pathname.startsWith('/api/v1/')) throw new TypeError('接口路径无效')

  const headers = new Headers(options.headers)
  headers.set('Accept', 'application/json')
  const response = await fetch(url.pathname + url.search, {
    ...options,
    headers,
    credentials: 'same-origin',
    signal: options.signal ?? AbortSignal.timeout(15000),
  })
  const requestId = response.headers.get('X-Request-Id') ?? undefined
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    throw new ApiError(error?.message || '请求失败，请稍后重试', response.status, error?.code, error?.requestId ?? requestId)
  }
  if (response.status === 204) return undefined as T
  if (!response.headers.get('Content-Type')?.includes('json')) {
    throw new ApiError('接口未返回 JSON 数据', response.status, 'INVALID_RESPONSE', requestId)
  }
  return response.json()
}
