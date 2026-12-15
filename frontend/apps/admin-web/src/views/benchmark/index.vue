<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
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
  mobilePane,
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
  setMobilePane,
  selectStage,
  setTableView,
  ensureDefinitionsLoaded,
  downloadCurrentReport,
} = useController()

const PANEL_TRANSITION_FALLBACK_MS = 280
const panelTransitioning = ref(false)
const isDesktop = ref(typeof window === 'undefined' ? true : window.innerWidth >= 1024)
let panelTransitionTimer: ReturnType<typeof setTimeout> | null = null
let desktopMediaQuery: MediaQueryList | null = null

function syncDesktopMedia(): void {
  if (desktopMediaQuery) {
    isDesktop.value = desktopMediaQuery.matches
  }
}

onMounted(() => {
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    desktopMediaQuery = window.matchMedia('(min-width: 1024px)')
    isDesktop.value = desktopMediaQuery.matches
    desktopMediaQuery.addEventListener?.('change', syncDesktopMedia)
  }
})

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
  if (!isDesktop.value || typeof window === 'undefined') return false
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
  desktopMediaQuery?.removeEventListener?.('change', syncDesktopMedia)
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
        <!-- 窄屏(< 1024px)分段切换栏:避免长配置表单与主工作区上下堆叠或强行压缩三栏 -->
        <div
          class="bench-mobile-switch mb-[1.2rem] grid grid-cols-2 gap-[.4rem] rounded-[.8rem] border border-line-strong bg-fill-1 p-[.4rem] lg:hidden"
          role="tablist"
          aria-label="测试视图切换"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="mobilePane === 'config'"
            class="bench-mobile-switch__btn inline-flex h-[3.4rem] cursor-pointer items-center justify-center gap-[.6rem] rounded-[.6rem] border border-transparent text-xs font-medium transition-colors"
            :class="
              mobilePane === 'config'
                ? 'bench-mobile-switch__btn--active'
                : 'bg-transparent text-default hover:bg-fill-4 hover:text-strong'
            "
            @click="setMobilePane('config')"
          >
            <n-icon :size="15">
              <component :is="icons.OptionsOutline" />
            </n-icon>
            <span>测试配置</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="mobilePane === 'workspace'"
            class="bench-mobile-switch__btn inline-flex h-[3.4rem] cursor-pointer items-center justify-center gap-[.6rem] rounded-[.6rem] border border-transparent text-xs font-medium transition-colors"
            :class="
              mobilePane === 'workspace'
                ? 'bench-mobile-switch__btn--active'
                : 'bg-transparent text-default hover:bg-fill-4 hover:text-strong'
            "
            @click="setMobilePane('workspace')"
          >
            <n-icon :size="15">
              <component :is="icons.PulseOutline" />
            </n-icon>
            <span>{{ hasRun ? '测试报告' : '计划预览' }}</span>
          </button>
        </div>

        <div
          class="bench-workspace"
          :class="{ 'bench-workspace--report': hasRun }"
        >
          <!-- 左侧测试配置面板: 外层透明占位轨(供桌面端平滑收起与 sticky 滑轨)，
               卡片背景/边框收归内层 .bench-panel__inner，报告态不随右侧拉出大块空白 -->
          <aside
            class="bench-panel"
            :class="{
              'bench-panel--collapsed': configCollapsed,
              'bench-panel--transitioning': panelTransitioning,
              'bench-panel--mobile-hidden': mobilePane !== 'config',
            }"
            :inert="(isDesktop && configCollapsed) || undefined"
            :aria-hidden="isDesktop && configCollapsed"
            @transitionend="onPanelTransitionEnd"
          >
            <div
              class="bench-panel__inner border border-line-strong"
              :class="{ 'bench-panel__inner--sticky': hasRun }"
            >
              <header class="bench-panel__head">
                <div class="flex min-w-0 items-center gap-[.8rem]">
                  <h3 class="m-0 text-sm font-semibold text-strong">测试配置</h3>
                  <n-tag v-if="restoredFeedback" type="success" size="tiny" :bordered="false">
                    已恢复
                  </n-tag>
                </div>
                <div class="flex shrink-0 items-center gap-[.4rem]">
                  <n-tooltip placement="bottom">
                    <template #trigger>
                      <n-button
                        quaternary
                        size="tiny"
                        :disabled="running || starting"
                        aria-label="重置配置"
                        @click="resetConfig"
                      >
                        <template #icon>
                          <n-icon :component="icons.ArrowUndoOutline" />
                        </template>
                        重置
                      </n-button>
                    </template>
                    恢复默认测试参数
                  </n-tooltip>
                  <n-tooltip placement="bottom">
                    <template #trigger>
                      <n-button
                        quaternary
                        circle
                        size="tiny"
                        class="!hidden lg:!inline-flex"
                        aria-label="收起配置面板"
                        @click="toggleConfigCollapsed"
                      >
                        <template #icon>
                          <n-icon :size="15" :component="icons.ChevronBackOutline" />
                        </template>
                      </n-button>
                    </template>
                    收起配置面板
                  </n-tooltip>
                </div>
              </header>

              <div class="bench-panel__body">
                <div class="bench-config-form">
                  <ConfigForm />
                </div>
              </div>

              <footer class="bench-panel__foot">
                <div
                  v-if="planPreview.error || formError"
                  class="bench-plan-error mb-[.9rem] flex items-start gap-[.6rem] rounded-[.6rem] px-[1.1rem] py-[.75rem] text-xs leading-relaxed text-error-text"
                  role="alert"
                >
                  <n-icon :size="15" class="mt-[.1rem] shrink-0">
                    <component :is="icons.AlertCircleOutline" />
                  </n-icon>
                  <span>{{ planPreview.error || formError }}</span>
                </div>

                <div
                  v-else-if="configSnapshot.mode === 'agent'"
                  class="mb-[.9rem] flex items-center justify-between gap-[.8rem] rounded-[.6rem] border border-line bg-fill-2 px-[1.1rem] py-[.7rem]"
                >
                  <div class="flex flex-col gap-[.15rem]">
                    <span class="text-xs text-secondary">计划摘要</span>
                    <div class="flex items-baseline gap-[.45rem]">
                      <span class="text-lg font-semibold leading-tight text-strong tabular-nums">
                        {{ planPreview.agentPlannedRequests.toLocaleString('en-US') }}
                      </span>
                      <span class="text-xs text-default">次模型请求</span>
                    </div>
                  </div>
                  <n-tooltip trigger="hover">
                    <template #trigger>
                      <button
                        type="button"
                        class="bench-icon-hint inline-flex h-[2.4rem] w-[2.4rem] cursor-help items-center justify-center rounded-[.5rem] border-0 bg-transparent text-icon transition-colors hover:bg-fill-4 hover:text-strong"
                        aria-label="查看计划请求计算公式"
                      >
                        <n-icon :size="15">
                          <component :is="icons.InformationCircleOutline" />
                        </n-icon>
                      </button>
                    </template>
                    {{ planPreview.agentFormula }}
                  </n-tooltip>
                </div>

                <div
                  v-else
                  class="mb-[.9rem] flex flex-col gap-[.25rem] rounded-[.6rem] border border-line bg-fill-2 px-[1.1rem] py-[.7rem]"
                >
                  <div class="flex items-center justify-between gap-[.6rem]">
                    <span class="text-xs text-secondary">计划摘要</span>
                    <span class="text-xs text-default tabular-nums">
                      {{ planPreview.durationNote }}
                    </span>
                  </div>
                  <div class="truncate text-xs font-semibold text-strong tabular-nums" :title="planPreview.loadText">
                    {{ planPreview.loadText }}
                  </div>
                </div>

                <n-button
                  block
                  class="bench-primary-btn"
                  :type="running ? 'error' : 'primary'"
                  :loading="starting || stopping"
                  :disabled="startButtonDisabled"
                  @click="startOrStopTest"
                >
                  <template #icon>
                    <n-icon :size="16">
                      <component :is="running ? icons.StopOutline : icons.PlayOutline" />
                    </n-icon>
                  </template>
                  {{ stopping ? '停止中…' : running ? '停止测试' : '开始测试' }}
                </n-button>
              </footer>
            </div>
          </aside>

          <!-- 右侧主工作区: 准备态 ↔ 报告态带方向滑动过渡 -->
          <section
            class="bench-main"
            :class="{ 'bench-main--mobile-hidden': mobilePane !== 'workspace' }"
          >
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
                :config-collapsed="configCollapsed"
                @retry-models="refreshModels()"
                @toggle-config="toggleConfigCollapsed"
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

