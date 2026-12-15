<script setup lang="ts">
import {
  CheckmarkOutline,
  ChevronDownOutline,
  ChevronUpOutline,
  CloseOutline,
  CopyOutline,
  SearchOutline,
} from '@vicons/ionicons5'
import { NButton, NIcon, NVirtualList, type VirtualListInst } from 'naive-ui'
import { computed, markRaw, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { copyToClipboard } from '../../utils/clipboard'
import {
  DEFAULT_MAX_LINE_CHARS,
  DEFAULT_MAX_VIRTUAL_LINES,
  DEFAULT_PRETTY_LIMIT,
  estimateVirtualTextHeight,
  findVirtualLineMatches,
  formatTextSize,
  prepareVirtualText,
  splitHighlightSegments,
  type VirtualTextLine,
} from './format'

export interface LmVirtualTextProps {
  /** 原始数据（支持对象、字符串、{ _raw }、null/undefined） */
  content: unknown
  /** 可选区块标题（展示于顶部工具栏左侧） */
  title?: string
  /** 空值占位文案 */
  emptyText?: string
  /** 虚拟列表最大高度（px，默认 240 对应 24rem） */
  maxHeight?: number
  /** 单行最大字符数（超过物理切分为多条虚拟行，默认 240） */
  maxLineChars?: number
  /** 字符串 JSON 自动美化上限（字符数，默认 512KB） */
  prettyLimit?: number
  /** 虚拟行安全上限（默认 200_000） */
  maxVirtualLines?: number
  /** 是否延迟到下一帧解析内容（先让弹窗与基础信息完成首帧绘制），默认 true */
  defer?: boolean
  /** 是否展示顶部工具栏（元信息与复制按钮），默认 true */
  showToolbar?: boolean
}

const props = withDefaults(defineProps<LmVirtualTextProps>(), {
  title: '',
  emptyText: '—',
  maxHeight: 240,
  maxLineChars: DEFAULT_MAX_LINE_CHARS,
  prettyLimit: DEFAULT_PRETTY_LIMIT,
  maxVirtualLines: DEFAULT_MAX_VIRTUAL_LINES,
  defer: true,
  showToolbar: true,
})

const emit = defineEmits<{
  copied: []
  'copy-error': [error: unknown]
}>()

const ITEM_MIN_HEIGHT = 20
const LIST_PADDING_Y = 8
/** 悬浮搜索框打开时的容器最小高度，防止单行内容裁剪右上角浮层 */
const FIND_OPEN_MIN_HEIGHT = 56

/** 虚拟行列表：shallowRef + markRaw 彻底规避数万行被 Vue 递归代理 */
const lines = shallowRef<VirtualTextLine[]>([])
const empty = ref(true)
const parsing = ref(false)
const skippedPretty = ref(false)
const truncated = ref(false)
const charCount = ref(0)
const logicalLineCount = ref(0)
const copyState = ref<'idle' | 'copied' | 'error'>('idle')

// ===== 容器内置搜索（VS Code 风格右上角浮层，Ctrl/⌘+F 呼出） =====
const viewerRef = ref<HTMLElement | null>(null)
const virtualListRef = ref<VirtualListInst | null>(null)
const searchInputRef = ref<HTMLInputElement | null>(null)
const searchOpen = ref(false)
const searchKeyword = ref('')
const onlyMatched = ref(false)
const activeMatchCursor = ref(0)

const trimmedKeyword = computed(() => searchKeyword.value.trim())

/** 全部命中行在原始 lines 中的下标集合 */
const matchedLineIndices = computed(() => findVirtualLineMatches(lines.value, trimmedKeyword.value))

/** 实际传给虚拟列表的行（仅看匹配时只保留命中行） */
const displayedLines = computed<VirtualTextLine[]>(() => {
  if (!onlyMatched.value || !trimmedKeyword.value) return lines.value
  return matchedLineIndices.value.map((index) => lines.value[index])
})

/** 当前定位到的命中行 key */
const activeMatchLineKey = computed<number | null>(() => {
  if (!matchedLineIndices.value.length) return null
  const clamped = Math.min(activeMatchCursor.value, matchedLineIndices.value.length - 1)
  const sourceIndex = matchedLineIndices.value[clamped]
  return lines.value[sourceIndex]?.key ?? null
})

const matchCountLabel = computed(() => {
  if (!trimmedKeyword.value) return ''
  if (!matchedLineIndices.value.length) return '0 / 0'
  return `${activeMatchCursor.value + 1} / ${matchedLineIndices.value.length}`
})

function scrollToMatch(cursor: number): void {
  if (!matchedLineIndices.value.length) return
  const total = matchedLineIndices.value.length
  const normalized = ((cursor % total) + total) % total
  activeMatchCursor.value = normalized
  const targetIndex = onlyMatched.value ? normalized : matchedLineIndices.value[normalized]
  virtualListRef.value?.scrollTo?.({ index: targetIndex })
}

function stepMatch(delta: number): void {
  if (!matchedLineIndices.value.length) return
  scrollToMatch(activeMatchCursor.value + delta)
}

/** 读取当前容器内单行短选区，Ctrl+F 时像 VS Code 一样自动填入搜索框 */
function getSelectedQueryInViewer(): string {
  if (typeof window === 'undefined' || !viewerRef.value) return ''
  const selection = window.getSelection()
  if (!selection || selection.isCollapsed) return ''
  const anchorNode = selection.anchorNode
  const focusNode = selection.focusNode
  if (!anchorNode || !focusNode) return ''
  if (!viewerRef.value.contains(anchorNode) || !viewerRef.value.contains(focusNode)) return ''
  const selected = selection.toString().trim()
  if (!selected || selected.includes('\n') || selected.length > 80) return ''
  return selected
}

function openSearch(): void {
  if (empty.value || parsing.value) return
  const selectedQuery = getSelectedQueryInViewer()
  if (selectedQuery) {
    searchKeyword.value = selectedQuery
  }
  searchOpen.value = true
  void nextTick(() => {
    searchInputRef.value?.focus()
    searchInputRef.value?.select()
  })
}

function closeSearch(restoreFocus = true): void {
  searchOpen.value = false
  searchKeyword.value = ''
  onlyMatched.value = false
  activeMatchCursor.value = 0
  if (restoreFocus) {
    void nextTick(() => {
      viewerRef.value?.focus({ preventScroll: true })
    })
  }
}

function handleSearchKeydown(event: KeyboardEvent): void {
  if (event.isComposing || event.keyCode === 229) return
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    closeSearch()
    return
  }
  if (event.key === 'Enter') {
    event.preventDefault()
    stepMatch(event.shiftKey ? -1 : 1)
  }
}

