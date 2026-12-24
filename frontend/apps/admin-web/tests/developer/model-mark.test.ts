// @vitest-environment happy-dom
import { h, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { CubeOutline } from '@vicons/ionicons5'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('vue-router', () => ({ useRouter: () => routerMock }))
vi.mock('@/api/publish', () => ({ listMarketModels: vi.fn() }))
vi.mock('@/api/proxy-endpoint', () => ({ getProxyEndpoint: vi.fn() }))
vi.mock('@/views/model-mark/ModelApiAccessDialog.vue', () => ({ default: { name: 'ModelApiAccessDialogStub' } }))
vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useDialog: vi.fn(),
    copyToClipboard: vi.fn().mockResolvedValue(undefined),
    message: { error: vi.fn(), success: vi.fn() },
  }
})

const routerMock = { push: vi.fn() }

import { copyToClipboard, message, useDialog } from '@repo/hooks'
import { listMarketModels, type RouteData } from '@/api/publish'
import { getProxyEndpoint } from '@/api/proxy-endpoint'
import ModelApiAccessDialog from '@/views/model-mark/ModelApiAccessDialog.vue'
import {
  useStore,
  MODEL_TYPE_ORDER,
  brandIconOf,
  modelIconMetaOf,
  modelTypeMap,
  routeStatusMap,
  formatDecimal,
  formatContextLength,
  formatContextBadge,
  billingRowsOf,
  formatImagePriceSummary,
  formatSttPriceSummary,
  priceSummaryOf,
  modelApiEndpoints,
  buildModelApiGuides,
  type RouteData as StoreRouteData,
} from '@/views/model-mark/useStore'
import { useController } from '@/views/model-mark/useController'

/** 取组件名用于断言命中了哪个品牌 */
const nameOf = (component: unknown) => (component as { name?: string } | null)?.name

function makeRoute(overrides: Partial<RouteData> = {}): RouteData {
  return {
    id: 1,
    name: 'deepseek-v3',
    status: 'published',
    origin: 'manual',
    model_type: 'llm',
    description: 'MoE 大语言模型',
    context_length: 131072,
    tags: ['思考', '工具调用'],
    input_price_per_mtok: '2.000000',
    output_price_per_mtok: '8.000000',
    cached_input_price_per_mtok: null,
    failover_enabled: true,
    failover_max_retries: 2,
    created_at: '2026-01-15T00:00:00Z',
    updated_at: '2026-01-15T00:00:00Z',
    ...overrides,
  }
}

const store = useStore()

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(copyToClipboard).mockResolvedValue(undefined)
  vi.mocked(getProxyEndpoint).mockResolvedValue({
    base_url: 'https://api.example.com',
    proxy_host: '0.0.0.0',
    proxy_port: 8090,
    advertise_url_configured: true,
  })
  vi.mocked(listMarketModels).mockResolvedValue([
    makeRoute({ id: 1, name: 'qwen3.5-max', status: 'unpublished', origin: 'auto', model_type: 'tts', description: null, tags: [] }),
    makeRoute({ id: 2, name: 'deepseek-v3', status: 'published', model_type: 'llm' }),
    makeRoute({ id: 3, name: 'bge-m3', status: 'published', model_type: 'embedding', description: '多语言语义向量', tags: [] }),
  ])
})

