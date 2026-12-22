// @vitest-environment happy-dom
import { h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const routerState = vi.hoisted(() => ({
  query: {} as Record<string, unknown>,
  replace: vi.fn(),
  push: vi.fn(),
}))

vi.mock('@repo/naive-ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/naive-ui')>()
  return {
    ...actual,
    createChatSender: vi.fn(() => ({ send: vi.fn() })),
    createImageSender: vi.fn(() => vi.fn()),
    createAudioSender: vi.fn(() => ({
      transcribe: vi.fn(),
      synthesize: vi.fn(),
      cloneVoice: vi.fn(),
    })),
    createEmbeddingSender: vi.fn(() => vi.fn()),
    createRerankSender: vi.fn(() => vi.fn()),
    createVideoSender: vi.fn(() => vi.fn()),
  }
})
vi.mock('@repo/hooks', () => ({ message: { error: vi.fn() } }))
vi.mock('vue-router', () => ({
  useRoute: () => ({ query: routerState.query }),
  useRouter: () => ({ replace: routerState.replace, push: routerState.push }),
}))
vi.mock('@/api/publish', () => ({ listPublishes: vi.fn() }))
vi.mock('@/api/endpoint', () => ({ listEndpoints: vi.fn() }))
vi.mock('@/store/auth', () => {
  const auth = { token: '' }
  return { useAuthStore: () => auth, __auth: auth }
})

import {
  createAudioSender,
  createChatSender,
  createEmbeddingSender,
  createImageSender,
  createRerankSender,
} from '@repo/naive-ui'
import { message } from '@repo/hooks'
import { listEndpoints } from '@/api/endpoint'
import { listPublishes } from '@/api/publish'
import * as authModule from '@/store/auth'
import { searchTabs } from '@/views/playground/tabs'
import { useController } from '@/views/playground/useController'

const auth = (authModule as unknown as { __auth: { token: string } }).__auth

const publishFixtures = [
  {
    route: {
      name: 'deepseek-v3',
      status: 'published',
      model_type: 'llm',
      context_length: 65536,
      tags: ['思考'],
    },
    bindings: [],
  },
  {
    route: {
      name: 'qwen-vl',
      status: 'published',
      model_type: 'multimodal',
      context_length: null,
      tags: [],
    },
    bindings: [],
  },
  {
    route: { name: 'bge-m3', status: 'published', model_type: 'embedding', tags: [] },
    bindings: [],
  },
  {
    route: { name: 'offline-model', status: 'unpublished', model_type: 'llm', tags: [] },
    bindings: [],
  },
]

