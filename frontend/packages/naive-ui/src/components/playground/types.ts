import type {
  PlaygroundAudioOutputFormat,
  PlaygroundTtsRefAudioSource,
  PlaygroundTtsSampleRate,
  PlaygroundTtsSynthesisMode,
} from './shared/tts-payload'

export type {
  PlaygroundAudioOutputFormat,
  PlaygroundTtsRefAudioSource,
  PlaygroundTtsSampleRate,
  PlaygroundTtsSynthesisMode,
} from './shared/tts-payload'

/** OpenAI 兼容多模态文本片段。 */
export interface ChatCompletionContentPartText {
  type: 'text'
  text: string
}

/** OpenAI 兼容多模态图片片段。 */
export interface ChatCompletionContentPartImage {
  type: 'image_url'
  image_url: {
    url: string
    detail?: 'auto' | 'low' | 'high'
  }
}

export type ChatCompletionContentPart =
  | ChatCompletionContentPartText
  | ChatCompletionContentPartImage

/** 发送给后端的 OpenAI 兼容消息体(零 openai SDK 依赖)。 */
export type ChatCompletionMessageParam =
  | { role: 'system'; content: string }
  | { role: 'user'; content: string | ChatCompletionContentPart[] }
  | { role: 'assistant'; content: string | null }

/** 调试工作台模态:文本对话 / 图像生成 / 语音调试 / 向量调试 / 重排调试(视频生成暂隐藏,保留类型以兼容历史调用方)。 */
export type PlaygroundMode = 'chat' | 'image' | 'audio' | 'embedding' | 'rerank' | 'video'

/** 当前开放的调试模态(按顶栏展示顺序;视频生成暂时隐藏)。 */
export const PLAYGROUND_MODES: readonly PlaygroundMode[] = [
  'chat',
  'image',
  'audio',
  'embedding',
  'rerank',
]

/** OpenAI 标准错误详情(响应体 { error: { message, type, param, code } } + HTTP 状态码)。 */
export interface PlaygroundErrorDetail {
  /** HTTP 状态码;SSE 错误帧/网络错误等场景缺省。 */
  status?: number
  /** 错误类型,如 invalid_request_error。 */
  type?: string
  /** 出错参数名。 */
  param?: string
  /** 错误码,如 model_not_found。 */
  code?: string
  /** 服务端返回的请求追踪 ID(如 x-request-id)。 */
  requestId?: string
  /** 原始错误堆栈或序列化后的底层错误体,供排障展开查看。 */
  stack?: string
  /** 原始错误响应体(用于 JSON 检视)。 */
  raw?: Record<string, unknown>
}

/** 对话响应的 Token 用量(来自 OpenAI usage 字段)。 */
export interface PlaygroundChatUsage {
  promptTokens?: number
  completionTokens?: number
  totalTokens?: number
}

/** 单条助手消息的推理观测指标(TTFT / 总耗时 / 速率 / Token 用量)。 */
export interface PlaygroundChatMetrics {
  /** 首字延迟(ms):从发起请求到收到首个正文或思考增量 */
  ttftMs?: number
  /** 总耗时(ms):从发起请求到生成结束 */
  durationMs?: number
  /** 生成速率(tokens/s):有 completionTokens 且生成耗时有效时计算 */
  tokensPerSecond?: number
  /** Token 用量(服务端返回 usage 时填充) */
  usage?: PlaygroundChatUsage
}

/**
 * UI 消息模型:组件内部展示用,发送时由 usePlayground 转换为 OpenAI 消息。
 */
export interface PlaygroundChatMessage {
  id: number
  role: 'user' | 'assistant'
  /** user:输入文本;assistant:可见正文(<think> 标签已剥离)。 */
  content: string
  /** assistant:思考过程(reasoning_content 字段与 <think> 标签解析合并)。 */
  reasoning: string
  /** user:图片预览地址列表(优先 blob: objectURL,亦兼容直接传入的 data:/http: URL)。 */
  images: string[]
  /** 消息状态:streaming 生成中 / done 完成 / stopped 手动停止 / error 失败。 */
  status: 'streaming' | 'done' | 'stopped' | 'error'
  /** status=error 时的错误原因主文案(优先 OpenAI 标准错误体的 error.message)。 */
  error: string
  /** status=error 时的 OpenAI 标准错误详情;本地错误/网络错误时为 null。 */
  errorDetail?: PlaygroundErrorDetail | null
  /** assistant:推理观测指标(TTFT / 总耗时 / tok/s / Token 用量)。 */
  metrics?: PlaygroundChatMetrics | null
}

/** 发送给后端的 OpenAI 格式消息(历史回传用)。 */
export type PlaygroundMessage = ChatCompletionMessageParam

