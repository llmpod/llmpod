<script setup lang="ts">
import { message } from '@repo/hooks'
import {
  AlertCircleOutline,
  ArrowUndoOutline,
  ChevronDownOutline,
  ChevronUpOutline,
  CloseCircleOutline,
  CodeSlashOutline,
  CopyOutline,
  DownloadOutline,
  FilmOutline,
  FlaskOutline,
  InformationCircleOutline,
  LayersOutline,
  LockClosedOutline,
  LockOpenOutline,
  PlayOutline,
  RefreshOutline,
  ShuffleOutline,
  SwapHorizontalOutline,
  TimeOutline,
  TrashBinOutline,
  TrashOutline,
  VolumeHighOutline,
} from '@vicons/ionicons5'
import { NButton, NIcon, NInput, NScrollbar, NSlider, NSwitch, NTooltip } from 'naive-ui'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { copyToClipboard } from '../../utils/clipboard'
import LmSelect from '../form/LmSelect.vue'
import { PLAYGROUND_VIDEO_PRESETS } from './presets'
import AspectRatioPicker from './shared/AspectRatioPicker.vue'
import { buildVideoCodeSnapshot } from './shared/code-snippets'
import JsonInspectorDrawer from './shared/JsonInspectorDrawer.vue'
import MediaUploadSlot from './shared/MediaUploadSlot.vue'
import { triggerMediaDownload } from './shared/media-utils'
import { MODEL_HEALTH_META, renderModelOptionLabel } from './shared/model-option'
import {
  PLAYGROUND_VIDEO_CAMERA_OPTIONS,
  type PlaygroundCodeSnapshot,
  type PlaygroundModelOption,
  type PlaygroundVideoResolution,
  type PlaygroundVideoSender,
  type PlaygroundVideoSubMode,
  type PlaygroundVideoTask,
} from './types'
import { resolveVideoAspectRatioOptions, useVideoPlayground } from './useVideoPlayground'

interface Props {
  models: PlaygroundModelOption[]
  initialModel?: string | null
  sender?: PlaygroundVideoSender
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
  prompt,
  seedLocked,
  tasks,
  activeCount,
  setAspectRatio,
  setResolution,
  setFirstFrameFile,
  setLastFrameFile,
  setFirstFrameFromUrl,
  swapFrames,
  clearFirstFrame,
  clearLastFrame,
  resetParams,
  randomizeSeed,
  toggleSeedLock,
  submit,
  cancelTask,
  removeTask,
  reuseTask,
  retryTask,
  clear,
} = useVideoPlayground({
  sender: props.sender,
  onError: (msg) => message.error(msg),
  onComplete: (task) => {
    const shortPrompt = task.prompt.length > 16 ? `${task.prompt.slice(0, 16)}…` : task.prompt
    message.success(`异步视频任务「${shortPrompt}」生成完成`)
  },
})

watch(activeCount, (count) => emit('running-change', count), { immediate: true })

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

/** 按当前分辨率档位动态联动的画幅比例选项(彻底修复 1080p 误显 1280x720)。 */
const videoAspectRatioOptions = computed(() => resolveVideoAspectRatioOptions(params.resolution))

const SUB_MODES: { value: PlaygroundVideoSubMode; label: string }[] = [
  { value: 't2v', label: '文生视频' },
  { value: 'i2v', label: '图生视频' },
]

const DURATION_OPTIONS = [5, 8, 10] as const
const RESOLUTION_OPTIONS: PlaygroundVideoResolution[] = ['720p', '1080p']

/** 无可用模型时滑块与开关禁用态覆写:去掉亮色轨,统一收敛为中性灰。 */
const DISABLED_SLIDER_THEME = {
  fillColor: 'var(--c-line-strong)',
  fillColorHover: 'var(--c-line-strong)',
  dotBorder: '1px solid var(--c-line-strong)',
}

const DISABLED_SWITCH_THEME = {
  railColorActive: 'var(--c-line-strong)',
}

const motionLabel = computed(() => {
  if (params.motionLevel <= 3) return `轻柔 (${params.motionLevel})`
  if (params.motionLevel <= 7) return `适中 (${params.motionLevel})`
  return `剧烈 (${params.motionLevel})`
})

/** 异步队列各状态计数摘要。 */
const queueStats = computed(() => {
  let queued = 0
  let running = 0
  let done = 0
  let failed = 0
  for (const task of tasks.value) {
    if (task.status === 'queued') queued += 1
    else if (task.status === 'running') running += 1
    else if (task.status === 'done') done += 1
    else if (task.status === 'failed') failed += 1
  }
  return { queued, running, done, failed }
})

// ===== 提交校验 =====
const submitDisabledReason = computed<string | null>(() => {
  if (!hasModels.value || params.model === '') return NO_MODEL_TIP
  if (props.apiKeyMissingReason) return props.apiKeyMissingReason
  if (params.subMode === 'i2v' && !params.firstFrame) return '图生视频请先上传首帧图片'
  if (prompt.value.trim() === '') return '请输入视频描述提示词'
  return null
})
const canSubmit = computed(() => submitDisabledReason.value === null)

const fieldErrorVisible = ref(false)
const modelInvalid = computed(() => fieldErrorVisible.value && params.model === '')
watch(canSubmit, (ok) => {
  if (ok) fieldErrorVisible.value = false
})

const hoveringBtn = ref(false)
const tipPulse = ref(false)
let tipTimer: ReturnType<typeof setTimeout> | undefined
const tipShow = computed(
  () => submitDisabledReason.value !== null && (hoveringBtn.value || tipPulse.value),
)

function flashSubmitTip() {
  fieldErrorVisible.value = true
  if (props.apiKeyMissingReason) emit('api-key-invalid')
  tipPulse.value = true
  clearTimeout(tipTimer)
  tipTimer = setTimeout(() => {
    tipPulse.value = false
  }, 1600)
}

onBeforeUnmount(() => clearTimeout(tipTimer))

function handleSubmitClick() {
  if (canSubmit.value) void submit()
  else flashSubmitTip()
}

function handlePromptKeydown(event: KeyboardEvent) {
  if (!hasModels.value) return
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault()
    handleSubmitClick()
  }
}

function handleReset() {
  if (!hasModels.value) return
  resetParams()
  message.success('调试参数已重置')
}

let presetCursor = 0

function applyPreset(preset: (typeof PLAYGROUND_VIDEO_PRESETS)[number]) {
  if (!hasModels.value) return
  prompt.value = preset.prompt
  setAspectRatio(preset.aspectRatio)
  params.duration = preset.duration
  message.success(`已填入「${preset.title}」测试用例`)
}

