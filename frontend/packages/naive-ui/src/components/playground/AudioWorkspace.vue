<script setup lang="ts">
import { message, useConfirm } from '@repo/hooks'
import {
  AlertCircleOutline,
  ArrowUndoOutline,
  ChevronDownOutline,
  ChevronUpOutline,
  CloseCircleOutline,
  CloseOutline,
  CloudUploadOutline,
  CodeSlashOutline,
  CopyOutline,
  DocumentTextOutline,
  DownloadOutline,
  FlaskOutline,
  MicOutline,
  MusicalNotesOutline,
  RefreshOutline,
  StopOutline,
  TrashBinOutline,
  TrashOutline,
} from '@vicons/ionicons5'
import { NButton, NIcon, NInput, NScrollbar, NSlider, NSwitch, NTooltip } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { copyToClipboard } from '../../utils/clipboard'
import LmSelect from '../form/LmSelect.vue'
import AudioEmptyHero from './audio/AudioEmptyHero.vue'
import AudioPlayerBar from './audio/AudioPlayerBar.vue'
import AudioUploadSlot from './audio/AudioUploadSlot.vue'
import {
  PLAYGROUND_AUDIO_LANGUAGES,
  PLAYGROUND_TTS_PRESETS,
  PLAYGROUND_VOICE_CLONE_PRESETS,
  PLAYGROUND_VOICE_DESIGN_PRESETS,
  PLAYGROUND_VOICE_DESIGN_TRAITS,
} from './presets'
import { buildAudioCodeSnapshot } from './shared/code-snippets'
import JsonInspectorDrawer from './shared/JsonInspectorDrawer.vue'
import { triggerMediaDownload } from './shared/media-utils'
import { MODEL_HEALTH_META, renderModelOptionLabel } from './shared/model-option'
import {
  type PlaygroundAsrRecord,
  type PlaygroundAsrResponseFormat,
  type PlaygroundAsrTask,
  type PlaygroundAudioOutputFormat,
  type PlaygroundAudioSender,
  type PlaygroundAudioSubMode,
  type PlaygroundAudioVoiceOption,
  type PlaygroundCodeSnapshot,
  type PlaygroundErrorDetail,
  type PlaygroundModelOption,
  type PlaygroundTtsStreamFormat,
  type PlaygroundTtsRecord,
  type PlaygroundVoiceCloneRecord,
  type PlaygroundVoiceDesignRecord,
} from './types'
import {
  filterAudioModelsBySubMode,
  formatAudioTimestamp,
  formatByteSize,
  formatCallDuration,
  resolveInitialAudioSubMode,
  useAudioPlayground,
} from './useAudioPlayground'

interface Props {
  models: PlaygroundModelOption[]
  initialModel?: string | null
  sender?: PlaygroundAudioSender
  apiKeyMissingReason?: string | null
  panelOpen?: boolean
  codeBaseUrl?: string
  /** 记忆上次退出语音子能力的 localStorage key(按平台前缀隔离)。 */
  subModeStorageKey?: string
  /** 当前选中的 API Key 标识(切换 Key 时自动刷新该 Key 下的自定义音色)。 */
  apiKey?: string | null
}

const props = withDefaults(defineProps<Props>(), {
  initialModel: null,
  sender: undefined,
  apiKeyMissingReason: null,
  panelOpen: false,
  codeBaseUrl: 'https://your-gateway/v1',
  subModeStorageKey: undefined,
  apiKey: null,
})

const emit = defineEmits<{
  'api-key-invalid': []
  'running-change': [count: number]
}>()

const {
  subMode,
  hasRestoredSubMode,
  setSubMode,
  activeCount,
  allCustomVoices,
  voicesLoading,
  voicesError,
  voiceCapabilities,
  canRefreshVoices,
  voiceOptions,
  resetVoices,
  loadVoices,
  deleteVoice,
  useVoiceInTts,
  resetCurrentParams,

  asrParams,
  asrFileName,
  asrFileSize,
  asrAudioUrl,
  asrRecords,
  asrRecording,
  asrRecordingSeconds,
  setAsrAudioFile,
  clearAsrAudio,
  toggleAsrRecording,
  runAsr,
  cancelAsr,
  removeAsrRecord,
  reuseAsrRecord,
  clearAsrRecords,

  ttsParams,
  ttsInput,
  ttsRecords,
  runTts,
  cancelTts,
  removeTtsRecord,
  rerunTtsRecord,
  clearTtsRecords,

  voiceDesignParams,
  voiceDesignRecords,
  appendDesignTrait,
  runVoiceDesign,
  cancelVoiceDesign,
  removeVoiceDesignRecord,
  rerunVoiceDesignRecord,
  clearVoiceDesignRecords,

  voiceCloneParams,
  voiceCloneRecords,
  cloneRecording,
  cloneRecordingSeconds,
  setCloneReferenceFile,
  clearCloneReference,
  toggleCloneRecording,
  runVoiceClone,
  cancelVoiceClone,
  removeVoiceCloneRecord,
  reuseVoiceCloneRecord,
  clearVoiceCloneRecords,
} = useAudioPlayground({
  sender: props.sender,
  onError: (msg) => message.error(msg),
  onInfo: (msg) => message.info(msg),
  subModeStorageKey: props.subModeStorageKey,
})

watch(activeCount, (count) => emit('running-change', count), { immediate: true })

// ===== 五大语音子能力元数据 =====
interface AudioSubModeMeta {
  value: PlaygroundAudioSubMode
  label: string
  shortDesc: string
  emptyTitle: string
  noModelTitle: string
  noModelPlaceholder: string
}

const SUB_MODE_LIST: AudioSubModeMeta[] = [
  {
    value: 'asr',
    label: '语音识别',
    shortDesc: '上传音频文件或麦克风录音，高精度转写文本与分段时间轴。',
    emptyTitle: '调试台已就绪，上传音频或录音开始识别',
    noModelTitle: '暂无已发布的语音识别 (STT) 模型',
    noModelPlaceholder: '暂无可用语音识别模型',
  },
  {
    value: 'tts',
    label: '语音合成',
    shortDesc: '输入任意文本，支持内置与自定义音色、语速与风格指令控制。',
    emptyTitle: '调试台已就绪，输入文本即可合成试听',
    noModelTitle: '暂无已发布的语音合成 (TTS) 模型',
    noModelPlaceholder: '暂无可用语音合成模型',
  },
  {
    value: 'voice-design',
    label: '音色设计',
    shortDesc: '用自然语言描述性别、年龄、音色质感与情绪，即时生成专属音色。',
    emptyTitle: '调试台已就绪，用文字描述理想声线',
    noModelTitle: '暂无已发布的音色设计 / TTS 模型',
    noModelPlaceholder: '暂无可用音色设计模型',
  },
  {
    value: 'voice-clone',
    label: '音色复刻',
    shortDesc: '在左侧上传或录制 3~15 秒清晰人声样本，零样本复刻专属音色并对比试听。',
    emptyTitle: '调试台已就绪，在左侧提供参考人声开始复刻',
    noModelTitle: '暂无已发布的音色复刻 / TTS 模型',
    noModelPlaceholder: '暂无可用音色复刻模型',
  },
]

const currentSubMeta = computed(
  () => SUB_MODE_LIST.find((item) => item.value === subMode.value) ?? SUB_MODE_LIST[0],
)

const manualSubModeSwitched = ref(false)
function selectSubMode(next: PlaygroundAudioSubMode, event?: Event) {
  manualSubModeSwitched.value = true
  setSubMode(next)
  const target = event?.currentTarget
  if (target instanceof HTMLElement && typeof target.scrollIntoView === 'function') {
    target.scrollIntoView({ behavior: 'smooth', inline: 'nearest', block: 'nearest' })
  }
}

// ===== 按子能力自动过滤与同步模型 =====
const subModeModels = computed(() => filterAudioModelsBySubMode(props.models, subMode.value))
const hasSubModeModels = computed(() => subModeModels.value.length > 0)
const NO_MODEL_TIP = '请先发布或接入可用模型'

function syncModelForSubMode(targetSubMode: PlaygroundAudioSubMode, allModels: PlaygroundModelOption[]) {
  const candidates = filterAudioModelsBySubMode(allModels, targetSubMode)
  const pick = (current: string): string => {
    if (candidates.length === 0) return ''
    if (current && candidates.some((m) => m.value === current)) return current
    if (props.initialModel && candidates.some((m) => m.value === props.initialModel)) {
      return props.initialModel
    }
    return candidates[0].value
  }
  if (targetSubMode === 'asr') asrParams.model = pick(asrParams.model)
  else if (targetSubMode === 'tts') ttsParams.model = pick(ttsParams.model)
  else if (targetSubMode === 'voice-design') voiceDesignParams.model = pick(voiceDesignParams.model)
  else if (targetSubMode === 'voice-clone') voiceCloneParams.model = pick(voiceCloneParams.model)
}

watch(
  [() => props.models, () => props.initialModel],
  ([models, initialModel]) => {
    if (!manualSubModeSwitched.value && models.length > 0) {
      const hasExplicitInitialModel =
        Boolean(initialModel) && models.some((item) => item.value === initialModel)
      // 显式携带 initialModel 跳转优先定位对应能力；否则优先沿用上次退出的记忆子页
      if (hasExplicitInitialModel || !hasRestoredSubMode) {
        subMode.value = resolveInitialAudioSubMode(models, initialModel)
      }
    }
    for (const item of SUB_MODE_LIST) {
      syncModelForSubMode(item.value, models)
    }
  },
  { immediate: true },
)

const currentModel = computed<string>({
  get: () => {
    if (subMode.value === 'asr') return asrParams.model
    if (subMode.value === 'tts') return ttsParams.model
    if (subMode.value === 'voice-design') return voiceDesignParams.model
    return voiceCloneParams.model
  },
  set: (value) => {
    if (subMode.value === 'asr') asrParams.model = value
    else if (subMode.value === 'tts') ttsParams.model = value
    else if (subMode.value === 'voice-design') voiceDesignParams.model = value
    else voiceCloneParams.model = value
  },
})

const currentModelOption = computed(() =>
  subModeModels.value.find((item) => item.value === currentModel.value),
)

const currentModelWarning = computed(() => {
  const status = currentModelOption.value?.healthStatus
  return status ? MODEL_HEALTH_META[status]?.warningText : undefined
})

const voiceSelectOptions = computed(() =>
  voiceOptions.value.map((item) => ({
    label: item.label,
    value: item.value,
  })),
)

const ASR_FORMAT_OPTIONS: { label: string; value: PlaygroundAsrResponseFormat }[] = [
  { label: '详细 JSON (含时间戳)', value: 'verbose_json' },
  { label: '标准 JSON', value: 'json' },
  { label: '纯文本 (text)', value: 'text' },
  { label: 'SRT 字幕', value: 'srt' },
  { label: 'WebVTT 字幕', value: 'vtt' },
]

const TTS_FORMAT_OPTIONS: PlaygroundAudioOutputFormat[] = ['mp3', 'wav', 'opus', 'flac', 'aac']
const VOICE_FORMAT_OPTIONS: PlaygroundAudioOutputFormat[] = ['wav', 'mp3', 'flac']
const SPEED_PRESETS = [0.75, 1, 1.25, 1.5] as const
const ASR_TASK_OPTIONS: { label: string; value: PlaygroundAsrTask }[] = [
  { label: '转写', value: 'transcribe' },
  { label: '翻译为英文', value: 'translate' },
]
const TTS_STREAM_FORMAT_OPTIONS: { label: string; value: PlaygroundTtsStreamFormat }[] = [
  { label: '整包', value: 'none' },
  { label: '音频流 (audio)', value: 'audio' },
  { label: 'SSE (sse)', value: 'sse' },
]

/** 音色设计快捷声线标签默认折叠，保持左侧参数栏简洁有序。 */
const traitsExpanded = ref(false)
const totalTraitCount = PLAYGROUND_VOICE_DESIGN_TRAITS.reduce(
  (sum, group) => sum + group.items.length,
  0,
)

/** 无可用模型时滑块与开关禁用态覆写：统一收敛为中性灰。 */
const DISABLED_SLIDER_THEME = {
  fillColor: 'var(--c-line-strong)',
  fillColorHover: 'var(--c-line-strong)',
  dotBorder: '1px solid var(--c-line-strong)',
}

const DISABLED_SWITCH_THEME = {
  railColorActive: 'var(--c-line-strong)',
}

/** 当前子能力记录条数与状态文案(供右侧统一 Header 复用)。 */
const currentRecordCount = computed(() => {
  if (subMode.value === 'asr') return asrRecords.value.length
  if (subMode.value === 'tts') return ttsRecords.value.length
  if (subMode.value === 'voice-design') return voiceDesignRecords.value.length
  return voiceCloneRecords.value.length
})

