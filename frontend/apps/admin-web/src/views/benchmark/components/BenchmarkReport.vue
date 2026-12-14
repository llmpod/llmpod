<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { SelectOption } from 'naive-ui'
import {
  AlertCircleOutline,
  CheckmarkCircleOutline,
  ChevronBackOutline,
  ChevronForwardOutline,
  DownloadOutline,
  InformationCircleOutline,
  PulseOutline,
  RefreshOutline,
  SpeedometerOutline,
  StopCircleOutline,
  TimeOutline,
  TimerOutline,
} from '@vicons/ionicons5'
import {
  BENCHMARK_PERCENTILES,
  buildDetailSnapshot,
  failureKindLabel,
  formatCompactToken,
  formatDuration,
  formatNumber,
  formatPercent,
  formatStageName,
  formatStageRangeLabel,
  liveMetricsMode,
  MODE_NAMES,
  MODE_TAG_MAP,
  RUN_STATUS_MAP,
  runErrorKindLabel,
  type BenchmarkDefinitionItem,
  type BenchmarkRunData,
  type BenchmarkStageRow,
  type BenchmarkTableView,
} from '../useStore'
import BenchmarkBoundEndpoints from './BenchmarkBoundEndpoints.vue'
import BenchmarkChart, { type BenchmarkChartSeries } from './BenchmarkChart.vue'
import BenchmarkStagePerfTable from './BenchmarkStagePerfTable.vue'
import BenchmarkStageUsageTable from './BenchmarkStageUsageTable.vue'

const props = withDefaults(
  defineProps<{
    run: BenchmarkRunData
    running: boolean
    stopping: boolean
    configCollapsed: boolean
    panelTransitioning?: boolean
    progress: number
    reportTime: string
    observedRows: readonly BenchmarkStageRow[]
    selectedIndex: number
    tableView: BenchmarkTableView
    downloading: boolean
    definitions: readonly BenchmarkDefinitionItem[]
    incomplete: boolean
    incompleteReason: string | null
  }>(),
  {
    panelTransitioning: false,
  },
)

const emit = defineEmits<{
  'select-stage': [index: number]
  'update:table-view': [view: BenchmarkTableView]
  'toggle-config': []
  'expand-details': []
  download: []
  rerun: []
}>()

const detailsOpen = ref(false)
const stageTableWrapRef = ref<HTMLElement | null>(null)
const tableLockWidth = ref<number | null>(null)
// 网格列数断点在面板平滑过渡完成后再统一切换，避免动画首帧页面高度骤变抖动
const gridCollapsed = ref(props.configCollapsed)

watch(
  () => props.panelTransitioning,
  (active) => {
    if (active) {
      const width = stageTableWrapRef.value?.clientWidth ?? 0
      tableLockWidth.value = width > 0 ? width : null
    } else {
      tableLockWidth.value = null
      gridCollapsed.value = props.configCollapsed
    }
  },
  { flush: 'sync' },
)

watch(
  () => props.configCollapsed,
  (collapsed) => {
    if (!props.panelTransitioning) {
      gridCollapsed.value = collapsed
    }
  },
)

const tableLockStyle = computed(() =>
  tableLockWidth.value != null ? { width: `${tableLockWidth.value}px` } : undefined,
)

watch(
  () => props.run.id,
  () => {
    detailsOpen.value = false
  },
)

function toggleDetails(): void {
  detailsOpen.value = !detailsOpen.value
  if (detailsOpen.value) {
    emit('expand-details')
  }
}

const summary = computed(() => props.run.summary)
const liveMode = computed(() => liveMetricsMode(props.run))
const liveSummary = computed(() => liveMode.value === 'stream')
const outputTokens = computed(() =>
  liveSummary.value ? summary.value?.live_output_tokens : summary.value?.output_tokens,
)
const throughput = computed(() => {
  if (!liveSummary.value) return summary.value?.output_throughput
  const seconds = summary.value?.elapsed_seconds
  return seconds && seconds > 0 && outputTokens.value != null ? outputTokens.value / seconds : null
})
const ttftP95 = computed(() => {
  if (!props.run.config.stream) return null
  return liveSummary.value ? summary.value?.live_ttft_ms?.p95 : summary.value?.ttft_ms?.p95
})
const modeLabel = computed(() => MODE_NAMES[props.run.mode] ?? props.run.mode)
const modeTag = computed(() => MODE_TAG_MAP[props.run.mode])
const selectedRow = computed(() => props.observedRows[props.selectedIndex])

const statusMeta = computed(
  () => RUN_STATUS_MAP[props.run.status] ?? { label: props.run.status, type: 'default' as const },
)

const statusText = computed(() =>
  props.run.status === 'running' ? `测试中 ${props.progress}%` : statusMeta.value.label,
)

const configMetaItems = computed<ReadonlyArray<{ label: string; value: string }>>(() => {
  const cfg = props.run.config
  const items: Array<{ label: string; value: string }> = [
    {
      label: '输入 / 输出',
      value: `${formatCompactToken(cfg.input_tokens)} / ${formatCompactToken(cfg.max_output_tokens)} Token`,
    },
    {
      label: '输出方式',
      value: cfg.stream ? '流式' : '非流式',
    },
  ]
  if (props.run.mode === 'ramp' && cfg.ramp) {
    items.push({
      label: '并发阶梯',
      value: `${cfg.ramp.start} → ${cfg.ramp.max}`,
    })
  } else if (props.run.mode === 'fixed' && cfg.fixed) {
    items.push({
      label: '固定并发',
      value: `${cfg.fixed.concurrency} 个`,
    })
  } else if (props.run.mode === 'agent' && cfg.agent) {
    items.push({
      label: '会话规模',
      value: `${cfg.agent.sessions} 会话 × ${cfg.agent.turns} 轮`,
    })
  }
  return items
})

