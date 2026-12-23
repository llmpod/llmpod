<script setup lang="ts">
import { message, useConfirm } from '@repo/hooks'
import {
  ArrowDownOutline,
  ArrowUndoOutline,
  ImageOutline,
  SendOutline,
  StopOutline,
  TrashBinOutline,
} from '@vicons/ionicons5'
import {
  NButton,
  NIcon,
  NInput,
  NInputNumber,
  NScrollbar,
  NSlider,
  NSwitch,
  NTag,
  NTooltip,
} from 'naive-ui'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import LmSelect from '../../form/LmSelect.vue'
import MessageItem from './MessageItem.vue'
import { PLAYGROUND_PRESETS } from '../presets'
import { buildChatCodeSnapshot } from '../shared/code-snippets'
import { renderModelOptionLabel } from '../shared/model-option'
import { PLAYGROUND_REASONING_EFFORT_OPTIONS } from '../types'
import type {
  PlaygroundChatSender,
  PlaygroundCodeSnapshot,
  PlaygroundModelOption,
} from '../types'
import { applyModelDefaults, PLAYGROUND_DEFAULT_SAMPLING, usePlayground } from './usePlayground'

interface Props {
  /** 当前模态(文本对话)的模型选项。 */
  models: PlaygroundModelOption[]
  initialModel?: string | null
  sender: PlaygroundChatSender
  quotaText?: string
  /** API Key 未满足时的拦截文案(null 表示无需校验或已选中)。 */
  apiKeyMissingReason?: string | null
  /** 窄屏抽屉是否展开(由壳层 LmPlayground 统一驱动)。 */
  panelOpen?: boolean
  /** 代码预览弹窗的接口基址。 */
  codeBaseUrl?: string
  /** 未发送输入草稿的 sessionStorage key(按平台前缀隔离)。 */
  draftKey?: string
}

const props = withDefaults(defineProps<Props>(), {
  initialModel: null,
  quotaText: '',
  apiKeyMissingReason: null,
  panelOpen: false,
  codeBaseUrl: 'https://your-gateway/v1',
  draftKey: undefined,
})

const emit = defineEmits<{
  'api-key-invalid': []
}>()

const {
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
} = usePlayground({
  sender: props.sender,
  onError: (msg) => message.error(msg),
  draftKey: props.draftKey,
})

/** 存在非默认对话/待发图片/生成中任务时,清空前二次确认防误触。 */
const hasConversation = computed(
  () =>
    sending.value ||
    pendingImages.value.length > 0 ||
    messages.value.length !== 2 ||
    messages.value[0]?.role !== 'user' ||
    messages.value[0]?.content !== '你好' ||
    messages.value[1]?.role !== 'assistant' ||
    messages.value[1]?.content !== '你好，请问有什么可以帮助您的吗？',
)

async function handleClearClick() {
  if (hasConversation.value) {
    try {
      await useConfirm({
        title: '清空对话',
        content: '确定清空当前全部对话记录与待发送图片吗？',
        confirmText: '清空',
        cancelText: '取消',
      })
    } catch {
      return
    }
  }
  clear()
  stickToBottom.value = true
}

// 初始选中:优先 initialModel(路由参数),未匹配/未传回退第一个模型
watch(
  [() => props.models, () => props.initialModel],
  ([models, initialModel]) => {
    if (models.length === 0) return
    if (params.model !== '' && models.some((model) => model.value === params.model)) return
    const preferred =
      initialModel && models.some((model) => model.value === initialModel)
        ? initialModel
        : models[0].value
    params.model = preferred
  },
  { immediate: true },
)

const currentModelOption = computed(() =>
  props.models.find((model) => model.value === params.model),
)

watch(
  () => params.model,
  () => {
    applyModelDefaults(params, currentModelOption.value)
  },
  { immediate: true },
)

/** 「最大 Token」输入上限:固定值,不随模型上下文变化。 */
const PLAYGROUND_MAX_TOKENS_LIMIT = 131072

function resetParams() {
  Object.assign(params, PLAYGROUND_DEFAULT_SAMPLING)
  message.success('参数已重置')
}

// ===== 消息滚动:贴近底部时自动跟随,用户上滑回看不强制拉底 =====
const scrollbarRef = ref<InstanceType<typeof NScrollbar>>()
const stickToBottom = ref(true)
let scrollRafId: number | null = null

function handleMessagesScroll(event: Event) {
  const el = event.target as HTMLElement
  stickToBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 60
}

