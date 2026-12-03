<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronForwardOutline, SearchOutline } from '@vicons/ionicons5'
import { useDialog } from '@repo/hooks'
import {
  buildBoundEndpointGroups,
  filterBoundEndpointGroups,
  formatNumber,
  type BenchmarkBindingSnapshot,
  type BenchmarkDeploymentSnapshot,
  type BenchmarkLanding,
  type BenchmarkRunId,
  type BoundEndpointFilter,
  type BoundEndpointGroup,
  type BoundEndpointHealthTone,
  type BoundEndpointProtocolItem,
} from '../useStore'
import BenchmarkEndpointDetailModal from './BenchmarkEndpointDetailModal.vue'

const DEFAULT_VISIBLE_GROUPS = 6

const props = defineProps<{
  runId: BenchmarkRunId
  bindings: readonly BenchmarkBindingSnapshot[] | null | undefined
  deployments?: readonly BenchmarkDeploymentSnapshot[] | null | undefined
  landing?: BenchmarkLanding | null
}>()

const filterMode = ref<BoundEndpointFilter>('all')
const keyword = ref('')
const expanded = ref(false)

watch(
  () => props.runId,
  () => {
    filterMode.value = 'all'
    keyword.value = ''
    expanded.value = false
  },
)

const summary = computed(() => buildBoundEndpointGroups(props.bindings, props.deployments))

const fullGroupMap = computed(() => {
  const map = new Map<string, BoundEndpointGroup>()
  for (const group of summary.value.groups) {
    map.set(group.key, group)
  }
  return map
})

const deploymentMap = computed(() => {
  const map = new Map<string, BenchmarkDeploymentSnapshot>()
  for (const dep of props.deployments ?? []) {
    if (dep.deployment_id) {
      map.set(dep.deployment_id, dep)
    }
  }
  return map
})

const landingMap = computed(() => {
  const map = new Map<number, number>()
  for (const item of props.landing?.by_endpoint ?? []) {
    map.set(item.endpoint_id, item.requests)
  }
  return map
})

const showFilterBar = computed(
  () => summary.value.groupCount > 4 || summary.value.abnormalCount > 0,
)

const showSearch = computed(() => summary.value.groupCount > DEFAULT_VISIBLE_GROUPS)

const filteredGroups = computed(() =>
  filterBoundEndpointGroups(summary.value.groups, filterMode.value, keyword.value),
)

const hasOverflow = computed(() => filteredGroups.value.length > DEFAULT_VISIBLE_GROUPS)

const hiddenCount = computed(() => Math.max(0, filteredGroups.value.length - DEFAULT_VISIBLE_GROUPS))

const scrollConstrained = computed(
  () => expanded.value && filteredGroups.value.length > DEFAULT_VISIBLE_GROUPS,
)

function buildCardCornerLabel(group: BoundEndpointGroup): string {
  const parts: string[] = []
  if (summary.value.hasMixedSources) parts.push(group.sourceLabel)
  if (group.providerName) parts.push(group.providerName)
  return parts.join(' · ')
}

function buildCardMetaText(group: BoundEndpointGroup): string {
  const tokens: string[] = []
  if (group.deploymentName && !group.name.startsWith(group.deploymentName)) {
    tokens.push(`部署 ${group.deploymentName}`)
  }
  if (group.upstreamType === 'external' && group.servedModel && group.servedModel !== group.name) {
    tokens.push(group.servedModel)
  }
  if (summary.value.hasVariedRouting && group.uniformRouting && group.weight != null && group.priority != null) {
    tokens.push(`权重 ${group.weight} · 优先级 ${group.priority}`)
  }
  return tokens.join(' · ')
}

const visibleCards = computed(() => {
  const slice = expanded.value
    ? filteredGroups.value
    : filteredGroups.value.slice(0, DEFAULT_VISIBLE_GROUPS)
  return slice.map((group) => ({
    group,
    cornerLabel: buildCardCornerLabel(group),
    metaText: buildCardMetaText(group),
  }))
})

/** 1/2/4 张卡片保持 2 列对称，3 张及 5 张以上切 3 列，避免出现孤立尾卡 */
const gridColumnClass = computed(() => {
  const count = visibleCards.value.length
  if (count <= 2 || count === 4) return 'grid-cols-1 sm:grid-cols-2'
  return 'grid-cols-1 sm:grid-cols-2 xl:grid-cols-3'
})

