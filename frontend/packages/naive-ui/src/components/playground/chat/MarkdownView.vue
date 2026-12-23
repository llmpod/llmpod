<script setup lang="ts">
import { message } from '@repo/hooks'
import { CheckmarkOutline, CopyOutline } from '@vicons/ionicons5'
import { NIcon } from 'naive-ui'
import { onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { copyToClipboard } from '../../../utils/clipboard'
import { parseMarkdownBlocks, type MarkdownBlock } from './markdown-blocks'

const props = withDefaults(
  defineProps<{
    /** Markdown 源文本。 */
    source: string
    /** 流式渲染:节流刷新 + 复用已稳定前置块 + 自动补全未闭合代码块围栏。 */
    streaming?: boolean
  }>(),
  { streaming: false },
)

/** 流式渲染节流窗口(ms):高频 SSE 下封顶 ~20fps 解析,兼顾顺滑与主线程开销。 */
const STREAM_THROTTLE_MS = 50

const renderedSource = ref(props.source)
const blocks = shallowRef<MarkdownBlock[]>(parseMarkdownBlocks(props.source, props.streaming))

let throttleTimer: ReturnType<typeof setTimeout> | null = null
let lastFlushAt = 0

function cancelThrottle() {
  if (throttleTimer !== null) {
    clearTimeout(throttleTimer)
    throttleTimer = null
  }
}

function flushRender(source: string, streaming: boolean) {
  cancelThrottle()
  renderedSource.value = source
  lastFlushAt = Date.now()
  blocks.value = parseMarkdownBlocks(source, streaming, blocks.value)
}

watch(
  () => [props.source, props.streaming] as const,
  ([source, streaming], [prevSource, prevStreaming]) => {
    // 非流式、流式刚结束、内容重置/清空、或首个非空块到达:立即同步刷新
    const immediate =
      !streaming ||
      prevStreaming !== streaming ||
      source.length < (prevSource?.length ?? 0) ||
      renderedSource.value === ''
    if (immediate) {
      flushRender(source, streaming)
      return
    }
    const elapsed = Date.now() - lastFlushAt
    if (elapsed >= STREAM_THROTTLE_MS) {
      flushRender(source, streaming)
      return
    }
    if (throttleTimer === null) {
      throttleTimer = setTimeout(() => {
        throttleTimer = null
        flushRender(props.source, props.streaming)
      }, STREAM_THROTTLE_MS - elapsed)
    }
  },
)

/** 当前处于「已复制」反馈态的代码块下标(-1 表示无)。 */
const copiedBlockIndex = ref(-1)
let copyTimer: ReturnType<typeof setTimeout> | undefined

async function copyCodeBlock(code: string, index: number) {
  try {
    await copyToClipboard(code)
    copiedBlockIndex.value = index
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      copiedBlockIndex.value = -1
    }, 1500)
  } catch {
    message.error('复制失败,请手动选择复制')
  }
}

onBeforeUnmount(() => {
  cancelThrottle()
  clearTimeout(copyTimer)
})
</script>

<template>
  <div class="md-view">
    <template v-for="(block, index) in blocks" :key="index">
      <div v-if="block.type === 'code'" class="md-code">
        <div class="md-code__header">
          <span class="md-code__lang">{{ block.lang || 'text' }}</span>
          <button
            type="button"
            class="md-code__copy"
            :aria-label="copiedBlockIndex === index ? '已复制代码' : '复制代码'"
            @click="copyCodeBlock(block.code, index)"
          >
            <n-icon :size="14" :component="copiedBlockIndex === index ? CheckmarkOutline : CopyOutline" />
            <span>{{ copiedBlockIndex === index ? '已复制' : '复制代码' }}</span>
          </button>
        </div>
        <pre class="md-code__pre"><code><template
          v-for="(line, lineIdx) in block.lines"
          :key="lineIdx"
        ><span
          v-for="(token, tokenIdx) in line"
          :key="tokenIdx"
          :class="token.kind !== 'plain' ? `lm-hl--${token.kind}` : undefined"
        >{{ token.text }}</span><template v-if="lineIdx < block.lines.length - 1">&#10;</template></template></code></pre>
      </div>
      <!-- eslint-disable-next-line vue/no-v-html:内容已经过 DOMPurify 消毒 -->
      <div v-else class="md-view__block" v-html="block.html" />
    </template>
  </div>
</template>