function scheduleScrollToBottom() {
  if (!stickToBottom.value || scrollRafId !== null) return
  const run = () => {
    scrollRafId = null
    if (!stickToBottom.value) return
    void nextTick(() => scrollbarRef.value?.scrollTo({ top: Number.MAX_SAFE_INTEGER }))
  }
  if (typeof requestAnimationFrame === 'function') {
    scrollRafId = requestAnimationFrame(run)
  } else {
    run()
  }
}

function scrollToBottomNow() {
  stickToBottom.value = true
  scrollbarRef.value?.scrollTo({ top: Number.MAX_SAFE_INTEGER, behavior: 'smooth' })
}

watch(
  () => {
    const list = messages.value
    const last = list[list.length - 1]
    return `${list.length}:${last?.id ?? 0}:${last?.content.length ?? 0}:${last?.reasoning.length ?? 0}:${last?.status ?? ''}`
  },
  scheduleScrollToBottom,
)

// ===== 输入区:图片粘贴/拖拽/点击选择 =====
const dragging = ref(false)
let dragDepth = 0
const fileInputRef = ref<HTMLInputElement | null>(null)

function handleDragEnter() {
  dragDepth += 1
  dragging.value = true
}

function handleDragLeave() {
  dragDepth = Math.max(0, dragDepth - 1)
  if (dragDepth === 0) dragging.value = false
}

function openImagePicker() {
  fileInputRef.value?.click()
}

function handleFileSelect(event: Event) {
  const inputEl = event.target as HTMLInputElement
  const files = Array.from(inputEl.files ?? [])
  if (files.length) addImageFiles(files)
  // 清空 value:允许连续选择同一张图片
  inputEl.value = ''
}

function handlePaste(event: ClipboardEvent) {
  const files = Array.from(event.clipboardData?.files ?? []).filter((file) =>
    file.type.startsWith('image/'),
  )
  if (files.length) {
    event.preventDefault()
    addImageFiles(files)
  }
}

function handleDrop(event: DragEvent) {
  dragDepth = 0
  dragging.value = false
  const files = Array.from(event.dataTransfer?.files ?? [])
  if (files.length) addImageFiles(files)
}

// ===== 发送校验(优先级:模型 → API Key → 输入内容) =====
const sendDisabledReason = computed<string | null>(() => {
  if (params.model === '') return '请先选择模型'
  if (props.apiKeyMissingReason) return props.apiKeyMissingReason
  if (input.value.trim() === '' && pendingImages.value.length === 0) return '请输入消息内容'
  return null
})
const canSend = computed(() => sendDisabledReason.value === null)

const fieldErrorVisible = ref(false)
const modelInvalid = computed(() => fieldErrorVisible.value && params.model === '')

watch(canSend, (value) => {
  if (value) fieldErrorVisible.value = false
})

const hoveringSend = ref(false)
const sendTipPulse = ref(false)
let sendTipTimer: ReturnType<typeof setTimeout> | undefined

const sendTipShow = computed(
  () => sendDisabledReason.value !== null && (hoveringSend.value || sendTipPulse.value),
)

function flashSendTip() {
  fieldErrorVisible.value = true
  if (props.apiKeyMissingReason) emit('api-key-invalid')
  sendTipPulse.value = true
  clearTimeout(sendTipTimer)
  sendTipTimer = setTimeout(() => {
    sendTipPulse.value = false
  }, 1600)
}

onBeforeUnmount(() => {
  clearTimeout(sendTipTimer)
  if (scrollRafId !== null && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(scrollRafId)
    scrollRafId = null
  }
})

function handleInputKeydown(event: KeyboardEvent) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    if (canSend.value) send()
    else flashSendTip()
  }
}

function handleSendClick() {
  if (canSend.value) send()
  else flashSendTip()
}

/** 供壳层「查看代码」弹窗读取当前参数快照(含 cURL / Python / Node.js / Fetch / Anthropic)。 */
function getCodeSnapshot(): PlaygroundCodeSnapshot {
  return buildChatCodeSnapshot(params, input.value, props.codeBaseUrl)
}

defineExpose({ getCodeSnapshot })
</script>