const currentRunningLabel = computed(() => {
  const count = runningCountFor(subMode.value)
  if (count <= 0) return ''
  if (subMode.value === 'asr') return `${count} 项识别中`
  if (subMode.value === 'tts') return `${count} 项合成中`
  if (subMode.value === 'voice-design') return `${count} 项设计中`
  if (subMode.value === 'voice-clone') return `${count} 项复刻中`
  return ''
})

const hasHeaderActions = computed(() => {
  return currentRecordCount.value > 0 || currentRunningLabel.value !== ''
})

function clearCurrentRecords() {
  if (subMode.value === 'asr') clearAsrRecords()
  else if (subMode.value === 'tts') clearTtsRecords()
  else if (subMode.value === 'voice-design') clearVoiceDesignRecords()
  else clearVoiceCloneRecords()
}

// ===== 子能力运行中计数(用于右侧顶栏轻切签呼吸点) =====
function runningCountFor(mode: PlaygroundAudioSubMode): number {
  if (mode === 'asr') return asrRecords.value.filter((r) => r.status === 'running').length
  if (mode === 'tts') return ttsRecords.value.filter((r) => r.status === 'running').length
  if (mode === 'voice-design') {
    return voiceDesignRecords.value.filter((r) => r.status === 'running').length
  }
  if (mode === 'voice-clone') {
    return voiceCloneRecords.value.filter((r) => r.status === 'running').length
  }
  return 0
}

// ===== 统一触发校验 & 禁用提示 =====
const actionDisabledReason = computed<string | null>(() => {
  if (!hasSubModeModels.value || !currentModel.value) return NO_MODEL_TIP
  if (props.apiKeyMissingReason) return props.apiKeyMissingReason
  if (subMode.value === 'asr') {
    if (asrRecording.value) return '请先停止当前录音'
    if (!asrAudioUrl.value) return '请先上传音频文件或录制一段语音'
  } else if (subMode.value === 'tts') {
    if (!ttsInput.value.trim()) return '请输入需要合成的文本内容'
  } else if (subMode.value === 'voice-design') {
    if (!voiceDesignParams.voiceDescription.trim()) return '请输入音色特征描述'
  } else if (subMode.value === 'voice-clone') {
    if (cloneRecording.value) return '请先停止当前录音'
    if (!voiceCloneParams.referenceAudioUrl) return '请先在左侧上传或录制参考人声样本'
  }
  return null
})

const canTriggerAction = computed(() => actionDisabledReason.value === null)
const fieldErrorVisible = ref(false)
const modelInvalid = computed(() => fieldErrorVisible.value && !currentModel.value)
watch(canTriggerAction, (ok) => {
  if (ok) fieldErrorVisible.value = false
})

const hoveringBtn = ref(false)
const tipPulse = ref(false)
let tipTimer: ReturnType<typeof setTimeout> | undefined
const tipShow = computed(
  () => actionDisabledReason.value !== null && (hoveringBtn.value || tipPulse.value),
)

function flashActionTip() {
  fieldErrorVisible.value = true
  if (props.apiKeyMissingReason) emit('api-key-invalid')
  tipPulse.value = true
  clearTimeout(tipTimer)
  tipTimer = setTimeout(() => {
    tipPulse.value = false
  }, 1600)
}

onBeforeUnmount(() => clearTimeout(tipTimer))

function handlePrimaryAction() {
  if (!canTriggerAction.value) {
    flashActionTip()
    return
  }
  if (subMode.value === 'asr') void runAsr()
  else if (subMode.value === 'tts') void runTts()
  else if (subMode.value === 'voice-design') void runVoiceDesign()
  else void runVoiceClone()
}

function handleCtrlEnter(event: KeyboardEvent) {
  if (!hasSubModeModels.value) return
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault()
    handlePrimaryAction()
  }
}

function handleReset() {
  if (!hasSubModeModels.value) return
  resetCurrentParams()
  message.success('调试参数已重置')
}

// ===== TTS 音色列表管理 =====
const showCustomVoices = ref(false)

async function handleRefreshVoices() {
  if (!hasSubModeModels.value) return
  const ok = await loadVoices(ttsParams.model || undefined)
  if (!ok) {
    message.error(voicesError.value ? `音色列表加载失败：${voicesError.value}` : '音色列表加载失败，请稍后重试')
  }
}

async function handleDeleteVoice(voice: PlaygroundAudioVoiceOption) {
  try {
    await useConfirm({
      title: '删除音色',
      content: `确定删除自定义音色「${voice.label}」（${voice.value}）吗？删除后不可恢复。`,
      confirmText: '删除',
      cancelText: '取消',
    })
  } catch {
    return
  }
  const ok = await deleteVoice(voice.value)
  if (ok) message.success(`已删除音色 ${voice.value}`)
}

watch(
  () => props.apiKey,
  () => {
    resetVoices()
  },
)

watch(
  () =>
    [
      subMode.value,
      ttsParams.model,
      props.apiKey,
      props.apiKeyMissingReason,
      props.codeBaseUrl,
    ] as const,
  ([mode, model]) => {
    if (mode !== 'tts') return
    if (!canRefreshVoices.value) return
    if (props.apiKeyMissingReason) return
    const baseUrl = (props.codeBaseUrl ?? '').trim()
    if (!baseUrl || baseUrl === 'https://your-gateway/v1') return
    if (voiceCapabilities.value.canQueryPresets && !model) return
    void loadVoices(model || undefined)
  },
  { immediate: true },
)

// ===== ASR 底部音频上传交互 =====
const asrFileInputRef = ref<HTMLInputElement | null>(null)
const asrDragging = ref(false)

function openAsrFilePicker() {
  if (!hasSubModeModels.value || asrRecording.value) return
  asrFileInputRef.value?.click()
}

function handleAsrFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) setAsrAudioFile(file)
  input.value = ''
}

function handleAsrDrop(event: DragEvent) {
  asrDragging.value = false
  if (!hasSubModeModels.value || asrRecording.value) return
  const file = event.dataTransfer?.files?.[0]
  if (file) setAsrAudioFile(file)
}

// ===== 冒烟测试用例填入 =====
let ttsPresetCursor = 0
let designPresetCursor = 0
let clonePresetCursor = 0

function applyTtsPreset(preset: (typeof PLAYGROUND_TTS_PRESETS)[number]) {
  if (!hasSubModeModels.value) return
  ttsInput.value = preset.input
  if (preset.voice) ttsParams.voice = preset.voice
  if (preset.instructions) ttsParams.instructions = preset.instructions
  message.success(`已填入「${preset.title}」测试用例`)
}

function fillNextTtsPreset() {
  if (!hasSubModeModels.value) return
  const preset = PLAYGROUND_TTS_PRESETS[ttsPresetCursor % PLAYGROUND_TTS_PRESETS.length]
  ttsPresetCursor += 1
  applyTtsPreset(preset)
}

function applyDesignPreset(preset: (typeof PLAYGROUND_VOICE_DESIGN_PRESETS)[number]) {
  if (!hasSubModeModels.value) return
  voiceDesignParams.voiceName = preset.voiceName
  voiceDesignParams.language = preset.language
  voiceDesignParams.voiceDescription = preset.voiceDescription
  voiceDesignParams.previewText = preset.previewText
  message.success(`已填入「${preset.title}」音色方案`)
}

function fillNextDesignPreset() {
  if (!hasSubModeModels.value) return
  const preset =
    PLAYGROUND_VOICE_DESIGN_PRESETS[designPresetCursor % PLAYGROUND_VOICE_DESIGN_PRESETS.length]
  designPresetCursor += 1
  applyDesignPreset(preset)
}

function applyClonePreset(preset: (typeof PLAYGROUND_VOICE_CLONE_PRESETS)[number]) {
  if (!hasSubModeModels.value) return
  voiceCloneParams.previewText = preset.previewText
  message.success(`已填入「${preset.title}」试听文本`)
}

function fillNextClonePreset() {
  if (!hasSubModeModels.value) return
  const preset =
    PLAYGROUND_VOICE_CLONE_PRESETS[clonePresetCursor % PLAYGROUND_VOICE_CLONE_PRESETS.length]
  clonePresetCursor += 1
  applyClonePreset(preset)
}

// ===== 通用复制 / 导出 / 下载 / JSON 检视 =====
async function handleCopyText(value: string, label: string) {
  try {
    await copyToClipboard(value)
    message.success(`已复制 ${label}`)
  } catch {
    message.error('复制失败，请手动复制')
  }
}

