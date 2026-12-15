import {
  base64ToBytes,
  buildOpenAIHttpError,
  concatByteChunks,
  consumeSseResponse,
  createPlaygroundEndpointResolver,
  readResponseRequestId,
  toMultipartFormData,
  type OpenAIGatewayErrorBody,
  type PlaygroundClientOptions,
} from './shared/media-utils'
import type {
  PlaygroundAsrResult,
  PlaygroundAsrSegment,
  PlaygroundAudioOutputFormat,
  PlaygroundAudioSender,
  PlaygroundAudioVoicesResult,
  PlaygroundTtsResult,
  PlaygroundUploadedVoice,
  PlaygroundVoiceCloneResult,
  PlaygroundVoiceDesignResult,
} from './types'

export interface CreateAudioSenderOptions extends PlaygroundClientOptions {
  /** 管理端经 BFF 转发:仅支持 GET/POST、不转发查询参数且不支持删除音色。 */
  forwardedProxy?: boolean
}

class AudioGatewayError extends Error {
  readonly error: OpenAIGatewayErrorBody
  readonly requestID?: string

  constructor(body: OpenAIGatewayErrorBody, fallback: string, requestId?: string) {
    super(typeof body.message === 'string' && body.message !== '' ? body.message : fallback)
    this.error = body
    this.requestID = requestId
  }
}

interface RawAsrSegmentPayload {
  id?: number
  start?: number
  end?: number
  text?: string
}

interface RawAsrApiResponse {
  text?: string
  language?: string
  duration?: number
  usage?: { seconds?: number; [key: string]: unknown }
  segments?: RawAsrSegmentPayload[]
  error?: OpenAIGatewayErrorBody
  [key: string]: unknown
}

interface RawAudioMediaJsonResponse {
  id?: string
  voice_id?: string
  voice?: string
  name?: string
  url?: string
  audio_url?: string
  preview_audio_url?: string
  audio?: string
  b64_json?: string
  b64_audio?: string
  request_id?: string
  data?: Array<{
    url?: string
    audio_url?: string
    b64_json?: string
    audio?: string
    voice_id?: string
    [key: string]: unknown
  }>
  error?: OpenAIGatewayErrorBody
  [key: string]: unknown
}

interface RawVoiceRegisterResponse {
  id?: string
  voice_id?: string
  name?: string
  error?: OpenAIGatewayErrorBody
  [key: string]: unknown
}

const AUDIO_MIME_BY_FORMAT: Record<PlaygroundAudioOutputFormat, string> = {
  mp3: 'audio/mpeg',
  wav: 'audio/wav',
  opus: 'audio/opus',
  aac: 'audio/aac',
  flac: 'audio/flac',
}

/** 将任意错误载荷归一化为标准网关错误体。 */
function toGatewayErrorBody(raw: unknown, fallback: string): OpenAIGatewayErrorBody {
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
    const record = raw as Record<string, unknown>
    return {
      ...record,
      message: typeof record.message === 'string' && record.message ? record.message : fallback,
    }
  }
  if (typeof raw === 'string' && raw.trim()) return { message: raw.trim() }
  return { message: fallback }
}

/** 脱敏 JSON 中的超长 base64 音频字段，供 JSON 检视器流畅渲染。 */
function sanitizeAudioJsonPayload(
  payload: Record<string, unknown>,
  requestId?: string,
): Record<string, unknown> {
  const sanitizeValue = (value: unknown): unknown => {
    if (typeof value === 'string' && value.length > 160 && /^[A-Za-z0-9+/=_-]+$/.test(value.slice(0, 80))) {
      const kb = Math.max(1, Math.round((value.length * 3) / 4 / 1024))
      return `<base64 audio omitted: ~${kb} KB>`
    }
    if (Array.isArray(value)) return value.map(sanitizeValue)
    if (value && typeof value === 'object') {
      const out: Record<string, unknown> = {}
      for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
        out[key] = sanitizeValue(item)
      }
      return out
    }
    return value
  }
  const cleaned = sanitizeValue(payload) as Record<string, unknown>
  return {
    ...(requestId && !cleaned.request_id ? { request_id: requestId } : {}),
    ...cleaned,
  }
}

