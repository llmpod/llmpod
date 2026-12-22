<script setup lang="ts">
import { message } from '@repo/hooks'
import {
  AlertCircleOutline,
  ArrowUndoOutline,
  ChevronDownOutline,
  ChevronUpOutline,
  CodeSlashOutline,
  CopyOutline,
  FlaskOutline,
  RefreshOutline,
  StopCircleOutline,
  TrashBinOutline,
  TrashOutline,
} from '@vicons/ionicons5'
import { NButton, NIcon, NInput, NInputNumber, NScrollbar, NTooltip } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { copyToClipboard } from '../../utils/clipboard'
import LmSelect from '../form/LmSelect.vue'
import { buildRerankCodeSnapshot } from './shared/code-snippets'
import JsonInspectorDrawer from './shared/JsonInspectorDrawer.vue'
import { MODEL_HEALTH_META, renderModelOptionLabel } from './shared/model-option'
import type {
  PlaygroundCodeSnapshot,
  PlaygroundErrorDetail,
  PlaygroundModelOption,
  PlaygroundRerankItem,
  PlaygroundRerankReturnDocs,
  PlaygroundRerankSender,
} from './types'
import { useRerankPlayground } from './useRerankPlayground'

interface Props {
  models: PlaygroundModelOption[]
  initialModel?: string | null
  sender?: PlaygroundRerankSender
  apiKeyMissingReason?: string | null
  panelOpen?: boolean
  codeBaseUrl?: string
}

const props = withDefaults(defineProps<Props>(), {
  initialModel: null,
  sender: undefined,
  apiKeyMissingReason: null,
  panelOpen: false,
  codeBaseUrl: 'https://your-gateway/v1',
})

const emit = defineEmits<{
  'api-key-invalid': []
  'running-change': [count: number]
}>()

const {
  params,
  query,
  documentsText,
  documentLines,
  effectivePayload,
  rawJsonOpen,
  rawJsonText,
  rawJsonError,
  isRawJsonOverride,
  toggleRawJson,
  updateRawJson,
  refillRawJsonFromForm,
  running,
  elapsedMs,
  latestRun,
  send,
  stop,
  resetParams,
  fillExample,
  clearInput,
  clearResult,
} = useRerankPlayground({
  sender: props.sender,
  onError: (msg) => message.error(msg),
  onInfo: (msg) => message.info(msg),
})

watch(running, (isRunning) => emit('running-change', isRunning ? 1 : 0), { immediate: true })

watch(
  [() => props.models, () => props.initialModel],
  ([models, initialModel]) => {
    if (models.length === 0) {
      params.model = ''
      return
    }
    if (params.model !== '' && models.some((model) => model.value === params.model)) return
    const preferred =
      initialModel && models.some((model) => model.value === initialModel)
        ? initialModel
        : models[0].value
    params.model = preferred
  },
  { immediate: true },
)

const hasModels = computed(() => props.models.length > 0)
const NO_MODEL_TIP = '请先发布或接入可用模型'

const currentModelOption = computed(() =>
  props.models.find((model) => model.value === params.model),
)

const currentModelWarning = computed(() => {
  const status = currentModelOption.value?.healthStatus
  return status ? MODEL_HEALTH_META[status]?.warningText : undefined
})

const RETURN_DOCS_OPTIONS: { label: string; value: PlaygroundRerankReturnDocs }[] = [
  { label: '不传（默认）', value: 'default' },
  { label: 'true', value: 'true' },
  { label: 'false', value: 'false' },
]

// ===== 发送校验 =====
const effectiveQuery = computed(() => {
  const rawQuery = effectivePayload.value.query
  return typeof rawQuery === 'string' ? rawQuery.trim() : ''
})

const effectiveDocCount = computed(() => {
  const rawDocs = effectivePayload.value.documents
  return Array.isArray(rawDocs) ? rawDocs.length : 0
})

const effectiveModel = computed(() => {
  const rawModel = effectivePayload.value.model
  if (typeof rawModel === 'string' && rawModel.trim()) return rawModel.trim()
  return params.model.trim()
})

const sendDisabledReason = computed<string | null>(() => {
  if (!hasModels.value) return NO_MODEL_TIP
  if (props.apiKeyMissingReason) return props.apiKeyMissingReason
  if (rawJsonError.value) return `原始请求 JSON 格式无效：${rawJsonError.value}`
  if (!effectiveModel.value) return '请先选择推理模型'
  if (!effectiveQuery.value) {
    return isRawJsonOverride.value ? '原始 JSON 缺少 query' : '请输入查询（query）'
  }
  if (effectiveDocCount.value === 0) {
    return isRawJsonOverride.value ? '原始 JSON 缺少 documents' : '请输入至少一条候选文档'
  }
  return null
})

const canSend = computed(() => running.value || sendDisabledReason.value === null)

const fieldErrorVisible = ref(false)
const modelInvalid = computed(() => fieldErrorVisible.value && !effectiveModel.value)

watch(sendDisabledReason, (reason) => {
  if (reason === null) fieldErrorVisible.value = false
})

const hoveringBtn = ref(false)
const tipPulse = ref(false)
let tipTimer: ReturnType<typeof setTimeout> | undefined

