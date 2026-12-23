<script setup lang="ts">
import { message, useBreakpoint } from '@repo/hooks'
import {
  CheckmarkOutline,
  ChevronDown,
  ChevronForward,
  ContractOutline,
  CopyOutline,
  ExpandOutline,
} from '@vicons/ionicons5'
import { NButton, NDrawer, NDrawerContent, NIcon, NTooltip } from 'naive-ui'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { copyToClipboard } from '../../../utils/clipboard'
import {
  DEFAULT_VIEWPORT_WIDTH,
  clampCodeDrawerWidth,
  resolveCodeDrawerAutoWidth,
  resolveCodeDrawerBounds,
} from './code-drawer-width'
import {
  JSON_DEFAULT_VIEWPORT_HEIGHT_PX,
  JSON_DRAWER_MAX_AUTO_WIDTH,
  JSON_LINE_HEIGHT_REM,
  JSON_VIRTUAL_LINE_THRESHOLD,
  type DisplayJsonRow,
  type JsonFormatMode,
  buildDisplayJsonRows,
  computeJsonGutterDigits,
  computeVirtualLineWindow,
  detectFoldableRegions,
  formatJsonByteSize,
  sampleLinesForDrawerWidth,
  serializeJsonPayload,
  tokenizeJsonLine,
} from './json-inspector'

interface Props {
  show: boolean
  title?: string
  subtitle?: string
  hint?: string
  payload: unknown
}

const props = withDefaults(defineProps<Props>(), {
  title: '完整 JSON 响应',
  subtitle: '',
  hint: '超长 base64 图像字段已自动脱敏摘要',
})

const emit = defineEmits<{
  'update:show': [value: boolean]
}>()

const { isMobile } = useBreakpoint()

/** 当前桌面视口宽度(用于自适应宽度与拖拽边界计算)。 */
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

/** 视图展示格式:美化多行 / 压缩单行。 */
const formatMode = ref<JsonFormatMode>('pretty')
/** 非虚拟滚动模式下默认开启自动换行,便于配合悬挂缩进阅读长文档。 */
const wordWrap = ref(true)
/** 复制状态反馈。 */
const copied = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | undefined

// ===== 定高虚拟滚动容器与滚动状态 =====
const scrollElRef = ref<HTMLElement | null>(null)
const scrollTop = ref(0)
const scrollViewportHeight = ref(JSON_DEFAULT_VIEWPORT_HEIGHT_PX)
const lineHeightPx = ref(JSON_LINE_HEIGHT_REM * 10)

function resolveLineHeightPx(): number {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return JSON_LINE_HEIGHT_REM * 10
  }
  const rootFontSize = Number.parseFloat(window.getComputedStyle(document.documentElement).fontSize)
  const basePx = Number.isFinite(rootFontSize) && rootFontSize > 0 ? rootFontSize : 10
  return basePx * JSON_LINE_HEIGHT_REM
}

function measureScrollContainer() {
  lineHeightPx.value = resolveLineHeightPx()
  const el = scrollElRef.value
  if (!el) return
  if (el.clientHeight > 0) {
    scrollViewportHeight.value = el.clientHeight
  }
}

function resetScrollPosition() {
  scrollTop.value = 0
  if (scrollElRef.value) {
    scrollElRef.value.scrollTop = 0
    scrollElRef.value.scrollLeft = 0
  }
}

/** 抽屉打开时才懒计算完整序列化文本,关闭态零开销;复制始终使用该完整字符串。 */
const activeJsonText = computed(() => {
  if (!props.show) return ''
  return serializeJsonPayload(props.payload, formatMode.value)
})

const jsonLines = computed<string[]>(() => {
  if (!activeJsonText.value) return []
  return activeJsonText.value.split('\n')
})

const totalLineCount = computed(() => jsonLines.value.length)
const byteSizeLabel = computed(() =>
  activeJsonText.value ? formatJsonByteSize(activeJsonText.value) : '0 B',
)
const gutterDigits = computed(() => computeJsonGutterDigits(totalLineCount.value))

