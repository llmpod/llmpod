<script setup lang="ts">
import '@/analytics/seg-group.css'
import BenchmarkReady from './components/BenchmarkReady.vue'
import BenchmarkReport from './components/BenchmarkReport.vue'
import { useController } from './useController'

const {
  LmTableGroup,
  ConfigForm,
  HistoryTable,
  HistoryPage,
  HistoryRefresh,
  HistoryColumn,
  HistorySearch,
  StagePerfTable,
  StageUsageTable,
  icons,
  activeTab,
  hasRun,
  running,
  configCollapsed,
  progress,
  status,
  reportTime,
  tableView,
  formError,
  restoredFeedback,
  downloading,
  configSnapshot,
  appliedConfig,
  planPreview,
  allRows,
  observedRows,
  activeStageIndex,
  historyParam,
  historyHasActiveQuery,
  historyModeFilterOptions,
  startOrStopTest,
  previewExample,
  resetConfig,
  createNewTest,
  handleRerunOrStop,
  toggleConfigCollapsed,
  selectStage,
  setTableView,
  onHistoryModeChange,
  resetHistory,
  downloadCurrentReport,
} = useController()
</script>

<template>
  <div class="benchmark-page">
    <n-tabs
      v-model:value="activeTab"
      size="large"
      type="line"
      animated
      class="benchmark-tabs"
    >
      <n-tab-pane name="test" tab="基准测试" class="benchmark-pane">
        <div
          class="bench-workspace"
          :class="{ 'bench-workspace--report': hasRun }"
        >
          <!-- 左侧测试配置面板: 外层始终随右侧等高撑开(准备态与报告态均无底部灰空)，
               报告态内层粘性停靠视口高度；展开/收起平滑滑移 -->
          <aside
            class="bench-panel"
            :class="{ 'bench-panel--collapsed': configCollapsed }"
            :inert="configCollapsed || undefined"
            :aria-hidden="configCollapsed"
          >
            <div
              class="bench-panel__inner"
              :class="{ 'bench-panel__inner--sticky': hasRun }"
            >
              <header class="bench-panel__head">
                <div class="flex items-center gap-[.8rem]">
                  <h3 class="m-0 text-sm font-semibold text-strong">测试配置</h3>
                  <n-tag v-if="restoredFeedback" type="success" size="tiny" :bordered="false">
                    已恢复
                  </n-tag>
                </div>
                <n-button
                  quaternary
                  size="tiny"
                  :disabled="running"
                  @click="resetConfig"
                >
                  <template #icon>
                    <n-icon :component="icons.ArrowUndoOutline" />
                  </template>
                  重置
                </n-button>
              </header>

              <div class="bench-panel__body">
                <div class="bench-config-form">
                  <ConfigForm />
                </div>
              </div>

              <footer class="bench-panel__foot">
                <div
                  v-if="planPreview.error || formError"
                  class="mb-[1rem] text-xs leading-relaxed text-error-text"
                >
                  {{ planPreview.error || formError }}
                </div>

                <div
                  v-else-if="configSnapshot.mode === 'agent'"
                  class="mb-[1rem] flex items-center justify-between gap-[.8rem]"
                >
                  <div class="flex items-baseline gap-[.5rem]">
                    <span class="text-lg font-semibold leading-tight text-strong tabular-nums">
                      {{ planPreview.agentPlannedRequests.toLocaleString('en-US') }}
                    </span>
                    <span class="text-xs text-secondary">次计划请求</span>
                  </div>
                  <n-tooltip trigger="hover">
                    <template #trigger>
                      <n-icon :size="15" class="cursor-help text-icon">
                        <component :is="icons.InformationCircleOutline" />
                      </n-icon>
                    </template>
                    {{ planPreview.agentFormula }}
                  </n-tooltip>
                </div>

                <div v-else class="mb-[1rem] flex flex-col gap-[.25rem]">
                  <div class="text-xs font-medium text-strong tabular-nums">
                    {{ planPreview.loadText }}
                  </div>
                  <div class="text-xs text-secondary tabular-nums">
                    {{ planPreview.durationNote }}
                  </div>
                </div>

                <n-button
                  block
                  :type="running ? 'error' : 'primary'"
                  @click="startOrStopTest"
                >
                  <template #icon>
                    <n-icon>
                      <component :is="running ? icons.StopOutline : icons.PlayOutline" />
                    </n-icon>
                  </template>
                  {{ running ? '停止测试' : '开始测试' }}
                </n-button>
              </footer>
            </div>
          </aside>

          <!-- 右侧主工作区: 准备态 ↔ 报告态带方向滑动过渡(对齐 node-pool / quick-setup) -->
          <section class="bench-main">
            <Transition
              :name="hasRun ? 'bench-view-forward' : 'bench-view-back'"
              mode="out-in"
              :duration="200"
            >
              <BenchmarkReady
                v-if="!hasRun"
                key="ready"
                :config="configSnapshot"
                :running="running"
                @preview="previewExample"
              />
              <BenchmarkReport
                v-else
                key="report"
                :config="appliedConfig"
                :running="running"
                :config-collapsed="configCollapsed"
                :progress="progress"
                :status="status"
                :report-time="reportTime"
                :observed-rows="observedRows"
                :total-stage-count="allRows.length"
                :selected-index="activeStageIndex"
                :table-view="tableView"
                :downloading="downloading"
                @select-stage="selectStage"
                @update:table-view="setTableView"
                @toggle-config="toggleConfigCollapsed"
                @download="downloadCurrentReport"
                @rerun="handleRerunOrStop"
              >
                <template #stage-table>
                  <div class="bench-stage-table">
                    <Transition name="bench-fade" mode="out-in" :duration="160">
                      <StagePerfTable v-if="tableView === 'performance'" key="performance">
                        <template #empty>
                          <LmTableEmpty description="尚无已完成时段" />
                        </template>
                      </StagePerfTable>
                      <StageUsageTable v-else key="requests">
                        <template #empty>
                          <LmTableEmpty description="尚无已完成时段" />
                        </template>
                      </StageUsageTable>
                    </Transition>
                  </div>
                </template>
              </BenchmarkReport>
            </Transition>
          </section>
        </div>
      </n-tab-pane>

      <!-- 测试记录页: 对齐管理端其它表格页，同时在大屏下占满视口剩余高度 -->
      <n-tab-pane name="history" tab="测试记录" class="benchmark-pane">
        <LmCard class="bench-history-card">
          <LmTableGroup class="bench-history-group">
            <template #header-left>
              <n-button type="primary" :disabled="running" @click="createNewTest">
                新建测试
              </n-button>
            </template>
            <template #header-right>
              <LmSelect
                :value="historyParam.mode"
                :options="historyModeFilterOptions"
                placeholder="测试类型"
                class="!w-[14rem]"
                @update:value="onHistoryModeChange"
              />
              <HistorySearch
                field="keyword"
                placeholder="搜索模型名称"
                class="!w-[18rem]"
              />
              <HistoryRefresh />
              <HistoryColumn />
            </template>
            <template #content>
              <HistoryTable>
                <template #empty>
                  <LmTableEmpty
                    v-if="!historyHasActiveQuery"
                    description="还没有测试记录,新建一个开始测试"
                    action-text="新建测试"
                    @action="createNewTest"
                  />
                  <LmTableEmpty
                    v-else
                    description="未找到匹配的结果"
                    action-text="清空筛选"
                    @action="resetHistory"
                  />
                </template>
              </HistoryTable>
            </template>
            <template #footer-right>
              <HistoryPage />
            </template>
          </LmTableGroup>
        </LmCard>
      </n-tab-pane>
    </n-tabs>
  </div>