const hasReportTime = computed(() => Boolean(props.reportTime && props.reportTime !== '—'))

const reportTimeLabel = computed(() => {
  if (props.run.finished_at) return '完成时间'
  if (props.run.started_at) return '开始时间'
  return '创建时间'
})

const successRatePercent = computed(() =>
  summary.value?.success_rate != null ? summary.value.success_rate * 100 : null,
)

const successRateClass = computed(() => {
  if (successRatePercent.value == null) return 'text-secondary'
  if (successRatePercent.value >= 99) return 'text-success-text'
  if (successRatePercent.value >= 95) return 'text-warning-text'
  return 'text-error-text'
})

const inputUsageIncomplete = computed(() => {
  const s = summary.value
  return Boolean(s && s.succeeded > 0 && s.input_tokens_known < s.succeeded)
})

const outputUsageIncomplete = computed(() => {
  const s = summary.value
  return Boolean(s && s.succeeded > 0 && s.output_tokens_known < s.succeeded)
})

const showIncompleteAlert = computed(
  () => props.incomplete || props.run.status === 'failed',
)

const incompleteAlertMessage = computed(
  () =>
    props.incompleteReason ||
    props.run.error_message ||
    '执行过程中断，最后一次落库之后的增量数据可能缺失。',
)

const failures = computed(() => summary.value?.failures ?? [])

const hasGatewayFailureHint = computed(() =>
  failures.value.some(
    (item) =>
      item.last_detail?.includes('upstream_timeout') ||
      item.last_detail?.includes('no_available_endpoint'),
  ),
)

const landing = computed(() => summary.value?.landing ?? null)

const hasLandingData = computed(() => {
  const value = landing.value
  return Boolean(
    value &&
      (value.by_endpoint.length > 0 || value.failover_requests > 0 || value.unmatched_requests > 0),
  )
})

const stageOptions = computed<SelectOption[]>(() =>
  props.observedRows.map((row, idx) => ({
    label: formatStageRangeLabel(props.run.mode, row),
    value: idx,
  })),
)

const showStagePills = computed(
  () => props.observedRows.length > 1 && props.observedRows.length <= 10,
)

const waitingHeading = computed(() => {
  switch (props.run.status) {
    case 'queued':
      return '正在排队等待执行器领取'
    case 'running':
      return '正在采集测试数据'
    case 'stopping':
      return '正在停止并取消在途请求'
    case 'failed':
      return '执行器异常中断'
    case 'stopped':
      return '测试已停止'
    default:
      return '暂无时间窗口数据'
  }
})

const waitingNote = computed(() => {
  if (props.run.status === 'queued') return '任务已创建，执行器领取后将自动开始发压并刷新指标。'
  if (props.run.status === 'running') return '首个时间窗口落库后，将展示性能指标与趋势曲线。'
  if (props.run.status === 'stopping') return '等待在途请求收尾，完成后将定稿测试报告。'
  if (props.run.status === 'failed') return incompleteAlertMessage.value
  return '尚未产出完整时间窗口，可点击「再次测试」重新配置并运行。'
})

const detailSnapshot = computed(() => buildDetailSnapshot(props.run, props.observedRows))

const latencySeries: readonly BenchmarkChartSeries[] = [
  { key: 'ttft50', label: 'P50', colorToken: 'blue' },
  { key: 'ttft90', label: 'P90', colorToken: 'teal', dash: '5 3' },
  { key: 'ttft95', label: 'P95', colorToken: 'primary' },
  { key: 'ttft99', label: 'P99', colorToken: 'warning', dash: '3 3' },
]

const speedSeries: readonly BenchmarkChartSeries[] = [
  { key: 'speed', label: '平均生成速度', colorToken: 'blue' },
]

const throughputSeries: readonly BenchmarkChartSeries[] = [
  { key: 'tps', label: '输出吞吐量', colorToken: 'primary' },
]

const concurrencySeries: readonly BenchmarkChartSeries[] = [
  { key: 'concurrency', label: '对话并发峰值', colorToken: 'teal' },
]

const latencyLegendStyles: Record<50 | 90 | 95 | 99, { color: string; style: string }> = {
  50: { color: 'var(--c-accent-blue)', style: 'solid' },
  90: { color: 'var(--c-accent-teal)', style: 'dashed' },
  95: { color: 'var(--c-primary-text)', style: 'solid' },
  99: { color: 'rgb(var(--n-warning-color))', style: 'dotted' },
}

const latencyEmptyText = computed(() =>
  props.run.config.stream ? '暂无首 Token 延迟样本' : '非流式输出不采集首 Token 延迟',
)

const speedEmptyText = computed(() =>
  !props.run.config.stream
    ? '非流式输出不采集生成速度'
    : '输出不足两个 Token 或暂无有效样本',
)

const collectionStatusLabel = computed(() => {
  if (props.run.status === 'queued') return '排队中 · 等待首窗数据'
  if (props.run.status === 'running') return '采集中 · 每 2 秒更新'
  if (props.run.status === 'stopping') return '停止中 · 等待在途收尾'
  if (props.run.status === 'completed') return '采集完成'
  if (props.run.status === 'stopped') return '已停止采集'
  if (props.run.status === 'failed') return '采集异常中断'
  return ''
})

