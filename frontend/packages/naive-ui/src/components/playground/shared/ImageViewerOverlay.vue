<script setup lang="ts">
import {
  AddOutline,
  ChevronBackOutline,
  ChevronForwardOutline,
  CloseOutline,
  DownloadOutline,
  RefreshOutline,
  RemoveOutline,
  ScanOutline,
} from '@vicons/ionicons5'
import { NIcon } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  IMAGE_VIEWER_MAX_SCALE,
  IMAGE_VIEWER_MIN_SCALE,
  formatImageViewerScale,
  normalizeImageViewerIndex,
  stepImageViewerScale,
  toggleDoubleClickScale,
} from './image-viewer'

interface ImageViewerImage {
  id: string
  url: string
  alt?: string
  size?: string
  fileName?: string
}

interface Props {
  show: boolean
  images: ReadonlyArray<ImageViewerImage>
  currentIndex?: number
}

const props = withDefaults(defineProps<Props>(), {
  currentIndex: 0,
})

const emit = defineEmits<{
  'update:show': [value: boolean]
  'update:currentIndex': [index: number]
  'download': [index: number]
}>()

/** 当前图片在 images 中的安全索引(无图片时为 0)。 */
const safeIndex = computed(() => {
  const total = props.images.length
  if (total <= 0) return 0
  return normalizeImageViewerIndex(props.currentIndex ?? 0, total)
})

/** 当前展示的图片;images 为空时为 undefined。 */
const currentImage = computed<ImageViewerImage | undefined>(
  () => props.images[safeIndex.value],
)

const scale = ref(1)
const rotate = ref(0)
const offsetX = ref(0)
const offsetY = ref(0)
const dragging = ref(false)

/** 图片内联变换:平移 + 缩放 + 旋转。 */
const imageStyle = computed(() => ({
  transform: `translate3d(${offsetX.value}px, ${offsetY.value}px, 0) scale(${scale.value}) rotate(${rotate.value}deg)`,
}))

const canZoomOut = computed(() => scale.value > IMAGE_VIEWER_MIN_SCALE)
const canZoomIn = computed(() => scale.value < IMAGE_VIEWER_MAX_SCALE)

const hasMultipleImages = computed(() => props.images.length > 1)
const metaVisible = computed(
  () => Boolean(currentImage.value?.size) || hasMultipleImages.value,
)

// ===== 视图变换操作 =====
function resetView() {
  scale.value = 1
  rotate.value = 0
  offsetX.value = 0
  offsetY.value = 0
}

function zoomIn() {
  scale.value = stepImageViewerScale(scale.value, 'in')
}

function zoomOut() {
  scale.value = stepImageViewerScale(scale.value, 'out')
}

function rotateLeft() {
  rotate.value -= 90
}

function rotateRight() {
  rotate.value += 90
}

function handleWheel(event: WheelEvent) {
  if (event.deltaY === 0) return
  scale.value = stepImageViewerScale(scale.value, event.deltaY < 0 ? 'in' : 'out')
}

function handleDoubleClick() {
  const nextScale = toggleDoubleClickScale(scale.value)
  scale.value = nextScale
  if (nextScale === 1) {
    offsetX.value = 0
    offsetY.value = 0
  }
}

// ===== 拖拽平移 =====
interface DragState {
  startX: number
  startY: number
  originX: number
  originY: number
  moved: boolean
}

let dragState: DragState | null = null
let suppressClickAfterDrag = false
let suppressClickTimer: ReturnType<typeof setTimeout> | undefined

function removeDragListeners() {
  if (typeof window === 'undefined') return
  window.removeEventListener('mousemove', handleWindowMouseMove)
  window.removeEventListener('mouseup', handleWindowMouseUp)
}

function handleWindowMouseMove(event: MouseEvent) {
  if (!dragState) return
  const dx = event.clientX - dragState.startX
  const dy = event.clientY - dragState.startY
  if (dx !== 0 || dy !== 0) dragState.moved = true
  offsetX.value = dragState.originX + dx
  offsetY.value = dragState.originY + dy
}

function handleWindowMouseUp() {
  const moved = dragState?.moved ?? false
  dragState = null
  dragging.value = false
  removeDragListeners()
  if (moved) {
    suppressClickAfterDrag = true
    clearTimeout(suppressClickTimer)
    suppressClickTimer = setTimeout(() => {
      suppressClickAfterDrag = false
    }, 0)
  }
}

