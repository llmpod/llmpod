// @vitest-environment happy-dom
import { h } from 'vue'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/publish', () => ({
  listPublishes: vi.fn(),
  listMarketModels: vi.fn(),
  createRoute: vi.fn(),
  unpublishRoute: vi.fn(),
  republishRoute: vi.fn(),
  updateRoute: vi.fn(),
  deleteRoute: vi.fn(),
  upsertBinding: vi.fn(),
  removeBinding: vi.fn(),
  updateBinding: vi.fn(),
  disableBinding: vi.fn(),
  enableBinding: vi.fn(),
}))
vi.mock('@/views/model-release/components/release/RouteForm.vue', () => ({ default: {} }))
vi.mock('@/views/model-release/components/release/BindingManage.vue', () => ({ default: {} }))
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
    message: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
  }
})

import {
  listPublishes,
  createRoute,
  updateRoute,
  unpublishRoute,
  republishRoute,
  deleteRoute,
  type PublishData,
  type RouteData,
} from '@/api/publish'
import { useConfirm, useDialog, message } from '@repo/hooks'
import type { LmSelectAction } from '@repo/naive-ui'
import type { EndpointData } from '@/api/endpoint'
import {
  formatImageTiersSummary,
  formatSttPrice,
  hasAdvancedSettings,
  normalizeImageTiers,
  toImagePriceTierFormItems,
  toProviderOptions,
  useStore,
  validateImageTiers,
  type RouteFormValues,
} from '@/views/model-release/components/release/useStore'
import { useController } from '@/views/model-release/components/release/useController'

function makeRoute(overrides: Partial<RouteData> = {}): RouteData {
  return {
    id: 1,
    name: 'gpt-4o',
    status: 'published',
    origin: 'manual',
    model_type: 'llm',
    description: null,
    context_length: null,
    tags: [],
    input_price_per_mtok: '2.5',
    output_price_per_mtok: '10',
    cached_input_price_per_mtok: null,
    failover_enabled: true,
    failover_max_retries: 2,
    created_at: '',
    updated_at: '',
    ...overrides,
  }
}

function makePublish(overrides: Partial<PublishData> = {}): PublishData {
  return { route: makeRoute(), bindings: [], ...overrides }
}

/** 端点 fixture:只覆盖供应商下拉用到的字段 */
function makeEndpoint(overrides: Partial<EndpointData> = {}): EndpointData {
  return {
    id: 1,
    name: 'ep',
    provider_name: null,
    upstream_type: 'external',
    ...overrides,
  } as EndpointData
}

const store = useStore()

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(listPublishes).mockResolvedValue([
    makePublish({ route: makeRoute({ id: 1, name: 'gpt-4o' }) }),
    makePublish({ route: makeRoute({ id: 2, name: 'claude-3', status: 'unpublished' }) }),
  ])
  useTableMock.mockReturnValue({
    LmTable: {},
    LmPage: {},
    LmRefresh: {},
    LmColumn: {},
    LmSearch: {},
    param: { keyword: '' },
    search: vi.fn(),
    refresh: vi.fn(),
    hasActiveQuery: { value: false },
    reset: vi.fn(),
  })
})

// ---------- store: 参数拼装 / 数据映射 / 错误分支 / 副作用 ----------

