import {
  createPlaygroundEndpointResolver,
  fetchOpenAIJson,
  type OpenAIGatewayErrorBody,
  type PlaygroundClientOptions,
} from '../shared/media-utils'
import type {
  PlaygroundRerankItem,
  PlaygroundRerankParams,
  PlaygroundRerankResult,
  PlaygroundRerankSender,
  PlaygroundRerankUsage,
} from '../types'

export type CreateRerankSenderOptions = PlaygroundClientOptions

interface RerankApiItemPayload {
  index?: number
  relevance_score?: number
  document?: string | { text?: string; [key: string]: unknown } | null
  [key: string]: unknown
}

interface RerankApiUsagePayload {
  prompt_tokens?: number
  total_tokens?: number
  [key: string]: unknown
}

interface RerankApiResponse {
  id?: string
  request_id?: string
  model?: string
  results?: RerankApiItemPayload[]
  usage?: RerankApiUsagePayload | null
  error?: OpenAIGatewayErrorBody
  [key: string]: unknown
}

class RerankGatewayError extends Error {
  readonly error: OpenAIGatewayErrorBody
  readonly requestID?: string
  readonly rawBody?: Record<string, unknown>

  constructor(body: OpenAIGatewayErrorBody, requestId?: string, rawBody?: Record<string, unknown>) {
    super(typeof body.message === 'string' && body.message !== '' ? body.message : '重排失败')
    this.error = body
    this.requestID = requestId
    this.rawBody = rawBody
  }
}

/** 按行拆分候选文档列表(忽略空行与首尾空白)。 */
export function parseRerankDocumentLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
}

/**
 * 根据表单状态构造 `POST /v1/rerank` 请求体:
 * - `top_n` 留空或非正整数时不传;
 * - `return_documents` 为默认(`default`)时不传,`true`/`false` 转对应布尔值。
 */
export function buildRerankPayload(
  params: PlaygroundRerankParams,
  query: string,
  documentsText: string,
): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    model: params.model,
    query: query.trim(),
    documents: parseRerankDocumentLines(documentsText),
  }
  if (typeof params.topN === 'number' && Number.isInteger(params.topN) && params.topN > 0) {
    payload.top_n = params.topN
  }
  if (params.returnDocuments === 'true') {
    payload.return_documents = true
  } else if (params.returnDocuments === 'false') {
    payload.return_documents = false
  }
  return payload
}

function normalizeUsage(
  raw: RerankApiUsagePayload | null | undefined,
): PlaygroundRerankUsage | undefined {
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
 * 创建重排调试发送器(原生 fetch,零 SDK 依赖):
 * - 租户端走 `{proxy_endpoint}/v1/rerank` (API Key Bearer)
 * - 管理端走 `/api/v1/admin/inference/rerank` (会话 token Bearer)
 */
export function createRerankSender(options: CreateRerankSenderOptions): PlaygroundRerankSender {
  const resolveEndpoint = createPlaygroundEndpointResolver(options)

  return async ({ payload, signal }): Promise<PlaygroundRerankResult> => {
    const { baseURL, authorization } = resolveEndpoint()
    const { data, requestId: headerRequestId } = await fetchOpenAIJson<RerankApiResponse>(
      `${baseURL}/rerank`,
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
      throw new RerankGatewayError(data.error, requestId, data as Record<string, unknown>)
    }

    const rawResults = Array.isArray(data.results) ? data.results : []
    const results: PlaygroundRerankItem[] = rawResults
      .map((entry, fallbackIdx): PlaygroundRerankItem => {
        const index =
          typeof entry.index === 'number' && Number.isFinite(entry.index)
            ? Math.trunc(entry.index)
            : fallbackIdx
        const relevanceScore =
          typeof entry.relevance_score === 'number' && Number.isFinite(entry.relevance_score)
            ? entry.relevance_score
            : Number(entry.relevance_score) || 0
        const documentText =
          typeof entry.document === 'string'
            ? entry.document
            : entry.document && typeof entry.document === 'object' && typeof entry.document.text === 'string'
              ? entry.document.text
              : undefined
        return {
          index,
          relevanceScore,
          ...(documentText !== undefined ? { documentText } : {}),
        }
      })
      .sort((left, right) => right.relevanceScore - left.relevanceScore || left.index - right.index)

    const model =
      typeof data.model === 'string' && data.model
        ? data.model
        : typeof payload.model === 'string'
          ? payload.model
          : ''

    return {
      model,
      results,
      usage: normalizeUsage(data.usage),
      requestId,
      rawResponse: data as Record<string, unknown>,
    }
  }
}
