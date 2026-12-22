<script setup lang="ts">
import { message, useBreakpoint } from '@repo/hooks'
import { CheckmarkOutline, CopyOutline } from '@vicons/ionicons5'
import { NButton, NDrawer, NDrawerContent, NIcon } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { copyToClipboard } from '../../../utils/clipboard'
import { tokenizeCodeLines } from './highlight-code'

interface Props {
  show: boolean
  title?: string
  subtitle?: string
  hint?: string
  payload: Record<string, unknown> | null | undefined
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

const formattedJson = computed(() => {
  if (!props.payload) return '{}'
  try {
    return JSON.stringify(props.payload, null, 2)
  } catch {
    return '{}'
  }
})

const highlightedLines = computed(() => tokenizeCodeLines(formattedJson.value, 'json'))

const copied = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | undefined

watch(formattedJson, () => {
  copied.value = false
})

async function handleCopy() {
  try {
    await copyToClipboard(formattedJson.value)
    copied.value = true
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      copied.value = false
    }, 1500)
    message.success('已复制完整 JSON 响应')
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
    :width="isMobile ? '94vw' : 560"
    class="lm-json-drawer"
    @update:show="(value) => emit('update:show', value)"
  >
    <n-drawer-content closable :native-scrollbar="false" body-content-class="lm-json-drawer__wrap">
      <template #header>
        <div class="lm-json-drawer__header">
          <span class="lm-json-drawer__title">{{ title }}</span>
          <code v-if="subtitle" class="lm-json-drawer__sub">{{ subtitle }}</code>
        </div>
      </template>

      <div class="lm-json-drawer__viewer">
        <pre class="lm-json-drawer__pre"><code><span
          v-for="(line, lineIdx) in highlightedLines"
          :key="lineIdx"
          class="lm-json-drawer__line"
        ><span class="lm-json-drawer__gutter" aria-hidden="true">{{ lineIdx + 1 }}</span><span class="lm-json-drawer__content"><template v-if="line.length"><span
          v-for="(token, tokenIdx) in line"
          :key="tokenIdx"
          :class="token.kind !== 'plain' ? `lm-hl--${token.kind}` : undefined"
        >{{ token.text }}</span></template><template v-else>&nbsp;</template></span></span></code></pre>
      </div>

      <template #footer>
        <div class="lm-json-drawer__footer">
          <span class="lm-json-drawer__hint">{{ hint }}</span>
          <n-button type="primary" size="small" @click="handleCopy">
            <template #icon>
              <n-icon :component="copied ? CheckmarkOutline : CopyOutline" />
            </template>
            {{ copied ? '已复制' : '复制 JSON' }}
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
  background: var(--c-fill-4);
  border: 1px solid var(--c-line-strong);
  border-radius: 0.4rem;
}
.lm-json-drawer__viewer {
  flex: 1;
  min-height: 36rem;
  overflow: auto;
  background: var(--c-terminal-bg);
  border: 1px solid var(--c-line-glass);
  border-radius: 0.6rem;
}
.lm-json-drawer__pre {
  margin: 0;
  padding: 1.4rem 1.6rem 1.4rem 0;
  min-width: max-content;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 1.25rem;
  line-height: 1.65;
  color: var(--c-terminal-text);
}
.lm-json-drawer__line {
  display: flex;
  align-items: baseline;
}
.lm-json-drawer__gutter {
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
.lm-json-drawer__content {
  white-space: pre;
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