<style scoped>
/* 正文由 v-html 注入,后代节点无 scoped 属性,作用于内容的选择器必须包 :deep() 才会生效 */
.md-view {
  font-size: 1.4rem;
  line-height: 1.7;
  color: var(--c-default);
  word-break: break-word;
}
.md-view > :first-child,
.md-view > :first-child :deep(:first-child) {
  margin-top: 0;
}
.md-view > :last-child,
.md-view > :last-child :deep(:last-child) {
  margin-bottom: 0;
}
.md-view :deep(p) {
  margin: 0 0 1em;
}
.md-view :deep(h1),
.md-view :deep(h2),
.md-view :deep(h3),
.md-view :deep(h4),
.md-view :deep(h5),
.md-view :deep(h6) {
  margin: 1.2em 0 0.6em;
  font-weight: 600;
  line-height: 1.4;
  color: var(--c-strong);
}
.md-view :deep(h1):first-child,
.md-view :deep(h2):first-child,
.md-view :deep(h3):first-child,
.md-view :deep(h4):first-child,
.md-view :deep(h5):first-child,
.md-view :deep(h6):first-child {
  margin-top: 0;
}
.md-view :deep(h1) {
  font-size: 1.8rem;
}
.md-view :deep(h2) {
  font-size: 1.7rem;
}
.md-view :deep(h3) {
  font-size: 1.6rem;
}
.md-view :deep(h4),
.md-view :deep(h5),
.md-view :deep(h6) {
  font-size: 1.5rem;
}
.md-view :deep(ul),
.md-view :deep(ol) {
  padding-left: 1.8em;
  margin: 0 0 1em;
}
.md-view :deep(li) {
  margin: 0.3em 0;
}
.md-view :deep(li) > p {
  margin-bottom: 0.3em;
}
.md-view :deep(a) {
  color: rgb(var(--n-primary-color));
  text-decoration: none;
}
.md-view :deep(a):hover {
  text-decoration: underline;
}
.md-view :deep(blockquote) {
  padding: 0.4em 1em;
  margin: 0 0 1em;
  color: var(--c-secondary);
  background: var(--c-fill-2);
  border-left: 0.3rem solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.md-view :deep(blockquote) > p {
  margin-bottom: 0;
}
.md-view :deep(code) {
  padding: 0.15em 0.5em;
  font-size: 1.3rem;
  font-family: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
  background: var(--c-fill-4);
  border-radius: 0.4rem;
}
.md-view :deep(pre) {
  padding: 1.2rem;
  margin: 0 0 1em;
  overflow-x: auto;
  background: var(--c-fill-4);
  border-radius: 0.8rem;
}
.md-view :deep(pre) code {
  padding: 0;
  font-size: 1.3rem;
  line-height: 1.6;
  background: transparent;
}
.md-view :deep(table) {
  display: block;
  max-width: 100%;
  margin: 0 0 1em;
  overflow-x: auto;
  border-collapse: collapse;
}
.md-view :deep(th),
.md-view :deep(td) {
  padding: 0.5em 0.8em;
  border: 1px solid var(--c-line-strong);
}
.md-view :deep(th) {
  font-weight: 600;
  color: var(--c-strong);
  background: var(--c-fill-2);
}
.md-view :deep(img) {
  max-width: 100%;
  border-radius: 0.4rem;
}
.md-view :deep(hr) {
  margin: 1.2em 0;
  border: none;
  border-top: 1px solid var(--c-line-strong);
}

.md-code {
  margin: 0 0 1em;
  overflow: hidden;
  background: var(--c-terminal-bg);
  border: 1px solid var(--c-line-glass);
  border-radius: 0.8rem;
}
.md-code__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
  padding: 0.6rem 1.2rem;
  border-bottom: 1px solid var(--c-line-glass);
}
.md-code__lang {
  font-family: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
  font-size: 1.2rem;
  color: var(--c-terminal-muted);
  text-transform: lowercase;
}
.md-code__copy {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.2rem 0.6rem;
  font-size: 1.2rem;
  line-height: 1.4;
  color: var(--c-terminal-icon);
  cursor: pointer;
  background: transparent;
  border: none;
  border-radius: 0.4rem;
  transition: color 0.15s ease, background-color 0.15s ease;
}
.md-code__copy:hover, .md-code__copy:focus-visible {
  color: var(--c-terminal-text);
  background: rgba(255, 255, 255, 0.08);
}
.md-code__copy:focus-visible {
  outline: 2px solid rgba(var(--n-primary-color), 0.55);
  outline-offset: 1px;
}
.md-code__pre {
  margin: 0 !important;
  padding: 1.2rem !important;
  overflow-x: auto;
  font-family: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
  font-size: 1.3rem;
  line-height: 1.6;
  color: var(--c-terminal-text);
  background: transparent !important;
  border-radius: 0 !important;
}
.md-code__pre code {
  padding: 0;
  font-family: inherit;
  font-size: inherit;
  line-height: inherit;
  color: inherit;
  background: transparent;
  white-space: pre;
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
