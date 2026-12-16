import { ref, type Component } from 'vue'
import { PROTOCOL_BRAND_HEX, type TableRequestContext } from '@repo/hooks'
import { protocolBrandIcon } from '@/views/model-mark/brandIcons'
import { getProxyEndpoint } from '@/api/proxy-endpoint'
import {
  listTenantKeys,
  createTenantKey,
  updateTenantKey,
  disableTenantKey,
  enableTenantKey,
  deleteTenantKey,
  resetTenantKeyBudget,
  type ApiKeyData,
  type ApiKeyCreatedData,
  type ApiKeyStatus,
  type CreateTenantKeyPayload,
  type UpdateTenantKeyPayload,
} from '@/api/api-key'

export type { ApiKeyData, ApiKeyCreatedData, ApiKeyStatus, CreateTenantKeyPayload, UpdateTenantKeyPayload }

/** API 接入文档详情地址 */
export const API_DOCS_URL = 'https://docs.llmpod.ai/reference/api/'

/** 单条协议的 API Base URL 展示项 */
export interface ApiBaseUrlItem {
  key: 'openai' | 'claude'
  label: string
  /** 对应协议的品牌图标 */
  icon: Component | null
  /** 对应协议的典型调用路径说明列表 */
  endpointHints: string[]
  value: string
  tagColor: {
    textColor: string
    borderColor: string
    color: string
  }
}

/** 构造柔和品牌色协议徽章配置（10% 浅底 + 25% 细描边，兼容明暗主题） */
function softProtocolBadge(hex: string): ApiBaseUrlItem['tagColor'] {
  return {
    textColor: hex,
    color: `${hex}18`,
    borderColor: `${hex}40`,
  }
}

/**
 * 按协议生成可直贴 SDK 的 API Base URL 列表：
 * - OpenAI 协议（Chat Completions / Responses）SDK 需含版本根 /v1（SDK 自拼 /chat/completions、/responses 等路径）
 * - Claude 协议（Anthropic SDK）不含 /v1（SDK 自拼 /v1/messages）
 */
export function buildApiBaseUrls(baseUrl: string | null, loading = false): ApiBaseUrlItem[] {
  const placeholder = loading ? '接入地址加载中…' : '暂未获取到接入地址'
  return [
    {
      key: 'openai',
      label: 'OpenAI 协议',
      icon: protocolBrandIcon('openai'),
      endpointHints: ['POST /v1/chat/completions', 'POST /v1/responses'],
      value: baseUrl ? `${baseUrl}/v1` : placeholder,
      tagColor: softProtocolBadge(PROTOCOL_BRAND_HEX.openai),
    },
    {
      key: 'claude',
      label: 'Claude 协议',
      icon: protocolBrandIcon('anthropic'),
      endpointHints: ['POST /v1/messages'],
      value: baseUrl ?? placeholder,
      tagColor: softProtocolBadge(PROTOCOL_BRAND_HEX.anthropic),
    },
  ]
}

/** 表单模型:id 可选(新增时无);归属恒为当前租户,无 tenant_id 字段 */
export interface ApiKeyFormValues {
  id?: number
  /** Key 显示名 */
  name: string
  /** 允许调用的模型别名列表(需 ⊆ 本租户可用集=发布−封禁) */
  allowed_models: string[]
  /** 每分钟请求数上限(null=不限) */
  rpm_limit: number | null
  /** 每分钟 token 上限(null=不限) */
  tpm_limit: number | null
  /** Key 总 token 配额(null=不限) */
  total_token_quota: number | null
  /** Key 预算上限(元,空串=不限) */
  budget_limit: string
  /** 过期时间(本地时间字符串 yyyy-MM-ddTHH:mm:ss,null=永不过期;提交时转 UTC ISO) */
  expires_at: string | null
}

/** 状态筛选选项(含「全部」占位) */
export const statusFilterOptions = [
  { label: '全部', value: '' },
  { label: '启用', value: 'active' },
  { label: '已禁用', value: 'disabled' },
]

/** 状态文案与标签类型映射 */
export const apiKeyStatusMap: Record<
  ApiKeyStatus,
  { label: string; type: 'success' | 'error' }
> = {
  active: { label: '启用', type: 'success' },
  disabled: { label: '已禁用', type: 'error' },
}

/** 高级限流字段任一有值（编辑回填）→ 表单高级区默认展开，避免已设值不可见 */
export function hasAdvancedLimits(
  initial?: Pick<ApiKeyData, 'rpm_limit' | 'tpm_limit' | 'total_token_quota' | 'budget_limit'> | null,
): boolean {
  if (!initial) return false
  return !!(
    initial.rpm_limit ||
    initial.tpm_limit ||
    initial.total_token_quota ||
    initial.budget_limit
  )
}

