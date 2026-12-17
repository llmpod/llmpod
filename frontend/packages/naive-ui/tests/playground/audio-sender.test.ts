import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  AudioGatewayError,
  PLAYGROUND_DEFAULT_ASR_PARAMS,
  PLAYGROUND_DEFAULT_TTS_PARAMS,
  PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
  createAudioSender,
} from '../../src'
import type { PlaygroundTtsParams } from '../../src'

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

function streamResponse(chunks: Uint8Array[], headers: Record<string, string> = {}): Response {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(chunk)
      controller.close()
    },
  })
  return new Response(stream, {
    status: 200,
    headers: { 'content-type': 'audio/wav', ...headers },
  })
}

function dataFrame(payload: unknown): string {
  return `data: ${typeof payload === 'string' ? payload : JSON.stringify(payload)}`
}

function base64(bytes: Uint8Array): string {
  return Buffer.from(bytes).toString('base64')
}

function u32(bytes: Uint8Array, offset: number): number {
  return (
    (bytes[offset] |
      (bytes[offset + 1] << 8) |
      (bytes[offset + 2] << 16) |
      (bytes[offset + 3] << 24)) >>>
    0
  )
}

function ascii(bytes: Uint8Array, offset: number, length = 4): string {
  let out = ''
  for (let i = 0; i < length; i += 1) out += String.fromCharCode(bytes[offset + i] ?? 0)
  return out
}

async function blobBytes(blob: Blob): Promise<Uint8Array> {
  return new Uint8Array(await blob.arrayBuffer())
}

/** 构造占位长度/扩展块的 WAV 字节用于流式测试。 */
function buildPlaceholderWav(pcm: number[]): Uint8Array {
  const out: number[] = []
  const pushAscii = (s: string) => {
    for (let i = 0; i < s.length; i += 1) out.push(s.charCodeAt(i))
  }
  const pushU32 = (v: number) => out.push(v & 0xff, (v >>> 8) & 0xff, (v >>> 16) & 0xff, (v >>> 24) & 0xff)
  const pushU16 = (v: number) => out.push(v & 0xff, (v >>> 8) & 0xff)
  pushAscii('RIFF')
  pushU32(0xffffffff)
  pushAscii('WAVE')
  pushAscii('JUNK')
  pushU32(4)
  out.push(1, 2, 3, 4)
  pushAscii('fmt ')
  pushU32(16)
  pushU16(1)
  pushU16(1)
  pushU32(8000)
  pushU32(16000)
  pushU16(2)
  pushU16(16)
  pushAscii('data')
  pushU32(0)
  out.push(...pcm)
  return new Uint8Array(out)
}

const fetchMock = vi.fn<typeof fetch>()
let capturedBlobs: Blob[] = []
let createObjectUrlSpy: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  capturedBlobs = []
  createObjectUrlSpy = vi
    .spyOn(URL, 'createObjectURL')
    .mockImplementation((blob: Blob | MediaSource) => {
      capturedBlobs.push(blob as Blob)
      return `blob:audio-${capturedBlobs.length}`
    })
})

