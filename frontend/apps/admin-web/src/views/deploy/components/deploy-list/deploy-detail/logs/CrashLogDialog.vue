<script setup lang="ts">
import {
  CheckmarkOutline,
  ChevronDownOutline,
  ChevronUpOutline,
  CloseOutline,
  ContractOutline,
  CopyOutline,
  DownloadOutline,
  ExpandOutline,
  SearchOutline,
} from '@vicons/ionicons5'
import { copyToClipboard, message } from '@repo/hooks'
import { AnsiUp } from 'ansi_up'
import type { VirtualListInst } from 'naive-ui'
import type { DeployLogItem, EngineCrashLog } from '@/api/deployment'
import {
  findConsoleMatchIndices,
  formatAbsoluteTime,
  highlightAnsiHtml,
  htmlToPlainText,
  resolveCrashContainerName,
  splitLogTextToLines,
} from './logUtils'

/**
 * 引擎崩溃日志详情(静态渲染,无实时连接/轮询):复用容器日志终端的深色视觉与检索体验,
 * 数据完全来自部署日志接口返回的 extra.engine_log,不发起任何额外请求。
 */
const props = defineProps<{
  logItem: DeployLogItem
  engineLog: EngineCrashLog
  fullscreen?: boolean
  onToggleFullscreen?: () => void
}>()

const ansi = new AnsiUp()

const containerName = computed(() => resolveCrashContainerName(props.logItem))
const collectedAt = computed(() => formatAbsoluteTime(props.logItem.created_at))

const tailText = computed(() => props.engineLog.tail ?? '')
const tracebackText = computed(() => props.engineLog.traceback ?? '')
const hasTail = computed(() => tailText.value.trim().length > 0)
const hasTraceback = computed(() => tracebackText.value.trim().length > 0)

type CrashTab = 'tail' | 'traceback'
const activeTab = ref<CrashTab>(hasTail.value ? 'tail' : 'traceback')

const activeText = computed(() =>
  activeTab.value === 'traceback' ? tracebackText.value : tailText.value,
)

interface CrashLine {
  key: number
  raw: string
  html: string
  text: string
}

const lines = computed<CrashLine[]>(() =>
  splitLogTextToLines(activeText.value).map((raw, index) => {
    const html = ansi.ansi_to_html(raw)
    return { key: index, raw, html, text: htmlToPlainText(html) }
  }),
)

// ===== 检索 / 仅看匹配 / 换行 =====
const searchKeyword = ref('')
const onlyMatched = ref(false)
const wordWrap = ref(true)
const activeMatchCursor = ref(0)

const trimmedKeyword = computed(() => searchKeyword.value.trim())

const matchedLineIndices = computed(() =>
  findConsoleMatchIndices(lines.value, trimmedKeyword.value),
)

const displayedLines = computed<CrashLine[]>(() => {
  if (!onlyMatched.value || !trimmedKeyword.value) return lines.value
  return matchedLineIndices.value.map((index) => lines.value[index]!)
})

const activeMatchLineKey = computed<number | null>(() => {
  if (!matchedLineIndices.value.length) return null
  const clamped = Math.min(activeMatchCursor.value, matchedLineIndices.value.length - 1)
  const sourceIndex = matchedLineIndices.value[clamped]!
  return lines.value[sourceIndex]?.key ?? null
})

const matchCountLabel = computed(() => {
  if (!trimmedKeyword.value) return ''
  if (!matchedLineIndices.value.length) return '0 / 0'
  return `${activeMatchCursor.value + 1} / ${matchedLineIndices.value.length}`
})

const listRef = ref<VirtualListInst | null>(null)
const searchInputRef = ref<HTMLInputElement | null>(null)
const rootRef = ref<HTMLElement | null>(null)

function scrollToEnd() {
  // scrollTo?.():桩/降级环境下组件实例可能未暴露 scrollTo
  listRef.value?.scrollTo?.({ position: 'bottom', behavior: 'auto' })
}

function scrollToTop() {
  listRef.value?.scrollTo?.({ position: 'top', behavior: 'auto' })
}

function scrollToMatch(cursor: number) {
  if (!matchedLineIndices.value.length) return
  const total = matchedLineIndices.value.length
  const normalized = ((cursor % total) + total) % total
  activeMatchCursor.value = normalized
  const targetIndex = onlyMatched.value ? normalized : matchedLineIndices.value[normalized]!
  listRef.value?.scrollTo?.({ index: targetIndex })
}