</template>

<style scoped lang="scss">
/* 顺应 LmLayout 内容区弹性列: flex: 1 0 auto 保证短内容(准备态/记录页)在大屏铺满视口,
   长内容(报告态)按实际高度自然撑开并将页脚推到页面最底，绝不收缩重叠页脚 */
.benchmark-page {
  display: flex;
  flex: 1 0 auto;
  flex-direction: column;
  min-width: 0;
}

.benchmark-tabs {
  --n-tab-text-color-active: var(--c-primary-text);
  --n-tab-text-color-hover: var(--c-primary-text);
  --n-bar-color: var(--c-primary-text);

  display: flex;
  flex: 1 0 auto;
  flex-direction: column;

  > :deep(.n-tabs-nav) {
    flex-shrink: 0;
    border-radius: 0.8rem;
  }

  /* overflow-x: clip 裁切 animated 页签水平滑动溢出，同时不建立滚动容器，确保内部 sticky 生效 */
  > :deep(.n-tabs-pane-wrapper) {
    display: flex;
    flex: 1 0 auto;
    flex-direction: column;
    overflow-x: clip;
    overflow-y: visible;
  }

  :deep(.benchmark-pane) {
    display: flex;
    flex: 1 0 auto;
    flex-direction: column;
    padding-top: 1.2rem;
  }
}

.bench-workspace {
  display: flex;
  flex: 1 0 auto;
  flex-direction: column;
  gap: 1.2rem;
}

