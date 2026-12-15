import { describe, expect, it } from 'vitest'
import {
  PLAYGROUND_DEFAULT_ASR_PARAMS,
  PLAYGROUND_DEFAULT_IMAGE_PARAMS,
  PLAYGROUND_DEFAULT_SAMPLING,
  PLAYGROUND_DEFAULT_TTS_PARAMS,
  PLAYGROUND_DEFAULT_VIDEO_PARAMS,
  PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
  PLAYGROUND_DEFAULT_VOICE_DESIGN_PARAMS,
  buildAudioCodeSnapshot,
  buildChatCodeSnapshot,
  buildImageCodeSnapshot,
  buildVideoCodeSnapshot,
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

  it('语音调试工坊: 语音识别与翻译、语音合成(含 stream_format/可选 voice)生成准确端点与代码', () => {
    const baseCtx = {
      asr: { model: 'whisper-large-v3', ...PLAYGROUND_DEFAULT_ASR_PARAMS, language: 'zh' },
      asrFileName: 'meeting.wav',
      tts: { model: 'qwen3-tts', ...PLAYGROUND_DEFAULT_TTS_PARAMS, voice: 'nova', speed: 1.2 },
      ttsInput: '欢迎使用语音合成',
      voiceDesign: {
        model: 'qwen3-tts-vd',
        ...PLAYGROUND_DEFAULT_VOICE_DESIGN_PARAMS,
        voiceName: '知性播客',
        voiceDescription: '温暖知性女声',
        previewText: '试听文本',
      },
      voiceClone: {
        model: 'cosyvoice-v2',
        ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
        voiceName: '品牌发言人',
        referenceAudioName: 'speaker.wav',
        previewText: '复刻试听',
      },
    }

    const asrSnap = buildAudioCodeSnapshot({ ...baseCtx, subMode: 'asr' }, 'https://api.example.com/v1')
    expect(asrSnap.endpoint).toBe('POST /v1/audio/transcriptions')
    expect(asrSnap.code).toContain('/audio/transcriptions')
    expect(asrSnap.code).toContain('meeting.wav')

    const ttsSnap = buildAudioCodeSnapshot({ ...baseCtx, subMode: 'tts' }, 'https://api.example.com/v1')
    expect(ttsSnap.endpoint).toBe('POST /v1/audio/speech')
    expect(ttsSnap.code).toContain('"voice": "nova"')
    expect(ttsSnap.code).toContain('"speed": 1.2')

    // 翻译任务走 /audio/translations,附带 stream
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
    const translateJson = translateSnap.variants.find((v) => v.key === 'json')
    expect(JSON.parse(translateJson!.code)).toMatchObject({ stream: true })
    expect(JSON.parse(translateJson!.code)).not.toHaveProperty('language')
    expect(JSON.parse(translateJson!.code)).not.toHaveProperty('timestamp_granularities')

    // TTS: stream_format 与留空 voice 省略
    const ttsStreamSnap = buildAudioCodeSnapshot(
      {
        ...baseCtx,
        subMode: 'tts',
        tts: {
          model: 'qwen3-tts',
          ...PLAYGROUND_DEFAULT_TTS_PARAMS,
          voice: '',
          streamFormat: 'sse',
        },
      },
      'https://api.example.com/v1',
    )
    const ttsJson = ttsStreamSnap.variants.find((v) => v.key === 'json')
    const ttsPayload = JSON.parse(ttsJson!.code)
    expect(ttsPayload).toMatchObject({ stream_format: 'sse' })
    expect(ttsPayload).not.toHaveProperty('voice')
    expect(ttsStreamSnap.code).toContain('"stream_format": "sse"')
  })

  it('音色设计与复刻: 生成标准两步代码(POST /v1/audio/voices 注册 + POST /v1/audio/speech 试听)', () => {
    const baseCtx = {
      asr: { model: 'whisper-large-v3', ...PLAYGROUND_DEFAULT_ASR_PARAMS },
      asrFileName: 'meeting.wav',
      tts: { model: 'qwen3-tts', ...PLAYGROUND_DEFAULT_TTS_PARAMS },
      ttsInput: '试听',
      voiceDesign: {
        model: 'qwen3-tts-vd',
        ...PLAYGROUND_DEFAULT_VOICE_DESIGN_PARAMS,
        voiceName: '知性播客',
        voiceDescription: '温暖知性女声',
        previewText: '试听文本',
      },
      voiceClone: {
        model: 'cosyvoice-v2',
        ...PLAYGROUND_DEFAULT_VOICE_CLONE_PARAMS,
        voiceName: '品牌发言人',
        referenceAudioName: 'speaker.wav',
        previewText: '复刻试听',
      },
    }

    const vdSnap = buildAudioCodeSnapshot({ ...baseCtx, subMode: 'voice-design' }, 'https://api.example.com/v1')
    expect(vdSnap.endpoint).toBe('POST /v1/audio/voices')
    expect(vdSnap.code).toContain('/audio/voices')
    expect(vdSnap.code).toContain('"type": "prompt"')
    expect(vdSnap.code).toContain('/audio/speech')
    expect(vdSnap.code).not.toContain('/audio/voices/design')
    const vdJson = JSON.parse(vdSnap.variants.find((v) => v.key === 'json')!.code)
    expect(vdJson).toMatchObject({
      model: 'qwen3-tts-vd',
      name: '知性播客',
      type: 'prompt',
      prompt: '温暖知性女声',
    })

    const vcSnap = buildAudioCodeSnapshot({ ...baseCtx, subMode: 'voice-clone' }, 'https://api.example.com/v1')
    expect(vcSnap.endpoint).toBe('POST /v1/audio/voices')
    expect(vcSnap.code).toContain('audio_sample')
    expect(vcSnap.code).toContain('speaker.wav')
    expect(vcSnap.code).toContain('/audio/speech')
    expect(vcSnap.code).not.toContain('/audio/voices/clone')
    const vcFetch = vcSnap.variants.find((v) => v.key === 'fetch')!
    expect(vcFetch.code).toContain("form.append('audio_sample', referenceAudioFile)")
    expect(vcFetch.code).toContain("fetch('https://api.example.com/v1/audio/speech'")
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
