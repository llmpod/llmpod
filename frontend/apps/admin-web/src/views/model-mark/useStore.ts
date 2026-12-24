import { ref } from 'vue'
import type { Component } from 'vue'
import { CubeOutline } from '@vicons/ionicons5'
import { formatDecimal, modelBrandIcon } from '@repo/hooks'
import {
  listMarketModels,
  type ImagePriceTier,
  type ModelType,
  type RouteData,
  type RouteStatus,
} from '@/api/publish'
import { getProxyEndpoint } from '@/api/proxy-endpoint'
import { MODEL_TYPE_DEFAULT_ICONS } from './modelTypeIcons'

export type { ModelType, RouteData, RouteStatus }

/** 模型类别展示顺序(筛选胶囊按此顺序排列) */
export const MODEL_TYPE_ORDER: readonly ModelType[] = [
  'llm',
  'multimodal',
  'image',
  'tts',
  'stt',
  'embedding',
  'rerank',
]

/** 模型类别文案映射(卡片与详情抽屉共用) */
export const modelTypeMap: Record<ModelType, string> = {
  llm: '语言模型',
  multimodal: '多模态',
  embedding: '向量',
  rerank: '重排',
  image: '图像生成',
  stt: '语音识别',
  tts: '语音合成',
}

/** 路由状态文案与标签类型映射(管理员市场含已下架条目) */
export const routeStatusMap: Record<
  RouteStatus,
  { label: string; type: 'success' | 'default' }
> = {
  published: { label: '已发布', type: 'success' },
  unpublished: { label: '已下架', type: 'default' },
}

/** 创建来源文案 */
export const routeOriginMap: Record<RouteData['origin'], string> = {
  auto: '部署自动发布',
  manual: '手动创建',
}

/** Decimal 字符串去尾零展示("2.000000" → "2","0.0000005" → "0.0000005" 不进科学计数法);空值显示 — */
export { formatDecimal }

/** 模型图标色系语义(7 类模型各自独立色系,供样式类映射) */
export type ModelIconTone = 'brand' | ModelType | 'neutral'

/** 卡片/抽屉模型图标元数据 */
export interface ModelIconMeta {
  icon: Component
  tone: ModelIconTone
  isBrand: boolean
}

/** 模型卡片图标元数据:优先命中品牌 Logo,未命中按模型类别映射独立双层默认图标与专属色系 */
export function modelIconMetaOf(
  model: Pick<RouteData, 'name' | 'model_type'>,
): ModelIconMeta {
  const brand = modelBrandIcon(model.name)
  if (brand) {
    return { icon: brand, tone: 'brand', isBrand: true }
  }
  const fallback = MODEL_TYPE_DEFAULT_ICONS[model.model_type]
  if (fallback) {
    return { icon: fallback, tone: model.model_type, isBrand: false }
  }
  return { icon: CubeOutline, tone: 'neutral', isBrand: false }
}

/** 详情抽屉计费明细行 */
export interface ModelBillingRow {
  dimension: string
  price: string
  desc: string
}

/** 卡片单行定价摘要 */
export interface ModelPriceSummary {
  /** 主价格文本(免费 / ¥0.1 / 入 ¥2 · 出 ¥8) */
  text: string
  /** 单位文本(/ 张、/ 秒、/ 百万 tokens 等,免费为空) */
  unit: string
  /** 是否免费(未配置任何计费项) */
  isFree: boolean
  /** 悬停补充说明(为空时不挂 tooltip) */
  detail: string
}

/** 单档/多档图片定价卡片摘要：免费 / ¥x/张 / ¥x/张起 */
export function formatImagePriceSummary(tiers?: readonly ImagePriceTier[] | null): string {
  if (!tiers || tiers.length === 0) return '免费'
  const validTiers = tiers
    .map((tier) => ({ tier, price: Number(tier.price) }))
    .filter((item) => Number.isFinite(item.price))
  if (validTiers.length === 0) return '免费'
  const minTier = validTiers.reduce((min, current) =>
    current.price < min.price ? current : min,
  )
  const priceText = formatDecimal(String(minTier.tier.price))
  return tiers.length === 1 ? `¥${priceText}/张` : `¥${priceText}/张起`
}

/** 语音识别单价摘要：免费 / ¥x / 秒 */
export function formatSttPriceSummary(value?: string | null): string {
  if (value == null || String(value).trim() === '') return '免费'
  return `¥${formatDecimal(String(value))} / 秒`
}

