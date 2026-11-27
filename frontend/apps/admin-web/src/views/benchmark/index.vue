<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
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
  icons,
  activeTab,
  modelsLoading,
  modelsError,
  selectedModel,
  currentRun,
  hasRun,
  running,
  starting,
  stopping,
  configCollapsed,
  progress,
  reportTime,
  reportDefinitions,
  reportIncomplete,
  reportIncompleteReason,
  tableView,
  formError,
  restoredFeedback,
  downloading,
  startButtonDisabled,
  configSnapshot,
  planPreview,
  observedRows,
  activeStageIndex,
  refreshModels,
  startOrStopTest,
  resetConfig,
  createNewTest,
  handleRerunOrStop,
  toggleConfigCollapsed,
  selectStage,
  setTableView,
  ensureDefinitionsLoaded,
  downloadCurrentReport,
} = useController()

const PANEL_TRANSITION_FALLBACK_MS = 280
const panelTransitioning = ref(false)
let panelTransitionTimer: ReturnType<typeof setTimeout> | null = null

function clearPanelTransitionTimer(): void {
  if (panelTransitionTimer !== null) {
    clearTimeout(panelTransitionTimer)
    panelTransitionTimer = null
  }
}

function finishPanelTransition(): void {
  clearPanelTransitionTimer()
  panelTransitioning.value = false
}

function shouldAnimatePanel(): boolean {
  if (!hasRun.value || typeof window === 'undefined') return false
  if (window.innerWidth < 1024) return false
  if (typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    return false
  }
  return true
}

// 同步标记面板过渡期，使右侧图表暂停 resize、表格锁定内层宽度，保留平滑滑移动画且避免逐帧重排掉帧
watch(
  configCollapsed,
  () => {
    if (!shouldAnimatePanel()) {
      finishPanelTransition()
      return
    }
    panelTransitioning.value = true
    clearPanelTransitionTimer()
    panelTransitionTimer = setTimeout(finishPanelTransition, PANEL_TRANSITION_FALLBACK_MS)
  },
  { flush: 'sync' },
)

watch(hasRun, (active) => {
  if (!active) finishPanelTransition()
})

function onPanelTransitionEnd(event: TransitionEvent): void {
  if (event.target !== event.currentTarget || event.propertyName !== 'width') return
  finishPanelTransition()
}

onBeforeUnmount(() => {
  clearPanelTransitionTimer()
})
</script>

<template>
  <div class="benchmark-page" :class="{ 'benchmark-page--fill': activeTab === 'test' }">
    <n-tabs
      v-model:value="activeTab"
      size="large"
      type="line"
      animated
      class="benchmark-tabs"
    >
      <n-tab-pane name="test" tab="基准测试" class="benchmark-pane benchmark-pane--test">
        <div
          class="bench-workspace"
          :class="{ 'bench-workspace--report': hasRun }"
        >
          <!-- 左侧测试配置面板: 外层始终随右侧等高撑开(准备态与报告态均无底部灰空)，
               报告态内层粘性停靠视口高度；展开/收起平滑滑移，过渡期冻结右侧重型重排 -->
          <aside
            class="bench-panel"
            :class="{
              'bench-panel--collapsed': configCollapsed,
              'bench-panel--transitioning': panelTransitioning,
            }"
            :inert="configCollapsed || undefined"
            :aria-hidden="configCollapsed"
            @transitionend="onPanelTransitionEnd"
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
                  :disabled="running || starting"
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
                  :loading="starting || stopping"
                  :disabled="startButtonDisabled"
                  @click="startOrStopTest"
                >
                  <template #icon>
                    <n-icon>
                      <component :is="running ? icons.StopOutline : icons.PlayOutline" />
                    </n-icon>
                  </template>
                  {{ stopping ? '停止中…' : running ? '停止测试' : '开始测试' }}
                </n-button>
              </footer>
            </div>
          </aside>

          <!-- 右侧主工作区: 准备态 ↔ 报告态带方向滑动过渡 -->
          <section class="bench-main">
            <Transition
              :name="hasRun ? 'bench-view-forward' : 'bench-view-back'"
              mode="out-in"
              :duration="200"
            >
              <BenchmarkReady
                v-if="!hasRun || !currentRun"
                key="ready"
                :config="configSnapshot"
                :model="selectedModel"
                :models-loading="modelsLoading"
                :models-error="modelsError"
                @retry-models="refreshModels()"
              />
              <BenchmarkReport
                v-else
                key="report"
                :run="currentRun"
                :running="running"
                :stopping="stopping"
                :config-collapsed="configCollapsed"
                :panel-transitioning="panelTransitioning"
                :progress="progress"
                :report-time="reportTime"
                :observed-rows="observedRows"
                :selected-index="activeStageIndex"
                :table-view="tableView"
                :downloading="downloading"
                :definitions="reportDefinitions"
                :incomplete="reportIncomplete"
                :incomplete-reason="reportIncompleteReason"
                @select-stage="selectStage"
                @update:table-view="setTableView"
                @toggle-config="toggleConfigCollapsed"
                @expand-details="ensureDefinitionsLoaded"
                @download="downloadCurrentReport"
                @rerun="handleRerunOrStop"
              />
            </Transition>
          </section>
        </div>
      </n-tab-pane>

      <!-- 测试记录页: 完全对齐管理端其它表格页(model-release / logs / user)，不强行拉满卡片高度 -->
      <n-tab-pane name="history" tab="测试记录" class="benchmark-pane">
        <LmCard>
          <LmTableGroup>
            <template #header-left>
              <n-button type="primary" :disabled="running" @click="createNewTest">
                新建测试
              </n-button>
            </template>
            <template #header-right>
              <HistoryRefresh />
              <HistoryColumn />
            </template>
            <template #content>
              <HistoryTable>
                <template #empty>
                  <LmTableEmpty
                    description="还没有测试记录，新建一个开始测试"
                    action-text="新建测试"
                    @action="createNewTest"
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
/* 仅在「基准测试」页签启用整屏弹性拉伸(准备态铺满视口、报告态按内容自然撑开)；
   「测试记录」页签遵循管理端表格页标准自然高度，避免干扰 useTable 的 useAutoMaxHeight 测量 */