const tipShow = computed(
  () => !running.value && sendDisabledReason.value !== null && (hoveringBtn.value || tipPulse.value),
)

function flashSendTip() {
  fieldErrorVisible.value = true
  if (props.apiKeyMissingReason) emit('api-key-invalid')
  tipPulse.value = true
  clearTimeout(tipTimer)
  tipTimer = setTimeout(() => {
    tipPulse.value = false
  }, 1600)
}

onBeforeUnmount(() => clearTimeout(tipTimer))

function handleActionClick() {
  if (running.value) {
    stop()
    return
  }
  if (sendDisabledReason.value === null) void send()
  else flashSendTip()
}

function handleInputKeydown(event: KeyboardEvent) {
  if (!hasModels.value) return
  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && !event.isComposing) {
    event.preventDefault()
    if (!running.value) handleActionClick()
  }
}

function handleReset() {
  resetParams()
  message.success('调试参数已重置')
}

function handleRefillRawJson() {
  refillRawJsonFromForm()
  message.success('已用当前表单重填原始 JSON')
}

// ===== 分数条宽度归一化 =====
const maxRelevanceScore = computed(() => {
  const results = latestRun.value?.results ?? []
  if (results.length === 0) return 1
  return Math.max(...results.map((item) => item.relevanceScore), 0.0001)
})

function scoreBarPercent(score: number): number {
  if (!Number.isFinite(score) || score <= 0) return 4
  const ratio = score / maxRelevanceScore.value
  return Math.max(4, Math.min(100, Math.round(ratio * 100)))
}

function resolveResultDocText(item: PlaygroundRerankItem): string {
  if (item.documentText !== undefined) return item.documentText
  return latestRun.value?.sentDocuments[item.index] ?? ''
}

function errorTagsOf(detail: PlaygroundErrorDetail | null | undefined): string[] {
  if (!detail) return []
  const tags: string[] = []
  if (detail.status !== undefined) tags.push(`HTTP ${detail.status}`)
  if (detail.type) tags.push(`type: ${detail.type}`)
  if (detail.param) tags.push(`param: ${detail.param}`)
  if (detail.code) tags.push(`code: ${detail.code}`)
  if (detail.requestId) tags.push(`requestId: ${detail.requestId}`)
  return tags
}

async function handleCopyText(text: string, label: string) {
  try {
    await copyToClipboard(text)
    message.success(`已复制 ${label}`)
  } catch {
    message.error('复制失败，请手动复制')
  }
}

// ===== 原始 JSON 响应检视抽屉 =====
const jsonDrawerVisible = ref(false)
const jsonDrawerTitle = ref('原始响应 JSON')
const jsonDrawerSubtitle = ref('')
const jsonDrawerPayload = ref<Record<string, unknown> | null>(null)

function openJsonInspector() {
  const run = latestRun.value
  if (!run) return
  jsonDrawerTitle.value = run.status === 'error' ? '失败错误 JSON 详情' : '原始响应 JSON'
  jsonDrawerSubtitle.value = run.requestId || run.model || 'POST /v1/rerank'
  jsonDrawerPayload.value = run.rawResponse ?? {
    model: run.model,
    status: run.status,
    elapsed_ms: run.elapsedMs,
  }
  jsonDrawerVisible.value = true
}

function getCodeSnapshot(): PlaygroundCodeSnapshot {
  return buildRerankCodeSnapshot(effectivePayload.value, props.codeBaseUrl, {
    isRawOverride: isRawJsonOverride.value,
  })
}

defineExpose({ getCodeSnapshot })
</script>