/** 部署实例健康态:运行中 / 冷启动(降级) / 异常 / 已停止。 */
export type PlaygroundModelHealthStatus = 'healthy' | 'cold-start' | 'error' | 'stopped'

/** 模型下拉选项。 */
export type PlaygroundModelOption = {
  label: string
  value: string
  /** 所属调试模态;缺省按 'chat' 处理(保持对旧调用方完全兼容)。 */
  mode?: PlaygroundMode
  /** 原始后端 model_type(llm/multimodal/image/video 等,可选)。 */
  modelType?: string
  /** 模型是否支持思考(对应路由能力标签「思考」);用于切换模型时填充思考强度。 */
  reasoning?: boolean
  /** 能力标签列表(可选,用于工坊面板轻量徽章展示)。 */
  tags?: string[]
  /** 部署实例运行状态(用于模型选择器健康圆点提示,减少无效调用)。 */
  healthStatus?: PlaygroundModelHealthStatus
  /** 推理框架/引擎标识(如 vLLM / SGLang / ComfyUI / External)。 */
  framework?: string
  /** 模型版本或上游部署模型标识(可选)。 */
  version?: string
}

/** API Key 下拉选项。 */
export type PlaygroundApiKeyOption = {
  label: string
  value: string
}

/** playground 支持对话调试的模型类别(chat 接口可调用)。 */
export const PLAYGROUND_CHAT_MODEL_TYPES: readonly string[] = ['llm', 'multimodal']

/** playground 支持图像生成调试的模型类别。 */
export const PLAYGROUND_IMAGE_MODEL_TYPES: readonly string[] = ['image']

/** playground 支持语音调试的模型类别(语音识别 / 语音合成 / 通用语音)。 */
export const PLAYGROUND_AUDIO_MODEL_TYPES: readonly string[] = ['stt', 'tts', 'audio']

/** playground 支持向量调试的模型类别。 */
export const PLAYGROUND_EMBEDDING_MODEL_TYPES: readonly string[] = ['embedding']

/** playground 支持重排调试的模型类别。 */
export const PLAYGROUND_RERANK_MODEL_TYPES: readonly string[] = ['rerank']

/** playground 支持视频生成调试的模型类别(当前工坊暂隐藏)。 */
export const PLAYGROUND_VIDEO_MODEL_TYPES: readonly string[] = ['video']

/** playground 当前开放的在线调试模型类别。 */
export const PLAYGROUND_MODEL_TYPES: readonly string[] = [
  ...PLAYGROUND_CHAT_MODEL_TYPES,
  ...PLAYGROUND_IMAGE_MODEL_TYPES,
  ...PLAYGROUND_AUDIO_MODEL_TYPES,
  ...PLAYGROUND_EMBEDDING_MODEL_TYPES,
  ...PLAYGROUND_RERANK_MODEL_TYPES,
]

/** 根据后端 model_type 解析对应的调试工坊模态;不支持或暂隐藏的类别返回 null。 */
export function resolvePlaygroundMode(modelType: string): PlaygroundMode | null {
  if (PLAYGROUND_CHAT_MODEL_TYPES.includes(modelType)) return 'chat'
  if (PLAYGROUND_IMAGE_MODEL_TYPES.includes(modelType)) return 'image'
  if (PLAYGROUND_AUDIO_MODEL_TYPES.includes(modelType)) return 'audio'
  if (PLAYGROUND_EMBEDDING_MODEL_TYPES.includes(modelType)) return 'embedding'
  if (PLAYGROUND_RERANK_MODEL_TYPES.includes(modelType)) return 'rerank'
  return null
}

/**
 * 思考强度:'default' 为 UI 哨兵值,表示不传 reasoning_effort(由模型默认行为决定);
 * 其余档位对应 OpenAI reasoning_effort 枚举(none/minimal/low/medium/high/xhigh/max)。
 */
export type PlaygroundReasoningEffort =
  | 'default'
  | 'none'
  | 'minimal'
  | 'low'
  | 'medium'
  | 'high'
  | 'xhigh'
  | 'max'

/** 思考强度下拉选项:默认(不传参) + OpenAI reasoning_effort 各档位。 */
export const PLAYGROUND_REASONING_EFFORT_OPTIONS: {
  label: string
  value: PlaygroundReasoningEffort
}[] = [
  { label: '默认', value: 'default' },
  { label: '不思考 (none)', value: 'none' },
  { label: '极简 (minimal)', value: 'minimal' },
  { label: '低 (low)', value: 'low' },
  { label: '中 (medium)', value: 'medium' },
  { label: '高 (high)', value: 'high' },
  { label: '超高 (xhigh)', value: 'xhigh' },
  { label: '最大 (max)', value: 'max' },
]