/** Decimal 字符串去尾零展示("12.500000" → "12.5","0.0000005" 不进科学计数法);空值显示 — */
export { formatDecimal } from '@repo/hooks'

/** 预算剩余进度阶段：充足(success) / 偏低(warning) / 紧张或耗尽(error) */
export type BudgetProgressStage = 'success' | 'warning' | 'error'

/** 预算列进度条视图模型（由已消费与预算上限派生） */
export interface BudgetProgress {
  /** 剩余额度百分比（0~100，保留两位小数；未消费时为 100，越用越低） */
  percent: number
  /** 剩余百分比文案（如 "100%"、"88%"、"<1%"、"0%"） */
  label: string
  /** 剩余阶段：>50% 绿(success)，20%<p≤50% 橙(warning)，≤20% 红(error) */
  stage: BudgetProgressStage
  /** 进度条填充色 UnoCSS 类（已在 uno.config.ts safelist） */
  barClass: 'bg-success' | 'bg-warning' | 'bg-error'
  /** 百分比文字安全语义色 UnoCSS 类（已在 uno.config.ts safelist） */
  textClass: 'text-success-text' | 'text-warning-text' | 'text-error-text'
}

const BUDGET_DECIMAL_RE = /^([+-]?)(\d*)(?:\.(\d+))?$/

function parseBudgetDecimal(
  value: string | null | undefined,
): { negative: boolean; intPart: string; fracPart: string } | null {
  if (!value) return null
  const match = BUDGET_DECIMAL_RE.exec(value.trim())
  if (!match || (!match[2] && !match[3])) return null
  return {
    negative: match[1] === '-',
    intPart: match[2] || '0',
    fracPart: match[3] ?? '',
  }
}

const BUDGET_STAGE_CLASS: Record<
  BudgetProgressStage,
  Pick<BudgetProgress, 'barClass' | 'textClass'>
> = {
  success: { barClass: 'bg-success', textClass: 'text-success-text' },
  warning: { barClass: 'bg-warning', textClass: 'text-warning-text' },
  error: { barClass: 'bg-error', textClass: 'text-error-text' },
}

/**
 * 计算预算剩余进度（BigInt 定点运算，避免浮点误差）：
 * - budget_limit 为空/非法/负数 → 返回 null（无上限，不展示进度条）
 * - budget_limit 为 0 → 剩余 0%（error）
 * - 默认未消费时为 100%，随已消费递增而递减，下限 clamp 至 0%
 * - 阶段配色：剩余 >50% 绿色，20%<剩余≤50% 橙色，剩余 ≤20% 红色
 */
export function calcBudgetProgress(
  budgetSpent: string | null | undefined,
  budgetLimit: string | null | undefined,
): BudgetProgress | null {
  const limitParts = parseBudgetDecimal(budgetLimit)
  if (!limitParts || limitParts.negative) return null

  const spentParts = parseBudgetDecimal(budgetSpent)
  const scale = Math.max(limitParts.fracPart.length, spentParts?.fracPart.length ?? 0)
  const limitUnits = BigInt(limitParts.intPart + limitParts.fracPart.padEnd(scale, '0'))
  if (limitUnits === 0n) {
    return { percent: 0, label: '0%', stage: 'error', ...BUDGET_STAGE_CLASS.error }
  }

  const spentUnits =
    spentParts && !spentParts.negative
      ? BigInt(spentParts.intPart + spentParts.fracPart.padEnd(scale, '0'))
      : 0n
  const remainingUnits = spentUnits >= limitUnits ? 0n : limitUnits - spentUnits

  const basisPoints = (remainingUnits * 10000n + limitUnits / 2n) / limitUnits
  const percent = Number(basisPoints) / 100

  let label: string
  if (remainingUnits === 0n) {
    label = '0%'
  } else if (remainingUnits * 100n < limitUnits) {
    label = '<1%'
  } else {
    const rounded = Number((remainingUnits * 100n + limitUnits / 2n) / limitUnits)
    label = `${rounded}%`
  }

  let stage: BudgetProgressStage
  if (remainingUnits * 100n <= limitUnits * 20n) stage = 'error'
  else if (remainingUnits * 100n <= limitUnits * 50n) stage = 'warning'
  else stage = 'success'

  return { percent, label, stage, ...BUDGET_STAGE_CLASS[stage] }
}

/** 本地时间字符串(yyyy-MM-ddTHH:mm:ss,表单值) → UTC ISO8601;null/空串/非法返回 null */
export function localInputToIso(value: string | null): string | null {
  if (!value) return null
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return null
  return d.toISOString()
}

/** UTC ISO8601 → 本地时间字符串(yyyy-MM-ddTHH:mm:ss,供日期选择器回填);空值返回 null
 *  (date-picker 空值契约是 null,空串会触发 naive-ui RangeError: Invalid time value) */
