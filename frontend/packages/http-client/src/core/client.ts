import { compose } from './compose'
import { HttpError, normalizeHttpError } from './errors'
import { combineSignals } from './signal'
import { buildRequestUrl, executeNativeTransport } from './transport'
import type {
  CreateHttpClientOptions,
  HttpClient,
  HttpContext,
  HttpMiddleware,
  HttpRequestConfig,
} from './types'

interface ActiveRequest {
  controller: AbortController
  promise: Promise<unknown>
  scope?: string
}

interface CacheEntry {
  value: unknown
  expiresAt: number
}

const MUTATING_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

function mergeConfig(defaults: HttpRequestConfig, request: HttpRequestConfig): HttpRequestConfig {
  return {
    ...defaults,
    ...request,
    headers: { ...defaults.headers, ...request.headers },
    meta: { ...defaults.meta, ...request.meta },
  }
}

function canRetry(error: unknown, method: string | undefined, methods: string[]): boolean {
  const normalized = normalizeHttpError(error)
  if (!methods.map((value) => value.toUpperCase()).includes((method ?? 'GET').toUpperCase()))
    return false
  return (
    normalized.type === 'network' ||
    normalized.type === 'timeout' ||
    (normalized.type === 'http' && (normalized.status ?? 0) >= 500)
  )
}

function delay(duration: number, signal?: AbortSignal): Promise<void> {
  if (duration <= 0) return Promise.resolve()
  return new Promise((resolve, reject) => {
    const timer = globalThis.setTimeout(resolve, duration)
    signal?.addEventListener(
      'abort',
      () => {
        globalThis.clearTimeout(timer)
        reject(
          new HttpError({
            type: 'cancel',
            message: String(signal.reason ?? 'canceled'),
            code: 'ERR_CANCELED',
          }),
        )
      },
      { once: true },
    )
  })
}

function getAuthHeader(headers: HttpRequestConfig['headers']): string {
  if (!headers) return ''
  for (const [k, v] of Object.entries(headers)) {
    if (k.toLowerCase() === 'authorization' && v != null) return String(v)
  }
  return ''
}