function resolveMetricDefinition(keyword: string, fallback: string): string {
  const matched = props.definitions.find((item) => item.name.includes(keyword))
  return matched?.definition || fallback
}

const chartDefinitions = computed(() => ({
  ttft: liveMode.value === 'stream'
    ? resolveMetricDefinition('实时首 Token', '按首个有效内容到达的时段统计延迟，每个请求只记录一次，含在途请求。')
    : resolveMetricDefinition(
        '首 Token',
        '从发出请求到收到首个流式片段的耗时（TTFT），按分位统计 P50/P90/P95/P99，单位 ms。',
      ),
  tps: liveMode.value
    ? '本时段收到的估算输出 Token 数除以实际时长，包含最终失败或取消的请求已收到的内容。'
    : resolveMetricDefinition(
        '输出吞吐',
        '时间窗口内成功请求的输出 Token 合计除以统计时长，反映系统总输出速率（tok/s）。',
      ),
  speed: liveMode.value === 'stream'
    ? resolveMetricDefinition(
        '实时平均生成速度',
        '从首个内容到最新内容估算每个请求的生成速度。本时段内每个有内容到达的请求只取最后一次有效估算，再求平均。',
      )
    : resolveMetricDefinition(
        '生成速度',
        '单条流式请求在首 Token 之后每秒生成的平均 Token 数（输出至少 2 Token 时统计，单位 tok/s）。',
      ),
  concurrency: resolveMetricDefinition(
    '并发',
    '该时间窗口内同时处于进行中的对话/请求数量峰值（单位：个会话）。',
  ),
}))

function stepStage(delta: -1 | 1): void {
  const target = props.selectedIndex + delta
  if (target < 0 || target >= props.observedRows.length) return
  emit('select-stage', target)
}
</script>