// ===== 超长负载智能折叠(仅优化同屏视觉密度,不改变数据完整度) =====
const foldableRegions = computed(() => {
  if (!props.show || formatMode.value !== 'pretty' || jsonLines.value.length === 0) return []
  return detectFoldableRegions(jsonLines.value)
})

const collapsedIds = ref<Set<string>>(new Set())

/** 仅当载荷或打开态刷新时,自动收起超长纯标量数组与超长字符串,保留完整 JSON 骨架可读性。 */
watch(
  [() => props.show, () => props.payload, formatMode],
  ([visible]) => {
    copied.value = false
    resetScrollPosition()
    if (visible && formatMode.value === 'pretty') {
      collapsedIds.value = new Set(foldableRegions.value.map((region) => region.id))
    } else {
      collapsedIds.value = new Set()
    }
    if (visible) {
      void nextTick(() => measureScrollContainer())
    }
  },
  { immediate: true },
)

const hasFoldableRegions = computed(() => foldableRegions.value.length > 0)
const collapsedCount = computed(() => collapsedIds.value.size)
const allFoldableExpanded = computed(
  () => hasFoldableRegions.value && collapsedCount.value === 0,
)

function toggleFoldRegion(id: string) {
  const next = new Set(collapsedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  collapsedIds.value = next
}

function toggleExpandAllRegions() {
  if (allFoldableExpanded.value) {
    collapsedIds.value = new Set(foldableRegions.value.map((region) => region.id))
  } else {
    collapsedIds.value = new Set()
  }
  resetScrollPosition()
}

const displayRows = computed<DisplayJsonRow[]>(() =>
  buildDisplayJsonRows(jsonLines.value, foldableRegions.value, collapsedIds.value),
)

const visibleRowCount = computed(() => displayRows.value.length)

/** 展开后行数超过阈值时自动启用定高虚拟滚动,确保数万行完整向量丝滑不卡顿。 */
const useVirtualScroll = computed(() => visibleRowCount.value > JSON_VIRTUAL_LINE_THRESHOLD)
const effectiveWordWrap = computed(() => !useVirtualScroll.value && wordWrap.value)

/** 抽屉宽度自适应与手动拖拽边界(收敛默认上限兼顾左右留白,仍支持拖拽扩宽至视口 92%)。 */
const drawerBounds = computed(() => resolveCodeDrawerBounds(viewportWidth.value))

const autoWidth = computed(() => {
  if (!props.show || displayRows.value.length === 0) return drawerBounds.value.minAutoWidth
  const sampleLines = sampleLinesForDrawerWidth(
    displayRows.value.map((row) =>
      row.fold?.collapsed
        ? `${row.indent}${row.fold.prefixBody}${row.fold.preview} ${row.fold.summary}${row.fold.closingSuffix}`
        : `${row.indent}${row.body}`,
    ),
  )
  const rawAuto = resolveCodeDrawerAutoWidth([sampleLines.join('\n')], viewportWidth.value)
  return Math.min(rawAuto, JSON_DRAWER_MAX_AUTO_WIDTH)
})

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

let resizeObserver: ResizeObserver | null = null
let scrollRafId: number | null = null

function bindScrollObserver(el: HTMLElement | null) {
  resizeObserver?.disconnect()
  resizeObserver = null
  if (!el) return
  measureScrollContainer()
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => {
      measureScrollContainer()
    })
    resizeObserver.observe(el)
  }
}

watch(scrollElRef, (el) => {
  bindScrollObserver(el)
})

function handleScroll() {
  if (!useVirtualScroll.value) return
  const el = scrollElRef.value
  if (!el) return
  const nextTop = el.scrollTop
  if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
    if (scrollRafId !== null) window.cancelAnimationFrame(scrollRafId)
    scrollRafId = window.requestAnimationFrame(() => {
      scrollRafId = null
      scrollTop.value = nextTop
    })
  } else {
    scrollTop.value = nextTop
  }
}

