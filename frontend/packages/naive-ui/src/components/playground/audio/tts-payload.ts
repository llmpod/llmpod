import type { PlaygroundTtsParams, PlaygroundTtsStreamFormat } from '../types'

/** 语音合成全部输出格式(整包)。 */
export type PlaygroundAudioOutputFormat = 'mp3' | 'wav' | 'pcm' | 'opus' | 'flac' | 'aac'

/** 语音合成方式:文字描述 / 参考音频 / 音色 ID。 */
export type PlaygroundTtsSynthesisMode = 'voice-design' | 'base' | 'custom-voice'

/** 参考音频来源:本地上传 / 音频直链。 */
export type PlaygroundTtsRefAudioSource = 'local' | 'url'

/** 支持显式指定的采样率。 */
export type PlaygroundTtsSampleRate = 8000 | 24000

/** 整包可选的全部输出格式。 */
export const TTS_ALL_FORMATS = ['mp3', 'wav', 'pcm', 'opus', 'flac', 'aac'] as const

/** 流式(音频流 / SSE)仅支持的输出格式。 */
export const TTS_STREAM_FORMATS = ['wav', 'pcm'] as const

/** 可选采样率列表。 */
export const TTS_SAMPLE_RATE_OPTIONS = [8000, 24000] as const

/** 生成长度达到上限时的统一截断提示。 */
export const AUDIO_TRUNCATED_WARNING =
  '音频已达到生成长度限制，可能未读完。请提高最大生成长度或分段合成。'

/** 解析实际生效的输出格式:流式仅保留 pcm,其余统一为 wav。 */
export function resolveEffectiveTtsFormat(
  format: PlaygroundAudioOutputFormat,
  streamFormat: PlaygroundTtsStreamFormat | undefined,
): PlaygroundAudioOutputFormat {
  if (!streamFormat || streamFormat === 'none') return format
  return format === 'pcm' ? 'pcm' : 'wav'
}

/** 解析实际生效的语速:流式固定 1,整包沿用用户设置。 */
export function resolveEffectiveTtsSpeed(
  speed: number,
  streamFormat: PlaygroundTtsStreamFormat | undefined,
): number {
  if (!streamFormat || streamFormat === 'none') return speed
  return 1
}

/** 校验参考音频直链:仅允许合法 http(s)、无凭据、具备合法 host 的 URL。 */
export function validateRefAudioUrl(
  raw: string,
): { ok: true; url: string } | { ok: false; reason: string } {
  const trimmed = (raw ?? '').trim()
  if (!trimmed) return { ok: false, reason: '请输入音频链接' }
  let parsed: URL
  try {
    parsed = new URL(trimmed)
  } catch {
    return { ok: false, reason: '请输入合法的 http(s) 音频链接' }
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return { ok: false, reason: '仅支持 http 或 https 链接' }
  }
  if (parsed.username || parsed.password) {
    return { ok: false, reason: '链接不能包含用户名或密码等凭据' }
  }
  if (!parsed.hostname || !parsed.host) {
    return { ok: false, reason: '链接缺少合法主机名' }
  }
  return { ok: true, url: trimmed }
}

/** 可选整数解析(严格整数,0 / '0' 返回 0,空串或非法返回 undefined)。 */
export function parseOptionalSeed(raw: string | number | null | undefined): number | undefined {
  if (raw === null || raw === undefined) return undefined
  if (typeof raw === 'number') {
    return Number.isInteger(raw) && Number.isSafeInteger(raw) ? raw : undefined
  }
  const trimmed = raw.trim()
  if (!trimmed) return undefined
  if (!/^-?\d+$/.test(trimmed)) return undefined
  const parsed = Number(trimmed)
  return Number.isSafeInteger(parsed) ? parsed : undefined
}