describe('model-release useStore', () => {
  it('request 调 listPublishes 全量返回,keyword 前端过滤,signal 透传,前端分页切片', async () => {
    const controller = new AbortController()
    const all = await store.request({}, { signal: controller.signal })
    expect(listPublishes).toHaveBeenCalledWith(controller.signal)
    expect(all.total).toBe(2)
    expect(all.data).toHaveLength(2)

    const filtered = await store.request({ keyword: 'GPT' })
    expect(filtered.total).toBe(1)
    expect(filtered.data[0].route.name).toBe('gpt-4o')

    const paged = await store.request({ page: 2, pageSize: 1 })
    expect(paged.total).toBe(2)
    expect(paged.data).toHaveLength(1)
    expect(paged.data[0].route.id).toBe(2)
  })

  it('unpublish/republish/remove: 分别调对应接口并 notify', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(unpublishRoute).mockResolvedValue(makeRoute({ status: 'unpublished' }))
    vi.mocked(republishRoute).mockResolvedValue(makeRoute({ status: 'published' }))
    vi.mocked(deleteRoute).mockResolvedValue(null)

    await store.unpublish(1)
    expect(unpublishRoute).toHaveBeenCalledWith(1)
    await store.republish(1)
    expect(republishRoute).toHaveBeenCalledWith(1)
    await store.remove(1)
    expect(deleteRoute).toHaveBeenCalledWith(1)
    expect(listener).toHaveBeenCalledTimes(3)
    unsubscribe()
  })

  it('remove: 接口失败时抛错且不 notify(HTTP 层统一提示)', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(deleteRoute).mockRejectedValue(new Error('boom'))

    await expect(store.remove(1)).rejects.toThrow('boom')
    expect(listener).not.toHaveBeenCalled()
    unsubscribe()
  })

  it('toProviderOptions: 供应商为空时按 upstream_type 兜底(本地部署=本地/外部登记=外部),有值用供应商名', () => {
    const options = toProviderOptions([
      makeEndpoint({ id: 1, name: 'qwen3-8-27b', provider_name: null, upstream_type: 'local' }),
      makeEndpoint({ id: 2, name: 'ext-gpt-4o', provider_name: null, upstream_type: 'external' }),
      makeEndpoint({ id: 3, name: 'OpenAI GPT-4o', provider_name: 'OpenAI' }),
    ])

    expect(options.map((option) => option.label)).toEqual([
      'qwen3-8-27b（本地）',
      'ext-gpt-4o（外部）',
      'OpenAI GPT-4o（OpenAI）',
    ])
    expect(options.map((option) => option.value)).toEqual([1, 2, 3])
  })

  it('image_tiers 工具: 表单回填/排序兜底放最后/空列表提交 null', () => {
    const tiers = [{ until_edge: null, price: '0.2' }, { until_edge: 1024, price: '0.1' }]
    expect(toImagePriceTierFormItems(tiers)).toEqual([
      { until_edge: null, price: '0.2' },
      { until_edge: 1024, price: '0.1' },
    ])
    expect(toImagePriceTierFormItems(null)).toEqual([])
    expect(
      normalizeImageTiers([
        { until_edge: null, price: ' 0.2 ' },
        { until_edge: 2048, price: '0.15' },
        { until_edge: 1024, price: '0.1' },
      ]),
    ).toEqual([
      { until_edge: 1024, price: '0.1' },
      { until_edge: 2048, price: '0.15' },
      { until_edge: null, price: '0.2' },
    ])
    expect(normalizeImageTiers([])).toBeNull()
    expect(normalizeImageTiers(null)).toBeNull()
  })

  it('validateImageTiers: 价格必填/边界/正整数长边/重复档/兜底档唯一', () => {
    expect(validateImageTiers([{ until_edge: 1024, price: '0.1' }])).toBeNull()
    expect(
      validateImageTiers([{ until_edge: 1024, price: '0.1' }, { until_edge: null, price: '0.2' }]),
    ).toBeNull()
    expect(validateImageTiers([{ until_edge: null, price: '' }])).toContain('价格必填')
    expect(validateImageTiers([{ until_edge: null, price: '-1' }])).toContain('非负数字')
    expect(validateImageTiers([{ until_edge: null, price: '1000000' }])).toContain('不能超过')
    expect(validateImageTiers([{ until_edge: 0, price: '0.1' }])).toContain('正整数')
    expect(validateImageTiers([{ until_edge: 1.5, price: '0.1' }])).toContain('正整数')
    expect(
      validateImageTiers([{ until_edge: 1024, price: '0.1' }, { until_edge: 1024, price: '0.2' }]),
    ).toContain('重复')
    expect(
      validateImageTiers([
        { until_edge: null, price: '0.1' },
        { until_edge: null, price: '0.2' },
      ]),
    ).toContain('至多 1 条')
  })

  it('hasAdvancedSettings: 识别 stt_price_per_second 与 image_tiers', () => {
    const base = makeRoute({
      description: null,
      tags: [],
      input_price_per_mtok: null,
      output_price_per_mtok: null,
      cached_input_price_per_mtok: null,
      failover_enabled: false,
      failover_max_retries: 0,
    })
    expect(hasAdvancedSettings(base)).toBe(false)
    expect(hasAdvancedSettings({ ...base, stt_price_per_second: '0.0025' })).toBe(true)
    expect(
      hasAdvancedSettings({
        ...base,
        image_tiers: [{ until_edge: 1024, price: '0.1' }],
      }),
    ).toBe(true)
  })

  it('create/update: 按 model_type 提交 stt_price_per_second 与 image_tiers(空列表=null)', async () => {
    vi.mocked(createRoute).mockResolvedValue(makePublish({ route: makeRoute({ id: 10 }) }))
    const imageModel: RouteFormValues = {
      name: 'img-1',
      model_type: 'image',
      description: '',
      context_length: null,
      tags: [],
      input_price_per_mtok: '',
      output_price_per_mtok: '',
      cached_input_price_per_mtok: '',
      stt_price_per_second: '',
      image_tiers: [
        { until_edge: null, price: '0.2' },
        { until_edge: 1024, price: '0.1' },
      ],
      failover_enabled: false,
      failover_max_retries: 0,
      binding_endpoint_ids: [],
    }
    await store.create(imageModel)
    expect(createRoute).toHaveBeenCalledWith(
      expect.objectContaining({
        model_type: 'image',
        stt_price_per_second: null,
        image_tiers: [
          { until_edge: 1024, price: '0.1' },
          { until_edge: null, price: '0.2' },
        ],
      }),
    )

    vi.mocked(createRoute).mockClear()
    await store.create({
      ...imageModel,
      name: 'stt-1',
      model_type: 'stt',
      stt_price_per_second: '0.002500',
      image_tiers: [],
    })
    expect(createRoute).toHaveBeenCalledWith(
      expect.objectContaining({
        model_type: 'stt',
        stt_price_per_second: '0.002500',
        image_tiers: null,
      }),
    )

    vi.mocked(updateRoute).mockResolvedValue(makeRoute({ id: 10, model_type: 'image' }))
    await store.update({
      ...imageModel,
      id: 10,
      image_tiers: [],
    })
    expect(updateRoute).toHaveBeenCalledWith(
      10,
      expect.objectContaining({ image_tiers: null, stt_price_per_second: null }),
    )
  })

  it('定价摘要格式化: 图片单档/多档起/免费,STT 按秒/免费', () => {
    expect(formatImageTiersSummary(null)).toBe('免费')
    expect(formatImageTiersSummary([])).toBe('免费')
    expect(formatImageTiersSummary([{ until_edge: 1024, price: '0.100000' }])).toBe('¥0.1/张')
    expect(
      formatImageTiersSummary([
        { until_edge: 1024, price: '0.100000' },
        { until_edge: null, price: '0.200000' },
      ]),
    ).toBe('¥0.1/张起（2 档）')
    expect(formatSttPrice(null)).toBe('免费')
    expect(formatSttPrice('')).toBe('免费')
    expect(formatSttPrice('0.002500')).toBe('¥0.0025/秒')
  })
})

