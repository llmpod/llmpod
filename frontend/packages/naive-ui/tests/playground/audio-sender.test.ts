import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  PLAYGROUND_DEFAULT_ASR_PARAMS,
  PLAYGROUND_DEFAULT_TTS_PARAMS,
  PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
  PLAYGROUND_DEFAULT_VOICE_DESIGN_PARAMS,
  createAudioSender,
} from '../../src'

function jsonResponse(payload: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { 'content-type': 'application/json', ...headers },
  })
}

function sseResponse(frames: string[], headers: Record<string, string> = {}): Response {
  const body = frames.length > 0 ? `${frames.join('\n\n')}\n\n` : ''
  return new Response(body, {
    status: 200,
    headers: { 'content-type': 'text/event-stream; charset=utf-8', ...headers },
  })
}

function dataFrame(payload: unknown): string {
  return `data: ${typeof payload === 'string' ? payload : JSON.stringify(payload)}`
}

const fetchMock = vi.fn<typeof fetch>()

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('createAudioSender: 转写与翻译', () => {
  it('transcribe: 走 POST /audio/transcriptions multipart 并解析 verbose_json 与纯文本响应', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        {
          text: '企业级大模型推理平台',
          language: 'zh',
          duration: 4.2,
          segments: [{ id: 0, start: 0, end: 4.2, text: ' 企业级大模型推理平台 ' }],
        },
        { 'x-request-id': 'req-asr-1' },
      ),
    )

    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const result = await sender.transcribe({
      params: {
        model: 'whisper-large-v3',
        ...PLAYGROUND_DEFAULT_ASR_PARAMS,
        language: 'zh',
        prompt: 'LLMPod',
      },
      audioFile: new Blob(['fake-wav'], { type: 'audio/wav' }),
      fileName: 'clip.wav',
      signal: new AbortController().signal,
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('http://192.0.2.10:3000/v1/audio/transcriptions')
    expect((init?.headers as Record<string, string>).Authorization).toBe('Bearer sk-audio')
    const form = init?.body as FormData
    expect(form.get('model')).toBe('whisper-large-v3')
    expect(form.get('language')).toBe('zh')
    expect(form.get('prompt')).toBe('LLMPod')
    expect(form.get('timestamp_granularities[]')).toBe('segment')
    expect(form.get('stream')).toBeNull()
    expect(result).toMatchObject({
      text: '企业级大模型推理平台',
      language: 'zh',
      durationSeconds: 4.2,
      requestId: 'req-asr-1',
      segments: [{ id: 0, start: 0, end: 4.2, text: '企业级大模型推理平台' }],
    })

    // 纯文本/SRT 响应兼容
    fetchMock.mockResolvedValueOnce(
      new Response('1\n00:00:00,000 --> 00:00:02,000\n你好\n', {
        status: 200,
        headers: { 'content-type': 'text/plain' },
      }),
    )
    const srtRes = await sender.transcribe({
      params: {
        model: 'whisper-large-v3',
        ...PLAYGROUND_DEFAULT_ASR_PARAMS,
        responseFormat: 'srt',
      },
      audioFile: new Blob(['wav'], { type: 'audio/wav' }),
      fileName: 'clip.wav',
      signal: new AbortController().signal,
    })
    expect(srtRes.text).toContain('00:00:00,000')
    expect(srtRes.segments).toEqual([])
  })

  it('翻译任务走 /audio/translations,仅传 model/file/response_format/prompt/temperature/stream,不传 language 与时间戳', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ text: 'hello world' }))
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const result = await sender.transcribe({
      params: {
        model: 'whisper-large-v3',
        ...PLAYGROUND_DEFAULT_ASR_PARAMS,
        task: 'translate',
        language: 'zh',
        prompt: ' 术语 ',
        temperature: 0.2,
        stream: true,
        timestamps: true,
      },
      audioFile: new Blob(['wav'], { type: 'audio/wav' }),
      fileName: 'clip.wav',
      signal: new AbortController().signal,
    })

    expect(result.text).toBe('hello world')
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('http://192.0.2.10:3000/v1/audio/translations')
    const form = init?.body as FormData
    expect(form.get('model')).toBe('whisper-large-v3')
    expect(form.get('response_format')).toBe('verbose_json')
    expect(form.get('prompt')).toBe('术语')
    expect(form.get('temperature')).toBe('0.2')
    expect(form.get('stream')).toBe('true')
    expect(form.get('language')).toBeNull()
    expect(form.get('timestamp_granularities[]')).toBeNull()
  })

  it('JSON 响应:静音 text:"" 为有效结果;缺少 text 或 null 时报错;durationSeconds 兼容 usage.seconds', async () => {
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const baseReq = {
      params: { model: 'whisper-large-v3', ...PLAYGROUND_DEFAULT_ASR_PARAMS },
      audioFile: new Blob(['wav'], { type: 'audio/wav' }),
      fileName: 'clip.wav',
      signal: new AbortController().signal,
    }

    fetchMock.mockResolvedValueOnce(jsonResponse({ text: '' }))
    const silent = await sender.transcribe(baseReq)
    expect(silent.text).toBe('')

    fetchMock.mockResolvedValueOnce(jsonResponse({ language: 'zh' }))
    await expect(sender.transcribe(baseReq)).rejects.toThrow('服务端返回无效转写结果：缺少 text 字段')

    fetchMock.mockResolvedValueOnce(jsonResponse({ text: null }))
    await expect(sender.transcribe(baseReq)).rejects.toThrow('服务端返回无效转写结果：缺少 text 字段')

    fetchMock.mockResolvedValueOnce(jsonResponse({ text: 'hi', usage: { seconds: 3.5 } }))
    const usageRes = await sender.transcribe(baseReq)
    expect(usageRes).toMatchObject({ text: 'hi', durationSeconds: 3.5, usageSeconds: 3.5 })
  })

  it('SSE 流式:兼容 choices 与 transcript 事件,按首个增量源防镜像重复拼接,并收集分段与 done 文本', async () => {
    fetchMock.mockResolvedValueOnce(
      sseResponse(
        [
          dataFrame({ choices: [{ delta: { content: '你好' } }] }),
          dataFrame({ type: 'transcript.text.delta', delta: '你好' }),
          dataFrame({ choices: [{ delta: { content: '世界' } }] }),
          dataFrame({ type: 'transcript.text.delta', delta: '世界' }),
          dataFrame({
            type: 'transcript.text.segment',
            segment: { id: 1, start: 0, end: 1.5, text: ' 你好世界 ' },
          }),
          dataFrame({ type: 'transcript.text.done', text: '你好世界。', usage: { seconds: 2.4 } }),
          dataFrame('[DONE]'),
        ],
        { 'x-request-id': 'req-asr-sse' },
      ),
    )
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const deltas: Array<[string, string]> = []
    const segments: unknown[] = []
    const result = await sender.transcribe({
      params: { model: 'whisper-large-v3', ...PLAYGROUND_DEFAULT_ASR_PARAMS, stream: true },
      audioFile: new Blob(['wav'], { type: 'audio/wav' }),
      fileName: 'clip.wav',
      signal: new AbortController().signal,
      onDelta: (delta, fullText) => deltas.push([delta, fullText]),
      onSegment: (segment) => segments.push(segment),
    })

    expect(deltas).toEqual([
      ['你好', '你好'],
      ['世界', '你好世界'],
    ])
    expect(segments).toEqual([{ id: 1, start: 0, end: 1.5, text: '你好世界' }])
    expect(result).toMatchObject({
      text: '你好世界。',
      durationSeconds: 2.4,
      usageSeconds: 2.4,
      requestId: 'req-asr-sse',
    })
    expect(result.segments).toEqual([{ id: 1, start: 0, end: 1.5, text: '你好世界' }])
    expect(result.rawResponse).toMatchObject({ stream: true, text: '你好世界。' })

    // 镜像场景二:transcript 增量先到,后续 choices 增量被忽略
    fetchMock.mockResolvedValueOnce(
      sseResponse([
        dataFrame({ type: 'transcript.text.delta', delta: 'A' }),
        dataFrame({ choices: [{ delta: { content: 'A' } }] }),
        dataFrame({ type: 'transcript.text.delta', delta: 'B' }),
        dataFrame('[DONE]'),
      ]),
    )
    const second = await sender.transcribe({
      params: { model: 'whisper-large-v3', ...PLAYGROUND_DEFAULT_ASR_PARAMS, stream: true },
      audioFile: new Blob(['wav'], { type: 'audio/wav' }),
      fileName: 'clip.wav',
      signal: new AbortController().signal,
    })
    expect(second.text).toBe('AB')
  })

  it('SSE 流式:event: error 或 payload.error 立即抛 AudioGatewayError', async () => {
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const req = {
      params: { model: 'whisper-large-v3', ...PLAYGROUND_DEFAULT_ASR_PARAMS, stream: true },
      audioFile: new Blob(['wav'], { type: 'audio/wav' }),
      fileName: 'clip.wav',
      signal: new AbortController().signal,
    }

    fetchMock.mockResolvedValueOnce(
      sseResponse([
        'event: error\ndata: {"error":{"message":"stream boom","type":"invalid_request_error"}}',
      ]),
    )
    await expect(sender.transcribe(req)).rejects.toThrow('stream boom')

    fetchMock.mockResolvedValueOnce(
      sseResponse([dataFrame({ error: { message: 'payload error', code: 'bad' } })]),
    )
    await expect(sender.transcribe(req)).rejects.toThrow('payload error')
  })
})

