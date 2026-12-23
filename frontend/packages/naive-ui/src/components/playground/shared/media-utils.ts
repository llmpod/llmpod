/** OpenAI 兼容端点鉴权配置(与 CreateChatSenderOptions 契约一致)。 */
export interface PlaygroundClientOptions {
  baseURL: string | (() => string)
  apiKey?: string | (() => string | undefined)
  getToken?: () => string | null
}

/** 网关标准错误体结构(与 parse-error 对齐)。 */
export interface OpenAIGatewayErrorBody {
  message?: string
  type?: string | null
  param?: string | null
  code?: string | null
}

/** 原生 fetch 非 2xx 错误:对齐 parsePlaygroundError 读取的 status/type/code/param/requestID/error/rawBody 字段。 */
export class OpenAICompatHttpError extends Error {
  readonly status: number
  readonly type?: string | null
  readonly code?: string | null
  readonly param?: string | null
  readonly requestID?: string
  readonly error?: OpenAIGatewayErrorBody
  /** 服务端返回的完整原始错误 JSON 对象(如有),用于原始 JSON 检视。 */
  readonly rawBody?: Record<string, unknown>

  constructor(
    status: number,
    message: string,
    errorBody?: OpenAIGatewayErrorBody,
    requestID?: string,
    rawBody?: Record<string, unknown>,
  ) {
    super(message)
    this.status = status
    this.error = errorBody
    this.type = errorBody?.type
    this.code = errorBody?.code
    this.param = errorBody?.param
    this.requestID = requestID
    this.rawBody = rawBody
  }
}

/** 解析「静态值或函数」选项。 */
export function resolveOption<T>(option: T | (() => T)): T {
  return typeof option === 'function' ? (option as () => T)() : option
}

/** 解析端点基址与 Authorization 头(原生 fetch 版,零 openai SDK 依赖)。 */
export function createPlaygroundEndpointResolver(options: PlaygroundClientOptions) {
  return function resolveEndpoint(): {
    baseURL: string
    apiKey: string | undefined
    authorization: string
  } {
    const baseURL = resolveOption(options.baseURL)
    if (!baseURL) throw new Error('数据面接入地址未加载,请稍后重试')

    const apiKey = resolveOption(options.apiKey)
    if (typeof options.apiKey === 'function' && !apiKey) throw new Error('请先选择 API Key')

    const token = apiKey ?? options.getToken?.() ?? ''
    return {
      baseURL: baseURL.replace(/\/+$/, ''),
      apiKey,
      authorization: `Bearer ${token}`,
    }
  }
}

/** 从响应头提取 Request ID。 */
export function readResponseRequestId(response: Response): string | undefined {
  return (
    response.headers?.get('x-request-id') ??
    response.headers?.get('request-id') ??
    undefined
  ) || undefined
}

/** 解析非 2xx HTTP 响应为 OpenAI 兼容错误对象(完整保留 JSON 错误体供原始响应检视)。 */
export async function buildOpenAIHttpError(response: Response): Promise<OpenAICompatHttpError> {
  const requestId = readResponseRequestId(response)
  const rawText = await response.text().catch(() => '')
  if (rawText) {
    try {
      const parsed: unknown = JSON.parse(rawText)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        const record = parsed as Record<string, unknown>
        const errorObj =
          record.error && typeof record.error === 'object' && !Array.isArray(record.error)
            ? (record.error as OpenAIGatewayErrorBody)
            : undefined
        if (errorObj) {
          const msg =
            typeof errorObj.message === 'string' && errorObj.message !== ''
              ? `${response.status} ${errorObj.message}`
              : `${response.status} ${response.statusText || 'Request failed'}`
          return new OpenAICompatHttpError(response.status, msg, errorObj, requestId, record)
        }
        const detailMsg =
          typeof record.message === 'string' && record.message !== ''
            ? record.message
            : typeof record.detail === 'string' && record.detail !== ''
              ? record.detail
              : rawText.slice(0, 200)
        return new OpenAICompatHttpError(
          response.status,
          `${response.status} ${detailMsg}`,
          undefined,
          requestId,
          record,
        )
      }
    } catch {
      // 非 JSON 错误体直接回落文本
    }
    return new OpenAICompatHttpError(
      response.status,
      `${response.status} ${rawText.slice(0, 200)}`,
      undefined,
      requestId,
    )
  }
  return new OpenAICompatHttpError(
    response.status,
    `${response.status} ${response.statusText || 'Request failed'}`,
    undefined,
    requestId,
  )
}

