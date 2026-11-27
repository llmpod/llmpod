import { computed, h, onBeforeUnmount, onMounted, ref, watch, type ComputedRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NIcon, NTag, type DataTableColumns } from 'naive-ui'
import {
  ArrowUndoOutline,
  ChevronForwardOutline,
  InformationCircleOutline,
  PlayOutline,
  StopOutline,
} from '@vicons/ionicons5'
import { LmTableGroup, type LmSelectAction } from '@repo/naive-ui'
import {
  ConfirmCancelError,
  FormCustom,
  FormGroup,
  FormInputNumber,
  FormSelect,
  FormSwitch,
  message,
  useConfirm,
  useForm,
  useOperate,
  useTable,
  useTheme,
  type FormRenderContext,
  type FormSchema,
  type UseFormReturn,
} from '@repo/hooks'
import { isHttpError } from '@repo/http-client'
import { triggerReportDownload } from './reportExport'
import {
  BENCHMARK_POLL_INTERVAL_MS,
  BENCHMARK_STORAGE_KEY,
  buildConfigPlanPreview,
  buildCreateRunPayload,
  buildModelOptions,
  computeAfterSequence,
  CONTEXT_PRESETS,
  DEFAULT_BENCHMARK_CONFIG,
  EFFORT_OPTIONS,
  formatCompactToken,
  formatDateTime,
  formatNumber,
  formatStageRangeLabel,
  generateIdempotencyKey,
  intervalToStageRow,
  isActiveStatus,
  isModelBenchmarkable,
  isTerminalStatus,
  mergeIntervals,
  MODE_TAG_MAP,
  MODEL_SOURCE_LABELS,
  normalizeSavedConfig,
  OUTPUT_PRESETS,
  pickDefaultModelId,
  PREFIX_MODE_OPTIONS,
  RUN_STATUS_MAP,
  runToFormConfig,
  useStore,
  validateBenchmarkConfig,
  type BenchmarkConfig,
  type BenchmarkDefinitionItem,
  type BenchmarkHistoryRow,
  type BenchmarkIntervalData,
  type BenchmarkMode,
  type BenchmarkModelSnapshot,
  type BenchmarkRunData,
  type BenchmarkRunId,
  type BenchmarkStageRow,
  type BenchmarkTab,
  type BenchmarkTableView,
  type BenchmarkUiStatus,
  type HistoryQueryParams,
} from './useStore'

const MODE_SEGMENT_ITEMS: ReadonlyArray<{
  value: BenchmarkMode
  label: string
}> = [
  { value: 'ramp', label: '阶梯压力' },
  { value: 'fixed', label: '固定并发' },
  { value: 'agent', label: 'Agent' },
]

function readPersistedConfig(): BenchmarkConfig {
  try {
    const raw = localStorage.getItem(BENCHMARK_STORAGE_KEY)
    if (!raw) return { ...DEFAULT_BENCHMARK_CONFIG }
    return normalizeSavedConfig(JSON.parse(raw)) ?? { ...DEFAULT_BENCHMARK_CONFIG }
  } catch {
    return { ...DEFAULT_BENCHMARK_CONFIG }
  }
}

function writePersistedConfig(config: BenchmarkConfig): void {
  try {
    localStorage.setItem(BENCHMARK_STORAGE_KEY, JSON.stringify(config))
  } catch {
    // 隐私模式或存储配额满时静默忽略
  }
}

function scrollContentToTop(): void {
  if (typeof document === 'undefined') return
  const scroller = document.querySelector<HTMLElement>('.n-layout-scroll-container')
  if (scroller) scroller.scrollTop = 0
}

function successRateToneClass(rate: number | null): string {
  if (rate == null) return 'text-secondary'
  if (rate >= 99) return 'text-success-text'
  if (rate >= 95) return 'text-warning-text'
  return 'text-error-text'
}

function extractErrorInfo(
  error: unknown,
  fallback: string,
): {
  code: string | number | undefined
  status: number | undefined
  message: string
  silent: boolean
} {
  if (error instanceof ConfirmCancelError) {
    return { code: undefined, status: undefined, message: '', silent: true }
  }
  if (isHttpError(error)) {
    const silent =
      error.type === 'cancel' || error.status === 401 || error.status === 403
    return {
      code: error.code,
      status: error.status,
      message: error.message || fallback,
      silent,
    }
  }
  if (error instanceof Error) {
    return {
      code: undefined,
      status: undefined,
      message: error.message || fallback,
      silent: false,
    }
  }
  return { code: undefined, status: undefined, message: fallback, silent: false }
}