<template>
  <div class="lm-rerank-studio">
    <!-- 左侧：固定宽参数配置栏 -->
    <aside class="lm-playground__panel" :class="{ 'lm-playground__panel--open': panelOpen }">
      <div class="lm-playground__panel-head">
        <h3 class="lm-playground__panel-title">参数配置</h3>
        <n-button quaternary size="tiny" @click="handleReset">
          <template #icon>
            <n-icon :component="ArrowUndoOutline" />
          </template>
          重置
        </n-button>
      </div>

      <div class="lm-playground__panel-body">
        <!-- 推理模型 -->
        <div class="lm-playground__field">
          <span class="lm-playground__label lm-playground__label--required">推理模型</span>
          <LmSelect
            v-model:value="params.model"
            :options="models"
            :render-label="renderModelOptionLabel"
            :status="modelInvalid ? 'error' : undefined"
            :placeholder="hasModels ? '请选择重排模型' : '暂无可用重排模型'"
            filterable
          />
          <div v-if="currentModelWarning" class="lm-rerank-studio__health-warn">
            <n-icon :component="AlertCircleOutline" />
            <span>{{ currentModelWarning }}</span>
          </div>
          <div v-if="currentModelOption?.tags?.length" class="lm-rerank-studio__caps">
            <span
              v-for="tag in currentModelOption.tags"
              :key="tag"
              class="lm-rerank-studio__cap-tag"
            >
              {{ tag }}
            </span>
          </div>
        </div>

        <!-- top_n -->
        <div class="lm-playground__field">
          <span class="lm-playground__label">top_n</span>
          <n-input-number
            v-model:value="params.topN"
            :min="1"
            :precision="0"
            :show-button="false"
            clearable
            placeholder="留空不传"
            class="lm-rerank-studio__number"
          />
        </div>

        <!-- 返回文档 -->
        <div class="lm-playground__field">
          <span class="lm-playground__label">返回文档</span>
          <LmSelect
            v-model:value="params.returnDocuments"
            :options="RETURN_DOCS_OPTIONS"
          />
        </div>

        <!-- 高级参数折叠区 -->
        <div class="lm-rerank-studio__collapse-block">
          <button
            type="button"
            class="lm-rerank-studio__collapse-trigger"
            :aria-expanded="rawJsonOpen"
            @click="toggleRawJson"
          >
            <span class="lm-rerank-studio__collapse-title">
              <span>高级参数</span>
              <span
                v-if="rawJsonError"
                class="lm-rerank-studio__collapse-badge lm-rerank-studio__collapse-badge--error"
              >
                格式无效
              </span>
              <span
                v-else-if="isRawJsonOverride"
                class="lm-rerank-studio__collapse-badge lm-rerank-studio__collapse-badge--active"
              >
                已覆盖
              </span>
            </span>
            <n-icon :component="rawJsonOpen ? ChevronUpOutline : ChevronDownOutline" />
          </button>

          <div v-if="rawJsonOpen" class="lm-rerank-studio__collapse-body">
            <div class="lm-playground__field lm-rerank-studio__raw-field">
              <div class="lm-playground__label-row">
                <span class="lm-playground__label">原始请求 JSON</span>
                <n-button quaternary size="tiny" @click="handleRefillRawJson">
                  用当前表单重填
                </n-button>
              </div>
              <n-input
                :value="rawJsonText"
                type="textarea"
                :status="rawJsonError ? 'error' : undefined"
                :autosize="{ minRows: 6, maxRows: 14 }"
                placeholder='{"model": "...", "query": "...", "documents": [...]}'
                class="lm-rerank-studio__raw-json"
                @update:value="updateRawJson"
              />
              <div v-if="rawJsonError" class="lm-rerank-studio__raw-error">
                JSON 解析失败：{{ rawJsonError }}
              </div>
            </div>
          </div>
        </div>
      </div>
    </aside>

    <!-- 右侧：主调试画布区 -->
    <section class="lm-rerank-studio__stage">
      <header class="lm-rerank-studio__header">
        <div class="lm-rerank-studio__header-left">
          <span class="lm-rerank-studio__header-title">重排调试结果</span>
          <span v-if="running" class="lm-rerank-studio__running-pill">
            <i class="lm-rerank-studio__pulse-dot" />
            重排中 · {{ (elapsedMs / 1000).toFixed(1) }}s
          </span>
          <span
            v-else-if="latestRun?.status === 'done'"
            class="lm-rerank-studio__badge"
          >
            {{ latestRun.results.length }} 条结果
          </span>
        </div>
        <div class="lm-rerank-studio__header-actions">
          <n-button
            v-if="latestRun && !running"
            quaternary
            size="small"
            @click="clearResult"
          >
            <template #icon>
              <n-icon :component="TrashBinOutline" />
            </template>
            清空结果
          </n-button>
        </div>
      </header>

      <!-- 运行中状态 -->
      <div v-if="running" class="lm-rerank-studio__empty-wrap">
        <div class="lm-rerank-studio__loading-card">
          <span class="lm-rerank-studio__spinner" />
          <div class="lm-rerank-studio__loading-title">正在重排候选文档...</div>
          <div class="lm-rerank-studio__loading-meta">
            已耗时 {{ (elapsedMs / 1000).toFixed(1) }}s
          </div>
          <n-button size="small" type="error" secondary @click="stop">
            <template #icon>
              <n-icon :component="StopCircleOutline" />
            </template>
            停止请求
          </n-button>
        </div>
      </div>

      <!-- 空状态 Hero -->
      <div v-else-if="!latestRun" class="lm-rerank-studio__empty-wrap">
        <div class="lm-rerank-studio__empty">
          <div class="lm-rerank-studio__hero">
            <div class="lm-rerank-studio__hero-icon">
              <svg
                class="lm-rerank-studio__hero-svg"
                viewBox="0 0 120 96"
                fill="none"
                xmlns="http://www.w3.org/2000/svg"
                aria-hidden="true"
              >
                <circle cx="60" cy="48" r="38" class="lm-hero-svg__glow" />
                <ellipse cx="59" cy="84" rx="34" ry="3.5" class="lm-hero-svg__shadow" />
                <g transform="rotate(-7 60 50)">
                  <rect
                    x="22"
                    y="20"
                    width="68"
                    height="54"
                    rx="9"
                    class="lm-hero-svg__card-back"
                  />
                </g>
                <rect x="26" y="18" width="68" height="58" rx="10" class="lm-hero-svg__card" />
                <rect x="32" y="24" width="56" height="38" rx="6" class="lm-hero-svg__viewport" />
                <!-- 降序相关性排序条 -->
                <circle cx="40" cy="33" r="3" class="lm-hero-svg__accent" />
                <rect x="46" y="31" width="35" height="4" rx="2" class="lm-hero-svg__accent" />
                <circle cx="40" cy="43" r="2.6" class="lm-hero-svg__shape-mid" />
                <rect x="46" y="41" width="26" height="4" rx="2" class="lm-hero-svg__shape-mid" />
                <circle cx="40" cy="53" r="2.4" class="lm-hero-svg__shape-soft" />
                <rect x="46" y="51" width="16" height="4" rx="2" class="lm-hero-svg__shape-soft" />
                <rect x="33" y="67.5" width="24" height="3.2" rx="1.6" class="lm-hero-svg__bar-primary" />
                <rect x="61" y="67.5" width="12" height="3.2" rx="1.6" class="lm-hero-svg__bar-muted" />
                <circle cx="85" cy="69.1" r="2" class="lm-hero-svg__bar-muted" />
                <circle cx="93" cy="22" r="13" class="lm-hero-svg__badge-bg" />
                <circle cx="93" cy="22" r="9.5" class="lm-hero-svg__badge-tint" />
                <path
                  d="M 93 15.5 C 93.8 19.6 95.4 21.2 99.5 22 C 95.4 22.8 93.8 24.4 93 28.5 C 92.2 24.4 90.6 22.8 86.5 22 C 90.6 21.2 92.2 19.6 93 15.5 Z"
                  class="lm-hero-svg__sparkle"
                />
                <path
                  d="M 15 30.5 C 15.4 32.7 16.3 33.6 18.5 34 C 16.3 34.4 15.4 35.3 15 37.5 C 14.6 35.3 13.7 34.4 11.5 34 C 13.7 33.6 14.6 32.7 15 30.5 Z"
                  class="lm-hero-svg__sparkle-soft"
                />
                <circle cx="105" cy="61" r="2.2" class="lm-hero-svg__sparkle-soft" />
                <circle cx="19" cy="68" r="2.5" class="lm-hero-svg__ring-soft" />
              </svg>
            </div>
            <h3 class="lm-rerank-studio__hero-title">
              {{ hasModels ? '调试台已就绪，输入查询与候选文档开始重排' : '暂无已发布的重排模型' }}
            </h3>
            <p v-if="hasModels" class="lm-rerank-studio__hero-desc">
              输入查询与候选文档（一行一条），按相关性得分降序展示排名。
            </p>
            <div v-if="!hasModels && $slots['mode-empty']" class="lm-rerank-studio__hero-cta">
              <slot name="mode-empty" />
            </div>
          </div>
        </div>
      </div>

      <!-- 错误态卡片 -->
      <div v-else-if="latestRun.status === 'error'" class="lm-rerank-studio__empty-wrap">
        <div class="lm-rerank-studio__error-card">
          <div class="lm-rerank-studio__error-emblem">
            <n-icon :component="AlertCircleOutline" />
          </div>
          <div class="lm-rerank-studio__error-title">重排失败</div>
          <p class="lm-rerank-studio__error-msg">{{ latestRun.error || '请求失败' }}</p>
          <div v-if="errorTagsOf(latestRun.errorDetail).length" class="lm-rerank-studio__error-tags">
            <span
              v-for="tag in errorTagsOf(latestRun.errorDetail)"
              :key="tag"
              class="lm-rerank-studio__error-tag"
            >
              {{ tag }}
            </span>
          </div>
          <div class="lm-rerank-studio__error-actions">
            <n-button
              size="small"
              type="primary"
              secondary
              :disabled="!hasModels || sendDisabledReason !== null"
              @click="handleActionClick"
            >
              <template #icon>
                <n-icon :component="RefreshOutline" />
              </template>
              重试
            </n-button>
            <n-button size="small" quaternary @click="openJsonInspector">
              <template #icon>
                <n-icon :component="CodeSlashOutline" />
              </template>
              原始 JSON
            </n-button>
            <n-button size="small" quaternary @click="clearResult">
              <template #icon>
                <n-icon :component="TrashOutline" />
              </template>
              移除
            </n-button>
          </div>
        </div>
      </div>

      <!-- 成功结果区 -->
      <n-scrollbar v-else class="lm-rerank-studio__scroll">
        <div class="lm-rerank-studio__stream">
          <div class="lm-rerank-studio__result-head">
            <div class="lm-rerank-studio__result-meta">
              <span class="lm-rerank-studio__meta-pill lm-rerank-studio__meta-pill--ok">
                成功
              </span>
              <span class="lm-rerank-studio__meta-pill">
                model: {{ latestRun.model }}
              </span>
              <span class="lm-rerank-studio__meta-pill">
                耗时 {{ latestRun.elapsedMs }} ms
              </span>
              <span
                class="lm-rerank-studio__meta-pill lm-rerank-studio__meta-pill--query"
                :title="latestRun.query"
              >
                query: {{ latestRun.query }}
              </span>
              <span
                v-if="latestRun.usage?.promptTokens !== undefined"
                class="lm-rerank-studio__meta-pill"
              >
                prompt_tokens: {{ latestRun.usage.promptTokens }}
              </span>
              <span
                v-if="latestRun.usage?.totalTokens !== undefined"
                class="lm-rerank-studio__meta-pill"
              >
                total_tokens: {{ latestRun.usage.totalTokens }}
              </span>
              <button
                v-if="latestRun.requestId"
                type="button"
                class="lm-rerank-studio__meta-pill lm-rerank-studio__meta-pill--copy"
                title="点击复制 Request ID"
                @click="handleCopyText(latestRun.requestId, 'Request ID')"
              >
                <span>requestId: {{ latestRun.requestId }}</span>
                <n-icon :size="12" :component="CopyOutline" />
              </button>
            </div>
            <n-button size="small" secondary class="lm-rerank-studio__json-btn" @click="openJsonInspector">
              <template #icon>
                <n-icon :component="CodeSlashOutline" />
              </template>
              查看原始响应 JSON
            </n-button>
          </div>

          <div v-if="latestRun.results.length === 0" class="lm-rerank-studio__empty-result">
            模型未返回重排结果
          </div>

          <div v-else class="lm-rerank-studio__rank-list">
            <article
              v-for="(item, rankIdx) in latestRun.results"
              :key="`${rankIdx}-${item.index}`"
              class="lm-rerank-row"
              :class="{ 'lm-rerank-row--top': rankIdx === 0 }"
            >
              <span class="lm-rerank-row__no">{{ rankIdx + 1 }}</span>
              <div class="lm-rerank-row__main">
                <div class="lm-rerank-row__text">{{ resolveResultDocText(item) || '—' }}</div>
                <div class="lm-rerank-row__meta">
                  <span class="lm-rerank-row__origin">原 #{{ item.index }}</span>
                  <div class="lm-rerank-row__bar-track">
                    <div
                      class="lm-rerank-row__bar-fill"
                      :style="{ width: `${scoreBarPercent(item.relevanceScore)}%` }"
                    />
                  </div>
                  <span class="lm-rerank-row__score">
                    {{ item.relevanceScore.toFixed(4) }}
                  </span>
                </div>
              </div>
            </article>
          </div>
        </div>
      </n-scrollbar>

      <!-- 底部通栏输入区：上方 query 单行 + 下方候选文档多行 -->
      <footer class="lm-rerank-studio__composer">
        <div class="lm-rerank-studio__composer-inner">
          <n-tooltip :disabled="hasModels" placement="top">
            <template #trigger>
              <div
                class="lm-rerank-studio__composer-box"
                :class="{ 'lm-rerank-studio__composer-box--disabled': !hasModels }"
              >
                <n-input
                  v-model:value="query"
                  :disabled="!hasModels"
                  class="lm-rerank-studio__input lm-rerank-studio__query-input"
                  :placeholder="hasModels ? '输入查询（query）...' : NO_MODEL_TIP"
                  @keydown="handleInputKeydown"
                />
                <div class="lm-rerank-studio__input-divider" />
                <n-input
                  v-model:value="documentsText"
                  type="textarea"
                  :disabled="!hasModels"
                  class="lm-rerank-studio__input lm-rerank-studio__docs-input"
                  :autosize="{ minRows: 2, maxRows: 5 }"
                  :placeholder="hasModels ? '输入候选文档，一行一条...' : NO_MODEL_TIP"
                  @keydown="handleInputKeydown"
                />
                <div class="lm-rerank-studio__composer-bar">
                  <div class="lm-rerank-studio__composer-left">
                    <span class="lm-rerank-studio__count-pill">
                      {{ documentLines.length === 0 ? '暂无文档' : `${documentLines.length} 篇文档` }}
                    </span>
                    <n-button
                      quaternary
                      size="small"
                      :disabled="!hasModels"
                      @click="fillExample"
                    >
                      <template #icon>
                        <n-icon :component="FlaskOutline" />
                      </template>
                      填入示例
                    </n-button>
                    <n-button
                      v-if="query.trim() || documentsText.trim()"
                      quaternary
                      size="small"
                      :disabled="!hasModels"
                      @click="clearInput"
                    >
                      清空
                    </n-button>
                  </div>
                  <div class="lm-rerank-studio__composer-actions">
                    <span class="lm-rerank-studio__shortcut">Ctrl/⌘ + Enter 发送</span>
                    <n-tooltip :show="tipShow" placement="top">
                      <template #trigger>
                        <span
                          class="lm-rerank-studio__send-wrap"
                          @mouseenter="hoveringBtn = !running && sendDisabledReason !== null"
                          @mouseleave="hoveringBtn = false"
                        >
                          <n-button
                            :type="running ? 'error' : hasModels ? 'primary' : 'default'"
                            :secondary="!running && !hasModels"
                            size="small"
                            class="lm-rerank-studio__send-btn"
                            :class="{ 'lm-rerank-studio__send-btn--disabled': !canSend }"
                            @click="handleActionClick"
                          >
                            {{ running ? '停止' : '开始重排' }}
                          </n-button>
                        </span>
                      </template>
                      {{ sendDisabledReason }}
                    </n-tooltip>
                  </div>
                </div>
              </div>
            </template>
            {{ NO_MODEL_TIP }}
          </n-tooltip>
        </div>
      </footer>
    </section>

    <!-- 原始响应 / 错误 JSON 检视抽屉 -->
    <JsonInspectorDrawer
      v-model:show="jsonDrawerVisible"
      :title="jsonDrawerTitle"
      :subtitle="jsonDrawerSubtitle"
      hint="完整原始响应 JSON 快照"
      :payload="jsonDrawerPayload"
    />
  </div>
