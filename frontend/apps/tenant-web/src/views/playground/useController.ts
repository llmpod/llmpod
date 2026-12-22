import {
  PLAYGROUND_MODES,
  createAudioSender,
  createChatSender,
  createEmbeddingSender,
  createImageSender,
  createRerankSender,
  createVideoSender,
  resolvePlaygroundMode,
  toOpenAIBaseURL,
  type PlaygroundApiKeyOption,
  type PlaygroundMode,
  type PlaygroundModelOption,
} from '@repo/naive-ui'
import { useDialog, message } from '@repo/hooks'
import { listTenantKeys } from '@/api/api-key'
import { getProxyEndpoint } from '@/api/proxy-endpoint'
import { listTenantModels } from '@/api/model'
import ApiKeyForm from '@/views/api-key/ApiKeyForm.vue'
import { useStore as useApiKeyStore } from '@/views/api-key/useStore'

export function useController() {
  const models = ref<PlaygroundModelOption[]>([])
  /** 路由携带的初始模型(模型市场「在线调试」跳转);不在可选列表时由组件回退第一个 */
  const route = useRoute()
  const router = useRouter()
  const initialModel = typeof route.query.model === 'string' ? route.query.model : null

  /** 当前激活工坊:与 URL ?tab= 双向同步(默认 chat 不写 query,保持地址栏干净) */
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

  const apiKeys = ref<PlaygroundApiKeyOption[]>([])
  /** 当前选中的 API Key(key id 字符串,v-model 绑定到组件下拉,跨模态共享) */
  const apiKey = ref<string | null>(null)
  /** key id -> 明文,发送时按当前选中解析(明文只留在闭包,不进模板) */
  const keyPlaintexts = new Map<string, string>()
  /** 数据面 OpenAI 兼容 baseURL(= proxy base_url + /v1,端点加载前为空) */
  const proxyBaseURL = ref('')
  /** 本租户全量模型别名(创建 Key 弹窗授权模型候选,不按可调试类别过滤) */
  const modelAliases = ref<string[]>([])

  const clientOptions = {
    baseURL: () => proxyBaseURL.value,
    apiKey: () => (apiKey.value ? keyPlaintexts.get(apiKey.value) : undefined),
  }

  // 直连数据面:文本对话 / 图像生成 / 语音调试 / 向量调试 / 重排调试共享同一动态端点与 API Key 解析器
  const sender = createChatSender(clientOptions)
  const imageSender = createImageSender(clientOptions)
  // 租户端直连数据面网关(默认 sharedPlatformKey: false)
  const audioSender = createAudioSender(clientOptions)
  const embeddingSender = createEmbeddingSender(clientOptions)
  const rerankSender = createRerankSender(clientOptions)
  const videoSender = createVideoSender(clientOptions)

  const codeBaseUrl = computed(() => proxyBaseURL.value || 'https://your-gateway/v1')

  /** 拉取可用 Key 列表:仅启用状态的 key 可用于调试,label 带明文尾号区分同名 */
  async function loadKeys() {
    try {
      const keys = (await listTenantKeys()).filter((key) => key.status === 'active')
      apiKeys.value = keys.map((key) => ({
        label: `${key.name}(···${key.plaintext.slice(-4)})`,
        value: String(key.id),
      }))
      keyPlaintexts.clear()
      for (const key of keys) keyPlaintexts.set(String(key.id), key.plaintext)
    } catch {
      message.error('API Key 列表加载失败,请稍后重试')
    }
  }

  // 订阅 api-key 数据变更:签发/吊销/调整完成后自动刷新 Key 下拉
  const unsubscribeKeys = useApiKeyStore().subscribe(() => {
    void loadKeys()
  })
  onBeforeUnmount(unsubscribeKeys)

  /** 创建 API Key 弹窗:复用 api-key 页签发表单,创建完成经 store notify 自动刷新列表 */
  function openCreateApiKey() {
    useDialog({
      title: '创建 API Key',
      component: ApiKeyForm,
      props: { modelAliases: modelAliases.value },
      area: 44,
      btn: { confirmText: '创建', cancelText: '取消' },
      dialogProps: { maskClosable: false },
    })
  }

  /** 无生图/视频模型时的引导跳转:前往模型市场查看可用模型 */
  function goModelMarket() {
    void router.push({ name: 'model-mark' })
  }

  onMounted(async () => {
    await loadKeys()

    // 数据面端点:base_url 不含版本段,补 /v1 作为 OpenAI SDK baseURL
    try {
      proxyBaseURL.value = toOpenAIBaseURL((await getProxyEndpoint()).base_url)
    } catch {
      message.error('数据面接入地址加载失败,请稍后重试')
    }

    // 模型列表:本租户可用全集中可在线调试的类别(llm/multimodal → chat, image → image, stt/tts → audio)
    try {
      const routes = await listTenantModels()
      const debuggable: PlaygroundModelOption[] = []
      for (const item of routes) {
        const mode = resolvePlaygroundMode(item.model_type)
        if (!mode) continue
        debuggable.push({
          label: item.name,
          value: item.name,
          mode,
          modelType: item.model_type,
          reasoning: item.tags.includes('思考'),
          tags: item.tags,
          healthStatus: 'healthy',
          ...(item.origin ? { framework: item.origin === 'auto' ? '自部署' : '托管路由' } : {}),
        })
      }
      models.value = debuggable
      modelAliases.value = routes.map((item) => item.name)
    } catch {
      message.error('模型列表加载失败,请稍后重试')
    }
  })

  return {
    activeMode,
    models,
    apiKeys,
    apiKey,
    sender,
    imageSender,
    audioSender,
    embeddingSender,
    rerankSender,
    videoSender,
    codeBaseUrl,
    openCreateApiKey,
    goModelMarket,
    initialModel,
  }
}
