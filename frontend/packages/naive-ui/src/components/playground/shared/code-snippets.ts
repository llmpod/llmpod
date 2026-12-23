import {
  PLAYGROUND_IMAGE_PRESETS,
  PLAYGROUND_RERANK_EXAMPLE,
  PLAYGROUND_TTS_PRESETS,
  PLAYGROUND_VIDEO_PRESETS,
  PLAYGROUND_VOICE_DESIGN_PRESETS,
} from '../presets'
import {
  buildTtsRequestPayload,
  inferAudioMimeFromName,
  normalizeVoiceUploadName,
  resolveEffectiveTtsFormat,
} from '../audio/tts-payload'
import type {
  PlaygroundAudioCodeContext,
  PlaygroundCodeSnapshot,
  PlaygroundCodeVariant,
  PlaygroundImageParams,
  PlaygroundParams,
  PlaygroundVideoParams,
} from '../types'

/** 规范化接口基址:去尾斜杠;空串回落占位地址。 */
function normalizeBaseUrl(baseUrl: string | undefined): string {
  const trimmed = (baseUrl ?? '').trim().replace(/\/+$/, '')
  return trimmed || 'https://your-gateway/v1'
}

/** 将 OpenAI baseURL(含 /v1)转为 Anthropic SDK 所需基址(不含 /v1)。 */
function toAnthropicBaseUrl(baseUrl: string): string {
  return baseUrl.replace(/\/v1$/i, '') || 'https://your-gateway'
}

