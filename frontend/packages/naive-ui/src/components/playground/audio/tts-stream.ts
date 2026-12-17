/** 流式 TTS 音频解析与 Web Audio 队列播放(纯前端零依赖)。 */

/** 字节合并工具(内部独立实现,避免与 media-utils 循环依赖)。 */
function concatChunks(chunks: readonly Uint8Array[]): Uint8Array {
  let total = 0
  for (const chunk of chunks) total += chunk.length
  const merged = new Uint8Array(total)
  let offset = 0
  for (const chunk of chunks) {
    merged.set(chunk, offset)
    offset += chunk.length
  }
  return merged
}

function readU16LE(bytes: Uint8Array, offset: number): number {
  return (bytes[offset] | (bytes[offset + 1] << 8)) >>> 0
}

function readU32LE(bytes: Uint8Array, offset: number): number {
  return (
    (bytes[offset] |
      (bytes[offset + 1] << 8) |
      (bytes[offset + 2] << 16) |
      (bytes[offset + 3] << 24)) >>>
    0
  )
}

function writeU32LE(bytes: Uint8Array, offset: number, value: number): void {
  bytes[offset] = value & 0xff
  bytes[offset + 1] = (value >>> 8) & 0xff
  bytes[offset + 2] = (value >>> 16) & 0xff
  bytes[offset + 3] = (value >>> 24) & 0xff
}

function writeU16LE(bytes: Uint8Array, offset: number, value: number): void {
  bytes[offset] = value & 0xff
  bytes[offset + 1] = (value >>> 8) & 0xff
}

function asciiAt(bytes: Uint8Array, offset: number, length: number): string {
  let out = ''
  for (let i = 0; i < length; i += 1) {
    out += String.fromCharCode(bytes[offset + i] ?? 0)
  }
  return out
}

function writeAscii(bytes: Uint8Array, offset: number, text: string): void {
  for (let i = 0; i < text.length; i += 1) {
    bytes[offset + i] = text.charCodeAt(i) & 0xff
  }
}

/** 生成标准 44 字节 RIFF/WAVE PCM 文件头。 */
export function createWavHeader(
  pcmByteLength: number,
  sampleRate: number,
  channels = 1,
  bitsPerSample = 16,
): Uint8Array {
  const safeLength = Math.max(0, Math.trunc(pcmByteLength))
  const bytesPerSample = Math.max(1, Math.round(bitsPerSample / 8))
  const blockAlign = channels * bytesPerSample
  const byteRate = sampleRate * blockAlign
  const header = new Uint8Array(44)
  writeAscii(header, 0, 'RIFF')
  writeU32LE(header, 4, 36 + safeLength)
  writeAscii(header, 8, 'WAVE')
  writeAscii(header, 12, 'fmt ')
  writeU32LE(header, 16, 16)
  writeU16LE(header, 20, 1)
  writeU16LE(header, 22, channels)
  writeU32LE(header, 24, sampleRate)
  writeU32LE(header, 28, byteRate)
  writeU16LE(header, 32, blockAlign)
  writeU16LE(header, 34, bitsPerSample)
  writeAscii(header, 36, 'data')
  writeU32LE(header, 40, safeLength)
  return header
}

/** 将裸 PCM 字节包装为完整 WAV(用于试听播放)。 */
export function wrapPcmAsWav(
  pcmBytes: Uint8Array,
  sampleRate = 24000,
  channels = 1,
  bitsPerSample = 16,
): Uint8Array {
  const header = createWavHeader(pcmBytes.length, sampleRate, channels, bitsPerSample)
  const output = new Uint8Array(header.length + pcmBytes.length)
  output.set(header, 0)
  output.set(pcmBytes, header.length)
  return output
}

/**
 * 修正 WAV 头部尺寸:支持 fmt 前后扩展块(LIST/JUNK/fact 等)，
 * 将 RIFF size 修正为 totalLength - 8，将 data chunk size 修正为 totalLength - dataOffset。
 */
