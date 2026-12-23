<script setup lang="ts">
import { message, useConfirm } from '@repo/hooks'
import {
  AlertCircleOutline,
  ArrowUndoOutline,
  ChevronDown,
  ChevronDownOutline,
  ChevronUpOutline,
  CloseOutline,
  CloudUploadOutline,
  CodeSlashOutline,
  CopyOutline,
  DocumentTextOutline,
  DownloadOutline,
  FlaskOutline,
  InformationCircleOutline,
  MicOutline,
  MusicalNotesOutline,
  RefreshOutline,
  StopOutline,
  TrashBinOutline,
  TrashOutline,
} from '@vicons/ionicons5'
import { NButton, NIcon, NInput, NModal, NScrollbar, NSlider, NSwitch, NTooltip } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { copyToClipboard } from '../../../utils/clipboard'
import LmSelect from '../../form/LmSelect.vue'
import AudioEmptyHero from './AudioEmptyHero.vue'
import AudioPlayerBar from './AudioPlayerBar.vue'
import AudioUploadSlot from './AudioUploadSlot.vue'
import {
  AUDIO_TRUNCATED_WARNING,
  parseOptionalMaxNewTokens,
  parseOptionalSeed,
  TTS_ALL_FORMATS,
  TTS_SAMPLE_RATE_OPTIONS,
  TTS_STREAM_FORMATS,
  validateRefAudioUrl,
} from './tts-payload'
import {
  PLAYGROUND_AUDIO_LANGUAGES,
  PLAYGROUND_TTS_PRESETS,
  PLAYGROUND_VOICE_DESIGN_PRESETS,
  PLAYGROUND_VOICE_DESIGN_TRAITS,
} from '../presets'
import { buildAudioCodeSnapshot } from '../shared/code-snippets'
import JsonInspectorDrawer from '../shared/JsonInspectorDrawer.vue'
import { triggerMediaDownload } from '../shared/media-utils'
import { MODEL_HEALTH_META, renderModelOptionLabel } from '../shared/model-option'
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
  type PlaygroundTtsRefAudioSource,
  type PlaygroundTtsStreamFormat,
  type PlaygroundTtsSynthesisMode,
  type PlaygroundTtsRecord,
  type PlaygroundVoiceCloneRecord,
} from '../types'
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
  playbackStopSeq,
  uploadedVoices,
  voicesLoading,
  voicesLoaded,
  voicesError,
  voiceCapabilities,
  canRefreshVoices,
  voiceOptions,
  pendingVoiceId,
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
  retryAsrRecord,
  clearAsrRecords,

  ttsParams,
  ttsInput,
  ttsRecords,
  setTtsRefAudioSource,
  setTtsRefAudioFile,
  clearTtsRefAudioFile,
  setTtsStreamFormat,
  setTtsResponseFormat,
  appendVoiceDesignTrait,
  runTts,
  cancelTts,
  removeTtsRecord,
  reuseTtsRecord,
  rerunTtsRecord,
  retryTtsRecord,
  clearTtsRecords,
  toggleTtsLivePlay,
  toggleTtsLiveMute,
  handoffTtsLiveToFile,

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
  retryVoiceCloneRecord,
  clearVoiceCloneRecords,
} = useAudioPlayground({
  sender: props.sender,
  onError: (msg) => message.error(msg),
  onInfo: (msg) => message.info(msg),
  subModeStorageKey: props.subModeStorageKey,
})

watch(activeCount, (count) => emit('running-change', count), { immediate: true })

// ===== 语音子能力元数据 =====
type AudioModelCategory = 'STT' | 'TTS'

interface AudioSubModeMeta {
  value: PlaygroundAudioSubMode
  label: string
  /** 底层模型类别标识(用于子页签内联微标与左栏「推理模型」联动展示)。 */
  modelCategory: AudioModelCategory
  shortDesc: string
  emptyTitle: string
  noModelTitle: string
  noModelPlaceholder: string
}