</template>

<style scoped>
.lm-rerank-studio {
  display: flex;
  flex: 1;
  gap: 0;
  min-width: 0;
  min-height: 0;
  height: 100%;
}
.lm-playground__panel {
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
  width: 31rem;
  min-height: 0;
  background: var(--c-fill-1);
  border-right: 1px solid var(--c-line-strong);
  border-radius: 0;
}
.lm-playground__panel-head {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: space-between;
  height: 4rem;
  padding: 0 2rem;
  border-bottom: 1px solid var(--c-line);
}
.lm-playground__panel-body {
  flex: 1;
  min-height: 0;
  padding: 1.4rem 2rem;
  overflow-y: auto;
}
.lm-playground__panel-title {
  margin: 0;
  font-size: 1.35rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-playground__field {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  margin-bottom: 1.3rem;
}
.lm-playground__label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
}
.lm-playground__label {
  font-size: 1.25rem;
  font-weight: 500;
  color: var(--c-default);
}
.lm-playground__label--required::after {
  margin-left: 0.4rem;
  color: rgb(var(--n-error-color));
  content: "*";
}
.lm-rerank-studio__number {
  width: 100%;
}
.lm-rerank-studio__health-warn {
  display: flex;
  align-items: flex-start;
  gap: 0.5rem;
  padding: 0.6rem 0.8rem;
  font-size: 1.15rem;
  line-height: 1.45;
  color: var(--c-warning-text);
  background: rgba(var(--n-warning-color), 0.08);
  border-radius: 0.5rem;
}
.lm-rerank-studio__health-warn .n-icon {
  flex-shrink: 0;
  margin-top: 0.15rem;
}
.lm-rerank-studio__caps {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.lm-rerank-studio__cap-tag {
  padding: 0.1rem 0.6rem;
  font-size: 1.15rem;
  line-height: 1.5;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.lm-rerank-studio__collapse-block {
  margin-top: 0.2rem;
  padding-top: 1.2rem;
  border-top: 1px solid var(--c-line);
}
.lm-rerank-studio__collapse-trigger {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
  width: 100%;
  padding: 0;
  font-size: 1.2rem;
  font-weight: 500;
  color: var(--c-secondary);
  cursor: pointer;
  background: transparent;
  border: none;
  transition: color 0.15s ease;
}
.lm-rerank-studio__collapse-trigger:hover {
  color: var(--c-default);
}
.lm-rerank-studio__collapse-title {
  display: inline-flex;
  align-items: center;
  gap: 0.6rem;
}
.lm-rerank-studio__collapse-badge {
  padding: 0.05rem 0.55rem;
  font-size: 1.05rem;
  font-weight: 500;
  line-height: 1.45;
  border-radius: 99rem;
}
.lm-rerank-studio__collapse-badge--active {
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border: 1px solid var(--c-primary-edge);
}
.lm-rerank-studio__collapse-badge--error {
  color: var(--c-error-text);
  background: rgba(var(--n-error-color), 0.1);
}
.lm-rerank-studio__collapse-body {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  margin-top: 1rem;
}
.lm-rerank-studio__raw-field {
  margin-bottom: 0;
}
.lm-rerank-studio__raw-json :deep(textarea) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  line-height: 1.55;
}
.lm-rerank-studio__raw-error {
  font-size: 1.15rem;
  line-height: 1.45;
  color: var(--c-error-text);
  word-break: break-word;
}

.lm-rerank-studio__stage {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--c-fill-1);
}
.lm-rerank-studio__header {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  height: 4rem;
  padding: 0 2rem;
  background: var(--c-fill-1);
  border-bottom: 1px solid var(--c-line);
}
.lm-rerank-studio__header-left {
  display: flex;
  align-items: center;
  gap: 0.8rem;
  min-width: 0;
}
.lm-rerank-studio__header-title {
  font-size: 1.35rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-rerank-studio__badge {
  padding: 0.1rem 0.7rem;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
}
.lm-rerank-studio__running-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.15rem 0.8rem;
  font-size: 1.15rem;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
}
.lm-rerank-studio__pulse-dot {
  width: 0.6rem;
  height: 0.6rem;
  background: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-rr-pulse 1.5s infinite ease-in-out;
}
.lm-rerank-studio__empty-wrap {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow-y: auto;
  padding: 2.4rem 2.4rem 3.2rem;
}
.lm-rerank-studio__empty {
  width: 100%;
  max-width: 58rem;
}
.lm-rerank-studio__hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 1rem;
  text-align: center;
}
.lm-rerank-studio__hero-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 12rem;
  height: 9.6rem;
  margin-bottom: 0.4rem;
}
.lm-rerank-studio__hero-svg {
  display: block;
  width: 100%;
  height: 100%;
}
.lm-rerank-studio__hero-title {
  margin: 0;
  font-size: 1.55rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-rerank-studio__hero-desc {
  max-width: 56rem;
  margin: 0;
  font-size: 1.3rem;
  line-height: 1.7;
  color: var(--c-default);
}
.lm-rerank-studio__hero-cta {
  margin-top: 0.8rem;
}
.lm-rerank-studio__loading-card {
  width: min(100%, 36rem);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 1rem;
  padding: 2.6rem 2rem;
  text-align: center;
  background: var(--c-fill-2);
  border: 1px solid var(--c-line-strong);
  border-radius: 1rem;
}
.lm-rerank-studio__spinner {
  width: 2.6rem;
  height: 2.6rem;
  border: 0.25rem solid var(--c-line-strong);
  border-top-color: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-rr-spin 0.8s infinite linear;
}
.lm-rerank-studio__loading-title {
  font-size: 1.4rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-rerank-studio__loading-meta {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-secondary);
}
.lm-rerank-studio__error-card {
  width: min(100%, 44rem);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.8rem;
  padding: 2.2rem 2rem 1.8rem;
  text-align: center;
  background: var(--c-fill-2);
  border: 1px solid var(--c-line-strong);
  border-radius: 1rem;
}
.lm-rerank-studio__error-emblem {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 4.2rem;
  height: 4.2rem;
  font-size: 2.2rem;
  color: rgb(var(--n-error-color));
  background: rgba(var(--n-error-color), 0.1);
  border-radius: 50%;
}
.lm-rerank-studio__error-title {
  font-size: 1.45rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-rerank-studio__error-msg {
  max-width: 38rem;
  margin: 0;
  font-size: 1.25rem;
  line-height: 1.6;
  color: var(--c-secondary);
  word-break: break-word;
}
.lm-rerank-studio__error-tags {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 0.4rem;
}
.lm-rerank-studio__error-tag {
  padding: 0.15rem 0.65rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.1rem;
  color: var(--c-error-text);
  background: rgba(var(--n-error-color), 0.08);
  border-radius: 0.4rem;
}
.lm-rerank-studio__error-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 0.6rem;
  margin-top: 0.6rem;
}

.lm-rerank-studio__scroll {
  flex: 1;
  min-height: 0;
}
.lm-rerank-studio__stream {
  width: 100%;
  max-width: 96rem;
  padding: 1.8rem 2.4rem;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 1.4rem;
}
.lm-rerank-studio__result-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 1.2rem;
}
.lm-rerank-studio__result-meta {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.lm-rerank-studio__json-btn {
  flex-shrink: 0;
}
.lm-rerank-studio__meta-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.2rem 0.85rem;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line);
  border-radius: 99rem;
}
.lm-rerank-studio__meta-pill--ok {
  font-weight: 500;
  color: var(--c-success-text);
  background: rgba(var(--n-success-color), 0.1);
  border-color: transparent;
}
.lm-rerank-studio__meta-pill--query {
  max-width: 28rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-rerank-studio__meta-pill--copy {
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease;
}
.lm-rerank-studio__meta-pill--copy:hover {
  color: var(--c-primary-text);
  border-color: var(--c-primary-edge);
}
.lm-rerank-studio__empty-result {
  padding: 2rem;
  font-size: 1.3rem;
  color: var(--c-secondary);
  text-align: center;
  background: var(--c-fill-2);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
}

.lm-rerank-studio__rank-list {
  display: flex;
  flex-direction: column;
  gap: 1rem;
}
.lm-rerank-row {
  display: flex;
  align-items: flex-start;
  gap: 1.2rem;
  padding: 1.3rem 1.5rem;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
  transition: border-color 0.18s ease;
}
.lm-rerank-row:hover {
  border-color: var(--c-primary-edge);
}
.lm-rerank-row--top {
  border-color: var(--c-primary-edge);
  background: var(--c-primary-tint);
}
.lm-rerank-row__no {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 2.4rem;
  height: 2.4rem;
  margin-top: 0.1rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.2rem;
  font-weight: 700;
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border: 1px solid var(--c-primary-edge);
  border-radius: 0.6rem;
}
.lm-rerank-row--top .lm-rerank-row__no {
  color: var(--c-inverse);
  background: rgb(var(--n-primary-color));
  border-color: rgb(var(--n-primary-color));
}
:global(html.dark) .lm-rerank-row--top .lm-rerank-row__no {
  color: var(--c-strong);
}
.lm-rerank-row__main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
}
.lm-rerank-row__text {
  font-size: 1.3rem;
  line-height: 1.6;
  color: var(--c-strong);
  word-break: break-word;
}
.lm-rerank-row__meta {
  display: flex;
  align-items: center;
  gap: 1rem;
}
.lm-rerank-row__origin {
  flex-shrink: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  color: var(--c-secondary);
}
.lm-rerank-row__bar-track {
  flex: 1;
  height: 0.6rem;
  overflow: hidden;
  background: var(--c-fill-4);
  border-radius: 99rem;
}
.lm-rerank-row__bar-fill {
  height: 100%;
  background: rgb(var(--n-primary-color));
  border-radius: 99rem;
  transition: width 0.25s ease;
}
.lm-rerank-row__score {
  flex-shrink: 0;
  width: 6.4rem;
  text-align: right;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.2rem;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
}