describe('model-mark useStore', () => {
  it('fetchModels 拉取全集(含已下架)并填充 records,完成后 loading 回落', async () => {
    const promise = store.fetchModels()
    expect(store.loading.value).toBe(true)
    await promise
    expect(listMarketModels).toHaveBeenCalledTimes(1)
    expect(store.records.value.map((m: StoreRouteData) => m.name)).toEqual([
      'qwen3.5-max',
      'deepseek-v3',
      'bge-m3',
    ])
    expect(store.loading.value).toBe(false)
  })

  it('fetchModels 失败时 loading 也回落(错误向上抛)', async () => {
    vi.mocked(listMarketModels).mockRejectedValue(new Error('boom'))
    await expect(store.fetchModels()).rejects.toThrow('boom')
    expect(store.loading.value).toBe(false)
  })

  it('fetchModels 完成后通知订阅者', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    await store.fetchModels()
    expect(listener).toHaveBeenCalledTimes(1)
    unsubscribe()
  })

  it('常量: modelTypeMap 七类齐全, routeStatusMap 两态', () => {
    expect(Object.keys(modelTypeMap)).toHaveLength(7)
    expect(modelTypeMap.llm).toBe('语言模型')
    expect(routeStatusMap.published).toEqual({ label: '已发布', type: 'success' })
    expect(routeStatusMap.unpublished).toEqual({ label: '已下架', type: 'default' })
  })

  it('formatDecimal 去尾零; formatContextLength 与 formatContextBadge 格式化', () => {
    expect(formatDecimal('2.000000')).toBe('2')
    expect(formatDecimal(null)).toBe('—')
    expect(formatContextLength(131072)).toBe('131,072 tokens')
    expect(formatContextLength(null)).toBe('—')
    expect(formatContextBadge(131072)).toBe('128K')
    expect(formatContextBadge(32768)).toBe('32K')
    expect(formatContextBadge(1000000)).toBe('1M')
    expect(formatContextBadge(1048576)).toBe('1M')
    expect(formatContextBadge(512)).toBe('512')
    expect(formatContextBadge(null)).toBeNull()
  })

  it('brandIconOf 按名称识别品牌家族,未命中回退通用立方体图标', () => {
    expect(nameOf(brandIconOf('deepseek-v3'))).toBe('BrandDeepSeek')
    expect(nameOf(brandIconOf('qwen3.5-max'))).toBe('BrandQwen')
    expect(nameOf(brandIconOf('Kimi-K2-Instruct'))).toBe('BrandKimi')
    expect(brandIconOf('bge-m3')).toBe(CubeOutline)
    expect(brandIconOf('')).toBe(CubeOutline)
  })

  it('modelIconMetaOf 优先品牌 Logo,未命中按 7 类模型映射互不重复的专属默认图标与色系', () => {
    const qwen = modelIconMetaOf({ name: 'Qwen-Image-2.1', model_type: 'image' })
    expect(nameOf(qwen.icon)).toBe('BrandQwen')
    expect(qwen.tone).toBe('brand')
    expect(qwen.isBrand).toBe(true)

    const resolved = MODEL_TYPE_ORDER.map((type) => modelIconMetaOf({ name: 'custom-model', model_type: type }))
    expect(new Set(resolved.map((item) => nameOf(item.icon))).size).toBe(7)
    expect(new Set(resolved.map((item) => item.tone)).size).toBe(7)
    expect(resolved.every((item) => !item.isBrand)).toBe(true)

    expect(nameOf(modelIconMetaOf({ name: 'sd-turbo', model_type: 'image' }).icon)).toBe('ModelIconImage')
    expect(modelIconMetaOf({ name: 'sd-turbo', model_type: 'image' }).tone).toBe('image')
    expect(nameOf(modelIconMetaOf({ name: 'whisper-small', model_type: 'stt' }).icon)).toBe('ModelIconStt')
    expect(modelIconMetaOf({ name: 'whisper-small', model_type: 'stt' }).tone).toBe('stt')
    expect(nameOf(modelIconMetaOf({ name: 'cosyvoice', model_type: 'tts' }).icon)).toBe('ModelIconTts')
    expect(modelIconMetaOf({ name: 'cosyvoice', model_type: 'tts' }).tone).toBe('tts')
  })

  it('priceSummaryOf 统一单行定价口径(未定价统一免费)', () => {
    expect(
      priceSummaryOf(makeRoute({ model_type: 'image', image_tiers: [] })),
    ).toMatchObject({ text: '免费', unit: '', isFree: true })

    expect(
      priceSummaryOf(
        makeRoute({
          model_type: 'image',
          image_tiers: [
            { until_edge: 1024, price: '0.100000' },
            { until_edge: null, price: '0.200000' },
          ],
        }),
      ),
    ).toMatchObject({ text: '¥0.1', unit: '/ 张起', isFree: false })

    expect(
      priceSummaryOf(makeRoute({ model_type: 'stt', stt_price_per_second: '0.002500' })),
    ).toMatchObject({ text: '¥0.0025', unit: '/ 秒', isFree: false })

    expect(
      priceSummaryOf(
        makeRoute({
          model_type: 'llm',
          input_price_per_mtok: null,
          output_price_per_mtok: null,
        }),
      ),
    ).toMatchObject({ text: '免费', unit: '', isFree: true })

    expect(
      priceSummaryOf(
        makeRoute({
          model_type: 'llm',
          input_price_per_mtok: '2.000000',
          output_price_per_mtok: '8.000000',
        }),
      ),
    ).toMatchObject({ text: '入 ¥2 · 出 ¥8', unit: '/ 百万 tokens', isFree: false })

    expect(
      priceSummaryOf(
        makeRoute({
          model_type: 'embedding',
          input_price_per_mtok: '0.500000',
          output_price_per_mtok: null,
        }),
      ),
    ).toMatchObject({ text: '¥0.5', unit: '/ 百万 tokens', isFree: false })
  })

  it('图片/STT/TTS 定价摘要与计费明细行按模型类型展示', () => {
    expect(formatImagePriceSummary(null)).toBe('免费')
    expect(formatImagePriceSummary([{ until_edge: 1024, price: '0.100000' }])).toBe('¥0.1/张')
    expect(
      formatImagePriceSummary([
        { until_edge: 1024, price: '0.100000' },
        { until_edge: null, price: '0.200000' },
      ]),
    ).toBe('¥0.1/张起')
    expect(formatSttPriceSummary(null)).toBe('免费')
    expect(formatSttPriceSummary('0.002500')).toBe('¥0.0025 / 秒')

    const imageRows = billingRowsOf(
      makeRoute({
        model_type: 'image',
        image_tiers: [
          { until_edge: null, price: '0.2' },
          { until_edge: 1024, price: '0.1' },
        ],
      }),
    )
    expect(imageRows).toEqual([
      { dimension: '≤ 1024px', price: '¥0.1 / 张', desc: '按图片长边分档计费' },
      { dimension: '> 1024px（不限）', price: '¥0.2 / 张', desc: '超过上一档长边按兜底价计费' },
    ])

    const fallbackOnly = billingRowsOf(
      makeRoute({ model_type: 'image', image_tiers: [{ until_edge: null, price: '0.3' }] }),
    )
    expect(fallbackOnly[0]).toMatchObject({ dimension: '全尺寸', price: '¥0.3 / 张' })

    const imageFree = billingRowsOf(makeRoute({ model_type: 'image', image_tiers: [] }))
    expect(imageFree[0]).toMatchObject({ dimension: '图片生成', price: '免费' })

    const sttRows = billingRowsOf(
      makeRoute({ model_type: 'stt', stt_price_per_second: '0.002500' }),
    )
    expect(sttRows[0]).toMatchObject({ dimension: '语音识别时长', price: '¥0.0025 / 秒' })
    const sttFree = billingRowsOf(makeRoute({ model_type: 'stt', stt_price_per_second: null }))
    expect(sttFree[0].price).toBe('免费')

    const ttsRows = billingRowsOf(
      makeRoute({
        model_type: 'tts',
        input_price_per_mtok: '2.000000',
        output_price_per_mtok: '8.000000',
      }),
    )
    expect(ttsRows.map((row) => row.price)).toEqual(['¥2 / 百万 tokens', '¥8 / 百万 tokens'])
  })

  it('modelApiEndpoints: 按 model_type 动态展示支持接口', () => {
    expect(modelApiEndpoints(makeRoute({ model_type: 'image' })).map((item) => item.path)).toEqual([
      'POST /v1/images/generations',
      'POST /v1/images/edits',
    ])
    expect(modelApiEndpoints(makeRoute({ model_type: 'tts' })).map((item) => item.path)).toEqual([
      'POST /v1/audio/speech',
      'POST /v1/audio/voices',
      'GET /v1/audio/voices',
      'DELETE /v1/audio/voices/{id}',
    ])
    expect(modelApiEndpoints(makeRoute({ model_type: 'stt' })).map((item) => item.path)).toEqual([
      'POST /v1/audio/transcriptions',
      'POST /v1/audio/translations',
    ])
    expect(
      modelApiEndpoints(makeRoute({ model_type: 'embedding' })).map((item) => item.path),
    ).toEqual(['POST /v1/embeddings'])
    expect(
      modelApiEndpoints(makeRoute({ model_type: 'rerank' })).map((item) => item.path),
    ).toEqual(['POST /v1/rerank'])
    expect(modelApiEndpoints(makeRoute({ model_type: 'llm' })).map((item) => item.path)).toEqual([
      'POST /v1/chat/completions',
      'POST /v1/responses',
      'POST /v1/messages',
    ])
  })

  it('buildModelApiGuides: 按模型类型与协议生成 Base URL 及 cURL/Python/Node.js 示例', () => {
    const guides = buildModelApiGuides(
      makeRoute({ name: 'deepseek-v3', model_type: 'multimodal' }),
      'https://api.example.com/',
    )
    expect(guides.map((item) => item.key)).toEqual([
      'openai-chat',
      'openai-responses',
      'anthropic-messages',
    ])
    expect(guides[0].baseUrl).toBe('https://api.example.com/v1')
    expect(guides[2].baseUrl).toBe('https://api.example.com')
    expect(guides[0].snippets.curl).toContain('$LLMPOD_API_KEY')
    expect(guides[0].snippets.python).toContain('LLMPOD_API_KEY')
    expect(guides[0].snippets.nodejs).toContain('LLMPOD_API_KEY')
  })
})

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