function fillNextTestCase() {
  if (!hasModels.value || PLAYGROUND_VIDEO_PRESETS.length === 0) return
  const preset = PLAYGROUND_VIDEO_PRESETS[presetCursor % PLAYGROUND_VIDEO_PRESETS.length]
  presetCursor += 1
  applyPreset(preset)
}

function handleReuse(task: PlaygroundVideoTask) {
  reuseTask(task)
  message.success('已回填该任务参数')
}

function handleRetry(task: PlaygroundVideoTask) {
  if (!hasModels.value) return
  void retryTask(task)
  message.success('已重新提交异步视频任务')
}

function handleDownload(task: PlaygroundVideoTask) {
  if (!task.videoUrl) return
  triggerMediaDownload(task.videoUrl, `llmpod-${task.model}-${task.id}.mp4`)
}

async function handleCopyText(value: string, label: string) {
  try {
    await copyToClipboard(value)
    message.success(`已复制 ${label}`)
  } catch {
    message.error('复制失败，请手动复制')
  }
}

/** 按任务 ID 保存内嵌播放器引用,支持直接提取当前播放帧作为下一段图生视频首帧。 */
const videoPlayerRefs = new Map<number, HTMLVideoElement>()

function setVideoPlayerRef(taskId: number, el: unknown) {
  if (el instanceof HTMLVideoElement) videoPlayerRefs.set(taskId, el)
  else videoPlayerRefs.delete(taskId)
}

function handleExtractFrame(task: PlaygroundVideoTask) {
  const videoEl = videoPlayerRefs.get(task.id)
  if (videoEl && videoEl.videoWidth > 0 && videoEl.videoHeight > 0) {
    try {
      const canvas = document.createElement('canvas')
      canvas.width = videoEl.videoWidth
      canvas.height = videoEl.videoHeight
      const ctx = canvas.getContext('2d')
      if (ctx) {
        ctx.drawImage(videoEl, 0, 0, canvas.width, canvas.height)
        const dataUrl = canvas.toDataURL('image/png')
        canvas.toBlob((blob) => {
          setFirstFrameFromUrl(dataUrl, blob)
          message.success('已提取当前帧并填入「图生视频」首帧')
        }, 'image/png')
        return
      }
    } catch {
      // 跨域视频受浏览器安全策略限制,降级使用封面图或提示用户
    }
  }
  if (task.posterUrl) {
    setFirstFrameFromUrl(task.posterUrl)
    message.success('已复用该任务首帧封面')
    return
  }
  message.warning('当前视频源受跨域限制，请先下载后手动拖入首帧槽位')
}

function statusMeta(status: PlaygroundVideoTask['status']): { label: string; kind: string } {
  if (status === 'queued') return { label: '排队中', kind: 'queued' }
  if (status === 'running') return { label: '推理中', kind: 'running' }
  if (status === 'done') return { label: '生成完成', kind: 'done' }
  if (status === 'cancelled') return { label: '已取消', kind: 'cancelled' }
  return { label: '推理失败', kind: 'failed' }
}

function taskErrorTags(task: PlaygroundVideoTask): string[] {
  const detail = task.errorDetail
  if (!detail) return []
  const tags: string[] = []
  if (detail.status !== undefined) tags.push(`HTTP ${detail.status}`)
  if (detail.type) tags.push(detail.type)
  if (detail.code) tags.push(detail.code)
  if (detail.param) tags.push(`param=${detail.param}`)
  return tags
}

/** 失败任务报错堆栈折叠开关(按任务 ID 独立展开/收起)。 */
const expandedStacks = reactive<Record<number, boolean>>({})

function toggleErrorStack(taskId: number) {
  expandedStacks[taskId] = !expandedStacks[taskId]
}

function formatErrorStack(task: PlaygroundVideoTask): string {
  const parts: string[] = []
  if (task.errorDetail?.raw) {
    try {
      parts.push(JSON.stringify(task.errorDetail.raw, null, 2))
    } catch {
      // ignore stringify error
    }
  }
  if (task.errorDetail?.stack) {
    parts.push(task.errorDetail.stack)
  }
  if (parts.length === 0 && task.rawResponse) {
    try {
      parts.push(JSON.stringify(task.rawResponse, null, 2))
    } catch {
      // ignore
    }
  }
  return parts.join('\n\n') || task.error || '无额外堆栈信息'
}

// ===== JSON 响应检视抽屉 =====
const jsonDrawerVisible = ref(false)
const jsonDrawerTitle = ref('完整 JSON 响应')
const jsonDrawerSubtitle = ref('')
const jsonDrawerPayload = ref<Record<string, unknown> | null>(null)

function openJsonInspector(task: PlaygroundVideoTask) {
  jsonDrawerTitle.value = task.status === 'failed' ? '任务失败 JSON 详情' : '任务状态 / 响应 JSON'
  jsonDrawerSubtitle.value = task.remoteId || task.requestId || `Task #${task.id}`
  jsonDrawerPayload.value = task.rawResponse ?? {
    id: task.remoteId ?? `local-${task.id}`,
    status: task.status,
    progress: task.progress,
    model: task.model,
    resolution: task.resolution,
    size: task.size,
    duration: task.duration,
    elapsed_seconds: task.elapsedSeconds,
    ...(task.error ? { error: task.error } : {}),
  }
  jsonDrawerVisible.value = true
}

function getCodeSnapshot(): PlaygroundCodeSnapshot {
  return buildVideoCodeSnapshot(params, prompt.value, props.codeBaseUrl)
}

defineExpose({ getCodeSnapshot })
</script>

