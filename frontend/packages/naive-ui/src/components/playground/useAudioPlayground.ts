import { computed, getCurrentScope, onScopeDispose, reactive, ref } from 'vue'
import { parsePlaygroundError } from './parse-error'
import { PLAYGROUND_AUDIO_VOICES } from './presets'
import { safeRevokeObjectUrl } from './shared/media-utils'
import {
  PLAYGROUND_AUDIO_SUB_MODES,
  type PlaygroundAsrParams,
  type PlaygroundAsrRecord,
  type PlaygroundAsrSegment,
  type PlaygroundAudioSender,
  type PlaygroundAudioSubMode,
  type PlaygroundAudioVoiceOption,
  type PlaygroundModelOption,
  type PlaygroundTtsParams,
  type PlaygroundTtsRecord,
  type PlaygroundUploadedVoice,
  type PlaygroundVoiceCloneParams,
  type PlaygroundVoiceCloneRecord,
  type PlaygroundVoiceDesignParams,
  type PlaygroundVoiceDesignRecord,
} from './types'

/** 语音识别默认参数。 */
export const PLAYGROUND_DEFAULT_ASR_PARAMS: Omit<PlaygroundAsrParams, 'model'> = {
  task: 'transcribe',
  language: 'auto',
  responseFormat: 'verbose_json',
  temperature: 0,
  prompt: '',
  timestamps: true,
  stream: false,
}

/** 语音合成默认参数。 */
export const PLAYGROUND_DEFAULT_TTS_PARAMS: Omit<PlaygroundTtsParams, 'model'> = {
  voice: 'alloy',
  responseFormat: 'mp3',
  speed: 1,
  instructions: '',
  streamFormat: 'none',
}

/** 音色设计默认参数。 */
export const PLAYGROUND_DEFAULT_VOICE_DESIGN_PARAMS: Omit<PlaygroundVoiceDesignParams, 'model'> = {
  voiceName: '',
  voiceDescription: '',
  previewText: '',
  language: 'zh',
  responseFormat: 'wav',
  speed: 1,
}

/** 音色复刻默认参数。 */
export const PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS: Omit<PlaygroundVoiceCloneParams, 'model'> = {
  voiceName: '',
  referenceAudioUrl: null,
  referenceAudioName: '',
  referenceText: '',
  previewText: '',
  language: 'zh',
  responseFormat: 'wav',
  removeNoise: true,
}

const ACCEPTED_AUDIO_EXTENSIONS = /\.(mp3|wav|m4a|ogg|webm|flac|aac|opus|pcm)$/i

/** 按语音子能力筛选适配的模型清单(未指定 modelType 或 audio 通用型全子能力可用)。 */
export function filterAudioModelsBySubMode(
  models: readonly PlaygroundModelOption[],
  subMode: PlaygroundAudioSubMode,
): PlaygroundModelOption[] {
  if (models.length === 0) return []
  return models.filter((item) => {
    const type = item.modelType?.toLowerCase()
    if (!type || type === 'audio') return true
    if (subMode === 'asr') return type === 'stt'
    return type === 'tts'
  })
}

/** 根据初始模型或已加载的模型清单推断默认落点的语音子能力。 */
export function resolveInitialAudioSubMode(
  models: readonly PlaygroundModelOption[],
  initialModel?: string | null,
): PlaygroundAudioSubMode {
  if (initialModel) {
    const matched = models.find((item) => item.value === initialModel)
    const type = matched?.modelType?.toLowerCase()
    if (type === 'stt') return 'asr'
    if (type === 'tts') return 'tts'
  }
  if (filterAudioModelsBySubMode(models, 'asr').length > 0) return 'asr'
  if (filterAudioModelsBySubMode(models, 'tts').length > 0) return 'tts'
  return 'asr'
}

/** 将秒数格式化为 mm:ss.d 时间轴标签。 */
export function formatAudioTimestamp(seconds: number): string {
  const safe = Math.max(0, Number.isFinite(seconds) ? seconds : 0)
  const mins = Math.floor(safe / 60)
  const secs = safe - mins * 60
  return `${String(mins).padStart(2, '0')}:${secs.toFixed(1).padStart(4, '0')}`
}

/** 将秒数格式化为通话计时 mm:ss。 */
export function formatCallDuration(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds))
  const mins = Math.floor(safe / 60)
  const secs = safe % 60
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

/** 格式化音频字节大小。 */
export function formatByteSize(bytes: number | undefined): string {
  if (!bytes || bytes <= 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === 'AbortError') ||
    (error instanceof Error && error.name === 'AbortError')
  )
}

function isValidAudioFile(file: File): boolean {
  return file.type.startsWith('audio/') || ACCEPTED_AUDIO_EXTENSIONS.test(file.name)
}

function readSavedAudioSubMode(storageKey?: string): PlaygroundAudioSubMode | null {
  if (!storageKey || typeof localStorage === 'undefined') return null
  try {
    const raw = localStorage.getItem(storageKey)
    if (raw && (PLAYGROUND_AUDIO_SUB_MODES as readonly string[]).includes(raw)) {
      return raw as PlaygroundAudioSubMode
    }
    return null
  } catch {
    return null
  }
}

function writeSavedAudioSubMode(storageKey: string | undefined, mode: PlaygroundAudioSubMode): void {
  if (!storageKey || typeof localStorage === 'undefined') return
  try {
    localStorage.setItem(storageKey, mode)
  } catch {
    // 隐私模式或存储配额满时静默忽略
  }
}

