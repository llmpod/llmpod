import { computed, getCurrentScope, onScopeDispose, reactive, ref, shallowRef } from 'vue'
import { parsePlaygroundError } from './parse-error'
import {
  createTtsStreamPlayer,
  StreamingAudioChunkParser,
  type TtsStreamPlayer,
} from './audio/tts-stream'
import { safeRevokeObjectUrl } from './shared/media-utils'
import {
  resolveEffectiveTtsFormat,
  resolveEffectiveTtsSpeed,
  validateRefAudioUrl,
} from './shared/tts-payload'
import {
  PLAYGROUND_AUDIO_SUB_MODES,
  type PlaygroundAsrParams,
  type PlaygroundAsrRecord,
  type PlaygroundAsrSegment,
  type PlaygroundAudioOutputFormat,
  type PlaygroundAudioSender,
  type PlaygroundAudioSubMode,
  type PlaygroundAudioVoiceOption,
  type PlaygroundModelOption,
  type PlaygroundTtsParams,
  type PlaygroundTtsRecord,
  type PlaygroundTtsRefAudioSource,
  type PlaygroundTtsStreamFormat,
  type PlaygroundUploadedVoice,
  type PlaygroundVoiceCloneParams,
  type PlaygroundVoiceCloneRecord,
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
  synthesisMode: 'custom-voice',
  voice: '',
  instructions: '',
  voiceDesignInstructions: '',
  refAudioSource: 'local',
  refAudioUrl: '',
  refAudioLocalUrl: null,
  refAudioLocalName: '',
  refText: '',
  streamFormat: 'none',
  responseFormat: 'mp3',
  speed: 1,
  sampleRate: null,
  seed: '',
  maxNewTokens: '',
}