describe('createAudioSender: 语音合成', () => {
  it('整包/音频流:走 POST /audio/speech 并兼容二进制音频流与 JSON 响应,voice 留空时省略', async () => {
    const createObjUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:tts-1')
    fetchMock.mockResolvedValueOnce(
      new Response(new Blob(['fake-mp3-bytes'], { type: 'audio/mpeg' }), {
        status: 200,
        headers: { 'content-type': 'audio/mpeg', 'x-request-id': 'req-tts-1' },
      }),
    )

    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const binRes = await sender.synthesize({
      params: {
        model: 'qwen3-tts',
        ...PLAYGROUND_DEFAULT_TTS_PARAMS,
        voice: 'nova',
        speed: 1.25,
        instructions: '温柔亲切',
      },
      input: '你好世界',
      signal: new AbortController().signal,
    })

    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('http://192.0.2.10:3000/v1/audio/speech')
    expect(JSON.parse(String(init?.body))).toMatchObject({
      model: 'qwen3-tts',
      input: '你好世界',
      voice: 'nova',
      response_format: 'mp3',
      speed: 1.25,
      instructions: '温柔亲切',
    })
    expect(JSON.parse(String(init?.body))).not.toHaveProperty('stream_format')
    expect(binRes).toMatchObject({
      audioUrl: 'blob:tts-1',
      isManagedBlobUrl: true,
      requestId: 'req-tts-1',
    })

    // JSON 响应回退 + voice 留空省略
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ audio_url: 'https://cdn.example.com/speech.mp3' }),
    )
    const jsonRes = await sender.synthesize({
      params: { model: 'qwen3-tts', ...PLAYGROUND_DEFAULT_TTS_PARAMS, voice: '' },
      input: 'hello',
      signal: new AbortController().signal,
    })
    expect(jsonRes).toMatchObject({
      audioUrl: 'https://cdn.example.com/speech.mp3',
      isManagedBlobUrl: false,
    })
    const emptyVoiceBody = JSON.parse(String(fetchMock.mock.calls[1][1]?.body))
    expect(emptyVoiceBody).not.toHaveProperty('voice')

    // 音频流:传 stream_format=audio
    fetchMock.mockResolvedValueOnce(
      new Response(new Blob(['wav-stream'], { type: 'audio/wav' }), {
        status: 200,
        headers: { 'content-type': 'audio/wav' },
      }),
    )
    const streamRes = await sender.synthesize({
      params: {
        model: 'qwen3-tts',
        ...PLAYGROUND_DEFAULT_TTS_PARAMS,
        voice: 'nova',
        streamFormat: 'audio',
      },
      input: 'stream audio',
      signal: new AbortController().signal,
    })
    expect(JSON.parse(String(fetchMock.mock.calls[2][1]?.body)).stream_format).toBe('audio')
    expect(streamRes.isManagedBlobUrl).toBe(true)
    createObjUrl.mockRestore()
  })

  it('SSE 流式:解析 speech.audio.delta(audio/delta) 与 speech.audio.done,回调进度并拼接托管 Blob', async () => {
    const createObjUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:tts-sse')
    fetchMock.mockResolvedValueOnce(
      sseResponse(
        [
          dataFrame({ type: 'speech.audio.delta', audio: 'YWJj' }),
          dataFrame({ type: 'speech.audio.delta', delta: 'ZGVm' }),
          dataFrame({ type: 'speech.audio.done', usage: { total_tokens: 12 } }),
          dataFrame('[DONE]'),
        ],
        { 'x-request-id': 'req-tts-sse' },
      ),
    )
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const progress: Array<{ chunks: number; bytes: number }> = []
    const result = await sender.synthesize({
      params: { model: 'qwen3-tts', ...PLAYGROUND_DEFAULT_TTS_PARAMS, streamFormat: 'sse' },
      input: 'hello sse',
      signal: new AbortController().signal,
      onChunkProgress: (info) => progress.push(info),
    })

    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body)).stream_format).toBe('sse')
    expect(progress).toEqual([
      { chunks: 1, bytes: 3 },
      { chunks: 2, bytes: 6 },
    ])
    expect(result).toMatchObject({
      audioUrl: 'blob:tts-sse',
      audioSizeBytes: 6,
      isManagedBlobUrl: true,
      requestId: 'req-tts-sse',
    })
    expect(result.rawResponse).toMatchObject({
      stream_format: 'sse',
      chunks: 2,
      size_bytes: 6,
      usage: { total_tokens: 12 },
    })
    createObjUrl.mockRestore()
  })

  it('SSE 流式:error 帧抛错,无任何音频字节时抛「模型未返回有效音频数据」', async () => {
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const req = {
      params: { model: 'qwen3-tts', ...PLAYGROUND_DEFAULT_TTS_PARAMS, streamFormat: 'sse' as const },
      input: 'hello',
      signal: new AbortController().signal,
    }

    fetchMock.mockResolvedValueOnce(
      sseResponse(['event: error\ndata: {"error":{"message":"sse speech failed"}}']),
    )
    await expect(sender.synthesize(req)).rejects.toThrow('sse speech failed')

    fetchMock.mockResolvedValueOnce(
      sseResponse([dataFrame({ type: 'speech.audio.done', usage: { seconds: 1 } }), dataFrame('[DONE]')]),
    )
    await expect(sender.synthesize(req)).rejects.toThrow('模型未返回有效音频数据')
  })
})