function handleImageMouseDown(event: MouseEvent) {
  if (event.button !== 0) return
  suppressClickAfterDrag = false
  clearTimeout(suppressClickTimer)
  dragState = {
    startX: event.clientX,
    startY: event.clientY,
    originX: offsetX.value,
    originY: offsetY.value,
    moved: false,
  }
  dragging.value = true
  if (typeof window !== 'undefined') {
    window.addEventListener('mousemove', handleWindowMouseMove)
    window.addEventListener('mouseup', handleWindowMouseUp)
  }
}

/** 点击舞台空白区关闭;点击图片或拖拽位移后不关闭。 */
function handleStageClick(event: MouseEvent) {
  const target = event.target as Element | null
  if (target?.closest?.('.lm-image-viewer__img')) {
    suppressClickAfterDrag = false
    return
  }
  if (suppressClickAfterDrag) {
    suppressClickAfterDrag = false
    return
  }
  close()
}

// ===== 图片切换与关闭 =====
function goToIndex(index: number) {
  const total = props.images.length
  if (total <= 0) return
  emit('update:currentIndex', normalizeImageViewerIndex(index, total))
}

function goPrev() {
  goToIndex(safeIndex.value - 1)
}

function goNext() {
  goToIndex(safeIndex.value + 1)
}

function close() {
  emit('update:show', false)
}

function handleDownload() {
  if (!currentImage.value) return
  emit('download', safeIndex.value)
}

// ===== 键盘快捷键(捕获阶段监听,防止 Esc 穿透底层弹窗) =====
function handleKeydown(event: KeyboardEvent) {
  if (!props.show) return
  switch (event.key) {
    case 'Escape':
      event.preventDefault()
      event.stopPropagation()
      close()
      break
    case 'ArrowLeft':
      if (hasMultipleImages.value) {
        event.preventDefault()
        goPrev()
      }
      break
    case 'ArrowRight':
      if (hasMultipleImages.value) {
        event.preventDefault()
        goNext()
      }
      break
    case '+':
    case '=':
    case 'ArrowUp':
      event.preventDefault()
      zoomIn()
      break
    case '-':
    case 'ArrowDown':
      event.preventDefault()
      zoomOut()
      break
    case '0':
      event.preventDefault()
      resetView()
      break
    default:
      break
  }
}

function attachKeyboardListener() {
  if (typeof window === 'undefined') return
  window.addEventListener('keydown', handleKeydown, true)
}

function detachKeyboardListener() {
  if (typeof window === 'undefined') return
  window.removeEventListener('keydown', handleKeydown, true)
}

// ===== 滚动锁定与事件生命周期 =====
let previousBodyOverflow: string | null = null

function lockBodyScroll() {
  if (typeof document === 'undefined') return
  if (previousBodyOverflow !== null) return
  previousBodyOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
}

function restoreBodyScroll() {
  if (typeof document === 'undefined') return
  if (previousBodyOverflow === null) return
  document.body.style.overflow = previousBodyOverflow
  previousBodyOverflow = null
}

watch(
  () => props.show,
  (visible) => {
    if (visible) {
      lockBodyScroll()
      attachKeyboardListener()
    } else {
      restoreBodyScroll()
      detachKeyboardListener()
      dragState = null
      dragging.value = false
      removeDragListeners()
      clearTimeout(suppressClickTimer)
      suppressClickAfterDrag = false
    }
  },
  { immediate: true },
)

// 每次打开或切换图片(索引/URL 变化)时重置缩放、旋转与位移。
watch(
  [() => props.show, safeIndex, () => currentImage.value?.url ?? ''],
  ([visible]) => {
    if (!visible) return
    resetView()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  restoreBodyScroll()
  detachKeyboardListener()
  removeDragListeners()
  clearTimeout(suppressClickTimer)
  dragState = null
  dragging.value = false
  suppressClickAfterDrag = false
})
</script>

