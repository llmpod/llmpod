// @vitest-environment happy-dom
import { describe, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'
import {
  filterAudioModelsBySubMode,
  formatAudioTimestamp,
  formatByteSize,
  formatCallDuration,
  resolveInitialAudioSubMode,
  useAudioPlayground,
} from '../../src'
import type { PlaygroundAsrRequest, PlaygroundAudioSender, PlaygroundModelOption } from '../../src'

function createMockAudioSender(overrides: Partial<PlaygroundAudioSender> = {}): PlaygroundAudioSender {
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
    designVoice: vi.fn(async () => ({
      voiceId: 'vd_custom_1',
      voiceName: '知性播客女声',
      audioUrl: 'https://cdn.example.com/vd.wav',
      isManagedBlobUrl: false,
      requestId: 'req-vd',
      rawResponse: { voice_id: 'vd_custom_1' },
    })),
    cloneVoice: vi.fn(async () => ({
      voiceId: 'vc_custom_2',
      voiceName: '复刻专属声',
      audioUrl: 'https://cdn.example.com/vc.wav',
      isManagedBlobUrl: false,
      requestId: 'req-vc',
      rawResponse: { voice_id: 'vc_custom_2' },
    })),
    ...overrides,
  }
}

describe('audio playground 纯函数', () => {
  const models: PlaygroundModelOption[] = [
    { label: 'whisper-v3', value: 'whisper-v3', mode: 'audio', modelType: 'stt' },
    { label: 'qwen3-tts', value: 'qwen3-tts', mode: 'audio', modelType: 'tts' },
    { label: 'omni-audio', value: 'omni-audio', mode: 'audio', modelType: 'audio' },
  ]

  it('filterAudioModelsBySubMode & resolveInitialAudioSubMode 按模型类别准确路由(已移除 realtime)', () => {
    expect(filterAudioModelsBySubMode(models, 'asr').map((m) => m.value)).toEqual([
      'whisper-v3',
      'omni-audio',
    ])
    expect(filterAudioModelsBySubMode(models, 'tts').map((m) => m.value)).toEqual([
      'qwen3-tts',
      'omni-audio',
    ])
    expect(filterAudioModelsBySubMode(models, 'voice-design').map((m) => m.value)).toEqual([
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

  it('格式化工具函数', () => {
    expect(formatAudioTimestamp(65.4)).toBe('01:05.4')
    expect(formatCallDuration(125)).toBe('02:05')
    expect(formatByteSize(1536)).toBe('1.5 KB')
  })
})

describe('useAudioPlayground 交互', () => {
  it('语音识别: 文件校验、提交转写、失败解析与资源释放', async () => {
    const onError = vi.fn()
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:asr-input')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const sender = createMockAudioSender()
    const studio = useAudioPlayground({ sender, maxAudioMB: 1, onError })

    const bad = new File(['txt'], 'note.txt', { type: 'text/plain' })
    expect(studio.setAsrAudioFile(bad)).toBe(false)
    expect(onError).toHaveBeenCalledWith(expect.stringContaining('不支持的音频文件类型'))

    const tooBig = new File([new Uint8Array(2 * 1024 * 1024)], 'huge.wav', { type: 'audio/wav' })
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
    const onError = vi.fn()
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
      onError,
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
    expect(studio.asrRecords.value[0].segments).toHaveLength(1)
    createSpy.mockRestore()
  })

  it('语音合成 + 音色设计 + 音色复刻: 产物音色自动注册并可一键带入语音合成', async () => {
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:clone-ref')
    const sender = createMockAudioSender()
    const studio = useAudioPlayground({ sender })

    // 音色设计(试听文本可选)
    studio.voiceDesignParams.model = 'qwen3-tts'
    studio.appendDesignTrait('女声')
    studio.appendDesignTrait('知性播客')
    expect(studio.voiceDesignParams.voiceDescription).toBe('女声，知性播客')
    studio.voiceDesignParams.previewText = '试听台词'
    await studio.runVoiceDesign()

    expect(studio.voiceDesignRecords.value[0]).toMatchObject({
      status: 'done',
      voiceId: 'vd_custom_1',
    })
    expect(studio.customVoices.value[0]).toMatchObject({
      value: 'vd_custom_1',
      source: 'designed',
    })

    // 一键带入语音合成并执行合成
    studio.useVoiceInTts('vd_custom_1')
    expect(studio.subMode.value).toBe('tts')
    expect(studio.ttsParams.voice).toBe('vd_custom_1')
    studio.ttsParams.model = 'qwen3-tts'
    studio.ttsInput.value = '用设计音色朗读一段文本'
    await studio.runTts()
    expect(studio.ttsRecords.value[0]).toMatchObject({
      status: 'done',
      voice: 'vd_custom_1',
      audioUrl: 'blob:tts-out',
    })

    studio.removeTtsRecord(studio.ttsRecords.value[0].id)
    expect(revokeSpy).toHaveBeenCalledWith('blob:tts-out')

    // 音色复刻
    studio.voiceCloneParams.model = 'qwen3-tts'
    studio.voiceCloneParams.voiceName = '复刻专属声'
    studio.setCloneReferenceFile(new File(['ref'], 'speaker.wav', { type: 'audio/wav' }))
    await studio.runVoiceClone()
    expect(studio.voiceCloneRecords.value[0]).toMatchObject({
      status: 'done',
      voiceId: 'vc_custom_2',
    })
    expect(studio.customVoices.value.some((v) => v.value === 'vc_custom_2' && v.source === 'cloned')).toBe(
      true,
    )

    createSpy.mockRestore()
    revokeSpy.mockRestore()
  })

  it('音色注册成功但试听失败: 保留 voiceId 与音色并标记 previewError', async () => {
    const designVoice = vi.fn(async () => ({
      voiceId: 'vd_keep_1',
      voiceName: '保留音色',
      audioUrl: '',
      previewError: '试听合成失败：500',
    }))
    const cloneVoice = vi.fn(async () => ({
      voiceId: 'vc_keep_2',
      voiceName: '保留复刻',
      audioUrl: '',
      previewError: '试听合成失败：502',
    }))
    const sender = createMockAudioSender({ designVoice, cloneVoice })
    const studio = useAudioPlayground({ sender })

    studio.voiceDesignParams.model = 'qwen3-tts'
    studio.voiceDesignParams.voiceDescription = '温暖女声'
    await studio.runVoiceDesign()
    expect(studio.voiceDesignRecords.value[0]).toMatchObject({
      status: 'done',
      voiceId: 'vd_keep_1',
      previewError: '试听合成失败：500',
    })
    expect(studio.customVoices.value.some((v) => v.value === 'vd_keep_1')).toBe(true)

    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:clone-ref-2')
    studio.voiceCloneParams.model = 'qwen3-tts'
    studio.setCloneReferenceFile(new File(['ref'], 'speaker.wav', { type: 'audio/wav' }))
    await studio.runVoiceClone()
    expect(studio.voiceCloneRecords.value[0]).toMatchObject({
      status: 'done',
      voiceId: 'vc_keep_2',
      previewError: '试听合成失败：502',
    })
    expect(studio.customVoices.value.some((v) => v.value === 'vc_keep_2')).toBe(true)
    createSpy.mockRestore()
  })

  it('TTS 流式 SSE: 记录 streamFormat 与块数/字节进度', async () => {
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const synthesize = vi.fn(async (req) => {
      req.onChunkProgress?.({ chunks: 1, bytes: 64 })
      req.onChunkProgress?.({ chunks: 2, bytes: 128 })
      const audioUrl = 'blob:tts-sse-out'
      return {
        audioUrl,
        audioSizeBytes: 128,
        isManagedBlobUrl: true,
        requestId: 'req-tts-sse',
        rawResponse: { stream_format: 'sse' },
      }
    })
    const studio = useAudioPlayground({ sender: createMockAudioSender({ synthesize }) })
    studio.ttsParams.model = 'qwen3-tts'
    studio.ttsParams.streamFormat = 'sse'
    studio.ttsInput.value = '流式合成'
    await studio.runTts()

    expect(studio.ttsRecords.value[0]).toMatchObject({
      status: 'done',
      streamFormat: 'sse',
      streamChunks: 2,
      streamBytes: 128,
      audioUrl: 'blob:tts-sse-out',
    })
    studio.removeTtsRecord(studio.ttsRecords.value[0].id)
    expect(revokeSpy).toHaveBeenCalledWith('blob:tts-sse-out')
    revokeSpy.mockRestore()
  })

  it('音色列表: 拉取合并自定义音色、失败回落内置预设、删除并刷新', async () => {
    const onInfo = vi.fn()
    const onError = vi.fn()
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
    const studio = useAudioPlayground({ sender, onInfo, onError })
    studio.ttsParams.model = 'qwen3-tts'

    expect(studio.voiceCapabilities.value).toEqual({ canQueryPresets: true, canDelete: true })
    expect(await studio.loadVoices()).toBe(true)
    expect(listVoices).toHaveBeenCalledWith({
      model: 'qwen3-tts',
      signal: expect.any(AbortSignal),
    })
    expect(studio.uploadedVoices.value).toEqual([{ id: 'voice_up_1', name: '上传音色' }])
    expect(studio.remotePresetVoices.value).toEqual(['model-voice-a'])
    const optionValues = studio.voiceOptions.value.map((item) => item.value)
    expect(optionValues.indexOf('voice_up_1')).toBeGreaterThanOrEqual(0)
    expect(optionValues.indexOf('voice_up_1')).toBeLessThan(optionValues.indexOf('model-voice-a'))

    // 远端 voices 为空兜底内置预设音色
    listVoices.mockResolvedValueOnce({ voices: [], uploadedVoices: [] })
    await studio.loadVoices()
    expect(studio.voiceOptions.value.some((item) => item.value === 'alloy')).toBe(true)

    // 失败静默: 不弹全局 toast/onInfo,仅落内联 voicesError 并回落内置预设
    listVoices.mockRejectedValueOnce(new Error('voice list boom'))
    expect(await studio.loadVoices()).toBe(false)
    expect(onInfo).not.toHaveBeenCalled()
    expect(onError).not.toHaveBeenCalled()
    expect(studio.voicesError.value).toContain('voice list boom')
    expect(studio.voiceOptions.value.some((item) => item.value === 'alloy')).toBe(true)

    // 删除自定义音色并刷新
    listVoices.mockResolvedValueOnce({
      voices: [],
      uploadedVoices: [{ id: 'voice_up_1', name: '上传音色' }],
    })
    await studio.loadVoices()
    studio.ttsParams.voice = 'voice_up_1'
    listVoices.mockResolvedValueOnce({ voices: [], uploadedVoices: [] })
    expect(await studio.deleteVoice('voice_up_1')).toBe(true)
    expect(deleteVoice).toHaveBeenCalledWith('voice_up_1')
    expect(studio.ttsParams.voice).toBe('')
    expect(studio.uploadedVoices.value).toEqual([])
  })

  it('resetVoices: 切换 Key 时清空会话/远端自定义音色并重置被清空的选中项', async () => {
    const listVoices = vi.fn(async () => ({
      voices: ['model-voice-a'],
      uploadedVoices: [{ id: 'voice_up_reset', name: '上传音色' }],
    }))
    const sender = createMockAudioSender({
      listVoices,
      voiceCapabilities: { canQueryPresets: true, canDelete: true },
    })
    const studio = useAudioPlayground({ sender })
    studio.ttsParams.model = 'qwen3-tts'
    await studio.loadVoices()
    studio.voiceDesignParams.model = 'qwen3-tts'
    studio.voiceDesignParams.voiceDescription = '温暖女声'
    await studio.runVoiceDesign()
    expect(studio.customVoices.value).toHaveLength(1)
    expect(studio.uploadedVoices.value).toHaveLength(1)
    expect(studio.remotePresetVoices.value).toEqual(['model-voice-a'])

    // 选中已清空的自定义音色:重置为默认音色
    studio.ttsParams.voice = 'vd_custom_1'
    studio.resetVoices()
    expect(studio.customVoices.value).toEqual([])
    expect(studio.uploadedVoices.value).toEqual([])
    expect(studio.remotePresetVoices.value).toEqual([])
    expect(studio.voicesError.value).toBe('')
    expect(studio.ttsParams.voice).toBe('alloy')

    // 非自定义音色(远端预置):重置后保留
    studio.ttsParams.voice = 'model-voice-a'
    studio.resetVoices()
    expect(studio.ttsParams.voice).toBe('model-voice-a')
  })

  it('自定义音色与网关 uploaded_voices 按 id 去重合并', async () => {
    const sender = createMockAudioSender({
      listVoices: vi.fn(async () => ({
        voices: [],
        uploadedVoices: [{ id: 'voice_dup_1', name: '网关音色' }],
      })),
      designVoice: vi.fn(async () => ({
        voiceId: 'voice_dup_1',
        voiceName: '网关音色',
        audioUrl: '',
      })),
    })
    const studio = useAudioPlayground({ sender })
    await studio.loadVoices()
    studio.voiceDesignParams.model = 'qwen3-tts'
    studio.voiceDesignParams.voiceDescription = '温暖'
    await studio.runVoiceDesign()
    const merged = studio.allCustomVoices.value.filter((item) => item.value === 'voice_dup_1')
    expect(merged).toHaveLength(1)
  })

  it('subModeStorageKey: 记忆有效子能力,旧值 realtime 安全回退 asr', () => {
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

    second.useVoiceInTts('vd_custom_1')
    expect(second.subMode.value).toBe('tts')
    expect(localStorage.getItem(key)).toBe('tts')

    localStorage.setItem(key, 'unknown-mode')
    const fallback = useAudioPlayground({ subModeStorageKey: key })
    expect(fallback.subMode.value).toBe('asr')
    expect(fallback.hasRestoredSubMode).toBe(false)

    // 旧版本持久化的 realtime 值不再属于有效子能力,自然回退 asr
    localStorage.setItem(key, 'realtime')
    const legacy = useAudioPlayground({ subModeStorageKey: key })
    expect(legacy.subMode.value).toBe('asr')
    expect(legacy.hasRestoredSubMode).toBe(false)

    localStorage.removeItem(key)
  })

  it('作用域卸载中断在途请求并释放托管 objectURL', async () => {
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const sender = createMockAudioSender({
      synthesize: vi.fn(async ({ signal }) => {
        return await new Promise((resolve, reject) => {
          signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
        })
      }),
    })
    const scope = effectScope()
    let studio!: ReturnType<typeof useAudioPlayground>
    scope.run(() => {
      studio = useAudioPlayground({ sender })
    })
    studio.ttsParams.model = 'qwen3-tts'
    studio.ttsInput.value = '测试'
    const pending = studio.runTts()
    scope.stop()
    await pending
    expect(revokeSpy).not.toHaveBeenCalledWith(expect.stringContaining('tts-out'))
    revokeSpy.mockRestore()
  })
})
