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
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { copyToClipboard } from '../../utils/clipboard'
import LmSelect from '../form/LmSelect.vue'
import { buildEmbeddingCodeSnapshot } from './shared/code-snippets'
import JsonInspectorDrawer from './shared/JsonInspectorDrawer.vue'
import { MODEL_HEALTH_META, renderModelOptionLabel } from './shared/model-option'
import type {
  PlaygroundCodeSnapshot,
  PlaygroundEmbeddingEncodingFormat,
  PlaygroundEmbeddingItem,
  PlaygroundEmbeddingSender,
  PlaygroundErrorDetail,
  PlaygroundModelOption,
} from './types'
import { useEmbeddingPlayground } from './useEmbeddingPlayground'

interface Props {
  models: PlaygroundModelOption[]
  initialModel?: string | null
  sender?: PlaygroundEmbeddingSender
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
  inputText,
  inputLines,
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
} = useEmbeddingPlayground({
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

const ENCODING_FORMAT_OPTIONS: { label: string; value: PlaygroundEmbeddingEncodingFormat }[] = [
  { label: '不传（默认）', value: 'default' },
  { label: 'float', value: 'float' },
  { label: 'base64', value: 'base64' },
]

// ===== 发送校验 =====
const effectiveHasInput = computed(() => {
  const rawInput = effectivePayload.value.input
  if (typeof rawInput === 'string') return rawInput.trim().length > 0
  if (Array.isArray(rawInput)) return rawInput.length > 0
  return false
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
  if (!effectiveHasInput.value) {
    return isRawJsonOverride.value ? '原始 JSON 缺少有效的 input' : '请输入文本'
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

// ===== 向量展开 / 收起状态 =====
const expandedCards = reactive<Record<number, boolean>>({})

watch(latestRun, () => {
  for (const key of Object.keys(expandedCards)) {
    delete expandedCards[Number(key)]
  }
})

function isCardExpanded(index: number): boolean {
  return Boolean(expandedCards[index])
}

function toggleCardExpand(index: number) {
  expandedCards[index] = !expandedCards[index]
}

const PREVIEW_DIM_COUNT = 8
const RAW_BASE64_PREVIEW_LEN = 120

function formatVectorPreview(item: PlaygroundEmbeddingItem): string {
  if (item.values === null) {
    const raw = item.rawBase64 ?? ''
    return raw.length > RAW_BASE64_PREVIEW_LEN
      ? `${raw.slice(0, RAW_BASE64_PREVIEW_LEN)}…`
      : raw
  }
  const preview = item.values
    .slice(0, PREVIEW_DIM_COUNT)
    .map((val) => val.toFixed(4))
    .join(', ')
  return item.values.length > PREVIEW_DIM_COUNT ? `${preview}, …` : preview
}

function formatVectorFull(item: PlaygroundEmbeddingItem): string {
  if (item.values === null) return item.rawBase64 ?? ''
  return item.values.map((val) => val.toFixed(6)).join(', ')
}

function canExpandItem(item: PlaygroundEmbeddingItem): boolean {
  if (item.values === null) return (item.rawBase64?.length ?? 0) > RAW_BASE64_PREVIEW_LEN
  return item.values.length > PREVIEW_DIM_COUNT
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

async function handleCopyVector(item: PlaygroundEmbeddingItem) {
  const payload = item.values !== null ? JSON.stringify(item.values) : (item.rawBase64 ?? '')
  await handleCopyText(payload, `#${item.index} 向量`)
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
  jsonDrawerSubtitle.value = run.requestId || run.model || 'POST /v1/embeddings'
  jsonDrawerPayload.value = run.rawResponse ?? {
    model: run.model,
    status: run.status,
    elapsed_ms: run.elapsedMs,
  }
  jsonDrawerVisible.value = true
}

function getCodeSnapshot(): PlaygroundCodeSnapshot {
  return buildEmbeddingCodeSnapshot(effectivePayload.value, props.codeBaseUrl, {
    isRawOverride: isRawJsonOverride.value,
  })
}

defineExpose({ getCodeSnapshot })
</script>

<template>
  <div class="lm-embedding-studio">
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
            :placeholder="hasModels ? '请选择向量模型' : '暂无可用向量模型'"
            filterable
          />
          <div v-if="currentModelWarning" class="lm-embedding-studio__health-warn">
            <n-icon :component="AlertCircleOutline" />
            <span>{{ currentModelWarning }}</span>
          </div>
          <div v-if="currentModelOption?.tags?.length" class="lm-embedding-studio__caps">
            <span
              v-for="tag in currentModelOption.tags"
              :key="tag"
              class="lm-embedding-studio__cap-tag"
            >
              {{ tag }}
            </span>
          </div>
        </div>

        <!-- 编码格式 -->
        <div class="lm-playground__field">
          <span class="lm-playground__label">编码格式</span>
          <LmSelect
            v-model:value="params.encodingFormat"
            :options="ENCODING_FORMAT_OPTIONS"
          />
        </div>

        <!-- 向量维度 -->
        <div class="lm-playground__field">
          <span class="lm-playground__label">向量维度</span>
          <n-input-number
            v-model:value="params.dimensions"
            :min="1"
            :precision="0"
            :show-button="false"
            clearable
            placeholder="留空不传"
            class="lm-embedding-studio__number"
          />
        </div>

        <!-- 高级参数折叠区 -->
        <div class="lm-embedding-studio__collapse-block">
          <button
            type="button"
            class="lm-embedding-studio__collapse-trigger"
            :aria-expanded="rawJsonOpen"
            @click="toggleRawJson"
          >
            <span class="lm-embedding-studio__collapse-title">
              <span>高级参数</span>
              <span
                v-if="rawJsonError"
                class="lm-embedding-studio__collapse-badge lm-embedding-studio__collapse-badge--error"
              >
                格式无效
              </span>
              <span
                v-else-if="isRawJsonOverride"
                class="lm-embedding-studio__collapse-badge lm-embedding-studio__collapse-badge--active"
              >
                已覆盖
              </span>
            </span>
            <n-icon :component="rawJsonOpen ? ChevronUpOutline : ChevronDownOutline" />
          </button>

          <div v-if="rawJsonOpen" class="lm-embedding-studio__collapse-body">
            <div class="lm-playground__field lm-embedding-studio__raw-field">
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
                placeholder='{"model": "...", "input": [...]}'
                class="lm-embedding-studio__raw-json"
                @update:value="updateRawJson"
              />
              <div v-if="rawJsonError" class="lm-embedding-studio__raw-error">
                JSON 解析失败：{{ rawJsonError }}
              </div>
            </div>
          </div>
        </div>
      </div>
    </aside>

    <!-- 右侧：主调试画布区 -->
    <section class="lm-embedding-studio__stage">
      <header class="lm-embedding-studio__header">
        <div class="lm-embedding-studio__header-left">
          <span class="lm-embedding-studio__header-title">向量调试结果</span>
          <span v-if="running" class="lm-embedding-studio__running-pill">
            <i class="lm-embedding-studio__pulse-dot" />
            生成中 · {{ (elapsedMs / 1000).toFixed(1) }}s
          </span>
          <span
            v-else-if="latestRun?.status === 'done'"
            class="lm-embedding-studio__badge"
          >
            {{ latestRun.items.length }} 条向量
          </span>
        </div>
        <div class="lm-embedding-studio__header-actions">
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
      <div v-if="running" class="lm-embedding-studio__empty-wrap">
        <div class="lm-embedding-studio__loading-card">
          <span class="lm-embedding-studio__spinner" />
          <div class="lm-embedding-studio__loading-title">正在生成向量...</div>
          <div class="lm-embedding-studio__loading-meta">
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
      <div v-else-if="!latestRun" class="lm-embedding-studio__empty-wrap">
        <div class="lm-embedding-studio__empty">
          <div class="lm-embedding-studio__hero">
            <div class="lm-embedding-studio__hero-icon">
              <svg
                class="lm-embedding-studio__hero-svg"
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
                <!-- 向量坐标轴与特征散点 -->
                <path
                  d="M 41 55 L 41 31 M 41 55 L 80 55"
                  class="lm-hero-svg__stroke-soft"
                  stroke-width="1.6"
                  stroke-linecap="round"
                />
                <path
                  d="M 41 55 L 55 39 L 71 45 L 77 32"
                  class="lm-hero-svg__stroke-mid"
                  stroke-width="1.8"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                />
                <circle cx="55" cy="39" r="3.4" class="lm-hero-svg__shape-mid" />
                <circle cx="71" cy="45" r="3" class="lm-hero-svg__shape-soft" />
                <circle cx="77" cy="32" r="3.8" class="lm-hero-svg__accent" />
                <circle cx="49" cy="49" r="2.2" class="lm-hero-svg__shape-soft" />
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
            <h3 class="lm-embedding-studio__hero-title">
              {{ hasModels ? '调试台已就绪，输入文本开始生成向量' : '暂无已发布的向量模型' }}
            </h3>
            <p v-if="hasModels" class="lm-embedding-studio__hero-desc">
              输入文本，一行一条；1 条发送字符串，多条自动打包为数组。
            </p>
            <div v-if="!hasModels && $slots['mode-empty']" class="lm-embedding-studio__hero-cta">
              <slot name="mode-empty" />
            </div>
          </div>
        </div>
      </div>

      <!-- 错误态卡片 -->
      <div v-else-if="latestRun.status === 'error'" class="lm-embedding-studio__empty-wrap">
        <div class="lm-embedding-studio__error-card">
          <div class="lm-embedding-studio__error-emblem">
            <n-icon :component="AlertCircleOutline" />
          </div>
          <div class="lm-embedding-studio__error-title">向量生成失败</div>
          <p class="lm-embedding-studio__error-msg">{{ latestRun.error || '请求失败' }}</p>
          <div v-if="errorTagsOf(latestRun.errorDetail).length" class="lm-embedding-studio__error-tags">
            <span
              v-for="tag in errorTagsOf(latestRun.errorDetail)"
              :key="tag"
              class="lm-embedding-studio__error-tag"
            >
              {{ tag }}
            </span>
          </div>
          <div class="lm-embedding-studio__error-actions">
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
      <n-scrollbar v-else class="lm-embedding-studio__scroll">
        <div class="lm-embedding-studio__stream">
          <div class="lm-embedding-studio__result-head">
            <div class="lm-embedding-studio__result-meta">
              <span class="lm-embedding-studio__meta-pill lm-embedding-studio__meta-pill--ok">
                成功
              </span>
              <span class="lm-embedding-studio__meta-pill">
                model: {{ latestRun.model }}
              </span>
              <span class="lm-embedding-studio__meta-pill">
                耗时 {{ latestRun.elapsedMs }} ms
              </span>
              <span
                v-if="latestRun.usage?.promptTokens !== undefined"
                class="lm-embedding-studio__meta-pill"
              >
                prompt_tokens: {{ latestRun.usage.promptTokens }}
              </span>
              <span
                v-if="latestRun.usage?.totalTokens !== undefined"
                class="lm-embedding-studio__meta-pill"
              >
                total_tokens: {{ latestRun.usage.totalTokens }}
              </span>
              <button
                v-if="latestRun.requestId"
                type="button"
                class="lm-embedding-studio__meta-pill lm-embedding-studio__meta-pill--copy"
                title="点击复制 Request ID"
                @click="handleCopyText(latestRun.requestId, 'Request ID')"
              >
                <span>requestId: {{ latestRun.requestId }}</span>
                <n-icon :size="12" :component="CopyOutline" />
              </button>
            </div>
            <n-button size="small" secondary class="lm-embedding-studio__json-btn" @click="openJsonInspector">
              <template #icon>
                <n-icon :component="CodeSlashOutline" />
              </template>
              查看原始响应 JSON
            </n-button>
          </div>

          <div v-if="latestRun.items.length === 0" class="lm-embedding-studio__empty-result">
            模型未返回向量数据
          </div>

          <div v-else class="lm-embedding-studio__vec-list">
            <article
              v-for="item in latestRun.items"
              :key="item.index"
              class="lm-embedding-card"
            >
              <div class="lm-embedding-card__head">
                <span class="lm-embedding-card__index">#{{ item.index }}</span>
                <span
                  class="lm-embedding-card__text"
                  :title="latestRun.sentInputs[item.index] ?? ''"
                >
                  {{ latestRun.sentInputs[item.index] ?? '—' }}
                </span>
                <span
                  v-if="item.decodeFailed"
                  class="lm-embedding-card__warn-tag"
                >
                  base64 解码失败 · 原始串
                </span>
                <span v-else class="lm-embedding-card__dim">
                  {{ item.values?.length ?? 0 }} 维
                </span>
                <n-button
                  quaternary
                  size="tiny"
                  title="复制向量"
                  aria-label="复制向量"
                  @click="handleCopyVector(item)"
                >
                  <template #icon>
                    <n-icon :component="CopyOutline" />
                  </template>
                </n-button>
              </div>

              <div
                class="lm-embedding-card__values"
                :class="{ 'lm-embedding-card__values--expanded': isCardExpanded(item.index) }"
              >
                {{ isCardExpanded(item.index) ? formatVectorFull(item) : formatVectorPreview(item) }}
              </div>

              <button
                v-if="canExpandItem(item)"
                type="button"
                class="lm-embedding-card__more"
                @click="toggleCardExpand(item.index)"
              >
                {{
                  isCardExpanded(item.index)
                    ? '收起'
                    : item.values !== null
                      ? `展开全部 ${item.values.length} 个数值`
                      : `展开全部 (${item.rawBase64?.length ?? 0} 字符)`
                }}
              </button>
            </article>
          </div>
        </div>
      </n-scrollbar>

      <!-- 底部通栏输入区 -->
      <footer class="lm-embedding-studio__composer">
        <div class="lm-embedding-studio__composer-inner">
          <n-tooltip :disabled="hasModels" placement="top">
            <template #trigger>
              <div
                class="lm-embedding-studio__composer-box"
                :class="{ 'lm-embedding-studio__composer-box--disabled': !hasModels }"
              >
                <n-input
                  v-model:value="inputText"
                  type="textarea"
                  :disabled="!hasModels"
                  class="lm-embedding-studio__input"
                  :autosize="{ minRows: 2, maxRows: 6 }"
                  :placeholder="hasModels ? '输入文本，一行一条...' : NO_MODEL_TIP"
                  @keydown="handleInputKeydown"
                />
                <div class="lm-embedding-studio__composer-bar">
                  <div class="lm-embedding-studio__composer-left">
                    <span class="lm-embedding-studio__count-pill">
                      {{ inputLines.length === 0 ? '暂无输入' : `${inputLines.length} 条输入` }}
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
                      v-if="inputText.trim()"
                      quaternary
                      size="small"
                      :disabled="!hasModels"
                      @click="clearInput"
                    >
                      清空
                    </n-button>
                  </div>
                  <div class="lm-embedding-studio__composer-actions">
                    <span class="lm-embedding-studio__shortcut">Ctrl/⌘ + Enter 发送</span>
                    <n-tooltip :show="tipShow" placement="top">
                      <template #trigger>
                        <span
                          class="lm-embedding-studio__send-wrap"
                          @mouseenter="hoveringBtn = !running && sendDisabledReason !== null"
                          @mouseleave="hoveringBtn = false"
                        >
                          <n-button
                            :type="running ? 'error' : hasModels ? 'primary' : 'default'"
                            :secondary="!running && !hasModels"
                            size="small"
                            class="lm-embedding-studio__send-btn"
                            :class="{ 'lm-embedding-studio__send-btn--disabled': !canSend }"
                            @click="handleActionClick"
                          >
                            {{ running ? '停止' : '生成向量' }}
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
      hint="超长向量数组与 base64 字段已自动摘要截断"
      :payload="jsonDrawerPayload"
    />
  </div>
</template>

<style scoped>
.lm-embedding-studio {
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
.lm-embedding-studio__number {
  width: 100%;
}
.lm-embedding-studio__health-warn {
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
.lm-embedding-studio__health-warn .n-icon {
  flex-shrink: 0;
  margin-top: 0.15rem;
}
.lm-embedding-studio__caps {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.lm-embedding-studio__cap-tag {
  padding: 0.1rem 0.6rem;
  font-size: 1.15rem;
  line-height: 1.5;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.lm-embedding-studio__collapse-block {
  margin-top: 0.2rem;
  padding-top: 1.2rem;
  border-top: 1px solid var(--c-line);
}
.lm-embedding-studio__collapse-trigger {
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
.lm-embedding-studio__collapse-trigger:hover {
  color: var(--c-default);
}
.lm-embedding-studio__collapse-title {
  display: inline-flex;
  align-items: center;
  gap: 0.6rem;
}
.lm-embedding-studio__collapse-badge {
  padding: 0.05rem 0.55rem;
  font-size: 1.05rem;
  font-weight: 500;
  line-height: 1.45;
  border-radius: 99rem;
}
.lm-embedding-studio__collapse-badge--active {
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border: 1px solid var(--c-primary-edge);
}
.lm-embedding-studio__collapse-badge--error {
  color: var(--c-error-text);
  background: rgba(var(--n-error-color), 0.1);
}
.lm-embedding-studio__collapse-body {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  margin-top: 1rem;
}
.lm-embedding-studio__raw-field {
  margin-bottom: 0;
}
.lm-embedding-studio__raw-json :deep(textarea) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  line-height: 1.55;
}
.lm-embedding-studio__raw-error {
  font-size: 1.15rem;
  line-height: 1.45;
  color: var(--c-error-text);
  word-break: break-word;
}

.lm-embedding-studio__stage {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--c-fill-1);
}
.lm-embedding-studio__header {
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
.lm-embedding-studio__header-left {
  display: flex;
  align-items: center;
  gap: 0.8rem;
  min-width: 0;
}
.lm-embedding-studio__header-title {
  font-size: 1.35rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-embedding-studio__badge {
  padding: 0.1rem 0.7rem;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
}
.lm-embedding-studio__running-pill {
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
.lm-embedding-studio__pulse-dot {
  width: 0.6rem;
  height: 0.6rem;
  background: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-emb-pulse 1.5s infinite ease-in-out;
}
.lm-embedding-studio__empty-wrap {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow-y: auto;
  padding: 2.4rem 2.4rem 3.2rem;
}
.lm-embedding-studio__empty {
  width: 100%;
  max-width: 58rem;
}
.lm-embedding-studio__hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 1rem;
  text-align: center;
}
.lm-embedding-studio__hero-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 12rem;
  height: 9.6rem;
  margin-bottom: 0.4rem;
}
.lm-embedding-studio__hero-svg {
  display: block;
  width: 100%;
  height: 100%;
}
.lm-embedding-studio__hero-title {
  margin: 0;
  font-size: 1.55rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-embedding-studio__hero-desc {
  max-width: 56rem;
  margin: 0;
  font-size: 1.3rem;
  line-height: 1.7;
  color: var(--c-default);
}
.lm-embedding-studio__hero-cta {
  margin-top: 0.8rem;
}
.lm-embedding-studio__loading-card {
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
.lm-embedding-studio__spinner {
  width: 2.6rem;
  height: 2.6rem;
  border: 0.25rem solid var(--c-line-strong);
  border-top-color: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-emb-spin 0.8s infinite linear;
}
.lm-embedding-studio__loading-title {
  font-size: 1.4rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-embedding-studio__loading-meta {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-secondary);
}
.lm-embedding-studio__error-card {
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
.lm-embedding-studio__error-emblem {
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
.lm-embedding-studio__error-title {
  font-size: 1.45rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-embedding-studio__error-msg {
  max-width: 38rem;
  margin: 0;
  font-size: 1.25rem;
  line-height: 1.6;
  color: var(--c-secondary);
  word-break: break-word;
}
.lm-embedding-studio__error-tags {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 0.4rem;
}
.lm-embedding-studio__error-tag {
  padding: 0.15rem 0.65rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.1rem;
  color: var(--c-error-text);
  background: rgba(var(--n-error-color), 0.08);
  border-radius: 0.4rem;
}
.lm-embedding-studio__error-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 0.6rem;
  margin-top: 0.6rem;
}

.lm-embedding-studio__scroll {
  flex: 1;
  min-height: 0;
}
.lm-embedding-studio__stream {
  width: 100%;
  max-width: 96rem;
  padding: 1.8rem 2.4rem;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 1.4rem;
}
.lm-embedding-studio__result-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 1.2rem;
}
.lm-embedding-studio__result-meta {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.lm-embedding-studio__json-btn {
  flex-shrink: 0;
}
.lm-embedding-studio__meta-pill {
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
.lm-embedding-studio__meta-pill--ok {
  font-weight: 500;
  color: var(--c-success-text);
  background: rgba(var(--n-success-color), 0.1);
  border-color: transparent;
}
.lm-embedding-studio__meta-pill--copy {
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease;
}
.lm-embedding-studio__meta-pill--copy:hover {
  color: var(--c-primary-text);
  border-color: var(--c-primary-edge);
}
.lm-embedding-studio__empty-result {
  padding: 2rem;
  font-size: 1.3rem;
  color: var(--c-secondary);
  text-align: center;
  background: var(--c-fill-2);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
}
.lm-embedding-studio__vec-list {
  display: flex;
  flex-direction: column;
  gap: 1.2rem;
}
.lm-embedding-card {
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
  padding: 1.4rem 1.6rem;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
  transition: border-color 0.18s ease;
}
.lm-embedding-card:hover {
  border-color: var(--c-primary-edge);
}
.lm-embedding-card__head {
  display: flex;
  align-items: center;
  gap: 0.8rem;
  min-width: 0;
}
.lm-embedding-card__index {
  flex-shrink: 0;
  padding: 0.1rem 0.65rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  font-weight: 600;
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border: 1px solid var(--c-primary-edge);
  border-radius: 0.45rem;
}
.lm-embedding-card__text {
  flex: 1;
  min-width: 0;
  font-size: 1.3rem;
  font-weight: 500;
  color: var(--c-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-embedding-card__dim {
  flex-shrink: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-secondary);
}
.lm-embedding-card__warn-tag {
  flex-shrink: 0;
  padding: 0.1rem 0.6rem;
  font-size: 1.1rem;
  color: var(--c-warning-text);
  background: rgba(var(--n-warning-color), 0.1);
  border-radius: 0.4rem;
}
.lm-embedding-card__values {
  padding: 0.8rem 1rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  line-height: 1.65;
  color: var(--c-default);
  background: var(--c-fill-2);
  border: 1px solid var(--c-line);
  border-radius: 0.6rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-embedding-card__values--expanded {
  max-height: 22rem;
  overflow-y: auto;
  white-space: normal;
  overflow-wrap: anywhere;
}
.lm-embedding-card__more {
  align-self: flex-start;
  padding: 0;
  font-size: 1.2rem;
  color: var(--c-primary-text);
  cursor: pointer;
  background: transparent;
  border: none;
}
.lm-embedding-card__more:hover {
  text-decoration: underline;
}

.lm-embedding-studio__composer {
  flex-shrink: 0;
  padding: 0.8rem 2rem 1.8rem;
  background: var(--c-fill-1);
}
.lm-embedding-studio__composer-inner {
  width: 100%;
  max-width: 96rem;
  margin: 0 auto;
}
.lm-embedding-studio__composer-box {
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
.lm-embedding-studio__composer-box:hover:not(.lm-embedding-studio__composer-box--disabled) {
  border-color: rgba(var(--n-primary-color), 0.45);
}
.lm-embedding-studio__composer-box:focus-within:not(.lm-embedding-studio__composer-box--disabled) {
  border-color: rgb(var(--n-primary-color));
  box-shadow: 0 0 0 0.2rem rgba(var(--n-primary-color), 0.12);
}
.lm-embedding-studio__composer-box--disabled {
  background: var(--c-fill-2);
  border-color: var(--c-line-strong);
  cursor: not-allowed;
}
.lm-embedding-studio__input {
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
.lm-embedding-studio__input :deep(.n-input__border),
.lm-embedding-studio__input :deep(.n-input__state-border) {
  display: none;
}
.lm-embedding-studio__input :deep(textarea) {
  resize: none;
}
.lm-embedding-studio__composer-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
  padding-top: 0.4rem;
  border-top: 1px solid var(--c-line);
}
.lm-embedding-studio__composer-left {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
.lm-embedding-studio__count-pill {
  padding: 0.15rem 0.7rem;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  background: var(--c-fill-4);
  border-radius: 0.4rem;
}
.lm-embedding-studio__composer-actions {
  display: flex;
  align-items: center;
  gap: 1rem;
}
.lm-embedding-studio__shortcut {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  color: var(--c-tertiary);
  user-select: none;
}
.lm-embedding-studio__send-wrap {
  display: inline-flex;
}
.lm-embedding-studio__send-btn--disabled {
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
.lm-hero-svg__stroke-mid {
  fill: none;
  stroke: rgba(var(--n-primary-color), 0.48);
}
.lm-hero-svg__stroke-soft {
  fill: none;
  stroke: rgba(var(--n-primary-color), 0.24);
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
  .lm-embedding-studio__result-head {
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

@keyframes lm-emb-spin {
  to {
    transform: rotate(360deg);
  }
}
@keyframes lm-emb-pulse {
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