<template>
  <div class="lm-video-studio">
    <!-- 左侧:固定宽参数配置栏(无可用模型时整栏进入禁用态) -->
    <aside
      class="lm-playground__panel"
      :class="{
        'lm-playground__panel--open': panelOpen,
        'lm-playground__panel--disabled': !hasModels,
      }"
    >
      <div class="lm-playground__panel-head">
        <h3 class="lm-playground__panel-title">参数配置</h3>
        <n-button quaternary size="tiny" :disabled="!hasModels" @click="handleReset">
          <template #icon>
            <n-icon :component="ArrowUndoOutline" />
          </template>
          重置
        </n-button>
      </div>

      <n-tooltip :disabled="hasModels" placement="right">
        <template #trigger>
          <div class="lm-playground__panel-body">
            <!-- 子模式切换:文生视频 / 图生视频 -->
            <div class="lm-video-studio__segment" :class="{ 'is-disabled': !hasModels }">
              <button
                v-for="item in SUB_MODES"
                :key="item.value"
                type="button"
                :disabled="!hasModels"
                class="lm-video-studio__segment-btn"
                :class="{ 'lm-video-studio__segment-btn--active': params.subMode === item.value }"
                @click="params.subMode = item.value"
              >
                {{ item.label }}
              </button>
            </div>

            <!-- 模型选择(含实例健康状态圆点与框架标识) -->
            <div class="lm-playground__field">
              <span class="lm-playground__label lm-playground__label--required">推理模型</span>
              <LmSelect
                v-model:value="params.model"
                :options="models"
                :render-label="renderModelOptionLabel"
                :disabled="!hasModels"
                :status="modelInvalid ? 'error' : undefined"
                :placeholder="hasModels ? '请选择视频生成模型' : '暂无可用视频模型'"
                filterable
              />
              <div v-if="currentModelWarning" class="lm-video-studio__health-warn">
                <n-icon :component="AlertCircleOutline" />
                <span>{{ currentModelWarning }}</span>
              </div>
              <div v-if="currentModelOption?.tags?.length" class="lm-video-studio__caps">
                <span
                  v-for="tag in currentModelOption.tags"
                  :key="tag"
                  class="lm-video-studio__cap-tag"
                >
                  {{ tag }}
                </span>
              </div>
            </div>

            <!-- 首尾帧双槽位(图生视频) -->
            <div v-if="params.subMode === 'i2v'" class="lm-playground__field">
              <div class="lm-playground__label-row">
                <span class="lm-playground__label lm-playground__label--required">关键帧控制</span>
                <n-button
                  v-if="params.firstFrame || params.lastFrame"
                  text
                  size="tiny"
                  type="primary"
                  :disabled="!hasModels"
                  @click="swapFrames"
                >
                  <template #icon>
                    <n-icon :component="SwapHorizontalOutline" />
                  </template>
                  互换首尾帧
                </n-button>
              </div>
              <div class="lm-video-studio__frames">
                <MediaUploadSlot
                  compact
                  :disabled="!hasModels"
                  :preview-url="params.firstFrame"
                  title="首帧"
                  subtitle="必填"
                  @select="setFirstFrameFile"
                  @clear="clearFirstFrame"
                />
                <MediaUploadSlot
                  compact
                  :disabled="!hasModels"
                  :preview-url="params.lastFrame"
                  title="尾帧"
                  subtitle="可选"
                  @select="setLastFrameFile"
                  @clear="clearLastFrame"
                />
              </div>
            </div>

            <!-- 独立纵向表单项:视频时长 -->
            <div class="lm-playground__field">
              <span class="lm-playground__label">视频时长</span>
              <div class="lm-video-studio__mini-seg" :class="{ 'is-disabled': !hasModels }">
                <button
                  v-for="sec in DURATION_OPTIONS"
                  :key="sec"
                  type="button"
                  :disabled="!hasModels"
                  class="lm-video-studio__mini-btn"
                  :class="{ 'lm-video-studio__mini-btn--active': params.duration === sec }"
                  @click="params.duration = sec"
                >
                  {{ sec }}s
                </button>
              </div>
            </div>

            <!-- 独立纵向表单项:分辨率 -->
            <div class="lm-playground__field">
              <span class="lm-playground__label">输出分辨率</span>
              <div class="lm-video-studio__mini-seg" :class="{ 'is-disabled': !hasModels }">
                <button
                  v-for="res in RESOLUTION_OPTIONS"
                  :key="res"
                  type="button"
                  :disabled="!hasModels"
                  class="lm-video-studio__mini-btn"
                  :class="{ 'lm-video-studio__mini-btn--active': params.resolution === res }"
                  @click="setResolution(res)"
                >
                  {{ res }}
                </button>
              </div>
            </div>

            <!-- 画幅比例可视化选择器(与当前分辨率严格联动) -->
            <div class="lm-playground__field">
              <div class="lm-playground__label-row">
                <span class="lm-playground__label">画幅比例</span>
                <span class="lm-playground__value">{{ params.size }}</span>
              </div>
              <AspectRatioPicker
                :model-value="params.aspectRatio"
                :options="videoAspectRatioOptions"
                :columns="3"
                :disabled="!hasModels"
                @update:model-value="setAspectRatio"
              />
            </div>

            <!-- 音效开关 + 运镜动态幅度 -->
            <div class="lm-playground__field lm-playground__field--row">
              <div class="lm-playground__label-row">
                <span class="lm-playground__label">同步生成音效</span>
                <n-switch
                  v-model:value="params.generateAudio"
                  :disabled="!hasModels"
                  :theme-overrides="!hasModels ? DISABLED_SWITCH_THEME : undefined"
                  size="small"
                />
              </div>
              <span class="lm-playground__hint">按画面节奏同步生成环境音与声效</span>
            </div>

            <div class="lm-playground__field">
              <div class="lm-playground__label-row">
                <span class="lm-playground__label">运动幅度</span>
                <span class="lm-playground__value">{{ motionLabel }}</span>
              </div>
              <n-slider
                v-model:value="params.motionLevel"
                :disabled="!hasModels"
                :theme-overrides="!hasModels ? DISABLED_SLIDER_THEME : undefined"
                class="lm-playground__slider"
                :min="1"
                :max="10"
                :step="1"
              />
            </div>

            <!-- 常驻展开的核心工程参数:运镜 / Seed(锁定/随机) / 负向词 -->
            <div class="lm-playground__group-title">工程参数</div>

            <div class="lm-playground__field">
              <span class="lm-playground__label">运镜控制</span>
              <LmSelect
                v-model:value="params.cameraMotion"
                :options="PLAYGROUND_VIDEO_CAMERA_OPTIONS"
                :disabled="!hasModels"
              />
            </div>

            <div class="lm-playground__field">
              <div class="lm-playground__label-row">
                <span class="lm-playground__label">随机种子 Seed</span>
                <div class="lm-video-studio__seed-ops">
                  <n-tooltip placement="top">
                    <template #trigger>
                      <n-button
                        text
                        size="tiny"
                        :type="seedLocked ? 'primary' : 'default'"
                        :disabled="!hasModels"
                        class="lm-video-studio__seed-action"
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
                    :disabled="!hasModels"
                    class="lm-video-studio__seed-action"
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
                :disabled="!hasModels"
                :readonly="seedLocked"
                placeholder="留空则每次随机生成"
                clearable
              />
            </div>

            <div class="lm-playground__field">
              <span class="lm-playground__label">反向提示词</span>
              <n-input
                v-model:value="params.negativePrompt"
                type="textarea"
                :disabled="!hasModels"
                :autosize="{ minRows: 2, maxRows: 4 }"
                placeholder="排除画面缺陷，如：画面闪烁、畸变、字幕水印..."
              />
            </div>
          </div>
        </template>
        {{ NO_MODEL_TIP }}
      </n-tooltip>
    </aside>

    <!-- 右侧:浅灰异步任务队列主区 -->
    <section class="lm-video-studio__stage">
      <header class="lm-video-studio__header">
        <div class="lm-video-studio__header-left">
          <span class="lm-video-studio__header-title">异步任务队列</span>
          <span class="lm-video-studio__badge">{{ tasks.length }}</span>
          <span v-if="activeCount > 0" class="lm-video-studio__running-pill">
            <i class="lm-video-studio__pulse-dot" />
            {{ activeCount }} 个任务运行中
          </span>
        </div>
        <div class="lm-video-studio__header-actions">
          <n-button v-if="tasks.length > 0" quaternary size="small" @click="clear">
            <template #icon>
              <n-icon :component="TrashBinOutline" />
            </template>
            清空队列
          </n-button>
        </div>
      </header>

      <!-- 空状态直接以 flex 布局居中,不包裹在 n-scrollbar 中,彻底避免垂直居中失效 -->
      <div v-if="tasks.length === 0" class="lm-video-studio__empty-wrap">
        <div class="lm-video-studio__empty">
          <div class="lm-video-studio__hero">
            <div class="lm-video-studio__hero-icon">
              <svg
                class="lm-video-studio__hero-svg"
                viewBox="0 0 120 96"
                fill="none"
                xmlns="http://www.w3.org/2000/svg"
                aria-hidden="true"
              >
                <circle cx="60" cy="48" r="38" class="lm-hero-svg__glow" />
                <ellipse cx="59" cy="84" rx="36" ry="3.5" class="lm-hero-svg__shadow" />
                <g transform="rotate(6 60 50)">
                  <rect
                    x="26"
                    y="19"
                    width="70"
                    height="54"
                    rx="9"
                    class="lm-hero-svg__card-back"
                  />
                </g>
                <rect x="22" y="18" width="74" height="58" rx="10" class="lm-hero-svg__card" />
                <rect x="28" y="24" width="62" height="36" rx="6" class="lm-hero-svg__viewport" />
                <path
                  d="M 28 50 Q 44 43 59 50 T 90 47 L 90 54 Q 90 60 84 60 L 34 60 Q 28 60 28 54 Z"
                  class="lm-hero-svg__shape-soft"
                />
                <rect
                  x="33"
                  y="28.5"
                  width="9"
                  height="2.6"
                  rx="1.3"
                  class="lm-hero-svg__bar-primary"
                />
                <circle cx="59" cy="42" r="13" class="lm-hero-svg__play-ring" />
                <circle cx="59" cy="42" r="9.5" class="lm-hero-svg__play-bg" />
                <path
                  d="M 56.5 38.2 C 56.5 37.5 57.3 37.1 57.9 37.5 L 63.6 41.3 C 64.1 41.6 64.1 42.4 63.6 42.7 L 57.9 46.5 C 57.3 46.9 56.5 46.5 56.5 45.8 Z"
                  class="lm-hero-svg__play-icon"
                />
                <rect
                  x="29"
                  y="66.5"
                  width="60"
                  height="3.2"
                  rx="1.6"
                  class="lm-hero-svg__bar-muted"
                />
                <rect
                  x="29"
                  y="66.5"
                  width="26"
                  height="3.2"
                  rx="1.6"
                  class="lm-hero-svg__bar-primary"
                />
                <circle cx="55" cy="68.1" r="3" class="lm-hero-svg__playhead" />
                <circle cx="95" cy="22" r="13" class="lm-hero-svg__badge-bg" />
                <circle cx="95" cy="22" r="9.5" class="lm-hero-svg__badge-tint" />
                <path
                  d="M 95 15.5 C 95.8 19.6 97.4 21.2 101.5 22 C 97.4 22.8 95.8 24.4 95 28.5 C 94.2 24.4 92.6 22.8 88.5 22 C 92.6 21.2 94.2 19.6 95 15.5 Z"
                  class="lm-hero-svg__sparkle"
                />
                <path
                  d="M 14 54.5 C 14.4 56.7 15.3 57.6 17.5 58 C 15.3 58.4 14.4 59.3 14 61.5 C 13.6 59.3 12.7 58.4 10.5 58 C 12.7 57.6 13.6 56.7 14 54.5 Z"
                  class="lm-hero-svg__sparkle-soft"
                />
                <circle cx="16" cy="28" r="2.2" class="lm-hero-svg__sparkle-soft" />
                <circle cx="105" cy="62" r="2.5" class="lm-hero-svg__ring-soft" />
              </svg>
            </div>
            <h3 class="lm-video-studio__hero-title">
              {{ hasModels ? '异步调试队列已就绪，提交任务开始推理' : '暂无已发布的视频生成模型' }}
            </h3>
            <p v-if="hasModels" class="lm-video-studio__hero-desc">
              支持并发提交多个异步视频任务并在后台静默轮询（切页不中断渲染），实时跟踪排队、耗时与报错堆栈。
            </p>
            <div v-if="!hasModels && $slots['mode-empty']" class="lm-video-studio__hero-cta">
              <slot name="mode-empty" />
            </div>
          </div>
        </div>
      </div>

      <!-- 有异步任务记录时启用滚动容器 -->
      <n-scrollbar v-else class="lm-video-studio__scroll">
        <div class="lm-video-studio__queue-stream">
          <!-- 队列状态汇总条 -->
          <div class="lm-video-studio__stats-bar">
            <span class="lm-queue-stat">
              <i class="lm-queue-stat__dot lm-queue-stat__dot--queued" />
              排队中 {{ queueStats.queued }}
            </span>
            <span class="lm-queue-stat">
              <i class="lm-queue-stat__dot lm-queue-stat__dot--running" />
              推理中 {{ queueStats.running }}
            </span>
            <span class="lm-queue-stat">
              <i class="lm-queue-stat__dot lm-queue-stat__dot--done" />
              生成完成 {{ queueStats.done }}
            </span>
            <span class="lm-queue-stat">
              <i class="lm-queue-stat__dot lm-queue-stat__dot--failed" />
              推理失败 {{ queueStats.failed }}
            </span>
          </div>

          <article v-for="task in tasks" :key="task.id" class="lm-video-task">
            <!-- 任务卡片头部:状态机徽章 + Prompt + 规格 + 操作 -->
            <div class="lm-video-task__head">
              <div class="lm-video-task__title-col">
                <div class="lm-video-task__status-line">
                  <span
                    class="lm-video-task__status"
                    :class="`lm-video-task__status--${statusMeta(task.status).kind}`"
                  >
                    <i class="lm-video-task__status-dot" />
                    {{ statusMeta(task.status).label }}
                    <template v-if="task.status === 'running'">
                      · {{ task.progress }}%
                    </template>
                  </span>
                  <span class="lm-neutral-tag">{{ task.model }}</span>
                  <span class="lm-neutral-tag">
                    {{ task.subMode === 'i2v' ? '图生视频' : '文生视频' }}
                  </span>
                  <span class="lm-neutral-tag">
                    {{ task.resolution }} · {{ task.size }} · {{ task.duration }}s
                  </span>
                  <span v-if="task.generateAudio" class="lm-neutral-tag lm-neutral-tag--icon">
                    <n-icon :component="VolumeHighOutline" />
                    含音效
                  </span>
                </div>
                <p class="lm-video-task__prompt">{{ task.prompt }}</p>
              </div>

              <div class="lm-video-task__head-ops">
                <n-button
                  v-if="task.status === 'queued' || task.status === 'running'"
                  size="tiny"
                  quaternary
                  type="error"
                  @click="cancelTask(task.id)"
                >
                  取消任务
                </n-button>
                <n-button v-else size="tiny" quaternary title="删除记录" @click="removeTask(task.id)">
                  <template #icon>
                    <n-icon :component="TrashOutline" />
                  </template>
                </n-button>
              </div>
            </div>

            <!-- 状态 1/2:排队中 -> 推理中(已耗时 + 进度条 + 阶段文案) -->
            <div
              v-if="task.status === 'queued' || task.status === 'running'"
              class="lm-video-task__progress-panel"
            >
              <div class="lm-video-task__progress-meta">
                <span class="lm-video-task__stage-text">{{ task.stageText }}</span>
                <span class="lm-video-task__elapsed">
                  <n-icon :component="TimeOutline" />
                  已耗时 {{ task.elapsedSeconds }}s
                  <template v-if="task.status === 'running'"> · {{ task.progress }}%</template>
                </span>
              </div>
              <div class="lm-video-task__bar">
                <div
                  class="lm-video-task__bar-fill"
                  :class="{ 'lm-video-task__bar-fill--queued': task.status === 'queued' }"
                  :style="{
                    width: task.status === 'queued' ? '18%' : `${Math.max(8, task.progress)}%`,
                  }"
                />
              </div>
              <p class="lm-video-task__progress-hint">
                <n-icon :component="InformationCircleOutline" />
                <span>任务在后台持续静默轮询，切回文本对话或图像调试不会中断推理进度</span>
              </p>
            </div>

            <!-- 状态 3:生成完成(内嵌播放器 + 下载 + 帧提取) -->
            <div v-else-if="task.status === 'done'" class="lm-video-task__player-wrap">
              <video
                :ref="(el) => setVideoPlayerRef(task.id, el)"
                :key="task.videoUrl"
                :src="task.videoUrl"
                :poster="task.posterUrl"
                class="lm-video-task__video"
                controls
                playsinline
                loop
              />
            </div>

            <!-- 状态 4:推理失败 / 已取消(明确错误码 + 展开报错堆栈 + 一键重试) -->
            <div v-else class="lm-video-task__error-panel">
              <div class="lm-video-task__error-main">
                <n-icon :component="CloseCircleOutline" class="lm-video-task__error-icon" />
                <div class="lm-video-task__error-body">
                  <div class="lm-video-task__error-msg">
                    {{
                      task.status === 'cancelled' ? '任务已手动取消' : task.error || '视频推理失败'
                    }}
                  </div>
                  <div v-if="taskErrorTags(task).length" class="lm-video-task__error-tags">
                    <span
                      v-for="tag in taskErrorTags(task)"
                      :key="tag"
                      class="lm-video-task__error-tag"
                    >
                      {{ tag }}
                    </span>
                  </div>
                </div>
                <div class="lm-video-task__error-actions">
                  <n-button
                    v-if="task.status === 'failed'"
                    size="tiny"
                    quaternary
                    @click="toggleErrorStack(task.id)"
                  >
                    <template #icon>
                      <n-icon
                        :component="expandedStacks[task.id] ? ChevronUpOutline : ChevronDownOutline"
                      />
                    </template>
                    {{ expandedStacks[task.id] ? '收起堆栈' : '展开报错堆栈' }}
                  </n-button>
                  <n-button
                    size="tiny"
                    type="primary"
                    :disabled="!hasModels"
                    @click="handleRetry(task)"
                  >
                    <template #icon>
                      <n-icon :component="RefreshOutline" />
                    </template>
                    一键重试
                  </n-button>
                </div>
              </div>

              <!-- 可展开的报错堆栈排查面板 -->
              <div v-if="task.status === 'failed' && expandedStacks[task.id]" class="lm-video-task__stack-box">
                <div class="lm-video-task__stack-head">
                  <span>错误堆栈与原始详情</span>
                  <n-button
                    text
                    size="tiny"
                    @click="handleCopyText(formatErrorStack(task), '报错堆栈')"
                  >
                    <template #icon>
                      <n-icon :component="CopyOutline" />
                    </template>
                    复制堆栈
                  </n-button>
                </div>
                <pre class="lm-video-task__stack-pre">{{ formatErrorStack(task) }}</pre>
              </div>
            </div>

            <!-- 底部固定工程遥测栏:耗时 / 分辨率 / Seed / Job ID / Request ID + 快捷操作 -->
            <footer class="lm-video-task__telemetry">
              <div class="lm-video-task__metrics">
                <span class="lm-metric">
                  <span class="lm-metric__key">耗时</span>
                  <code class="lm-metric__val">{{ task.elapsedSeconds }}s</code>
                </span>
                <span class="lm-metric">
                  <span class="lm-metric__key">Seed</span>
                  <button
                    v-if="task.seed"
                    type="button"
                    class="lm-metric__copy"
                    title="点击复制 Seed"
                    @click="handleCopyText(task.seed, 'Seed')"
                  >
                    <code>{{ task.seed }}</code>
                    <n-icon :component="CopyOutline" />
                  </button>
                  <code v-else class="lm-metric__val">随机</code>
                </span>
                <span class="lm-metric">
                  <span class="lm-metric__key">Job ID</span>
                  <button
                    v-if="task.remoteId"
                    type="button"
                    class="lm-metric__copy"
                    title="点击复制 Job ID"
                    @click="handleCopyText(task.remoteId, 'Job ID')"
                  >
                    <code>{{ task.remoteId }}</code>
                    <n-icon :component="CopyOutline" />
                  </button>
                  <code v-else class="lm-metric__val">#{{ task.id }}</code>
                </span>
                <span v-if="task.requestId" class="lm-metric">
                  <span class="lm-metric__key">Request ID</span>
                  <button
                    type="button"
                    class="lm-metric__copy"
                    title="点击复制 Request ID"
                    @click="handleCopyText(task.requestId, 'Request ID')"
                  >
                    <code>{{ task.requestId }}</code>
                    <n-icon :component="CopyOutline" />
                  </button>
                </span>
              </div>

              <div class="lm-video-task__tele-ops">
                <template v-if="task.status === 'done'">
                  <n-button size="tiny" quaternary @click="handleDownload(task)">
                    <template #icon>
                      <n-icon :component="DownloadOutline" />
                    </template>
                    下载 MP4
                  </n-button>
                  <n-button size="tiny" quaternary :disabled="!hasModels" @click="handleExtractFrame(task)">
                    <template #icon>
                      <n-icon :component="FilmOutline" />
                    </template>
                    提取帧作首帧
                  </n-button>
                </template>
                <n-button
                  v-if="task.status !== 'queued' && task.status !== 'running'"
                  size="tiny"
                  quaternary
                  :disabled="!hasModels"
                  @click="handleReuse(task)"
                >
                  <template #icon>
                    <n-icon :component="LayersOutline" />
                  </template>
                  复用参数
                </n-button>
                <n-button size="tiny" quaternary @click="openJsonInspector(task)">
                  <template #icon>
                    <n-icon :component="CodeSlashOutline" />
                  </template>
                  查看 JSON 响应
                </n-button>
              </div>
            </footer>
          </article>
        </div>
      </n-scrollbar>

      <!-- 底部通栏吸底输入区(超宽屏居中限宽 96rem,移除冗余参数胶囊) -->
      <footer class="lm-video-studio__composer">
        <div class="lm-video-studio__composer-inner">
          <!-- 单行轻量冒烟测试 Chips(场景 B 初始就绪/日常调试快捷触发;无模型时隐藏) -->
          <div v-if="hasModels" class="lm-video-studio__smoke-bar">
            <span class="lm-video-studio__smoke-label">冒烟测试用例</span>
            <div class="lm-video-studio__smoke-chips">
              <n-tooltip
                v-for="preset in PLAYGROUND_VIDEO_PRESETS"
                :key="preset.title"
                placement="top"
                :style="{ maxWidth: '34rem' }"
              >
                <template #trigger>
                  <button
                    type="button"
                    class="lm-video-studio__smoke-chip"
                    :class="{
                      'lm-video-studio__smoke-chip--active': prompt.trim() === preset.prompt,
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
                class="lm-video-studio__composer-box"
                :class="{ 'lm-video-studio__composer-box--disabled': !hasModels }"
              >
                <n-input
                  v-model:value="prompt"
                  type="textarea"
                  :disabled="!hasModels"
                  class="lm-video-studio__input"
                  :autosize="{ minRows: 2, maxRows: 5 }"
                  :placeholder="
                    hasModels
                      ? '输入视频生成提示词，描述主体运动、运镜路径与画面细节...'
                      : NO_MODEL_TIP
                  "
                  @keydown="handlePromptKeydown"
                />
                <div class="lm-video-studio__composer-bar">
                  <div class="lm-video-studio__composer-left">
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
                  <div class="lm-video-studio__composer-actions">
                    <span class="lm-video-studio__shortcut">Ctrl + Enter</span>
                    <n-tooltip :show="tipShow" placement="top">
                      <template #trigger>
                        <span
                          class="lm-video-studio__gen-wrap"
                          @mouseenter="hoveringBtn = !canSubmit"
                          @mouseleave="hoveringBtn = false"
                        >
                          <n-button
                            :type="hasModels ? 'primary' : 'default'"
                            :secondary="!hasModels"
                            size="small"
                            class="lm-video-studio__gen-btn"
                            :class="{ 'lm-video-studio__gen-btn--disabled': !canSubmit }"
                            @click="handleSubmitClick"
                          >
                            <template #icon>
                              <n-icon :component="PlayOutline" />
                            </template>
                            提交视频任务
                          </n-button>
                        </span>
                      </template>
                      {{ submitDisabledReason }}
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

    <!-- 完整 JSON 响应只读抽屉 -->
    <JsonInspectorDrawer
      v-model:show="jsonDrawerVisible"
      :title="jsonDrawerTitle"
      :subtitle="jsonDrawerSubtitle"
      :payload="jsonDrawerPayload"
    />
  </div>
