<script setup lang="ts">
import { message, copyToClipboard } from '@repo/hooks'
import { resolvePlaygroundMode } from '@repo/naive-ui'
import { CheckmarkOutline, CopyOutline, TerminalOutline } from '@vicons/ionicons5'
import ModelApiAccessPanel from './ModelApiAccessPanel.vue'
import {
  billingRowsOf,
  formatContextLength,
  modelIconMetaOf,
  modelTypeMap,
  routeOriginMap,
  routeStatusMap,
  type RouteData,
} from './useStore'

const props = defineProps<{
  show: boolean
  model: RouteData | null
}>()
const emit = defineEmits<{ 'update:show': [value: boolean] }>()

const innerShow = computed({
  get: () => props.show,
  set: (value) => emit('update:show', value),
})

const router = useRouter()

/** 图标元数据(品牌 Logo 或类型语义图标) */
const iconMeta = computed(() => (props.model ? modelIconMetaOf(props.model) : null))

/** 复制成功后短暂显示对勾的标识 */
const copiedKey = ref('')
let copyTimer: ReturnType<typeof setTimeout> | undefined

/** 复制文本到剪贴板 */
async function copyText(text: string, key: string) {
  try {
    await copyToClipboard(text)
    copiedKey.value = key
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      copiedKey.value = ''
    }, 1500)
  } catch {
    message.error('复制失败,请手动复制')
  }
}

// 卸载时清理复制回退定时器,避免回调在卸载后触发
onUnmounted(() => {
  if (copyTimer) clearTimeout(copyTimer)
})

/** 在线调试:关闭抽屉并跳转 Playground(仅已发布模型);图像/视频类同步附带 ?tab= */
function goPlayground() {
  if (!props.model) return
  innerShow.value = false
  const mode = resolvePlaygroundMode(props.model.model_type)
  const query: Record<string, string> = { model: props.model.name }
  if (mode && mode !== 'chat') query.tab = mode
  router.push({ name: 'playground', query })
}

/** 获取 API Key:关闭抽屉并跳转 API Key 管理页 */
function goApiKey() {
  innerShow.value = false
  router.push({ name: 'api-key' })
}

/** 定价明细行 */
const billingRows = computed(() => {
  if (!props.model) return []
  return billingRowsOf(props.model)
})
</script>