beforeEach(() => {
  vi.clearAllMocks()
  routerState.query = {}
  auth.token = 'admin-session-token'
  vi.mocked(listPublishes).mockResolvedValue(publishFixtures as never)
  vi.mocked(listEndpoints).mockResolvedValue([] as never)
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

/** 从 createChatSender 调用参数中取出鉴权与地址选项。 */
function senderOptions() {
  return vi.mocked(createChatSender).mock.calls[0][0] as {
    baseURL: () => string
    getToken: () => string
  }
}

describe('playground useController', () => {
  it('onMounted 拉取模型列表:已发布 ∩ 可在线调试类别,取路由名', async () => {
    const { controller, wrapper } = mountController()
    await flushPromises()

    expect(controller.models.value.map((item) => item.value)).toEqual([
      'deepseek-v3',
      'qwen-vl',
      'bge-m3',
    ])
    // 模型元数据透传:切换模型时自动填充思考强度
    expect(controller.models.value[0]).toMatchObject({
      label: 'deepseek-v3',
      reasoning: true,
    })
    expect(controller.models.value[1]).toMatchObject({ reasoning: false })
    expect(controller.models.value[2]).toMatchObject({ mode: 'embedding', modelType: 'embedding' })
    expect(message.error).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('sender 直连控制面本地转发:baseURL 挂 admin inference,token 取会话态', async () => {
    const { controller, wrapper } = mountController()
    await flushPromises()

    expect(createChatSender).toHaveBeenCalledTimes(1)
    const options = senderOptions()
    // 与 BFF 同源约定:origin + /api/v1/admin/inference(SDK 需绝对地址)
    expect(options.baseURL()).toBe(`${window.location.origin}/api/v1/admin/inference`)
    // 鉴权走管理员会话 token,且发送时刻动态解析(登录态变化可跟随)
    expect(options.getToken()).toBe('admin-session-token')
    auth.token = 'refreshed-token'
    expect(options.getToken()).toBe('refreshed-token')

    // 管理端不再装配 API Key 选择
    expect('apiKeys' in controller).toBe(false)
    expect('apiKey' in controller).toBe(false)
    wrapper.unmount()
  })

  it('模型列表加载失败时提示错误,models 保持为空', async () => {
    vi.mocked(listPublishes).mockRejectedValue(new Error('network'))

    const { controller, wrapper } = mountController()
    await flushPromises()

    expect(controller.models.value).toEqual([])
    expect(message.error).toHaveBeenCalledWith('模型列表加载失败,请稍后重试')
    wrapper.unmount()
  })

  it('多模态扩展:同时纳入已发布的图像、语音(stt/tts)、向量与重排模型,隐藏视频并按 ?tab= 同步工坊', async () => {
    routerState.query = { tab: 'audio' }
    vi.mocked(listPublishes).mockResolvedValue([
      ...publishFixtures,
      {
        route: { name: 'flux-pro', status: 'published', model_type: 'image', tags: ['图像生成'] },
        bindings: [],
      },
      {
        route: { name: 'whisper-v3', status: 'published', model_type: 'stt', tags: [] },
        bindings: [],
      },
      {
        route: { name: 'qwen3-tts', status: 'published', model_type: 'tts', tags: [] },
        bindings: [],
      },
      {
        route: { name: 'bge-reranker-v2-m3', status: 'published', model_type: 'rerank', tags: [] },
        bindings: [],
      },
      {
        route: { name: 'wan2.2', status: 'published', model_type: 'video', tags: [] },
        bindings: [],
      },
    ] as never)

    const { controller, wrapper } = mountController()
    await flushPromises()

    expect(controller.activeMode.value).toBe('audio')
    expect(controller.models.value.map((m) => `${m.value}:${m.mode}`)).toEqual([
      'deepseek-v3:chat',
      'qwen-vl:chat',
      'bge-m3:embedding',
      'flux-pro:image',
      'whisper-v3:audio',
      'qwen3-tts:audio',
      'bge-reranker-v2-m3:rerank',
    ])
    expect(createImageSender).toHaveBeenCalledTimes(1)
    expect(createAudioSender).toHaveBeenCalledTimes(1)
    expect(createEmbeddingSender).toHaveBeenCalledTimes(1)
    expect(createRerankSender).toHaveBeenCalledTimes(1)
    expect(createAudioSender).toHaveBeenCalledWith(
      expect.objectContaining({ sharedPlatformKey: true }),
    )

    controller.activeMode.value = 'embedding'
    expect(routerState.replace).toHaveBeenCalledWith({ query: { tab: 'embedding' } })

    controller.activeMode.value = 'rerank'
    expect(routerState.replace).toHaveBeenCalledWith({ query: { tab: 'rerank' } })

    controller.activeMode.value = 'image'
    expect(routerState.replace).toHaveBeenCalledWith({ query: { tab: 'image' } })

    controller.goModelRelease()
    expect(routerState.push).toHaveBeenCalledWith({ name: 'model-release' })

    wrapper.unmount()

    // 视频生成页已隐藏:?tab=video 挂载时自动回退到 chat,且全局搜索不含 video
    routerState.query = { tab: 'video' }
    const hidden = mountController()
    await flushPromises()
    expect(hidden.controller.activeMode.value).toBe('chat')
    expect(searchTabs.map((t) => t.tab)).toEqual(['image', 'audio', 'embedding', 'rerank'])
    const audioTab = searchTabs.find((t) => t.tab === 'audio')
    const imageTab = searchTabs.find((t) => t.tab === 'image')
    expect(audioTab?.keywords).toEqual(
      expect.arrayContaining([
        '语音翻译',
        '音色管理',
        '音色上传',
        '参考音频',
        '音色设计',
        '音色复刻',
      ]),
    )
    expect(audioTab?.keywords).not.toEqual(
      expect.arrayContaining(['realtime', '实时转录', '实时语音转录', '实时语音通话']),
    )
    expect(imageTab?.keywords).toEqual(expect.arrayContaining(['图生图', '图片编辑']))
    hidden.wrapper.unmount()
  })

  it('关联来源端点聚合实例健康态与框架标识,端点接口失败时降级不影响模型加载', async () => {
    vi.mocked(listPublishes).mockResolvedValue([
      {
        route: { name: 'flux-pro', status: 'published', model_type: 'image', tags: [] },
        bindings: [{ id: 1, route_id: 1, endpoint_id: 101, weight: 1, priority: 10, enabled: true }],
      },
      {
        route: { name: 'whisper-v3', status: 'published', model_type: 'stt', tags: [] },
        bindings: [{ id: 2, route_id: 2, endpoint_id: 102, weight: 1, priority: 10, enabled: true }],
      },
      {
        route: { name: 'broken-img', status: 'published', model_type: 'image', tags: [] },
        bindings: [{ id: 3, route_id: 3, endpoint_id: 103, weight: 1, priority: 10, enabled: true }],
      },
    ] as never)
    vi.mocked(listEndpoints).mockResolvedValue([
      { id: 101, engine_type: 'vllm', health_status: 'healthy', enabled: true, provider_name: null },
      { id: 102, engine_type: 'sglang', health_status: 'degraded', enabled: true, provider_name: null },
      { id: 103, engine_type: 'external', health_status: 'down', enabled: true, provider_name: 'OpenAI' },
    ] as never)

    const { controller, wrapper } = mountController()
    await flushPromises()

    expect(controller.models.value).toEqual([
      expect.objectContaining({ value: 'flux-pro', healthStatus: 'healthy', framework: 'vLLM' }),
      expect.objectContaining({ value: 'whisper-v3', healthStatus: 'cold-start', framework: 'SGLang' }),
      expect.objectContaining({ value: 'broken-img', healthStatus: 'error', framework: 'OpenAI' }),
    ])
    wrapper.unmount()

    // 降级验证:listEndpoints 失败不报错也不影响模型列表展示
    vi.mocked(listEndpoints).mockRejectedValueOnce(new Error('forbidden'))
    const fallback = mountController()
    await flushPromises()
    expect(fallback.controller.models.value).toHaveLength(3)
    expect(message.error).not.toHaveBeenCalled()
    fallback.wrapper.unmount()
  })
})