function handleContainerKeydown(event: KeyboardEvent): void {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'f') {
    if (empty.value || parsing.value) return
    event.preventDefault()
    event.stopPropagation()
    openSearch()
    return
  }
  if (event.key === 'Escape' && searchOpen.value) {
    event.preventDefault()
    event.stopPropagation()
    closeSearch()
  }
}

watch(
  () => [trimmedKeyword.value, onlyMatched.value, lines.value] as const,
  ([keyword]) => {
    activeMatchCursor.value = 0
    if (keyword && matchedLineIndices.value.length > 0) {
      void nextTick(() => scrollToMatch(0))
    }
  },
)

/** 完整原文仅驻留非响应式闭包变量，供一键复制使用，卸载时释放 */
let fullText = ''
let parseTaskSeq = 0
let scheduledHandle: number | ReturnType<typeof setTimeout> | null = null
let scheduledViaRaf = false
let copyResetTimer: ReturnType<typeof setTimeout> | null = null

function cancelScheduledParse(): void {
  if (scheduledHandle === null) return
  if (scheduledViaRaf && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(scheduledHandle as number)
  } else {
    clearTimeout(scheduledHandle as ReturnType<typeof setTimeout>)
  }
  scheduledHandle = null
  scheduledViaRaf = false
}

function applyContent(rawContent: unknown): void {
  const prepared = prepareVirtualText(rawContent, {
    maxLineChars: props.maxLineChars,
    prettyLimit: props.prettyLimit,
    maxVirtualLines: props.maxVirtualLines,
  })
  fullText = prepared.text
  empty.value = prepared.empty
  skippedPretty.value = prepared.skippedPretty
  truncated.value = prepared.truncated
  charCount.value = prepared.charCount
  logicalLineCount.value = prepared.logicalLineCount
  lines.value = markRaw(prepared.lines)
  parsing.value = false
}