describe('model-mark useController', () => {
  it('挂载后默认全量展示且已发布排在最前并支持按状态分区(方案 A)', async () => {
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(controller.loading.value).toBe(false))
    expect(controller.filtered.value.map((m) => m.name)).toEqual([
      'deepseek-v3',
      'bge-m3',
      'qwen3.5-max',
    ])
    expect(controller.shouldGroupByStatus.value).toBe(true)
    expect(controller.publishedFiltered.value.map((m) => m.name)).toEqual([
      'deepseek-v3',
      'bge-m3',
    ])
    expect(controller.unpublishedFiltered.value.map((m) => m.name)).toEqual(['qwen3.5-max'])
    expect(controller.statusOptions.value).toEqual([
      { value: 'all', label: '全部', count: 3 },
      { value: 'published', label: '已发布', count: 2 },
      { value: 'unpublished', label: '已下架', count: 1 },
    ])

    // 切到单一状态时不重复分区
    controller.selectedStatus.value = 'published'
    expect(controller.shouldGroupByStatus.value).toBe(false)
    wrapper.unmount()
  })

  it('状态与类别联动筛选:切换状态后自动回落失效类别并支持一键重置', async () => {
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(controller.loading.value).toBe(false))

    // 仅展示实际存在的类型(llm / tts / embedding)
    expect(controller.typeOptions.value.map((o) => `${o.value}:${o.count}`)).toEqual([
      'all:3',
      'llm:1',
      'tts:1',
      'embedding:1',
    ])

    controller.selectedType.value = 'tts'
    expect(controller.filtered.value.map((m) => m.name)).toEqual(['qwen3.5-max'])

    // 切到已发布时 tts 数量为 0,自动回退到全部类型,避免落入空白页
    controller.selectedStatus.value = 'published'
    await nextTick()
    expect(controller.selectedType.value).toBe('all')
    expect(controller.filtered.value.map((m) => m.name)).toEqual(['deepseek-v3', 'bge-m3'])
    expect(controller.hasActiveFilters.value).toBe(true)

    controller.resetFilters()
    expect(controller.selectedStatus.value).toBe('all')
    expect(controller.selectedType.value).toBe('all')
    expect(controller.keyword.value).toBe('')
    expect(controller.hasActiveFilters.value).toBe(false)
    wrapper.unmount()
  })

  it('关键词支持按模型名、描述、能力标签与类型中文名本地过滤(大小写不敏感)', async () => {
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(controller.loading.value).toBe(false))

    controller.keyword.value = 'DEEPSEEK'
    expect(controller.filtered.value.map((m) => m.name)).toEqual(['deepseek-v3'])

    controller.keyword.value = '工具调用'
    expect(controller.filtered.value.map((m) => m.name)).toEqual(['deepseek-v3'])

    controller.keyword.value = '语义向量'
    expect(controller.filtered.value.map((m) => m.name)).toEqual(['bge-m3'])

    controller.keyword.value = '语音合成'
    expect(controller.filtered.value.map((m) => m.name)).toEqual(['qwen3.5-max'])

    controller.keyword.value = '不存在的模型xyz'
    expect(controller.filtered.value).toHaveLength(0)

    controller.keyword.value = ''
    expect(controller.filtered.value.length).toBe(3)
    wrapper.unmount()
  })

  it('copyModelName 复制模型名并反馈状态,失败时提示错误', async () => {
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(controller.loading.value).toBe(false))
    const model = controller.filtered.value[0] as RouteData

    await controller.copyModelName(model)
    expect(copyToClipboard).toHaveBeenCalledWith(model.name)
    expect(controller.copiedModelId.value).toBe(model.id)
    expect(message.success).toHaveBeenCalledTimes(1)

    vi.mocked(copyToClipboard).mockRejectedValueOnce(new Error('denied'))
    await controller.copyModelName(model)
    expect(message.error).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('openDetail 锁定当前模型并打开抽屉', async () => {
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(controller.loading.value).toBe(false))
    const model = controller.filtered.value[0] as RouteData
    controller.openDetail(model)
    expect(controller.activeModel.value).toBe(model)
    expect(controller.detailDrawerShow.value).toBe(true)
    wrapper.unmount()
  })

  it('openApiAccess 通过 useDialog 打开接入示例弹窗且支持复制模型名', async () => {
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(controller.loading.value).toBe(false))
    const model = controller.filtered.value[0] as RouteData

    controller.openApiAccess(model)
    expect(useDialog).toHaveBeenCalledTimes(1)
    const dialogOpts = vi.mocked(useDialog).mock.calls[0][0]
    expect(dialogOpts).toMatchObject({
      component: ModelApiAccessDialog,
      props: { model },
      area: 56,
      btn: false,
      dialogProps: { maskClosable: true },
    })

    const titleWrapper = mount({ render: dialogOpts.title as () => ReturnType<typeof h> })
    expect(titleWrapper.text()).toContain(model.name)
    await titleWrapper.find('button').trigger('click')
    expect(copyToClipboard).toHaveBeenCalledWith(model.name)
    titleWrapper.unmount()
    wrapper.unmount()
  })

  it('goPlayground 跳转带模型名,embedding / rerank 携带对应 tab', async () => {
    const { controller, wrapper } = mountController()
    await nextTick()
    controller.goPlayground(makeRoute({ name: 'deepseek-v3' }))
    expect(routerMock.push).toHaveBeenCalledWith({
      name: 'playground',
      query: { model: 'deepseek-v3' },
    })
    controller.goPlayground(makeRoute({ name: 'bge-m3', model_type: 'embedding' }))
    expect(routerMock.push).toHaveBeenCalledWith({
      name: 'playground',
      query: { model: 'bge-m3', tab: 'embedding' },
    })
    controller.goPlayground(makeRoute({ name: 'bge-reranker-v2-m3', model_type: 'rerank' }))
    expect(routerMock.push).toHaveBeenCalledWith({
      name: 'playground',
      query: { model: 'bge-reranker-v2-m3', tab: 'rerank' },
    })
    wrapper.unmount()
  })
})