<style scoped>
/* 仅在「基准测试」页签启用整屏弹性拉伸(准备态铺满视口、报告态按内容自然撑开)；
   「测试记录」页签遵循管理端表格页标准自然高度，避免干扰 useTable 的 useAutoMaxHeight 测量 */
.benchmark-page {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.benchmark-page--fill {
  flex: 1 0 auto;
}
.benchmark-page--fill .benchmark-tabs {
  flex: 1 0 auto;
  /* 仅「基准测试」页签保留 flex 列容器与 overflow-y: visible，撑满视口并支持报告态左侧栏 sticky */
}
.benchmark-page--fill .benchmark-tabs > :deep(.n-tabs-pane-wrapper) {
  display: flex;
  flex: 1 0 auto;
  flex-direction: column;
  overflow-x: clip;
  overflow-y: visible;
}
.benchmark-page--fill .benchmark-tabs :deep(.benchmark-pane--test) {
  display: flex;
  flex: 1 0 auto;
  flex-direction: column;
}

.benchmark-tabs {
  --n-tab-text-color-active: var(--c-primary-text);
  --n-tab-text-color-hover: var(--c-primary-text);
  --n-bar-color: var(--c-primary-text);
  display: flex;
  flex-direction: column;
}
.benchmark-tabs > :deep(.n-tabs-nav) {
  flex-shrink: 0;
  border: 1px solid var(--c-line-strong);
  border-radius: 1rem;
}
.benchmark-tabs :deep(.benchmark-pane) {
  padding-top: 1rem;
}

.bench-mobile-switch__btn:focus-visible {
  outline: 0.2rem solid var(--c-primary-edge);
  outline-offset: -0.1rem;
}
.bench-mobile-switch__btn--active {
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
}

.bench-workspace {
  display: flex;
  flex: 1 0 auto;
  flex-direction: column;
  gap: 1.2rem;
}

/* 左侧测试配置面板: 外层作为布局/滑轨容器(无背景无边框)，视觉卡片收归内层 __inner */
.bench-panel {
  display: flex;
  flex-shrink: 0;
  flex-direction: column;
  width: 100%;
}
.bench-panel--mobile-hidden {
  display: none;
}
.bench-panel__inner {
  display: flex;
  flex: 1;
  flex-direction: column;
  width: 100%;
  background: var(--c-fill-1);
  border-radius: 1rem;
  overflow: clip;
}
.bench-panel__head {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
  padding: 0.95rem 1.6rem;
  border-bottom: 1px solid var(--c-line);
}
.bench-panel__body {
  flex: 1;
  padding: 1rem 1.6rem 1.2rem;
}
.bench-panel__foot {
  position: sticky;
  bottom: 0;
  z-index: 2;
  flex-shrink: 0;
  margin-top: auto;
  padding: 0.95rem 1.6rem 1.1rem;
  background: var(--c-fill-1);
  border-top: 1px solid var(--c-line);
}

.bench-plan-error {
  background: rgba(var(--n-error-color), 0.06);
  border: 1px solid rgba(var(--n-error-color), 0.25);
}

.bench-icon-hint:focus-visible {
  outline: 0.2rem solid var(--c-primary-edge);
  outline-offset: 0.1rem;
}

.bench-primary-btn {
  --n-height: 3.6rem !important;
  --n-border-radius: .6rem !important;
  --n-font-size: 1.4rem !important;
  --n-font-weight: 500 !important;
}

.bench-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
}
.bench-main--mobile-hidden {
  display: none;
}

