import { request } from './request'

// 图像探测默认 120 秒，批量登记还可能查询模型清单。仅传端点 ID 时由后端决定探测类型。
const PROBE_TIMEOUT_MS = 150_000

/** 端点协议：openai | anthropic（一协议一条端点记录） */
export type EndpointProtocol = 'openai' | 'anthropic'

/** OpenAI 协议标准支持操作（与多模态网关操作命名对齐） */
export const OPENAI_ENDPOINT_OPERATIONS: readonly string[] = [
  'openai.chat',
  'openai.responses',
  'openai.embeddings',
  'openai.rerank',
  'openai.images_generations',
  'openai.images_edits',
  'openai.audio_speech',
  'openai.audio_transcriptions',
  'openai.audio_translations',
]

/** Anthropic 协议标准支持操作 */
export const ANTHROPIC_ENDPOINT_OPERATIONS: readonly string[] = ['anthropic.messages']

/** 按协议区分的标准支持操作列表 */
export const ENDPOINT_OPERATIONS: Record<EndpointProtocol, readonly string[]> = {
  openai: OPENAI_ENDPOINT_OPERATIONS,
  anthropic: ANTHROPIC_ENDPOINT_OPERATIONS,
}

/** 标准操作中文说明（表单下拉展示用） */
export const ENDPOINT_OPERATION_LABELS: Record<string, string> = {
  'openai.chat': '对话补全',
  'openai.responses': 'Responses 响应',
  'openai.embeddings': '文本向量',
  'openai.rerank': '重排',
  'openai.images_generations': '文生图',
  'openai.images_edits': '图像编辑',
  'openai.audio_speech': '语音合成',
  'openai.audio_transcriptions': '语音转写',
  'openai.audio_translations': '语音翻译',
  'anthropic.messages': '消息接口',
}

/** 操作下拉选项 */
export interface EndpointOperationOption {
  label: string
  value: string
  [key: string]: unknown
}

/** 按协议提供的标准操作选项（支持 tag 自定义输入） */
export const ENDPOINT_OPERATION_OPTIONS: Record<EndpointProtocol, EndpointOperationOption[]> = {
  openai: OPENAI_ENDPOINT_OPERATIONS.map((value) => ({
    value,
    label: `${ENDPOINT_OPERATION_LABELS[value] ?? value} (${value})`,
  })),
  anthropic: ANTHROPIC_ENDPOINT_OPERATIONS.map((value) => ({
    value,
    label: `${ENDPOINT_OPERATION_LABELS[value] ?? value} (${value})`,
  })),
}

/** 按协议取标准操作选项；未知协议回退 OpenAI 标准操作 */
export function getEndpointOperationOptions(
  protocol: string | null | undefined,
): EndpointOperationOption[] {
  const key: EndpointProtocol = protocol === 'anthropic' ? 'anthropic' : 'openai'
  return [...ENDPOINT_OPERATION_OPTIONS[key]]
}

/** 端点健康状态 */
export type EndpointHealthStatus = 'healthy' | 'degraded' | 'down' | 'stopped'

/** 来源端点信息（对应后端 ModelEndpointSchema；注意 api_key 字段被 exclude 不返回） */
export interface EndpointData {
  id: number
  /** 所属部署ID（null=外部登记端点；本地=部署投影同步） */
  deployment_id: string | null
  /** 所属实例ID（可空，指 rank-0） */
  instance_id: string | null
  /** 引擎类型：vllm | sglang | external | ... */
  engine_type: string
  /** 协议：openai | anthropic */
  protocol: EndpointProtocol
  /** 转发基址（如 https://api.openai.com/v1） */
  api_base: string
  /** 协议端点子路径（不含版本根 /v1，如 chat/completions；null=按协议约定） */
  path: string | null
  /** 上游模型名（外部=官方名 gpt-4o） */
  served_model: string
  /** 端点展示名（本地=部署名，外部=自定义） */
  name: string
  /** 供应商名（前端分组：本地集群/OpenAI/…） */
  provider_name: string | null
  /** 上下文窗口（可空） */
  context_window: number | null
  /** 支持的操作列表 */
  operations: string[]
  /** 能力标签列表 */
  capabilities: string[]
  /** 手动启用开关（false 移出候选，保留记录） */
  enabled: boolean
  /** 健康状态：healthy | degraded | down | stopped */
  health_status: EndpointHealthStatus
  /** 上游流向：local=本地部署投影，external=手工登记的外部端点（不依赖可空的 provider_name） */
  upstream_type: 'local' | 'external'
  /** 最近一次部署投影同步时间（外部端点恒 null） */
  last_synced_at: string | null
  /** 创建时间（ISO8601，带时区） */
  created_at: string
  /** 更新时间（ISO8601，带时区） */
  updated_at: string
}

/** 登记来源端点的单个模型项（对应后端 CreateEndpointItem） */
export interface CreateEndpointItem {
  /** 上游模型名（如 gpt-4o） */
  served_model: string
  /** 端点展示名；缺省=served_model。注意不要传空串（min_length=1，会整批 422） */
  name?: string
  /** 支持的操作（可空） */
  operations?: string[] | null
}

