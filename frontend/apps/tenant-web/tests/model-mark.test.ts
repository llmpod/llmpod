// @vitest-environment happy-dom
import { h, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { CubeOutline } from '@vicons/ionicons5'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('vue-router', () => ({ useRouter: () => routerMock }))
vi.mock('@/api/model', () => ({ listTenantModels: vi.fn() }))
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

import {
  copyToClipboard,
  engineBrandIcon,
  gpuBrandIcon,
  message,
  protocolBrandIcon,
  useDialog,
} from '@repo/hooks'
import { listTenantModels, type RouteData } from '@/api/model'
import { getProxyEndpoint } from '@/api/proxy-endpoint'
import ModelApiAccessDialog from '@/views/model-mark/ModelApiAccessDialog.vue'
import ModelApiAccessPanel from '@/views/model-mark/ModelApiAccessPanel.vue'
import {
  useStore,
  MODEL_TYPE_ORDER,
  brandIconOf,
  modelIconMetaOf,
  modelTypeMap,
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
    tags: ['思考'],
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
  vi.mocked(listTenantModels).mockResolvedValue([
    makeRoute({ id: 1, name: 'deepseek-v3', model_type: 'llm' }),
    makeRoute({ id: 2, name: 'qwen3.5-max', model_type: 'image', input_price_per_mtok: null, description: '文生图模型', tags: ['图像生成'] }),
    makeRoute({ id: 3, name: 'bge-m3', model_type: 'embedding', description: '多语言检索向量', tags: [], failover_enabled: false, failover_max_retries: 0 }),
  ])
})

