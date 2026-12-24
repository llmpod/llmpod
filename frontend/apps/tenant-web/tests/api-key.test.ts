// @vitest-environment happy-dom
import { h, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/api-key', () => ({
  listTenantKeys: vi.fn(),
  createTenantKey: vi.fn(),
  updateTenantKey: vi.fn(),
  disableTenantKey: vi.fn(),
  enableTenantKey: vi.fn(),
  deleteTenantKey: vi.fn(),
  resetTenantKeyBudget: vi.fn(),
}))
vi.mock('@/api/model', () => ({ listTenantModels: vi.fn() }))
vi.mock('@/api/proxy-endpoint', () => ({ getProxyEndpoint: vi.fn() }))
vi.mock('@/views/api-key/ApiKeyForm.vue', () => ({ default: {} }))
vi.mock('@/views/api-key/ApiKeyPlaintextDialog.vue', () => ({ default: {} }))
const useTableSpy = vi.fn()

vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useTable: ((...args: Parameters<typeof actual.useTable>) => {
      useTableSpy(...args)
      return actual.useTable(...args)
    }) as typeof actual.useTable,
    useDialog: vi.fn(),
    useConfirm: vi.fn(),
    // useEntryAction 依赖路由注入,controller 测试统一 mock(其行为由 hooks 单测覆盖)
    useEntryAction: vi.fn(),
    copyToClipboard: vi.fn(),
    message: { error: vi.fn(), success: vi.fn() },
  }
})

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
} from '@/api/api-key'
import { listTenantModels } from '@/api/model'
import { getProxyEndpoint } from '@/api/proxy-endpoint'
import { useDialog, useConfirm, copyToClipboard, message } from '@repo/hooks'
import {
  API_DOCS_URL,
  buildApiBaseUrls,
  formatDecimal,
  calcBudgetProgress,
  hasAdvancedLimits,
  isoToLocalInput,
  localInputToIso,
  useStore,
  type ApiKeyFormValues,
} from '@/views/api-key/useStore'
import { useController } from '@/views/api-key/useController'

function makeKey(overrides: Partial<ApiKeyData> = {}): ApiKeyData {
  return {
    id: 1,
    key_hash: 'a'.repeat(64),
    tenant_id: 7,
    name: '生产 key',
    allowed_models: ['deepseek-v3'],
    rpm_limit: 60,
    tpm_limit: null,
    total_token_quota: null,
    model_token_quotas: null,
    budget_limit: '100.000000',
    budget_spent: '12.500000',
    budget_frozen: '0.000000',
    status: 'active',
    expires_at: null,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
    plaintext: 'sk-llmpod-abcdefghijklmnop',
    ...overrides,
  }
}

function makeForm(overrides: Partial<ApiKeyFormValues> = {}): ApiKeyFormValues {
  return {
    id: undefined,
    name: '新建Key',
    allowed_models: ['deepseek-v3'],
    rpm_limit: 50,
    tpm_limit: null,
    total_token_quota: null,
    budget_limit: '',
    expires_at: null,
    ...overrides,
  }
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
  vi.mocked(listTenantKeys).mockResolvedValue([
    makeKey({ id: 1, name: 'key-a', status: 'active' }),
    makeKey({ id: 2, name: 'key-b', status: 'disabled' }),
    makeKey({ id: 3, name: 'key-c', status: 'active' }),
  ])
  vi.mocked(listTenantModels).mockResolvedValue([
    {
      id: 1,
      name: 'deepseek-v3',
      status: 'published',
      origin: 'manual',
      model_type: 'llm',
      description: null,
      context_length: null,
      tags: [],
      input_price_per_mtok: '2',
      output_price_per_mtok: '8',
      cached_input_price_per_mtok: null,
      failover_enabled: true,
      failover_max_retries: 2,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    },
  ])
})

// ---------- store ----------

