import { computed, getCurrentScope, markRaw, onScopeDispose, reactive, ref, watch } from 'vue'
import { parsePlaygroundError } from '../shared/parse-error'
import { PLAYGROUND_RERANK_EXAMPLE } from '../presets'
import { buildRerankPayload, parseRerankDocumentLines } from './rerank-sender'
import { parseRawJsonPayload } from '../shared/raw-json'
import type {
  PlaygroundRerankParams,
  PlaygroundRerankReturnDocs,
  PlaygroundRerankRunState,
  PlaygroundRerankSender,
} from '../types'

export interface UseRerankPlaygroundOptions {
  sender?: PlaygroundRerankSender
  onError?: (message: string) => void
  onInfo?: (message: string) => void
}

/** 重排调试参数默认值(重置用,不含 model)。 */
export const PLAYGROUND_DEFAULT_RERANK_PARAMS: {
  topN: number | null
  returnDocuments: PlaygroundRerankReturnDocs
} = {
  topN: null,
  returnDocuments: 'default',
}

/** 从实际请求体中还原用于回退展示原文的候选文档列表。 */
function extractSentDocuments(payload: Record<string, unknown>): string[] {
  const rawDocs = payload.documents
  if (!Array.isArray(rawDocs)) return []
  return rawDocs.map((item) => (typeof item === 'string' ? item : String(item)))
}

/**
 * 重排调试工坊状态管理:
 * - 只保留最新一次结果;
 * - 发送中可通过 AbortController 停止;
 * - 支持「高级：原始请求 JSON」折叠区覆盖表单参数与校验拦截。
 */