export function fixWavHeaderSizes(wavBytes: Uint8Array): Uint8Array {
  const out = new Uint8Array(wavBytes)
  if (out.length < 12) return out
  if (asciiAt(out, 0, 4) !== 'RIFF' || asciiAt(out, 8, 4) !== 'WAVE') return out
  writeU32LE(out, 4, Math.max(0, out.length - 8))
  let offset = 12
  while (offset + 8 <= out.length) {
    const id = asciiAt(out, offset, 4)
    const size = readU32LE(out, offset + 4)
    if (id === 'data') {
      const dataOffset = offset + 8
      writeU32LE(out, offset + 4, Math.max(0, out.length - dataOffset))
      break
    }
    if (size === 0xffffffff || offset + 8 + size > out.length) {
      // 占位/异常长度无法安全跳过后续块,避免越界
      break
    }
    const padded = size + (size % 2)
    offset += 8 + padded
  }
  return out
}

export type StreamingAudioChunkFormat = 'wav' | 'pcm'

export interface StreamingAudioChunkMeta {
  sampleRate?: number
  channels?: number
}

export interface StreamingAudioDecodedChunk {
  channels: Float32Array[]
  sampleRate: number
}

export interface StreamingAudioFinalizeResult {
  playBytes: Uint8Array
  playMime: string
  downloadBytes: Uint8Array
  downloadMime: string
  durationSeconds: number
}

export interface StreamingAudioChunkParserOptions {
  format?: StreamingAudioChunkFormat
  sampleRate?: number
  channels?: number
}

/**
 * 流式音频分块解析器:支持 WAV(含跨块头/扩展块/真实 fmt)与裸 PCM(16-bit LE)。
 * 边收边解码为可播放 Float32 通道数据,同时保留全部原始字节用于最终落盘。
 */
export class StreamingAudioChunkParser {
  readonly format: StreamingAudioChunkFormat
  private sampleRate: number
  private channels: number

  private rawChunks: Uint8Array[] = []
  private totalFrames = 0
  private carry = new Uint8Array(0)

  private wavHeaderParsed = false
  private pendingHeaderChunks: Uint8Array[] = []
  private wavAudioFormat = 1
  private wavBitsPerSample = 16
  private wavBlockAlign = 2

  constructor(
    format: StreamingAudioChunkFormat | StreamingAudioChunkParserOptions,
    options?: StreamingAudioChunkMeta | number,
    channelsArg?: number,
  ) {
    let resolvedFormat: StreamingAudioChunkFormat = 'wav'
    let resolvedSampleRate = 24000
    let resolvedChannels = 1
    if (typeof format === 'object' && format !== null) {
      resolvedFormat = format.format ?? 'wav'
      if (typeof format.sampleRate === 'number' && format.sampleRate > 0) {
        resolvedSampleRate = format.sampleRate
      }
      if (typeof format.channels === 'number' && format.channels >= 1) {
        resolvedChannels = Math.trunc(format.channels)
      }
    } else {
      resolvedFormat = format
      if (typeof options === 'number' && options > 0) {
        resolvedSampleRate = options
      } else if (options && typeof options === 'object') {
        if (typeof options.sampleRate === 'number' && options.sampleRate > 0) {
          resolvedSampleRate = options.sampleRate
        }
        if (typeof options.channels === 'number' && options.channels >= 1) {
          resolvedChannels = Math.trunc(options.channels)
        }
      }
      if (typeof channelsArg === 'number' && channelsArg >= 1) {
        resolvedChannels = Math.trunc(channelsArg)
      }
    }
    this.format = resolvedFormat
    this.sampleRate = resolvedSampleRate
    this.channels = resolvedChannels
  }

  /** 当前解析采用的采样率与声道数。 */
  get currentSampleRate(): number {
    return this.sampleRate
  }

  get currentChannels(): number {
    return this.channels
  }