const SUB_MODE_LIST: AudioSubModeMeta[] = [
  {
    value: 'asr',
    label: '语音识别',
    modelCategory: 'STT',
    shortDesc: '上传音频文件或麦克风录音，高精度转写文本与分段时间轴。',
    emptyTitle: '调试台已就绪，上传音频或录音开始识别',
    noModelTitle: '暂无已发布的语音识别 (STT) 模型',
    noModelPlaceholder: '暂无可用语音识别模型',
  },
  {
    value: 'tts',
    label: '语音合成',
    modelCategory: 'TTS',
    shortDesc: '输入任意文本，支持音色 ID、参考音频与文字描述三种方式合成并流式试听。',
    emptyTitle: '调试台已就绪，输入文本即可合成试听',
    noModelTitle: '暂无已发布的语音合成 (TTS) 模型',
    noModelPlaceholder: '暂无可用语音合成模型',
  },
  {
    value: 'voice-clone',
    label: '音色上传',
    modelCategory: 'TTS',
    shortDesc: '上传或录制 3~15 秒清晰人声样本，注册可复用的自定义音色 ID。',
    emptyTitle: '调试台已就绪，在左侧提供参考人声即可上传音色',
    noModelTitle: '暂无已发布的音色上传 / TTS 模型',
    noModelPlaceholder: '暂无可用音色上传模型',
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
    return voiceCloneParams.model
  },
  set: (value) => {
    if (subMode.value === 'asr') asrParams.model = value
    else if (subMode.value === 'tts') ttsParams.model = value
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

const SPEED_PRESETS = [0.75, 1, 1.25, 1.5] as const
const ASR_TASK_OPTIONS: { label: string; value: PlaygroundAsrTask }[] = [
  { label: '转写', value: 'transcribe' },
  { label: '翻译为英文', value: 'translate' },
]
const TTS_SYNTHESIS_MODE_OPTIONS: {
  label: string
  value: PlaygroundTtsSynthesisMode
}[] = [
  { label: '文字描述', value: 'voice-design' },
  { label: '参考音频', value: 'base' },
  { label: '音色 ID', value: 'custom-voice' },
]
const TTS_REF_AUDIO_SOURCE_OPTIONS: {
  label: string
  value: PlaygroundTtsRefAudioSource
}[] = [
  { label: '本地文件', value: 'local' },
  { label: '音频链接', value: 'url' },
]
const TTS_STREAM_FORMAT_OPTIONS: { label: string; value: PlaygroundTtsStreamFormat }[] = [
  { label: '整包', value: 'none' },
  { label: '音频流', value: 'audio' },
  { label: 'SSE', value: 'sse' },
]
const TTS_SAMPLE_RATE_SELECT_OPTIONS = TTS_SAMPLE_RATE_OPTIONS.map((value) => ({
  label: `${value} Hz`,
  value,
}))
const ttsFormatOptions = computed<readonly PlaygroundAudioOutputFormat[]>(() =>
  ttsParams.streamFormat === 'none' ? TTS_ALL_FORMATS : TTS_STREAM_FORMATS,
)

const refAudioUrlIssue = computed<string>(() => {
  if (ttsParams.refAudioSource !== 'url') return ''
  const raw = ttsParams.refAudioUrl.trim()
  if (!raw) return ''
  const result = validateRefAudioUrl(raw)
  return result.ok ? '' : result.reason
})

/** 文字描述快捷声线标签默认折叠，保持左侧参数栏简洁有序。 */
const traitsExpanded = ref(false)
const totalTraitCount = PLAYGROUND_VOICE_DESIGN_TRAITS.reduce(
  (sum, group) => sum + group.items.length,
  0,
)
const advancedExpanded = ref(false)

interface TtsPresetDisplay {
  title: string
  input: string
  instructions?: string
  description?: string
}

const activeTtsPresets = computed<TtsPresetDisplay[]>(() => {
  if (ttsParams.synthesisMode === 'voice-design') {
    return PLAYGROUND_VOICE_DESIGN_PRESETS.map((preset) => ({
      title: preset.title,
      input: preset.input,
      description: preset.voiceDescription,
    }))
  }
  return PLAYGROUND_TTS_PRESETS.map((preset) => ({
    title: preset.title,
    input: preset.input,
    ...(preset.instructions ? { instructions: preset.instructions } : {}),
  }))
})

function ttsSynthesisModeLabel(mode: PlaygroundTtsSynthesisMode): string {
  if (mode === 'voice-design') return '文字描述'
  if (mode === 'base') return '参考音频'
  return '音色 ID'
}

/** 当前子能力记录条数与状态文案(供右侧统一 Header 复用)。 */
const currentRecordCount = computed(() => {
  if (subMode.value === 'asr') return asrRecords.value.length
  if (subMode.value === 'tts') return ttsRecords.value.length
  return voiceCloneRecords.value.length
})

const currentRunningLabel = computed(() => {
  const count = runningCountFor(subMode.value)
  if (count <= 0) return ''
  if (subMode.value === 'asr') return `${count} 项识别中`
  if (subMode.value === 'tts') return `${count} 项合成中`
  if (subMode.value === 'voice-clone') return `${count} 项上传中`
  return ''
})

const hasHeaderActions = computed(() => {
  return currentRecordCount.value > 0 || currentRunningLabel.value !== ''
})

function clearCurrentRecords() {
  if (subMode.value === 'asr') clearAsrRecords()
  else if (subMode.value === 'tts') clearTtsRecords()
  else clearVoiceCloneRecords()
}

// ===== 子能力运行中计数(用于右侧顶栏轻切签呼吸点) =====
function runningCountFor(mode: PlaygroundAudioSubMode): number {
  if (mode === 'asr') return asrRecords.value.filter((r) => r.status === 'running').length
  if (mode === 'tts') return ttsRecords.value.filter((r) => r.status === 'running').length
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
    if (ttsParams.synthesisMode === 'custom-voice') {
      if (voicesLoading.value) return '音色列表加载中，请稍候'
      if (!ttsParams.voice.trim()) return '请选择或输入发音音色'
    } else if (ttsParams.synthesisMode === 'voice-design') {
      if (!ttsParams.voiceDesignInstructions.trim()) return '请输入音色描述'
    } else if (ttsParams.synthesisMode === 'base') {
      if (ttsParams.refAudioSource === 'local') {
        if (!ttsParams.refAudioLocalUrl) return '请先上传参考音频文件'
      } else {
        const raw = ttsParams.refAudioUrl.trim()
        if (!raw) return '请输入参考音频链接'
        const result = validateRefAudioUrl(raw)
        if (!result.ok) return `参考音频链接无效：${result.reason}`
      }
    }
    if (!ttsInput.value.trim()) return '请输入需要合成的文本内容'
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
  else void runVoiceClone()
}

function handleEnterSubmit(event: KeyboardEvent) {
  if (!hasSubModeModels.value) return
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    handlePrimaryAction()
  }
}

function handleReset() {
  resetCurrentParams()
  message.success('调试参数已重置')
}

// ===== TTS 音色列表管理 =====
const showCustomVoices = ref(false)
const VOICE_LIST_PLACEHOLDER_BASE_URL = 'https://your-gateway/v1'

function hasValidVoiceListBaseUrl(): boolean {
  const base = (props.codeBaseUrl ?? '').trim()
  return Boolean(base) && base !== VOICE_LIST_PLACEHOLDER_BASE_URL
}

async function handleRefreshVoices() {
  if (!canRefreshVoices.value) return
  if (props.apiKeyMissingReason) {
    emit('api-key-invalid')
    message.warning(props.apiKeyMissingReason)
    return
  }
  if (!hasValidVoiceListBaseUrl()) {
    message.warning('数据面接入地址未加载，请稍后重试')
    return
  }
  const model = ttsParams.model.trim()
  if (!model) {
    message.warning('请先选择推理模型')
    return
  }
  const ok = await loadVoices(model)
  if (!ok) {
    message.error(
      voicesError.value ? `音色列表加载失败：${voicesError.value}` : '音色列表加载失败，请稍后重试',
    )
  }
}

async function handleDeleteVoice(voice: { label: string; value: string }) {
  const sharedHint = voiceCapabilities.value.sharedPlatformKey
    ? '该音色由管理端共享，删除后其他管理员也将无法使用。'
    : ''
  try {
    await useConfirm({
      title: '删除音色',
      content: `确定删除自定义音色「${voice.label}」（${voice.value}）吗？删除后不可恢复。${sharedHint}`,
      confirmText: '删除',
      cancelText: '取消',
    })
  } catch {
    return
  }
  const ok = await deleteVoice(voice.value)
  if (ok) message.success(`已删除音色 ${voice.value}`)
}

let previousVoiceContext = {
  model: ttsParams.model,
  apiKey: props.apiKey ?? null,
  codeBaseUrl: props.codeBaseUrl ?? '',
}

watch(
  () =>
    [
      subMode.value,
      ttsParams.synthesisMode,
      ttsParams.model,
      props.apiKey,
      props.codeBaseUrl,
      props.apiKeyMissingReason,
    ] as const,
  ([mode, synthesisMode, model, apiKey, codeBaseUrl, apiKeyMissingReason]) => {
    const contextChanged =
      model !== previousVoiceContext.model ||
      (apiKey ?? null) !== previousVoiceContext.apiKey ||
      (codeBaseUrl ?? '') !== previousVoiceContext.codeBaseUrl
    previousVoiceContext = {
      model,
      apiKey: apiKey ?? null,
      codeBaseUrl: codeBaseUrl ?? '',
    }
    if (contextChanged && !pendingVoiceId.value) {
      resetVoices()
    }
    if (mode !== 'tts') return
    if (synthesisMode !== 'custom-voice') return
    if (!canRefreshVoices.value) return
    if (apiKeyMissingReason) return
    if (pendingVoiceId.value) return
    const trimmed = typeof model === 'string' ? model.trim() : ''
    if (!trimmed) return
    const baseUrl = (codeBaseUrl ?? '').trim()
    if (!baseUrl || baseUrl === VOICE_LIST_PLACEHOLDER_BASE_URL) return
    void loadVoices(trimmed)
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

// ===== 冒烟测试用例填入(只填文本与适用的描述/风格,绝不覆盖音色) =====
let ttsPresetCursor = 0

function applyTtsPreset(preset: TtsPresetDisplay) {
  if (!hasSubModeModels.value) return
  ttsInput.value = preset.input
  if (ttsParams.synthesisMode === 'voice-design') {
    if (preset.description) ttsParams.voiceDesignInstructions = preset.description
  } else if (ttsParams.synthesisMode === 'custom-voice') {
    if (preset.instructions) ttsParams.instructions = preset.instructions
  }
  message.success(`已填入「${preset.title}」测试用例`)
}

function fillNextTtsPreset() {
  if (!hasSubModeModels.value) return
  const list = activeTtsPresets.value
  if (list.length === 0) return
  const preset = list[ttsPresetCursor % list.length]
  ttsPresetCursor += 1
  applyTtsPreset(preset)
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
  const ext =
    record.responseFormat === 'srt' ? 'srt' : record.responseFormat === 'vtt' ? 'vtt' : 'txt'
  const blob = new Blob([record.text], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  triggerMediaDownload(url, `llmpod-asr-${record.id}.${ext}`)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function handleDownloadAudio(url: string, name: string, ext: string) {
  if (!url) return
  triggerMediaDownload(url, `llmpod-${name}.${ext}`)
}

function handleDownloadTts(record: PlaygroundTtsRecord) {
  const url = record.downloadUrl || record.audioUrl
  if (!url) return
  const ext = record.downloadMime === 'audio/pcm' ? 'pcm' : record.responseFormat
  handleDownloadAudio(url, `tts-${record.id}`, ext)
}

function handleUseVoiceInTts(voiceId: string, model?: string) {
  manualSubModeSwitched.value = true
  useVoiceInTts(voiceId, model)
  message.success(`已将音色 ${voiceId} 填入语音合成`)
}

function handleReuseAsr(record: PlaygroundAsrRecord) {
  reuseAsrRecord(record)
  message.success('已回填该次语音识别参数')
}

function handleReuseTts(record: PlaygroundTtsRecord) {
  reuseTtsRecord(record)
  message.success('已回填该次语音合成参数')
}

function handleRerunTts(record: PlaygroundTtsRecord) {
  if (props.apiKeyMissingReason) {
    emit('api-key-invalid')
    message.warning(props.apiKeyMissingReason)
    return
  }
  if (!hasSubModeModels.value) return
  void rerunTtsRecord(record)
  message.success('已复用参数并重新发起语音合成')
}

function handleRetryTts(record: PlaygroundTtsRecord) {
  if (props.apiKeyMissingReason) {
    emit('api-key-invalid')
    message.warning(props.apiKeyMissingReason)
    return
  }
  if (!hasSubModeModels.value) return
  void retryTtsRecord(record)
}

function handleRetryAsr(record: PlaygroundAsrRecord) {
  if (props.apiKeyMissingReason) {
    emit('api-key-invalid')
    message.warning(props.apiKeyMissingReason)
    return
  }
  if (!hasSubModeModels.value) return
  void retryAsrRecord(record)
}

function handleRetryClone(record: PlaygroundVoiceCloneRecord) {
  if (props.apiKeyMissingReason) {
    emit('api-key-invalid')
    message.warning(props.apiKeyMissingReason)
    return
  }
  if (!hasSubModeModels.value) return
  void retryVoiceCloneRecord(record)
}

function handleReuseClone(record: PlaygroundVoiceCloneRecord) {
  reuseVoiceCloneRecord(record)
  message.success('已回填音色上传参数')
}

function formatRecordTime(timestamp?: number): string {
  if (!timestamp) return ''
  const date = new Date(timestamp)
  if (Number.isNaN(date.getTime())) return ''
  const hours = String(date.getHours()).padStart(2, '0')
  const minutes = String(date.getMinutes()).padStart(2, '0')
  const seconds = String(date.getSeconds()).padStart(2, '0')
  return `${hours}:${minutes}:${seconds}`
}

function ttsStreamFormatLabel(format: PlaygroundTtsStreamFormat): string {
  if (format === 'sse') return 'SSE 流式'
  if (format === 'audio') return '音频流'
  return '整包'
}

function ttsSourceSummary(record: PlaygroundTtsRecord): string {
  if (record.synthesisMode === 'custom-voice') return record.voice || '上游默认'
  if (record.synthesisMode === 'base') {
    return record.refAudioSource === 'local'
      ? record.refAudioLocalName || '本地文件'
      : '音频链接'
  }
  return '文字描述'
}

function handleTtsSeekLive(record: PlaygroundTtsRecord, time: number) {
  handoffTtsLiveToFile(record.id)
  record.liveCurrentTime = time
}

function isPayloadTooLarge(record: PlaygroundTtsRecord): boolean {
  if (record.errorDetail?.status === 413) return true
  return (record.error || '').includes('413')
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

// ===== 语音调试结果详情弹窗(参数 / 文本 / 遥测 / JSON 统一收纳) =====
type AudioDetailItem =
  | { kind: 'tts'; record: PlaygroundTtsRecord }
  | { kind: 'asr'; record: PlaygroundAsrRecord }
  | { kind: 'voice-clone'; record: PlaygroundVoiceCloneRecord }

const detailVisible = ref(false)
const detailItem = ref<AudioDetailItem | null>(null)

const detailModalTitle = computed(() => {
  if (!detailItem.value) return '调试结果详情'
  if (detailItem.value.kind === 'tts') return '语音合成详情'
  if (detailItem.value.kind === 'asr') return '语音识别详情'
  return '音色上传详情'
})

function openAudioDetail(item: AudioDetailItem) {
  detailItem.value = item
  detailVisible.value = true
}

function openDetailJson(item: AudioDetailItem) {
  if (item.kind === 'tts') {
    openJsonInspector(
      item.record.status === 'error' ? '失败错误 JSON 详情' : '语音合成完整 JSON 响应',
      item.record.requestId || `TTS #${item.record.id}`,
      item.record.rawResponse,
    )
    return
  }
  if (item.kind === 'asr') {
    openJsonInspector(
      item.record.status === 'error' ? '失败错误 JSON 详情' : '语音识别完整 JSON 响应',
      item.record.requestId || `ASR #${item.record.id}`,
      item.record.rawResponse,
    )
    return
  }
  openJsonInspector(
    item.record.status === 'error' ? '失败错误 JSON 详情' : '音色上传完整 JSON 响应',
    item.record.requestId || `Clone #${item.record.id}`,
    item.record.rawResponse,
  )
}

watch(detailVisible, (visible) => {
  if (!visible) jsonDrawerVisible.value = false
})

function getCodeSnapshot(): PlaygroundCodeSnapshot {
  return buildAudioCodeSnapshot(
    {
      subMode: subMode.value,
      asr: { ...asrParams },
      asrFileName: asrFileName.value,
      tts: { ...ttsParams },
      ttsInput: ttsInput.value,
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
        <!-- 通用：当前子能力推理模型 -->
          <div class="lm-playground__field">
            <div class="lm-playground__label-row">
              <span class="lm-playground__label lm-playground__label--required">推理模型</span>
              <span
                class="lm-audio-studio__model-badge"
                :class="`lm-audio-studio__model-badge--${currentSubMeta.modelCategory.toLowerCase()}`"
              >
                {{ currentSubMeta.modelCategory }} 模型
              </span>
            </div>
            <LmSelect
              v-model:value="currentModel"
              :options="subModeModels"
              class="lm-audio-studio__model-select"
              :render-label="renderModelOptionLabel"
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
              <div class="lm-audio-studio__mini-seg">
                <button
                  v-for="opt in ASR_TASK_OPTIONS"
                  :key="opt.value"
                  type="button"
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
              />
            </div>

            <div class="lm-playground__field">
              <span class="lm-playground__label">输出格式</span>
              <LmSelect
                v-model:value="asrParams.responseFormat"
                :options="ASR_FORMAT_OPTIONS"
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
              />
            </div>

            <div class="lm-playground__field lm-audio-studio__switch-row">
              <span class="lm-playground__label">流式输出 (stream)</span>
              <n-switch
                v-model:value="asrParams.stream"
                size="small"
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
                :autosize="{ minRows: 2, maxRows: 4 }"
                placeholder="输入专有名词、术语或标点风格提示，提高识别准确度..."
              />
            </div>
          </template>

          <!-- 2. 语音合成参数 -->
          <template v-else-if="subMode === 'tts'">
            <div class="lm-playground__field">
              <span class="lm-playground__label">合成方式</span>
              <div class="lm-audio-studio__mini-seg">
                <button
                  v-for="opt in TTS_SYNTHESIS_MODE_OPTIONS"
                  :key="opt.value"
                  type="button"
                  class="lm-audio-studio__mini-btn"
                  :data-synthesis-mode="opt.value"
                  :class="{
                    'lm-audio-studio__mini-btn--active':
                      ttsParams.synthesisMode === opt.value,
                  }"
                  @click="ttsParams.synthesisMode = opt.value"
                >
                  {{ opt.label }}
                </button>
              </div>
            </div>

            <!-- 文字描述 -->
            <template v-if="ttsParams.synthesisMode === 'voice-design'">
              <div class="lm-playground__field">
                <span class="lm-playground__label lm-playground__label--required">音色描述</span>
                <n-input
                  v-model:value="ttsParams.voiceDesignInstructions"
                  type="textarea"
                  class="lm-audio-studio__voice-design-input"
                  :autosize="{ minRows: 2, maxRows: 5 }"
                  placeholder="描述性别、年龄、音质与情绪，如「30岁知性女声，温暖通透」..."
                />
              </div>

              <div class="lm-audio-studio__collapse-block">
                <button
                  type="button"
                  class="lm-audio-studio__collapse-trigger"
                  :aria-expanded="traitsExpanded"
                  @click="traitsExpanded = !traitsExpanded"
                >
                  <n-icon
                    :component="ChevronDown"
                    class="lm-audio-studio__collapse-arrow"
                    :class="{ 'lm-audio-studio__collapse-arrow--collapsed': !traitsExpanded }"
                  />
                  <span>{{ traitsExpanded ? '收起' : `快捷声线标签（${totalTraitCount}）` }}</span>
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
                        class="lm-audio-studio__chip-btn"
                        :class="{
                          'lm-audio-studio__chip-btn--active':
                            ttsParams.voiceDesignInstructions.includes(trait),
                        }"
                        @click="appendVoiceDesignTrait(trait)"
                      >
                        + {{ trait }}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            </template>

            <!-- 参考音频 -->
            <template v-else-if="ttsParams.synthesisMode === 'base'">
              <div class="lm-playground__field">
                <span class="lm-playground__label lm-playground__label--required">参考音频</span>
                <div class="lm-audio-studio__mini-seg">
                  <button
                    v-for="opt in TTS_REF_AUDIO_SOURCE_OPTIONS"
                    :key="opt.value"
                    type="button"
                    class="lm-audio-studio__mini-btn"
                    :data-ref-source="opt.value"
                    :class="{
                      'lm-audio-studio__mini-btn--active':
                        ttsParams.refAudioSource === opt.value,
                    }"
                    @click="setTtsRefAudioSource(opt.value)"
                  >
                    {{ opt.label }}
                  </button>
                </div>
                <AudioUploadSlot
                  v-if="ttsParams.refAudioSource === 'local'"
                  :audio-url="ttsParams.refAudioLocalUrl"
                  :file-name="ttsParams.refAudioLocalName"
                  title="上传参考音频"
                  subtitle="点击或拖拽音频文件（≤ 32MB）"
                  :allow-record="false"
                  @select="setTtsRefAudioFile"
                  @clear="clearTtsRefAudioFile"
                />
                <template v-else>
                  <n-input
                    v-model:value="ttsParams.refAudioUrl"
                    class="lm-audio-studio__url-input"
                    :status="refAudioUrlIssue ? 'error' : undefined"
                    placeholder="https://example.com/reference.wav"
                    clearable
                  />
                  <span class="lm-audio-studio__inline-note">
                    链接须能从推理节点访问，避免包含凭据
                  </span>
                  <span v-if="refAudioUrlIssue" class="lm-audio-studio__field-error">
                    {{ refAudioUrlIssue }}
                  </span>
                </template>
              </div>

              <div class="lm-playground__field">
                <span class="lm-playground__label">样本原文（可选）</span>
                <n-input
                  v-model:value="ttsParams.refText"
                  type="textarea"
                  class="lm-audio-studio__ref-text"
                  :autosize="{ minRows: 2, maxRows: 4 }"
                  placeholder="可选：填写参考音频实际朗读的原文；留空时启用 x_vector_only_mode"
                />
              </div>
            </template>

            <!-- 音色 ID -->
            <template v-else>
              <div class="lm-playground__field">
                <div class="lm-playground__label-row">
                  <span class="lm-playground__label lm-playground__label--required lm-audio-studio__voice-label">
                    发音音色
                  </span>
                  <div class="lm-audio-studio__voice-head-ops">
                    <n-button
                      quaternary
                      size="tiny"
                      title="刷新音色列表"
                      :loading="voicesLoading"
                      :disabled="!canRefreshVoices || voicesLoading"
                      @click="handleRefreshVoices"
                    >
                      <template #icon>
                        <n-icon :component="RefreshOutline" />
                      </template>
                    </n-button>
                    <n-button
                      quaternary
                      size="tiny"
                      class="lm-audio-studio__voice-panel-toggle"
                      @click="showCustomVoices = !showCustomVoices"
                    >
                      <template #icon>
                        <n-icon
                          :component="showCustomVoices ? ChevronUpOutline : ChevronDownOutline"
                        />
                      </template>
                      自定义音色（{{ uploadedVoices.length }}）
                    </n-button>
                  </div>
                </div>
                <LmSelect
                  :value="ttsParams.voice || null"
                  :options="voiceSelectOptions"
                  class="lm-audio-studio__voice-select"
                  filterable
                  tag
                  clearable
                  :disabled="voicesLoading"
                  placeholder="选择模型音色，或直接输入音色名称/ID"
                  @update:value="(value: string | null) => (ttsParams.voice = value ?? '')"
                />
                <div v-if="voicesError" class="lm-audio-studio__voice-fail-state">
                  <n-icon :component="AlertCircleOutline" />
                  <span>
                    音色列表加载失败：{{ voicesError }}。请点击刷新重试，或直接手动输入音色名称/ID。
                  </span>
                </div>
                <div
                  v-else-if="voicesLoaded && !voicesLoading && voiceOptions.length === 0"
                  class="lm-audio-studio__voice-empty-state"
                >
                  <span>当前模型暂无可用音色，可在上方手动输入音色名称/ID。</span>
                  <div class="lm-audio-studio__voice-empty-actions">
                    <n-button size="tiny" quaternary @click="ttsParams.synthesisMode = 'base'">
                      改用参考音频
                    </n-button>
                    <n-button size="tiny" quaternary @click="selectSubMode('voice-clone')">
                      前往音色上传
                    </n-button>
                  </div>
                </div>
                <div v-if="showCustomVoices" class="lm-audio-studio__voice-panel">
                  <div v-if="uploadedVoices.length === 0" class="lm-audio-studio__voice-empty">
                    当前模型暂无已上传的自定义音色
                  </div>
                  <div
                    v-for="voice in uploadedVoices"
                    :key="voice.id"
                    class="lm-audio-studio__voice-row"
                    :class="{ 'lm-audio-studio__voice-row--active': ttsParams.voice === voice.id }"
                  >
                    <button
                      type="button"
                      class="lm-audio-studio__voice-pick"
                      @click="ttsParams.voice = voice.id"
                    >
                      <span class="lm-audio-studio__voice-name">{{ voice.name }}</span>
                      <code class="lm-audio-studio__voice-id">{{ voice.id }}</code>
                    </button>
                    <div class="lm-audio-studio__voice-ops">
                      <n-button
                        quaternary
                        size="tiny"
                        title="复制音色 ID"
                        @click="handleCopyText(voice.id, 'Voice ID')"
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
                        @click="handleDeleteVoice({ label: voice.name, value: voice.id })"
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
                <span class="lm-playground__label">情感 / 风格指令</span>
                <n-input
                  v-model:value="ttsParams.instructions"
                  type="textarea"
                  class="lm-audio-studio__instructions-input"
                  :autosize="{ minRows: 2, maxRows: 4 }"
                  placeholder="可选：描述语气、情绪或停顿节奏，如「温柔缓慢，带一点笑意」"
                />
              </div>
            </template>

            <!-- 输出与高级设置(三种合成方式共用) -->
            <div class="lm-playground__group-title">输出与高级设置</div>

            <div class="lm-playground__field">
              <span class="lm-playground__label">传输方式</span>
              <div class="lm-audio-studio__mini-seg">
                <button
                  v-for="opt in TTS_STREAM_FORMAT_OPTIONS"
                  :key="opt.value"
                  type="button"
                  class="lm-audio-studio__mini-btn"
                  :data-stream-format="opt.value"
                  :class="{
                    'lm-audio-studio__mini-btn--active':
                      ttsParams.streamFormat === opt.value,
                  }"
                  @click="setTtsStreamFormat(opt.value)"
                >
                  {{ opt.label }}
                </button>
              </div>
            </div>

            <div class="lm-playground__field">
              <span class="lm-playground__label">输出格式</span>
              <div class="lm-audio-studio__format-grid">
                <button
                  v-for="fmt in ttsFormatOptions"
                  :key="fmt"
                  type="button"
                  class="lm-audio-studio__mini-btn lm-audio-studio__format-btn"
                  :data-format="fmt"
                  :class="{
                    'lm-audio-studio__mini-btn--active':
                      ttsParams.responseFormat === fmt,
                  }"
                  @click="setTtsResponseFormat(fmt)"
                >
                  {{ fmt.toUpperCase() }}
                </button>
              </div>
            </div>

            <div
              v-if="ttsParams.streamFormat === 'none'"
              class="lm-playground__field lm-audio-studio__speed-field"
            >
              <div class="lm-playground__label-row">
                <span class="lm-playground__label">语速 Speed</span>
                <span class="lm-playground__value">{{ ttsParams.speed.toFixed(2) }}x</span>
              </div>
              <n-slider
                v-model:value="ttsParams.speed"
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
                  class="lm-audio-studio__chip-btn"
                  :class="{ 'lm-audio-studio__chip-btn--active': ttsParams.speed === preset }"
                  @click="ttsParams.speed = preset"
                >
                  {{ preset }}x
                </button>
              </div>
            </div>

            <div class="lm-playground__field">
              <span class="lm-playground__label">采样率</span>
              <LmSelect
                :value="ttsParams.sampleRate"
                :options="TTS_SAMPLE_RATE_SELECT_OPTIONS"
                clearable
                placeholder="默认（不传）"
                class="lm-audio-studio__sample-rate-select"
                @update:value="
                  (value: number | null) =>
                    (ttsParams.sampleRate = value === 8000 || value === 24000 ? value : null)
                "
              />
            </div>

            <div class="lm-audio-studio__collapse-block">
              <button
                type="button"
                class="lm-audio-studio__collapse-trigger lm-audio-studio__advanced-trigger"
                :aria-expanded="advancedExpanded"
                @click="advancedExpanded = !advancedExpanded"
              >
                <n-icon
                  :component="ChevronDown"
                  class="lm-audio-studio__collapse-arrow"
                  :class="{ 'lm-audio-studio__collapse-arrow--collapsed': !advancedExpanded }"
                />
                <span>{{ advancedExpanded ? '收起' : '高级设置' }}</span>
              </button>
              <div v-if="advancedExpanded" class="lm-audio-studio__collapse-body">
                <div class="lm-playground__field">
                  <span class="lm-playground__label">随机种子 seed</span>
                  <n-input
                    v-model:value="ttsParams.seed"
                    class="lm-audio-studio__seed-input"
                    placeholder="整数，支持 0；留空不传"
                    clearable
                  />
                </div>
                <div class="lm-playground__field">
                  <span class="lm-playground__label">最大生成长度 max_new_tokens</span>
                  <n-input
                    v-model:value="ttsParams.maxNewTokens"
                    class="lm-audio-studio__max-new-tokens-input"
                    placeholder="正整数，留空不传"
                    clearable
                  />
                </div>
              </div>
            </div>
          </template>

          <!-- 3. 音色上传参数 -->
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
                title="上传或录制参考人声样本"
                subtitle="3~15 秒清晰无背景音人声，支持现场录制"
                @select="setCloneReferenceFile"
                @clear="clearCloneReference"
                @toggle-record="toggleCloneRecording"
              />
            </div>

            <div class="lm-playground__field">
              <span class="lm-playground__label">音色名称</span>
              <n-input
                v-model:value="voiceCloneParams.voiceName"
                placeholder="可选，留空自动生成 clone-xxx"
                clearable
              />
              <span class="lm-audio-studio__inline-note">
                音色名称同一 Key 下唯一，自动转小写
              </span>
            </div>
          </template>

      </div>
    </aside>

    <!-- 右侧：统一纯白主调试画布区(4rem 顶栏原位融合 3 项极简纯文字切签) -->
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
            <span class="lm-audio-studio__subtab-text">{{ item.label }}</span>
            <span
              class="lm-audio-studio__subtab-tag"
              :class="[
                `lm-audio-studio__subtab-tag--${item.modelCategory.toLowerCase()}`,
                { 'lm-audio-studio__subtab-tag--active': subMode === item.value },
              ]"
            >
              {{ item.modelCategory }}
            </span>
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
            <div
              v-for="(record, recordIdx) in asrRecords"
              :key="record.id"
              class="lm-audio-record"
            >
              <div v-if="asrRecords.length > 1" class="lm-audio-record__timeline">
                <span class="lm-audio-record__timeline-line" />
                <span class="lm-audio-record__timeline-label">
                  <template v-if="recordIdx === 0">最新</template>
                  <template v-if="recordIdx === 0 && formatRecordTime(record.createdAt)"> · </template>
                  {{ formatRecordTime(record.createdAt) || `#${asrRecords.length - recordIdx}` }}
                </span>
                <span class="lm-audio-record__timeline-line" />
              </div>

              <!-- 失败态:居中轻卡片,点击重试原地替换 -->
              <div v-if="record.status === 'error'" class="lm-audio-card__error-wrap">
                <div class="lm-audio-card__error-card">
                  <div class="lm-audio-card__error-emblem">
                    <n-icon :component="AlertCircleOutline" />
                  </div>
                  <div class="lm-audio-card__error-title">语音识别失败</div>
                  <p class="lm-audio-card__error-msg">{{ record.error || '语音识别失败' }}</p>
                  <div v-if="errorTagsOf(record.errorDetail).length" class="lm-audio-card__error-tags">
                    <span
                      v-for="tag in errorTagsOf(record.errorDetail)"
                      :key="tag"
                      class="lm-audio-card__error-tag"
                    >
                      {{ tag }}
                    </span>
                  </div>
                  <div class="lm-audio-card__error-actions">
                    <n-button
                      size="small"
                      type="primary"
                      secondary
                      :disabled="!hasSubModeModels"
                      @click="handleRetryAsr(record)"
                    >
                      <template #icon>
                        <n-icon :component="RefreshOutline" />
                      </template>
                      重试
                    </n-button>
                    <n-button
                      size="small"
                      quaternary
                      @click="
                        openJsonInspector(
                          '失败错误 JSON 详情',
                          record.requestId || `ASR #${record.id}`,
                          record.rawResponse,
                        )
                      "
                    >
                      <template #icon>
                        <n-icon :component="CodeSlashOutline" />
                      </template>
                      JSON
                    </n-button>
                    <n-button
                      size="small"
                      quaternary
                      title="移除失败记录"
                      @click="removeAsrRecord(record.id)"
                    >
                      <template #icon>
                        <n-icon :component="TrashOutline" />
                      </template>
                      移除
                    </n-button>
                  </div>
                </div>
              </div>

              <!-- 正常/识别中态:精简聚焦音频与转写文本,参数与遥测收进详情 -->
              <article v-else class="lm-audio-card">
                <div class="lm-audio-card__head">
                  <div class="lm-audio-card__title" :title="record.fileName">
                    {{ record.fileName }}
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
                        size="tiny"
                        quaternary
                        title="查看参数与遥测详情"
                        aria-label="查看详情"
                        @click="openAudioDetail({ kind: 'asr', record })"
                      >
                        <template #icon>
                          <n-icon :component="InformationCircleOutline" />
                        </template>
                        详情
                      </n-button>
                      <n-button
                        v-if="record.text"
                        size="tiny"
                        quaternary
                        title="复制识别文本"
                        aria-label="复制识别文本"
                        @click="handleCopyText(record.text, '识别文本')"
                      >
                        <template #icon>
                          <n-icon :component="CopyOutline" />
                        </template>
                      </n-button>
                      <n-button
                        v-if="record.text"
                        size="tiny"
                        quaternary
                        title="导出文本/字幕"
                        aria-label="导出文本"
                        @click="handleExportAsrText(record)"
                      >
                        <template #icon>
                          <n-icon :component="DownloadOutline" />
                        </template>
                      </n-button>
                      <n-button
                        size="tiny"
                        quaternary
                        title="删除记录"
                        aria-label="删除记录"
                        @click="removeAsrRecord(record.id)"
                      >
                        <template #icon>
                          <n-icon :component="TrashOutline" />
                        </template>
                      </n-button>
                    </template>
                  </div>
                </div>

                <AudioPlayerBar
                  v-if="record.audioUrl"
                  :src="record.audioUrl"
                  :stop-token="playbackStopSeq"
                />

                <div v-if="record.status === 'running'" class="lm-audio-card__loading">
                  <span class="lm-audio-card__spinner" />
                  <span>
                    {{ record.stream ? '正在流式接收识别结果' : '正在识别音频内容' }}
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

                <div v-else-if="record.status === 'done'" class="lm-audio-card__transcript-wrap">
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
              </article>
            </div>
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
                    <AudioPlayerBar
                      :src="asrAudioUrl"
                      compact
                      :stop-token="playbackStopSeq"
                    />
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
            <div
              v-for="(record, recordIdx) in ttsRecords"
              :key="record.id"
              class="lm-audio-record"
            >
              <div v-if="ttsRecords.length > 1" class="lm-audio-record__timeline">
                <span class="lm-audio-record__timeline-line" />
                <span class="lm-audio-record__timeline-label">
                  <template v-if="recordIdx === 0">最新</template>
                  <template v-if="recordIdx === 0 && formatRecordTime(record.createdAt)"> · </template>
                  {{ formatRecordTime(record.createdAt) || `#${ttsRecords.length - recordIdx}` }}
                </span>
                <span class="lm-audio-record__timeline-line" />
              </div>

              <!-- 失败态:居中轻卡片,点击重试原地替换 -->
              <div v-if="record.status === 'error'" class="lm-audio-card__error-wrap">
                <div class="lm-audio-card__error-card">
                  <div class="lm-audio-card__error-emblem">
                    <n-icon :component="AlertCircleOutline" />
                  </div>
                  <div class="lm-audio-card__error-title">语音合成失败</div>
                  <p class="lm-audio-card__error-msg">{{ record.error || '语音合成失败' }}</p>
                  <p v-if="isPayloadTooLarge(record)" class="lm-audio-card__error-hint">
                    请求体过大（HTTP 413）：请压缩或裁剪参考音频/文本，或改用可访问的音频直链后重试。
                  </p>
                  <div v-if="errorTagsOf(record.errorDetail).length" class="lm-audio-card__error-tags">
                    <span
                      v-for="tag in errorTagsOf(record.errorDetail)"
                      :key="tag"
                      class="lm-audio-card__error-tag"
                    >
                      {{ tag }}
                    </span>
                  </div>
                  <div class="lm-audio-card__error-actions">
                    <n-button
                      size="small"
                      type="primary"
                      secondary
                      :disabled="!hasSubModeModels"
                      @click="handleRetryTts(record)"
                    >
                      <template #icon>
                        <n-icon :component="RefreshOutline" />
                      </template>
                      重试
                    </n-button>
                    <n-button
                      size="small"
                      quaternary
                      @click="
                        openJsonInspector(
                          '失败错误 JSON 详情',
                          record.requestId || `TTS #${record.id}`,
                          record.rawResponse,
                        )
                      "
                    >
                      <template #icon>
                        <n-icon :component="CodeSlashOutline" />
                      </template>
                      JSON
                    </n-button>
                    <n-button
                      size="small"
                      quaternary
                      title="移除失败记录"
                      @click="removeTtsRecord(record.id)"
                    >
                      <template #icon>
                        <n-icon :component="TrashOutline" />
                      </template>
                      移除
                    </n-button>
                  </div>
                </div>
              </div>

              <!-- 正常/合成中态:极简语音播放器卡片,参数与遥测收进详情弹窗 -->
              <article v-else class="lm-audio-card">
                <div class="lm-audio-card__head">
                  <p class="lm-audio-card__prompt" :title="record.input">{{ record.input }}</p>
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
                        size="tiny"
                        quaternary
                        title="查看参数与遥测详情"
                        aria-label="查看详情"
                        @click="openAudioDetail({ kind: 'tts', record })"
                      >
                        <template #icon>
                          <n-icon :component="InformationCircleOutline" />
                        </template>
                        详情
                      </n-button>
                      <n-button
                        v-if="record.downloadUrl || record.audioUrl"
                        size="tiny"
                        quaternary
                        title="下载音频"
                        aria-label="下载音频"
                        @click="handleDownloadTts(record)"
                      >
                        <template #icon>
                          <n-icon :component="DownloadOutline" />
                        </template>
                      </n-button>
                      <n-button
                        size="tiny"
                        quaternary
                        title="删除记录"
                        aria-label="删除记录"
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
                    正在合成 · {{ record.elapsedSeconds.toFixed(1) }}s
                    <template
                      v-if="record.streamFormat !== 'none' && (record.streamChunks ?? 0) > 0"
                    >
                      · 已接收 {{ record.streamChunks ?? 0 }} 块 /
                      {{ formatByteSize(record.streamBytes) }}
                    </template>
                  </span>
                </div>

                <AudioPlayerBar
                  v-if="
                    (record.status === 'running' &&
                      (record.streamChunks ?? 0) > 0 &&
                      record.liveActive) ||
                    (record.status === 'done' && (record.audioUrl || record.liveActive))
                  "
                  :src="record.audioUrl || ''"
                  :live-active="Boolean(record.liveActive)"
                  :live-playing="Boolean(record.livePlaying)"
                  :live-muted="Boolean(record.liveMuted)"
                  :live-current-time="record.liveCurrentTime ?? 0"
                  :live-total-duration="record.liveTotalDuration ?? null"
                  :stop-token="playbackStopSeq"
                  @toggle-live-play="toggleTtsLivePlay(record.id)"
                  @toggle-live-mute="toggleTtsLiveMute(record.id)"
                  @seek-live="handleTtsSeekLive(record, $event)"
                />

                <div v-if="record.truncated" class="lm-audio-card__truncated-warning" role="alert">
                  <n-icon :component="AlertCircleOutline" />
                  <span>{{ AUDIO_TRUNCATED_WARNING }}</span>
                </div>
              </article>
            </div>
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
                  v-for="preset in activeTtsPresets"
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
                          ttsInput.trim() === preset.input,
                      }"
                      @click="applyTtsPreset(preset)"
                    >
                      {{ preset.title }}
                    </button>
                  </template>
                  {{ preset.description || preset.instructions || preset.input }}
                </n-tooltip>
              </div>
            </div>

            <n-tooltip :disabled="hasSubModeModels" placement="top">
              <template #trigger>
                <div
                  class="lm-audio-studio__composer-box"
                  :class="{ 'lm-audio-studio__composer-box--disabled': !hasSubModeModels }"
                >
                  <div class="lm-audio-studio__composer-label">
                    <span class="lm-playground__label lm-playground__label--required">
                      朗读文本
                    </span>
                  </div>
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
                    @keydown="handleEnterSubmit"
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
                      <span class="lm-audio-studio__shortcut">Enter 发送 · Shift+Enter 换行</span>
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

      <!-- ==================== 3. 音色上传 (Voice Clone / Upload) ==================== -->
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
            <div
              v-for="(record, recordIdx) in voiceCloneRecords"
              :key="record.id"
              class="lm-audio-record"
            >
              <div v-if="voiceCloneRecords.length > 1" class="lm-audio-record__timeline">
                <span class="lm-audio-record__timeline-line" />
                <span class="lm-audio-record__timeline-label">
                  <template v-if="recordIdx === 0">最新</template>
                  <template v-if="recordIdx === 0 && formatRecordTime(record.createdAt)"> · </template>
                  {{ formatRecordTime(record.createdAt) || `#${voiceCloneRecords.length - recordIdx}` }}
                </span>
                <span class="lm-audio-record__timeline-line" />
              </div>

              <!-- 失败态:居中轻卡片,点击重试原地替换 -->
              <div v-if="record.status === 'error'" class="lm-audio-card__error-wrap">
                <div class="lm-audio-card__error-card">
                  <div class="lm-audio-card__error-emblem">
                    <n-icon :component="AlertCircleOutline" />
                  </div>
                  <div class="lm-audio-card__error-title">音色上传失败</div>
                  <p class="lm-audio-card__error-msg">{{ record.error || '音色上传失败' }}</p>
                  <div v-if="errorTagsOf(record.errorDetail).length" class="lm-audio-card__error-tags">
                    <span
                      v-for="tag in errorTagsOf(record.errorDetail)"
                      :key="tag"
                      class="lm-audio-card__error-tag"
                    >
                      {{ tag }}
                    </span>
                  </div>
                  <div class="lm-audio-card__error-actions">
                    <n-button
                      size="small"
                      type="primary"
                      secondary
                      :disabled="!hasSubModeModels"
                      @click="handleRetryClone(record)"
                    >
                      <template #icon>
                        <n-icon :component="RefreshOutline" />
                      </template>
                      重试
                    </n-button>
                    <n-button
                      size="small"
                      quaternary
                      @click="
                        openJsonInspector(
                          '失败错误 JSON 详情',
                          record.requestId || `Clone #${record.id}`,
                          record.rawResponse,
                        )
                      "
                    >
                      <template #icon>
                        <n-icon :component="CodeSlashOutline" />
                      </template>
                      JSON
                    </n-button>
                    <n-button
                      size="small"
                      quaternary
                      title="移除失败记录"
                      @click="removeVoiceCloneRecord(record.id)"
                    >
                      <template #icon>
                        <n-icon :component="TrashOutline" />
                      </template>
                      移除
                    </n-button>
                  </div>
                </div>
              </div>

              <!-- 正常/上传中态:精简展示音色名、ID 与样本试听,细节收进详情弹窗 -->
              <article v-else class="lm-audio-card">
                <div class="lm-audio-card__head">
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
                        @click="handleUseVoiceInTts(record.voiceId, record.model)"
                      >
                        用于语音合成
                      </n-button>
                      <n-button
                        size="tiny"
                        quaternary
                        title="查看参数与遥测详情"
                        aria-label="查看详情"
                        @click="openAudioDetail({ kind: 'voice-clone', record })"
                      >
                        <template #icon>
                          <n-icon :component="InformationCircleOutline" />
                        </template>
                        详情
                      </n-button>
                      <n-button
                        size="tiny"
                        quaternary
                        title="仅删除本地记录"
                        aria-label="仅删除本地记录"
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
                  <span>
                    正在上传参考样本并注册音色 · {{ record.elapsedSeconds.toFixed(1) }}s
                  </span>
                </div>

                <AudioPlayerBar
                  v-else-if="record.referenceAudioUrl"
                  :src="record.referenceAudioUrl"
                  :stop-token="playbackStopSeq"
                />
              </article>
            </div>
          </div>
        </n-scrollbar>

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
                    'lm-audio-studio__composer-box--disabled':
                      !hasSubModeModels || cloneRecording,
                  }"
                >
                  <div class="lm-audio-studio__composer-label">
                    <span class="lm-playground__label">样本原文（可选）</span>
                  </div>
                  <n-input
                    v-model:value="voiceCloneParams.referenceText"
                    type="textarea"
                    :disabled="!hasSubModeModels"
                    class="lm-audio-studio__input"
                    :autosize="{ minRows: 2, maxRows: 4 }"
                    :placeholder="
                      hasSubModeModels
                        ? '可选：填写参考样本中实际朗读的原文，可显著提升还原度...'
                        : NO_MODEL_TIP
                    "
                    @keydown="handleEnterSubmit"
                  />
                  <div class="lm-audio-studio__composer-bar">
                    <div class="lm-audio-studio__composer-left">
                      <span
                        v-if="cloneRecording"
                        class="lm-audio-studio__shortcut"
                      >
                        录音中 ({{ formatCallDuration(cloneRecordingSeconds) }})
                      </span>
                      <span
                        v-else-if="hasSubModeModels && !voiceCloneParams.referenceAudioUrl"
                        class="lm-audio-studio__shortcut"
                      >
                        请先在左侧上传或录制参考人声样本
                      </span>
                    </div>
                    <div class="lm-audio-studio__composer-actions">
                      <span class="lm-audio-studio__shortcut">Enter 发送 · Shift+Enter 换行</span>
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
                              上传音色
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

    <!-- 语音调试结果详情弹窗(参数、文本、遥测与扩展操作集中收纳) -->
    <n-modal
      v-model:show="detailVisible"
      preset="card"
      :bordered="false"
      :close-on-esc="!jsonDrawerVisible"
      :style="{ width: '56rem', maxWidth: '94vw' }"
      :title="detailModalTitle"
    >
      <div v-if="detailItem" class="lm-audio-detail">
        <!-- 1. 语音合成详情 -->
        <template v-if="detailItem.kind === 'tts'">
          <div class="lm-audio-detail__body">
            <div class="lm-audio-detail__block">
              <div class="lm-audio-detail__block-head">
                <span class="lm-audio-detail__label">朗读文本</span>
                <button
                  type="button"
                  class="lm-audio-detail__copy-btn"
                  aria-label="复制朗读文本"
                  title="复制朗读文本"
                  @click="handleCopyText(detailItem.record.input, '朗读文本')"
                >
                  <n-icon :size="13" :component="CopyOutline" />
                  <span>复制</span>
                </button>
              </div>
              <p class="lm-audio-detail__text">{{ detailItem.record.input }}</p>
            </div>

            <div
              v-if="
                detailItem.record.synthesisMode === 'voice-design' &&
                detailItem.record.voiceDesignInstructions
              "
              class="lm-audio-detail__block"
            >
              <div class="lm-audio-detail__block-head">
                <span class="lm-audio-detail__label">音色描述</span>
                <button
                  type="button"
                  class="lm-audio-detail__copy-btn"
                  aria-label="复制音色描述"
                  title="复制音色描述"
                  @click="handleCopyText(detailItem.record.voiceDesignInstructions, '音色描述')"
                >
                  <n-icon :size="13" :component="CopyOutline" />
                  <span>复制</span>
                </button>
              </div>
              <p class="lm-audio-detail__text">{{ detailItem.record.voiceDesignInstructions }}</p>
            </div>

            <div
              v-if="
                detailItem.record.synthesisMode === 'custom-voice' &&
                detailItem.record.instructions.trim()
              "
              class="lm-audio-detail__block"
            >
              <div class="lm-audio-detail__block-head">
                <span class="lm-audio-detail__label">风格指令</span>
                <button
                  type="button"
                  class="lm-audio-detail__copy-btn"
                  aria-label="复制风格指令"
                  title="复制风格指令"
                  @click="handleCopyText(detailItem.record.instructions, '风格指令')"
                >
                  <n-icon :size="13" :component="CopyOutline" />
                  <span>复制</span>
                </button>
              </div>
              <p class="lm-audio-detail__text">{{ detailItem.record.instructions }}</p>
            </div>

            <div
              v-if="
                detailItem.record.synthesisMode === 'base' &&
                detailItem.record.refAudioSource === 'url' &&
                detailItem.record.refAudioUrl
              "
              class="lm-audio-detail__block"
            >
              <div class="lm-audio-detail__block-head">
                <span class="lm-audio-detail__label">参考音频链接</span>
                <button
                  type="button"
                  class="lm-audio-detail__copy-btn"
                  aria-label="复制参考链接"
                  title="复制参考链接"
                  @click="handleCopyText(detailItem.record.refAudioUrl, '参考链接')"
                >
                  <n-icon :size="13" :component="CopyOutline" />
                  <span>复制</span>
                </button>
              </div>
              <p class="lm-audio-detail__text">{{ detailItem.record.refAudioUrl }}</p>
            </div>

            <div
              v-if="detailItem.record.synthesisMode === 'base' && detailItem.record.refText"
              class="lm-audio-detail__block"
            >
              <div class="lm-audio-detail__block-head">
                <span class="lm-audio-detail__label">样本原文</span>
                <button
                  type="button"
                  class="lm-audio-detail__copy-btn"
                  aria-label="复制样本原文"
                  title="复制样本原文"
                  @click="handleCopyText(detailItem.record.refText, '样本原文')"
                >
                  <n-icon :size="13" :component="CopyOutline" />
                  <span>复制</span>
                </button>
              </div>
              <p class="lm-audio-detail__text">{{ detailItem.record.refText }}</p>
            </div>

            <div class="lm-audio-detail__meta">
              <div class="lm-audio-detail__meta-item lm-audio-detail__meta-item--full">
                <span>模型</span>
                <strong :title="detailItem.record.model">{{ detailItem.record.model }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>合成方式</span>
                <strong>{{ ttsSynthesisModeLabel(detailItem.record.synthesisMode) }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>{{ detailItem.record.synthesisMode === 'base' ? '参考音频' : '音色' }}</span>
                <strong :title="ttsSourceSummary(detailItem.record)">
                  {{ ttsSourceSummary(detailItem.record) }}
                </strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>输出格式</span>
                <strong>{{ detailItem.record.responseFormat.toUpperCase() }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>传输方式</span>
                <strong>{{ ttsStreamFormatLabel(detailItem.record.streamFormat) }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>语速</span>
                <strong>{{ detailItem.record.speed.toFixed(2) }}x</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>采样率</span>
                <strong>
                  {{ detailItem.record.sampleRate ? `${detailItem.record.sampleRate} Hz` : '默认' }}
                </strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>音频大小</span>
                <strong>{{ formatByteSize(detailItem.record.audioSizeBytes) }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>推理耗时</span>
                <strong>{{ detailItem.record.elapsedSeconds.toFixed(1) }}s</strong>
              </div>
              <div
                v-if="parseOptionalSeed(detailItem.record.seed) !== undefined"
                class="lm-audio-detail__meta-item"
              >
                <div class="lm-audio-detail__meta-head">
                  <span>随机种子</span>
                  <button
                    type="button"
                    class="lm-audio-detail__meta-copy"
                    aria-label="复制 Seed"
                    title="复制 Seed"
                    @click="handleCopyText(String(parseOptionalSeed(detailItem.record.seed)), 'Seed')"
                  >
                    <n-icon :size="12" :component="CopyOutline" />
                  </button>
                </div>
                <strong>{{ parseOptionalSeed(detailItem.record.seed) }}</strong>
              </div>
              <div
                v-if="parseOptionalMaxNewTokens(detailItem.record.maxNewTokens) !== undefined"
                class="lm-audio-detail__meta-item"
              >
                <span>最大生成长度</span>
                <strong>{{ parseOptionalMaxNewTokens(detailItem.record.maxNewTokens) }}</strong>
              </div>
              <div
                v-if="detailItem.record.requestId"
                class="lm-audio-detail__meta-item lm-audio-detail__meta-item--full"
              >
                <div class="lm-audio-detail__meta-head">
                  <span>Request ID</span>
                  <button
                    type="button"
                    class="lm-audio-detail__meta-copy"
                    aria-label="复制 Request ID"
                    title="复制 Request ID"
                    @click="handleCopyText(detailItem.record.requestId, 'Request ID')"
                  >
                    <n-icon :size="12" :component="CopyOutline" />
                  </button>
                </div>
                <strong :title="detailItem.record.requestId">{{ detailItem.record.requestId }}</strong>
              </div>
            </div>
          </div>

          <div class="lm-audio-detail__actions">
            <div class="lm-audio-detail__action-grid">
              <n-button
                secondary
                block
                :disabled="!hasSubModeModels"
                @click="
                  handleRerunTts(detailItem.record);
                  detailVisible = false
                "
              >
                <template #icon>
                  <n-icon :component="RefreshOutline" />
                </template>
                复用参数重跑
              </n-button>
              <n-button
                secondary
                block
                @click="
                  handleReuseTts(detailItem.record);
                  detailVisible = false
                "
              >
                <template #icon>
                  <n-icon :component="ArrowUndoOutline" />
                </template>
                回填参数
              </n-button>
            </div>
            <div class="lm-audio-detail__action-grid">
              <n-button
                quaternary
                block
                :disabled="!(detailItem.record.downloadUrl || detailItem.record.audioUrl)"
                @click="handleDownloadTts(detailItem.record)"
              >
                <template #icon>
                  <n-icon :component="DownloadOutline" />
                </template>
                下载音频
              </n-button>
              <n-button
                quaternary
                block
                title="查看完整 JSON 响应"
                aria-label="查看完整 JSON 响应"
                @click="openDetailJson(detailItem)"
              >
                <template #icon>
                  <n-icon :component="CodeSlashOutline" />
                </template>
                完整 JSON
              </n-button>
            </div>
          </div>
        </template>

        <!-- 2. 语音识别详情 -->
        <template v-else-if="detailItem.kind === 'asr'">
          <div class="lm-audio-detail__body">
            <div class="lm-audio-detail__block">
              <div class="lm-audio-detail__block-head">
                <span class="lm-audio-detail__label">识别文本</span>
                <button
                  v-if="detailItem.record.text"
                  type="button"
                  class="lm-audio-detail__copy-btn"
                  aria-label="复制识别文本"
                  title="复制识别文本"
                  @click="handleCopyText(detailItem.record.text, '识别文本')"
                >
                  <n-icon :size="13" :component="CopyOutline" />
                  <span>复制</span>
                </button>
              </div>
              <p class="lm-audio-detail__text">
                {{ detailItem.record.text || '（未识别到有效语音文本）' }}
              </p>
            </div>

            <div v-if="detailItem.record.prompt.trim()" class="lm-audio-detail__block">
              <div class="lm-audio-detail__block-head">
                <span class="lm-audio-detail__label">上下文提示词</span>
                <button
                  type="button"
                  class="lm-audio-detail__copy-btn"
                  aria-label="复制提示词"
                  title="复制提示词"
                  @click="handleCopyText(detailItem.record.prompt, '提示词')"
                >
                  <n-icon :size="13" :component="CopyOutline" />
                  <span>复制</span>
                </button>
              </div>
              <p class="lm-audio-detail__text">{{ detailItem.record.prompt }}</p>
            </div>

            <div class="lm-audio-detail__meta">
              <div class="lm-audio-detail__meta-item lm-audio-detail__meta-item--full">
                <span>模型</span>
                <strong :title="detailItem.record.model">{{ detailItem.record.model }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item lm-audio-detail__meta-item--full">
                <span>音频文件</span>
                <strong :title="detailItem.record.fileName">{{ detailItem.record.fileName }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>任务类型</span>
                <strong>{{ detailItem.record.task === 'translate' ? '翻译为英文' : '转写' }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>返回格式</span>
                <strong>{{ detailItem.record.responseFormat }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>传输方式</span>
                <strong>{{ detailItem.record.stream ? '流式' : '整包' }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>识别语种</span>
                <strong>
                  {{
                    detailItem.record.detectedLanguage ||
                    (detailItem.record.language === 'auto' ? '自动检测' : detailItem.record.language)
                  }}
                </strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>音频时长</span>
                <strong>
                  {{
                    detailItem.record.durationSeconds !== undefined
                      ? `${detailItem.record.durationSeconds.toFixed(1)}s`
                      : '—'
                  }}
                </strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>文件大小</span>
                <strong>{{ formatByteSize(detailItem.record.fileSize) }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>计费用量</span>
                <strong>
                  {{
                    detailItem.record.usageSeconds !== undefined
                      ? `${detailItem.record.usageSeconds.toFixed(1)}s`
                      : '—'
                  }}
                </strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>推理耗时</span>
                <strong>{{ detailItem.record.elapsedSeconds.toFixed(1) }}s</strong>
              </div>
              <div
                v-if="detailItem.record.requestId"
                class="lm-audio-detail__meta-item lm-audio-detail__meta-item--full"
              >
                <div class="lm-audio-detail__meta-head">
                  <span>Request ID</span>
                  <button
                    type="button"
                    class="lm-audio-detail__meta-copy"
                    aria-label="复制 Request ID"
                    title="复制 Request ID"
                    @click="handleCopyText(detailItem.record.requestId, 'Request ID')"
                  >
                    <n-icon :size="12" :component="CopyOutline" />
                  </button>
                </div>
                <strong :title="detailItem.record.requestId">{{ detailItem.record.requestId }}</strong>
              </div>
            </div>
          </div>

          <div class="lm-audio-detail__actions">
            <div class="lm-audio-detail__action-grid">
              <n-button
                secondary
                block
                @click="
                  handleReuseAsr(detailItem.record);
                  detailVisible = false
                "
              >
                <template #icon>
                  <n-icon :component="ArrowUndoOutline" />
                </template>
                回填参数
              </n-button>
              <n-button
                secondary
                block
                :disabled="!detailItem.record.text"
                @click="handleExportAsrText(detailItem.record)"
              >
                <template #icon>
                  <n-icon :component="DownloadOutline" />
                </template>
                导出文本
              </n-button>
            </div>
            <div class="lm-audio-detail__action-grid">
              <n-button
                quaternary
                block
                :disabled="!detailItem.record.text"
                @click="handleCopyText(detailItem.record.text, '识别文本')"
              >
                <template #icon>
                  <n-icon :component="CopyOutline" />
                </template>
                复制文本
              </n-button>
              <n-button
                quaternary
                block
                title="查看完整 JSON 响应"
                aria-label="查看完整 JSON 响应"
                @click="openDetailJson(detailItem)"
              >
                <template #icon>
                  <n-icon :component="CodeSlashOutline" />
                </template>
                完整 JSON
              </n-button>
            </div>
          </div>
        </template>

        <!-- 3. 音色上传详情 -->
        <template v-else>
          <div class="lm-audio-detail__body">
            <div v-if="detailItem.record.referenceText" class="lm-audio-detail__block">
              <div class="lm-audio-detail__block-head">
                <span class="lm-audio-detail__label">样本原文</span>
                <button
                  type="button"
                  class="lm-audio-detail__copy-btn"
                  aria-label="复制样本原文"
                  title="复制样本原文"
                  @click="handleCopyText(detailItem.record.referenceText, '样本原文')"
                >
                  <n-icon :size="13" :component="CopyOutline" />
                  <span>复制</span>
                </button>
              </div>
              <p class="lm-audio-detail__text">{{ detailItem.record.referenceText }}</p>
            </div>

            <div class="lm-audio-detail__meta">
              <div class="lm-audio-detail__meta-item lm-audio-detail__meta-item--full">
                <span>模型</span>
                <strong :title="detailItem.record.model">{{ detailItem.record.model }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>音色名称</span>
                <strong :title="detailItem.record.voiceName">{{ detailItem.record.voiceName }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>参考样本</span>
                <strong :title="detailItem.record.referenceAudioName">
                  {{ detailItem.record.referenceAudioName }}
                </strong>
              </div>
              <div
                v-if="detailItem.record.voiceId"
                class="lm-audio-detail__meta-item lm-audio-detail__meta-item--full"
              >
                <div class="lm-audio-detail__meta-head">
                  <span>音色 ID</span>
                  <button
                    type="button"
                    class="lm-audio-detail__meta-copy"
                    aria-label="复制 Voice ID"
                    title="复制 Voice ID"
                    @click="handleCopyText(detailItem.record.voiceId, 'Voice ID')"
                  >
                    <n-icon :size="12" :component="CopyOutline" />
                  </button>
                </div>
                <strong :title="detailItem.record.voiceId">{{ detailItem.record.voiceId }}</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>上传耗时</span>
                <strong>{{ detailItem.record.elapsedSeconds.toFixed(1) }}s</strong>
              </div>
              <div class="lm-audio-detail__meta-item">
                <span>创建时间</span>
                <strong>{{ formatRecordTime(detailItem.record.createdAt) || '—' }}</strong>
              </div>
              <div
                v-if="detailItem.record.requestId"
                class="lm-audio-detail__meta-item lm-audio-detail__meta-item--full"
              >
                <div class="lm-audio-detail__meta-head">
                  <span>Request ID</span>
                  <button
                    type="button"
                    class="lm-audio-detail__meta-copy"
                    aria-label="复制 Request ID"
                    title="复制 Request ID"
                    @click="handleCopyText(detailItem.record.requestId, 'Request ID')"
                  >
                    <n-icon :size="12" :component="CopyOutline" />
                  </button>
                </div>
                <strong :title="detailItem.record.requestId">{{ detailItem.record.requestId }}</strong>
              </div>
            </div>
          </div>

          <div class="lm-audio-detail__actions">
            <n-button
              v-if="detailItem.record.voiceId"
              type="primary"
              block
              @click="
                handleUseVoiceInTts(detailItem.record.voiceId, detailItem.record.model);
                detailVisible = false
              "
            >
              用于语音合成
            </n-button>
            <div class="lm-audio-detail__action-grid">
              <n-button
                secondary
                block
                @click="
                  handleReuseClone(detailItem.record);
                  detailVisible = false
                "
              >
                <template #icon>
                  <n-icon :component="ArrowUndoOutline" />
                </template>
                回填参数
              </n-button>
              <n-button
                quaternary
                block
                title="查看完整 JSON 响应"
                aria-label="查看完整 JSON 响应"
                @click="openDetailJson(detailItem)"
              >
                <template #icon>
                  <n-icon :component="CodeSlashOutline" />
                </template>
                完整 JSON
              </n-button>
            </div>
          </div>
        </template>
      </div>
    </n-modal>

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

.lm-audio-studio__model-badge {
  display: inline-flex;
  align-items: center;
  padding: 0.1rem 0.6rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.1rem;
  font-weight: 500;
  line-height: 1.4;
  white-space: nowrap;
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.lm-audio-studio__model-badge--stt {
  color: var(--c-accent-teal);
  background: var(--c-tag-teal);
  border-color: color-mix(in srgb, var(--c-accent-teal) 32%, transparent);
}
.lm-audio-studio__model-badge--tts {
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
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

/* 折叠区（快捷声线标签 / 高级设置，对齐注册节点下拉样式） */
.lm-audio-studio__collapse-block {
  margin: 0.6rem 0;
}
.lm-audio-studio__collapse-trigger {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0;
  font-family: inherit;
  font-size: 1.2rem;
  font-weight: 400;
  line-height: 1.2;
  color: var(--c-secondary);
  cursor: pointer;
  user-select: none;
  background: transparent;
  border: none;
  border-radius: 0.4rem;
  transition: color 0.15s cubic-bezier(0.4, 0, 0.2, 1);
}
.lm-audio-studio__collapse-trigger:hover {
  color: var(--c-primary-text);
}
.lm-audio-studio__collapse-trigger:focus-visible {
  outline: 0.2rem solid rgba(var(--n-primary-color), 0.35);
  outline-offset: 0.2rem;
}
.lm-audio-studio__collapse-arrow {
  flex-shrink: 0;
  transition: transform 0.15s cubic-bezier(0.4, 0, 0.2, 1);
}
.lm-audio-studio__collapse-arrow--collapsed {
  transform: rotate(-90deg);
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
  gap: 2rem;
  height: 100%;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: none;
}
@media (max-width: 1100px) {
  .lm-audio-studio__subtabs {
    gap: 1.4rem;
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
.lm-audio-studio__subtab:hover:not(.lm-audio-studio__subtab--active) .lm-audio-studio__subtab-tag {
  color: var(--c-default);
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
.lm-audio-studio__subtab-tag {
  display: inline-flex;
  align-items: center;
  padding: 0.1rem 0.5rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.05rem;
  font-weight: 500;
  line-height: 1.35;
  letter-spacing: 0.02em;
  color: var(--c-secondary);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
  transition: color 0.16s ease, background-color 0.16s ease, border-color 0.16s ease;
}
.lm-audio-studio__subtab-tag--stt.lm-audio-studio__subtab-tag--active {
  font-weight: 600;
  color: var(--c-accent-teal);
  background: var(--c-tag-teal);
  border-color: color-mix(in srgb, var(--c-accent-teal) 32%, transparent);
}
.lm-audio-studio__subtab-tag--tts.lm-audio-studio__subtab-tag--active {
  font-weight: 600;
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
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

/* 结果流与精简语音卡片(参数、遥测与扩展操作收纳在详情弹窗) */
.lm-audio-studio__scroll {
  flex: 1;
  min-height: 0;
}
.lm-audio-studio__stream {
  display: flex;
  flex-direction: column;
  gap: 1.4rem;
  width: 100%;
  max-width: 96rem;
  padding: 1.6rem 2rem;
  margin: 0 auto;
}
.lm-audio-record {
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
}
.lm-audio-record__timeline {
  display: flex;
  align-items: center;
  gap: 1rem;
}
.lm-audio-record__timeline-line {
  flex: 1;
  height: 1px;
  background: var(--c-line);
}
.lm-audio-record__timeline-label {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-tertiary);
  white-space: nowrap;
}
.lm-audio-card {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  padding: 1.2rem 1.4rem;
  background: var(--c-fill-2);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
}
.lm-audio-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  min-width: 0;
}
.lm-audio-card__title-row {
  display: flex;
  flex: 1;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.8rem;
  min-width: 0;
}
.lm-audio-card__title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: 1.35rem;
  font-weight: 600;
  color: var(--c-strong);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-audio-card__title-row .lm-audio-card__title {
  flex: initial;
}
.lm-audio-card__prompt {
  flex: 1;
  min-width: 0;
  margin: 0;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  font-size: 1.35rem;
  font-weight: 500;
  line-height: 1.5;
  color: var(--c-strong);
  word-break: break-word;
}
.lm-audio-card__ops {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 0.25rem;
}
.lm-audio-card__loading {
  display: flex;
  align-items: center;
  gap: 0.9rem;
  padding: 1rem 1.2rem;
  font-size: 1.25rem;
  color: var(--c-secondary);
  background: var(--c-fill-1);
  border: 1px solid var(--c-line);
  border-radius: 0.6rem;
}
.lm-audio-card__spinner {
  width: 1.6rem;
  height: 1.6rem;
  border: 0.2rem solid var(--c-line-strong);
  border-top-color: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-audio-spin 0.8s infinite linear;
}
.lm-audio-card__error-wrap {
  display: flex;
  justify-content: center;
  width: 100%;
}
.lm-audio-card__error-card {
  width: min(100%, 42rem);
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
.lm-audio-card__error-emblem {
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
.lm-audio-card__error-title {
  font-size: 1.45rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-audio-card__error-msg {
  max-width: 36rem;
  margin: 0;
  font-size: 1.25rem;
  line-height: 1.6;
  color: var(--c-secondary);
  word-break: break-word;
}
.lm-audio-card__error-tags {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 0.4rem;
}
.lm-audio-card__error-tag {
  padding: 0.15rem 0.65rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.1rem;
  color: var(--c-error-text);
  background: rgba(var(--n-error-color), 0.08);
  border-radius: 0.4rem;
}
.lm-audio-card__error-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 0.6rem;
  margin-top: 0.4rem;
}
.lm-audio-card__transcript-wrap {
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
}
.lm-audio-card__transcript {
  padding: 1rem 1.2rem;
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
  padding: 0.9rem 1.1rem;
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
.lm-audio-card__transcript--streaming {
  border-style: dashed;
  border-color: var(--c-primary-edge);
}

.lm-audio-detail {
  display: flex;
  flex-direction: column;
  gap: 1.4rem;
  max-height: 70vh;
}
.lm-audio-detail__body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 1.2rem;
  overflow-y: auto;
  padding-right: 0.2rem;
  scrollbar-width: thin;
  scrollbar-color: var(--c-line-strong) transparent;
}
.lm-audio-detail__body::-webkit-scrollbar {
  width: 0.4rem;
}
.lm-audio-detail__body::-webkit-scrollbar-thumb {
  background: var(--c-line-strong);
  border-radius: 99rem;
}
.lm-audio-detail__block {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
.lm-audio-detail__block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
}
.lm-audio-detail__label {
  font-size: 1.2rem;
  color: var(--c-secondary);
}
.lm-audio-detail__copy-btn {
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
.lm-audio-detail__copy-btn:hover {
  color: var(--c-strong);
  background: var(--c-fill-4);
}
.lm-audio-detail__text {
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
.lm-audio-detail__meta {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.8rem;
}
.lm-audio-detail__meta-item {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  min-width: 0;
  padding: 0.8rem 1rem;
  font-size: 1.2rem;
  color: var(--c-secondary);
  background: var(--c-fill-4);
  border-radius: 0.6rem;
}
.lm-audio-detail__meta-item--full {
  grid-column: span 2;
}
.lm-audio-detail__meta-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.4rem;
}
.lm-audio-detail__meta-copy {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 2rem;
  height: 2rem;
  padding: 0;
  color: var(--c-secondary);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: 0.4rem;
  transition: color 0.15s ease, background-color 0.15s ease;
}
.lm-audio-detail__meta-copy:hover {
  color: var(--c-strong);
  background: var(--c-fill-1);
}
.lm-audio-detail__meta-item strong {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-weight: 600;
  color: var(--c-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-audio-detail__actions {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
  padding-top: 1.2rem;
  border-top: 1px solid var(--c-line);
}
.lm-audio-detail__action-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.8rem;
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
  flex-shrink: 0;
  white-space: nowrap;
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

/* ===== 新语音合成/音色上传界面补充样式 ===== */
.lm-audio-studio__voice-label {
  flex-shrink: 0;
  white-space: nowrap;
}
.lm-audio-studio__voice-head-ops {
  flex-shrink: 0;
  min-width: 0;
}
.lm-audio-studio__voice-head-ops :deep(.n-button__content) {
  white-space: nowrap;
}
.lm-audio-studio__format-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.4rem;
  padding: 0.3rem;
  background: var(--c-fill-4);
  border-radius: 0.6rem;
}
.lm-audio-studio__format-btn {
  flex: initial;
  width: 100%;
  padding: 0.45rem 0.2rem;
}
.lm-audio-studio__field-error {
  font-size: 1.15rem;
  line-height: 1.45;
  color: var(--c-error-text);
  word-break: break-word;
}
.lm-audio-studio__voice-fail-state,
.lm-audio-studio__voice-empty-state {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding: 0.7rem 0.8rem;
  font-size: 1.15rem;
  line-height: 1.5;
  border: 1px solid var(--c-line-strong);
  border-radius: 0.5rem;
  word-break: break-word;
}
.lm-audio-studio__voice-fail-state {
  flex-direction: row;
  align-items: flex-start;
  gap: 0.5rem;
  color: var(--c-error-text);
  background: rgba(var(--n-error-color), 0.06);
  border-color: rgba(var(--n-error-color), 0.2);
}
.lm-audio-studio__voice-fail-state .n-icon {
  flex-shrink: 0;
  margin-top: 0.15rem;
}
.lm-audio-studio__voice-empty-state {
  color: var(--c-secondary);
  background: var(--c-fill-2);
}
.lm-audio-studio__voice-empty-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.lm-audio-studio__composer-label {
  display: flex;
  align-items: center;
  min-height: 1.6rem;
}
.lm-audio-card__truncated-warning {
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
.lm-audio-card__truncated-warning .n-icon {
  flex-shrink: 0;
  margin-top: 0.15rem;
}
.lm-audio-card__error-hint {
  max-width: 36rem;
  margin: 0;
  font-size: 1.2rem;
  line-height: 1.5;
  color: var(--c-default);
  word-break: break-word;
}

</style>