const virtualWindow = computed(() =>
  computeVirtualLineWindow({
    totalLines: visibleRowCount.value,
    scrollTop: scrollTop.value,
    viewportHeight: scrollViewportHeight.value,
    lineHeightPx: lineHeightPx.value,
  }),
)

/** 按需只对当前渲染的行执行词法高亮(虚拟滚动下仅处理可视区 ~60 行)。 */
const renderedRows = computed(() => {
  const list = displayRows.value
  if (list.length === 0) return []
  const start = useVirtualScroll.value ? virtualWindow.value.startIndex : 0
  const end = useVirtualScroll.value ? virtualWindow.value.endIndex : list.length
  const rows: Array<
    DisplayJsonRow & {
      tokens: ReturnType<typeof tokenizeJsonLine>
      prefixTokens?: ReturnType<typeof tokenizeJsonLine>
    }
  > = []
  for (let idx = start; idx < end; idx += 1) {
    const row = list[idx]
    if (row.fold?.collapsed) {
      rows.push({
        ...row,
        tokens: [],
        prefixTokens: tokenizeJsonLine(row.fold.prefixBody),
      })
    } else {
      rows.push({
        ...row,
        tokens: tokenizeJsonLine(row.body),
      })
    }
  }
  return rows
})

const footerHintText = computed(() => {
  if (collapsedCount.value > 0) {
    return '长字段已折叠 · 复制含完整 JSON'
  }
  return props.hint
})

// ===== 复制完整 JSON =====
async function handleCopy() {
  const text = activeJsonText.value || serializeJsonPayload(props.payload, formatMode.value)
  try {
    await copyToClipboard(text)
    copied.value = true
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      copied.value = false
    }, 1500)
    message.success(
      formatMode.value === 'compact' ? '已复制完整压缩 JSON 响应' : '已复制完整 JSON 响应',
    )
  } catch {
    message.error('复制失败，请手动复制')
  }
}

