<script setup lang="ts">
import { CloseOutline, CloudUploadOutline } from '@vicons/ionicons5'
import { NIcon } from 'naive-ui'
import { ref } from 'vue'

interface Props {
  /** 已选图片预览地址(objectURL / dataURL / http URL)。 */
  previewUrl: string | null
  /** 主标题,如「参考底图」「首帧」「尾帧」。 */
  title: string
  /** 副提示文案。 */
  subtitle?: string
  /** 紧凑模式(用于视频首尾帧并排双槽位)。 */
  compact?: boolean
  /** 全局无可用模型时的禁用态。 */
  disabled?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  subtitle: '点击或拖拽图片',
  compact: false,
  disabled: false,
})

const emit = defineEmits<{
  select: [file: File]
  clear: []
}>()

const inputRef = ref<HTMLInputElement | null>(null)
const dragging = ref(false)

function openPicker() {
  if (props.disabled) return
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
  if (!props.disabled) dragging.value = true
}

function handleDrop(event: DragEvent) {
  dragging.value = false
  if (props.disabled) return
  const file = event.dataTransfer?.files?.[0]
  if (file) emit('select', file)
}
</script>

<template>
  <div
    class="lm-upload-slot"
    :class="{
      'lm-upload-slot--compact': compact,
      'lm-upload-slot--dragging': dragging && !disabled,
      'lm-upload-slot--filled': Boolean(previewUrl),
      'lm-upload-slot--disabled': disabled,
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
    <input
      ref="inputRef"
      type="file"
      accept="image/*"
      :disabled="disabled"
      class="lm-upload-slot__input"
      @change="handleFileChange"
    />

    <template v-if="previewUrl">
      <img :src="previewUrl" :alt="title" class="lm-upload-slot__img" decoding="async" />
      <span class="lm-upload-slot__badge">{{ title }}</span>
      <button
        v-if="!disabled"
        type="button"
        class="lm-upload-slot__clear"
        title="移除图片"
        @click.stop="emit('clear')"
      >
        <n-icon :component="CloseOutline" />
      </button>
    </template>

    <div v-else class="lm-upload-slot__placeholder">
      <n-icon :component="CloudUploadOutline" class="lm-upload-slot__icon" />
      <span class="lm-upload-slot__title">{{ title }}</span>
      <span v-if="subtitle" class="lm-upload-slot__sub">{{ subtitle }}</span>
    </div>
  </div>
</template>

<style scoped>
.lm-upload-slot {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  min-height: 11.2rem;
  overflow: hidden;
  cursor: pointer;
  background: var(--c-fill-4);
  border: 1px dashed var(--c-line-strong);
  border-radius: 0.8rem;
  transition: border-color 0.2s ease, background-color 0.2s ease;
}
.lm-upload-slot--compact {
  min-height: 8.6rem;
}
.lm-upload-slot:hover:not(.lm-upload-slot--disabled),
.lm-upload-slot:focus-visible:not(.lm-upload-slot--disabled),
.lm-upload-slot--dragging {
  outline: none;
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
}
.lm-upload-slot--disabled {
  cursor: not-allowed;
  opacity: 0.55;
}
.lm-upload-slot--filled {
  height: 11.2rem;
  border-style: solid;
  background: var(--c-terminal-bg);
}
.lm-upload-slot--compact.lm-upload-slot--filled {
  height: 8.6rem;
}
.lm-upload-slot__input {
  display: none;
}
.lm-upload-slot__placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.3rem;
  padding: 0.9rem 1rem;
  text-align: center;
}
.lm-upload-slot__icon {
  font-size: 2rem;
  color: var(--c-icon);
}
.lm-upload-slot__title {
  font-size: 1.3rem;
  font-weight: 500;
  line-height: 1.35;
  color: var(--c-default);
}
.lm-upload-slot__sub {
  font-size: 1.1rem;
  line-height: 1.45;
  color: var(--c-tertiary);
}
.lm-upload-slot__img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.lm-upload-slot__badge {
  position: absolute;
  bottom: 0.6rem;
  left: 0.6rem;
  padding: 0.2rem 0.6rem;
  font-size: 1.1rem;
  color: var(--c-terminal-text);
  background: rgba(0, 0, 0, 0.65);
  border-radius: 0.4rem;
}
.lm-upload-slot__clear {
  position: absolute;
  top: 0.5rem;
  right: 0.5rem;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 2.2rem;
  height: 2.2rem;
  padding: 0;
  font-size: 1.4rem;
  color: var(--c-terminal-text);
  cursor: pointer;
  background: rgba(0, 0, 0, 0.62);
  border: none;
  border-radius: 50%;
  transition: background-color 0.2s ease;
}
.lm-upload-slot__clear:hover {
  background: rgba(0, 0, 0, 0.82);
}
</style>
