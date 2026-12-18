<script setup lang="ts">
import { message } from '@repo/hooks'
import {
  AlertCircleOutline,
  ArrowUndoOutline,
  CloseOutline,
  CloseCircleOutline,
  CodeSlashOutline,
  CopyOutline,
  DocumentOutline,
  DownloadOutline,
  ExpandOutline,
  FlaskOutline,
  ImageOutline,
  LockClosedOutline,
  LockOpenOutline,
  RefreshOutline,
  ShuffleOutline,
  TrashBinOutline,
  TrashOutline,
} from '@vicons/ionicons5'
import { NButton, NIcon, NInput, NModal, NScrollbar, NSlider, NSwitch, NTooltip } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { copyToClipboard } from '../../utils/clipboard'
import LmSelect from '../form/LmSelect.vue'
import { PLAYGROUND_IMAGE_PRESETS } from './presets'
import AspectRatioPicker from './shared/AspectRatioPicker.vue'
import { buildImageCodeSnapshot } from './shared/code-snippets'
import ImageViewerOverlay from './shared/ImageViewerOverlay.vue'
import JsonInspectorDrawer from './shared/JsonInspectorDrawer.vue'
import MediaUploadSlot from './shared/MediaUploadSlot.vue'
import { triggerMediaDownload } from './shared/media-utils'
import { MODEL_HEALTH_META, renderModelOptionLabel } from './shared/model-option'
import {
  PLAYGROUND_IMAGE_ASPECT_RATIOS,
  type PlaygroundCodeSnapshot,
  type PlaygroundGeneratedImage,
  type PlaygroundImageBatch,
  type PlaygroundImageQuality,
  type PlaygroundImageSender,
  type PlaygroundImageSubMode,
  type PlaygroundModelOption,
} from './types'
import { useImagePlayground } from './useImagePlayground'

interface Props {
  models: PlaygroundModelOption[]
  initialModel?: string | null
  sender?: PlaygroundImageSender
  apiKeyMissingReason?: string | null
  panelOpen?: boolean
  codeBaseUrl?: string
  /** 是否开放「图生图 / 编辑」子模式与参考底图入口(默认 true 开放,可显式传 false 关闭)。 */
  enableImageEdit?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  initialModel: null,
  sender: undefined,
  apiKeyMissingReason: null,
  panelOpen: false,
  codeBaseUrl: 'https://your-gateway/v1',
  enableImageEdit: true,
})

const emit = defineEmits<{
  'api-key-invalid': []
  'running-change': [count: number]
}>()

const {
  params,
  prompt,
  seedLocked,
  batches,
  activeCount,
  setAspectRatio,
  setReferenceFile,
  addReferenceFile,
  removeReferenceImage,
  setReferenceFromUrl,
  clearReferenceImage,
  clearReferenceImages,
  setMaskFile,
  clearMaskImage,
  resetParams,
  randomizeSeed,
  toggleSeedLock,
  generate,
  cancelBatch,
  removeBatch,
  removeImage,
  reuseBatch,
  rerunBatch,
  clear,
} = useImagePlayground({
  sender: props.sender,
  onError: (msg) => message.error(msg),
  maxReferenceMB: 64,
})

watch(activeCount, (count) => emit('running-change', count), { immediate: true })

// 暂时隐藏图生图/编辑能力时强制锁定文生图子模式并清理可能残留的参考底图
watch(
  () => props.enableImageEdit,
  (enabled) => {
    if (!enabled && params.subMode === 'i2i') {
      params.subMode = 't2i'
      clearReferenceImage()
    }
  },
  { immediate: true },
)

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

const currentRatioMeta = computed(
  () =>
    PLAYGROUND_IMAGE_ASPECT_RATIOS.find((item) => item.value === params.aspectRatio) ??
    PLAYGROUND_IMAGE_ASPECT_RATIOS[0],
)

const SUB_MODES: { value: PlaygroundImageSubMode; label: string }[] = [
  { value: 't2i', label: '文生图' },
  { value: 'i2i', label: '图生图 / 编辑' },
]

const COUNT_OPTIONS = [1, 2, 4] as const

const QUALITY_OPTIONS: { value: PlaygroundImageQuality; label: string }[] = [
  { value: 'standard', label: '标准' },
  { value: 'hd', label: '高清' },
]

// ===== 生成校验 =====
const generateDisabledReason = computed<string | null>(() => {
  if (!hasModels.value || params.model === '') return NO_MODEL_TIP
  if (props.apiKeyMissingReason) return props.apiKeyMissingReason
  if (
    props.enableImageEdit &&
    params.subMode === 'i2i' &&
    params.referenceImages.length === 0 &&
    !params.referenceImage
  ) {
    return '请先上传或指定参考图'
  }
  if (prompt.value.trim() === '') return '请输入提示词'
  return null
})
const canGenerate = computed(() => generateDisabledReason.value === null)

const fieldErrorVisible = ref(false)
const modelInvalid = computed(() => fieldErrorVisible.value && params.model === '')
watch(canGenerate, (ok) => {
  if (ok) fieldErrorVisible.value = false
})

const hoveringBtn = ref(false)
const tipPulse = ref(false)
let tipTimer: ReturnType<typeof setTimeout> | undefined
const tipShow = computed(
  () => generateDisabledReason.value !== null && (hoveringBtn.value || tipPulse.value),
)

function flashGenerateTip() {
  fieldErrorVisible.value = true
  if (props.apiKeyMissingReason) emit('api-key-invalid')
  tipPulse.value = true
  clearTimeout(tipTimer)
  tipTimer = setTimeout(() => {
    tipPulse.value = false
  }, 1600)
}

onBeforeUnmount(() => clearTimeout(tipTimer))

function handleGenerateClick() {
  if (canGenerate.value) void generate()
  else flashGenerateTip()
}

function handlePromptKeydown(event: KeyboardEvent) {
  if (!hasModels.value) return
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault()
    handleGenerateClick()
  }
}

function handleReset() {
  resetParams()
  message.success('调试参数已重置')
}

let presetCursor = 0

function applyPreset(preset: (typeof PLAYGROUND_IMAGE_PRESETS)[number]) {
  if (!hasModels.value) return
  prompt.value = preset.prompt
  setAspectRatio(preset.aspectRatio)
  message.success(`已填入「${preset.title}」测试用例`)
}

function fillNextTestCase() {
  if (!hasModels.value || PLAYGROUND_IMAGE_PRESETS.length === 0) return
  const preset = PLAYGROUND_IMAGE_PRESETS[presetCursor % PLAYGROUND_IMAGE_PRESETS.length]
  presetCursor += 1
  applyPreset(preset)
}

function handleUseAsReference(url: string) {
  setReferenceFromUrl(url)
  message.success('已设为图生图参考底图')
}

function handleRerun(batch: PlaygroundImageBatch) {
  if (!hasModels.value) return
  if (!props.enableImageEdit && batch.subMode === 'i2i') {
    reuseBatch({ ...batch, subMode: 't2i' })
    void generate()
    message.success('已复用批次参数并重新发起推理')
    return
  }
  void rerunBatch(batch)
  message.success('已复用批次参数并重新发起推理')
}

function handleReuseOnly(batch: PlaygroundImageBatch) {
  reuseBatch(props.enableImageEdit ? batch : { ...batch, subMode: 't2i' })
  message.success('已回填该批次参数')
}

