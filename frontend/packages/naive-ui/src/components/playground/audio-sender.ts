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
import {
  buildTtsRequestPayload,
  inferAudioMimeFromName,
  normalizeVoiceUploadName,
  resolveEffectiveTtsFormat,
  resolveEffectiveTtsSpeed,
  type PlaygroundAudioOutputFormat,
} from './shared/tts-payload'
import { fixWavHeaderSizes, wrapPcmAsWav } from './audio/tts-stream'
import type {
  PlaygroundAsrResult,
  PlaygroundAsrSegment,
  PlaygroundAudioSender,
  PlaygroundAudioVoicesResult,
  PlaygroundTtsResult,
  PlaygroundTtsStreamFormat,
  PlaygroundUploadedVoice,
  PlaygroundVoiceCloneResult,
} from './types'

export interface CreateAudioSenderOptions extends PlaygroundClientOptions {
  /** 管理端经 BFF 转发使用共享平台 Key(支持 ?model= 查询与 DELETE 删除音色)。 */
  sharedPlatformKey?: boolean
}

export class AudioGatewayError extends Error {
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
    b64_audio?: string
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
  data?: RawVoiceRegisterResponse | Record<string, unknown>
  [key: string]: unknown
}

const AUDIO_MIME_BY_FORMAT: Record<PlaygroundAudioOutputFormat, string> = {
  mp3: 'audio/mpeg',
  wav: 'audio/wav',
  pcm: 'audio/pcm',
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
    if (
      typeof value === 'string' &&
      value.length > 160 &&
      /^[A-Za-z0-9+/=_-]+$/.test(value.slice(0, 80))
    ) {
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

/** 构造带正确扩展名和 MIME 类型的音频 File 对象(便于后端按文件名识别编码格式)。 */
function toAudioUploadFile(blob: Blob, fileName: string): File {
  const fallbackName = blob instanceof File && blob.name ? blob.name : ''
  const safeName = fileName.trim() || fallbackName || 'reference.wav'
  const mime = inferAudioMimeFromName(safeName, blob.type)
  if (blob instanceof File && blob.name === safeName && blob.type === mime) return blob
  return new File([blob], safeName, { type: mime })
}

/** 读取 Blob 为 Base64(优先 FileReader;无 FileReader 环境回退 arrayBuffer)。 */
function readBlobAsBase64(blob: Blob): Promise<string> {
  if (typeof FileReader !== 'undefined') {
    return new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => {
        if (typeof reader.result === 'string') {
          const comma = reader.result.indexOf(',')
          resolve(comma >= 0 ? reader.result.slice(comma + 1) : reader.result)
        } else {
          reject(new Error('读取音频数据失败'))
        }
      }
      reader.onerror = () => reject(reader.error ?? new Error('读取音频数据失败'))
      reader.readAsDataURL(blob)
    })
  }
  return blob.arrayBuffer().then((buffer) => {
    const bytes = new Uint8Array(buffer)
    let binary = ''
    const step = 0x8000
    for (let i = 0; i < bytes.length; i += step) {
      binary += String.fromCharCode(...bytes.subarray(i, i + step))
    }
    return btoa(binary)
  })
}

/** 将本地参考音频 Blob 编码为完整 data:<mime>;base64,<content>。 */
async function blobToAudioDataUri(blob: Blob, fileName: string): Promise<string> {
  const mime = inferAudioMimeFromName(
    fileName || (blob instanceof File ? blob.name : ''),
    blob.type,
  )
  const base64 = await readBlobAsBase64(blob)
  return `data:${mime};base64,${base64}`
}

function createBlobObjectUrl(bytes: Uint8Array, mime: string): string {
  const blob = new Blob([bytes as unknown as BlobPart], { type: mime })
  const url =
    typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function'
      ? URL.createObjectURL(blob)
      : ''
  if (!url) throw new Error('当前环境不支持创建音频播放地址')
  return url
}

interface FinalizeAudioBinaryOptions {
  format: PlaygroundAudioOutputFormat
  streamFormat: PlaygroundTtsStreamFormat
  speed: number
  sampleRate: number
  channels: number
  mimeHint?: string
  chunks?: number
  truncated?: boolean
  usage?: Record<string, unknown>
  requestId?: string
}

