<script setup lang="ts">
import { message, useBreakpoint } from '@repo/hooks'
import { CheckmarkOutline, CopyOutline } from '@vicons/ionicons5'
import { NButton, NDrawer, NDrawerContent, NIcon, NTab, NTabs } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { copyToClipboard } from '../../../utils/clipboard'
import type { PlaygroundCodeSnapshot, PlaygroundCodeVariant } from '../types'
import {
  DEFAULT_VIEWPORT_WIDTH,
  clampCodeDrawerWidth,
  resolveCodeDrawerAutoWidth,
  resolveCodeDrawerBounds,
} from './code-drawer-width'
import { tokenizeCodeLines } from './highlight-code'

interface Props {
  show: boolean
  snapshot: PlaygroundCodeSnapshot
}

const props = defineProps<Props>()

const emit = defineEmits<{
  'update:show': [value: boolean]
}>()

const { isMobile } = useBreakpoint()

/** 当前桌面视口宽度(用于内容自适应宽度与拖拽边界计算)。 */
const viewportWidth = ref(
  typeof window !== 'undefined' ? window.innerWidth : DEFAULT_VIEWPORT_WIDTH,
)
/** 用户手动拖拽后的抽屉宽度;为空时跟随内容自适应。 */
const customWidth = ref<number | null>(null)

function handleWindowResize() {
  viewportWidth.value = window.innerWidth
}

if (typeof window !== 'undefined') {
  window.addEventListener('resize', handleWindowResize)
}

const variants = computed<PlaygroundCodeVariant[]>(() => {
  if (props.snapshot.variants?.length) return props.snapshot.variants
  return [
    {
      key: 'default',
      label: 'SDK',
      lang: 'js',
      endpoint: props.snapshot.endpoint,
      code: props.snapshot.code,
    },
  ]
})

/** 当前视口下自动宽度与手动拖拽宽度的安全边界。 */
const drawerBounds = computed(() => resolveCodeDrawerBounds(viewportWidth.value))

/** 遍历所有变体取最长行估算自动宽度,切换页签不会导致抽屉宽度跳动。 */
const autoWidth = computed(() =>
  resolveCodeDrawerAutoWidth(
    variants.value.map((item) => item.code),
    viewportWidth.value,
  ),
)

/** 桌面端最终抽屉宽度:移动端固定 94vw,手动拖拽优先,否则内容自适应。 */
const drawerWidth = computed<string | number>(() => {
  if (isMobile.value) return '94vw'
  if (customWidth.value !== null) {
    return clampCodeDrawerWidth(customWidth.value, viewportWidth.value)
  }
  return autoWidth.value
})

function handleUpdateWidth(width: number) {
  if (isMobile.value) return
  customWidth.value = clampCodeDrawerWidth(width, viewportWidth.value)
}

/** 当前选中的调用方式(切模态重新打开时,若同名方式存在则自动保留用户偏好)。 */
const activeKey = ref<string>('curl')

watch(
  variants,
  (list) => {
    if (!list.length) return
    if (!list.some((item) => item.key === activeKey.value)) {
      activeKey.value = list[0].key
    }
  },
  { immediate: true },
)

const currentVariant = computed<PlaygroundCodeVariant>(
  () => variants.value.find((item) => item.key === activeKey.value) ?? variants.value[0],
)

/** 逐行高亮 token(零依赖轻量词法扫描,随左侧参数与提示词修改实时同步)。 */
const highlightedLines = computed(() =>
  tokenizeCodeLines(currentVariant.value.code, currentVariant.value.lang ?? 'js'),
)

const copied = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | undefined

watch([activeKey, () => currentVariant.value.code], () => {
  copied.value = false
})

async function handleCopy() {
  try {
    await copyToClipboard(currentVariant.value.code)
    copied.value = true
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      copied.value = false
    }, 1500)
    message.success(`已复制 ${currentVariant.value.label} 请求代码`)
  } catch {
    message.error('复制失败,请手动选择复制')
  }
}

