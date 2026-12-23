import type {
  ChatCompletionMessageParam,
  PlaygroundChatSender,
  PlaygroundChatUsage,
  PlaygroundMessage,
  PlaygroundParams,
} from '../types'

export interface CreateChatSenderOptions {
  /**
   * OpenAI 兼容接口的 baseURL,例如 `/api/admin`。
   * 传函数时每次发送解析当前值(数据面端点动态加载场景),为空字符串时发送直接报错。
   */
  baseURL: string | (() => string)
  /**
   * 直连网关的 API Key;提供时自动携带 Authorization 头,优先于 getToken。
   * 传函数时每次发送解析当前值(用户切换 Key 场景),动态模式下解析为空时发送直接报错。
   */
  apiKey?: string | (() => string | undefined)
  /** 获取登录 token,每次发送时调用。 */
  getToken?: () => string | null
}

/** 解析「静态值或函数」选项。 */
function resolveOption<T>(option: T | (() => T)): T {
  return typeof option === 'function' ? (option as () => T)() : option
}

/**
 * 数据面根地址转 OpenAI 兼容 baseURL:去尾斜杠并补 `/v1` 前缀
 * (proxy-endpoint 返回的 base_url 不含版本段,接入文档地址 = base_url + /v1/...)。
 */
export function toOpenAIBaseURL(baseUrl: string): string {
  const trimmed = baseUrl.trim().replace(/\/+$/, '')
  return trimmed.endsWith('/v1') ? trimmed : `${trimmed}/v1`
}

/** DeepSeek/Qwen 等推理模型在 delta/message 上扩展的思考字段。 */
interface ReasoningCarrier {
  content?: string | null
  reasoning_content?: string | null
  reasoning?: string | null
}

/** 读取思考增量:优先 reasoning_content,兼容 reasoning 字段。 */
function pickReasoning(carrier: ReasoningCarrier | undefined): string {
  if (!carrier) return ''
  const reasoning = carrier.reasoning_content ?? carrier.reasoning
  return reasoning ?? ''
}

/** 从 OpenAI 响应/SSE 帧提取标准 usage 用量(字段全缺省时返回 null)。 */
function pickUsage(
  raw:
    | { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number }
    | null
    | undefined,
): PlaygroundChatUsage | null {
  if (!raw) return null
  const usage: PlaygroundChatUsage = {}
  if (typeof raw.prompt_tokens === 'number') usage.promptTokens = raw.prompt_tokens
  if (typeof raw.completion_tokens === 'number') usage.completionTokens = raw.completion_tokens
  if (typeof raw.total_tokens === 'number') usage.totalTokens = raw.total_tokens
  return Object.keys(usage).length > 0 ? usage : null
}

/** 网关在 200 响应/SSE 数据帧/HTTP 错误响应中返回的 OpenAI 标准错误体。 */
interface GatewayErrorFrame {
  message?: string
  type?: string | null
  param?: string | null
  code?: string | null
}

interface RawUsage {
  prompt_tokens?: number
  completion_tokens?: number
  total_tokens?: number
}

interface ChatCompletionJson {
  choices?: Array<{ message?: ReasoningCarrier }>
  usage?: RawUsage | null
  error?: GatewayErrorFrame
}

interface ChatCompletionChunkJson {
  choices?: Array<{ delta?: ReasoningCarrier }>
  usage?: RawUsage | null
  error?: GatewayErrorFrame
}

/**
 * 网关错误帧异常:错误体挂在 error 字段,供 parse-error 提取原因与结构化字段;
 * 区别于普通流式失败,不触发非流式降级(重试同样会失败,徒增一次请求)。
 */
class GatewayError extends Error {
  readonly error: GatewayErrorFrame

  constructor(errorBody: GatewayErrorFrame) {
    super(
      typeof errorBody.message === 'string' && errorBody.message !== ''
        ? errorBody.message
        : '请求失败',
    )
    this.error = errorBody
  }
}