/** 发送 OpenAI 兼容 JSON / FormData 请求并解析响应体与 x-request-id。 */
export async function fetchOpenAIJson<T>(
  url: string,
  init: {
    method: 'GET' | 'POST'
    authorization: string
    body?: Record<string, unknown> | FormData
    signal?: AbortSignal
  },
): Promise<{ data: T; requestId?: string }> {
  const isFormData = typeof FormData !== 'undefined' && init.body instanceof FormData
  const headers: Record<string, string> = {
    Accept: 'application/json',
    Authorization: init.authorization,
  }
  const payload: BodyInit | undefined = init.body
    ? init.body instanceof FormData
      ? init.body
      : JSON.stringify(init.body)
    : undefined
  if (init.body && !isFormData) {
    headers['Content-Type'] = 'application/json'
  }

  let response: Response
  try {
    response = await fetch(url, {
      method: init.method,
      headers,
      body: payload,
      signal: init.signal,
    })
  } catch (error) {
    if (init.signal?.aborted) throw error
    throw new Error('Connection error.', { cause: error })
  }
  if (!response.ok) {
    throw await buildOpenAIHttpError(response)
  }
  const requestId = readResponseRequestId(response)
  const data = (await response.json()) as T
  return { data, requestId }
}

/** 将普通字段对象转为 multipart/form-data(供图片编辑/含文件帧的视频创建复用)。 */
export function toMultipartFormData(fields: Record<string, unknown>): FormData {
  const form = new FormData()
  for (const [key, value] of Object.entries(fields)) {
    if (value === undefined || value === null) continue
    if (value instanceof Blob) {
      form.append(key, value)
    } else if (typeof value === 'object') {
      form.append(key, JSON.stringify(value))
    } else {
      form.append(key, String(value))
    }
  }
  return form
}

/** 将 Blob/File 转为 data URL。 */
export function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') resolve(reader.result)
      else reject(new Error('读取图片数据失败'))
    }
    reader.onerror = () => reject(reader.error ?? new Error('读取图片数据失败'))
    reader.readAsDataURL(blob)
  })
}

/** 尝试将 URL 转为 Blob(供参考图设为底图或图片编辑上传使用)。 */
export async function urlToBlob(url: string): Promise<Blob> {
  const response = await fetch(url)
  if (!response.ok) throw new Error(`读取媒体资源失败 (HTTP ${response.status})`)
  return await response.blob()
}

/** 触发浏览器下载指定 URL(兼容 data:/blob:/外链)。 */
export function triggerMediaDownload(url: string, filename: string): void {
  if (typeof document === 'undefined') return
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.rel = 'noopener'
  link.target = '_blank'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
}

/** 安全释放 objectURL。 */
export function safeRevokeObjectUrl(url: string | null | undefined): void {
  if (!url || !/^blob:/i.test(url)) return
  if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
    URL.revokeObjectURL(url)
  }
}

/** 单个 SSE 事件帧(解析 event 与 data 字段)。 */
export interface SseEventFrame {
  event?: string
  data: string
}

/**
 * 逐帧消费 text/event-stream 响应。
 * 回调返回 false 时主动中止后续读取(如遇到 data: [DONE])。
 */
export async function consumeSseResponse(
  response: Response,
  onFrame: (frame: SseEventFrame) => void | boolean | Promise<void | boolean>,
): Promise<void> {
  const dispatch = async (rawFrame: string): Promise<boolean> => {
    const lines = rawFrame.split('\n')
    let eventName: string | undefined
    const dataLines: string[] = []
    for (const line of lines) {
      if (!line || line.startsWith(':')) continue
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim() || undefined
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).replace(/^ /, ''))
      }
    }
    if (!eventName && dataLines.length === 0) return true
    const result = await onFrame({ event: eventName, data: dataLines.join('\n') })
    return result !== false
  }

  const reader = response.body?.getReader()
  if (!reader) {
    const text = (await response.text()).replace(/\r\n/g, '\n')
    for (const frame of text.split('\n\n')) {
      if (!(await dispatch(frame))) return
    }
    return
  }

  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      buffer = buffer.replace(/\r\n/g, '\n')
      let boundary = buffer.indexOf('\n\n')
      while (boundary >= 0) {
        const frame = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        if (!(await dispatch(frame))) return
        boundary = buffer.indexOf('\n\n')
      }
    }
    buffer += decoder.decode()
    buffer = buffer.replace(/\r\n/g, '\n')
    if (buffer.trim()) {
      await dispatch(buffer)
    }
  } finally {
    try {
      await reader.cancel()
    } catch {
      // 已结束的流取消失败可忽略
    }
  }
}

/** 将 Base64 字符串解码为字节数组(兼容换行/空白字符)。 */
export function base64ToBytes(base64: string): Uint8Array {
  const clean = base64.replace(/\s+/g, '')
  if (!clean) return new Uint8Array(0)
  const binary = atob(clean)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  return bytes
}

/** 合并多个字节块为单个字节数组。 */
export function concatByteChunks(chunks: readonly Uint8Array[]): Uint8Array {
  const total = chunks.reduce((sum, chunk) => sum + chunk.length, 0)
  const merged = new Uint8Array(total)
  let offset = 0
  for (const chunk of chunks) {
    merged.set(chunk, offset)
    offset += chunk.length
  }
  return merged
}