export function useRerankPlayground(options: UseRerankPlaygroundOptions = {}) {
  const params = reactive<PlaygroundRerankParams>({
    model: '',
    ...PLAYGROUND_DEFAULT_RERANK_PARAMS,
  })

  const query = ref('')
  const documentsText = ref('')
  const documentLines = computed(() => parseRerankDocumentLines(documentsText.value))
  const formPayload = computed(() =>
    buildRerankPayload(params, query.value, documentsText.value),
  )

  // ===== 高级:原始请求 JSON =====
  const rawJsonOpen = ref(false)
  const rawJsonText = ref('')
  const rawJsonDirty = ref(false)

  const rawJsonParsed = computed(() =>
    rawJsonDirty.value
      ? parseRawJsonPayload(rawJsonText.value)
      : ({ ok: true, payload: null } as const),
  )

  const rawJsonError = computed(() =>
    rawJsonParsed.value.ok ? '' : rawJsonParsed.value.error,
  )

  const isRawJsonOverride = computed(
    () =>
      rawJsonDirty.value &&
      rawJsonParsed.value.ok &&
      rawJsonParsed.value.payload !== null,
  )

  const effectivePayload = computed<Record<string, unknown>>(() =>
    rawJsonParsed.value.ok && rawJsonParsed.value.payload
      ? rawJsonParsed.value.payload
      : formPayload.value,
  )

  watch(formPayload, (nextPayload) => {
    if (rawJsonOpen.value && !rawJsonDirty.value) {
      rawJsonText.value = JSON.stringify(nextPayload, null, 2)
    }
  })

  function setRawJsonOpen(open: boolean) {
    rawJsonOpen.value = open
    if (open && !rawJsonDirty.value) {
      rawJsonText.value = JSON.stringify(formPayload.value, null, 2)
    }
  }

  function toggleRawJson() {
    setRawJsonOpen(!rawJsonOpen.value)
  }

  function updateRawJson(value: string) {
    rawJsonText.value = value
    rawJsonDirty.value = value.trim() !== ''
  }

  function refillRawJsonFromForm() {
    rawJsonDirty.value = false
    rawJsonText.value = JSON.stringify(formPayload.value, null, 2)
  }

  function formatRawJson(): boolean {
    if (!rawJsonText.value.trim()) {
      rawJsonText.value = JSON.stringify(formPayload.value, null, 2)
      rawJsonDirty.value = false
      return true
    }
    const parsed = parseRawJsonPayload(rawJsonText.value)
    if (!parsed.ok) {
      options.onError?.(`JSON 格式无效：${parsed.error}`)
      return false
    }
    if (parsed.payload) {
      rawJsonText.value = JSON.stringify(parsed.payload, null, 2)
    }
    return true
  }

  // ===== 运行状态与最新结果 =====
  const running = ref(false)
  const elapsedMs = ref(0)
  const latestRun = ref<PlaygroundRerankRunState | null>(null)

  let activeController: AbortController | null = null
  let elapsedTimer: ReturnType<typeof setInterval> | null = null

  function clearElapsedTimer() {
    if (elapsedTimer !== null) {
      clearInterval(elapsedTimer)
      elapsedTimer = null
    }
  }

  function stop() {
    if (!activeController) return
    const controller = activeController
    activeController = null
    clearElapsedTimer()
    running.value = false
    controller.abort()
    options.onInfo?.('已停止重排')
  }

  async function send(): Promise<void> {
    if (running.value) {
      stop()
      return
    }
    if (!options.sender) {
      options.onError?.('重排调试服务未初始化')
      return
    }
    if (!rawJsonParsed.value.ok) {
      options.onError?.(`原始请求 JSON 解析失败：${rawJsonParsed.value.error}`)
      return
    }

    const payload = effectivePayload.value
    const effectiveQuery = typeof payload.query === 'string' ? payload.query.trim() : ''
    const sentDocuments = extractSentDocuments(payload)

    if (!effectiveQuery) {
      options.onError?.(isRawJsonOverride.value ? '原始 JSON 缺少 query' : '请输入查询（query）')
      return
    }
    if (sentDocuments.length === 0) {
      options.onError?.(
        isRawJsonOverride.value ? '原始 JSON 缺少 documents' : '请输入至少一条候选文档',
      )
      return
    }

    const modelName =
      typeof payload.model === 'string' && payload.model.trim()
        ? payload.model.trim()
        : params.model.trim()
    if (!modelName) {
      options.onError?.('请先选择推理模型')
      return
    }

    const controller = new AbortController()
    activeController = controller
    running.value = true
    elapsedMs.value = 0
    const startedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()

    clearElapsedTimer()
    elapsedTimer = setInterval(() => {
      const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
      elapsedMs.value = Math.max(0, Math.round(now - startedAt))
    }, 100)

    try {
      const result = await options.sender({
        payload,
        signal: controller.signal,
      })
      if (controller.signal.aborted || activeController !== controller) return
      const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
      const finalElapsedMs = Math.max(1, Math.round(now - startedAt))
      elapsedMs.value = finalElapsedMs
      latestRun.value = {
        status: 'done',
        model: result.model || modelName,
        elapsedMs: finalElapsedMs,
        query: effectiveQuery,
        sentDocuments,
        results: result.results,
        usage: result.usage,
        requestId: result.requestId,
        rawResponse: result.rawResponse ? markRaw(result.rawResponse) : null,
        error: '',
        errorDetail: null,
      }
    } catch (error) {
      if (controller.signal.aborted || activeController !== controller) return
      const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
      const finalElapsedMs = Math.max(1, Math.round(now - startedAt))
      elapsedMs.value = finalElapsedMs
      const parsed = parsePlaygroundError(error)
      const rawError = parsed.detail?.raw ?? { error: { message: parsed.message } }
      latestRun.value = {
        status: 'error',
        model: modelName,
        elapsedMs: finalElapsedMs,
        query: effectiveQuery,
        sentDocuments,
        results: [],
        requestId: parsed.detail?.requestId,
        rawResponse: markRaw(rawError),
        error: parsed.message,
        errorDetail: parsed.detail,
      }
    } finally {
      if (activeController === controller) {
        activeController = null
        clearElapsedTimer()
        running.value = false
      }
    }
  }

  function resetParams() {
    params.topN = PLAYGROUND_DEFAULT_RERANK_PARAMS.topN
    params.returnDocuments = PLAYGROUND_DEFAULT_RERANK_PARAMS.returnDocuments
    rawJsonDirty.value = false
    if (rawJsonOpen.value || rawJsonText.value) {
      rawJsonText.value = JSON.stringify(formPayload.value, null, 2)
    }
  }

  function fillExample() {
    query.value = PLAYGROUND_RERANK_EXAMPLE.query
    documentsText.value = PLAYGROUND_RERANK_EXAMPLE.documents
  }

  function clearInput() {
    query.value = ''
    documentsText.value = ''
  }

  function clearResult() {
    latestRun.value = null
  }

  if (getCurrentScope()) {
    onScopeDispose(() => {
      if (activeController) {
        activeController.abort()
        activeController = null
      }
      clearElapsedTimer()
    })
  }

  return {
    params,
    query,
    documentsText,
    documentLines,
    formPayload,
    effectivePayload,
    rawJsonOpen,
    rawJsonText,
    rawJsonDirty,
    rawJsonError,
    isRawJsonOverride,
    setRawJsonOpen,
    toggleRawJson,
    updateRawJson,
    refillRawJsonFromForm,
    formatRawJson,
    running,
    elapsedMs,
    latestRun,
    send,
    stop,
    resetParams,
    fillExample,
    clearInput,
    clearResult,
  }
}