/** 卡片统一单行定价摘要(未定价统一「免费」,保证卡片底栏高度对齐) */
export function priceSummaryOf(model: RouteData): ModelPriceSummary {
  if (model.model_type === 'image') {
    const tiers = model.image_tiers ?? []
    const validTiers = tiers
      .map((tier) => ({ tier, price: Number(tier.price) }))
      .filter((item) => Number.isFinite(item.price))
    if (validTiers.length === 0) {
      return { text: '免费', unit: '', isFree: true, detail: '' }
    }
    const minTier = validTiers.reduce((min, current) =>
      current.price < min.price ? current : min,
    )
    const priceText = formatDecimal(String(minTier.tier.price))
    const isMulti = validTiers.length > 1
    return {
      text: `¥${priceText}`,
      unit: isMulti ? '/ 张起' : '/ 张',
      isFree: false,
      detail: isMulti ? '按图片分辨率长边分档计费，点击卡片查看明细' : '',
    }
  }
  if (model.model_type === 'stt') {
    if (model.stt_price_per_second == null || String(model.stt_price_per_second).trim() === '') {
      return { text: '免费', unit: '', isFree: true, detail: '' }
    }
    return {
      text: `¥${formatDecimal(String(model.stt_price_per_second))}`,
      unit: '/ 秒',
      isFree: false,
      detail: '',
    }
  }
  if (model.model_type === 'embedding' || model.model_type === 'rerank') {
    if (model.input_price_per_mtok == null) {
      return { text: '免费', unit: '', isFree: true, detail: '' }
    }
    const price = formatDecimal(model.input_price_per_mtok)
    return {
      text: `¥${price}`,
      unit: '/ 百万 tokens',
      isFree: false,
      detail: `输入 ¥${price} / 百万 tokens`,
    }
  }
  const hasInput = model.input_price_per_mtok != null
  const hasOutput = model.output_price_per_mtok != null
  if (!hasInput && !hasOutput) {
    return { text: '免费', unit: '', isFree: true, detail: '' }
  }
  if (hasInput && hasOutput) {
    const inputText = formatDecimal(model.input_price_per_mtok)
    const outputText = formatDecimal(model.output_price_per_mtok)
    return {
      text: `入 ¥${inputText} · 出 ¥${outputText}`,
      unit: '/ 百万 tokens',
      isFree: false,
      detail: `输入 ¥${inputText} / 百万 tokens，输出 ¥${outputText} / 百万 tokens`,
    }
  }
  if (hasInput) {
    const inputText = formatDecimal(model.input_price_per_mtok)
    return {
      text: `入 ¥${inputText}`,
      unit: '/ 百万 tokens',
      isFree: false,
      detail: `输入 ¥${inputText} / 百万 tokens，输出免费`,
    }
  }
  const outputText = formatDecimal(model.output_price_per_mtok)
  return {
    text: `出 ¥${outputText}`,
    unit: '/ 百万 tokens',
    isFree: false,
    detail: `输入免费，输出 ¥${outputText} / 百万 tokens`,
  }
}

/** 按模型类型生成计费明细行（image 逐档、stt 按秒、tts/其他按 Token） */
export function billingRowsOf(model: RouteData): ModelBillingRow[] {
  if (model.model_type === 'image') {
    const tiers = [...(model.image_tiers ?? [])].sort((a, b) => {
      const ae = a.until_edge == null ? Number.POSITIVE_INFINITY : Number(a.until_edge)
      const be = b.until_edge == null ? Number.POSITIVE_INFINITY : Number(b.until_edge)
      return ae - be
    })
    if (tiers.length === 0) {
      return [{ dimension: '图片生成', price: '免费', desc: '未配置图片分档定价' }]
    }
    return tiers.map((tier, index) => {
      let dimension: string
      if (tier.until_edge != null) {
        dimension = `≤ ${tier.until_edge}px`
      } else {
        const prevEdge = tiers
          .slice(0, index)
          .reverse()
          .find((item) => item.until_edge != null)?.until_edge
        dimension = prevEdge != null ? `> ${prevEdge}px（不限）` : '全尺寸'
      }
      return {
        dimension,
        price: `¥${formatDecimal(String(tier.price))} / 张`,
        desc: tier.until_edge != null ? '按图片长边分档计费' : '超过上一档长边按兜底价计费',
      }
    })
  }
  if (model.model_type === 'stt') {
    return [
      {
        dimension: '语音识别时长',
        price: formatSttPriceSummary(model.stt_price_per_second),
        desc: '按识别音频时长计费',
      },
    ]
  }
  if (model.model_type === 'tts') {
    return [
      {
        dimension: '输入 Token',
        price:
          model.input_price_per_mtok == null
            ? '不计费'
            : `¥${formatDecimal(model.input_price_per_mtok)} / 百万 tokens`,
        desc: '语音合成输入文本 Token',
      },
      {
        dimension: '输出 Token',
        price:
          model.output_price_per_mtok == null
            ? '不计费'
            : `¥${formatDecimal(model.output_price_per_mtok)} / 百万 tokens`,
        desc: '语音合成生成音频 Token',
      },
    ]
  }
  return [
    {
      dimension: '输入(chat / embeddings / rerank)',
      price:
        model.input_price_per_mtok == null
          ? '不计费'
          : `¥${formatDecimal(model.input_price_per_mtok)} / 百万 tokens`,
      desc: 'embeddings 与 rerank 按输入价全量计费',
    },
    {
      dimension: '输出(仅生成类)',
      price:
        model.output_price_per_mtok == null
          ? '不计费'
          : `¥${formatDecimal(model.output_price_per_mtok)} / 百万 tokens`,
      desc: 'chat 补全输出 token',
    },
    {
      dimension: '缓存命中输入',
      price:
        model.cached_input_price_per_mtok == null
          ? '未配置,按输入全价计'
          : `¥${formatDecimal(model.cached_input_price_per_mtok)} / 百万 tokens`,
      desc: '命中前缀缓存的输入 token',
    },
  ]
}