describe('createAudioSender: 音色注册 / 试听 / 列表 / 删除', () => {
  it('designVoice: 统一注册入口 POST /audio/voices JSON(type=prompt),随后独立 POST /audio/speech 试听', async () => {
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ id: 'voice_design_01', name: 'myvoice' }))
      .mockResolvedValueOnce(
        jsonResponse({ audio_url: 'https://cdn.example.com/design.wav' }, { 'x-request-id': 'req-preview-1' }),
      )

    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const result = await sender.designVoice({
      params: {
        model: 'qwen3-tts-vd',
        ...PLAYGROUND_DEFAULT_VOICE_DESIGN_PARAMS,
        voiceName: '  MyVoice  ',
        voiceDescription: '温暖清晰',
        previewText: '欢迎使用语音调试台',
      },
      signal: new AbortController().signal,
    })

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls[0][0]).toBe('http://192.0.2.10:3000/v1/audio/voices')
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      model: 'qwen3-tts-vd',
      name: 'myvoice',
      type: 'prompt',
      prompt: '温暖清晰',
    })
    expect(fetchMock.mock.calls[1][0]).toBe('http://192.0.2.10:3000/v1/audio/speech')
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      model: 'qwen3-tts-vd',
      input: '欢迎使用语音调试台',
      voice: 'voice_design_01',
      response_format: 'wav',
      speed: 1,
    })
    expect(result).toMatchObject({
      voiceId: 'voice_design_01',
      voiceName: 'myvoice',
      audioUrl: 'https://cdn.example.com/design.wav',
      requestId: 'req-preview-1',
    })
    expect(result.rawResponse?.register).toMatchObject({ id: 'voice_design_01', name: 'myvoice' })
    expect(result.rawResponse?.preview).toBeDefined()
  })

  it('designVoice: voiceName 留空自动生成 design-xxx;试听失败仍保留已注册音色并记录 previewError', async () => {
    fetchMock
      .mockResolvedValueOnce(
        jsonResponse({
          error: { message: 'voice_error', type: 'voice_error' },
        }),
      )
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })

    // 注册成功 -> 试听失败:返回 500
    fetchMock.mockReset()
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ id: 'voice_design_02', name: 'design-auto' }))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ error: { message: 'preview synth failed', type: 'server_error' } }),
          { status: 500, headers: { 'content-type': 'application/json' } },
        ),
      )

    const result = await sender.designVoice({
      params: {
        model: 'qwen3-tts-vd',
        ...PLAYGROUND_DEFAULT_VOICE_DESIGN_PARAMS,
        voiceName: '',
        voiceDescription: '朗朗上口',
        previewText: '试听文本',
      },
      signal: new AbortController().signal,
    })

    const registerBody = JSON.parse(String(fetchMock.mock.calls[0][1]?.body))
    expect(registerBody.name).toMatch(/^design-\d+$/)
    expect(result).toMatchObject({
      voiceId: 'voice_design_02',
      voiceName: 'design-auto',
      audioUrl: '',
    })
    expect(result.previewError).toContain('preview synth failed')
    expect(result.rawResponse?.preview_error).toContain('preview synth failed')
  })

  it('cloneVoice: 走 POST /audio/voices multipart,文件字段名为 audio_sample,成功后独立试听', async () => {
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ id: 'voice_clone_02', name: '品牌音色' }))
      .mockResolvedValueOnce(jsonResponse({ audio_url: 'https://cdn.example.com/clone.wav' }))

    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const result = await sender.cloneVoice({
      params: {
        model: 'cosyvoice-v2',
        ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
        voiceName: 'BrandVoice',
        referenceText: '参考原文',
        previewText: '复刻测试',
      },
      referenceAudioBlob: new Blob(['wav-data'], { type: 'audio/wav' }),
      referenceFileName: 'ref.wav',
      signal: new AbortController().signal,
    })

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls[0][0]).toBe('http://192.0.2.10:3000/v1/audio/voices')
    const cloneForm = fetchMock.mock.calls[0][1]?.body as FormData
    expect(cloneForm.get('model')).toBe('cosyvoice-v2')
    expect(cloneForm.get('name')).toBe('brandvoice')
    expect(cloneForm.get('audio_sample')).toBeInstanceOf(Blob)
    expect(cloneForm.get('file')).toBeNull()
    expect(cloneForm.get('reference_text')).toBe('参考原文')
    expect(cloneForm.get('preview_text')).toBeNull()
    expect(cloneForm.get('input')).toBeNull()
    expect(cloneForm.get('response_format')).toBeNull()
    expect(fetchMock.mock.calls[1][0]).toBe('http://192.0.2.10:3000/v1/audio/speech')
    expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({
      model: 'cosyvoice-v2',
      input: '复刻测试',
      voice: 'voice_clone_02',
      response_format: 'wav',
    })
    expect(result).toMatchObject({
      voiceId: 'voice_clone_02',
      voiceName: '品牌音色',
      audioUrl: 'https://cdn.example.com/clone.wav',
    })

    // 留空名称自动生成 clone-xxx;试听失败仍保留注册音色
    fetchMock.mockReset()
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ id: 'voice_clone_03', name: 'clone-auto' }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ error: { message: 'clone preview failed' } }), {
          status: 502,
          headers: { 'content-type': 'application/json' },
        }),
      )
    const failedPreview = await sender.cloneVoice({
      params: {
        model: 'cosyvoice-v2',
        ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
        voiceName: '',
        previewText: '试听',
      },
      referenceAudioBlob: new Blob(['wav-data'], { type: 'audio/wav' }),
      referenceFileName: 'ref.wav',
      signal: new AbortController().signal,
    })
    const autoForm = fetchMock.mock.calls[0][1]?.body as FormData
    expect(autoForm.get('name')).toMatch(/^clone-\d+$/)
    expect(failedPreview).toMatchObject({ voiceId: 'voice_clone_03', audioUrl: '' })
    expect(failedPreview.previewError).toContain('clone preview failed')
  })

  it('listVoices: 直连且有 model 时附带 ?model=,管理端 forwardedProxy 不带查询参数', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        voices: ['alloy', 'nova'],
        uploaded_voices: [{ id: 'voice_1', name: '我的音色', created_at: '2026-01-01T00:00:00Z' }],
      }),
    )
    const direct = createAudioSender({
      baseURL: 'http://192.0.2.10:3000/v1',
      apiKey: 'sk-audio',
      forwardedProxy: false,
    })
    expect(direct.voiceCapabilities).toEqual({ canQueryPresets: true, canDelete: true })
    const list = await direct.listVoices?.({ model: 'qwen3-tts' })
    expect(fetchMock.mock.calls[0][0]).toBe(
      'http://192.0.2.10:3000/v1/audio/voices?model=qwen3-tts',
    )
    expect((fetchMock.mock.calls[0][1]?.headers as Record<string, string>).Authorization).toBe(
      'Bearer sk-audio',
    )
    expect(fetchMock.mock.calls[0][1]?.method).toBe('GET')
    expect(list).toEqual({
      voices: ['alloy', 'nova'],
      uploadedVoices: [{ id: 'voice_1', name: '我的音色', createdAt: '2026-01-01T00:00:00Z' }],
    })

    // 无 model 走 /audio/voices
    fetchMock.mockResolvedValueOnce(jsonResponse({ voices: [], uploaded_voices: [] }))
    await direct.listVoices?.({})
    expect(fetchMock.mock.calls[1][0]).toBe('http://192.0.2.10:3000/v1/audio/voices')

    // 管理端转发:不转发查询参数
    fetchMock.mockResolvedValueOnce(jsonResponse({ voices: [], uploaded_voices: [] }))
    const forwarded = createAudioSender({
      baseURL: '/api/v1/admin/inference',
      getToken: () => 'admin-tok',
      forwardedProxy: true,
    })
    expect(forwarded.voiceCapabilities).toEqual({ canQueryPresets: false, canDelete: false })
    await forwarded.listVoices?.({ model: 'qwen3-tts' })
    expect(fetchMock.mock.calls[2][0]).toBe('/api/v1/admin/inference/audio/voices')
  })

  it('deleteVoice: 直连走 DELETE /audio/voices/{id};forwardedProxy 直接报错且不发请求', async () => {
    const fetchMockDelete = fetchMock.mockResolvedValueOnce(
      jsonResponse({ success: true }, { 'x-request-id': 'req-del' }),
    )
    const direct = createAudioSender({
      baseURL: 'http://192.0.2.10:3000/v1',
      apiKey: 'sk-audio',
      forwardedProxy: false,
    })
    const res = await direct.deleteVoice?.('voice/a b')
    expect(res).toEqual({ success: true })
    expect(fetchMock.mock.calls[0][0]).toBe(
      'http://192.0.2.10:3000/v1/audio/voices/voice%2Fa%20b',
    )
    expect(fetchMock.mock.calls[0][1]?.method).toBe('DELETE')
    expect(fetchMock.mock.calls[0][1]?.body).toBeUndefined()
    expect(fetchMockDelete).toBeDefined()

    fetchMock.mockReset()
    const forwarded = createAudioSender({
      baseURL: '/api/v1/admin/inference',
      getToken: () => 'admin-tok',
      forwardedProxy: true,
    })
    await expect(forwarded.deleteVoice?.('voice_1')).rejects.toThrow(
      '管理端转发不支持删除音色，请使用 API Key 直连网关',
    )
    expect(fetchMock).not.toHaveBeenCalled()
  })
})
