import {
  PLAYGROUND_MODES,
  createAudioSender,
  createChatSender,
  createEmbeddingSender,
  createImageSender,
  createRerankSender,
  createVideoSender,
  resolvePlaygroundMode,
  type PlaygroundMode,
  type PlaygroundModelHealthStatus,
  type PlaygroundModelOption,
} from '@repo/naive-ui'
import { message } from '@repo/hooks'
import { useAuthStore } from '@/store/auth'
import { listEndpoints, type EndpointData } from '@/api/endpoint'
import { listPublishes, type PublishData } from '@/api/publish'

/** 规范化推理引擎/来源框架标识(用于模型下拉选择器右侧等宽标签)。 */
export function formatEndpointFramework(endpoint: EndpointData): string {
  const engine = (endpoint.engine_type ?? '').trim()
  const lower = engine.toLowerCase()
  if (lower === 'vllm') return 'vLLM'
  if (lower === 'sglang') return 'SGLang'
  if (lower === 'external') return endpoint.provider_name?.trim() || 'External'
  return engine || endpoint.provider_name?.trim() || ''
}

/** 根据发布路由的绑定端点列表聚合实例健康状态与引擎框架标识。 */
export function resolvePublishRuntimeMeta(
  publish: PublishData,
  endpointMap: Map<number, EndpointData>,
): Pick<PlaygroundModelOption, 'healthStatus' | 'framework'> {
  if (!publish.bindings?.length || endpointMap.size === 0) return {}

  const sortedBindings = [...publish.bindings].sort((a, b) => (b.priority ?? 0) - (a.priority ?? 0))
  const matchedAll: EndpointData[] = []
  const matchedActive: EndpointData[] = []

  for (const binding of sortedBindings) {
    const endpoint = endpointMap.get(binding.endpoint_id)
    if (!endpoint) continue
    matchedAll.push(endpoint)
    if (binding.enabled && endpoint.enabled) {
      matchedActive.push(endpoint)
    }
  }

  if (matchedAll.length === 0) return {}

  const candidates = matchedActive.length > 0 ? matchedActive : matchedAll
  let healthStatus: PlaygroundModelHealthStatus
  if (matchedActive.length === 0) {
    healthStatus = 'stopped'
  } else if (candidates.some((ep) => ep.health_status === 'healthy')) {
    healthStatus = 'healthy'
  } else if (candidates.some((ep) => ep.health_status === 'degraded')) {
    healthStatus = 'cold-start'
  } else if (candidates.some((ep) => ep.health_status === 'down')) {
    healthStatus = 'error'
  } else {
    healthStatus = 'stopped'
  }

  const primary = candidates.find((ep) => ep.health_status === 'healthy') ?? candidates[0]
  const framework = formatEndpointFramework(primary)

  return {
    healthStatus,
    ...(framework ? { framework } : {}),
  }
}

export function useController() {
  const models = ref<PlaygroundModelOption[]>([])
  /** 路由携带的初始模型(模型市场「在线调试」跳转);不在可选列表时由组件回退第一个 */
  const route = useRoute()
  const router = useRouter()
  const initialModel = typeof route.query.model === 'string' ? route.query.model : null

  /** 当前激活工坊:与 URL ?tab= 双向同步(默认 chat 不写 query) */
  const activeMode = computed<PlaygroundMode>({
    get: () => {
      const tab = route.query.tab
      return typeof tab === 'string' && (PLAYGROUND_MODES as readonly string[]).includes(tab)
        ? (tab as PlaygroundMode)
        : 'chat'
    },
    set: (val) => {
      const query = { ...route.query }
      if (val === 'chat') delete query.tab
      else query.tab = val
      void router.replace({ query })
    },
  })

  // 管理端直连控制面本地转发端点:会话 token 鉴权(非 API Key),三工坊共用转发基址
  const inferenceBaseURL = () => `${window.location.origin}/api/v1/admin/inference`
  const clientOptions = {
    baseURL: inferenceBaseURL,
    getToken: () => useAuthStore().token,
  }

  const sender = createChatSender(clientOptions)
  const imageSender = createImageSender(clientOptions)
  // 管理端经 BFF 转发:共享平台 Key,支持按模型查询音色与删除音色
  const audioSender = createAudioSender({ ...clientOptions, sharedPlatformKey: true })
  const embeddingSender = createEmbeddingSender(clientOptions)
  const rerankSender = createRerankSender(clientOptions)
  const videoSender = createVideoSender(clientOptions)
  const codeBaseUrl = computed(() => inferenceBaseURL())

  /** 无生图/视频模型时的引导跳转:前往发布中心发布模型 */
  function goModelRelease() {
    void router.push({ name: 'model-release' })
  }

  onMounted(async () => {
    // 模型列表:发布路由中可在线调试的类别(llm/multimodal → chat, image → image, stt/tts → audio)
    // 并行拉取来源端点健康态(降级兜底:端点拉取失败不影响模型列表展示)
    try {
      const [publishes, endpoints] = await Promise.all([
        listPublishes(),
        listEndpoints().catch(() => [] as EndpointData[]),
      ])
      const endpointMap = new Map<number, EndpointData>(endpoints.map((ep) => [ep.id, ep]))
      const debuggable: PlaygroundModelOption[] = []
      for (const item of publishes) {
        if (item.route.status !== 'published') continue
        const mode = resolvePlaygroundMode(item.route.model_type)
        if (!mode) continue
        const runtimeMeta = resolvePublishRuntimeMeta(item, endpointMap)
        debuggable.push({
          label: item.route.name,
          value: item.route.name,
          mode,
          modelType: item.route.model_type,
          reasoning: item.route.tags.includes('思考'),
          tags: item.route.tags,
          ...runtimeMeta,
        })
      }
      models.value = debuggable
    } catch {
      message.error('模型列表加载失败,请稍后重试')
    }
  })

  return {
    activeMode,
    models,
    sender,
    imageSender,
    audioSender,
    embeddingSender,
    rerankSender,
    videoSender,
    codeBaseUrl,
    goModelRelease,
    initialModel,
  }
}