<template>
  <n-drawer
    v-model:show="innerShow"
    :width="640"
  >
    <n-drawer-content
      closable
      header-class="market-drawer-header"
    >
      <template #header>
        <div
          v-if="model && iconMeta"
          class="flex w-full min-w-0 items-center gap-[.6rem] pr-[.5rem]"
        >
          <div
            class="flex h-[2.6rem] w-[2.6rem] shrink-0 items-center justify-center rounded-md"
            :class="`drawer-icon--${iconMeta.tone}`"
          >
            <n-icon :size="18">
              <component :is="iconMeta.icon" />
            </n-icon>
          </div>
          <span
            class="min-w-0 flex-1 truncate font-mono text-sm font-semibold text-strong"
            :title="model.name"
          >
            {{ model.name }}
          </span>
          <n-tag
            size="small"
            class="shrink-0"
            :type="(routeStatusMap[model.status] ?? { label: model.status, type: 'default' }).type"
            :bordered="false"
          >
            {{ (routeStatusMap[model.status] ?? { label: model.status, type: 'default' }).label }}
          </n-tag>
          <n-button
            v-if="model.status === 'published'"
            type="primary"
            size="small"
            class="shrink-0"
            @click="goPlayground"
          >
            <template #icon>
              <n-icon :size="14">
                <TerminalOutline />
              </n-icon>
            </template>
            调试
          </n-button>
        </div>
      </template>

      <div
        v-if="model"
        class="flex flex-col gap-[1.2rem]"
      >
        <!-- 已下架状态提示 -->
        <div
          v-if="model.status === 'unpublished'"
          class="rounded-md border border-line-strong bg-fill-2 px-[1rem] py-[.75rem] text-xs text-default"
        >
          该模型当前已下架，暂不可在线调试或对外调用，以下为历史配置与计费参考。
        </div>

        <!-- 基本信息 -->
        <section>
          <div class="mb-[.5rem] text-sm font-semibold text-strong">
            基本信息
          </div>
          <n-descriptions
            size="small"
            :column="1"
            bordered
            label-placement="left"
            label-class="w-[10rem]"
          >
            <n-descriptions-item label="模型名称">
              <div class="flex min-w-0 items-center gap-[.35rem]">
                <span class="min-w-0 break-all font-mono">{{ model.name }}</span>
                <n-button
                  text
                  size="tiny"
                  class="shrink-0"
                  @click="copyText(model.name, 'modelName')"
                >
                  <n-icon :component="copiedKey === 'modelName' ? CheckmarkOutline : CopyOutline" />
                </n-button>
              </div>
            </n-descriptions-item>
            <n-descriptions-item label="模型类型">
              {{ modelTypeMap[model.model_type] ?? model.model_type }}
            </n-descriptions-item>
            <n-descriptions-item label="模型描述">
              {{ model.description || '—' }}
            </n-descriptions-item>
            <n-descriptions-item label="最大上下文">
              {{ formatContextLength(model.context_length) }}
            </n-descriptions-item>
            <n-descriptions-item label="能力标签">
              <div
                v-if="model.tags.length"
                class="flex flex-wrap gap-[.25rem]"
              >
                <n-tag
                  v-for="tag in model.tags"
                  :key="tag"
                  size="small"
                  type="primary"
                  :bordered="false"
                >
                  {{ tag }}
                </n-tag>
              </div>
              <span v-else>—</span>
            </n-descriptions-item>
            <n-descriptions-item label="创建来源">
              {{ routeOriginMap[model.origin] ?? model.origin }}
            </n-descriptions-item>
            <n-descriptions-item label="失败切换">
              {{ model.failover_enabled ? `已启用(最多切换 ${model.failover_max_retries} 次)` : '未启用' }}
            </n-descriptions-item>
            <n-descriptions-item label="上线时间">
              {{ model.created_at.slice(0, 10) }}
            </n-descriptions-item>
          </n-descriptions>
        </section>

        <!-- 计费方案 -->
        <section>
          <div class="mb-[.5rem] text-sm font-semibold text-strong">
            计费方案
          </div>
          <div class="overflow-x-auto">
            <n-table
              size="small"
              :single-line="false"
            >
              <thead>
                <tr>
                  <th>计费维度</th>
                  <th>价格</th>
                  <th>说明</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="row in billingRows"
                  :key="row.dimension"
                >
                  <td>{{ row.dimension }}</td>
                  <td class="whitespace-nowrap">
                    {{ row.price }}
                  </td>
                  <td>{{ row.desc }}</td>
                </tr>
              </tbody>
            </n-table>
          </div>
        </section>

        <!-- API 接入 -->
        <section>
          <div class="mb-[.6rem] flex items-center justify-between gap-[.5rem]">
            <span class="text-sm font-semibold text-strong">API 接入</span>
            <n-button
              type="primary"
              size="small"
              @click="goApiKey"
            >
              获取 API Key
            </n-button>
          </div>
          <ModelApiAccessPanel :model="model" />
        </section>
      </div>
    </n-drawer-content>
  </n-drawer>
</template>

<style scoped>
/* 约束 teleport 抽屉主标题容器可收缩,防止窄屏下长模型名把关闭按钮挤出视口 */
:global(.market-drawer-header .n-drawer-header__main) {
  min-width: 0;
  flex: 1;
  overflow: hidden;
}

.drawer-icon--brand {
  border: 1px solid var(--c-line);
  background-color: var(--c-fill-4);
}

.drawer-icon--llm {
  border: 1px solid rgba(var(--n-primary-color), 0.16);
  background-color: var(--c-tag-purple);
  color: var(--c-primary-text);
}

.drawer-icon--multimodal {
  border: 1px solid color-mix(in srgb, var(--c-accent-blue) 18%, transparent);
  background-color: color-mix(in srgb, var(--c-tag-purple) 55%, var(--c-tag-pink));
  color: color-mix(in srgb, var(--c-accent-blue) 45%, var(--c-error-text));
}

.drawer-icon--image {
  border: 1px solid rgba(var(--n-warning-color), 0.22);
  background-color: rgba(var(--n-warning-color), 0.12);
  color: var(--c-warning-text);
}

.drawer-icon--tts {
  border: 1px solid rgba(var(--n-info-color), 0.2);
  background-color: var(--c-tag-blue);
  color: var(--c-accent-blue);
}

.drawer-icon--stt {
  border: 1px solid rgba(var(--n-success-color), 0.2);
  background-color: rgba(var(--n-success-color), 0.12);
  color: var(--c-success-text);
}

.drawer-icon--embedding {
  border: 1px solid color-mix(in srgb, var(--c-accent-teal) 24%, transparent);
  background-color: var(--c-tag-cyan);
  color: var(--c-accent-teal);
}

.drawer-icon--rerank {
  border: 1px solid rgba(var(--n-error-color), 0.18);
  background-color: var(--c-tag-pink);
  color: var(--c-error-text);
}

.drawer-icon--neutral {
  border: 1px solid var(--c-line);
  background-color: var(--c-fill-4);
  color: var(--c-icon);
}
</style>
