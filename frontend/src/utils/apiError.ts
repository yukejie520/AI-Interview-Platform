export interface ApiErrorOptions {
  retryable?: boolean
  currentVersion?: number
  retryAfterMs?: number
}

export class ApiError extends Error {
  readonly retryable?: boolean
  readonly currentVersion?: number
  readonly retryAfterMs?: number

  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
    readonly requestId?: string,
    options: ApiErrorOptions = {},
  ) {
    super(message)
    this.name = 'ApiError'
    this.retryable = options.retryable
    this.currentVersion = options.currentVersion
    this.retryAfterMs = options.retryAfterMs
  }
}
