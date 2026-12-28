<script setup lang="ts">
import { useBreakpoint } from '@repo/hooks'
import { CodeSlashOutline, OptionsOutline } from '@vicons/ionicons5'
import { NButton, NIcon, NTab, NTabs } from 'naive-ui'
import { computed, reactive, ref, watch } from 'vue'
import LmSelect from '../form/LmSelect.vue'
import AudioWorkspace from './audio/AudioWorkspace.vue'
import ChatWorkspace from './chat/ChatWorkspace.vue'
import EmbeddingWorkspace from './embedding/EmbeddingWorkspace.vue'
import ImageWorkspace from './image/ImageWorkspace.vue'
import RerankWorkspace from './rerank/RerankWorkspace.vue'
import CodePreviewModal from './shared/CodePreviewModal.vue'
import VideoWorkspace from './video/VideoWorkspace.vue'
import {
  PLAYGROUND_MODES,
  type PlaygroundApiKeyOption,
  type PlaygroundAudioSender,
  type PlaygroundChatSender,
  type PlaygroundCodeSnapshot,
  type PlaygroundEmbeddingSender,
  type PlaygroundImageSender,
  type PlaygroundMode,
  type PlaygroundModelOption,
  type PlaygroundRerankSender,
  type PlaygroundVideoSender,
} from './types'

interface Props {
  /** 全部可调试模型选项(按 model.mode 分发到对应工坊;缺省视为 'chat')。 */
  models: PlaygroundModelOption[]
  /**
   * 初始优先选中的模型 value(如模型市场「在线调试」跳转携带的路由参数)。
   * 若模型属于图像/视频工坊且用户尚未手动切模态,自动定位到对应工坊。
   */
  initialModel?: string | null
  /** 当前激活工坊(可选受控 v-model:mode;缺省内部维护,默认 'chat')。 */
  mode?: PlaygroundMode
  /** 顶栏开放的调试模态列表;默认 ['chat', 'image', 'audio', 'embedding', 'rerank'](视频生成暂隐藏)。 */
  modes?: readonly PlaygroundMode[]
  /** 文本对话发送器(createChatSender)。 */
  sender: PlaygroundChatSender
  /** 图像生成发送器(createImageSender)。 */
  imageSender?: PlaygroundImageSender
  /** 是否开放图像工坊「图生图 / 编辑」子能力(默认 true 开放,可显式传 false 关闭)。 */
  enableImageEdit?: boolean
  /** 语音调试发送器(createAudioSender)。 */
  audioSender?: PlaygroundAudioSender
  /** 向量调试发送器(createEmbeddingSender)。 */
  embeddingSender?: PlaygroundEmbeddingSender
  /** 重排调试发送器(createRerankSender)。 */
  rerankSender?: PlaygroundRerankSender
  /** 视频生成发送器(createVideoSender)。 */
  videoSender?: PlaygroundVideoSender
  /** 顶部额度说明文案,例如 `剩余免费额度:45,000 / 100,000 Tokens`。 */
  quotaText?: string
  /** API Key 下拉选项;非空时展示 Key 选择且发送前必须选中(跨模态共享)。 */
  apiKeys?: PlaygroundApiKeyOption[]
  /** 当前选中的 API Key(v-model:api-key)。 */
  apiKey?: string | null
  /** 未选中 API Key 时禁止发送(租户端直连数据面必选 Key);列表为空时提示先创建。 */
  requireApiKey?: boolean
  /** 供「查看代码」弹窗展示的接口基址。 */
  codeBaseUrl?: string
  /** 对话输入框未发送草稿的 sessionStorage key(按平台前缀隔离)。 */
  draftKey?: string
  /** 记忆上次退出语音调试子能力的 localStorage key(按平台前缀隔离)。 */
  audioSubModeKey?: string
}