.lm-rerank-studio__composer {
  flex-shrink: 0;
  padding: 0.8rem 2rem 1.8rem;
  background: var(--c-fill-1);
}
.lm-rerank-studio__composer-inner {
  width: 100%;
  max-width: 96rem;
  margin: 0 auto;
}
.lm-rerank-studio__composer-box {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
  padding: 0.8rem 1.2rem;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.lm-rerank-studio__composer-box:hover:not(.lm-rerank-studio__composer-box--disabled) {
  border-color: rgba(var(--n-primary-color), 0.45);
}
.lm-rerank-studio__composer-box:focus-within:not(.lm-rerank-studio__composer-box--disabled) {
  border-color: rgb(var(--n-primary-color));
  box-shadow: 0 0 0 0.2rem rgba(var(--n-primary-color), 0.12);
}
.lm-rerank-studio__composer-box--disabled {
  background: var(--c-fill-2);
  border-color: var(--c-line-strong);
  cursor: not-allowed;
}
.lm-rerank-studio__input {
  --n-color: transparent;
  --n-color-focus: transparent;
  --n-color-disabled: transparent;
  --n-border: 0 solid transparent;
  --n-border-hover: 0 solid transparent;
  --n-border-focus: 0 solid transparent;
  --n-border-disabled: 0 solid transparent;
  --n-box-shadow-focus: none;
  --n-padding-vertical: 0.2rem;
  --n-padding-horizontal: 0;
}
.lm-rerank-studio__input :deep(.n-input__border),
.lm-rerank-studio__input :deep(.n-input__state-border) {
  display: none;
}
.lm-rerank-studio__docs-input :deep(textarea) {
  resize: none;
}
.lm-rerank-studio__input-divider {
  height: 1px;
  margin: 0.2rem 0;
  background: var(--c-line);
}
.lm-rerank-studio__composer-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
  padding-top: 0.4rem;
  border-top: 1px solid var(--c-line);
}
.lm-rerank-studio__composer-left {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
.lm-rerank-studio__count-pill {
  padding: 0.15rem 0.7rem;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  background: var(--c-fill-4);
  border-radius: 0.4rem;
}
.lm-rerank-studio__composer-actions {
  display: flex;
  align-items: center;
  gap: 1rem;
}
.lm-rerank-studio__shortcut {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  color: var(--c-tertiary);
  user-select: none;
}
.lm-rerank-studio__send-wrap {
  display: inline-flex;
}
.lm-rerank-studio__send-btn--disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* 与 ImageWorkspace / AudioEmptyHero 统一的多层次 SVG 色阶 */
.lm-hero-svg__glow {
  fill: rgba(var(--n-primary-color), 0.06);
}
.lm-hero-svg__shadow {
  fill: var(--c-line);
}
.lm-hero-svg__card-back {
  fill: var(--c-fill-4);
  stroke: var(--c-line-strong);
  stroke-width: 1.5;
}
.lm-hero-svg__card {
  fill: var(--c-fill-1);
  stroke: var(--c-line-strong);
  stroke-width: 1.5;
}
.lm-hero-svg__viewport {
  fill: rgba(var(--n-primary-color), 0.08);
}
.lm-hero-svg__accent {
  fill: rgba(var(--n-primary-color), 0.72);
}
.lm-hero-svg__shape-soft {
  fill: rgba(var(--n-primary-color), 0.24);
}
.lm-hero-svg__shape-mid {
  fill: rgba(var(--n-primary-color), 0.45);
}
.lm-hero-svg__bar-primary {
  fill: rgba(var(--n-primary-color), 0.3);
}
.lm-hero-svg__bar-muted {
  fill: var(--c-line-strong);
}
.lm-hero-svg__badge-bg {
  fill: var(--c-fill-1);
  stroke: rgba(var(--n-primary-color), 0.28);
  stroke-width: 1.5;
}
.lm-hero-svg__badge-tint {
  fill: rgba(var(--n-primary-color), 0.1);
}
.lm-hero-svg__sparkle {
  fill: var(--c-primary-text, rgb(var(--n-primary-color)));
}
.lm-hero-svg__sparkle-soft {
  fill: rgba(var(--n-primary-color), 0.42);
}
.lm-hero-svg__ring-soft {
  fill: none;
  stroke: rgba(var(--n-primary-color), 0.35);
  stroke-width: 1.4;
}

@media (max-width: 767px) {
  .lm-rerank-studio__result-head {
    flex-wrap: wrap;
  }
  .lm-playground__panel {
    position: fixed;
    inset-block: 0;
    left: 0;
    z-index: 2002;
    width: 85vw !important;
    max-width: 85vw;
    background: var(--c-fill-1);
    border-right: none;
    border-radius: 0 1rem 1rem 0;
    transform: translateX(-100%);
    transition: transform 0.25s ease;
    box-shadow: 0 0 2.4rem rgba(0, 0, 0, 0.18);
  }
  .lm-playground__panel--open {
    transform: translateX(0);
  }
}

@keyframes lm-rr-spin {
  to {
    transform: rotate(360deg);
  }
}
@keyframes lm-rr-pulse {
  0%, 100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.4;
    transform: scale(1.3);
  }
}
</style>