/** 规范化音色名称:去除首尾空白并转小写;为空时按前缀自动生成唯一合法名称。 */
function normalizeVoiceName(raw: string | undefined, prefix: 'design' | 'clone'): string {
  const normalized = (raw ?? '').trim().toLowerCase()
  if (normalized) return normalized.slice(0, 255)
  return `${prefix}-${Date.now()}`.slice(0, 255)
}

/** 规范化二进制音频或 JSON 媒体响应(兼容标准 OpenAI binary stream 与网关 JSON 包装)。 */
async function parseAudioMediaResponse(
  response: Response,
  format: PlaygroundAudioOutputFormat,
  fallbackError: string,
): Promise<{
  audioUrl: string
  audioSizeBytes?: number
  isManagedBlobUrl: boolean
  voiceId?: string
  voiceName?: string
  requestId?: string
  rawResponse: Record<string, unknown>
}> {
  const headerRequestId = readResponseRequestId(response)
  const headerVoiceId =
    response.headers?.get('x-voice-id') ?? response.headers?.get('voice-id') ?? undefined
  const contentType = (response.headers?.get('content-type') ?? '').toLowerCase()

  if (contentType.includes('application/json')) {
    const parsed = (await response.json()) as RawAudioMediaJsonResponse
    if (parsed.error) {
      throw new AudioGatewayError(parsed.error, fallbackError, headerRequestId)
    }
    const requestId =
      headerRequestId ||
      (typeof parsed.request_id === 'string' && parsed.request_id ? parsed.request_id : undefined)
    const firstData = Array.isArray(parsed.data) ? parsed.data[0] : undefined
    const voiceId =
      parsed.voice_id ||
      parsed.id ||
      parsed.voice ||
      firstData?.voice_id ||
      headerVoiceId ||
      undefined
    const voiceName = typeof parsed.name === 'string' && parsed.name ? parsed.name : undefined

    const directUrl =
      parsed.preview_audio_url ||
      parsed.audio_url ||
      parsed.url ||
      firstData?.audio_url ||
      firstData?.url
    const base64Audio = parsed.b64_audio || parsed.b64_json || parsed.audio || firstData?.b64_json || firstData?.audio

    let audioUrl = ''
    let audioSizeBytes: number | undefined
    if (typeof directUrl === 'string' && directUrl.trim() !== '') {
      audioUrl = directUrl.trim()
    } else if (typeof base64Audio === 'string' && base64Audio.trim() !== '') {
      const mime = AUDIO_MIME_BY_FORMAT[format] ?? 'audio/mpeg'
      audioUrl = base64Audio.startsWith('data:')
        ? base64Audio
        : `data:${mime};base64,${base64Audio}`
      audioSizeBytes = Math.round((base64Audio.length * 3) / 4)
    }

    return {
      audioUrl,
      audioSizeBytes,
      isManagedBlobUrl: false,
      voiceId,
      voiceName,
      requestId,
      rawResponse: sanitizeAudioJsonPayload(parsed, requestId),
    }
  }

  const blob = await response.blob()
  if (blob.size === 0) {
    throw new Error('服务端返回空音频数据')
  }
  const mime = blob.type || AUDIO_MIME_BY_FORMAT[format] || 'audio/mpeg'
  const typedBlob = blob.type ? blob : new Blob([blob], { type: mime })
  const audioUrl =
    typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function'
      ? URL.createObjectURL(typedBlob)
      : ''
  if (!audioUrl) {
    throw new Error('当前环境不支持创建音频播放地址')
  }

  return {
    audioUrl,
    audioSizeBytes: typedBlob.size,
    isManagedBlobUrl: true,
    voiceId: headerVoiceId || undefined,
    requestId: headerRequestId,
    rawResponse: {
      ...(headerRequestId ? { request_id: headerRequestId } : {}),
      ...(headerVoiceId ? { voice_id: headerVoiceId } : {}),
      content_type: mime,
      format,
      size_bytes: typedBlob.size,
    },
  }
}

