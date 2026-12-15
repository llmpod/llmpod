<script setup lang="ts">
import { message, useBreakpoint } from '@repo/hooks'
import { CheckmarkOutline, CopyOutline } from '@vicons/ionicons5'
import { NButton, NDrawer, NDrawerContent, NIcon, NTab, NTabs } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { copyToClipboard } from '../../../utils/clipboard'
import type { PlaygroundCodeSnapshot, PlaygroundCodeVariant } from '../types'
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

onBeforeUnmount(() => clearTimeout(copyTimer))
</script>

<template>
  <n-drawer
    :show="show"
    placement="right"
    :width="isMobile ? '94vw' : 580"
    :show-mask="isMobile"
    :trap-focus="isMobile"
    :block-scroll="isMobile"
    class="lm-code-drawer"
    @update:show="(value) => emit('update:show', value)"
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
  flex: 1;
  min-height: 36rem;
  overflow: auto;
  background: var(--c-terminal-bg);
  border: 1px solid var(--c-line-glass);
  border-radius: 0.6rem;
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