export function useController() {
  const route = useRoute()
  const router = useRouter()
  const { themeConfig } = useTheme()
  const {
    models,
    modelsLoading,
    modelsError,
    loadModels,
    requestHistory,
    fetchLatestRun,
    createRun,
    fetchRunDetail,
    fetchRunIntervals,
    stopRun,
    deleteRun,
    fetchRunReport,
    notifyHistory,
    subscribe,
  } = useStore()

  // === 页签路由双向同步(?tab=history 直达「测试记录」) ===
  const activeTab = computed<BenchmarkTab>({
    get: () => (route.query.tab === 'history' ? 'history' : 'test'),
    set: (val) => {
      const query = { ...route.query }
      if (val === 'test') delete query.tab
      else query.tab = val
      void router.replace({ query })
    },
  })

  // === 当前运行与报告视图状态 ===
  const currentRun = ref<BenchmarkRunData | null>(null)
  const rawIntervals = ref<BenchmarkIntervalData[]>([])
  const reportDefinitions = ref<BenchmarkDefinitionItem[]>([])
  const reportIncomplete = ref(false)
  const reportIncompleteReason = ref<string | null>(null)

  const configCollapsed = ref(false)
  const selectedStage = ref<number | null>(null)
  const tableView = ref<BenchmarkTableView>('performance')
  const advancedOpen = ref(false)
  const formError = ref('')
  const restoredFeedback = ref(false)
  const starting = ref(false)
  const stopping = ref(false)
  const loadingRun = ref(false)
  const downloading = ref(false)

  const hasRun = computed(() => currentRun.value !== null)
  const status = computed<BenchmarkUiStatus>(() => currentRun.value?.status ?? 'idle')
  const running = computed(() => isActiveStatus(status.value))
  const stoppingState = computed(() => status.value === 'stopping' || stopping.value)
  const progress = computed(() => currentRun.value?.summary?.progress ?? 0)
  const reportTime = computed(() => {
    const run = currentRun.value
    if (!run) return ''
    return formatDateTime(run.finished_at ?? run.started_at ?? run.created_at)
  })

  // === 2 秒轮询与取消控制 ===
  let pollTimer: ReturnType<typeof setTimeout> | null = null
  let pollToken = 0
  let pollAbort: AbortController | null = null
  let initAbort: AbortController | null = null

  function stopPolling(): void {
    pollToken += 1
    if (pollTimer !== null) {
      clearTimeout(pollTimer)
      pollTimer = null
    }
    if (pollAbort) {
      pollAbort.abort()
      pollAbort = null
    }
  }

  // === 左侧测试配置表单(useForm 驱动) ===
  const initialConfig = readPersistedConfig()
  const isLocked = computed(() => running.value || starting.value)
  const modelOptions = computed(() => buildModelOptions(models.value))

  function renderInlineLabelWithPresets(
    title: string,
    presets: readonly number[],
    currentValue: number,
    onSelect: (value: number) => void,
  ) {
    return h('div', { class: 'flex w-full flex-wrap items-center justify-between gap-[.4rem]' }, [
      h('span', { class: 'shrink-0 text-default' }, title),
      h(
        'div',
        { class: 'flex flex-wrap items-center gap-[.2rem]' },
        presets.map((preset) => {
          const active = currentValue === preset
          return h(
            'button',
            {
              type: 'button',
              disabled: isLocked.value,
              'aria-pressed': String(active),
              class: [
                'cursor-pointer rounded-[.4rem] border-0 px-[.55rem] py-[.15rem] text-xs leading-snug tabular-nums transition-colors disabled:cursor-not-allowed disabled:opacity-50',
                active
                  ? 'bench-preset-active font-medium'
                  : 'bg-transparent text-secondary hover:bg-fill-4 hover:text-strong',
              ],
              onClick: (event: MouseEvent) => {
                event.preventDefault()
                event.stopPropagation()
                onSelect(preset)
              },
            },
            formatCompactToken(preset),
          )
        }),
      ),
    ])
  }

  const formApi: UseFormReturn<BenchmarkConfig> = useForm<BenchmarkConfig>({
    data: () => ({ ...initialConfig }),
    disableOnSubmitting: false,
    layout: {
      labelPlacement: 'top',
      size: 'medium',
      showFeedback: false,
    },
    options: (): ComputedRef<FormSchema[]> =>
      computed<FormSchema[]>(() => {
        const model: BenchmarkConfig = formApi.params()
        const isRamp = model.mode === 'ramp'
        const isFixed = model.mode === 'fixed'
        const isAgent = model.mode === 'agent'
        const currentModel = models.value.find((item) => item.route_id === model.modelId) ?? null
        const sourceText = currentModel
          ? MODEL_SOURCE_LABELS[currentModel.source] ?? currentModel.source
          : modelsLoading.value
            ? '加载中…'
            : '未选择'

        return [
          FormSelect('模型', 'modelId', modelOptions.value, {
            disabled: computed(() => isLocked.value || modelsLoading.value),
            attrs: {
              clearable: false,
              filterable: true,
              loading: modelsLoading.value,
              placeholder: models.value.length ? '选择已发布的文本模型' : '暂无可用模型',
            },
            slots: {
              label: () =>
                h('div', { class: 'flex w-full items-center justify-between gap-[.6rem]' }, [
                  h('span', { class: 'text-default' }, '模型'),
                  h('span', { class: 'text-xs text-secondary' }, sourceText),
                ]),
            },
          }),
          // 三段式分段控件
          FormCustom(({ model: current, setValues: update }: FormRenderContext<BenchmarkConfig>) =>
            h('div', { class: 'mb-[1.3rem]' }, [
              h('div', { class: 'mb-[.55rem] text-xs text-default' }, '测试类型'),
              h(
                'div',
                {
                  class: 'bench-seg-track grid grid-cols-3 gap-[.3rem] rounded-[.6rem] p-[.3rem]',
                  role: 'radiogroup',
                  'aria-label': '测试类型',
                },
                MODE_SEGMENT_ITEMS.map((item) => {
                  const active = current.mode === item.value
                  return h(
                    'button',
                    {
                      type: 'button',
                      role: 'radio',
                      'aria-checked': String(active),
                      disabled: isLocked.value,
                      class: [
                        'cursor-pointer rounded-[.45rem] border-0 py-[.55rem] text-xs transition-all disabled:cursor-not-allowed disabled:opacity-50',
                        active
                          ? 'bench-seg-item--active font-medium'
                          : 'bg-transparent text-secondary hover:text-default',
                      ],
                      onClick: () => update({ mode: item.value }),
                    },
                    item.label,
                  )
                }),
              ),
            ]),
          ),
          FormInputNumber('上下文长度', 'context', {
            disabled: isLocked,
            attrs: {
              min: 1,
              max: 128000,
              precision: 0,
              showButton: false,
              class: 'w-full',
            },
            slots: {
              label: () =>
                renderInlineLabelWithPresets('上下文长度', CONTEXT_PRESETS, model.context, (value) => {
                  formApi.setValues({ context: value })
                }),
            },
            controlSlots: {
              suffix: () => h('span', { class: 'text-xs text-secondary' }, 'Token'),
            },
          }),
          FormInputNumber('最大输出长度', 'output', {
            disabled: isLocked,
            attrs: {
              min: 1,
              max: 16000,
              precision: 0,
              showButton: false,
              class: 'w-full',
            },
            slots: {
              label: () =>
                renderInlineLabelWithPresets('最大输出', OUTPUT_PRESETS, model.output, (value) => {
                  formApi.setValues({ output: value })
                }),
            },
            controlSlots: {
              suffix: () => h('span', { class: 'text-xs text-secondary' }, 'Token'),
            },
          }),
          FormSwitch('流式输出', 'stream', {
            disabled: isLocked,
            attrs: { size: 'small' },
            itemProps: { labelPlacement: 'left', class: 'bench-switch-item' },
          }),
          FormCustom(() =>
            h(
              'div',
              {
                class:
                  'mt-[.6rem] mb-[1.1rem] border-t border-line pt-[1.2rem] text-xs font-medium text-secondary',
              },
              isAgent ? '会话参数' : '压力参数',
            ),
          ),

          // 阶梯压力测试参数
          FormGroup(
            [
              FormInputNumber('起始并发', 'start', {
                disabled: isLocked,
                attrs: { min: 1, max: 128, precision: 0, showButton: false, class: 'w-full' },
                itemProps: { class: 'flex-1 min-w-0' },
              }),
              FormInputNumber('每级增加', 'step', {
                disabled: isLocked,
                attrs: { min: 1, max: 128, precision: 0, showButton: false, class: 'w-full' },
                itemProps: { class: 'flex-1 min-w-0' },
              }),
            ],
            { visible: isRamp, gap: 10 },
          ),
          FormGroup(
            [
              FormInputNumber('最高并发', 'max', {
                disabled: isLocked,
                attrs: { min: 1, max: 128, precision: 0, showButton: false, class: 'w-full' },
                itemProps: { class: 'flex-1 min-w-0' },
              }),
              FormInputNumber('每级时长 / 秒', 'stageTime', {
                disabled: isLocked,
                attrs: { min: 1, max: 600, precision: 0, showButton: false, class: 'w-full' },
                itemProps: { class: 'flex-1 min-w-0' },
              }),
            ],
            { visible: isRamp, gap: 10 },
          ),

          // 固定并发测试参数
          FormGroup(
            [
              FormInputNumber('并发数', 'concurrency', {
                disabled: isLocked,
                attrs: { min: 1, max: 128, precision: 0, showButton: false, class: 'w-full' },
                itemProps: { class: 'flex-1 min-w-0' },
              }),
              FormInputNumber('持续时间 / 秒', 'duration', {
                disabled: isLocked,
                attrs: { min: 1, max: 3600, precision: 0, showButton: false, class: 'w-full' },
                itemProps: { class: 'flex-1 min-w-0' },
              }),
            ],
            { visible: isFixed, gap: 10 },
          ),

          // Coding Agent 参数
          FormGroup(
            [
              FormInputNumber('总会话数', 'sessions', {
                disabled: isLocked,
                attrs: { min: 1, max: 1000, precision: 0, showButton: false, class: 'w-full' },
                itemProps: { class: 'flex-1 min-w-0' },
              }),
              FormInputNumber('并发会话数', 'sessionConcurrency', {
                disabled: isLocked,
                attrs: { min: 1, max: 128, precision: 0, showButton: false, class: 'w-full' },
                itemProps: { class: 'flex-1 min-w-0' },
              }),
            ],
            { visible: isAgent, gap: 10 },
          ),
          FormInputNumber('每会话对话轮数', 'turns', {
            visible: isAgent,
            disabled: isLocked,
            attrs: { min: 1, max: 20, precision: 0, showButton: false, class: 'w-full' },
          }),

          // Coding Agent 高级设置折叠区
          FormCustom(
            () =>
              h(
                'button',
                {
                  type: 'button',
                  class:
                    'mt-[.4rem] mb-[1.1rem] inline-flex w-full cursor-pointer items-center gap-[.5rem] border-0 border-t border-line bg-transparent pt-[1.2rem] text-xs font-medium text-secondary transition-colors hover:text-strong',
                  'aria-expanded': String(advancedOpen.value),
                  onClick: () => {
                    advancedOpen.value = !advancedOpen.value
                  },
                },
                [
                  h(
                    NIcon,
                    {
                      size: 14,
                      class: ['transition-transform duration-200', { 'rotate-90': advancedOpen.value }],
                    },
                    {
                      default: () => h(ChevronForwardOutline),
                    },
                  ),
                  h('span', '高级设置'),
                ],
              ),
            { visible: isAgent },
          ),
          FormSelect('前缀缓存模式', 'prefixMode', PREFIX_MODE_OPTIONS, {
            visible: isAgent && advancedOpen.value && model.turns > 1,
            disabled: isLocked,
            attrs: { clearable: false },
          }),
          FormCustom(
            () =>
              h(
                'div',
                { class: '-mt-[.8rem] mb-[1.2rem] text-xs text-secondary' },
                '预期行为，实际命中以引擎统计为准。',
              ),
            { visible: isAgent && advancedOpen.value && model.turns > 1 },
          ),
          FormSwitch('工具使用', 'tools', {
            visible: isAgent && advancedOpen.value,
            disabled: isLocked,
            attrs: { size: 'small' },
            itemProps: { labelPlacement: 'left', class: 'bench-switch-item' },
          }),
          FormInputNumber('每轮工具往返次数', 'toolCalls', {
            visible: isAgent && advancedOpen.value && model.tools,
            disabled: isLocked,
            attrs: { min: 1, max: 8, precision: 0, showButton: false, class: 'w-full' },
            itemProps: { class: 'bench-nested-field' },
          }),
          FormInputNumber('每次工具返回长度', 'toolOutput', {
            visible: isAgent && advancedOpen.value && model.tools,
            disabled: isLocked,
            attrs: { min: 1, max: 16000, precision: 0, showButton: false, class: 'w-full' },
            itemProps: { class: 'bench-nested-field' },
            controlSlots: {
              suffix: () => h('span', { class: 'text-xs text-secondary' }, 'Token'),
            },
          }),
          FormSwitch('Think 思考模式', 'thinking', {
            visible: isAgent && advancedOpen.value,
            disabled: isLocked,
            attrs: { size: 'small' },
            itemProps: { labelPlacement: 'left', class: 'bench-switch-item' },
          }),
          FormSelect('思考等级', 'effort', EFFORT_OPTIONS, {
            visible: isAgent && advancedOpen.value && model.thinking,
            disabled: isLocked,
            attrs: { clearable: false },
            itemProps: { class: 'bench-nested-field' },
          }),
        ]
      }),
  })

  const { LmForm: ConfigForm, setValues } = formApi
  const formModel = formApi.params()
  const configSnapshot = computed<BenchmarkConfig>(() => ({ ...formModel }))
  const selectedModel = computed<BenchmarkModelSnapshot | null>(
    () => models.value.find((item) => item.route_id === formModel.modelId) ?? null,
  )
  const planPreview = computed(() => buildConfigPlanPreview(formModel, selectedModel.value))
  const startButtonDisabled = computed(() => {
    if (running.value) return stoppingState.value
    return (
      starting.value ||
      modelsLoading.value ||
      !selectedModel.value ||
      !isModelBenchmarkable(selectedModel.value)
    )
  })

  watch(
    () => formModel.mode,
    (mode) => {
      if (mode !== 'agent') advancedOpen.value = false
    },
  )

  watch(
    [configSnapshot, selectedModel],
    ([next, model]) => {
      const error = validateBenchmarkConfig(next, model, { allowEmptyModel: !models.value.length })
      if (!error) {
        formError.value = ''
        writePersistedConfig(next)
      }
    },
    { deep: true },
  )

  // === 报告时间窗口派生 ===
  const observedRows = computed<BenchmarkStageRow[]>(() =>
    rawIntervals.value.map(intervalToStageRow),
  )

  const activeStageIndex = computed<number>(() => {
    const count = observedRows.value.length
    if (!count) return 0
    if (selectedStage.value != null && selectedStage.value >= 0 && selectedStage.value < count) {
      return selectedStage.value
    }
    return count - 1
  })

  watch(
    () => observedRows.value.length,
    (count) => {
      if (selectedStage.value != null && selectedStage.value >= count) {
        selectedStage.value = null
      }
    },
  )

  function selectStage(index: number): void {
    if (!Number.isInteger(index) || index < 0 || index >= observedRows.value.length) return
    selectedStage.value = index
  }

  // === 时段明细表(useTable × 2: 性能指标双层表头 / 请求用量) ===
  function renderStageButton(row: BenchmarkStageRow) {
    const mode = currentRun.value?.mode ?? formModel.mode
    const label = formatStageRangeLabel(mode, row)
    const selected = row.index === activeStageIndex.value
    return h(
      'button',
      {
        type: 'button',
        class: [
          'bench-stage-link cursor-pointer border-0 bg-transparent p-0 text-left text-xs font-medium tabular-nums transition-colors',
          selected ? 'font-semibold' : 'hover:underline',
        ],
        onClick: (event: MouseEvent) => {
          event.stopPropagation()
          selectStage(row.index)
        },
      },
      label,
    )
  }

  const stageTableCommonProps = {
    flexHeight: false,
    maxHeight: 'none',
    singleLine: false,
    class: 'tabular-nums',
    rowClassName: (row: BenchmarkStageRow) =>
      row.index === activeStageIndex.value ? 'bench-stage-selected' : '',
    rowProps: (row: BenchmarkStageRow) => ({
      class: 'cursor-pointer',
      onClick: () => selectStage(row.index),
    }),
  }

  const perfColumns: DataTableColumns<BenchmarkStageRow> = [
    {
      title: '时间段',
      key: 'timeRange',
      minWidth: 150,
      render: renderStageButton,
    },
    {
      title: '对话并发 (峰值/个)',
      key: 'concurrency',
      align: 'right',
      width: 148,
      render: (row) => formatNumber(row.concurrency),
    },
    {
      title: '首 Token 延迟 / ms',
      key: 'ttftGroup',
      align: 'center',
      children: [
        {
          title: 'P50',
          key: 'ttft50',
          align: 'right',
          width: 74,
          render: (row) => formatNumber(row.ttft50),
        },
        {
          title: 'P90',
          key: 'ttft90',
          align: 'right',
          width: 74,
          render: (row) => formatNumber(row.ttft90),
        },
        {
          title: 'P95',
          key: 'ttft95',
          align: 'right',
          width: 74,
          render: (row) =>
            h('span', { class: 'font-semibold text-strong' }, formatNumber(row.ttft95)),
        },
        {
          title: 'P99',
          key: 'ttft99',
          align: 'right',
          width: 74,
          render: (row) => formatNumber(row.ttft99),
        },
      ],
    },
    {
      title: '平均生成速度 (tok/s)',
      key: 'speed',
      align: 'right',
      width: 154,
      render: (row) => formatNumber(row.speed, 1),
    },
    {
      title: '输出吞吐量 (tok/s)',
      key: 'tps',
      align: 'right',
      width: 144,
      render: (row) =>
        h('span', { class: 'font-semibold text-strong' }, formatNumber(row.tps, 1)),
    },
    {
      title: '成功率',
      key: 'success',
      align: 'right',
      width: 86,
      render: (row) =>
        h(
          'span',
          { class: ['font-medium', successRateToneClass(row.success)] },
          row.success == null ? '—' : `${formatNumber(row.success, 1)}%`,
        ),
    },
  ]

  const usageColumns: DataTableColumns<BenchmarkStageRow> = [
    {
      title: '时间段',
      key: 'timeRange',
      minWidth: 150,
      render: renderStageButton,
    },
    {
      title: '请求次数',
      key: 'requests',
      align: 'right',
      width: 90,
      render: (row) => formatNumber(row.requests),
    },
    {
      title: '成功',
      key: 'succeeded',
      align: 'right',
      width: 80,
      render: (row) => h('span', { class: 'text-success-text' }, formatNumber(row.succeeded)),
    },
    {
      title: '失败',
      key: 'failed',
      align: 'right',
      width: 80,
      render: (row) =>
        h(
          'span',
          { class: row.failed > 0 ? 'font-medium text-error-text' : 'text-secondary' },
          formatNumber(row.failed),
        ),
    },
    {
      title: '取消',
      key: 'cancelled',
      align: 'right',
      width: 76,
      render: (row) =>
        h(
          'span',
          { class: row.cancelled > 0 ? 'text-warning-text' : 'text-secondary' },
          formatNumber(row.cancelled),
        ),
    },
    {
      title: '平均输入 (Token/请求)',
      key: 'actualInput',
      align: 'right',
      width: 150,
      render: (row) => formatNumber(row.actualInput),
    },
    {
      title: '平均输出 (Token/请求)',
      key: 'actualOutput',
      align: 'right',
      width: 150,
      render: (row) => formatNumber(row.actualOutput),
    },
    {
      title: '平均响应耗时 (ms)',
      key: 'total',
      align: 'right',
      width: 140,
      render: (row) => formatNumber(row.total),
    },
  ]

  const { LmTable: StagePerfTable, setData: setPerfTableData } = useTable<BenchmarkStageRow>({
    request: async () => ({ data: [], total: 0 }),
    columns: perfColumns,
    rowKey: 'sequence',
    immediate: false,
    config: {
      pagination: false,
      card: { enabled: false },
      tableProps: {
        ...stageTableCommonProps,
        scrollX: 900,
      },
    },
  })

  const { LmTable: StageUsageTable, setData: setUsageTableData } = useTable<BenchmarkStageRow>({
    request: async () => ({ data: [], total: 0 }),
    columns: usageColumns,
    rowKey: 'sequence',
    immediate: false,
    config: {
      pagination: false,
      card: { enabled: false },
      tableProps: {
        ...stageTableCommonProps,
        scrollX: 860,
      },
    },
  })

  watch(
    observedRows,
    (rows) => {
      setPerfTableData(rows)
      setUsageTableData(rows)
    },
    { immediate: true },
  )

  // === 测试记录表（严格对齐接口文档 GET /runs?page=&page_size= 与 9 列字段） ===
  const historyActions: LmSelectAction<BenchmarkHistoryRow>[] = [
    {
      title: '查看',
      disabled: () => loadingRun.value,
      onClick: (row) => {
        void openRun(row.id)
      },
    },
    {
      title: '停止',
      danger: true,
      show: (row) => row.status === 'queued' || row.status === 'running',
      disabled: () => stopping.value,
      onClick: (row) => {
        void stopRunById(row.id)
      },
    },
    {
      title: '下载',
      disabled: () => downloading.value,
      onClick: (row) => {
        void downloadReportByRunId(row.id)
      },
    },
    {
      title: '重测',
      disabled: () => running.value,
      onClick: (row) => restoreRunConfig(row.run),
    },
    {
      title: '删除',
      danger: true,
      show: (row) => isTerminalStatus(row.status),
      onClick: (row) => {
        void deleteHistoryRun(row)
      },
    },
  ]

  const {
    LmTable: HistoryTable,
    LmPage: HistoryPage,
    LmRefresh: HistoryRefresh,
    LmColumn: HistoryColumn,
    refresh: refreshHistory,
  } = useTable<BenchmarkHistoryRow, HistoryQueryParams>({
    request: requestHistory,
    rowKey: 'id',
    config: {
      pagination: { pageSize: 20 },
      columnSetting: { storageKey: 'llmpod:admin:benchmark-history' },
      tableProps: {
        flexHeight: false,
        scrollX: 1388,
        class: 'tabular-nums',
      },
    },
    columns: [
      {
        title: '模型',
        key: 'model',
        minWidth: 180,
        hideable: false,
        render: (row) =>
          h('div', { class: 'flex items-center gap-[.6rem]' }, [
            h('span', { class: 'truncate font-medium text-strong' }, row.model),
            h('span', { class: 'shrink-0 text-xs text-secondary' }, row.streamLabel),
          ]),
      },
      {
        title: '测试类型',
        key: 'mode',
        minWidth: 130,
        render: (row) => {
          const tag = MODE_TAG_MAP[row.mode]
          return h(
            NTag,
            {
              size: 'small',
              bordered: false,
              ...(tag.type ? { type: tag.type } : {}),
              ...(tag.color ? { color: tag.color } : {}),
            },
            { default: () => tag.label },
          )
        },
      },
      { title: '配置并发', key: 'concurrencyText', minWidth: 92, align: 'right' },
      { title: '实际时长', key: 'durationText', minWidth: 92, align: 'right' },
      { title: '总请求数', key: 'requestsText', minWidth: 92, align: 'right' },
      {
        title: '成功率',
        key: 'successRateText',
        minWidth: 88,
        align: 'right',
        render: (row) =>
          h(
            'span',
            { class: ['font-medium', successRateToneClass(row.successRateValue)] },
            row.successRateText,
          ),
      },
      {
        title: '输出吞吐 (tok/s)',
        key: 'throughputText',
        minWidth: 136,
        align: 'right',
        render: (row) => h('span', { class: 'font-semibold text-strong' }, row.throughputText),
      },
      { title: '首 Token P95', key: 'ttft95Text', minWidth: 112, align: 'right' },
      {
        title: '状态',
        key: 'status',
        minWidth: 94,
        render: (row) => {
          const meta = RUN_STATUS_MAP[row.status] ?? { label: row.status, type: 'default' }
          return h(
            NTag,
            {
              size: 'small',
              bordered: false,
              type: meta.type,
            },
            { default: () => meta.label },
          )
        },
      },
      {
        title: '结束时间',
        key: 'time',
        minWidth: 168,
        render: (row) => h('span', { class: 'text-secondary tabular-nums' }, row.time),
      },
      useOperate<BenchmarkHistoryRow>(historyActions, { width: 204 }),
    ],
  })

  const unsubscribeHistory = subscribe(() => {
    void refreshHistory()
  })

  // === 核心接口联动：模型目录、创建、轮询、停止、删除、报告 ===

  async function refreshModels(signal?: AbortSignal): Promise<void> {
    try {
      const list = await loadModels(signal)
      const nextModelId = pickDefaultModelId(list, formModel.modelId)
      if (nextModelId !== formModel.modelId) {
        setValues({ modelId: nextModelId })
      }
    } catch (error) {
      const info = extractErrorInfo(error, '加载模型目录失败')
      if (!info.silent) message.error(info.message)
    }
  }

  async function finalizeRunReport(
    runId: BenchmarkRunId,
    token: number,
    toastOnTerminal?: 'completed' | 'stopped' | 'failed',
  ): Promise<void> {
    try {
      const report = await fetchRunReport(runId, { silentError: true })
      if (token !== pollToken) return
      currentRun.value = report.run
      rawIntervals.value = report.intervals ?? []
      reportDefinitions.value = report.definitions ?? []
      reportIncomplete.value = report.incomplete
      reportIncompleteReason.value = report.incomplete_reason
      notifyHistory()
      if (toastOnTerminal === 'completed') {
        message.success('基准测试已完成')
      } else if (toastOnTerminal === 'stopped') {
        message.info('已停止基准测试')
      } else if (toastOnTerminal === 'failed') {
        message.error(report.incomplete_reason || report.run.error_message || '基准测试执行异常中断')
      }
    } catch (error) {
      if (token !== pollToken) return
      notifyHistory()
      const info = extractErrorInfo(error, '拉取最终报告失败')
      if (!info.silent) message.error(info.message)
    }
  }

  async function pollOnce(runId: BenchmarkRunId, token: number): Promise<void> {
    if (token !== pollToken) return
    const abort = new AbortController()
    pollAbort = abort
    const afterSeq = computeAfterSequence(rawIntervals.value)
    try {
      const [detail, deltaIntervals] = await Promise.all([
        fetchRunDetail(runId, { signal: abort.signal, silentError: true }),
        fetchRunIntervals(runId, afterSeq, { signal: abort.signal, silentError: true }),
      ])
      if (token !== pollToken) return
      currentRun.value = detail
      const merged = mergeIntervals(rawIntervals.value, deltaIntervals)
      if (merged.changed) {
        rawIntervals.value = merged.intervals
      }
      if (isTerminalStatus(detail.status)) {
        pollTimer = null
        pollAbort = null
        await finalizeRunReport(runId, token, detail.status)
        return
      }
      pollTimer = setTimeout(() => {
        void pollOnce(runId, token)
      }, BENCHMARK_POLL_INTERVAL_MS)
    } catch (error) {
      if (token !== pollToken) return
      const info = extractErrorInfo(error, '轮询测试状态失败')
      if (info.code === 'NOT_FOUND') {
        stopPolling()
        if (!info.silent) message.error(info.message)
        return
      }
      if (isHttpError(error) && error.type === 'cancel') return
      // 瞬时网络错误时按 2 秒周期自动重试，不中断界面
      pollTimer = setTimeout(() => {
        void pollOnce(runId, token)
      }, BENCHMARK_POLL_INTERVAL_MS)
    }
  }

  function startPolling(runId: BenchmarkRunId, immediate = false): void {
    stopPolling()
    const token = pollToken
    if (immediate) {
      void pollOnce(runId, token)
      return
    }
    pollTimer = setTimeout(() => {
      void pollOnce(runId, token)
    }, BENCHMARK_POLL_INTERVAL_MS)
  }

  async function openRun(runId: BenchmarkRunId, switchToTestTab = true): Promise<void> {
    if (loadingRun.value) return
    stopPolling()
    const token = pollToken
    loadingRun.value = true
    try {
      const report = await fetchRunReport(runId, { silentError: true })
      if (token !== pollToken) return
      currentRun.value = report.run
      rawIntervals.value = report.intervals ?? []
      reportDefinitions.value = report.definitions ?? []
      reportIncomplete.value = report.incomplete
      reportIncompleteReason.value = report.incomplete_reason
      selectedStage.value = null
      restoredFeedback.value = false
      formError.value = ''
      configCollapsed.value = true

      // 同步左侧配置展示（若历史模型仍在目录中则选中，否则保留当前表单所选模型）
      const restored = runToFormConfig(report.run)
      const modelExists = models.value.some((item) => item.route_id === restored.modelId)
      setValues({
        ...restored,
        modelId: modelExists ? restored.modelId : formModel.modelId,
      })

      if (switchToTestTab) {
        activeTab.value = 'test'
        scrollContentToTop()
      }

      if (isActiveStatus(report.run.status)) {
        startPolling(report.run.id, false)
      }
    } catch (error) {
      const info = extractErrorInfo(error, '加载基准测试报告失败')
      if (!info.silent) message.error(info.message)
    } finally {
      loadingRun.value = false
    }
  }

  async function ensureDefinitionsLoaded(): Promise<void> {
    if (reportDefinitions.value.length > 0 || !currentRun.value) return
    try {
      const report = await fetchRunReport(currentRun.value.id, { silentError: true })
      if (currentRun.value?.id === report.run.id) {
        reportDefinitions.value = report.definitions ?? []
      }
    } catch {
      // 展开统计口径时拉取失败静默忽略，终态后会再拉完整报告
    }
  }

  async function stopRunById(runId: BenchmarkRunId): Promise<void> {
    if (stopping.value) return
    stopping.value = true
    try {
      const updated = await stopRun(runId)
      if (currentRun.value?.id === runId) {
        currentRun.value = updated
        if (isTerminalStatus(updated.status)) {
          stopPolling()
          await finalizeRunReport(runId, pollToken, updated.status)
        } else {
          message.info('已发送停止请求，正在取消在途请求')
          if (pollTimer === null && !pollAbort) {
            startPolling(runId, false)
          }
        }
      } else {
        message.info(updated.status === 'stopped' ? '已停止基准测试' : '已发送停止请求')
      }
    } catch (error) {
      const info = extractErrorInfo(error, '停止基准测试失败')
      if (!info.silent) message.error(info.message)
    } finally {
      stopping.value = false
    }
  }

  async function startOrStopTest(): Promise<void> {
    if (running.value && currentRun.value) {
      if (stoppingState.value) return
      await stopRunById(currentRun.value.id)
      return
    }
    if (starting.value) return

    const candidate: BenchmarkConfig = { ...formModel }
    const error = validateBenchmarkConfig(candidate, selectedModel.value)
    formError.value = error
    if (error) {
      message.error(error)
      return
    }

    starting.value = true
    try {
      const payload = buildCreateRunPayload(candidate)
      const created = await createRun(payload, { idempotencyKey: generateIdempotencyKey() })
      writePersistedConfig(candidate)
      stopPolling()
      currentRun.value = created
      rawIntervals.value = created.timeline ?? []
      reportDefinitions.value = []
      reportIncomplete.value = false
      reportIncompleteReason.value = null
      selectedStage.value = null
      restoredFeedback.value = false
      formError.value = ''
      configCollapsed.value = true
      scrollContentToTop()

      if (isActiveStatus(created.status)) {
        startPolling(created.id, false)
      } else {
        await finalizeRunReport(created.id, pollToken, created.status)
      }
    } catch (err) {
      const info = extractErrorInfo(err, '启动基准测试失败')
      if (info.code === 'VALIDATION_ERROR' || info.code === 'CONFLICT') {
        formError.value = info.message
      }
      if (info.code === 'CONFLICT') {
        notifyHistory()
      }
      if (!info.silent) message.error(info.message)
    } finally {
      starting.value = false
    }
  }

  function restoreRunConfig(run: BenchmarkRunData): void {
    if (running.value) return
    stopPolling()
    const restored = runToFormConfig(run)
    const modelExists = models.value.some((item) => item.route_id === restored.modelId)
    const nextModelId = modelExists ? restored.modelId : pickDefaultModelId(models.value, null)

    currentRun.value = null
    rawIntervals.value = []
    reportDefinitions.value = []
    reportIncomplete.value = false
    reportIncompleteReason.value = null
    selectedStage.value = null
    formError.value = ''
    restoredFeedback.value = true
    setValues({ ...restored, modelId: nextModelId })
    configCollapsed.value = false
    activeTab.value = 'test'
    scrollContentToTop()

    if (modelExists) {
      message.success('已恢复配置')
    } else {
      message.warning('原测试模型已下线或不可用，已恢复测试参数，请确认目标模型')
    }
  }

  async function deleteHistoryRun(row: BenchmarkHistoryRow): Promise<void> {
    if (!isTerminalStatus(row.status)) {
      message.warning('请先停止再删除')
      return
    }
    try {
      await useConfirm({
        title: '删除测试记录',
        content: `确定删除「${row.model}」的基准测试记录吗？删除后不可恢复。`,
        confirmText: '删除',
        cancelText: '取消',
      })
      await deleteRun(row.id)
      if (currentRun.value?.id === row.id) {
        stopPolling()
        currentRun.value = null
        rawIntervals.value = []
        reportDefinitions.value = []
        reportIncomplete.value = false
        reportIncompleteReason.value = null
        configCollapsed.value = false
      }
      message.success('已删除测试记录')
    } catch (error) {
      const info = extractErrorInfo(error, '删除测试记录失败')
      if (!info.silent) message.error(info.message)
    }
  }

  function resetConfig(): void {
    if (running.value || starting.value) return
    const defaultModelId = pickDefaultModelId(models.value, formModel.modelId)
    const nextConfig: BenchmarkConfig = { ...DEFAULT_BENCHMARK_CONFIG, modelId: defaultModelId }
    setValues(nextConfig)
    advancedOpen.value = false
    formError.value = ''
    restoredFeedback.value = false
    writePersistedConfig(nextConfig)
  }

  function createNewTest(): void {
    if (running.value) return
    stopPolling()
    const defaultModelId = pickDefaultModelId(models.value, formModel.modelId)
    currentRun.value = null
    rawIntervals.value = []
    reportDefinitions.value = []
    reportIncomplete.value = false
    reportIncompleteReason.value = null
    selectedStage.value = null
    formError.value = ''
    restoredFeedback.value = false
    setValues({ ...DEFAULT_BENCHMARK_CONFIG, modelId: defaultModelId })
    advancedOpen.value = false
    configCollapsed.value = false
    activeTab.value = 'test'
    scrollContentToTop()
  }

  async function handleRerunOrStop(): Promise<void> {
    if (!currentRun.value) return
    if (running.value) {
      if (stoppingState.value) return
      await stopRunById(currentRun.value.id)
      return
    }
    restoreRunConfig(currentRun.value)
  }

  function toggleConfigCollapsed(): void {
    if (!hasRun.value) return
    configCollapsed.value = !configCollapsed.value
  }

  function setTableView(view: BenchmarkTableView): void {
    tableView.value = view
  }

  async function downloadReportByRunId(runId: BenchmarkRunId): Promise<void> {
    if (downloading.value) return
    downloading.value = true
    try {
      const report = await fetchRunReport(runId, { silentError: true })
      triggerReportDownload(report, themeConfig.value.primary)
      message.success('基准测试报告已下载')
    } catch (error) {
      const info = extractErrorInfo(error, '报告生成失败，请重试')
      if (!info.silent) message.error(info.message)
    } finally {
      downloading.value = false
    }
  }

  async function downloadCurrentReport(): Promise<void> {
    if (!currentRun.value || running.value) return
    await downloadReportByRunId(currentRun.value.id)
  }

  onMounted(async () => {
    initAbort = new AbortController()
    const signal = initAbort.signal
    await refreshModels(signal)
    if (signal.aborted || hasRun.value) return
    // 若后端存在未结束的 run（刷新页面或他人发起），自动挂载并恢复 2 秒轮询
    try {
      const latest = await fetchLatestRun(signal)
      if (signal.aborted || hasRun.value) return
      if (latest && isActiveStatus(latest.status)) {
        await openRun(latest.id, activeTab.value === 'test')
      }
    } catch {
      // 探测运行中任务失败静默忽略，不影响准备态正常使用
    }
  })

  onBeforeUnmount(() => {
    stopPolling()
    initAbort?.abort()
    initAbort = null
    unsubscribeHistory()
  })

  return {
    // 容器与短名组件
    LmTableGroup,
    ConfigForm,
    HistoryTable,
    HistoryPage,
    HistoryRefresh,
    HistoryColumn,
    StagePerfTable,
    StageUsageTable,
    // 图标导出
    icons: {
      ArrowUndoOutline,
      InformationCircleOutline,
      PlayOutline,
      StopOutline,
    },
    // 状态与选项
    activeTab,
    models,
    modelsLoading,
    modelsError,
    selectedModel,
    currentRun,
    hasRun,
    running,
    starting,
    stopping: stoppingState,
    loadingRun,
    configCollapsed,
    progress,
    status,
    reportTime,
    reportDefinitions,
    reportIncomplete,
    reportIncompleteReason,
    tableView,
    advancedOpen,
    formError,
    restoredFeedback,
    downloading,
    startButtonDisabled,
    formModel,
    configSnapshot,
    planPreview,
    observedRows,
    activeStageIndex,
    // 交互方法
    refreshModels,
    startOrStopTest,
    openRun,
    ensureDefinitionsLoaded,
    stopRunById,
    deleteHistoryRun,
    resetConfig,
    createNewTest,
    restoreRunConfig,
    handleRerunOrStop,
    toggleConfigCollapsed,
    selectStage,
    setTableView,
    downloadReportByRunId,
    downloadCurrentReport,
  }
}