function scheduleParse(rawContent: unknown): void {
  cancelScheduledParse()
  parseTaskSeq += 1
  const currentSeq = parseTaskSeq
  copyState.value = 'idle'

  if (rawContent == null) {
    fullText = ''
    empty.value = true
    skippedPretty.value = false
    truncated.value = false
    charCount.value = 0
    logicalLineCount.value = 0
    lines.value = []
    parsing.value = false
    closeSearch(false)
    return
  }

  // 短原始值/短字符串直接同步处理，避免无谓闪屏；对象与长字符串走分帧，避免阻断首帧绘制
  const isSmallPrimitive =
    typeof rawContent !== 'object' &&
    (typeof rawContent !== 'string' || rawContent.length <= 4096)

  if (!props.defer || isSmallPrimitive) {
    applyContent(rawContent)
    return
  }

  parsing.value = true
  empty.value = false
  lines.value = []

  const run = () => {
    scheduledHandle = null
    scheduledViaRaf = false
    if (currentSeq !== parseTaskSeq) return
    applyContent(rawContent)
  }

  if (typeof requestAnimationFrame === 'function') {
    scheduledViaRaf = true
    scheduledHandle = requestAnimationFrame(run)
  } else {
    scheduledViaRaf = false
    scheduledHandle = setTimeout(run, 0)
  }
}

watch(
  () => [props.content, props.maxLineChars, props.prettyLimit, props.maxVirtualLines] as const,
  ([nextContent]) => {
    scheduleParse(nextContent)
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  parseTaskSeq += 1
  cancelScheduledParse()
  if (copyResetTimer !== null) {
    clearTimeout(copyResetTimer)
    copyResetTimer = null
  }
  fullText = ''
  lines.value = []
})

/** 容器明确高度（px）：短内容紧凑展示，长内容封顶 maxHeight 启用虚拟滚动；打开浮层时保证不裁剪 */
const viewerHeightPx = computed(() => {
  const estimated = estimateVirtualTextHeight(displayedLines.value, {
    lineHeight: ITEM_MIN_HEIGHT,
    paddingY: LIST_PADDING_Y,
    maxHeight: props.maxHeight,
  })
  return searchOpen.value ? Math.max(estimated, FIND_OPEN_MIN_HEIGHT) : estimated
})

/** 行号列宽度：随最大行号位数自适应，等宽对齐不抖动 */
const gutterWidth = computed(() => {
  const digits = Math.max(2, String(Math.max(1, logicalLineCount.value)).length)
  return `${digits + 2}ch`
})

const metaSummary = computed(() => {
  if (empty.value || parsing.value) return ''
  const parts = [`${logicalLineCount.value.toLocaleString('zh-CN')} 行`, formatTextSize(charCount.value)]
  if (skippedPretty.value) parts.push('原样展示')
  if (truncated.value) parts.push('视图已截断')
  return parts.join(' · ')
})

const showHeader = computed(() => Boolean(props.title) || props.showToolbar)

async function handleCopy(): Promise<void> {
  if (empty.value || parsing.value) return
  if (copyResetTimer !== null) {
    clearTimeout(copyResetTimer)
    copyResetTimer = null
  }
  try {
    await copyToClipboard(fullText)
    copyState.value = 'copied'
    emit('copied')
  } catch (error) {
    copyState.value = 'error'
    emit('copy-error', error)
  }
  copyResetTimer = setTimeout(() => {
    copyState.value = 'idle'
    copyResetTimer = null
  }, 1500)
}
</script>

