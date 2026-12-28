import { describe, expect, it, vi } from 'vitest'

import {
  HttpError,
  compose,
  createBusinessHttpClient,
  createHttpClient,
  createRequest,
  defineBusinessResponseMiddleware,
  errorNormalizerMiddleware,
  retryMiddleware,
  type HttpAdapter,
  type HttpMiddleware,
  type HttpResponse,
} from '../src'

function response<T>(data: T, status = 200): HttpResponse<T> {
  return {
    data,
    status,
    statusText: String(status),
    headers: {},
    config: { headers: {} },
  }
}

describe('HTTP middleware core', () => {
  it('executes middleware as an onion', async () => {
    const calls: string[] = []
    const middleware =
      (name: string): HttpMiddleware =>
      async (_context, next) => {
        calls.push(`${name}:enter`)
        await next()
        calls.push(`${name}:leave`)
      }

    await compose([middleware('a'), middleware('b')])({ config: {} }, async () => {
      calls.push('transport')
    })

    expect(calls).toEqual(['a:enter', 'b:enter', 'transport', 'b:leave', 'a:leave'])
  })

  it('retries recoverable GET failures once', async () => {
    let attempts = 0
    const adapter: HttpAdapter = async () => {
      attempts += 1
      if (attempts === 1) throw new HttpError({ type: 'network', message: 'offline', code: 'ERR_NETWORK' })
      return response({ ok: true })
    }
    const client = createHttpClient({
      defaults: { adapter },
      middlewares: [errorNormalizerMiddleware(), retryMiddleware({ count: 1 })],
    })

    await expect(client.get('/retry')).resolves.toEqual({ ok: true })
    expect(attempts).toBe(2)
  })

  it('supports latest cancellation and deduplication', async () => {
    const resolvers: Array<(value: HttpResponse) => void> = []
    const adapter: HttpAdapter = (config) =>
      new Promise((resolve, reject) => {
        config.signal?.addEventListener?.('abort', () =>
          reject(new HttpError({ type: 'cancel', message: 'canceled', code: 'ERR_CANCELED' })),
        )
        resolvers.push(resolve)
      })
    const client = createHttpClient({
      defaults: { adapter },
      middlewares: [errorNormalizerMiddleware()],
    })
    const first = client.get('/search', { requestKey: 'search', cancelMode: 'latest' })
    const second = client.get('/search', { requestKey: 'search', cancelMode: 'latest' })
    resolvers[1]!(response({ value: 2 }))

    await expect(first).rejects.toMatchObject({ type: 'cancel' })
    await expect(second).resolves.toEqual({ value: 2 })

    const sharedA = client.get('/detail', { requestKey: 'detail', cancelMode: 'dedupe' })
    const sharedB = client.get('/detail', { requestKey: 'detail', cancelMode: 'dedupe' })
    expect(sharedA).toBe(sharedB)
    resolvers[2]!(response({ id: '1' }))
    await expect(sharedA).resolves.toEqual({ id: '1' })
  })

  it('auto-dedupes concurrent identical GETs and caches TTL responses until mutation', async () => {
    let calls = 0
    const resolvers: Array<(value: HttpResponse) => void> = []
    const adapter: HttpAdapter = (config) => {
      calls += 1
      if (config.method === 'post') return Promise.resolve(response({ saved: true }))
      return new Promise((resolve) => resolvers.push(resolve))
    }
    const client = createHttpClient({
      defaults: { baseURL: '/api', adapter },
      middlewares: [errorNormalizerMiddleware()],
    })

    // 并发相同 GET 自动复用同一在途 Promise
    const p1 = client.get('/settings', { params: { tab: 'a' }, meta: { cacheTtlMs: 10_000 } })
    const p2 = client.get('/settings', { params: { tab: 'a' }, meta: { cacheTtlMs: 10_000 } })
    expect(p1).toBe(p2)
    expect(calls).toBe(1)
    resolvers[0]!(response({ v: 1 }))
    await expect(p1).resolves.toEqual({ v: 1 })

    // TTL 内二次读取直接命中缓存(零新请求)
    await expect(
      client.get('/settings', { params: { tab: 'a' }, meta: { cacheTtlMs: 10_000 } }),
    ).resolves.toEqual({ v: 1 })
    expect(calls).toBe(1)

    // 任意写操作后自动失效缓存
    await client.post('/settings', { v: 2 })
    expect(calls).toBe(2)

    const p3 = client.get('/settings', { params: { tab: 'a' }, meta: { cacheTtlMs: 10_000 } })
    expect(calls).toBe(3)
    resolvers[1]!(response({ v: 2 }))
    await expect(p3).resolves.toEqual({ v: 2 })
  })
})