<template>
  <div class="flex flex-1 flex-col gap-[1.4rem]">
    <!-- 顶部栏 -->
    <header class="overflow-hidden rounded-[1rem] border border-line-strong bg-fill-1">
      <div class="flex flex-wrap items-center justify-between gap-[1.2rem] px-[2rem] py-[1.6rem]">
        <div class="flex min-w-0 flex-wrap items-center gap-[1rem]">
          <n-button
            quaternary
            size="small"
            class="!hidden lg:!inline-flex"
            :aria-expanded="!configCollapsed"
            :aria-label="configCollapsed ? '展开配置' : '收起配置'"
            @click="emit('toggle-config')"
          >
            <template #icon>
              <n-icon :size="15">
                <ChevronForwardOutline v-if="configCollapsed" />
                <ChevronBackOutline v-else />
              </n-icon>
            </template>
            {{ configCollapsed ? '展开配置' : '收起配置' }}
          </n-button>

          <span class="hidden h-[1.6rem] w-[.1rem] bg-line-strong lg:inline-block" />

          <h2 class="m-0 min-w-0 break-words text-[2rem] font-semibold leading-tight tracking-tight text-strong">
            {{ run.model_snapshot.name }}
          </h2>

          <div class="flex flex-wrap items-center gap-[.6rem]">
            <n-tag size="small" :bordered="false" :type="modeTag.type" :color="modeTag.color">
              {{ modeLabel }}
            </n-tag>

            <n-tag :type="statusMeta.type" size="small" :bordered="false">
              <template #icon>
                <n-icon v-if="run.status === 'completed'" :size="13">
                  <CheckmarkCircleOutline />
                </n-icon>
                <n-icon v-else-if="run.status === 'failed' || run.status === 'stopped' || run.status === 'stopping'" :size="13">
                  <AlertCircleOutline />
                </n-icon>
                <span v-else class="inline-block h-[.6rem] w-[.6rem] rounded-full bg-info" />
              </template>
              {{ statusText }}
            </n-tag>
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-[.8rem]">
          <n-button
            v-if="!running"
            size="small"
            :loading="downloading"
            @click="emit('download')"
          >
            <template #icon>
              <n-icon :size="15"><DownloadOutline /></n-icon>
            </template>
            下载报告
          </n-button>
          <n-button
            :type="running ? 'error' : 'primary'"
            size="small"
            :loading="stopping"
            :disabled="stopping"
            @click="emit('rerun')"
          >
            <template #icon>
              <n-icon :size="15">
                <StopCircleOutline v-if="running" />
                <RefreshOutline v-else />
              </n-icon>
            </template>
            {{ stopping ? '停止中…' : running ? '停止测试' : '再次测试' }}
          </n-button>
        </div>
      </div>

      <!-- 本次运行参数与时间摘要（独立行展示，不挤压顶部标题与操作栏） -->
      <div
        class="flex flex-wrap items-center justify-between gap-x-[2rem] gap-y-[.6rem] border-t border-line bg-fill-2 px-[2rem] py-[1rem] text-xs tabular-nums"
      >
        <dl class="m-0 flex flex-wrap items-center gap-x-[2rem] gap-y-[.5rem]">
          <div
            v-for="item in configMetaItems"
            :key="item.label"
            class="inline-flex items-baseline gap-[.6rem]"
          >
            <dt class="text-secondary">{{ item.label }}</dt>
            <dd class="m-0 font-medium text-strong">{{ item.value }}</dd>
          </div>
        </dl>

        <div v-if="hasReportTime" class="inline-flex items-baseline gap-[.6rem]">
          <span class="text-secondary">{{ reportTimeLabel }}</span>
          <span class="font-medium text-strong">{{ reportTime }}</span>
        </div>
      </div>

      <n-progress
        v-if="running"
        type="line"
        :percentage="progress"
        :processing="run.status === 'queued' || run.status === 'running'"
        :show-indicator="false"
        :height="3"
        :border-radius="0"
      />
    </header>

    <!-- 异常中断 / 数据不完整 / 客户端发压受限告警 -->
    <n-alert
      v-if="showIncompleteAlert"
      type="error"
      :bordered="false"
      :title="`数据不完整 · ${runErrorKindLabel(run.error_kind)}`"
    >
      {{ incompleteAlertMessage }}
    </n-alert>

    <n-alert
      v-if="summary?.client_limited"
      type="warning"
      :bordered="false"
      title="发压端受限提示"
    >
      发压端事件循环出现过饱和（client_limited），测得性能数据可能受发压客户端瓶颈影响，不能直接归因于模型本身。
    </n-alert>

    <!-- 全程汇总 4 卡: 直接读取后端 summary（不可测值 null 统一显示 '—'） -->
    <section
      class="grid grid-cols-1 gap-[1.2rem] sm:grid-cols-2"
      :class="gridCollapsed ? 'xl:grid-cols-4' : '2xl:grid-cols-4'"
    >
      <div class="flex flex-col justify-between rounded-[1rem] border border-line-strong bg-fill-1 px-[1.8rem] py-[1.6rem]">
        <div class="flex items-center justify-between gap-[.6rem]">
          <span class="text-xs font-medium text-default">全程输出吞吐{{ liveSummary ? '（估算）' : '' }}</span>
          <n-tooltip v-if="!liveSummary && outputUsageIncomplete" trigger="hover">
            <template #trigger>
              <n-tag size="tiny" type="warning" :bordered="false">不完整</n-tag>
            </template>
            仅 {{ formatNumber(summary?.output_tokens_known) }} / {{ formatNumber(summary?.succeeded) }} 条成功请求上报了输出用量
            <template v-if="summary && summary.usage_estimated > 0">
              （含 {{ formatNumber(summary.usage_estimated) }} 条估算）
            </template>
          </n-tooltip>
          <n-icon v-else :size="15" class="text-icon"><SpeedometerOutline /></n-icon>
        </div>
        <div class="mt-[.9rem] flex items-baseline gap-[.5rem] tabular-nums">
          <span class="text-[2.6rem] font-semibold leading-none tracking-tight text-strong">
            {{ formatNumber(throughput, 1) }}
          </span>
          <span v-if="throughput != null" class="text-xs font-medium text-secondary">
            tok/s
          </span>
        </div>
        <div class="mt-[.8rem] text-xs text-secondary tabular-nums">
          <template v-if="liveSummary">已接收约 {{ formatNumber(outputTokens) }} Token</template>
          <template v-else>输出 {{ formatNumber(outputTokens) }} Token · 均 {{ formatNumber(summary?.avg_output_tokens) }}</template>
        </div>
      </div>

      <div class="flex flex-col justify-between rounded-[1rem] border border-line-strong bg-fill-1 px-[1.8rem] py-[1.6rem]">
        <div class="flex items-center justify-between gap-[.6rem]">
          <span class="text-xs font-medium text-default">首 Token 延迟 P95</span>
          <n-icon :size="15" class="text-icon"><TimerOutline /></n-icon>
        </div>
        <div class="mt-[.9rem] flex items-baseline gap-[.5rem] tabular-nums">
          <span class="text-[2.6rem] font-semibold leading-none tracking-tight text-strong">
            {{ formatNumber(ttftP95) }}
          </span>
          <span v-if="ttftP95 != null" class="text-xs font-medium text-secondary">
            ms
          </span>
        </div>
        <div class="mt-[.8rem] text-xs text-secondary tabular-nums">
          平均响应 {{ summary?.mean_total_ms == null ? '—' : `${formatNumber(summary.mean_total_ms)} ms` }}
        </div>
      </div>

      <div class="flex flex-col justify-between rounded-[1rem] border border-line-strong bg-fill-1 px-[1.8rem] py-[1.6rem]">
        <div class="flex items-center justify-between gap-[.6rem]">
          <span class="text-xs font-medium text-default">总请求次数</span>
          <n-icon :size="15" class="text-icon"><PulseOutline /></n-icon>
        </div>
        <div class="mt-[.9rem] flex items-baseline gap-[.5rem] tabular-nums">
          <span class="text-[2.6rem] font-semibold leading-none tracking-tight text-strong">
            {{ summary ? formatNumber(summary.requests) : '—' }}
          </span>
          <span v-if="summary != null" class="text-xs font-medium text-secondary">次</span>
        </div>
        <div class="mt-[.8rem] text-xs text-secondary tabular-nums">
          成功率
          <span class="ml-[.4rem] font-semibold" :class="successRateClass">
            {{ formatPercent(summary?.success_rate) }}
          </span>
          <span v-if="summary && summary.cancelled > 0" class="ml-[.6rem]">
            · 取消 {{ formatNumber(summary.cancelled) }}
          </span>
          <span v-if="summary && summary.inflight > 0" class="ml-[.6rem]">
            · 在途 {{ formatNumber(summary.inflight) }}
          </span>
        </div>
      </div>

      <div class="flex flex-col justify-between rounded-[1rem] border border-line-strong bg-fill-1 px-[1.8rem] py-[1.6rem]">
        <div class="flex items-center justify-between gap-[.6rem]">
          <span class="text-xs font-medium text-default">测试时长</span>
          <n-tooltip v-if="inputUsageIncomplete" trigger="hover">
            <template #trigger>
              <n-tag size="tiny" type="warning" :bordered="false">不完整</n-tag>
            </template>
            仅 {{ formatNumber(summary?.input_tokens_known) }} / {{ formatNumber(summary?.succeeded) }} 条成功请求上报了输入用量
          </n-tooltip>
          <n-icon v-else :size="15" class="text-icon"><TimeOutline /></n-icon>
        </div>
        <div class="mt-[.9rem] text-[2.6rem] font-semibold leading-none tracking-tight text-strong tabular-nums">
          {{ formatDuration(summary?.elapsed_seconds) }}
        </div>
        <div class="mt-[.8rem] text-xs text-secondary tabular-nums">
          输入 {{ formatNumber(summary?.input_tokens) }} Token · 均 {{ formatNumber(summary?.avg_input_tokens) }}
          <template v-if="summary?.cached_token_rate != null">
            · 缓存 {{ formatPercent(summary.cached_token_rate) }}
          </template>
        </div>
      </div>
    </section>

    <!-- 尚未完成首个时段时的等待/提示态 -->
    <section
      v-if="!observedRows.length"
      class="flex flex-1 flex-col items-center justify-center gap-[1.2rem] rounded-[1rem] border border-line-strong bg-fill-1 px-[2.4rem] py-[6rem] text-center"
    >
      <div class="text-lg font-semibold text-strong">
        {{ waitingHeading }}
      </div>
      <div class="max-w-[44rem] text-sm text-default">{{ waitingNote }}</div>
      <div v-if="running" class="w-full max-w-[28rem] pt-[.8rem]">
        <n-progress
          type="line"
          :percentage="progress"
          :processing="true"
          :show-indicator="false"
          :height="5"
          :border-radius="4"
        />
      </div>
    </section>

    <!-- 性能趋势 + 时段明细 -->
    <template v-else>
      <section class="flex flex-col gap-[1.4rem]">
        <!-- 趋势控制条 -->
        <div class="rounded-[1rem] border border-line-strong bg-fill-1 px-[2rem] py-[1.4rem]">
          <div class="flex flex-wrap items-center justify-between gap-[1rem]">
            <div class="flex flex-wrap items-center gap-[.8rem]">
              <span class="text-lg font-semibold text-strong">性能趋势</span>
              <span
                v-if="collectionStatusLabel"
                class="inline-flex items-center gap-[.5rem] rounded-[.45rem] border border-line bg-fill-2 px-[.7rem] py-[.2rem] text-xs text-secondary"
              >
                <i
                  class="inline-block h-[.55rem] w-[.55rem] rounded-full"
                  :class="running ? 'bg-info' : run.status === 'completed' ? 'bg-success' : 'bg-warning'"
                />
                <span>{{ collectionStatusLabel }}</span>
              </span>
            </div>

            <div class="flex items-center gap-[.4rem]">
              <n-button
                quaternary
                size="tiny"
                :disabled="selectedIndex <= 0"
                aria-label="上一时段"
                @click="stepStage(-1)"
              >
                <template #icon>
                  <n-icon :size="14"><ChevronBackOutline /></n-icon>
                </template>
              </n-button>
              <LmSelect
                :value="selectedIndex"
                :options="stageOptions"
                :clearable="false"
                size="small"
                class="!w-[19rem]"
                @update:value="(val: number) => emit('select-stage', val)"
              />
              <n-button
                quaternary
                size="tiny"
                :disabled="selectedIndex >= observedRows.length - 1"
                aria-label="下一时段"
                @click="stepStage(1)"
              >
                <template #icon>
                  <n-icon :size="14"><ChevronForwardOutline /></n-icon>
                </template>
              </n-button>
            </div>
          </div>

          <div v-if="liveMode === 'stream'" class="mt-[1rem] text-xs text-secondary">
            首 Token 延迟按首次收到内容的时段统计。吞吐量和生成速度按已收到的内容估算，含在途请求。成功率按已结束请求计算，最终报告按成功请求统计延迟和速度。
          </div>
          <div v-else-if="liveMode === 'throughput'" class="mt-[1rem] text-xs text-secondary">
            时段吞吐量按已收到的流式内容估算。延迟和生成速度在请求结束后统计。
          </div>
          <div v-else-if="!run.config.stream" class="mt-[1rem] text-xs text-secondary">
            非流式请求在响应结束时统计吞吐量和完整耗时，不采集首 Token 延迟和生成速度。
          </div>
          <div
            v-if="showStagePills"
            class="mt-[1.2rem] flex flex-wrap items-center gap-[.55rem] border-t border-line pt-[1.2rem]"
          >
            <button
              v-for="row in observedRows"
              :key="row.sequence"
              type="button"
              class="bench-stage-tab cursor-pointer rounded-[.5rem] border border-transparent px-[.95rem] py-[.4rem] text-xs tabular-nums transition-colors"
              :class="
                row.index === selectedIndex
                  ? 'bench-stage-tab--active font-semibold'
                  : 'bg-fill-4 text-default hover:text-strong'
              "
              @click="emit('select-stage', row.index)"
            >
              {{ formatStageName(run.mode, row) }}
            </button>
          </div>
        </div>

        <!-- 2×2 图表网格 -->
        <div
          class="grid grid-cols-1 gap-[1.4rem]"
          :class="gridCollapsed ? 'lg:grid-cols-2' : 'xl:grid-cols-2'"
        >
          <!-- 图 1: 首 Token 延迟 -->
          <div class="flex flex-col gap-[1.2rem] rounded-[1rem] border border-line-strong bg-fill-1 p-[2rem]">
            <div class="flex flex-wrap items-center justify-between gap-[1rem]">
              <div class="inline-flex items-center gap-[.6rem]">
                <span class="text-sm font-semibold text-strong">首 Token 延迟</span>
                <span class="text-xs text-secondary">ms</span>
                <n-tooltip trigger="hover" placement="top">
                  <template #trigger>
                    <button
                      type="button"
                      class="bench-info-btn inline-flex h-[2rem] w-[2rem] cursor-help items-center justify-center rounded-[.4rem] border-0 bg-transparent text-icon transition-colors hover:bg-fill-4 hover:text-strong"
                      aria-label="首 Token 延迟统计口径"
                    >
                      <n-icon :size="14"><InformationCircleOutline /></n-icon>
                    </button>
                  </template>
                  <div class="max-w-[26rem] text-xs leading-relaxed">{{ chartDefinitions.ttft }}</div>
                </n-tooltip>
              </div>
              <div class="flex flex-wrap items-center gap-x-[1.4rem] gap-y-[.4rem] tabular-nums">
                <span
                  v-for="pct in BENCHMARK_PERCENTILES"
                  :key="pct"
                  class="inline-flex items-center gap-[.45rem] text-xs"
                >
                  <i
                    class="inline-block w-[1rem]"
                    :style="{
                      borderTop: `.2rem ${latencyLegendStyles[pct].style} ${latencyLegendStyles[pct].color}`,
                    }"
                  />
                  <span class="text-secondary">P{{ pct }}</span>
                  <span class="font-semibold text-strong">
                    {{ formatNumber(selectedRow?.[`ttft${pct}`]) }}
                  </span>
                </span>
              </div>
            </div>
            <BenchmarkChart
              :rows="observedRows"
              :series="latencySeries"
              unit="ms"
              :selected-index="selectedIndex"
              :empty-text="latencyEmptyText"
              :transitioning="panelTransitioning"
              @select="(idx) => emit('select-stage', idx)"
            />
          </div>

          <!-- 图 2: 输出吞吐量 -->
          <div class="flex flex-col gap-[1.2rem] rounded-[1rem] border border-line-strong bg-fill-1 p-[2rem]">
            <div class="flex flex-wrap items-baseline justify-between gap-[1rem]">
              <div class="inline-flex items-center gap-[.6rem]">
                <i class="bench-series-dot--primary inline-block h-[.7rem] w-[.7rem] rounded-full" />
                <span class="text-sm font-semibold text-strong">输出吞吐量</span>
                <n-tooltip trigger="hover" placement="top">
                  <template #trigger>
                    <button
                      type="button"
                      class="bench-info-btn inline-flex h-[2rem] w-[2rem] cursor-help items-center justify-center rounded-[.4rem] border-0 bg-transparent text-icon transition-colors hover:bg-fill-4 hover:text-strong"
                      aria-label="输出吞吐量统计口径"
                    >
                      <n-icon :size="14"><InformationCircleOutline /></n-icon>
                    </button>
                  </template>
                  <div class="max-w-[26rem] text-xs leading-relaxed">{{ chartDefinitions.tps }}</div>
                </n-tooltip>
              </div>
              <div class="flex items-baseline gap-[.4rem] tabular-nums">
                <span class="text-xl font-semibold leading-tight text-strong">
                  {{ formatNumber(selectedRow?.tps, 1) }}
                </span>
                <span v-if="selectedRow?.tps != null" class="text-xs text-secondary">tok/s</span>
              </div>
            </div>
            <BenchmarkChart
              :rows="observedRows"
              :series="throughputSeries"
              unit="tok/s"
              :selected-index="selectedIndex"
              empty-text="等待有效输出样本"
              :transitioning="panelTransitioning"
              @select="(idx) => emit('select-stage', idx)"
            />
          </div>

          <!-- 图 3: 平均生成速度 -->
          <div class="flex flex-col gap-[1.2rem] rounded-[1rem] border border-line-strong bg-fill-1 p-[2rem]">
            <div class="flex flex-wrap items-baseline justify-between gap-[1rem]">
              <div class="inline-flex items-center gap-[.6rem]">
                <i class="bench-series-dot--blue inline-block h-[.7rem] w-[.7rem] rounded-full" />
                <span class="text-sm font-semibold text-strong">平均生成速度</span>
                <n-tooltip trigger="hover" placement="top">
                  <template #trigger>
                    <button
                      type="button"
                      class="bench-info-btn inline-flex h-[2rem] w-[2rem] cursor-help items-center justify-center rounded-[.4rem] border-0 bg-transparent text-icon transition-colors hover:bg-fill-4 hover:text-strong"
                      aria-label="平均生成速度统计口径"
                    >
                      <n-icon :size="14"><InformationCircleOutline /></n-icon>
                    </button>
                  </template>
                  <div class="max-w-[26rem] text-xs leading-relaxed">{{ chartDefinitions.speed }}</div>
                </n-tooltip>
              </div>
              <div class="flex items-baseline gap-[.4rem] tabular-nums">
                <span class="text-xl font-semibold leading-tight text-strong">
                  {{ formatNumber(selectedRow?.speed, 1) }}
                </span>
                <span v-if="selectedRow?.speed != null" class="text-xs text-secondary">tok/s</span>
              </div>
            </div>
            <BenchmarkChart
              :rows="observedRows"
              :series="speedSeries"
              unit="tok/s"
              :selected-index="selectedIndex"
              :empty-text="speedEmptyText"
              :transitioning="panelTransitioning"
              @select="(idx) => emit('select-stage', idx)"
            />
          </div>

          <!-- 图 4: 对话并发数 -->
          <div class="flex flex-col gap-[1.2rem] rounded-[1rem] border border-line-strong bg-fill-1 p-[2rem]">
            <div class="flex flex-wrap items-baseline justify-between gap-[1rem]">
              <div class="inline-flex items-center gap-[.6rem]">
                <i class="bench-series-dot--teal inline-block h-[.7rem] w-[.7rem] rounded-full" />
                <span class="text-sm font-semibold text-strong">对话并发数</span>
                <n-tooltip trigger="hover" placement="top">
                  <template #trigger>
                    <button
                      type="button"
                      class="bench-info-btn inline-flex h-[2rem] w-[2rem] cursor-help items-center justify-center rounded-[.4rem] border-0 bg-transparent text-icon transition-colors hover:bg-fill-4 hover:text-strong"
                      aria-label="对话并发数统计口径"
                    >
                      <n-icon :size="14"><InformationCircleOutline /></n-icon>
                    </button>
                  </template>
                  <div class="max-w-[26rem] text-xs leading-relaxed">{{ chartDefinitions.concurrency }}</div>
                </n-tooltip>
              </div>
              <div class="flex items-baseline gap-[.4rem] tabular-nums">
                <span class="text-xl font-semibold leading-tight text-strong">
                  {{ formatNumber(selectedRow?.concurrency) }}
                </span>
                <span v-if="selectedRow?.concurrency != null" class="text-xs text-secondary">个会话</span>
              </div>
            </div>
            <BenchmarkChart
              :rows="observedRows"
              :series="concurrencySeries"
              unit="个"
              bars
              :selected-index="selectedIndex"
              empty-text="等待时段结果"
              :transitioning="panelTransitioning"
              @select="(idx) => emit('select-stage', idx)"
            />
          </div>
        </div>
      </section>

      <!-- 时段明细表 -->
      <section class="flex flex-col gap-[1.4rem] rounded-[1rem] border border-line-strong bg-fill-1 p-[2rem]">
        <div class="flex flex-wrap items-center justify-between gap-[1rem]">
          <div class="flex flex-wrap items-center gap-[1.2rem]">
            <span class="text-lg font-semibold text-strong">时段明细</span>
            <n-radio-group
              :value="tableView"
              size="small"
              class="dash-seg-group"
              @update:value="(val: BenchmarkTableView) => emit('update:table-view', val)"
            >
              <n-radio-button value="performance" label="性能指标" />
              <n-radio-button value="requests" label="请求用量" />
            </n-radio-group>
          </div>
          <span class="text-xs text-secondary tabular-nums">
            <template v-if="liveMode === 'stream'">生成速度和吞吐量为实时估算 · </template>
            <template v-else-if="liveMode === 'throughput'">吞吐量为实时估算 · </template>
            共 {{ observedRows.length }} 个时间窗口
          </span>
        </div>

        <div ref="stageTableWrapRef" class="bench-stage-table overflow-x-clip">
          <div :style="tableLockStyle">
            <Transition name="bench-fade" mode="out-in" :duration="160">
              <BenchmarkStagePerfTable
                v-if="tableView === 'performance'"
                key="performance"
                :rows="observedRows"
                :mode="run.mode"
                :selected-index="selectedIndex"
                @select="(idx) => emit('select-stage', idx)"
              />
              <BenchmarkStageUsageTable
                v-else
                key="requests"
                :rows="observedRows"
                :mode="run.mode"
                :selected-index="selectedIndex"
                @select="(idx) => emit('select-stage', idx)"
              />
            </Transition>
          </div>
        </div>
      </section>
    </template>

    <!-- 失败归因与端点落点分布（仅存在数据时渲染） -->
    <section
      v-if="failures.length || hasLandingData"
      class="grid grid-cols-1 gap-[1.4rem]"
      :class="failures.length && hasLandingData ? 'xl:grid-cols-2' : ''"
    >
      <div v-if="failures.length" class="flex flex-col gap-[1.2rem] rounded-[1rem] border border-line-strong bg-fill-1 p-[2rem]">
        <div class="flex items-center justify-between gap-[1rem]">
          <span class="text-sm font-semibold text-strong">失败归因</span>
          <span class="text-xs font-medium text-error-text tabular-nums">
            共 {{ formatNumber(summary?.failed) }} 次失败
          </span>
        </div>

        <div class="flex flex-col divide-y divide-line border-y border-line">
          <div
            v-for="(bucket, idx) in failures"
            :key="`${bucket.error_kind}-${bucket.http_status ?? 'none'}-${idx}`"
            class="flex flex-col gap-[.35rem] py-[1rem]"
          >
            <div class="flex items-center justify-between gap-[1rem]">
              <div class="flex items-center gap-[.6rem]">
                <span class="text-xs font-medium text-strong">
                  {{ failureKindLabel(bucket.error_kind) }}
                </span>
                <n-tag v-if="bucket.http_status != null" size="tiny" type="error" :bordered="false">
                  HTTP {{ bucket.http_status }}
                </n-tag>
              </div>
              <span class="text-xs font-semibold text-error-text tabular-nums">
                {{ formatNumber(bucket.count) }} 次
              </span>
            </div>
            <div v-if="bucket.last_detail" class="break-all text-xs text-secondary">
              {{ bucket.last_detail }}
            </div>
          </div>
        </div>

        <div v-if="hasGatewayFailureHint" class="rounded-[.6rem] border border-line bg-fill-2 px-[1.2rem] py-[.85rem] text-xs text-default">
          检测到上游超时或无可用端点，建议对照下方「测试详情」中的网关超时与端点熔断配置排查。
        </div>
      </div>

      <div v-if="hasLandingData && landing" class="flex flex-col gap-[1.2rem] rounded-[1rem] border border-line-strong bg-fill-1 p-[2rem]">
        <div class="flex flex-wrap items-center justify-between gap-[1rem]">
          <span class="text-sm font-semibold text-strong">端点落点分布</span>
          <div class="flex items-center gap-[1rem] text-xs text-secondary tabular-nums">
            <span>故障切换 {{ formatNumber(landing.failover_requests) }} 次</span>
            <span v-if="landing.unmatched_requests > 0">
              未匹配日志 {{ formatNumber(landing.unmatched_requests) }} 次
            </span>
          </div>
        </div>

        <dl class="m-0 flex flex-col divide-y divide-line border-y border-line">
          <div
            v-for="ep in landing.by_endpoint"
            :key="ep.endpoint_id"
            class="flex items-center justify-between gap-[1rem] py-[.95rem]"
          >
            <dt class="truncate text-xs font-medium text-default" :title="ep.endpoint_name">
              {{ ep.endpoint_name }}
            </dt>
            <dd class="m-0 shrink-0 text-xs font-semibold text-strong tabular-nums">
              {{ formatNumber(ep.requests) }} 次
            </dd>
          </div>
        </dl>
      </div>
    </section>

    <!-- 底部可折叠「测试详情」与后端下发的统计口径 -->
    <section class="rounded-[1rem] border border-line-strong bg-fill-1 px-[2rem] py-[1.6rem]">
      <button
        type="button"
        class="bench-details-toggle flex w-full cursor-pointer items-center justify-between rounded-[.5rem] border-0 bg-transparent p-0 text-left text-sm font-semibold text-strong"
        :aria-expanded="detailsOpen"
        @click="toggleDetails"
      >
        <span class="inline-flex items-center gap-[.6rem]">
          <n-icon :size="15" class="text-icon transition-transform duration-200" :class="{ 'rotate-90': detailsOpen }">
            <ChevronForwardOutline />
          </n-icon>
          <span>测试详情</span>
        </span>
        <span class="text-xs font-normal text-secondary">模型快照、网关策略与统计口径</span>
      </button>

      <div
        v-if="detailsOpen"
        class="mt-[1.6rem] flex flex-col gap-[2rem] border-t border-line pt-[1.6rem]"
      >
        <dl class="m-0 grid grid-cols-2 gap-x-[2.4rem] gap-y-[1.4rem] sm:grid-cols-3 lg:grid-cols-4">
          <div
            v-for="item in detailSnapshot"
            :key="item.label"
            :class="item.wide ? 'col-span-2 sm:col-span-3 lg:col-span-4' : ''"
          >
            <dt class="text-xs text-secondary">{{ item.label }}</dt>
            <dd class="m-0 mt-[.35rem] break-words text-sm font-medium text-strong tabular-nums">
              {{ item.value }}
            </dd>
          </div>
        </dl>

        <BenchmarkBoundEndpoints
          :run-id="run.id"
          :bindings="run.model_snapshot.bindings"
          :deployments="run.model_snapshot.deployments"
          :landing="landing"
        />

        <div v-if="definitions.length" class="border-t border-line pt-[1.4rem]">
          <div class="mb-[.8rem] text-xs font-semibold text-strong">统计口径说明</div>
          <ul class="m-0 flex flex-col gap-[.6rem] pl-[1.6rem] text-xs leading-relaxed text-secondary">
            <li v-for="item in definitions" :key="item.name">
              <strong class="font-medium text-default">{{ item.name }}：</strong>{{ item.definition }}
            </li>
          </ul>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped lang="scss">
.bench-stage-tab:focus-visible,
.bench-info-btn:focus-visible,
.bench-details-toggle:focus-visible {
  outline: .2rem solid var(--c-primary-edge);
  outline-offset: .1rem;
}

.bench-stage-tab--active {
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
  border-color: var(--c-primary-edge);
}

.bench-series-dot--primary {
  background: var(--c-primary-text);
}

.bench-series-dot--blue {
  background: var(--c-accent-blue);
}

.bench-series-dot--teal {
  background: var(--c-accent-teal);
}

.bench-fade-enter-active,
.bench-fade-leave-active {
  transition: opacity 0.16s ease;
}

.bench-fade-enter-from,
.bench-fade-leave-to {
  opacity: 0;
}

.bench-stage-table {
  :deep(.bench-stage-selected td) {
    background-color: var(--c-primary-tint) !important;
  }

  :deep(.bench-stage-selected td:first-child) {
    box-shadow: inset .2rem 0 0 var(--c-primary-text);
  }

  :deep(.bench-stage-link) {
    color: var(--c-primary-text);
  }
}

@media (prefers-reduced-motion: reduce) {
  .bench-fade-enter-active,
  .bench-fade-leave-active {
    transition: none !important;
  }
}
</style>