/** 创建具备中间件、策略、取消管理、GET 去重与短期 TTL 缓存的原生 HTTP 客户端(零 axios)。 */
export function createHttpClient(options: CreateHttpClientOptions = {}): HttpClient {
  const middlewares = [...(options.middlewares ?? [])]
  const active = new Map<string, ActiveRequest>()
  const inflightGets = new Map<string, Promise<unknown>>()
  const responseCache = new Map<string, CacheEntry>()

  const clearCache = () => {
    responseCache.clear()
  }

  const request = <T = unknown, D = unknown>(requestConfig: HttpRequestConfig<D>): Promise<T> => {
    const config = mergeConfig(options.defaults ?? {}, requestConfig as HttpRequestConfig)
    const method = (config.method ?? 'GET').toUpperCase()
    const key = config.requestKey
    const mode = config.cancelMode ?? 'none'
    const previous = key ? active.get(key) : undefined
    if (previous && (mode === 'dedupe' || mode === 'first')) return previous.promise as Promise<T>
    if (previous && mode === 'latest') previous.controller.abort('由更新的请求替代')

    const isCacheableGet =
      method === 'GET' &&
      config.responseMode !== 'response' &&
      config.responseType !== 'blob' &&
      config.responseType !== 'arraybuffer'

    const canonicalUrl = isCacheableGet
      ? buildRequestUrl(config.baseURL, config.url, config.params)
      : ''
    const cacheTtlMs = isCacheableGet ? (config.meta?.cacheTtlMs ?? 0) : 0
    const canAutoDedupe =
      isCacheableGet &&
      !key &&
      !config.signal &&
      config.meta?.dedupe !== false

    const authSig = isCacheableGet ? getAuthHeader(config.headers) : ''
    const getKey = isCacheableGet ? `${canonicalUrl}|${authSig}` : ''

    if (cacheTtlMs > 0 && getKey) {
      const cached = responseCache.get(getKey)
      if (cached && Date.now() < cached.expiresAt) {
        return Promise.resolve(cached.value as T)
      }
      if (cached) responseCache.delete(getKey)
    }

    if (canAutoDedupe && getKey) {
      const existing = inflightGets.get(getKey)
      if (existing) return existing as Promise<T>
    }

    const controller = new AbortController()
    config.signal = combineSignals([config.signal, controller.signal])
    const localMiddlewares = config.middlewares ?? []
    delete config.middlewares
    const context: HttpContext = { config, state: {} }
    const execute = compose([...middlewares, ...localMiddlewares])

    const promise = execute(context, async () => {
      if (options.policy) {
        for (const protectedKey of options.policy.protectedKeys) {
          if (protectedKey in options.policy.values) {
            ;(context.config as Record<string, unknown>)[protectedKey] =
              options.policy.values[protectedKey]
          }
        }
      }
      const runtime = (context.state ??= {})
      const retries = runtime.retryCount ?? 0
      const methods = runtime.retryMethods ?? ['GET', 'HEAD']
      let attempt = 0
      while (true) {
        try {
          context.response = await executeNativeTransport(context.config)
          context.data = context.response.data
          return
        } catch (error) {
          if (attempt >= retries || !canRetry(error, context.config.method, methods)) throw error
          attempt += 1
          await delay(runtime.retryDelay ?? 0, context.config.signal)
        }
      }
    }).then(() => {
      const result = (
        context.config.responseMode === 'response' ? context.response : context.data
      ) as T
      if (MUTATING_METHODS.has(method)) {
        // 写操作完成后自动清空短期 GET 缓存,杜绝跨操作脏读
        responseCache.clear()
      } else if (cacheTtlMs > 0 && getKey) {
        const finalKey = `${canonicalUrl}|${getAuthHeader(context.config.headers)}`
        responseCache.set(finalKey, { value: result, expiresAt: Date.now() + cacheTtlMs })
        if (finalKey !== getKey) {
          responseCache.set(getKey, { value: result, expiresAt: Date.now() + cacheTtlMs })
        }
      }
      return result
    })

    const tracked = promise.finally(() => {
      if (key && active.get(key)?.promise === tracked) active.delete(key)
      if (canAutoDedupe && getKey && inflightGets.get(getKey) === tracked) {
        inflightGets.delete(getKey)
      }
    })
    if (key) active.set(key, { controller, promise: tracked, scope: config.scope })
    if (canAutoDedupe && getKey) inflightGets.set(getKey, tracked)
    return tracked
  }

  return {
    request,
    get: (url, config = {}) => request({ ...config, url, method: 'GET' }),
    delete: (url, config = {}) => request({ ...config, url, method: 'DELETE' }),
    head: (url, config = {}) => request({ ...config, url, method: 'HEAD' }),
    post: (url, data, config = {}) => request({ ...config, url, data, method: 'POST' }),
    put: (url, data, config = {}) => request({ ...config, url, data, method: 'PUT' }),
    patch: (url, data, config = {}) => request({ ...config, url, data, method: 'PATCH' }),
    business: (type, url, data, config = {}) =>
      request({ ...config, businessType: type, url, data, method: 'POST' }),
    use(middleware: HttpMiddleware) {
      middlewares.push(middleware)
      return () => {
        const index = middlewares.indexOf(middleware)
        if (index >= 0) middlewares.splice(index, 1)
      }
    },
    cancelByKey(key, reason) {
      active.get(key)?.controller.abort(reason)
    },
    cancelScope(scope, reason) {
      for (const entry of active.values()) if (entry.scope === scope) entry.controller.abort(reason)
    },
    clearCache,
    async download(url, downloadConfig = {}) {
      const { filename, ...config } = downloadConfig
      const blob = await request<Blob>({
        ...config,
        url,
        method: 'GET',
        responseType: 'blob',
        meta: { ...config.meta, resolveBusinessResponse: false },
      })
      if (typeof document !== 'undefined' && filename) {
        const objectUrl = URL.createObjectURL(blob)
        const anchor = document.createElement('a')
        anchor.href = objectUrl
        anchor.download = filename
        anchor.click()
        URL.revokeObjectURL(objectUrl)
      }
      return blob
    },
  }
}