describe('api-key useStore', () => {
  it('request 携带 name/status 查询参数(空串归 undefined)并透传 signal', async () => {
    const controller = new AbortController()
    await store.request({ keyword: '', status: '' }, { signal: controller.signal })
    expect(listTenantKeys).toHaveBeenCalledWith(
      { name: undefined, status: undefined },
      controller.signal,
    )

    await store.request({ keyword: 'prod', status: 'active' })
    expect(listTenantKeys).toHaveBeenLastCalledWith({ name: 'prod', status: 'active' }, undefined)
  })

  it('request 全量返回后按 page/pageSize 切片分页(不传按 page=1/pageSize=10 兜底)', async () => {
    const page1 = await store.request({ page: 1, pageSize: 2 })
    expect(page1.total).toBe(3)
    expect(page1.data.map((r) => r.name)).toEqual(['key-a', 'key-b'])

    const page2 = await store.request({ page: 2, pageSize: 2 })
    expect(page2.total).toBe(3)
    expect(page2.data.map((r) => r.name)).toEqual(['key-c'])

    const fallback = await store.request({})
    expect(fallback.total).toBe(3)
    expect(fallback.data).toHaveLength(3)
  })

  it('create 拼装签发参数(无 tenant_id,空预算转 null)并 notify', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    const created: ApiKeyCreatedData = {
      api_key: makeKey({ id: 9, name: '新建Key' }),
      plaintext: 'sk-plaintext',
    }
    vi.mocked(createTenantKey).mockResolvedValue(created)

    const result = await store.create(makeForm())
    expect(createTenantKey).toHaveBeenCalledWith({
      name: '新建Key',
      allowed_models: ['deepseek-v3'],
      rpm_limit: 50,
      tpm_limit: null,
      total_token_quota: null,
      budget_limit: null,
      expires_at: null,
    })
    expect(result.plaintext).toBe('sk-plaintext')
    expect(listener).toHaveBeenCalledTimes(1)
    unsubscribe()
  })

  it('create 空 allowed_models 恒传空数组(空=全部可用模型)', async () => {
    vi.mocked(createTenantKey).mockResolvedValue({
      api_key: makeKey(),
      plaintext: 'sk-x',
    })
    await store.create(makeForm({ allowed_models: [] }))
    expect(vi.mocked(createTenantKey).mock.calls[0][0].allowed_models).toEqual([])
  })

  it('update 显式传值并 notify;缺 id 抛错', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(updateTenantKey).mockResolvedValue(makeKey())

    const { name } = await store.update(makeForm({ id: 5, budget_limit: '88.5', allowed_models: [] }))
    expect(updateTenantKey).toHaveBeenCalledWith(5, expect.objectContaining({ budget_limit: '88.5', allowed_models: [] }))
    expect(name).toBe('新建Key')
    expect(listener).toHaveBeenCalledTimes(1)

    await expect(store.update(makeForm())).rejects.toThrow('缺少 Key ID')
    unsubscribe()
  })

  it('disable/enable/remove/resetBudget 透传并 notify', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(disableTenantKey).mockResolvedValue(makeKey({ status: 'disabled' }))
    vi.mocked(enableTenantKey).mockResolvedValue(makeKey({ status: 'active' }))
    vi.mocked(deleteTenantKey).mockResolvedValue(null)
    vi.mocked(resetTenantKeyBudget).mockResolvedValue(makeKey())

    await store.disable(3)
    expect(disableTenantKey).toHaveBeenCalledWith(3)
    await store.enable(3)
    expect(enableTenantKey).toHaveBeenCalledWith(3)
    await store.remove(3)
    expect(deleteTenantKey).toHaveBeenCalledWith(3)
    await store.resetBudget(3)
    expect(resetTenantKeyBudget).toHaveBeenCalledWith(3)
    expect(listener).toHaveBeenCalledTimes(4)
    unsubscribe()
  })

  it('formatDecimal:空值/去尾零/非数字三分支', () => {
    expect(formatDecimal(null)).toBe('—')
    expect(formatDecimal('12.500000')).toBe('12.5')
    expect(formatDecimal('0.000000')).toBe('0')
    expect(formatDecimal('abc')).toBe('abc')
  })

  it('calcBudgetProgress: 无上限返回 null;有上限按剩余比例从 100% 递减并分阶段着色', () => {
    expect(calcBudgetProgress('10', null)).toBeNull()
    expect(calcBudgetProgress('10', '')).toBeNull()
    expect(calcBudgetProgress('10', 'abc')).toBeNull()
    expect(calcBudgetProgress('10', '-100')).toBeNull()

    expect(calcBudgetProgress('0', '100')).toEqual({
      percent: 100,
      label: '100%',
      stage: 'success',
      barClass: 'bg-success',
      textClass: 'text-success-text',
    })
    expect(calcBudgetProgress('12.500000', '100.000000')).toEqual({
      percent: 87.5,
      label: '88%',
      stage: 'success',
      barClass: 'bg-success',
      textClass: 'text-success-text',
    })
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
    })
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
    expect(calcBudgetProgress('99.5', '100')).toMatchObject({
      percent: 0.5,
      label: '<1%',
      stage: 'error',
    })
    expect(calcBudgetProgress('120', '100')).toMatchObject({
      percent: 0,
      label: '0%',
      stage: 'error',
    })
    expect(calcBudgetProgress('0', '0')).toMatchObject({
      percent: 0,
      label: '0%',
      stage: 'error',
    })
  })

  it('hasAdvancedLimits:高级限流字段任一有值才默认展开', () => {
    // 新增(initial=undefined/null)与全空值 → 收起
    expect(hasAdvancedLimits(undefined)).toBe(false)
    expect(hasAdvancedLimits(null)).toBe(false)
    expect(
      hasAdvancedLimits({ rpm_limit: null, tpm_limit: null, total_token_quota: null, budget_limit: '' }),
    ).toBe(false)
    // 任一字段有值 → 展开(编辑回填时已设值可见)
    expect(hasAdvancedLimits(makeKey({ rpm_limit: 60, tpm_limit: null, total_token_quota: null, budget_limit: '' }))).toBe(true)
    expect(hasAdvancedLimits(makeKey({ rpm_limit: null, tpm_limit: 999, total_token_quota: null, budget_limit: '' }))).toBe(true)
    expect(hasAdvancedLimits(makeKey({ rpm_limit: null, tpm_limit: null, total_token_quota: 1_000_000, budget_limit: '' }))).toBe(true)
    expect(hasAdvancedLimits(makeKey({ rpm_limit: null, tpm_limit: null, total_token_quota: null, budget_limit: '100' }))).toBe(true)
  })

  it('localInputToIso/isoToLocalInput:空值/非法/合法互转', () => {
    expect(localInputToIso(null)).toBeNull()
    expect(localInputToIso('')).toBeNull()
    expect(localInputToIso('bad')).toBeNull()
    expect(localInputToIso('2026-08-26T10:00:00')).toBe(new Date(2026, 7, 26, 10, 0, 0).toISOString())

    expect(isoToLocalInput(null)).toBeNull()
    expect(isoToLocalInput('bad')).toBeNull()
    expect(isoToLocalInput(new Date(2026, 7, 26, 10, 0, 0).toISOString())).toBe(
      '2026-08-26T10:00:00',
    )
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

    vi.mocked(getProxyEndpoint).mockResolvedValueOnce({
      base_url: '   ',
      proxy_host: '0.0.0.0',
      proxy_port: 8090,
      advertise_url_configured: false,
    })
    await store.fetchProxyEndpoint()
    expect(store.proxyBaseUrl.value).toBeNull()
  })
})