.benchmark-page {
  display: flex;
  flex-direction: column;
  min-width: 0;

  &--fill {
    flex: 1 0 auto;

    .benchmark-tabs {
      flex: 1 0 auto;

      /* 仅「基准测试」页签保留 flex 列容器与 overflow-y: visible，撑满视口并支持报告态左侧栏 sticky */
      > :deep(.n-tabs-pane-wrapper) {
        display: flex;
        flex: 1 0 auto;
        flex-direction: column;
        overflow-x: clip;
        overflow-y: visible;
      }

      :deep(.benchmark-pane--test) {
        display: flex;
        flex: 1 0 auto;
        flex-direction: column;
      }
    }
  }
}

.benchmark-tabs {
  --n-tab-text-color-active: var(--c-primary-text);
  --n-tab-text-color-hover: var(--c-primary-text);
  --n-bar-color: var(--c-primary-text);

  display: flex;
  flex-direction: column;

  > :deep(.n-tabs-nav) {
    flex-shrink: 0;
    border-radius: 0.8rem;
  }

  :deep(.benchmark-pane) {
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

    &__inner {
      width: 32rem;
      flex-shrink: 0;
      transition: transform 0.24s cubic-bezier(0.4, 0, 0.2, 1);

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

    &--transitioning {
      overflow: clip;
      will-change: width, margin-right, opacity;

      .bench-panel__inner {
        pointer-events: none;
        will-change: transform;
      }
    }

    &--collapsed {
      display: flex;
      width: 0;
      margin-right: -1.2rem;
      overflow: clip;
      pointer-events: none;
      opacity: 0;

      .bench-panel__inner {
        transform: translate3d(-1.2rem, 0, 0);
      }

      /* 静止收起态跳过隐藏表单子树布局与绘制，同时保留 width:0 以支持下次平滑展开过渡 */
      &:not(.bench-panel--transitioning) .bench-panel__inner {
        content-visibility: hidden;
      }
    }
  }
}

@media (prefers-reduced-motion: reduce) {
  .bench-panel,
  .bench-panel__inner {
    transition: none !important;
  }
}

/* 准备态 ↔ 报告态方向滑动过渡 */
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
    border-left: .2rem solid var(--c-line-strong);
  }

  :deep(.bench-seg-track) {
    background: var(--c-fill-4);
  }

  :deep(.bench-seg-item--active) {
    color: var(--c-strong);
    background: var(--c-fill-1);
    box-shadow: 0 .1rem .2rem rgba(0, 0, 0, 0.06);
  }

  :deep(.bench-preset-active) {
    color: var(--c-primary-text);
    background-color: var(--c-primary-tint);
  }
}
</style>