function handleExportAsrText(record: PlaygroundAsrRecord) {
  if (!record.text) return
  const ext = record.responseFormat === 'srt' ? 'srt' : record.responseFormat === 'vtt' ? 'vtt' : 'txt'
  const blob = new Blob([record.text], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  triggerMediaDownload(url, `llmpod-asr-${record.id}.${ext}`)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function handleDownloadAudio(url: string, name: string, format: PlaygroundAudioOutputFormat) {
  if (!url) return
  triggerMediaDownload(url, `llmpod-${name}.${format}`)
}

function handleUseVoiceInTts(voiceId: string) {
  useVoiceInTts(voiceId)
  message.success(`已将音色 ${voiceId} 填入语音合成`)
}

function handleReuseAsr(record: PlaygroundAsrRecord) {
  reuseAsrRecord(record)
  message.success('已回填该次语音识别参数')
}

function handleRerunTts(record: PlaygroundTtsRecord) {
  if (!hasSubModeModels.value) return
  void rerunTtsRecord(record)
  message.success('已复用参数并重新发起语音合成')
}

function handleRerunDesign(record: PlaygroundVoiceDesignRecord) {
  if (!hasSubModeModels.value) return
  void rerunVoiceDesignRecord(record)
  message.success('已复用参数并重新设计音色')
}

function handleReuseClone(record: PlaygroundVoiceCloneRecord) {
  reuseVoiceCloneRecord(record)
  message.success('已回填音色复刻参数')
}

function errorTagsOf(detail: PlaygroundErrorDetail | null | undefined): string[] {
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

function openJsonInspector(
  title: string,
  subtitle: string,
  payload: Record<string, unknown> | null | undefined,
) {
  jsonDrawerTitle.value = title
  jsonDrawerSubtitle.value = subtitle
  jsonDrawerPayload.value = payload ?? {}
  jsonDrawerVisible.value = true
}

function getCodeSnapshot(): PlaygroundCodeSnapshot {
  return buildAudioCodeSnapshot(
    {
      subMode: subMode.value,
      asr: { ...asrParams },
      asrFileName: asrFileName.value,
      tts: { ...ttsParams },
      ttsInput: ttsInput.value,
      voiceDesign: { ...voiceDesignParams },
      voiceClone: { ...voiceCloneParams },
    },
    props.codeBaseUrl,
  )
}

defineExpose({ getCodeSnapshot })
</script>

<template>
  <div class="lm-audio-studio">
    <!-- 左侧：固定宽纯参数配置栏(与文本/图像工坊 100% 同构，首行直接是推理模型) -->
    <aside
      class="lm-playground__panel"
      :class="{
        'lm-playground__panel--open': panelOpen,
        'lm-playground__panel--disabled': !hasSubModeModels,
      }"
    >
      <div class="lm-playground__panel-head">
        <h3 class="lm-playground__panel-title">参数配置</h3>
        <n-button quaternary size="tiny" :disabled="!hasSubModeModels" @click="handleReset">
          <template #icon>
            <n-icon :component="ArrowUndoOutline" />
          </template>
          重置
        </n-button>
      </div>

      <n-tooltip :disabled="hasSubModeModels" placement="right">
        <template #trigger>
          <div class="lm-playground__panel-body">
            <!-- 通用：当前子能力推理模型 -->
              <div class="lm-playground__field">
                <span class="lm-playground__label lm-playground__label--required">推理模型</span>
                <LmSelect
                  v-model:value="currentModel"
                  :options="subModeModels"
                  :render-label="renderModelOptionLabel"
                  :disabled="!hasSubModeModels"
                  :status="modelInvalid ? 'error' : undefined"
                  :placeholder="
                    hasSubModeModels
                      ? `请选择${currentSubMeta.label}模型`
                      : currentSubMeta.noModelPlaceholder
                  "
                  filterable
                />
                <div v-if="currentModelWarning" class="lm-audio-studio__health-warn">
                  <n-icon :component="AlertCircleOutline" />
                  <span>{{ currentModelWarning }}</span>
                </div>
                <div v-if="currentModelOption?.tags?.length" class="lm-audio-studio__caps">
                  <span
                    v-for="tag in currentModelOption.tags"
                    :key="tag"
                    class="lm-audio-studio__cap-tag"
                  >
                    {{ tag }}
                  </span>
                </div>
              </div>

              <!-- 1. 语音识别参数 -->
              <template v-if="subMode === 'asr'">
                <div class="lm-playground__field">
                  <span class="lm-playground__label">任务类型</span>
                  <div class="lm-audio-studio__mini-seg" :class="{ 'is-disabled': !hasSubModeModels }">
                    <button
                      v-for="opt in ASR_TASK_OPTIONS"
                      :key="opt.value"
                      type="button"
                      :disabled="!hasSubModeModels"
                      class="lm-audio-studio__mini-btn"
                      :class="{
                        'lm-audio-studio__mini-btn--active': asrParams.task === opt.value,
                      }"
                      @click="asrParams.task = opt.value"
                    >
                      {{ opt.label }}
                    </button>
                  </div>
                </div>

                <div v-if="asrParams.task === 'translate'" class="lm-audio-studio__inline-note">
                  输出目标语言固定为英文
                </div>

                <div v-if="asrParams.task !== 'translate'" class="lm-playground__field">
                  <span class="lm-playground__label">识别语种</span>
                  <LmSelect
                    v-model:value="asrParams.language"
                    :options="PLAYGROUND_AUDIO_LANGUAGES"
                    :disabled="!hasSubModeModels"
                  />
                </div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">输出格式</span>
                  <LmSelect
                    v-model:value="asrParams.responseFormat"
                    :options="ASR_FORMAT_OPTIONS"
                    :disabled="!hasSubModeModels"
                  />
                </div>

                <div
                  v-if="asrParams.task !== 'translate' && asrParams.responseFormat === 'verbose_json'"
                  class="lm-playground__field lm-audio-studio__switch-row"
                >
                  <span class="lm-playground__label">返回分段时间戳</span>
                  <n-switch
                    v-model:value="asrParams.timestamps"
                    size="small"
                    :disabled="!hasSubModeModels"
                    :theme-overrides="!hasSubModeModels ? DISABLED_SWITCH_THEME : undefined"
                  />
                </div>

                <div class="lm-playground__field lm-audio-studio__switch-row">
                  <span class="lm-playground__label">流式输出 (stream)</span>
                  <n-switch
                    v-model:value="asrParams.stream"
                    size="small"
                    :disabled="!hasSubModeModels"
                    :theme-overrides="!hasSubModeModels ? DISABLED_SWITCH_THEME : undefined"
                  />
                </div>

                <div class="lm-playground__group-title">识别调优</div>

                <div class="lm-playground__field">
                  <div class="lm-playground__label-row">
                    <span class="lm-playground__label">采样温度 Temperature</span>
                    <span class="lm-playground__value">{{ asrParams.temperature.toFixed(1) }}</span>
                  </div>
                  <n-slider
                    v-model:value="asrParams.temperature"
                    :disabled="!hasSubModeModels"
                    :theme-overrides="!hasSubModeModels ? DISABLED_SLIDER_THEME : undefined"
                    class="lm-playground__slider"
                    :min="0"
                    :max="1"
                    :step="0.1"
                  />
                </div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">上下文提示 / 热词</span>
                  <n-input
                    v-model:value="asrParams.prompt"
                    type="textarea"
                    :disabled="!hasSubModeModels"
                    :autosize="{ minRows: 2, maxRows: 4 }"
                    placeholder="输入专有名词、术语或标点风格提示，提高识别准确度..."
                  />
                </div>
              </template>

              <!-- 2. 语音合成参数 -->
              <template v-else-if="subMode === 'tts'">
                <div class="lm-playground__field">
                  <div class="lm-playground__label-row">
                    <span class="lm-playground__label">发音音色</span>
                    <div class="lm-audio-studio__voice-head-ops">
                      <span v-if="allCustomVoices.length > 0" class="lm-audio-studio__voice-count">
                        含 {{ allCustomVoices.length }} 个自定义
                      </span>
                      <n-button
                        quaternary
                        size="tiny"
                        title="刷新音色列表"
                        :loading="voicesLoading"
                        :disabled="!hasSubModeModels || !canRefreshVoices"
                        @click="handleRefreshVoices"
                      >
                        <template #icon>
                          <n-icon :component="RefreshOutline" />
                        </template>
                      </n-button>
                      <n-button
                        quaternary
                        size="tiny"
                        :disabled="!hasSubModeModels"
                        @click="showCustomVoices = !showCustomVoices"
                      >
                        <template #icon>
                          <n-icon :component="showCustomVoices ? ChevronUpOutline : ChevronDownOutline" />
                        </template>
                        自定义音色（{{ allCustomVoices.length }}）
                      </n-button>
                    </div>
                  </div>
                  <LmSelect
                    :value="ttsParams.voice || null"
                    :options="voiceSelectOptions"
                    :disabled="!hasSubModeModels"
                    filterable
                    tag
                    clearable
                    placeholder="选择模型预置音色，或留空由上游决定默认音色"
                    @update:value="(value: string | null) => (ttsParams.voice = value ?? '')"
                  />
                  <div v-if="voicesError" class="lm-audio-studio__inline-note">
                    音色列表加载失败，已回落内置预设音色
                  </div>
                  <div
                    v-if="canRefreshVoices && !voiceCapabilities.canDelete && !voiceCapabilities.canQueryPresets"
                    class="lm-audio-studio__inline-note"
                  >
                    管理端转发入口使用共享平台 Key，不支持按模型拉取预置音色或删除音色。
                  </div>
                  <div v-if="showCustomVoices" class="lm-audio-studio__voice-panel">
                    <div v-if="allCustomVoices.length === 0" class="lm-audio-studio__voice-empty">
                      当前 Key 暂无已注册的自定义音色
                    </div>
                    <div
                      v-for="voice in allCustomVoices"
                      :key="voice.value"
                      class="lm-audio-studio__voice-row"
                      :class="{ 'lm-audio-studio__voice-row--active': ttsParams.voice === voice.value }"
                    >
                      <button
                        type="button"
                        class="lm-audio-studio__voice-pick"
                        @click="ttsParams.voice = voice.value"
                      >
                        <span class="lm-audio-studio__voice-name">{{ voice.label }}</span>
                        <code class="lm-audio-studio__voice-id">{{ voice.value }}</code>
                      </button>
                      <div class="lm-audio-studio__voice-ops">
                        <n-button
                          quaternary
                          size="tiny"
                          title="复制音色 ID"
                          @click="handleCopyText(voice.value, 'Voice ID')"
                        >
                          <template #icon>
                            <n-icon :component="CopyOutline" />
                          </template>
                        </n-button>
                        <n-button
                          v-if="voiceCapabilities.canDelete"
                          quaternary
                          size="tiny"
                          type="error"
                          title="删除音色"
                          @click="handleDeleteVoice(voice)"
                        >
                          <template #icon>
                            <n-icon :component="TrashOutline" />
                          </template>
                        </n-button>
                      </div>
                    </div>
                  </div>
                </div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">输出格式</span>
                  <div class="lm-audio-studio__mini-seg" :class="{ 'is-disabled': !hasSubModeModels }">
                    <button
                      v-for="fmt in TTS_FORMAT_OPTIONS"
                      :key="fmt"
                      type="button"
                      :disabled="!hasSubModeModels"
                      class="lm-audio-studio__mini-btn"
                      :class="{
                        'lm-audio-studio__mini-btn--active': ttsParams.responseFormat === fmt,
                      }"
                      @click="ttsParams.responseFormat = fmt"
                    >
                      {{ fmt.toUpperCase() }}
                    </button>
                  </div>
                </div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">传输方式</span>
                  <div class="lm-audio-studio__mini-seg" :class="{ 'is-disabled': !hasSubModeModels }">
                    <button
                      v-for="opt in TTS_STREAM_FORMAT_OPTIONS"
                      :key="opt.value"
                      type="button"
                      :disabled="!hasSubModeModels"
                      class="lm-audio-studio__mini-btn"
                      :class="{
                        'lm-audio-studio__mini-btn--active':
                          ttsParams.streamFormat === opt.value,
                      }"
                      @click="ttsParams.streamFormat = opt.value"
                    >
                      {{ opt.label }}
                    </button>
                  </div>
                </div>

                <div class="lm-playground__field">
                  <div class="lm-playground__label-row">
                    <span class="lm-playground__label">语速 Speed</span>
                    <span class="lm-playground__value">{{ ttsParams.speed.toFixed(2) }}x</span>
                  </div>
                  <n-slider
                    v-model:value="ttsParams.speed"
                    :disabled="!hasSubModeModels"
                    :theme-overrides="!hasSubModeModels ? DISABLED_SLIDER_THEME : undefined"
                    class="lm-playground__slider"
                    :min="0.25"
                    :max="4"
                    :step="0.05"
                  />
                  <div class="lm-audio-studio__speed-chips">
                    <button
                      v-for="preset in SPEED_PRESETS"
                      :key="preset"
                      type="button"
                      :disabled="!hasSubModeModels"
                      class="lm-audio-studio__chip-btn"
                      :class="{ 'lm-audio-studio__chip-btn--active': ttsParams.speed === preset }"
                      @click="ttsParams.speed = preset"
                    >
                      {{ preset }}x
                    </button>
                  </div>
                </div>

                <div class="lm-playground__group-title">风格控制</div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">情感 / 风格指令</span>
                  <n-input
                    v-model:value="ttsParams.instructions"
                    type="textarea"
                    :disabled="!hasSubModeModels"
                    :autosize="{ minRows: 2, maxRows: 4 }"
                    placeholder="可选：描述语气、情绪或停顿节奏，如「温柔缓慢，带一点笑意」"
                  />
                </div>
              </template>

              <!-- 3. 音色设计参数 -->
              <template v-else-if="subMode === 'voice-design'">
                <div class="lm-playground__field">
                  <span class="lm-playground__label">音色名称</span>
                  <n-input
                    v-model:value="voiceDesignParams.voiceName"
                    :disabled="!hasSubModeModels"
                    placeholder="可选，留空自动生成 design-xxx"
                    clearable
                  />
                  <span class="lm-audio-studio__inline-note">
                    音色名称同一 Key 下唯一，自动转小写
                  </span>
                </div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">目标语种</span>
                  <LmSelect
                    v-model:value="voiceDesignParams.language"
                    :options="PLAYGROUND_AUDIO_LANGUAGES"
                    :disabled="!hasSubModeModels"
                  />
                </div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">输出格式</span>
                  <div class="lm-audio-studio__mini-seg" :class="{ 'is-disabled': !hasSubModeModels }">
                    <button
                      v-for="fmt in VOICE_FORMAT_OPTIONS"
                      :key="fmt"
                      type="button"
                      :disabled="!hasSubModeModels"
                      class="lm-audio-studio__mini-btn"
                      :class="{
                        'lm-audio-studio__mini-btn--active':
                          voiceDesignParams.responseFormat === fmt,
                      }"
                      @click="voiceDesignParams.responseFormat = fmt"
                    >
                      {{ fmt.toUpperCase() }}
                    </button>
                  </div>
                </div>

                <div class="lm-playground__field">
                  <div class="lm-playground__label-row">
                    <span class="lm-playground__label">试听语速</span>
                    <span class="lm-playground__value">
                      {{ voiceDesignParams.speed.toFixed(2) }}x
                    </span>
                  </div>
                  <n-slider
                    v-model:value="voiceDesignParams.speed"
                    :disabled="!hasSubModeModels"
                    :theme-overrides="!hasSubModeModels ? DISABLED_SLIDER_THEME : undefined"
                    class="lm-playground__slider"
                    :min="0.5"
                    :max="2"
                    :step="0.05"
                  />
                </div>

                <!-- 折叠式快捷声线标签，避免 16 个芯片撑爆左侧面板 -->
                <div class="lm-audio-studio__collapse-block">
                  <button
                    type="button"
                    class="lm-audio-studio__collapse-trigger"
                    :aria-expanded="traitsExpanded"
                    @click="traitsExpanded = !traitsExpanded"
                  >
                    <span>快捷声线标签（{{ totalTraitCount }}）</span>
                    <n-icon :component="traitsExpanded ? ChevronUpOutline : ChevronDownOutline" />
                  </button>

                  <div v-if="traitsExpanded" class="lm-audio-studio__collapse-body">
                    <div
                      v-for="group in PLAYGROUND_VOICE_DESIGN_TRAITS"
                      :key="group.group"
                      class="lm-playground__field"
                    >
                      <span class="lm-audio-studio__trait-group">{{ group.group }}</span>
                      <div class="lm-audio-studio__trait-chips">
                        <button
                          v-for="trait in group.items"
                          :key="trait"
                          type="button"
                          :disabled="!hasSubModeModels"
                          class="lm-audio-studio__chip-btn"
                          :class="{
                            'lm-audio-studio__chip-btn--active':
                              voiceDesignParams.voiceDescription.includes(trait),
                          }"
                          @click="appendDesignTrait(trait)"
                        >
                          + {{ trait }}
                        </button>
                      </div>
                    </div>
                  </div>
                </div>
              </template>

              <!-- 4. 音色复刻参数(参考样本槽收进左栏，对齐图像工坊参考底图范式) -->
              <template v-else-if="subMode === 'voice-clone'">
                <div class="lm-playground__field">
                  <span class="lm-playground__label lm-playground__label--required">
                    参考人声样本
                  </span>
                  <AudioUploadSlot
                    :audio-url="voiceCloneParams.referenceAudioUrl"
                    :file-name="voiceCloneParams.referenceAudioName"
                    :recording="cloneRecording"
                    :recording-duration-text="formatCallDuration(cloneRecordingSeconds)"
                    :disabled="!hasSubModeModels"
                    @select="setCloneReferenceFile"
                    @clear="clearCloneReference"
                    @toggle-record="toggleCloneRecording"
                  />
                </div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">音色名称</span>
                  <n-input
                    v-model:value="voiceCloneParams.voiceName"
                    :disabled="!hasSubModeModels"
                    placeholder="可选，留空自动生成 clone-xxx"
                    clearable
                  />
                  <span class="lm-audio-studio__inline-note">
                    音色名称同一 Key 下唯一，自动转小写
                  </span>
                </div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">目标语种</span>
                  <LmSelect
                    v-model:value="voiceCloneParams.language"
                    :options="PLAYGROUND_AUDIO_LANGUAGES"
                    :disabled="!hasSubModeModels"
                  />
                </div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">试听格式</span>
                  <div class="lm-audio-studio__mini-seg" :class="{ 'is-disabled': !hasSubModeModels }">
                    <button
                      v-for="fmt in VOICE_FORMAT_OPTIONS"
                      :key="fmt"
                      type="button"
                      :disabled="!hasSubModeModels"
                      class="lm-audio-studio__mini-btn"
                      :class="{
                        'lm-audio-studio__mini-btn--active':
                          voiceCloneParams.responseFormat === fmt,
                      }"
                      @click="voiceCloneParams.responseFormat = fmt"
                    >
                      {{ fmt.toUpperCase() }}
                    </button>
                  </div>
                </div>

                <div class="lm-playground__field lm-audio-studio__switch-row">
                  <span class="lm-playground__label">参考音频降噪预处理</span>
                  <n-switch
                    v-model:value="voiceCloneParams.removeNoise"
                    size="small"
                    :disabled="!hasSubModeModels"
                    :theme-overrides="!hasSubModeModels ? DISABLED_SWITCH_THEME : undefined"
                  />
                </div>

                <div class="lm-playground__group-title">零样本对齐文本</div>

                <div class="lm-playground__field">
                  <span class="lm-playground__label">参考音频原文（推荐）</span>
                  <n-input
                    v-model:value="voiceCloneParams.referenceText"
                    type="textarea"
                    :disabled="!hasSubModeModels"
                    :autosize="{ minRows: 2, maxRows: 4 }"
                    placeholder="输入参考音频中实际朗读的文字，可显著提升还原度..."
                  />
                </div>
              </template>

          </div>
        </template>
        {{ NO_MODEL_TIP }}
      </n-tooltip>
    </aside>

    <!-- 右侧：统一纯白主调试画布区(4rem 顶栏原位融合 5 项极简纯文字切签) -->
    <section class="lm-audio-studio__stage">
      <header class="lm-audio-studio__header">
        <nav class="lm-audio-studio__subtabs" role="tablist" aria-label="语音调试能力切换">
          <button
            v-for="item in SUB_MODE_LIST"
            :key="item.value"
            type="button"
            role="tab"
            :aria-selected="subMode === item.value"
            class="lm-audio-studio__subtab"
            :class="{ 'lm-audio-studio__subtab--active': subMode === item.value }"
            :data-submode="item.value"
            @click="selectSubMode(item.value, $event)"
          >
            <span>{{ item.label }}</span>
            <i
              v-if="runningCountFor(item.value) > 0"
              class="lm-audio-studio__subtab-dot"
              :title="`${runningCountFor(item.value)} 项进行中`"
            />
          </button>
        </nav>

        <div v-if="hasHeaderActions" class="lm-audio-studio__header-actions">
          <span v-if="currentRunningLabel" class="lm-audio-studio__running-pill">
            <i class="lm-audio-studio__pulse-dot" />
            {{ currentRunningLabel }}
          </span>
          <span v-if="currentRecordCount > 0" class="lm-audio-studio__badge">
            {{ currentRecordCount }} 条
          </span>
          <n-button
            v-if="currentRecordCount > 0"
            quaternary
            size="small"
            @click="clearCurrentRecords"
          >
            <template #icon>
              <n-icon :component="TrashBinOutline" />
            </template>
            清空记录
          </n-button>
        </div>
      </header>

      <!-- ==================== 1. 语音识别 (ASR) ==================== -->
      <template v-if="subMode === 'asr'">
        <AudioEmptyHero
          v-if="asrRecords.length === 0"
          sub-mode="asr"
          :title="hasSubModeModels ? currentSubMeta.emptyTitle : currentSubMeta.noModelTitle"
          :description="currentSubMeta.shortDesc"
          :show-description="hasSubModeModels"
        >
          <template v-if="!hasSubModeModels && $slots['mode-empty']" #cta>
            <slot name="mode-empty" />
          </template>
        </AudioEmptyHero>

        <n-scrollbar v-else class="lm-audio-studio__scroll">
          <div class="lm-audio-studio__stream">
            <article v-for="record in asrRecords" :key="record.id" class="lm-audio-card">
              <div class="lm-audio-card__head">
                <div class="lm-audio-card__meta-wrap">
                  <div class="lm-audio-card__title">{{ record.fileName }}</div>
                  <div class="lm-audio-card__tags">
                    <span class="lm-neutral-tag">{{ record.model }}</span>
                    <span class="lm-neutral-tag">
                      {{ record.task === 'translate' ? '翻译为英文' : '转写' }}
                    </span>
                    <span class="lm-neutral-tag">{{ record.responseFormat }}</span>
                    <span v-if="record.stream" class="lm-neutral-tag">流式</span>
                    <span v-if="record.detectedLanguage" class="lm-neutral-tag">
                      语种: {{ record.detectedLanguage }}
                    </span>
                    <span v-if="record.durationSeconds !== undefined" class="lm-neutral-tag">
                      音频 {{ record.durationSeconds.toFixed(1) }}s
                    </span>
                  </div>
                </div>
                <div class="lm-audio-card__ops">
                  <n-button
                    v-if="record.status === 'running'"
                    size="tiny"
                    quaternary
                    type="error"
                    @click="cancelAsr(record.id)"
                  >
                    取消识别
                  </n-button>
                  <template v-else>
                    <n-button
                      v-if="record.text"
                      size="tiny"
                      quaternary
                      title="复制识别文本"
                      @click="handleCopyText(record.text, '识别文本')"
                    >
                      <template #icon>
                        <n-icon :component="CopyOutline" />
                      </template>
                      复制
                    </n-button>
                    <n-button
                      v-if="record.text"
                      size="tiny"
                      quaternary
                      title="导出文本/字幕"
                      @click="handleExportAsrText(record)"
                    >
                      <template #icon>
                        <n-icon :component="DownloadOutline" />
                      </template>
                      导出
                    </n-button>
                    <n-button
                      size="tiny"
                      quaternary
                      title="删除记录"
                      @click="removeAsrRecord(record.id)"
                    >
                      <template #icon>
                        <n-icon :component="TrashOutline" />
                      </template>
                    </n-button>
                  </template>
                </div>
              </div>

              <AudioPlayerBar v-if="record.audioUrl" :src="record.audioUrl" />

              <div v-if="record.status === 'running'" class="lm-audio-card__loading">
                <span class="lm-audio-card__spinner" />
                <span>
                  {{
                    record.stream ? '正在流式接收识别结果' : '正在识别音频内容'
                  }}
                  · {{ record.elapsedSeconds.toFixed(1) }}s
                </span>
              </div>

              <div
                v-if="record.status === 'running' && record.text"
                class="lm-audio-card__transcript-wrap"
              >
                <div class="lm-audio-card__transcript lm-audio-card__transcript--streaming">
                  {{ record.text }}
                </div>
              </div>

              <div v-else-if="record.status === 'error'" class="lm-audio-card__error">
                <n-icon :component="CloseCircleOutline" class="lm-audio-card__error-icon" />
                <div class="lm-audio-card__error-body">
                  <div class="lm-audio-card__error-msg">{{ record.error || '语音识别失败' }}</div>
                  <div v-if="errorTagsOf(record.errorDetail).length" class="lm-audio-card__error-tags">
                    <span
                      v-for="tag in errorTagsOf(record.errorDetail)"
                      :key="tag"
                      class="lm-audio-card__error-tag"
                    >
                      {{ tag }}
                    </span>
                  </div>
                </div>
              </div>

              <div v-else class="lm-audio-card__transcript-wrap">
                <div class="lm-audio-card__transcript">
                  {{ record.text || '（未识别到有效语音文本）' }}
                </div>
                <div v-if="record.segments.length > 0" class="lm-audio-card__segments">
                  <div class="lm-audio-card__segments-title">
                    <n-icon :component="DocumentTextOutline" />
                    <span>时间轴分段（{{ record.segments.length }}）</span>
                  </div>
                  <div
                    v-for="(seg, idx) in record.segments"
                    :key="seg.id ?? idx"
                    class="lm-audio-card__segment-row"
                  >
                    <code class="lm-audio-card__segment-time">
                      {{ formatAudioTimestamp(seg.start) }} → {{ formatAudioTimestamp(seg.end) }}
                    </code>
                    <span class="lm-audio-card__segment-text">{{ seg.text }}</span>
                  </div>
                </div>
              </div>

              <footer class="lm-audio-card__telemetry">
                <div class="lm-audio-card__metrics">
                  <span class="lm-metric">
                    <span class="lm-metric__key">耗时</span>
                    <code class="lm-metric__val">{{ record.elapsedSeconds.toFixed(1) }}s</code>
                  </span>
                  <span class="lm-metric">
                    <span class="lm-metric__key">大小</span>
                    <code class="lm-metric__val">{{ formatByteSize(record.fileSize) }}</code>
                  </span>
                  <span v-if="record.usageSeconds !== undefined" class="lm-metric">
                    <span class="lm-metric__key">用量</span>
                    <code class="lm-metric__val">{{ record.usageSeconds.toFixed(1) }}s</code>
                  </span>
                  <span class="lm-metric">
                    <span class="lm-metric__key">Request ID</span>
                    <button
                      v-if="record.requestId"
                      type="button"
                      class="lm-metric__copy"
                      @click="handleCopyText(record.requestId, 'Request ID')"
                    >
                      <code>{{ record.requestId }}</code>
                      <n-icon :component="CopyOutline" />
                    </button>
                    <code v-else class="lm-metric__val">—</code>
                  </span>
                </div>
                <div v-if="record.status !== 'running'" class="lm-audio-card__tele-ops">
                  <n-button size="tiny" quaternary @click="handleReuseAsr(record)">
                    <template #icon>
                      <n-icon :component="RefreshOutline" />
                    </template>
                    回填参数
                  </n-button>
                  <n-button
                    size="tiny"
                    quaternary
                    @click="
                      openJsonInspector(
                        record.status === 'error' ? '失败错误 JSON 详情' : '语音识别完整 JSON 响应',
                        record.requestId || `ASR #${record.id}`,
                        record.rawResponse,
                      )
                    "
                  >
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

        <!-- ASR 瘦身底部悬浮输入卡(去掉重复上传按钮，高度与其他子能力统一) -->
        <footer
          class="lm-audio-studio__composer"
          :class="{ 'lm-audio-studio__composer--has-models': hasSubModeModels }"
        >
          <div class="lm-audio-studio__composer-inner">
            <n-tooltip :disabled="hasSubModeModels" placement="top">
              <template #trigger>
                <div
                  class="lm-audio-studio__composer-box"
                  :class="{
                    'lm-audio-studio__composer-box--disabled': !hasSubModeModels,
                    'lm-audio-studio__composer-box--dragging': asrDragging && hasSubModeModels,
                  }"
                  @dragover.prevent="hasSubModeModels && !asrRecording && (asrDragging = true)"
                  @dragleave="asrDragging = false"
                  @drop.prevent="handleAsrDrop"
                >
                  <input
                    ref="asrFileInputRef"
                    type="file"
                    accept="audio/*,.mp3,.wav,.m4a,.ogg,.webm,.flac,.aac"
                    :disabled="!hasSubModeModels"
                    class="lm-audio-studio__file-input"
                    @change="handleAsrFileChange"
                  />

                  <div v-if="asrAudioUrl" class="lm-audio-studio__attached">
                    <div class="lm-audio-studio__attached-info">
                      <n-icon :component="MusicalNotesOutline" class="lm-audio-studio__attached-icon" />
                      <span class="lm-audio-studio__attached-name">{{ asrFileName }}</span>
                      <span class="lm-audio-studio__attached-size">
                        {{ formatByteSize(asrFileSize) }}
                      </span>
                      <n-button quaternary size="tiny" @click="clearAsrAudio">
                        <template #icon>
                          <n-icon :component="CloseOutline" />
                        </template>
                        移除
                      </n-button>
                    </div>
                    <AudioPlayerBar :src="asrAudioUrl" compact />
                  </div>

                  <div
                    v-else
                    class="lm-audio-studio__dropzone"
                    :class="{ 'lm-audio-studio__dropzone--disabled': !hasSubModeModels }"
                    role="button"
                    :tabindex="hasSubModeModels ? 0 : -1"
                    :aria-disabled="!hasSubModeModels"
                    @click="openAsrFilePicker"
                    @keydown.enter.prevent="openAsrFilePicker"
                  >
                    <n-icon :component="CloudUploadOutline" class="lm-audio-studio__dropzone-icon" />
                    <span class="lm-audio-studio__dropzone-title">
                      {{
                        hasSubModeModels
                          ? '点击选择或拖拽音频文件到此处（MP3 / WAV / M4A / FLAC / OGG，≤ 32MB）'
                          : NO_MODEL_TIP
                      }}
                    </span>
                  </div>

                  <div class="lm-audio-studio__composer-bar">
                    <div class="lm-audio-studio__composer-left">
                      <n-button
                        size="small"
                        :type="asrRecording ? 'error' : 'default'"
                        :secondary="asrRecording"
                        :quaternary="!asrRecording"
                        :disabled="!hasSubModeModels"
                        @click="toggleAsrRecording"
                      >
                        <template #icon>
                          <n-icon :component="asrRecording ? StopOutline : MicOutline" />
                        </template>
                        {{
                          asrRecording
                            ? `停止录音 (${formatCallDuration(asrRecordingSeconds)})`
                            : '麦克风录音'
                        }}
                      </n-button>
                      <n-button
                        v-if="asrAudioUrl"
                        size="small"
                        quaternary
                        :disabled="!hasSubModeModels || asrRecording"
                        @click="openAsrFilePicker"
                      >
                        <template #icon>
                          <n-icon :component="CloudUploadOutline" />
                        </template>
                        更换文件
                      </n-button>
                    </div>
                    <div class="lm-audio-studio__composer-actions">
                      <n-tooltip :show="tipShow" placement="top">
                        <template #trigger>
                          <span
                            class="lm-audio-studio__action-wrap"
                            @mouseenter="hoveringBtn = !canTriggerAction"
                            @mouseleave="hoveringBtn = false"
                          >
                            <n-button
                              :type="hasSubModeModels ? 'primary' : 'default'"
                              :secondary="!hasSubModeModels"
                              size="small"
                              class="lm-audio-studio__action-btn"
                              :class="{ 'lm-audio-studio__action-btn--disabled': !canTriggerAction }"
                              @click="handlePrimaryAction"
                            >
                              {{ asrParams.task === 'translate' ? '开始翻译' : '开始识别' }}
                            </n-button>
                          </span>
                        </template>
                        {{ actionDisabledReason }}
                      </n-tooltip>
                    </div>
                  </div>
                </div>
              </template>
              {{ NO_MODEL_TIP }}
            </n-tooltip>
          </div>
        </footer>
      </template>

      <!-- ==================== 2. 语音合成 (TTS) ==================== -->
      <template v-else-if="subMode === 'tts'">
        <AudioEmptyHero
          v-if="ttsRecords.length === 0"
          sub-mode="tts"
          :title="hasSubModeModels ? currentSubMeta.emptyTitle : currentSubMeta.noModelTitle"
          :description="currentSubMeta.shortDesc"
          :show-description="hasSubModeModels"
        >
          <template v-if="!hasSubModeModels && $slots['mode-empty']" #cta>
            <slot name="mode-empty" />
          </template>
        </AudioEmptyHero>

        <n-scrollbar v-else class="lm-audio-studio__scroll">
          <div class="lm-audio-studio__stream">
            <article v-for="record in ttsRecords" :key="record.id" class="lm-audio-card">
              <div class="lm-audio-card__head">
                <div class="lm-audio-card__meta-wrap">
                  <p class="lm-audio-card__prompt">{{ record.input }}</p>
                  <div class="lm-audio-card__tags">
                    <span class="lm-neutral-tag">{{ record.model }}</span>
                    <span class="lm-neutral-tag">
                      音色: {{ record.voice || '上游默认' }}
                    </span>
                    <span class="lm-neutral-tag">
                      {{ record.responseFormat.toUpperCase() }} · {{ record.speed.toFixed(2) }}x
                    </span>
                    <span v-if="record.streamFormat !== 'none'" class="lm-neutral-tag">
                      {{ record.streamFormat === 'sse' ? 'SSE 流式' : '音频流' }}
                    </span>
                  </div>
                </div>
                <div class="lm-audio-card__ops">
                  <n-button
                    v-if="record.status === 'running'"
                    size="tiny"
                    quaternary
                    type="error"
                    @click="cancelTts(record.id)"
                  >
                    取消合成
                  </n-button>
                  <template v-else>
                    <n-button
                      v-if="record.audioUrl"
                      size="tiny"
                      quaternary
                      title="下载音频"
                      @click="
                        handleDownloadAudio(
                          record.audioUrl,
                          `tts-${record.id}`,
                          record.responseFormat,
                        )
                      "
                    >
                      <template #icon>
                        <n-icon :component="DownloadOutline" />
                      </template>
                      下载
                    </n-button>
                    <n-button
                      size="tiny"
                      quaternary
                      title="删除记录"
                      @click="removeTtsRecord(record.id)"
                    >
                      <template #icon>
                        <n-icon :component="TrashOutline" />
                      </template>
                    </n-button>
                  </template>
                </div>
              </div>

              <div v-if="record.status === 'running'" class="lm-audio-card__loading">
                <span class="lm-audio-card__spinner" />
                <span>
                  正在合成语音波形 · {{ record.elapsedSeconds.toFixed(1) }}s
                  <template v-if="record.streamFormat === 'sse' && (record.streamChunks ?? 0) > 0">
                    · 已接收 {{ record.streamChunks }} 块 / {{ formatByteSize(record.streamBytes) }}
                  </template>
                </span>
              </div>

              <div v-else-if="record.status === 'error'" class="lm-audio-card__error">
                <n-icon :component="CloseCircleOutline" class="lm-audio-card__error-icon" />
                <div class="lm-audio-card__error-body">
                  <div class="lm-audio-card__error-msg">{{ record.error || '语音合成失败' }}</div>
                  <div v-if="errorTagsOf(record.errorDetail).length" class="lm-audio-card__error-tags">
                    <span
                      v-for="tag in errorTagsOf(record.errorDetail)"
                      :key="tag"
                      class="lm-audio-card__error-tag"
                    >
                      {{ tag }}
                    </span>
                  </div>
                </div>
              </div>

              <AudioPlayerBar v-else-if="record.audioUrl" :src="record.audioUrl" />

              <footer class="lm-audio-card__telemetry">
                <div class="lm-audio-card__metrics">
                  <span class="lm-metric">
                    <span class="lm-metric__key">耗时</span>
                    <code class="lm-metric__val">{{ record.elapsedSeconds.toFixed(1) }}s</code>
                  </span>
                  <span class="lm-metric">
                    <span class="lm-metric__key">大小</span>
                    <code class="lm-metric__val">{{ formatByteSize(record.audioSizeBytes) }}</code>
                  </span>
                  <span class="lm-metric">
                    <span class="lm-metric__key">Request ID</span>
                    <button
                      v-if="record.requestId"
                      type="button"
                      class="lm-metric__copy"
                      @click="handleCopyText(record.requestId, 'Request ID')"
                    >
                      <code>{{ record.requestId }}</code>
                      <n-icon :component="CopyOutline" />
                    </button>
                    <code v-else class="lm-metric__val">—</code>
                  </span>
                </div>
                <div v-if="record.status !== 'running'" class="lm-audio-card__tele-ops">
                  <n-button
                    size="tiny"
                    quaternary
                    :disabled="!hasSubModeModels"
                    @click="handleRerunTts(record)"
                  >
                    <template #icon>
                      <n-icon :component="RefreshOutline" />
                    </template>
                    复用参数重跑
                  </n-button>
                  <n-button
                    size="tiny"
                    quaternary
                    @click="
                      openJsonInspector(
                        record.status === 'error' ? '失败错误 JSON 详情' : '语音合成完整 JSON 响应',
                        record.requestId || `TTS #${record.id}`,
                        record.rawResponse,
                      )
                    "
                  >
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

        <footer
          class="lm-audio-studio__composer"
          :class="{ 'lm-audio-studio__composer--has-models': hasSubModeModels }"
        >
          <div class="lm-audio-studio__composer-inner">
            <div v-if="hasSubModeModels" class="lm-audio-studio__smoke-bar">
              <span class="lm-audio-studio__smoke-label">冒烟测试用例</span>
              <div class="lm-audio-studio__smoke-chips">
                <n-tooltip
                  v-for="preset in PLAYGROUND_TTS_PRESETS"
                  :key="preset.title"
                  placement="top"
                  :style="{ maxWidth: '34rem' }"
                >
                  <template #trigger>
                    <button
                      type="button"
                      class="lm-audio-studio__smoke-chip"
                      :class="{
                        'lm-audio-studio__smoke-chip--active': ttsInput.trim() === preset.input,
                      }"
                      @click="applyTtsPreset(preset)"
                    >
                      {{ preset.title }}
                    </button>
                  </template>
                  {{ preset.input }}
                </n-tooltip>
              </div>
            </div>

            <n-tooltip :disabled="hasSubModeModels" placement="top">
              <template #trigger>
                <div
                  class="lm-audio-studio__composer-box"
                  :class="{ 'lm-audio-studio__composer-box--disabled': !hasSubModeModels }"
                >
                  <n-input
                    v-model:value="ttsInput"
                    type="textarea"
                    :disabled="!hasSubModeModels"
                    class="lm-audio-studio__input"
                    :autosize="{ minRows: 2, maxRows: 5 }"
                    :placeholder="
                      hasSubModeModels
                        ? '输入需要朗读合成的文本内容，支持中英文混排与标点停顿...'
                        : NO_MODEL_TIP
                    "
                    @keydown="handleCtrlEnter"
                  />
                  <div class="lm-audio-studio__composer-bar">
                    <div class="lm-audio-studio__composer-left">
                      <n-button
                        quaternary
                        size="small"
                        :disabled="!hasSubModeModels"
                        @click="fillNextTtsPreset"
                      >
                        <template #icon>
                          <n-icon :component="FlaskOutline" />
                        </template>
                        填入测试用例
                      </n-button>
                      <n-button
                        v-if="ttsInput.trim()"
                        quaternary
                        size="small"
                        :disabled="!hasSubModeModels"
                        @click="ttsInput = ''"
                      >
                        清空
                      </n-button>
                      <span v-if="ttsInput.length > 0" class="lm-audio-studio__char-count">
                        {{ ttsInput.length }} 字
                      </span>
                    </div>
                    <div class="lm-audio-studio__composer-actions">
                      <span class="lm-audio-studio__shortcut">Ctrl + Enter</span>
                      <n-tooltip :show="tipShow" placement="top">
                        <template #trigger>
                          <span
                            class="lm-audio-studio__action-wrap"
                            @mouseenter="hoveringBtn = !canTriggerAction"
                            @mouseleave="hoveringBtn = false"
                          >
                            <n-button
                              :type="hasSubModeModels ? 'primary' : 'default'"
                              :secondary="!hasSubModeModels"
                              size="small"
                              class="lm-audio-studio__action-btn"
                              :class="{ 'lm-audio-studio__action-btn--disabled': !canTriggerAction }"
                              @click="handlePrimaryAction"
                            >
                              生成语音
                            </n-button>
                          </span>
                        </template>
                        {{ actionDisabledReason }}
                      </n-tooltip>
                    </div>
                  </div>
                </div>
              </template>
              {{ NO_MODEL_TIP }}
            </n-tooltip>
          </div>
        </footer>
      </template>

      <!-- ==================== 3. 音色设计 (Voice Design) ==================== -->
      <template v-else-if="subMode === 'voice-design'">
        <AudioEmptyHero
          v-if="voiceDesignRecords.length === 0"
          sub-mode="voice-design"
          :title="hasSubModeModels ? currentSubMeta.emptyTitle : currentSubMeta.noModelTitle"
          :description="currentSubMeta.shortDesc"
          :show-description="hasSubModeModels"
        >
          <template v-if="!hasSubModeModels && $slots['mode-empty']" #cta>
            <slot name="mode-empty" />
          </template>
        </AudioEmptyHero>

        <n-scrollbar v-else class="lm-audio-studio__scroll">
          <div class="lm-audio-studio__stream">
            <article v-for="record in voiceDesignRecords" :key="record.id" class="lm-audio-card">
              <div class="lm-audio-card__head">
                <div class="lm-audio-card__meta-wrap">
                  <div class="lm-audio-card__title-row">
                    <span class="lm-audio-card__title">{{ record.voiceName }}</span>
                    <button
                      v-if="record.voiceId"
                      type="button"
                      class="lm-metric__copy"
                      title="复制音色 ID"
                      @click="handleCopyText(record.voiceId, 'Voice ID')"
                    >
                      <code>{{ record.voiceId }}</code>
                      <n-icon :component="CopyOutline" />
                    </button>
                  </div>
                  <p class="lm-audio-card__subdesc">{{ record.voiceDescription }}</p>
                  <div class="lm-audio-card__tags">
                    <span class="lm-neutral-tag">{{ record.model }}</span>
                    <span class="lm-neutral-tag">{{ record.responseFormat.toUpperCase() }}</span>
                    <span class="lm-neutral-tag">{{ record.speed.toFixed(2) }}x</span>
                  </div>
                </div>
                <div class="lm-audio-card__ops">
                  <n-button
                    v-if="record.status === 'running'"
                    size="tiny"
                    quaternary
                    type="error"
                    @click="cancelVoiceDesign(record.id)"
                  >
                    取消
                  </n-button>
                  <template v-else>
                    <n-button
                      v-if="record.voiceId"
                      size="tiny"
                      type="primary"
                      secondary
                      @click="handleUseVoiceInTts(record.voiceId)"
                    >
                      用于语音合成
                    </n-button>
                    <n-button
                      v-if="record.audioUrl"
                      size="tiny"
                      quaternary
                      title="下载试听音频"
                      @click="
                        handleDownloadAudio(
                          record.audioUrl,
                          `voice-design-${record.id}`,
                          record.responseFormat,
                        )
                      "
                    >
                      <template #icon>
                        <n-icon :component="DownloadOutline" />
                      </template>
                    </n-button>
                    <n-button
                      size="tiny"
                      quaternary
                      title="删除记录"
                      @click="removeVoiceDesignRecord(record.id)"
                    >
                      <template #icon>
                        <n-icon :component="TrashOutline" />
                      </template>
                    </n-button>
                  </template>
                </div>
              </div>

              <div v-if="record.status === 'running'" class="lm-audio-card__loading">
                <span class="lm-audio-card__spinner" />
                <span>正在根据描述设计音色并生成试听样本 · {{ record.elapsedSeconds.toFixed(1) }}s</span>
              </div>

              <div v-else-if="record.status === 'error'" class="lm-audio-card__error">
                <n-icon :component="CloseCircleOutline" class="lm-audio-card__error-icon" />
                <div class="lm-audio-card__error-body">
                  <div class="lm-audio-card__error-msg">{{ record.error || '音色设计失败' }}</div>
                  <div v-if="errorTagsOf(record.errorDetail).length" class="lm-audio-card__error-tags">
                    <span
                      v-for="tag in errorTagsOf(record.errorDetail)"
                      :key="tag"
                      class="lm-audio-card__error-tag"
                    >
                      {{ tag }}
                    </span>
                  </div>
                </div>
              </div>

              <template v-else>
                <div v-if="record.previewText" class="lm-audio-card__preview-quote">
                  试听文本：{{ record.previewText }}
                </div>
                <div v-if="record.previewError" class="lm-audio-card__preview-error">
                  <n-icon :component="AlertCircleOutline" />
                  <span>音色已注册，但试听合成失败：{{ record.previewError }}</span>
                </div>
                <AudioPlayerBar v-if="record.audioUrl" :src="record.audioUrl" />
              </template>

              <footer class="lm-audio-card__telemetry">
                <div class="lm-audio-card__metrics">
                  <span class="lm-metric">
                    <span class="lm-metric__key">耗时</span>
                    <code class="lm-metric__val">{{ record.elapsedSeconds.toFixed(1) }}s</code>
                  </span>
                  <span class="lm-metric">
                    <span class="lm-metric__key">Request ID</span>
                    <button
                      v-if="record.requestId"
                      type="button"
                      class="lm-metric__copy"
                      @click="handleCopyText(record.requestId, 'Request ID')"
                    >
                      <code>{{ record.requestId }}</code>
                      <n-icon :component="CopyOutline" />
                    </button>
                    <code v-else class="lm-metric__val">—</code>
                  </span>
                </div>
                <div v-if="record.status !== 'running'" class="lm-audio-card__tele-ops">
                  <n-button
                    size="tiny"
                    quaternary
                    :disabled="!hasSubModeModels"
                    @click="handleRerunDesign(record)"
                  >
                    <template #icon>
                      <n-icon :component="RefreshOutline" />
                    </template>
                    复用参数重跑
                  </n-button>
                  <n-button
                    size="tiny"
                    quaternary
                    @click="
                      openJsonInspector(
                        record.status === 'error' ? '失败错误 JSON 详情' : '音色设计完整 JSON 响应',
                        record.requestId || `Design #${record.id}`,
                        record.rawResponse,
                      )
                    "
                  >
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

        <!-- 音色设计底部：桌面双栏并排（音色描述 | 试听文本），保持与其他子能力同高 -->
        <footer
          class="lm-audio-studio__composer"
          :class="{ 'lm-audio-studio__composer--has-models': hasSubModeModels }"
        >
          <div class="lm-audio-studio__composer-inner">
            <div v-if="hasSubModeModels" class="lm-audio-studio__smoke-bar">
              <span class="lm-audio-studio__smoke-label">推荐音色配方</span>
              <div class="lm-audio-studio__smoke-chips">
                <n-tooltip
                  v-for="preset in PLAYGROUND_VOICE_DESIGN_PRESETS"
                  :key="preset.title"
                  placement="top"
                  :style="{ maxWidth: '34rem' }"
                >
                  <template #trigger>
                    <button
                      type="button"
                      class="lm-audio-studio__smoke-chip"
                      :class="{
                        'lm-audio-studio__smoke-chip--active':
                          voiceDesignParams.voiceDescription.trim() === preset.voiceDescription,
                      }"
                      @click="applyDesignPreset(preset)"
                    >
                      {{ preset.title }}
                    </button>
                  </template>
                  {{ preset.voiceDescription }}
                </n-tooltip>
              </div>
            </div>

            <n-tooltip :disabled="hasSubModeModels" placement="top">
              <template #trigger>
                <div
                  class="lm-audio-studio__composer-box"
                  :class="{ 'lm-audio-studio__composer-box--disabled': !hasSubModeModels }"
                >
                  <div class="lm-audio-studio__dual-inputs">
                    <div class="lm-audio-studio__dual-field">
                      <span class="lm-audio-studio__inline-label lm-playground__label--required">
                        音色描述
                      </span>
                      <n-input
                        v-model:value="voiceDesignParams.voiceDescription"
                        type="textarea"
                        :disabled="!hasSubModeModels"
                        class="lm-audio-studio__input"
                        :autosize="{ minRows: 2, maxRows: 4 }"
                        :placeholder="
                          hasSubModeModels
                            ? '描述性别、年龄、音质与情绪，如「30岁知性女声，温暖通透」...'
                            : NO_MODEL_TIP
                        "
                        @keydown="handleCtrlEnter"
                      />
                    </div>
                    <div class="lm-audio-studio__dual-field lm-audio-studio__dual-field--split">
                      <span class="lm-audio-studio__inline-label">试听文本（可选）</span>
                      <n-input
                        v-model:value="voiceDesignParams.previewText"
                        type="textarea"
                        :disabled="!hasSubModeModels"
                        class="lm-audio-studio__input"
                        :autosize="{ minRows: 2, maxRows: 4 }"
                        :placeholder="
                          hasSubModeModels
                            ? '可选：输入让该定制音色朗读的试听台词，注册后将自动合成试听...'
                            : NO_MODEL_TIP
                        "
                        @keydown="handleCtrlEnter"
                      />
                    </div>
                  </div>
                  <div class="lm-audio-studio__composer-bar">
                    <div class="lm-audio-studio__composer-left">
                      <n-button
                        quaternary
                        size="small"
                        :disabled="!hasSubModeModels"
                        @click="fillNextDesignPreset"
                      >
                        <template #icon>
                          <n-icon :component="FlaskOutline" />
                        </template>
                        填入推荐配方
                      </n-button>
                    </div>
                    <div class="lm-audio-studio__composer-actions">
                      <span class="lm-audio-studio__shortcut">Ctrl + Enter</span>
                      <n-tooltip :show="tipShow" placement="top">
                        <template #trigger>
                          <span
                            class="lm-audio-studio__action-wrap"
                            @mouseenter="hoveringBtn = !canTriggerAction"
                            @mouseleave="hoveringBtn = false"
                          >
                            <n-button
                              :type="hasSubModeModels ? 'primary' : 'default'"
                              :secondary="!hasSubModeModels"
                              size="small"
                              class="lm-audio-studio__action-btn"
                              :class="{ 'lm-audio-studio__action-btn--disabled': !canTriggerAction }"
                              @click="handlePrimaryAction"
                            >
                              设计并试听音色
                            </n-button>
                          </span>
                        </template>
                        {{ actionDisabledReason }}
                      </n-tooltip>
                    </div>
                  </div>
                </div>
              </template>
              {{ NO_MODEL_TIP }}
            </n-tooltip>
          </div>
        </footer>
      </template>

      <!-- ==================== 4. 音色复刻 (Voice Clone) ==================== -->
      <template v-else-if="subMode === 'voice-clone'">
        <AudioEmptyHero
          v-if="voiceCloneRecords.length === 0"
          sub-mode="voice-clone"
          :title="hasSubModeModels ? currentSubMeta.emptyTitle : currentSubMeta.noModelTitle"
          :description="currentSubMeta.shortDesc"
          :show-description="hasSubModeModels"
        >
          <template v-if="!hasSubModeModels && $slots['mode-empty']" #cta>
            <slot name="mode-empty" />
          </template>
        </AudioEmptyHero>

        <n-scrollbar v-else class="lm-audio-studio__scroll">
          <div class="lm-audio-studio__stream">
            <article v-for="record in voiceCloneRecords" :key="record.id" class="lm-audio-card">
              <div class="lm-audio-card__head">
                <div class="lm-audio-card__meta-wrap">
                  <div class="lm-audio-card__title-row">
                    <span class="lm-audio-card__title">{{ record.voiceName }}</span>
                    <button
                      v-if="record.voiceId"
                      type="button"
                      class="lm-metric__copy"
                      title="复制音色 ID"
                      @click="handleCopyText(record.voiceId, 'Voice ID')"
                    >
                      <code>{{ record.voiceId }}</code>
                      <n-icon :component="CopyOutline" />
                    </button>
                  </div>
                  <div class="lm-audio-card__tags">
                    <span class="lm-neutral-tag">{{ record.model }}</span>
                    <span class="lm-neutral-tag">样本: {{ record.referenceAudioName }}</span>
                    <span v-if="record.removeNoise" class="lm-neutral-tag">降噪开启</span>
                  </div>
                </div>
                <div class="lm-audio-card__ops">
                  <n-button
                    v-if="record.status === 'running'"
                    size="tiny"
                    quaternary
                    type="error"
                    @click="cancelVoiceClone(record.id)"
                  >
                    取消
                  </n-button>
                  <template v-else>
                    <n-button
                      v-if="record.voiceId"
                      size="tiny"
                      type="primary"
                      secondary
                      @click="handleUseVoiceInTts(record.voiceId)"
                    >
                      用于语音合成
                    </n-button>
                    <n-button
                      v-if="record.audioUrl"
                      size="tiny"
                      quaternary
                      title="下载复刻音频"
                      @click="
                        handleDownloadAudio(
                          record.audioUrl,
                          `voice-clone-${record.id}`,
                          record.responseFormat,
                        )
                      "
                    >
                      <template #icon>
                        <n-icon :component="DownloadOutline" />
                      </template>
                    </n-button>
                    <n-button
                      size="tiny"
                      quaternary
                      title="删除记录"
                      @click="removeVoiceCloneRecord(record.id)"
                    >
                      <template #icon>
                        <n-icon :component="TrashOutline" />
                      </template>
                    </n-button>
                  </template>
                </div>
              </div>

              <div v-if="record.status === 'running'" class="lm-audio-card__loading">
                <span class="lm-audio-card__spinner" />
                <span>正在提取参考声纹并复刻音色 · {{ record.elapsedSeconds.toFixed(1) }}s</span>
              </div>

              <div v-else-if="record.status === 'error'" class="lm-audio-card__error">
                <n-icon :component="CloseCircleOutline" class="lm-audio-card__error-icon" />
                <div class="lm-audio-card__error-body">
                  <div class="lm-audio-card__error-msg">{{ record.error || '音色复刻失败' }}</div>
                  <div v-if="errorTagsOf(record.errorDetail).length" class="lm-audio-card__error-tags">
                    <span
                      v-for="tag in errorTagsOf(record.errorDetail)"
                      :key="tag"
                      class="lm-audio-card__error-tag"
                    >
                      {{ tag }}
                    </span>
                  </div>
                </div>
              </div>

              <div v-else class="lm-audio-card__compare">
                <div class="lm-audio-card__compare-col">
                  <span class="lm-audio-card__compare-label">原始参考样本</span>
                  <AudioPlayerBar v-if="record.referenceAudioUrl" :src="record.referenceAudioUrl" />
                </div>
                <div v-if="record.audioUrl" class="lm-audio-card__compare-col">
                  <span class="lm-audio-card__compare-label">复刻音色试听</span>
                  <AudioPlayerBar :src="record.audioUrl" />
                </div>
              </div>
              <div
                v-if="record.status !== 'running' && record.status !== 'error' && record.previewError"
                class="lm-audio-card__preview-error"
              >
                <n-icon :component="AlertCircleOutline" />
                <span>音色已注册，但试听合成失败：{{ record.previewError }}</span>
              </div>

              <footer class="lm-audio-card__telemetry">
                <div class="lm-audio-card__metrics">
                  <span class="lm-metric">
                    <span class="lm-metric__key">耗时</span>
                    <code class="lm-metric__val">{{ record.elapsedSeconds.toFixed(1) }}s</code>
                  </span>
                  <span class="lm-metric">
                    <span class="lm-metric__key">Request ID</span>
                    <button
                      v-if="record.requestId"
                      type="button"
                      class="lm-metric__copy"
                      @click="handleCopyText(record.requestId, 'Request ID')"
                    >
                      <code>{{ record.requestId }}</code>
                      <n-icon :component="CopyOutline" />
                    </button>
                    <code v-else class="lm-metric__val">—</code>
                  </span>
                </div>
                <div v-if="record.status !== 'running'" class="lm-audio-card__tele-ops">
                  <n-button size="tiny" quaternary @click="handleReuseClone(record)">
                    <template #icon>
                      <n-icon :component="RefreshOutline" />
                    </template>
                    回填参数
                  </n-button>
                  <n-button
                    size="tiny"
                    quaternary
                    @click="
                      openJsonInspector(
                        record.status === 'error' ? '失败错误 JSON 详情' : '音色复刻完整 JSON 响应',
                        record.requestId || `Clone #${record.id}`,
                        record.rawResponse,
                      )
                    "
                  >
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

        <!-- 音色复刻底部瘦身成与图像/语音合成完全一致的轻量单提示词框 -->
        <footer
          class="lm-audio-studio__composer"
          :class="{ 'lm-audio-studio__composer--has-models': hasSubModeModels }"
        >
          <div class="lm-audio-studio__composer-inner">
            <div v-if="hasSubModeModels" class="lm-audio-studio__smoke-bar">
              <span class="lm-audio-studio__smoke-label">试听验证文本</span>
              <div class="lm-audio-studio__smoke-chips">
                <n-tooltip
                  v-for="preset in PLAYGROUND_VOICE_CLONE_PRESETS"
                  :key="preset.title"
                  placement="top"
                  :style="{ maxWidth: '34rem' }"
                >
                  <template #trigger>
                    <button
                      type="button"
                      class="lm-audio-studio__smoke-chip"
                      :class="{
                        'lm-audio-studio__smoke-chip--active':
                          voiceCloneParams.previewText.trim() === preset.previewText,
                      }"
                      @click="applyClonePreset(preset)"
                    >
                      {{ preset.title }}
                    </button>
                  </template>
                  {{ preset.previewText }}
                </n-tooltip>
              </div>
            </div>

            <n-tooltip :disabled="hasSubModeModels" placement="top">
              <template #trigger>
                <div
                  class="lm-audio-studio__composer-box"
                  :class="{ 'lm-audio-studio__composer-box--disabled': !hasSubModeModels }"
                >
                  <n-input
                    v-model:value="voiceCloneParams.previewText"
                    type="textarea"
                    :disabled="!hasSubModeModels"
                    class="lm-audio-studio__input"
                    :autosize="{ minRows: 2, maxRows: 4 }"
                    :placeholder="
                      hasSubModeModels
                        ? '可选：输入复刻完成后立即验证试听的合成文本...'
                        : NO_MODEL_TIP
                    "
                    @keydown="handleCtrlEnter"
                  />
                  <div class="lm-audio-studio__composer-bar">
                    <div class="lm-audio-studio__composer-left">
                      <n-button
                        quaternary
                        size="small"
                        :disabled="!hasSubModeModels"
                        @click="fillNextClonePreset"
                      >
                        <template #icon>
                          <n-icon :component="FlaskOutline" />
                        </template>
                        填入试听文本
                      </n-button>
                      <n-button
                        v-if="voiceCloneParams.previewText.trim()"
                        quaternary
                        size="small"
                        :disabled="!hasSubModeModels"
                        @click="voiceCloneParams.previewText = ''"
                      >
                        清空
                      </n-button>
                    </div>
                    <div class="lm-audio-studio__composer-actions">
                      <span class="lm-audio-studio__shortcut">Ctrl + Enter</span>
                      <n-tooltip :show="tipShow" placement="top">
                        <template #trigger>
                          <span
                            class="lm-audio-studio__action-wrap"
                            @mouseenter="hoveringBtn = !canTriggerAction"
                            @mouseleave="hoveringBtn = false"
                          >
                            <n-button
                              :type="hasSubModeModels ? 'primary' : 'default'"
                              :secondary="!hasSubModeModels"
                              size="small"
                              class="lm-audio-studio__action-btn"
                              :class="{ 'lm-audio-studio__action-btn--disabled': !canTriggerAction }"
                              @click="handlePrimaryAction"
                            >
                              开始复刻
                            </n-button>
                          </span>
                        </template>
                        {{ actionDisabledReason }}
                      </n-tooltip>
                    </div>
                  </div>
                </div>
              </template>
              {{ NO_MODEL_TIP }}
            </n-tooltip>
          </div>
        </footer>
      </template>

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
/* 与 ChatWorkspace / ImageWorkspace 完全一致的左右双栏工作台骨架 */
.lm-audio-studio {
  display: flex;
  flex: 1;
  gap: 0;
  min-width: 0;
  min-height: 0;
  height: 100%;
}