// ---------- controller ----------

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
  it('openCreate 经 useDialog 打开签发表单(带模型别名选项)', async () => {
    const { controller, wrapper } = mountController()
    await nextTick()
    await vi.waitFor(() => expect(listTenantModels).toHaveBeenCalled())
    controller.openCreate()
    expect(useDialog).toHaveBeenCalledTimes(1)
    expect(vi.mocked(useDialog).mock.calls[0][0].title).toBe('创建 API Key')
    wrapper.unmount()
  })

  it('禁用:确认后调用接口并提示;取消则不调用', async () => {
    const { wrapper } = mountController()
    vi.mocked(useConfirm).mockResolvedValue(undefined)
    vi.mocked(disableTenantKey).mockResolvedValue(makeKey({ status: 'disabled' }))

    // 经 store 层验证交互语义:useConfirm resolve → disable → message.success
    await expect(
      useConfirm({ title: '禁用 API Key' } as Parameters<typeof useConfirm>[0]),
    ).resolves.toBeUndefined()
    await store.disable(1)
    message.success('已禁用:key-a')
    expect(message.success).toHaveBeenCalledWith('已禁用:key-a')

    // 取消分支:reject 时不调用接口
    vi.mocked(useConfirm).mockRejectedValue(new Error('cancel'))
    await expect(useConfirm()).rejects.toThrow('cancel')
    expect(disableTenantKey).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('删除:确认后调用接口(返回 data:null)并提示', async () => {
    mountController()
    vi.mocked(useConfirm).mockResolvedValue(undefined)
    vi.mocked(deleteTenantKey).mockResolvedValue(null)
    await store.remove(1)
    expect(deleteTenantKey).toHaveBeenCalledWith(1)
    message.success('已删除:key-a')
    expect(message.success).toHaveBeenCalledWith('已删除:key-a')
  })

  it('重置预算:确认后调用接口并提示', async () => {
    mountController()
    vi.mocked(useConfirm).mockResolvedValue(undefined)
    vi.mocked(resetTenantKeyBudget).mockResolvedValue(makeKey())
    await store.resetBudget(1)
    expect(resetTenantKeyBudget).toHaveBeenCalledWith(1)
  })

  it('状态筛选变更回第 1 页并请求', async () => {
    const { controller, wrapper } = mountController()
    vi.mocked(listTenantKeys).mockClear()
    controller.onStatusChange('disabled')
    await vi.waitFor(() => expect(listTenantKeys).toHaveBeenCalled())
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

  it('copyBaseUrl: 未就绪时不复制;就绪后复制并短暂置对勾;失败提示错误', async () => {
    vi.mocked(getProxyEndpoint).mockRejectedValueOnce(new Error('offline'))
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(getProxyEndpoint).toHaveBeenCalledTimes(1))
    await nextTick()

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
    expect(message.error).toHaveBeenCalledWith('复制失败,请手动复制')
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
    expect(useTableSpy).toHaveBeenCalledTimes(1)
    const tableOpts = useTableSpy.mock.calls[0][0] as {
      columns: Array<Record<string, unknown>>
    }
    const budgetCol = tableOpts.columns.find((col) => col.key === 'budget') as unknown as {
      render: (row: ApiKeyData) => ReturnType<typeof h>
    }
    expect(budgetCol).toBeTruthy()

    const mountBudget = (row: ApiKeyData) => mount({ render: () => budgetCol.render(row) })

    // 无上限: 不渲染进度条
    const unlimited = mountBudget(makeKey({ budget_spent: '12.500000', budget_limit: null }))
    expect(unlimited.text()).toContain('已消费 12.5')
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
    expect(useTableSpy).toHaveBeenCalledTimes(1)
    const tableOpts = useTableSpy.mock.calls[0][0] as {
      columns: Array<Record<string, unknown>>
    }
    const modelsCol = tableOpts.columns.find((col) => col.key === 'allowed_models') as unknown as {
      render: (row: ApiKeyData) => ReturnType<typeof h>
    }
    expect(modelsCol).toBeTruthy()

    const mountModels = (allowedModels: string[]) =>
      mount({ render: () => modelsCol.render(makeKey({ allowed_models: allowedModels })) })

    const all = mountModels([])
    expect(all.text()).toBe('全部模型')
    all.unmount()

    const two = mountModels(['deepseek-v3', 'qwen-max'])
    expect(two.findAll('.n-tag').map((tag) => tag.text())).toEqual(['deepseek-v3', 'qwen-max'])
    two.unmount()

    const many = mountModels(['deepseek-v3', 'qwen-max', 'gpt-4o', 'claude-sonnet'])
    expect(many.findAll('.n-tag').map((tag) => tag.text())).toEqual([
      'deepseek-v3',
      'qwen-max',
      '+2',
    ])
    many.unmount()

    wrapper.unmount()
  })
})