const props = withDefaults(defineProps<Props>(), {
  initialModel: null,
  mode: undefined,
  modes: () => PLAYGROUND_MODES,
  imageSender: undefined,
  enableImageEdit: true,
  audioSender: undefined,
  embeddingSender: undefined,
  rerankSender: undefined,
  videoSender: undefined,
  quotaText: '',
  apiKeys: () => [],
  apiKey: null,
  requireApiKey: false,
  codeBaseUrl: 'https://your-gateway/v1',
  draftKey: undefined,
  audioSubModeKey: undefined,
})

const emit = defineEmits<{
  'update:apiKey': [value: string | null]
  'update:mode': [value: PlaygroundMode]
}>()

const MODE_LABELS: Record<PlaygroundMode, string> = {
  chat: '文本对话',
  image: '图像生成',
  audio: '语音调试',
  embedding: '向量调试',
  rerank: '重排调试',
  video: '视频生成',
}

// ===== 模态管理(支持受控与非受控;initialModel 所属模态优先自动定位) =====
const innerMode = ref<PlaygroundMode>(props.mode ?? props.modes[0] ?? 'chat')
const manualModeSwitched = ref(false)

const activeMode = computed<PlaygroundMode>({
  get: () => {
    const candidate = props.mode ?? innerMode.value
    return props.modes.includes(candidate) ? candidate : (props.modes[0] ?? 'chat')
  },
  set: (nextMode) => {
    manualModeSwitched.value = true
    innerMode.value = nextMode
    emit('update:mode', nextMode)
    panelOpen.value = false
  },
})

watch(
  () => props.mode,
  (val) => {
    if (val) innerMode.value = val
  },
)

// 切模态过渡方向:按页签顺序决定轻滑方向,切页更自然
const modeTransitionName = ref<'lm-mode-next' | 'lm-mode-prev'>('lm-mode-next')
watch(
  activeMode,
  (next, prev) => {
    if (!prev || next === prev) return
    const nextIdx = props.modes.indexOf(next)
    const prevIdx = props.modes.indexOf(prev)
    modeTransitionName.value = nextIdx >= prevIdx ? 'lm-mode-next' : 'lm-mode-prev'
  },
  { flush: 'sync' },
)

// 当从模型市场携带 initialModel 跳转时,按目标模型类型自动切至对应工坊
watch(
  [() => props.models, () => props.initialModel],
  ([models, initialModel]) => {
    if (manualModeSwitched.value || !initialModel) return
    const target = models.find((item) => item.value === initialModel)
    if (!target) return
    const targetMode: PlaygroundMode = target.mode ?? 'chat'
    if (props.modes.includes(targetMode) && activeMode.value !== targetMode) {
      innerMode.value = targetMode
      emit('update:mode', targetMode)
    }
  },
  { immediate: true },
)

// 按模态分发模型列表
const chatModels = computed(() =>
  props.models.filter((item) => (item.mode ?? 'chat') === 'chat'),
)
const imageModels = computed(() => props.models.filter((item) => item.mode === 'image'))
const audioModels = computed(() => props.models.filter((item) => item.mode === 'audio'))
const embeddingModels = computed(() => props.models.filter((item) => item.mode === 'embedding'))
const rerankModels = computed(() => props.models.filter((item) => item.mode === 'rerank'))
const videoModels = computed(() => props.models.filter((item) => item.mode === 'video'))

// 各工坊后台运行任务数(用于页签脉冲角标提示)
const runningCounts = reactive<Partial<Record<PlaygroundMode, number>>>({
  image: 0,
  audio: 0,
  embedding: 0,
  rerank: 0,
  video: 0,
})

// ===== 跨模态共享 API Key =====
const selectedApiKey = computed({
  get: () => props.apiKey ?? null,
  set: (value: string | null) => emit('update:apiKey', value),
})

watch(
  () => props.apiKeys,
  (keys) => {
    if (!keys.length) return
    if (!props.apiKey || !keys.some((key) => key.value === props.apiKey)) {
      emit('update:apiKey', keys[0].value)
    }
  },
  { immediate: true },
)

