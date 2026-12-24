<script setup lang="ts">
import {
  CheckmarkOutline,
  ChevronDownOutline,
  ChevronForwardOutline,
  CodeSlashOutline,
  CopyOutline,
  TerminalOutline,
} from '@vicons/ionicons5'
import { useController } from './useController'
import ModelDetailDrawer from './ModelDetailDrawer.vue'
import {
  formatContextBadge,
  modelIconMetaOf,
  modelTypeMap,
  priceSummaryOf,
  routeStatusMap,
  type RouteData,
} from './useStore'

const {
  records,
  keyword,
  selectedStatus,
  selectedType,
  unpublishedCollapsed,
  statusOptions,
  typeOptions,
  hasActiveFilters,
  resetFilters,
  copiedModelId,
  copyModelName,
  loading,
  filtered,
  publishedFiltered,
  unpublishedFiltered,
  shouldGroupByStatus,
  openDetail,
  openApiAccess,
  goPlayground,
  activeModel,
  detailDrawerShow,
} = useController()

/** 仅在未按状态分组且处于「全部」状态时在单卡展示状态标,避免分区下重复刷屏挤占模型名空间 */
const showCardStatusBadge = computed(
  () => selectedStatus.value === 'all' && !shouldGroupByStatus.value,
)

/** 卡片分区描述(全部视图且两类状态共存时分区展示,其余单网格平铺) */
interface ModelSection {
  key: 'all' | 'published' | 'unpublished'
  title: string
  tone: 'published' | 'unpublished' | null
  collapsible: boolean
  items: RouteData[]
}

const sections = computed<ModelSection[]>(() => {
  if (!shouldGroupByStatus.value) {
    return [
      {
        key: 'all',
        title: '',
        tone: null,
        collapsible: false,
        items: filtered.value,
      },
    ]
  }
  return [
    {
      key: 'published',
      title: '已发布',
      tone: 'published',
      collapsible: false,
      items: publishedFiltered.value,
    },
    {
      key: 'unpublished',
      title: '已下架',
      tone: 'unpublished',
      collapsible: true,
      items: unpublishedFiltered.value,
    },
  ]
})
</script>

