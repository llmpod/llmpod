import { describe, expect, it } from 'vitest'
import {
  PLAYGROUND_DEFAULT_ASR_PARAMS,
  PLAYGROUND_DEFAULT_IMAGE_PARAMS,
  PLAYGROUND_DEFAULT_SAMPLING,
  PLAYGROUND_DEFAULT_TTS_PARAMS,
  PLAYGROUND_DEFAULT_VIDEO_PARAMS,
  PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
  PLAYGROUND_VOICE_DESIGN_PRESETS,
  buildAudioCodeSnapshot,
  buildChatCodeSnapshot,
  buildEmbeddingCodeSnapshot,
  buildImageCodeSnapshot,
  buildRerankCodeSnapshot,
  buildVideoCodeSnapshot,
  buildTtsRequestPayload,
  tokenizeCode,
  tokenizeCodeLines,
} from '../../src'

describe('playground 多语言代码生成 (code-snippets)', () => {
  it('文本对话:生成 cURL / Python / JSON Payload / Node.js / Fetch / Anthropic 六种方式,Anthropic 自动去 /v1', () => {
    const snap = buildChatCodeSnapshot(
      {
        model: 'deepseek-r1',
        mode: 'chat',
        ...PLAYGROUND_DEFAULT_SAMPLING,
        systemPrompt: '你是架构师',
        reasoningEffort: 'high',
      },
      "解释下 O'Reilly",
      'https://api.example.com/v1/',
    )

    expect(snap.variants.map((v) => v.key)).toEqual([
      'curl',
      'python',
      'json',
      'nodejs',
      'fetch',
      'anthropic',
    ])

    const byKey = Object.fromEntries(snap.variants.map((v) => [v.key, v]))
    // cURL 带流式 -N 与安全转义的单引号
    expect(byKey.curl.code).toContain('curl -N -X POST "https://api.example.com/v1/chat/completions"')
    expect(byKey.curl.code).toContain("'\\''")
    expect(byKey.curl.code).toContain('"reasoning_effort": "high"')
    // Python & Node.js 覆盖流式迭代
    expect(byKey.python.code).toContain('from openai import OpenAI')
    expect(byKey.python.code).toContain('for chunk in stream:')
    expect(byKey.json.lang).toBe('json')
    expect(JSON.parse(byKey.json.code)).toMatchObject({ model: 'deepseek-r1', reasoning_effort: 'high' })
    expect(byKey.nodejs.code).toContain('for await (const chunk of stream)')
    // Fetch HTTP 零依赖
    expect(byKey.fetch.code).toContain("fetch('https://api.example.com/v1/chat/completions'")
    // Anthropic 协议端点与去 /v1 基址
    expect(byKey.anthropic.endpoint).toBe('POST /v1/messages')
    expect(byKey.anthropic.code).toContain("baseURL: 'https://api.example.com'")
    expect(byKey.anthropic.code).toContain('client.messages.create')
  })

  it('图像工坊:区分文生图 JSON 与图生图 multipart/FormData 五种调用方式(含 JSON Payload)', () => {
    const t2i = buildImageCodeSnapshot(
      {
        model: 'flux-pro',
        ...PLAYGROUND_DEFAULT_IMAGE_PARAMS,
        referenceImage: null,
        referenceImages: [],
        maskImage: null,
        seed: '888',
      },
      '玻璃建筑',
      'https://api.example.com/v1',
    )
    expect(t2i.endpoint).toBe('POST /v1/images/generations')
    expect(t2i.variants.map((v) => v.key)).toEqual(['curl', 'python', 'json', 'nodejs', 'fetch'])
    const t2iByKey = Object.fromEntries(t2i.variants.map((v) => [v.key, v]))
    expect(t2iByKey.curl.code).toContain('/images/generations')
    expect(t2iByKey.curl.code).toContain('"seed": 888')
    expect(JSON.parse(t2iByKey.json.code)).toMatchObject({ model: 'flux-pro', seed: 888 })

    const i2i = buildImageCodeSnapshot(
      {
        model: 'qwen-image-edit',
        ...PLAYGROUND_DEFAULT_IMAGE_PARAMS,
        subMode: 'i2i',
        referenceImage: 'blob:ref',
        referenceImages: ['blob:ref'],
        maskImage: null,
        seed: '123',
      },
      '改为夜景',
      'https://api.example.com/v1',
    )
    expect(i2i.endpoint).toBe('POST /v1/images/edits')
    const i2iByKey = Object.fromEntries(i2i.variants.map((v) => [v.key, v]))
    expect(i2iByKey.curl.code).toContain('-F "image=@reference.png"')
    expect(i2iByKey.curl.code).toContain('-F "strength=0.65" \\\n  -F "seed=123"')
    expect(i2iByKey.python.code).toContain('client.images.edit(')
    expect(i2iByKey.nodejs.code).toContain("fs.createReadStream('reference.png')")
    expect(i2iByKey.fetch.code).toContain('new FormData()')
  })

  it('图像工坊流式/自动尺寸/多图 image[]/遮罩: 生成对应参数与表单代码', () => {
    const stream = buildImageCodeSnapshot(
      {
        model: 'gpt-image-1',
        ...PLAYGROUND_DEFAULT_IMAGE_PARAMS,
        aspectRatio: 'auto',
        size: 'auto',
        stream: true,
        partialImages: 3,
        referenceImage: null,
        referenceImages: [],
        maskImage: null,
      },
      '流式生成',
      'https://api.example.com/v1',
    )
    const streamByKey = Object.fromEntries(stream.variants.map((v) => [v.key, v]))
    expect(JSON.parse(streamByKey.json.code)).toMatchObject({
      size: 'auto',
      stream: true,
      partial_images: 3,
    })
    expect(streamByKey.curl.code).toContain('"stream": true')
    expect(streamByKey.fetch.code).toContain('"stream": true')

    const multi = buildImageCodeSnapshot(
      {
        model: 'qwen-image-edit',
        ...PLAYGROUND_DEFAULT_IMAGE_PARAMS,
        subMode: 'i2i',
        referenceImage: 'blob:ref-1',
        referenceImages: ['blob:ref-1', 'blob:ref-2'],
        maskImage: 'blob:mask',
        stream: true,
        partialImages: 2,
      },
      '多图融合',
      'https://api.example.com/v1',
    )
    const multiByKey = Object.fromEntries(multi.variants.map((v) => [v.key, v]))
    expect(multi.endpoint).toBe('POST /v1/images/edits')
    expect(multiByKey.curl.code).toContain('-F "image[]=@reference-1.png"')
    expect(multiByKey.curl.code).toContain('-F "image[]=@reference-2.png"')
    expect(multiByKey.curl.code).toContain('-F "mask=@mask.png"')
    expect(multiByKey.curl.code).toContain('-F "stream=true"')
    expect(multiByKey.curl.code).toContain('-F "partial_images=2"')
    expect(multiByKey.fetch.code).toContain("form.append('image[]', referenceFiles[0])")
    expect(multiByKey.fetch.code).toContain("form.append('mask', maskFile)")
    expect(JSON.parse(multiByKey.json.code)).toMatchObject({
      'image[]': ['<binary: reference-1.png>', '<binary: reference-2.png>'],
      mask: '<binary: mask.png>',
    })
  })

  it('视频工坊:生成含提交、轮询与全量参数映射的五种调用方式(含 JSON Payload)', () => {
    const snap = buildVideoCodeSnapshot(
      {
        model: 'wan2.2-pro',
        ...PLAYGROUND_DEFAULT_VIDEO_PARAMS,
        subMode: 'i2v',
        duration: 8,
        seed: '42',
        cameraMotion: 'orbit',
        firstFrame: 'blob:first',
        lastFrame: null,
      },
      '航拍云海',
      'https://api.example.com/v1',
    )

    expect(snap.variants.map((v) => v.key)).toEqual(['curl', 'python', 'json', 'nodejs', 'fetch'])
    const byKey = Object.fromEntries(snap.variants.map((v) => [v.key, v]))
    expect(byKey.curl.code).toContain('POST "https://api.example.com/v1/videos"')
    expect(byKey.curl.code).toContain('"size": "1920x1080"')
    expect(byKey.curl.code).toContain('/videos/<VIDEO_ID>/content')
    expect(byKey.python.code).toContain('client.videos.retrieve(job.id)')
    expect(byKey.python.code).toContain('"camera_motion": "orbit"')
    expect(byKey.python.code).toContain('"seed": 42')
    expect(JSON.parse(byKey.json.code)).toMatchObject({
      size: '1920x1080',
      resolution: '1080p',
      camera_motion: 'orbit',
      seed: 42,
    })
    expect(byKey.nodejs.code).toContain('client.videos.downloadContent(job.id)')
    expect(byKey.fetch.code).toContain("fetch('https://api.example.com/v1/videos'")
  })

  it('语音调试工坊: 语音识别转写与翻译生成准确端点与参数,不含 language 翻译与时间戳', () => {
    const baseCtx = {
      asr: { model: 'whisper-large-v3', ...PLAYGROUND_DEFAULT_ASR_PARAMS, language: 'zh' },
      asrFileName: 'meeting.wav',
      tts: { model: 'qwen3-tts', ...PLAYGROUND_DEFAULT_TTS_PARAMS, voice: 'nova' },
      ttsInput: '欢迎使用语音合成',
      voiceClone: {
        model: 'cosyvoice-v2',
        ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
        voiceName: '品牌发言人',
        referenceAudioName: 'speaker.wav',
      },
    }
    const asrSnap = buildAudioCodeSnapshot({ ...baseCtx, subMode: 'asr' }, 'https://api.example.com/v1')
    expect(asrSnap.endpoint).toBe('POST /v1/audio/transcriptions')
    expect(asrSnap.variants.map((v) => v.key)).toEqual([
      'curl',
      'python',
      'json',
      'nodejs',
      'fetch',
    ])
    expect(asrSnap.code).toContain('/audio/transcriptions')
    expect(asrSnap.code).toContain('meeting.wav')
    const asrJson = JSON.parse(asrSnap.variants.find((v) => v.key === 'json')!.code)
    expect(asrJson).toMatchObject({
      model: 'whisper-large-v3',
      response_format: 'verbose_json',
      language: 'zh',
      timestamp_granularities: ['segment'],
    })

    const translateSnap = buildAudioCodeSnapshot(
      {
        ...baseCtx,
        subMode: 'asr',
        asr: {
          model: 'whisper-large-v3',
          ...PLAYGROUND_DEFAULT_ASR_PARAMS,
          task: 'translate',
          language: 'zh',
          stream: true,
        },
      },
      'https://api.example.com/v1',
    )
    expect(translateSnap.endpoint).toBe('POST /v1/audio/translations')
    expect(translateSnap.code).toContain('/audio/translations')
    const translateJson = translateSnap.variants.find((v) => v.key === 'json')!
    expect(JSON.parse(translateJson.code)).toMatchObject({ stream: true })
    expect(JSON.parse(translateJson.code)).not.toHaveProperty('language')
    expect(JSON.parse(translateJson.code)).not.toHaveProperty('timestamp_granularities')
    expect(translateSnap.code).toContain('$LLMPOD_API_KEY')
  })

  it('TTS 三模式:CustomVoice / VoiceDesign / Base(直链无读取编码、本地编码 Data URI 与 JSON 占位符),seed=0、无 language、SSE .sse', () => {
    const baseCtx = {
      asr: { model: 'whisper-large-v3', ...PLAYGROUND_DEFAULT_ASR_PARAMS },
      asrFileName: 'meeting.wav',
      tts: { model: 'qwen3-tts', ...PLAYGROUND_DEFAULT_TTS_PARAMS, synthesisMode: 'custom-voice' as const },
      ttsInput: '欢迎使用语音合成',
      voiceClone: {
        model: 'cosyvoice-v2',
        ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
        voiceName: '品牌发言人',
        referenceAudioName: 'speaker.wav',
      },
    }

    // 1) CustomVoice + seed=0 + sample_rate + max_new_tokens
    const customParams = {
      model: 'qwen3-tts',
      ...PLAYGROUND_DEFAULT_TTS_PARAMS,
      synthesisMode: 'custom-voice' as const,
      voice: 'nova',
      instructions: ' 温柔亲切 ',
      speed: 1.2,
      seed: '0',
      maxNewTokens: '64',
      sampleRate: 24000 as const,
    }
    const customSnap = buildAudioCodeSnapshot(
      { ...baseCtx, subMode: 'tts', tts: customParams },
      'https://api.example.com/v1',
    )
    expect(customSnap.endpoint).toBe('POST /v1/audio/speech')
    expect(customSnap.variants.map((v) => v.key)).toEqual([
      'curl',
      'python',
      'json',
      'nodejs',
      'fetch',
    ])
    const customJson = customSnap.variants.find((v) => v.key === 'json')!
    const customPayload = JSON.parse(customJson.code)
    expect(customPayload).toEqual(
      buildTtsRequestPayload(customParams, '欢迎使用语音合成'),
    )
    expect(customPayload).toMatchObject({
      model: 'qwen3-tts',
      input: '欢迎使用语音合成',
      voice: 'nova',
      instructions: '温柔亲切',
      speed: 1.2,
      seed: 0,
      max_new_tokens: 64,
      sample_rate: 24000,
      response_format: 'mp3',
    })
    expect(customPayload).not.toHaveProperty('language')
    expect(customPayload).not.toHaveProperty('task_type')
    expect(customSnap.code).toContain('--output speech.mp3')
    const customByKey = Object.fromEntries(customSnap.variants.map((v) => [v.key, v]))
    expect(customByKey.python.code).toContain('from openai import OpenAI')
    expect(customByKey.python.code).toContain('speech.mp3')
    expect(customByKey.nodejs.code).toContain('client.audio.speech.create')
    expect(customByKey.fetch.code).toContain("fetch('https://api.example.com/v1/audio/speech'")
    for (const variant of customSnap.variants) {
      expect(variant.code).not.toMatch(/sk-[A-Za-z0-9]{8,}/)
      if (variant.key !== 'json') {
        expect(variant.code).toContain('LLMPOD_API_KEY')
      }
    }

    // 2) VoiceDesign(文字描述)
    const designParams = {
      model: 'qwen3-tts',
      ...PLAYGROUND_DEFAULT_TTS_PARAMS,
      synthesisMode: 'voice-design' as const,
      voice: 'should-not-send',
      instructions: 'should-not-send',
      voiceDesignInstructions: ' 温暖知性女声 ',
    }
    const designSnap = buildAudioCodeSnapshot(
      { ...baseCtx, subMode: 'tts', tts: designParams },
      'https://api.example.com/v1',
    )
    const designPayload = JSON.parse(designSnap.variants.find((v) => v.key === 'json')!.code)
    expect(designPayload).toEqual(buildTtsRequestPayload(designParams, '欢迎使用语音合成'))
    expect(designPayload).toMatchObject({
      task_type: 'VoiceDesign',
      instructions: '温暖知性女声',
    })
    expect(designPayload).not.toHaveProperty('voice')
    expect(designPayload).not.toHaveProperty('ref_audio')
    expect(designPayload).not.toHaveProperty('ref_text')
    expect(designPayload).not.toHaveProperty('x_vector_only_mode')
    expect(designPayload).not.toHaveProperty('language')

    // 3) Base 直链:不出现任何文件读取或编码逻辑
    const urlParams = {
      model: 'qwen3-tts',
      ...PLAYGROUND_DEFAULT_TTS_PARAMS,
      synthesisMode: 'base' as const,
      refAudioSource: 'url' as const,
      refAudioUrl: 'https://cdn.example.com/ref.wav',
      refText: ' 样本原文 ',
    }
    const urlSnap = buildAudioCodeSnapshot(
      { ...baseCtx, subMode: 'tts', tts: urlParams },
      'https://api.example.com/v1',
    )
    const urlPayload = JSON.parse(urlSnap.variants.find((v) => v.key === 'json')!.code)
    expect(urlPayload).toEqual(buildTtsRequestPayload(urlParams, '欢迎使用语音合成'))
    expect(urlPayload).toMatchObject({
      task_type: 'Base',
      ref_audio: 'https://cdn.example.com/ref.wav',
      ref_text: '样本原文',
    })
    expect(urlPayload).not.toHaveProperty('x_vector_only_mode')
    expect(urlPayload).not.toHaveProperty('voice')
    expect(urlPayload).not.toHaveProperty('instructions')
    for (const variant of urlSnap.variants) {
      expect(variant.code).not.toContain('base64')
      expect(variant.code).not.toContain('readFileSync')
      expect(variant.code).not.toContain('createReadStream')
      expect(variant.code).not.toContain('open(')
    }

    // 直链 + 无原文 -> x_vector_only_mode: true
    const urlNoText = buildAudioCodeSnapshot(
      {
        ...baseCtx,
        subMode: 'tts',
        tts: { ...urlParams, refText: '' },
      },
      'https://api.example.com/v1',
    )
    const urlNoTextPayload = JSON.parse(
      urlNoText.variants.find((v) => v.key === 'json')!.code,
    )
    expect(urlNoTextPayload).toMatchObject({ x_vector_only_mode: true })
    expect(urlNoTextPayload).not.toHaveProperty('ref_text')

    // 4) Base 本地参考音频:cURL/Python/Node/Fetch 读取本地文件并编码 Data URI,JSON 仅占位符
    const localParams = {
      model: 'qwen3-tts',
      ...PLAYGROUND_DEFAULT_TTS_PARAMS,
      synthesisMode: 'base' as const,
      refAudioSource: 'local' as const,
      refAudioLocalName: 'speaker.wav',
      refText: '本地原文',
    }
    const localSnap = buildAudioCodeSnapshot(
      { ...baseCtx, subMode: 'tts', tts: localParams },
      'https://api.example.com/v1',
    )
    const localByKey = Object.fromEntries(localSnap.variants.map((v) => [v.key, v]))
    const localJsonPayload = JSON.parse(localByKey.json.code)
    expect(localJsonPayload).toEqual(
      buildTtsRequestPayload(localParams, '欢迎使用语音合成', {
        refAudioValue: 'data:audio/wav;base64,<BASE64_AUDIO>',
      }),
    )
    expect(localJsonPayload.ref_audio).toBe('data:audio/wav;base64,<BASE64_AUDIO>')
    expect(localJsonPayload).toMatchObject({
      task_type: 'Base',
      ref_text: '本地原文',
    })
    expect(localJsonPayload).not.toHaveProperty('language')
    for (const key of ['curl', 'python', 'nodejs', 'fetch']) {
      const code = localByKey[key].code
      expect(code).toContain('base64')
      expect(code).toContain('speaker.wav')
      expect(code).toContain('data:audio/wav;base64,')
      expect(code).not.toContain('<BASE64_AUDIO>')
    }
    expect(localByKey.curl.code).toContain('AUDIO_B64=$(base64')
    expect(localByKey.python.code).toContain('base64.b64encode')
    expect(localByKey.python.code).toContain('open("speaker.wav", "rb")')
    expect(localByKey.nodejs.code).toContain('fs.readFileSync("speaker.wav")')
    expect(localByKey.fetch.code).toContain('fs.readFileSync("speaker.wav")')

    // 5) SSE:有效格式 wav / 语速 1 / 保存 .sse 扩展名
    const sseParams = {
      model: 'qwen3-tts',
      ...PLAYGROUND_DEFAULT_TTS_PARAMS,
      synthesisMode: 'custom-voice' as const,
      voice: 'nova',
      responseFormat: 'mp3' as const,
      speed: 1.5,
      streamFormat: 'sse' as const,
      sampleRate: 8000 as const,
      seed: '0',
    }
    const sseSnap = buildAudioCodeSnapshot(
      { ...baseCtx, subMode: 'tts', tts: sseParams },
      'https://api.example.com/v1',
    )
    const sseByKey = Object.fromEntries(sseSnap.variants.map((v) => [v.key, v]))
    const ssePayload = JSON.parse(sseByKey.json.code)
    expect(ssePayload).toEqual(buildTtsRequestPayload(sseParams, '欢迎使用语音合成'))
    expect(ssePayload).toMatchObject({
      response_format: 'wav',
      speed: 1,
      stream_format: 'sse',
      sample_rate: 8000,
      seed: 0,
    })
    expect(ssePayload).not.toHaveProperty('language')
    expect(sseByKey.curl.code).toContain('curl -N -X POST')
    expect(sseByKey.curl.code).toContain('--output speech.sse')
    expect(sseByKey.python.code).toContain('speech.sse')
    expect(sseByKey.nodejs.code).toContain('speech.sse')
    expect(sseByKey.fetch.code).toContain('speech.sse')

    // 音频流同样使用有效 wav 格式
    const audioStreamSnap = buildAudioCodeSnapshot(
      {
        ...baseCtx,
        subMode: 'tts',
        tts: { ...sseParams, streamFormat: 'audio' as const },
      },
      'https://api.example.com/v1',
    )
    const audioStreamPayload = JSON.parse(
      audioStreamSnap.variants.find((v) => v.key === 'json')!.code,
    )
    expect(audioStreamPayload).toMatchObject({
      response_format: 'wav',
      speed: 1,
      stream_format: 'audio',
    })

    // 空参数占位:model / 描述 / 直链 / 音色为空时生成稳定占位,不因空值报错或抖动
    const fallbackDesign = buildAudioCodeSnapshot(
      {
        ...baseCtx,
        subMode: 'tts',
        tts: {
          ...PLAYGROUND_DEFAULT_TTS_PARAMS,
          model: '',
          synthesisMode: 'voice-design' as const,
          voiceDesignInstructions: '',
        },
      },
      'https://api.example.com/v1',
    )
    const fallbackDesignByKey = Object.fromEntries(
      fallbackDesign.variants.map((v) => [v.key, v]),
    )
    const fallbackDesignPayload = JSON.parse(fallbackDesignByKey.json.code)
    expect(fallbackDesignPayload).toMatchObject({
      model: 'your-tts-model',
      task_type: 'VoiceDesign',
      instructions: PLAYGROUND_VOICE_DESIGN_PRESETS[0].voiceDescription,
    })
    expect(fallbackDesignByKey.python.code).toContain('requests.post')
    expect(fallbackDesignByKey.python.code).not.toContain('client.audio.speech')

    const fallbackBaseUrl = buildAudioCodeSnapshot(
      {
        ...baseCtx,
        subMode: 'tts',
        tts: {
          ...PLAYGROUND_DEFAULT_TTS_PARAMS,
          model: '',
          synthesisMode: 'base' as const,
          refAudioSource: 'url' as const,
          refAudioUrl: '',
        },
      },
      'https://api.example.com/v1',
    )
    const fallbackBaseByKey = Object.fromEntries(
      fallbackBaseUrl.variants.map((v) => [v.key, v]),
    )
    const fallbackBasePayload = JSON.parse(fallbackBaseByKey.json.code)
    expect(fallbackBasePayload).toMatchObject({
      model: 'your-tts-model',
      task_type: 'Base',
      ref_audio: 'https://example.com/reference.wav',
    })
    expect(fallbackBaseByKey.python.code).toContain('requests.post')
    expect(fallbackBaseByKey.python.code).not.toContain('client.audio.speech')
    expect(fallbackBaseByKey.python.code).not.toContain('base64')
    expect(fallbackBaseByKey.python.code).not.toContain('open(')

    const fallbackCustomVoice = buildAudioCodeSnapshot(
      {
        ...baseCtx,
        subMode: 'tts',
        tts: {
          ...PLAYGROUND_DEFAULT_TTS_PARAMS,
          model: '',
          synthesisMode: 'custom-voice' as const,
          voice: '  ',
        },
      },
      'https://api.example.com/v1',
    )
    const fallbackCustomByKey = Object.fromEntries(
      fallbackCustomVoice.variants.map((v) => [v.key, v]),
    )
    const fallbackCustomPayload = JSON.parse(fallbackCustomByKey.json.code)
    expect(fallbackCustomPayload).toMatchObject({
      model: 'your-tts-model',
      voice: '<VOICE_ID>',
    })
    expect(fallbackCustomByKey.python.code).toContain('from openai import OpenAI')
    expect(fallbackCustomByKey.python.code).toContain('client.audio.speech')
  })

  it('音色上传: 单步 POST /v1/audio/voices multipart(model/name/audio_sample/可选 ref_text),无 /audio/speech 试听', () => {
    const baseCtx = {
      asr: { model: 'whisper-large-v3', ...PLAYGROUND_DEFAULT_ASR_PARAMS },
      asrFileName: 'meeting.wav',
      tts: { model: 'qwen3-tts', ...PLAYGROUND_DEFAULT_TTS_PARAMS },
      ttsInput: '试听',
      voiceClone: {
        model: 'cosyvoice-v2',
        ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
        voiceName: 'BrandVoice',
        referenceAudioName: 'speaker.wav',
        referenceText: '样本原文',
      },
    }
    const snap = buildAudioCodeSnapshot(
      { ...baseCtx, subMode: 'voice-clone' },
      'https://api.example.com/v1',
    )
    expect(snap.endpoint).toBe('POST /v1/audio/voices')
    expect(snap.variants.map((v) => v.key)).toEqual(['curl', 'python', 'json', 'fetch'])
    expect(snap.code).toContain('audio_sample')
    expect(snap.code).toContain('speaker.wav')
    expect(snap.code).toContain('ref_text')
    expect(snap.code).not.toContain('/audio/speech')
    for (const variant of snap.variants) {
      expect(variant.code).not.toContain('/audio/speech')
      expect(variant.code).not.toContain('preview_text')
      expect(variant.code).not.toContain('reference_text')
    }
    const jsonPayload = JSON.parse(snap.variants.find((v) => v.key === 'json')!.code)
    expect(jsonPayload).toEqual({
      model: 'cosyvoice-v2',
      name: 'brandvoice',
      audio_sample: '<binary: speaker.wav>',
      ref_text: '样本原文',
    })
    const byKey = Object.fromEntries(snap.variants.map((v) => [v.key, v]))
    expect(byKey.curl.code).toContain('-F "audio_sample=@speaker.wav"')
    expect(byKey.curl.code).toContain("-F 'ref_text=样本原文'")
    expect(byKey.python.code).toContain('files={"audio_sample": audio_file}')
    expect(byKey.python.code).toContain('"ref_text": "样本原文"')
    expect(byKey.fetch.code).toContain("form.append('audio_sample', referenceAudioFile)")
    expect(byKey.fetch.code).toContain("form.append('ref_text', \"样本原文\")")
    expect(byKey.fetch.code).toContain("fetch('https://api.example.com/v1/audio/voices'")

    // ref_text 留空时省略
    const noTextSnap = buildAudioCodeSnapshot(
      {
        ...baseCtx,
        subMode: 'voice-clone',
        voiceClone: { ...baseCtx.voiceClone, referenceText: '   ' },
      },
      'https://api.example.com/v1',
    )
    const noTextJson = JSON.parse(
      noTextSnap.variants.find((v) => v.key === 'json')!.code,
    )
    expect(noTextJson).not.toHaveProperty('ref_text')
    for (const variant of noTextSnap.variants) {
      expect(variant.code).not.toContain('ref_text')
    }

    // 音色名留空使用稳定占位名,避免 Date.now() 导致抽屉抖动
    const emptyNameSnap = buildAudioCodeSnapshot(
      {
        ...baseCtx,
        subMode: 'voice-clone',
        voiceClone: { ...baseCtx.voiceClone, voiceName: '   ' },
      },
      'https://api.example.com/v1',
    )
    const emptyNameByKey = Object.fromEntries(
      emptyNameSnap.variants.map((v) => [v.key, v]),
    )
    expect(JSON.parse(emptyNameByKey.json.code)).toMatchObject({ name: 'clone-voice' })
    expect(emptyNameByKey.curl.code).toContain('-F "name=clone-voice"')
    expect(emptyNameByKey.fetch.code).toContain("form.append('name', \"clone-voice\")")
  })

  it('向量调试工坊: 生成 cURL / Python SDK / JSON / Node.js / Fetch,支持原始 JSON 扩展字段与密钥占位符', () => {
    const snap = buildEmbeddingCodeSnapshot(
      {
        model: 'bge-m3',
        input: ['第一句', '第二句'],
        encoding_format: 'base64',
        dimensions: 512,
        custom_flag: true,
      },
      'https://api.example.com/v1/',
      { isRawOverride: true },
    )
    expect(snap.mode).toBe('embedding')
    expect(snap.endpoint).toBe('POST /v1/embeddings')
    expect(snap.variants.map((v) => v.key)).toEqual(['curl', 'python', 'json', 'nodejs', 'fetch'])
    const byKey = Object.fromEntries(snap.variants.map((v) => [v.key, v]))
    expect(byKey.curl.code).toContain('POST "https://api.example.com/v1/embeddings"')
    expect(byKey.curl.code).toContain('$LLMPOD_API_KEY')
    expect(byKey.python.code).toContain('client.embeddings.create(')
    expect(byKey.python.code).toContain('extra_body=')
    expect(byKey.python.code).toContain('"custom_flag": True')
    expect(JSON.parse(byKey.json.code)).toEqual({
      model: 'bge-m3',
      input: ['第一句', '第二句'],
      encoding_format: 'base64',
      dimensions: 512,
      custom_flag: true,
    })
    expect(byKey.nodejs.code).toContain('client.embeddings.create')
    expect(byKey.fetch.code).toContain("fetch('https://api.example.com/v1/embeddings'")
  })

  it('重排调试工坊: 生成 cURL / Python / JSON / Fetch,密钥使用占位符且同步请求体', () => {
    const snap = buildRerankCodeSnapshot(
      {
        model: 'bge-reranker-v2-m3',
        query: '如何学习向量检索',
        documents: ['文档一', '文档二'],
        top_n: 2,
        return_documents: true,
      },
      'https://api.example.com/v1',
    )
    expect(snap.mode).toBe('rerank')
    expect(snap.endpoint).toBe('POST /v1/rerank')
    expect(snap.variants.map((v) => v.key)).toEqual(['curl', 'python', 'json', 'fetch'])
    const byKey = Object.fromEntries(snap.variants.map((v) => [v.key, v]))
    expect(byKey.curl.code).toContain('POST "https://api.example.com/v1/rerank"')
    expect(byKey.curl.code).toContain('$LLMPOD_API_KEY')
    expect(byKey.python.code).toContain('requests.post(')
    expect(byKey.python.code).toContain('"return_documents": True')
    expect(JSON.parse(byKey.json.code)).toMatchObject({
      model: 'bge-reranker-v2-m3',
      top_n: 2,
      return_documents: true,
    })
    expect(byKey.fetch.code).toContain("fetch('https://api.example.com/v1/rerank'")
  })
})