const apiKeyRequired = computed(() => props.apiKeys.length > 0 || props.requireApiKey)

const apiKeyMissingReason = computed<string | null>(() => {
  if (!apiKeyRequired.value || props.apiKey) return null
  return props.apiKeys.length === 0 ? '请先创建 API Key' : '请先选择 API Key'
})

const apiKeyErrorVisible = ref(false)
const apiKeyInvalid = computed(
  () => apiKeyErrorVisible.value && apiKeyRequired.value && !props.apiKey,
)

watch(
  () => props.apiKey,
  (value) => {
    if (value) apiKeyErrorVisible.value = false
  },
)

// ===== 窄屏(≤767px)参数面板抽屉 =====
const { isMobile } = useBreakpoint()
const panelOpen = ref(false)
watch(isMobile, (mobile) => {
  if (!mobile) panelOpen.value = false
})

// ===== 「查看请求代码」右侧实时联动抽屉 =====
const chatRef = ref<InstanceType<typeof ChatWorkspace> | null>(null)
const imageRef = ref<InstanceType<typeof ImageWorkspace> | null>(null)
const audioRef = ref<InstanceType<typeof AudioWorkspace> | null>(null)
const embeddingRef = ref<InstanceType<typeof EmbeddingWorkspace> | null>(null)
const rerankRef = ref<InstanceType<typeof RerankWorkspace> | null>(null)
const videoRef = ref<InstanceType<typeof VideoWorkspace> | null>(null)

const codeModalShow = ref(false)
const EMPTY_CODE_SNAPSHOT: PlaygroundCodeSnapshot = {
  mode: 'chat',
  endpoint: 'POST /v1/chat/completions',
  code: '',
  variants: [],
}

/** 抽屉打开时实时读取当前工坊的参数与提示词,实现左侧调参右侧代码毫秒级同步。 */
const codeSnapshot = computed<PlaygroundCodeSnapshot>(() => {
  if (!codeModalShow.value) return EMPTY_CODE_SNAPSHOT
  const activeInstance =
    activeMode.value === 'chat'
      ? chatRef.value
      : activeMode.value === 'image'
        ? imageRef.value
        : activeMode.value === 'audio'
          ? audioRef.value
          : activeMode.value === 'embedding'
            ? embeddingRef.value
            : activeMode.value === 'rerank'
              ? rerankRef.value
              : videoRef.value
  return activeInstance ? activeInstance.getCodeSnapshot() : EMPTY_CODE_SNAPSHOT
})

function toggleCodePreview() {
  codeModalShow.value = !codeModalShow.value
}
</script>

