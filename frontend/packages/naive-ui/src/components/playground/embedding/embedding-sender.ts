import {
  base64ToBytes,
  createPlaygroundEndpointResolver,
  fetchOpenAIJson,
  type OpenAIGatewayErrorBody,
  type PlaygroundClientOptions,
} from '../shared/media-utils'
import type {
  PlaygroundEmbeddingItem,
  PlaygroundEmbeddingParams,
  PlaygroundEmbeddingResult,
  PlaygroundEmbeddingSender,
  PlaygroundEmbeddingUsage,
} from '../types'

export type CreateEmbeddingSenderOptions = PlaygroundClientOptions

interface EmbeddingApiItemPayload {
  index?: number
  embedding?: number[] | string
  object?: string
  [key: string]: unknown
}

interface EmbeddingApiUsagePayload {
  prompt_tokens?: number
  total_tokens?: number
  [key: string]: unknown
}

interface EmbeddingApiResponse {
  id?: string
  request_id?: string
  object?: string
  model?: string
  data?: EmbeddingApiItemPayload[]
  usage?: EmbeddingApiUsagePayload | null
  error?: OpenAIGatewayErrorBody
  [key: string]: unknown
}

class EmbeddingGatewayError extends Error {
  readonly error: OpenAIGatewayErrorBody
  readonly requestID?: string
  readonly rawBody?: Record<string, unknown>

  constructor(body: OpenAIGatewayErrorBody, requestId?: string, rawBody?: Record<string, unknown>) {
    super(typeof body.message === 'string' && body.message !== '' ? body.message : '向量生成失败')
    this.error = body
    this.requestID = requestId
    this.rawBody = rawBody
  }
}

const BASE64_PATTERN = /^[A-Za-z0-9+/]+={0,2}$/

/**
 * 将小端序 float32 数组的 base64 字符串解码为数值数组;
 * 任意格式非法、字节长度不是 4 的倍数或包含非有限浮点数时返回 null(回退展示原始串)。
 */
export function decodeBase64Float32(base64: string): number[] | null {
  const clean = base64.replace(/\s+/g, '')
  if (!clean || clean.length % 4 !== 0 || !BASE64_PATTERN.test(clean)) return null
  let bytes: Uint8Array
  try {
    bytes = base64ToBytes(clean)
  } catch {
    return null
  }
  if (bytes.byteLength === 0 || bytes.byteLength % 4 !== 0) return null
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  const count = bytes.byteLength / 4
  const values = new Array<number>(count)
  for (let index = 0; index < count; index += 1) {
    const value = view.getFloat32(index * 4, true)
    if (!Number.isFinite(value)) return null
    values[index] = value
  }
  return values
}

/** 按行拆分向量输入文本(忽略空行与首尾空白)。 */
export function parseEmbeddingInputLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
}

/**
 * 根据表单状态构造 `POST /v1/embeddings` 请求体:
 * - 1 条文本发 `input: string`, 多条文本发 `input: string[]`;
 * - `encoding_format` 为默认(`default`)时不传;
 * - `dimensions` 留空或非正整数时不传。
 */
export function buildEmbeddingPayload(
  params: PlaygroundEmbeddingParams,
  inputText: string,
): Record<string, unknown> {
  const lines = parseEmbeddingInputLines(inputText)
  const input: string | string[] = lines.length <= 1 ? (lines[0] ?? '') : lines
  const payload: Record<string, unknown> = {
    model: params.model,
    input,
  }
  if (params.encodingFormat === 'float' || params.encodingFormat === 'base64') {
    payload.encoding_format = params.encodingFormat
  }
  if (
    typeof params.dimensions === 'number' &&
    Number.isInteger(params.dimensions) &&
    params.dimensions > 0
  ) {
    payload.dimensions = params.dimensions
  }
  return payload
}

/**
 * @deprecated 保留导出以维持向后兼容；在线调试已改用虚拟滚动直出完整原始响应 JSON，不再截断向量数据。
 * 生成截断后的向量响应摘要副本。
 */
