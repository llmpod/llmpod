/** 支持的 HTTP 方法。 */
export type HttpMethod =
  | 'get'
  | 'GET'
  | 'delete'
  | 'DELETE'
  | 'head'
  | 'HEAD'
  | 'options'
  | 'OPTIONS'
  | 'post'
  | 'POST'
  | 'put'
  | 'PUT'
  | 'patch'
  | 'PATCH'

/** 请求并发处理模式。 */
export type CancelMode = 'none' | 'latest' | 'first' | 'dedupe'

/** 请求返回值模式。 */
export type ResponseMode = 'data' | 'response'

/** 上传进度事件(对齐原 AxiosProgressEvent 最小消费面)。 */
export interface HttpUploadProgressEvent {
  loaded: number
  total?: number
  progress?: number
}

/** 响应类型。 */
export type HttpResponseType = 'json' | 'text' | 'blob' | 'arraybuffer'

/** 标准 HTTP 响应对象。 */
export interface HttpResponse<T = unknown> {
  data: T
  status: number
  statusText: string
  headers: Record<string, string>
  config: HttpRequestConfig
}

/** 自定义传输适配器(供单测或特殊环境注入)。 */
export type HttpAdapter = (config: HttpRequestConfig) => Promise<HttpResponse>

/** 请求扩展元数据。 */
export interface HttpRequestMeta {
  auth?: boolean
  showLoading?: boolean
  silentError?: boolean
  resolveBusinessResponse?: boolean
  skipRefreshToken?: boolean
  skipUnauthorized?: boolean
  /** GET 请求自动在途去重(默认 true;设为 false 禁用)。 */
  dedupe?: boolean
  /** GET 响应短期缓存 TTL(毫秒,默认不缓存;任意写操作自动清空)。 */
  cacheTtlMs?: number
  [key: string]: unknown
}

/** 支持中间件和取消策略的请求配置(原生 fetch/XHR,零 axios 依赖)。 */
export interface HttpRequestConfig<D = unknown> {
  url?: string
  method?: HttpMethod | string
  baseURL?: string
  headers?: Record<string, string | number | boolean | null | undefined>
  params?: object | URLSearchParams
  data?: D
  timeout?: number
  withCredentials?: boolean
  responseType?: HttpResponseType
  signal?: AbortSignal
  adapter?: HttpAdapter
  onUploadProgress?: (event: HttpUploadProgressEvent) => void
  businessType?: string
  meta?: HttpRequestMeta
  requestKey?: string
  cancelMode?: CancelMode
  scope?: string
  middlewares?: HttpMiddleware[]
  responseMode?: ResponseMode
}

/** 请求运行时共享状态。 */
export interface HttpRuntimeState {
  retryCount?: number
  retryMethods?: HttpMethod[]
  retryDelay?: number
  [key: string]: unknown
}

/** 单次请求的中间件上下文。 */
export interface HttpContext {
  config: HttpRequestConfig
  response?: HttpResponse
  data?: unknown
  error?: unknown
  state?: HttpRuntimeState
}

/** 中间件的下一步执行函数。 */
export type HttpNext = () => Promise<void>

/** HTTP 洋葱中间件。 */
export type HttpMiddleware = (context: HttpContext, next: HttpNext) => Promise<void>

/** 不可被单次请求覆盖的全局策略。 */
export interface HttpPolicy {
  values: Partial<HttpRequestConfig>
  protectedKeys: Array<keyof HttpRequestConfig>
}

/** 创建 HTTP 客户端的配置。 */
export interface CreateHttpClientOptions {
  defaults?: HttpRequestConfig
  policy?: HttpPolicy
  middlewares?: HttpMiddleware[]
}

/** 应用使用的 HTTP 客户端接口。 */
export interface HttpClient {
  request<T = unknown, D = unknown>(config: HttpRequestConfig<D>): Promise<T>
  get<T = unknown>(url: string, config?: HttpRequestConfig): Promise<T>
  delete<T = unknown>(url: string, config?: HttpRequestConfig): Promise<T>
  head<T = unknown>(url: string, config?: HttpRequestConfig): Promise<T>
  post<T = unknown, D = unknown>(url: string, data?: D, config?: HttpRequestConfig<D>): Promise<T>
  put<T = unknown, D = unknown>(url: string, data?: D, config?: HttpRequestConfig<D>): Promise<T>
  patch<T = unknown, D = unknown>(url: string, data?: D, config?: HttpRequestConfig<D>): Promise<T>
  business<T = unknown, D = unknown>(
    type: string,
    url: string,
    data?: D,
    config?: HttpRequestConfig<D>,
  ): Promise<T>
  use(middleware: HttpMiddleware): () => void
  cancelByKey(key: string, reason?: string): void
  cancelScope(scope: string, reason?: string): void
  clearCache(): void
  download(url: string, config?: HttpRequestConfig & { filename?: string }): Promise<Blob>
}