afterEach(() => {
  createObjectUrlSpy.mockRestore()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function ttsParams(overrides: Partial<PlaygroundTtsParams> = {}): PlaygroundTtsParams {
  return {
    model: 'qwen3-tts',
    ...PLAYGROUND_DEFAULT_TTS_PARAMS,
    synthesisMode: 'custom-voice',
    voice: 'nova',
    ...overrides,
  }
}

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
    expect((await sender.transcribe(baseReq)).text).toBe('')
    fetchMock.mockResolvedValueOnce(jsonResponse({ language: 'zh' }))
    await expect(sender.transcribe(baseReq)).rejects.toThrow('服务端返回无效转写结果：缺少 text 字段')
    fetchMock.mockResolvedValueOnce(jsonResponse({ text: null }))
    await expect(sender.transcribe(baseReq)).rejects.toThrow('服务端返回无效转写结果：缺少 text 字段')
    fetchMock.mockResolvedValueOnce(jsonResponse({ text: 'hi', usage: { seconds: 3.5 } }))
    expect(await sender.transcribe(baseReq)).toMatchObject({
      text: 'hi',
      durationSeconds: 3.5,
      usageSeconds: 3.5,
    })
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

describe('createAudioSender: 语音合成参数组装与响应分流', () => {
  it('custom-voice: 单次 POST /audio/speech,不自动调用 /audio/voices;仅传当前方式字段且绝不输出 language', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(new Blob(['fake-mp3'], { type: 'audio/mpeg' }), {
        status: 200,
        headers: { 'content-type': 'audio/mpeg', 'x-request-id': 'req-tts-1' },
      }),
    )
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const result = await sender.synthesize({
      params: ttsParams({
        voice: '  nova  ',
        instructions: '  温柔亲切  ',
        speed: 1.25,
        seed: '0',
        maxNewTokens: '128',
        sampleRate: 8000,
      }),
      input: '  你好世界  ',
      signal: new AbortController().signal,
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe('http://192.0.2.10:3000/v1/audio/speech')
    const body = JSON.parse(String(fetchMock.mock.calls[0][1]?.body))
    expect(body).toEqual({
      model: 'qwen3-tts',
      input: '你好世界',
      response_format: 'mp3',
      speed: 1.25,
      voice: 'nova',
      instructions: '温柔亲切',
      sample_rate: 8000,
      seed: 0,
      max_new_tokens: 128,
    })
    expect(body).not.toHaveProperty('language')
    expect(body).not.toHaveProperty('task_type')
    expect(body).not.toHaveProperty('ref_audio')
    expect(body).not.toHaveProperty('ref_text')
    expect(body).not.toHaveProperty('x_vector_only_mode')
    expect(body).not.toHaveProperty('stream_format')
    expect(result).toMatchObject({
      audioUrl: 'blob:audio-1',
      isManagedBlobUrl: true,
      requestId: 'req-tts-1',
    })
    expect(result).not.toHaveProperty('truncated')
    expect(result.rawResponse).toMatchObject({
      content_type: 'audio/mpeg',
      format: 'mp3',
      speed: 1.25,
      size_bytes: 8,
    })
    // 未触发音色注册接口
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/audio/voices'))).toBe(false)
  })

  it('三种合成方式:文字描述省略 voice/ref_*,参考音频直链与原文本互斥,本地参考音频编码 data URI 且不调 /audio/voices', async () => {
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const okBinary = () =>
      new Response(new Blob(['mp3'], { type: 'audio/mpeg' }), {
        status: 200,
        headers: { 'content-type': 'audio/mpeg' },
      })

    // 文字描述
    fetchMock.mockResolvedValueOnce(okBinary())
    await sender.synthesize({
      params: ttsParams({
        synthesisMode: 'voice-design',
        voice: 'should-not-send',
        instructions: 'should-not-send',
        voiceDesignInstructions: ' 温暖知性女声 ',
      }),
      input: '试用音色',
      signal: new AbortController().signal,
    })
    let body = JSON.parse(String(fetchMock.mock.calls[0][1]?.body))
    expect(body).toMatchObject({
      task_type: 'VoiceDesign',
      instructions: '温暖知性女声',
    })
    expect(body).not.toHaveProperty('voice')
    expect(body).not.toHaveProperty('ref_audio')
    expect(body).not.toHaveProperty('ref_text')
    expect(body).not.toHaveProperty('x_vector_only_mode')

    // 参考音频直链 + 样本原文
    fetchMock.mockResolvedValueOnce(okBinary())
    await sender.synthesize({
      params: ttsParams({
        synthesisMode: 'base',
        refAudioSource: 'url',
        refAudioUrl: ' https://example.com/ref.wav ',
        refText: ' 样本原文 ',
        voice: 'should-not-send',
        instructions: 'should-not-send',
      }),
      input: '参考合成',
      signal: new AbortController().signal,
    })
    body = JSON.parse(String(fetchMock.mock.calls[1][1]?.body))
    expect(body).toMatchObject({
      task_type: 'Base',
      ref_audio: 'https://example.com/ref.wav',
      ref_text: '样本原文',
    })
    expect(body).not.toHaveProperty('x_vector_only_mode')
    expect(body).not.toHaveProperty('voice')
    expect(body).not.toHaveProperty('instructions')

    // 参考音频直链留空原文 -> x_vector_only_mode
    fetchMock.mockResolvedValueOnce(okBinary())
    await sender.synthesize({
      params: ttsParams({
        synthesisMode: 'base',
        refAudioSource: 'url',
        refAudioUrl: 'https://example.com/ref.wav',
        refText: '   ',
      }),
      input: '仅音频',
      signal: new AbortController().signal,
    })
    body = JSON.parse(String(fetchMock.mock.calls[2][1]?.body))
    expect(body).toMatchObject({ task_type: 'Base', x_vector_only_mode: true })
    expect(body).not.toHaveProperty('ref_text')

    // 本地参考音频 -> data:<mime>;base64,<content>,单次 POST /audio/speech
    fetchMock.mockResolvedValueOnce(okBinary())
    const localBlob = new Blob(['wav-data'], { type: 'application/octet-stream' })
    await sender.synthesize({
      params: ttsParams({
        synthesisMode: 'base',
        refAudioSource: 'local',
        refAudioLocalName: 'sample.mp3',
        refText: '',
      }),
      input: '本地上传',
      refAudioBlob: localBlob,
      signal: new AbortController().signal,
    })
    expect(fetchMock).toHaveBeenCalledTimes(4)
    body = JSON.parse(String(fetchMock.mock.calls[3][1]?.body))
    expect(body.ref_audio).toBe(
      `data:audio/mpeg;base64,${Buffer.from('wav-data').toString('base64')}`,
    )
    expect(body.task_type).toBe('Base')
    expect(body.x_vector_only_mode).toBe(true)
  })

  it('流式状态:音频流/SSE 使用有效格式 wav 或 pcm 与语速 1;整包保留用户格式与语速', async () => {
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const okBinary = () =>
      new Response(new Blob(['mp3'], { type: 'audio/mpeg' }), {
        status: 200,
        headers: { 'content-type': 'audio/mpeg' },
      })

    fetchMock.mockResolvedValueOnce(okBinary())
    await sender.synthesize({
      params: ttsParams({ responseFormat: 'mp3', streamFormat: 'audio', speed: 1.5 }),
      input: '流式音频',
      signal: new AbortController().signal,
    })
    let body = JSON.parse(String(fetchMock.mock.calls[0][1]?.body))
    expect(body).toMatchObject({ response_format: 'wav', speed: 1, stream_format: 'audio' })

    fetchMock.mockResolvedValueOnce(okBinary())
    await sender.synthesize({
      params: ttsParams({ responseFormat: 'pcm', streamFormat: 'sse', speed: 1.5 }),
      input: '流式 SSE',
      signal: new AbortController().signal,
    })
    body = JSON.parse(String(fetchMock.mock.calls[1][1]?.body))
    expect(body).toMatchObject({ response_format: 'pcm', speed: 1, stream_format: 'sse' })

    fetchMock.mockResolvedValueOnce(okBinary())
    await sender.synthesize({
      params: ttsParams({ responseFormat: 'mp3', streamFormat: 'none', speed: 1.5 }),
      input: '整包',
      signal: new AbortController().signal,
    })
    body = JSON.parse(String(fetchMock.mock.calls[2][1]?.body))
    expect(body).toMatchObject({ response_format: 'mp3', speed: 1.5 })
    expect(body).not.toHaveProperty('stream_format')
  })

  it('音频流二进制:逐块回调 onAudioChunk/onChunkProgress,WAV 修正占位头长度,读取 x-audio-truncated', async () => {
    const pcm = [1, 2, 3, 4, 5, 6, 7, 8]
    const wav = buildPlaceholderWav(pcm)
    const part1 = wav.subarray(0, 30)
    const part2 = wav.subarray(30)
    fetchMock.mockResolvedValueOnce(
      streamResponse([part1, part2], {
        'content-type': 'audio/wav',
        'x-request-id': 'req-stream-wav',
        'X-Audio-Truncated': 'TRUE',
      }),
    )
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const chunks: Array<{ bytes: Uint8Array; sampleRate?: number; channels?: number }> = []
    const progress: Array<{ chunks: number; bytes: number }> = []
    const result = await sender.synthesize({
      params: ttsParams({ responseFormat: 'mp3', streamFormat: 'audio' }),
      input: 'hello stream',
      signal: new AbortController().signal,
      onAudioChunk: (info) => chunks.push(info),
      onChunkProgress: (info) => progress.push(info),
    })
    expect(chunks).toHaveLength(2)
    expect(chunks[0].bytes.length).toBe(30)
    expect(chunks[1].bytes.length).toBe(wav.length - 30)
    expect(progress).toEqual([
      { chunks: 1, bytes: 30 },
      { chunks: 2, bytes: wav.length },
    ])
    expect(result).toMatchObject({
      audioUrl: 'blob:audio-1',
      isManagedBlobUrl: true,
      truncated: true,
      requestId: 'req-stream-wav',
      audioSizeBytes: wav.length,
    })
    expect(result.rawResponse).toMatchObject({
      stream_format: 'audio',
      content_type: 'audio/wav',
      format: 'wav',
      speed: 1,
      chunks: 2,
      truncated: true,
      size_bytes: wav.length,
      request_id: 'req-stream-wav',
    })
    const playBlob = capturedBlobs[0]
    expect(playBlob.type).toBe('audio/wav')
    const bytes = await blobBytes(playBlob)
    expect(ascii(bytes, 0)).toBe('RIFF')
    expect(u32(bytes, 4)).toBe(bytes.length - 8)
    // data chunk 位于扩展块后,其长度应被修正为剩余字节数
    let offset = 12
    while (offset + 8 <= bytes.length) {
      const id = ascii(bytes, offset)
      const size = u32(bytes, offset + 4)
      if (id === 'data') {
        expect(size).toBe(bytes.length - offset - 8)
        break
      }
      offset += 8 + size + (size % 2)
    }
  })

  it('SSE:speech.audio.delta(audio/delta + sample_rate/channels) 与 done 尾部音频,无 [DONE] 正常结束;PCM 下载保留裸字节', async () => {
    const samples = [1000, -2000, 3000]
    const pcmBytes: number[] = []
    for (const sample of samples) {
      const v = sample < 0 ? sample + 0x10000 : sample
      pcmBytes.push(v & 0xff, (v >>> 8) & 0xff)
    }
    const raw = new Uint8Array(pcmBytes)
    const partA = raw.subarray(0, 3)
    const partB = raw.subarray(3, 4)
    const partC = raw.subarray(4)
    fetchMock.mockResolvedValueOnce(
      sseResponse(
        [
          dataFrame({
            type: 'speech.audio.delta',
            audio: base64(partA),
            sample_rate: 8000,
            channels: 1,
          }),
          dataFrame({ type: 'speech.audio.delta', delta: base64(partB) }),
          dataFrame({
            type: 'speech.audio.done',
            audio: base64(partC),
            usage: { total_tokens: 12 },
            truncated: true,
          }),
        ],
        { 'x-request-id': 'req-tts-sse' },
      ),
    )
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const chunks: Array<{ bytes: Uint8Array; sampleRate?: number; channels?: number }> = []
    const progress: Array<{ chunks: number; bytes: number }> = []
    const result = await sender.synthesize({
      params: ttsParams({ responseFormat: 'pcm', streamFormat: 'sse', speed: 3 }),
      input: 'hello sse',
      signal: new AbortController().signal,
      onAudioChunk: (info) => chunks.push(info),
      onChunkProgress: (info) => progress.push(info),
    })
    expect(chunks).toHaveLength(3)
    expect(chunks[0].sampleRate).toBe(8000)
    expect(chunks[0].channels).toBe(1)
    expect(Array.from(chunks[0].bytes)).toEqual(Array.from(partA))
    expect(progress).toEqual([
      { chunks: 1, bytes: 3 },
      { chunks: 2, bytes: 4 },
      { chunks: 3, bytes: 6 },
    ])
    expect(result).toMatchObject({
      audioUrl: 'blob:audio-1',
      downloadUrl: 'blob:audio-2',
      downloadMime: 'audio/pcm',
      isManagedBlobUrl: true,
      isManagedDownloadUrl: true,
      audioSizeBytes: 6,
      truncated: true,
      requestId: 'req-tts-sse',
    })
    expect(result.rawResponse).toMatchObject({
      stream_format: 'sse',
      content_type: 'audio/pcm',
      format: 'pcm',
      speed: 1,
      chunks: 3,
      size_bytes: 6,
      truncated: true,
      usage: { total_tokens: 12 },
    })
    // 试听 Blob 为补 WAV 头后的字节
    const playBytes = await blobBytes(capturedBlobs[0])
    expect(capturedBlobs[0].type).toBe('audio/wav')
    expect(ascii(playBytes, 0)).toBe('RIFF')
    expect(playBytes.length).toBe(44 + raw.length)
    expect(u32(playBytes, 24)).toBe(8000)
    expect(Array.from(playBytes.slice(44))).toEqual(Array.from(raw))
    // 下载 Blob 为原始 PCM,不含 WAV 头
    const downloadBytes = await blobBytes(capturedBlobs[1])
    expect(capturedBlobs[1].type).toBe('audio/pcm')
    expect(Array.from(downloadBytes)).toEqual(Array.from(raw))
    expect(ascii(downloadBytes, 0, 4)).not.toBe('RIFF')
  })

  it('SSE:error 帧/payload.error 抛 AudioGatewayError;无任何音频字节报错;支持可选 [DONE]', async () => {
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const req = {
      params: ttsParams({ streamFormat: 'sse' as const }),
      input: 'hello',
      signal: new AbortController().signal,
    }
    fetchMock.mockResolvedValueOnce(
      sseResponse(['event: error\ndata: {"error":{"message":"sse speech failed"}}']),
    )
    await expect(sender.synthesize(req)).rejects.toBeInstanceOf(AudioGatewayError)
    fetchMock.mockResolvedValueOnce(
      sseResponse([dataFrame({ error: { message: 'payload speech failed' } })]),
    )
    await expect(sender.synthesize(req)).rejects.toThrow('payload speech failed')
    fetchMock.mockResolvedValueOnce(
      sseResponse([
        dataFrame({ type: 'speech.audio.done', usage: { seconds: 1 } }),
        dataFrame('[DONE]'),
      ]),
    )
    await expect(sender.synthesize(req)).rejects.toThrow('模型未返回有效音频数据')
  })

  it('整包响应:二进制 WAV 修正头、JSON audio_url/b64_audio 兼容、大段 Base64 脱敏、空响应/错误体报错', async () => {
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })

    // 二进制 WAV 整包
    const wav = buildPlaceholderWav([1, 2, 3, 4])
    fetchMock.mockResolvedValueOnce(
      new Response(new Blob([wav], { type: 'audio/wav' }), {
        status: 200,
        headers: { 'content-type': 'audio/wav' },
      }),
    )
    const wavResult = await sender.synthesize({
      params: ttsParams({ responseFormat: 'wav' }),
      input: 'wav',
      signal: new AbortController().signal,
    })
    const fixed = await blobBytes(capturedBlobs[0])
    expect(wavResult.isManagedBlobUrl).toBe(true)
    expect(u32(fixed, 4)).toBe(fixed.length - 8)
    expect(wavResult.rawResponse).toMatchObject({
      content_type: 'audio/wav',
      format: 'wav',
      speed: 1,
    })

    // JSON audio_url
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ audio_url: 'https://cdn.example.com/speech.mp3' }),
    )
    const urlResult = await sender.synthesize({
      params: ttsParams({ voice: '' }),
      input: 'hello',
      signal: new AbortController().signal,
    })
    expect(urlResult).toMatchObject({
      audioUrl: 'https://cdn.example.com/speech.mp3',
      isManagedBlobUrl: false,
    })
    const body = JSON.parse(String(fetchMock.mock.calls[1][1]?.body))
    expect(body.voice).toBe('')

    // JSON b64_audio -> 托管 Blob,rawResponse 不保留超长 base64
    const largeBytes = Uint8Array.from({ length: 300 }, (_, idx) => idx % 256)
    const b64 = Buffer.from(largeBytes).toString('base64')
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        { b64_audio: b64, request_id: 'req-b64' },
        { 'x-request-id': 'req-b64' },
      ),
    )
    const b64Result = await sender.synthesize({
      params: ttsParams({ responseFormat: 'mp3' }),
      input: 'b64',
      signal: new AbortController().signal,
    })
    expect(b64Result).toMatchObject({
      audioUrl: 'blob:audio-2',
      isManagedBlobUrl: true,
      requestId: 'req-b64',
      audioSizeBytes: 300,
    })
    expect(JSON.stringify(b64Result.rawResponse)).not.toContain(b64)

    // JSON error 与空二进制
    fetchMock.mockResolvedValueOnce(jsonResponse({ error: { message: 'whole fail' } }))
    await expect(
      sender.synthesize({
        params: ttsParams(),
        input: 'err',
        signal: new AbortController().signal,
      }),
    ).rejects.toThrow('whole fail')

    fetchMock.mockResolvedValueOnce(
      new Response(new Uint8Array(0), { status: 200, headers: { 'content-type': 'audio/mpeg' } }),
    )
    await expect(
      sender.synthesize({
        params: ttsParams(),
        input: 'empty',
        signal: new AbortController().signal,
      }),
    ).rejects.toThrow('服务端返回空音频数据')

    // HTTP 200 JSON 但无音频数据
    fetchMock.mockResolvedValueOnce(jsonResponse({ ok: true }))
    await expect(
      sender.synthesize({
        params: ttsParams(),
        input: 'no audio',
        signal: new AbortController().signal,
      }),
    ).rejects.toThrow('模型未返回有效音频数据')

    // 音频流无字节报错
    fetchMock.mockResolvedValueOnce(
      streamResponse([], { 'content-type': 'audio/wav' }),
    )
    await expect(
      sender.synthesize({
        params: ttsParams({ streamFormat: 'audio' }),
        input: 'empty stream',
        signal: new AbortController().signal,
      }),
    ).rejects.toThrow('模型未返回有效音频数据')
  })
})

