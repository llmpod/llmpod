// @vitest-environment happy-dom
import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  createWavHeader,
  fixWavHeaderSizes,
  StreamingAudioChunkParser,
  wrapPcmAsWav,
} from '../../src/components/playground/audio/tts-stream'
import {
  createTtsStreamPlayer,
  type TtsStreamPlayState,
} from '../../src/components/playground/audio/tts-stream'
import AudioPlayerBar from '../../src/components/playground/audio/AudioPlayerBar.vue'

function writeU16(target: number[], value: number) {
  target.push(value & 0xff, (value >>> 8) & 0xff)
}
function writeU32(target: number[], value: number) {
  target.push(
    value & 0xff,
    (value >>> 8) & 0xff,
    (value >>> 16) & 0xff,
    (value >>> 24) & 0xff,
  )
}
function writeAscii(target: number[], text: string) {
  for (let i = 0; i < text.length; i += 1) target.push(text.charCodeAt(i) & 0xff)
}
function writeChunk(target: number[], id: string, body: number[]) {
  writeAscii(target, id)
  writeU32(target, body.length)
  target.push(...body)
  if (body.length % 2 === 1) target.push(0)
}
function buildWav(options: {
  audioFormat?: number
  channels?: number
  sampleRate?: number
  bitsPerSample?: number
  blockAlign?: number
  pcmBytes: number[]
  extraBeforeFmt?: Array<{ id: string; body: number[] }>
  extraAfterFmt?: Array<{ id: string; body: number[] }>
  riffSize?: number
  dataSize?: number
}): Uint8Array {
  const {
    audioFormat = 1,
    channels = 1,
    sampleRate = 8000,
    bitsPerSample = 16,
    pcmBytes,
    extraBeforeFmt = [],
    extraAfterFmt = [],
    riffSize = 0xffffffff,
    dataSize = 0xffffffff,
  } = options
  const blockAlign = options.blockAlign ?? channels * (bitsPerSample / 8)
  const fmtBody: number[] = []
  writeU16(fmtBody, audioFormat)
  writeU16(fmtBody, channels)
  writeU32(fmtBody, sampleRate)
  writeU32(fmtBody, sampleRate * blockAlign)
  writeU16(fmtBody, blockAlign)
  writeU16(fmtBody, bitsPerSample)
  const out: number[] = []
  writeAscii(out, 'RIFF')
  writeU32(out, riffSize)
  writeAscii(out, 'WAVE')
  for (const chunk of extraBeforeFmt) writeChunk(out, chunk.id, chunk.body)
  writeChunk(out, 'fmt ', fmtBody)
  for (const chunk of extraAfterFmt) writeChunk(out, chunk.id, chunk.body)
  writeAscii(out, 'data')
  writeU32(out, dataSize)
  out.push(...pcmBytes)
  return new Uint8Array(out)
}
function int16Bytes(samples: number[]): number[] {
  const bytes: number[] = []
  for (const sample of samples) {
    const value = sample < 0 ? sample + 0x10000 : sample
    bytes.push(value & 0xff, (value >>> 8) & 0xff)
  }
  return bytes
}
function float32Bytes(samples: number[]): number[] {
  const bytes: number[] = []
  const view = new DataView(new ArrayBuffer(4))
  for (const sample of samples) {
    view.setFloat32(0, sample, true)
    for (let i = 0; i < 4; i += 1) bytes.push(view.getUint8(i))
  }
  return bytes
}
function u16At(bytes: Uint8Array, offset: number): number {
  return bytes[offset] | (bytes[offset + 1] << 8)
}
function u32At(bytes: Uint8Array, offset: number): number {
  return (
    (bytes[offset] |
      (bytes[offset + 1] << 8) |
      (bytes[offset + 2] << 16) |
      (bytes[offset + 3] << 24)) >>>
    0
  )
}
function asciiAt(bytes: Uint8Array, offset: number, length = 4): string {
  let out = ''
  for (let i = 0; i < length; i += 1) out += String.fromCharCode(bytes[offset + i] ?? 0)
  return out
}