<template>
  <Teleport to="body">
    <Transition name="lm-image-viewer-fade">
      <div
        v-if="show"
        class="lm-image-viewer"
        role="dialog"
        aria-modal="true"
        aria-label="全屏图片预览"
        @wheel.prevent="handleWheel"
      >
        <div class="lm-image-viewer__mask" @click="close" />

        <div v-if="metaVisible" class="lm-image-viewer__meta">
          <span v-if="hasMultipleImages" class="lm-image-viewer__meta-item">
            {{ safeIndex + 1 }} / {{ images.length }}
          </span>
          <span
            v-if="hasMultipleImages && currentImage?.size"
            class="lm-image-viewer__meta-divider"
            aria-hidden="true"
          />
          <span v-if="currentImage?.size" class="lm-image-viewer__meta-item">
            {{ currentImage.size }}
          </span>
        </div>

        <button
          type="button"
          class="lm-image-viewer__close"
          aria-label="关闭全屏预览"
          title="关闭 (Esc)"
          @click="close"
        >
          <n-icon :size="22" :component="CloseOutline" />
        </button>

        <template v-if="hasMultipleImages">
          <button
            type="button"
            class="lm-image-viewer__nav lm-image-viewer__nav--prev"
            aria-label="上一张"
            title="上一张 (←)"
            @click="goPrev"
          >
            <n-icon :size="24" :component="ChevronBackOutline" />
          </button>
          <button
            type="button"
            class="lm-image-viewer__nav lm-image-viewer__nav--next"
            aria-label="下一张"
            title="下一张 (→)"
            @click="goNext"
          >
            <n-icon :size="24" :component="ChevronForwardOutline" />
          </button>
        </template>

        <div class="lm-image-viewer__stage" @click="handleStageClick">
          <img
            v-if="currentImage"
            :key="currentImage.id"
            :src="currentImage.url"
            :alt="currentImage.alt || currentImage.fileName || '预览图片'"
            class="lm-image-viewer__img"
            :class="{ 'lm-image-viewer__img--dragging': dragging }"
            :style="imageStyle"
            draggable="false"
            @mousedown="handleImageMouseDown"
            @dblclick.stop="handleDoubleClick"
            @dragstart.prevent
          />
        </div>

        <div class="lm-image-viewer__toolbar">
          <button
            type="button"
            class="lm-image-viewer__btn"
            aria-label="缩小"
            title="缩小 (-)"
            :disabled="!canZoomOut"
            @click="zoomOut"
          >
            <n-icon :size="20" :component="RemoveOutline" />
          </button>
          <button
            type="button"
            class="lm-image-viewer__btn lm-image-viewer__scale"
            aria-label="重置缩放"
            title="重置视图 (0)"
            @click="resetView"
          >
            {{ formatImageViewerScale(scale) }}
          </button>
          <button
            type="button"
            class="lm-image-viewer__btn"
            aria-label="放大"
            title="放大 (+)"
            :disabled="!canZoomIn"
            @click="zoomIn"
          >
            <n-icon :size="20" :component="AddOutline" />
          </button>

          <span class="lm-image-viewer__divider" aria-hidden="true" />

          <button
            type="button"
            class="lm-image-viewer__btn"
            aria-label="逆时针旋转"
            title="逆时针旋转"
            @click="rotateLeft"
          >
            <n-icon
              :size="20"
              :component="RefreshOutline"
              class="lm-image-viewer__icon--mirror"
            />
          </button>
          <button
            type="button"
            class="lm-image-viewer__btn"
            aria-label="顺时针旋转"
            title="顺时针旋转"
            @click="rotateRight"
          >
            <n-icon :size="20" :component="RefreshOutline" />
          </button>
          <button
            type="button"
            class="lm-image-viewer__btn"
            aria-label="重置视图"
            title="适应窗口 (0)"
            @click="resetView"
          >
            <n-icon :size="20" :component="ScanOutline" />
          </button>

          <span class="lm-image-viewer__divider" aria-hidden="true" />

          <button
            type="button"
            class="lm-image-viewer__btn"
            aria-label="下载原图"
            title="下载原图"
            :disabled="!currentImage"
            @click="handleDownload"
          >
            <n-icon :size="20" :component="DownloadOutline" />
          </button>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.lm-image-viewer {
  position: fixed;
  inset: 0;
  z-index: 3200;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  user-select: none;
}

.lm-image-viewer__mask {
  position: absolute;
  inset: 0;
  background: rgba(10, 12, 16, 0.92);
  backdrop-filter: blur(0.6rem);
}

.lm-image-viewer__meta {
  position: absolute;
  top: 2rem;
  left: 50%;
  z-index: 3;
  display: inline-flex;
  align-items: center;
  gap: 0.8rem;
  padding: 0.6rem 1.2rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-terminal-text);
  background: rgba(24, 26, 32, 0.72);
  border: 1px solid rgba(255, 255, 255, 0.14);
  border-radius: 99rem;
  backdrop-filter: blur(0.8rem);
  transform: translateX(-50%);
}

.lm-image-viewer__meta-item {
  line-height: 1;
  white-space: nowrap;
}

.lm-image-viewer__meta-divider {
  width: 1px;
  height: 1.2rem;
  background: rgba(255, 255, 255, 0.22);
}

