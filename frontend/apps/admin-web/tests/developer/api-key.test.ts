// @vitest-environment happy-dom
import { h } from 'vue'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/api-key', () => ({
  listApiKeys: vi.fn(),
  createApiKey: vi.fn(),
  disableApiKey: vi.fn(),
  enableApiKey: vi.fn(),
  deleteApiKey: vi.fn(),
  updateApiKey: vi.fn(),
  resetApiKeyBudget: vi.fn(),
}))
vi.mock('@/api/tenant', () => ({ listTenants: vi.fn() }))
vi.mock('@/api/publish', () => ({ listPublishes: vi.fn() }))
vi.mock('@/api/proxy-endpoint', () => ({ getProxyEndpoint: vi.fn() }))
vi.mock('@/views/api-key/ApiKeyForm.vue', () => ({ default: {} }))
// useTable 替换为桩以捕获列定义;useOperate 保留真实现(操作列 render 可断言)
const useTableMock = vi.fn()

vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useTable: (...args: unknown[]) => useTableMock(...args),
    useDialog: vi.fn(),
    useConfirm: vi.fn(),
    useEntryAction: vi.fn(),
    copyToClipboard: vi.fn(),
    message: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
  }
})

import {
  listApiKeys,
  createApiKey,
  disableApiKey,
  enableApiKey,
  deleteApiKey,
  updateApiKey,
  resetApiKeyBudget,
  type ApiKeyData,
  type ApiKeyCreatedData,
} from '@/api/api-key'
import { listTenants } from '@/api/tenant'
import { listPublishes } from '@/api/publish'
import { getProxyEndpoint } from '@/api/proxy-endpoint'
import { useDialog, useConfirm, copyToClipboard, message } from '@repo/hooks'
import type { LmSelectAction } from '@repo/naive-ui'
import {
  useStore,
  API_DOCS_URL,
  buildApiBaseUrls,
  formatDecimal,
  calcBudgetProgress,
  hasAdvancedLimits,
  localInputToIso,
  isoToLocalInput,
  type ApiKeyFormValues,
} from '@/views/api-key/useStore'
import { useController } from '@/views/api-key/useController'

function makeKey(overrides: Partial<ApiKeyData> = {}): ApiKeyData {
  return {
    id: 1,
    key_hash: 'a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f0a1b2',
    tenant_id: 3,
    name: '生产环境 key',
    allowed_models: ['gpt-4o'],
    rpm_limit: 60,
    tpm_limit: 100000,
    total_token_quota: 1000000,
    model_token_quotas: { 'gpt-4o': 500000 },
    budget_limit: '100.00',
    budget_spent: '12.30',
    budget_frozen: '0.50',
    status: 'active',
    expires_at: null,
    created_at: '2025-01-01T00:00:00Z',
    updated_at: '2025-01-01T00:00:00Z',
    plaintext: 'sk-llmpod-wxyzabcdef',
    ...overrides,
  } as ApiKeyData
}

const store = useStore()

beforeEach(() => {
  vi.clearAllMocks()
  store.proxyBaseUrl.value = null
  store.proxyBaseUrlLoading.value = true
  vi.mocked(copyToClipboard).mockResolvedValue(undefined)
  vi.mocked(getProxyEndpoint).mockResolvedValue({
    base_url: 'https://api.example.com/',
    proxy_host: '0.0.0.0',
    proxy_port: 8090,
    advertise_url_configured: true,
  })
  vi.mocked(listApiKeys).mockResolvedValue([
    makeKey({ id: 1, name: 'key-a', status: 'active', tenant_id: 3 }),
    makeKey({ id: 2, name: 'key-b', status: 'disabled', tenant_id: null }),
  ])
  vi.mocked(listTenants).mockResolvedValue({
    items: [{ id: 3, name: '企业A', status: 'active', created_at: '', updated_at: '', user_count: 0, role_count: 0, balance: '0', frozen_balance: '0', available: '0', blocked_models: [] }],
    total: 1,
    page: 1,
    page_size: 100,
    total_pages: 1,
  })
  vi.mocked(listPublishes).mockResolvedValue([
    { route: { id: 1, name: 'gpt-4o', status: 'published', origin: 'manual', model_type: 'llm', description: null, context_length: null, tags: [], input_price_per_mtok: '2.5', output_price_per_mtok: '10', cached_input_price_per_mtok: null, failover_enabled: true, failover_max_retries: 2, created_at: '', updated_at: '' }, bindings: [] },
  ])
  useTableMock.mockReturnValue({
    LmTable: {},
    LmPage: {},
    LmRefresh: {},
    LmColumn: {},
    LmSearch: {},
    param: { keyword: '', status: '' },
    search: vi.fn(),
    refresh: vi.fn(),
    hasActiveQuery: { value: false },
    reset: vi.fn(),
  })
})