describe('WAV 头与流式解析器', () => {
  it('createWavHeader / wrapPcmAsWav:标准 44 字节头与 data 长度一致', () => {
    const pcm = new Uint8Array([1, 2, 3, 4, 5, 6])
    const header = createWavHeader(pcm.length, 24000, 1, 16)
    expect(header.length).toBe(44)
    expect(asciiAt(header, 0)).toBe('RIFF')
    expect(asciiAt(header, 8)).toBe('WAVE')
    expect(asciiAt(header, 12)).toBe('fmt ')
    expect(asciiAt(header, 36)).toBe('data')
    expect(u32At(header, 4)).toBe(36 + pcm.length)
    expect(u32At(header, 40)).toBe(pcm.length)
    expect(u32At(header, 24)).toBe(24000)
    expect(u16At(header, 22)).toBe(1)
    expect(u16At(header, 34)).toBe(16)

    const wrapped = wrapPcmAsWav(pcm, 8000, 1, 16)
    expect(wrapped.length).toBe(44 + pcm.length)
    expect(u32At(wrapped, 4)).toBe(36 + pcm.length)
    expect(u32At(wrapped, 24)).toBe(8000)
    expect(Array.from(wrapped.slice(44))).toEqual(Array.from(pcm))
  })

  it('fixWavHeaderSizes:支持 fmt 前后扩展块(LIST/JUNK/fact)并修正 RIFF 与 data 占位长度', () => {
    const pcm = int16Bytes([100, -200, 300, -400])
    const wav = buildWav({
      pcmBytes: pcm,
      extraBeforeFmt: [{ id: 'JUNK', body: [1, 2, 3, 4, 5] }],
      extraAfterFmt: [
        { id: 'fact', body: [0, 0, 0, 0] },
        { id: 'LIST', body: [9, 8, 7] },
      ],
      riffSize: 0xffffffff,
      dataSize: 0xffffffff,
    })
    const fixed = fixWavHeaderSizes(wav)
    expect(u32At(fixed, 4)).toBe(fixed.length - 8)
    // 找到 data chunk 偏移
    let offset = 12
    let dataOffset = -1
    while (offset + 8 <= fixed.length) {
      const id = asciiAt(fixed, offset)
      const size = u32At(fixed, offset + 4)
      if (id === 'data') {
        dataOffset = offset + 8
        expect(u32At(fixed, offset + 4)).toBe(fixed.length - dataOffset)
        break
      }
      offset += 8 + size + (size % 2)
    }
    expect(dataOffset).toBeGreaterThan(12)
    expect(fixed.length).toBe(wav.length)
    // 保留原扩展块
    expect(asciiAt(fixed, 12)).toBe('JUNK')
  })

  it('WAV 流式:头跨任意多块、含扩展块、音频帧跨块 carry,解析真实 fmt 字段', () => {
    const samples = [1000, -2000, 3000, -4000, 5000, -6000]
    const pcm = int16Bytes(samples)
    const wav = buildWav({
      pcmBytes: pcm,
      sampleRate: 8000,
      channels: 1,
      bitsPerSample: 16,
      extraBeforeFmt: [{ id: 'JUNK', body: [0, 1, 2, 3] }],
      extraAfterFmt: [{ id: 'LIST', body: [4, 5, 6] }],
      dataSize: 0xffffffff,
    })
    const parser = new StreamingAudioChunkParser('wav')
    const decodedValues: number[] = []
    let sampleRate = 0
    const boundaries = [1, 2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61, 67, 71, 73, 79, 83, 89, 97, 101, 103, 107, 109, 113, 127, 131, 137, 139, 149, 151, 157, 163, 167, 173, 179, 181, 191, 193, 197, 199, 211, 223, 227, 229, 233, 239, 241, 251]
    let cursor = 0
    let boundaryIndex = 0
    while (cursor < wav.length) {
      const next =
        boundaryIndex < boundaries.length
          ? Math.min(wav.length, cursor + boundaries[boundaryIndex] - (cursor % boundaries[boundaryIndex]))
          : wav.length
      const end = Math.max(cursor + 1, Math.min(wav.length, next))
      const decoded = parser.push(wav.subarray(cursor, end))
      if (decoded) {
        sampleRate = decoded.sampleRate
        for (let i = 0; i < decoded.channels[0].length; i += 1) {
          decodedValues.push(decoded.channels[0][i])
        }
      }
      cursor = end
      boundaryIndex += 1
    }
    // 再按单字节喂入尾帧,覆盖跨块不完整帧
    expect(sampleRate).toBe(8000)
    expect(decodedValues.length).toBe(samples.length)
    samples.forEach((sample, idx) => {
      expect(decodedValues[idx]).toBeCloseTo(sample / 32768, 5)
    })
    const finalized = parser.finalize()
    expect(finalized.playMime).toBe('audio/wav')
    expect(finalized.downloadMime).toBe('audio/wav')
    expect(finalized.playBytes).toEqual(finalized.downloadBytes)
    expect(u32At(finalized.playBytes, 4)).toBe(finalized.playBytes.length - 8)
    expect(finalized.durationSeconds).toBeCloseTo(samples.length / 8000, 5)
  })

  it('WAV 流式:支持 Float32(audioFormat=3)与跨块不完整采样帧 carry', () => {
    const samples = [0.25, -0.5, 0.75, -1]
    const pcm = float32Bytes(samples)
    const wav = buildWav({
      audioFormat: 3,
      channels: 1,
      sampleRate: 16000,
      bitsPerSample: 32,
      blockAlign: 4,
      pcmBytes: pcm,
      dataSize: 0,
      extraAfterFmt: [{ id: 'fact', body: [0, 0, 0, 0] }],
    })
    const parser = new StreamingAudioChunkParser('wav')
    const values: number[] = []
    // 故意在采样帧中间切块(每次 3 字节)
    for (let i = 0; i < wav.length; i += 3) {
      const decoded = parser.push(wav.subarray(i, Math.min(wav.length, i + 3)))
      if (decoded) {
        expect(decoded.sampleRate).toBe(16000)
        for (const value of decoded.channels[0]) values.push(value)
      }
    }
    expect(values.length).toBe(samples.length)
    samples.forEach((sample, idx) => expect(values[idx]).toBeCloseTo(sample, 5))
  })

  it('PCM 流式:半采样点/奇数未对齐字节跨块 carry,meta 更新采样率与声道,试听补 WAV 头/下载保留原始 PCM', () => {
    const samples = [1000, -2000, 3000]
    const pcm = int16Bytes(samples)
    const parser = new StreamingAudioChunkParser('pcm')
    const values: number[] = []
    // 每块 1/3 字节,确保半采样点跨块
    for (let i = 0; i < pcm.length; i += 3) {
      const decoded = parser.push(new Uint8Array(pcm.slice(i, i + 3)), {
        sampleRate: 8000,
        channels: 1,
      })
      if (decoded) {
        expect(decoded.sampleRate).toBe(8000)
        for (const value of decoded.channels[0]) values.push(value)
      }
    }
    expect(values.length).toBe(samples.length)
    samples.forEach((sample, idx) => expect(values[idx]).toBeCloseTo(sample / 32768, 5))

    const finalized = parser.finalize()
    expect(finalized.playMime).toBe('audio/wav')
    expect(finalized.downloadMime).toBe('audio/pcm')
    expect(finalized.playBytes.length).toBe(44 + pcm.length)
    expect(asciiAt(finalized.playBytes, 0)).toBe('RIFF')
    expect(asciiAt(finalized.playBytes, 8)).toBe('WAVE')
    expect(u32At(finalized.playBytes, 24)).toBe(8000)
    expect(Array.from(finalized.playBytes.slice(44))).toEqual(pcm)
    // 下载字节为原始 PCM,不含 WAV 头
    expect(Array.from(finalized.downloadBytes)).toEqual(pcm)
    expect(asciiAt(finalized.downloadBytes, 0)).not.toBe('RIFF')
    expect(finalized.durationSeconds).toBeCloseTo(samples.length / 8000, 6)
  })

  it('PCM 流式:默认 24000Hz 单声道,SSE 传入 channels=2 按双声道块对齐', () => {
    const pcm = int16Bytes([100, 200, 300, 400])
    const parser = new StreamingAudioChunkParser('pcm')
    const decoded = parser.push(new Uint8Array(pcm), { channels: 2 })
    expect(decoded).not.toBeNull()
    expect(decoded!.sampleRate).toBe(24000)
    expect(decoded!.channels).toHaveLength(2)
    expect(decoded!.channels[0]).toHaveLength(2)
    expect(decoded!.channels[0][0]).toBeCloseTo(100 / 32768, 5)
    expect(decoded!.channels[1][0]).toBeCloseTo(200 / 32768, 5)
    const finalized = parser.finalize()
    expect(u16At(finalized.playBytes, 22)).toBe(2)
    expect(u32At(finalized.playBytes, 24)).toBe(24000)
  })
})

