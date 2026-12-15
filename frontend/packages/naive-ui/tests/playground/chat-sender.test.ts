import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createChatSender, toOpenAIBaseURL } from '../../src'
import type { PlaygroundParams } from '../../src'

const fetchMock = vi.fn<typeof fetch>()

/** 构造最小对话参数。 */
function buildParams(overrides: Partial<PlaygroundParams> = {}): PlaygroundParams {
  return {
    model: 'glm-5.2',
    mode: 'chat',
    stream: true,
    temperature: 0.7,
    maxTokens: 128,
    topP: 0.9,
    systemPrompt: '',
    reasoningEffort: 'default',
    ...overrides,
  }
}

/** 构造 SSE Response(支持多帧与流中途抛错)。 */
function sseResponse(
  frames: unknown[],
  options: { throwAfterFrames?: Error } = {},
): Response {
  const encoder = new TextEncoder()
  let index = 0
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (index < frames.length) {
        const frame = frames[index]!
        index += 1
        controller.enqueue(encoder.encode(`data: ${JSON.stringify(frame)}\n\n`))
        return
      }
      if (options.throwAfterFrames) {
        controller.error(options.throwAfterFrames)
        return
      }
      controller.enqueue(encoder.encode('data: [DONE]\n\n'))
      controller.close()
    },
  })
  return new Response(stream, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  })
}

/** 构造 JSON Response。 */
function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function getCallBody(callIndex: number): Record<string, unknown> {
  const init = fetchMock.mock.calls[callIndex]?.[1]
  return JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
}

