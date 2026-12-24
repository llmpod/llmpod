<script setup lang="ts">
import { copyToClipboard, message, protocolBrandIcon } from '@repo/hooks'
import { CheckmarkOutline, ChevronDownOutline, CopyOutline } from '@vicons/ionicons5'
import {
  buildModelApiGuides,
  useStore,
  type ApiGuideLang,
  type ModelApiGuide,
  type RouteData,
} from './useStore'

const props = defineProps<{
  model: RouteData
}>()

const LANG_OPTIONS: ReadonlyArray<{ value: ApiGuideLang; label: string }> = [
  { value: 'curl', label: 'cURL' },
  { value: 'python', label: 'Python' },
  { value: 'nodejs', label: 'Node.js' },
]

const { proxyBaseUrl, fetchProxyEndpoint } = useStore()

onMounted(() => {
  void fetchProxyEndpoint()
})

const guides = computed<ModelApiGuide[]>(() =>
  buildModelApiGuides(props.model, proxyBaseUrl.value),
)

const selectedGuideKey = ref('')
const activeLang = ref<ApiGuideLang>('curl')
const popoverShow = ref(false)

watch(
  guides,
  (list) => {
    if (!list.length) return
    if (!list.some((item) => item.key === selectedGuideKey.value)) {
      selectedGuideKey.value = list[0].key
    }
  },
  { immediate: true },
)

const currentGuide = computed<ModelApiGuide>(
  () => guides.value.find((item) => item.key === selectedGuideKey.value) ?? guides.value[0],
)

const currentSnippet = computed(() => currentGuide.value?.snippets[activeLang.value] ?? '')

const copiedBaseUrl = ref(false)
const copiedSnippet = ref(false)
const codePreRef = ref<HTMLPreElement | null>(null)
let baseUrlTimer: ReturnType<typeof setTimeout> | undefined
let snippetTimer: ReturnType<typeof setTimeout> | undefined

function resetCodeScroll() {
  if (codePreRef.value) {
    codePreRef.value.scrollTop = 0
    codePreRef.value.scrollLeft = 0
  }
}

watch(selectedGuideKey, () => {
  copiedBaseUrl.value = false
  copiedSnippet.value = false
  resetCodeScroll()
})

watch(activeLang, () => {
  copiedSnippet.value = false
  resetCodeScroll()
})

function selectGuide(key: string) {
  selectedGuideKey.value = key
  popoverShow.value = false
}

async function copyBaseUrl() {
  const url = currentGuide.value?.baseUrl
  if (!url) return
  try {
    await copyToClipboard(url)
    copiedBaseUrl.value = true
    message.success('已复制 Base URL')
    if (baseUrlTimer) clearTimeout(baseUrlTimer)
    baseUrlTimer = setTimeout(() => {
      copiedBaseUrl.value = false
    }, 1500)
  } catch {
    message.error('复制失败，请手动复制')
  }
}

async function copySnippet() {
  const code = currentSnippet.value
  if (!code) return
  try {
    await copyToClipboard(code)
    copiedSnippet.value = true
    message.success('已复制接入示例')
    if (snippetTimer) clearTimeout(snippetTimer)
    snippetTimer = setTimeout(() => {
      copiedSnippet.value = false
    }, 1500)
  } catch {
    message.error('复制失败，请手动复制')
  }
}

onBeforeUnmount(() => {
  if (baseUrlTimer) clearTimeout(baseUrlTimer)
  if (snippetTimer) clearTimeout(snippetTimer)
})

defineExpose({
  copySnippet,
  copiedSnippet,
})
</script>