/* 左侧参数栏 */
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

/* 左侧参数栏禁用态(与 ImageWorkspace 完全一致) */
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

.lm-audio-studio__voice-count {
  padding: 0.1rem 0.6rem;
  font-size: 1.1rem;
  color: var(--c-secondary);
  white-space: nowrap;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
}
.lm-audio-studio__voice-head-ops {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
}
.lm-audio-studio__inline-note {
  font-size: 1.15rem;
  line-height: 1.45;
  color: var(--c-tertiary);
  word-break: break-word;
}
.lm-audio-studio__voice-panel {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding: 0.8rem;
  background: var(--c-fill-2);
  border: 0.1rem solid var(--c-line-strong);
  border-radius: 0.6rem;
}
.lm-audio-studio__voice-empty {
  font-size: 1.15rem;
  color: var(--c-tertiary);
  text-align: center;
}
.lm-audio-studio__voice-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
  padding: 0.45rem 0.6rem;
  background: var(--c-fill-1);
  border: 0.1rem solid var(--c-line);
  border-radius: 0.5rem;
  transition: border-color 0.15s ease;
}
.lm-audio-studio__voice-row--active {
  border-color: var(--c-primary-edge);
  background: var(--c-primary-tint);
}
.lm-audio-studio__voice-pick {
  display: flex;
  flex: 1;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.15rem;
  min-width: 0;
  padding: 0;
  text-align: left;
  cursor: pointer;
  background: transparent;
  border: none;
}
.lm-audio-studio__voice-name {
  max-width: 100%;
  overflow: hidden;
  font-size: 1.2rem;
  font-weight: 500;
  color: var(--c-strong);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-audio-studio__voice-id {
  max-width: 100%;
  overflow: hidden;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.1rem;
  color: var(--c-secondary);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-audio-studio__voice-ops {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 0.2rem;
}

.lm-audio-studio__switch-row {
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
}
.lm-audio-studio__health-warn {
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
.lm-audio-studio__health-warn .n-icon {
  flex-shrink: 0;
  margin-top: 0.15rem;
}
.lm-audio-studio__caps {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.lm-audio-studio__cap-tag {
  padding: 0.1rem 0.6rem;
  font-size: 1.15rem;
  line-height: 1.5;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.lm-audio-studio__mini-seg {
  display: flex;
  gap: 0.3rem;
  padding: 0.3rem;
  background: var(--c-fill-4);
  border-radius: 0.6rem;
}
.lm-audio-studio__mini-btn {
  flex: 1;
  padding: 0.45rem 0.4rem;
  font-size: 1.2rem;
  font-weight: 500;
  color: var(--c-secondary);
  white-space: nowrap;
  cursor: pointer;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 0.5rem;
  transition: color 0.15s ease, background-color 0.15s ease, border-color 0.15s ease;
}
.lm-audio-studio__mini-btn:disabled {
  cursor: not-allowed;
  color: var(--c-disabled);
}
.lm-audio-studio__mini-btn--active:not(:disabled) {
  color: var(--c-primary-text);
  background: var(--c-fill-1);
  border-color: var(--c-primary-edge);
}
/* 补齐禁用态选中项白卡片，保持默认值清晰可辨(对齐 ImageWorkspace) */
.lm-audio-studio__mini-btn--active:disabled {
  color: var(--c-secondary);
  background: var(--c-fill-1);
  border-color: var(--c-line-strong);
}

.lm-audio-studio__speed-chips,
.lm-audio-studio__trait-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.lm-audio-studio__trait-group {
  font-size: 1.15rem;
  color: var(--c-secondary);
}
.lm-audio-studio__chip-btn {
  padding: 0.25rem 0.75rem;
  font-size: 1.15rem;
  color: var(--c-default);
  cursor: pointer;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.5rem;
  transition: color 0.15s ease, border-color 0.15s ease, background-color 0.15s ease;
}
.lm-audio-studio__chip-btn:hover:not(:disabled):not(.lm-audio-studio__chip-btn--active) {
  color: var(--c-strong);
  border-color: var(--c-primary-edge);
}
.lm-audio-studio__chip-btn--active:not(:disabled) {
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
}
.lm-audio-studio__chip-btn:disabled {
  cursor: not-allowed;
  color: var(--c-disabled);
  background: var(--c-fill-2);
  border-color: var(--c-line);
}
.lm-audio-studio__chip-btn--active:disabled {
  color: var(--c-secondary);
  background: var(--c-fill-1);
  border-color: var(--c-line-strong);
}

/* 音色设计折叠声线标签 */
.lm-audio-studio__collapse-block {
  padding-top: 1rem;
  margin-top: 0.2rem;
  border-top: 1px solid var(--c-line);
}
.lm-audio-studio__collapse-trigger {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  padding: 0.3rem 0;
  font-size: 1.2rem;
  font-weight: 500;
  color: var(--c-secondary);
  cursor: pointer;
  background: transparent;
  border: none;
  transition: color 0.15s ease;
}
.lm-audio-studio__collapse-trigger:hover {
  color: var(--c-strong);
}
.lm-audio-studio__collapse-body {
  padding-top: 1rem;
}

/* 右侧主调试画布：统一纯白 --c-fill-1(与 Chat / Image / Video 完全一致) */
.lm-audio-studio__stage {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--c-fill-1);
}
.lm-audio-studio__header {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: space-between;
  gap: 1.2rem;
  height: 4rem;
  padding: 0 2rem;
  overflow: hidden;
  background: var(--c-fill-1);
  border-bottom: 1px solid var(--c-line);
}
/* 右侧 4rem 顶栏原位融合：极简无边框纯文字切签 */
.lm-audio-studio__subtabs {
  display: flex;
  flex: 1;
  align-items: stretch;
  gap: 1.8rem;
  height: 100%;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: none;
}
@media (max-width: 1100px) {
  .lm-audio-studio__subtabs {
    gap: 1.2rem;
  }
}
.lm-audio-studio__subtabs::-webkit-scrollbar {
  display: none;
}
.lm-audio-studio__subtab {
  position: relative;
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 0.5rem;
  height: 100%;
  padding: 0;
  font-size: 1.3rem;
  font-weight: 500;
  color: var(--c-secondary);
  white-space: nowrap;
  cursor: pointer;
  background: transparent;
  border: none;
  transition: color 0.16s ease;
}
.lm-audio-studio__subtab:hover:not(.lm-audio-studio__subtab--active) {
  color: var(--c-strong);
}
.lm-audio-studio__subtab--active {
  font-weight: 600;
  color: var(--c-primary-text);
}
.lm-audio-studio__subtab--active::after {
  position: absolute;
  inset-inline: 0;
  bottom: 0;
  height: 0.2rem;
  background: rgb(var(--n-primary-color));
  border-radius: 99rem 99rem 0 0;
  content: "";
}
.lm-audio-studio__subtab-dot {
  width: 0.5rem;
  height: 0.5rem;
  flex-shrink: 0;
  background: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-audio-pulse 1.5s infinite ease-in-out;
}
.lm-audio-studio__header-actions {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 0.5rem;
  white-space: nowrap;
}
.lm-audio-studio__badge {
  flex-shrink: 0;
  padding: 0.1rem 0.7rem;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  white-space: nowrap;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
}
.lm-audio-studio__running-pill {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 0.5rem;
  padding: 0.15rem 0.8rem;
  font-size: 1.15rem;
  font-weight: 500;
  color: var(--c-default);
  white-space: nowrap;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
}
.lm-audio-studio__pulse-dot {
  width: 0.6rem;
  height: 0.6rem;
  background: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-audio-pulse 1.5s infinite ease-in-out;
}

/* 结果流与卡片(--c-fill-2 轻浮在纯白画布上，与 lm-image-batch 一致) */
.lm-audio-studio__scroll {
  flex: 1;
  min-height: 0;
}
.lm-audio-studio__stream {
  display: flex;
  flex-direction: column;
  gap: 1.6rem;
  width: 100%;
  max-width: 96rem;
  padding: 2rem;
  margin: 0 auto;
}
.lm-audio-card {
  display: flex;
  flex-direction: column;
  gap: 1.2rem;
  padding: 1.6rem;
  background: var(--c-fill-2);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
}
.lm-audio-card__head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 1rem;
}
.lm-audio-card__meta-wrap {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 0.6rem;
  min-width: 20rem;
}
.lm-audio-card__title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.8rem;
}
.lm-audio-card__title {
  font-size: 1.4rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-audio-card__prompt {
  margin: 0;
  font-size: 1.4rem;
  font-weight: 500;
  line-height: 1.5;
  color: var(--c-strong);
  word-break: break-word;
}
.lm-audio-card__subdesc {
  margin: 0;
  font-size: 1.25rem;
  line-height: 1.55;
  color: var(--c-default);
}
.lm-audio-card__tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}
.lm-audio-card__ops {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 0.4rem;
}
.lm-audio-card__loading {
  display: flex;
  align-items: center;
  gap: 0.9rem;
  padding: 1.2rem 1.4rem;
  font-size: 1.25rem;
  color: var(--c-secondary);
  background: var(--c-fill-1);
  border: 1px solid var(--c-line);
  border-radius: 0.6rem;
}
.lm-audio-card__spinner {
  width: 1.8rem;
  height: 1.8rem;
  border: 0.2rem solid var(--c-line-strong);
  border-top-color: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-audio-spin 0.8s infinite linear;
}
.lm-audio-card__error {
  display: flex;
  align-items: flex-start;
  gap: 0.8rem;
  padding: 1.2rem 1.4rem;
  color: var(--c-error-text);
  background: rgba(var(--n-error-color), 0.06);
  border: 1px solid rgba(var(--n-error-color), 0.2);
  border-radius: 0.6rem;
}
.lm-audio-card__error-icon {
  flex-shrink: 0;
  margin-top: 0.1rem;
  font-size: 1.8rem;
  color: rgb(var(--n-error-color));
}
.lm-audio-card__error-body {
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
  min-width: 0;
}
.lm-audio-card__error-msg {
  font-size: 1.3rem;
  word-break: break-word;
}
.lm-audio-card__error-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.lm-audio-card__error-tag {
  padding: 0.1rem 0.6rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.1rem;
  background: rgba(var(--n-error-color), 0.12);
  border-radius: 0.4rem;
}
.lm-audio-card__transcript-wrap {
  display: flex;
  flex-direction: column;
  gap: 1rem;
}
.lm-audio-card__transcript {
  padding: 1.2rem 1.4rem;
  font-size: 1.35rem;
  line-height: 1.7;
  color: var(--c-strong);
  white-space: pre-wrap;
  word-break: break-word;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line);
  border-radius: 0.6rem;
}
.lm-audio-card__segments {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding: 1rem 1.2rem;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line);
  border-radius: 0.6rem;
}
.lm-audio-card__segments-title {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  font-size: 1.2rem;
  font-weight: 500;
  color: var(--c-secondary);
}
.lm-audio-card__segment-row {
  display: flex;
  align-items: baseline;
  gap: 1rem;
  font-size: 1.25rem;
  line-height: 1.55;
}
.lm-audio-card__segment-time {
  flex-shrink: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  color: var(--c-primary-text);
}
.lm-audio-card__segment-text {
  color: var(--c-default);
}
.lm-audio-card__preview-quote {
  padding: 0.8rem 1.1rem;
  font-size: 1.25rem;
  color: var(--c-default);
  background: var(--c-fill-1);
  border: 1px solid var(--c-line);
  border-left: 0.3rem solid var(--c-primary-edge);
  border-radius: 0.5rem;
}
.lm-audio-card__preview-error {
  display: flex;
  align-items: flex-start;
  gap: 0.6rem;
  padding: 0.8rem 1.1rem;
  font-size: 1.25rem;
  line-height: 1.5;
  color: var(--c-warning-text);
  background: rgba(var(--n-warning-color), 0.08);
  border: 0.1rem solid rgba(var(--n-warning-color), 0.24);
  border-radius: 0.5rem;
  word-break: break-word;
}
.lm-audio-card__preview-error .n-icon {
  flex-shrink: 0;
  margin-top: 0.15rem;
}
.lm-audio-card__transcript--streaming {
  border-style: dashed;
  border-color: var(--c-primary-edge);
}
.lm-audio-card__compare {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(24rem, 1fr));
  gap: 1.2rem;
}
.lm-audio-card__compare-col {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  padding: 1rem 1.2rem;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line);
  border-radius: 0.6rem;
}
.lm-audio-card__compare-label {
  font-size: 1.2rem;
  font-weight: 500;
  color: var(--c-secondary);
}
.lm-audio-card__telemetry {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  padding-top: 1rem;
  border-top: 1px solid var(--c-line);
}
.lm-audio-card__metrics {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 1.4rem;
}
.lm-audio-card__tele-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
}