/** 对话调试参数。 */
export interface PlaygroundParams {
  model: string
  mode: string
  /** 是否流式请求;true 走 SSE, false 一次性返回。 */
  stream: boolean
  /** 采样温度;0 视为未设置,请求时不传该参数(走模型默认)。 */
  temperature: number
  maxTokens: number
  /** 核采样阈值;0 视为未设置,请求时不传该参数(走模型默认)。 */
  topP: number
  systemPrompt: string
  /** 思考强度;'default' 不传参,其余按 OpenAI reasoning_effort 档位发送。 */
  reasoningEffort: PlaygroundReasoningEffort
}

/** 发送过程中的回调。 */
export interface PlaygroundChatCallbacks {
  /** 可见正文增量;非流式时一次性给出全文(可能含 <think> 标签)。 */
  onChunk: (text: string) => void
  /** 思考过程增量(reasoning_content / reasoning 字段)。 */
  onReasoning?: (text: string) => void
  /**
   * 发送器将重发请求(流式中断降级非流式等):此前经 onChunk/onReasoning
   * 累积的增量将被新一轮完整响应替换,调用方应先清空缓冲再继续累积,
   * 否则追加语义下会出现「半截回复 + 完整回复」的重复拼接。
   */
  onRestart?: () => void
  /** 响应携带 usage 字段时的用量回调(流式尾帧或非流式响应)。 */
  onUsage?: (usage: PlaygroundChatUsage) => void
  /** 中断信号,用于"停止生成"。 */
  signal: AbortSignal
}

/**
 * 对话发送函数,由 createChatSender 创建后通过 prop 注入组件。
 * 完成后 resolve,失败 reject(中断除外,中断时正常 resolve)。
 */
export type PlaygroundChatSender = (
  params: PlaygroundParams,
  messages: PlaygroundMessage[],
  callbacks: PlaygroundChatCallbacks,
) => Promise<void>

// ============================================================
// 图像生成工坊类型
// ============================================================

/** 画幅比例描述项(生图与视频共用图形化选择器)。 */
export interface AspectRatioOption {
  value: string
  label: string
  /** 可选附加说明(如像素尺寸或横竖屏标签)。 */
  caption: string
  /** OpenAI 兼容 size 串(如 1024x1024)。 */
  size: string
  /** 预览线框相对宽(单位:rem)。 */
  boxWidth: number
  /** 预览线框相对高(单位:rem)。 */
  boxHeight: number
}

/** 生图画幅比例选项(常用预设;其余比例可通过自定义入口设置)。 */
export const PLAYGROUND_IMAGE_ASPECT_RATIOS: readonly AspectRatioOption[] = [
  { value: '1:1', label: '1:1', caption: '1024 × 1024', size: '1024x1024', boxWidth: 1.8, boxHeight: 1.8 },
  { value: '16:9', label: '16:9', caption: '1536 × 1024', size: '1536x1024', boxWidth: 2.4, boxHeight: 1.4 },
  { value: '9:16', label: '9:16', caption: '1024 × 1536', size: '1024x1536', boxWidth: 1.4, boxHeight: 2.4 },
  { value: 'auto', label: '自动', caption: '模型自动尺寸', size: 'auto', boxWidth: 1.9, boxHeight: 1.9 },
]

export type PlaygroundImageSubMode = 't2i' | 'i2i'
export type PlaygroundImageQuality = 'standard' | 'hd'

/** 生图参数。 */
export interface PlaygroundImageParams {
  model: string
  subMode: PlaygroundImageSubMode
  aspectRatio: string
  size: string
  count: number
  quality: PlaygroundImageQuality
  /** 参考图预览 URL(图生图模式下生效;内部由 hook 管理 objectURL/Blob)。 */
  referenceImage: string | null
  /** 多张参考图预览 URL 列表(与 referenceImage 同步第一张以兼容旧调用方)。 */
  referenceImages: string[]
  /** 编辑模式可选遮罩预览 URL。 */
  maskImage: string | null
  /** 是否开启流式生成(SSE 预览图)。 */
  stream: boolean
  /** 流式生成预览图张数(0 ~ 3)。 */
  partialImages: number
  /** 参考图重绘幅度(0.1 ~ 1.0)。 */
  strength: number
  /** 随机种子字符串;空串表示随机。 */
  seed: string
  /** 引导系数 CFG Scale。 */
  guidanceScale: number
  /** 反向提示词。 */
  negativePrompt: string
}