// ---------- controller: 编排 ----------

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

/** useTable 收到的 options(列定义断言入口) */
function tableOptions() {
  expect(useTableMock).toHaveBeenCalledTimes(1)
  return useTableMock.mock.calls[0][0] as {
    columns: Array<Record<string, unknown>>
  }
}

/** 操作列 render 产物中的行操作项(真实 onClick 编排入口) */
function operateActions(): LmSelectAction<PublishData>[] {
  const operate = tableOptions().columns.find((col) => col.__lmOperate === true) as unknown as {
    render: (row: PublishData) => { props: { actions: LmSelectAction<PublishData>[] } }
  }
  expect(operate).toBeTruthy()
  return operate.render(makePublish()).props.actions
}

describe('model-release useController', () => {
  it('useTable 以 store 数据源装配,request 调 listPublishes 并前端切片', async () => {
    const { wrapper } = mountController()
    const options = useTableMock.mock.calls[0][0] as {
      request: (params: { page?: number; pageSize?: number }) => Promise<{ total: number; data: PublishData[] }>
    }
    const result = await options.request({ page: 2, pageSize: 1 })
    expect(listPublishes).toHaveBeenCalled()
    expect(result.total).toBe(2)
    expect(result.data[0].route.id).toBe(2)
    wrapper.unmount()
  })

  it('onRemove: 操作列驱动,useConfirm 确认后调 deleteRoute + 成功提示(全角冒号)', async () => {
    const { wrapper } = mountController()
    vi.mocked(useConfirm).mockResolvedValue(undefined)
    vi.mocked(deleteRoute).mockResolvedValue(null)

    const removeAction = operateActions().find((action) => action.title === '删除')!
    await removeAction.onClick!(makePublish({ route: makeRoute({ id: 1, name: 'gpt-4o' }) }))

    expect(useConfirm).toHaveBeenCalledWith(
      expect.objectContaining({
        title: '删除路由',
        content: '确定删除「gpt-4o」吗？将连带清除成员绑定与租户授权，不可恢复。',
      }),
    )
    expect(deleteRoute).toHaveBeenCalledWith(1)
    expect(message.success).toHaveBeenCalledWith('已删除：gpt-4o')
    wrapper.unmount()
  })

  it('onRemove: useConfirm 取消时不调接口', async () => {
    const { wrapper } = mountController()
    vi.mocked(useConfirm).mockRejectedValue(new Error('cancel'))

    const removeAction = operateActions().find((action) => action.title === '删除')!
    await removeAction.onClick!(makePublish({ route: makeRoute({ id: 1, name: 'gpt-4o' }) }))

    expect(useConfirm).toHaveBeenCalledWith(expect.objectContaining({ title: '删除路由' }))
    expect(deleteRoute).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('openCreate/openEdit: 传给 useDialog 的 area 为 62', () => {
    const { controller, wrapper } = mountController()

    controller.openCreate()
    expect(useDialog).toHaveBeenCalledWith(
      expect.objectContaining({ title: '新建发布', component: expect.anything(), area: 62 }),
    )

    vi.mocked(useDialog).mockClear()
    const editAction = operateActions().find((action) => action.title === '编辑定价')!
    editAction.onClick!(makePublish({ route: makeRoute({ id: 9, name: 'edit-model' }) }))
    expect(useDialog).toHaveBeenCalledWith(
      expect.objectContaining({
        title: '编辑路由定价',
        component: expect.anything(),
        props: { initial: expect.objectContaining({ id: 9, name: 'edit-model' }) },
        area: 62,
      }),
    )

    wrapper.unmount()
  })

  it('列表定价列: image 展示分档最低价起/单档,stt 展示按秒单价,输出列对多模态显示破折号', () => {
    const { wrapper } = mountController()
    const options = useTableMock.mock.calls.at(-1)?.[0] as {
      columns: Array<{ key?: string; render?: (row: PublishData) => unknown }>
    }
    const inputCol = options.columns.find((col) => col.key === 'input_price') as {
      render: (row: PublishData) => string
    }
    const outputCol = options.columns.find((col) => col.key === 'output_price') as {
      render: (row: PublishData) => string
    }

    const imageMulti = makePublish({
      route: makeRoute({
        model_type: 'image',
        image_tiers: [
          { until_edge: 1024, price: '0.1' },
          { until_edge: null, price: '0.2' },
        ],
      }),
    })
    expect(inputCol.render(imageMulti)).toBe('¥0.1/张起（2 档）')
    expect(outputCol.render(imageMulti)).toBe('—')

    const imageSingle = makePublish({
      route: makeRoute({ model_type: 'image', image_tiers: [{ until_edge: null, price: '0.1' }] }),
    })
    expect(inputCol.render(imageSingle)).toBe('¥0.1/张')

    const imageFree = makePublish({
      route: makeRoute({ model_type: 'image', image_tiers: [] }),
    })
    expect(inputCol.render(imageFree)).toBe('免费')

    const stt = makePublish({
      route: makeRoute({ model_type: 'stt', stt_price_per_second: '0.002500' }),
    })
    expect(inputCol.render(stt)).toBe('¥0.0025/秒')
    expect(outputCol.render(stt)).toBe('—')

    const sttFree = makePublish({
      route: makeRoute({ model_type: 'stt', stt_price_per_second: null }),
    })
    expect(inputCol.render(sttFree)).toBe('免费')
    wrapper.unmount()
  })
})