/** 解析 ASR 分段时间戳数组。 */
function normalizeAsrSegments(raw: RawAsrSegmentPayload[] | undefined): PlaygroundAsrSegment[] {
  if (!Array.isArray(raw)) return []
  const result: PlaygroundAsrSegment[] = []
  for (const item of raw) {
    if (!item || typeof item.text !== 'string') continue
    const start = typeof item.start === 'number' && Number.isFinite(item.start) ? item.start : 0
    const end = typeof item.end === 'number' && Number.isFinite(item.end) ? item.end : start
    result.push({
      ...(typeof item.id === 'number' ? { id: item.id } : {}),
      start,
      end,
      text: item.text.trim(),
    })
  }
  return result
}

/** 解析 SSE 流式转写/翻译响应(兼容 choices delta 与 transcript 事件并防镜像重复拼接)。 */
async function parseAsrSseResponse(
  response: Response,
  requestId: string | undefined,
  callbacks: {
    onDelta?: (delta: string, fullText: string) => void
    onSegment?: (segment: PlaygroundAsrSegment) => void
  },
): Promise<PlaygroundAsrResult> {
  let accumulated = ''
  let finalDoneText: string | undefined
  let firstDeltaSource: 'choices' | 'transcript' | null = null
  let language: string | undefined
  let usageSeconds: number | undefined
  let plainDuration: number | undefined
  let eventCount = 0
  const segments: PlaygroundAsrSegment[] = []

  await consumeSseResponse(response, (frame) => {
    const rawData = frame.data.trim()
    if (!rawData) return
    if (rawData === '[DONE]') return false

    let payload: Record<string, unknown>
    try {
      payload = JSON.parse(rawData) as Record<string, unknown>
    } catch {
      if (frame.event === 'error') {
        throw new AudioGatewayError({ message: rawData }, '语音识别失败', requestId)
      }
      return
    }

    if (frame.event === 'error') {
      throw new AudioGatewayError(
        toGatewayErrorBody(payload.error ?? payload, '语音识别失败'),
        '语音识别失败',
        requestId,
      )
    }
    if (payload.error) {
      throw new AudioGatewayError(
        toGatewayErrorBody(payload.error, '语音识别失败'),
        '语音识别失败',
        requestId,
      )
    }

    eventCount += 1
    if (typeof payload.language === 'string' && payload.language) language = payload.language

    if (Array.isArray(payload.choices)) {
      for (const choice of payload.choices) {
        if (!choice || typeof choice !== 'object') continue
        const delta = (choice as Record<string, unknown>).delta
        if (!delta || typeof delta !== 'object') continue
        const content = (delta as Record<string, unknown>).content
        if (typeof content === 'string' && content !== '') {
          if (firstDeltaSource === null) firstDeltaSource = 'choices'
          if (firstDeltaSource === 'choices') {
            accumulated += content
            callbacks.onDelta?.(content, accumulated)
          }
        }
      }
    }

    const type = typeof payload.type === 'string' ? payload.type : ''
    if (type === 'transcript.text.delta') {
      const delta = typeof payload.delta === 'string' ? payload.delta : ''
      if (delta) {
        if (firstDeltaSource === null) firstDeltaSource = 'transcript'
        if (firstDeltaSource === 'transcript') {
          accumulated += delta
          callbacks.onDelta?.(delta, accumulated)
        }
      }
    } else if (type === 'transcript.text.segment') {
      const rawSegment =
        payload.segment && typeof payload.segment === 'object'
          ? (payload.segment as Record<string, unknown>)
          : payload
      const text = typeof rawSegment.text === 'string' ? rawSegment.text.trim() : ''
      if (text) {
        const start =
          typeof rawSegment.start === 'number' && Number.isFinite(rawSegment.start)
            ? rawSegment.start
            : 0
        const end =
          typeof rawSegment.end === 'number' && Number.isFinite(rawSegment.end)
            ? rawSegment.end
            : start
        const segment: PlaygroundAsrSegment = {
          ...(typeof rawSegment.id === 'number' ? { id: rawSegment.id } : {}),
          start,
          end,
          text,
        }
        segments.push(segment)
        callbacks.onSegment?.(segment)
      }
    } else if (type === 'transcript.text.done') {
      if (typeof payload.text === 'string') finalDoneText = payload.text
      if (Array.isArray(payload.segments)) {
        const doneSegments = normalizeAsrSegments(payload.segments as RawAsrSegmentPayload[])
        if (doneSegments.length > 0) {
          segments.splice(0, segments.length, ...doneSegments)
        }
      }
    }

    if (typeof payload.duration === 'number' && Number.isFinite(payload.duration)) {
      plainDuration = payload.duration
    }
    if (payload.usage && typeof payload.usage === 'object') {
      const seconds = (payload.usage as Record<string, unknown>).seconds
      if (typeof seconds === 'number' && Number.isFinite(seconds)) usageSeconds = seconds
    }
    return
  })

  const text = finalDoneText !== undefined ? finalDoneText : accumulated
  const durationSeconds = usageSeconds ?? plainDuration
  return {
    text,
    ...(language ? { language } : {}),
    ...(durationSeconds !== undefined ? { durationSeconds } : {}),
    ...(usageSeconds !== undefined ? { usageSeconds } : {}),
    segments,
    ...(requestId ? { requestId } : {}),
    rawResponse: {
      ...(requestId ? { request_id: requestId } : {}),
      stream: true,
      text,
      ...(language ? { language } : {}),
      ...(durationSeconds !== undefined ? { duration: durationSeconds } : {}),
      ...(usageSeconds !== undefined ? { usage: { seconds: usageSeconds } } : {}),
      ...(segments.length > 0 ? { segments } : {}),
      events: eventCount,
    },
  }
}