<template>
  <div class="lm-playground">
    <!-- 顶部原生 n-tabs 页签栏(与基准测试/发布中心/模型管理保持一致) -->
    <n-tabs
      v-model:value="activeMode"
      size="large"
      type="line"
      class="lm-playground__tabs"
    >
      <template v-if="isMobile" #prefix>
        <n-button
          quaternary
          size="small"
          class="lm-playground__panel-toggle"
          @click="panelOpen = true"
        >
          <template #icon>
            <n-icon :component="OptionsOutline" />
          </template>
          参数
        </n-button>
      </template>

      <n-tab v-for="item in modes" :key="item" :name="item">
        <span class="lm-playground__tab-label">
          <span>{{ MODE_LABELS[item] }}</span>
          <span
            v-if="(runningCounts[item] ?? 0) > 0"
            class="lm-playground__tab-running"
            :title="`${runningCounts[item]} 个任务进行中`"
          >
            <i class="lm-playground__tab-dot" />
            {{ runningCounts[item] }}
          </span>
        </span>
      </n-tab>

      <template #suffix>
        <div class="lm-playground__tabs-extra">
          <div
            v-if="apiKeys.length || $slots['api-key-empty']"
            class="lm-playground__key-bar"
          >
            <span
              class="lm-playground__label lm-playground__key-label"
              :class="{ 'lm-playground__label--required': apiKeyRequired }"
            >
              API Key
            </span>
            <LmSelect
              v-if="apiKeys.length"
              v-model:value="selectedApiKey"
              :options="apiKeys"
              :status="apiKeyInvalid ? 'error' : undefined"
              placeholder="请选择要使用的 API Key"
              size="small"
              filterable
              class="lm-playground__key-select"
            />
            <div v-else class="lm-playground__key-empty">
              <span class="lm-playground__hint">暂无可用 API Key</span>
              <slot name="api-key-empty" />
            </div>
          </div>

          <span
            v-if="apiKeys.length || $slots['api-key-empty']"
            class="lm-playground__divider"
            aria-hidden="true"
          />

          <n-button
            size="small"
            secondary
            :type="codeModalShow ? 'primary' : 'default'"
            class="lm-playground__code-btn"
            title="打开右侧抽屉，实时查看当前参数对应的请求代码"
            @click="toggleCodePreview"
          >
            <template #icon>
              <n-icon :component="CodeSlashOutline" />
            </template>
            <span class="lm-playground__code-label">查看请求代码</span>
          </n-button>
        </div>
      </template>
    </n-tabs>

    <!-- 窄屏抽屉遮罩:点击关闭当前工坊参数面板 -->
    <div
      v-if="isMobile && panelOpen"
      class="lm-playground__mask"
      @click="panelOpen = false"
    />

    <!-- 工作区主体:Transition + KeepAlive 平滑切模态且保活各工坊状态(对话/画廊与视频后台轮询) -->
    <div class="lm-playground__body">
      <Transition :name="modeTransitionName" mode="out-in">
        <KeepAlive>
          <ChatWorkspace
            v-if="activeMode === 'chat'"
            ref="chatRef"
            key="chat"
            :models="chatModels"
            :initial-model="initialModel"
            :sender="sender"
            :quota-text="quotaText"
            :api-key-missing-reason="apiKeyMissingReason"
            :panel-open="isMobile && panelOpen"
            :code-base-url="codeBaseUrl"
            :draft-key="draftKey"
            @api-key-invalid="apiKeyErrorVisible = true"
          />
          <ImageWorkspace
            v-else-if="activeMode === 'image'"
            ref="imageRef"
            key="image"
            :models="imageModels"
            :initial-model="initialModel"
            :sender="imageSender"
            :enable-image-edit="enableImageEdit"
            :api-key-missing-reason="apiKeyMissingReason"
            :panel-open="isMobile && panelOpen"
            :code-base-url="codeBaseUrl"
            :draft-key="draftKey"
            @api-key-invalid="apiKeyErrorVisible = true"
            @running-change="(count) => (runningCounts.image = count)"
          >
            <template v-if="$slots['image-empty']" #mode-empty>
              <slot name="image-empty" />
            </template>
          </ImageWorkspace>
          <AudioWorkspace
            v-else-if="activeMode === 'audio'"
            ref="audioRef"
            key="audio"
            :models="audioModels"
            :initial-model="initialModel"
            :sender="audioSender"
            :api-key-missing-reason="apiKeyMissingReason"
            :panel-open="isMobile && panelOpen"
            :code-base-url="codeBaseUrl"
            :sub-mode-storage-key="audioSubModeKey"
            :api-key="apiKey"
            @api-key-invalid="apiKeyErrorVisible = true"
            @running-change="(count) => (runningCounts.audio = count)"
          >
            <template v-if="$slots['audio-empty']" #mode-empty>
              <slot name="audio-empty" />
            </template>
          </AudioWorkspace>
          <EmbeddingWorkspace
            v-else-if="activeMode === 'embedding'"
            ref="embeddingRef"
            key="embedding"
            :models="embeddingModels"
            :initial-model="initialModel"
            :sender="embeddingSender"
            :api-key-missing-reason="apiKeyMissingReason"
            :panel-open="isMobile && panelOpen"
            :code-base-url="codeBaseUrl"
            @api-key-invalid="apiKeyErrorVisible = true"
            @running-change="(count) => (runningCounts.embedding = count)"
          >
            <template v-if="$slots['embedding-empty']" #mode-empty>
              <slot name="embedding-empty" />
            </template>
          </EmbeddingWorkspace>
          <RerankWorkspace
            v-else-if="activeMode === 'rerank'"
            ref="rerankRef"
            key="rerank"
            :models="rerankModels"
            :initial-model="initialModel"
            :sender="rerankSender"
            :api-key-missing-reason="apiKeyMissingReason"
            :panel-open="isMobile && panelOpen"
            :code-base-url="codeBaseUrl"
            @api-key-invalid="apiKeyErrorVisible = true"
            @running-change="(count) => (runningCounts.rerank = count)"
          >
            <template v-if="$slots['rerank-empty']" #mode-empty>
              <slot name="rerank-empty" />
            </template>
          </RerankWorkspace>
          <VideoWorkspace
            v-else-if="activeMode === 'video'"
            ref="videoRef"
            key="video"
            :models="videoModels"
            :initial-model="initialModel"
            :sender="videoSender"
            :api-key-missing-reason="apiKeyMissingReason"
            :panel-open="isMobile && panelOpen"
            :code-base-url="codeBaseUrl"
            :draft-key="draftKey"
            @api-key-invalid="apiKeyErrorVisible = true"
            @running-change="(count) => (runningCounts.video = count)"
          >
            <template v-if="$slots['video-empty']" #mode-empty>
              <slot name="video-empty" />
            </template>
          </VideoWorkspace>
        </KeepAlive>
      </Transition>
    </div>

    <!-- 动态 SDK 代码预览弹窗 -->
    <CodePreviewModal v-model:show="codeModalShow" :snapshot="codeSnapshot" />
  </div>