describe('轻量语法高亮器 (highlight-code)', () => {
  it('JS/Python/Bash 词法高亮保持原文逐字符无损还原,且不误伤字符串内关键字', () => {
    const js = `// 注释\nconst msg = "import from while"\nawait fetch('https://a.com', { timeout: 2500 })`
    const jsTokens = tokenizeCode(js, 'js')
    expect(jsTokens.map((t) => t.text).join('')).toBe(js)
    expect(jsTokens.some((t) => t.kind === 'comment' && t.text === '// 注释')).toBe(true)
    expect(jsTokens.some((t) => t.kind === 'string' && t.text === '"import from while"')).toBe(true)
    expect(jsTokens.some((t) => t.kind === 'keyword' && t.text === 'await')).toBe(true)
    expect(jsTokens.some((t) => t.kind === 'fn' && t.text === 'fetch')).toBe(true)
    expect(jsTokens.some((t) => t.kind === 'number' && t.text === '2500')).toBe(true)

    const py = `# Python 注释\nfrom openai import OpenAI\nstream = True`
    const pyTokens = tokenizeCode(py, 'python')
    expect(pyTokens.map((t) => t.text).join('')).toBe(py)
    expect(pyTokens.some((t) => t.kind === 'keyword' && t.text === 'from')).toBe(true)
    expect(pyTokens.some((t) => t.kind === 'number' && t.text === 'True')).toBe(true)
  })

  it('cURL 含多行 JSON 体与转义单引号时逐行无损还原且高亮内部 JSON 键值', () => {
    const snap = buildChatCodeSnapshot(
      {
        model: 'deepseek-r1',
        mode: 'chat',
        ...PLAYGROUND_DEFAULT_SAMPLING,
      },
      "O'Reilly 测试",
      'https://api.example.com/v1',
    )
    for (const variant of snap.variants) {
      const lines = tokenizeCodeLines(variant.code, variant.lang)
      const reconstructed = lines.map((line) => line.map((t) => t.text).join('')).join('\n')
      expect(reconstructed).toBe(variant.code)
    }

    const curlLines = tokenizeCodeLines(snap.variants[0].code, 'bash')
    const flatTokens = curlLines.flat()
    expect(flatTokens.some((t) => t.kind === 'keyword' && t.text === 'curl')).toBe(true)
    expect(flatTokens.some((t) => t.kind === 'fn' && t.text === 'POST')).toBe(true)
    expect(flatTokens.some((t) => t.kind === 'attr' && t.text === '"model"')).toBe(true)
  })
})