/** 音色上传默认参数。 */
export const PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS: Omit<PlaygroundVoiceCloneParams, 'model'> = {
  voiceName: '',
  referenceAudioUrl: null,
  referenceAudioName: '',
  referenceText: '',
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
    if (!raw) return null
    if (raw === 'voice-design') return 'tts'
    if ((PLAYGROUND_AUDIO_SUB_MODES as readonly string[]).includes(raw)) {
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

interface TtsLiveEntry {
  player: TtsStreamPlayer
  parser: StreamingAudioChunkParser
  completed: boolean
  disposed: boolean
}

interface SessionVoiceMeta {
  name?: string
  description?: string
  model?: string
}

export function useAudioPlayground(options: UseAudioPlaygroundOptions = {}) {
  const maxAudioMB = options.maxAudioMB ?? 32
  const maxAudioBytes = maxAudioMB * 1024 * 1024

  const restoredSubMode = readSavedAudioSubMode(options.subModeStorageKey)
  const hasRestoredSubMode = restoredSubMode !== null
  const subMode = ref<PlaygroundAudioSubMode>(restoredSubMode ?? 'asr')

  function setSubMode(next: PlaygroundAudioSubMode) {
    stopAllActivePlayback()
    subMode.value = next
    writeSavedAudioSubMode(options.subModeStorageKey, next)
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

  function validateAudioFile(file: File, label = '音频文件'): boolean {
    if (file.size <= 0) {
      options.onError?.('音频文件为空，请重新选择')
      return false
    }
    if (!isValidAudioFile(file)) {
      options.onError?.(`不支持的音频文件类型:${file.name}`)
      return false
    }
    if (file.size > maxAudioBytes) {
      options.onError?.(`${label}超过 ${maxAudioMB}MB 大小限制`)
      return false
    }
    return true
  }

  // ===== 音色列表与会话元信息 =====
  const uploadedVoices = ref<PlaygroundUploadedVoice[]>([])
  const remotePresetVoices = ref<string[]>([])
  const voicesLoading = ref(false)
  const voicesLoaded = ref(false)
  const voicesError = ref('')
  const activeVoiceRequest = shallowRef<AbortController | null>(null)
  let voiceRequestSeq = 0
  const sessionVoiceMeta = ref<Record<string, SessionVoiceMeta>>({})
  const pendingVoiceId = ref<string | null>(null)

  /** 音色管理能力声明(旧 mock 缺省时按方法是否存在推断)。 */
  const voiceCapabilities = computed(() => {
    if (options.sender?.voiceCapabilities) return options.sender.voiceCapabilities
    return {
      canQueryPresets: Boolean(options.sender?.listVoices),
      canDelete: Boolean(options.sender?.deleteVoice),
      sharedPlatformKey: false,
    }
  })
  const canRefreshVoices = computed(() => Boolean(options.sender?.listVoices))

  /** 当前可选音色:自定义音色在前、模型预置音色在后;不再回落内置预设。 */
  const voiceOptions = computed<PlaygroundAudioVoiceOption[]>(() => {
    const customOptions: PlaygroundAudioVoiceOption[] = uploadedVoices.value.map((item) => {
      const meta = sessionVoiceMeta.value[item.id]
      return {
        label: item.name,
        value: item.id,
        source: 'uploaded',
        ...(meta?.description
          ? { description: meta.description }
          : item.createdAt
            ? { description: `注册于 ${item.createdAt}` }
            : {}),
        ...(meta?.model ? { model: meta.model } : {}),
      }
    })
    const presetOptions: PlaygroundAudioVoiceOption[] = remotePresetVoices.value.map((voice) => ({
      label: voice,
      value: voice,
      source: 'preset',
    }))
    return [...customOptions, ...presetOptions]
  })

  function clearVoiceListForReload() {
    voiceRequestSeq += 1
    activeVoiceRequest.value?.abort()
    activeVoiceRequest.value = null
    voicesLoading.value = false
    remotePresetVoices.value = []
    uploadedVoices.value = []
    voicesError.value = ''
    voicesLoaded.value = false
  }

  function resetVoices() {
    clearVoiceListForReload()
    ttsParams.voice = ''
    sessionVoiceMeta.value = {}
    pendingVoiceId.value = null
  }

  /**
   * 拉取当前模型音色列表:使用请求序号 + AbortController 严格忽略迟到响应。
   * 无有效 model 时不发请求直接返回 false;失败清空当前列表,绝不回落旧模型/旧 Key/内置列表。
   */
  async function loadVoices(
    model?: string,
    loadOptions?: { preferredVoiceId?: string },
  ): Promise<boolean> {
    if (!options.sender?.listVoices) return false
    const trimmedModel = typeof model === 'string' ? model.trim() : ''
    if (!trimmedModel) return false
    const seq = ++voiceRequestSeq
    activeVoiceRequest.value?.abort()
    const controller = new AbortController()
    activeVoiceRequest.value = controller
    voicesLoading.value = true
    voicesError.value = ''
    try {
      const result = await options.sender.listVoices({
        model: trimmedModel,
        signal: controller.signal,
      })
      if (seq !== voiceRequestSeq || controller.signal.aborted) return false
      const nextPresets = Array.isArray(result.voices)
        ? result.voices.filter((item): item is string => typeof item === 'string' && item !== '')
        : []
      const nextUploaded = Array.isArray(result.uploadedVoices) ? result.uploadedVoices : []
      remotePresetVoices.value = nextPresets
      uploadedVoices.value = nextUploaded
      voicesLoaded.value = true
      voicesError.value = ''
      const isValidVoice = (id: string | null | undefined): boolean => {
        if (!id) return false
        const trimmed = id.trim()
        if (!trimmed) return false
        return (
          nextPresets.includes(trimmed) || nextUploaded.some((item) => item.id === trimmed)
        )
      }
      const preferred = loadOptions?.preferredVoiceId?.trim()
      if (preferred && isValidVoice(preferred)) {
        ttsParams.voice = preferred
      } else if (isValidVoice(ttsParams.voice)) {
        ttsParams.voice = ttsParams.voice.trim()
      } else if (nextPresets.length > 0) {
        ttsParams.voice = nextPresets[0]
      } else if (nextUploaded.length > 0) {
        ttsParams.voice = nextUploaded[0].id
      } else {
        ttsParams.voice = ''
      }
      return true
    } catch (error) {
      if (seq !== voiceRequestSeq || controller.signal.aborted || isAbortError(error)) {
        return false
      }
      const parsed = parsePlaygroundError(error)
      const previousIds = new Set<string>([
        ...remotePresetVoices.value,
        ...uploadedVoices.value.map((item) => item.id),
      ])
      remotePresetVoices.value = []
      uploadedVoices.value = []
      voicesLoaded.value = false
      voicesError.value = parsed.message
      if (ttsParams.voice && previousIds.has(ttsParams.voice)) {
        ttsParams.voice = ''
      }
      return false
    } finally {
      if (seq === voiceRequestSeq && activeVoiceRequest.value === controller) {
        activeVoiceRequest.value = null
        voicesLoading.value = false
      }
    }
  }

  async function deleteVoice(voiceId: string): Promise<boolean> {
    if (!options.sender?.deleteVoice) {
      options.onError?.('当前环境不支持删除音色')
      return false
    }
    const id = typeof voiceId === 'string' ? voiceId.trim() : ''
    if (!id) {
      options.onError?.('请提供要删除的音色 ID')
      return false
    }
    try {
      const result = await options.sender.deleteVoice(id)
      if (!result.success) {
        options.onError?.('删除音色失败，请稍后重试')
        return false
      }
      uploadedVoices.value = uploadedVoices.value.filter((item) => item.id !== id)
      if (ttsParams.voice === id) ttsParams.voice = ''
      const model = ttsParams.model.trim()
      if (model) await loadVoices(model)
      return true
    } catch (error) {
      const parsed = parsePlaygroundError(error)
      options.onError?.(parsed.message)
      return false
    }
  }

  // ============================================================
  // 1. 语音合成 (TTS) 参数与状态
  // ============================================================
  const ttsParams = reactive<PlaygroundTtsParams>({
    model: '',
    ...PLAYGROUND_DEFAULT_TTS_PARAMS,
  })
  const ttsInput = ref('')
  const ttsRecords = ref<PlaygroundTtsRecord[]>([])
  const ttsRecordRefBlobs = new Map<number, Blob>()
  const ttsLiveEntries = new Map<number, TtsLiveEntry>()
  const playbackStopSeq = ref(0)
  let ttsRefAudioBlob: Blob | null = null
  const stashedSpeed = ref<number | null>(null)
  const autoAdjustedFormatFrom = ref<PlaygroundAudioOutputFormat | null>(null)

  function disposeTtsLiveEntry(id: number) {
    const entry = ttsLiveEntries.get(id)
    if (!entry) return
    ttsLiveEntries.delete(id)
    entry.disposed = true
    try {
      entry.player.dispose()
    } catch {
      // 释放播放器失败可忽略
    }
    const record = ttsRecords.value.find((item) => item.id === id)
    if (record) {
      record.liveActive = false
      record.livePlaying = false
    }
  }

  function stopAllActivePlayback() {
    for (const [id, entry] of [...ttsLiveEntries.entries()]) {
      ttsLiveEntries.delete(id)
      entry.disposed = true
      try {
        entry.player.handoffToFile()
      } catch {
        // 停止播放器失败可忽略
      }
      const record = ttsRecords.value.find((item) => item.id === id)
      if (record) {
        record.liveActive = false
        record.livePlaying = false
      }
    }
    playbackStopSeq.value += 1
  }

  function clearTtsRefAudioFile() {
    const currentUrl = ttsParams.refAudioLocalUrl
    ttsRefAudioBlob = null
    ttsParams.refAudioLocalUrl = null
    ttsParams.refAudioLocalName = ''
    ttsParams.refText = ''
    if (currentUrl) {
      const stillReferenced = ttsRecords.value.some(
        (item) => item.refAudioLocalUrl === currentUrl,
      )
      if (!stillReferenced) releaseUrl(currentUrl)
    }
  }

  function setTtsRefAudioFile(file: File): boolean {
    if (!validateAudioFile(file, '参考音频')) return false
    clearTtsRefAudioFile()
    ttsRefAudioBlob = file
    ttsParams.refAudioLocalName = file.name
    ttsParams.refAudioLocalUrl = createManagedUrl(file) || null
    ttsParams.refText = ''
    return true
  }

  function setTtsRefAudioSource(source: PlaygroundTtsRefAudioSource) {
    ttsParams.refAudioSource = source
    ttsParams.refText = ''
  }

  function setTtsStreamFormat(next: PlaygroundTtsStreamFormat) {
    const previous = ttsParams.streamFormat
    if (previous === next) return
    if (previous === 'none' && next !== 'none') {
      stashedSpeed.value = ttsParams.speed
      ttsParams.speed = 1
      if (ttsParams.responseFormat !== 'pcm' && ttsParams.responseFormat !== 'wav') {
        autoAdjustedFormatFrom.value = ttsParams.responseFormat
        ttsParams.responseFormat = 'wav'
      } else {
        autoAdjustedFormatFrom.value = null
      }
    } else if (previous !== 'none' && next === 'none') {
      if (stashedSpeed.value !== null) {
        ttsParams.speed = stashedSpeed.value
        stashedSpeed.value = null
      }
      if (autoAdjustedFormatFrom.value !== null) {
        ttsParams.responseFormat = autoAdjustedFormatFrom.value
        autoAdjustedFormatFrom.value = null
      }
    }
    ttsParams.streamFormat = next
  }

  function setTtsResponseFormat(next: PlaygroundAudioOutputFormat) {
    ttsParams.responseFormat = next
    if (ttsParams.streamFormat !== 'none') {
      autoAdjustedFormatFrom.value = null
    }
  }

  function appendVoiceDesignTrait(trait: string) {
    const current = ttsParams.voiceDesignInstructions.trim()
    if (!current) {
      ttsParams.voiceDesignInstructions = trait
      return
    }
    if (current.includes(trait)) return
    ttsParams.voiceDesignInstructions = `${current}，${trait}`
  }

  function toggleTtsLivePlay(id: number) {
    const entry = ttsLiveEntries.get(id)
    if (!entry) return
    if (entry.player.playing) entry.player.pause()
    else entry.player.resume()
  }

  function toggleTtsLiveMute(id: number) {
    const entry = ttsLiveEntries.get(id)
    if (!entry) return
    entry.player.setMuted(!entry.player.muted)
  }

  function handoffTtsLiveToFile(id: number) {
    const entry = ttsLiveEntries.get(id)
    if (!entry) return
    ttsLiveEntries.delete(id)
    entry.disposed = true
    try {
      entry.player.handoffToFile()
    } catch {
      // 接管文件失败可忽略
    }
    const record = ttsRecords.value.find((item) => item.id === id)
    if (record) {
      record.liveActive = false
      record.livePlaying = false
    }
  }

  async function runTts(overrideInput?: string) {
    const text = (overrideInput ?? ttsInput.value).trim()
    if (!text || !ttsParams.model) return
    if (!options.sender) {
      options.onError?.('当前环境未配置语音调试发送器')
      return
    }
    const snapshot: PlaygroundTtsParams = { ...ttsParams }
    if (snapshot.synthesisMode === 'base' && snapshot.refAudioSource === 'url') {
      const validation = validateRefAudioUrl(snapshot.refAudioUrl)
      if (!validation.ok) {
        options.onError?.(`参考音频链接无效：${validation.reason}`)
        return
      }
    }
    stopAllActivePlayback()
    const id = nextId()
    const key = `tts:${id}`
    const effectiveFormat = resolveEffectiveTtsFormat(
      snapshot.responseFormat,
      snapshot.streamFormat,
    )
    const effectiveSpeed = resolveEffectiveTtsSpeed(snapshot.speed, snapshot.streamFormat)
    const isLocalRef =
      snapshot.synthesisMode === 'base' && snapshot.refAudioSource === 'local'
    const refBlob = isLocalRef ? ttsRefAudioBlob : null
    if (isLocalRef && refBlob) {
      ttsRecordRefBlobs.set(id, refBlob)
    }
    const record = reactive<PlaygroundTtsRecord>({
      id,
      model: snapshot.model,
      input: text,
      synthesisMode: snapshot.synthesisMode,
      voice: typeof snapshot.voice === 'string' ? snapshot.voice : '',
      instructions: snapshot.instructions,
      voiceDesignInstructions: snapshot.voiceDesignInstructions,
      refAudioSource: snapshot.refAudioSource,
      refAudioUrl: snapshot.refAudioUrl,
      ...(snapshot.refAudioLocalUrl ? { refAudioLocalUrl: snapshot.refAudioLocalUrl } : {}),
      refAudioLocalName: snapshot.refAudioLocalName,
      refText: snapshot.refText,
      responseFormat: effectiveFormat,
      speed: effectiveSpeed,
      streamFormat: snapshot.streamFormat,
      sampleRate: snapshot.sampleRate,
      seed: snapshot.seed,
      maxNewTokens: snapshot.maxNewTokens,
      status: 'running',
      createdAt: Date.now(),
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

    // 点击调用栈同步初始化流式解析器与 Web Audio 播放器
    let parser: StreamingAudioChunkParser | null = null
    if (snapshot.streamFormat !== 'none') {
      const parserFormat = effectiveFormat === 'pcm' ? 'pcm' : 'wav'
      parser = new StreamingAudioChunkParser(parserFormat, {
        sampleRate: snapshot.sampleRate ?? 24000,
        channels: 1,
      })
      const player = createTtsStreamPlayer((state) => {
        const entry = ttsLiveEntries.get(id)
        if (!entry || entry.player !== player) return
        if (!state.supported) {
          record.liveActive = false
          return
        }
        record.livePlaying = state.playing
        record.liveMuted = state.muted
        record.liveCurrentTime = state.playedSeconds
        if (state.totalDuration !== null) record.liveTotalDuration = state.totalDuration
        record.liveActive = state.active
        if (!state.active && entry.completed && !entry.disposed) {
          entry.disposed = true
          ttsLiveEntries.delete(id)
          player.dispose()
        }
      })
      const entry: TtsLiveEntry = { player, parser, completed: false, disposed: false }
      ttsLiveEntries.set(id, entry)
      player.init()
      if (!player.supported) {
        ttsLiveEntries.delete(id)
        record.liveActive = false
      } else {
        record.liveActive = player.active
        record.livePlaying = player.playing
        record.liveMuted = player.muted
        record.liveCurrentTime = player.playedSeconds
      }
    }

    let receivedChunks = 0
    let receivedBytes = 0

    try {
      const result = await options.sender.synthesize({
        params: snapshot,
        input: text,
        refAudioBlob: refBlob,
        signal: controller.signal,
        onChunkProgress: (info) => {
          if (controller.signal.aborted) return
          receivedChunks = info.chunks
          receivedBytes = info.bytes
          record.streamChunks = info.chunks
          record.streamBytes = info.bytes
        },
        onAudioChunk: (info) => {
          if (controller.signal.aborted) return
          const bytes = info.bytes
          receivedChunks += 1
          receivedBytes += bytes.length
          record.streamChunks = receivedChunks
          record.streamBytes = receivedBytes
          if (!parser) return
          const decoded = parser.push(bytes, {
            ...(info.sampleRate !== undefined ? { sampleRate: info.sampleRate } : {}),
            ...(info.channels !== undefined ? { channels: info.channels } : {}),
          })
          if (decoded) {
            const entry = ttsLiveEntries.get(id)
            if (entry && entry.player.supported) {
              entry.player.pushPcm(decoded.channels, decoded.sampleRate)
            }
          }
        },
      })
      record.elapsedSeconds = finishTimer()
      if (controller.signal.aborted) {
        disposeTtsLiveEntry(id)
        ttsRecordRefBlobs.delete(id)
        if (result.isManagedBlobUrl) safeRevokeObjectUrl(result.audioUrl)
        if (result.isManagedDownloadUrl && result.downloadUrl) {
          safeRevokeObjectUrl(result.downloadUrl)
        }
        removeTtsRecord(id)
        return
      }
      trackUrl(result.audioUrl, result.isManagedBlobUrl)
      if (result.downloadUrl) trackUrl(result.downloadUrl, result.isManagedDownloadUrl)
      record.audioUrl = result.audioUrl
      record.downloadUrl = result.downloadUrl
      record.downloadMime = result.downloadMime
      record.audioSizeBytes = result.audioSizeBytes
      record.isManagedBlobUrl = result.isManagedBlobUrl
      record.isManagedDownloadUrl = result.isManagedDownloadUrl
      record.truncated = result.truncated === true
      record.requestId = result.requestId
      record.rawResponse = result.rawResponse ?? null
      record.status = 'done'

      const entry = ttsLiveEntries.get(id)
      if (entry) {
        const finalized = entry.parser.finalize()
        const duration = finalized.durationSeconds > 0 ? finalized.durationSeconds : undefined
        if (duration !== undefined) record.liveTotalDuration = duration
        entry.completed = true
        entry.player.markStreamComplete(duration)
        record.liveActive = entry.player.active && ttsLiveEntries.has(id)
        if (ttsLiveEntries.has(id)) {
          record.livePlaying = entry.player.playing
          record.liveCurrentTime = entry.player.playedSeconds
        }
      }
    } catch (error) {
      record.elapsedSeconds = finishTimer()
      disposeTtsLiveEntry(id)
      if (controller.signal.aborted || isAbortError(error)) {
        ttsRecordRefBlobs.delete(id)
        removeTtsRecord(id)
        return
      }
      const parsed = parsePlaygroundError(error)
      record.status = 'error'
      record.liveActive = false
      record.livePlaying = false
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
    const key = `tts:${id}`
    inflightControllers.get(key)?.abort()
    inflightControllers.delete(key)
    stopElapsedTimer(key)
    disposeTtsLiveEntry(id)
    const idx = ttsRecords.value.findIndex((item) => item.id === id)
    if (idx < 0) {
      ttsRecordRefBlobs.delete(id)
      return
    }
    const [removed] = ttsRecords.value.splice(idx, 1)
    ttsRecordRefBlobs.delete(id)
    if (removed.isManagedBlobUrl) releaseUrl(removed.audioUrl)
    if (removed.isManagedDownloadUrl && removed.downloadUrl) releaseUrl(removed.downloadUrl)
    if (
      removed.refAudioLocalUrl &&
      removed.refAudioLocalUrl !== ttsParams.refAudioLocalUrl &&
      !ttsRecords.value.some((item) => item.refAudioLocalUrl === removed.refAudioLocalUrl)
    ) {
      releaseUrl(removed.refAudioLocalUrl)
    }
  }

  function reuseTtsRecord(record: PlaygroundTtsRecord) {
    ttsParams.model = record.model
    ttsParams.synthesisMode = record.synthesisMode
    ttsParams.voice = record.voice
    ttsParams.instructions = record.instructions
    ttsParams.voiceDesignInstructions = record.voiceDesignInstructions
    ttsParams.refAudioSource = record.refAudioSource
    ttsParams.refAudioUrl = record.refAudioUrl
    ttsParams.refAudioLocalName = record.refAudioLocalName
    ttsParams.streamFormat = record.streamFormat
    ttsParams.responseFormat = record.responseFormat
    ttsParams.speed = record.speed
    ttsParams.sampleRate = record.sampleRate
    ttsParams.seed = record.seed
    ttsParams.maxNewTokens = record.maxNewTokens
    if (record.synthesisMode === 'base' && record.refAudioSource === 'local') {
      const savedBlob = ttsRecordRefBlobs.get(record.id) ?? null
      ttsRefAudioBlob = savedBlob
      ttsParams.refAudioLocalUrl =
        record.refAudioLocalUrl ?? (savedBlob ? createManagedUrl(savedBlob) : null)
    } else {
      ttsRefAudioBlob = null
      ttsParams.refAudioLocalUrl = record.refAudioLocalUrl ?? null
    }
    ttsParams.refText = record.refText
    stashedSpeed.value = null
    autoAdjustedFormatFrom.value = null
    ttsInput.value = record.input
  }

  async function rerunTtsRecord(record: PlaygroundTtsRecord) {
    reuseTtsRecord(record)
    await runTts(record.input)
  }

  /** 对失败的 TTS 记录执行原地重试:先回填参数(保住本地参考音频 Blob),再移除旧失败项并重新发起合成。 */
  async function retryTtsRecord(record: PlaygroundTtsRecord) {
    reuseTtsRecord(record)
    removeTtsRecord(record.id)
    await runTts(record.input)
  }

  function clearTtsRecords() {
    const refUrls = new Set<string>()
    for (const record of [...ttsRecords.value]) {
      const key = `tts:${record.id}`
      inflightControllers.get(key)?.abort()
      inflightControllers.delete(key)
      stopElapsedTimer(key)
      disposeTtsLiveEntry(record.id)
      ttsRecordRefBlobs.delete(record.id)
      if (record.isManagedBlobUrl) releaseUrl(record.audioUrl)
      if (record.isManagedDownloadUrl && record.downloadUrl) releaseUrl(record.downloadUrl)
      if (record.refAudioLocalUrl) refUrls.add(record.refAudioLocalUrl)
    }
    ttsRecords.value = []
    for (const url of refUrls) {
      if (url !== ttsParams.refAudioLocalUrl) releaseUrl(url)
    }
  }

  // ============================================================
  // 2. 语音识别 (ASR)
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
  const asrRecordBlobs = new Map<number, Blob>()
  const asrRecording = ref(false)
  const asrRecordingSeconds = ref(0)

  function clearAsrAudio() {
    if (asrAudioUrl.value) {
      const stillReferenced = asrRecords.value.some((r) => r.audioUrl === asrAudioUrl.value)
      if (!stillReferenced) releaseUrl(asrAudioUrl.value)
    }
    asrAudioBlob = null
    asrAudioUrl.value = null
    asrFileName.value = ''
    asrFileSize.value = 0
  }

  function setAsrAudioFile(file: File): boolean {
    if (!validateAudioFile(file, '音频文件')) return false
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
    asrRecordBlobs.set(id, blob)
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
      createdAt: Date.now(),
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
    if (idx < 0) {
      asrRecordBlobs.delete(id)
      return
    }
    const [removed] = asrRecords.value.splice(idx, 1)
    asrRecordBlobs.delete(id)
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
    const savedBlob = asrRecordBlobs.get(record.id) ?? null
    if (savedBlob) {
      const previousUrl = asrAudioUrl.value
      const nextUrl = record.audioUrl || createManagedUrl(savedBlob) || null
      asrAudioBlob = savedBlob
      asrFileName.value = record.fileName
      asrFileSize.value = record.fileSize
      asrAudioUrl.value = nextUrl
      if (
        previousUrl &&
        previousUrl !== nextUrl &&
        !asrRecords.value.some((item) => item.audioUrl === previousUrl)
      ) {
        releaseUrl(previousUrl)
      }
    }
  }

  /** 对失败的 ASR 记录执行原地重试:先恢复音频 Blob 与参数,再移除旧失败项并重新识别。 */
  async function retryAsrRecord(record: PlaygroundAsrRecord) {
    reuseAsrRecord(record)
    if (!asrAudioBlob) return
    removeAsrRecord(record.id)
    await runAsr()
  }

  function clearAsrRecords() {
    for (const record of [...asrRecords.value]) {
      const key = `asr:${record.id}`
      inflightControllers.get(key)?.abort()
      inflightControllers.delete(key)
      stopElapsedTimer(key)
      asrRecordBlobs.delete(record.id)
      if (record.audioUrl && record.audioUrl !== asrAudioUrl.value) {
        releaseUrl(record.audioUrl)
      }
    }
    asrRecords.value = []
  }

  // ============================================================
  // 3. 音色上传 (Voice Upload / voice-clone)
  // ============================================================
  const voiceCloneParams = reactive<PlaygroundVoiceCloneParams>({
    model: '',
    ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
  })
  const voiceCloneRecords = ref<PlaygroundVoiceCloneRecord[]>([])
  const cloneRecordRefBlobs = new Map<number, Blob>()
  let cloneReferenceBlob: Blob | null = null
  const cloneRecording = ref(false)
  const cloneRecordingSeconds = ref(0)

  function clearCloneReference() {
    const currentUrl = voiceCloneParams.referenceAudioUrl
    cloneReferenceBlob = null
    voiceCloneParams.referenceAudioUrl = null
    voiceCloneParams.referenceAudioName = ''
    if (currentUrl) {
      const stillReferenced = voiceCloneRecords.value.some(
        (r) => r.referenceAudioUrl === currentUrl,
      )
      if (!stillReferenced) releaseUrl(currentUrl)
    }
  }

  function setCloneReferenceFile(file: File): boolean {
    if (!validateAudioFile(file, '参考音频')) return false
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
    cloneRecordRefBlobs.set(id, refBlob)
    const refFileName =
      snapshot.referenceAudioName || (refBlob instanceof File ? refBlob.name : '') || 'reference.wav'
    const displayName = snapshot.voiceName.trim() || `音色上传 #${id}`
    const record = reactive<PlaygroundVoiceCloneRecord>({
      id,
      model: snapshot.model,
      voiceName: displayName,
      referenceAudioName: refFileName,
      referenceAudioUrl: snapshot.referenceAudioUrl ?? createManagedUrl(refBlob),
      referenceText: snapshot.referenceText.trim(),
      status: 'running',
      createdAt: Date.now(),
      elapsedSeconds: 0,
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
        cloneRecordRefBlobs.delete(id)
        removeVoiceCloneRecord(id)
        return
      }
      record.voiceId = result.voiceId
      if (result.voiceName) record.voiceName = result.voiceName
      record.requestId = result.requestId
      record.rawResponse = result.rawResponse ?? null
      record.status = 'done'
      if (result.voiceId) {
        sessionVoiceMeta.value = {
          ...sessionVoiceMeta.value,
          [result.voiceId]: {
            name: record.voiceName,
            description: record.referenceText || `来自 ${record.referenceAudioName}`,
            model: record.model,
          },
        }
      }
    } catch (error) {
      record.elapsedSeconds = finishTimer()
      if (controller.signal.aborted || isAbortError(error)) {
        cloneRecordRefBlobs.delete(id)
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
    const key = `clone:${id}`
    inflightControllers.get(key)?.abort()
    inflightControllers.delete(key)
    stopElapsedTimer(key)
    const idx = voiceCloneRecords.value.findIndex((item) => item.id === id)
    if (idx < 0) {
      cloneRecordRefBlobs.delete(id)
      return
    }
    const [removed] = voiceCloneRecords.value.splice(idx, 1)
    cloneRecordRefBlobs.delete(id)
    if (
      removed.referenceAudioUrl &&
      removed.referenceAudioUrl !== voiceCloneParams.referenceAudioUrl &&
      !voiceCloneRecords.value.some(
        (item) => item.referenceAudioUrl === removed.referenceAudioUrl,
      )
    ) {
      releaseUrl(removed.referenceAudioUrl)
    }
  }

  function reuseVoiceCloneRecord(record: PlaygroundVoiceCloneRecord) {
    voiceCloneParams.model = record.model
    voiceCloneParams.voiceName = record.voiceName
    voiceCloneParams.referenceAudioName = record.referenceAudioName
    const savedBlob = cloneRecordRefBlobs.get(record.id) ?? null
    cloneReferenceBlob = savedBlob
    const previousUrl = voiceCloneParams.referenceAudioUrl
    const nextUrl =
      record.referenceAudioUrl ||
      (savedBlob ? createManagedUrl(savedBlob) : null) ||
      null
    if (previousUrl && previousUrl !== nextUrl) {
      const stillReferenced = voiceCloneRecords.value.some(
        (item) => item.referenceAudioUrl === previousUrl,
      )
      if (!stillReferenced) releaseUrl(previousUrl)
    }
    voiceCloneParams.referenceAudioUrl = nextUrl
    voiceCloneParams.referenceText = record.referenceText
  }

  /** 对失败的音色上传记录执行原地重试:先恢复样本 Blob 与参数,再移除旧失败项并重新上传。 */
  async function retryVoiceCloneRecord(record: PlaygroundVoiceCloneRecord) {
    reuseVoiceCloneRecord(record)
    if (!cloneReferenceBlob) return
    removeVoiceCloneRecord(record.id)
    await runVoiceClone()
  }

  function clearVoiceCloneRecords() {
    const refUrls = new Set<string>()
    for (const record of [...voiceCloneRecords.value]) {
      const key = `clone:${record.id}`
      inflightControllers.get(key)?.abort()
      inflightControllers.delete(key)
      stopElapsedTimer(key)
      cloneRecordRefBlobs.delete(record.id)
      if (record.referenceAudioUrl) refUrls.add(record.referenceAudioUrl)
    }
    voiceCloneRecords.value = []
    for (const url of refUrls) {
      if (url !== voiceCloneParams.referenceAudioUrl) releaseUrl(url)
    }
  }

  // ===== 浏览器麦克风录音器(ASR 与音色上传复用) =====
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
        (type) =>
          typeof MediaRecorder.isTypeSupported === 'function' &&
          MediaRecorder.isTypeSupported(type),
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
  function useVoiceInTts(voiceId: string, model?: string) {
    const targetId = (voiceId ?? '').trim()
    if (!targetId) return
    ttsParams.synthesisMode = 'custom-voice'
    if (typeof model === 'string' && model.trim()) {
      ttsParams.model = model.trim()
    }
    // 保留 sessionVoiceMeta(用于给列表内同名 ID 补充说明),仅清空旧模型列表选项并取消旧请求
    clearVoiceListForReload()
    pendingVoiceId.value = targetId
    ttsParams.voice = targetId
    setSubMode('tts')
    const targetModel = ttsParams.model.trim()
    if (targetModel && options.sender?.listVoices) {
      void loadVoices(targetModel, { preferredVoiceId: targetId }).finally(() => {
        if (pendingVoiceId.value === targetId) pendingVoiceId.value = null
      })
    } else {
      pendingVoiceId.value = null
    }
  }

  // ===== 聚合进行中任务数(供 LmPlayground 顶栏页签脉冲角标提示) =====
  const activeCount = computed(() => {
    const asrRunning = asrRecords.value.filter((item) => item.status === 'running').length
    const ttsRunning = ttsRecords.value.filter((item) => item.status === 'running').length
    const cloneRunning = voiceCloneRecords.value.filter((item) => item.status === 'running').length
    return asrRunning + ttsRunning + cloneRunning
  })

  function resetCurrentParams() {
    if (subMode.value === 'asr') {
      Object.assign(asrParams, PLAYGROUND_DEFAULT_ASR_PARAMS)
    } else if (subMode.value === 'tts') {
      const oldLocalUrl = ttsParams.refAudioLocalUrl
      ttsRefAudioBlob = null
      Object.assign(ttsParams, PLAYGROUND_DEFAULT_TTS_PARAMS)
      if (
        oldLocalUrl &&
        !ttsRecords.value.some((item) => item.refAudioLocalUrl === oldLocalUrl)
      ) {
        releaseUrl(oldLocalUrl)
      }
      ttsParams.voice =
        remotePresetVoices.value[0] ?? uploadedVoices.value[0]?.id ?? ''
      stashedSpeed.value = null
      autoAdjustedFormatFrom.value = null
    } else if (subMode.value === 'voice-clone') {
      clearCloneReference()
      Object.assign(voiceCloneParams, PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS)
    }
  }

  if (getCurrentScope()) {
    onScopeDispose(() => {
      stopAllActivePlayback()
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
      asrRecordBlobs.clear()
      ttsRecordRefBlobs.clear()
      cloneRecordRefBlobs.clear()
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
    playbackStopSeq,
    uploadedVoices,
    remotePresetVoices,
    voicesLoading,
    voicesLoaded,
    voicesError,
    voiceCapabilities,
    canRefreshVoices,
    voiceOptions,
    pendingVoiceId,
    resetVoices,
    loadVoices,
    deleteVoice,
    useVoiceInTts,
    resetCurrentParams,
    stopAllActivePlayback,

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
    retryAsrRecord,
    clearAsrRecords,

    // TTS
    ttsParams,
    ttsInput,
    ttsRecords,
    setTtsRefAudioSource,
    setTtsRefAudioFile,
    clearTtsRefAudioFile,
    setTtsStreamFormat,
    setTtsResponseFormat,
    appendVoiceDesignTrait,
    runTts,
    cancelTts,
    removeTtsRecord,
    reuseTtsRecord,
    rerunTtsRecord,
    retryTtsRecord,
    clearTtsRecords,
    toggleTtsLivePlay,
    toggleTtsLiveMute,
    handoffTtsLiveToFile,

    // Voice Clone / Upload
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
    retryVoiceCloneRecord,
    clearVoiceCloneRecords,
  }
}