describe('createAudioSender: 音色上传 / 列表 / 删除', () => {
  it('cloneVoice: 仅单步 POST /audio/voices multipart,字段 model/name/audio_sample/可选 ref_text,不传 Content-Type 且不调 /audio/speech', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        { data: { voice_id: 'voice_clone_02', name: '品牌音色' } },
        { 'x-request-id': 'req-clone-1' },
      ),
    )
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const result = await sender.cloneVoice({
      params: {
        model: 'cosyvoice-v2',
        ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
        voiceName: '  BrandVoice  ',
        referenceText: ' 参考原文 ',
      },
      referenceAudioBlob: new Blob(['wav-data']),
      referenceFileName: 'Speaker.WAV',
      signal: new AbortController().signal,
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe('http://192.0.2.10:3000/v1/audio/voices')
    const init = fetchMock.mock.calls[0][1]
    const headers = init?.headers as Record<string, string>
    expect(headers.Authorization).toBe('Bearer sk-audio')
    expect(headers['Content-Type']).toBeUndefined()
    const form = init?.body as FormData
    expect(form.get('model')).toBe('cosyvoice-v2')
    expect(form.get('name')).toBe('brandvoice')
    const sample = form.get('audio_sample') as File
    expect(sample).toBeInstanceOf(Blob)
    expect(sample.name).toBe('Speaker.WAV')
    expect(sample.type).toBe('audio/wav')
    expect(form.get('ref_text')).toBe('参考原文')
    expect(form.get('reference_text')).toBeNull()
    expect(form.get('type')).toBeNull()
    expect(form.get('prompt')).toBeNull()
    expect(form.get('input')).toBeNull()
    expect(form.get('preview_text')).toBeNull()
    expect(form.get('response_format')).toBeNull()
    expect(result).toMatchObject({
      voiceId: 'voice_clone_02',
      voiceName: '品牌音色',
      requestId: 'req-clone-1',
    })
    expect(result.rawResponse).toBeDefined()

    // 留空名称自动生成 clone-xxx;ref_text 空白省略;兼容顶层 id
    fetchMock.mockReset()
    fetchMock.mockResolvedValueOnce(jsonResponse({ id: 'voice_clone_03' }))
    const second = await sender.cloneVoice({
      params: {
        model: 'cosyvoice-v2',
        ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
        voiceName: '   ',
        referenceText: '   ',
      },
      referenceAudioBlob: new Blob(['mp3'], { type: 'audio/mpeg' }),
      referenceFileName: 'ref.mp3',
      signal: new AbortController().signal,
    })
    const autoForm = fetchMock.mock.calls[0][1]?.body as FormData
    expect(autoForm.get('name')).toMatch(/^clone-\d+$/)
    expect(autoForm.get('ref_text')).toBeNull()
    expect(second.voiceId).toBe('voice_clone_03')
    expect(second.voiceName).toMatch(/^clone-\d+$/)
  })

  it('cloneVoice: 缺少音色标识或服务端返回 error 时抛错', async () => {
    const sender = createAudioSender({ baseURL: 'http://192.0.2.10:3000/v1', apiKey: 'sk-audio' })
    const baseReq = {
      params: {
        model: 'cosyvoice-v2',
        ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
        voiceName: 'x',
        referenceText: '',
      },
      referenceAudioBlob: new Blob(['wav'], { type: 'audio/wav' }),
      referenceFileName: 'ref.wav',
      signal: new AbortController().signal,
    }
    fetchMock.mockResolvedValueOnce(jsonResponse({ name: 'no-id' }))
    await expect(sender.cloneVoice(baseReq)).rejects.toThrow('服务端未返回音色标识')
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ error: { message: 'clone rejected' } }),
    )
    await expect(sender.cloneVoice(baseReq)).rejects.toThrow('clone rejected')
  })

  it('listVoices: 空 model 直接报错不发请求;管理端与租户端均带 ?model=;兼容 data 包装', async () => {
    const fetchMockLocal = fetchMock
    const direct = createAudioSender({
      baseURL: 'http://192.0.2.10:3000/v1',
      apiKey: 'sk-audio',
    })
    expect(direct.voiceCapabilities).toEqual({
      canQueryPresets: true,
      canDelete: true,
      sharedPlatformKey: false,
    })
    await expect(direct.listVoices?.({ model: '   ' })).rejects.toThrow('模型')
    await expect(direct.listVoices?.({})).rejects.toThrow('模型')
    expect(fetchMockLocal).not.toHaveBeenCalled()

    fetchMockLocal.mockResolvedValueOnce(
      jsonResponse({
        voices: ['alloy', 'nova'],
        uploaded_voices: [{ id: 'voice_1', name: '我的音色', created_at: '2026-01-01T00:00:00Z' }],
      }),
    )
    const list = await direct.listVoices?.({ model: '  qwen3 tts  ' })
    expect(fetchMockLocal.mock.calls[0][0]).toBe(
      'http://192.0.2.10:3000/v1/audio/voices?model=qwen3%20tts',
    )
    expect((fetchMockLocal.mock.calls[0][1]?.headers as Record<string, string>).Authorization).toBe(
      'Bearer sk-audio',
    )
    expect(fetchMockLocal.mock.calls[0][1]?.method).toBe('GET')
    expect(list).toEqual({
      voices: ['alloy', 'nova'],
      uploadedVoices: [{ id: 'voice_1', name: '我的音色', createdAt: '2026-01-01T00:00:00Z' }],
    })

    // 管理端共享平台 Key:同样支持 model 查询,路径不追加 /v1
    fetchMockLocal.mockResolvedValueOnce(
      jsonResponse({ data: { voices: ['v1'], uploaded_voices: [] } }),
    )
    const admin = createAudioSender({
      baseURL: '/api/v1/admin/inference',
      getToken: () => 'admin-tok',
      sharedPlatformKey: true,
    })
    expect(admin.voiceCapabilities).toEqual({
      canQueryPresets: true,
      canDelete: true,
      sharedPlatformKey: true,
    })
    const adminList = await admin.listVoices?.({ model: 'qwen3-tts' })
    expect(fetchMockLocal.mock.calls[1][0]).toBe(
      '/api/v1/admin/inference/audio/voices?model=qwen3-tts',
    )
    expect(adminList).toEqual({ voices: ['v1'], uploadedVoices: [] })
  })

  it('deleteVoice: 管理端与租户端均支持 DELETE /audio/voices/{id},兼容 success/204/空响应', async () => {
    const tenant = createAudioSender({
      baseURL: 'http://192.0.2.10:3000/v1',
      apiKey: 'sk-audio',
    })
    fetchMock.mockResolvedValueOnce(jsonResponse({ success: true }, { 'x-request-id': 'req-del' }))
    expect(await tenant.deleteVoice?.('voice/a b')).toEqual({ success: true })
    expect(fetchMock.mock.calls[0][0]).toBe(
      'http://192.0.2.10:3000/v1/audio/voices/voice%2Fa%20b',
    )
    expect(fetchMock.mock.calls[0][1]?.method).toBe('DELETE')
    expect(fetchMock.mock.calls[0][1]?.body).toBeUndefined()

    // 204 空响应
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }))
    expect(await tenant.deleteVoice?.('voice_204')).toEqual({ success: true })

    // 空成功响应体
    fetchMock.mockResolvedValueOnce(new Response('', { status: 200 }))
    expect(await tenant.deleteVoice?.('voice_empty')).toEqual({ success: true })

    // 管理端共享平台 Key 同样允许 DELETE
    const admin = createAudioSender({
      baseURL: '/api/v1/admin/inference',
      getToken: () => 'admin-tok',
      sharedPlatformKey: true,
    })
    fetchMock.mockResolvedValueOnce(jsonResponse({ success: true }))
    expect(await admin.deleteVoice?.('voice_admin')).toEqual({ success: true })
    expect(fetchMock.mock.calls[3][0]).toBe(
      '/api/v1/admin/inference/audio/voices/voice_admin',
    )
    expect(fetchMock.mock.calls[3][1]?.method).toBe('DELETE')

    // 删除失败错误体
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ error: { message: 'delete denied' } }),
    )
    await expect(tenant.deleteVoice?.('voice_err')).rejects.toThrow('delete denied')
  })
})