.lm-neutral-tag {
  padding: 0.15rem 0.65rem;
  font-size: 1.15rem;
  line-height: 1.45;
  color: var(--c-default);
  white-space: nowrap;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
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

/* 底部悬浮输入区(无顶部分割线、纯白底卡、统一最小高度以消除五能力切页上下跳动) */
.lm-audio-studio__composer {
  display: flex;
  flex-shrink: 0;
  flex-direction: column;
  justify-content: flex-end;
  min-height: 15rem;
  padding: 0.8rem 2rem 1.8rem;
  background: var(--c-fill-1);
}
.lm-audio-studio__composer--has-models {
  min-height: 18.4rem;
}
.lm-audio-studio__composer-inner {
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
  width: 100%;
  max-width: 96rem;
  margin: 0 auto;
}
.lm-audio-studio__smoke-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.lm-audio-studio__smoke-label {
  font-size: 1.15rem;
  font-weight: 500;
  color: var(--c-secondary);
  white-space: nowrap;
}
.lm-audio-studio__smoke-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.lm-audio-studio__smoke-chip {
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
.lm-audio-studio__smoke-chip:hover:not(.lm-audio-studio__smoke-chip--active) {
  color: var(--c-strong);
  border-color: var(--c-primary-edge);
}
.lm-audio-studio__smoke-chip--active {
  font-weight: 500;
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
}
.lm-audio-studio__composer-box {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 0.5rem;
  width: 100%;
  min-height: 12.4rem;
  padding: 0.8rem 1.2rem;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.lm-audio-studio__composer-box:hover:not(.lm-audio-studio__composer-box--disabled) {
  border-color: rgba(var(--n-primary-color), 0.45);
}
.lm-audio-studio__composer-box:focus-within:not(.lm-audio-studio__composer-box--disabled) {
  border-color: rgb(var(--n-primary-color));
  box-shadow: 0 0 0 0.2rem rgba(var(--n-primary-color), 0.12);
}
.lm-audio-studio__composer-box--dragging {
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
}
.lm-audio-studio__composer-box--disabled {
  cursor: not-allowed;
  background: var(--c-fill-2);
  border-color: var(--c-line-strong);
}
.lm-audio-studio__file-input {
  display: none;
}
.lm-audio-studio__dropzone {
  display: flex;
  flex: 1;
  align-items: center;
  justify-content: center;
  gap: 0.7rem;
  padding: 1rem;
  cursor: pointer;
  background: var(--c-fill-4);
  border: 1px dashed var(--c-line-strong);
  border-radius: 0.6rem;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}
.lm-audio-studio__dropzone:hover:not(.lm-audio-studio__dropzone--disabled) {
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
}
.lm-audio-studio__dropzone--disabled {
  cursor: not-allowed;
  background: transparent;
  border-color: var(--c-line);
}
.lm-audio-studio__dropzone-icon {
  flex-shrink: 0;
  font-size: 1.8rem;
  color: var(--c-icon);
}
.lm-audio-studio__dropzone-title {
  font-size: 1.25rem;
  color: var(--c-default);
}
.lm-audio-studio__dropzone--disabled .lm-audio-studio__dropzone-icon,
.lm-audio-studio__dropzone--disabled .lm-audio-studio__dropzone-title {
  color: var(--c-disabled);
}
.lm-audio-studio__attached {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  padding: 0.4rem 0.2rem;
}
.lm-audio-studio__attached-info {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.lm-audio-studio__attached-icon {
  font-size: 1.5rem;
  color: var(--c-icon);
}
.lm-audio-studio__attached-name {
  font-size: 1.25rem;
  font-weight: 500;
  color: var(--c-strong);
}
.lm-audio-studio__attached-size {
  font-size: 1.15rem;
  color: var(--c-secondary);
}

/* 音色设计：桌面左右双栏并排，窄屏自动纵向折叠 */
.lm-audio-studio__dual-inputs {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  gap: 1.2rem;
}
.lm-audio-studio__dual-field {
  display: flex;
  flex-direction: column;
  gap: 0.15rem;
  min-width: 0;
}
.lm-audio-studio__dual-field--split {
  padding-left: 1.2rem;
  border-left: 1px solid var(--c-line);
}
.lm-audio-studio__inline-label {
  font-size: 1.15rem;
  font-weight: 500;
  line-height: 1.3;
  color: var(--c-secondary);
}
.lm-audio-studio__dual-inputs .lm-audio-studio__input {
  --n-line-height-textarea: 1.45;
}

/* 内嵌 n-input 完整透明覆写(与 ImageWorkspace / VideoWorkspace 100% 一致) */
.lm-audio-studio__input {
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
.lm-audio-studio__input :deep(.n-input__border),
.lm-audio-studio__input :deep(.n-input__state-border) {
  display: none;
}
.lm-audio-studio__input :deep(textarea) {
  resize: none;
}

.lm-audio-studio__composer-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
  padding-top: 0.4rem;
  border-top: 1px solid var(--c-line);
}
.lm-audio-studio__composer-left {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
}
.lm-audio-studio__composer-actions {
  display: flex;
  align-items: center;
  gap: 1rem;
}
.lm-audio-studio__char-count,
.lm-audio-studio__shortcut {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  color: var(--c-tertiary);
  user-select: none;
}
.lm-audio-studio__action-wrap {
  display: inline-flex;
}
.lm-audio-studio__action-btn--disabled {
  opacity: 0.5;
  cursor: not-allowed;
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
  .lm-audio-studio__dual-inputs {
    grid-template-columns: 1fr;
    gap: 0.8rem;
  }
  .lm-audio-studio__dual-field--split {
    padding-top: 0.8rem;
    padding-left: 0;
    border-top: 1px solid var(--c-line);
    border-left: none;
  }
}

@keyframes lm-audio-spin {
  to {
    transform: rotate(360deg);
  }
}
@keyframes lm-audio-pulse {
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
