// @vitest-environment happy-dom
import { describe, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'
import {
  filterAudioModelsBySubMode,
  formatAudioTimestamp,
  formatByteSize,
  formatCallDuration,
  PLAYGROUND_DEFAULT_TTS_PARAMS,
  PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
  resolveInitialAudioSubMode,
  useAudioPlayground,
} from '../../src'
import type {
  PlaygroundAsrRequest,
  PlaygroundAudioSender,
  PlaygroundModelOption,
  PlaygroundVoiceCloneRequest,
} from '../../src'

function createMockAudioSender(
  overrides: Partial<PlaygroundAudioSender> = {},
): PlaygroundAudioSender {
  return {
    transcribe: vi.fn(async () => ({
      text: '你好，世界',
      language: 'zh',
      durationSeconds: 2.5,
      segments: [{ id: 0, start: 0, end: 2.5, text: '你好，世界' }],
      requestId: 'req-asr',
      rawResponse: { text: '你好，世界' },
    })),
    synthesize: vi.fn(async () => ({
      audioUrl: 'blob:tts-out',
      audioSizeBytes: 20480,
      isManagedBlobUrl: true,
      requestId: 'req-tts',
      rawResponse: { format: 'mp3', size_bytes: 20480 },
    })),
    cloneVoice: vi.fn(async () => ({
      voiceId: 'vc_custom_2',
      voiceName: '复刻专属声',
      requestId: 'req-vc',
      rawResponse: { voice_id: 'vc_custom_2' },
    })),
    ...overrides,
  }
}

async function flushAsync(): Promise<void> {
  await Promise.resolve()
  await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
}

class FakeAudioContext {
  static instances: FakeAudioContext[] = []
  currentTime = 0
  destination = {}
  sources: Array<{ stopped?: boolean }> = []
  gain = { gain: { value: 1 }, connect: vi.fn(), disconnect: vi.fn() }
  resumeCalls = 0
  suspendCalls = 0
  closed = false
  constructor() {
    FakeAudioContext.instances.push(this)
  }
  createGain() {
    return this.gain
  }
  createBuffer(channels: number, length: number) {
    const data = Array.from({ length: channels }, () => new Float32Array(length))
    return {
      numberOfChannels: channels,
      length,
      sampleRate: 0,
      duration: 0,
      getChannelData: (index: number) => data[index],
      copyToChannel: (src: Float32Array, index: number) => data[index].set(src),
    }
  }
  createBufferSource() {
    const source = {
      buffer: null,
      stopped: false,
      connect: vi.fn(),
      disconnect: vi.fn(),
      start: vi.fn(),
      stop: () => {
        source.stopped = true
      },
      onended: null,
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

function pcmBytes(samples: number[]): Uint8Array {
  const out: number[] = []
  for (const sample of samples) {
    const v = sample < 0 ? sample + 0x10000 : sample
    out.push(v & 0xff, (v >>> 8) & 0xff)
  }
  return new Uint8Array(out)
}

describe('audio playground 纯函数', () => {
  const models: PlaygroundModelOption[] = [
    { label: 'whisper-v3', value: 'whisper-v3', mode: 'audio', modelType: 'stt' },
    { label: 'qwen3-tts', value: 'qwen3-tts', mode: 'audio', modelType: 'tts' },
    { label: 'omni-audio', value: 'omni-audio', mode: 'audio', modelType: 'audio' },
  ]

  it('filterAudioModelsBySubMode & resolveInitialAudioSubMode 按模型类别准确路由(3 个子页签)', () => {
    expect(filterAudioModelsBySubMode(models, 'asr').map((m) => m.value)).toEqual([
      'whisper-v3',
      'omni-audio',
    ])
    expect(filterAudioModelsBySubMode(models, 'tts').map((m) => m.value)).toEqual([
      'qwen3-tts',
      'omni-audio',
    ])
    expect(filterAudioModelsBySubMode(models, 'voice-clone').map((m) => m.value)).toEqual([
      'qwen3-tts',
      'omni-audio',
    ])
    expect(resolveInitialAudioSubMode(models, 'qwen3-tts')).toBe('tts')
    expect(resolveInitialAudioSubMode(models, 'whisper-v3')).toBe('asr')
    expect(resolveInitialAudioSubMode([models[1]])).toBe('tts')
  })

  it('格式化工具函数与语音默认参数符合交接规格', () => {
    expect(formatAudioTimestamp(65.4)).toBe('01:05.4')
    expect(formatCallDuration(125)).toBe('02:05')
    expect(formatByteSize(1536)).toBe('1.5 KB')
    expect(PLAYGROUND_DEFAULT_TTS_PARAMS).toEqual({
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
    })
    expect(PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS).toEqual({
      voiceName: '',
      referenceAudioUrl: null,
      referenceAudioName: '',
      referenceText: '',
    })
  })
})

describe('useAudioPlayground 交互', () => {
  it('语音识别: 文件校验(含空文件)、提交转写、失败解析与资源释放', async () => {
    const onError = vi.fn()
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:asr-input')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const sender = createMockAudioSender()
    const studio = useAudioPlayground({ sender, maxAudioMB: 1, onError })

    const empty = new File([], 'empty.wav', { type: 'audio/wav' })
    expect(studio.setAsrAudioFile(empty)).toBe(false)
    expect(onError).toHaveBeenCalledWith('音频文件为空，请重新选择')

    const bad = new File(['txt'], 'note.txt', { type: 'text/plain' })
    expect(studio.setAsrAudioFile(bad)).toBe(false)
    expect(onError).toHaveBeenCalledWith(expect.stringContaining('不支持的音频文件类型'))

    const tooBig = new File([new Uint8Array(2 * 1024 * 1024)], 'huge.wav', {
      type: 'audio/wav',
    })
    expect(studio.setAsrAudioFile(tooBig)).toBe(false)
    expect(onError).toHaveBeenCalledWith(expect.stringContaining('超过 1MB'))

    const ok = new File(['wav'], 'demo.wav', { type: 'audio/wav' })
    expect(studio.setAsrAudioFile(ok)).toBe(true)
    studio.asrParams.model = 'whisper-v3'
    await studio.runAsr()

    expect(studio.asrRecords.value).toHaveLength(1)
    expect(studio.asrRecords.value[0]).toMatchObject({
      status: 'done',
      text: '你好，世界',
      detectedLanguage: 'zh',
      requestId: 'req-asr',
      task: 'transcribe',
      stream: false,
    })
    studio.clearAsrRecords()
    studio.clearAsrAudio()
    expect(revokeSpy).toHaveBeenCalledWith('blob:asr-input')
    createSpy.mockRestore()
    revokeSpy.mockRestore()
  })

  it('语音翻译 + 流式识别: 透传 task/stream 与增量回调,记录实时全文与 usageSeconds', async () => {
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:asr-input-2')
    let liveTextDuringStream = ''
    let studio!: ReturnType<typeof useAudioPlayground>
    const transcribe = vi.fn(async (req: PlaygroundAsrRequest) => {
      req.onDelta?.('你好', '你好')
      liveTextDuringStream = studio.asrRecords.value[0]?.text ?? ''
      req.onDelta?.('世界', '你好世界')
      req.onSegment?.({ start: 0, end: 1.2, text: '你好世界' })
      return {
        text: '你好世界',
        durationSeconds: 1.2,
        usageSeconds: 1.5,
        segments: [{ start: 0, end: 1.2, text: '你好世界' }],
        requestId: 'req-asr-stream',
      }
    })
    studio = useAudioPlayground({
      sender: createMockAudioSender({ transcribe }),
      maxAudioMB: 1,
    })
    studio.setAsrAudioFile(new File(['wav'], 'demo.wav', { type: 'audio/wav' }))
    studio.asrParams.model = 'whisper-v3'
    studio.asrParams.task = 'translate'
    studio.asrParams.stream = true
    await studio.runAsr()
    expect(transcribe.mock.calls[0][0].params).toMatchObject({ task: 'translate', stream: true })
    expect(liveTextDuringStream).toBe('你好')
    expect(studio.asrRecords.value[0]).toMatchObject({
      status: 'done',
      text: '你好世界',
      task: 'translate',
      stream: true,
      usageSeconds: 1.5,
      durationSeconds: 1.2,
    })
    createSpy.mockRestore()
  })

  it('TTS 流式状态切换:暂存/恢复 speed 与整包格式,流式间切换不丢暂存,显式改格式清暂存', () => {
    const studio = useAudioPlayground({ sender: createMockAudioSender() })
    studio.ttsParams.speed = 1.5
    studio.setTtsStreamFormat('audio')
    expect(studio.ttsParams).toMatchObject({
      streamFormat: 'audio',
      speed: 1,
      responseFormat: 'wav',
    })
    studio.setTtsStreamFormat('sse')
    expect(studio.ttsParams).toMatchObject({ streamFormat: 'sse', speed: 1, responseFormat: 'wav' })
    studio.setTtsStreamFormat('none')
    expect(studio.ttsParams).toMatchObject({
      streamFormat: 'none',
      speed: 1.5,
      responseFormat: 'mp3',
    })

    // pcm 在切流式时保留且不记录 autoAdjustedFormatFrom
    studio.ttsParams.responseFormat = 'pcm'
    studio.ttsParams.speed = 2
    studio.setTtsStreamFormat('sse')
    expect(studio.ttsParams.responseFormat).toBe('pcm')
    expect(studio.ttsParams.speed).toBe(1)
    studio.setTtsStreamFormat('none')
    expect(studio.ttsParams.responseFormat).toBe('pcm')
    expect(studio.ttsParams.speed).toBe(2)

    // 用户显式改流式格式后,切回整包不再覆盖
    studio.ttsParams.responseFormat = 'mp3'
    studio.ttsParams.speed = 1.25
    studio.setTtsStreamFormat('audio')
    expect(studio.ttsParams.responseFormat).toBe('wav')
    studio.setTtsResponseFormat('pcm')
    expect(studio.ttsParams.responseFormat).toBe('pcm')
    studio.setTtsStreamFormat('none')
    expect(studio.ttsParams.responseFormat).toBe('pcm')
    expect(studio.ttsParams.speed).toBe(1.25)
  })

  it('参考音频来源/文件操作均清空 refText;文件校验与本地 objectURL 管理', () => {
    const onError = vi.fn()
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:tts-ref')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const studio = useAudioPlayground({ sender: createMockAudioSender(), maxAudioMB: 1, onError })

    studio.ttsParams.refAudioSource = 'url'
    studio.ttsParams.refText = '已有原文'
    studio.setTtsRefAudioSource('local')
    expect(studio.ttsParams.refAudioSource).toBe('local')
    expect(studio.ttsParams.refText).toBe('')

    studio.ttsParams.refText = '要清空'
    expect(studio.setTtsRefAudioFile(new File([], 'empty.wav', { type: 'audio/wav' }))).toBe(false)
    expect(onError).toHaveBeenCalledWith('音频文件为空，请重新选择')
    expect(studio.setTtsRefAudioFile(new File(['x'], 'note.txt', { type: 'text/plain' }))).toBe(
      false,
    )
    expect(
      studio.setTtsRefAudioFile(
        new File([new Uint8Array(2 * 1024 * 1024)], 'big.wav', { type: 'audio/wav' }),
      ),
    ).toBe(false)
    expect(studio.ttsParams.refText).toBe('要清空')

    const ok = new File(['wav'], 'ref.wav', { type: 'audio/wav' })
    expect(studio.setTtsRefAudioFile(ok)).toBe(true)
    expect(studio.ttsParams.refAudioLocalUrl).toBe('blob:tts-ref')
    expect(studio.ttsParams.refAudioLocalName).toBe('ref.wav')
    expect(studio.ttsParams.refText).toBe('')

    studio.ttsParams.refText = '再次清空'
    studio.setTtsRefAudioSource('url')
    expect(studio.ttsParams.refText).toBe('')
    studio.ttsParams.refText = '再次清空2'
    studio.clearTtsRefAudioFile()
    expect(studio.ttsParams.refAudioLocalUrl).toBeNull()
    expect(studio.ttsParams.refAudioLocalName).toBe('')
    expect(studio.ttsParams.refText).toBe('')
    expect(revokeSpy).toHaveBeenCalledWith('blob:tts-ref')
    createSpy.mockRestore()
    revokeSpy.mockRestore()
  })

  it('appendVoiceDesignTrait 追加去重特征', () => {
    const studio = useAudioPlayground({ sender: createMockAudioSender() })
    studio.appendVoiceDesignTrait('女声')
    studio.appendVoiceDesignTrait('知性播客')
    studio.appendVoiceDesignTrait('女声')
    expect(studio.ttsParams.voiceDesignInstructions).toBe('女声，知性播客')
  })

  it('runTts 自定义音色/文字描述/参考音频(/本地 Blob) 快照与记录字段', async () => {
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:local-ref')
    const synthesize = vi.fn(async () => ({
      audioUrl: 'blob:tts-out',
      downloadUrl: 'blob:tts-dl',
      downloadMime: 'audio/pcm',
      audioSizeBytes: 128,
      isManagedBlobUrl: true,
      isManagedDownloadUrl: true,
      truncated: true,
      requestId: 'req-tts',
      rawResponse: { format: 'pcm', size_bytes: 128, truncated: true },
    }))
    const sender = createMockAudioSender({ synthesize })
    const studio = useAudioPlayground({ sender })

    // custom-voice
    studio.ttsParams.model = 'qwen3-tts'
    studio.ttsParams.voice = 'nova'
    studio.ttsParams.instructions = '温柔'
    studio.ttsParams.seed = '0'
    studio.ttsParams.maxNewTokens = '64'
    studio.ttsParams.sampleRate = 24000
    studio.ttsInput.value = '  合成文本  '
    await studio.runTts()
    expect(synthesize.mock.calls[0][0]).toMatchObject({
      input: '合成文本',
      params: expect.objectContaining({
        model: 'qwen3-tts',
        synthesisMode: 'custom-voice',
        voice: 'nova',
        instructions: '温柔',
        seed: '0',
        maxNewTokens: '64',
        sampleRate: 24000,
      }),
    })
    expect(studio.ttsRecords.value[0]).toMatchObject({
      status: 'done',
      input: '合成文本',
      synthesisMode: 'custom-voice',
      voice: 'nova',
      instructions: '温柔',
      responseFormat: 'mp3',
      speed: 1,
      truncated: true,
      downloadUrl: 'blob:tts-dl',
      downloadMime: 'audio/pcm',
      isManagedDownloadUrl: true,
    })

    // voice-design:流式下实际格式与语速被记录为 wav/1
    studio.ttsParams.synthesisMode = 'voice-design'
    studio.ttsParams.voiceDesignInstructions = '温暖女声'
    studio.setTtsStreamFormat('sse')
    await studio.runTts('描述合成')
    expect(synthesize.mock.calls[1][0].params).toMatchObject({
      synthesisMode: 'voice-design',
      voiceDesignInstructions: '温暖女声',
      streamFormat: 'sse',
      responseFormat: 'wav',
      speed: 1,
    })
    expect(studio.ttsRecords.value[0]).toMatchObject({
      synthesisMode: 'voice-design',
      responseFormat: 'wav',
      speed: 1,
      streamFormat: 'sse',
    })
    studio.setTtsStreamFormat('none')

    // base local:保存原始 Blob 传给发送器
    studio.ttsParams.synthesisMode = 'base'
    studio.ttsParams.refAudioSource = 'local'
    studio.setTtsRefAudioFile(new File(['wav-data'], 'ref.wav', { type: 'audio/wav' }))
    studio.ttsParams.refText = '样本原文'
    await studio.runTts('本地参考')
    const localReq = synthesize.mock.calls[2][0]
    expect(localReq.refAudioBlob).toBeInstanceOf(Blob)
    expect(localReq.params).toMatchObject({
      synthesisMode: 'base',
      refAudioSource: 'local',
      refAudioLocalName: 'ref.wav',
      refText: '样本原文',
    })
    expect(studio.ttsRecords.value[0]).toMatchObject({
      synthesisMode: 'base',
      refAudioSource: 'local',
      refAudioLocalName: 'ref.wav',
      refAudioLocalUrl: 'blob:local-ref',
      refText: '样本原文',
    })

    // base url
    studio.ttsParams.refAudioSource = 'url'
    studio.ttsParams.refAudioUrl = 'https://example.com/ref.wav'
    studio.ttsParams.refText = '链接样本原文'
    await studio.runTts('链接参考')
    expect(synthesize.mock.calls[3][0].refAudioBlob).toBeNull()
    expect(synthesize.mock.calls[3][0].params).toMatchObject({
      synthesisMode: 'base',
      refAudioSource: 'url',
      refAudioUrl: 'https://example.com/ref.wav',
      refText: '链接样本原文',
    })
    createSpy.mockRestore()
  })

  it('runTts 参考音频直链非法时触发 onError 并阻止发送', async () => {
    const onError = vi.fn()
    const synthesize = vi.fn(async () => ({
      audioUrl: 'blob:out',
      rawResponse: {},
    }))
    const studio = useAudioPlayground({
      sender: createMockAudioSender({ synthesize }),
      onError,
    })
    studio.setSubMode('tts')
    studio.ttsParams.model = 'qwen3-tts'
    studio.ttsParams.synthesisMode = 'base'
    studio.ttsParams.refAudioSource = 'url'
    studio.ttsInput.value = '测试'
    for (const invalid of ['ftp://example.com/a.wav', 'https://user:pass@example.com/a.wav', 'not-a-url']) {
      studio.ttsParams.refAudioUrl = invalid
      await studio.runTts()
      expect(synthesize).not.toHaveBeenCalled()
      expect(studio.ttsRecords.value).toHaveLength(0)
    }
    expect(onError).toHaveBeenCalled()
    expect(onError.mock.calls[0][0]).toContain('参考音频链接无效')
  })

  it('reuseTtsRecord / rerunTtsRecord 完整恢复参数、本地参考音频 Blob/URL/文件名与 refText,并重跑', async () => {
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:local-ref-2')
    const synthesize = vi.fn(async () => ({
      audioUrl: 'blob:out',
      audioSizeBytes: 10,
      isManagedBlobUrl: true,
      rawResponse: {},
    }))
    const sender = createMockAudioSender({ synthesize })
    const studio = useAudioPlayground({ sender })
    studio.setSubMode('tts')
    studio.ttsParams.model = 'qwen3-tts'
    studio.ttsParams.synthesisMode = 'base'
    studio.ttsParams.refAudioSource = 'local'
    studio.setTtsRefAudioFile(new File(['saved-wav'], 'saved.wav', { type: 'audio/wav' }))
    studio.ttsParams.refText = '当次原文'
    studio.ttsParams.instructions = ''
    studio.ttsParams.seed = '7'
    studio.ttsParams.maxNewTokens = '32'
    studio.ttsParams.sampleRate = 8000
    studio.ttsInput.value = '原始输入'
    await studio.runTts()
    const record = studio.ttsRecords.value[0]

    // 修改当前参数并清空参考音频
    studio.ttsParams.model = 'other-model'
    studio.ttsParams.synthesisMode = 'custom-voice'
    studio.ttsParams.voice = 'nova'
    studio.ttsParams.refAudioSource = 'url'
    studio.ttsParams.refAudioUrl = 'https://other.com/a.wav'
    studio.ttsParams.refText = '被改动'
    studio.ttsParams.seed = ''
    studio.ttsInput.value = '被改动'

    studio.reuseTtsRecord(record)
    expect(studio.ttsParams).toMatchObject({
      model: 'qwen3-tts',
      synthesisMode: 'base',
      refAudioSource: 'local',
      refAudioLocalName: 'saved.wav',
      refAudioLocalUrl: 'blob:local-ref-2',
      refText: '当次原文',
      seed: '7',
      maxNewTokens: '32',
      sampleRate: 8000,
    })
    expect(studio.ttsInput.value).toBe('原始输入')

    await studio.rerunTtsRecord(record)
    expect(synthesize).toHaveBeenCalledTimes(2)
    const rerunReq = synthesize.mock.calls[1][0]
    expect(rerunReq.refAudioBlob).toBeInstanceOf(Blob)
    expect(await (rerunReq.refAudioBlob as Blob).text()).toBe('saved-wav')
    expect(rerunReq.params).toMatchObject({ refText: '当次原文', refAudioLocalName: 'saved.wav' })
    createSpy.mockRestore()
  })

  it('流式 runTts:同步初始化解析器与 Web Audio 播放器,实时更新块数/字节,收完继续播放并支持试听控制/接管/释放', async () => {
    vi.stubGlobal('AudioContext', FakeAudioContext)
    FakeAudioContext.instances = []
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:stream-out')
    const synthesize = vi.fn(async (req) => {
      const pcm = pcmBytes([1000, -2000, 3000, -4000])
      req.onAudioChunk?.({ bytes: pcm.subarray(0, 4), sampleRate: 1000, channels: 1 })
      req.onChunkProgress?.({ chunks: 1, bytes: 4 })
      req.onAudioChunk?.({ bytes: pcm.subarray(4), sampleRate: 1000, channels: 1 })
      req.onChunkProgress?.({ chunks: 2, bytes: 8 })
      const ctx = FakeAudioContext.instances[FakeAudioContext.instances.length - 1]
      expect(ctx.sources.length).toBeGreaterThanOrEqual(1)
      return {
        audioUrl: 'blob:stream-play',
        downloadUrl: 'blob:stream-pcm',
        downloadMime: 'audio/pcm',
        audioSizeBytes: 8,
        isManagedBlobUrl: true,
        isManagedDownloadUrl: true,
        truncated: true,
        requestId: 'req-stream',
        rawResponse: { stream_format: 'sse', format: 'pcm', size_bytes: 8 },
      }
    })
    const sender = createMockAudioSender({ synthesize })
    const studio = useAudioPlayground({ sender })
    studio.ttsParams.model = 'qwen3-tts'
    studio.ttsParams.voice = 'nova'
    studio.setTtsStreamFormat('sse')
    studio.setTtsResponseFormat('pcm')
    studio.ttsInput.value = '流式合成'
    await studio.runTts()

    const record = studio.ttsRecords.value[0]
    expect(synthesize).toHaveBeenCalledTimes(1)
    expect(synthesize.mock.calls[0][0].params).toMatchObject({
      streamFormat: 'sse',
      responseFormat: 'pcm',
      speed: 1,
    })
    expect(record).toMatchObject({
      status: 'done',
      streamFormat: 'sse',
      responseFormat: 'pcm',
      speed: 1,
      streamChunks: 2,
      streamBytes: 8,
      truncated: true,
      audioUrl: 'blob:stream-play',
      downloadUrl: 'blob:stream-pcm',
      downloadMime: 'audio/pcm',
      isManagedDownloadUrl: true,
    })
    expect(record.liveActive).toBe(true)
    expect(record.liveTotalDuration).toBeCloseTo(0.004, 5)
    const ctx = FakeAudioContext.instances[0]
    expect(ctx.sources.length).toBeGreaterThanOrEqual(1)
    const suspendBefore = ctx.suspendCalls
    studio.toggleTtsLivePlay(record.id)
    expect(ctx.suspendCalls).toBe(suspendBefore + 1)
    expect(record.livePlaying).toBe(false)
    studio.toggleTtsLivePlay(record.id)
    expect(record.livePlaying).toBe(true)
    studio.toggleTtsLiveMute(record.id)
    expect(ctx.gain.gain.value).toBe(0)
    expect(record.liveMuted).toBe(true)
    studio.handoffTtsLiveToFile(record.id)
    expect(record.liveActive).toBe(false)
    expect(ctx.sources.every((s) => s.stopped)).toBe(true)
    expect(ctx.closed).toBe(true)

    // 移除记录释放托管 audio/download URL
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    studio.removeTtsRecord(record.id)
    expect(revokeSpy).toHaveBeenCalledWith('blob:stream-play')
    expect(revokeSpy).toHaveBeenCalledWith('blob:stream-pcm')
    createSpy.mockRestore()
    revokeSpy.mockRestore()
    vi.unstubAllGlobals()
  })

  it('resetCurrentParams: TTS 恢复默认参数、按已加载列表选默认音色并清空流式暂存', async () => {
    const sender = createMockAudioSender({
      listVoices: vi.fn(async () => ({
        voices: ['preset-a', 'preset-b'],
        uploadedVoices: [{ id: 'up-1', name: '上传音色' }],
      })),
    })
    const studio = useAudioPlayground({ sender })
    studio.setSubMode('tts')
    studio.ttsParams.model = 'qwen3-tts'
    await studio.loadVoices('qwen3-tts')
    studio.ttsParams.voice = 'preset-b'
    studio.ttsParams.responseFormat = 'mp3'
    studio.ttsParams.speed = 2
    studio.setTtsStreamFormat('audio')
    studio.ttsParams.instructions = '改动'
    studio.ttsParams.voiceDesignInstructions = '改动'
    studio.ttsParams.seed = '0'
    studio.ttsParams.maxNewTokens = '99'
    studio.ttsParams.sampleRate = 8000

    studio.resetCurrentParams()
    expect(studio.ttsParams).toMatchObject({
      ...PLAYGROUND_DEFAULT_TTS_PARAMS,
      voice: 'preset-a',
    })

    // 清空预置后优先取 uploadedVoices[0].id
    const senderNoPreset = createMockAudioSender({
      listVoices: vi.fn(async () => ({
        voices: [],
        uploadedVoices: [{ id: 'up-1', name: '上传音色' }],
      })),
    })
    const studio2 = useAudioPlayground({ sender: senderNoPreset })
    studio2.setSubMode('tts')
    studio2.ttsParams.model = 'qwen3-tts'
    await studio2.loadVoices('qwen3-tts')
    studio2.resetCurrentParams()
    expect(studio2.ttsParams.voice).toBe('up-1')

    // 都为空则置 ''
    const studio3 = useAudioPlayground({ sender: createMockAudioSender() })
    studio3.setSubMode('tts')
    studio3.ttsParams.voice = 'manual'
    studio3.resetCurrentParams()
    expect(studio3.ttsParams.voice).toBe('')
  })

  it('loadVoices: 无有效 model 不发请求;成功时自定义在前、按 name/id 展示提交与选中规则', async () => {
    const listVoices = vi.fn(async () => ({
      voices: ['preset-a', 'preset-b'],
      uploadedVoices: [{ id: 'up-1', name: '上传音色' }],
    }))
    const sender = createMockAudioSender({
      listVoices,
      voiceCapabilities: { canQueryPresets: true, canDelete: true },
    })
    const studio = useAudioPlayground({ sender })
    expect(studio.voiceCapabilities.value).toEqual({
      canQueryPresets: true,
      canDelete: true,
    })
    expect(await studio.loadVoices()).toBe(false)
    expect(await studio.loadVoices('   ')).toBe(false)
    expect(listVoices).not.toHaveBeenCalled()

    studio.ttsParams.model = 'qwen3-tts'
    expect(await studio.loadVoices('  qwen3-tts  ', { preferredVoiceId: 'up-1' })).toBe(true)
    expect(listVoices).toHaveBeenCalledWith({
      model: 'qwen3-tts',
      signal: expect.any(AbortSignal),
    })
    expect(studio.uploadedVoices.value).toEqual([{ id: 'up-1', name: '上传音色' }])
    expect(studio.remotePresetVoices.value).toEqual(['preset-a', 'preset-b'])
    const optionValues = studio.voiceOptions.value.map((item) => item.value)
    expect(optionValues).toEqual(['up-1', 'preset-a', 'preset-b'])
    expect(studio.voiceOptions.value[0]).toMatchObject({
      label: '上传音色',
      value: 'up-1',
      source: 'uploaded',
    })
    expect(studio.voiceOptions.value[1]).toMatchObject({ label: 'preset-a', source: 'preset' })
    expect(studio.ttsParams.voice).toBe('up-1')

    // 原 ttsParams.voice 在新列表有效则保留
    studio.ttsParams.voice = 'preset-b'
    await studio.loadVoices('qwen3-tts')
    expect(studio.ttsParams.voice).toBe('preset-b')

    // 原选中无效 -> 优先第一个预置名,其次 uploaded[0].id,都为空则 ''
    studio.ttsParams.voice = 'stale'
    await studio.loadVoices('qwen3-tts')
    expect(studio.ttsParams.voice).toBe('preset-a')

    listVoices.mockResolvedValueOnce({
      voices: [],
      uploadedVoices: [{ id: 'up-2', name: '音色二' }],
    })
    studio.ttsParams.voice = 'stale'
    await studio.loadVoices('qwen3-tts')
    expect(studio.ttsParams.voice).toBe('up-2')

    listVoices.mockResolvedValueOnce({ voices: [], uploadedVoices: [] })
    studio.ttsParams.voice = 'stale'
    await studio.loadVoices('qwen3-tts')
    expect(studio.ttsParams.voice).toBe('')
  })

  it('loadVoices: 并发隔离忽略迟到响应;失败清空列表并记 voicesError,绝不回落内置列表', async () => {
    let resolveFirst!: (value: {
      voices: string[]
      uploadedVoices: Array<{ id: string; name: string }>
    }) => void
    const firstPromise = new Promise<{
      voices: string[]
      uploadedVoices: Array<{ id: string; name: string }>
    }>((resolve) => {
      resolveFirst = resolve
    })
    const listVoices = vi
      .fn()
      .mockReturnValueOnce(firstPromise)
      .mockResolvedValueOnce({ voices: ['new-preset'], uploadedVoices: [] })
    const sender = createMockAudioSender({
      listVoices,
      voiceCapabilities: { canQueryPresets: true, canDelete: true },
    })
    const studio = useAudioPlayground({ sender })
    studio.ttsParams.model = 'new-model'
    const first = studio.loadVoices('old-model')
    const second = studio.loadVoices('new-model')
    expect(await second).toBe(true)
    expect(studio.remotePresetVoices.value).toEqual(['new-preset'])
    const firstSignal = listVoices.mock.calls[0][0].signal as AbortSignal
    expect(firstSignal.aborted).toBe(true)
    resolveFirst({ voices: ['old-preset'], uploadedVoices: [] })
    expect(await first).toBe(false)
    expect(studio.remotePresetVoices.value).toEqual(['new-preset'])

    // 失败清空当前列表与旧选中项,不回退内置 alloy
    studio.ttsParams.voice = 'new-preset'
    listVoices.mockRejectedValueOnce(new Error('voice list boom'))
    expect(await studio.loadVoices('new-model')).toBe(false)
    expect(studio.voicesError.value).toContain('voice list boom')
    expect(studio.voicesLoaded.value).toBe(false)
    expect(studio.remotePresetVoices.value).toEqual([])
    expect(studio.uploadedVoices.value).toEqual([])
    expect(studio.voiceOptions.value).toEqual([])
    expect(studio.ttsParams.voice).toBe('')

    // 手动输入的列表外音色在失败时保留
    const studio2 = useAudioPlayground({ sender: createMockAudioSender({ listVoices }) })
    studio2.ttsParams.voice = 'manual-voice'
    listVoices.mockRejectedValueOnce(new Error('second boom'))
    await studio2.loadVoices('m2')
    expect(studio2.ttsParams.voice).toBe('manual-voice')
  })

  it('loadVoices 会话元信息仅补充当前列表内 ID 的说明,绝不注入列表外音色', async () => {
    const listVoices = vi.fn(async () => ({ voices: [], uploadedVoices: [] }))
    const cloneVoice = vi.fn(async () => ({
      voiceId: 'vc_meta',
      voiceName: '上传音色',
      requestId: 'req-clone',
      rawResponse: {},
    }))
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:clone-ref')
    const sender = createMockAudioSender({ listVoices, cloneVoice })
    const studio = useAudioPlayground({ sender })
    studio.voiceCloneParams.model = 'qwen3-tts'
    studio.voiceCloneParams.voiceName = '音色'
    studio.setCloneReferenceFile(new File(['wav'], 'ref.wav', { type: 'audio/wav' }))
    studio.voiceCloneParams.referenceText = '样本原文'
    await studio.runVoiceClone()
    expect(studio.voiceCloneRecords.value[0]).toMatchObject({
      status: 'done',
      voiceId: 'vc_meta',
      voiceName: '上传音色',
    })

    // 列表不包含 vc_meta 时不注入
    await studio.loadVoices('qwen3-tts')
    expect(studio.voiceOptions.value).toEqual([])

    // 列表包含时才使用会话元信息补充说明
    listVoices.mockResolvedValueOnce({
      voices: [],
      uploadedVoices: [{ id: 'vc_meta', name: '上传音色' }],
    })
    await studio.loadVoices('qwen3-tts')
    expect(studio.voiceOptions.value).toHaveLength(1)
    expect(studio.voiceOptions.value[0]).toMatchObject({
      value: 'vc_meta',
      label: '上传音色',
      source: 'uploaded',
      description: '样本原文',
      model: 'qwen3-tts',
    })
    createSpy.mockRestore()
  })

  it('deleteVoice: 成功后清除匹配选中值并刷新列表;失败保留原记录并触发 onError', async () => {
    const onError = vi.fn()
    const listVoices = vi.fn(async () => ({
      voices: ['preset-a'],
      uploadedVoices: [{ id: 'up-1', name: '上传音色' }],
    }))
    const deleteVoice = vi.fn(async () => ({ success: true }))
    const sender = createMockAudioSender({
      listVoices,
      deleteVoice,
      voiceCapabilities: { canQueryPresets: true, canDelete: true },
    })
    const studio = useAudioPlayground({ sender, onError })
    studio.ttsParams.model = 'qwen3-tts'
    await studio.loadVoices('qwen3-tts')
    studio.ttsParams.voice = 'up-1'
    listVoices.mockResolvedValueOnce({ voices: ['preset-a'], uploadedVoices: [] })
    expect(await studio.deleteVoice('up-1')).toBe(true)
    expect(deleteVoice).toHaveBeenCalledWith('up-1')
    expect(studio.uploadedVoices.value).toEqual([])
    expect(studio.ttsParams.voice).not.toBe('up-1')
    expect(studio.ttsParams.voice).toBe('preset-a')

    // 删除失败保留原记录并触发 onError
    listVoices.mockResolvedValueOnce({
      voices: [],
      uploadedVoices: [{ id: 'up-2', name: '保留音色' }],
    })
    await studio.loadVoices('qwen3-tts')
    deleteVoice.mockRejectedValueOnce(new Error('delete boom'))
    expect(await studio.deleteVoice('up-2')).toBe(false)
    expect(studio.uploadedVoices.value).toHaveLength(1)
    expect(studio.uploadedVoices.value[0].id).toBe('up-2')
    expect(onError).toHaveBeenCalledWith(expect.stringContaining('delete boom'))
  })

  it('resetVoices: 中断在途请求、清空列表/错误/加载态/选中值与会话补充元信息', async () => {
    const listVoices = vi.fn(async () => ({
      voices: ['model-voice-a'],
      uploadedVoices: [{ id: 'voice_up_1', name: '上传音色' }],
    }))
    const deleteVoice = vi.fn(async () => ({ success: true }))
    const sender = createMockAudioSender({
      listVoices,
      deleteVoice,
      voiceCapabilities: { canQueryPresets: true, canDelete: true },
    })
    const studio = useAudioPlayground({ sender })
    studio.ttsParams.model = 'qwen3-tts'
    await studio.loadVoices('qwen3-tts')
    studio.ttsParams.voice = 'voice_up_1'
    studio.resetVoices()
    expect(studio.remotePresetVoices.value).toEqual([])
    expect(studio.uploadedVoices.value).toEqual([])
    expect(studio.voicesError.value).toBe('')
    expect(studio.voicesLoaded.value).toBe(false)
    expect(studio.voicesLoading.value).toBe(false)
    expect(studio.ttsParams.voice).toBe('')
    expect(studio.voiceOptions.value).toEqual([])
    expect(studio.pendingVoiceId.value).toBeNull()
  })

  it('runVoiceClone / reuseVoiceCloneRecord: 单次上传记录、保存原始 Blob 与样本原文并回填', async () => {
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:clone-ref')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const cloneVoice = vi.fn(async (_req: PlaygroundVoiceCloneRequest) => ({
      voiceId: 'vc_custom_2',
      voiceName: '复刻专属声',
      requestId: 'req-vc',
      rawResponse: { voice_id: 'vc_custom_2' },
    }))
    const synthesize = vi.fn()
    const sender = createMockAudioSender({ cloneVoice, synthesize })
    const studio = useAudioPlayground({ sender })
    studio.voiceCloneParams.model = 'qwen3-tts'
    studio.voiceCloneParams.voiceName = '  BrandVoice '
    studio.voiceCloneParams.referenceText = ' 样本原文 '
    studio.setCloneReferenceFile(new File(['ref-wav'], 'speaker.wav', { type: 'audio/wav' }))
    await studio.runVoiceClone()
    expect(cloneVoice).toHaveBeenCalledTimes(1)
    expect(synthesize).not.toHaveBeenCalled()
    const req = cloneVoice.mock.calls[0][0]
    expect(req.params).toMatchObject({
      model: 'qwen3-tts',
      voiceName: '  BrandVoice ',
      referenceText: ' 样本原文 ',
      referenceAudioName: 'speaker.wav',
    })
    expect(req.referenceFileName).toBe('speaker.wav')
    expect(await req.referenceAudioBlob.text()).toBe('ref-wav')
    expect(studio.voiceCloneRecords.value[0]).toMatchObject({
      status: 'done',
      voiceId: 'vc_custom_2',
      voiceName: '复刻专属声',
      model: 'qwen3-tts',
      referenceAudioName: 'speaker.wav',
      referenceAudioUrl: 'blob:clone-ref',
      referenceText: '样本原文',
      requestId: 'req-vc',
    })

    // 修改当前参数后回填:恢复文件/模型/音色名/样本原文
    const record = studio.voiceCloneRecords.value[0]
    studio.voiceCloneParams.model = 'other'
    studio.voiceCloneParams.voiceName = 'changed'
    studio.voiceCloneParams.referenceText = 'changed'
    studio.clearCloneReference()
    studio.reuseVoiceCloneRecord(record)
    expect(studio.voiceCloneParams).toMatchObject({
      model: 'qwen3-tts',
      voiceName: '复刻专属声',
      referenceAudioName: 'speaker.wav',
      referenceAudioUrl: 'blob:clone-ref',
      referenceText: '样本原文',
    })
    cloneVoice.mockResolvedValueOnce({ voiceId: 'vc2', voiceName: '第二个', rawResponse: {} })
    await studio.runVoiceClone()
    expect(cloneVoice).toHaveBeenCalledTimes(2)
    const secondReq = cloneVoice.mock.calls[1][0]
    expect(await secondReq.referenceAudioBlob.text()).toBe('ref-wav')
    expect(secondReq.referenceFileName).toBe('speaker.wav')

    // 删除本地记录:当记录引用的 URL 非当前值且无其他引用时释放
    const secondRecord = studio.voiceCloneRecords.value[0]
    studio.clearCloneReference()
    studio.removeVoiceCloneRecord(secondRecord.id)
    // 另一条记录仍引用同一 URL 时暂不释放
    expect(revokeSpy).not.toHaveBeenCalledWith('blob:clone-ref')
    studio.removeVoiceCloneRecord(studio.voiceCloneRecords.value[0].id)
    expect(revokeSpy).toHaveBeenCalledWith('blob:clone-ref')
    createSpy.mockRestore()
    revokeSpy.mockRestore()
  })

  it('reuseVoiceCloneRecord 覆盖前释放不再被任何记录引用的旧 URL', async () => {
    let urlCounter = 0
    const createSpy = vi
      .spyOn(URL, 'createObjectURL')
      .mockImplementation(() => `blob:clone-url-${++urlCounter}`)
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const cloneVoice = vi.fn(async () => ({
      voiceId: 'vc_release',
      voiceName: '回填音色',
      rawResponse: {},
    }))
    const studio = useAudioPlayground({
      sender: createMockAudioSender({ cloneVoice }),
    })
    studio.voiceCloneParams.model = 'qwen3-tts'
    studio.voiceCloneParams.voiceName = 'first'
    studio.setCloneReferenceFile(new File(['ref1'], 'ref1.wav', { type: 'audio/wav' }))
    await studio.runVoiceClone()
    const record = studio.voiceCloneRecords.value[0]
    expect(record.referenceAudioUrl).toBe('blob:clone-url-1')

    // 当前参数切到新样本 URL2;记录仍引用 URL1
    studio.setCloneReferenceFile(new File(['ref2'], 'ref2.wav', { type: 'audio/wav' }))
    expect(studio.voiceCloneParams.referenceAudioUrl).toBe('blob:clone-url-2')
    studio.reuseVoiceCloneRecord(record)
    expect(studio.voiceCloneParams.referenceAudioUrl).toBe('blob:clone-url-1')
    // URL2 不再被任何记录引用,覆盖前必须释放
    expect(revokeSpy).toHaveBeenCalledWith('blob:clone-url-2')
    expect(revokeSpy).not.toHaveBeenCalledWith('blob:clone-url-1')
    createSpy.mockRestore()
    revokeSpy.mockRestore()
  })

  it('useVoiceInTts: 切换 custom-voice/模型/目标音色并触发列表校验,不自动合成', async () => {
    const listVoices = vi.fn(async () => ({
      voices: ['preset-a'],
      uploadedVoices: [{ id: 'vc_keep', name: '保留音色' }],
    }))
    const synthesize = vi.fn()
    const sender = createMockAudioSender({ listVoices, synthesize })
    const studio = useAudioPlayground({ sender })
    studio.useVoiceInTts('vc_keep', 'qwen3-tts')
    expect(studio.ttsParams.synthesisMode).toBe('custom-voice')
    expect(studio.ttsParams.model).toBe('qwen3-tts')
    expect(studio.subMode.value).toBe('tts')
    expect(synthesize).not.toHaveBeenCalled()
    await flushAsync()
    expect(listVoices).toHaveBeenCalledTimes(1)
    expect(listVoices.mock.calls[0][0].model).toBe('qwen3-tts')
    expect(studio.ttsParams.voice).toBe('vc_keep')

    // 列表不存在目标音色时校验回退默认项
    listVoices.mockResolvedValueOnce({ voices: ['preset-a'], uploadedVoices: [] })
    studio.useVoiceInTts('vc_missing')
    await flushAsync()
    expect(studio.ttsParams.voice).toBe('preset-a')
    expect(synthesize).not.toHaveBeenCalled()
  })

  it('subModeStorageKey: 旧值 voice-design 映射 tts 且 hasRestoredSubMode=true,旧 realtime 回退 asr', () => {
    const key = 'llmpod:test:playground:audio-sub-mode'
    localStorage.removeItem(key)

    const first = useAudioPlayground({ subModeStorageKey: key })
    expect(first.subMode.value).toBe('asr')
    expect(first.hasRestoredSubMode).toBe(false)

    first.setSubMode('voice-clone')
    expect(localStorage.getItem(key)).toBe('voice-clone')
    const second = useAudioPlayground({ subModeStorageKey: key })
    expect(second.subMode.value).toBe('voice-clone')
    expect(second.hasRestoredSubMode).toBe(true)

    // 旧值 voice-design 映射到 tts
    localStorage.setItem(key, 'voice-design')
    const legacyDesign = useAudioPlayground({ subModeStorageKey: key })
    expect(legacyDesign.subMode.value).toBe('tts')
    expect(legacyDesign.hasRestoredSubMode).toBe(true)

    localStorage.setItem(key, 'unknown-mode')
    const fallback = useAudioPlayground({ subModeStorageKey: key })
    expect(fallback.subMode.value).toBe('asr')
    expect(fallback.hasRestoredSubMode).toBe(false)

    localStorage.setItem(key, 'realtime')
    const legacy = useAudioPlayground({ subModeStorageKey: key })
    expect(legacy.subMode.value).toBe('asr')
    expect(legacy.hasRestoredSubMode).toBe(false)

    localStorage.removeItem(key)
  })

  it('stopAllActivePlayback: 切子页签/发起新合成/卸载自动停止 Web Audio 并递增 playbackStopSeq', async () => {
    vi.stubGlobal('AudioContext', FakeAudioContext)
    FakeAudioContext.instances = []
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:live')
    const synthesize = vi.fn(async (req) => {
      req.onAudioChunk?.({ bytes: pcmBytes([1000, 2000]), sampleRate: 1000, channels: 1 })
      req.onChunkProgress?.({ chunks: 1, bytes: 4 })
      return {
        audioUrl: 'blob:live-play',
        isManagedBlobUrl: true,
        audioSizeBytes: 4,
        rawResponse: {},
      }
    })
    const sender = createMockAudioSender({ synthesize })
    const studio = useAudioPlayground({ sender })
    studio.ttsParams.model = 'qwen3-tts'
    studio.ttsParams.voice = 'nova'
    studio.ttsParams.streamFormat = 'sse'
    studio.ttsParams.responseFormat = 'pcm'
    studio.ttsInput.value = '流式'
    const seq0 = studio.playbackStopSeq.value
    await studio.runTts()
    expect(studio.playbackStopSeq.value).toBeGreaterThan(seq0)
    expect(studio.ttsRecords.value[0].liveActive).toBe(true)
    const ctx = FakeAudioContext.instances[0]
    const seq1 = studio.playbackStopSeq.value
    studio.setSubMode('voice-clone')
    expect(studio.playbackStopSeq.value).toBe(seq1 + 1)
    expect(studio.ttsRecords.value[0].liveActive).toBe(false)
    expect(ctx.closed).toBe(true)
    expect(ctx.sources.every((s) => s.stopped)).toBe(true)
    createSpy.mockRestore()
    vi.unstubAllGlobals()
  })

  it('作用域卸载中断在途请求并释放托管 objectURL', async () => {
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const sender = createMockAudioSender({
      synthesize: vi.fn(async ({ signal }) => {
        return await new Promise((resolve, reject) => {
          signal.addEventListener('abort', () =>
            reject(new DOMException('Aborted', 'AbortError')),
          )
        })
      }),
    })
    const scope = effectScope()
    let studio!: ReturnType<typeof useAudioPlayground>
    scope.run(() => {
      studio = useAudioPlayground({ sender })
    })
    studio.ttsParams.model = 'qwen3-tts'
    studio.ttsParams.voice = 'nova'
    studio.ttsInput.value = '测试'
    const pending = studio.runTts()
    scope.stop()
    await pending
    expect(revokeSpy).not.toHaveBeenCalledWith(expect.stringContaining('tts-out'))
    revokeSpy.mockRestore()
  })

  it('retryTtsRecord / retryAsrRecord / retryVoiceCloneRecord 原地重试并保留音频样本与时间戳', async () => {
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:retry-sample')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    let ttsCalls = 0
    let asrCalls = 0
    let cloneCalls = 0
    const sender = createMockAudioSender({
      synthesize: vi.fn(async (req) => {
        ttsCalls += 1
        if (ttsCalls === 1) throw new Error('合成服务超时')
        expect(req.refAudioBlob).toBeInstanceOf(File)
        return {
          audioUrl: 'blob:tts-retried',
          audioSizeBytes: 4096,
          requestId: 'req-tts-retry',
        }
      }),
      transcribe: vi.fn(async (req) => {
        asrCalls += 1
        if (asrCalls === 1) throw new Error('识别服务繁忙')
        expect(req.audioFile).toBeInstanceOf(File)
        return { text: '重试识别成功', requestId: 'req-asr-retry' }
      }),
      cloneVoice: vi.fn(async (req) => {
        cloneCalls += 1
        if (cloneCalls === 1) throw new Error('上传失败')
        expect(req.referenceAudioBlob).toBeInstanceOf(File)
        return { voiceId: 'vc_retried', voiceName: '重试音色', requestId: 'req-vc-retry' }
      }),
    })

    const studio = useAudioPlayground({ sender })

    // 1) TTS(参考音频本地文件) 失败后原地重试
    studio.ttsParams.model = 'qwen3-tts'
    studio.ttsParams.synthesisMode = 'base'
    studio.setTtsRefAudioSource('local')
    studio.setTtsRefAudioFile(new File(['wav'], 'ref.wav', { type: 'audio/wav' }))
    studio.ttsInput.value = '原地重试合成'
    await studio.runTts()
    expect(studio.ttsRecords.value).toHaveLength(1)
    expect(studio.ttsRecords.value[0].status).toBe('error')
    expect(typeof studio.ttsRecords.value[0].createdAt).toBe('number')

    await studio.retryTtsRecord(studio.ttsRecords.value[0])
    expect(studio.ttsRecords.value).toHaveLength(1)
    expect(studio.ttsRecords.value[0].status).toBe('done')
    expect(studio.ttsRecords.value[0].audioUrl).toBe('blob:tts-retried')

    // 2) ASR 失败后原地重试
    studio.asrParams.model = 'whisper-v3'
    studio.setAsrAudioFile(new File(['wav'], 'asr.wav', { type: 'audio/wav' }))
    await studio.runAsr()
    expect(studio.asrRecords.value).toHaveLength(1)
    expect(studio.asrRecords.value[0].status).toBe('error')
    expect(typeof studio.asrRecords.value[0].createdAt).toBe('number')

    await studio.retryAsrRecord(studio.asrRecords.value[0])
    expect(studio.asrRecords.value).toHaveLength(1)
    expect(studio.asrRecords.value[0].status).toBe('done')
    expect(studio.asrRecords.value[0].text).toBe('重试识别成功')

    // 3) 音色上传失败后原地重试
    studio.voiceCloneParams.model = 'qwen3-tts'
    studio.setCloneReferenceFile(new File(['wav'], 'clone.wav', { type: 'audio/wav' }))
    await studio.runVoiceClone()
    expect(studio.voiceCloneRecords.value).toHaveLength(1)
    expect(studio.voiceCloneRecords.value[0].status).toBe('error')
    expect(typeof studio.voiceCloneRecords.value[0].createdAt).toBe('number')

    await studio.retryVoiceCloneRecord(studio.voiceCloneRecords.value[0])
    expect(studio.voiceCloneRecords.value).toHaveLength(1)
    expect(studio.voiceCloneRecords.value[0].status).toBe('done')
    expect(studio.voiceCloneRecords.value[0].voiceId).toBe('vc_retried')

    createSpy.mockRestore()
    revokeSpy.mockRestore()
  })
})