<template>
  <div
    v-if="currentGuide"
    class="flex flex-col gap-[1.2rem]"
  >
    <!-- Base URL（按协议切换 + 复制） -->
    <div class="flex flex-col gap-[.5rem]">
      <span class="text-xs text-secondary">Base URL</span>
      <div class="flex items-center gap-[.8rem]">
        <n-popover
          v-if="guides.length > 1"
          v-model:show="popoverShow"
          trigger="click"
          placement="bottom-start"
          :show-arrow="false"
          width="trigger"
          :style="{ padding: '.4rem', borderRadius: '1rem' }"
        >
          <template #trigger>
            <button
              type="button"
              class="api-url-trigger api-url-trigger--interactive flex h-[3.8rem] min-w-0 flex-1 items-center justify-between gap-[.6rem] rounded-[1rem] px-[1.2rem] text-left"
              aria-label="切换接入协议与 Base URL"
            >
              <span class="flex min-w-0 flex-1 items-center gap-[.6rem]">
                <n-icon
                  v-if="protocolBrandIcon(currentGuide.protocol)"
                  :size="15"
                  class="shrink-0"
                  :component="protocolBrandIcon(currentGuide.protocol)!"
                />
                <span
                  class="min-w-0 flex-1 truncate font-mono text-xs font-medium"
                  :class="currentGuide.baseUrl ? 'text-strong' : 'text-secondary'"
                >
                  {{ currentGuide.displayBaseUrl }}
                </span>
              </span>
              <span class="flex shrink-0 items-center gap-[.45rem]">
                <span class="rounded-[.4rem] bg-fill-4 px-[.55rem] py-[.15rem] text-xs text-secondary">
                  {{ currentGuide.shortLabel }}
                </span>
                <n-icon
                  :size="15"
                  class="text-icon transition-transform duration-150"
                  :class="{ 'rotate-180': popoverShow }"
                >
                  <ChevronDownOutline />
                </n-icon>
              </span>
            </button>
          </template>

          <div class="flex flex-col gap-[.25rem]">
            <button
              v-for="item in guides"
              :key="item.key"
              type="button"
              class="api-guide-option flex w-full items-center justify-between gap-[.8rem] rounded-[.7rem] px-[1rem] py-[.75rem] text-left"
              :class="{ 'api-guide-option--active': item.key === currentGuide.key }"
              @click="selectGuide(item.key)"
            >
              <div class="flex min-w-0 flex-1 flex-col gap-[.2rem]">
                <div class="flex items-center gap-[.45rem]">
                  <n-icon
                    v-if="protocolBrandIcon(item.protocol)"
                    :size="14"
                    class="shrink-0"
                    :component="protocolBrandIcon(item.protocol)!"
                  />
                  <span class="truncate text-xs font-semibold text-strong">{{ item.title }}</span>
                </div>
                <span class="truncate font-mono text-xs text-secondary">{{ item.displayBaseUrl }}</span>
              </div>
              <n-icon
                v-if="item.key === currentGuide.key"
                :size="16"
                class="shrink-0 text-primary"
              >
                <CheckmarkOutline />
              </n-icon>
            </button>
          </div>
        </n-popover>

        <div
          v-else
          class="api-url-trigger flex h-[3.8rem] min-w-0 flex-1 items-center gap-[.6rem] rounded-[1rem] px-[1.2rem]"
        >
          <n-icon
            v-if="protocolBrandIcon(currentGuide.protocol)"
            :size="15"
            class="shrink-0"
            :component="protocolBrandIcon(currentGuide.protocol)!"
          />
          <span
            class="min-w-0 flex-1 truncate font-mono text-xs font-medium"
            :class="currentGuide.baseUrl ? 'text-strong' : 'text-secondary'"
          >
            {{ currentGuide.displayBaseUrl }}
          </span>
        </div>

        <button
          type="button"
          class="api-pill-btn shrink-0 text-xs"
          :disabled="!currentGuide.baseUrl"
          @click="copyBaseUrl"
        >
          <n-icon
            :size="14"
            class="api-pill-btn__icon"
          >
            <CheckmarkOutline v-if="copiedBaseUrl" />
            <CopyOutline v-else />
          </n-icon>
          <span>{{ copiedBaseUrl ? '已复制' : '复制' }}</span>
        </button>
      </div>
    </div>

    <!-- 接入示例卡片 -->
    <div class="api-example-card flex flex-col gap-[1.2rem] rounded-[1.2rem] p-[1.5rem]">
      <div class="flex items-start justify-between gap-[.8rem]">
        <div class="min-w-0 flex-1">
          <div class="text-sm font-semibold text-strong">
            接入示例
          </div>
          <div class="mt-[.25rem] truncate text-xs text-secondary">
            {{ currentGuide.title }}
          </div>
        </div>
        <code class="shrink-0 whitespace-nowrap rounded-[.4rem] bg-fill-4 px-[.6rem] py-[.2rem] font-mono text-xs text-secondary">
          {{ currentGuide.endpoint }}
        </code>
      </div>

      <div class="flex flex-wrap items-center justify-between gap-[.8rem]">
        <div
          class="api-lang-track"
          role="tablist"
          aria-label="接入示例语言切换"
        >
          <button
            v-for="opt in LANG_OPTIONS"
            :key="opt.value"
            type="button"
            role="tab"
            :aria-selected="activeLang === opt.value"
            class="api-lang-tab text-xs"
            :class="{ 'api-lang-tab--active': activeLang === opt.value }"
            @click="activeLang = opt.value"
          >
            {{ opt.label }}
          </button>
        </div>

        <button
          type="button"
          class="api-pill-btn api-pill-btn--sm shrink-0 text-xs"
          @click="copySnippet"
        >
          <n-icon
            :size="14"
            class="api-pill-btn__icon"
          >
            <CheckmarkOutline v-if="copiedSnippet" />
            <CopyOutline v-else />
          </n-icon>
          <span>{{ copiedSnippet ? '已复制' : '复制' }}</span>
        </button>
      </div>

      <pre
        ref="codePreRef"
        class="api-code-pre h-[28rem] overflow-auto rounded-[.8rem] bg-fill-2 px-[1.2rem] py-[1rem] font-mono text-xs leading-[1.7] text-strong"
      ><code>{{ currentSnippet }}</code></pre>

      <div class="flex flex-wrap items-center justify-between gap-[.5rem] text-xs text-secondary">
        <span>将密钥设置为环境变量 <code class="font-mono text-default">LLMPOD_API_KEY</code>。</span>
        <slot name="extra-hint" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.api-url-trigger {
  border: 1px solid var(--c-line-strong);
  background-color: var(--c-fill-1);
  transition: border-color 0.16s ease;
}