function dotClass(tone: BoundEndpointHealthTone): string {
  return `bench-ep-dot--${tone}`
}

function healthTextClass(proto: BoundEndpointProtocolItem): string {
  if (proto.pillTone === 'down') return 'font-medium text-error-text'
  if (proto.pillTone === 'warn') return 'font-medium text-warning-text'
  if (proto.pillTone === 'muted' || !proto.enabled) return 'text-secondary'
  return proto.benchmarkable ? 'text-default' : 'text-secondary'
}

function formatPrimaryStatus(proto: BoundEndpointProtocolItem): string {
  if (!proto.enabled) {
    return proto.healthStatus === 'healthy' ? '已停用' : `${proto.healthLabel} · 已停用`
  }
  return proto.healthLabel
}

function openEndpointDetail(group: BoundEndpointGroup): void {
  const fullGroup = fullGroupMap.value.get(group.key) ?? group
  const deployment = fullGroup.deploymentId
    ? (deploymentMap.value.get(fullGroup.deploymentId) ?? null)
    : null
  useDialog({
    title: '绑定端点详情',
    component: BenchmarkEndpointDetailModal,
    area: 56,
    btn: false,
    props: {
      group: fullGroup,
      deployment,
      landingMap: landingMap.value,
    },
  })
}

function resetFilters(): void {
  filterMode.value = 'all'
  keyword.value = ''
}
</script>

