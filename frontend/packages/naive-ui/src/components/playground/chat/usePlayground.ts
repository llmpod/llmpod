import { getCurrentScope, onScopeDispose, reactive, ref, watch } from 'vue'
import { parsePlaygroundError } from '../shared/parse-error'
import { createReasoningSplitter } from './parse-reasoning'
import type {
  ChatCompletionContentPart,
  ChatCompletionContentPartImage,
  ChatCompletionContentPartText,
  PlaygroundChatMessage,
  PlaygroundChatMetrics,
  PlaygroundChatSender,
  PlaygroundChatUsage,
  PlaygroundMessage,
  PlaygroundModelOption,
  PlaygroundParams,
} from '../types'

export interface UsePlaygroundOptions {
  sender: PlaygroundChatSender
  /** 本地操作错误(图片校验/读取失败等)的提示回调;AI 请求失败不走此回调,而是以 error 消息渲染到内容区。 */
  onError?: (message: string) => void
  /** 单张图片大小上限(MB),默认 5。 */
  maxImageMB?: number
  /** 待发送图片数量上限,默认 9。 */
  maxImageCount?: number
  /** 未发送输入框草稿的 sessionStorage key(按平台前缀隔离,缺省不持久化)。 */
  draftKey?: string
}

function readDraft(draftKey?: string): string {
  if (!draftKey || typeof sessionStorage === 'undefined') return ''
  try {
    return sessionStorage.getItem(draftKey) ?? ''
  } catch {
    return ''
  }
}

function writeDraft(draftKey: string | undefined, value: string): void {
  if (!draftKey || typeof sessionStorage === 'undefined') return
  try {
    if (value) sessionStorage.setItem(draftKey, value)
    else sessionStorage.removeItem(draftKey)
  } catch {
    // 隐私模式或配额满时静默忽略
  }
}

/** 构造单轮推理指标:计算 TTFT、总耗时与生成速率(tok/s)。 */
function buildChatMetrics(
  startedAt: number,
  firstTokenAt: number | null,
  endedAt: number,
  usage: PlaygroundChatUsage | null,
): PlaygroundChatMetrics {
  const durationMs = Math.max(0, endedAt - startedAt)
  const ttftMs = firstTokenAt != null ? Math.max(0, firstTokenAt - startedAt) : undefined
  const completionTokens = usage?.completionTokens
  let tokensPerSecond: number | undefined
  if (typeof completionTokens === 'number' && completionTokens > 0) {
    const decodeMs = ttftMs != null && durationMs > ttftMs ? durationMs - ttftMs : durationMs
    if (decodeMs > 0) {
      tokensPerSecond = Number((completionTokens / (decodeMs / 1000)).toFixed(1))
    }
  }
  return {
    ttftMs,
    durationMs,
    tokensPerSecond,
    usage: usage ?? undefined,
  }
}

/** 采样参数默认值(重置用,不含 model/mode)。 */
export const PLAYGROUND_DEFAULT_SAMPLING = {
  stream: true,
  temperature: 0.7,
  maxTokens: 4096,
  topP: 0.9,
  systemPrompt: '',
  reasoningEffort: 'default',
} as const

/** 消息 id 自增序号。 */
let messageSeq = 0

/**
 * 切换模型时自动填充模型特有配置(其余参数保持用户当前值):
 * 思考强度:支持思考的模型填 default(不传参,模型自行决定),不支持填 none(显式关闭);未提供能力信息不动。
 */
export function applyModelDefaults(
  params: PlaygroundParams,
  model: PlaygroundModelOption | undefined,
): void {
  if (!model) return
  if (model.reasoning === true) params.reasoningEffort = 'default'
  if (model.reasoning === false) params.reasoningEffort = 'none'
}

/**
 * 创建响应式消息对象:必须以 reactive 代理形式持有,
 * 流式回调直接修改该对象才能逐帧触发视图更新(否则要等下一次渲染才一次性显示)。
 */
function createMessage(
  partial: Pick<PlaygroundChatMessage, 'role'> & Partial<PlaygroundChatMessage>,
): PlaygroundChatMessage {
  messageSeq += 1
  return reactive({
    id: messageSeq,
    content: '',
    reasoning: '',
    images: [],
    status: 'done',
    error: '',
    errorDetail: null,
    metrics: null,
    ...partial,
  })
}

/** 是否为浏览器本地 blob: URL(无法被后端网关拉取,必须先转为 data URL)。 */
function isBlobUrl(url: string): boolean {
  return /^blob:/i.test(url)
}