<template>
  <div class="flex flex-col gap-[1rem]">
    <!-- 单行统一工具栏:左侧柔和分类标签,右侧轨道式状态切换 + 搜索(窄屏自动换行) -->
    <LmCard
      class="market-surface"
      content-class="flex flex-col gap-[1rem] xl:flex-row xl:items-center xl:justify-between !px-[1.5rem] !py-[1.1rem]"
    >
      <div class="flex min-w-0 flex-wrap items-center gap-[.4rem]">
        <button
          v-for="opt in typeOptions"
          :key="opt.value"
          type="button"
          class="market-type-tab text-xs"
          :class="{ 'market-type-tab--active': selectedType === opt.value }"
          @click="selectedType = opt.value"
        >
          <span>{{ opt.label }}</span>
          <span class="market-tab-count">{{ opt.count }}</span>
        </button>
      </div>

      <div class="flex flex-col gap-[.8rem] sm:flex-row sm:items-center sm:justify-between xl:justify-end">
        <div
          class="market-seg-track"
          role="tablist"
          aria-label="模型发布状态筛选"
        >
          <button
            v-for="opt in statusOptions"
            :key="opt.value"
            type="button"
            role="tab"
            :aria-selected="selectedStatus === opt.value"
            class="market-seg-item text-xs"
            :class="{ 'market-seg-item--active': selectedStatus === opt.value }"
            @click="selectedStatus = opt.value"
          >
            <span>{{ opt.label }}</span>
            <span class="market-tab-count">{{ opt.count }}</span>
          </button>
        </div>

        <LmTableSearch
          v-model:model-value="keyword"
          placeholder="搜索模型名称、标签或描述"
          :clearable="true"
          class="w-full shrink-0 sm:!w-[24rem]"
        />
      </div>
    </LmCard>

    <!-- 骨架屏:模型卡片占位 -->
    <div
      v-if="loading"
      class="grid grid-cols-1 gap-[.9rem] md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4"
    >
      <LmCard
        v-for="i in 8"
        :key="i"
        class="market-card market-surface"
        content-class="flex h-full flex-col !p-[1.5rem]"
      >
        <div class="flex items-start gap-[1rem]">
          <n-skeleton
            :sharp="false"
            class="shrink-0"
            style="width: 3.8rem; height: 3.8rem; border-radius: .8rem"
          />
          <div class="flex min-w-0 flex-1 flex-col gap-[.5rem]">
            <n-skeleton
              text
              style="width: 72%; height: 1.5rem"
            />
            <n-skeleton
              text
              style="width: 46%; height: 1.6rem"
            />
          </div>
        </div>
        <div class="mt-[1.2rem] flex min-h-[2.8rem] items-center justify-between border-t border-line pt-[.9rem]">
          <n-skeleton
            text
            style="width: 7rem; height: 1.4rem"
          />
          <n-skeleton
            :sharp="false"
            style="width: 6.4rem; height: 2.8rem; border-radius: .5rem"
          />
        </div>
      </LmCard>
    </div>

    <!-- 模型卡片列表(列数密度维持 1 / 2 / 3 / 4 列) -->
    <template v-else-if="filtered.length">
      <section
        v-for="section in sections"
        :key="section.key"
        class="flex flex-col gap-[.8rem]"
      >
        <!-- 分区标题栏(仅全部视图下同时含已发布与已下架时展示) -->
        <div
          v-if="section.title"
          class="flex items-center justify-between gap-[.75rem] px-[.2rem]"
        >
          <div class="flex items-center gap-[.6rem]">
            <span
              class="market-section-dot"
              :class="section.tone === 'published' ? 'market-section-dot--published' : 'market-section-dot--unpublished'"
            />
            <span class="text-sm font-semibold text-strong">{{ section.title }}</span>
            <span class="market-section-count text-xs">{{ section.items.length }}</span>
          </div>
          <button
            v-if="section.collapsible"
            type="button"
            class="market-collapse-btn text-xs"
            @click="unpublishedCollapsed = !unpublishedCollapsed"
          >
            <span>{{ unpublishedCollapsed ? '展开' : '收起' }}</span>
            <n-icon :size="14">
              <ChevronForwardOutline v-if="unpublishedCollapsed" />
              <ChevronDownOutline v-else />
            </n-icon>
          </button>
        </div>

        <div
          v-show="!(section.collapsible && unpublishedCollapsed)"
          class="grid grid-cols-1 gap-[.9rem] md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4"
        >
          <LmCard
            v-for="model in section.items"
            :key="model.id"
            class="market-card market-surface cursor-pointer"
            content-class="flex h-full flex-col !p-[1.5rem]"
            @click="openDetail(model)"
          >
            <!-- 头部:品牌/语义图标 + 模型名(带快捷复制) + 可选状态徽标 -->
            <div class="flex items-start justify-between gap-[.75rem]">
              <div class="flex min-w-0 flex-1 items-start gap-[1rem]">
                <div
                  class="mt-[.1rem] flex h-[3.8rem] w-[3.8rem] shrink-0 items-center justify-center rounded-[.8rem]"
                  :class="`market-icon--${modelIconMetaOf(model).tone}`"
                >
                  <n-icon :size="22">
                    <component :is="modelIconMetaOf(model).icon" />
                  </n-icon>
                </div>
                <div class="min-w-0 flex-1">
                  <div class="flex items-center gap-[.2rem]">
                    <span
                      class="truncate font-mono text-sm font-semibold text-strong"
                      :title="model.name"
                    >
                      {{ model.name }}
                    </span>
                    <button
                      type="button"
                      class="market-copy-btn shrink-0"
                      :class="{ 'market-copy-btn--copied': copiedModelId === model.id }"
                      :title="copiedModelId === model.id ? '已复制' : '复制模型名'"
                      :aria-label="`复制模型名称 ${model.name}`"
                      @click.stop="copyModelName(model)"
                    >
                      <n-icon :size="13">
                        <CheckmarkOutline v-if="copiedModelId === model.id" />
                        <CopyOutline v-else />
                      </n-icon>
                    </button>
                  </div>
                  <div class="mt-[.4rem] flex flex-wrap items-center gap-[.4rem]">
                    <span class="market-meta-chip text-xs">
                      {{ modelTypeMap[model.model_type] ?? model.model_type }}
                    </span>
                    <span
                      v-if="formatContextBadge(model.context_length)"
                      class="market-meta-chip tabular-nums text-xs"
                    >
                      {{ formatContextBadge(model.context_length) }} 上下文
                    </span>
                  </div>
                </div>
              </div>

              <span
                v-if="showCardStatusBadge"
                class="market-status shrink-0 whitespace-nowrap text-xs"
                :class="model.status === 'published' ? 'market-status--published' : 'market-status--unpublished'"
              >
                <span class="market-status-dot" />
                {{ (routeStatusMap[model.status] ?? { label: model.status }).label }}
              </span>
            </div>

            <!-- 主体:仅在有真实描述或能力标签时渲染 -->
            <div
              v-if="model.description || model.tags.length"
              class="mt-[1rem] flex flex-col gap-[.6rem]"
            >
              <p
                v-if="model.description"
                class="market-desc text-xs text-default"
                :title="model.description"
              >
                {{ model.description }}
              </p>
              <div
                v-if="model.tags.length"
                class="flex flex-wrap gap-[.35rem]"
              >
                <n-tag
                  v-for="tag in model.tags"
                  :key="tag"
                  size="tiny"
                  type="primary"
                  :bordered="false"
                >
                  {{ tag }}
                </n-tag>
              </div>
            </div>

            <!-- 底栏:固定最小高度与边缘对齐,保证同行分割线严格齐平 -->
            <div class="mt-auto pt-[1.1rem]">
              <div class="flex min-h-[2.8rem] items-center justify-between gap-[.75rem] border-t border-line pt-[.9rem]">
                <n-tooltip
                  v-if="priceSummaryOf(model).detail"
                  trigger="hover"
                >
                  <template #trigger>
                    <div class="flex min-w-0 items-baseline gap-[.3rem] truncate text-xs">
                      <span
                        class="truncate tabular-nums"
                        :class="priceSummaryOf(model).isFree ? 'font-medium text-default' : 'font-semibold text-strong'"
                      >
                        {{ priceSummaryOf(model).text }}
                      </span>
                      <span
                        v-if="priceSummaryOf(model).unit"
                        class="shrink-0 text-default"
                      >
                        {{ priceSummaryOf(model).unit }}
                      </span>
                    </div>
                  </template>
                  {{ priceSummaryOf(model).detail }}
                </n-tooltip>
                <div
                  v-else
                  class="flex min-w-0 items-baseline gap-[.3rem] truncate text-xs"
                >
                  <span
                    class="truncate tabular-nums"
                    :class="priceSummaryOf(model).isFree ? 'font-medium text-default' : 'font-semibold text-strong'"
                  >
                    {{ priceSummaryOf(model).text }}
                  </span>
                  <span
                    v-if="priceSummaryOf(model).unit"
                    class="shrink-0 text-default"
                  >
                    {{ priceSummaryOf(model).unit }}
                  </span>
                </div>

                <div
                  v-if="model.status === 'published'"
                  class="flex shrink-0 items-center gap-[.5rem]"
                >
                  <button
                    type="button"
                    class="market-access-btn shrink-0 text-xs"
                    @click.stop="openApiAccess(model)"
                  >
                    <n-icon :size="14">
                      <CodeSlashOutline />
                    </n-icon>
                    <span>接入</span>
                  </button>
                  <button
                    type="button"
                    class="market-debug-btn shrink-0 text-xs"
                    @click.stop="goPlayground(model)"
                  >
                    <n-icon :size="14">
                      <TerminalOutline />
                    </n-icon>
                    <span>调试</span>
                  </button>
                </div>
                <button
                  v-else
                  type="button"
                  class="market-detail-btn shrink-0 text-xs"
                  @click.stop="openDetail(model)"
                >
                  <span>查看详情</span>
                  <n-icon :size="13">
                    <ChevronForwardOutline />
                  </n-icon>
                </button>
              </div>
            </div>
          </LmCard>
        </div>
      </section>
    </template>

    <!-- 空态 -->
    <LmCard
      v-else
      class="market-surface"
    >
      <n-empty
        :description="records.length ? '未找到匹配的模型' : '暂无模型'"
        class="py-[2.5rem]"
      >
        <template
          v-if="hasActiveFilters"
          #extra
        >
          <n-button
            size="small"
            secondary
            @click="resetFilters"
          >
            重置筛选
          </n-button>
        </template>
      </n-empty>
    </LmCard>

    <!-- 模型详情抽屉 -->
    <ModelDetailDrawer
      v-model:show="detailDrawerShow"
      :model="activeModel"
    />
  </div>