class FakeAudioBuffer {
  readonly channels: Float32Array[]
  readonly sampleRate: number
  readonly duration: number
  readonly length: number
  readonly numberOfChannels: number
  constructor(channels: number, length: number, sampleRate: number) {
    this.channels = Array.from({ length: channels }, () => new Float32Array(length))
    this.sampleRate = sampleRate
    this.length = length
    this.numberOfChannels = channels
    this.duration = length / sampleRate
  }
  getChannelData(index: number): Float32Array {
    return this.channels[index]
  }
  copyToChannel(source: Float32Array, index: number): void {
    this.channels[index].set(source)
  }
}

class FakeAudioContext {
  static instances: FakeAudioContext[] = []
  currentTime = 0
  destination = {}
  buffers: FakeAudioBuffer[] = []
  sources: Array<{
    buffer: FakeAudioBuffer | null
    startedAt?: number
    stopped?: boolean
    disconnected?: boolean
    connect: (dest: unknown) => void
    disconnect: () => void
    start: (when?: number) => void
    stop: () => void
    onended: (() => void) | null
  }> = []
  gain = { gain: { value: 1 }, connect: vi.fn(), disconnect: vi.fn() }
  resumeCalls = 0
  suspendCalls = 0
  closed = false
  connectedGain: unknown = null