/** 接入示例支持的代码语言 */
export type ApiGuideLang = 'curl' | 'python' | 'nodejs'

/** 单条协议/接口的 Base URL 与多语言接入示例 */
export interface ModelApiGuide {
  key: string
  protocol: 'openai' | 'anthropic'
  /** 下拉框右侧紧凑协议标签 */
  shortLabel: string
  /** 接入示例副标题（如 OpenAI Chat Completions） */
  title: string
  /** 接口路径（如 POST /v1/chat/completions） */
  endpoint: string
  /** 可直贴 SDK 的真实 Base URL（未加载完成时为空串） */
  baseUrl: string
  /** Base URL 展示文案（未加载完成时展示占位） */
  displayBaseUrl: string
  /** cURL / Python / Node.js 三种接入示例代码 */
  snippets: Record<ApiGuideLang, string>
}

/** bash 单引号字符串内部转义（将 ' 转为 '\''） */
function escapeBashSingleQuote(text: string): string {
  return text.replace(/'/g, "'\\''")
}

/** 按模型类型与网关基址生成可选协议的 Base URL 与多语言接入示例 */
export function buildModelApiGuides(
  model: Pick<RouteData, 'name' | 'model_type'> | null | undefined,
  baseUrl: string | null | undefined,
): ModelApiGuide[] {
  const trimmedBase = (baseUrl ?? '').trim().replace(/\/+$/, '')
  const codeOrigin = trimmedBase || 'https://your-gateway'
  const openaiSdkBase = `${codeOrigin}/v1`
  const anthropicSdkBase = codeOrigin
  const realOpenaiBase = trimmedBase ? `${trimmedBase}/v1` : ''
  const realAnthropicBase = trimmedBase || ''
  const displayOpenaiBase = realOpenaiBase || '接入地址加载中…'
  const displayAnthropicBase = realAnthropicBase || '接入地址加载中…'

  const modelName = model?.name?.trim() || 'your-model'
  const modelJson = JSON.stringify(modelName)
  const modelType = model?.model_type

  if (modelType === 'image') {
    const genUrl = escapeBashSingleQuote(`${openaiSdkBase}/images/generations`)
    const editUrl = escapeBashSingleQuote(`${openaiSdkBase}/images/edits`)
    const genBody = escapeBashSingleQuote(
      `{\n    "model": ${modelJson},\n    "prompt": "一只戴着宇航员头盔的橘猫，赛博朋克霓虹风格",\n    "size": "1024x1024"\n  }`,
    )
    return [
      {
        key: 'images-generations',
        protocol: 'openai',
        shortLabel: 'Images',
        title: 'OpenAI Images Generations',
        endpoint: 'POST /v1/images/generations',
        baseUrl: realOpenaiBase,
        displayBaseUrl: displayOpenaiBase,
        snippets: {
          curl: [
            `curl '${genUrl}' \\`,
            `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
            `  -H "Content-Type: application/json" \\`,
            `  -d '${genBody}'`,
          ].join('\n'),
          python: [
            `import os`,
            `from openai import OpenAI`,
            ``,
            `client = OpenAI(`,
            `    base_url=${JSON.stringify(openaiSdkBase)},`,
            `    api_key=os.environ.get("LLMPOD_API_KEY"),`,
            `)`,
            ``,
            `response = client.images.generate(`,
            `    model=${modelJson},`,
            `    prompt="一只戴着宇航员头盔的橘猫，赛博朋克霓虹风格",`,
            `    size="1024x1024",`,
            `)`,
            `print(response.data[0])`,
          ].join('\n'),
          nodejs: [
            `import OpenAI from 'openai'`,
            ``,
            `const client = new OpenAI({`,
            `  baseURL: ${JSON.stringify(openaiSdkBase)},`,
            `  apiKey: process.env.LLMPOD_API_KEY,`,
            `})`,
            ``,
            `const response = await client.images.generate({`,
            `  model: ${modelJson},`,
            `  prompt: '一只戴着宇航员头盔的橘猫，赛博朋克霓虹风格',`,
            `  size: '1024x1024',`,
            `})`,
            `console.log(response.data[0])`,
          ].join('\n'),
        },
      },
      {
        key: 'images-edits',
        protocol: 'openai',
        shortLabel: 'Images Edits',
        title: 'OpenAI Images Edits',
        endpoint: 'POST /v1/images/edits',
        baseUrl: realOpenaiBase,
        displayBaseUrl: displayOpenaiBase,
        snippets: {
          curl: [
            `curl '${editUrl}' \\`,
            `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
            `  -F 'model=${escapeBashSingleQuote(modelName)}' \\`,
            `  -F "image=@reference.png" \\`,
            `  -F "prompt=将背景替换为星空下的雪山"`,
          ].join('\n'),
          python: [
            `import os`,
            `from openai import OpenAI`,
            ``,
            `client = OpenAI(`,
            `    base_url=${JSON.stringify(openaiSdkBase)},`,
            `    api_key=os.environ.get("LLMPOD_API_KEY"),`,
            `)`,
            ``,
            `with open("reference.png", "rb") as image_file:`,
            `    response = client.images.edit(`,
            `        model=${modelJson},`,
            `        image=image_file,`,
            `        prompt="将背景替换为星空下的雪山",`,
            `    )`,
            `print(response.data[0])`,
          ].join('\n'),
          nodejs: [
            `import fs from 'node:fs'`,
            `import OpenAI from 'openai'`,
            ``,
            `const client = new OpenAI({`,
            `  baseURL: ${JSON.stringify(openaiSdkBase)},`,
            `  apiKey: process.env.LLMPOD_API_KEY,`,
            `})`,
            ``,
            `const response = await client.images.edit({`,
            `  model: ${modelJson},`,
            `  image: fs.createReadStream('reference.png'),`,
            `  prompt: '将背景替换为星空下的雪山',`,
            `})`,
            `console.log(response.data[0])`,
          ].join('\n'),
        },
      },
    ]
  }

  if (modelType === 'tts') {
    const speechUrl = escapeBashSingleQuote(`${openaiSdkBase}/audio/speech`)
    const speechBody = escapeBashSingleQuote(
      `{\n    "model": ${modelJson},\n    "input": "你好，欢迎使用语音合成服务。",\n    "voice": "alloy"\n  }`,
    )
    return [
      {
        key: 'audio-speech',
        protocol: 'openai',
        shortLabel: 'Audio Speech',
        title: 'OpenAI Audio Speech',
        endpoint: 'POST /v1/audio/speech',
        baseUrl: realOpenaiBase,
        displayBaseUrl: displayOpenaiBase,
        snippets: {
          curl: [
            `curl '${speechUrl}' \\`,
            `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
            `  -H "Content-Type: application/json" \\`,
            `  -d '${speechBody}' \\`,
            `  --output speech.mp3`,
          ].join('\n'),
          python: [
            `import os`,
            `from openai import OpenAI`,
            ``,
            `client = OpenAI(`,
            `    base_url=${JSON.stringify(openaiSdkBase)},`,
            `    api_key=os.environ.get("LLMPOD_API_KEY"),`,
            `)`,
            ``,
            `with client.audio.speech.with_streaming_response.create(`,
            `    model=${modelJson},`,
            `    voice="alloy",`,
            `    input="你好，欢迎使用语音合成服务。",`,
            `) as response:`,
            `    response.stream_to_file("speech.mp3")`,
          ].join('\n'),
          nodejs: [
            `import fs from 'node:fs'`,
            `import OpenAI from 'openai'`,
            ``,
            `const client = new OpenAI({`,
            `  baseURL: ${JSON.stringify(openaiSdkBase)},`,
            `  apiKey: process.env.LLMPOD_API_KEY,`,
            `})`,
            ``,
            `const mp3 = await client.audio.speech.create({`,
            `  model: ${modelJson},`,
            `  voice: 'alloy',`,
            `  input: '你好，欢迎使用语音合成服务。',`,
            `})`,
            `await fs.promises.writeFile('speech.mp3', Buffer.from(await mp3.arrayBuffer()))`,
          ].join('\n'),
        },
      },
    ]
  }

  if (modelType === 'stt') {
    const transcribeUrl = escapeBashSingleQuote(`${openaiSdkBase}/audio/transcriptions`)
    const translateUrl = escapeBashSingleQuote(`${openaiSdkBase}/audio/translations`)
    return [
      {
        key: 'audio-transcriptions',
        protocol: 'openai',
        shortLabel: 'Transcriptions',
        title: 'OpenAI Audio Transcriptions',
        endpoint: 'POST /v1/audio/transcriptions',
        baseUrl: realOpenaiBase,
        displayBaseUrl: displayOpenaiBase,
        snippets: {
          curl: [
            `curl '${transcribeUrl}' \\`,
            `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
            `  -F 'model=${escapeBashSingleQuote(modelName)}' \\`,
            `  -F "file=@sample.wav"`,
          ].join('\n'),
          python: [
            `import os`,
            `from openai import OpenAI`,
            ``,
            `client = OpenAI(`,
            `    base_url=${JSON.stringify(openaiSdkBase)},`,
            `    api_key=os.environ.get("LLMPOD_API_KEY"),`,
            `)`,
            ``,
            `with open("sample.wav", "rb") as audio_file:`,
            `    transcript = client.audio.transcriptions.create(`,
            `        model=${modelJson},`,
            `        file=audio_file,`,
            `    )`,
            `print(transcript.text)`,
          ].join('\n'),
          nodejs: [
            `import fs from 'node:fs'`,
            `import OpenAI from 'openai'`,
            ``,
            `const client = new OpenAI({`,
            `  baseURL: ${JSON.stringify(openaiSdkBase)},`,
            `  apiKey: process.env.LLMPOD_API_KEY,`,
            `})`,
            ``,
            `const transcript = await client.audio.transcriptions.create({`,
            `  model: ${modelJson},`,
            `  file: fs.createReadStream('sample.wav'),`,
            `})`,
            `console.log(transcript.text)`,
          ].join('\n'),
        },
      },
      {
        key: 'audio-translations',
        protocol: 'openai',
        shortLabel: 'Translations',
        title: 'OpenAI Audio Translations',
        endpoint: 'POST /v1/audio/translations',
        baseUrl: realOpenaiBase,
        displayBaseUrl: displayOpenaiBase,
        snippets: {
          curl: [
            `curl '${translateUrl}' \\`,
            `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
            `  -F 'model=${escapeBashSingleQuote(modelName)}' \\`,
            `  -F "file=@sample.wav"`,
          ].join('\n'),
          python: [
            `import os`,
            `from openai import OpenAI`,
            ``,
            `client = OpenAI(`,
            `    base_url=${JSON.stringify(openaiSdkBase)},`,
            `    api_key=os.environ.get("LLMPOD_API_KEY"),`,
            `)`,
            ``,
            `with open("sample.wav", "rb") as audio_file:`,
            `    translation = client.audio.translations.create(`,
            `        model=${modelJson},`,
            `        file=audio_file,`,
            `    )`,
            `print(translation.text)`,
          ].join('\n'),
          nodejs: [
            `import fs from 'node:fs'`,
            `import OpenAI from 'openai'`,
            ``,
            `const client = new OpenAI({`,
            `  baseURL: ${JSON.stringify(openaiSdkBase)},`,
            `  apiKey: process.env.LLMPOD_API_KEY,`,
            `})`,
            ``,
            `const translation = await client.audio.translations.create({`,
            `  model: ${modelJson},`,
            `  file: fs.createReadStream('sample.wav'),`,
            `})`,
            `console.log(translation.text)`,
          ].join('\n'),
        },
      },
    ]
  }

  if (modelType === 'embedding') {
    const embUrl = escapeBashSingleQuote(`${openaiSdkBase}/embeddings`)
    const embBody = escapeBashSingleQuote(
      `{\n    "model": ${modelJson},\n    "input": "今天天气怎么样"\n  }`,
    )
    return [
      {
        key: 'embeddings',
        protocol: 'openai',
        shortLabel: 'Embeddings',
        title: 'OpenAI Embeddings',
        endpoint: 'POST /v1/embeddings',
        baseUrl: realOpenaiBase,
        displayBaseUrl: displayOpenaiBase,
        snippets: {
          curl: [
            `curl '${embUrl}' \\`,
            `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
            `  -H "Content-Type: application/json" \\`,
            `  -d '${embBody}'`,
          ].join('\n'),
          python: [
            `import os`,
            `from openai import OpenAI`,
            ``,
            `client = OpenAI(`,
            `    base_url=${JSON.stringify(openaiSdkBase)},`,
            `    api_key=os.environ.get("LLMPOD_API_KEY"),`,
            `)`,
            ``,
            `response = client.embeddings.create(`,
            `    model=${modelJson},`,
            `    input="今天天气怎么样",`,
            `)`,
            `print(response.data[0].embedding[:5])`,
          ].join('\n'),
          nodejs: [
            `import OpenAI from 'openai'`,
            ``,
            `const client = new OpenAI({`,
            `  baseURL: ${JSON.stringify(openaiSdkBase)},`,
            `  apiKey: process.env.LLMPOD_API_KEY,`,
            `})`,
            ``,
            `const response = await client.embeddings.create({`,
            `  model: ${modelJson},`,
            `  input: '今天天气怎么样',`,
            `})`,
            `console.log(response.data[0]?.embedding.slice(0, 5))`,
          ].join('\n'),
        },
      },
    ]
  }

  if (modelType === 'rerank') {
    const rerankUrl = `${openaiSdkBase}/rerank`
    const rerankCurlUrl = escapeBashSingleQuote(rerankUrl)
    const rerankBody = escapeBashSingleQuote(
      `{\n    "model": ${modelJson},\n    "query": "什么是大语言模型？",\n    "documents": ["大语言模型是基于深度学习的自然语言处理模型。", "今天下午有阵雨。"]\n  }`,
    )
    return [
      {
        key: 'rerank',
        protocol: 'openai',
        shortLabel: 'Rerank',
        title: 'OpenAI Rerank',
        endpoint: 'POST /v1/rerank',
        baseUrl: realOpenaiBase,
        displayBaseUrl: displayOpenaiBase,
        snippets: {
          curl: [
            `curl '${rerankCurlUrl}' \\`,
            `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
            `  -H "Content-Type: application/json" \\`,
            `  -d '${rerankBody}'`,
          ].join('\n'),
          python: [
            `import os`,
            `import requests`,
            ``,
            `response = requests.post(`,
            `    ${JSON.stringify(rerankUrl)},`,
            `    headers={"Authorization": f"Bearer {os.environ.get('LLMPOD_API_KEY')}"},`,
            `    json={`,
            `        "model": ${modelJson},`,
            `        "query": "什么是大语言模型？",`,
            `        "documents": [`,
            `            "大语言模型是基于深度学习的自然语言处理模型。",`,
            `            "今天下午有阵雨。",`,
            `        ],`,
            `    },`,
            `    timeout=60,`,
            `)`,
            `print(response.json()["results"])`,
          ].join('\n'),
          nodejs: [
            `const response = await fetch(${JSON.stringify(rerankUrl)}, {`,
            `  method: 'POST',`,
            `  headers: {`,
            `    'Content-Type': 'application/json',`,
            `    Authorization: \`Bearer \${process.env.LLMPOD_API_KEY}\`,`,
            `  },`,
            `  body: JSON.stringify({`,
            `    model: ${modelJson},`,
            `    query: '什么是大语言模型？',`,
            `    documents: [`,
            `      '大语言模型是基于深度学习的自然语言处理模型。',`,
            `      '今天下午有阵雨。',`,
            `    ],`,
            `  }),`,
            `})`,
            `const data = await response.json()`,
            `console.log(data.results)`,
          ].join('\n'),
        },
      },
    ]
  }

  const chatUrl = escapeBashSingleQuote(`${openaiSdkBase}/chat/completions`)
  const responsesUrl = escapeBashSingleQuote(`${openaiSdkBase}/responses`)
  const messagesUrl = escapeBashSingleQuote(`${anthropicSdkBase}/v1/messages`)
  const chatBody = escapeBashSingleQuote(
    `{\n    "model": ${modelJson},\n    "messages": [{"role":"user","content":"你好，请介绍一下自己。"}]\n  }`,
  )
  const responsesBody = escapeBashSingleQuote(
    `{\n    "model": ${modelJson},\n    "input": "你好，请介绍一下自己。"\n  }`,
  )
  const anthropicBody = escapeBashSingleQuote(
    `{\n    "model": ${modelJson},\n    "max_tokens": 1024,\n    "messages": [{"role":"user","content":"你好，请介绍一下自己。"}]\n  }`,
  )

  return [
    {
      key: 'openai-chat',
      protocol: 'openai',
      shortLabel: 'OpenAI Chat',
      title: 'OpenAI Chat Completions',
      endpoint: 'POST /v1/chat/completions',
      baseUrl: realOpenaiBase,
      displayBaseUrl: displayOpenaiBase,
      snippets: {
        curl: [
          `curl '${chatUrl}' \\`,
          `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
          `  -H "Content-Type: application/json" \\`,
          `  -d '${chatBody}'`,
        ].join('\n'),
        python: [
          `import os`,
          `from openai import OpenAI`,
          ``,
          `client = OpenAI(`,
          `    base_url=${JSON.stringify(openaiSdkBase)},`,
          `    api_key=os.environ.get("LLMPOD_API_KEY"),`,
          `)`,
          ``,
          `completion = client.chat.completions.create(`,
          `    model=${modelJson},`,
          `    messages=[{"role": "user", "content": "你好，请介绍一下自己。"}],`,
          `)`,
          `print(completion.choices[0].message.content)`,
        ].join('\n'),
        nodejs: [
          `import OpenAI from 'openai'`,
          ``,
          `const client = new OpenAI({`,
          `  baseURL: ${JSON.stringify(openaiSdkBase)},`,
          `  apiKey: process.env.LLMPOD_API_KEY,`,
          `})`,
          ``,
          `const completion = await client.chat.completions.create({`,
          `  model: ${modelJson},`,
          `  messages: [{ role: 'user', content: '你好，请介绍一下自己。' }],`,
          `})`,
          `console.log(completion.choices[0]?.message?.content)`,
        ].join('\n'),
      },
    },
    {
      key: 'openai-responses',
      protocol: 'openai',
      shortLabel: 'Responses',
      title: 'OpenAI Responses',
      endpoint: 'POST /v1/responses',
      baseUrl: realOpenaiBase,
      displayBaseUrl: displayOpenaiBase,
      snippets: {
        curl: [
          `curl '${responsesUrl}' \\`,
          `  -H "Authorization: Bearer $LLMPOD_API_KEY" \\`,
          `  -H "Content-Type: application/json" \\`,
          `  -d '${responsesBody}'`,
        ].join('\n'),
        python: [
          `import os`,
          `from openai import OpenAI`,
          ``,
          `client = OpenAI(`,
          `    base_url=${JSON.stringify(openaiSdkBase)},`,
          `    api_key=os.environ.get("LLMPOD_API_KEY"),`,
          `)`,
          ``,
          `response = client.responses.create(`,
          `    model=${modelJson},`,
          `    input="你好，请介绍一下自己。",`,
          `)`,
          `print(response.output_text)`,
        ].join('\n'),
        nodejs: [
          `import OpenAI from 'openai'`,
          ``,
          `const client = new OpenAI({`,
          `  baseURL: ${JSON.stringify(openaiSdkBase)},`,
          `  apiKey: process.env.LLMPOD_API_KEY,`,
          `})`,
          ``,
          `const response = await client.responses.create({`,
          `  model: ${modelJson},`,
          `  input: '你好，请介绍一下自己。',`,
          `})`,
          `console.log(response.output_text)`,
        ].join('\n'),
      },
    },
    {
      key: 'anthropic-messages',
      protocol: 'anthropic',
      shortLabel: 'Anthropic',
      title: 'Anthropic Messages',
      endpoint: 'POST /v1/messages',
      baseUrl: realAnthropicBase,
      displayBaseUrl: displayAnthropicBase,
      snippets: {
        curl: [
          `curl '${messagesUrl}' \\`,
          `  -H "x-api-key: $LLMPOD_API_KEY" \\`,
          `  -H "anthropic-version: 2023-06-01" \\`,
          `  -H "Content-Type: application/json" \\`,
          `  -d '${anthropicBody}'`,
        ].join('\n'),
        python: [
          `import os`,
          `from anthropic import Anthropic`,
          ``,
          `client = Anthropic(`,
          `    base_url=${JSON.stringify(anthropicSdkBase)},`,
          `    api_key=os.environ.get("LLMPOD_API_KEY"),`,
          `)`,
          ``,
          `message = client.messages.create(`,
          `    model=${modelJson},`,
          `    max_tokens=1024,`,
          `    messages=[{"role": "user", "content": "你好，请介绍一下自己。"}],`,
          `)`,
          `print(message.content)`,
        ].join('\n'),
        nodejs: [
          `import Anthropic from '@anthropic-ai/sdk'`,
          ``,
          `const client = new Anthropic({`,
          `  baseURL: ${JSON.stringify(anthropicSdkBase)},`,
          `  apiKey: process.env.LLMPOD_API_KEY,`,
          `})`,
          ``,
          `const message = await client.messages.create({`,
          `  model: ${modelJson},`,
          `  max_tokens: 1024,`,
          `  messages: [{ role: 'user', content: '你好，请介绍一下自己。' }],`,
          `})`,
          `console.log(message.content)`,
        ].join('\n'),
      },
    },
  ]
}

/** 模型支持接口列表（按模型类型动态映射） */
export interface ModelApiEndpoint {
  key: string
  label: string
  path: string
  protocol: 'openai' | 'anthropic'
}

export function modelApiEndpoints(
  model: Pick<RouteData, 'model_type'> | null | undefined,
): ModelApiEndpoint[] {
  const modelType = model?.model_type
  if (modelType === 'image') {
    return [
      {
        key: 'images-generations',
        label: 'OpenAI',
        path: 'POST /v1/images/generations',
        protocol: 'openai',
      },
      { key: 'images-edits', label: 'OpenAI', path: 'POST /v1/images/edits', protocol: 'openai' },
    ]
  }
  if (modelType === 'tts') {
    return [
      { key: 'audio-speech', label: 'OpenAI', path: 'POST /v1/audio/speech', protocol: 'openai' },
      {
        key: 'audio-voices-create',
        label: 'OpenAI',
        path: 'POST /v1/audio/voices',
        protocol: 'openai',
      },
      {
        key: 'audio-voices-list',
        label: 'OpenAI',
        path: 'GET /v1/audio/voices',
        protocol: 'openai',
      },
      {
        key: 'audio-voices-delete',
        label: 'OpenAI',
        path: 'DELETE /v1/audio/voices/{id}',
        protocol: 'openai',
      },
    ]
  }
  if (modelType === 'stt') {
    return [
      {
        key: 'audio-transcriptions',
        label: 'OpenAI',
        path: 'POST /v1/audio/transcriptions',
        protocol: 'openai',
      },
      {
        key: 'audio-translations',
        label: 'OpenAI',
        path: 'POST /v1/audio/translations',
        protocol: 'openai',
      },
    ]
  }
  if (modelType === 'embedding') {
    return [
      {
        key: 'embeddings',
        label: 'OpenAI',
        path: 'POST /v1/embeddings',
        protocol: 'openai',
      },
    ]
  }
  if (modelType === 'rerank') {
    return [
      {
        key: 'rerank',
        label: 'OpenAI',
        path: 'POST /v1/rerank',
        protocol: 'openai',
      },
    ]
  }
  return [
    { key: 'openai', label: 'OpenAI', path: 'POST /v1/chat/completions', protocol: 'openai' },
    {
      key: 'openai-responses',
      label: 'OpenAI Responses',
      path: 'POST /v1/responses',
      protocol: 'openai',
    },
    { key: 'anthropic', label: 'Anthropic', path: 'POST /v1/messages', protocol: 'anthropic' },
  ]
}

/** 上下文长度展示:千分位 + tokens;空值显示 — */
export function formatContextLength(value: number | null): string {
  if (value == null) return '—'
  return `${new Intl.NumberFormat('en-US').format(value)} tokens`
}

/** 卡片紧凑上下文徽标(131072 → 128K, 1000000 → 1M;空或非正数返回 null) */
export function formatContextBadge(value: number | null): string | null {
  if (value == null || value <= 0) return null
  if (value >= 1_048_576 && value % 1_048_576 === 0) {
    return `${value / 1_048_576}M`
  }
  if (value >= 1_000_000) {
    return `${Number((value / 1_000_000).toFixed(1))}M`
  }
  if (value >= 1024 && value % 1024 === 0) {
    return `${value / 1024}K`
  }
  if (value >= 1000) {
    return `${Math.round(value / 1000)}K`
  }
  return String(value)
}

/** 模型品牌图标:按名称识别品牌家族(Qwen/DeepSeek/Gemma/KIMI/MiniMax/GLM 等),未命中回退通用立方体图标 */
export function brandIconOf(name: string): Component {
  return modelBrandIcon(name) ?? CubeOutline
}

/** 变更监听器:重新拉取后触发,供页面联动刷新 */
const listeners = new Set<() => void>()
function notify(): void {
  listeners.forEach((fn) => fn())
}

/** 全部模型全集(含已下架;不按租户封禁过滤,后端保证) */
const records = ref<RouteData[]>([])
/** 加载态:请求期间为 true */
const loading = ref(false)

/** 数据面接入基址(来自 /api/v1/proxy-endpoint;未加载或失败为 null,详情抽屉展示占位) */
const proxyBaseUrl = ref<string | null>(null)
/** 接入地址是否已成功加载(成功后不再重复请求) */
let proxyEndpointLoaded = false

/**
 * 模型市场数据 store:数据来源于 /api/v1/admin/models-market(全量,无分页)。
 */
export function useStore() {
  /** 拉取全部模型(管理员视角=全集) */
  async function fetchModels(signal?: AbortSignal): Promise<void> {
    loading.value = true
    try {
      records.value = await listMarketModels(signal)
      notify()
    } finally {
      loading.value = false
    }
  }

  /** 拉取数据面接入基址(失败静默,不阻塞模型列表;下次进入页面可重试) */
  async function fetchProxyEndpoint(signal?: AbortSignal): Promise<void> {
    if (proxyEndpointLoaded) return
    try {
      const endpoint = await getProxyEndpoint(signal)
      // 去尾斜杠,拼接路径时不再处理
      proxyBaseUrl.value = endpoint.base_url.replace(/\/+$/, '')
      proxyEndpointLoaded = true
    } catch {
      // 加载失败保持 null,详情抽屉展示占位
    }
  }

  /** 订阅数据变更;返回取消订阅函数 */
  const subscribe = (fn: () => void): (() => void) => {
    listeners.add(fn)
    return () => {
      listeners.delete(fn)
    }
  }

  return { records, loading, fetchModels, proxyBaseUrl, fetchProxyEndpoint, subscribe }
}