function handleDownload(image: PlaygroundGeneratedImage, batch: PlaygroundImageBatch) {
  if (image.isArchive) {
    triggerMediaDownload(image.url, image.fileName || `llmpod-${batch.model}-${image.id}.zip`)
    return
  }
  triggerMediaDownload(
    image.url,
    image.fileName || `llmpod-${batch.model}-${image.id}.png`,
  )
}

async function handleCopyText(value: string, label: string) {
  try {
    await copyToClipboard(value)
    message.success(`已复制 ${label}`)
  } catch {
    message.error('复制失败，请手动复制')
  }
}

function aspectRatioStyle(ratio: string): string {
  return ratio.replace(':', ' / ')
}

function batchErrorTags(batch: PlaygroundImageBatch): string[] {
  const detail = batch.errorDetail
  if (!detail) return []
  const tags: string[] = []
  if (detail.status !== undefined) tags.push(`HTTP ${detail.status}`)
  if (detail.type) tags.push(detail.type)
  if (detail.code) tags.push(detail.code)
  return tags
}

// ===== JSON 响应检视抽屉 =====
const jsonDrawerVisible = ref(false)
const jsonDrawerTitle = ref('完整 JSON 响应')
const jsonDrawerSubtitle = ref('')
const jsonDrawerPayload = ref<Record<string, unknown> | null>(null)

function openJsonInspector(batch: PlaygroundImageBatch) {
  jsonDrawerTitle.value = batch.status === 'error' ? '失败错误 JSON 详情' : '完整 JSON 响应'
  jsonDrawerSubtitle.value = batch.requestId || `Batch #${batch.id}`
  jsonDrawerPayload.value = batch.rawResponse ?? {
    id: batch.id,
    model: batch.model,
    status: batch.status,
    size: batch.size,
    elapsed_seconds: batch.elapsedSeconds,
  }
  jsonDrawerVisible.value = true
}

// ===== Lightbox 大图预览 =====
const lightboxVisible = ref(false)
const lightboxItem = ref<{ batch: PlaygroundImageBatch; image: PlaygroundGeneratedImage } | null>(
  null,
)

const fullscreenViewerVisible = ref(false)

/** 当前详情弹窗所在批次的可预览非归档图片列表。 */
const lightboxPreviewImages = computed<PlaygroundGeneratedImage[]>(() =>
  lightboxItem.value
    ? lightboxItem.value.batch.images.filter((item) => !item.isArchive)
    : [],
)

/** 当前详情弹窗图片在全屏预览列表中的索引。 */
const fullscreenViewerIndex = computed(() => {
  const current = lightboxItem.value?.image
  if (!current) return 0
  const index = lightboxPreviewImages.value.findIndex((item) => item.id === current.id)
  return index >= 0 ? index : 0
})

/** 传给全屏预览的图片视图模型:补齐批次分辨率与提示词 alt。 */
const fullscreenViewerImages = computed(() => {
  const current = lightboxItem.value
  if (!current) return []
  const batch = current.batch
  return lightboxPreviewImages.value.map((item) => ({
    id: item.id,
    url: item.url,
    alt: batch.prompt,
    size: item.size || batch.size,
    fileName: item.fileName,
  }))
})

function openLightbox(batch: PlaygroundImageBatch, image: PlaygroundGeneratedImage) {
  lightboxItem.value = { batch, image }
  lightboxVisible.value = true
}

function openFullscreenViewer() {
  if (lightboxPreviewImages.value.length === 0) return
  fullscreenViewerVisible.value = true
}

/** 全屏切换同批次图片后,同步更新详情弹窗展示的图片与元数据。 */
function handleFullscreenIndexChange(nextIndex: number) {
  const current = lightboxItem.value
  const target = lightboxPreviewImages.value[nextIndex]
  if (!current || !target) return
  lightboxItem.value = { batch: current.batch, image: target }
}

function handleFullscreenDownload(index: number) {
  const current = lightboxItem.value
  const target = lightboxPreviewImages.value[index]
  if (!current || !target) return
  handleDownload(target, current.batch)
}

watch(lightboxVisible, (visible) => {
  if (!visible) fullscreenViewerVisible.value = false
})

function getCodeSnapshot(): PlaygroundCodeSnapshot {
  return buildImageCodeSnapshot(params, prompt.value, props.codeBaseUrl)
}

defineExpose({ getCodeSnapshot })
</script>