  constructor() {
    FakeAudioContext.instances.push(this)
  }
  createGain() {
    return this.gain
  }
  createBuffer(channels: number, length: number, sampleRate: number) {
    const buffer = new FakeAudioBuffer(channels, length, sampleRate)
    this.buffers.push(buffer)
    return buffer
  }
  createBufferSource() {
    const source = {
      buffer: null as FakeAudioBuffer | null,
      startedAt: undefined as number | undefined,
      stopped: false,
      disconnected: false,
      onended: null as (() => void) | null,
      connect: vi.fn(),
      disconnect: vi.fn(() => {
        source.disconnected = true
      }),
      start: (when?: number) => {
        source.startedAt = when
      },
      stop: () => {
        source.stopped = true
      },
    }
    this.sources.push(source)
    return source
  }
  resume() {
    this.resumeCalls += 1
    return Promise.resolve()
  }
  suspend() {
    this.suspendCalls += 1
    return Promise.resolve()
  }
  close() {
    this.closed = true
    return Promise.resolve()
  }
}

function makeChunk(frames: number): Float32Array {
  const data = new Float32Array(frames)
  for (let i = 0; i < frames; i += 1) data[i] = Math.sin(i / 10)
  return data
}

describe('createTtsStreamPlayer Web Audio 队列', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    FakeAudioContext.instances = []
  })

  function setupPlayer() {
    vi.stubGlobal('AudioContext', FakeAudioContext)
    const states: TtsStreamPlayState[] = []
    const player = createTtsStreamPlayer((state) => states.push(state))
    player.init()
    const ctx = FakeAudioContext.instances[FakeAudioContext.instances.length - 1]
    return { player, ctx, states }
  }

  it('首包即播:同步创建 AudioContext/GainNode 并 resume,首块立即按当前上下文时间排程', () => {
    const { player, ctx } = setupPlayer()
    expect(player.supported).toBe(true)
    expect(ctx.resumeCalls).toBeGreaterThanOrEqual(1)
    expect(ctx.gain.connect).toHaveBeenCalled()
    // 模拟首包等待 2 秒后到达
    ctx.currentTime = 2
    player.pushPcm([makeChunk(100)], 1000)
    expect(ctx.sources).toHaveLength(1)
    expect(ctx.sources[0].startedAt).toBe(2)
    expect(ctx.buffers[0].getChannelData(0)[0]).toBeCloseTo(0, 5)
    // 等待 2 秒不计入已播时长
    expect(player.playedSeconds).toBe(0)
    ctx.currentTime = 2.05
    expect(player.playedSeconds).toBeCloseTo(0.05, 5)
    player.dispose()
  })

  it('暂停期间仍可继续 pushPcm 入队,恢复后从原处继续且排除暂停时长', () => {
    const { player, ctx } = setupPlayer()
    player.pushPcm([makeChunk(100)], 1000)
    ctx.currentTime = 0.05
    expect(player.playedSeconds).toBeCloseTo(0.05, 5)
    player.pause()
    expect(ctx.suspendCalls).toBe(1)
    expect(player.paused).toBe(true)
    // 暂停期间继续收包
    player.pushPcm([makeChunk(100)], 1000)
    expect(ctx.sources).toHaveLength(2)
    expect(ctx.sources[1].startedAt).toBeCloseTo(0.1, 5)
    // 即使挂起期间上下文时钟前进,已播时长不变
    ctx.currentTime = 5
    expect(player.playedSeconds).toBeCloseTo(0.05, 5)
    player.resume()
    expect(player.paused).toBe(false)
    expect(player.playedSeconds).toBeCloseTo(0.05, 5)
    ctx.currentTime = 5.1
    expect(player.playedSeconds).toBeCloseTo(0.15, 5)
    player.dispose()
  })

  it('静音仅置 GainNode.gain=0,不影响已播时长推进', () => {
    const { player, ctx } = setupPlayer()
    player.pushPcm([makeChunk(100)], 1000)
    player.setMuted(true)
    expect(ctx.gain.gain.value).toBe(0)
    expect(player.muted).toBe(true)
    ctx.currentTime = 0.05
    expect(player.playedSeconds).toBeCloseTo(0.05, 5)
    player.setMuted(false)
    expect(ctx.gain.gain.value).toBe(1)
    ctx.currentTime = 0.08
    expect(player.playedSeconds).toBeCloseTo(0.08, 5)
    player.dispose()
  })

  it('已播时长严格排除等待、暂停与缓冲间隙', () => {
    const { player, ctx } = setupPlayer()
    ctx.currentTime = 5
    player.pushPcm([makeChunk(200)], 1000) // 0.2s at ctx time 5
    expect(player.playedSeconds).toBe(0)
    ctx.currentTime = 5.1
    expect(player.playedSeconds).toBeCloseTo(0.1, 5)
    player.pause()
    ctx.currentTime = 6 // 模拟挂起期间时钟前移 1s
    player.resume()
    expect(player.playedSeconds).toBeCloseTo(0.1, 5)
    ctx.currentTime = 7.4 // 恢复后经过 0.2s(有效时间 5.2),首段播完
    expect(player.playedSeconds).toBeCloseTo(0.2, 5)
    // 缓冲间隙:现在有效时间 5.2,下一块在 ctx 时间 8 才到
    ctx.currentTime = 8
    expect(player.playedSeconds).toBeCloseTo(0.2, 5)
    player.pushPcm([makeChunk(300)], 1000)
    expect(ctx.sources).toHaveLength(2)
    expect(ctx.sources[1].startedAt).toBe(8)
    ctx.currentTime = 8.1
    expect(player.playedSeconds).toBeCloseTo(0.3, 5)
    player.dispose()
  })

  it('markStreamComplete 不中断/不重播已排程队列,全部播完自然结束;handoff/dispose 立即停节点关上下文', () => {
    const { player, ctx } = setupPlayer()
    player.pushPcm([makeChunk(500)], 1000) // 0.5s
    ctx.currentTime = 0.2
    const source = ctx.sources[0]
    player.markStreamComplete(0.5)
    expect(player.totalDuration).toBe(0.5)
    expect(ctx.sources).toHaveLength(1)
    expect(source.stopped).toBe(false)
    expect(player.active).toBe(true)
    expect(player.playedSeconds).toBeCloseTo(0.2, 5)
    ctx.currentTime = 0.6
    expect(player.playedSeconds).toBeCloseTo(0.5, 5)
    player.dispose()
    expect(source.stopped).toBe(true)
    expect(ctx.closed).toBe(true)
    expect(player.active).toBe(false)
    expect(player.playedSeconds).toBeCloseTo(0.5, 5)

    // 已播完时 markStreamComplete 立即自然结束
    const second = setupPlayer()
    second.player.pushPcm([makeChunk(100)], 1000)
    second.ctx.currentTime = 0.5
    second.player.markStreamComplete()
    expect(second.player.active).toBe(false)
    second.player.dispose()

    // handoffToFile 同样停止节点并关闭上下文
    const third = setupPlayer()
    third.player.pushPcm([makeChunk(100)], 1000)
    third.player.handoffToFile()
    expect(third.ctx.sources[0].stopped).toBe(true)
    expect(third.ctx.closed).toBe(true)
    expect(third.player.active).toBe(false)
  })

  it('不支持 Web Audio 时平稳降级不报错,pushPcm 无副作用', () => {
    vi.stubGlobal('AudioContext', undefined)
    const states: TtsStreamPlayState[] = []
    const player = createTtsStreamPlayer((state) => states.push(state))
    expect(player.supported).toBe(false)
    expect(() => player.init()).not.toThrow()
    expect(player.supported).toBe(false)
    expect(() => player.pushPcm([makeChunk(100)], 24000)).not.toThrow()
    expect(player.active).toBe(false)
    expect(() => player.markStreamComplete()).not.toThrow()
    expect(() => player.dispose()).not.toThrow()
    expect(states.length).toBeGreaterThan(0)
  })
})