  /** 保留的全部原始字节长度。 */
  get rawByteLength(): number {
    return this.rawChunks.reduce((sum, chunk) => sum + chunk.length, 0)
  }

  push(
    bytes: Uint8Array,
    meta?: StreamingAudioChunkMeta,
  ): StreamingAudioDecodedChunk | null {
    const chunk = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes ?? [])
    if (chunk.length === 0) return null
    this.rawChunks.push(chunk)

    if (this.format === 'pcm') {
      if (meta && typeof meta.sampleRate === 'number' && meta.sampleRate > 0) {
        this.sampleRate = meta.sampleRate
      }
      if (meta && typeof meta.channels === 'number' && meta.channels >= 1) {
        this.channels = Math.trunc(meta.channels)
      }
      return this.decodePcm16Chunk(chunk, this.channels, this.sampleRate)
    }

    if (!this.wavHeaderParsed) {
      this.pendingHeaderChunks.push(chunk)
      const headerBuf = concatChunks(this.pendingHeaderChunks)
      const dataOffset = this.tryParseWavHeader(headerBuf)
      if (dataOffset === null) return null
      this.wavHeaderParsed = true
      this.pendingHeaderChunks = []
      if (dataOffset >= headerBuf.length) return null
      return this.decodeWavChunk(headerBuf.subarray(dataOffset))
    }
    return this.decodeWavChunk(chunk)
  }

  finalize(): StreamingAudioFinalizeResult {
    const raw = concatChunks(this.rawChunks)
    const durationSeconds =
      this.sampleRate > 0 && this.totalFrames > 0 ? this.totalFrames / this.sampleRate : 0
    if (this.format === 'pcm') {
      return {
        playBytes: wrapPcmAsWav(raw, this.sampleRate, this.channels, 16),
        playMime: 'audio/wav',
        downloadBytes: raw,
        downloadMime: 'audio/pcm',
        durationSeconds,
      }
    }
    const fixed = fixWavHeaderSizes(raw)
    return {
      playBytes: fixed,
      playMime: 'audio/wav',
      downloadBytes: fixed,
      downloadMime: 'audio/wav',
      durationSeconds,
    }
  }

  private tryParseWavHeader(buf: Uint8Array): number | null {
    if (buf.length < 12) return null
    if (asciiAt(buf, 0, 4) !== 'RIFF' || asciiAt(buf, 8, 4) !== 'WAVE') {
      // 容错:非标准头无法继续等待,按默认 PCM16 单声道直接尝试解析剩余内容
      this.wavAudioFormat = 1
      this.wavBitsPerSample = 16
      this.wavBlockAlign = 2
      this.channels = this.channels || 1
      this.wavHeaderParsed = true
      return 0
    }
    let audioFormat = 1
    let channels = 1
    let sampleRate = this.sampleRate
    let bitsPerSample = 16
    let blockAlign = 2
    let offset = 12
    while (true) {
      if (offset + 8 > buf.length) return null
      const id = asciiAt(buf, offset, 4)
      const size = readU32LE(buf, offset + 4)
      if (id === 'data') {
        this.wavAudioFormat = audioFormat
        this.channels = channels
        this.sampleRate = sampleRate
        this.wavBitsPerSample = bitsPerSample
        this.wavBlockAlign = blockAlign
        return offset + 8
      }
      if (size === 0xffffffff) return null
      if (offset + 8 + size > buf.length) return null
      if (id === 'fmt ') {
        if (size < 16) return null
        audioFormat = readU16LE(buf, offset + 8)
        channels = Math.max(1, readU16LE(buf, offset + 10))
        const parsedRate = readU32LE(buf, offset + 12)
        if (parsedRate > 0) sampleRate = parsedRate
        blockAlign = readU16LE(buf, offset + 20)
        bitsPerSample = readU16LE(buf, offset + 22)
        if (audioFormat === 0xfffe && size >= 40) {
          const subFormat = readU16LE(buf, offset + 8 + 24)
          if (subFormat === 1 || subFormat === 3) audioFormat = subFormat
        }
        if (!bitsPerSample) bitsPerSample = 16
        if (audioFormat !== 1 && audioFormat !== 3) audioFormat = 1
        if (!blockAlign) blockAlign = channels * Math.max(1, Math.ceil(bitsPerSample / 8))
      }
      const padded = size + (size % 2)
      offset += 8 + padded
    }
  }

  private decodeWavChunk(audioBytes: Uint8Array): StreamingAudioDecodedChunk | null {
    const bytesPerSample =
      this.wavAudioFormat === 3 ? 4 : Math.max(1, Math.ceil(this.wavBitsPerSample / 8))
    const computedFrameSize = this.channels * bytesPerSample
    const frameSize =
      this.wavBlockAlign && this.wavBlockAlign >= computedFrameSize
        ? this.wavBlockAlign
        : computedFrameSize
    if (frameSize <= 0) return null
    const combined =
      this.carry.length > 0 ? concatChunks([this.carry, audioBytes]) : audioBytes
    const frames = Math.floor(combined.length / frameSize)
    if (frames === 0) {
      this.carry = new Uint8Array(combined)
      return null
    }
    const usableLength = frames * frameSize
    const leftover = combined.subarray(usableLength)
    this.carry = leftover.length > 0 ? new Uint8Array(leftover) : new Uint8Array(0)
    const out = this.decodeFrames(combined, 0, frames, frameSize, bytesPerSample, true)
    this.totalFrames += frames
    return { channels: out, sampleRate: this.sampleRate }
  }

  private decodePcm16Chunk(
    bytes: Uint8Array,
    channels: number,
    sampleRate: number,
  ): StreamingAudioDecodedChunk | null {
    const frameSize = channels * 2
    const combined = this.carry.length > 0 ? concatChunks([this.carry, bytes]) : bytes
    const frames = Math.floor(combined.length / frameSize)
    if (frames === 0) {
      this.carry = new Uint8Array(combined)
      return null
    }
    const usableLength = frames * frameSize
    const leftover = combined.subarray(usableLength)
    this.carry = leftover.length > 0 ? new Uint8Array(leftover) : new Uint8Array(0)
    const out = this.decodeFrames(combined, 0, frames, frameSize, 2, false)
    this.totalFrames += frames
    return { channels: out, sampleRate }
  }

  private decodeFrames(
    bytes: Uint8Array,
    startOffset: number,
    frames: number,
    frameSize: number,
    bytesPerSample: number,
    useWavFormat: boolean,
  ): Float32Array[] {
    const channelCount = this.channels
    const channels = Array.from({ length: channelCount }, () => new Float32Array(frames))
    const isFloat = useWavFormat && this.wavAudioFormat === 3
    const bits = useWavFormat ? this.wavBitsPerSample : 16
    const view = new DataView(bytes.buffer, bytes.byteOffset + startOffset, bytes.byteLength - startOffset)
    for (let frame = 0; frame < frames; frame += 1) {
      const frameStart = frame * frameSize
      for (let ch = 0; ch < channelCount; ch += 1) {
        const offset = frameStart + ch * bytesPerSample
        let sample = 0
        if (isFloat) {
          sample = view.getFloat32(offset, true)
        } else if (bits === 8) {
          sample = (view.getUint8(offset) - 128) / 128
        } else if (bits === 24) {
          const b0 = view.getUint8(offset)
          const b1 = view.getUint8(offset + 1)
          const b2 = view.getUint8(offset + 2)
          let value = b0 | (b1 << 8) | (b2 << 16)
          if (value & 0x800000) value -= 0x1000000
          sample = value / 8388608
        } else if (bits === 32) {
          sample = view.getInt32(offset, true) / 2147483648
        } else {
          sample = view.getInt16(offset, true) / 32768
        }
        channels[ch][frame] = sample
      }
    }
    return channels
  }
}

