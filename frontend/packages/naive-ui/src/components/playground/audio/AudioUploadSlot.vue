<script setup lang="ts">
import { CloseOutline, CloudUploadOutline, MicOutline, MusicalNotesOutline, StopOutline } from '@vicons/ionicons5'
import { NButton, NIcon } from 'naive-ui'
import { ref } from 'vue'
import AudioPlayerBar from './AudioPlayerBar.vue'

interface Props {
  /** 已选/已录制的音频预览 URL。 */
  audioUrl: string | null
  /** 音频文件名。 */
  fileName?: string
  /** 占位标题。 */
  title?: string
  /** 占位副文案。 */
  subtitle?: string
  /** 是否正在麦克风录音。 */
  recording?: boolean
  /** 已录音时长文案(mm:ss)。 */
  recordingDurationText?: string
  /** 全局无可用模型时的禁用态。 */
  disabled?: boolean
  /** 是否允许麦克风现场录制(语音合成参考音频本地模式传 false 隐藏录制按钮)。 */
  allowRecord?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  fileName: '',
  title: '上传参考人声样本',
  subtitle: '点击或拖拽 3~15 秒清晰无背景音人声',
  recording: false,
  recordingDurationText: '00:00',
  disabled: false,
  allowRecord: true,
})

const emit = defineEmits<{
  select: [file: File]
  clear: []
  'toggle-record': []
}>()

const inputRef = ref<HTMLInputElement | null>(null)
const dragging = ref(false)

function openPicker() {
  if (props.disabled || props.recording) return
  inputRef.value?.click()
}

function handleFileChange(event: Event) {
  if (props.disabled) return
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) emit('select', file)
  input.value = ''
}

function handleDragOver() {
  if (!props.disabled && !props.recording) dragging.value = true
}

function handleDrop(event: DragEvent) {
  dragging.value = false
  if (props.disabled || props.recording) return
  const file = event.dataTransfer?.files?.[0]
  if (file) emit('select', file)
}
</script>

<template>
  <div class="lm-audio-slot-wrap">
    <input
      ref="inputRef"
      type="file"
      accept="audio/*,.mp3,.wav,.m4a,.ogg,.webm,.flac,.aac"
      :disabled="disabled"
      class="lm-audio-slot__input"
      @change="handleFileChange"
    />

    <!-- 已附带音频样本：文件名 + 迷你主题联动播放器 + 移除 -->
    <div
      v-if="audioUrl"
      class="lm-audio-slot lm-audio-slot--filled"
      :class="{ 'lm-audio-slot--disabled': disabled }"
    >
      <div class="lm-audio-slot__file-row">
        <n-icon :component="MusicalNotesOutline" class="lm-audio-slot__file-icon" />
        <span class="lm-audio-slot__file-name" :title="fileName">{{ fileName || '参考音频' }}</span>
        <button
          v-if="!disabled"
          type="button"
          class="lm-audio-slot__clear"
          title="移除样本"
          aria-label="移除参考音频"
          @click="emit('clear')"
        >
          <n-icon :component="CloseOutline" />
        </button>
      </div>
      <AudioPlayerBar :src="audioUrl" compact :disabled="disabled" />
    </div>

    <!-- 空槽位：对齐 MediaUploadSlot 的轻灰虚线框 -->
    <div
      v-else
      class="lm-audio-slot"
      :class="{
        'lm-audio-slot--dragging': dragging && !disabled,
        'lm-audio-slot--disabled': disabled,
      }"
      role="button"
      :tabindex="disabled ? -1 : 0"
      :aria-disabled="disabled"
      @click="openPicker"
      @keydown.enter.prevent="openPicker"
      @dragover.prevent="handleDragOver"
      @dragleave="dragging = false"
      @drop.prevent="handleDrop"
    >
      <div class="lm-audio-slot__placeholder">
        <n-icon :component="CloudUploadOutline" class="lm-audio-slot__icon" />
        <span class="lm-audio-slot__title">{{ title }}</span>
        <span v-if="subtitle" class="lm-audio-slot__sub">{{ subtitle }}</span>
      </div>
    </div>

    <!-- 槽位下方紧凑工具条：直接支持麦克风现场录制或更换文件 -->
    <div v-if="allowRecord || audioUrl" class="lm-audio-slot__actions">
      <n-button
        v-if="allowRecord"
        size="tiny"
        :type="recording ? 'error' : 'default'"
        :secondary="recording"
        :quaternary="!recording"
        :disabled="disabled"
        @click="emit('toggle-record')"
      >
        <template #icon>
          <n-icon :component="recording ? StopOutline : MicOutline" />
        </template>
        {{ recording ? `停止录制 (${recordingDurationText})` : '现场录制' }}
      </n-button>
      <n-button
        v-if="audioUrl"
        size="tiny"
        quaternary
        :disabled="disabled || recording"
        @click="openPicker"
      >
        更换样本
      </n-button>
    </div>
  </div>
</template>

<style scoped>
.lm-audio-slot-wrap {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
}
.lm-audio-slot__input {
  display: none;
}
.lm-audio-slot {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  min-height: 9.2rem;
  cursor: pointer;
  background: var(--c-fill-4);
  border: 1px dashed var(--c-line-strong);
  border-radius: 0.8rem;
  transition: border-color 0.2s ease, background-color 0.2s ease;
}
.lm-audio-slot:hover:not(.lm-audio-slot--disabled):not(.lm-audio-slot--filled),
.lm-audio-slot--dragging {
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
}
.lm-audio-slot--filled {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 0.7rem;
  min-height: 0;
  padding: 0.9rem 1rem;
  cursor: default;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
}
.lm-audio-slot--disabled {
  cursor: not-allowed;
  background: var(--c-fill-2);
  border-color: var(--c-line);
}
.lm-audio-slot__placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.3rem;
  padding: 1rem 0.8rem;
  text-align: center;
}
.lm-audio-slot__icon {
  font-size: 2rem;
  color: var(--c-icon);
}
.lm-audio-slot--disabled .lm-audio-slot__icon,
.lm-audio-slot--disabled .lm-audio-slot__title,
.lm-audio-slot--disabled .lm-audio-slot__sub {
  color: var(--c-disabled);
}
.lm-audio-slot__title {
  font-size: 1.25rem;
  font-weight: 500;
  color: var(--c-default);
}
.lm-audio-slot__sub {
  font-size: 1.1rem;
  line-height: 1.45;
  color: var(--c-tertiary);
}
.lm-audio-slot__file-row {
  display: flex;
  align-items: center;
  gap: 0.55rem;
  min-width: 0;
}
.lm-audio-slot__file-icon {
  flex-shrink: 0;
  font-size: 1.5rem;
  color: var(--c-icon);
}
.lm-audio-slot__file-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: 1.25rem;
  font-weight: 500;
  color: var(--c-strong);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-audio-slot__clear {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 2.2rem;
  height: 2.2rem;
  padding: 0;
  font-size: 1.4rem;
  color: var(--c-icon);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: 0.4rem;
  transition: color 0.15s ease, background-color 0.15s ease;
}
.lm-audio-slot__clear:hover {
  color: var(--c-strong);
  background: var(--c-fill-4);
}
.lm-audio-slot__actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
}
</style>