/** 解析 SSE 流式语音合成响应(speech.audio.delta / speech.audio.done)。 */
async function parseTtsSseResponse(
  response: Response,
  format: PlaygroundAudioOutputFormat,
  requestId: string | undefined,
  onChunkProgress?: (info: { chunks: number; bytes: number }) => void,
): Promise<PlaygroundTtsResult> {
  const chunks: Uint8Array[] = []
  let totalBytes = 0
  let chunkCount = 0
  let usage: Record<string, unknown> | undefined

  const appendBase64 = (base64: string) => {
    if (!base64) return
    const bytes = base64ToBytes(base64)
    if (bytes.length === 0) return
    chunks.push(bytes)
    totalBytes += bytes.length
    chunkCount += 1
    onChunkProgress?.({ chunks: chunkCount, bytes: totalBytes })
  }

  await consumeSseResponse(response, (frame) => {
    const rawData = frame.data.trim()
    if (!rawData) return
    if (rawData === '[DONE]') return false

    let payload: Record<string, unknown>
    try {
      payload = JSON.parse(rawData) as Record<string, unknown>
    } catch {
      if (frame.event === 'error') {
        throw new AudioGatewayError({ message: rawData }, '语音合成失败', requestId)
      }
      return
    }

    if (frame.event === 'error') {
      throw new AudioGatewayError(
        toGatewayErrorBody(payload.error ?? payload, '语音合成失败'),
        '语音合成失败',
        requestId,
      )
    }
    if (payload.error) {
      throw new AudioGatewayError(
        toGatewayErrorBody(payload.error, '语音合成失败'),
        '语音合成失败',
        requestId,
      )
    }

    const type = typeof payload.type === 'string' ? payload.type : ''
    if (type === 'speech.audio.delta') {
      const audio = typeof payload.audio === 'string' ? payload.audio : ''
      const delta = typeof payload.delta === 'string' ? payload.delta : ''
      appendBase64(audio || delta)
    } else if (type === 'speech.audio.done') {
      if (payload.usage && typeof payload.usage === 'object') {
        usage = payload.usage as Record<string, unknown>
      }
      const audio = typeof payload.audio === 'string' ? payload.audio : ''
      if (audio) appendBase64(audio)
    } else if (typeof payload.audio === 'string' && payload.audio) {
      appendBase64(payload.audio)
    }
    return
  })

  if (chunkCount === 0 || totalBytes === 0) {
    throw new Error('模型未返回有效音频数据')
  }
  const merged = concatByteChunks(chunks)
  const mime = AUDIO_MIME_BY_FORMAT[format] ?? 'audio/mpeg'
  const blob = new Blob([merged as unknown as BlobPart], { type: mime })
  const audioUrl =
    typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function'
      ? URL.createObjectURL(blob)
      : ''
  if (!audioUrl) {
    throw new Error('当前环境不支持创建音频播放地址')
  }

  return {
    audioUrl,
    audioSizeBytes: blob.size,
    isManagedBlobUrl: true,
    ...(requestId ? { requestId } : {}),
    rawResponse: {
      ...(requestId ? { request_id: requestId } : {}),
      stream_format: 'sse',
      content_type: mime,
      format,
      chunks: chunkCount,
      size_bytes: blob.size,
      ...(usage ? { usage } : {}),
    },
  }
}