/** 可选最大生成长度解析(严格正整数 >= 1)。 */
export function parseOptionalMaxNewTokens(
  raw: string | number | null | undefined,
): number | undefined {
  if (raw === null || raw === undefined) return undefined
  if (typeof raw === 'number') {
    return Number.isInteger(raw) && raw >= 1 ? raw : undefined
  }
  const trimmed = raw.trim()
  if (!trimmed || !/^\d+$/.test(trimmed)) return undefined
  const parsed = Number(trimmed)
  return Number.isSafeInteger(parsed) && parsed >= 1 ? parsed : undefined
}

const AUDIO_MIME_BY_EXTENSION: Record<string, string> = {
  mp3: 'audio/mpeg',
  wav: 'audio/wav',
  m4a: 'audio/mp4',
  ogg: 'audio/ogg',
  webm: 'audio/webm',
  flac: 'audio/flac',
  aac: 'audio/aac',
  opus: 'audio/opus',
  pcm: 'audio/pcm',
}

/** 根据 MIME / 文件名推断音频 MIME(缺省 audio/wav)。 */
export function inferAudioMimeFromName(fileName: string, mime?: string): string {
  const rawMime = (mime ?? '').trim()
  if (rawMime.startsWith('audio/')) return rawMime
  const name = (fileName ?? '').trim().toLowerCase()
  const dot = name.lastIndexOf('.')
  if (dot >= 0) {
    const ext = name.slice(dot + 1)
    const matched = AUDIO_MIME_BY_EXTENSION[ext]
    if (matched) return matched
  }
  return 'audio/wav'
}

/** 规范化音色上传名称:trim + 小写 + 截断 255,空串按 clone-<timestamp> 生成。 */
export function normalizeVoiceUploadName(raw?: string): string {
  const normalized = (raw ?? '').trim().toLowerCase()
  if (normalized) return normalized.slice(0, 255)
  return `clone-${Date.now()}`.slice(0, 255)
}

function buildSeedField(params: PlaygroundTtsParams): number | undefined {
  return parseOptionalSeed(params.seed)
}

function buildMaxNewTokensField(params: PlaygroundTtsParams): number | undefined {
  return parseOptionalMaxNewTokens(params.maxNewTokens)
}

/**
 * 组装 POST /audio/speech 请求体(发送与请求示例共用)。
 * 严禁输出 language;仅按当前合成方式携带对应字段。
 */
export function buildTtsRequestPayload(
  params: PlaygroundTtsParams,
  input: string,
  options?: { refAudioValue?: string },
): Record<string, unknown> {
  const streamFormat = params.streamFormat ?? 'none'
  const effectiveFormat = resolveEffectiveTtsFormat(params.responseFormat, streamFormat)
  const effectiveSpeed = resolveEffectiveTtsSpeed(params.speed, streamFormat)
  const sampleRate = params.sampleRate
  const seed = buildSeedField(params)
  const maxNewTokens = buildMaxNewTokensField(params)

  const payload: Record<string, unknown> = {
    model: params.model,
    input: input.trim(),
    response_format: String(effectiveFormat).toLowerCase(),
    speed: effectiveSpeed,
    ...(streamFormat === 'audio' || streamFormat === 'sse'
      ? { stream_format: streamFormat }
      : {}),
    ...(sampleRate === 8000 || sampleRate === 24000 ? { sample_rate: sampleRate } : {}),
    ...(seed !== undefined ? { seed } : {}),
    ...(maxNewTokens !== undefined ? { max_new_tokens: maxNewTokens } : {}),
  }

  const mode = params.synthesisMode ?? 'custom-voice'
  if (mode === 'voice-design') {
    payload.task_type = 'VoiceDesign'
    payload.instructions = (params.voiceDesignInstructions ?? '').trim()
    return payload
  }

  if (mode === 'base') {
    payload.task_type = 'Base'
    payload.ref_audio = options?.refAudioValue ?? (params.refAudioUrl ?? '').trim()
    const refText = (params.refText ?? '').trim()
    if (refText) {
      payload.ref_text = refText
    } else {
      payload.x_vector_only_mode = true
    }
    return payload
  }

  payload.voice = (params.voice ?? '').trim()
  const instructions = (params.instructions ?? '').trim()
  if (instructions) {
    payload.instructions = instructions
  }
  return payload
}