</template>

<style scoped>
/* 统一容器表面:浅色清晰细边,暗色收敛为低饱和细边 */
.market-surface {
  border: 1px solid var(--c-line-strong);
  background-color: var(--c-fill-1);
}

:global(html.dark) .market-surface {
  border-color: var(--c-line);
}

/* 左侧无边框柔和分类标签 */
.market-type-tab {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  min-height: 3rem;
  padding: 0.45rem 1rem;
  border: none;
  border-radius: 0.6rem;
  background-color: transparent;
  color: var(--c-default);
  line-height: 1.2;
  cursor: pointer;
  transition:
    background-color 0.16s ease,
    color 0.16s ease;
}

.market-type-tab:hover {
  background-color: var(--c-fill-4);
  color: var(--c-strong);
}

.market-type-tab--active,
.market-type-tab--active:hover {
  background-color: rgba(var(--n-primary-color), 0.12);
  color: var(--c-primary-text);
  font-weight: 500;
}

.market-tab-count {
  font-variant-numeric: tabular-nums;
  opacity: 0.72;
}

/* 右侧轨道式状态分段开关(窄屏自动换行不溢出) */
.market-seg-track {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.25rem;
  width: 100%;
  padding: 0.3rem;
  border-radius: 0.7rem;
  background-color: var(--c-fill-4);
}