function stepMatch(delta: number) {
  if (!matchedLineIndices.value.length) return
  scrollToMatch(activeMatchCursor.value + delta)
}

function clearSearch() {
  searchKeyword.value = ''
  onlyMatched.value = false
}

function handleSearchKeydown(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229) return
  if (e.key === 'Escape') {
    e.preventDefault()
    clearSearch()
    rootRef.value?.focus({ preventScroll: true })
    return
  }
  if (e.key === 'Enter') {
    e.preventDefault()
    stepMatch(e.shiftKey ? -1 : 1)
  }
}

function onRootKeyDown(e: KeyboardEvent) {
  const isMod = e.ctrlKey || e.metaKey
  if (isMod && e.key.toLowerCase() === 'f') {
    e.preventDefault()
    searchInputRef.value?.focus()
    searchInputRef.value?.select()
  }
}

function renderLineHtml(item: CrashLine): string {
  const html = trimmedKeyword.value ? highlightAnsiHtml(item.html, trimmedKeyword.value) : item.html
  return html || '&nbsp;'
}

// ===== 当前 Tab 纯文本(复制/下载) =====
const activePlainText = computed(() => lines.value.map((line) => line.text).join('\n'))

const copied = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | null = null
function clearCopyTimer() {
  if (copyTimer) {
    clearTimeout(copyTimer)
    copyTimer = null
  }
}

async function copyActive() {
  try {
    await copyToClipboard(activePlainText.value)
  } catch {
    message.error('复制失败，请手动复制')
    return
  }
  copied.value = true
  clearCopyTimer()
  copyTimer = setTimeout(() => {
    copied.value = false
    copyTimer = null
  }, 1500)
}