onBeforeUnmount(() => {
  clearTimeout(copyTimer)
  if (typeof window !== 'undefined') {
    window.removeEventListener('resize', handleWindowResize)
  }
})
</script>

<template>
  <n-drawer
    :show="show"
    placement="right"
    :width="drawerWidth"
    :resizable="!isMobile"
    :min-width="drawerBounds.minResizeWidth"
    :max-width="drawerBounds.maxResizeWidth"
    :show-mask="isMobile"
    :trap-focus="isMobile"
    :block-scroll="isMobile"
    class="lm-code-drawer"
    @update:show="(value) => emit('update:show', value)"
    @update:width="handleUpdateWidth"
  >
    <n-drawer-content closable :native-scrollbar="false" body-content-class="lm-code-drawer__content-wrap">
      <template #header>
        <div class="lm-code-drawer__header">
          <span class="lm-code-drawer__title">请求代码预览</span>
          <code class="lm-code-drawer__endpoint">{{ currentVariant.endpoint }}</code>
        </div>
      </template>

      <div class="lm-code-drawer__body">
        <n-tabs
          v-if="variants.length > 1"
          v-model:value="activeKey"
          type="line"
          size="small"
          class="lm-code-drawer__tabs"
        >
          <n-tab v-for="item in variants" :key="item.key" :name="item.key">
            {{ item.label }}
          </n-tab>
        </n-tabs>

        <div class="lm-code-drawer__viewer">
          <button
            type="button"
            class="lm-code-drawer__copy-btn"
            :class="{ 'lm-code-drawer__copy-btn--copied': copied }"
            :aria-label="copied ? '已复制代码' : '复制代码'"
            :title="copied ? '已复制' : '复制代码'"
            @click="handleCopy"
          >
            <n-icon :size="15" :component="copied ? CheckmarkOutline : CopyOutline" />
          </button>
          <div class="lm-code-drawer__scroll">
            <pre class="lm-code-drawer__pre"><code><span
              v-for="(line, lineIdx) in highlightedLines"
              :key="lineIdx"
              class="lm-code-drawer__line"
            ><span class="lm-code-drawer__gutter" aria-hidden="true">{{ lineIdx + 1 }}</span><span class="lm-code-drawer__content"><template v-if="line.length"><span
              v-for="(token, tokenIdx) in line"
              :key="tokenIdx"
              :class="token.kind !== 'plain' ? `lm-hl--${token.kind}` : undefined"
            >{{ token.text }}</span></template><template v-else>&nbsp;</template></span></span></code></pre>
          </div>
        </div>
      </div>

      <template #footer>
        <div class="lm-code-drawer__footer">
          <span class="lm-code-drawer__hint">实时映射左侧参数配置与提示词</span>
          <n-button type="primary" size="small" @click="handleCopy">
            <template #icon>
              <n-icon :component="copied ? CheckmarkOutline : CopyOutline" />
            </template>
            {{ copied ? '已复制' : '复制代码' }}
          </n-button>
        </div>
      </template>
    </n-drawer-content>
  </n-drawer>
</template>