describe('business methods', () => {
  it('transforms a declared business response type', async () => {
    const adapter: HttpAdapter = async () =>
      response({ code: 0, data: { id: '1' }, message: 'ok' })
    const middleware = defineBusinessResponseMiddleware<
      { code: number; data: { id: string }; message: string },
      { id: string }
    >({
      type: 'data',
      isSuccess: (value) => value.code === 0,
      getCode: (value) => value.code,
      getMessage: (value) => value.message,
      transform: (value) => value.data,
    })
    const client = createBusinessHttpClient(
      createHttpClient({
        defaults: { adapter },
        middlewares: [errorNormalizerMiddleware(), middleware],
      }),
    )

    await expect(client.data<{ id: string }>('/detail')).resolves.toEqual({ id: '1' })
  })
})

describe('createRequest compatibility facade', () => {
  it('injects the latest token and accepts business success codes 0 and 200', async () => {
    let token = 'old'
    const adapter = vi.fn<HttpAdapter>(async (config) => {
      expect(config.headers?.Authorization).toBe(`Bearer ${token}`)
      expect(config.method).toBe('get')
      return response({ code: 200, data: { token }, message: 'ok' })
    })
    const { request } = createRequest({ baseURL: '/api', getToken: () => token, adapter })

    await expect(request<{ token: string }>({ url: '/one', method: 'GET' })).resolves.toEqual({
      token: 'old',
    })
    token = 'new'
    await expect(request<{ token: string }>({ url: '/two', method: 'GET' })).resolves.toEqual({
      token: 'new',
    })
  })

  it('normalizes business and HTTP errors while preserving callbacks', async () => {
    const onUnauthorized = vi.fn()
    const onError = vi.fn()
    const businessAdapter: HttpAdapter = async () =>
      response({ code: 4001, data: null, message: 'invalid' })
    const business = createRequest({
      baseURL: '/api',
      getToken: () => '',
      onError,
      adapter: businessAdapter,
    })
    await expect(business.request({ url: '/invalid' })).rejects.toMatchObject({
      type: 'business',
      code: 4001,
    })
    expect(onError).toHaveBeenCalledWith('invalid')

    const unauthorizedAdapter: HttpAdapter = async () => {
      throw new HttpError({ type: 'http', message: 'unauthorized', status: 401 })
    }
    const unauthorized = createRequest({
      baseURL: '/api',
      getToken: () => '',
      onUnauthorized,
      adapter: unauthorizedAdapter,
    })
    await expect(unauthorized.request({ url: '/private' })).rejects.toBeInstanceOf(HttpError)
    expect(onUnauthorized).toHaveBeenCalledTimes(1)
  })

  it('carries error_code and maps envelope code to status for auth flows', async () => {
    const onUnauthorized = vi.fn()
    const adapter: HttpAdapter = async () =>
      response({ code: 401, data: null, message: 'Invalid username or password', error_code: 'INVALID_CREDENTIALS' })
    const { request } = createRequest({
      baseURL: '/api',
      getToken: () => '',
      onUnauthorized,
      adapter,
    })

    await expect(request({ url: '/login' })).rejects.toMatchObject({
      type: 'business',
      code: 'INVALID_CREDENTIALS',
      status: 401,
      message: 'Invalid username or password',
    })
    expect(onUnauthorized).toHaveBeenCalledTimes(1)
  })

  it('falls back to onError when unauthorized is skipped or unhandled', async () => {
    const onError = vi.fn()
    const adapter: HttpAdapter = async () =>
      response({ code: 401, data: null, message: 'Invalid username or password', error_code: 'INVALID_CREDENTIALS' })

    const unhandled = createRequest({ baseURL: '/api', getToken: () => '', onError, adapter })
    await expect(unhandled.request({ url: '/login' })).rejects.toMatchObject({ status: 401 })
    expect(onError).toHaveBeenCalledWith('Invalid username or password')

    const onUnauthorized = vi.fn()
    const skipped = createRequest({
      baseURL: '/api',
      getToken: () => '',
      onError,
      onUnauthorized,
      adapter,
    })
    await expect(
      skipped.request({ url: '/login', meta: { skipUnauthorized: true } }),
    ).rejects.toMatchObject({ status: 401 })
    expect(onUnauthorized).not.toHaveBeenCalled()
    expect(onError).toHaveBeenCalledTimes(2)
  })

  it('deduplicates concurrent identical onError messages and bursts of 403 onForbidden within lock window', async () => {
    const onError = vi.fn()
    const onForbidden = vi.fn()
    let status = 500
    const adapter: HttpAdapter = async () => {
      if (status === 403) {
        throw new HttpError({ type: 'http', message: 'Forbidden', status: 403 })
      }
      throw new HttpError({ type: 'network', message: 'Network offline', code: 'ERR_NETWORK' })
    }
    const { request } = createRequest({
      baseURL: '/api',
      getToken: () => '',
      onError,
      onForbidden,
      adapter,
    })

    await Promise.allSettled([
      request({ url: '/a', method: 'POST' }),
      request({ url: '/b', method: 'POST' }),
      request({ url: '/c', method: 'POST' }),
    ])
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError).toHaveBeenCalledWith('Network offline')

    status = 403
    await Promise.allSettled([
      request({ url: '/d', method: 'POST' }),
      request({ url: '/e', method: 'POST' }),
    ])
    expect(onForbidden).toHaveBeenCalledTimes(1)
  })
})