/** 单张生成结果。 */
export interface PlaygroundGeneratedImage {
  id: string
  url: string
  revisedPrompt?: string
  /** 服务端返回的单图实际随机种子(可选)。 */
  seed?: string | number
  /** 服务端返回的单图实际尺寸(如 1024x1024)。 */
  size?: string
  /** 流式生成中的预览帧标记。 */
  isPartial?: boolean
  /** 若 url 为内部创建的托管 objectURL(如图片/ZIP 二进制响应),标记由 hook 释放在删除/卸载时释放。 */
  isManagedBlobUrl?: boolean
  /** 二进制文件响应解析出的文件名(如 ZIP 归档名)。 */
  fileName?: string
  /** 是否为 ZIP 归档文件响应。 */
  isArchive?: boolean
}

/** 图像生成响应工程遥测元数据(由发送器通过 onMeta 回传,保持发送器返回数组契约向后兼容)。 */
export interface PlaygroundImageResponseMeta {
  /** 服务端 Request ID(响应头 x-request-id 或响应体 id/request_id)。 */
  requestId?: string
  /** 服务端实际使用的 Seed(顶层或结果项返回)。 */
  seed?: string
  /** 脱敏后的完整 JSON 响应快照(超长 base64 已摘要截断)。 */
  rawResponse?: Record<string, unknown>
}

/** 一次生图批次记录(右侧结果区按批次卡片流展示)。 */
export interface PlaygroundImageBatch {
  id: number
  prompt: string
  model: string
  subMode: PlaygroundImageSubMode
  aspectRatio: string
  size: string
  count: number
  quality: PlaygroundImageQuality
  seed: string
  /** 服务端实际返回的 Seed(未返回时回退请求 seed)。 */
  actualSeed?: string
  /** 服务端返回的 Request ID。 */
  requestId?: string
  negativePrompt: string
  guidanceScale: number
  status: 'generating' | 'done' | 'error'
  /** 批次创建时间戳(ms),用于多批次展示时间先后顺序。 */
  createdAt?: number
  /** 已耗时(秒)。 */
  elapsedSeconds: number
  images: PlaygroundGeneratedImage[]
  /** 完整响应 JSON 快照(成功响应或失败错误体)。 */
  rawResponse?: Record<string, unknown> | null
  error: string
  errorDetail?: PlaygroundErrorDetail | null
}

/** 传递给图像发送器的请求载荷。 */
export interface PlaygroundImageRequest {
  params: PlaygroundImageParams
  prompt: string
  /** 若为图生图,解析好的原始 Blob/File 或外部 URL。 */
  referenceBlob?: Blob | null
  /** 多图编辑时的原始 Blob 列表(优先于 referenceBlob)。 */
  referenceBlobs?: Blob[]
  /** 编辑模式可选遮罩图 Blob。 */
  maskBlob?: Blob | null
  signal: AbortSignal
  /** 可选遥测回调:发送器回传 Request ID、实际 Seed 与脱敏后的完整 JSON 响应。 */
  onMeta?: (meta: PlaygroundImageResponseMeta) => void
  /** 流式生成时实时回传预览图列表。 */
  onPartialImages?: (images: PlaygroundGeneratedImage[]) => void
}

/** 图像发送器函数契约。 */
export type PlaygroundImageSender = (
  request: PlaygroundImageRequest,
) => Promise<PlaygroundGeneratedImage[]>

// ============================================================
// 视频生成工坊类型
// ============================================================

/** 视频画幅比例选项。 */
export const PLAYGROUND_VIDEO_ASPECT_RATIOS: readonly AspectRatioOption[] = [
  { value: '16:9', label: '16:9', caption: '横屏 1280×720', size: '1280x720', boxWidth: 2.6, boxHeight: 1.5 },
  { value: '9:16', label: '9:16', caption: '竖屏 720×1280', size: '720x1280', boxWidth: 1.5, boxHeight: 2.6 },
  { value: '1:1', label: '1:1', caption: '方形 1024×1024', size: '1024x1024', boxWidth: 1.9, boxHeight: 1.9 },
]

export type PlaygroundVideoSubMode = 't2v' | 'i2v'
export type PlaygroundVideoResolution = '720p' | '1080p'
export type PlaygroundVideoCameraMotion = 'auto' | 'dolly-in' | 'orbit' | 'aerial' | 'pan'

export const PLAYGROUND_VIDEO_CAMERA_OPTIONS: {
  label: string
  value: PlaygroundVideoCameraMotion
}[] = [
  { label: '智能运镜', value: 'auto' },
  { label: '缓慢推进 (Dolly In)', value: 'dolly-in' },
  { label: '环绕镜头 (Orbit)', value: 'orbit' },
  { label: '航拍俯瞰 (Aerial)', value: 'aerial' },
  { label: '水平摇镜 (Pan)', value: 'pan' },
]