<template>
  <div class="border-t border-line pt-[1.4rem]">
    <!-- 区块头：克制排版摘要 + 复用页面原生分段切换控件 -->
    <div class="mb-[1rem] flex flex-wrap items-center justify-between gap-x-[1.2rem] gap-y-[.8rem]">
      <div class="flex flex-wrap items-baseline gap-x-[.8rem] gap-y-[.25rem]">
        <span class="text-xs font-semibold text-strong">绑定端点</span>
        <span v-if="summary.totalBindings > 0" class="text-xs text-secondary tabular-nums">
          {{ formatNumber(summary.groupCount) }} 个端点
          · 可压测 {{ formatNumber(summary.benchmarkableCount) }} / {{ formatNumber(summary.totalBindings) }}
          <template v-if="summary.abnormalCount > 0">
            ·
            <span class="font-medium text-warning-text">
              异常 {{ formatNumber(summary.abnormalCount) }}
            </span>
          </template>
        </span>
      </div>

      <div
        v-if="summary.totalBindings > 0 && (showFilterBar || showSearch)"
        class="flex flex-wrap items-center gap-[.8rem]"
      >
        <n-radio-group
          v-if="showFilterBar"
          v-model:value="filterMode"
          size="small"
          class="dash-seg-group"
        >
          <n-radio-button value="all" label="全部" />
          <n-radio-button value="benchmarkable" label="可压测" />
          <n-radio-button
            v-if="summary.abnormalCount > 0"
            value="abnormal"
            :label="`异常 (${formatNumber(summary.abnormalCount)})`"
          />
        </n-radio-group>

        <n-input
          v-if="showSearch"
          v-model:value="keyword"
          size="small"
          clearable
          placeholder="搜索端点或协议"
          aria-label="搜索绑定端点"
          class="!w-[17rem]"
        >
          <template #prefix>
            <n-icon :size="13" class="text-icon">
              <SearchOutline />
            </n-icon>
          </template>
        </n-input>
      </div>
    </div>

    <!-- 空态 -->
    <div
      v-if="summary.totalBindings === 0"
      class="rounded-[.8rem] border border-dashed border-line-strong bg-fill-2 px-[1.4rem] py-[1.2rem] text-xs text-secondary"
    >
      暂无绑定端点快照
    </div>

    <!-- 筛选无命中 -->
    <div
      v-else-if="filteredGroups.length === 0"
      class="flex items-center justify-between gap-[1rem] rounded-[.8rem] border border-dashed border-line-strong bg-fill-2 px-[1.4rem] py-[1.2rem] text-xs text-secondary"
    >
      <span>当前筛选条件下无匹配端点</span>
      <button
        type="button"
        class="bench-ep-link-btn cursor-pointer border-0 bg-transparent px-[.4rem] py-[.15rem] text-xs font-medium text-[var(--c-primary-text)] transition-opacity hover:opacity-80"
        @click="resetFilters"
      >
        重置筛选
      </button>
    </div>

    <!-- 单端点可点击卡片网格 -->
    <template v-else>
      <div :class="scrollConstrained ? 'max-h-[34rem] overflow-y-auto pr-[.2rem]' : ''">
        <div class="grid gap-[1rem]" :class="gridColumnClass">
          <button
            v-for="{ group, cornerLabel, metaText } in visibleCards"
            :key="group.key"
            type="button"
            class="bench-ep-card group flex w-full cursor-pointer flex-col rounded-[.8rem] border border-line bg-fill-2 px-[1.4rem] py-[1.1rem] text-left outline-none transition-colors"
            :aria-label="`查看 ${group.name} 端点详情`"
            @click="openEndpointDetail(group)"
          >
            <div class="flex w-full items-center justify-between gap-[.8rem]">
              <span class="min-w-0 truncate text-xs font-semibold text-strong" :title="group.name">
                {{ group.name }}
              </span>
              <span class="inline-flex shrink-0 items-center gap-[.4rem]">
                <span
                  v-if="cornerLabel"
                  class="truncate text-xs text-secondary"
                  :title="cornerLabel"
                >
                  {{ cornerLabel }}
                </span>
                <n-icon
                  :size="13"
                  class="bench-ep-chevron text-tertiary"
                >
                  <ChevronForwardOutline />
                </n-icon>
              </span>
            </div>

            <div
              v-if="metaText"
              class="mt-[.25rem] w-full truncate text-xs text-secondary tabular-nums"
              :title="metaText"
            >
              {{ metaText }}
            </div>

            <div class="mt-[.85rem] flex w-full flex-col gap-[.35rem] border-t border-line pt-[.75rem]">
              <div
                v-for="proto in group.protocols"
                :key="proto.endpointId"
                class="flex items-center justify-between gap-[.8rem] text-xs"
              >
                <div class="flex min-w-0 items-center gap-[.5rem]">
                  <span class="truncate font-medium text-default">
                    {{ proto.protocolLabel }}
                  </span>
                  <span
                    v-if="summary.hasVariedRouting && !group.uniformRouting"
                    class="shrink-0 text-secondary tabular-nums"
                  >
                    权重 {{ proto.weight }}
                  </span>
                </div>

                <div class="inline-flex shrink-0 items-center gap-[.45rem] tabular-nums">
                  <span
                    class="inline-block h-[.5rem] w-[.5rem] shrink-0 rounded-full"
                    :class="dotClass(proto.pillTone)"
                  />
                  <span :class="healthTextClass(proto)">
                    {{ formatPrimaryStatus(proto) }}
                  </span>
                  <template v-if="proto.benchmarkable">
                    <span class="text-tertiary">·</span>
                    <span class="font-medium text-[var(--c-primary-text)]">可压测</span>
                  </template>
                </div>
              </div>
            </div>
          </button>
        </div>
      </div>

      <div v-if="hasOverflow" class="mt-[.8rem] flex justify-end">
        <button
          type="button"
          class="bench-ep-link-btn cursor-pointer border-0 bg-transparent px-[.4rem] py-[.15rem] text-xs font-medium text-[var(--c-primary-text)] transition-opacity hover:opacity-80"
          :aria-expanded="expanded"
          @click="expanded = !expanded"
        >
          {{
            expanded
              ? '收起部分端点'
              : `展开全部 ${formatNumber(filteredGroups.length)} 个端点（隐藏 ${formatNumber(hiddenCount)} 个）`
          }}
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped lang="scss">
.bench-ep-card {
  &:hover {
    border-color: var(--c-primary-edge);

    .bench-ep-chevron {
      color: var(--c-default);
      transform: translateX(.15rem);
    }
  }

  &:focus-visible {
    outline: .2rem solid var(--c-primary-edge);
    outline-offset: .1rem;
  }
}

.bench-ep-chevron {
  transition:
    transform 0.15s ease,
    color 0.15s ease;
}

@media (prefers-reduced-motion: reduce) {
  .bench-ep-chevron {
    transition: none;
  }
}

.bench-ep-link-btn:focus-visible {
  outline: .2rem solid var(--c-primary-edge);
  outline-offset: .1rem;
}

.bench-ep-dot--ok {
  background: rgb(var(--n-success-color));
}

.bench-ep-dot--warn {
  background: rgb(var(--n-warning-color));
}

.bench-ep-dot--down {
  background: rgb(var(--n-error-color));
}

.bench-ep-dot--muted {
  background: var(--c-secondary);
}
</style>