function sanitizeFileName(name: string): string {
  return name.replace(/[\\/:*?"<>|]/g, '-')
}

function downloadActive() {
  if (typeof document === 'undefined') return
  const suffix = activeTab.value === 'traceback' ? 'traceback' : 'crash'
  const fileName = `${sanitizeFileName(containerName.value)}-${suffix}.log`
  const blob = new Blob([activePlainText.value], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = fileName
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

function toggleFullscreen() {
  props.onToggleFullscreen?.()
}

function switchTab(tab: CrashTab) {
  if (activeTab.value === tab) return
  activeTab.value = tab
}

// ===== 贴底补滚:虚拟列表首次滚底后行高重测会撑高内容,需两帧 + 80ms 兜底贴底 =====
let disposed = false
let settleRaf1: number | null = null
let settleRaf2: number | null = null
let settleTimer: ReturnType<typeof setTimeout> | null = null

function cancelBottomSettle() {
  if (settleRaf1 !== null) {
    cancelAnimationFrame(settleRaf1)
    settleRaf1 = null
  }
  if (settleRaf2 !== null) {
    cancelAnimationFrame(settleRaf2)
    settleRaf2 = null
  }
  if (settleTimer !== null) {
    clearTimeout(settleTimer)
    settleTimer = null
  }
}

function shouldSettleBottom(): boolean {
  return !disposed && activeTab.value === 'tail' && !trimmedKeyword.value
}

/**
 * 贴底补滚:先立即滚底,随后在两帧 requestAnimationFrame 与一次 80ms 定时器后
 * 若仍处于 tail Tab 且无搜索词再补调 scrollToEnd,避免 item-resizable 折行重测后最后一行被裁半行。
 */
function scrollToBottomSettled() {
  cancelBottomSettle()
  scrollToEnd()
  settleRaf1 = requestAnimationFrame(() => {
    settleRaf1 = null
    settleRaf2 = requestAnimationFrame(() => {
      settleRaf2 = null
      if (shouldSettleBottom()) scrollToEnd()
    })
  })
  settleTimer = setTimeout(() => {
    settleTimer = null
    if (shouldSettleBottom()) scrollToEnd()
  }, 80)
}

/** 切换 Tab:有搜索命中定位第一处,否则正文滚底、堆栈滚顶 */
function scrollDefaultForTab() {
  if (trimmedKeyword.value && matchedLineIndices.value.length) {
    scrollToMatch(0)
    return
  }
  if (activeTab.value === 'tail') scrollToBottomSettled()
  else scrollToTop()
}

watch(activeTab, () => {
  cancelBottomSettle()
  activeMatchCursor.value = 0
  void nextTick(scrollDefaultForTab)
})

watch([trimmedKeyword, onlyMatched], ([keyword]) => {
  cancelBottomSettle()
  activeMatchCursor.value = 0
  if (keyword && matchedLineIndices.value.length > 0) {
    void nextTick(() => scrollToMatch(0))
  }
})

onMounted(() => {
  if (activeTab.value !== 'tail') return
  void nextTick(scrollToBottomSettled)
})

onBeforeUnmount(() => {
  disposed = true
  cancelBottomSettle()
  clearCopyTimer()
})
</script>

<template>
  <div
    ref="rootRef"
    tabindex="0"
    class="flex flex-col outline-none"
    :class="{ 'h-full flex-1 min-h-0': fullscreen }"
    @keydown="onRootKeyDown"
  >
    <!-- 顶部元信息 -->
    <div class="bg-fill-2 border border-line rounded-md px-[1.2rem] py-[.8rem] mb-[1rem]">
      <div class="flex items-center gap-x-[2rem] gap-y-[.4rem] flex-wrap text-xs">
        <span class="flex items-center gap-[.6rem] min-w-0">
          <span class="text-secondary shrink-0">容器名称</span>
          <span class="font-mono text-strong break-all">{{ containerName }}</span>
        </span>
        <span class="flex items-center gap-[.6rem]">
          <span class="text-secondary shrink-0">采集时间</span>
          <span class="tabular-nums text-default">{{ collectedAt }}</span>
        </span>
        <span
          v-if="engineLog.lines != null && engineLog.lines > 0"
          class="flex items-center gap-[.6rem]"
        >
          <span class="text-secondary shrink-0">有效行数</span>
          <span class="tabular-nums text-secondary">{{ engineLog.lines }} 行</span>
        </span>
      </div>
    </div>

    <!-- Tab 与主操作栏 -->
    <div class="flex items-center justify-between gap-[.8rem] flex-wrap mb-[.8rem]">
      <div
        class="inline-flex items-center gap-[.2rem] p-[.2rem] rounded-md bg-fill-2 border border-line"
      >
        <button
          v-if="hasTail"
          type="button"
          class="crash-log-tab text-small leading-[1.4]"
          :class="
            activeTab === 'tail'
              ? 'crash-log-tab--active font-medium'
              : 'text-secondary hover:text-strong'
          "
          @click="switchTab('tail')"
        >
          日志正文
        </button>
        <button
          v-if="hasTraceback"
          type="button"
          class="crash-log-tab text-small leading-[1.4]"
          :class="
            activeTab === 'traceback'
              ? 'crash-log-tab--active font-medium'
              : 'text-secondary hover:text-strong'
          "
          @click="switchTab('traceback')"
        >
          异常堆栈
        </button>
      </div>
      <div class="flex items-center gap-[.4rem]">
        <n-button size="tiny" quaternary :disabled="!lines.length" @click="copyActive">
          <template #icon>
            <n-icon :component="copied ? CheckmarkOutline : CopyOutline" />
          </template>
          {{ copied ? '已复制' : '复制' }}
        </n-button>
        <n-button size="tiny" quaternary :disabled="!lines.length" @click="downloadActive">
          <template #icon>
            <n-icon :component="DownloadOutline" />
          </template>
          下载
        </n-button>
        <n-button size="tiny" quaternary @click="toggleFullscreen">
          <template #icon>
            <n-icon :component="fullscreen ? ContractOutline : ExpandOutline" />
          </template>
          {{ fullscreen ? '退出全屏' : '全屏' }}
        </n-button>
      </div>
    </div>

    <!-- 检索与显示工具条 -->
    <div class="flex items-center gap-[.6rem] mb-[.8rem] flex-wrap">
      <div
        class="console-search-box flex items-center gap-[.6rem] flex-1 min-w-[20rem] h-[2.8rem] px-[.8rem] rounded-md border border-line-strong bg-fill-1"
      >
        <n-icon :size="14" class="text-tertiary shrink-0" :component="SearchOutline" />
        <input
          ref="searchInputRef"
          v-model="searchKeyword"
          type="text"
          class="console-search-input flex-1 min-w-0 bg-transparent text-xs text-strong outline-none"
          placeholder="搜索日志（Ctrl+F，Enter 下一个，Shift+Enter 上一个）"
          @keydown="handleSearchKeydown"
        />
        <span
          v-if="matchCountLabel"
          class="text-xs tabular-nums shrink-0"
          :class="matchedLineIndices.length ? 'text-secondary' : 'text-error'"
        >
          {{ matchCountLabel }}
        </span>
        <n-button
          v-if="searchKeyword"
          size="tiny"
          quaternary
          circle
          aria-label="清空搜索"
          @click="clearSearch"
        >
          <template #icon>
            <n-icon :component="CloseOutline" />
          </template>
        </n-button>
      </div>
      <n-button
        size="tiny"
        quaternary
        :disabled="!matchedLineIndices.length"
        aria-label="上一处匹配"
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
        :type="wordWrap ? 'default' : 'primary'"
        @click="wordWrap = !wordWrap"
      >
        {{ wordWrap ? '自动换行' : '不换行' }}
      </n-button>
    </div>

    <!-- 静态日志区(终端风格深底) -->
    <div class="relative" :class="fullscreen ? 'flex-1 min-h-0 flex flex-col' : ''">
      <div
        v-if="!lines.length"
        class="flex items-center justify-center rounded-md border border-line bg-gray-900"
        :class="fullscreen ? 'flex-1 min-h-0' : 'h-[46rem]'"
      >
        <n-empty size="small" description="暂无日志" class="!text-gray-100" />
      </div>
      <div
        v-else-if="onlyMatched && trimmedKeyword && !displayedLines.length"
        class="flex items-center justify-center rounded-md border border-line bg-gray-900"
        :class="fullscreen ? 'flex-1 min-h-0' : 'h-[46rem]'"
      >
        <n-empty
          size="small"
          :description="`未找到包含「${trimmedKeyword}」的日志`"
          class="!text-gray-100"
        />
      </div>
      <!-- padding-top/bottom 必须传数字:vueuc/seemly depx() 只认数字/px,rem 字符串得 NaN
           会毒化滚动窗口计算,行数超过一屏后列表恒空白 -->
      <n-virtual-list
        v-else
        ref="listRef"
        :items="displayedLines"
        :item-size="22"
        item-resizable
        key-field="key"
        :padding-top="6"
        :padding-bottom="6"
        class="rounded-md border border-line bg-gray-900 px-[1rem] font-mono text-xs text-gray-100"
        :class="fullscreen ? 'flex-1 min-h-0' : 'h-[46rem]'"
      >
        <template #default="{ item }">
          <div
            :data-crash-line="item.key"
            class="leading-[1.8] min-h-[1.8em]"
            :class="[
              wordWrap ? 'whitespace-pre-wrap [overflow-wrap:anywhere]' : 'whitespace-pre',
              { 'console-search-active-row': activeMatchLineKey === item.key },
            ]"
            v-html="renderLineHtml(item)"
          />
        </template>
      </n-virtual-list>
    </div>

    <LmAlert v-if="engineLog.truncated === true" type="warning" class="mt-[.8rem]">
      日志内容已截断，仅保留部分现场日志。
    </LmAlert>
  </div>
</template>

<style scoped>
.crash-log-tab {
  padding: 0.4rem 1rem;
  border: 1px solid transparent;
  border-radius: 0.4rem;
  background-color: transparent;
  font-family: inherit;
  cursor: pointer;
  transition:
    color 0.2s,
    background-color 0.2s,
    border-color 0.2s;
}

.crash-log-tab--active {
  color: var(--c-primary-text);
  background-color: var(--c-primary-tint);
  border: 1px solid var(--c-primary-edge);
}

.console-search-input::placeholder {
  color: var(--c-tertiary);
}

.console-search-active-row {
  background-color: rgba(var(--n-primary-color), 0.24);
}

:deep(.console-search-hit) {
  padding: 0 0.1rem;
  color: var(--c-terminal-bg);
  background-color: var(--c-progress);
  border-radius: 0.2rem;
}
</style>

<style>
/* 全屏态:弹窗卡片与内容区 flex 撑满视口,避免外层/内层双滚动条 */
.lm-dialog.crash-log-dialog--fullscreen {
  top: 0 !important;
  left: 0 !important;
  margin: 0 !important;
  transform: none !important;
  display: flex;
  flex-direction: column;
  height: 100vh;
}

.lm-dialog.crash-log-dialog--fullscreen .n-card-header {
  flex-shrink: 0;
}

.lm-dialog.crash-log-dialog--fullscreen .n-card-content {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
</style>