<template>
  <div class="lm-image-studio">
    <!-- 左侧:固定宽参数配置栏 -->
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
        <!-- 子模式切换:文生图 / 图生图(暂隐藏图生图/编辑能力时整栏不渲染) -->
        <div v-if="enableImageEdit" class="lm-image-studio__segment">
          <button
            v-for="item in SUB_MODES"
            :key="item.value"
            type="button"
            class="lm-image-studio__segment-btn"
            :class="{ 'lm-image-studio__segment-btn--active': params.subMode === item.value }"
            @click="params.subMode = item.value"
          >
            {{ item.label }}
          </button>
        </div>

        <!-- 模型选择(含部署实例健康圆点与框架标识) -->
        <div class="lm-playground__field">
          <span class="lm-playground__label lm-playground__label--required">推理模型</span>
          <LmSelect
            v-model:value="params.model"
            :options="models"
            :render-label="renderModelOptionLabel"
            :status="modelInvalid ? 'error' : undefined"
            :placeholder="hasModels ? '请选择图像生成模型' : '暂无可用图像模型'"
            filterable
          />
          <div v-if="currentModelWarning" class="lm-image-studio__health-warn">
            <n-icon :component="AlertCircleOutline" />
            <span>{{ currentModelWarning }}</span>
          </div>
          <div v-if="currentModelOption?.tags?.length" class="lm-image-studio__caps">
            <span
              v-for="tag in currentModelOption.tags"
              :key="tag"
              class="lm-image-studio__cap-tag"
            >
              {{ tag }}
            </span>
          </div>
        </div>

        <!-- 图生图多参考图 + 可选遮罩图 -->
        <div v-if="enableImageEdit && params.subMode === 'i2i'" class="lm-playground__field">
          <div class="lm-playground__label-row">
            <span class="lm-playground__label lm-playground__label--required">参考图（可多张）</span>
            <span v-if="params.referenceImages.length > 0" class="lm-playground__value">
              {{ params.referenceImages.length }} 张
            </span>
          </div>
          <div class="lm-image-studio__ref-grid">
            <div
              v-for="(url, idx) in params.referenceImages"
              :key="`${idx}-${url}`"
              class="lm-image-studio__ref-item"
            >
              <img :src="url" alt="参考图" class="lm-image-studio__ref-img" decoding="async" />
              <button
                type="button"
                class="lm-image-studio__ref-remove"
                title="移除这张参考图"
                @click="removeReferenceImage(idx)"
              >
                <n-icon :component="CloseOutline" />
              </button>
            </div>
            <MediaUploadSlot
              class="lm-image-studio__ref-add"
              :class="{ 'lm-image-studio__ref-add--full': params.referenceImages.length === 0 }"
              :preview-url="null"
              compact
              :title="params.referenceImages.length > 0 ? '继续添加' : '参考图'"
              :subtitle="
                params.referenceImages.length > 0
                  ? '可继续添加多张'
                  : '点击、拖拽，或在结果卡片悬停「设为参考图」'
              "
              @select="
                params.referenceImages.length > 0 ? addReferenceFile($event) : setReferenceFile($event)
              "
            />
          </div>
          <div v-if="params.referenceImages.length > 0" class="lm-image-studio__ref-hint">
            <span>支持多张原图编辑（单次请求体上限 64MB）</span>
            <n-button text size="tiny" @click="clearReferenceImages">
              清空参考图
            </n-button>
          </div>

          <div class="lm-image-studio__mask-field">
            <span class="lm-playground__label">遮罩图 Mask（可选）</span>
            <MediaUploadSlot
              :preview-url="params.maskImage"
              compact
              title="遮罩图"
              subtitle="白色区域重绘，黑色区域保留"
              @select="setMaskFile"
              @clear="clearMaskImage"
            />
          </div>

          <div class="lm-playground__label-row lm-image-studio__strength-row">
            <span class="lm-playground__label">重绘幅度 Strength</span>
            <span class="lm-playground__value">{{ params.strength.toFixed(2) }}</span>
          </div>
          <n-slider
            v-model:value="params.strength"
            class="lm-playground__slider"
            :min="0.1"
            :max="1"
            :step="0.05"
          />
        </div>

        <!-- 画幅比例可视化选择器 -->
        <div class="lm-playground__field">
          <div class="lm-playground__label-row">
            <span class="lm-playground__label">画幅比例</span>
            <span class="lm-playground__value">{{ currentRatioMeta.caption }}</span>
          </div>
          <AspectRatioPicker
            :model-value="params.aspectRatio"
            :options="PLAYGROUND_IMAGE_ASPECT_RATIOS"
            :columns="6"
            @update:model-value="setAspectRatio"
          />
        </div>

        <!-- 流式生成与预览张数 -->
        <div class="lm-playground__field lm-image-studio__switch-row">
          <span class="lm-playground__label">流式生成 (stream)</span>
          <n-switch
            v-model:value="params.stream"
            size="small"
          />
        </div>

        <div v-if="params.stream" class="lm-playground__field">
          <span class="lm-playground__label">预览张数 (partial_images)</span>
          <div class="lm-image-studio__mini-seg">
            <button
              v-for="partial in [0, 1, 2, 3]"
              :key="partial"
              type="button"
              class="lm-image-studio__mini-btn"
              :class="{ 'lm-image-studio__mini-btn--active': params.partialImages === partial }"
              @click="params.partialImages = partial"
            >
              {{ partial }}
            </button>
          </div>
        </div>

        <!-- 独立纵向表单项:生成张数 -->
        <div class="lm-playground__field">
          <span class="lm-playground__label">生成张数</span>
          <div class="lm-image-studio__mini-seg">
            <button
              v-for="count in COUNT_OPTIONS"
              :key="count"
              type="button"
              class="lm-image-studio__mini-btn"
              :class="{ 'lm-image-studio__mini-btn--active': params.count === count }"
              @click="params.count = count"
            >
              {{ count }} 张
            </button>
          </div>
        </div>

        <!-- 独立纵向表单项:画质档位 -->
        <div class="lm-playground__field">
          <span class="lm-playground__label">画质档位</span>
          <div class="lm-image-studio__mini-seg">
            <button
              v-for="opt in QUALITY_OPTIONS"
              :key="opt.value"
              type="button"
              class="lm-image-studio__mini-btn"
              :class="{ 'lm-image-studio__mini-btn--active': params.quality === opt.value }"
              @click="params.quality = opt.value"
            >
              {{ opt.label }}
            </button>
          </div>
        </div>

        <!-- 常驻展开的核心工程参数:Seed(锁定/随机) / CFG / 负向词 -->
        <div class="lm-playground__group-title">工程参数</div>

        <div class="lm-playground__field">
          <div class="lm-playground__label-row">
            <span class="lm-playground__label">随机种子 Seed</span>
            <div class="lm-image-studio__seed-ops">
              <n-tooltip placement="top">
                <template #trigger>
                  <n-button
                    text
                    size="tiny"
                    :type="seedLocked ? 'primary' : 'default'"
                    class="lm-image-studio__seed-action"
                    @click="toggleSeedLock"
                  >
                    <template #icon>
                      <n-icon :component="seedLocked ? LockClosedOutline : LockOpenOutline" />
                    </template>
                    {{ seedLocked ? '已锁定' : '锁定' }}
                  </n-button>
                </template>
                {{
                  seedLocked
                    ? '已锁定固定 Seed 便于 AB 对照，点击解锁'
                    : '锁定当前 Seed（为空时自动生成）'
                }}
              </n-tooltip>
              <n-button
                text
                size="tiny"
                class="lm-image-studio__seed-action"
                @click="randomizeSeed"
              >
                <template #icon>
                  <n-icon :component="ShuffleOutline" />
                </template>
                随机
              </n-button>
            </div>
          </div>
          <n-input
            v-model:value="params.seed"
            :readonly="seedLocked"
            placeholder="留空则每次随机生成"
            clearable
          />
        </div>

        <div class="lm-playground__field">
          <div class="lm-playground__label-row">
            <span class="lm-playground__label">引导系数 CFG</span>
            <span class="lm-playground__value">{{ params.guidanceScale.toFixed(1) }}</span>
          </div>
          <n-slider
            v-model:value="params.guidanceScale"
            class="lm-playground__slider"
            :min="1"
            :max="15"
            :step="0.5"
          />
        </div>

        <div class="lm-playground__field">
          <span class="lm-playground__label">反向提示词</span>
          <n-input
            v-model:value="params.negativePrompt"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 4 }"
            placeholder="排除画面缺陷，如：模糊、畸变、低画质、水印..."
          />
        </div>
      </div>
    </aside>

    <!-- 右侧:浅灰主调试输出画布 -->
    <section class="lm-image-studio__stage">
      <header class="lm-image-studio__header">
        <div class="lm-image-studio__header-left">
          <span class="lm-image-studio__header-title">调试输出 / 生成记录</span>
          <span class="lm-image-studio__badge">{{ batches.length }}</span>
          <span v-if="activeCount > 0" class="lm-image-studio__running-pill">
            <i class="lm-image-studio__pulse-dot" />
            {{ activeCount }} 组推理中
          </span>
        </div>
        <div class="lm-image-studio__header-actions">
          <n-button v-if="batches.length > 0" quaternary size="small" @click="clear">
            <template #icon>
              <n-icon :component="TrashBinOutline" />
            </template>
            清空记录
          </n-button>
        </div>
      </header>

      <!-- 空状态直接以 flex 布局居中,不包裹在 n-scrollbar 中,彻底避免垂直居中失效 -->
      <div v-if="batches.length === 0" class="lm-image-studio__empty-wrap">
        <div class="lm-image-studio__empty">
          <div class="lm-image-studio__hero">
            <div class="lm-image-studio__hero-icon">
              <svg
                class="lm-image-studio__hero-svg"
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
                <circle cx="44" cy="34" r="4.5" class="lm-hero-svg__accent" />
                <path
                  d="M 47 62 L 64.5 40.5 Q 67.5 37 70.5 40.5 L 88 53 L 88 56 Q 88 62 82 62 Z"
                  class="lm-hero-svg__shape-soft"
                />
                <path
                  d="M 32 54 L 47 42 Q 50 39.5 53 42 L 73 62 L 38 62 Q 32 62 32 56 Z"
                  class="lm-hero-svg__shape-mid"
                />
                <rect
                  x="33"
                  y="67.5"
                  width="24"
                  height="3.2"
                  rx="1.6"
                  class="lm-hero-svg__bar-primary"
                />
                <rect
                  x="61"
                  y="67.5"
                  width="12"
                  height="3.2"
                  rx="1.6"
                  class="lm-hero-svg__bar-muted"
                />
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
            <h3 class="lm-image-studio__hero-title">
              {{ hasModels ? '调试台已就绪，输入提示词开始推理' : '暂无已发布的图像生成模型' }}
            </h3>
            <p v-if="hasModels" class="lm-image-studio__hero-desc">
              支持固定 Seed 做参数对照、实时查看请求代码与完整 JSON 响应，点击下方测试用例即可快速验证。
            </p>
            <div v-if="!hasModels && $slots['mode-empty']" class="lm-image-studio__hero-cta">
              <slot name="mode-empty" />
            </div>
          </div>
        </div>
      </div>

      <!-- 有调试输出记录时启用滚动容器 -->
      <n-scrollbar v-else class="lm-image-studio__scroll">
        <div class="lm-image-studio__stream">
          <article v-for="batch in batches" :key="batch.id" class="lm-image-batch">
            <div class="lm-image-batch__head">
              <div class="lm-image-batch__meta-wrap">
                <p class="lm-image-batch__prompt">{{ batch.prompt }}</p>
                <div class="lm-image-batch__meta-tags">
                  <span class="lm-neutral-tag">{{ batch.model }}</span>
                  <span class="lm-neutral-tag">
                    {{ batch.subMode === 'i2i' ? '图生图' : '文生图' }}
                  </span>
                  <span class="lm-neutral-tag">
                    {{ batch.quality === 'hd' ? '高清' : '标准' }} · CFG {{ batch.guidanceScale }}
                  </span>
                </div>
              </div>
              <div class="lm-image-batch__ops">
                <n-button
                  v-if="batch.status === 'generating'"
                  size="tiny"
                  quaternary
                  type="error"
                  @click="cancelBatch(batch.id)"
                >
                  取消推理
                </n-button>
                <n-button v-else size="tiny" quaternary title="删除记录" @click="removeBatch(batch.id)">
                  <template #icon>
                    <n-icon :component="TrashOutline" />
                  </template>
                </n-button>
              </div>
            </div>

            <!-- 推理中骨架网格 -->
            <div
              v-if="batch.status === 'generating'"
              class="lm-image-batch__grid"
              :class="`lm-image-batch__grid--cols-${Math.min(Math.max(batch.images.length || batch.count, 1), 2)}`"
            >
              <template v-if="batch.images.length > 0">
                <div
                  v-for="img in batch.images"
                  :key="img.id"
                  class="lm-image-card lm-image-card--partial"
                  :style="{ aspectRatio: aspectRatioStyle(batch.aspectRatio) }"
                >
                  <img
                    :src="img.url"
                    :alt="batch.prompt"
                    class="lm-image-card__img"
                    decoding="async"
                  />
                  <span class="lm-image-card__partial">预览中</span>
                  <span v-if="img.size" class="lm-image-card__size">{{ img.size }}</span>
                </div>
              </template>
              <template v-else>
                <div
                  v-for="idx in batch.count"
                  :key="idx"
                  class="lm-image-batch__skeleton"
                  :style="{ aspectRatio: aspectRatioStyle(batch.aspectRatio) }"
                >
                  <span class="lm-image-batch__spinner" />
                  <span class="lm-image-batch__skeleton-text">
                    正在推理第 {{ idx }} / {{ batch.count }} 张 · {{ batch.elapsedSeconds.toFixed(1) }}s
                  </span>
                </div>
              </template>
            </div>

            <!-- 失败态 -->
            <div v-else-if="batch.status === 'error'" class="lm-image-batch__error">
              <n-icon :component="CloseCircleOutline" class="lm-image-batch__error-icon" />
              <div class="lm-image-batch__error-body">
                <div class="lm-image-batch__error-msg">{{ batch.error || '图像推理失败' }}</div>
                <div v-if="batchErrorTags(batch).length" class="lm-image-batch__error-tags">
                  <span
                    v-for="tag in batchErrorTags(batch)"
                    :key="tag"
                    class="lm-image-batch__error-tag"
                  >
                    {{ tag }}
                  </span>
                </div>
              </div>
            </div>

            <!-- 完成态结果网格 -->
            <div
              v-else
              class="lm-image-batch__grid"
              :class="`lm-image-batch__grid--cols-${Math.min(batch.images.length, 2)}`"
            >
              <div
                v-for="img in batch.images"
                :key="img.id"
                class="lm-image-card"
                :class="{ 'lm-image-card--archive': img.isArchive }"
                :style="img.isArchive ? undefined : { aspectRatio: aspectRatioStyle(batch.aspectRatio) }"
                @click="img.isArchive ? undefined : openLightbox(batch, img)"
              >
                <template v-if="img.isArchive">
                  <div class="lm-image-card__archive">
                    <n-icon :component="DocumentOutline" class="lm-image-card__archive-icon" />
                    <span class="lm-image-card__archive-name">{{ img.fileName || 'images.zip' }}</span>
                    <n-button
                      size="small"
                      type="primary"
                      secondary
                      @click.stop="handleDownload(img, batch)"
                    >
                      <template #icon>
                        <n-icon :component="DownloadOutline" />
                      </template>
                      下载 ZIP
                    </n-button>
                  </div>
                  <div class="lm-image-card__archive-ops" @click.stop>
                    <n-button size="tiny" quaternary title="删除文件" @click.stop="removeImage(batch.id, img.id)">
                      <template #icon>
                        <n-icon :component="TrashOutline" />
                      </template>
                    </n-button>
                  </div>
                </template>
                <template v-else>
                  <img :src="img.url" :alt="batch.prompt" class="lm-image-card__img" decoding="async" />
                  <span v-if="img.size" class="lm-image-card__size">{{ img.size }}</span>
                  <div class="lm-image-card__overlay" @click.stop>
                    <button
                      type="button"
                      class="lm-image-card__btn"
                      title="高清大图预览"
                      @click="openLightbox(batch, img)"
                    >
                      <n-icon :component="ExpandOutline" />
                      预览
                    </button>
                    <button
                      v-if="enableImageEdit"
                      type="button"
                      class="lm-image-card__btn"
                      title="作为图生图参考底图"
                      @click="handleUseAsReference(img.url)"
                    >
                      <n-icon :component="ImageOutline" />
                      设为参考图
                    </button>
                    <button
                      type="button"
                      class="lm-image-card__btn"
                      title="下载原图"
                      @click="handleDownload(img, batch)"
                    >
                      <n-icon :component="DownloadOutline" />
                    </button>
                    <button
                      type="button"
                      class="lm-image-card__btn"
                      title="删除单图"
                      @click="removeImage(batch.id, img.id)"
                    >
                      <n-icon :component="TrashOutline" />
                    </button>
                  </div>
                </template>
              </div>
            </div>

            <!-- 底部固定工程遥测栏:耗时 / 实际 Seed / 分辨率 / Request ID + 复用参数重跑 / 查看 JSON -->
            <footer class="lm-image-batch__telemetry">
              <div class="lm-image-batch__metrics">
                <span class="lm-metric">
                  <span class="lm-metric__key">耗时</span>
                  <code class="lm-metric__val">{{ batch.elapsedSeconds.toFixed(1) }}s</code>
                </span>
                <span class="lm-metric">
                  <span class="lm-metric__key">Seed</span>
                  <button
                    v-if="batch.actualSeed || batch.seed"
                    type="button"
                    class="lm-metric__copy"
                    title="点击复制 Seed"
                    @click="handleCopyText(batch.actualSeed || batch.seed, 'Seed')"
                  >
                    <code>{{ batch.actualSeed || batch.seed }}</code>
                    <n-icon :component="CopyOutline" />
                  </button>
                  <code v-else class="lm-metric__val">随机</code>
                </span>
                <span class="lm-metric">
                  <span class="lm-metric__key">分辨率</span>
                  <code class="lm-metric__val">{{ batch.size }}</code>
                </span>
                <span class="lm-metric">
                  <span class="lm-metric__key">Request ID</span>
                  <button
                    v-if="batch.requestId"
                    type="button"
                    class="lm-metric__copy"
                    title="点击复制 Request ID"
                    @click="handleCopyText(batch.requestId, 'Request ID')"
                  >
                    <code>{{ batch.requestId }}</code>
                    <n-icon :component="CopyOutline" />
                  </button>
                  <code v-else class="lm-metric__val">—</code>
                </span>
              </div>

              <div v-if="batch.status !== 'generating'" class="lm-image-batch__tele-ops">
                <n-button size="tiny" quaternary :disabled="!hasModels" @click="handleRerun(batch)">
                  <template #icon>
                    <n-icon :component="RefreshOutline" />
                  </template>
                  复用参数重跑
                </n-button>
                <n-button size="tiny" quaternary @click="openJsonInspector(batch)">
                  <template #icon>
                    <n-icon :component="CodeSlashOutline" />
                  </template>
                  查看完整 JSON 响应
                </n-button>
              </div>
            </footer>
          </article>
        </div>
      </n-scrollbar>

      <!-- 底部通栏吸底输入区(超宽屏居中限宽 96rem,移除冗余参数胶囊) -->
      <footer class="lm-image-studio__composer">
        <div class="lm-image-studio__composer-inner">
          <!-- 单行轻量冒烟测试 Chips(场景 B 初始就绪/日常调试快捷触发;无模型时隐藏) -->
          <div v-if="hasModels" class="lm-image-studio__smoke-bar">
            <span class="lm-image-studio__smoke-label">冒烟测试用例</span>
            <div class="lm-image-studio__smoke-chips">
              <n-tooltip
                v-for="preset in PLAYGROUND_IMAGE_PRESETS"
                :key="preset.title"
                placement="top"
                :style="{ maxWidth: '34rem' }"
              >
                <template #trigger>
                  <button
                    type="button"
                    class="lm-image-studio__smoke-chip"
                    :class="{
                      'lm-image-studio__smoke-chip--active': prompt.trim() === preset.prompt,
                    }"
                    @click="applyPreset(preset)"
                  >
                    {{ preset.title }}
                  </button>
                </template>
                {{ preset.prompt }}
              </n-tooltip>
            </div>
          </div>

          <n-tooltip :disabled="hasModels" placement="top">
            <template #trigger>
              <div
                class="lm-image-studio__composer-box"
                :class="{ 'lm-image-studio__composer-box--disabled': !hasModels }"
              >
                <n-input
                  v-model:value="prompt"
                  type="textarea"
                  :disabled="!hasModels"
                  class="lm-image-studio__input"
                  :autosize="{ minRows: 2, maxRows: 5 }"
                  :placeholder="
                    hasModels
                      ? '输入图像生成提示词，描述主体、材质、光线与构图...'
                      : NO_MODEL_TIP
                  "
                  @keydown="handlePromptKeydown"
                />
                <div class="lm-image-studio__composer-bar">
                  <div class="lm-image-studio__composer-left">
                    <n-button
                      quaternary
                      size="small"
                      :disabled="!hasModels"
                      @click="fillNextTestCase"
                    >
                      <template #icon>
                        <n-icon :component="FlaskOutline" />
                      </template>
                      填入测试用例
                    </n-button>
                    <n-button
                      v-if="prompt.trim()"
                      quaternary
                      size="small"
                      :disabled="!hasModels"
                      @click="prompt = ''"
                    >
                      清空
                    </n-button>
                  </div>
                  <div class="lm-image-studio__composer-actions">
                    <span class="lm-image-studio__shortcut">Ctrl + Enter</span>
                    <n-tooltip :show="tipShow" placement="top">
                      <template #trigger>
                        <span
                          class="lm-image-studio__gen-wrap"
                          @mouseenter="hoveringBtn = !canGenerate"
                          @mouseleave="hoveringBtn = false"
                        >
                          <n-button
                            :type="hasModels ? 'primary' : 'default'"
                            :secondary="!hasModels"
                            size="small"
                            class="lm-image-studio__gen-btn"
                            :class="{ 'lm-image-studio__gen-btn--disabled': !canGenerate }"
                            @click="handleGenerateClick"
                          >
                            生成图像
                          </n-button>
                        </span>
                      </template>
                      {{ generateDisabledReason }}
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

    <!-- Lightbox 高清结果检视弹窗 -->
    <n-modal
      v-model:show="lightboxVisible"
      preset="card"
      :bordered="false"
      :close-on-esc="!fullscreenViewerVisible"
      :style="{ width: '88rem', maxWidth: '94vw' }"
      title="生成结果详情"
    >
      <div v-if="lightboxItem" class="lm-lightbox">
        <div class="lm-lightbox__canvas">
          <div class="lm-lightbox__img-stage">
            <img
              :src="lightboxItem.image.url"
              :alt="lightboxItem.batch.prompt"
              class="lm-lightbox__img"
              title="点击全屏查看"
              @click="openFullscreenViewer"
            />
            <n-tooltip placement="left">
              <template #trigger>
                <button
                  type="button"
                  class="lm-lightbox__fullscreen-btn"
                  aria-label="全屏查看"
                  @click.stop="openFullscreenViewer"
                >
                  <n-icon :size="16" :component="ExpandOutline" />
                </button>
              </template>
              全屏查看
            </n-tooltip>
          </div>
        </div>
        <div class="lm-lightbox__side">
          <div class="lm-lightbox__side-body">
            <div class="lm-lightbox__block">
              <div class="lm-lightbox__block-head">
                <div class="lm-lightbox__label">提示词</div>
                <button
                  type="button"
                  class="lm-lightbox__copy-btn"
                  aria-label="复制提示词"
                  title="复制提示词"
                  @click="handleCopyText(lightboxItem.batch.prompt, '提示词')"
                >
                  <n-icon :size="13" :component="CopyOutline" />
                  <span>复制</span>
                </button>
              </div>
              <p class="lm-lightbox__text">{{ lightboxItem.batch.prompt }}</p>
            </div>
            <div v-if="lightboxItem.image.revisedPrompt" class="lm-lightbox__block">
              <div class="lm-lightbox__block-head">
                <div class="lm-lightbox__label">模型改写提示词</div>
                <button
                  type="button"
                  class="lm-lightbox__copy-btn"
                  aria-label="复制改写提示词"
                  title="复制改写提示词"
                  @click="handleCopyText(lightboxItem.image.revisedPrompt, '改写提示词')"
                >
                  <n-icon :size="13" :component="CopyOutline" />
                  <span>复制</span>
                </button>
              </div>
              <p class="lm-lightbox__text">{{ lightboxItem.image.revisedPrompt }}</p>
            </div>
            <div class="lm-lightbox__meta">
              <div class="lm-lightbox__meta-item">
                <span>模型</span>
                <strong>{{ lightboxItem.batch.model }}</strong>
              </div>
              <div class="lm-lightbox__meta-item">
                <span>分辨率</span>
                <strong>{{ lightboxItem.image.size || lightboxItem.batch.size }}</strong>
              </div>
              <div class="lm-lightbox__meta-item">
                <span>Seed</span>
                <strong>{{ lightboxItem.batch.actualSeed || lightboxItem.batch.seed || '随机' }}</strong>
              </div>
              <div class="lm-lightbox__meta-item">
                <span>推理耗时</span>
                <strong>{{ lightboxItem.batch.elapsedSeconds.toFixed(1) }}s</strong>
              </div>
              <div v-if="lightboxItem.batch.requestId" class="lm-lightbox__meta-item lm-lightbox__meta-item--full">
                <span>Request ID</span>
                <strong>{{ lightboxItem.batch.requestId }}</strong>
              </div>
            </div>
          </div>
          <div class="lm-lightbox__actions">
            <n-button
              v-if="enableImageEdit"
              type="primary"
              block
              @click="
                handleUseAsReference(lightboxItem.image.url);
                lightboxVisible = false
              "
            >
              设为图生图参考底图
            </n-button>
            <n-button
              block
              @click="
                handleReuseOnly(lightboxItem.batch);
                lightboxVisible = false
              "
            >
              回填全部参数
            </n-button>
            <n-button
              quaternary
              block
              @click="handleDownload(lightboxItem.image, lightboxItem.batch)"
            >
              下载原图
            </n-button>
          </div>
        </div>
      </div>
    </n-modal>

    <!-- 完整 JSON 响应只读抽屉 -->
    <JsonInspectorDrawer
      v-model:show="jsonDrawerVisible"
      :title="jsonDrawerTitle"
      :subtitle="jsonDrawerSubtitle"
      :payload="jsonDrawerPayload"
    />

    <!-- 全屏图片预览暗房 -->
    <ImageViewerOverlay
      v-model:show="fullscreenViewerVisible"
      :images="fullscreenViewerImages"
      :current-index="fullscreenViewerIndex"
      @update:currentIndex="handleFullscreenIndexChange"
      @download="handleFullscreenDownload"
    />
  </div>
