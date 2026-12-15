import { HttpError } from './errors'
import type { HttpRequestConfig, HttpResponse } from './types'

/** 将 baseURL、url 与 params 拼接为完整请求地址(忽略 null/undefined 查询参数)。 */
export function buildRequestUrl(
  baseURL: string | undefined,
  url: string | undefined,
  params?: object | URLSearchParams,
): string {
  const rawUrl = url ?? ''
  let fullUrl: string
  if (!baseURL || /^https?:\/\//i.test(rawUrl) || rawUrl.startsWith('//')) {
    fullUrl = rawUrl
  } else if (!rawUrl) {
    fullUrl = baseURL
  } else {
    fullUrl = `${baseURL.replace(/\/+$/, '')}/${rawUrl.replace(/^\/+/, '')}`
  }

  if (!params) return fullUrl
  const search = new URLSearchParams()
  if (params instanceof URLSearchParams) {
    params.forEach((value, key) => search.append(key, value))
  } else {
    for (const [key, value] of Object.entries(params)) {
      if (value === undefined || value === null) continue
      if (Array.isArray(value)) {
        for (const item of value) {
          if (item !== undefined && item !== null) search.append(key, String(item))
        }
      } else if (value instanceof Date) {
        search.append(key, value.toISOString())
      } else {
        search.append(key, String(value))
      }
    }
  }
  const qs = search.toString()
  if (!qs) return fullUrl
  return `${fullUrl}${fullUrl.includes('?') ? '&' : '?'}${qs}`
}

/** 规范化请求头:置 null/undefined 的键删除(用于 FormData 清除默认 JSON 头)。 */
export function normalizeHeaders(
  rawHeaders: Record<string, unknown> | undefined,
  isFormData: boolean,
): Record<string, string> {
  const out: Record<string, string> = {}
  const keyByLower = new Map<string, string>()
  if (rawHeaders) {
    for (const [key, value] of Object.entries(rawHeaders)) {
      const lower = key.toLowerCase()
      const existing = keyByLower.get(lower)
      if (value === undefined || value === null) {
        if (existing) {
          delete out[existing]
          keyByLower.delete(lower)
        }
        continue
      }
      if (existing && existing !== key) delete out[existing]
      out[key] = String(value)
      keyByLower.set(lower, key)
    }
  }
  if (isFormData) {
    const ctKey = keyByLower.get('content-type')
    if (ctKey) delete out[ctKey]
  }
  return out
}

function isBodyRaw(data: unknown): data is BodyInit {
  if (typeof data === 'string') return true
  if (typeof FormData !== 'undefined' && data instanceof FormData) return true
  if (typeof Blob !== 'undefined' && data instanceof Blob) return true
  if (typeof URLSearchParams !== 'undefined' && data instanceof URLSearchParams) return true
  if (data instanceof ArrayBuffer || ArrayBuffer.isView(data)) return true
  return false
}

function serializeBody(method: string, data: unknown): BodyInit | undefined {
  if (data === undefined || method === 'GET' || method === 'HEAD') return undefined
  if (isBodyRaw(data)) return data
  return JSON.stringify(data)
}

function parseJsonSafe(text: string): unknown {
  if (!text) return undefined
  try {
    return JSON.parse(text)
  } catch {
    return text
  }
}

function createStatusError(status: number, statusText: string, data: unknown): HttpError {
  const record =
    typeof data === 'object' && data !== null ? (data as { message?: unknown; error_code?: unknown }) : undefined
  const message =
    typeof record?.message === 'string' && record.message
      ? record.message
      : statusText || `HTTP ${status}`
  const code = typeof record?.error_code === 'string' ? record.error_code : undefined
  return new HttpError({ type: 'http', message, code, status, cause: data })
}

