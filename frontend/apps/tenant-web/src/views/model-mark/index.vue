<script setup lang="ts">
import {
  CheckmarkOutline,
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
} from './useStore'

const {
  records,
  keyword,
  selectedType,
  typeOptions,
  hasActiveFilters,
  resetFilters,
  copiedModelId,
  copyModelName,
  loading,
  filtered,
  openDetail,
  openApiAccess,
  goPlayground,
  activeModel,
  detailDrawerShow,
} = useController()
</script>

<template>
  <div class="flex flex-col gap-[1rem]">
    <!-- 单行统一工具栏:无边框柔底分类标签 + 搜索框(窄屏自然换行) -->
    <LmCard
      class="market-surface"
      content-class="flex flex-col gap-[1rem] md:flex-row md:items-center md:justify-between !px-[1.5rem] !py-[1.1rem]"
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
      <LmTableSearch
        v-model:model-value="keyword"
        placeholder="搜索模型名称、标签或描述"
        :clearable="true"
        class="w-full shrink-0 md:!w-[24rem]"
      />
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
    <div
      v-else-if="filtered.length"
      class="grid grid-cols-1 gap-[.9rem] md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4"
    >
      <LmCard
        v-for="model in filtered"
        :key="model.id"
        class="market-card market-surface cursor-pointer"
        content-class="flex h-full flex-col !p-[1.5rem]"
        @click="openDetail(model)"
      >
        <!-- 头部:品牌/语义图标 + 模型名(带快捷复制) + 元数据轻标签 -->
        <div class="flex min-w-0 items-start gap-[1rem]">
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

        <!-- 底栏:固定最小高度保证同行分割线严格齐平 -->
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

            <div class="flex shrink-0 items-center gap-[.5rem]">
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
          </div>
        </div>
      </LmCard>
    </div>

    <!-- 空态 -->
    <LmCard
      v-else
      class="market-surface"
    >
      <n-empty
        :description="records.length ? '未找到匹配的模型' : '暂无可用模型'"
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

/* 无边框柔和分类标签 */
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