<template>
  <div
    class="flex flex-col"
    @keydown="handleContainerKeydown"
  >
    <div
      v-if="showHeader"
      class="flex items-center justify-between gap-[.8rem] mb-[.6rem] min-h-[2.4rem]"
    >
      <div class="flex items-center gap-[.8rem] min-w-0">
        <span
          v-if="title"
          class="text-small font-semibold text-strong shrink-0"
        >
          {{ title }}
        </span>
        <span
          v-if="showToolbar && metaSummary"
          class="text-xs text-secondary truncate"
        >
          {{ metaSummary }}
        </span>
      </div>

      <n-button
        v-if="showToolbar && !empty && !parsing"
        size="tiny"
        quaternary
        class="shrink-0"
        @click="handleCopy"
      >
        <template #icon>
          <n-icon>
            <CheckmarkOutline v-if="copyState === 'copied'" />
            <CopyOutline v-else />
          </n-icon>
        </template>
        {{ copyState === 'copied' ? '已复制' : copyState === 'error' ? '复制失败' : '复制' }}
      </n-button>
    </div>

    <!-- 分帧解析占位：避免大 body 阻塞弹窗首帧与基础信息展示 -->
    <div
      v-if="parsing"
      class="rounded-md bg-fill-2 px-[1rem] py-[1rem] text-xs text-secondary"
    >
      内容解析中…
    </div>

    <!-- 空值占位 -->
    <div
      v-else-if="empty"
      class="rounded-md bg-fill-2 px-[1rem] py-[1rem] font-mono text-xs leading-[2rem] text-secondary"
    >
      {{ emptyText }}
    </div>

    <!-- 内容容器：可聚焦（点击内容区或 Tab），按 Ctrl/⌘+F 呼出内置右上角搜索浮层 -->
    <div
      v-else
      ref="viewerRef"
      tabindex="0"
      :aria-label="title ? `${title}内容区` : '文本内容区'"
      aria-keyshortcuts="Control+F Meta+F"
      class="lm-vt-body relative rounded-md bg-fill-2 overflow-hidden outline-none"
    >
      <!-- VS Code 风格内置悬浮搜索框（右上角） -->
      <transition name="lm-vt-find">
        <div
          v-if="searchOpen"
          class="lm-vt-find absolute top-[.6rem] right-[1rem] z-10 flex items-center gap-[.3rem] max-w-[calc(100%-2rem)] rounded-md border border-line-strong bg-fill-1 px-[.6rem] py-[.3rem]"
          role="search"
          aria-label="容器内查找"
          @mousedown.stop
        >
          <n-icon
            :size="13"
            class="text-tertiary shrink-0"
            :component="SearchOutline"
          />
          <input
            ref="searchInputRef"
            v-model="searchKeyword"
            type="text"
            class="lm-vt-search__input w-[13rem] sm:w-[16rem] min-w-[7rem] bg-transparent text-xs text-strong outline-none"
            placeholder="查找"
            aria-label="查找内容"
            @keydown="handleSearchKeydown"
          />
          <span
            v-if="matchCountLabel"
            class="text-xs tabular-nums shrink-0 px-[.2rem]"
            :class="matchedLineIndices.length ? 'text-secondary' : 'text-error'"
          >
            {{ matchCountLabel }}
          </span>
          <span
            class="w-px h-[1.4rem] bg-line shrink-0"
            aria-hidden="true"
          />
          <n-button
            size="tiny"
            quaternary
            :disabled="!matchedLineIndices.length"
            aria-label="上一处匹配"
            title="上一处匹配 (Shift+Enter)"
            @click="stepMatch(-1)"
          >
            <template #icon>
              <n-icon :component="ChevronUpOutline" />
            </template>
          </n-button>
          <n-button
            size="tiny"
            quaternary
            :disabled="!matchedLineIndices.length"
            aria-label="下一处匹配"
            title="下一处匹配 (Enter)"
            @click="stepMatch(1)"
          >
            <template #icon>
              <n-icon :component="ChevronDownOutline" />
            </template>
          </n-button>
          <n-button
            size="tiny"
            :type="onlyMatched ? 'primary' : 'default'"
            :secondary="onlyMatched"
            :quaternary="!onlyMatched"
            @click="onlyMatched = !onlyMatched"
          >
            仅看匹配
          </n-button>
          <n-button
            size="tiny"
            quaternary
            aria-label="关闭查找"
            title="关闭 (Esc)"
            @click="closeSearch()"
          >
            <template #icon>
              <n-icon :component="CloseOutline" />
            </template>
          </n-button>
        </div>
      </transition>

      <!-- 仅看匹配无结果占位（留在容器内，确保右上角悬浮搜索框不消失且不遮挡提示） -->
      <div
        v-if="onlyMatched && trimmedKeyword && !displayedLines.length"
        class="px-[1rem] pb-[1.6rem] text-center text-xs text-secondary"
        :class="searchOpen ? 'pt-[4.6rem]' : 'pt-[1.6rem]'"
      >
        未找到包含「{{ trimmedKeyword }}」的内容
      </div>

      <!-- 虚拟滚动主体：NVirtualList 自身不带 border 且 padding 为数字 px -->
      <n-virtual-list
        v-else
        ref="virtualListRef"
        :items="displayedLines"
        :item-size="ITEM_MIN_HEIGHT"
        item-resizable
        key-field="key"
        :padding-top="LIST_PADDING_Y"
        :padding-bottom="LIST_PADDING_Y"
        :style="{ height: `${viewerHeightPx / 10}rem` }"
      >
        <template #default="{ item }">
          <div
            class="flex items-start px-[1rem] font-mono text-xs leading-[2rem] min-h-[2rem] text-default"
            :class="{ 'lm-vt-row--active': activeMatchLineKey === item.key }"
          >
            <span
              class="shrink-0 select-none text-right pr-[1rem] text-tertiary tabular-nums"
              :style="{ width: gutterWidth }"
            >{{ item.lineNo ?? '↳' }}</span>
            <span class="min-w-0 flex-1 whitespace-pre-wrap break-all">
              <template v-if="trimmedKeyword && item.text">
                <template
                  v-for="(seg, segIdx) in splitHighlightSegments(item.text, trimmedKeyword)"
                  :key="segIdx"
                >
                  <mark v-if="seg.hit" class="lm-vt-hit">{{ seg.text }}</mark>
                  <template v-else>{{ seg.text }}</template>
                </template>
              </template>
              <template v-else>{{ item.text || ' ' }}</template>
            </span>
          </div>
        </template>
      </n-virtual-list>
    </div>
  </div>