.lm-image-viewer__close {
  position: absolute;
  top: 2rem;
  right: 2rem;
  z-index: 3;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 4rem;
  height: 4rem;
  padding: 0;
  color: var(--c-terminal-text);
  cursor: pointer;
  background: rgba(24, 26, 32, 0.72);
  border: 1px solid rgba(255, 255, 255, 0.16);
  border-radius: 50%;
  backdrop-filter: blur(0.8rem);
  transition: background-color 0.18s ease, border-color 0.18s ease;
}

.lm-image-viewer__close:hover,
.lm-image-viewer__close:focus-visible {
  background: rgba(40, 44, 54, 0.9);
  border-color: rgba(255, 255, 255, 0.34);
}

.lm-image-viewer__close:focus-visible {
  outline: 0.2rem solid rgba(var(--n-primary-color), 0.6);
  outline-offset: 0.1rem;
}

.lm-image-viewer__nav {
  position: absolute;
  top: 50%;
  z-index: 3;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 4.4rem;
  height: 4.4rem;
  padding: 0;
  color: var(--c-terminal-text);
  cursor: pointer;
  background: rgba(24, 26, 32, 0.72);
  border: 1px solid rgba(255, 255, 255, 0.16);
  border-radius: 50%;
  backdrop-filter: blur(0.8rem);
  transform: translateY(-50%);
  transition: background-color 0.18s ease, border-color 0.18s ease;
}

.lm-image-viewer__nav:hover,
.lm-image-viewer__nav:focus-visible {
  background: rgba(40, 44, 54, 0.9);
  border-color: rgba(255, 255, 255, 0.34);
}

.lm-image-viewer__nav:focus-visible {
  outline: 0.2rem solid rgba(var(--n-primary-color), 0.6);
  outline-offset: 0.1rem;
}

.lm-image-viewer__nav--prev {
  left: 2.4rem;
}

.lm-image-viewer__nav--next {
  right: 2.4rem;
}

.lm-image-viewer__stage {
  position: absolute;
  inset: 0;
  z-index: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 6.4rem 7.6rem 8.8rem;
}

.lm-image-viewer__img {
  display: block;
  width: auto;
  height: auto;
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  cursor: grab;
  border-radius: 0.4rem;
  transform-origin: center center;
  transition: transform 0.18s ease;
  will-change: transform;
}

.lm-image-viewer__img--dragging {
  cursor: grabbing;
  transition: none;
}

.lm-image-viewer__toolbar {
  position: absolute;
  bottom: 2.4rem;
  left: 50%;
  z-index: 3;
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.6rem 0.8rem;
  background: rgba(24, 26, 32, 0.84);
  border: 1px solid rgba(255, 255, 255, 0.14);
  border-radius: 99rem;
  box-shadow: 0 0.8rem 2.4rem rgba(0, 0, 0, 0.42);
  backdrop-filter: blur(1.2rem);
  transform: translateX(-50%);
}

.lm-image-viewer__btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 3.6rem;
  height: 3.6rem;
  padding: 0;
  color: var(--c-terminal-text);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: 50%;
  transition: background-color 0.16s ease, color 0.16s ease;
}

.lm-image-viewer__btn:hover:not(:disabled),
.lm-image-viewer__btn:focus-visible:not(:disabled) {
  background: rgba(255, 255, 255, 0.12);
}

.lm-image-viewer__btn:active:not(:disabled) {
  background: rgba(255, 255, 255, 0.18);
}

.lm-image-viewer__btn:disabled {
  color: rgba(255, 255, 255, 0.26);
  cursor: not-allowed;
}

.lm-image-viewer__btn:focus-visible {
  outline: 0.2rem solid rgba(var(--n-primary-color), 0.6);
  outline-offset: 0.1rem;
}

.lm-image-viewer__scale {
  width: auto;
  min-width: 5.4rem;
  padding: 0 0.8rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.25rem;
  font-variant-numeric: tabular-nums;
  border-radius: 99rem;
}

.lm-image-viewer__divider {
  width: 1px;
  height: 1.8rem;
  margin: 0 0.4rem;
  background: rgba(255, 255, 255, 0.16);
}

.lm-image-viewer__icon--mirror {
  transform: scaleX(-1);
}

.lm-image-viewer-fade-enter-active,
.lm-image-viewer-fade-leave-active {
  transition: opacity 0.2s ease;
}

.lm-image-viewer-fade-enter-from,
.lm-image-viewer-fade-leave-to {
  opacity: 0;
}

@media (max-width: 767px) {
  .lm-image-viewer__stage {
    padding: 5.6rem 1.6rem 8rem;
  }
}
</style>