export function isoToLocalInput(value: string | null): string | null {
  if (!value) return null
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return null
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

/** ISO8601 → YYYY-MM-DD HH:mm 展示;空值显示 — */
export function formatDateTime(value: string | null): string {
  if (!value) return '—'
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return value
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 变更监听器:写操作完成后触发,供表格 refresh 联动 */
const listeners = new Set<() => void>()
function notify(): void {
  listeners.forEach((fn) => fn())
}

/** 数据面接入基址（来自 /api/v1/proxy-endpoint；未就绪或失败为 null） */
const proxyBaseUrl = ref<string | null>(null)
/** 接入地址加载中标记（初始 true 避免首帧闪烁失败占位，首轮请求结束回落） */
const proxyBaseUrlLoading = ref(true)

/**
 * API Key 数据 store:表格请求、签发、调整、禁用/启用、删除、重置预算均走此单例,
 * 数据来源于 /api/v1/tenant/api-keys 接口(服务端按 name/status 过滤,全量返回)。
 */
export function useStore() {
  /** 拉取数据面接入基址（失败静默，不阻塞 API Key 列表；有缓存值时静默刷新） */
  const fetchProxyEndpoint = async (signal?: AbortSignal): Promise<void> => {
    proxyBaseUrlLoading.value = true
    try {
      const endpoint = await getProxyEndpoint(signal)
      const normalized = endpoint.base_url.trim().replace(/\/+$/, '')
      proxyBaseUrl.value = normalized || null
    } catch {
      // 加载失败保持当前值，不阻塞页面主流程
    } finally {
      proxyBaseUrlLoading.value = false
    }
  }
  /** 表格请求(remote 模式):keyword/status 作为查询参数交服务端过滤;
   *  接口无分页(全量返回),分页在此按 page/pageSize 切片兑现 */
  const request = async (
    params: { keyword?: string; status?: string; page?: number; pageSize?: number },
    ctx?: TableRequestContext,
  ) => {
    const list = await listTenantKeys(
      {
        name: params.keyword || undefined,
        status: params.status || undefined,
      },
      ctx?.signal,
    )
    const page = params.page ?? 1
    const pageSize = params.pageSize ?? 10
    const start = (page - 1) * pageSize
    return { data: list.slice(start, start + pageSize), total: list.length }
  }

  /** 签发 Key:返回创建结果(含明文;明文持久可查,列表亦回显) */
  const create = async (model: ApiKeyFormValues): Promise<ApiKeyCreatedData> => {
    const result = await createTenantKey({
      name: model.name,
      // 空=全部可用模型(后端语义,无需转 undefined)
      allowed_models: model.allowed_models,
      rpm_limit: model.rpm_limit,
      tpm_limit: model.tpm_limit,
      total_token_quota: model.total_token_quota,
      budget_limit: model.budget_limit || null,
      expires_at: localInputToIso(model.expires_at),
    })
    notify()
    return result
  }

  /** 调整 Key:表单即最终状态,显式传值(空串/null=清除该项,空数组=清空为「全部模型可用」) */
  const update = async (model: ApiKeyFormValues): Promise<{ name: string }> => {
    if (!model.id) throw new Error('缺少 Key ID')
    await updateTenantKey(model.id, {
      name: model.name,
      allowed_models: model.allowed_models,
      rpm_limit: model.rpm_limit,
      tpm_limit: model.tpm_limit,
      total_token_quota: model.total_token_quota,
      budget_limit: model.budget_limit || null,
      expires_at: localInputToIso(model.expires_at),
    })
    notify()
    return { name: model.name }
  }

  /** 禁用 Key(立即失效,数据面下次请求即 401;记录保留,可重新启用) */
  const disable = async (id: number): Promise<void> => {
    await disableTenantKey(id)
    notify()
  }

  /** 启用 Key(重新启用被禁用的 Key,立即恢复可用) */
  const enable = async (id: number): Promise<void> => {
    await enableTenantKey(id)
    notify()
  }

  /** 删除 Key(彻底删除,不可恢复) */
  const remove = async (id: number): Promise<void> => {
    await deleteTenantKey(id)
    notify()
  }

  /** 重置预算累计(清零 budget_spent,budget_limit 不动) */
  const resetBudget = async (id: number): Promise<void> => {
    await resetTenantKeyBudget(id)
    notify()
  }

  /** 订阅数据变更;返回取消订阅函数 */
  const subscribe = (fn: () => void): (() => void) => {
    listeners.add(fn)
    return () => {
      listeners.delete(fn)
    }
  }

  return {
    proxyBaseUrl,
    proxyBaseUrlLoading,
    fetchProxyEndpoint,
    request,
    create,
    update,
    disable,
    enable,
    remove,
    resetBudget,
    subscribe,
  }
}