/** 供 bash 单引号内安全嵌入 JSON 字符串(内部单引号转义为 '\'' )。 */
function escapeBashSingleQuote(text: string): string {
  return text.replace(/'/g, "'\\''")
}

/** 格式化 JSON 对象为缩进 2 格的字符串。 */
function prettyJson(payload: Record<string, unknown>): string {
  return JSON.stringify(payload, null, 2)
}

/** 生成文本对话的多语言调用代码(cURL / Python / Node.js / Fetch / Anthropic)。 */
export function buildChatCodeSnapshot(
  params: PlaygroundParams,
  inputPrompt: string,
  baseUrl?: string,
): PlaygroundCodeSnapshot {
  const base = normalizeBaseUrl(baseUrl)
  const anthropicBase = toAnthropicBaseUrl(base)
  const modelName = params.model || 'your-chat-model'
  const userContent = inputPrompt.trim() || '你好'
  const systemPrompt = params.systemPrompt.trim()

  const messages: Array<{ role: string; content: string }> = [
    ...(systemPrompt ? [{ role: 'system', content: systemPrompt }] : []),
    { role: 'user', content: userContent },
  ]

  const payload: Record<string, unknown> = {
    model: modelName,
    stream: params.stream,
    ...(params.temperature !== 0 ? { temperature: params.temperature } : {}),
    ...(params.topP !== 0 ? { top_p: params.topP } : {}),
    max_tokens: params.maxTokens,
    ...(params.reasoningEffort !== 'default'
      ? { reasoning_effort: params.reasoningEffort }
      : {}),
    messages,
  }

  const curlCode = [
    `curl ${params.stream ? '-N ' : ''}-X POST "${base}/chat/completions" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
    `  -d '${escapeBashSingleQuote(prettyJson(payload))}'`,
  ].join('\n')

  const pythonLines = [
    `import os`,
    `from openai import OpenAI`,
    ``,
    `client = OpenAI(`,
    `    base_url="${base}",`,
    `    api_key=os.environ["LLMPOD_API_KEY"],`,
    `)`,
    ``,
    `${params.stream ? 'stream' : 'response'} = client.chat.completions.create(`,
    `    model=${JSON.stringify(modelName)},`,
    `    stream=${params.stream ? 'True' : 'False'},`,
    ...(params.temperature !== 0 ? [`    temperature=${params.temperature},`] : []),
    ...(params.topP !== 0 ? [`    top_p=${params.topP},`] : []),
    `    max_tokens=${params.maxTokens},`,
    ...(params.reasoningEffort !== 'default'
      ? [`    reasoning_effort=${JSON.stringify(params.reasoningEffort)},`]
      : []),
    `    messages=[`,
    ...(systemPrompt
      ? [`        {"role": "system", "content": ${JSON.stringify(systemPrompt)}},`]
      : []),
    `        {"role": "user", "content": ${JSON.stringify(userContent)}},`,
    `    ],`,
    `)`,
    ``,
    ...(params.stream
      ? [
          `for chunk in stream:`,
          `    delta = chunk.choices[0].delta.content`,
          `    if delta:`,
          `        print(delta, end="", flush=True)`,
        ]
      : [`print(response.choices[0].message.content)`]),
  ].join('\n')

  const nodeLines = [
    `import OpenAI from 'openai'`,
    ``,
    `const client = new OpenAI({`,
    `  baseURL: '${base}',`,
    `  apiKey: process.env.LLMPOD_API_KEY,`,
    `})`,
    ``,
    `const ${params.stream ? 'stream' : 'response'} = await client.chat.completions.create({`,
    `  model: ${JSON.stringify(modelName)},`,
    `  stream: ${params.stream},`,
    ...(params.temperature !== 0 ? [`  temperature: ${params.temperature},`] : []),
    ...(params.topP !== 0 ? [`  top_p: ${params.topP},`] : []),
    `  max_tokens: ${params.maxTokens},`,
    ...(params.reasoningEffort !== 'default'
      ? [`  reasoning_effort: ${JSON.stringify(params.reasoningEffort)},`]
      : []),
    `  messages: [`,
    ...(systemPrompt
      ? [`    { role: 'system', content: ${JSON.stringify(systemPrompt)} },`]
      : []),
    `    { role: 'user', content: ${JSON.stringify(userContent)} },`,
    `  ],`,
    `})`,
    ``,
    ...(params.stream
      ? [
          `for await (const chunk of stream) {`,
          `  const text = chunk.choices[0]?.delta?.content ?? ''`,
          `  if (text) process.stdout.write(text)`,
          `}`,
        ]
      : [`console.log(response.choices[0]?.message?.content)`]),
  ].join('\n')

  const fetchCode = [
    `const res = await fetch('${base}/chat/completions', {`,
    `  method: 'POST',`,
    `  headers: {`,
    `    'Content-Type': 'application/json',`,
    `    Authorization: \`Bearer \${process.env.LLMPOD_API_KEY}\`,`,
    `  },`,
    `  body: JSON.stringify(${prettyJson(payload).replace(/\n/g, '\n  ')}),`,
    `})`,
    ``,
    ...(params.stream
      ? [
          `// 流式 SSE 响应:逐块读取 res.body`,
          `const reader = res.body?.getReader()`,
          `const decoder = new TextDecoder()`,
          `while (reader) {`,
          `  const { done, value } = await reader.read()`,
          `  if (done) break`,
          `  console.log(decoder.decode(value, { stream: true }))`,
          `}`,
        ]
      : [`const data = await res.json()`, `console.log(data.choices[0]?.message?.content)`]),
  ].join('\n')

  const anthropicCode = [
    `import Anthropic from '@anthropic-ai/sdk'`,
    ``,
    `const client = new Anthropic({`,
    `  baseURL: '${anthropicBase}',`,
    `  apiKey: process.env.LLMPOD_API_KEY,`,
    `})`,
    ``,
    `const message = await client.messages.create({`,
    `  model: ${JSON.stringify(modelName)},`,
    `  max_tokens: ${params.maxTokens},`,
    ...(params.temperature !== 0 ? [`  temperature: ${params.temperature},`] : []),
    ...(systemPrompt ? [`  system: ${JSON.stringify(systemPrompt)},`] : []),
    `  messages: [`,
    `    { role: 'user', content: ${JSON.stringify(userContent)} },`,
    `  ],`,
    `})`,
    ``,
    `console.log(message.content)`,
  ].join('\n')

  const variants: PlaygroundCodeVariant[] = [
    { key: 'curl', label: 'cURL', lang: 'bash', endpoint: 'POST /v1/chat/completions', code: curlCode },
    { key: 'python', label: 'Python SDK', lang: 'python', endpoint: 'POST /v1/chat/completions', code: pythonLines },
    { key: 'json', label: 'JSON Payload', lang: 'json', endpoint: 'POST /v1/chat/completions', code: prettyJson(payload) },
    { key: 'nodejs', label: 'Node.js SDK', lang: 'js', endpoint: 'POST /v1/chat/completions', code: nodeLines },
    { key: 'fetch', label: 'Fetch HTTP', lang: 'js', endpoint: 'POST /v1/chat/completions', code: fetchCode },
    {
      key: 'anthropic',
      label: 'Anthropic SDK',
      lang: 'js',
      endpoint: 'POST /v1/messages',
      code: anthropicCode,
    },
  ]

  return {
    mode: 'chat',
    endpoint: variants[0].endpoint,
    code: variants[0].code,
    variants,
  }
}

/** 生成图像工坊的多语言调用代码(cURL / Python / Node.js / Fetch)。 */
export function buildImageCodeSnapshot(
  params: PlaygroundImageParams,
  inputPrompt: string,
  baseUrl?: string,
): PlaygroundCodeSnapshot {
  const base = normalizeBaseUrl(baseUrl)
  const modelName = params.model || 'your-image-model'
  const promptText = inputPrompt.trim() || PLAYGROUND_IMAGE_PRESETS[0].prompt
  const isEdit = params.subMode === 'i2i'
  const path = isEdit ? '/images/edits' : '/images/generations'
  const endpoint = `POST /v1${path}`
  const parsedSeed = params.seed.trim() ? Number(params.seed.trim()) : undefined
  const validSeed = parsedSeed !== undefined && Number.isFinite(parsedSeed) ? parsedSeed : undefined
  const negative = params.negativePrompt.trim()
  const stream = params.stream === true
  const partialImages = Math.max(0, Math.min(3, Math.trunc(params.partialImages ?? 2)))
  const references =
    Array.isArray(params.referenceImages) && params.referenceImages.length > 0
      ? params.referenceImages
      : params.referenceImage
        ? [params.referenceImage]
        : []
  const referenceCount = isEdit ? Math.max(1, references.length) : 0
  const multiImage = referenceCount > 1
  const imageField = multiImage ? 'image[]' : 'image'
  const referenceFiles = Array.from({ length: referenceCount }, (_, idx) =>
    referenceCount > 1 ? `reference-${idx + 1}.png` : 'reference.png',
  )
  const hasMask = isEdit && Boolean(params.maskImage)

  const jsonPayload: Record<string, unknown> = {
    model: modelName,
    ...(isEdit
      ? multiImage
        ? { 'image[]': referenceFiles.map((name) => `<binary: ${name}>`) }
        : { image: `<binary: ${referenceFiles[0]}>` }
      : {}),
    ...(hasMask ? { mask: '<binary: mask.png>' } : {}),
    prompt: promptText,
    size: params.size,
    n: params.count,
    quality: params.quality,
    ...(stream ? { stream: true, partial_images: partialImages } : {}),
    ...(isEdit ? { strength: params.strength } : {}),
    ...(validSeed !== undefined ? { seed: validSeed } : {}),
    ...(negative ? { negative_prompt: negative } : {}),
    ...(!isEdit && params.guidanceScale > 0 ? { guidance_scale: params.guidanceScale } : {}),
  }

  const curlFormParts = [
    `  -F "model=${modelName}"`,
    ...referenceFiles.map((name) => `  -F "${imageField}=@${name}"`),
    ...(hasMask ? [`  -F "mask=@mask.png"`] : []),
    `  -F 'prompt=${escapeBashSingleQuote(promptText)}'`,
    `  -F "size=${params.size}"`,
    `  -F "n=${params.count}"`,
    `  -F "quality=${params.quality}"`,
    ...(stream ? [`  -F "stream=true"`, `  -F "partial_images=${partialImages}"`] : []),
    `  -F "strength=${params.strength}"`,
    ...(validSeed !== undefined ? [`  -F "seed=${validSeed}"`] : []),
    ...(negative ? [`  -F 'negative_prompt=${escapeBashSingleQuote(negative)}'`] : []),
  ]

  const curlCode = isEdit
    ? [
        `curl -X POST "${base}${path}" \\`,
        `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
        ...curlFormParts.map((line, idx) =>
          idx < curlFormParts.length - 1 ? `${line} \\` : line,
        ),
      ].join('\n')
    : [
        `curl -X POST "${base}${path}" \\`,
        `  -H "Content-Type: application/json" \\`,
        `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
        `  -d '${escapeBashSingleQuote(prettyJson(jsonPayload))}'`,
      ].join('\n')

  const pythonCode = [
    `import os`,
    `from openai import OpenAI`,
    ``,
    `client = OpenAI(`,
    `    base_url="${base}",`,
    `    api_key=os.environ["LLMPOD_API_KEY"],`,
    `)`,
    ``,
    ...(isEdit
      ? [
          `with open("reference.png", "rb") as image_file:`,
          `    response = client.images.edit(`,
          `        model=${JSON.stringify(modelName)},`,
          `        image=image_file,`,
          ...(hasMask ? [`        mask=open("mask.png", "rb"),`] : []),
          `        prompt=${JSON.stringify(promptText)},`,
          `        size=${JSON.stringify(params.size)},  # ${params.aspectRatio}`,
          `        n=${params.count},`,
          `        quality=${JSON.stringify(params.quality)},`,
          `        extra_body={`,
          `            "strength": ${params.strength},`,
          ...(stream
            ? [`            "stream": True,`, `            "partial_images": ${partialImages},`]
            : []),
          ...(validSeed !== undefined ? [`            "seed": ${validSeed},`] : []),
          ...(negative ? [`            "negative_prompt": ${JSON.stringify(negative)},`] : []),
          `        },`,
          `    )`,
        ]
      : [
          `response = client.images.generate(`,
          `    model=${JSON.stringify(modelName)},`,
          `    prompt=${JSON.stringify(promptText)},`,
          `    size=${JSON.stringify(params.size)},  # ${params.aspectRatio}`,
          `    n=${params.count},`,
          `    quality=${JSON.stringify(params.quality)},`,
          ...(validSeed !== undefined || negative || params.guidanceScale > 0 || stream
            ? [
                `    extra_body={`,
                ...(params.guidanceScale > 0
                  ? [`        "guidance_scale": ${params.guidanceScale},`]
                  : []),
                ...(stream
                  ? [`        "stream": True,`, `        "partial_images": ${partialImages},`]
                  : []),
                ...(validSeed !== undefined ? [`        "seed": ${validSeed},`] : []),
                ...(negative ? [`        "negative_prompt": ${JSON.stringify(negative)},`] : []),
                `    },`,
              ]
            : []),
          `)`,
        ]),
    ``,
    `for item in response.data:`,
    `    print(item.url or f"data:image/png;base64,{item.b64_json[:32]}...")`,
  ].join('\n')

  const nodeCode = [
    ...(isEdit ? [`import fs from 'node:fs'`] : []),
    `import OpenAI from 'openai'`,
    ``,
    `const client = new OpenAI({`,
    `  baseURL: '${base}',`,
    `  apiKey: process.env.LLMPOD_API_KEY,`,
    `})`,
    ``,
    `const response = await client.images.${isEdit ? 'edit' : 'generate'}({`,
    `  model: ${JSON.stringify(modelName)},`,
    ...(isEdit ? [`  image: fs.createReadStream('reference.png'),`] : []),
    ...(hasMask ? [`  mask: fs.createReadStream('mask.png'),`] : []),
    `  prompt: ${JSON.stringify(promptText)},`,
    `  size: ${JSON.stringify(params.size)}, // ${params.aspectRatio}`,
    `  n: ${params.count},`,
    `  quality: ${JSON.stringify(params.quality)},`,
    ...(stream ? [`  stream: true,`, `  partial_images: ${partialImages},`] : []),
    ...(isEdit ? [`  strength: ${params.strength},`] : []),
    ...(validSeed !== undefined ? [`  seed: ${validSeed},`] : []),
    ...(negative ? [`  negative_prompt: ${JSON.stringify(negative)},`] : []),
    `})`,
    ``,
    `console.log(response.data)`,
  ].join('\n')

  const fetchCode = isEdit
    ? [
        `const form = new FormData()`,
        `form.append('model', ${JSON.stringify(modelName)})`,
        ...(multiImage
          ? referenceFiles.map(
              (_, idx) => `form.append('image[]', referenceFiles[${idx}]) // File / Blob`,
            )
          : [`form.append('image', referenceFile) // File / Blob`]),
        ...(hasMask ? [`form.append('mask', maskFile) // 可选遮罩图 File / Blob`] : []),
        `form.append('prompt', ${JSON.stringify(promptText)})`,
        `form.append('size', ${JSON.stringify(params.size)})`,
        `form.append('n', '${params.count}')`,
        `form.append('quality', ${JSON.stringify(params.quality)})`,
        ...(stream
          ? [`form.append('stream', 'true')`, `form.append('partial_images', '${partialImages}')`]
          : []),
        `form.append('strength', '${params.strength}')`,
        ``,
        `const res = await fetch('${base}${path}', {`,
        `  method: 'POST',`,
        `  headers: { Authorization: \`Bearer \${process.env.LLMPOD_API_KEY}\` },`,
        `  body: form,`,
        `})`,
        `const data = await res.json()`,
        `console.log(data.data)`,
      ].join('\n')
    : [
        `const res = await fetch('${base}${path}', {`,
        `  method: 'POST',`,
        `  headers: {`,
        `    'Content-Type': 'application/json',`,
        `    Authorization: \`Bearer \${process.env.LLMPOD_API_KEY}\`,`,
        `  },`,
        `  body: JSON.stringify(${prettyJson(jsonPayload).replace(/\n/g, '\n  ')}),`,
        `})`,
        ``,
        `const data = await res.json()`,
        `console.log(data.data)`,
      ].join('\n')

  const variants: PlaygroundCodeVariant[] = [
    { key: 'curl', label: 'cURL', lang: 'bash', endpoint, code: curlCode },
    { key: 'python', label: 'Python SDK', lang: 'python', endpoint, code: pythonCode },
    { key: 'json', label: 'JSON Payload', lang: 'json', endpoint, code: prettyJson(jsonPayload) },
    { key: 'nodejs', label: 'Node.js SDK', lang: 'js', endpoint, code: nodeCode },
    { key: 'fetch', label: 'Fetch HTTP', lang: 'js', endpoint, code: fetchCode },
  ]

  return {
    mode: 'image',
    endpoint,
    code: variants[0].code,
    variants,
  }
}

/** 生成视频工坊的多语言调用代码(cURL / Python / Node.js / Fetch,含异步轮询步骤)。 */
export function buildVideoCodeSnapshot(
  params: PlaygroundVideoParams,
  inputPrompt: string,
  baseUrl?: string,
): PlaygroundCodeSnapshot {
  const base = normalizeBaseUrl(baseUrl)
  const modelName = params.model || 'your-video-model'
  const promptText = inputPrompt.trim() || PLAYGROUND_VIDEO_PRESETS[0].prompt
  const isI2v = params.subMode === 'i2v'
  const endpoint = 'POST /v1/videos (异步轮询)'
  const parsedSeed = params.seed.trim() ? Number(params.seed.trim()) : undefined
  const validSeed = parsedSeed !== undefined && Number.isFinite(parsedSeed) ? parsedSeed : undefined
  const negative = params.negativePrompt.trim()

  const payload: Record<string, unknown> = {
    model: modelName,
    prompt: promptText,
    seconds: String(params.duration),
    size: params.size,
    resolution: params.resolution,
    aspect_ratio: params.aspectRatio,
    generate_audio: params.generateAudio,
    motion_level: params.motionLevel,
    ...(params.cameraMotion !== 'auto' ? { camera_motion: params.cameraMotion } : {}),
    ...(validSeed !== undefined ? { seed: validSeed } : {}),
    ...(negative ? { negative_prompt: negative } : {}),
    ...(isI2v ? { input_reference: { image_url: 'https://example.com/first-frame.png' } } : {}),
  }

  const curlCode = [
    `# 1. 提交异步视频生成任务`,
    `curl -X POST "${base}/videos" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
    `  -d '${escapeBashSingleQuote(prettyJson(payload))}'`,
    ``,
    `# 2. 轮询任务状态(将 <VIDEO_ID> 替换为上一步返回的 id)`,
    `curl "${base}/videos/<VIDEO_ID>" \\`,
    `  -H "Authorization: Bearer $LLMPOD_API_KEY"`,
    ``,
    `# 3. 完成后下载视频文件`,
    `curl -L "${base}/videos/<VIDEO_ID>/content" \\`,
    `  -H "Authorization: Bearer $LLMPOD_API_KEY" -o output.mp4`,
  ].join('\n')

  const pythonExtraBody: string[] = [
    `        "resolution": ${JSON.stringify(params.resolution)},`,
    `        "aspect_ratio": ${JSON.stringify(params.aspectRatio)},`,
    `        "generate_audio": ${params.generateAudio ? 'True' : 'False'},`,
    `        "motion_level": ${params.motionLevel},`,
    ...(params.cameraMotion !== 'auto'
      ? [`        "camera_motion": ${JSON.stringify(params.cameraMotion)},`]
      : []),
    ...(validSeed !== undefined ? [`        "seed": ${validSeed},`] : []),
    ...(negative ? [`        "negative_prompt": ${JSON.stringify(negative)},`] : []),
  ]

  const pythonCode = [
    `import os`,
    `import time`,
    `from openai import OpenAI`,
    ``,
    `client = OpenAI(`,
    `    base_url="${base}",`,
    `    api_key=os.environ["LLMPOD_API_KEY"],`,
    `)`,
    ``,
    `# 1. 提交异步视频生成任务`,
    `job = client.videos.create(`,
    `    model=${JSON.stringify(modelName)},`,
    `    prompt=${JSON.stringify(promptText)},`,
    `    seconds="${params.duration}",`,
    `    size=${JSON.stringify(params.size)},  # ${params.aspectRatio} · ${params.resolution}`,
    ...(isI2v ? [`    input_reference=open("first-frame.png", "rb"),`] : []),
    `    extra_body={`,
    ...pythonExtraBody,
    `    },`,
    `)`,
    ``,
    `# 2. 轮询状态直到完成`,
    `while job.status in ("queued", "in_progress"):`,
    `    time.sleep(2.5)`,
    `    job = client.videos.retrieve(job.id)`,
    `    print(f"{job.status}: {job.progress}%")`,
    ``,
    `# 3. 保存 MP4 视频`,
    `content = client.videos.download_content(job.id)`,
    `content.write_to_file("output.mp4")`,
  ].join('\n')

  const nodeCode = [
    ...(isI2v ? [`import fs from 'node:fs'`] : []),
    `import OpenAI from 'openai'`,
    ``,
    `const client = new OpenAI({`,
    `  baseURL: '${base}',`,
    `  apiKey: process.env.LLMPOD_API_KEY,`,
    `})`,
    ``,
    `// 1. 提交异步视频生成任务`,
    `let job = await client.videos.create({`,
    `  model: ${JSON.stringify(modelName)},`,
    `  prompt: ${JSON.stringify(promptText)},`,
    `  seconds: '${params.duration}',`,
    `  size: ${JSON.stringify(params.size)}, // ${params.aspectRatio} · ${params.resolution}`,
    `  resolution: ${JSON.stringify(params.resolution)},`,
    `  aspect_ratio: ${JSON.stringify(params.aspectRatio)},`,
    `  generate_audio: ${params.generateAudio},`,
    `  motion_level: ${params.motionLevel},`,
    ...(params.cameraMotion !== 'auto'
      ? [`  camera_motion: ${JSON.stringify(params.cameraMotion)},`]
      : []),
    ...(validSeed !== undefined ? [`  seed: ${validSeed},`] : []),
    ...(negative ? [`  negative_prompt: ${JSON.stringify(negative)},`] : []),
    ...(isI2v ? [`  input_reference: fs.createReadStream('first-frame.png'),`] : []),
    `})`,
    ``,
    `// 2. 轮询状态直到完成`,
    `while (job.status === 'queued' || job.status === 'in_progress') {`,
    `  await new Promise((resolve) => setTimeout(resolve, 2500))`,
    `  job = await client.videos.retrieve(job.id)`,
    `}`,
    ``,
    `// 3. 获取渲染完成的视频流`,
    `const response = await client.videos.downloadContent(job.id)`,
    `console.log('Video ready:', response.status)`,
  ].join('\n')

  const fetchCode = [
    `const headers = {`,
    `  'Content-Type': 'application/json',`,
    `  Authorization: \`Bearer \${process.env.LLMPOD_API_KEY}\`,`,
    `}`,
    ``,
    `// 1. 提交异步任务`,
    `let job = await fetch('${base}/videos', {`,
    `  method: 'POST',`,
    `  headers,`,
    `  body: JSON.stringify(${prettyJson(payload).replace(/\n/g, '\n  ')}),`,
    `}).then((r) => r.json())`,
    ``,
    `// 2. 轮询进度直到完成`,
    `while (job.status === 'queued' || job.status === 'in_progress') {`,
    `  await new Promise((resolve) => setTimeout(resolve, 2500))`,
    `  job = await fetch(\`${base}/videos/\${job.id}\`, { headers }).then((r) => r.json())`,
    `}`,
    ``,
    `console.log('Done:', job)`,
  ].join('\n')

  const variants: PlaygroundCodeVariant[] = [
    { key: 'curl', label: 'cURL', lang: 'bash', endpoint, code: curlCode },
    { key: 'python', label: 'Python SDK', lang: 'python', endpoint, code: pythonCode },
    { key: 'json', label: 'JSON Payload', lang: 'json', endpoint, code: prettyJson(payload) },
    { key: 'nodejs', label: 'Node.js SDK', lang: 'js', endpoint, code: nodeCode },
    { key: 'fetch', label: 'Fetch HTTP', lang: 'js', endpoint, code: fetchCode },
  ]

  return {
    mode: 'video',
    endpoint,
    code: variants[0].code,
    variants,
  }
}


function toPythonLiteral(value: unknown, level = 0): string {
  const pad = '  '.repeat(level)
  const childPad = '  '.repeat(level + 1)
  if (value === null || value === undefined) return 'None'
  if (typeof value === 'string') return JSON.stringify(value)
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : '0'
  if (typeof value === 'boolean') return value ? 'True' : 'False'
  if (Array.isArray(value)) {
    if (value.length === 0) return '[]'
    return `[\n${value
      .map((item) => `${childPad}${toPythonLiteral(item, level + 1)},`)
      .join('\n')}\n${pad}]`
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>)
    if (entries.length === 0) return '{}'
    return `{\n${entries
      .map(([key, item]) => `${childPad}${JSON.stringify(key)}: ${toPythonLiteral(item, level + 1)},`)
      .join('\n')}\n${pad}}`
  }
  return 'None'
}

/** 生成语音调试工坊的多语言调用代码(覆盖语音识别 / 语音合成 / 音色上传)。 */
export function buildAudioCodeSnapshot(
  ctx: PlaygroundAudioCodeContext,
  baseUrl?: string,
): PlaygroundCodeSnapshot {
  const base = normalizeBaseUrl(baseUrl)

  // 1. 语音识别 / 翻译 (ASR)
  if (ctx.subMode === 'asr') {
    const p = ctx.asr
    const modelName = p.model || 'your-stt-model'
    const fileName = ctx.asrFileName?.trim() || 'sample.wav'
    const isTranslate = p.task === 'translate'
    const path = isTranslate ? '/audio/translations' : '/audio/transcriptions'
    const endpoint = `POST /v1${path}`
    const lang = !isTranslate && p.language && p.language !== 'auto' ? p.language : undefined
    const promptText = p.prompt.trim()
    const withTimestamps =
      !isTranslate && p.responseFormat === 'verbose_json' && p.timestamps

    const payload: Record<string, unknown> = {
      model: modelName,
      file: `<binary: ${fileName}>`,
      response_format: p.responseFormat,
      ...(lang ? { language: lang } : {}),
      ...(p.temperature > 0 ? { temperature: p.temperature } : {}),
      ...(promptText ? { prompt: promptText } : {}),
      ...(p.stream ? { stream: true } : {}),
      ...(withTimestamps ? { timestamp_granularities: ['segment'] } : {}),
    }

    const curlParts = [
      `  -F "model=${modelName}"`,
      `  -F "file=@${fileName}"`,
      `  -F "response_format=${p.responseFormat}"`,
      ...(lang ? [`  -F "language=${lang}"`] : []),
      ...(p.temperature > 0 ? [`  -F "temperature=${p.temperature}"`] : []),
      ...(promptText ? [`  -F 'prompt=${escapeBashSingleQuote(promptText)}'`] : []),
      ...(p.stream ? [`  -F "stream=true"`] : []),
      ...(withTimestamps ? [`  -F "timestamp_granularities[]=segment"`] : []),
    ]
    const curlCode = [
      `curl -X POST "${base}${path}" \\`,
      `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
      ...curlParts.map((line, idx) => (idx < curlParts.length - 1 ? `${line} \\` : line)),
    ].join('\n')

    const pythonMethod = isTranslate ? 'translations' : 'transcriptions'
    const pythonCode = [
      `import os`,
      `from openai import OpenAI`,
      ``,
      `client = OpenAI(`,
      `    base_url="${base}",`,
      `    api_key=os.environ["LLMPOD_API_KEY"],`,
      `)`,
      ``,
      `with open(${JSON.stringify(fileName)}, "rb") as audio_file:`,
      `    transcript = client.audio.${pythonMethod}.create(`,
      `        model=${JSON.stringify(modelName)},`,
      `        file=audio_file,`,
      `        response_format=${JSON.stringify(p.responseFormat)},`,
      ...(lang ? [`        language=${JSON.stringify(lang)},`] : []),
      ...(p.temperature > 0 ? [`        temperature=${p.temperature},`] : []),
      ...(promptText ? [`        prompt=${JSON.stringify(promptText)},`] : []),
      ...(p.stream ? [`        stream=True,`] : []),
      ...(withTimestamps ? [`        timestamp_granularities=["segment"],`] : []),
      `    )`,
      ``,
      ...(p.stream
        ? [
            `for event in transcript:`,
            `    print(event)`,
          ]
        : [`print(transcript.text if hasattr(transcript, "text") else transcript)`]),
    ].join('\n')

    const nodeCode = [
      `import fs from 'node:fs'`,
      `import OpenAI from 'openai'`,
      ``,
      `const client = new OpenAI({`,
      `  baseURL: '${base}',`,
      `  apiKey: process.env.LLMPOD_API_KEY,`,
      `})`,
      ``,
      `const transcript = await client.audio.${pythonMethod}.create({`,
      `  model: ${JSON.stringify(modelName)},`,
      `  file: fs.createReadStream(${JSON.stringify(fileName)}),`,
      `  response_format: ${JSON.stringify(p.responseFormat)},`,
      ...(lang ? [`  language: ${JSON.stringify(lang)},`] : []),
      ...(p.temperature > 0 ? [`  temperature: ${p.temperature},`] : []),
      ...(promptText ? [`  prompt: ${JSON.stringify(promptText)},`] : []),
      ...(p.stream ? [`  stream: true,`] : []),
      ...(withTimestamps ? [`  timestamp_granularities: ['segment'],`] : []),
      `})`,
      ``,
      ...(p.stream
        ? [
            `for await (const event of transcript) {`,
            `  console.log(event)`,
            `}`,
          ]
        : [`console.log(transcript)`]),
    ].join('\n')

    const fetchCode = [
      `const form = new FormData()`,
      `form.append('model', ${JSON.stringify(modelName)})`,
      `form.append('file', audioFile) // File / Blob`,
      `form.append('response_format', ${JSON.stringify(p.responseFormat)})`,
      ...(lang ? [`form.append('language', ${JSON.stringify(lang)})`] : []),
      ...(p.temperature > 0 ? [`form.append('temperature', '${p.temperature}')`] : []),
      ...(promptText ? [`form.append('prompt', ${JSON.stringify(promptText)})`] : []),
      ...(p.stream ? [`form.append('stream', 'true')`] : []),
      ...(withTimestamps ? [`form.append('timestamp_granularities[]', 'segment')`] : []),
      ``,
      `const res = await fetch('${base}${path}', {`,
      `  method: 'POST',`,
      `  headers: { Authorization: \`Bearer \${process.env.LLMPOD_API_KEY}\` },`,
      `  body: form,`,
      `})`,
      ...(p.stream
        ? [`// 流式响应为 text/event-stream,逐帧读取 res.body 并解析 data:`]
        : [`console.log(await res.json())`]),
    ].join('\n')

    const variants: PlaygroundCodeVariant[] = [
      { key: 'curl', label: 'cURL', lang: 'bash', endpoint, code: curlCode },
      { key: 'python', label: 'Python SDK', lang: 'python', endpoint, code: pythonCode },
      { key: 'json', label: 'JSON Payload', lang: 'json', endpoint, code: prettyJson(payload) },
      { key: 'nodejs', label: 'Node.js SDK', lang: 'js', endpoint, code: nodeCode },
      { key: 'fetch', label: 'Fetch HTTP', lang: 'js', endpoint, code: fetchCode },
    ]
    return { mode: 'audio', endpoint, code: variants[0].code, variants }
  }

  // 2. 语音合成 (TTS):请求体由 buildTtsRequestPayload 统一生成,与实际发送 100% 同源
  if (ctx.subMode === 'tts') {
    const p = ctx.tts
    const inputText = ctx.ttsInput.trim() || PLAYGROUND_TTS_PRESETS[0].input
    const streamFormat = p.streamFormat ?? 'none'
    const effectiveFormat = resolveEffectiveTtsFormat(p.responseFormat, streamFormat)
    const outputExt = streamFormat === 'sse' ? 'sse' : effectiveFormat
    const endpoint = 'POST /v1/audio/speech'
    // 空值时使用稳定占位符生成可运行示例;用户真实输入保持 100% 原样
    const effectiveParams = {
      ...p,
      model: p.model.trim() || 'your-tts-model',
    }
    if (effectiveParams.synthesisMode === 'voice-design') {
      if (!effectiveParams.voiceDesignInstructions.trim()) {
        effectiveParams.voiceDesignInstructions =
          PLAYGROUND_VOICE_DESIGN_PRESETS[0].voiceDescription
      }
    } else if (effectiveParams.synthesisMode === 'base') {
      if (effectiveParams.refAudioSource === 'url' && !effectiveParams.refAudioUrl.trim()) {
        effectiveParams.refAudioUrl = 'https://example.com/reference.wav'
      }
    } else if (!effectiveParams.voice.trim()) {
      effectiveParams.voice = '<VOICE_ID>'
    }
    const isLocalRef =
      effectiveParams.synthesisMode === 'base' && effectiveParams.refAudioSource === 'local'
    const localRefFileName = effectiveParams.refAudioLocalName.trim() || 'reference.wav'
    const localRefMime = inferAudioMimeFromName(localRefFileName)
    const localPlaceholder = `data:${localRefMime};base64,<BASE64_AUDIO>`
    const payload = buildTtsRequestPayload(effectiveParams, inputText, {
      ...(isLocalRef ? { refAudioValue: localPlaceholder } : {}),
    })
    const jsDataExpr = '`' + `data:${localRefMime};base64,` + '${audioB64}`'
    const pythonDataExpr = 'f"data:' + localRefMime + ';base64,{audio_b64}"'

    const prettyJsPayload = (): string => {
      const json = prettyJson(payload)
      if (!isLocalRef) return json
      return json.replace(JSON.stringify(localPlaceholder), jsDataExpr)
    }

    const curlCode = isLocalRef
      ? [
          `# 读取本地参考音频并 Base64 编码为 Data URI`,
          `AUDIO_B64=$(base64 -w 0 ${JSON.stringify(localRefFileName)})`,
          `PAYLOAD=$(cat <<'JSON'`,
          prettyJson({
            ...payload,
            ref_audio: `data:${localRefMime};base64,__AUDIO_B64__`,
          }),
          `JSON`,
          `)`,
          'PAYLOAD=${PAYLOAD/__AUDIO_B64__/$AUDIO_B64}',
          ``,
          `curl ${streamFormat === 'sse' ? '-N ' : ''}-X POST "${base}/audio/speech" \\`,
          `  -H "Content-Type: application/json" \\`,
          `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
          `  -d "$PAYLOAD" \\`,
          `  --output speech.${outputExt}`,
        ].join('\n')
      : [
          `curl ${streamFormat === 'sse' ? '-N ' : ''}-X POST "${base}/audio/speech" \\`,
          `  -H "Content-Type: application/json" \\`,
          `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
          `  -d '${escapeBashSingleQuote(prettyJson(payload))}' \\`,
          `  --output speech.${outputExt}`,
        ].join('\n')

    const useRequestsPython = !('voice' in payload)
    let pythonCode: string
    if (useRequestsPython) {
      // VoiceDesign / Base 请求体不含必填 voice,使用 requests 直发 JSON,避免 OpenAI SDK 校验报 TypeError
      const pythonPayloadObject: Record<string, unknown> = { ...payload }
      if (isLocalRef) pythonPayloadObject.ref_audio = '__AUDIO_DATA_URI__'
      let pythonPayloadLiteral = toPythonLiteral(pythonPayloadObject)
      if (isLocalRef) {
        pythonPayloadLiteral = pythonPayloadLiteral.replace(
          JSON.stringify('__AUDIO_DATA_URI__'),
          pythonDataExpr,
        )
      }
      pythonCode = [
        ...(isLocalRef ? [`import base64`] : []),
        `import os`,
        `from pathlib import Path`,
        `import requests`,
        ``,
        ...(isLocalRef
          ? [
              `with open(${JSON.stringify(localRefFileName)}, "rb") as audio_file:`,
              `    audio_b64 = base64.b64encode(audio_file.read()).decode("utf-8")`,
              ``,
            ]
          : []),
        `payload = ${pythonPayloadLiteral}`,
        ``,
        `headers = {`,
        `    "Content-Type": "application/json",`,
        `    "Authorization": f"Bearer {os.environ['LLMPOD_API_KEY']}",`,
        `}`,
        `res = requests.post(`,
        `    "${base}/audio/speech",`,
        `    headers=headers,`,
        `    json=payload,`,
        `    timeout=60,`,
        `)`,
        `res.raise_for_status()`,
        `Path(${JSON.stringify(`speech.${outputExt}`)}).write_bytes(res.content)`,
      ].join('\n')
    } else {
      const pythonCoreKeys = ['model', 'input', 'voice', 'response_format', 'speed', 'instructions']
      const pythonExtraEntries = Object.entries(payload).filter(
        ([key]) => !pythonCoreKeys.includes(key),
      )
      const pythonExtraObject: Record<string, unknown> = Object.fromEntries(
        pythonExtraEntries.map(([key, value]) => [
          key,
          isLocalRef && key === 'ref_audio' ? '__AUDIO_DATA_URI__' : value,
        ]),
      )
      let pythonExtraLiteral =
        pythonExtraEntries.length > 0 ? toPythonLiteral(pythonExtraObject, 1) : ''
      if (isLocalRef) {
        pythonExtraLiteral = pythonExtraLiteral.replace(
          JSON.stringify('__AUDIO_DATA_URI__'),
          pythonDataExpr,
        )
      }
      const pythonLines = [
        ...(isLocalRef ? [`import base64`] : []),
        `import os`,
        `from openai import OpenAI`,
        ``,
        `client = OpenAI(`,
        `    base_url="${base}",`,
        `    api_key=os.environ["LLMPOD_API_KEY"],`,
        `)`,
        ``,
        ...(isLocalRef
          ? [
              `with open(${JSON.stringify(localRefFileName)}, "rb") as audio_file:`,
              `    audio_b64 = base64.b64encode(audio_file.read()).decode("utf-8")`,
              ``,
            ]
          : []),
        `with client.audio.speech.with_streaming_response.create(`,
        ...pythonCoreKeys
          .filter((key) => key in payload)
          .map((key) => `    ${key}=${toPythonLiteral(payload[key])},`),
        ...(pythonExtraEntries.length > 0 ? [`    extra_body=${pythonExtraLiteral},`] : []),
        `) as response:`,
        `    response.stream_to_file(${JSON.stringify(`speech.${outputExt}`)})`,
      ]
      pythonCode = pythonLines.join('\n')
    }

    const nodeEntryLines = Object.entries(payload).map(([key, value]) => {
      if (isLocalRef && key === 'ref_audio') return `  ref_audio: ${jsDataExpr},`
      return `  ${key}: ${JSON.stringify(value)},`
    })
    const nodeCode = [
      `import fs from 'node:fs'`,
      `import OpenAI from 'openai'`,
      ``,
      `const client = new OpenAI({`,
      `  baseURL: '${base}',`,
      `  apiKey: process.env.LLMPOD_API_KEY,`,
      `})`,
      ``,
      ...(isLocalRef
        ? [
            `const audioB64 = fs.readFileSync(${JSON.stringify(localRefFileName)}).toString('base64')`,
            ``,
          ]
        : []),
      `const audio = await client.audio.speech.create({`,
      ...nodeEntryLines,
      `})`,
      ``,
      `const buffer = Buffer.from(await audio.arrayBuffer())`,
      `await fs.promises.writeFile(${JSON.stringify(`speech.${outputExt}`)}, buffer)`,
    ].join('\n')

    const fetchStreamLines =
      streamFormat === 'sse'
        ? [
            `// SSE 事件流响应:逐帧读取 res.body,解析 speech.audio.delta(audio 字段为 base64 音频块)`,
            `// 也可将事件流保存为 speech.sse`,
            `const reader = res.body?.getReader()`,
            `const decoder = new TextDecoder()`,
            `while (reader) {`,
            `  const { done, value } = await reader.read()`,
            `  if (done) break`,
            `  console.log(decoder.decode(value, { stream: true }))`,
            `}`,
          ]
        : streamFormat === 'audio'
          ? [
              `// 音频流响应:逐块读取 res.body 并拼接保存为 speech.${outputExt}`,
              `const reader = res.body?.getReader()`,
              `const chunks = []`,
              `while (reader) {`,
              `  const { done, value } = await reader.read()`,
              `  if (done) break`,
              `  if (value) chunks.push(value)`,
              `}`,
            ]
          : [
              `const blob = await res.blob()`,
              `// 保存为 speech.${outputExt}`,
              `const audioUrl = URL.createObjectURL(blob)`,
            ]
    const fetchCode = [
      ...(isLocalRef
        ? [
            `import fs from 'node:fs'`,
            `const audioB64 = fs.readFileSync(${JSON.stringify(localRefFileName)}).toString('base64')`,
            ``,
          ]
        : []),
      `const res = await fetch('${base}/audio/speech', {`,
      `  method: 'POST',`,
      `  headers: {`,
      `    'Content-Type': 'application/json',`,
      `    Authorization: \`Bearer \${process.env.LLMPOD_API_KEY}\`,`,
      `  },`,
      `  body: JSON.stringify(${prettyJsPayload().replace(/\n/g, '\n  ')}),`,
      `})`,
      ``,
      ...fetchStreamLines,
    ].join('\n')

    const variants: PlaygroundCodeVariant[] = [
      { key: 'curl', label: 'cURL', lang: 'bash', endpoint, code: curlCode },
      { key: 'python', label: 'Python SDK', lang: 'python', endpoint, code: pythonCode },
      { key: 'json', label: 'JSON Payload', lang: 'json', endpoint, code: prettyJson(payload) },
      { key: 'nodejs', label: 'Node.js SDK', lang: 'js', endpoint, code: nodeCode },
      { key: 'fetch', label: 'Fetch HTTP', lang: 'js', endpoint, code: fetchCode },
    ]
    return { mode: 'audio', endpoint, code: variants[0].code, variants }
  }

  // 3. 音色上传 (voice-clone):单步 POST /v1/audio/voices multipart,不自动调用 /audio/speech
  {
    const p = ctx.voiceClone
    const modelName = p.model || 'your-tts-model'
    const refFile = p.referenceAudioName.trim() || 'reference.wav'
    const voiceName = p.voiceName.trim() ? normalizeVoiceUploadName(p.voiceName) : 'clone-voice'
    const refText = p.referenceText.trim()
    const endpoint = 'POST /v1/audio/voices'
    const payload: Record<string, unknown> = {
      model: modelName,
      name: voiceName,
      audio_sample: `<binary: ${refFile}>`,
      ...(refText ? { ref_text: refText } : {}),
    }

    const curlParts = [
      `  -F "model=${modelName}"`,
      `  -F "name=${voiceName}"`,
      `  -F "audio_sample=@${refFile}"`,
      ...(refText ? [`  -F 'ref_text=${escapeBashSingleQuote(refText)}'`] : []),
    ]
    const curlCode = [
      `curl -X POST "${base}/audio/voices" \\`,
      `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
      ...curlParts.map((line, idx) => (idx < curlParts.length - 1 ? `${line} \\` : line)),
    ].join('\n')

    const pythonCode = [
      `import os`,
      `import requests`,
      ``,
      `headers = {"Authorization": f"Bearer {os.environ['LLMPOD_API_KEY']}"}`,
      `with open(${JSON.stringify(refFile)}, "rb") as audio_file:`,
      `    res = requests.post(`,
      `        "${base}/audio/voices",`,
      `        headers=headers,`,
      `        files={"audio_sample": audio_file},`,
      `        data={`,
      `            "model": ${JSON.stringify(modelName)},`,
      `            "name": ${JSON.stringify(voiceName)},`,
      ...(refText ? [`            "ref_text": ${JSON.stringify(refText)},`] : []),
      `        },`,
      `        timeout=60,`,
      `    )`,
      `res.raise_for_status()`,
      `voice = res.json()  # {"id": "voice_...", "name": "..."}`,
    ].join('\n')

    const fetchCode = [
      `const form = new FormData()`,
      `form.append('model', ${JSON.stringify(modelName)})`,
      `form.append('name', ${JSON.stringify(voiceName)})`,
      `form.append('audio_sample', referenceAudioFile) // 3~15 秒清晰人声样本`,
      ...(refText ? [`form.append('ref_text', ${JSON.stringify(refText)})`] : []),
      ``,
      `const res = await fetch('${base}/audio/voices', {`,
      `  method: 'POST',`,
      `  headers: { Authorization: \`Bearer \${process.env.LLMPOD_API_KEY}\` },`,
      `  body: form,`,
      `})`,
      `const voice = await res.json() // {"id": "voice_...", "name": "..."}`,
    ].join('\n')

    const variants: PlaygroundCodeVariant[] = [
      { key: 'curl', label: 'cURL', lang: 'bash', endpoint, code: curlCode },
      { key: 'python', label: 'Python Requests', lang: 'python', endpoint, code: pythonCode },
      { key: 'json', label: 'JSON Payload', lang: 'json', endpoint, code: prettyJson(payload) },
      { key: 'fetch', label: 'Fetch HTTP', lang: 'js', endpoint, code: fetchCode },
    ]
    return { mode: 'audio', endpoint, code: variants[0].code, variants }
  }
}

/** 生成向量调试工坊的多语言调用代码(cURL / Python SDK / JSON Payload / Node.js SDK / Fetch HTTP)。 */
export function buildEmbeddingCodeSnapshot(
  rawPayload: Record<string, unknown>,
  baseUrl?: string,
  options: { isRawOverride?: boolean } = {},
): PlaygroundCodeSnapshot {
  const base = normalizeBaseUrl(baseUrl)
  const endpoint = 'POST /v1/embeddings'

  const payload: Record<string, unknown> = { ...rawPayload }
  if (!options.isRawOverride) {
    if (typeof payload.model !== 'string' || !payload.model.trim()) {
      payload.model = 'your-embedding-model'
    }
    const emptyInput =
      payload.input === undefined ||
      payload.input === '' ||
      (Array.isArray(payload.input) && payload.input.length === 0)
    if (emptyInput) {
      payload.input = '今天天气怎么样'
    }
  }

  const jsonBody = prettyJson(payload)
  const curlCode = [
    `curl -X POST "${base}/embeddings" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
    `  -d '${escapeBashSingleQuote(jsonBody)}'`,
  ].join('\n')

  const pythonCoreKeys = ['model', 'input', 'encoding_format', 'dimensions', 'user']
  const pythonCoreEntries = pythonCoreKeys.filter((key) => payload[key] !== undefined)
  const pythonExtraEntries = Object.entries(payload).filter(
    ([key, value]) => !pythonCoreKeys.includes(key) && value !== undefined,
  )
  const pythonExtraLiteral =
    pythonExtraEntries.length > 0
      ? toPythonLiteral(Object.fromEntries(pythonExtraEntries), 1)
      : ''

  const pythonCode = [
    `import os`,
    `from openai import OpenAI`,
    ``,
    `client = OpenAI(`,
    `    base_url="${base}",`,
    `    api_key=os.environ["LLMPOD_API_KEY"],`,
    `)`,
    ``,
    `response = client.embeddings.create(`,
    ...pythonCoreEntries.map((key) => `    ${key}=${toPythonLiteral(payload[key], 1)},`),
    ...(pythonExtraEntries.length > 0 ? [`    extra_body=${pythonExtraLiteral},`] : []),
    `)`,
    ``,
    `print(len(response.data[0].embedding))`,
  ].join('\n')

  const nodeCode = [
    `import OpenAI from 'openai'`,
    ``,
    `const client = new OpenAI({`,
    `  baseURL: '${base}',`,
    `  apiKey: process.env.LLMPOD_API_KEY,`,
    `})`,
    ``,
    `const response = await client.embeddings.create(${jsonBody})`,
    ``,
    `console.log(response.data[0]?.embedding)`,
  ].join('\n')

  const fetchCode = [
    `const res = await fetch('${base}/embeddings', {`,
    `  method: 'POST',`,
    `  headers: {`,
    `    'Content-Type': 'application/json',`,
    `    Authorization: \`Bearer \${process.env.LLMPOD_API_KEY}\`,`,
    `  },`,
    `  body: JSON.stringify(${jsonBody.replace(/\n/g, '\n  ')}),`,
    `})`,
    ``,
    `const data = await res.json()`,
    `console.log(data.data)`,
  ].join('\n')

  const variants: PlaygroundCodeVariant[] = [
    { key: 'curl', label: 'cURL', lang: 'bash', endpoint, code: curlCode },
    { key: 'python', label: 'Python SDK', lang: 'python', endpoint, code: pythonCode },
    { key: 'json', label: 'JSON Payload', lang: 'json', endpoint, code: jsonBody },
    { key: 'nodejs', label: 'Node.js SDK', lang: 'js', endpoint, code: nodeCode },
    { key: 'fetch', label: 'Fetch HTTP', lang: 'js', endpoint, code: fetchCode },
  ]

  return {
    mode: 'embedding',
    endpoint,
    code: variants[0].code,
    variants,
  }
}

/** 生成重排调试工坊的多语言调用代码(cURL / Python / JSON Payload / JavaScript Fetch)。 */
export function buildRerankCodeSnapshot(
  rawPayload: Record<string, unknown>,
  baseUrl?: string,
  options: { isRawOverride?: boolean } = {},
): PlaygroundCodeSnapshot {
  const base = normalizeBaseUrl(baseUrl)
  const endpoint = 'POST /v1/rerank'

  const payload: Record<string, unknown> = { ...rawPayload }
  if (!options.isRawOverride) {
    if (typeof payload.model !== 'string' || !payload.model.trim()) {
      payload.model = 'your-rerank-model'
    }
    if (typeof payload.query !== 'string' || !payload.query.trim()) {
      payload.query = PLAYGROUND_RERANK_EXAMPLE.query
    }
    if (!Array.isArray(payload.documents) || payload.documents.length === 0) {
      payload.documents = PLAYGROUND_RERANK_EXAMPLE.documents.split('\n')
    }
  }

  const jsonBody = prettyJson(payload)
  const curlCode = [
    `curl -X POST "${base}/rerank" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
    `  -d '${escapeBashSingleQuote(jsonBody)}'`,
  ].join('\n')

  const pythonCode = [
    `import os`,
    `import requests`,
    ``,
    `payload = ${toPythonLiteral(payload)}`,
    ``,
    `res = requests.post(`,
    `    "${base}/rerank",`,
    `    headers={`,
    `        "Content-Type": "application/json",`,
    `        "Authorization": f"Bearer {os.environ['LLMPOD_API_KEY']}",`,
    `    },`,
    `    json=payload,`,
    `    timeout=60,`,
    `)`,
    `res.raise_for_status()`,
    `for item in res.json()["results"]:`,
    `    print(item["index"], item["relevance_score"])`,
  ].join('\n')

  const fetchCode = [
    `const res = await fetch('${base}/rerank', {`,
    `  method: 'POST',`,
    `  headers: {`,
    `    'Content-Type': 'application/json',`,
    `    Authorization: \`Bearer \${process.env.LLMPOD_API_KEY}\`,`,
    `  },`,
    `  body: JSON.stringify(${jsonBody.replace(/\n/g, '\n  ')}),`,
    `})`,
    ``,
    `const data = await res.json()`,
    `console.log(data.results)`,
  ].join('\n')

  const variants: PlaygroundCodeVariant[] = [
    { key: 'curl', label: 'cURL', lang: 'bash', endpoint, code: curlCode },
    { key: 'python', label: 'Python', lang: 'python', endpoint, code: pythonCode },
    { key: 'json', label: 'JSON Payload', lang: 'json', endpoint, code: jsonBody },
    { key: 'fetch', label: 'JavaScript (Fetch)', lang: 'js', endpoint, code: fetchCode },
  ]

  return {
    mode: 'rerank',
    endpoint,
    code: variants[0].code,
    variants,
  }
}
