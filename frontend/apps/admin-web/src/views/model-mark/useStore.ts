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