</template>

<style scoped>
.lm-vt-body {
  border: 0.1rem solid transparent;
  transition: border-color 150ms ease;
}

.lm-vt-body:focus-within {
  border-color: var(--c-primary-edge);
}

.lm-vt-find {
  box-shadow: 0 0.4rem 1.4rem rgba(0, 0, 0, 0.12);
}

:global(html.dark) .lm-vt-find {
  box-shadow: 0 0.4rem 1.6rem rgba(0, 0, 0, 0.45);
}

.lm-vt-find-enter-active,
.lm-vt-find-leave-active {
  transition: opacity 120ms ease, transform 120ms ease;
}

.lm-vt-find-enter-from,
.lm-vt-find-leave-to {
  opacity: 0;
  transform: translateY(-0.4rem);
}

@media (prefers-reduced-motion: reduce) {
  .lm-vt-body,
  .lm-vt-find-enter-active,
  .lm-vt-find-leave-active {
    transition: none;
  }
}

.lm-vt-search__input::placeholder {
  color: var(--c-tertiary);
}

.lm-vt-row--active {
  background-color: var(--c-primary-tint);
}

.lm-vt-hit {
  padding: 0 0.1rem;
  color: var(--c-strong);
  background-color: rgba(var(--n-warning-color), 0.32);
  border-radius: 0.2rem;
}
</style>