/** 统一落盘二进制音频并生成试听/下载对象 URL 与元数据 rawResponse。 */
function finalizeAudioBinary(
  rawBytes: Uint8Array,
  options: FinalizeAudioBinaryOptions,
): PlaygroundTtsResult {
  const { format, streamFormat, speed, sampleRate, channels, truncated } = options
  let audioUrl = ''
  let downloadUrl: string | undefined
  let downloadMime: string | undefined
  let isManagedDownloadUrl = false
  let audioSizeBytes = rawBytes.length

  if (format === 'wav') {
    const fixed = fixWavHeaderSizes(rawBytes)
    audioUrl = createBlobObjectUrl(fixed, 'audio/wav')
    audioSizeBytes = fixed.length
  } else if (format === 'pcm') {
    const playWav = wrapPcmAsWav(rawBytes, sampleRate, channels)
    audioUrl = createBlobObjectUrl(playWav, 'audio/wav')
    downloadUrl = createBlobObjectUrl(rawBytes, 'audio/pcm')
    downloadMime = 'audio/pcm'
    isManagedDownloadUrl = true
    audioSizeBytes = rawBytes.length
  } else {
    const mime =
      options.mimeHint && options.mimeHint.startsWith('audio/')
        ? options.mimeHint
        : AUDIO_MIME_BY_FORMAT[format] ?? 'audio/mpeg'
    audioUrl = createBlobObjectUrl(rawBytes, mime)
    audioSizeBytes = rawBytes.length
  }

  const contentType = AUDIO_MIME_BY_FORMAT[format] ?? 'audio/mpeg'
  const rawResponse: Record<string, unknown> = {
    ...(options.requestId ? { request_id: options.requestId } : {}),
    ...(streamFormat !== 'none' ? { stream_format: streamFormat } : {}),
    content_type: contentType,
    format,
    speed,
    size_bytes: rawBytes.length,
    ...(options.chunks !== undefined ? { chunks: options.chunks } : {}),
    ...(truncated ? { truncated: true } : {}),
    ...(options.usage ? { usage: options.usage } : {}),
  }

  return {
    audioUrl,
    ...(downloadUrl ? { downloadUrl, downloadMime } : {}),
    audioSizeBytes,
    isManagedBlobUrl: true,
    ...(isManagedDownloadUrl ? { isManagedDownloadUrl: true } : {}),
    ...(truncated ? { truncated: true } : {}),
    ...(options.requestId ? { requestId: options.requestId } : {}),
    rawResponse,
  }
}

/**
 * 创建语音调试发送器(原生 fetch,零额外 SDK 依赖):
 * - 语音转写/翻译:POST /audio/transcriptions 或 /audio/translations (multipart/form-data + SSE)
 * - 语音合成:POST /audio/speech (JSON -> binary audio / JSON / SSE)
 * - 音色上传:POST /audio/voices multipart audio_sample(单步,不自动试听)
 * - 音色管理:GET /audio/voices?model=、DELETE /audio/voices/{id}
 */