describe('model-mark useStore', () => {
  it('fetchModels 拉取全量并填充 records,完成后 loading 回落', async () => {
    const promise = store.fetchModels()
    expect(store.loading.value).toBe(true)
    await promise
    expect(listTenantModels).toHaveBeenCalledTimes(1)
    expect(store.records.value.map((m: StoreRouteData) => m.name)).toEqual([
      'deepseek-v3',
      'qwen3.5-max',
      'bge-m3',
    ])
    expect(store.loading.value).toBe(false)
  })

  it('fetchModels 失败时 loading 也回落(错误向上抛)', async () => {
    vi.mocked(listTenantModels).mockRejectedValue(new Error('boom'))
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

  it('fetchProxyEndpoint 失败静默;成功后填充 base_url(去尾斜杠)且不再重复请求', async () => {
    // 先失败:不抛错,值保持 null
    vi.mocked(getProxyEndpoint).mockRejectedValueOnce(new Error('boom'))
    await expect(store.fetchProxyEndpoint()).resolves.toBeUndefined()
    expect(store.proxyBaseUrl.value).toBeNull()

    // 再成功:填充并去尾斜杠
    vi.mocked(getProxyEndpoint).mockResolvedValue({
      base_url: 'https://api.example.com/',
      proxy_host: '0.0.0.0',
      proxy_port: 8090,
      advertise_url_configured: true,
    })
    await store.fetchProxyEndpoint()
    expect(store.proxyBaseUrl.value).toBe('https://api.example.com')

    // 成功后 loaded,重复调用不再发请求(值不被覆盖)
    vi.mocked(getProxyEndpoint).mockClear()
    await store.fetchProxyEndpoint()
    expect(getProxyEndpoint).not.toHaveBeenCalled()
  })

  it('modelTypeMap: 七类模型类别文案齐全', () => {
    expect(Object.keys(modelTypeMap)).toHaveLength(7)
    expect(modelTypeMap.llm).toBe('语言模型')
    expect(modelTypeMap.image).toBe('图像生成')
  })

  it('formatContextLength 与 formatContextBadge 格式化', () => {
    expect(formatContextLength(131072)).toBe('131,072 tokens')
    expect(formatContextLength(1000000)).toBe('1,000,000 tokens')
    expect(formatContextLength(null)).toBe('—')
    expect(formatContextBadge(131072)).toBe('128K')
    expect(formatContextBadge(1000000)).toBe('1M')
    expect(formatContextBadge(null)).toBeNull()
  })

  it('brandIconOf 按名称识别品牌家族,未命中回退通用立方体图标', () => {
    expect(nameOf(brandIconOf('deepseek-v3'))).toBe('BrandDeepSeek')
    expect(nameOf(brandIconOf('qwen3.5-max'))).toBe('BrandQwen')
    expect(nameOf(brandIconOf('GLM-4-Plus'))).toBe('BrandGlm')
    expect(brandIconOf('bge-m3')).toBe(CubeOutline)
    expect(brandIconOf('')).toBe(CubeOutline)
  })

  it('modelIconMetaOf 优先品牌 Logo,未命中按 7 类模型映射互不重复的专属默认图标与色系', () => {
    expect(nameOf(modelIconMetaOf({ name: 'deepseek-v3', model_type: 'llm' }).icon)).toBe(
      'BrandDeepSeek',
    )
    const resolved = MODEL_TYPE_ORDER.map((type) =>
      modelIconMetaOf({ name: 'custom-model', model_type: type }),
    )
    expect(new Set(resolved.map((item) => nameOf(item.icon))).size).toBe(7)
    expect(new Set(resolved.map((item) => item.tone)).size).toBe(7)

    expect(nameOf(modelIconMetaOf({ name: 'sd-turbo', model_type: 'image' }).icon)).toBe(
      'ModelIconImage',
    )
    expect(modelIconMetaOf({ name: 'sd-turbo', model_type: 'image' }).tone).toBe('image')
    expect(nameOf(modelIconMetaOf({ name: 'whisper-small', model_type: 'stt' }).icon)).toBe(
      'ModelIconStt',
    )
    expect(modelIconMetaOf({ name: 'whisper-small', model_type: 'stt' }).tone).toBe('stt')
  })

  it('priceSummaryOf 统一单行定价口径', () => {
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
  })

  it('gpuBrandIcon 同步支持 AMD/ROCm/Instinct/Radeon 关键词识别', () => {
    expect(nameOf(gpuBrandIcon('AMD Radeon AI PRO R9700'))).toBe('BrandAmd')
    expect(nameOf(gpuBrandIcon('Instinct MI300X'))).toBe('BrandAmd')
    expect(nameOf(gpuBrandIcon('Radeon RX 9070 XT'))).toBe('BrandAmd')
    expect(nameOf(gpuBrandIcon('gfx1201', 'rocm'))).toBe('BrandAmd')
  })

  it('engineBrandIcon 同步支持 MindIE 关键词识别', () => {
    expect(nameOf(engineBrandIcon('MindIE'))).toBe('BrandMindie')
    expect(nameOf(engineBrandIcon('mindie'))).toBe('BrandMindie')
    expect(nameOf(engineBrandIcon('Ascend Serving', 'mind-ie'))).toBe('BrandMindie')
  })

  it('protocolBrandIcon 同步支持 OpenAI/Anthropic 协议图标识别', () => {
    expect(nameOf(protocolBrandIcon('openai'))).toBe('BrandOpenai')
    expect(nameOf(protocolBrandIcon('anthropic'))).toBe('BrandClaude')
    expect(protocolBrandIcon('unknown')).toBeNull()
  })

  it('图片/STT/TTS 定价摘要与计费明细行按模型类型展示', () => {
    expect(formatImagePriceSummary([{ until_edge: 1024, price: '0.100000' }])).toBe('¥0.1/张')
    expect(
      formatImagePriceSummary([
        { until_edge: 1024, price: '0.1' },
        { until_edge: null, price: '0.2' },
      ]),
    ).toBe('¥0.1/张起')
    expect(formatSttPriceSummary('0.002500')).toBe('¥0.0025 / 秒')

    const imageRows = billingRowsOf(
      makeRoute({
        model_type: 'image',
        image_tiers: [
          { until_edge: 1024, price: '0.1' },
          { until_edge: null, price: '0.2' },
        ],
      }),
    )
    expect(imageRows.map((row) => `${row.dimension}:${row.price}`)).toEqual([
      '≤ 1024px:¥0.1 / 张',
      '> 1024px（不限）:¥0.2 / 张',
    ])
    const sttRows = billingRowsOf(
      makeRoute({ model_type: 'stt', stt_price_per_second: '0.002500' }),
    )
    expect(sttRows[0].price).toBe('¥0.0025 / 秒')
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
  })

  it('buildModelApiGuides: 按模型类型与协议生成 Base URL(OpenAI 含 /v1, Anthropic 去 /v1)与三语言接入示例', () => {
    const llmGuides = buildModelApiGuides(
      makeRoute({ name: 'deepseek-v4-flash', model_type: 'llm' }),
      'https://api.example.com/',
    )
    expect(llmGuides.map((item) => item.key)).toEqual([
      'openai-chat',
      'openai-responses',
      'anthropic-messages',
    ])
    expect(llmGuides[0]).toMatchObject({
      title: 'OpenAI Chat Completions',
      baseUrl: 'https://api.example.com/v1',
      displayBaseUrl: 'https://api.example.com/v1',
      endpoint: 'POST /v1/chat/completions',
    })
    expect(llmGuides[0].snippets.curl).toContain("curl 'https://api.example.com/v1/chat/completions'")
    expect(llmGuides[0].snippets.curl).toContain('$LLMPOD_API_KEY')
    expect(llmGuides[0].snippets.curl).toContain('"deepseek-v4-flash"')
    expect(llmGuides[0].snippets.python).toContain('base_url="https://api.example.com/v1"')
    expect(llmGuides[0].snippets.nodejs).toContain('baseURL: "https://api.example.com/v1"')

    expect(llmGuides[2]).toMatchObject({
      title: 'Anthropic Messages',
      baseUrl: 'https://api.example.com',
      displayBaseUrl: 'https://api.example.com',
      endpoint: 'POST /v1/messages',
    })
    expect(llmGuides[2].snippets.curl).toContain("curl 'https://api.example.com/v1/messages'")
    expect(llmGuides[2].snippets.python).toContain('base_url="https://api.example.com"')
    expect(llmGuides[2].snippets.nodejs).toContain('baseURL: "https://api.example.com"')

    // 未获取到网关地址时展示加载占位,代码示例回落 https://your-gateway
    const pendingGuides = buildModelApiGuides(
      makeRoute({ name: 'bge-m3', model_type: 'embedding' }),
      null,
    )
    expect(pendingGuides).toHaveLength(1)
    expect(pendingGuides[0].baseUrl).toBe('')
    expect(pendingGuides[0].displayBaseUrl).toBe('接入地址加载中…')
    expect(pendingGuides[0].snippets.curl).toContain('https://your-gateway/v1/embeddings')

    // 图像 / TTS / STT / Rerank 各协议齐全
    expect(
      buildModelApiGuides(makeRoute({ model_type: 'image' }), 'https://api.example.com').map(
        (item) => item.key,
      ),
    ).toEqual(['images-generations', 'images-edits'])
    expect(
      buildModelApiGuides(makeRoute({ model_type: 'tts' }), 'https://api.example.com')[0].endpoint,
    ).toBe('POST /v1/audio/speech')
    expect(
      buildModelApiGuides(makeRoute({ model_type: 'stt' }), 'https://api.example.com').map(
        (item) => item.key,
      ),
    ).toEqual(['audio-transcriptions', 'audio-translations'])
    expect(
      buildModelApiGuides(makeRoute({ model_type: 'rerank' }), 'https://api.example.com')[0]
        .endpoint,
    ).toBe('POST /v1/rerank')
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
  it('挂载后自动拉取,filtered 即全量并按实际类型生成分类胶囊', async () => {
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(controller.loading.value).toBe(false))
    expect(controller.filtered.value.length).toBe(3)
    expect(controller.typeOptions.value.map((o) => `${o.value}:${o.count}`)).toEqual([
      'all:3',
      'llm:1',
      'image:1',
      'embedding:1',
    ])
    wrapper.unmount()
  })

  it('支持按模型类别筛选并一键重置筛选条件', async () => {
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(controller.loading.value).toBe(false))

    controller.selectedType.value = 'image'
    expect(controller.filtered.value.map((m) => m.name)).toEqual(['qwen3.5-max'])
    expect(controller.hasActiveFilters.value).toBe(true)

    controller.resetFilters()
    expect(controller.selectedType.value).toBe('all')
    expect(controller.keyword.value).toBe('')
    expect(controller.hasActiveFilters.value).toBe(false)
    expect(controller.filtered.value.length).toBe(3)
    wrapper.unmount()
  })

  it('关键词按模型名/描述/标签/类型本地过滤(大小写不敏感),无结果为空', async () => {
    const { controller, wrapper } = mountController()
    await vi.waitFor(() => expect(controller.loading.value).toBe(false))

    controller.keyword.value = 'DEEPSEEK'
    expect(controller.filtered.value.map((m) => m.name)).toEqual(['deepseek-v3'])

    controller.keyword.value = '检索向量'
    expect(controller.filtered.value.map((m) => m.name)).toEqual(['bge-m3'])

    controller.keyword.value = '图像生成'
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

  it('openApiAccess 通过 useDialog 打开接入示例弹窗且标题支持快捷复制模型名', async () => {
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
    expect(typeof dialogOpts.title).toBe('function')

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

  it('ModelApiAccessPanel 支持切换 cURL / Python / Node.js 与复制 Base URL / 接入示例', async () => {
    vi.mocked(getProxyEndpoint).mockResolvedValue({
      base_url: 'https://api.example.com/',
      proxy_host: '0.0.0.0',
      proxy_port: 8090,
      advertise_url_configured: true,
    })
    await store.fetchProxyEndpoint()

    const model = makeRoute({ name: 'deepseek-v3', model_type: 'llm' })
    const wrapper = mount(ModelApiAccessPanel, { props: { model } })
    await nextTick()

    expect(wrapper.text()).toContain('OpenAI Chat Completions')
    expect(wrapper.text()).toContain("curl 'https://api.example.com/v1/chat/completions'")
    expect(wrapper.text()).toContain('LLMPOD_API_KEY')
    expect(wrapper.find('pre.api-code-pre').classes()).toContain('h-[28rem]')

    // 切换 Python 与 Node.js 标签
    const tabs = wrapper.findAll('[role="tab"]')
    expect(tabs.map((tab) => tab.text())).toEqual(['cURL', 'Python', 'Node.js'])
    await tabs[1].trigger('click')
    expect(wrapper.text()).toContain('from openai import OpenAI')
    await tabs[2].trigger('click')
    expect(wrapper.text()).toContain("import OpenAI from 'openai'")

    // 复制 Base URL 与接入示例
    const copyBtns = wrapper
      .findAll('button')
      .filter((btn) => btn.text().includes('复制'))
    await copyBtns[0].trigger('click')
    expect(copyToClipboard).toHaveBeenCalledWith('https://api.example.com/v1')
    await copyBtns[1].trigger('click')
    expect(copyToClipboard).toHaveBeenCalledWith(
      expect.stringContaining('client.chat.completions.create'),
    )

    wrapper.unmount()
  })
})