.market-seg-item {
  display: inline-flex;
  flex: 1 1 0%;
  align-items: center;
  justify-content: center;
  gap: 0.4rem;
  min-height: 2.6rem;
  padding: 0.3rem 0.9rem;
  border: 1px solid transparent;
  border-radius: 0.5rem;
  background-color: transparent;
  color: var(--c-default);
  line-height: 1.2;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color 0.16s ease,
    border-color 0.16s ease,
    color 0.16s ease,
    box-shadow 0.16s ease;
}

@media (min-width: 640px) {
  .market-seg-track {
    display: inline-flex;
    width: auto;
  }

  .market-seg-item {
    flex: 0 0 auto;
  }
}

.market-seg-item:hover {
  color: var(--c-strong);
}

.market-seg-item--active {
  border-color: var(--c-line-strong);
  background-color: var(--c-fill-1);
  color: var(--c-strong);
  font-weight: 500;
  box-shadow: 0 0.1rem 0.25rem rgba(0, 0, 0, 0.05);
}

/* 分区标题栏 */
.market-section-dot {
  width: 0.7rem;
  height: 0.7rem;
  border-radius: 50%;
}

.market-section-dot--published {
  background-color: rgb(var(--n-success-color));
}

.market-section-dot--unpublished {
  background-color: var(--c-secondary);
}

.market-section-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 2rem;
  padding: 0.1rem 0.6rem;
  border-radius: 99.9rem;
  background-color: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  color: var(--c-default);
  font-variant-numeric: tabular-nums;
}

:global(html.dark) .market-section-count {
  border-color: var(--c-line);
}

.market-collapse-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  padding: 0.3rem 0.6rem;
  border: none;
  border-radius: 0.5rem;
  background: transparent;
  color: var(--c-default);
  cursor: pointer;
  transition:
    background-color 0.15s ease,
    color 0.15s ease;
}

.market-collapse-btn:hover {
  background-color: var(--c-fill-1);
  color: var(--c-strong);
}

/* 卡片悬停交互 */
.market-card {
  transition:
    border-color 0.18s ease,
    box-shadow 0.18s ease;
}

.market-card:hover {
  border-color: var(--c-primary-edge);
  box-shadow: 0 0.6rem 1.6rem rgba(0, 0, 0, 0.05);
}

/* 头部次行元数据轻标签 */
.market-meta-chip {
  display: inline-flex;
  align-items: center;
  padding: 0.15rem 0.6rem;
  border-radius: 0.4rem;
  background-color: var(--c-fill-4);
  color: var(--c-default);
  line-height: 1.35;
}

/* 品牌与 7 类模型专属默认图标底色与前景色(全部走设计 token,自动适配明暗与动态主题) */
.market-icon--brand {
  border: 1px solid var(--c-line);
  background-color: var(--c-fill-4);
}

.market-icon--llm {
  border: 1px solid rgba(var(--n-primary-color), 0.16);
  background-color: var(--c-tag-purple);
  color: var(--c-primary-text);
}

.market-icon--multimodal {
  border: 1px solid color-mix(in srgb, var(--c-accent-blue) 18%, transparent);
  background-color: color-mix(in srgb, var(--c-tag-purple) 55%, var(--c-tag-pink));
  color: color-mix(in srgb, var(--c-accent-blue) 45%, var(--c-error-text));
}

.market-icon--image {
  border: 1px solid rgba(var(--n-warning-color), 0.22);
  background-color: rgba(var(--n-warning-color), 0.12);
  color: var(--c-warning-text);
}