const UNMANAGED_BLOB_ERROR = '图片资源已失效或不受支持，请重新添加'

/** 将 Blob/File 临时编码为 data URL(仅发送请求瞬间按需调用,不常驻响应式状态)。 */
function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') resolve(reader.result)
      else reject(new Error('读取图片数据失败'))
    }
    reader.onerror = () => reject(reader.error ?? new Error('读取图片数据失败'))
    reader.readAsDataURL(blob)
  })
}

/**
 * UI 消息转 OpenAI 请求消息:
 * - user 有图片时转 multipart(text + image_url)
 * - assistant 只回传可见正文,思考过程不回传
 */
function buildRequestMessage(
  message: PlaygroundChatMessage,
  resolvedImages: string[],
): PlaygroundMessage {
  if (message.role === 'assistant') {
    return { role: 'assistant', content: message.content }
  }
  if (resolvedImages.length === 0) {
    return { role: 'user', content: message.content }
  }
  const parts: ChatCompletionContentPart[] = []
  if (message.content) {
    const textPart: ChatCompletionContentPartText = { type: 'text', text: message.content }
    parts.push(textPart)
  }
  for (const url of resolvedImages) {
    // 兜底防漏网:绝不允许裸 blob: URL 透传给后端网关
    if (isBlobUrl(url)) throw new Error(UNMANAGED_BLOB_ERROR)
    const imagePart: ChatCompletionContentPartImage = { type: 'image_url', image_url: { url } }
    parts.push(imagePart)
  }
  return { role: 'user', content: parts }
}

/** 默认展示的示例对话:空会话/清空后回到这组消息。 */
function createDefaultMessages(): PlaygroundChatMessage[] {
  return [
    createMessage({ role: 'user', content: '你好' }),
    createMessage({ role: 'assistant', content: '你好，请问有什么可以帮助您的吗？' }),
  ]
}