/** 视频生成参数。 */
export interface PlaygroundVideoParams {
  model: string
  subMode: PlaygroundVideoSubMode
  duration: number
  resolution: PlaygroundVideoResolution
  aspectRatio: string
  size: string
  generateAudio: boolean
  motionLevel: number
  cameraMotion: PlaygroundVideoCameraMotion
  seed: string
  negativePrompt: string
  /** 首帧预览 URL(图生视频必填或可选)。 */
  firstFrame: string | null
  /** 尾帧预览 URL(可选)。 */
  lastFrame: string | null
}

export type PlaygroundVideoTaskStatus = 'queued' | 'running' | 'done' | 'failed' | 'cancelled'

/** 单个异步视频生成任务。 */
export interface PlaygroundVideoTask {
  id: number
  /** 后端返回的异步 job ID(创建后写入)。 */
  remoteId?: string
  /** 服务端返回的 Request ID。 */
  requestId?: string
  prompt: string
  model: string
  subMode: PlaygroundVideoSubMode
  duration: number
  resolution: PlaygroundVideoResolution
  aspectRatio: string
  size: string
  generateAudio: boolean
  motionLevel: number
  cameraMotion: PlaygroundVideoCameraMotion
  seed: string
  negativePrompt?: string
  status: PlaygroundVideoTaskStatus
  /** 渲染进度 0 ~ 100。 */
  progress: number
  /** 当前阶段可读文案(如「排队中」「推理中」)。 */
  stageText: string
  /** 已耗时(秒)。 */
  elapsedSeconds: number
  /** 完成后的视频播放 URL(外链或 blob: objectURL)。 */
  videoUrl: string
  /** 首帧缩略图(用于队列卡片封面)。 */
  posterUrl?: string
  /** 最新任务状态或最终响应的完整 JSON 快照。 */
  rawResponse?: Record<string, unknown> | null
  error: string
  errorDetail?: PlaygroundErrorDetail | null
}

/** 视频发送器事件回调(用于异步轮询进度推送)。 */
export interface PlaygroundVideoCallbacks {
  signal: AbortSignal
  onProgress?: (update: {
    remoteId?: string
    requestId?: string
    status: 'queued' | 'running'
    progress: number
    stageText: string
    rawResponse?: Record<string, unknown>
  }) => void
}

/** 传递给视频发送器的请求载荷。 */
export interface PlaygroundVideoRequest {
  params: PlaygroundVideoParams
  prompt: string
  firstFrameBlob?: Blob | null
  lastFrameBlob?: Blob | null
}

/** 视频发送器返回结果。 */
export interface PlaygroundVideoResult {
  remoteId?: string
  requestId?: string
  videoUrl: string
  /** 若返回的是内部创建的 objectURL,标记由 hook 在删除/卸载时释放。 */
  isManagedBlobUrl?: boolean
  /** 完整响应 JSON 快照(可选)。 */
  rawResponse?: Record<string, unknown>
}

/** 视频发送器函数契约。 */
export type PlaygroundVideoSender = (
  request: PlaygroundVideoRequest,
  callbacks: PlaygroundVideoCallbacks,
) => Promise<PlaygroundVideoResult>

// ============================================================
// 语音调试工坊类型(语音识别 / 语音合成 / 音色设计 / 音色复刻)
// ============================================================

/** 语音调试子能力标识。 */
export type PlaygroundAudioSubMode = 'asr' | 'tts' | 'voice-clone'

/** 语音调试全部子能力(按页面导航顺序)。 */
export const PLAYGROUND_AUDIO_SUB_MODES: readonly PlaygroundAudioSubMode[] = [
  'asr',
  'tts',
  'voice-clone',
]

export type PlaygroundAsrResponseFormat = 'verbose_json' | 'json' | 'text' | 'srt' | 'vtt'
/** 语音识别任务类型:转写 / 翻译为英文。 */
export type PlaygroundAsrTask = 'transcribe' | 'translate'
/** 语音合成传输方式:none 整包 / audio 音频流 / sse 事件流。 */
export type PlaygroundTtsStreamFormat = 'none' | 'audio' | 'sse'

/** 语音音色选项(远端预置音色与已上传自定义音色)。 */
export interface PlaygroundAudioVoiceOption {
  label: string
  value: string
  source: 'preset' | 'uploaded'
  description?: string
  previewUrl?: string
  model?: string
}

/** 网关注册的上传音色项(GET /audio/voices 返回的 uploaded_voices)。 */
export interface PlaygroundUploadedVoice {
  id: string
  name: string
  createdAt?: string
}

/** 音色列表查询结果(映射后端 { voices, uploaded_voices })。 */
export interface PlaygroundAudioVoicesResult {
  voices: string[]
  uploadedVoices: PlaygroundUploadedVoice[]
}