/** HTTP 非 2xx 错误:对齐 parsePlaygroundError 读取的 status/type/code/param/error 字段。 */
class OpenAICompatApiError extends Error {
  readonly status: number
  readonly type?: string | null
  readonly code?: string | null
  readonly param?: string | null
  readonly error?: GatewayErrorFrame

  constructor(status: number, message: string, errorBody?: GatewayErrorFrame) {
    super(message)
    this.status = status
    this.error = errorBody
    this.type = errorBody?.type
    this.code = errorBody?.code
    this.param = errorBody?.param
  }
}

/** 组装发送给后端的消息列表:有 system prompt 时置于开头。 */
function buildRequestMessages(
  params: PlaygroundParams,
  messages: PlaygroundMessage[],
): ChatCompletionMessageParam[] {
  const result: ChatCompletionMessageParam[] = []
  if (params.systemPrompt.trim()) {
    result.push({ role: 'system', content: params.systemPrompt.trim() })
  }
  return result.concat(messages)
}

/** 组装 OpenAI 兼容请求体(stream 字段在调用处区分字面量类型)。 */
function buildRequestBody(params: PlaygroundParams, messages: PlaygroundMessage[]) {
  return {
    model: params.model,
    messages: buildRequestMessages(params, messages),
    max_tokens: params.maxTokens,
    // 温度/Top P:0 视为未设置,不传参走模型默认(与 reasoning_effort 的 default 哨兵同理)
    ...(params.temperature !== 0 ? { temperature: params.temperature } : {}),
    ...(params.topP !== 0 ? { top_p: params.topP } : {}),
    // 思考强度:default(默认)不传参,其余按 OpenAI reasoning_effort 档位发送
    ...(params.reasoningEffort === 'default'
      ? {}
      : { reasoning_effort: params.reasoningEffort }),
  }
}

/** 解析非 2xx 响应体为 OpenAI 兼容 API 错误。 */
async function buildHttpError(response: Response): Promise<OpenAICompatApiError> {
  const rawText = await response.text().catch(() => '')
  if (rawText) {
    try {
      const parsed = JSON.parse(rawText) as { error?: GatewayErrorFrame }
      if (parsed && typeof parsed.error === 'object' && parsed.error !== null) {
        const msg =
          typeof parsed.error.message === 'string' && parsed.error.message !== ''
            ? `${response.status} ${parsed.error.message}`
            : `${response.status} ${response.statusText || 'Request failed'}`
        return new OpenAICompatApiError(response.status, msg, parsed.error)
      }
    } catch {
      // 非 JSON 错误体直接回落文本
    }
    return new OpenAICompatApiError(response.status, `${response.status} ${rawText.slice(0, 200)}`)
  }
  return new OpenAICompatApiError(
    response.status,
    `${response.status} ${response.statusText || 'Request failed'}`,
  )
}

/** 原生 ReadableStream SSE 解析器:零 SDK 依赖,支持跨 chunk 换行与 UTF-8 多字节解码。 */
async function consumeSseStream(
  body: ReadableStream<Uint8Array>,
  onFrame: (frame: ChatCompletionChunkJson) => void,
): Promise<void> {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  const processLine = (rawLine: string) => {
    const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine
    if (!line || line.startsWith(':') || !line.startsWith('data:')) return
    const payload = line.slice(5).trim()
    if (!payload || payload === '[DONE]') return
    const frame = JSON.parse(payload) as ChatCompletionChunkJson
    onFrame(frame)
  }

  try {
    while (true) {
      const { value, done } = await reader.read()
      if (value) {
        buffer += decoder.decode(value, { stream: !done })
        let nl = buffer.indexOf('\n')
        while (nl !== -1) {
          processLine(buffer.slice(0, nl))
          buffer = buffer.slice(nl + 1)
          nl = buffer.indexOf('\n')
        }
      }
      if (done) {
        buffer += decoder.decode()
        if (buffer.trim()) processLine(buffer)
        break
      }
    }
  } finally {
    reader.releaseLock()
  }
}

