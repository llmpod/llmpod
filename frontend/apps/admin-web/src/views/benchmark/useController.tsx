import { computed, h, onBeforeUnmount, ref, watch, type ComputedRef } from 'vue'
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
  FormCustom,
  FormGroup,
  FormInputNumber,
  FormSelect,
  FormSwitch,
  message,
  useForm,
  useOperate,
  useTable,
  useTheme,
  type FormRenderContext,
  type FormSchema,
  type UseFormReturn,
} from '@repo/hooks'
import { triggerReportDownload } from './reportExport'
import {
  BENCHMARK_STORAGE_KEY,
  buildConfigPlanPreview,
  CONTEXT_PRESETS,
  DEFAULT_BENCHMARK_CONFIG,
  EFFORT_OPTIONS,
  formatCompactToken,
  formatNumber,
  formatTimeRange,
  HISTORY_MODE_FILTER_OPTIONS,
  makeBenchmarkRows,
  MODE_TAG_MAP,
  MODEL_OPTIONS,
  MODEL_PROFILES,
  normalizeSavedConfig,
  OUTPUT_PRESETS,
  PREFIX_MODE_OPTIONS,
  useStore,
  validateBenchmarkConfig,
  type BenchmarkConfig,
  type BenchmarkHistoryRecord,
  type BenchmarkHistoryRow,
  type BenchmarkMode,
  type BenchmarkStageRow,
  type BenchmarkStatus,
  type BenchmarkTab,
  type BenchmarkTableView,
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

function successRateToneClass(rate: number): string {
  if (rate >= 99) return 'text-success-text'
  if (rate >= 95) return 'text-warning-text'
  return 'text-error-text'
}

export function useController() {
  const route = useRoute()
  const router = useRouter()
  const { themeConfig } = useTheme()
  const { historyRecords, requestHistory, prependHistory, subscribe } = useStore()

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

  // === 核心运行与视图状态 ===
  const hasRun = ref(false)
  const running = ref(false)
  const configCollapsed = ref(false)
  const progress = ref(0)
  const status = ref<BenchmarkStatus>('待开始')
  const reportTime = ref('')
  const selectedStage = ref<number | null>(null)
  const tableView = ref<BenchmarkTableView>('performance')
  const advancedOpen = ref(false)
  const formError = ref('')
  const restoredFeedback = ref(false)
  const downloading = ref(false)
  const appliedConfig = ref<BenchmarkConfig>({ ...DEFAULT_BENCHMARK_CONFIG })

  let runTimer: ReturnType<typeof setInterval> | null = null

  function clearRunTimer(): void {
    if (runTimer !== null) {
      clearInterval(runTimer)
      runTimer = null
    }
  }

  // === 左侧测试配置表单(useForm 驱动，克制紧凑) ===
  const initialConfig = readPersistedConfig()
  const isLocked = computed(() => running.value)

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
              disabled: running.value,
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
        const modelProfile = MODEL_PROFILES[model.model]

        return [
          FormSelect('模型', 'model', MODEL_OPTIONS, {
            disabled: isLocked,
            attrs: { clearable: false },
            slots: {
              label: () =>
                h('div', { class: 'flex w-full items-center justify-between gap-[.6rem]' }, [
                  h('span', { class: 'text-default' }, '模型'),
                  h('span', { class: 'text-xs text-secondary' }, modelProfile?.source ?? '当前网关'),
                ]),
            },
          }),
          // 三段式分段控件(克制无多余装饰图标)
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
                      disabled: running.value,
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
  const planPreview = computed(() => buildConfigPlanPreview(formModel))

  watch(
    () => formModel.mode,
    (mode) => {
      if (mode !== 'agent') advancedOpen.value = false
    },
  )

  watch(
    configSnapshot,
    (next) => {
      const error = validateBenchmarkConfig(next)
      if (!error) {
        formError.value = ''
        writePersistedConfig(next)
      }
    },
    { deep: true },
  )

  // === 报告派生计算 ===
  const allRows = computed<BenchmarkStageRow[]>(() =>
    hasRun.value ? makeBenchmarkRows(appliedConfig.value) : [],
  )

  const observedRows = computed<BenchmarkStageRow[]>(() => {
    if (!hasRun.value) return []
    const count = Math.floor((allRows.value.length * progress.value) / 100)
    return allRows.value.slice(0, count)
  })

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
    const isAgent = appliedConfig.value.mode === 'agent'
    const label = `${isAgent ? `第 ${row.round} 轮 · ` : ''}${formatTimeRange(row)}`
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
      title: () => (appliedConfig.value.mode === 'agent' ? '轮次 / 时间段' : '时间段'),
      key: 'timeRange',
      minWidth: 140,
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
          `${formatNumber(row.success, 1)}%`,
        ),
    },
  ]

  const usageColumns: DataTableColumns<BenchmarkStageRow> = [
    {
      title: () => (appliedConfig.value.mode === 'agent' ? '轮次 / 时间段' : '时间段'),
      key: 'timeRange',
      minWidth: 140,
      render: renderStageButton,
    },
    {
      title: '请求次数',
      key: 'requests',
      align: 'right',
      width: 96,
      render: (row) => formatNumber(row.requests),
    },
    {
      title: '成功',
      key: 'succeeded',
      align: 'right',
      width: 86,
      render: (row) => h('span', { class: 'text-success-text' }, formatNumber(row.succeeded)),
    },
    {
      title: '失败',
      key: 'failed',
      align: 'right',
      width: 86,
      render: (row) =>
        h(
          'span',
          { class: row.failed > 0 ? 'font-medium text-error-text' : 'text-secondary' },
          formatNumber(row.failed),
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
    rowKey: 'index',
    immediate: false,
    config: {
      pagination: false,
      card: { enabled: false },
      tableProps: {
        ...stageTableCommonProps,
        scrollX: 880,
      },
    },
  })

  const { LmTable: StageUsageTable, setData: setUsageTableData } = useTable<BenchmarkStageRow>({
    request: async () => ({ data: [], total: 0 }),
    columns: usageColumns,
    rowKey: 'index',
    immediate: false,
    config: {
      pagination: false,
      card: { enabled: false },
      tableProps: {
        ...stageTableCommonProps,
        scrollX: 780,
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

  // === 测试记录表 ===
  const historyActions: LmSelectAction<BenchmarkHistoryRow>[] = [
    {
      title: '查看',
      disabled: () => running.value,
      onClick: (row) => restoreRecord(row.record, false),
    },
    {
      title: '下载',
      disabled: () => running.value || downloading.value,
      onClick: (row) => downloadReport(row.record),
    },
    {
      title: '重测',
      disabled: () => running.value,
      onClick: (row) => restoreRecord(row.record, true),
    },
  ]

  const {
    LmTable: HistoryTable,
    LmPage: HistoryPage,
    LmRefresh: HistoryRefresh,
    LmColumn: HistoryColumn,
    LmSearch: HistorySearch,
    param: historyParam,
    hasActiveQuery: historyHasActiveQuery,
    refresh: refreshHistory,
    search: searchHistory,
    reset: resetHistory,
  } = useTable<BenchmarkHistoryRow, HistoryQueryParams>({
    request: requestHistory,
    param: { mode: '', keyword: '' },
    rowKey: 'id',
    config: {
      pagination: { pageSize: 10 },
      columnSetting: { storageKey: 'llmpod:admin:benchmark-history' },
      tableProps: {
        flexHeight: false,
        scrollX: 1080,
        class: 'tabular-nums',
      },
    },
    columns: [
      {
        title: '模型',
        key: 'model',
        minWidth: 155,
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
        width: 118,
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
      { title: '配置并发', key: 'concurrencyText', width: 78, align: 'right' },
      { title: '实际时长', key: 'durationText', width: 76, align: 'right' },
      { title: '总请求数', key: 'requestsText', width: 76, align: 'right' },
      {
        title: '成功率',
        key: 'successRateText',
        width: 74,
        align: 'right',
        render: (row) => {
          const parsed = Number.parseFloat(row.successRateText)
          const tone = Number.isFinite(parsed) ? successRateToneClass(parsed) : 'text-secondary'
          return h('span', { class: ['font-medium', tone] }, row.successRateText)
        },
      },
      {
        title: '输出吞吐 (tok/s)',
        key: 'throughputText',
        width: 128,
        align: 'right',
        render: (row) => h('span', { class: 'font-semibold text-strong' }, row.throughputText),
      },
      { title: '首 Token P95', key: 'ttft95Text', width: 104, align: 'right' },
      {
        title: '状态',
        key: 'status',
        width: 72,
        render: (row) =>
          h(
            NTag,
            {
              size: 'small',
              bordered: false,
              type: row.status === '已停止' ? 'warning' : 'success',
            },
            { default: () => row.status },
          ),
      },
      {
        title: '结束时间',
        key: 'time',
        width: 94,
        render: (row) => h('span', { class: 'text-secondary tabular-nums' }, row.time),
      },
      useOperate<BenchmarkHistoryRow>(historyActions, { width: 126 }),
    ],
  })

  function onHistoryModeChange(value: '' | BenchmarkMode | null): void {
    historyParam.mode = value ?? ''
    void searchHistory()
  }

  const unsubscribeHistory = subscribe(() => {
    void refreshHistory()
  })

  // === 核心交互动作 ===
  function finishRun(stopped: boolean): void {
    clearRunTimer()
    running.value = false
    const finalStatus: Exclude<BenchmarkStatus, '待开始'> = stopped ? '已停止' : '已完成'
    status.value = finalStatus
    reportTime.value = new Date().toLocaleString('zh-CN', { hour12: false })
    if (!stopped) progress.value = 100

    prependHistory({
      config: { ...appliedConfig.value },
      progress: progress.value,
      status: finalStatus,
      time: reportTime.value,
    })

    if (stopped) message.info('已停止基准测试')
    else message.success('基准测试已完成')
  }

  function startOrStopTest(): void {
    if (running.value) {
      finishRun(true)
      return
    }
    const candidate: BenchmarkConfig = { ...formModel }
    const error = validateBenchmarkConfig(candidate)
    formError.value = error
    if (error) {
      message.error(error)
      return
    }
    hasRun.value = true
    appliedConfig.value = candidate
    running.value = true
    progress.value = 0
    status.value = '待开始'
    selectedStage.value = null
    reportTime.value = ''
    restoredFeedback.value = false
    configCollapsed.value = true
    writePersistedConfig(candidate)
    scrollContentToTop()

    clearRunTimer()
    runTimer = setInterval(() => {
      progress.value = Math.min(100, progress.value + 5)
      if (progress.value >= 100) {
        finishRun(false)
      }
    }, 220)
  }

  function restoreRecord(record: BenchmarkHistoryRecord, rerun: boolean): void {
    if (running.value) return
    hasRun.value = !rerun
    appliedConfig.value = { ...record.config }
    status.value = rerun ? '待开始' : record.status
    progress.value = rerun ? 0 : record.progress
    selectedStage.value = null
    reportTime.value = rerun ? '' : record.time || new Date().toLocaleString('zh-CN', { hour12: false })
    formError.value = ''
    restoredFeedback.value = rerun
    setValues({ ...record.config })
    configCollapsed.value = !rerun
    activeTab.value = 'test'
    scrollContentToTop()
    if (rerun) message.success('已恢复配置')
  }

  function previewExample(): void {
    if (running.value) return
    const candidate: BenchmarkConfig = { ...formModel }
    const error = validateBenchmarkConfig(candidate)
    formError.value = error
    if (error) {
      message.error(error)
      return
    }
    restoreRecord(
      {
        id: 'bench-preview',
        config: candidate,
        progress: 100,
        status: '已完成',
        time: new Date().toLocaleString('zh-CN', { hour12: false }),
      },
      false,
    )
  }

  function resetConfig(): void {
    if (running.value) return
    setValues({ ...DEFAULT_BENCHMARK_CONFIG })
    advancedOpen.value = false
    formError.value = ''
    restoredFeedback.value = false
    writePersistedConfig(DEFAULT_BENCHMARK_CONFIG)
  }

  function createNewTest(): void {
    if (running.value) return
    hasRun.value = false
    status.value = '待开始'
    progress.value = 0
    selectedStage.value = null
    reportTime.value = ''
    formError.value = ''
    restoredFeedback.value = false
    setValues({ ...DEFAULT_BENCHMARK_CONFIG })
    advancedOpen.value = false
    configCollapsed.value = false
    activeTab.value = 'test'
    scrollContentToTop()
  }

  function handleRerunOrStop(): void {
    if (running.value) {
      finishRun(true)
      return
    }
    restoreRecord(
      {
        id: 'bench-rerun',
        config: { ...appliedConfig.value },
        progress: progress.value,
        status: status.value === '已停止' ? '已停止' : '已完成',
        time: reportTime.value,
      },
      true,
    )
  }

  function toggleConfigCollapsed(): void {
    if (!hasRun.value) return
    configCollapsed.value = !configCollapsed.value
  }

  function setTableView(view: BenchmarkTableView): void {
    tableView.value = view
  }

  function downloadReport(record: BenchmarkHistoryRecord): void {
    if (running.value || downloading.value) return
    downloading.value = true
    try {
      triggerReportDownload(record, themeConfig.value.primary)
      message.success('基准测试报告已下载')
    } catch {
      message.error('报告生成失败，请重试')
    } finally {
      downloading.value = false
    }
  }

  function downloadCurrentReport(): void {
    if (running.value || !hasRun.value) return
    downloadReport({
      id: 'bench-current',
      config: { ...appliedConfig.value },
      progress: progress.value,
      status: status.value === '已停止' ? '已停止' : '已完成',
      time: reportTime.value || new Date().toLocaleString('zh-CN', { hour12: false }),
    })
  }

  onBeforeUnmount(() => {
    clearRunTimer()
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
    HistorySearch,
    StagePerfTable,
    StageUsageTable,
    // 图标导出(供 index.vue 渲染层零多余 import)
    icons: {
      ArrowUndoOutline,
      InformationCircleOutline,
      PlayOutline,
      StopOutline,
    },
    // 状态与选项
    activeTab,
    hasRun,
    running,
    configCollapsed,
    progress,
    status,
    reportTime,
    tableView,
    advancedOpen,
    formError,
    restoredFeedback,
    downloading,
    formModel,
    configSnapshot,
    appliedConfig,
    planPreview,
    allRows,
    observedRows,
    activeStageIndex,
    historyRecords,
    historyParam,
    historyHasActiveQuery,
    historyModeFilterOptions: HISTORY_MODE_FILTER_OPTIONS,
    // 交互方法
    startOrStopTest,
    previewExample,
    resetConfig,
    createNewTest,
    restoreRecord,
    handleRerunOrStop,
    toggleConfigCollapsed,
    selectStage,
    setTableView,
    onHistoryModeChange,
    resetHistory,
    downloadReport,
    downloadCurrentReport,
  }
}