</template>

<style scoped>
.lm-image-studio {
  display: flex;
  flex: 1;
  gap: 0;
  min-width: 0;
  min-height: 0;
  height: 100%;
}
.lm-image-studio__segment {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 0.3rem;
  padding: 0.3rem;
  margin-bottom: 1.4rem;
  background: var(--c-fill-4);
  border-radius: 0.6rem;
}
.lm-image-studio__segment-btn {
  padding: 0.5rem 0.8rem;
  font-size: 1.25rem;
  font-weight: 500;
  color: var(--c-secondary);
  cursor: pointer;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 0.5rem;
  transition: color 0.2s ease, background-color 0.2s ease, border-color 0.2s ease;
}
.lm-image-studio__segment-btn:disabled {
  cursor: not-allowed;
  color: var(--c-disabled);
}
.lm-image-studio__segment-btn--active:not(:disabled) {
  color: var(--c-primary-text);
  background: var(--c-fill-1);
  border-color: var(--c-primary-edge);
  box-shadow: 0 0.1rem 0.2rem rgba(0, 0, 0, 0.04);
}
.lm-image-studio__segment-btn--active:disabled {
  color: var(--c-secondary);
  background: var(--c-fill-1);
  border-color: var(--c-line-strong);
}
.lm-image-studio__health-warn {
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
.lm-image-studio__health-warn .n-icon {
  flex-shrink: 0;
  margin-top: 0.15rem;
}
.lm-image-studio__caps {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.lm-image-studio__cap-tag {
  padding: 0.1rem 0.6rem;
  font-size: 1.15rem;
  line-height: 1.5;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.lm-image-studio__strength-row {
  margin-top: 0.4rem;
}
.lm-playground__field.lm-image-studio__switch-row {
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
}
.lm-image-studio__ref-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.8rem;
}
.lm-image-studio__ref-item {
  position: relative;
  height: 8.6rem;
  overflow: hidden;
  background: var(--c-terminal-bg);
  border: 0.1rem solid var(--c-line-strong);
  border-radius: 0.8rem;
}
.lm-image-studio__ref-img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.lm-image-studio__ref-remove {
  position: absolute;
  top: 0.5rem;
  right: 0.5rem;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 2rem;
  height: 2rem;
  padding: 0;
  font-size: 1.3rem;
  color: var(--c-terminal-text);
  cursor: pointer;
  background: rgba(0, 0, 0, 0.62);
  border: none;
  border-radius: 50%;
  transition: background-color 0.2s ease;
}
.lm-image-studio__ref-remove:hover {
  background: rgba(0, 0, 0, 0.82);
}
.lm-image-studio__ref-add {
  min-height: 8.6rem;
}
.lm-image-studio__ref-add--full {
  grid-column: 1 / -1;
}
.lm-image-studio__ref-hint {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
  font-size: 1.15rem;
  color: var(--c-tertiary);
}
.lm-image-studio__mask-field {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  padding-top: 0.8rem;
  margin-top: 0.4rem;
  border-top: 0.1rem dashed var(--c-line-strong);
}
.lm-image-studio__mini-seg {
  display: flex;
  gap: 0.3rem;
  padding: 0.3rem;
  background: var(--c-fill-4);
  border-radius: 0.6rem;
}
.lm-image-studio__mini-btn {
  flex: 1;
  padding: 0.45rem 0.6rem;
  font-size: 1.25rem;
  font-weight: 500;
  color: var(--c-secondary);
  cursor: pointer;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 0.5rem;
  transition: color 0.15s ease, background-color 0.15s ease, border-color 0.15s ease;
}
.lm-image-studio__mini-btn:disabled {
  cursor: not-allowed;
  color: var(--c-disabled);
}
.lm-image-studio__mini-btn--active:not(:disabled) {
  color: var(--c-primary-text);
  background: var(--c-fill-1);
  border-color: var(--c-primary-edge);
}
.lm-image-studio__mini-btn--active:disabled {
  color: var(--c-secondary);
  background: var(--c-fill-1);
  border-color: var(--c-line-strong);
}
.lm-image-studio__seed-ops {
  display: inline-flex;
  align-items: center;
  gap: 0.8rem;
}
.lm-image-studio__seed-action {
  font-size: 1.2rem;
}
.lm-image-studio__stage {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--c-fill-1);
}
.lm-image-studio__header {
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
.lm-image-studio__header-left {
  display: flex;
  align-items: center;
  gap: 0.8rem;
  min-width: 0;
}
.lm-image-studio__header-title {
  font-size: 1.35rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-image-studio__badge {
  padding: 0.1rem 0.7rem;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
}
.lm-image-studio__running-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.15rem 0.8rem;
  font-size: 1.15rem;
  font-weight: 500;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
}
.lm-image-studio__pulse-dot {
  width: 0.6rem;
  height: 0.6rem;
  background: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-img-pulse 1.5s infinite ease-in-out;
}
.lm-image-studio__scroll {
  flex: 1;
  min-height: 0;
}
.lm-image-studio__empty-wrap {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow-y: auto;
  padding: 2.4rem 2.4rem 4rem;
}
.lm-image-studio__empty {
  width: 100%;
  max-width: 58rem;
}
.lm-image-studio__hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 1rem;
  text-align: center;
}
.lm-image-studio__hero-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 12rem;
  height: 9.6rem;
  margin-bottom: 0.4rem;
}
.lm-image-studio__hero-svg {
  display: block;
  width: 100%;
  height: 100%;
}
.lm-image-studio__hero-title {
  margin: 0;
  font-size: 1.55rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-image-studio__hero-desc {
  max-width: 56rem;
  margin: 0;
  font-size: 1.3rem;
  line-height: 1.7;
  color: var(--c-default);
}
.lm-image-studio__hero-cta {
  margin-top: 0.8rem;
}
.lm-image-studio__stream {
  width: 100%;
  max-width: 96rem;
  padding: 2rem;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 1.6rem;
}
.lm-image-studio__composer {
  flex-shrink: 0;
  padding: 0.8rem 2rem 1.8rem;
  background: var(--c-fill-1);
}
.lm-image-studio__composer-inner {
  width: 100%;
  max-width: 96rem;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
}
.lm-image-studio__smoke-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.lm-image-studio__smoke-label {
  font-size: 1.15rem;
  font-weight: 500;
  color: var(--c-secondary);
  white-space: nowrap;
}
.lm-image-studio__smoke-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.lm-image-studio__smoke-chip {
  padding: 0.25rem 0.9rem;
  font-size: 1.2rem;
  line-height: 1.45;
  color: var(--c-default);
  cursor: pointer;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.5rem;
  transition: color 0.15s ease, border-color 0.15s ease, background-color 0.15s ease;
}
.lm-image-studio__smoke-chip:hover:not(.lm-image-studio__smoke-chip--active) {
  color: var(--c-strong);
  border-color: var(--c-primary-edge);
}
.lm-image-studio__smoke-chip--active {
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
  font-weight: 500;
}
.lm-image-studio__composer-box {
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
.lm-image-studio__composer-box:hover:not(.lm-image-studio__composer-box--disabled) {
  border-color: rgba(var(--n-primary-color), 0.45);
}
.lm-image-studio__composer-box:focus-within:not(.lm-image-studio__composer-box--disabled) {
  border-color: rgb(var(--n-primary-color));
  box-shadow: 0 0 0 0.2rem rgba(var(--n-primary-color), 0.12);
}
.lm-image-studio__composer-box--disabled {
  background: var(--c-fill-2);
  border-color: var(--c-line-strong);
  cursor: not-allowed;
}
.lm-image-studio__input {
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
.lm-image-studio__input :deep(.n-input__border),
.lm-image-studio__input :deep(.n-input__state-border) {
  display: none;
}
.lm-image-studio__input :deep(textarea) {
  resize: none;
}
.lm-image-studio__composer-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
  padding-top: 0.4rem;
  border-top: 1px solid var(--c-line);
}
.lm-image-studio__composer-left {
  display: flex;
  align-items: center;
  gap: 0.4rem;
}
.lm-image-studio__composer-actions {
  display: flex;
  align-items: center;
  gap: 1rem;
}
.lm-image-studio__shortcut {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  color: var(--c-tertiary);
  user-select: none;
}
.lm-image-studio__gen-wrap {
  display: inline-flex;
}
.lm-image-studio__gen-btn--disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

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
  fill: rgba(var(--n-primary-color), 0.22);
}
.lm-hero-svg__shape-mid {
  fill: rgba(var(--n-primary-color), 0.42);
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

.lm-neutral-tag {
  padding: 0.15rem 0.65rem;
  font-size: 1.15rem;
  line-height: 1.45;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
  white-space: nowrap;
}

.lm-image-batch {
  display: flex;
  flex-direction: column;
  gap: 1.2rem;
  padding: 1.6rem;
  background: var(--c-fill-2);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
}
.lm-image-batch__head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 1rem;
}
.lm-image-batch__meta-wrap {
  flex: 1;
  min-width: 20rem;
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
}
.lm-image-batch__prompt {
  margin: 0;
  font-size: 1.4rem;
  font-weight: 500;
  line-height: 1.5;
  color: var(--c-strong);
  word-break: break-word;
}
.lm-image-batch__meta-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}
.lm-image-batch__ops {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  flex-shrink: 0;
}
.lm-image-batch__grid {
  display: grid;
  gap: 1.2rem;
}
.lm-image-batch__grid--cols-1 {
  grid-template-columns: minmax(0, 48rem);
}
.lm-image-batch__grid--cols-2 {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
@media (max-width: 640px) {
  .lm-image-batch__grid--cols-2 {
    grid-template-columns: 1fr;
  }
}
.lm-image-batch__skeleton {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1rem;
  min-height: 18rem;
  border: 1px solid var(--c-line-strong);
  border-radius: 0.6rem;
  background: linear-gradient(110deg, var(--c-fill-4) 25%, var(--c-primary-tint) 50%, var(--c-fill-4) 75%);
  background-size: 200% 100%;
  animation: lm-img-shimmer 1.8s infinite linear;
}
.lm-image-batch__spinner {
  width: 2.2rem;
  height: 2.2rem;
  border: 0.2rem solid var(--c-line-strong);
  border-top-color: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-img-spin 0.8s infinite linear;
}
.lm-image-batch__skeleton-text {
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-secondary);
}
.lm-image-batch__error {
  display: flex;
  align-items: flex-start;
  gap: 0.8rem;
  padding: 1.2rem 1.4rem;
  color: var(--c-error-text);
  background: rgba(var(--n-error-color), 0.06);
  border: 1px solid rgba(var(--n-error-color), 0.2);
  border-radius: 0.6rem;
}
.lm-image-batch__error-icon {
  font-size: 1.8rem;
  flex-shrink: 0;
  margin-top: 0.1rem;
  color: rgb(var(--n-error-color));
}
.lm-image-batch__error-body {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  min-width: 0;
}
.lm-image-batch__error-msg {
  font-size: 1.3rem;
  word-break: break-word;
}
.lm-image-batch__error-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.lm-image-batch__error-tag {
  padding: 0.1rem 0.6rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.1rem;
  background: rgba(var(--n-error-color), 0.12);
  border-radius: 0.4rem;
}
.lm-image-batch__telemetry {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  padding-top: 1rem;
  border-top: 1px solid var(--c-line);
}
.lm-image-batch__metrics {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 1.4rem;
}
.lm-image-batch__tele-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
}
.lm-image-card--archive {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 12rem;
  padding: 1.6rem;
  cursor: default;
  background: var(--c-fill-2);
  border: 0.1rem solid var(--c-line-strong);
}
.lm-image-card__archive {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 1rem;
  text-align: center;
}
.lm-image-card__archive-icon {
  font-size: 3.6rem;
  color: var(--c-icon);
}
.lm-image-card__archive-name {
  max-width: 100%;
  font-size: 1.3rem;
  font-weight: 500;
  color: var(--c-strong);
  word-break: break-all;
}
.lm-image-card__archive-ops {
  position: absolute;
  top: 0.6rem;
  right: 0.6rem;
}
.lm-image-card__partial {
  position: absolute;
  top: 0.6rem;
  left: 0.6rem;
  padding: 0.15rem 0.6rem;
  font-size: 1.15rem;
  font-weight: 500;
  color: var(--c-terminal-text);
  background: rgba(0, 0, 0, 0.62);
  border-radius: 99rem;
}
.lm-image-card__size {
  position: absolute;
  bottom: 0.6rem;
  left: 0.6rem;
  padding: 0.1rem 0.5rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.1rem;
  color: var(--c-terminal-text);
  background: rgba(0, 0, 0, 0.55);
  border-radius: 0.4rem;
}