export function sanitizeEmbeddingRawResponse(
  response: Record<string, unknown>,
  requestId?: string,
): Record<string, unknown> {
  const rawData = response.data
  const sanitizedData = Array.isArray(rawData)
    ? rawData.map((entry) => {
        if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return entry
        const clone: Record<string, unknown> = { ...(entry as Record<string, unknown>) }
        if (Array.isArray(clone.embedding) && clone.embedding.length > 8) {
          clone.embedding = [
            ...clone.embedding.slice(0, 4),
            `… (共 ${clone.embedding.length} 维)`,
          ]
        } else if (typeof clone.embedding === 'string' && clone.embedding.length > 120) {
          clone.embedding = `${clone.embedding.slice(0, 64)}… (base64 共 ${clone.embedding.length} 字符)`
        }
        return clone
      })
    : rawData

  return {
    ...(requestId && !response.request_id ? { request_id: requestId } : {}),
    ...response,
    ...(rawData !== undefined ? { data: sanitizedData } : {}),
  }
}

function normalizeUsage(
  raw: EmbeddingApiUsagePayload | null | undefined,
): PlaygroundEmbeddingUsage | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const promptTokens = typeof raw.prompt_tokens === 'number' ? raw.prompt_tokens : undefined
  const totalTokens = typeof raw.total_tokens === 'number' ? raw.total_tokens : undefined
  if (promptTokens === undefined && totalTokens === undefined) return undefined
  return {
    ...(promptTokens !== undefined ? { promptTokens } : {}),
    ...(totalTokens !== undefined ? { totalTokens } : {}),
  }
}

/**
 * 创建向量调试发送器(原生 fetch,零 SDK 依赖):
 * - 租户端走 `{proxy_endpoint}/v1/embeddings` (API Key Bearer)
 * - 管理端走 `/api/v1/admin/inference/embeddings` (会话 token Bearer)
 */
export function createEmbeddingSender(
  options: CreateEmbeddingSenderOptions,
): PlaygroundEmbeddingSender {
  const resolveEndpoint = createPlaygroundEndpointResolver(options)

  return async ({ payload, signal }): Promise<PlaygroundEmbeddingResult> => {
    const { baseURL, authorization } = resolveEndpoint()
    const { data, requestId: headerRequestId } = await fetchOpenAIJson<EmbeddingApiResponse>(
      `${baseURL}/embeddings`,
      {
        method: 'POST',
        authorization,
        body: payload,
        signal,
      },
    )

    const bodyRequestId =
      typeof data.request_id === 'string' && data.request_id
        ? data.request_id
        : typeof data.id === 'string' && data.id
          ? data.id
          : undefined
    const requestId = headerRequestId || bodyRequestId

    if (data.error) {
      throw new EmbeddingGatewayError(data.error, requestId, data as Record<string, unknown>)
    }

    const rawItems = Array.isArray(data.data) ? data.data : []
    const items: PlaygroundEmbeddingItem[] = rawItems
      .map((entry, fallbackIdx): PlaygroundEmbeddingItem => {
        const index =
          typeof entry.index === 'number' && Number.isFinite(entry.index)
            ? Math.trunc(entry.index)
            : fallbackIdx
        if (Array.isArray(entry.embedding)) {
          return {
            index,
            values: entry.embedding.map((num) => Number(num)),
            decodeFailed: false,
          }
        }
        if (typeof entry.embedding === 'string') {
          const decoded = decodeBase64Float32(entry.embedding)
          if (decoded) {
            return {
              index,
              values: decoded,
              rawBase64: entry.embedding,
              decodeFailed: false,
            }
          }
          return {
            index,
            values: null,
            rawBase64: entry.embedding,
            decodeFailed: true,
          }
        }
        return {
          index,
          values: [],
          decodeFailed: false,
        }
      })
      .sort((left, right) => left.index - right.index)

    const model =
      typeof data.model === 'string' && data.model
        ? data.model
        : typeof payload.model === 'string'
          ? payload.model
          : ''

    return {
      model,
      items,
      usage: normalizeUsage(data.usage),
      requestId,
      rawResponse: data as Record<string, unknown>,
    }
  }
}