// ---------- store: 参数拼装 / 数据映射 / 错误分支 / 副作用 ----------

describe('api-key useStore', () => {
  it('request 调 listApiKeys 全量返回,status 前端过滤,signal 透传', async () => {
    const controller = new AbortController()
    const all = await store.request({}, { signal: controller.signal })
    expect(listApiKeys).toHaveBeenCalledWith(controller.signal)
    expect(all.total).toBe(2)

    const active = await store.request({ status: 'active' })
    expect(active.total).toBe(1)
    expect(active.data[0].name).toBe('key-a')

    const disabled = await store.request({ status: 'disabled' })
    expect(disabled.total).toBe(1)
    expect(disabled.data[0].name).toBe('key-b')
  })

  it('create: 参数拼装(空值转 undefined/null,expires_at 本地转 UTC) + notify 联动', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    const created: ApiKeyCreatedData = {
      api_key: makeKey({ id: 99, name: '新Key' }),
      plaintext: 'sk-xxxxxx',
    }
    vi.mocked(createApiKey).mockResolvedValue(created)

    // 本地时间字符串 → new Date 按本时区解析 → toISOString 转真实 UTC
    const localInput = '2026-12-31T00:00:00'
    const expectedIso = new Date(localInput).toISOString()
    const model: ApiKeyFormValues = {
      tenant_id: 3,
      name: '新Key',
      allowed_models: ['gpt-4o'],
      rpm_limit: 60,
      tpm_limit: null,
      total_token_quota: null,
      budget_limit: '100',
      expires_at: localInput,
    }
    const result = await store.create(model)

    expect(createApiKey).toHaveBeenCalledWith({
      name: '新Key',
      tenant_id: 3,
      allowed_models: ['gpt-4o'],
      rpm_limit: 60,
      tpm_limit: null,
      total_token_quota: null,
      budget_limit: '100',
      expires_at: expectedIso,
    })
    expect(result).toBe(created)
    expect(listener).toHaveBeenCalledTimes(1)
    unsubscribe()
  })

  it('update: 调 updateApiKey(allowed_models 恒传数组)并 notify;缺少 id 抛错', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(updateApiKey).mockResolvedValue(makeKey({ id: 1 }))

    await store.update({
      id: 1,
      tenant_id: null,
      name: '改名',
      allowed_models: [],
      rpm_limit: null,
      tpm_limit: null,
      total_token_quota: null,
      budget_limit: '',
      expires_at: null,
    })
    expect(updateApiKey).toHaveBeenCalledWith(1, expect.objectContaining({
      name: '改名',
      allowed_models: [], // 空数组=清空授权模型,而非 null
      budget_limit: null,
      expires_at: null,
    }))
    expect(listener).toHaveBeenCalledTimes(1)

    await expect(
      store.update({ id: undefined as unknown as number, tenant_id: null, name: 'x', allowed_models: [], rpm_limit: null, tpm_limit: null, total_token_quota: null, budget_limit: '', expires_at: null }),
    ).rejects.toThrow('缺少 Key ID')
    unsubscribe()
  })

  it('disable/enable/remove: 分别调对应接口并 notify', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(disableApiKey).mockResolvedValue(makeKey({ status: 'disabled' }))
    vi.mocked(enableApiKey).mockResolvedValue(makeKey({ status: 'active' }))
    vi.mocked(deleteApiKey).mockResolvedValue(null)

    await store.disable(1)
    expect(disableApiKey).toHaveBeenCalledWith(1)
    await store.enable(1)
    expect(enableApiKey).toHaveBeenCalledWith(1)
    await store.remove(1)
    expect(deleteApiKey).toHaveBeenCalledWith(1)
    expect(listener).toHaveBeenCalledTimes(3)
    unsubscribe()
  })

  it('resetBudget: 调 resetApiKeyBudget 并 notify', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(resetApiKeyBudget).mockResolvedValue(makeKey({ budget_spent: '0' }))

    await store.resetBudget(1)
    expect(resetApiKeyBudget).toHaveBeenCalledWith(1)
    expect(listener).toHaveBeenCalledTimes(1)
    unsubscribe()
  })

  it('formatDecimal: 去尾零 / 空值 / 非法', () => {
    expect(formatDecimal('12.500000')).toBe('12.5')
    expect(formatDecimal('0.000000')).toBe('0')
    expect(formatDecimal(null)).toBe('—')
    expect(formatDecimal('abc')).toBe('abc')
  })

  it('calcBudgetProgress: 无上限返回 null;有上限按剩余比例从 100% 递减并分阶段着色', () => {
    // 无上限 / 非法上限 / 负上限 → 不展示进度条
    expect(calcBudgetProgress('10', null)).toBeNull()
    expect(calcBudgetProgress('10', '')).toBeNull()
    expect(calcBudgetProgress('10', 'abc')).toBeNull()
    expect(calcBudgetProgress('10', '-100')).toBeNull()

    // 未消费默认 100%(绿色 success)
    expect(calcBudgetProgress('0', '100')).toEqual({
      percent: 100,
      label: '100%',
      stage: 'success',
      barClass: 'bg-success',
      textClass: 'text-success-text',
    })
    expect(calcBudgetProgress('0.000000', '100.000000')).toMatchObject({
      percent: 100,
      label: '100%',
      stage: 'success',
    })
    expect(calcBudgetProgress('', '100')).toMatchObject({ percent: 100, stage: 'success' })

    // 剩余 >50% → 绿色(success)
    expect(calcBudgetProgress('12.30', '100.00')).toEqual({
      percent: 87.7,
      label: '88%',
      stage: 'success',
      barClass: 'bg-success',
      textClass: 'text-success-text',
    })
    expect(calcBudgetProgress('49.99', '100')).toMatchObject({
      percent: 50.01,
      stage: 'success',
    })

    // 剩余 20%~50%(含 50%,不含 20%) → 橙色(warning)
    expect(calcBudgetProgress('50', '100')).toEqual({
      percent: 50,
      label: '50%',
      stage: 'warning',
      barClass: 'bg-warning',
      textClass: 'text-warning-text',
    })
    expect(calcBudgetProgress('79', '100')).toMatchObject({
      percent: 21,
      label: '21%',
      stage: 'warning',
      barClass: 'bg-warning',
    })

    // 剩余 ≤20% → 红色(error);含小数精确边界 0.72/0.9 = 20% 剩余
    expect(calcBudgetProgress('80', '100')).toEqual({
      percent: 20,
      label: '20%',
      stage: 'error',
      barClass: 'bg-error',
      textClass: 'text-error-text',
    })
    expect(calcBudgetProgress('0.72', '0.9')).toMatchObject({
      percent: 20,
      label: '20%',
      stage: 'error',
    })

    // 剩余不足 1% 展示 <1%
    expect(calcBudgetProgress('99.5', '100')).toMatchObject({
      percent: 0.5,
      label: '<1%',
      stage: 'error',
    })

    // 用尽 / 超支 / 上限为 0 → clamp 到 0%(error)
    expect(calcBudgetProgress('100', '100')).toMatchObject({ percent: 0, label: '0%', stage: 'error' })
    expect(calcBudgetProgress('120', '100')).toMatchObject({ percent: 0, label: '0%', stage: 'error' })
    expect(calcBudgetProgress('0', '0')).toMatchObject({ percent: 0, label: '0%', stage: 'error' })
  })

  it('hasAdvancedLimits: 高级限流字段任一有值才默认展开', () => {
    // 新增(initial=undefined/null)与全空值 → 收起
    expect(hasAdvancedLimits(undefined)).toBe(false)
    expect(hasAdvancedLimits(null)).toBe(false)
    expect(
      hasAdvancedLimits({ rpm_limit: null, tpm_limit: null, total_token_quota: null, budget_limit: '' }),
    ).toBe(false)
    // 任一字段有值 → 展开(编辑回填时已设值可见)
    expect(hasAdvancedLimits(makeKey({ rpm_limit: 60, tpm_limit: null, total_token_quota: null, budget_limit: '' }))).toBe(true)
    expect(hasAdvancedLimits(makeKey({ rpm_limit: null, tpm_limit: null, total_token_quota: null, budget_limit: '100' }))).toBe(true)
  })

  it('localInputToIso / isoToLocalInput: 本地↔UTC 互转与空值兜底', () => {
    // 本地时间字符串 → 真实 UTC 时刻(按运行时区计算)
    const localInput = '2026-12-31T00:00:00'
    const iso = localInputToIso(localInput)
    expect(iso).toBe(new Date(localInput).toISOString())
    // 往返:UTC → 本地 → 与原输入一致
    expect(isoToLocalInput(iso)).toBe(localInput)
    // 空值/非法(date-picker 空值契约是 null,空串会导致 naive-ui Invalid time value 崩溃)
    expect(localInputToIso(null)).toBeNull()
    expect(localInputToIso('')).toBeNull()
    expect(localInputToIso('bad')).toBeNull()
    expect(isoToLocalInput(null)).toBeNull()
    expect(isoToLocalInput('bad')).toBeNull()
  })

  it('buildApiBaseUrls: 按 OpenAI(/v1，含 chat/completions 与 responses) 与 Claude(根地址) 生成两项并附品牌图标', () => {
    expect(API_DOCS_URL).toBe('https://docs.llmpod.ai/reference/api/')

    const loadingItems = buildApiBaseUrls(null, true)
    expect(loadingItems.map((i) => [i.key, i.label, i.value])).toEqual([
      ['openai', 'OpenAI 协议', '接入地址加载中…'],
      ['claude', 'Claude 协议', '接入地址加载中…'],
    ])

    const emptyItems = buildApiBaseUrls(null, false)
    expect(emptyItems.map((i) => i.value)).toEqual(['暂未获取到接入地址', '暂未获取到接入地址'])

    const readyItems = buildApiBaseUrls('https://api.example.com', false)
    expect(
      readyItems.map((i) => [
        i.key,
        i.label,
        (i.icon as { name?: string } | null)?.name,
        i.endpointHints,
        i.value,
      ]),
    ).toEqual([
      [
        'openai',
        'OpenAI 协议',
        'BrandOpenai',
        ['POST /v1/chat/completions', 'POST /v1/responses'],
        'https://api.example.com/v1',
      ],
      [
        'claude',
        'Claude 协议',
        'BrandClaude',
        ['POST /v1/messages'],
        'https://api.example.com',
      ],
    ])
  })

  it('fetchProxyEndpoint: 失败静默并回落 loading;成功去尾斜杠且透传 signal', async () => {
    const controller = new AbortController()
    vi.mocked(getProxyEndpoint).mockRejectedValueOnce(new Error('network'))
    await expect(store.fetchProxyEndpoint(controller.signal)).resolves.toBeUndefined()
    expect(getProxyEndpoint).toHaveBeenCalledWith(controller.signal)
    expect(store.proxyBaseUrl.value).toBeNull()
    expect(store.proxyBaseUrlLoading.value).toBe(false)

    vi.mocked(getProxyEndpoint).mockResolvedValueOnce({
      base_url: 'https://gateway.example.com///',
      proxy_host: '0.0.0.0',
      proxy_port: 8090,
      advertise_url_configured: true,
    })
    await store.fetchProxyEndpoint()
    expect(store.proxyBaseUrl.value).toBe('https://gateway.example.com')
    expect(store.proxyBaseUrlLoading.value).toBe(false)
  })
})