.lm-metric {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  font-size: 1.2rem;
}
.lm-metric__key {
  color: var(--c-secondary);
}
.lm-metric__val {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
}
.lm-metric__copy {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  padding: 0.1rem 0.5rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  color: var(--c-default);
  cursor: pointer;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
  transition: border-color 0.15s ease;
}
.lm-metric__copy:hover {
  color: var(--c-strong);
  border-color: var(--c-primary-edge);
}

.lm-image-card {
  position: relative;
  overflow: hidden;
  cursor: pointer;
  background: var(--c-terminal-bg);
  border-radius: 0.6rem;
}
.lm-image-card__img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  transition: transform 0.3s ease;
}
.lm-image-card:hover .lm-image-card__img {
  transform: scale(1.02);
}
.lm-image-card__overlay {
  position: absolute;
  inset-inline: 1rem;
  bottom: 1rem;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 0.6rem;
  padding: 0.6rem 0.8rem;
  background: rgba(0, 0, 0, 0.72);
  backdrop-filter: blur(0.8rem);
  border-radius: 0.6rem;
  opacity: 0;
  transition: opacity 0.2s ease;
}
.lm-image-card:hover .lm-image-card__overlay {
  opacity: 1;
}
.lm-image-card__btn {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.4rem 0.8rem;
  font-size: 1.2rem;
  color: var(--c-terminal-text);
  cursor: pointer;
  background: rgba(255, 255, 255, 0.14);
  border: none;
  border-radius: 0.5rem;
  transition: background-color 0.15s ease;
}
.lm-image-card__btn:hover {
  background: rgba(255, 255, 255, 0.26);
}