/** 语音识别参数。 */
export interface PlaygroundAsrParams {
  model: string
  /** 任务类型:transcribe 转写 / translate 翻译为英文。 */
  task: PlaygroundAsrTask
  /** 语言代码;'auto' 表示自动检测,请求时省略。 */
  language: string
  responseFormat: PlaygroundAsrResponseFormat
  temperature: number
  /** 上下文提示词/专有名词热词。 */
  prompt: string
  /** 是否在 verbose_json 模式下请求分段时间戳。 */
  timestamps: boolean
  /** 是否开启 SSE 流式输出。 */
  stream: boolean
}

/** 语音识别时间轴分段项。 */
export interface PlaygroundAsrSegment {
  id?: number
  start: number
  end: number
  text: string
}

/** 语音识别记录卡片。 */
export interface PlaygroundAsrRecord {
  id: number
  model: string
  task: PlaygroundAsrTask
  stream: boolean
  fileName: string
  fileSize: number
  audioUrl: string
  language: string
  detectedLanguage?: string
  responseFormat: PlaygroundAsrResponseFormat
  temperature: number
  prompt: string
  status: 'running' | 'done' | 'error'
  /** 记录创建时间戳(ms),用于多记录时间先后区分。 */
  createdAt?: number
  elapsedSeconds: number
  durationSeconds?: number
  usageSeconds?: number
  text: string
  segments: PlaygroundAsrSegment[]
  requestId?: string
  rawResponse?: Record<string, unknown> | null
  error: string
  errorDetail?: PlaygroundErrorDetail | null
}

/** 语音识别请求载荷。 */
export interface PlaygroundAsrRequest {
  params: PlaygroundAsrParams
  audioFile: File | Blob
  fileName: string
  signal: AbortSignal
  /** SSE 流式增量回调(delta 为本帧增量, fullText 为累计全文)。 */
  onDelta?: (delta: string, fullText: string) => void
  /** SSE 分段时间戳回调。 */
  onSegment?: (segment: PlaygroundAsrSegment) => void
}

/** 语音识别响应结果。 */
export interface PlaygroundAsrResult {
  text: string
  language?: string
  durationSeconds?: number
  usageSeconds?: number
  segments?: PlaygroundAsrSegment[]
  requestId?: string
  rawResponse?: Record<string, unknown>
}

/** 语音合成参数。 */
export interface PlaygroundTtsParams {
  model: string
  /** 合成方式:文字描述 / 参考音频 / 音色 ID。 */
  synthesisMode: PlaygroundTtsSynthesisMode
  voice: string
  /** 情感、语气或停顿风格指令(音色 ID 模式可选)。 */
  instructions: string
  /** 文字描述模式下的音色描述。 */
  voiceDesignInstructions: string
  /** 参考音频模式来源:本地文件 / 音频直链。 */
  refAudioSource: PlaygroundTtsRefAudioSource
  /** 参考音频直链。 */
  refAudioUrl: string
  /** 本地参考音频预览 URL(托管 objectURL)。 */
  refAudioLocalUrl: string | null
  /** 本地参考音频文件名。 */
  refAudioLocalName: string
  /** 参考音频样本原文(可选)。 */
  refText: string
  /** 传输方式:整包 / 音频流 / SSE。 */
  streamFormat: PlaygroundTtsStreamFormat
  responseFormat: PlaygroundAudioOutputFormat
  speed: number
  /** 可选采样率(8000 / 24000)。 */
  sampleRate: PlaygroundTtsSampleRate | null
  /** 随机种子(字符串;空串表示不传)。 */
  seed: string
  /** 最大生成长度(字符串;正整数)。 */
  maxNewTokens: string
}

/** 语音合成记录卡片。 */
export interface PlaygroundTtsRecord {
  id: number
  model: string
  input: string
  synthesisMode: PlaygroundTtsSynthesisMode
  voice: string
  instructions: string
  voiceDesignInstructions: string
  refAudioSource: PlaygroundTtsRefAudioSource
  refAudioUrl: string
  refAudioLocalUrl?: string
  refAudioLocalName: string
  refText: string
  responseFormat: PlaygroundAudioOutputFormat
  speed: number
  streamFormat: PlaygroundTtsStreamFormat
  sampleRate: PlaygroundTtsSampleRate | null
  seed: string
  maxNewTokens: string
  status: 'running' | 'done' | 'error'
  /** 记录创建时间戳(ms),用于多记录时间先后区分。 */
  createdAt?: number
  elapsedSeconds: number
  audioUrl: string
  downloadUrl?: string
  downloadMime?: string
  audioSizeBytes?: number
  /** 流式已接收块数。 */
  streamChunks?: number
  /** 流式已接收字节数。 */
  streamBytes?: number
  isManagedBlobUrl?: boolean
  isManagedDownloadUrl?: boolean
  /** 音频因达到生成长度上限而截断。 */
  truncated?: boolean
  requestId?: string
  rawResponse?: Record<string, unknown> | null
  /** Web Audio 流式试听状态(流式接收中/完成后继续播放)。 */
  liveActive?: boolean
  livePlaying?: boolean
  liveMuted?: boolean
  liveCurrentTime?: number
  liveTotalDuration?: number | null
  error: string
  errorDetail?: PlaygroundErrorDetail | null
}