@media (min-width: 1024px) {
  .bench-workspace {
    flex-direction: row;
    align-items: stretch;
  }
  .bench-panel--mobile-hidden,
  .bench-main--mobile-hidden {
    display: flex;
  }
  .bench-panel {
    width: 30rem;
    transition: width 0.22s cubic-bezier(0.4, 0, 0.2, 1), margin-right 0.22s cubic-bezier(0.4, 0, 0.2, 1), opacity 0.18s ease;
  }
  .bench-panel__inner {
    position: sticky;
    top: 0;
    flex: 1;
    width: 30rem;
    min-height: 44rem;
    max-height: calc(100vh - 18.8rem);
    flex-shrink: 0;
    transition: transform 0.22s cubic-bezier(0.4, 0, 0.2, 1);
  }
  .bench-panel__inner .bench-panel__body {
    min-height: 0;
    padding-bottom: 0.4rem;
    overflow-y: auto;
    scrollbar-width: thin;
  }
  .bench-panel__inner .bench-panel__foot {
    position: static;
  }
  .bench-panel__inner {
    /* 报告态右侧较长时，配置卡占满当前视口余高粘性停靠，不缩成紧凑高度，也不随右侧拉出整页空白 */
  }
  .bench-panel__inner--sticky {
    flex: none;
    height: calc(100vh - 16.2rem);
    min-height: 48rem;
    max-height: none;
  }
  .bench-panel--transitioning {
    overflow: clip;
    will-change: width, margin-right, opacity;
  }
  .bench-panel--transitioning .bench-panel__inner {
    pointer-events: none;
    will-change: transform;
  }
  .bench-panel--collapsed {
    display: flex;
    width: 0;
    margin-right: -1.2rem;
    overflow: clip;
    pointer-events: none;
    opacity: 0;
  }
  .bench-panel--collapsed .bench-panel__inner {
    transform: translate3d(-1.2rem, 0, 0);
  }
  .bench-panel--collapsed {
    /* 静止收起态跳过隐藏表单子树布局与绘制，同时保留 width:0 以支持下次平滑展开过渡 */
  }
  .bench-panel--collapsed:not(.bench-panel--transitioning) .bench-panel__inner {
    content-visibility: hidden;
  }
}
@media (prefers-reduced-motion: reduce) {
  .bench-panel,
  .bench-panel__inner,
  .bench-view-forward-enter-active,
  .bench-view-forward-leave-active,
  .bench-view-back-enter-active,
  .bench-view-back-leave-active {
    transition: none !important;
  }
}
/* 准备态 ↔ 报告态方向滑动过渡 */
.bench-view-forward-enter-active,
.bench-view-forward-leave-active,
.bench-view-back-enter-active,
.bench-view-back-leave-active {
  transition: opacity 0.18s ease, transform 0.18s ease;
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

.bench-config-form :deep(.n-form-item) {
  margin-bottom: 0.75rem;
}
.bench-config-form :deep(.n-form > :last-child),
.bench-config-form :deep(.n-form > :last-child .n-form-item) {
  margin-bottom: 0;
}
.bench-config-form :deep(.n-form-item-label) {
  width: 100%;
  padding-bottom: 0.3rem;
  font-size: 1.3rem;
  font-weight: 500;
  color: var(--c-default);
}
.bench-config-form :deep(.n-form-item-label__text) {
  width: 100%;
}
.bench-config-form {
  /* 统一配置区输入控件尺寸(34px)、圆角(6px)、边框与等宽数字，保证桌面一屏容纳且舒适可读 */
}
.bench-config-form :deep(.n-input),
.bench-config-form :deep(.n-base-selection) {
  --n-height: 3.4rem !important;
  --n-border-radius: .6rem !important;
  --n-font-size: 1.3rem !important;
  --n-border: 1px solid var(--c-line-strong) !important;
  --n-border-hover: 1px solid var(--c-primary-edge) !important;
  --n-border-focus: 1px solid var(--c-primary) !important;
  --n-box-shadow-focus: 0 0 0 .2rem var(--c-primary-tint) !important;
}
.bench-config-form :deep(.n-base-selection) {
  --n-border-active: 1px solid var(--c-primary) !important;
  --n-box-shadow-active: 0 0 0 .2rem var(--c-primary-tint) !important;
}
.bench-config-form :deep(.n-input-number .n-input__input-el) {
  font-variant-numeric: tabular-nums;
  color: var(--c-strong);
}
.bench-config-form :deep(.bench-switch-item) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0.25rem 0;
}
.bench-config-form :deep(.bench-switch-item) .n-form-item-label {
  width: auto !important;
  min-width: 0;
  padding: 0 1.2rem 0 0 !important;
  justify-content: flex-start !important;
  text-align: left !important;
  white-space: nowrap;
}
.bench-config-form :deep(.bench-switch-item) .n-form-item-blank {
  flex: 0 0 auto;
  justify-content: flex-end;
  min-height: auto;
}
.bench-config-form :deep(.bench-nested-field) {
  padding-left: 1.2rem;
  border-left: 0.2rem solid var(--c-line-strong);
}
.bench-config-form :deep(.bench-seg-track) {
  background: var(--c-fill-4);
}
.bench-config-form :deep(.bench-seg-btn:focus-visible),
.bench-config-form :deep(.bench-preset-btn:focus-visible),
.bench-config-form :deep(.bench-advanced-toggle:focus-visible) {
  outline: 0.2rem solid var(--c-primary-edge);
  outline-offset: 0.1rem;
}
.bench-config-form :deep(.bench-seg-item--active) {
  color: var(--c-strong);
  background: var(--c-fill-1);
  border-color: var(--c-line-strong);
}
.bench-config-form :deep(.bench-preset-active) {
  color: var(--c-primary-text);
  background-color: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
}
</style>