onBeforeUnmount(() => {
  clearTimeout(copyTimer)
  resizeObserver?.disconnect()
  if (scrollRafId !== null && typeof window !== 'undefined') {
    window.cancelAnimationFrame(scrollRafId)
  }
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
    class="lm-json-drawer"
    @update:show="(value) => emit('update:show', value)"
    @update:width="handleUpdateWidth"
  >
    <n-drawer-content closable :native-scrollbar="false" body-content-class="lm-json-drawer__wrap">
      <template #header>
        <div class="lm-json-drawer__header">
          <span class="lm-json-drawer__title">{{ title }}</span>
          <code v-if="subtitle" class="lm-json-drawer__sub">{{ subtitle }}</code>
        </div>
      </template>

      <div class="lm-json-drawer__body">
        <!-- 顶部轻量工具栏:格式切换 / 长字段展开收起 / 自动换行 / 完整体量统计 -->
        <div class="lm-json-drawer__toolbar">
          <div class="lm-json-drawer__toolbar-left">
            <div class="lm-json-drawer__seg" role="radiogroup" aria-label="JSON 格式">
              <button
                type="button"
                role="radio"
                :aria-checked="formatMode === 'pretty'"
                class="lm-json-drawer__seg-btn"
                :class="{ 'lm-json-drawer__seg-btn--active': formatMode === 'pretty' }"
                @click="formatMode = 'pretty'"
              >
                格式化
              </button>
              <button
                type="button"
                role="radio"
                :aria-checked="formatMode === 'compact'"
                class="lm-json-drawer__seg-btn"
                :class="{ 'lm-json-drawer__seg-btn--active': formatMode === 'compact' }"
                @click="formatMode = 'compact'"
              >
                压缩
              </button>
            </div>

            <n-tooltip v-if="hasFoldableRegions" placement="top">
              <template #trigger>
                <button
                  type="button"
                  class="lm-json-drawer__icon-btn lm-json-drawer__expand-all-btn"
                  :class="{ 'lm-json-drawer__icon-btn--active': allFoldableExpanded }"
                  :aria-label="allFoldableExpanded ? '收起长字段' : '展开全部'"
                  :title="allFoldableExpanded ? '收起长字段' : '展开全部'"
                  @click="toggleExpandAllRegions"
                >
                  <n-icon
                    :size="14"
                    :component="allFoldableExpanded ? ContractOutline : ExpandOutline"
                  />
                </button>
              </template>
              {{ allFoldableExpanded ? '收起长字段' : '展开全部' }}
            </n-tooltip>

            <button
              v-if="!useVirtualScroll"
              type="button"
              class="lm-json-drawer__action-btn lm-json-drawer__wrap-btn"
              :class="{ 'lm-json-drawer__action-btn--active': effectiveWordWrap }"
              :aria-pressed="effectiveWordWrap"
              :title="effectiveWordWrap ? '关闭自动换行' : '开启自动换行'"
              @click="wordWrap = !wordWrap"
            >
              自动换行
            </button>
          </div>

          <div class="lm-json-drawer__stats">
            <span>{{ totalLineCount.toLocaleString() }} 行</span>
            <span class="lm-json-drawer__stats-sep" aria-hidden="true">·</span>
            <span>{{ byteSizeLabel }}</span>
          </div>
        </div>

        <!-- 代码检视区:悬浮快捷复制按钮固定在滚动区外 -->
        <div
          class="lm-json-drawer__viewer"
          :class="{ 'lm-json-drawer__viewer--foldable': hasFoldableRegions }"
          :style="{ '--lm-json-gutter-digits': String(gutterDigits) }"
        >
          <button
            type="button"
            class="lm-json-drawer__copy-btn"
            :class="{ 'lm-json-drawer__copy-btn--copied': copied }"
            :aria-label="copied ? '已复制完整 JSON' : '复制完整 JSON'"
            :title="copied ? '已复制' : '复制完整 JSON'"
            @click="handleCopy"
          >
            <n-icon :size="15" :component="copied ? CheckmarkOutline : CopyOutline" />
          </button>

          <div ref="scrollElRef" class="lm-json-drawer__scroll" @scroll.passive="handleScroll">
            <div
              v-if="useVirtualScroll"
              class="lm-json-drawer__virtual-spacer"
              :style="{ height: `${virtualWindow.totalHeightPx}px` }"
            >
              <pre
                class="lm-json-drawer__pre lm-json-drawer__pre--virtual"
                :style="{ transform: `translateY(${virtualWindow.offsetTopPx}px)` }"
              ><code><span
                v-for="row in renderedRows"
                :key="row.lineNumber"
                class="lm-json-drawer__line lm-json-drawer__line--fixed"
              ><span class="lm-json-drawer__gutter" aria-hidden="true">{{ row.lineNumber }}</span><span v-if="hasFoldableRegions" class="lm-json-drawer__fold-col"><button
                v-if="row.fold"
                type="button"
                class="lm-json-drawer__fold-toggle"
                :aria-expanded="!row.fold.collapsed"
                :title="row.fold.collapsed ? '展开该字段' : '收起该字段'"
                @click="toggleFoldRegion(row.fold.id)"
              ><n-icon :size="12" :component="row.fold.collapsed ? ChevronForward : ChevronDown" /></button></span><span class="lm-json-drawer__content"><span v-if="row.indent" class="lm-json-drawer__indent">{{ row.indent }}</span><span class="lm-json-drawer__text" :class="{ 'lm-json-drawer__text--folded': row.fold?.collapsed }"><template v-if="row.fold?.collapsed"><span class="lm-json-drawer__fold-prefix"><span
                v-for="(token, tokenIdx) in row.prefixTokens"
                :key="tokenIdx"
                :class="token.kind !== 'plain' ? `lm-hl--${token.kind}` : undefined"
              >{{ token.text }}</span></span><button
                type="button"
                class="lm-json-drawer__fold-pill"
                @click="toggleFoldRegion(row.fold.id)"
              ><span class="lm-json-drawer__fold-preview">{{ row.fold.preview }}</span><span class="lm-json-drawer__fold-meta">{{ row.fold.summary }} · 展开</span></button><span v-if="row.fold.closingSuffix" class="lm-json-drawer__fold-suffix">{{ row.fold.closingSuffix }}</span></template><template v-else-if="row.tokens.length"><span
                v-for="(token, tokenIdx) in row.tokens"
                :key="tokenIdx"
                :class="token.kind !== 'plain' ? `lm-hl--${token.kind}` : undefined"
              >{{ token.text }}</span></template><template v-else>&nbsp;</template></span></span></span></code></pre>
            </div>

            <pre
              v-else
              class="lm-json-drawer__pre"
              :class="{ 'lm-json-drawer__pre--wrap': effectiveWordWrap }"
            ><code><span
              v-for="row in renderedRows"
              :key="row.lineNumber"
              class="lm-json-drawer__line"
            ><span class="lm-json-drawer__gutter" aria-hidden="true">{{ row.lineNumber }}</span><span v-if="hasFoldableRegions" class="lm-json-drawer__fold-col"><button
              v-if="row.fold"
              type="button"
              class="lm-json-drawer__fold-toggle"
              :aria-expanded="!row.fold.collapsed"
              :title="row.fold.collapsed ? '展开该字段' : '收起该字段'"
              @click="toggleFoldRegion(row.fold.id)"
            ><n-icon :size="12" :component="row.fold.collapsed ? ChevronForward : ChevronDown" /></button></span><span class="lm-json-drawer__content"><span v-if="row.indent" class="lm-json-drawer__indent">{{ row.indent }}</span><span class="lm-json-drawer__text" :class="{ 'lm-json-drawer__text--folded': row.fold?.collapsed }"><template v-if="row.fold?.collapsed"><span class="lm-json-drawer__fold-prefix"><span
              v-for="(token, tokenIdx) in row.prefixTokens"
              :key="tokenIdx"
              :class="token.kind !== 'plain' ? `lm-hl--${token.kind}` : undefined"
            >{{ token.text }}</span></span><button
              type="button"
              class="lm-json-drawer__fold-pill"
              @click="toggleFoldRegion(row.fold.id)"
            ><span class="lm-json-drawer__fold-preview">{{ row.fold.preview }}</span><span class="lm-json-drawer__fold-meta">{{ row.fold.summary }} · 展开</span></button><span v-if="row.fold.closingSuffix" class="lm-json-drawer__fold-suffix">{{ row.fold.closingSuffix }}</span></template><template v-else-if="row.tokens.length"><span
              v-for="(token, tokenIdx) in row.tokens"
              :key="tokenIdx"
              :class="token.kind !== 'plain' ? `lm-hl--${token.kind}` : undefined"
            >{{ token.text }}</span></template><template v-else>&nbsp;</template></span></span></span></code></pre>
          </div>
        </div>
      </div>

      <template #footer>
        <div class="lm-json-drawer__footer">
          <span class="lm-json-drawer__hint">{{ footerHintText }}</span>
          <n-button
            type="primary"
            size="small"
            class="lm-json-drawer__footer-copy"
            @click="handleCopy"
          >
            <template #icon>
              <n-icon :component="copied ? CheckmarkOutline : CopyOutline" />
            </template>
            {{ copied ? '已复制' : formatMode === 'compact' ? '复制压缩 JSON' : '复制完整 JSON' }}
          </n-button>
        </div>
      </template>
    </n-drawer-content>
  </n-drawer>
</template>

<style scoped>
.lm-json-drawer__header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.8rem;
}
.lm-json-drawer__title {
  font-size: 1.5rem;
  font-weight: 600;
  color: var(--c-strong);
}
.lm-json-drawer__sub {
  padding: 0.2rem 0.7rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  color: var(--c-default);
  word-break: break-all;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.lm-json-drawer__body {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  height: 100%;
  min-height: 0;
}
.lm-json-drawer__toolbar {
  display: flex;
  flex-wrap: wrap;
  flex-shrink: 0;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
}
.lm-json-drawer__toolbar-left {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.lm-json-drawer__seg {
  display: inline-flex;
  gap: 0.2rem;
  padding: 0.25rem;
  background: var(--c-fill-4);
  border-radius: 0.5rem;
}
.lm-json-drawer__seg-btn {
  padding: 0.3rem 0.9rem;
  font-family: inherit;
  font-size: 1.2rem;
  font-weight: 500;
  line-height: 1.3;
  color: var(--c-secondary);
  cursor: pointer;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 0.4rem;
  transition:
    color 0.15s ease,
    background-color 0.15s ease,
    border-color 0.15s ease;
}
.lm-json-drawer__seg-btn:hover:not(.lm-json-drawer__seg-btn--active) {
  color: var(--c-strong);
}
.lm-json-drawer__seg-btn--active {
  color: var(--c-primary-text);
  background: var(--c-fill-1);
  border-color: var(--c-primary-edge);
}
.lm-json-drawer__action-btn {
  padding: 0.35rem 0.9rem;
  font-family: inherit;
  font-size: 1.2rem;
  line-height: 1.3;
  color: var(--c-secondary);
  cursor: pointer;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.5rem;
  transition:
    color 0.15s ease,
    background-color 0.15s ease,
    border-color 0.15s ease;
}
.lm-json-drawer__action-btn:hover {
  color: var(--c-strong);
}
.lm-json-drawer__action-btn--active {
  color: var(--c-primary-text);
  background: var(--c-fill-1);
  border-color: var(--c-primary-edge);
}
.lm-json-drawer__icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 2.8rem;
  height: 2.8rem;
  padding: 0;
  color: var(--c-secondary);
  cursor: pointer;
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.5rem;
  transition:
    color 0.15s ease,
    background-color 0.15s ease,
    border-color 0.15s ease;
}
.lm-json-drawer__icon-btn:hover {
  color: var(--c-strong);
}
.lm-json-drawer__icon-btn--active {
  color: var(--c-primary-text);
  background: var(--c-fill-1);
  border-color: var(--c-primary-edge);
}
.lm-json-drawer__stats {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-secondary);
}
.lm-json-drawer__stats-sep {
  opacity: 0.55;
}
.lm-json-drawer__viewer {
  position: relative;
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 24rem;
  overflow: hidden;
  background: var(--c-terminal-bg);
  border: 1px solid var(--c-line-glass);
  border-radius: 0.6rem;
}
.lm-json-drawer__scroll {
  flex: 1;
  width: 100%;
  min-height: 0;
  overflow: auto;
}
.lm-json-drawer__copy-btn {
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
  opacity: 0.82;
  transition:
    opacity 0.16s ease,
    color 0.15s ease,
    border-color 0.15s ease,
    background 0.15s ease,
    transform 0.1s ease;
}
.lm-json-drawer__viewer:hover .lm-json-drawer__copy-btn,
.lm-json-drawer__viewer:focus-within .lm-json-drawer__copy-btn,
.lm-json-drawer__copy-btn--copied {
  opacity: 1;
}
.lm-json-drawer__copy-btn:hover,
.lm-json-drawer__copy-btn:focus-visible {
  color: var(--c-terminal-text);
  background: linear-gradient(rgba(255, 255, 255, 0.14), rgba(255, 255, 255, 0.14)), var(--c-terminal-bg);
  border-color: rgba(255, 255, 255, 0.24);
}
.lm-json-drawer__copy-btn:active {
  transform: scale(0.95);
}
.lm-json-drawer__copy-btn:focus-visible {
  outline: 2px solid rgba(var(--n-primary-color), 0.55);
  outline-offset: 1px;
}
.lm-json-drawer__copy-btn--copied,
.lm-json-drawer__copy-btn--copied:hover {
  color: rgb(var(--n-success-color));
  background:
    linear-gradient(rgba(var(--n-success-color), 0.16), rgba(var(--n-success-color), 0.16)),
    var(--c-terminal-bg);
  border-color: rgba(var(--n-success-color), 0.45);
}
.lm-json-drawer__virtual-spacer {
  position: relative;
  min-width: max-content;
  padding: 1.4rem 0;
  box-sizing: content-box;
}
.lm-json-drawer__pre {
  margin: 0;
  padding: 1.4rem 4.8rem 1.4rem 0;
  min-width: max-content;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.25rem;
  line-height: 2.2rem;
  color: var(--c-terminal-text);
}
.lm-json-drawer__pre--virtual {
  padding-top: 0;
  padding-bottom: 0;
  will-change: transform;
}
.lm-json-drawer__pre--wrap {
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
}
.lm-json-drawer__line {
  display: flex;
  align-items: flex-start;
}
.lm-json-drawer__line--fixed {
  height: 2.2rem;
  line-height: 2.2rem;
  align-items: center;
}
.lm-json-drawer__gutter {
  flex-shrink: 0;
  width: calc(var(--lm-json-gutter-digits, 2) * 1ch + 2.2rem);
  min-width: 3.8rem;
  padding-right: 1rem;
  padding-left: 0.8rem;
  box-sizing: border-box;
  text-align: right;
  font-size: 1.15rem;
  font-variant-numeric: tabular-nums;
  color: var(--c-terminal-muted);
  opacity: 0.65;
  user-select: none;
}
.lm-json-drawer__fold-col {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 1.8rem;
  height: 2.2rem;
  margin-right: 0.2rem;
  user-select: none;
}
.lm-json-drawer__fold-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.6rem;
  height: 1.6rem;
  padding: 0;
  color: var(--c-terminal-muted);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: 0.3rem;
  transition:
    color 0.15s ease,
    background-color 0.15s ease;
}
.lm-json-drawer__fold-toggle:hover {
  color: var(--c-terminal-text);
  background: rgba(255, 255, 255, 0.1);
}
.lm-json-drawer__content {
  display: inline-flex;
  align-items: baseline;
  white-space: pre;
}
.lm-json-drawer__pre--wrap .lm-json-drawer__content {
  display: flex;
  flex: 1;
  min-width: 0;
}
.lm-json-drawer__indent {
  flex-shrink: 0;
  white-space: pre;
}
.lm-json-drawer__text {
  white-space: pre;
}
.lm-json-drawer__pre--wrap .lm-json-drawer__text {
  flex: 1;
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.lm-json-drawer__text--folded {
  display: inline-flex;
  align-items: center;
  flex-wrap: nowrap;
  max-width: 100%;
  min-width: 0;
  white-space: nowrap;
}
.lm-json-drawer__fold-prefix,
.lm-json-drawer__fold-suffix {
  flex-shrink: 0;
  white-space: pre;
}
.lm-json-drawer__fold-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.7rem;
  min-width: 0;
  max-width: 100%;
  padding: 0.05rem 0.7rem;
  margin: 0 0.35rem;
  font-family: inherit;
  font-size: 1.2rem;
  line-height: 1.8rem;
  color: var(--c-terminal-text);
  cursor: pointer;
  background: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 255, 255, 0.16);
  border-radius: 0.4rem;
  transition:
    background-color 0.15s ease,
    border-color 0.15s ease;
}
.lm-json-drawer__fold-pill:hover {
  background: rgba(255, 255, 255, 0.14);
  border-color: var(--c-code-fn);
}
.lm-json-drawer__fold-preview {
  min-width: 0;
  overflow: hidden;
  color: var(--c-terminal-muted);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lm-json-drawer__fold-meta {
  flex-shrink: 0;
  font-size: 1.15rem;
  font-weight: 500;
  color: var(--c-code-fn);
}
.lm-json-drawer__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  width: 100%;
}
.lm-json-drawer__hint {
  font-size: 1.2rem;
  color: var(--c-secondary);
}

:deep(.lm-json-drawer__wrap) {
  display: flex;
  flex-direction: column;
  height: 100%;
}

.lm-hl--string {
  color: var(--c-code-string);
}
.lm-hl--number {
  color: var(--c-code-number);
}
.lm-hl--attr {
  color: var(--c-code-attr);
}
</style>