/** 语音合成请求载荷。 */
export interface PlaygroundTtsRequest {
  params: PlaygroundTtsParams
  input: string
  /** 参考音频本地模式下的原始音频 Blob(由发送器编码为 Data URI)。 */
  refAudioBlob?: Blob | null
  signal: AbortSignal
  /** 流式音频块累计进度回调。 */
  onChunkProgress?: (info: { chunks: number; bytes: number }) => void
  /** 流式音频块实时回调(原始字节与可选采样率/声道元信息)。 */
  onAudioChunk?: (
    info: { bytes: Uint8Array; sampleRate?: number; channels?: number },
  ) => void
}

/** 语音合成响应结果。 */
export interface PlaygroundTtsResult {
  audioUrl: string
  downloadUrl?: string
  downloadMime?: string
  audioSizeBytes?: number
  isManagedBlobUrl?: boolean
  isManagedDownloadUrl?: boolean
  truncated?: boolean
  requestId?: string
  rawResponse?: Record<string, unknown>
}

/** 音色上传参数。 */
export interface PlaygroundVoiceCloneParams {
  model: string
  voiceName: string
  referenceAudioUrl: string | null
  referenceAudioName: string
  referenceText: string
}

/** 音色上传记录卡片。 */
export interface PlaygroundVoiceCloneRecord {
  id: number
  model: string
  voiceName: string
  voiceId?: string
  referenceAudioName: string
  referenceAudioUrl: string
  referenceText: string
  status: 'running' | 'done' | 'error'
  /** 记录创建时间戳(ms),用于多记录时间先后区分。 */
  createdAt?: number
  elapsedSeconds: number
  requestId?: string
  rawResponse?: Record<string, unknown> | null
  error: string
  errorDetail?: PlaygroundErrorDetail | null
}

/** 音色上传请求载荷。 */
export interface PlaygroundVoiceCloneRequest {
  params: PlaygroundVoiceCloneParams
  referenceAudioBlob: Blob
  referenceFileName: string
  signal: AbortSignal
}

/** 音色上传响应结果。 */
export interface PlaygroundVoiceCloneResult {
  voiceId?: string
  voiceName?: string
  requestId?: string
  rawResponse?: Record<string, unknown>
}

/** 语音调试综合发送器契约(覆盖语音识别 / 语音合成 / 音色上传 + 音色管理)。 */
export interface PlaygroundAudioSender {
  transcribe: (request: PlaygroundAsrRequest) => Promise<PlaygroundAsrResult>
  synthesize: (request: PlaygroundTtsRequest) => Promise<PlaygroundTtsResult>
  cloneVoice: (request: PlaygroundVoiceCloneRequest) => Promise<PlaygroundVoiceCloneResult>
  /** 音色管理能力声明(向后兼容旧 mock,缺省按方法是否存在推断)。 */
  voiceCapabilities?: {
    canQueryPresets: boolean
    canDelete: boolean
    sharedPlatformKey?: boolean
  }
  /** 查询音色列表(预置 voices + 当前 Key 已注册自定义音色)。 */
  listVoices?: (params: { model?: string; signal?: AbortSignal }) => Promise<PlaygroundAudioVoicesResult>
  /** 删除当前 Key 已注册的自定义音色。 */
  deleteVoice?: (voiceId: string, signal?: AbortSignal) => Promise<{ success: boolean }>
}

/** 语音调试「查看请求代码」上下文快照输入。 */
export interface PlaygroundAudioCodeContext {
  subMode: PlaygroundAudioSubMode
  asr: PlaygroundAsrParams
  asrFileName?: string
  tts: PlaygroundTtsParams
  ttsInput: string
  voiceClone: PlaygroundVoiceCloneParams
}

/** 代码预览高亮语法类型。 */
export type PlaygroundCodeLanguage = 'bash' | 'python' | 'js' | 'json'

/** 单个调用方式的代码示例项。 */
export interface PlaygroundCodeVariant {
  key: string
  label: string
  /** 高亮语法类别(bash / python / js)。 */
  lang?: PlaygroundCodeLanguage
  /** 对应接口路径(不同协议可不同,如 OpenAI /v1/chat/completions 与 Anthropic /v1/messages)。 */
  endpoint: string
  code: string
}