<template>
  <div class="lm-chat-studio">
    <!-- 左侧:对话参数配置面板(窄屏转抽屉) -->
    <aside class="lm-playground__panel" :class="{ 'lm-playground__panel--open': panelOpen }">
      <div class="lm-playground__panel-head">
        <h3 class="lm-playground__panel-title">对话参数</h3>
        <n-button quaternary size="tiny" @click="resetParams">
          <template #icon>
            <n-icon :component="ArrowUndoOutline" />
          </template>
          重置
        </n-button>
      </div>

      <div class="lm-playground__panel-body">
        <div class="lm-playground__field">
        <span class="lm-playground__label lm-playground__label--required">模型</span>
        <LmSelect
          v-model:value="params.model"
          :options="models"
          :render-label="renderModelOptionLabel"
          :status="modelInvalid ? 'error' : undefined"
          :placeholder="models.length ? '请选择对话模型' : '暂无可用对话模型'"
          filterable
        />
        <div v-if="currentModelOption?.tags?.length" class="lm-chat-studio__caps">
          <span
            v-for="tag in currentModelOption.tags"
            :key="tag"
            class="lm-chat-studio__cap-tag"
          >
            {{ tag }}
          </span>
        </div>
      </div>

      <div class="lm-playground__field lm-playground__field--row">
        <div class="lm-playground__label-row">
          <span class="lm-playground__label">流式输出</span>
          <n-switch v-model:value="params.stream" size="small" />
        </div>
        <span class="lm-playground__hint">关闭后等待完整响应一次性返回</span>
      </div>

      <div class="lm-playground__field">
        <span class="lm-playground__label">思考强度</span>
        <LmSelect
          v-model:value="params.reasoningEffort"
          :options="PLAYGROUND_REASONING_EFFORT_OPTIONS"
        />
      </div>

      <div class="lm-playground__group-title">采样参数</div>

      <div class="lm-playground__field">
        <div class="lm-playground__label-row">
          <span class="lm-playground__label">温度 Temperature</span>
          <span class="lm-playground__value">{{ params.temperature.toFixed(2) }}</span>
        </div>
        <n-slider v-model:value="params.temperature" :min="0" :max="2" :step="0.05" />
      </div>

      <div class="lm-playground__field">
        <div class="lm-playground__label-row">
          <span class="lm-playground__label">Top P</span>
          <span class="lm-playground__value">{{ params.topP.toFixed(2) }}</span>
        </div>
        <n-slider v-model:value="params.topP" :min="0" :max="1" :step="0.05" />
      </div>

      <div class="lm-playground__field">
        <span class="lm-playground__label">最大输出 Token</span>
        <n-input-number
          v-model:value="params.maxTokens"
          class="lm-playground__number"
          :min="1"
          :max="PLAYGROUND_MAX_TOKENS_LIMIT"
          :step="256"
          :show-button="false"
          placeholder="4096"
        >
          <template #suffix>tokens</template>
        </n-input-number>
      </div>

      <div class="lm-playground__group-title">系统提示词</div>

      <div class="lm-playground__field">
        <div class="lm-playground__presets">
          <n-tag
            v-for="preset in PLAYGROUND_PRESETS"
            :key="preset.label"
            class="lm-playground__preset"
            :bordered="false"
            :type="params.systemPrompt === preset.prompt ? 'primary' : 'default'"
            size="small"
            @click="params.systemPrompt = preset.prompt"
          >
            {{ preset.label }}
          </n-tag>
        </div>
        <n-input
          v-model:value="params.systemPrompt"
          type="textarea"
          class="lm-playground__system"
          :autosize="{ minRows: 3, maxRows: 8 }"
          placeholder="设定模型的角色与行为,如:你是一名资深程序员..."
        />
      </div>
      </div>
    </aside>

    <!-- 右侧:对话区 -->
    <section
      class="lm-playground__chat"
      :class="{ 'lm-playground__chat--dragging': dragging }"
      @dragenter.prevent="handleDragEnter"
      @dragover.prevent
      @dragleave="handleDragLeave"
      @drop.prevent="handleDrop"
    >
      <header class="lm-playground__chat-header">
        <div class="lm-chat-studio__header-left">
          <span v-if="params.model" class="lm-chat-studio__model-name">{{ params.model }}</span>
          <span v-if="quotaText" class="lm-playground__quota">{{ quotaText }}</span>
        </div>
        <div class="lm-playground__chat-actions">
          <n-button quaternary size="small" @click="handleClearClick">
            <template #icon>
              <n-icon :component="TrashBinOutline" />
            </template>
            清空
          </n-button>
        </div>
      </header>

      <div class="lm-playground__messages-wrap">
        <n-scrollbar
          ref="scrollbarRef"
          class="lm-playground__messages"
          @scroll="handleMessagesScroll"
        >
          <div class="lm-playground__messages-inner">
            <MessageItem
              v-for="item in messages"
              :key="item.id"
              :message="item"
              :streaming="sending && item.status === 'streaming'"
              :actions-disabled="sending"
              @delete="removeMessage(item)"
              @resend="(content) => resendMessage(item, content)"
              @regenerate="regenerateMessage(item)"
            />
          </div>
        </n-scrollbar>

        <button
          v-if="!stickToBottom && messages.length > 0"
          type="button"
          class="lm-playground__scroll-bottom"
          aria-label="回到底部"
          @click="scrollToBottomNow"
        >
          <n-icon :size="14" :component="ArrowDownOutline" />
          <span>回到底部</span>
        </button>
      </div>

      <footer class="lm-playground__composer">
        <input
          ref="fileInputRef"
          type="file"
          accept="image/*"
          multiple
          class="lm-playground__file-input"
          @change="handleFileSelect"
        />
        <div v-if="pendingImages.length" class="lm-playground__pending">
          <div
            v-for="(image, index) in pendingImages"
            :key="index"
            class="lm-playground__pending-item"
          >
            <img :src="image" alt="待发送图片" decoding="async" />
            <button
              type="button"
              class="lm-playground__pending-remove"
              @click="removePendingImage(index)"
            >
              ×
            </button>
          </div>
        </div>

        <n-input
          v-model:value="input"
          type="textarea"
          class="lm-playground__input"
          :autosize="{ minRows: 2, maxRows: 8 }"
          :placeholder="
            sending
              ? '生成中,可先编辑下一条...'
              : '输入消息,Enter 发送,Shift+Enter 换行,支持粘贴图片'
          "
          @keydown="handleInputKeydown"
          @paste="handlePaste"
        >
          <template #suffix>
            <div class="lm-playground__composer-actions">
              <button
                type="button"
                class="lm-playground__upload-btn"
                title="上传图片"
                aria-label="上传图片"
                @click="openImagePicker"
              >
                <n-icon :size="18" :component="ImageOutline" />
              </button>
              <button
                v-if="sending"
                type="button"
                class="lm-playground__send-btn lm-playground__send-btn--stop"
                title="停止生成"
                @click="stop"
              >
                <n-icon :component="StopOutline" />
              </button>
              <n-tooltip v-else :show="sendTipShow" placement="top">
                <template #trigger>
                  <span
                    class="lm-playground__send-wrap"
                    @mouseenter="hoveringSend = !canSend"
                    @mouseleave="hoveringSend = false"
                  >
                    <button
                      type="button"
                      class="lm-playground__send-btn"
                      :class="{ 'lm-playground__send-btn--disabled': !canSend }"
                      :title="canSend ? '发送' : undefined"
                      @click="handleSendClick"
                    >
                      <n-icon :component="SendOutline" />
                    </button>
                  </span>
                </template>
                {{ sendDisabledReason }}
              </n-tooltip>
            </div>
          </template>
        </n-input>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.lm-chat-studio {
  display: flex;
  flex: 1;
  gap: 0;
  min-width: 0;
  min-height: 0;
  height: 100%;
}
.lm-chat-studio__caps {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.lm-chat-studio__cap-tag {
  padding: 0.1rem 0.6rem;
  font-size: 1.15rem;
  line-height: 1.5;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.lm-chat-studio__header-left {
  display: flex;
  align-items: center;
  gap: 1rem;
  min-width: 0;
}
.lm-chat-studio__model-name {
  font-size: 1.3rem;
  font-weight: 600;
  color: var(--c-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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
  padding: 1.6rem 2rem;
  overflow-y: auto;
}
.lm-playground__panel-title {
  margin: 0;
  font-size: 1.4rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-playground__group-title {
  padding: 1.4rem 0 0.8rem;
  margin-top: 0.6rem;
  font-size: 1.2rem;
  font-weight: 500;
  color: var(--c-secondary);
  border-top: 1px solid var(--c-line);
}
.lm-playground__field {
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
  margin-bottom: 1.5rem;
}
.lm-playground__field--row {
  gap: 0.4rem;
}
.lm-playground__label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.lm-playground__label {
  font-size: 1.3rem;
  font-weight: 500;
  color: var(--c-default);
}
.lm-playground__label--required::after {
  margin-left: 0.4rem;
  color: rgb(var(--n-error-color));
  content: "*";
}
.lm-playground__value {
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-secondary);
}
.lm-playground__hint {
  font-size: 1.2rem;
  color: var(--c-tertiary);
}
.lm-playground__number {
  width: 100%;
}
.lm-playground__presets {
  display: flex;
  flex-wrap: wrap;
  gap: 0.6rem;
}
.lm-playground__preset {
  cursor: pointer;
}
.lm-playground__system :deep(textarea) {
  resize: none;
}
.lm-playground__chat {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--c-fill-1);
  border-radius: 0;
  outline: 2px dashed transparent;
  outline-offset: -0.8rem;
  transition: outline-color 0.2s ease;
}
.lm-playground__chat--dragging {
  outline-color: rgb(var(--n-primary-color));
}
.lm-playground__chat-header {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  height: 4rem;
  padding: 0 2rem;
  border-bottom: 1px solid var(--c-line);
}
.lm-playground__quota {
  font-size: 1.2rem;
  color: var(--c-secondary);
}
.lm-playground__chat-actions {
  display: flex;
  gap: 0.8rem;
  flex-shrink: 0;
}
.lm-playground__messages-wrap {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}
.lm-playground__messages {
  flex: 1;
  min-height: 0;
}
.lm-playground__scroll-bottom {
  position: absolute;
  bottom: 1.2rem;
  left: 50%;
  z-index: 2;
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  height: 3rem;
  padding: 0 1.2rem;
  font-size: 1.2rem;
  color: var(--c-strong);
  cursor: pointer;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  border-radius: 99rem;
  box-shadow: 0 0.4rem 1.2rem rgba(0, 0, 0, 0.12);
  transform: translateX(-50%);
  transition: border-color 0.15s ease, color 0.15s ease;
}
.lm-playground__scroll-bottom:hover, .lm-playground__scroll-bottom:focus-visible {
  color: var(--c-primary-text);
  border-color: var(--c-primary-edge);
}
.lm-playground__scroll-bottom:focus-visible {
  outline: 2px solid rgba(var(--n-primary-color), 0.45);
  outline-offset: 1px;
}
.lm-playground__messages-inner {
  max-width: 96rem;
  padding: 2rem;
  margin: 0 auto;
}
.lm-playground__composer {
  padding: 1.4rem 2rem 1.6rem;
  border-top: 1px solid var(--c-line);
}
.lm-playground__file-input {
  display: none;
}
.lm-playground__composer-actions {
  display: inline-flex;
  align-items: center;
  gap: 0.6rem;
}
.lm-playground__upload-btn {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 3.2rem;
  height: 3.2rem;
  padding: 0;
  color: var(--c-icon);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: 50%;
  transition: color 0.15s ease, background-color 0.15s ease;
}
.lm-playground__upload-btn:hover, .lm-playground__upload-btn:focus-visible {
  color: var(--c-strong);
  background: var(--c-fill-4);
}
.lm-playground__upload-btn:focus-visible {
  outline: 2px solid rgba(var(--n-primary-color), 0.45);
  outline-offset: 1px;
}
.lm-playground__pending {
  display: flex;
  flex-wrap: wrap;
  gap: 0.8rem;
  margin-bottom: 1rem;
}
.lm-playground__pending-item {
  position: relative;
  width: 6.4rem;
  height: 6.4rem;
  overflow: hidden;
  border: 1px solid var(--c-line-strong);
  border-radius: 0.8rem;
}
.lm-playground__pending-item img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.lm-playground__pending-remove {
  position: absolute;
  top: 0;
  right: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 2rem;
  height: 2rem;
  font-size: 1.4rem;
  line-height: 1;
  color: var(--c-inverse);
  cursor: pointer;
  background: rgba(0, 0, 0, 0.55);
  border: none;
  border-radius: 0 0 0 0.6rem;
}
.lm-playground__input :deep(textarea) {
  resize: none;
}
.lm-playground__send-wrap {
  display: inline-flex;
}
.lm-playground__send-btn {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 3.2rem;
  height: 3.2rem;
  padding: 0;
  font-size: 1.6rem;
  color: var(--c-inverse);
  cursor: pointer;
  background: rgb(var(--n-primary-color));
  border: none;
  border-radius: 50%;
  transition: opacity 0.2s ease;
}
.lm-playground__send-btn:hover:not(.lm-playground__send-btn--disabled) {
  opacity: 0.85;
}
.lm-playground__send-btn--disabled {
  cursor: not-allowed;
  opacity: 0.4;
}
.lm-playground__send-btn--stop {
  background: rgb(var(--n-error-color));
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
</style>