export interface UseAudioPlaygroundOptions {
  sender?: PlaygroundAudioSender
  /** 单文件最大音频体积(MB),默认 32MB(对齐文档 32 MiB 上限)。 */
  maxAudioMB?: number
  onError?: (msg: string) => void
  onInfo?: (msg: string) => void
  /** 记忆上次激活语音子能力的 localStorage key(按平台前缀隔离,缺省不持久化)。 */
  subModeStorageKey?: string
}

let seqCounter = 0
function nextId(): number {
  seqCounter += 1
  return seqCounter
}

export function useAudioPlayground(options: UseAudioPlaygroundOptions = {}) {
  const maxAudioMB = options.maxAudioMB ?? 32
  const maxAudioBytes = maxAudioMB * 1024 * 1024

  const restoredSubMode = readSavedAudioSubMode(options.subModeStorageKey)
  const hasRestoredSubMode = restoredSubMode !== null
  const subMode = ref<PlaygroundAudioSubMode>(restoredSubMode ?? 'asr')

  function setSubMode(next: PlaygroundAudioSubMode) {
    subMode.value = next
    writeSavedAudioSubMode(options.subModeStorageKey, next)
  }

  // ===== 共享自定义音色库(音色设计 / 音色复刻产物 + 网关已注册自定义音色) =====
  const customVoices = ref<PlaygroundAudioVoiceOption[]>([])
  const uploadedVoices = ref<PlaygroundUploadedVoice[]>([])
  const remotePresetVoices = ref<string[]>([])
  const voicesLoading = ref(false)
  const voicesLoaded = ref(false)
  const voicesError = ref('')
  const activeVoiceRequest = ref<AbortController | null>(null)

  /** 音色管理能力声明(旧 mock 缺省时按方法是否存在推断)。 */
  const voiceCapabilities = computed(() => {
    if (options.sender?.voiceCapabilities) return options.sender.voiceCapabilities
    return {
      canQueryPresets: Boolean(options.sender?.listVoices),
      canDelete: Boolean(options.sender?.deleteVoice),
    }
  })
  const canRefreshVoices = computed(() => Boolean(options.sender?.listVoices))

  /** 切换 API Key 时重置音色相关状态,避免上一个 Key 的自定义音色泄漏到当前会话。 */
  function resetVoices() {
    activeVoiceRequest.value?.abort()
    activeVoiceRequest.value = null
    voicesLoading.value = false
    const clearedVoiceIds = new Set<string>([
      ...customVoices.value.map((item) => item.value),
      ...uploadedVoices.value.map((item) => item.id),
    ])
    customVoices.value = []
    uploadedVoices.value = []
    remotePresetVoices.value = []
    voicesError.value = ''
    voicesLoaded.value = false
    if (ttsParams.voice && clearedVoiceIds.has(ttsParams.voice)) {
      ttsParams.voice = PLAYGROUND_DEFAULT_TTS_PARAMS.voice
    }
  }

  /** 网关已注册音色与会话内新注册音色按 id 去重合并(会话内音色优先保留来源标签)。 */
  const allCustomVoices = computed<PlaygroundAudioVoiceOption[]>(() => {
    const merged: PlaygroundAudioVoiceOption[] = []
    const seen = new Set<string>()
    for (const item of customVoices.value) {
      if (seen.has(item.value)) continue
      seen.add(item.value)
      merged.push(item)
    }
    for (const uploaded of uploadedVoices.value) {
      if (seen.has(uploaded.id)) continue
      seen.add(uploaded.id)
      merged.push({
        label: uploaded.name,
        value: uploaded.id,
        source: 'uploaded',
        ...(uploaded.createdAt ? { description: `注册于 ${uploaded.createdAt}` } : {}),
      })
    }
    return merged
  })

  /** 当前可选音色列表:自定义音色在前,模型预置音色在后(远端为空时回落内置预设)。 */
  const voiceOptions = computed<PlaygroundAudioVoiceOption[]>(() => {
    const presetOptions: PlaygroundAudioVoiceOption[] =
      remotePresetVoices.value.length > 0
        ? remotePresetVoices.value.map((voice) => ({
            label: voice,
            value: voice,
            source: 'preset' as const,
          }))
        : PLAYGROUND_AUDIO_VOICES.map((item) => ({
            label: item.label,
            value: item.value,
            source: 'preset' as const,
            description: item.description,
          }))
    return [...allCustomVoices.value, ...presetOptions]
  })

  /** 静默拉取当前 Key 的音色列表(失败仅轻量提示并回落内置预设)。 */
  async function loadVoices(model?: string): Promise<boolean> {
    if (!options.sender?.listVoices) return false
    activeVoiceRequest.value?.abort()
    const controller = new AbortController()
    activeVoiceRequest.value = controller
    voicesLoading.value = true
    voicesError.value = ''
    try {
      const result = await options.sender.listVoices({
        model: model ?? (ttsParams.model || undefined),
        signal: controller.signal,
      })
      if (controller.signal.aborted) return false
      remotePresetVoices.value = result.voices
      uploadedVoices.value = result.uploadedVoices
      voicesLoaded.value = true
      return true
    } catch (error) {
      if (controller.signal.aborted || isAbortError(error)) return false
      const parsed = parsePlaygroundError(error)
      voicesError.value = parsed.message
      remotePresetVoices.value = []
      return false
    } finally {
      if (activeVoiceRequest.value === controller) {
        activeVoiceRequest.value = null
        voicesLoading.value = false
      }
    }
  }

  /** 删除当前 Key 已注册的自定义音色并刷新列表。 */
  async function deleteVoice(voiceId: string): Promise<boolean> {
    if (!options.sender?.deleteVoice) {
      options.onError?.('当前环境不支持删除音色')
      return false
    }
    try {
      const result = await options.sender.deleteVoice(voiceId)
      if (!result.success) {
        options.onError?.('删除音色失败，请稍后重试')
        return false
      }
      uploadedVoices.value = uploadedVoices.value.filter((item) => item.id !== voiceId)
      customVoices.value = customVoices.value.filter((item) => item.value !== voiceId)
      if (ttsParams.voice === voiceId) ttsParams.voice = ''
      await loadVoices()
      return true
    } catch (error) {
      const parsed = parsePlaygroundError(error)
      options.onError?.(parsed.message)
      return false
    }
  }

  function registerCustomVoice(voice: PlaygroundAudioVoiceOption) {
    const existingIndex = customVoices.value.findIndex((item) => item.value === voice.value)
    if (existingIndex >= 0) {
      customVoices.value.splice(existingIndex, 1, voice)
    } else {
      customVoices.value.unshift(voice)
    }
  }

  // ===== 通用对象 URL 与在途请求管理 =====
  const managedUrls = new Set<string>()
  const inflightControllers = new Map<string, AbortController>()
  const elapsedTimers = new Map<string, ReturnType<typeof setInterval>>()

  function trackUrl(url: string | null | undefined, managed?: boolean) {
    if (url && managed) managedUrls.add(url)
  }

  function releaseUrl(url: string | null | undefined) {
    if (!url) return
    if (managedUrls.has(url)) {
      managedUrls.delete(url)
      safeRevokeObjectUrl(url)
    }
  }

  function createManagedUrl(blob: Blob): string {
    if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
      const url = URL.createObjectURL(blob)
      managedUrls.add(url)
      return url
    }
    return ''
  }

  function stopElapsedTimer(key: string) {
    const timer = elapsedTimers.get(key)
    if (timer !== undefined) {
      clearInterval(timer)
      elapsedTimers.delete(key)
    }
  }

  function startElapsedTimer(key: string, onTick: (elapsed: number) => void): () => number {
    const startedAt = Date.now()
    const timer = setInterval(() => {
      onTick(Number(((Date.now() - startedAt) / 1000).toFixed(1)))
    }, 100)
    elapsedTimers.set(key, timer)
    return () => {
      stopElapsedTimer(key)
      return Number(((Date.now() - startedAt) / 1000).toFixed(1))
    }
  }

  // ============================================================
  // 1. 语音识别 (ASR)
  // ============================================================
  const asrParams = reactive<PlaygroundAsrParams>({
    model: '',
    ...PLAYGROUND_DEFAULT_ASR_PARAMS,
  })
  const asrFileName = ref('')
  const asrFileSize = ref(0)
  const asrAudioUrl = ref<string | null>(null)
  let asrAudioBlob: Blob | null = null
  const asrRecords = ref<PlaygroundAsrRecord[]>([])
  const asrRecording = ref(false)
  const asrRecordingSeconds = ref(0)

  function clearAsrAudio() {
    if (asrAudioUrl.value) {
      // 若已被某条历史记录引用,延后至清空记录时释放
      const stillReferenced = asrRecords.value.some((r) => r.audioUrl === asrAudioUrl.value)
      if (!stillReferenced) releaseUrl(asrAudioUrl.value)
    }
    asrAudioBlob = null
    asrAudioUrl.value = null
    asrFileName.value = ''
    asrFileSize.value = 0
  }

  function setAsrAudioFile(file: File): boolean {
    if (!isValidAudioFile(file)) {
      options.onError?.(`不支持的音频文件类型:${file.name}`)
      return false
    }
    if (file.size > maxAudioBytes) {
      options.onError?.(`音频文件超过 ${maxAudioMB}MB 大小限制`)
      return false
    }
    clearAsrAudio()
    asrAudioBlob = file
    asrFileName.value = file.name
    asrFileSize.value = file.size
    asrAudioUrl.value = createManagedUrl(file) || null
    return true
  }

  function setAsrAudioBlob(blob: Blob, fileName: string) {
    clearAsrAudio()
    asrAudioBlob = blob
    asrFileName.value = fileName
    asrFileSize.value = blob.size
    asrAudioUrl.value = createManagedUrl(blob) || null
  }

  async function runAsr() {
    if (!asrParams.model || !asrAudioBlob) return
    if (!options.sender) {
      options.onError?.('当前环境未配置语音调试发送器')
      return
    }
    const id = nextId()
    const key = `asr:${id}`
    const snapshot: PlaygroundAsrParams = { ...asrParams }
    const blob = asrAudioBlob
    const fileName = asrFileName.value || 'audio.wav'
    const record = reactive<PlaygroundAsrRecord>({
      id,
      model: snapshot.model,
      task: snapshot.task,
      stream: snapshot.stream,
      fileName,
      fileSize: blob.size,
      audioUrl: asrAudioUrl.value ?? createManagedUrl(blob),
      language: snapshot.language,
      responseFormat: snapshot.responseFormat,
      temperature: snapshot.temperature,
      prompt: snapshot.prompt,
      status: 'running',
      elapsedSeconds: 0,
      text: '',
      segments: [],
      rawResponse: null,
      error: '',
      errorDetail: null,
    })
    asrRecords.value.unshift(record)

    const controller = new AbortController()
    inflightControllers.set(key, controller)
    const finishTimer = startElapsedTimer(key, (elapsed) => {
      record.elapsedSeconds = elapsed
    })

    try {
      const result = await options.sender.transcribe({
        params: snapshot,
        audioFile: blob,
        fileName,
        signal: controller.signal,
        onDelta: (_delta, fullText) => {
          if (controller.signal.aborted) return
          record.text = fullText
        },
        onSegment: (segment: PlaygroundAsrSegment) => {
          if (controller.signal.aborted) return
          const existingIndex = record.segments.findIndex(
            (item) =>
              item.start === segment.start &&
              item.end === segment.end &&
              item.text === segment.text,
          )
          if (existingIndex >= 0) return
          record.segments = [...record.segments, segment]
        },
      })
      record.elapsedSeconds = finishTimer()
      if (controller.signal.aborted) {
        removeAsrRecord(id)
        return
      }
      record.text = result.text
      record.detectedLanguage = result.language
      record.durationSeconds = result.durationSeconds
      record.usageSeconds = result.usageSeconds ?? result.durationSeconds
      record.segments = result.segments ?? []
      record.requestId = result.requestId
      record.rawResponse = result.rawResponse ?? null
      record.status = 'done'
    } catch (error) {
      record.elapsedSeconds = finishTimer()
      if (controller.signal.aborted || isAbortError(error)) {
        removeAsrRecord(id)
        return
      }
      const parsed = parsePlaygroundError(error)
      record.status = 'error'
      record.error = parsed.message
      record.errorDetail = parsed.detail
      record.requestId = parsed.detail?.requestId ?? record.requestId
      record.rawResponse = parsed.detail?.raw ?? { error: { message: parsed.message } }
    } finally {
      stopElapsedTimer(key)
      inflightControllers.delete(key)
    }
  }

  function cancelAsr(id: number) {
    const key = `asr:${id}`
    inflightControllers.get(key)?.abort()
    inflightControllers.delete(key)
    stopElapsedTimer(key)
    removeAsrRecord(id)
  }

  function removeAsrRecord(id: number) {
    const idx = asrRecords.value.findIndex((item) => item.id === id)
    if (idx < 0) return
    const [removed] = asrRecords.value.splice(idx, 1)
    if (
      removed.audioUrl &&
      removed.audioUrl !== asrAudioUrl.value &&
      !asrRecords.value.some((item) => item.audioUrl === removed.audioUrl)
    ) {
      releaseUrl(removed.audioUrl)
    }
  }

  function reuseAsrRecord(record: PlaygroundAsrRecord) {
    asrParams.model = record.model
    asrParams.task = record.task
    asrParams.stream = record.stream
    asrParams.language = record.language
    asrParams.responseFormat = record.responseFormat
    asrParams.temperature = record.temperature
    asrParams.prompt = record.prompt
  }

  function clearAsrRecords() {
    for (const record of [...asrRecords.value]) {
      const key = `asr:${record.id}`
      inflightControllers.get(key)?.abort()
      inflightControllers.delete(key)
      stopElapsedTimer(key)
      if (record.audioUrl && record.audioUrl !== asrAudioUrl.value) {
        releaseUrl(record.audioUrl)
      }
    }
    asrRecords.value = []
  }

  // ============================================================
  // 2. 语音合成 (TTS)
  // ============================================================
  const ttsParams = reactive<PlaygroundTtsParams>({
    model: '',
    ...PLAYGROUND_DEFAULT_TTS_PARAMS,
  })
  const ttsInput = ref('')
  const ttsRecords = ref<PlaygroundTtsRecord[]>([])

  async function runTts(overrideInput?: string) {
    const text = (overrideInput ?? ttsInput.value).trim()
    if (!text || !ttsParams.model) return
    if (!options.sender) {
      options.onError?.('当前环境未配置语音调试发送器')
      return
    }
    const id = nextId()
    const key = `tts:${id}`
    const snapshot: PlaygroundTtsParams = { ...ttsParams }
    const voice = typeof snapshot.voice === 'string' ? snapshot.voice : ''
    const record = reactive<PlaygroundTtsRecord>({
      id,
      model: snapshot.model,
      input: text,
      voice,
      responseFormat: snapshot.responseFormat,
      speed: snapshot.speed,
      instructions: snapshot.instructions,
      streamFormat: snapshot.streamFormat,
      status: 'running',
      elapsedSeconds: 0,
      audioUrl: '',
      streamChunks: 0,
      streamBytes: 0,
      rawResponse: null,
      error: '',
      errorDetail: null,
    })
    ttsRecords.value.unshift(record)

    const controller = new AbortController()
    inflightControllers.set(key, controller)
    const finishTimer = startElapsedTimer(key, (elapsed) => {
      record.elapsedSeconds = elapsed
    })

    try {
      const result = await options.sender.synthesize({
        params: { ...snapshot, voice },
        input: text,
        signal: controller.signal,
        onChunkProgress: (info) => {
          if (controller.signal.aborted) return
          record.streamChunks = info.chunks
          record.streamBytes = info.bytes
        },
      })
      record.elapsedSeconds = finishTimer()
      if (controller.signal.aborted) {
        if (result.isManagedBlobUrl) safeRevokeObjectUrl(result.audioUrl)
        removeTtsRecord(id)
        return
      }
      trackUrl(result.audioUrl, result.isManagedBlobUrl)
      record.audioUrl = result.audioUrl
      record.audioSizeBytes = result.audioSizeBytes
      record.isManagedBlobUrl = result.isManagedBlobUrl
      record.requestId = result.requestId
      record.rawResponse = result.rawResponse ?? null
      record.status = 'done'
    } catch (error) {
      record.elapsedSeconds = finishTimer()
      if (controller.signal.aborted || isAbortError(error)) {
        removeTtsRecord(id)
        return
      }
      const parsed = parsePlaygroundError(error)
      record.status = 'error'
      record.error = parsed.message
      record.errorDetail = parsed.detail
      record.requestId = parsed.detail?.requestId ?? record.requestId
      record.rawResponse = parsed.detail?.raw ?? { error: { message: parsed.message } }
    } finally {
      stopElapsedTimer(key)
      inflightControllers.delete(key)
    }
  }

  function cancelTts(id: number) {
    const key = `tts:${id}`
    inflightControllers.get(key)?.abort()
    inflightControllers.delete(key)
    stopElapsedTimer(key)
    removeTtsRecord(id)
  }

  function removeTtsRecord(id: number) {
    const idx = ttsRecords.value.findIndex((item) => item.id === id)
    if (idx < 0) return
    const [removed] = ttsRecords.value.splice(idx, 1)
    if (removed.isManagedBlobUrl) releaseUrl(removed.audioUrl)
  }

  function reuseTtsRecord(record: PlaygroundTtsRecord) {
    ttsParams.model = record.model
    ttsParams.voice = record.voice
    ttsParams.responseFormat = record.responseFormat
    ttsParams.speed = record.speed
    ttsParams.instructions = record.instructions
    ttsParams.streamFormat = record.streamFormat
    ttsInput.value = record.input
  }

  async function rerunTtsRecord(record: PlaygroundTtsRecord) {
    reuseTtsRecord(record)
    await runTts(record.input)
  }

  function clearTtsRecords() {
    for (const record of [...ttsRecords.value]) {
      const key = `tts:${record.id}`
      inflightControllers.get(key)?.abort()
      inflightControllers.delete(key)
      stopElapsedTimer(key)
      if (record.isManagedBlobUrl) releaseUrl(record.audioUrl)
    }
    ttsRecords.value = []
  }

  // ============================================================
  // 3. 音色设计 (Voice Design)
  // ============================================================
  const voiceDesignParams = reactive<PlaygroundVoiceDesignParams>({
    model: '',
    ...PLAYGROUND_DEFAULT_VOICE_DESIGN_PARAMS,
  })
  const voiceDesignRecords = ref<PlaygroundVoiceDesignRecord[]>([])

  function appendDesignTrait(trait: string) {
    const current = voiceDesignParams.voiceDescription.trim()
    if (!current) {
      voiceDesignParams.voiceDescription = trait
      return
    }
    if (current.includes(trait)) return
    voiceDesignParams.voiceDescription = `${current}，${trait}`
  }

  async function runVoiceDesign() {
    if (!voiceDesignParams.model || !voiceDesignParams.voiceDescription.trim()) {
      return
    }
    if (!options.sender) {
      options.onError?.('当前环境未配置语音调试发送器')
      return
    }
    const id = nextId()
    const key = `design:${id}`
    const snapshot: PlaygroundVoiceDesignParams = { ...voiceDesignParams }
    const displayName = snapshot.voiceName.trim() || `设计音色 #${id}`
    const record = reactive<PlaygroundVoiceDesignRecord>({
      id,
      model: snapshot.model,
      voiceName: displayName,
      voiceDescription: snapshot.voiceDescription.trim(),
      previewText: snapshot.previewText.trim(),
      language: snapshot.language,
      responseFormat: snapshot.responseFormat,
      speed: snapshot.speed,
      status: 'running',
      elapsedSeconds: 0,
      audioUrl: '',
      rawResponse: null,
      error: '',
      errorDetail: null,
    })
    voiceDesignRecords.value.unshift(record)

    const controller = new AbortController()
    inflightControllers.set(key, controller)
    const finishTimer = startElapsedTimer(key, (elapsed) => {
      record.elapsedSeconds = elapsed
    })

    try {
      const result = await options.sender.designVoice({
        params: snapshot,
        signal: controller.signal,
      })
      record.elapsedSeconds = finishTimer()
      if (controller.signal.aborted) {
        if (result.isManagedBlobUrl) safeRevokeObjectUrl(result.audioUrl)
        removeVoiceDesignRecord(id)
        return
      }
      trackUrl(result.audioUrl, result.isManagedBlobUrl)
      record.voiceId = result.voiceId
      record.voiceName = result.voiceName || result.voiceId || displayName
      record.audioUrl = result.audioUrl || ''
      record.audioSizeBytes = result.audioSizeBytes
      record.isManagedBlobUrl = result.isManagedBlobUrl
      record.requestId = result.requestId
      record.previewError = result.previewError
      record.rawResponse = result.rawResponse ?? null
      record.status = 'done'

      if (result.voiceId) {
        registerCustomVoice({
          label: `${record.voiceName} (设计)`,
          value: result.voiceId,
          source: 'designed',
          description: record.voiceDescription,
          previewUrl: record.audioUrl || undefined,
          model: record.model,
        })
      }
    } catch (error) {
      record.elapsedSeconds = finishTimer()
      if (controller.signal.aborted || isAbortError(error)) {
        removeVoiceDesignRecord(id)
        return
      }
      const parsed = parsePlaygroundError(error)
      record.status = 'error'
      record.error = parsed.message
      record.errorDetail = parsed.detail
      record.requestId = parsed.detail?.requestId ?? record.requestId
      record.rawResponse = parsed.detail?.raw ?? { error: { message: parsed.message } }
    } finally {
      stopElapsedTimer(key)
      inflightControllers.delete(key)
    }
  }

  function cancelVoiceDesign(id: number) {
    const key = `design:${id}`
    inflightControllers.get(key)?.abort()
    inflightControllers.delete(key)
    stopElapsedTimer(key)
    removeVoiceDesignRecord(id)
  }

  function removeVoiceDesignRecord(id: number) {
    const idx = voiceDesignRecords.value.findIndex((item) => item.id === id)
    if (idx < 0) return
    const [removed] = voiceDesignRecords.value.splice(idx, 1)
    if (removed.isManagedBlobUrl) releaseUrl(removed.audioUrl)
  }

  function reuseVoiceDesignRecord(record: PlaygroundVoiceDesignRecord) {
    voiceDesignParams.model = record.model
    voiceDesignParams.voiceName = record.voiceName
    voiceDesignParams.voiceDescription = record.voiceDescription
    voiceDesignParams.previewText = record.previewText
    voiceDesignParams.language = record.language
    voiceDesignParams.responseFormat = record.responseFormat
    voiceDesignParams.speed = record.speed
  }

  async function rerunVoiceDesignRecord(record: PlaygroundVoiceDesignRecord) {
    reuseVoiceDesignRecord(record)
    await runVoiceDesign()
  }

  function clearVoiceDesignRecords() {
    for (const record of [...voiceDesignRecords.value]) {
      const key = `design:${record.id}`
      inflightControllers.get(key)?.abort()
      inflightControllers.delete(key)
      stopElapsedTimer(key)
      if (record.isManagedBlobUrl) releaseUrl(record.audioUrl)
    }
    voiceDesignRecords.value = []
  }

  // ============================================================
  // 4. 音色复刻 (Voice Cloning)
  // ============================================================
  const voiceCloneParams = reactive<PlaygroundVoiceCloneParams>({
    model: '',
    ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
  })
  let cloneReferenceBlob: Blob | null = null
  const voiceCloneRecords = ref<PlaygroundVoiceCloneRecord[]>([])
  const cloneRecording = ref(false)
  const cloneRecordingSeconds = ref(0)

  function clearCloneReference() {
    if (voiceCloneParams.referenceAudioUrl) {
      const stillReferenced = voiceCloneRecords.value.some(
        (r) => r.referenceAudioUrl === voiceCloneParams.referenceAudioUrl,
      )
      if (!stillReferenced) releaseUrl(voiceCloneParams.referenceAudioUrl)
    }
    cloneReferenceBlob = null
    voiceCloneParams.referenceAudioUrl = null
    voiceCloneParams.referenceAudioName = ''
  }

  function setCloneReferenceFile(file: File): boolean {
    if (!isValidAudioFile(file)) {
      options.onError?.(`不支持的音频文件类型:${file.name}`)
      return false
    }
    if (file.size > maxAudioBytes) {
      options.onError?.(`参考音频超过 ${maxAudioMB}MB 大小限制`)
      return false
    }
    clearCloneReference()
    cloneReferenceBlob = file
    voiceCloneParams.referenceAudioName = file.name
    voiceCloneParams.referenceAudioUrl = createManagedUrl(file) || null
    return true
  }

  function setCloneReferenceBlob(blob: Blob, fileName: string) {
    clearCloneReference()
    cloneReferenceBlob = blob
    voiceCloneParams.referenceAudioName = fileName
    voiceCloneParams.referenceAudioUrl = createManagedUrl(blob) || null
  }

  async function runVoiceClone() {
    if (!voiceCloneParams.model || !cloneReferenceBlob) return
    if (!options.sender) {
      options.onError?.('当前环境未配置语音调试发送器')
      return
    }
    const id = nextId()
    const key = `clone:${id}`
    const snapshot: PlaygroundVoiceCloneParams = { ...voiceCloneParams }
    const refBlob = cloneReferenceBlob
    const refFileName = snapshot.referenceAudioName || 'reference.wav'
    const displayName = snapshot.voiceName.trim() || `复刻音色 #${id}`
    const record = reactive<PlaygroundVoiceCloneRecord>({
      id,
      model: snapshot.model,
      voiceName: displayName,
      referenceAudioName: refFileName,
      referenceAudioUrl: snapshot.referenceAudioUrl ?? createManagedUrl(refBlob),
      referenceText: snapshot.referenceText.trim(),
      previewText: snapshot.previewText.trim(),
      language: snapshot.language,
      responseFormat: snapshot.responseFormat,
      removeNoise: snapshot.removeNoise,
      status: 'running',
      elapsedSeconds: 0,
      audioUrl: '',
      rawResponse: null,
      error: '',
      errorDetail: null,
    })
    voiceCloneRecords.value.unshift(record)

    const controller = new AbortController()
    inflightControllers.set(key, controller)
    const finishTimer = startElapsedTimer(key, (elapsed) => {
      record.elapsedSeconds = elapsed
    })

    try {
      const result = await options.sender.cloneVoice({
        params: snapshot,
        referenceAudioBlob: refBlob,
        referenceFileName: refFileName,
        signal: controller.signal,
      })
      record.elapsedSeconds = finishTimer()
      if (controller.signal.aborted) {
        if (result.isManagedBlobUrl) safeRevokeObjectUrl(result.audioUrl)
        removeVoiceCloneRecord(id)
        return
      }
      trackUrl(result.audioUrl, result.isManagedBlobUrl)
      record.voiceId = result.voiceId
      record.voiceName = result.voiceName || result.voiceId || displayName
      record.audioUrl = result.audioUrl || ''
      record.audioSizeBytes = result.audioSizeBytes
      record.isManagedBlobUrl = result.isManagedBlobUrl
      record.requestId = result.requestId
      record.previewError = result.previewError
      record.rawResponse = result.rawResponse ?? null
      record.status = 'done'

      if (result.voiceId) {
        registerCustomVoice({
          label: `${record.voiceName} (复刻)`,
          value: result.voiceId,
          source: 'cloned',
          description: record.referenceText || `来自 ${record.referenceAudioName}`,
          previewUrl: record.audioUrl || undefined,
          model: record.model,
        })
      }
    } catch (error) {
      record.elapsedSeconds = finishTimer()
      if (controller.signal.aborted || isAbortError(error)) {
        removeVoiceCloneRecord(id)
        return
      }
      const parsed = parsePlaygroundError(error)
      record.status = 'error'
      record.error = parsed.message
      record.errorDetail = parsed.detail
      record.requestId = parsed.detail?.requestId ?? record.requestId
      record.rawResponse = parsed.detail?.raw ?? { error: { message: parsed.message } }
    } finally {
      stopElapsedTimer(key)
      inflightControllers.delete(key)
    }
  }

  function cancelVoiceClone(id: number) {
    const key = `clone:${id}`
    inflightControllers.get(key)?.abort()
    inflightControllers.delete(key)
    stopElapsedTimer(key)
    removeVoiceCloneRecord(id)
  }

  function removeVoiceCloneRecord(id: number) {
    const idx = voiceCloneRecords.value.findIndex((item) => item.id === id)
    if (idx < 0) return
    const [removed] = voiceCloneRecords.value.splice(idx, 1)
    if (removed.isManagedBlobUrl) releaseUrl(removed.audioUrl)
    if (
      removed.referenceAudioUrl &&
      removed.referenceAudioUrl !== voiceCloneParams.referenceAudioUrl &&
      !voiceCloneRecords.value.some((item) => item.referenceAudioUrl === removed.referenceAudioUrl)
    ) {
      releaseUrl(removed.referenceAudioUrl)
    }
  }

  function reuseVoiceCloneRecord(record: PlaygroundVoiceCloneRecord) {
    voiceCloneParams.model = record.model
    voiceCloneParams.voiceName = record.voiceName
    voiceCloneParams.referenceText = record.referenceText
    voiceCloneParams.previewText = record.previewText
    voiceCloneParams.language = record.language
    voiceCloneParams.responseFormat = record.responseFormat
    voiceCloneParams.removeNoise = record.removeNoise
  }

  function clearVoiceCloneRecords() {
    for (const record of [...voiceCloneRecords.value]) {
      const key = `clone:${record.id}`
      inflightControllers.get(key)?.abort()
      inflightControllers.delete(key)
      stopElapsedTimer(key)
      if (record.isManagedBlobUrl) releaseUrl(record.audioUrl)
      if (
        record.referenceAudioUrl &&
        record.referenceAudioUrl !== voiceCloneParams.referenceAudioUrl
      ) {
        releaseUrl(record.referenceAudioUrl)
      }
    }
    voiceCloneRecords.value = []
  }

  // ===== 浏览器麦克风录音器(ASR 与音色复刻复用) =====
  let activeRecorder: MediaRecorder | null = null
  let activeRecorderStream: MediaStream | null = null
  let activeRecorderTimer: ReturnType<typeof setInterval> | undefined

  function cleanupRecorderStream() {
    if (activeRecorderTimer !== undefined) {
      clearInterval(activeRecorderTimer)
      activeRecorderTimer = undefined
    }
    if (activeRecorderStream) {
      activeRecorderStream.getTracks().forEach((track) => track.stop())
      activeRecorderStream = null
    }
    activeRecorder = null
    asrRecording.value = false
    cloneRecording.value = false
  }

  async function startRecording(target: 'asr' | 'clone') {
    if (activeRecorder) {
      stopRecording()
      return
    }
    if (
      typeof navigator === 'undefined' ||
      !navigator.mediaDevices?.getUserMedia ||
      typeof MediaRecorder === 'undefined'
    ) {
      options.onError?.('当前浏览器环境不支持麦克风录音，请改用上传音频文件')
      return
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      const preferredMime = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus'].find(
        (type) => typeof MediaRecorder.isTypeSupported === 'function' && MediaRecorder.isTypeSupported(type),
      )
      const recorder = preferredMime
        ? new MediaRecorder(stream, { mimeType: preferredMime })
        : new MediaRecorder(stream)
      const chunks: BlobPart[] = []

      recorder.ondataavailable = (event) => {
        if (event.data && event.data.size > 0) chunks.push(event.data)
      }
      recorder.onstop = () => {
        const mime = recorder.mimeType || preferredMime || 'audio/webm'
        const ext = mime.includes('ogg') ? 'ogg' : 'webm'
        const blob = new Blob(chunks, { type: mime })
        const fileName = `${target === 'asr' ? 'mic-asr' : 'mic-clone'}-${Date.now()}.${ext}`
        if (blob.size > 0) {
          if (target === 'asr') setAsrAudioBlob(blob, fileName)
          else setCloneReferenceBlob(blob, fileName)
        }
        cleanupRecorderStream()
      }
      recorder.onerror = () => {
        options.onError?.('录音过程中发生异常，请重试')
        cleanupRecorderStream()
      }

      activeRecorder = recorder
      activeRecorderStream = stream
      if (target === 'asr') {
        asrRecording.value = true
        asrRecordingSeconds.value = 0
      } else {
        cloneRecording.value = true
        cloneRecordingSeconds.value = 0
      }

      const startedAt = Date.now()
      activeRecorderTimer = setInterval(() => {
        const sec = Math.floor((Date.now() - startedAt) / 1000)
        if (target === 'asr') asrRecordingSeconds.value = sec
        else cloneRecordingSeconds.value = sec
      }, 250)

      recorder.start()
    } catch {
      cleanupRecorderStream()
      options.onError?.('无法获取麦克风权限，请在浏览器中允许麦克风访问或改用文件上传')
    }
  }

  function stopRecording() {
    if (activeRecorder && activeRecorder.state !== 'inactive') {
      activeRecorder.stop()
    } else {
      cleanupRecorderStream()
    }
  }

  function toggleAsrRecording() {
    if (asrRecording.value) stopRecording()
    else void startRecording('asr')
  }

  function toggleCloneRecording() {
    if (cloneRecording.value) stopRecording()
    else void startRecording('clone')
  }

  // ===== 跨子能力快捷复用音色 =====
  function useVoiceInTts(voiceId: string) {
    ttsParams.voice = voiceId
    setSubMode('tts')
  }

  // ===== 聚合进行中任务数(供 LmPlayground 顶栏页签脉冲角标提示) =====
  const activeCount = computed(() => {
    const asrRunning = asrRecords.value.filter((item) => item.status === 'running').length
    const ttsRunning = ttsRecords.value.filter((item) => item.status === 'running').length
    const designRunning = voiceDesignRecords.value.filter((item) => item.status === 'running').length
    const cloneRunning = voiceCloneRecords.value.filter((item) => item.status === 'running').length
    return asrRunning + ttsRunning + designRunning + cloneRunning
  })

  function resetCurrentParams() {
    if (subMode.value === 'asr') {
      Object.assign(asrParams, PLAYGROUND_DEFAULT_ASR_PARAMS)
    } else if (subMode.value === 'tts') {
      Object.assign(ttsParams, PLAYGROUND_DEFAULT_TTS_PARAMS)
    } else if (subMode.value === 'voice-design') {
      Object.assign(voiceDesignParams, PLAYGROUND_DEFAULT_VOICE_DESIGN_PARAMS)
    } else if (subMode.value === 'voice-clone') {
      clearCloneReference()
      Object.assign(voiceCloneParams, PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS)
    }
  }

  if (getCurrentScope()) {
    onScopeDispose(() => {
      for (const controller of inflightControllers.values()) {
        controller.abort()
      }
      inflightControllers.clear()
      for (const timer of elapsedTimers.values()) {
        clearInterval(timer)
      }
      elapsedTimers.clear()
      cleanupRecorderStream()
      activeVoiceRequest.value?.abort()
      activeVoiceRequest.value = null
      for (const url of managedUrls) {
        safeRevokeObjectUrl(url)
      }
      managedUrls.clear()
    })
  }

  return {
    subMode,
    hasRestoredSubMode,
    setSubMode,
    activeCount,
    customVoices,
    uploadedVoices,
    allCustomVoices,
    remotePresetVoices,
    voicesLoading,
    voicesLoaded,
    voicesError,
    voiceCapabilities,
    canRefreshVoices,
    voiceOptions,
    resetVoices,
    loadVoices,
    deleteVoice,
    useVoiceInTts,
    resetCurrentParams,

    // ASR
    asrParams,
    asrFileName,
    asrFileSize,
    asrAudioUrl,
    asrRecords,
    asrRecording,
    asrRecordingSeconds,
    setAsrAudioFile,
    clearAsrAudio,
    toggleAsrRecording,
    runAsr,
    cancelAsr,
    removeAsrRecord,
    reuseAsrRecord,
    clearAsrRecords,

    // TTS
    ttsParams,
    ttsInput,
    ttsRecords,
    runTts,
    cancelTts,
    removeTtsRecord,
    reuseTtsRecord,
    rerunTtsRecord,
    clearTtsRecords,

    // Voice Design
    voiceDesignParams,
    voiceDesignRecords,
    appendDesignTrait,
    runVoiceDesign,
    cancelVoiceDesign,
    removeVoiceDesignRecord,
    reuseVoiceDesignRecord,
    rerunVoiceDesignRecord,
    clearVoiceDesignRecords,

    // Voice Clone
    voiceCloneParams,
    voiceCloneRecords,
    cloneRecording,
    cloneRecordingSeconds,
    setCloneReferenceFile,
    clearCloneReference,
    toggleCloneRecording,
    runVoiceClone,
    cancelVoiceClone,
    removeVoiceCloneRecord,
    reuseVoiceCloneRecord,
    clearVoiceCloneRecords,
  }
}