/** 顶部「查看代码」弹窗所需的当前参数快照(含多种调用方式)。 */
export interface PlaygroundCodeSnapshot {
  mode: PlaygroundMode
  endpoint: string
  /** 默认展示代码(等价于 variants[0].code)。 */
  code: string
  /** 多语言/多协议调用方式列表。 */
  variants: PlaygroundCodeVariant[]
}

// ============================================================
// 向量调试工坊类型 (POST /v1/embeddings)
// ============================================================

/** 编码格式选项:'default' 表示不传 encoding_format(走模型默认)。 */
export type PlaygroundEmbeddingEncodingFormat = 'default' | 'float' | 'base64'

/** 向量调试参数。 */
export interface PlaygroundEmbeddingParams {
  model: string
  encodingFormat: PlaygroundEmbeddingEncodingFormat
  /** 向量维度;null 表示留空不传。 */
  dimensions: number | null
}

/** 向量调试发送器请求载荷。 */
export interface PlaygroundEmbeddingRequest {
  payload: Record<string, unknown>
  signal: AbortSignal
}

/** 单条向量响应项(已解码或回退原始 base64 字符串)。 */
export interface PlaygroundEmbeddingItem {
  index: number
  /** 解码成功或原生 float 响应的数值数组;base64 解码失败时为 null。 */
  values: number[] | null
  /** 原始 base64 字符串(仅响应返回字符串时存在)。 */
  rawBase64?: string
  /** base64 解码失败标记(true 时展示 rawBase64 原始串)。 */
  decodeFailed: boolean
}

/** 向量 / 重排接口 Token 用量(服务端可能省略)。 */
export interface PlaygroundEmbeddingUsage {
  promptTokens?: number
  totalTokens?: number
}

/** 向量调试发送器返回结果。 */
export interface PlaygroundEmbeddingResult {
  model: string
  items: PlaygroundEmbeddingItem[]
  usage?: PlaygroundEmbeddingUsage
  requestId?: string
  rawResponse?: Record<string, unknown>
}

/** 向量调试发送器契约。 */
export type PlaygroundEmbeddingSender = (
  request: PlaygroundEmbeddingRequest,
) => Promise<PlaygroundEmbeddingResult>

/** 向量调试最近一次运行结果(只保留最新一次)。 */
export interface PlaygroundEmbeddingRunState {
  status: 'done' | 'error'
  model: string
  elapsedMs: number
  /** 本次发送的输入文本列表(按 index 对齐展示原文)。 */
  sentInputs: string[]
  items: PlaygroundEmbeddingItem[]
  usage?: PlaygroundEmbeddingUsage
  requestId?: string
  rawResponse?: Record<string, unknown> | null
  error: string
  errorDetail?: PlaygroundErrorDetail | null
}

// ============================================================
// 重排调试工坊类型 (POST /v1/rerank)
// ============================================================

/** 返回文档选项:'default' 表示不传 return_documents(走模型默认)。 */
export type PlaygroundRerankReturnDocs = 'default' | 'true' | 'false'

/** 重排调试参数。 */
export interface PlaygroundRerankParams {
  model: string
  /** 返回前 N 条结果;null 表示留空不传。 */
  topN: number | null
  returnDocuments: PlaygroundRerankReturnDocs
}

/** 重排调试发送器请求载荷。 */
export interface PlaygroundRerankRequest {
  payload: Record<string, unknown>
  signal: AbortSignal
}

/** 单条重排结果项(已按 relevanceScore 降序排列)。 */
export interface PlaygroundRerankItem {
  index: number
  relevanceScore: number
  /** 服务端返回的文档文本(未返回时前端按 index 回退输入原文)。 */
  documentText?: string
}

/** 重排接口 Token 用量(服务端可能省略)。 */
export type PlaygroundRerankUsage = PlaygroundEmbeddingUsage

/** 重排调试发送器返回结果。 */
export interface PlaygroundRerankResult {
  model: string
  results: PlaygroundRerankItem[]
  usage?: PlaygroundRerankUsage
  requestId?: string
  rawResponse?: Record<string, unknown>
}

/** 重排调试发送器契约。 */
export type PlaygroundRerankSender = (
  request: PlaygroundRerankRequest,
) => Promise<PlaygroundRerankResult>

/** 重排调试最近一次运行结果(只保留最新一次)。 */
export interface PlaygroundRerankRunState {
  status: 'done' | 'error'
  model: string
  elapsedMs: number
  query: string
  /** 本次发送的候选文档列表(无 document 字段时按 index 取原文)。 */
  sentDocuments: string[]
  results: PlaygroundRerankItem[]
  usage?: PlaygroundRerankUsage
  requestId?: string
  rawResponse?: Record<string, unknown> | null
  error: string
  errorDetail?: PlaygroundErrorDetail | null
}