/**
 * 创建 playground 发送函数(原生 fetch + ReadableStream SSE,替代 144KB openai SDK):
 * - params.stream(默认 true)走 SSE 流式,失败时降级为非流式
 * - params.stream=false 直接非流式请求
 * 思考过程通过 onReasoning 回调(reasoning_content / reasoning 扩展字段)。
 */
export function createChatSender(options: CreateChatSenderOptions): PlaygroundChatSender {
  function resolveRequestConfig(): { url: string; authorization: string } {
    const baseURL = resolveOption(options.baseURL)
    if (!baseURL) throw new Error('数据面接入地址未加载,请稍后重试')

    const apiKey = resolveOption(options.apiKey)
    // 动态 Key 模式必须解析出有效 Key;静态模式允许回落 getToken
    if (typeof options.apiKey === 'function' && !apiKey) throw new Error('请先选择 API Key')

    const token = apiKey ?? options.getToken?.() ?? ''
    const normalizedBase = baseURL.replace(/\/+$/, '')
    return {
      url: `${normalizedBase}/chat/completions`,
      authorization: `Bearer ${token}`,
    }
  }

  async function postCompletion(
    url: string,
    authorization: string,
    body: Record<string, unknown>,
    stream: boolean,
    signal: AbortSignal,
  ): Promise<Response> {
    let response: Response
    try {
      response = await fetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: stream ? 'text/event-stream' : 'application/json',
          Authorization: authorization,
        },
        body: JSON.stringify({ ...body, stream }),
        signal,
      })
    } catch (error) {
      if (signal.aborted) throw error
      throw new Error('Connection error.', { cause: error })
    }
    if (!response.ok) {
      throw await buildHttpError(response)
    }
    return response
  }

  return async (params, messages, { onChunk, onReasoning, onRestart, onUsage, signal }) => {
    const { url, authorization } = resolveRequestConfig()
    const baseBody = buildRequestBody(params, messages)

    /** 非流式响应:正文与思考一次性回调。 */
    const consumeCompletion = (response: ChatCompletionJson) => {
      // 网关 200 响应也可能携带标准错误体:优先识别,避免 choices 缺失报难懂的 TypeError
      if (response.error) throw new GatewayError(response.error)
      const message = response.choices?.[0]?.message
      const reasoning = pickReasoning(message)
      if (reasoning) onReasoning?.(reasoning)
      onChunk(message?.content ?? '')
      const usage = pickUsage(response.usage)
      if (usage) onUsage?.(usage)
    }

    // 显式非流式:直接请求,失败不降级(尊重用户选择)
    if (!params.stream) {
      const response = await postCompletion(url, authorization, baseBody, false, signal)
      const json = (await response.json()) as ChatCompletionJson
      consumeCompletion(json)
      return
    }

    try {
      const response = await postCompletion(url, authorization, baseBody, true, signal)
      const contentType = response.headers.get('content-type') ?? ''
      if (contentType.includes('application/json') || !response.body) {
        const json = (await response.json()) as ChatCompletionJson
        consumeCompletion(json)
        return
      }
      await consumeSseStream(response.body, (chunk) => {
        // SSE 数据帧携带标准错误体(渠道错误等):直接抛出,不降级非流式
        if (chunk.error) throw new GatewayError(chunk.error)
        const delta = chunk.choices?.[0]?.delta
        const reasoning = pickReasoning(delta)
        if (reasoning) onReasoning?.(reasoning)
        const content = delta?.content
        if (content) onChunk(content)
        const usage = pickUsage(chunk.usage)
        if (usage) onUsage?.(usage)
      })
    } catch (error) {
      // 用户主动停止,直接结束
      if (signal.aborted) return
      // 网关错误帧已是明确错误:直接抛给界面渲染原因
      if (error instanceof GatewayError) throw error
      // 降级为非流式请求;再失败则抛给界面提示。
      onRestart?.()
      try {
        const fallbackResponse = await postCompletion(url, authorization, baseBody, false, signal)
        const json = (await fallbackResponse.json()) as ChatCompletionJson
        consumeCompletion(json)
      } catch (fallbackError) {
        if (signal.aborted) return
        throw fallbackError
      }
    }
  }
}