/** 带上传进度回调的 XHR 传输分支(仅 onUploadProgress 场景使用,支持分片上传真实进度)。 */
function executeXhrTransport(
  url: string,
  method: string,
  headers: Record<string, string>,
  body: BodyInit | undefined,
  config: HttpRequestConfig,
): Promise<HttpResponse> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open(method, url, true)
    xhr.withCredentials = Boolean(config.withCredentials)
    if (config.timeout && config.timeout > 0) xhr.timeout = config.timeout
    if (config.responseType === 'blob') xhr.responseType = 'blob'
    else if (config.responseType === 'arraybuffer') xhr.responseType = 'arraybuffer'

    for (const [key, value] of Object.entries(headers)) {
      xhr.setRequestHeader(key, value)
    }

    if (config.onUploadProgress && xhr.upload) {
      xhr.upload.onprogress = (event) => {
        config.onUploadProgress?.({
          loaded: event.loaded,
          total: event.lengthComputable ? event.total : undefined,
          progress: event.lengthComputable && event.total > 0 ? event.loaded / event.total : undefined,
        })
      }
    }

    const onAbort = () => xhr.abort()
    if (config.signal) {
      if (config.signal.aborted) {
        reject(new HttpError({ type: 'cancel', message: '请求已取消', code: 'ERR_CANCELED' }))
        return
      }
      config.signal.addEventListener('abort', onAbort, { once: true })
    }

    const cleanup = () => config.signal?.removeEventListener('abort', onAbort)

    xhr.onload = () => {
      cleanup()
      const data =
        config.responseType === 'blob' || config.responseType === 'arraybuffer'
          ? xhr.response
          : config.responseType === 'text'
            ? xhr.responseText
            : parseJsonSafe(xhr.responseText)
      const responseHeaders: Record<string, string> = {}
      for (const line of xhr.getAllResponseHeaders().trim().split(/\r?\n/)) {
        const sep = line.indexOf(':')
        if (sep > 0) responseHeaders[line.slice(0, sep).trim().toLowerCase()] = line.slice(sep + 1).trim()
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(createStatusError(xhr.status, xhr.statusText, data))
        return
      }
      resolve({
        data,
        status: xhr.status,
        statusText: xhr.statusText,
        headers: responseHeaders,
        config,
      })
    }
    xhr.onerror = () => {
      cleanup()
      reject(new HttpError({ type: 'network', message: '网络连接失败', code: 'ERR_NETWORK' }))
    }
    xhr.ontimeout = () => {
      cleanup()
      reject(new HttpError({ type: 'timeout', message: '请求超时', code: 'ECONNABORTED' }))
    }
    xhr.onabort = () => {
      cleanup()
      reject(new HttpError({ type: 'cancel', message: '请求已取消', code: 'ERR_CANCELED' }))
    }

    xhr.send((body ?? null) as Document | XMLHttpRequestBodyInit | null)
  })
}

/** 原生 fetch 传输层(零 axios 运行时依赖);有 onUploadProgress 时自动切 XHR 分支。 */
export async function executeNativeTransport(config: HttpRequestConfig): Promise<HttpResponse> {
  const method = (config.method ?? 'GET').toUpperCase()
  const isFormData = typeof FormData !== 'undefined' && config.data instanceof FormData
  const headers = normalizeHeaders(config.headers, isFormData)
  const url = buildRequestUrl(config.baseURL, config.url, config.params)
  const body = serializeBody(method, config.data)

  // 自定义适配器(单测/Mock):按小写 method 透传,保持原有契约
  if (config.adapter) {
    return config.adapter({
      ...config,
      method: method.toLowerCase(),
      headers,
    })
  }

  if (config.onUploadProgress && typeof XMLHttpRequest !== 'undefined') {
    return executeXhrTransport(url, method, headers, body, config)
  }

  const timeoutMs = config.timeout ?? 0
  let timedOut = false
  let timeoutId: ReturnType<typeof setTimeout> | undefined
  const localController = timeoutMs > 0 ? new AbortController() : undefined
  const onCallerAbort = () => localController?.abort(config.signal?.reason)

  let signal = config.signal
  if (localController) {
    if (config.signal?.aborted) {
      localController.abort(config.signal.reason)
    } else {
      config.signal?.addEventListener('abort', onCallerAbort, { once: true })
      timeoutId = globalThis.setTimeout(() => {
        timedOut = true
        localController.abort('timeout')
      }, timeoutMs)
    }
    signal = localController.signal
  }

  try {
    const res = await fetch(url, {
      method,
      headers,
      body,
      credentials: config.withCredentials ? 'include' : 'same-origin',
      signal,
    })

    let data: unknown
    if (config.responseType === 'blob') data = await res.blob()
    else if (config.responseType === 'arraybuffer') data = await res.arrayBuffer()
    else if (config.responseType === 'text') data = await res.text()
    else data = parseJsonSafe(await res.text())

    const responseHeaders: Record<string, string> = {}
    res.headers.forEach((value, key) => {
      responseHeaders[key.toLowerCase()] = value
    })

    if (!res.ok) {
      throw createStatusError(res.status, res.statusText, data)
    }

    return {
      data,
      status: res.status,
      statusText: res.statusText,
      headers: responseHeaders,
      config,
    }
  } catch (error) {
    if (error instanceof HttpError) throw error
    if (timedOut) {
      throw new HttpError({ type: 'timeout', message: '请求超时', code: 'ECONNABORTED', cause: error })
    }
    if (config.signal?.aborted || (error instanceof DOMException && error.name === 'AbortError')) {
      throw new HttpError({
        type: 'cancel',
        message: '请求已取消',
        code: 'ERR_CANCELED',
        cause: error,
      })
    }
    throw new HttpError({
      type: 'network',
      message: error instanceof Error ? error.message : '网络连接失败',
      code: 'ERR_NETWORK',
      cause: error,
    })
  } finally {
    if (timeoutId !== undefined) globalThis.clearTimeout(timeoutId)
    config.signal?.removeEventListener('abort', onCallerAbort)
  }
}