/** 播放器状态快照(供 UI 同步进度与按钮态)。 */
export interface TtsStreamPlayState {
  supported: boolean
  active: boolean
  playing: boolean
  paused: boolean
  muted: boolean
  playedSeconds: number
  totalDuration: number | null
}

export interface TtsStreamPlayer {
  readonly supported: boolean
  readonly active: boolean
  readonly playing: boolean
  readonly paused: boolean
  readonly muted: boolean
  readonly playedSeconds: number
  readonly totalDuration: number | null
  init: () => void
  pushPcm: (channelsData: Float32Array[], sampleRate: number) => void
  pause: () => void
  resume: () => void
  setMuted: (muted: boolean) => void
  markStreamComplete: (finalDuration?: number) => void
  handoffToFile: () => void
  dispose: () => void
}

interface ScheduledSegment {
  startCtxTime: number
  duration: number
}

type AudioContextConstructor = new () => AudioContext

function resolveAudioContextConstructor(): AudioContextConstructor | null {
  const globalScope = globalThis as unknown as {
    AudioContext?: AudioContextConstructor
    webkitAudioContext?: AudioContextConstructor
  }
  return globalScope.AudioContext ?? globalScope.webkitAudioContext ?? null
}

/**
 * 基于 Web Audio API 的流式音频播放器:
 * - 首包到达立即排程出声;
 * - playedSeconds 仅统计已排程片段的实际播放时长(排除等待/暂停/缓冲间隙);
 * - 收完不打断当前队列,支持暂停继续入队、静音不影响进度与文件接管。
 */