</template>

<style scoped>
.lm-playground {
  display: flex;
  flex-direction: column;
  gap: 0;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.6rem;
}
.lm-playground__tabs {
  --n-tab-text-color-active: var(--c-primary-text);
  --n-tab-text-color-hover: var(--c-primary-text);
  --n-bar-color: rgb(var(--n-primary-color));
  flex-shrink: 0;
}
.lm-playground__tabs > :deep(.n-tabs-nav.n-tabs-nav--line-type.n-tabs-nav--top) {
  background-color: var(--c-fill-1);
  border-bottom: 1px solid var(--c-line-strong);
  border-radius: 0;
  padding: 0 2rem;
}
.lm-playground__tabs :deep(.n-tabs-nav__prefix) {
  padding-right: 1.2rem;
}
.lm-playground__tabs :deep(.n-tabs-nav__suffix) {
  padding-left: 1.6rem;
}
.lm-playground__tabs :deep(.n-tabs-pane-wrapper) {
  display: none;
}
.lm-playground__tab-label {
  display: inline-flex;
  align-items: center;
  gap: 0.6rem;
}
.lm-playground__tab-running {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.1rem 0.6rem;
  font-size: 1.1rem;
  font-weight: 500;
  line-height: 1.4;
  font-variant-numeric: tabular-nums;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
}
.lm-playground__tab-dot {
  width: 0.5rem;
  height: 0.5rem;
  background: rgb(var(--n-primary-color));
  border-radius: 50%;
  animation: lm-tab-pulse 1.5s infinite ease-in-out;
}
.lm-playground__tabs-extra {
  display: flex;
  align-items: center;
  gap: 1rem;
}
.lm-playground__divider {
  width: 1px;
  height: 1.6rem;
  background: var(--c-line-strong);
}
.lm-playground__key-bar {
  display: flex;
  align-items: center;
  gap: 0.8rem;
}
.lm-playground__label {
  font-size: 1.2rem;
  font-weight: 500;
  color: var(--c-secondary);
  white-space: nowrap;
}
.lm-playground__label--required::after {
  margin-left: 0.3rem;
  color: rgb(var(--n-error-color));
  content: "*";
}
.lm-playground__key-select {
  width: 20rem;
}
.lm-playground__key-empty {
  display: flex;
  align-items: center;
  gap: 0.8rem;
}
.lm-playground__hint {
  font-size: 1.2rem;
  color: var(--c-tertiary);
  white-space: nowrap;
}
.lm-playground__code-btn {
  font-weight: 500;
}
.lm-playground__body {
  flex: 1;
  min-height: 0;
  display: flex;
  overflow: hidden;
}
.lm-playground__mask {
  position: fixed;
  inset: 0;
  z-index: 2001;
  background: rgba(0, 0, 0, 0.4);
}
.lm-playground__panel-toggle {
  display: none;
}