export function createAudioSender(options: CreateAudioSenderOptions): PlaygroundAudioSender {
  const resolveEndpoint = createPlaygroundEndpointResolver(options)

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

  const voiceCapabilities = {
    canQueryPresets: true,
    canDelete: true,
    sharedPlatformKey: options.sharedPlatformKey === true,
  }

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

    async synthesize({
      params,
      input,
      refAudioBlob,
      signal,
      onChunkProgress,
      onAudioChunk,
    }): Promise<PlaygroundTtsResult> {
      const streamFormat = params.streamFormat ?? 'none'
      const effectiveStreamFormat = streamFormat === 'none' ? 'none' : streamFormat
      const effectiveFormat = resolveEffectiveTtsFormat(
        params.responseFormat,
        effectiveStreamFormat,
      )
      const effectiveSpeed = resolveEffectiveTtsSpeed(params.speed, effectiveStreamFormat)

      let refAudioValue: string | undefined
      if (params.synthesisMode === 'base' && params.refAudioSource === 'local') {
        if (!refAudioBlob) throw new Error('请先上传参考音频文件')
        const fileName =
          params.refAudioLocalName.trim() ||
          (refAudioBlob instanceof File ? refAudioBlob.name : '') ||
          'reference.wav'
        refAudioValue = await blobToAudioDataUri(refAudioBlob, fileName)
      }

      const body = buildTtsRequestPayload(params, input, {
        ...(refAudioValue !== undefined ? { refAudioValue } : {}),
      })
      const response = await postRaw('/audio/speech', body, signal)
      const contentType = (response.headers?.get('content-type') ?? '').toLowerCase()
      const headerRequestId = readResponseRequestId(response)
      const headerTruncated =
        (response.headers?.get('x-audio-truncated') ?? '').trim().toLowerCase() === 'true'

      // 1. SSE 事件流
      if (contentType.includes('text/event-stream')) {
        const chunks: Uint8Array[] = []
        let totalBytes = 0
        let chunkCount = 0
        let usage: Record<string, unknown> | undefined
        let truncated = headerTruncated
        let latestSampleRate: number | undefined
        let latestChannels: number | undefined

        const appendAudioBytes = (
          bytes: Uint8Array,
          meta?: { sampleRate?: number; channels?: number },
        ) => {
          if (bytes.length === 0) return
          chunks.push(bytes)
          totalBytes += bytes.length
          chunkCount += 1
          onAudioChunk?.({
            bytes,
            ...(meta?.sampleRate !== undefined ? { sampleRate: meta.sampleRate } : {}),
            ...(meta?.channels !== undefined ? { channels: meta.channels } : {}),
          })
          onChunkProgress?.({ chunks: chunkCount, bytes: totalBytes })
        }

        const readFrameMeta = (payload: Record<string, unknown>) => {
          const rawSampleRate =
            typeof payload.sample_rate === 'number'
              ? payload.sample_rate
              : typeof payload.sampleRate === 'number'
                ? payload.sampleRate
                : undefined
          const rawChannels =
            typeof payload.channels === 'number' ? payload.channels : undefined
          const sampleRate =
            rawSampleRate !== undefined && Number.isFinite(rawSampleRate) && rawSampleRate > 0
              ? rawSampleRate
              : undefined
          const channels =
            rawChannels !== undefined && Number.isFinite(rawChannels) && rawChannels >= 1
              ? Math.trunc(rawChannels)
              : undefined
          if (sampleRate !== undefined) latestSampleRate = sampleRate
          if (channels !== undefined) latestChannels = channels
          if (sampleRate === undefined && channels === undefined) return undefined
          return {
            ...(sampleRate !== undefined ? { sampleRate } : {}),
            ...(channels !== undefined ? { channels } : {}),
          }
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
              throw new AudioGatewayError({ message: rawData }, '语音合成失败', headerRequestId)
            }
            return
          }

          if (frame.event === 'error') {
            throw new AudioGatewayError(
              toGatewayErrorBody(payload.error ?? payload, '语音合成失败'),
              '语音合成失败',
              headerRequestId,
            )
          }
          if (payload.error) {
            throw new AudioGatewayError(
              toGatewayErrorBody(payload.error, '语音合成失败'),
              '语音合成失败',
              headerRequestId,
            )
          }

          const type = typeof payload.type === 'string' ? payload.type : ''
          if (type === 'speech.audio.delta') {
            const meta = readFrameMeta(payload)
            const audio = typeof payload.audio === 'string' ? payload.audio : ''
            const delta = typeof payload.delta === 'string' ? payload.delta : ''
            const encoded = audio || delta
            if (encoded) appendAudioBytes(base64ToBytes(encoded), meta)
          } else if (type === 'speech.audio.done') {
            const meta = readFrameMeta(payload)
            if (payload.usage && typeof payload.usage === 'object') {
              usage = payload.usage as Record<string, unknown>
            }
            if (payload.truncated === true) truncated = true
            const audio = typeof payload.audio === 'string' ? payload.audio : ''
            const delta = typeof payload.delta === 'string' ? payload.delta : ''
            const encoded = audio || delta
            if (encoded) appendAudioBytes(base64ToBytes(encoded), meta)
          } else if (typeof payload.audio === 'string' && payload.audio) {
            appendAudioBytes(base64ToBytes(payload.audio), readFrameMeta(payload))
          }
          return
        })

        if (chunkCount === 0 || totalBytes === 0) {
          throw new Error('模型未返回有效音频数据')
        }
        const merged = concatByteChunks(chunks)
        const sseFormat = resolveEffectiveTtsFormat(
          params.responseFormat,
          streamFormat === 'none' ? 'sse' : streamFormat,
        )
        return finalizeAudioBinary(merged, {
          format: sseFormat,
          streamFormat: 'sse',
          speed: resolveEffectiveTtsSpeed(params.speed, streamFormat === 'none' ? 'sse' : streamFormat),
          sampleRate: latestSampleRate ?? params.sampleRate ?? 24000,
          channels: latestChannels ?? 1,
          chunks: chunkCount,
          truncated,
          usage,
          requestId: headerRequestId,
        })
      }

      // 2. 音频二进制流(audio 流式且非 JSON)
      if (effectiveStreamFormat === 'audio' && !contentType.includes('application/json')) {
        const chunks: Uint8Array[] = []
        let totalBytes = 0
        let chunkCount = 0
        const appendStreamChunk = (bytes: Uint8Array) => {
          if (bytes.length === 0) return
          chunks.push(bytes)
          totalBytes += bytes.length
          chunkCount += 1
          onAudioChunk?.({ bytes })
          onChunkProgress?.({ chunks: chunkCount, bytes: totalBytes })
        }
        const reader = response.body?.getReader()
        if (reader) {
          try {
            while (true) {
              const { done, value } = await reader.read()
              if (done) break
              if (value && value.length > 0) {
                appendStreamChunk(
                  value instanceof Uint8Array ? value : new Uint8Array(value as ArrayBuffer),
                )
              }
            }
          } finally {
            try {
              reader.releaseLock()
            } catch {
              // 释放读取锁失败可忽略
            }
          }
        } else {
          const buffer = await response.arrayBuffer()
          if (buffer.byteLength > 0) appendStreamChunk(new Uint8Array(buffer))
        }
        if (chunkCount === 0 || totalBytes === 0) {
          throw new Error('模型未返回有效音频数据')
        }
        return finalizeAudioBinary(concatByteChunks(chunks), {
          format: effectiveFormat,
          streamFormat: 'audio',
          speed: effectiveSpeed,
          sampleRate: params.sampleRate ?? 24000,
          channels: 1,
          mimeHint: contentType,
          chunks: chunkCount,
          truncated: headerTruncated,
          requestId: headerRequestId,
        })
      }

      // 3. 整包响应(JSON 包装或二进制音频)
      if (contentType.includes('application/json')) {
        const parsed = (await response.json()) as RawAudioMediaJsonResponse
        if (parsed.error) {
          throw new AudioGatewayError(parsed.error, '语音合成失败', headerRequestId)
        }
        const requestId =
          headerRequestId ||
          (typeof parsed.request_id === 'string' && parsed.request_id
            ? parsed.request_id
            : undefined)
        const firstData = Array.isArray(parsed.data) ? parsed.data[0] : undefined
        const directUrl =
          parsed.audio_url ||
          parsed.url ||
          parsed.preview_audio_url ||
          firstData?.audio_url ||
          firstData?.url
        const base64Audio =
          parsed.b64_audio ||
          parsed.b64_json ||
          parsed.audio ||
          firstData?.b64_audio ||
          firstData?.b64_json ||
          firstData?.audio

        if (typeof directUrl === 'string' && directUrl.trim() !== '') {
          return {
            audioUrl: directUrl.trim(),
            isManagedBlobUrl: false,
            ...(headerTruncated ? { truncated: true } : {}),
            ...(requestId ? { requestId } : {}),
            rawResponse: {
              ...sanitizeAudioJsonPayload(parsed, requestId),
              content_type: AUDIO_MIME_BY_FORMAT[effectiveFormat] ?? 'audio/mpeg',
              format: effectiveFormat,
              speed: effectiveSpeed,
              ...(headerTruncated ? { truncated: true } : {}),
            },
          }
        }
        if (typeof base64Audio === 'string' && base64Audio.trim() !== '') {
          const encoded = base64Audio.trim()
          const base64Part = encoded.startsWith('data:')
            ? encoded.slice(encoded.indexOf(',') + 1)
            : encoded
          const bytes = base64ToBytes(base64Part)
          if (bytes.length === 0) throw new Error('服务端返回空音频数据')
          const result = finalizeAudioBinary(bytes, {
            format: effectiveFormat,
            streamFormat: effectiveStreamFormat,
            speed: effectiveSpeed,
            sampleRate: params.sampleRate ?? 24000,
            channels: 1,
            truncated: headerTruncated,
            requestId,
          })
          const sanitized = sanitizeAudioJsonPayload(parsed, requestId)
          result.rawResponse = {
            ...sanitized,
            ...(result.rawResponse ?? {}),
          }
          return result
        }
        throw new Error('模型未返回有效音频数据')
      }

      const arrayBuffer = await response.arrayBuffer()
      const bytes = new Uint8Array(arrayBuffer)
      if (bytes.length === 0) throw new Error('服务端返回空音频数据')
      return finalizeAudioBinary(bytes, {
        format: resolveEffectiveTtsFormat(params.responseFormat, streamFormat),
        streamFormat: streamFormat === 'none' ? 'none' : streamFormat,
        speed: resolveEffectiveTtsSpeed(params.speed, streamFormat),
        sampleRate: params.sampleRate ?? 24000,
        channels: 1,
        mimeHint: contentType,
        truncated: headerTruncated,
        requestId: headerRequestId,
      })
    },

    async cloneVoice({
      params,
      referenceAudioBlob,
      referenceFileName,
      signal,
    }): Promise<PlaygroundVoiceCloneResult> {
      const uploadFile = toAudioUploadFile(referenceAudioBlob, referenceFileName)
      const normalizedName = normalizeVoiceUploadName(params.voiceName)
      const form = toMultipartFormData({
        model: params.model,
        name: normalizedName,
        audio_sample: uploadFile,
        ...(params.referenceText.trim() ? { ref_text: params.referenceText.trim() } : {}),
      })
      const response = await postRaw('/audio/voices', form, signal)
      const registerRequestId = readResponseRequestId(response)
      const parsed = (await response.json()) as RawVoiceRegisterResponse
      if (parsed.error) {
        throw new AudioGatewayError(parsed.error, '音色上传失败', registerRequestId)
      }
      const inner =
        parsed.data && typeof parsed.data === 'object' && !Array.isArray(parsed.data)
          ? (parsed.data as RawVoiceRegisterResponse)
          : parsed
      if (inner.error) {
        throw new AudioGatewayError(inner.error, '音色上传失败', registerRequestId)
      }
      const voiceId =
        (typeof inner.id === 'string' && inner.id) ||
        (typeof inner.voice_id === 'string' && inner.voice_id) ||
        (typeof parsed.id === 'string' && parsed.id) ||
        (typeof parsed.voice_id === 'string' && parsed.voice_id) ||
        ''
      if (!voiceId) {
        throw new Error('服务端未返回音色标识')
      }
      const voiceName =
        (typeof inner.name === 'string' && inner.name) ||
        (typeof parsed.name === 'string' && parsed.name) ||
        normalizedName
      return {
        voiceId,
        voiceName,
        ...(registerRequestId ? { requestId: registerRequestId } : {}),
        rawResponse: sanitizeAudioJsonPayload(parsed as Record<string, unknown>, registerRequestId),
      }
    },

    async listVoices({ model, signal } = {}): Promise<PlaygroundAudioVoicesResult> {
      const trimmedModel = typeof model === 'string' ? model.trim() : ''
      if (!trimmedModel) {
        throw new Error('请先选择模型后再加载音色列表')
      }
      const { baseURL, authorization } = resolveEndpoint()
      const url = `${baseURL}/audio/voices?model=${encodeURIComponent(trimmedModel)}`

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
