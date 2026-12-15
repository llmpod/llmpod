/** HTTP 统一错误分类。 */
export type HttpErrorType = 'network' | 'timeout' | 'cancel' | 'http' | 'business' | 'unknown'

/** HTTP 基础设施抛出的标准错误。 */
export class HttpError extends Error {
  readonly type: HttpErrorType
  readonly code?: string | number
  readonly status?: number
  readonly cause: unknown

  constructor(options: {
    type: HttpErrorType
    message: string
    code?: string | number
    status?: number
    cause?: unknown
  }) {
    super(options.message)
    this.name = 'HttpError'
    this.type = options.type
    this.code = options.code
    this.status = options.status
    this.cause = options.cause
  }
}

/** 判断未知异常是否为标准 HTTP 错误。 */
export function isHttpError(error: unknown): error is HttpError {
  return error instanceof HttpError
}

interface DuckTransportError {
  name?: string
  message?: string
  code?: string
  __CANCEL__?: boolean
  isAxiosError?: boolean
  response?: { status?: number; data?: { message?: unknown; error_code?: unknown } }
}

/** 将原生 fetch/XHR、取消或未知异常统一转换为标准 HTTP 错误(零 axios 依赖)。 */
export function normalizeHttpError(error: unknown): HttpError {
  if (isHttpError(error)) return error

  const duck =
    typeof error === 'object' && error !== null ? (error as DuckTransportError) : undefined

  if (
    duck?.__CANCEL__ ||
    duck?.name === 'AbortError' ||
    duck?.name === 'CanceledError' ||
    duck?.code === 'ERR_CANCELED'
  ) {
    return new HttpError({
      type: 'cancel',
      message: duck.message || '请求已取消',
      code: 'ERR_CANCELED',
      cause: error,
    })
  }

  if (duck?.code === 'ECONNABORTED' || duck?.code === 'ETIMEDOUT') {
    return new HttpError({
      type: 'timeout',
      message: duck.message || '请求超时',
      code: duck.code,
      cause: error,
    })
  }

  if (duck?.response && typeof duck.response.status === 'number') {
    const responseData = duck.response.data
    const responseMessage = responseData?.message
    const responseErrorCode = responseData?.error_code
    return new HttpError({
      type: 'http',
      message:
        typeof responseMessage === 'string'
          ? responseMessage
          : duck.message || `HTTP ${duck.response.status}`,
      code: typeof responseErrorCode === 'string' ? responseErrorCode : duck.code,
      status: duck.response.status,
      cause: error,
    })
  }

  if (duck?.code === 'ERR_NETWORK' || duck?.isAxiosError) {
    return new HttpError({
      type: 'network',
      message: duck.message || '网络连接失败',
      code: duck.code ?? 'ERR_NETWORK',
      cause: error,
    })
  }

  return new HttpError({
    type: 'unknown',
    message: error instanceof Error ? error.message : '未知请求错误',
    cause: error,
  })
}