.market-icon--tts {
  border: 1px solid rgba(var(--n-info-color), 0.2);
  background-color: var(--c-tag-blue);
  color: var(--c-accent-blue);
}

.market-icon--stt {
  border: 1px solid rgba(var(--n-success-color), 0.2);
  background-color: rgba(var(--n-success-color), 0.12);
  color: var(--c-success-text);
}

.market-icon--embedding {
  border: 1px solid color-mix(in srgb, var(--c-accent-teal) 24%, transparent);
  background-color: var(--c-tag-cyan);
  color: var(--c-accent-teal);
}

.market-icon--rerank {
  border: 1px solid rgba(var(--n-error-color), 0.18);
  background-color: var(--c-tag-pink);
  color: var(--c-error-text);
}

.market-icon--neutral {
  border: 1px solid var(--c-line);
  background-color: var(--c-fill-4);
  color: var(--c-icon);
}

/* 卡片模型名一键复制按钮:移动端常显可点,桌面端悬停清晰 */
.market-copy-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 2.2rem;
  height: 2.2rem;
  padding: 0;
  border: none;
  border-radius: 0.4rem;
  background: transparent;
  color: var(--c-icon);
  cursor: pointer;
  transition:
    background-color 0.15s ease,
    color 0.15s ease,
    opacity 0.15s ease;
}

@media (hover: hover) {
  .market-copy-btn {
    opacity: 0.45;
  }

  .market-card:hover .market-copy-btn,
  .market-copy-btn:focus-visible,
  .market-copy-btn--copied {
    opacity: 1;
  }
}

.market-copy-btn:hover {
  background-color: var(--c-fill-4);
  color: var(--c-strong);
}

.market-copy-btn--copied,
.market-copy-btn--copied:hover {
  color: var(--c-success-text);
}

/* 接入次操作按钮:与调试按钮等高并排,悬停轻亮主题色 */
.market-access-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  height: 2.8rem;
  padding: 0 1rem;
  border: 1px solid var(--c-line-strong);
  border-radius: 0.5rem;
  background-color: var(--c-fill-4);
  color: var(--c-strong);
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color 0.16s ease,
    border-color 0.16s ease,
    color 0.16s ease;
}

.market-access-btn:hover {
  border-color: var(--c-primary-edge);
  background-color: rgba(var(--n-primary-color), 0.1);
  color: var(--c-primary-text);
}

/* 调试主操作按钮:消费 --c-primary-text 保证暗黑与换肤均达 WCAG 4.5:1 */
.market-debug-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  height: 2.8rem;
  padding: 0 1rem;
  border: 1px solid rgba(var(--n-primary-color), 0.22);
  border-radius: 0.5rem;
  background-color: rgba(var(--n-primary-color), 0.12);
  color: var(--c-primary-text);
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color 0.16s ease,
    border-color 0.16s ease;
}

.market-debug-btn:hover {
  border-color: var(--c-primary-edge);
  background-color: rgba(var(--n-primary-color), 0.2);
}

/* 查看详情轻按钮:与调试按钮等高,右缘紧贴内容区对齐 */
.market-detail-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.2rem;
  height: 2.8rem;
  margin-right: -0.4rem;
  padding: 0 0.4rem 0 0.7rem;
  border: none;
  border-radius: 0.5rem;
  background: transparent;
  color: var(--c-default);
  cursor: pointer;
  transition:
    background-color 0.16s ease,
    color 0.16s ease;
}

.market-detail-btn:hover,
.market-card:hover .market-detail-btn {
  color: var(--c-primary-text);
}

.market-detail-btn:hover {
  background-color: var(--c-fill-4);
}

/* 未分组时的状态徽标 */
.market-status {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.25rem 0.7rem;
  border-radius: 99.9rem;
  line-height: 1.3;
  font-weight: 500;
}

.market-status-dot {
  width: 0.6rem;
  height: 0.6rem;
  border-radius: 50%;
}

.market-status--published {
  background-color: rgba(var(--n-success-color), 0.12);
  color: var(--c-success-text);
}

.market-status--published .market-status-dot {
  background-color: rgb(var(--n-success-color));
}

.market-status--unpublished {
  background-color: var(--c-fill-4);
  color: var(--c-default);
}

.market-status--unpublished .market-status-dot {
  background-color: var(--c-secondary);
}

/* 描述最多 2 行截断 */
.market-desc {
  margin: 0;
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
</style>