.lm-lightbox {
  display: flex;
  align-items: stretch;
  gap: 2rem;
  max-height: 70vh;
}
@media (max-width: 767px) {
  .lm-lightbox {
    flex-direction: column;
    max-height: none;
  }
}
.lm-lightbox__canvas {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 32rem;
  max-height: 70vh;
  padding: 1.6rem;
  overflow: hidden;
  background: var(--c-terminal-bg);
  border-radius: 0.8rem;
}
.lm-lightbox__img-stage {
  position: relative;
  display: inline-block;
  width: fit-content;
  max-width: 100%;
  max-height: calc(70vh - 3.2rem);
  line-height: 0;
  border-radius: 0.4rem;
}
.lm-lightbox__img {
  display: block;
  max-width: 100%;
  max-height: calc(70vh - 3.2rem);
  width: auto;
  height: auto;
  object-fit: contain;
  border-radius: 0.4rem;
  cursor: zoom-in;
}
.lm-lightbox__fullscreen-btn {
  position: absolute;
  top: 1rem;
  right: 1rem;
  z-index: 2;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 3.2rem;
  height: 3.2rem;
  padding: 0;
  margin: 0;
  color: var(--c-terminal-text);
  cursor: pointer;
  background: rgba(15, 18, 25, 0.64);
  border: 1px solid rgba(255, 255, 255, 0.24);
  border-radius: 0.6rem;
  box-shadow: 0 0.2rem 0.8rem rgba(0, 0, 0, 0.32);
  backdrop-filter: blur(0.8rem);
  appearance: none;
  transition: background-color 0.18s ease, border-color 0.18s ease, transform 0.18s ease;
}
.lm-lightbox__img-stage:hover .lm-lightbox__fullscreen-btn,
.lm-lightbox__fullscreen-btn:hover,
.lm-lightbox__fullscreen-btn:focus-visible {
  background: rgba(15, 18, 25, 0.86);
  border-color: rgba(255, 255, 255, 0.42);
}
.lm-lightbox__fullscreen-btn:hover {
  transform: scale(1.04);
}
.lm-lightbox__fullscreen-btn:active {
  transform: scale(0.95);
}
.lm-lightbox__fullscreen-btn:focus-visible {
  outline: 0.2rem solid rgba(var(--n-primary-color), 0.6);
  outline-offset: 0.1rem;
}
.lm-lightbox__side {
  width: 28rem;
  flex-shrink: 0;
  min-height: 0;
  max-height: 70vh;
  display: flex;
  flex-direction: column;
  gap: 1.4rem;
  overflow: hidden;
}
.lm-lightbox__side-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 1.4rem;
  overflow-y: auto;
  padding-right: 0.2rem;
  scrollbar-width: thin;
  scrollbar-color: var(--c-line-strong) transparent;
}
.lm-lightbox__side-body::-webkit-scrollbar {
  width: 0.4rem;
}
.lm-lightbox__side-body::-webkit-scrollbar-thumb {
  background: var(--c-line-strong);
  border-radius: 99rem;
}
@media (max-width: 767px) {
  .lm-lightbox__canvas {
    min-height: 24rem;
    max-height: 48vh;
  }
  .lm-lightbox__img-stage,
  .lm-lightbox__img {
    max-height: calc(48vh - 3.2rem);
  }
  .lm-lightbox__side {
    width: 100%;
    max-height: none;
    overflow: visible;
  }
  .lm-lightbox__side-body {
    overflow-y: visible;
    padding-right: 0;
  }
}
.lm-lightbox__block {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
.lm-lightbox__block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
}
.lm-lightbox__label {
  font-size: 1.2rem;
  color: var(--c-secondary);
}
.lm-lightbox__copy-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  padding: 0.15rem 0.5rem;
  font-size: 1.15rem;
  color: var(--c-secondary);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: 0.4rem;
  transition: color 0.15s ease, background-color 0.15s ease;
}
.lm-lightbox__copy-btn:hover {
  color: var(--c-strong);
  background: var(--c-fill-4);
}
.lm-lightbox__text {
  margin: 0;
  padding: 0.8rem 1rem;
  max-height: 12rem;
  overflow-y: auto;
  font-size: 1.3rem;
  line-height: 1.6;
  color: var(--c-default);
  background: var(--c-fill-4);
  border-radius: 0.6rem;
  word-break: break-word;
  white-space: pre-wrap;
  scrollbar-width: thin;
  scrollbar-color: var(--c-line-strong) transparent;
}
.lm-lightbox__text::-webkit-scrollbar {
  width: 0.4rem;
}
.lm-lightbox__text::-webkit-scrollbar-thumb {
  background: var(--c-line-strong);
  border-radius: 99rem;
}
.lm-lightbox__meta {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 0.8rem;
}
.lm-lightbox__meta-item {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
  padding: 0.8rem 1rem;
  font-size: 1.2rem;
  color: var(--c-secondary);
  background: var(--c-fill-4);
  border-radius: 0.6rem;
}
.lm-lightbox__meta-item--full {
  grid-column: span 2;
}
.lm-lightbox__meta-item strong {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-weight: 600;
  color: var(--c-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-lightbox__actions {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
  padding-top: 1.2rem;
  border-top: 1px solid var(--c-line);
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
.lm-playground__group-title {
  padding: 1.2rem 0 0.8rem;
  margin-top: 0.2rem;
  font-size: 1.2rem;
  font-weight: 500;
  color: var(--c-secondary);
  border-top: 1px solid var(--c-line);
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
.lm-playground__value {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-secondary);
}
@media (max-width: 767px) {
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

@keyframes lm-img-spin {
  to {
    transform: rotate(360deg);
  }
}
@keyframes lm-img-shimmer {
  0% {
    background-position: 200% 0;
  }
  100% {
    background-position: -200% 0;
  }
}
@keyframes lm-img-pulse {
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