export function usePlayground(options: UsePlaygroundOptions) {
  const maxImageBytes = (options.maxImageMB ?? 5) * 1024 * 1024
  const maxImageCount = options.maxImageCount ?? 9

  const params = reactive<PlaygroundParams>({
    model: '',
    mode: 'chat',
    ...PLAYGROUND_DEFAULT_SAMPLING,
  })

  const messages = ref<PlaygroundChatMessage[]>(createDefaultMessages())
  const input = ref(readDraft(options.draftKey))
  if (options.draftKey) {
    watch(input, (value) => writeDraft(options.draftKey, value))
  }
  /** 待发送图片预览地址(优先轻量 blob: objectURL,避免多张大图 Base64 常驻 JS 堆)。 */
  const pendingImages = ref<string[]>([])
  const sending = ref(false)
  /** blob: objectURL → 原始 File/Blob(非响应式存储,发送时按需临时转 data URL,移除/卸载时 revoke)。 */
  const imageBlobs = new Map<string, Blob>()
  /** 降级 FileReader 读取中的图片数(仅无 URL.createObjectURL 时使用)。 */
  let inflightImages = 0
  let abortController: AbortController | null = null

  /** 释放由本实例创建的 objectURL 及其 Blob 引用(仅释放本 map 托管项,不影响外部 data:/http: URL)。 */
  function revokeManagedUrls(urls: Iterable<string>) {
    for (const url of urls) {
      if (!imageBlobs.has(url)) continue
      imageBlobs.delete(url)
      if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(url)
      }
    }
  }

  /** 释放已移除消息所持有的图片句柄。 */
  function revokeRemovedMessages(removed: readonly PlaygroundChatMessage[]) {
    for (const item of removed) {
      if (item.images.length) revokeManagedUrls(item.images)
    }
  }

  /** 释放当前实例托管的全部图片句柄(清空/卸载时调用)。 */
  function revokeAllManagedUrls() {
    if (imageBlobs.size === 0) return
    revokeManagedUrls([...imageBlobs.keys()])
  }

  /** 添加本地图片文件:校验类型/大小/数量后生成轻量 objectURL 加入待发送列表。 */
  function addImageFiles(files: Iterable<File>) {
    const canCreateObjectUrl =
      typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function'

    for (const file of files) {
      if (!file.type.startsWith('image/')) {
        options.onError?.(`不支持的文件类型:${file.name}`)
        continue
      }
      if (file.size > maxImageBytes) {
        options.onError?.(`图片 ${file.name} 超过 ${options.maxImageMB ?? 5}MB 大小限制`)
        continue
      }
      if (pendingImages.value.length + inflightImages >= maxImageCount) {
        options.onError?.(`最多发送 ${maxImageCount} 张图片`)
        return
      }
      if (canCreateObjectUrl) {
        const objectUrl = URL.createObjectURL(file)
        imageBlobs.set(objectUrl, file)
        pendingImages.value.push(objectUrl)
        continue
      }
      inflightImages += 1
      const reader = new FileReader()
      reader.onload = () => {
        inflightImages -= 1
        if (typeof reader.result === 'string') pendingImages.value.push(reader.result)
      }
      reader.onerror = () => {
        inflightImages -= 1
        options.onError?.(`读取图片 ${file.name} 失败`)
      }
      reader.readAsDataURL(file)
    }
  }

  /** 移除待发送图片并立即释放对应 objectURL。 */
  function removePendingImage(index: number) {
    const removed = pendingImages.value.splice(index, 1)
    if (removed.length) revokeManagedUrls(removed)
  }

  /** 内部:按 id 移除消息并释放其图片句柄,无生成中挡板(供占位清理/公开删除复用)。 */
  function spliceMessage(message: PlaygroundChatMessage) {
    const index = messages.value.findIndex((item) => item.id === message.id)
    if (index >= 0) {
      const removed = messages.value.splice(index, 1)
      revokeRemovedMessages(removed)
    }
  }

  /** 删除单条消息;生成中禁止。 */
  function removeMessage(message: PlaygroundChatMessage) {
    if (sending.value) return
    spliceMessage(message)
  }

  /** 发送当前输入:构建 user 消息并请求生成。 */
  async function send() {
    const content = input.value.trim()
    const images = [...pendingImages.value]
    if ((!content && images.length === 0) || sending.value || !params.model) return

    messages.value.push(createMessage({ role: 'user', content, images }))
    input.value = ''
    pendingImages.value = []
    await generate()
  }

  /** 基于当前对话历史请求 assistant 回复,流式更新尾部占位消息。 */
  async function generate() {
    // 历史消息不含尾部 assistant 占位;空正文 assistant 消息(如纯错误消息)剔除,避免后端拒绝空 content
    const historySource = messages.value.filter(
      (msg) => msg.role !== 'assistant' || msg.content !== '',
    )
    const needsBlobEncoding = historySource.some(
      (msg) =>
        msg.role === 'user' && msg.images.some((url) => imageBlobs.has(url) || isBlobUrl(url)),
    )
    const syncHistory = needsBlobEncoding
      ? null
      : historySource.map((msg) => buildRequestMessage(msg, msg.images))

    const assistantMessage = createMessage({ role: 'assistant', status: 'streaming' })
    messages.value.push(assistantMessage)
    sending.value = true
    const currentAbort = new AbortController()
    abortController = currentAbort

    // O(|chunk|) 增量解析 <think> 标签,避免每个流式分片对整段累积文本重扫
    const splitter = createReasoningSplitter()
    let rawReasoning = ''
    let startedAt = Date.now()
    let firstTokenAt: number | null = null
    let usage: PlaygroundChatUsage | null = null

    const markFirstToken = (text: string) => {
      if (firstTokenAt === null && text !== '') firstTokenAt = Date.now()
    }

    const syncAssistant = (parsed = splitter.snapshot()) => {
      assistantMessage.content = parsed.visible
      assistantMessage.reasoning = `${rawReasoning}${parsed.reasoning}`.trim()
    }

    const hasBody = () => assistantMessage.content !== '' || assistantMessage.reasoning !== ''

    try {
      // 含本地 blob: 图片时仅在发送瞬间逐张串行编码为 data URL:
      // 1) 避免 Promise.all 同时打开多个 FileReader 缓冲拉高发送瞬间内存尖峰;
      // 2) 用户点击「停止」时可在下一张前立即早退;
      // 3) 请求结束后局部 history 释放,Base64 不常驻响应式状态与 DOM。
      let history: PlaygroundMessage[]
      if (syncHistory) {
        history = syncHistory
      } else {
        history = []
        for (const msg of historySource) {
          if (currentAbort.signal.aborted) break
          if (msg.role !== 'user' || msg.images.length === 0) {
            history.push(buildRequestMessage(msg, msg.images))
            continue
          }
          const resolvedImages: string[] = []
          for (const url of msg.images) {
            if (currentAbort.signal.aborted) break
            const blob = imageBlobs.get(url)
            if (blob) {
              resolvedImages.push(await blobToDataUrl(blob))
            } else if (isBlobUrl(url)) {
              throw new Error(UNMANAGED_BLOB_ERROR)
            } else {
              resolvedImages.push(url)
            }
          }
          if (currentAbort.signal.aborted) break
          history.push(buildRequestMessage(msg, resolvedImages))
        }
      }
      if (currentAbort.signal.aborted) {
        spliceMessage(assistantMessage)
        return
      }

      startedAt = Date.now()
      await options.sender(params, history, {
        signal: currentAbort.signal,
        onChunk: (text) => {
          markFirstToken(text)
          syncAssistant(splitter.push(text))
        },
        onReasoning: (text) => {
          markFirstToken(text)
          rawReasoning += text
          syncAssistant()
        },
        onRestart: () => {
          // 发送器将重发请求(流式中断降级非流式):新一轮完整响应替换已消费增量,
          // 清空缓冲重解析,避免追加语义下的重复拼接
          splitter.reset()
          rawReasoning = ''
          startedAt = Date.now()
          firstTokenAt = null
          usage = null
          syncAssistant()
        },
        onUsage: (nextUsage) => {
          usage = { ...usage, ...nextUsage }
        },
      })
      // 中断或后端返回空内容时,移除占位消息
      if (!hasBody()) {
        spliceMessage(assistantMessage)
      } else {
        assistantMessage.status = currentAbort.signal.aborted ? 'stopped' : 'done'
        assistantMessage.metrics = buildChatMetrics(startedAt, firstTokenAt, Date.now(), usage)
      }
    } catch (error) {
      if (currentAbort.signal.aborted) {
        // sender 契约外仍被中断:按停止处理
        if (!hasBody()) spliceMessage(assistantMessage)
        else {
          assistantMessage.status = 'stopped'
          assistantMessage.metrics = buildChatMetrics(startedAt, firstTokenAt, Date.now(), usage)
        }
      } else {
        // 请求失败:解析 OpenAI 标准错误,原因与 type/code/状态码渲染在消息气泡内(内容区)
        const { message: reason, detail } = parsePlaygroundError(error)
        assistantMessage.status = 'error'
        assistantMessage.error = reason
        assistantMessage.errorDetail = detail
      }
    } finally {
      sending.value = false
      if (abortController === currentAbort) abortController = null
    }
  }

  /** 编辑用户消息后重发:更新文本(图片保留),移除其后消息(并释放其图片)并重新生成。 */
  async function resendMessage(message: PlaygroundChatMessage, content: string) {
    if (sending.value || !params.model) return
    if (!content && message.images.length === 0) return
    const index = messages.value.findIndex((item) => item.id === message.id)
    if (index < 0 || message.role !== 'user') return
    message.content = content
    const removed = messages.value.splice(index + 1)
    revokeRemovedMessages(removed)
    await generate()
  }

  /** 重新生成指定 assistant 回复:移除该消息及其后消息(并释放其图片),重新请求。 */
  async function regenerateMessage(message: PlaygroundChatMessage) {
    if (sending.value || !params.model) return
    const index = messages.value.findIndex((item) => item.id === message.id)
    if (index < 0 || message.role !== 'assistant') return
    const removed = messages.value.splice(index)
    revokeRemovedMessages(removed)
    await generate()
  }

  /** 停止当前生成。 */
  function stop() {
    abortController?.abort()
  }

  // 页面卸载即终止在途流并释放托管图片 objectURL:playground 不做 keep-alive,
  // 不 abort 会让后端继续生成(占用推理实例 + 计费),不 revoke 会滞留 Blob 内存。
  // 作用域守卫:本 hook 允许在无 scope 环境(单元测试等)直接调用。
  if (getCurrentScope()) {
    onScopeDispose(() => {
      abortController?.abort()
      revokeAllManagedUrls()
    })
  }

  /** 清空对话与待发送图片,释放全部托管图片句柄并回到默认示例对话。 */
  function clear() {
    stop()
    revokeAllManagedUrls()
    messages.value = createDefaultMessages()
    pendingImages.value = []
  }

  return {
    params,
    messages,
    input,
    pendingImages,
    sending,
    send,
    stop,
    clear,
    addImageFiles,
    removePendingImage,
    removeMessage,
    resendMessage,
    regenerateMessage,
  }
}