describe('AudioPlayerBar 流式协作', () => {
  it('总时长未知时只显示当前时间且禁用拖动,已知总时长后解锁;拖动触发 seek-live 并切至静态音频延续状态', async () => {
    const wrapper = mount(AudioPlayerBar, {
      props: {
        src: '',
        liveActive: true,
        livePlaying: true,
        liveMuted: false,
        liveCurrentTime: 2,
        liveTotalDuration: null,
      },
    })
    expect(wrapper.find('.lm-audio-player__time').text().trim()).toBe('00:02')
    expect(wrapper.find('.lm-audio-player__time').text()).not.toContain('/')
    expect(wrapper.find('.lm-audio-player__time').text()).not.toContain('00:00')
    expect((wrapper.find('.lm-audio-player__range').element as HTMLInputElement).disabled).toBe(true)
    // 不显示任何停止试听按钮
    expect(wrapper.text()).not.toContain('停止')

    await wrapper.setProps({ src: 'blob:tts-done', liveTotalDuration: 7 })
    await wrapper.vm.$nextTick()
    expect(wrapper.find('.lm-audio-player__time').text().trim()).toBe('00:02 / 00:07')
    expect((wrapper.find('.lm-audio-player__range').element as HTMLInputElement).disabled).toBe(false)

    const range = wrapper.find('.lm-audio-player__range')
    await range.setValue('3')
    expect(wrapper.emitted('seek-live')?.[0]).toEqual([3])
    expect(wrapper.find('.lm-audio-player__time').text().trim()).toBe('00:03 / 00:07')
    // 保持继续播放与静音状态
    const audio = wrapper.find('audio').element as HTMLAudioElement
    expect(audio.muted).toBe(false)
    expect(wrapper.find('.lm-audio-player__play').attributes('title')).toBe('暂停')
    wrapper.unmount()
  })

  it('liveActive 但 src 为空时禁止拖动;liveActive 转 false 时同步静音状态', async () => {
    const wrapper = mount(AudioPlayerBar, {
      props: {
        src: '',
        liveActive: true,
        livePlaying: true,
        liveMuted: true,
        liveCurrentTime: 0,
        liveTotalDuration: 7,
      },
    })
    expect(wrapper.find('.lm-audio-player__time').text().trim()).toBe('00:00 / 00:07')
    expect((wrapper.find('.lm-audio-player__range').element as HTMLInputElement).disabled).toBe(
      true,
    )
    await wrapper.setProps({ src: 'blob:done' })
    await wrapper.vm.$nextTick()
    expect((wrapper.find('.lm-audio-player__range').element as HTMLInputElement).disabled).toBe(
      false,
    )
    const audio = wrapper.find('audio').element as HTMLAudioElement
    expect(audio.muted).toBe(false)
    await wrapper.setProps({ liveActive: false })
    await wrapper.vm.$nextTick()
    expect(audio.muted).toBe(true)
    expect(wrapper.find('.lm-audio-player__mute').attributes('title')).toBe('取消静音')
    wrapper.unmount()
  })

  it('stopToken 变化自动暂停静态 <audio>', async () => {
    const wrapper = mount(AudioPlayerBar, {
      props: { src: 'blob:static', stopToken: 0 },
    })
    const audio = wrapper.find('audio').element as HTMLAudioElement
    const pauseSpy = vi.spyOn(audio, 'pause')
    await wrapper.setProps({ stopToken: 1 })
    expect(pauseSpy).toHaveBeenCalled()
    wrapper.unmount()
  })
})