/** 构造带正确扩展名和 MIME 类型的音频 File 对象(便于后端按文件名识别编码格式)。 */
function toAudioUploadFile(blob: Blob, fileName: string): File {
  if (blob instanceof File && blob.name === fileName) return blob
  const safeName = fileName.trim() || 'recording.webm'
  const mime = blob.type || 'audio/webm'
  return new File([blob], safeName, { type: mime })
}

/**
 * 创建语音调试发送器(原生 fetch,零额外 SDK 依赖):
 * - 语音转写/翻译:POST /v1/audio/transcriptions 或 /v1/audio/translations (multipart/form-data + SSE)
 * - 语音合成:POST /v1/audio/speech (JSON -> binary audio / JSON / SSE)
 * - 音色注册:POST /v1/audio/voices (文字设计 JSON type=prompt / 样本复刻 multipart audio_sample)
 * - 音色管理:GET /v1/audio/voices (可选 model 查询预置音色)、DELETE /v1/audio/voices/{id}
 */
export function createAudioSender(options: CreateAudioSenderOptions): PlaygroundAudioSender {
  const resolveEndpoint = createPlaygroundEndpointResolver(options)
  const forwardedProxy = options.forwardedProxy === true

  async function postRaw(
    path: string,
    body: Record<string, unknown> | FormData,
    signal: AbortSignal,
  ): Promise<Response> {
    const { baseURL, authorization } = resolveEndpoint()
    const isFormData = typeof FormData !== 'undefined' && body instanceof FormData
    const headers: Record<string, string> = {
      Authorization: authorization,
    }
    if (!isFormData) {
      headers['Content-Type'] = 'application/json'
    }

    let response: Response
    try {
      response = await fetch(`${baseURL}${path}`, {
        method: 'POST',
        headers,
        body: isFormData ? body : JSON.stringify(body),
        signal,
      })
    } catch (error) {
      if (signal.aborted) throw error
      throw new Error('Connection error.', { cause: error })
    }
    if (!response.ok) {
      throw await buildOpenAIHttpError(response)
    }
    return response
  }

  async function requestPreviewSpeech(
    body: Record<string, unknown>,
    responseFormat: PlaygroundAudioOutputFormat,
    signal: AbortSignal,
  ): Promise<{
    audioUrl: string
    audioSizeBytes?: number
    isManagedBlobUrl: boolean
    requestId?: string
    rawResponse: Record<string, unknown>
  }> {
    const previewResponse = await postRaw('/audio/speech', body, signal)
    const media = await parseAudioMediaResponse(previewResponse, responseFormat, '试听合成失败')
    if (!media.audioUrl) {
      throw new Error('模型未返回有效音频数据')
    }
    return media
  }

  const voiceCapabilities = forwardedProxy
    ? { canQueryPresets: false, canDelete: false }
    : { canQueryPresets: true, canDelete: true }

  return {
    voiceCapabilities,

    async transcribe({
      params,
      audioFile,
      fileName,
      signal,
      onDelta,
      onSegment,
    }): Promise<PlaygroundAsrResult> {
      const uploadFile = toAudioUploadFile(audioFile, fileName)
      const isTranslate = params.task === 'translate'
      const form = toMultipartFormData({
        file: uploadFile,
        model: params.model,
        response_format: params.responseFormat,
        ...(params.temperature > 0 ? { temperature: params.temperature } : {}),
        ...(params.prompt.trim() ? { prompt: params.prompt.trim() } : {}),
        ...(params.stream ? { stream: 'true' } : {}),
      })
      if (!isTranslate) {
        if (params.language && params.language !== 'auto') {
          form.append('language', params.language)
        }
        if (params.responseFormat === 'verbose_json' && params.timestamps) {
          form.append('timestamp_granularities[]', 'segment')
        }
      }

      const path = isTranslate ? '/audio/translations' : '/audio/transcriptions'
      const response = await postRaw(path, form, signal)
      const requestId = readResponseRequestId(response)
      const contentType = (response.headers?.get('content-type') ?? '').toLowerCase()

      if (contentType.includes('text/event-stream')) {
        return await parseAsrSseResponse(response, requestId, { onDelta, onSegment })
      }

      if (contentType.includes('application/json')) {
        const data = (await response.json()) as RawAsrApiResponse | null
        if (!data || typeof data !== 'object') {
          throw new Error('服务端返回无效转写结果：缺少 text 字段')
        }
        if (data.error) {
          throw new AudioGatewayError(data.error, '语音识别失败', requestId)
        }
        if (typeof data.text !== 'string') {
          throw new Error('服务端返回无效转写结果：缺少 text 字段')
        }
        const usageSeconds =
          data.usage && typeof data.usage.seconds === 'number' && Number.isFinite(data.usage.seconds)
            ? data.usage.seconds
            : undefined
        const durationSeconds =
          typeof data.duration === 'number' && Number.isFinite(data.duration)
            ? data.duration
            : usageSeconds
        return {
          text: data.text,
          ...(typeof data.language === 'string' ? { language: data.language } : {}),
          ...(durationSeconds !== undefined ? { durationSeconds } : {}),
          ...(usageSeconds !== undefined ? { usageSeconds } : {}),
          segments: normalizeAsrSegments(data.segments),
          ...(requestId ? { requestId } : {}),
          rawResponse: {
            ...(requestId ? { request_id: requestId } : {}),
            ...data,
          },
        }
      }

      const plainText = await response.text()
      return {
        text: plainText,
        segments: [],
        ...(requestId ? { requestId } : {}),
        rawResponse: {
          ...(requestId ? { request_id: requestId } : {}),
          format: params.responseFormat,
          text: plainText,
        },
      }
    },

    async synthesize({ params, input, signal, onChunkProgress }): Promise<PlaygroundTtsResult> {
      const voice = typeof params.voice === 'string' ? params.voice.trim() : ''
      const streamFormat = params.streamFormat ?? 'none'
      const body: Record<string, unknown> = {
        model: params.model,
        input,
        response_format: params.responseFormat,
        speed: params.speed,
        ...(voice ? { voice } : {}),
        ...(params.instructions.trim() ? { instructions: params.instructions.trim() } : {}),
        ...(streamFormat === 'audio' || streamFormat === 'sse' ? { stream_format: streamFormat } : {}),
      }
      const response = await postRaw('/audio/speech', body, signal)
      const contentType = (response.headers?.get('content-type') ?? '').toLowerCase()
      if (contentType.includes('text/event-stream')) {
        return await parseTtsSseResponse(
          response,
          params.responseFormat,
          readResponseRequestId(response),
          onChunkProgress,
        )
      }
      const media = await parseAudioMediaResponse(response, params.responseFormat, '语音合成失败')
      if (!media.audioUrl) {
        throw new Error('模型未返回有效音频数据')
      }
      return {
        audioUrl: media.audioUrl,
        audioSizeBytes: media.audioSizeBytes,
        isManagedBlobUrl: media.isManagedBlobUrl,
        ...(media.requestId ? { requestId: media.requestId } : {}),
        rawResponse: media.rawResponse,
      }
    },

    async designVoice({ params, signal }): Promise<PlaygroundVoiceDesignResult> {
      const previewText = params.previewText.trim()
      const name = normalizeVoiceName(params.voiceName, 'design')
      const body: Record<string, unknown> = {
        model: params.model,
        name,
        type: 'prompt',
        prompt: params.voiceDescription.trim(),
      }
      const response = await postRaw('/audio/voices', body, signal)
      const registerRequestId = readResponseRequestId(response)
      const registerData = (await response.json()) as RawVoiceRegisterResponse
      if (registerData.error) {
        throw new AudioGatewayError(registerData.error, '音色设计失败', registerRequestId)
      }
      const voiceId =
        typeof registerData.id === 'string' && registerData.id
          ? registerData.id
          : typeof registerData.voice_id === 'string' && registerData.voice_id
            ? registerData.voice_id
            : ''
      if (!voiceId) {
        throw new Error('服务端未返回音色标识')
      }
      const voiceName =
        typeof registerData.name === 'string' && registerData.name ? registerData.name : name
      const rawResponse: Record<string, unknown> = {
        register: sanitizeAudioJsonPayload(registerData as Record<string, unknown>, registerRequestId),
      }

      let audioUrl = ''
      let audioSizeBytes: number | undefined
      let isManagedBlobUrl = false
      let requestId: string | undefined = registerRequestId
      let previewError: string | undefined

      if (previewText) {
        try {
          const media = await requestPreviewSpeech(
            {
              model: params.model,
              input: previewText,
              voice: voiceId,
              response_format: params.responseFormat,
              speed: params.speed,
            },
            params.responseFormat,
            signal,
          )
          audioUrl = media.audioUrl
          audioSizeBytes = media.audioSizeBytes
          isManagedBlobUrl = media.isManagedBlobUrl
          requestId = media.requestId ?? registerRequestId
          rawResponse.preview = media.rawResponse
        } catch (error) {
          if (signal.aborted) throw error
          previewError = error instanceof Error && error.message ? error.message : '试听合成失败'
          rawResponse.preview_error = previewError
        }
      }

      return {
        voiceId,
        voiceName,
        audioUrl,
        audioSizeBytes,
        isManagedBlobUrl,
        ...(requestId ? { requestId } : {}),
        rawResponse,
        ...(previewError ? { previewError } : {}),
      }
    },

    async cloneVoice({
      params,
      referenceAudioBlob,
      referenceFileName,
      signal,
    }): Promise<PlaygroundVoiceCloneResult> {
      const uploadFile = toAudioUploadFile(referenceAudioBlob, referenceFileName)
      const previewText = params.previewText.trim()
      const name = normalizeVoiceName(params.voiceName, 'clone')
      const form = toMultipartFormData({
        model: params.model,
        name,
        audio_sample: uploadFile,
        ...(params.referenceText.trim() ? { reference_text: params.referenceText.trim() } : {}),
      })
      const response = await postRaw('/audio/voices', form, signal)
      const registerRequestId = readResponseRequestId(response)
      const registerData = (await response.json()) as RawVoiceRegisterResponse
      if (registerData.error) {
        throw new AudioGatewayError(registerData.error, '音色复刻失败', registerRequestId)
      }
      const voiceId =
        typeof registerData.id === 'string' && registerData.id
          ? registerData.id
          : typeof registerData.voice_id === 'string' && registerData.voice_id
            ? registerData.voice_id
            : ''
      if (!voiceId) {
        throw new Error('服务端未返回音色标识')
      }
      const voiceName =
        typeof registerData.name === 'string' && registerData.name ? registerData.name : name
      const rawResponse: Record<string, unknown> = {
        register: sanitizeAudioJsonPayload(registerData as Record<string, unknown>, registerRequestId),
      }

      let audioUrl = ''
      let audioSizeBytes: number | undefined
      let isManagedBlobUrl = false
      let requestId: string | undefined = registerRequestId
      let previewError: string | undefined

      if (previewText) {
        try {
          const media = await requestPreviewSpeech(
            {
              model: params.model,
              input: previewText,
              voice: voiceId,
              response_format: params.responseFormat,
            },
            params.responseFormat,
            signal,
          )
          audioUrl = media.audioUrl
          audioSizeBytes = media.audioSizeBytes
          isManagedBlobUrl = media.isManagedBlobUrl
          requestId = media.requestId ?? registerRequestId
          rawResponse.preview = media.rawResponse
        } catch (error) {
          if (signal.aborted) throw error
          previewError = error instanceof Error && error.message ? error.message : '试听合成失败'
          rawResponse.preview_error = previewError
        }
      }

      return {
        voiceId,
        voiceName,
        audioUrl,
        audioSizeBytes,
        isManagedBlobUrl,
        ...(requestId ? { requestId } : {}),
        rawResponse,
        ...(previewError ? { previewError } : {}),
      }
    },

    async listVoices({ model, signal } = {}): Promise<PlaygroundAudioVoicesResult> {
      const { baseURL, authorization } = resolveEndpoint()
      const trimmedModel = typeof model === 'string' ? model.trim() : ''
      const useModelQuery = !forwardedProxy && trimmedModel !== ''
      const url = useModelQuery
        ? `${baseURL}/audio/voices?model=${encodeURIComponent(trimmedModel)}`
        : `${baseURL}/audio/voices`

      let response: Response
      try {
        response = await fetch(url, {
          method: 'GET',
          headers: {
            Accept: 'application/json',
            Authorization: authorization,
          },
          signal,
        })
      } catch (error) {
        if (signal?.aborted) throw error
        throw new Error('Connection error.', { cause: error })
      }
      if (!response.ok) {
        throw await buildOpenAIHttpError(response)
      }
      const parsed = (await response.json()) as Record<string, unknown>
      const body =
        parsed.data && typeof parsed.data === 'object' && !Array.isArray(parsed.data)
          ? (parsed.data as Record<string, unknown>)
          : parsed
      const voices = Array.isArray(body.voices)
        ? body.voices.filter((item): item is string => typeof item === 'string' && item !== '')
        : []
      const uploadedVoices: PlaygroundUploadedVoice[] = []
      if (Array.isArray(body.uploaded_voices)) {
        for (const item of body.uploaded_voices) {
          if (!item || typeof item !== 'object') continue
          const record = item as Record<string, unknown>
          const id = typeof record.id === 'string' ? record.id : ''
          const name = typeof record.name === 'string' ? record.name : ''
          if (!id || !name) continue
          uploadedVoices.push({
            id,
            name,
            ...(typeof record.created_at === 'string' && record.created_at
              ? { createdAt: record.created_at }
              : {}),
          })
        }
      }
      return { voices, uploadedVoices }
    },

    async deleteVoice(voiceId: string, signal?: AbortSignal): Promise<{ success: boolean }> {
      if (forwardedProxy) {
        throw new Error('管理端转发不支持删除音色，请使用 API Key 直连网关')
      }
      const { baseURL, authorization } = resolveEndpoint()
      const id = voiceId.trim()
      if (!id) throw new Error('请提供要删除的音色 ID')
      let response: Response
      try {
        response = await fetch(`${baseURL}/audio/voices/${encodeURIComponent(id)}`, {
          method: 'DELETE',
          headers: { Authorization: authorization },
          signal,
        })
      } catch (error) {
        if (signal?.aborted) throw error
        throw new Error('Connection error.', { cause: error })
      }
      if (!response.ok) {
        throw await buildOpenAIHttpError(response)
      }
      if (response.status === 204) return { success: true }
      const text = await response.text().catch(() => '')
      if (!text.trim()) return { success: true }
      try {
        const data = JSON.parse(text) as { success?: unknown; error?: OpenAIGatewayErrorBody }
        if (data.error) {
          throw new AudioGatewayError(data.error, '删除音色失败', readResponseRequestId(response))
        }
        return { success: typeof data.success === 'boolean' ? data.success : true }
      } catch (error) {
        if (error instanceof AudioGatewayError) throw error
        return { success: true }
      }
    },
  }
}