/** 创建端点请求体（对应后端 CreateEndpointRequest；models 收数组，单条即长度 1） */
export interface CreateEndpointsPayload {
  /** 协议：openai | anthropic */
  protocol: EndpointProtocol
  /** 转发基址（需带版本根 /v1，如 https://api.openai.com/v1） */
  api_base: string
  /** 外部 API Key（本地端点可空） */
  api_key?: string | null
  /** 供应商名（前端分组） */
  provider_name?: string | null
  /** 协议端点子路径（不含版本根 /v1，如 chat/completions；可空，缺省按协议约定） */
  path?: string | null
  /** 待登记模型（1..100，响应按请求序返回） */
  models: CreateEndpointItem[]
  /** 跳过上游探测（默认 false）；上游无 /models 时手动录入多模型用 */
  skip_probe?: boolean
}

/** 拉取上游模型清单请求体（清单地址固定 {normalize(api_base)}/models，不收 path） */
export interface FetchUpstreamModelsPayload {
  /** 协议：openai | anthropic */
  protocol: EndpointProtocol
  /** 转发基址（需带版本根 /v1，如 https://api.openai.com/v1） */
  api_base: string
  /** 外部 API Key（上游要求鉴权时必填） */
  api_key?: string | null
}

/** 调整端点请求体（对应后端 UpdateEndpointRequest；全部可空，不传=不改） */
export interface UpdateEndpointPayload {
  /** 不传则不改 */
  api_base?: string | null
  /** 不传则不改 */
  served_model?: string | null
  /** 不传则不改 */
  name?: string | null
  /** 不传则不改 */
  api_key?: string | null
  /** 不传则不改 */
  provider_name?: string | null
  /** 不传则不改 */
  path?: string | null
  /** 启用开关，不传则不改 */
  enabled?: boolean | null
  /** 健康状态，不传则不改 */
  health_status?: EndpointHealthStatus | null
  /** 支持操作整数组替换：undefined/null 保持不变，[] 清空为只查模型清单 */
  operations?: string[] | null
  /** 跳过上游探测（仅 true 时下发） */
  skip_probe?: boolean
}

/** 列出全部来源端点（GET /api/v1/admin/endpoints，无分页，全量返回） */
export function listEndpoints(signal?: AbortSignal): Promise<EndpointData[]> {
  return request({ url: '/admin/endpoints', method: 'GET', signal })
}

/** 登记来源端点（POST /api/v1/admin/endpoints；收模型数组，按请求序返回） */
export function createEndpoints(data: CreateEndpointsPayload): Promise<EndpointData[]> {
  return request({ url: '/admin/endpoints', method: 'POST', data, timeout: PROBE_TIMEOUT_MS })
}

/**
 * 拉取上游模型清单（POST /api/v1/admin/endpoints/models；登记前发现，不落库；返回去重排序的模型 id）。
 * 失败静默：不弹全局 message，由调用方在下拉空态里说明并回退手动输入。
 */
export function fetchUpstreamModels(data: FetchUpstreamModelsPayload): Promise<string[]> {
  return request({
    url: '/admin/endpoints/models',
    method: 'POST',
    data,
    meta: { silentError: true },
  })
}

/** 连通性探测入参（对应后端 TestEndpointRequest；任一项不传就回落 endpoint_id 那行的存储值） */
export interface TestEndpointPayload {
  /** 已登记端点 ID；不传则全部字段由本次入参给出 */
  endpoint_id?: number | null
  /** 协议；不传则用已存行的 */
  protocol?: EndpointProtocol | null
  /** 转发基址；不传则用已存行的 */
  api_base?: string | null
  /** 上游模型名；不传则用已存行的 */
  served_model?: string | null
  /** 外部 API Key；不传则用已存行的（编辑弹窗不回传已存 Key，试填新 Key 只报告不写回） */
  api_key?: string | null
  /** 协议端点子路径；不传则用已存行的 */
  path?: string | null
  /** 探测首个操作；不传则按端点已存配置探测 */
  operations?: string[] | null
}

/** 连通性探测结论（对应后端 EndpointProbeOut） */
export interface EndpointProbeResult {
  /** 探测的端点 ID（未传 endpoint_id、纯字段探测时为 null） */
  endpoint_id: number | null
  /** 是否通过（最小 chat 请求回 2xx 且响应体可解析 JSON） */
  healthy: boolean
  /** 实际探测地址（真实流量会走到的那个地址） */
  url: string
  /** 上游 HTTP 状态；连接失败/超时为 null */
  status_code: number | null
  /** 上游响应体原文（截断 500 字）或连接异常文案，原样返回不做翻译 */
  detail: string | null
  /** 探测耗时（毫秒） */
  elapsed_ms: number
}

/**
 * 探测来源端点连通性（POST /api/v1/admin/endpoints/test）。
 * 结论恒走 200：healthy=false 表示「上游拒绝了你」，不是请求写错了，按结论展示上游原话；
 * 真错误只有 422（入参不足/地址无法解析/本地部署端点不适用）与 404（端点不存在）。
 */
export function testEndpoint(data: TestEndpointPayload): Promise<EndpointProbeResult> {
  return request({ url: '/admin/endpoints/test', method: 'POST', data, timeout: PROBE_TIMEOUT_MS })
}

/** 调整端点（POST /api/v1/admin/endpoints/{endpoint_id}/update，不传的字段不改） */
export function updateEndpoint(
  endpointId: number,
  data: UpdateEndpointPayload,
): Promise<EndpointData> {
  return request({
    url: `/admin/endpoints/${endpointId}/update`,
    method: 'POST',
    data,
    timeout: PROBE_TIMEOUT_MS,
  })
}

/** 删除端点（POST /api/v1/admin/endpoints/{endpoint_id}/delete） */
export function deleteEndpoint(endpointId: number): Promise<unknown> {
  return request({ url: `/admin/endpoints/${endpointId}/delete`, method: 'POST' })
}