/* 中等桌面视口(768px ~ 1360px,含 1280×800):收敛顶栏页签间距与左侧参数栏宽度,防止「重排调试」页签被裁切或右侧对话区被过度挤压 */
@media (min-width: 768px) and (max-width: 1360px) {
  .lm-playground__tabs {
    --n-tab-gap: 1.8rem;
  }
  .lm-playground__tabs > :deep(.n-tabs-nav.n-tabs-nav--line-type.n-tabs-nav--top) {
    padding: 0 1.2rem;
  }
  .lm-playground__tabs :deep(.n-tabs-nav__suffix) {
    padding-left: 1rem;
  }
  .lm-playground__key-select {
    width: 15rem;
  }
  .lm-playground__body :deep(.lm-playground__panel) {
    width: 24.4rem;
  }
  .lm-playground__body :deep(.lm-playground__panel-head) {
    padding: 0 1.4rem;
  }
  .lm-playground__body :deep(.lm-playground__panel-body) {
    padding: 1.4rem;
  }
}

@media (max-width: 767px) {
  .lm-playground {
    position: relative;
    border-radius: 0;
    border-inline: none;
  }
  .lm-playground__tabs > :deep(.n-tabs-nav.n-tabs-nav--line-type.n-tabs-nav--top) {
    padding: 0 1rem;
  }
  .lm-playground__tabs :deep(.n-tabs-nav__prefix) {
    padding-right: 0.6rem;
  }
  .lm-playground__tabs :deep(.n-tabs-nav__suffix) {
    padding-left: 0.8rem;
  }
  .lm-playground__panel-toggle {
    display: inline-flex;
  }
  .lm-playground__key-label, .lm-playground__code-label, .lm-playground__divider {
    display: none;
  }
  .lm-playground__key-select {
    width: 14rem;
  }
}

@keyframes lm-tab-pulse {
  0%, 100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.45;
    transform: scale(1.3);
  }
}
.lm-mode-next-enter-active,
.lm-mode-prev-enter-active {
  transition: opacity 0.18s cubic-bezier(0.22, 1, 0.36, 1), transform 0.18s cubic-bezier(0.22, 1, 0.36, 1);
}

.lm-mode-next-leave-active,
.lm-mode-prev-leave-active {
  transition: opacity 0.11s ease-in, transform 0.11s ease-in;
}

.lm-mode-next-enter-from {
  opacity: 0;
  transform: translateX(1rem);
}

.lm-mode-next-leave-to {
  opacity: 0;
  transform: translateX(-1rem);
}

.lm-mode-prev-enter-from {
  opacity: 0;
  transform: translateX(-1rem);
}

.lm-mode-prev-leave-to {
  opacity: 0;
  transform: translateX(1rem);
}

@media (prefers-reduced-motion: reduce) {
  .lm-mode-next-enter-active,
  .lm-mode-next-leave-active,
  .lm-mode-prev-enter-active,
  .lm-mode-prev-leave-active {
    transition-duration: 0.01ms !important;
  }
}
</style>