// ---------- controller: 编排 ----------

/** useTable 收到的 options(列定义断言入口) */
function tableOptions() {
  expect(useTableMock).toHaveBeenCalledTimes(1)
  return useTableMock.mock.calls[0][0] as {
    columns: Array<Record<string, unknown>>
  }
}

/** 操作列 render 产物中的行操作项(真实 onClick 编排入口) */
function operateActions(): LmSelectAction<ApiKeyData>[] {
  const operate = tableOptions().columns.find((col) => col.__lmOperate === true) as unknown as {
    render: (row: ApiKeyData) => { props: { actions: LmSelectAction<ApiKeyData>[] } }
  }
  expect(operate).toBeTruthy()
  return operate.render(makeKey()).props.actions
}

function mountController() {
  let controller!: ReturnType<typeof useController>
  const wrapper = mount({
    setup: () => {
      controller = useController()
      return () => h('div')
    },
  })
  return { controller, wrapper }
}

describe('api-key useController', () => {
  it('openCreate 经 useDialog 打开,props 带 tenants 与 modelAliases', async () => {
    const { controller, wrapper } = mountController()
    // 等待 onMounted fetchOptions 完成
    await vi.waitFor(() => expect(listTenants).toHaveBeenCalled())
    controller.openCreate()
    expect(useDialog).toHaveBeenCalledTimes(1)
    const call = vi.mocked(useDialog).mock.calls[0][0]
    expect(call.title).toBe('新建 API Key')
    expect(call.props).toHaveProperty('tenants')
    expect(call.props).toHaveProperty('modelAliases')
    wrapper.unmount()
  })

  it('onDisable: 操作列驱动,useConfirm 确认后调 disable + 提示(全角冒号)', async () => {
    const { wrapper } = mountController()
    vi.mocked(useConfirm).mockResolvedValue(undefined)
    vi.mocked(disableApiKey).mockResolvedValue(makeKey({ status: 'disabled' }))

    const disableAction = operateActions().find((action) => action.title === '禁用')!
    await disableAction.onClick!(makeKey({ id: 1, name: 'key-a', status: 'active' }))

    expect(useConfirm).toHaveBeenCalledWith(expect.objectContaining({ title: '禁用 API Key' }))
    expect(disableApiKey).toHaveBeenCalledWith(1)
    expect(message.success).toHaveBeenCalledWith('已禁用：key-a')
    wrapper.unmount()
  })

  it('onRemove: useConfirm 取消时不调接口', async () => {
    const { wrapper } = mountController()
    vi.mocked(useConfirm).mockRejectedValue(new Error('cancel'))

    const removeAction = operateActions().find((action) => action.title === '删除')!
    await removeAction.onClick!(makeKey({ id: 1, name: 'key-a' }))

    expect(useConfirm).toHaveBeenCalledWith(expect.objectContaining({ title: '删除 API Key' }))
    expect(deleteApiKey).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('挂载自动拉取 Base URL 并暴露 OpenAI/Claude 地址与 API 文档详情链接', async () => {
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(controller.proxyBaseUrl.value).toBe('https://api.example.com'))
    expect(controller.apiDocsUrl).toBe('https://docs.llmpod.ai/reference/api/')
    expect(controller.apiBaseUrls.value.map((item) => [item.key, item.value])).toEqual([
      ['openai', 'https://api.example.com/v1'],
      ['claude', 'https://api.example.com'],
    ])
    wrapper.unmount()
  })

  it('copyBaseUrl: 未就绪时不复制;就绪后复制并置对勾;失败提示错误', async () => {
    vi.mocked(getProxyEndpoint).mockRejectedValueOnce(new Error('offline'))
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(getProxyEndpoint).toHaveBeenCalledTimes(1))

    await controller.copyBaseUrl(controller.apiBaseUrls.value[0])
    expect(copyToClipboard).not.toHaveBeenCalled()

    await store.fetchProxyEndpoint()
    const [openaiItem, claudeItem] = controller.apiBaseUrls.value
    await controller.copyBaseUrl(openaiItem)
    expect(copyToClipboard).toHaveBeenCalledWith('https://api.example.com/v1')
    expect(controller.copiedBaseUrlKey.value).toBe('openai')

    vi.mocked(copyToClipboard).mockRejectedValueOnce(new Error('denied'))
    await controller.copyBaseUrl(claudeItem)
    expect(copyToClipboard).toHaveBeenLastCalledWith('https://api.example.com')
    expect(message.error).toHaveBeenCalledWith('复制失败，请手动复制')
    wrapper.unmount()
  })

  it('onBaseUrlPopoverShow: 默认隐藏;首次拉取失败后展开 Popover 自动重试', async () => {
    vi.mocked(getProxyEndpoint).mockRejectedValueOnce(new Error('offline'))
    const { controller, wrapper } = mountController()
    expect(controller.baseUrlPopoverShow.value).toBe(false)
    await vi.waitFor(() => expect(getProxyEndpoint).toHaveBeenCalledTimes(1))
    await vi.waitFor(() => expect(store.proxyBaseUrlLoading.value).toBe(false))
    expect(controller.proxyBaseUrl.value).toBeNull()

    // 打开 Popover 触发重试并恢复展示
    controller.onBaseUrlPopoverShow(true)
    expect(controller.baseUrlPopoverShow.value).toBe(true)
    await vi.waitFor(() => expect(controller.proxyBaseUrl.value).toBe('https://api.example.com'))
    expect(getProxyEndpoint).toHaveBeenCalledTimes(2)

    // 已有地址后再收起/展开不重复请求
    controller.onBaseUrlPopoverShow(false)
    controller.onBaseUrlPopoverShow(true)
    expect(getProxyEndpoint).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('预算列: 无上限不渲染进度条;有上限按剩余比例渲染不同阶段颜色的进度条', () => {
    const { wrapper } = mountController()
    const budgetCol = tableOptions().columns.find((col) => col.key === 'budget') as unknown as {
      render: (row: ApiKeyData) => ReturnType<typeof h>
    }
    expect(budgetCol).toBeTruthy()

    const mountBudget = (row: ApiKeyData) => mount({ render: () => budgetCol.render(row) })

    // 无上限: 不渲染进度条
    const unlimited = mountBudget(makeKey({ budget_spent: '12.30', budget_limit: null }))
    expect(unlimited.text()).toContain('已消费 12.3')
    expect(unlimited.find('[role="progressbar"]').exists()).toBe(false)
    unlimited.unmount()

    // 满额 100%: 绿色
    const full = mountBudget(makeKey({ budget_spent: '0', budget_limit: '100' }))
    const fullBar = full.get('[role="progressbar"]')
    expect(fullBar.attributes('aria-valuenow')).toBe('100')
    expect(fullBar.get('div').classes()).toContain('bg-success')
    expect(fullBar.get('div').attributes('style')).toContain('width: 100%')
    expect(full.text()).toContain('剩余 100%')
    full.unmount()

    // 中等 40%: 橙色
    const medium = mountBudget(makeKey({ budget_spent: '60', budget_limit: '100' }))
    const mediumBar = medium.get('[role="progressbar"]')
    expect(mediumBar.attributes('aria-valuenow')).toBe('40')
    expect(mediumBar.get('div').classes()).toContain('bg-warning')
    expect(mediumBar.get('div').attributes('style')).toContain('width: 40%')
    expect(medium.text()).toContain('剩余 40%')
    medium.unmount()

    // 紧张 10% 与耗尽 0%: 红色
    const low = mountBudget(makeKey({ budget_spent: '90', budget_limit: '100' }))
    const lowBar = low.get('[role="progressbar"]')
    expect(lowBar.attributes('aria-valuenow')).toBe('10')
    expect(lowBar.get('div').classes()).toContain('bg-error')
    expect(lowBar.get('div').attributes('style')).toContain('width: 10%')
    expect(low.text()).toContain('剩余 10%')
    low.unmount()

    const empty = mountBudget(makeKey({ budget_spent: '120', budget_limit: '100' }))
    const emptyBar = empty.get('[role="progressbar"]')
    expect(emptyBar.attributes('aria-valuenow')).toBe('0')
    expect(emptyBar.get('div').classes()).toContain('bg-error')
    expect(emptyBar.get('div').attributes('style')).toContain('width: 0%')
    expect(empty.text()).toContain('剩余 0%')
    empty.unmount()

    wrapper.unmount()
  })

  it('授权模型列: 空列表展示全部模型;≤2 个平铺;超过 2 个折叠为前 2 个 + +N 角标', () => {
    const { wrapper } = mountController()
    const modelsCol = tableOptions().columns.find((col) => col.key === 'allowed_models') as unknown as {
      render: (row: ApiKeyData) => ReturnType<typeof h>
    }
    expect(modelsCol).toBeTruthy()

    const mountModels = (allowedModels: string[]) =>
      mount({ render: () => modelsCol.render(makeKey({ allowed_models: allowedModels })) })

    const all = mountModels([])
    expect(all.text()).toBe('全部模型')
    all.unmount()

    const two = mountModels(['FLUX.2-klein-4B', 'Z-Image-Turbo'])
    expect(two.findAll('.n-tag').map((tag) => tag.text())).toEqual([
      'FLUX.2-klein-4B',
      'Z-Image-Turbo',
    ])
    two.unmount()

    const many = mountModels(['sd-turbo', 'sdxl-turbo', 'stable-diffusion-xl', 'dreamshaper-8'])
    expect(many.findAll('.n-tag').map((tag) => tag.text())).toEqual([
      'sd-turbo',
      'sdxl-turbo',
      '+2',
    ])
    many.unmount()

    wrapper.unmount()
  })
})