</template>

<style scoped>
.lm-video-studio {
  display: flex;
  flex: 1;
  gap: 0;
  min-width: 0;
  min-height: 0;
  height: 100%;
}
.lm-video-studio__segment {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 0.3rem;
  padding: 0.3rem;
  margin-bottom: 1.4rem;
  background: var(--c-fill-4);
  border-radius: 0.6rem;
}
.lm-video-studio__segment-btn {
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
.lm-video-studio__segment-btn:disabled {
  cursor: not-allowed;
  color: var(--c-disabled);
}
.lm-video-studio__segment-btn--active:not(:disabled) {
  color: var(--c-primary-text);
  background: var(--c-fill-1);
  border-color: var(--c-primary-edge);
  box-shadow: 0 0.1rem 0.2rem rgba(0, 0, 0, 0.04);
}
.lm-video-studio__segment-btn--active:disabled {
  color: var(--c-secondary);
  background: var(--c-fill-1);
  border-color: var(--c-line-strong);
}
.lm-video-studio__health-warn {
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
.lm-video-studio__health-warn .n-icon {
  flex-shrink: 0;
  margin-top: 0.15rem;
}
.lm-video-studio__caps {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.lm-video-studio__cap-tag {
  padding: 0.1rem 0.6rem;
  font-size: 1.15rem;
  line-height: 1.5;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.lm-video-studio__frames {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.8rem;
}
.lm-video-studio__mini-seg {
  display: flex;
  gap: 0.3rem;
  padding: 0.3rem;
  background: var(--c-fill-4);
  border-radius: 0.6rem;
}
.lm-video-studio__mini-btn {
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
.lm-video-studio__mini-btn:disabled {
  cursor: not-allowed;
  color: var(--c-disabled);
}
.lm-video-studio__mini-btn--active:not(:disabled) {
  color: var(--c-primary-text);
  background: var(--c-fill-1);
  border-color: var(--c-primary-edge);
}
.lm-video-studio__mini-btn--active:disabled {
  color: var(--c-secondary);
  background: var(--c-fill-1);
  border-color: var(--c-line-strong);
}
.lm-video-studio__seed-ops {
  display: inline-flex;
  align-items: center;
  gap: 0.8rem;
}
.lm-video-studio__seed-action {
  font-size: 1.2rem;
}
.lm-video-studio__stage {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--c-fill-1);
}
.lm-video-studio__header {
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
.lm-video-studio__header-left {
  display: flex;
  align-items: center;
  gap: 0.8rem;
  min-width: 0;
}
.lm-video-studio__header-actions {
  display: flex;
  align-items: center;
  gap: 1rem;
  flex-shrink: 0;
}
.lm-video-studio__header-title {
  flex-shrink: 0;
  font-size: 1.35rem;
  font-weight: 600;
  color: var(--c-strong);
  white-space: nowrap;
}
.lm-video-studio__badge {
  padding: 0.1rem 0.7rem;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
  white-space: nowrap;
}
.lm-video-studio__running-pill {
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
.lm-video-studio__pulse-dot {
  width: 0.6rem;
  height: 0.6rem;
  background: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-vid-pulse 1.5s infinite ease-in-out;
}
.lm-video-studio__scroll {
  flex: 1;
  min-height: 0;
}
.lm-video-studio__empty-wrap {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow-y: auto;
  padding: 2.4rem 2.4rem 4rem;
}
.lm-video-studio__empty {
  width: 100%;
  max-width: 58rem;
}
.lm-video-studio__hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 1rem;
  text-align: center;
}
.lm-video-studio__hero-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 12rem;
  height: 9.6rem;
  margin-bottom: 0.4rem;
}
.lm-video-studio__hero-svg {
  display: block;
  width: 100%;
  height: 100%;
}
.lm-video-studio__hero-title {
  margin: 0;
  font-size: 1.55rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-video-studio__hero-desc {
  max-width: 56rem;
  margin: 0;
  font-size: 1.3rem;
  line-height: 1.7;
  color: var(--c-default);
}
.lm-video-studio__hero-cta {
  margin-top: 0.8rem;
}
.lm-video-studio__queue-stream {
  width: 100%;
  max-width: 96rem;
  padding: 1.8rem 2rem 2rem;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 1.4rem;
}
.lm-video-studio__stats-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 1.6rem;
  padding: 0.8rem 1.4rem;
  background: var(--c-fill-2);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.6rem;
}
.lm-video-studio__composer {
  flex-shrink: 0;
  padding: 0.8rem 2rem 1.8rem;
  background: var(--c-fill-1);
}
.lm-video-studio__composer-inner {
  width: 100%;
  max-width: 96rem;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
}
.lm-video-studio__smoke-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.lm-video-studio__smoke-label {
  font-size: 1.15rem;
  font-weight: 500;
  color: var(--c-secondary);
  white-space: nowrap;
}
.lm-video-studio__smoke-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.lm-video-studio__smoke-chip {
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
.lm-video-studio__smoke-chip:hover:not(.lm-video-studio__smoke-chip--active) {
  color: var(--c-strong);
  border-color: var(--c-primary-edge);
}
.lm-video-studio__smoke-chip--active {
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
  font-weight: 500;
}
.lm-video-studio__composer-box {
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
.lm-video-studio__composer-box:hover:not(.lm-video-studio__composer-box--disabled) {
  border-color: rgba(var(--n-primary-color), 0.45);
}
.lm-video-studio__composer-box:focus-within:not(.lm-video-studio__composer-box--disabled) {
  border-color: rgb(var(--n-primary-color));
  box-shadow: 0 0 0 0.2rem rgba(var(--n-primary-color), 0.12);
}
.lm-video-studio__composer-box--disabled {
  background: var(--c-fill-2);
  border-color: var(--c-line-strong);
  cursor: not-allowed;
}
.lm-video-studio__input {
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
.lm-video-studio__input :deep(.n-input__border),
.lm-video-studio__input :deep(.n-input__state-border) {
  display: none;
}
.lm-video-studio__input :deep(textarea) {
  resize: none;
}
.lm-video-studio__composer-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
  padding-top: 0.4rem;
  border-top: 1px solid var(--c-line);
}
.lm-video-studio__composer-left {
  display: flex;
  align-items: center;
  gap: 0.4rem;
}
.lm-video-studio__composer-actions {
  display: flex;
  align-items: center;
  gap: 1rem;
}
.lm-video-studio__shortcut {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  color: var(--c-tertiary);
  user-select: none;
}
.lm-video-studio__gen-wrap {
  display: inline-flex;
}
.lm-video-studio__gen-btn--disabled {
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
.lm-hero-svg__shape-soft {
  fill: rgba(var(--n-primary-color), 0.16);
}
.lm-hero-svg__play-ring {
  fill: rgba(var(--n-primary-color), 0.14);
}
.lm-hero-svg__play-bg {
  fill: var(--c-fill-1);
  stroke: rgba(var(--n-primary-color), 0.34);
  stroke-width: 1.5;
}
.lm-hero-svg__play-icon {
  fill: var(--c-primary-text, rgb(var(--n-primary-color)));
}
.lm-hero-svg__bar-primary {
  fill: rgba(var(--n-primary-color), 0.42);
}
.lm-hero-svg__bar-muted {
  fill: var(--c-line-strong);
}
.lm-hero-svg__playhead {
  fill: var(--c-fill-1);
  stroke: var(--c-primary-text, rgb(var(--n-primary-color)));
  stroke-width: 1.6;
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
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  padding: 0.15rem 0.65rem;
  font-size: 1.15rem;
  line-height: 1.45;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
  white-space: nowrap;
}

.lm-queue-stat {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
}
.lm-queue-stat__dot {
  width: 0.6rem;
  height: 0.6rem;
  border-radius: 50%;
}
.lm-queue-stat__dot--queued {
  background: rgb(var(--n-warning-color));
}
.lm-queue-stat__dot--running {
  background: rgb(var(--n-primary-color));
}
.lm-queue-stat__dot--done {
  background: rgb(var(--n-success-color));
}
.lm-queue-stat__dot--failed {
  background: rgb(var(--n-error-color));
}

.lm-video-task {
  display: flex;
  flex-direction: column;
  gap: 1.2rem;
  padding: 1.6rem;
  background: var(--c-fill-2);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
}
.lm-video-task__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 1rem;
}
.lm-video-task__title-col {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 0.7rem;
}
.lm-video-task__status-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.55rem;
}
.lm-video-task__status {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  padding: 0.15rem 0.75rem;
  font-size: 1.15rem;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  border-radius: 0.4rem;
}
.lm-video-task__status--queued {
  color: var(--c-warning-text);
  background: rgba(var(--n-warning-color), 0.1);
}
.lm-video-task__status--queued .lm-video-task__status-dot {
  background: rgb(var(--n-warning-color));
  animation: lm-vid-pulse 1.5s infinite ease-in-out;
}
.lm-video-task__status--running {
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
}
.lm-video-task__status--running .lm-video-task__status-dot {
  background: rgb(var(--n-primary-color));
  animation: lm-vid-pulse 1.2s infinite ease-in-out;
}
.lm-video-task__status--done {
  color: var(--c-success-text);
  background: rgba(var(--n-success-color), 0.1);
}
.lm-video-task__status--done .lm-video-task__status-dot {
  background: rgb(var(--n-success-color));
}
.lm-video-task__status--failed {
  color: var(--c-error-text);
  background: rgba(var(--n-error-color), 0.1);
}
.lm-video-task__status--failed .lm-video-task__status-dot {
  background: rgb(var(--n-error-color));
}
.lm-video-task__status--cancelled {
  color: var(--c-secondary);
  background: var(--c-fill-4);
}
.lm-video-task__status--cancelled .lm-video-task__status-dot {
  background: var(--c-tertiary);
}
.lm-video-task__status-dot {
  width: 0.6rem;
  height: 0.6rem;
  border-radius: 50%;
}
.lm-video-task__prompt {
  margin: 0;
  font-size: 1.35rem;
  font-weight: 500;
  line-height: 1.5;
  color: var(--c-strong);
  word-break: break-word;
}
.lm-video-task__head-ops {
  flex-shrink: 0;
}
.lm-video-task__progress-panel {
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
  padding: 1.2rem 1.4rem;
  background: var(--c-fill-2);
  border: 1px solid var(--c-line);
  border-radius: 0.6rem;
}
.lm-video-task__progress-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
  font-size: 1.25rem;
}
.lm-video-task__stage-text {
  color: var(--c-default);
  font-weight: 500;
}
.lm-video-task__elapsed {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-secondary);
}
.lm-video-task__bar {
  width: 100%;
  height: 0.5rem;
  overflow: hidden;
  background: var(--c-fill-4);
  border-radius: 99rem;
}
.lm-video-task__bar-fill {
  height: 100%;
  background: rgb(var(--n-primary-color));
  border-radius: 99rem;
  transition: width 0.35s ease;
}
.lm-video-task__bar-fill--queued {
  background: rgb(var(--n-warning-color));
  animation: lm-vid-pulse 1.5s infinite ease-in-out;
}
.lm-video-task__progress-hint {
  display: flex;
  align-items: flex-start;
  gap: 0.5rem;
  margin: 0;
  font-size: 1.15rem;
  line-height: 1.45;
  color: var(--c-secondary);
}
.lm-video-task__progress-hint .n-icon {
  flex-shrink: 0;
  margin-top: 0.15rem;
  font-size: 1.3rem;
}
.lm-video-task__player-wrap {
  overflow: hidden;
  background: var(--c-terminal-bg);
  border-radius: 0.6rem;
}
.lm-video-task__video {
  display: block;
  width: 100%;
  max-height: 36rem;
  object-fit: contain;
  background: var(--c-terminal-bg);
}
.lm-video-task__error-panel {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  padding: 1.2rem 1.4rem;
  background: rgba(var(--n-error-color), 0.06);
  border: 1px solid rgba(var(--n-error-color), 0.2);
  border-radius: 0.6rem;
}
.lm-video-task__error-main {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 0.8rem;
}
.lm-video-task__error-icon {
  font-size: 1.8rem;
  flex-shrink: 0;
  margin-top: 0.1rem;
  color: rgb(var(--n-error-color));
}
.lm-video-task__error-body {
  flex: 1;
  min-width: 18rem;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
.lm-video-task__error-msg {
  font-size: 1.3rem;
  color: var(--c-error-text);
  word-break: break-word;
}
.lm-video-task__error-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.lm-video-task__error-tag {
  padding: 0.1rem 0.6rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.1rem;
  color: var(--c-error-text);
  background: rgba(var(--n-error-color), 0.12);
  border-radius: 0.4rem;
}
.lm-video-task__error-actions {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  flex-shrink: 0;
}
.lm-video-task__stack-box {
  overflow: hidden;
  background: var(--c-terminal-bg);
  border-radius: 0.5rem;
}
.lm-video-task__stack-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0.6rem 1.2rem;
  font-size: 1.15rem;
  color: var(--c-terminal-muted);
  border-bottom: 1px solid var(--c-line-glass);
}
.lm-video-task__stack-pre {
  margin: 0;
  padding: 1rem 1.2rem;
  max-height: 22rem;
  overflow: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  line-height: 1.55;
  color: var(--c-terminal-text);
  white-space: pre-wrap;
  word-break: break-all;
}
.lm-video-task__telemetry {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  padding-top: 1rem;
  border-top: 1px solid var(--c-line);
}
.lm-video-task__metrics {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 1.4rem;
}
.lm-video-task__tele-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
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
.lm-playground__panel--disabled .lm-playground__panel-body {
  cursor: not-allowed;
}
.lm-playground__panel--disabled .lm-playground__label {
  color: var(--c-secondary);
}
.lm-playground__panel--disabled .lm-playground__slider {
  --n-fill-color: var(--c-line-strong);
  --n-fill-color-hover: var(--c-line-strong);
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
.lm-playground__field--row {
  gap: 0.4rem;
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
.lm-playground__hint {
  font-size: 1.2rem;
  color: var(--c-tertiary);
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

@keyframes lm-vid-pulse {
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