export function createTtsStreamPlayer(
  onStateChange?: (state: TtsStreamPlayState) => void,
): TtsStreamPlayer {
  let supported = resolveAudioContextConstructor() !== null
  let ctx: AudioContext | null = null
  let gain: GainNode | null = null
  let active = false
  let isPaused = false
  let pausedClockAdjust = 0
  let pauseCtxTime = 0
  let pausedEffectiveTime = 0
  let muted = false
  let streamComplete = false
  let finishedNaturally = false
  let disposed = false
  let frozenPlayedSeconds: number | null = null
  let nextStartTime = 0
  let totalDuration: number | null = null
  const segments: ScheduledSegment[] = []
  const sources = new Set<AudioBufferSourceNode>()
  let progressTimer: ReturnType<typeof setInterval> | undefined
  let finishTimer: ReturnType<typeof setTimeout> | undefined

  function clearProgressTimer() {
    if (progressTimer !== undefined) {
      clearInterval(progressTimer)
      progressTimer = undefined
    }
  }

  function clearFinishTimer() {
    if (finishTimer !== undefined) {
      clearTimeout(finishTimer)
      finishTimer = undefined
    }
  }

  function getEffectiveNow(): number {
    if (!ctx) return 0
    if (isPaused) return pausedEffectiveTime
    return Math.max(0, ctx.currentTime - pausedClockAdjust)
  }

  function computePlayedSeconds(): number {
    if (frozenPlayedSeconds !== null) return frozenPlayedSeconds
    const now = getEffectiveNow()
    let played = 0
    for (const segment of segments) {
      const elapsed = now - segment.startCtxTime
      if (elapsed <= 0) continue
      played += Math.min(elapsed, segment.duration)
    }
    return played
  }

  function getTotalScheduledDuration(): number {
    return segments.reduce((sum, segment) => sum + segment.duration, 0)
  }

  function getPlaying(): boolean {
    return active && !isPaused && !finishedNaturally
  }

  /** 流已收完且按有效时间轴全部播完时,若有读取状态则即时收口(避免依赖定时器延迟)。 */
  function maybeFinishNaturally() {
    if (!ctx || !active || !streamComplete || isPaused || finishedNaturally) return
    const total = getTotalScheduledDuration()
    if (total > 0 && computePlayedSeconds() >= total - 0.001) {
      finishNow()
    }
  }

  function snapshotState(): TtsStreamPlayState {
    return {
      supported,
      active,
      playing: getPlaying(),
      paused: isPaused,
      muted,
      playedSeconds: computePlayedSeconds(),
      totalDuration,
    }
  }

  function emitState() {
    onStateChange?.(snapshotState())
  }

  function finishNow() {
    finishedNaturally = true
    active = false
    clearProgressTimer()
    clearFinishTimer()
    emitState()
  }

  function scheduleFinishCheck() {
    clearFinishTimer()
    if (!ctx || disposed || !streamComplete || finishedNaturally) return
    const total = getTotalScheduledDuration()
    if (total <= 0) {
      finishNow()
      return
    }
    const remaining = total - computePlayedSeconds()
    if (remaining <= 0.001) {
      finishNow()
      return
    }
    finishTimer = setTimeout(() => {
      finishTimer = undefined
      if (!ctx || disposed || !streamComplete || finishedNaturally) return
      if (isPaused) return
      if (computePlayedSeconds() >= total - 0.001) {
        finishNow()
      } else {
        scheduleFinishCheck()
      }
    }, Math.max(0, remaining * 1000) + 30)
  }

  function ensureProgressTimer() {
    if (progressTimer !== undefined || !ctx || disposed) return
    progressTimer = setInterval(() => {
      if (!ctx || disposed || !active) {
        clearProgressTimer()
        return
      }
      if (isPaused) return
      if (streamComplete && computePlayedSeconds() >= getTotalScheduledDuration() - 0.001) {
        finishNow()
        return
      }
      emitState()
    }, 100)
  }

  function stopAndRelease() {
    frozenPlayedSeconds = computePlayedSeconds()
    clearProgressTimer()
    clearFinishTimer()
    for (const source of sources) {
      try {
        source.stop()
      } catch {
        // 已停止/未开始的节点重复 stop 可忽略
      }
      try {
        source.disconnect()
      } catch {
        // 已断开可忽略
      }
    }
    sources.clear()
    if (gain) {
      try {
        gain.disconnect()
      } catch {
        // 已断开可忽略
      }
      gain = null
    }
    const currentCtx = ctx
    ctx = null
    active = false
    if (currentCtx) {
      try {
        const closed = currentCtx.close()
        if (closed && typeof closed.catch === 'function') closed.catch(() => {})
      } catch {
        // 关闭音频上下文失败可忽略
      }
    }
  }

  const player: TtsStreamPlayer = {
    get supported() {
      return supported
    },
    get active() {
      maybeFinishNaturally()
      return active
    },
    get playing() {
      maybeFinishNaturally()
      return getPlaying()
    },
    get paused() {
      return isPaused
    },
    get muted() {
      return muted
    },
    get playedSeconds() {
      return computePlayedSeconds()
    },
    get totalDuration() {
      return totalDuration
    },

    init() {
      if (ctx || disposed) return
      const ctor = resolveAudioContextConstructor()
      if (!ctor) {
        supported = false
        active = false
        emitState()
        return
      }
      try {
        const instance = new ctor()
        const nextGain = instance.createGain()
        nextGain.gain.value = muted ? 0 : 1
        nextGain.connect(instance.destination)
        ctx = instance
        gain = nextGain
        supported = true
        active = true
        frozenPlayedSeconds = null
        if (typeof instance.resume === 'function') {
          const resumed = instance.resume()
          if (resumed && typeof resumed.catch === 'function') resumed.catch(() => {})
        }
        ensureProgressTimer()
      } catch {
        supported = false
        ctx = null
        gain = null
        active = false
      }
      emitState()
    },

    pushPcm(channelsData: Float32Array[], sampleRate: number) {
      if (!ctx) {
        if (disposed) return
        player.init()
      }
      if (!ctx) return
      const validChannels = (channelsData ?? []).filter(
        (channel): channel is Float32Array => channel instanceof Float32Array,
      )
      if (validChannels.length === 0) return
      const frameCount = validChannels[0].length
      if (frameCount <= 0 || !Number.isFinite(sampleRate) || sampleRate <= 0) return
      try {
        const buffer = ctx.createBuffer(validChannels.length, frameCount, sampleRate)
        for (let ch = 0; ch < validChannels.length; ch += 1) {
          const sourceChannel = validChannels[ch].subarray(0, frameCount)
          let written = false
          if (typeof buffer.copyToChannel === 'function') {
            try {
              buffer.copyToChannel(sourceChannel as Float32Array<ArrayBuffer>, ch)
              written = true
            } catch {
              written = false
            }
          }
          if (!written && typeof buffer.getChannelData === 'function') {
            buffer.getChannelData(ch).set(sourceChannel)
            written = true
          }
          if (!written) return
        }
        const source = ctx.createBufferSource()
        source.buffer = buffer
        if (gain) source.connect(gain)
        else source.connect(ctx.destination)
        const duration = frameCount / sampleRate
        // 以有效时间轴排程:上下文时钟在挂起期间若前移,通过 pausedClockAdjust 映射回真实上下文时间
        const effectiveNow = getEffectiveNow()
        const startEffective = Math.max(effectiveNow, nextStartTime)
        const startActual = startEffective + pausedClockAdjust
        source.start(startActual)
        nextStartTime = startEffective + duration
        segments.push({ startCtxTime: startEffective, duration })
        sources.add(source)
        source.onended = () => {
          sources.delete(source)
          try {
            source.disconnect()
          } catch {
            // 已断开可忽略
          }
        }
        active = true
        finishedNaturally = false
        if (frozenPlayedSeconds !== null) frozenPlayedSeconds = null
        if (!isPaused) {
          ensureProgressTimer()
          if (streamComplete) scheduleFinishCheck()
        }
        emitState()
      } catch {
        // 单个缓冲创建/排程失败不影响后续收包
      }
    },

    pause() {
      if (!ctx || isPaused) return
      pausedEffectiveTime = Math.max(0, ctx.currentTime - pausedClockAdjust)
      pauseCtxTime = ctx.currentTime
      isPaused = true
      clearFinishTimer()
      clearProgressTimer()
      try {
        const suspended = ctx.suspend()
        if (suspended && typeof suspended.catch === 'function') suspended.catch(() => {})
      } catch {
        // 挂起失败可忽略
      }
      emitState()
    },

    resume() {
      if (!ctx || !isPaused) return
      const delta = ctx.currentTime - pauseCtxTime
      if (delta > 0) pausedClockAdjust += delta
      isPaused = false
      try {
        const resumed = ctx.resume()
        if (resumed && typeof resumed.catch === 'function') resumed.catch(() => {})
      } catch {
        // 恢复失败可忽略
      }
      if (active) {
        ensureProgressTimer()
        if (streamComplete) scheduleFinishCheck()
      }
      emitState()
    },

    setMuted(nextMuted: boolean) {
      muted = Boolean(nextMuted)
      if (gain) gain.gain.value = muted ? 0 : 1
      emitState()
    },

    markStreamComplete(finalDuration?: number) {
      streamComplete = true
      if (typeof finalDuration === 'number' && Number.isFinite(finalDuration) && finalDuration >= 0) {
        totalDuration = finalDuration
      } else {
        const scheduled = getTotalScheduledDuration()
        totalDuration = scheduled > 0 ? scheduled : null
      }
      if (!ctx) {
        active = false
        emitState()
        return
      }
      const scheduled = getTotalScheduledDuration()
      if (scheduled <= 0 || computePlayedSeconds() >= scheduled - 0.001) {
        finishNow()
        return
      }
      if (!isPaused) {
        ensureProgressTimer()
        scheduleFinishCheck()
      }
      emitState()
    },

    handoffToFile() {
      stopAndRelease()
      emitState()
    },

    dispose() {
      disposed = true
      stopAndRelease()
      emitState()
    },
  }

  return player
}