/* 左侧测试配置面板: 外层白卡始终与右侧等高撑开 */
.bench-panel {
  display: flex;
  flex-shrink: 0;
  flex-direction: column;
  width: 100%;
  background: var(--c-fill-1);
  border-radius: 0.8rem;

  &--collapsed {
    display: none;
  }

  &__inner {
    display: flex;
    flex: 1;
    flex-direction: column;
    width: 100%;
  }

  &__head {
    display: flex;
    flex-shrink: 0;
    align-items: center;
    justify-content: space-between;
    gap: 0.8rem;
    padding: 1.4rem 1.8rem;
    border-bottom: 1px solid var(--c-line);
  }

  &__body {
    flex: 1;
    padding: 1.6rem 1.8rem 0.6rem;
  }

  &__foot {
    flex-shrink: 0;
    margin-top: auto;
    padding: 1.4rem 1.8rem 1.6rem;
    border-top: 1px solid var(--c-line);
  }
}

.bench-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
}

.bench-history-card {
  display: flex;
  flex: 1 0 auto;
  flex-direction: column;

  :deep(.n-card__content) {
    display: flex;
    flex: 1 0 auto;
    flex-direction: column;
  }
}

.bench-history-group {
  flex: 1;
}

@media (min-width: 1024px) {
  .bench-workspace {
    flex-direction: row;
    align-items: stretch;
  }

  .bench-panel {
    width: 32rem;
    transition:
      width 0.24s cubic-bezier(0.4, 0, 0.2, 1),
      margin-right 0.24s cubic-bezier(0.4, 0, 0.2, 1),
      opacity 0.2s ease;

    &--collapsed {
      display: flex;
      width: 0;
      margin-right: -1.2rem;
      overflow: clip;
      pointer-events: none;
      opacity: 0;
    }

    &__inner {
      width: 32rem;
      flex-shrink: 0;

      /* 报告态: 外层 .bench-panel 随右侧报告全高撑开(无底部灰空)，
         内层按视口余高粘性停靠，滚动报告时表单与启动栏始终在可视区内 */
      &--sticky {
        position: sticky;
        top: 0;
        flex: none;
        height: calc(100vh - 19.6rem);
        min-height: 54rem;

        .bench-panel__body {
          min-height: 0;
          overflow-y: auto;
          scrollbar-width: thin;
        }
      }
    }
  }
}

/* 准备态 ↔ 报告态方向滑动过渡(对齐 node-pool / quick-setup 节奏) */
.bench-view-forward-enter-active,
.bench-view-forward-leave-active,
.bench-view-back-enter-active,
.bench-view-back-leave-active {
  transition:
    opacity 0.2s ease,
    transform 0.2s ease;
}

.bench-view-forward-enter-from {
  opacity: 0;
  transform: translateX(1.2rem);
}

.bench-view-forward-leave-to {
  opacity: 0;
  transform: translateX(-1.2rem);
}

.bench-view-back-enter-from {
  opacity: 0;
  transform: translateX(-1.2rem);
}

.bench-view-back-leave-to {
  opacity: 0;
  transform: translateX(1.2rem);
}

.bench-fade-enter-active,
.bench-fade-leave-active {
  transition: opacity 0.16s ease;
}

.bench-fade-enter-from,
.bench-fade-leave-to {
  opacity: 0;
}

.bench-config-form {
  :deep(.n-form-item) {
    margin-bottom: 1.3rem;
  }

  :deep(.n-form-item-label) {
    width: 100%;
    padding-bottom: 0.55rem;
    color: var(--c-default);
  }

  :deep(.n-form-item-label__text) {
    width: 100%;
  }

  :deep(.bench-switch-item) {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0.2rem 0;

    .n-form-item-label {
      width: auto !important;
      min-width: 0;
      padding: 0 1.2rem 0 0 !important;
      justify-content: flex-start !important;
      text-align: left !important;
      white-space: nowrap;
    }

    .n-form-item-blank {
      flex: 0 0 auto;
      justify-content: flex-end;
      min-height: auto;
    }
  }

  :deep(.bench-nested-field) {
    padding-left: 1.2rem;
    border-left: 2px solid var(--c-line-strong);
  }

  :deep(.bench-seg-track) {
    background: var(--c-fill-4);
  }

  :deep(.bench-seg-item--active) {
    color: var(--c-strong);
    background: var(--c-fill-1);
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06);
  }

  :deep(.bench-preset-active) {
    color: var(--c-primary-text);
    background-color: var(--c-primary-tint);
  }
}

.bench-stage-table {
  :deep(.bench-stage-selected td) {
    background-color: var(--c-primary-tint) !important;
  }

  :deep(.bench-stage-selected td:first-child) {
    box-shadow: inset 2px 0 0 var(--c-primary-text);
  }

  :deep(.bench-stage-link) {
    color: var(--c-primary-text);
  }
}
</style>