<style scoped>
.lm-code-drawer__header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.8rem;
}
.lm-code-drawer__title {
  font-size: 1.5rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-code-drawer__endpoint {
  padding: 0.2rem 0.7rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  color: var(--c-default);
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.lm-code-drawer__body {
  display: flex;
  flex-direction: column;
  gap: 1.2rem;
  height: 100%;
  min-height: 0;
}
.lm-code-drawer__tabs {
  --n-tab-text-color-active: var(--c-primary-text);
  --n-tab-text-color-hover: var(--c-primary-text);
  --n-bar-color: var(--c-primary-text);
  flex-shrink: 0;
}
.lm-code-drawer__tabs > :deep(.n-tabs-nav.n-tabs-nav--line-type.n-tabs-nav--top) {
  padding: 0;
  background-color: transparent;
  border-bottom: 1px solid var(--c-line-strong);
}
.lm-code-drawer__tabs :deep(.n-tabs-pane-wrapper) {
  display: none;
}
.lm-code-drawer__viewer {
  position: relative;
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 36rem;
  overflow: hidden;
  background: var(--c-terminal-bg);
  border: 1px solid var(--c-line-glass);
  border-radius: 0.6rem;
}
.lm-code-drawer__scroll {
  flex: 1;
  width: 100%;
  min-height: 0;
  overflow: auto;
}
.lm-code-drawer__copy-btn {
  position: absolute;
  top: 1rem;
  right: 1.2rem;
  z-index: 2;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 3rem;
  height: 3rem;
  padding: 0;
  margin: 0;
  appearance: none;
  color: var(--c-terminal-icon);
  cursor: pointer;
  background: linear-gradient(rgba(255, 255, 255, 0.07), rgba(255, 255, 255, 0.07)), var(--c-terminal-bg);
  border: 1px solid var(--c-line-glass);
  border-radius: 0.6rem;
  box-shadow: 0 0.2rem 0.8rem rgba(0, 0, 0, 0.24);
  backdrop-filter: blur(0.6rem);
  opacity: 0;
  pointer-events: none;
  transition:
    opacity 0.16s ease,
    color 0.15s ease,
    border-color 0.15s ease,
    background 0.15s ease,
    transform 0.1s ease;
}
.lm-code-drawer__viewer:hover .lm-code-drawer__copy-btn,
.lm-code-drawer__viewer:focus-within .lm-code-drawer__copy-btn,
.lm-code-drawer__copy-btn--copied {
  opacity: 1;
  pointer-events: auto;
}
.lm-code-drawer__copy-btn:hover,
.lm-code-drawer__copy-btn:focus-visible {
  color: var(--c-terminal-text);
  background: linear-gradient(rgba(255, 255, 255, 0.14), rgba(255, 255, 255, 0.14)), var(--c-terminal-bg);
  border-color: rgba(255, 255, 255, 0.24);
}
.lm-code-drawer__copy-btn:active {
  transform: scale(0.95);
}
.lm-code-drawer__copy-btn:focus-visible {
  outline: 2px solid rgba(var(--n-primary-color), 0.55);
  outline-offset: 1px;
}
.lm-code-drawer__copy-btn--copied,
.lm-code-drawer__copy-btn--copied:hover {
  color: rgb(var(--n-success-color));
  background:
    linear-gradient(rgba(var(--n-success-color), 0.16), rgba(var(--n-success-color), 0.16)),
    var(--c-terminal-bg);
  border-color: rgba(var(--n-success-color), 0.45);
}
.lm-code-drawer__pre {
  margin: 0;
  padding: 1.4rem 1.6rem 1.4rem 0;
  min-width: max-content;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.25rem;
  line-height: 1.65;
  color: var(--c-terminal-text);
}
.lm-code-drawer__line {
  display: flex;
  align-items: baseline;
}
.lm-code-drawer__gutter {
  flex-shrink: 0;
  width: 4rem;
  padding-right: 1.2rem;
  text-align: right;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-terminal-muted);
  opacity: 0.65;
  user-select: none;
}
.lm-code-drawer__content {
  white-space: pre;
}
.lm-code-drawer__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  width: 100%;
}
.lm-code-drawer__hint {
  font-size: 1.2rem;
  color: var(--c-secondary);
}

:deep(.lm-code-drawer__content-wrap) {
  display: flex;
  flex-direction: column;
  height: 100%;
}

.lm-hl--comment {
  color: var(--c-terminal-muted);
  font-style: italic;
}
.lm-hl--keyword {
  color: var(--c-code-keyword);
}
.lm-hl--string {
  color: var(--c-code-string);
}
.lm-hl--number {
  color: var(--c-code-number);
}
.lm-hl--fn {
  color: var(--c-code-fn);
}
.lm-hl--attr {
  color: var(--c-code-attr);
}
</style>