function getCallHeaders(callIndex: number): Record<string, string> {
  const init = fetchMock.mock.calls[callIndex]?.[1]
  return (init?.headers ?? {}) as Record<string, string>
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('createChatSender (native fetch SSE)', () => {
  it('apiKey 模式:携带 Bearer apiKey 发起 SSE 请求并合并系统提示词', async () => {
    fetchMock.mockResolvedValueOnce(
      sseResponse([
        { choices: [{ delta: { content: '你' } }] },
        { choices: [{ delta: { content: '好' } }] },
      ]),
    )
    const sender = createChatSender({ baseURL: 'http://gw:3000/v1', apiKey: 'sk-gw' })

    const chunks: string[] = []
    await sender(buildParams({ systemPrompt: '你是助手' }), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: (text) => chunks.push(text),
    })

    expect(fetchMock.mock.calls[0]?.[0]).toBe('http://gw:3000/v1/chat/completions')
    expect(getCallHeaders(0).Authorization).toBe('Bearer sk-gw')
    expect(chunks).toEqual(['你', '好'])

    const body = getCallBody(0)
    expect(body).toMatchObject({ model: 'glm-5.2', stream: true })
    expect((body.messages as unknown[])[0]).toEqual({ role: 'system', content: '你是助手' })
  })

  it('getToken 模式:每次请求读取登录 token 写入 Authorization 头', async () => {
    fetchMock.mockResolvedValueOnce(sseResponse([{ choices: [{ delta: { content: 'hi' } }] }]))
    const sender = createChatSender({ baseURL: '/api/v1', getToken: () => 'tok-123' })

    await sender(buildParams(), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: () => {},
    })

    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/v1/chat/completions')
    expect(getCallHeaders(0).Authorization).toBe('Bearer tok-123')
  })

  it('流式 delta.reasoning_content 走 onReasoning,content 走 onChunk', async () => {
    fetchMock.mockResolvedValueOnce(
      sseResponse([
        { choices: [{ delta: { reasoning_content: '推理一' } }] },
        { choices: [{ delta: { reasoning_content: '推理二' } }] },
        { choices: [{ delta: { content: '答案' } }] },
      ]),
    )
    const sender = createChatSender({ baseURL: '/api/v1', apiKey: 'sk' })

    const chunks: string[] = []
    const reasonings: string[] = []
    await sender(buildParams(), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: (text) => chunks.push(text),
      onReasoning: (text) => reasonings.push(text),
    })

    expect(reasonings).toEqual(['推理一', '推理二'])
    expect(chunks).toEqual(['答案'])
  })

  it('思考强度:档位值以 reasoning_effort 发送,默认(default)不传该参数', async () => {
    fetchMock
      .mockResolvedValueOnce(sseResponse([{ choices: [{ delta: { content: 'ok' } }] }]))
      .mockResolvedValueOnce(sseResponse([{ choices: [{ delta: { content: 'ok' } }] }]))
    const sender = createChatSender({ baseURL: '/api/v1', apiKey: 'sk' })

    await sender(buildParams({ reasoningEffort: 'high' }), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: () => {},
    })
    expect(getCallBody(0).reasoning_effort).toBe('high')

    await sender(buildParams(), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: () => {},
    })
    expect('reasoning_effort' in getCallBody(1)).toBe(false)
  })

  it('采样参数:温度/Top P 为 0 视为未设置不传参,非 0 照传', async () => {
    fetchMock
      .mockResolvedValueOnce(sseResponse([{ choices: [{ delta: { content: 'ok' } }] }]))
      .mockResolvedValueOnce(sseResponse([{ choices: [{ delta: { content: 'ok' } }] }]))
    const sender = createChatSender({ baseURL: '/api/v1', apiKey: 'sk' })

    await sender(buildParams({ temperature: 0.5, topP: 0.8 }), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: () => {},
    })
    const body = getCallBody(0)
    expect(body.temperature).toBe(0.5)
    expect(body.top_p).toBe(0.8)

    await sender(buildParams({ temperature: 0, topP: 0 }), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: () => {},
    })
    const zeroBody = getCallBody(1)
    expect('temperature' in zeroBody).toBe(false)
    expect('top_p' in zeroBody).toBe(false)
  })

  it('stream=false:直接非流式请求,正文与思考一次性回调,失败不降级', async () => {
    fetchMock
      .mockResolvedValueOnce(
        jsonResponse({ error: { message: 'bad request', type: 'invalid_request_error' } }, 400),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          choices: [{ message: { content: '完整回答', reasoning_content: '完整思考' } }],
        }),
      )
    const sender = createChatSender({ baseURL: '/api/v1', apiKey: 'sk' })

    await expect(
      sender(buildParams({ stream: false }), [{ role: 'user', content: 'hi' }], {
        signal: new AbortController().signal,
        onChunk: () => {},
      }),
    ).rejects.toThrow('bad request')
    expect(fetchMock).toHaveBeenCalledTimes(1)

    const chunks: string[] = []
    const reasonings: string[] = []
    await sender(buildParams({ stream: false }), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: (text) => chunks.push(text),
      onReasoning: (text) => reasonings.push(text),
    })

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(getCallBody(1)).toMatchObject({ stream: false })
    expect(reasonings).toEqual(['完整思考'])
    expect(chunks).toEqual(['完整回答'])
  })

  it('流式失败时降级非流式:响应的 reasoning_content 一次性走 onReasoning', async () => {
    fetchMock
      .mockRejectedValueOnce(new Error('sse unsupported'))
      .mockResolvedValueOnce(
        jsonResponse({
          choices: [{ message: { content: '降级回答', reasoning_content: '降级思考' } }],
        }),
      )
    const sender = createChatSender({ baseURL: '/api/v1', apiKey: 'sk' })

    const chunks: string[] = []
    const reasonings: string[] = []
    await sender(buildParams(), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: (text) => chunks.push(text),
      onReasoning: (text) => reasonings.push(text),
    })

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(getCallBody(1)).toMatchObject({ stream: false })
    expect(reasonings).toEqual(['降级思考'])
    expect(chunks).toEqual(['降级回答'])
  })

  it('流式中途失败降级:onRestart 先于降级响应回调(UR-006:调用方可清空已消费增量)', async () => {
    fetchMock
      .mockResolvedValueOnce(
        sseResponse([{ choices: [{ delta: { content: '半截' } }] }], {
          throwAfterFrames: new Error('sse broken'),
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          choices: [{ message: { content: '完整回答' } }],
        }),
      )
    const sender = createChatSender({ baseURL: '/api/v1', apiKey: 'sk' })

    const events: string[] = []
    await sender(buildParams(), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: (text) => events.push(`chunk:${text}`),
      onRestart: () => events.push('restart'),
    })

    expect(events).toEqual(['chunk:半截', 'restart', 'chunk:完整回答'])
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(getCallBody(1)).toMatchObject({ stream: false })
  })

  it('SSE 数据帧携带标准错误体:抛出错误原因,不降级非流式', async () => {
    fetchMock.mockResolvedValueOnce(
      sseResponse([
        { choices: [{ delta: { content: '部分' } }] },
        { error: { message: '当前分组下无可用渠道', type: 'new_api_error' } },
      ]),
    )
    const sender = createChatSender({ baseURL: '/api/v1', apiKey: 'sk' })

    await expect(
      sender(buildParams(), [{ role: 'user', content: 'hi' }], {
        signal: new AbortController().signal,
        onChunk: () => {},
      }),
    ).rejects.toThrow('当前分组下无可用渠道')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('非流式 200 响应携带标准错误体:抛出错误原因', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        error: { message: '余额不足', type: 'insufficient_quota', code: 'insufficient_quota' },
      }),
    )
    const sender = createChatSender({ baseURL: '/api/v1', apiKey: 'sk' })

    await expect(
      sender(buildParams({ stream: false }), [{ role: 'user', content: 'hi' }], {
        signal: new AbortController().signal,
        onChunk: () => {},
      }),
    ).rejects.toThrow('余额不足')
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('动态模式:baseURL/apiKey 按发送时刻解析,切换 Key 立即生效', async () => {
    fetchMock
      .mockResolvedValueOnce(sseResponse([{ choices: [{ delta: { content: 'hi' } }] }]))
      .mockResolvedValueOnce(sseResponse([{ choices: [{ delta: { content: 'hi' } }] }]))
    let currentBaseURL = ''
    let currentApiKey = ''
    const sender = createChatSender({
      baseURL: () => currentBaseURL,
      apiKey: () => currentApiKey,
    })

    const sendOnce = () =>
      sender(buildParams(), [{ role: 'user', content: 'hi' }], {
        signal: new AbortController().signal,
        onChunk: () => {},
      })

    currentBaseURL = 'http://gw:3000/v1'
    currentApiKey = 'sk-1'
    await sendOnce()
    expect(fetchMock.mock.calls[0]?.[0]).toBe('http://gw:3000/v1/chat/completions')
    expect(getCallHeaders(0).Authorization).toBe('Bearer sk-1')

    currentApiKey = 'sk-2'
    await sendOnce()
    expect(getCallHeaders(1).Authorization).toBe('Bearer sk-2')
  })

  it('动态模式:端点未加载或 Key 未选中时抛可读错误,不发请求', async () => {
    const senderWithoutEndpoint = createChatSender({
      baseURL: () => '',
      apiKey: () => 'sk-1',
    })
    await expect(
      senderWithoutEndpoint(buildParams(), [{ role: 'user', content: 'hi' }], {
        signal: new AbortController().signal,
        onChunk: () => {},
      }),
    ).rejects.toThrow('数据面接入地址未加载')

    const senderWithoutKey = createChatSender({
      baseURL: () => 'http://gw:3000/v1',
      apiKey: () => undefined,
    })
    await expect(
      senderWithoutKey(buildParams(), [{ role: 'user', content: 'hi' }], {
        signal: new AbortController().signal,
        onChunk: () => {},
      }),
    ).rejects.toThrow('请先选择 API Key')

    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('流式与非流式响应携带 usage 字段时通过 onUsage 回传 Token 用量', async () => {
    fetchMock.mockResolvedValueOnce(
      sseResponse([
        { choices: [{ delta: { content: 'ok' } }] },
        { choices: [], usage: { prompt_tokens: 15, completion_tokens: 30, total_tokens: 45 } },
      ]),
    )
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        choices: [{ message: { content: 'full' } }],
        usage: { prompt_tokens: 10, completion_tokens: 20, total_tokens: 30 },
      }),
    )

    const sender = createChatSender({ baseURL: '/v1', apiKey: 'sk' })
    const streamUsage = vi.fn()
    await sender(buildParams({ stream: true }), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: () => {},
      onUsage: streamUsage,
    })
    expect(streamUsage).toHaveBeenCalledWith({
      promptTokens: 15,
      completionTokens: 30,
      totalTokens: 45,
    })

    const syncUsage = vi.fn()
    await sender(buildParams({ stream: false }), [{ role: 'user', content: 'hi' }], {
      signal: new AbortController().signal,
      onChunk: () => {},
      onUsage: syncUsage,
    })
    expect(syncUsage).toHaveBeenCalledWith({
      promptTokens: 10,
      completionTokens: 20,
      totalTokens: 30,
    })
  })
})

describe('toOpenAIBaseURL', () => {
  it('数据面根地址补 /v1:裸基址/尾斜杠/已带版本段均归一', () => {
    expect(toOpenAIBaseURL('http://192.0.2.100:3000')).toBe('http://192.0.2.100:3000/v1')
    expect(toOpenAIBaseURL('http://192.0.2.100:3000/')).toBe('http://192.0.2.100:3000/v1')
    expect(toOpenAIBaseURL('http://192.0.2.100:3000/v1/')).toBe('http://192.0.2.100:3000/v1')
    expect(toOpenAIBaseURL(' http://gw:3000 ')).toBe('http://gw:3000/v1')
  })
})