.api-url-trigger--interactive {
  cursor: pointer;
}

.api-url-trigger--interactive:hover {
  border-color: var(--c-primary-edge);
}

.api-guide-option {
  border: none;
  background-color: transparent;
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.api-guide-option:hover {
  background-color: var(--c-fill-4);
}

.api-guide-option--active {
  background-color: rgba(var(--n-primary-color), 0.08);
}

.api-example-card {
  border: 1px solid var(--c-line-strong);
  background-color: var(--c-fill-1);
}

:global(html.dark) .api-example-card {
  border-color: var(--c-line);
}

.api-lang-track {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  padding: 0.3rem;
  border-radius: 99.9rem;
  background-color: var(--c-fill-4);
}

.api-lang-tab {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 2.8rem;
  padding: 0 1.3rem;
  border: 1px solid transparent;
  border-radius: 99.9rem;
  background-color: transparent;
  color: var(--c-default);
  cursor: pointer;
  transition:
    background-color 0.16s ease,
    border-color 0.16s ease,
    color 0.16s ease,
    box-shadow 0.16s ease;
}

.api-lang-tab:hover {
  color: var(--c-strong);
}

.api-lang-tab--active {
  border-color: var(--c-line-strong);
  background-color: var(--c-fill-1);
  color: var(--c-strong);
  font-weight: 600;
  box-shadow: 0 0.1rem 0.25rem rgba(0, 0, 0, 0.06);
}

.api-pill-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.4rem;
  height: 3.8rem;
  padding: 0 1.4rem;
  border: 1px solid var(--c-line-strong);
  border-radius: 99.9rem;
  background-color: var(--c-fill-4);
  color: var(--c-strong);
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color 0.16s ease,
    border-color 0.16s ease,
    color 0.16s ease,
    opacity 0.16s ease;
}

.api-pill-btn--sm {
  height: 3.2rem;
  padding: 0 1.3rem;
}

.api-pill-btn__icon {
  color: var(--c-primary-text);
}

.api-pill-btn:hover:not(:disabled) {
  border-color: var(--c-primary-edge);
  background-color: rgba(var(--n-primary-color), 0.1);
  color: var(--c-primary-text);
}

.api-pill-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.api-code-pre {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
