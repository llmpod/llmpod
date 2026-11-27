<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { SelectOption } from 'naive-ui'
import {
  ChevronBackOutline,
  ChevronForwardOutline,
  DownloadOutline,
  RefreshOutline,
  StopCircleOutline,
} from '@vicons/ionicons5'
import {
  AGENT_BENCHMARK_DEFINITION,
  BENCHMARK_DEFINITIONS,
  BENCHMARK_PERCENTILES,
  buildDetailSnapshot,
  buildResultNote,
  formatCompactToken,
  formatDuration,
  formatNumber,
  formatStageName,
  formatTimeRange,
  MODE_NAMES,
  MODE_TAG_MAP,
  summarizeRows,
  type BenchmarkConfig,
  type BenchmarkStageRow,
  type BenchmarkStatus,
  type BenchmarkTableView,
} from '../useStore'
import BenchmarkChart, { type BenchmarkChartSeries } from './BenchmarkChart.vue'

const props = defineProps<{
  config: BenchmarkConfig
  running: boolean
  configCollapsed: boolean
  progress: number
  status: BenchmarkStatus
  reportTime: string
  observedRows: readonly BenchmarkStageRow[]
  totalStageCount: number
  selectedIndex: number
  tableView: BenchmarkTableView
  downloading: boolean
}>()

const emit = defineEmits<{
  'select-stage': [index: number]
  'update:table-view': [view: BenchmarkTableView]
  'toggle-config': []
  download: []
  rerun: []
}>()

const detailsOpen = ref(false)

watch(
  () => [props.config, props.reportTime] as const,
  () => {
    detailsOpen.value = false
  },
)

const isAgent = computed(() => props.config.mode === 'agent')
const modeLabel = computed(() => MODE_NAMES[props.config.mode])
const modeTag = computed(() => MODE_TAG_MAP[props.config.mode])
const summary = computed(() => summarizeRows(props.observedRows))
const selectedRow = computed(() => props.observedRows[props.selectedIndex])
const resultNote = computed(() => buildResultNote(props.config, props.observedRows))

const statusTagType = computed<'info' | 'success' | 'warning'>(() => {
  if (props.running) return 'info'
  return props.status === '已停止' ? 'warning' : 'success'
})

const statusText = computed(() =>
  props.running ? `测试中 ${props.progress}%` : props.status,
)

const configMetaSummary = computed(() => {
  const parts = [
    `${formatCompactToken(props.config.context)} / ${formatCompactToken(props.config.output)} Token`,
    props.config.stream ? '流式' : '非流式',
  ]
  if (props.config.mode === 'ramp') {
    parts.push(`并发 ${props.config.start} → ${props.config.max}`)
  } else if (props.config.mode === 'fixed') {
    parts.push(`固定 ${props.config.concurrency} 并发`)
  } else {
    parts.push(`${props.config.sessions} 会话 × ${props.config.turns} 轮`)
  }
  if (props.reportTime) parts.push(props.reportTime)
  return parts.join(' · ')
})

const successRate = computed(() =>
  summary.value.requests ? (summary.value.succeeded / summary.value.requests) * 100 : null,
)

const successRateClass = computed(() => {
  if (successRate.value == null) return 'text-secondary'
  if (successRate.value >= 99) return 'text-success-text'
  if (successRate.value >= 95) return 'text-warning-text'
  return 'text-error-text'
})

const stageOptions = computed<SelectOption[]>(() =>
  props.observedRows.map((row, idx) => ({
    label: `${isAgent.value ? `第 ${row.round} 轮 · ` : ''}${formatTimeRange(row)}`,
    value: idx,
  })),
)

const showStagePills = computed(
  () => props.observedRows.length > 1 && props.observedRows.length <= 10,
)

const resultUnit = computed(() => {
  if (isAgent.value) return ' 轮对话'
  return props.config.mode === 'ramp' ? ' 个阶段' : ' 个时间段'
})

const waitingProgress = computed(() =>
  Math.min(100, Math.round(props.progress * Math.max(1, props.totalStageCount))),
)

const waitingNote = computed(() => {
  if (!props.running) return '尚未完成任何时段，可点击“再次测试”重新准备。'
  return isAgent.value
    ? '首轮对话完成后，将显示性能指标和趋势。'
    : '首个时段完成后，将显示性能指标和趋势。'
})

const detailSnapshot = computed(() =>
  buildDetailSnapshot(
    props.config,
    props.observedRows,
    selectedRow.value,
    props.status,
    props.totalStageCount,
  ),
)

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

const speedEmptyText = computed(() =>
  !props.config.stream
    ? '非流式输出不采集生成速度'
    : '输出不足两个 Token，无法计算生成速度',
)

function stepStage(delta: -1 | 1): void {
  const target = props.selectedIndex + delta
  if (target < 0 || target >= props.observedRows.length) return
  emit('select-stage', target)
}
</script>

<template>
  <div class="flex flex-1 flex-col gap-[1.2rem]">
    <!-- 顶部栏(对齐 dashboard/statistics 页头风格，克制紧凑) -->
    <header class="overflow-hidden rounded-[.8rem] bg-fill-1">
      <div class="flex flex-wrap items-center justify-between gap-[1.2rem] px-[2rem] py-[1.4rem]">
        <div class="flex min-w-0 flex-wrap items-center gap-[.8rem]">
          <n-button
            quaternary
            size="small"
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

          <span class="h-[1.4rem] w-[.1rem] bg-line-strong" />

          <h2 class="m-0 truncate text-lg font-semibold leading-snug text-strong">
            {{ config.model }}
          </h2>

          <n-tag size="small" :bordered="false" :type="modeTag.type" :color="modeTag.color">
            {{ modeLabel }}
          </n-tag>

          <n-tag :type="statusTagType" size="small" :bordered="false">
            {{ statusText }}
          </n-tag>

          <span class="text-xs text-secondary tabular-nums">
            {{ configMetaSummary }}
          </span>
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
            @click="emit('rerun')"
          >
            <template #icon>
              <n-icon :size="15">
                <StopCircleOutline v-if="running" />
                <RefreshOutline v-else />
              </n-icon>
            </template>
            {{ running ? '停止测试' : '再次测试' }}
          </n-button>
        </div>
      </div>

      <n-progress
        v-if="running"
        type="line"
        :percentage="progress"
        :show-indicator="false"
        :height="3"
        :border-radius="0"
      />
    </header>

    <!-- 全程汇总 4 卡: 完全对齐 dashboard / statistics 的纯排版 KPI 风格(无图标徽章、无套娃框) -->
    <section
      class="grid grid-cols-2 gap-[1.2rem]"
      :class="configCollapsed ? 'xl:grid-cols-4' : '2xl:grid-cols-4'"
    >
      <div class="rounded-[.8rem] bg-fill-1 px-[2rem] py-[1.6rem]">
        <div class="text-xs text-secondary">全程输出吞吐</div>
        <div class="mt-[.4rem] flex items-baseline gap-[.4rem] tabular-nums">
          <span class="text-[2.2rem] font-semibold leading-tight text-strong">
            {{ observedRows.length ? formatNumber(summary.outputThroughput, 1) : '—' }}
          </span>
          <span v-if="observedRows.length && summary.outputThroughput != null" class="text-xs text-secondary">
            tok/s
          </span>
        </div>
        <div class="mt-[.6rem] text-xs text-secondary tabular-nums">
          输出 {{ observedRows.length ? formatNumber(summary.outputTokens) : '—' }} Token · 均 {{ formatNumber(summary.meanOutput) }}
        </div>
      </div>

      <div class="rounded-[.8rem] bg-fill-1 px-[2rem] py-[1.6rem]">
        <div class="text-xs text-secondary">首 Token 延迟 P95</div>
        <div class="mt-[.4rem] flex items-baseline gap-[.4rem] tabular-nums">
          <span class="text-[2.2rem] font-semibold leading-tight text-strong">
            {{ observedRows.length && summary.ttft95 != null ? formatNumber(summary.ttft95) : '—' }}
          </span>
          <span v-if="observedRows.length && summary.ttft95 != null" class="text-xs text-secondary">
            ms
          </span>
        </div>
        <div class="mt-[.6rem] text-xs text-secondary tabular-nums">
          平均响应 {{ summary.meanResponseMs == null ? '—' : `${formatNumber(summary.meanResponseMs)} ms` }}
        </div>
      </div>

      <div class="rounded-[.8rem] bg-fill-1 px-[2rem] py-[1.6rem]">
        <div class="text-xs text-secondary">总请求次数</div>
        <div class="mt-[.4rem] flex items-baseline gap-[.4rem] tabular-nums">
          <span class="text-[2.2rem] font-semibold leading-tight text-strong">
            {{ observedRows.length ? formatNumber(summary.requests) : '—' }}
          </span>
          <span v-if="observedRows.length" class="text-xs text-secondary">次</span>
        </div>
        <div class="mt-[.6rem] text-xs text-secondary tabular-nums">
          成功率
          <span class="ml-[.4rem] font-medium" :class="successRateClass">
            {{ successRate == null ? '—' : `${formatNumber(successRate, 1)}%` }}
          </span>
        </div>
      </div>

      <div class="rounded-[.8rem] bg-fill-1 px-[2rem] py-[1.6rem]">
        <div class="text-xs text-secondary">测试时长</div>
        <div class="mt-[.4rem] text-[2.2rem] font-semibold leading-tight text-strong tabular-nums">
          {{
            observedRows.length
              ? formatDuration(observedRows[observedRows.length - 1]!.to)
              : '—'
          }}
        </div>
        <div class="mt-[.6rem] text-xs text-secondary tabular-nums">
          输入 {{ observedRows.length ? formatNumber(summary.inputTokens) : '—' }} Token · 均 {{ formatNumber(summary.meanInput) }}
        </div>
      </div>
    </section>

    <!-- 尚未完成首个时段时的等待/提示态 -->
    <section
      v-if="!observedRows.length"
      class="flex flex-1 flex-col items-center justify-center gap-[1.2rem] rounded-[.8rem] bg-fill-1 px-[2.4rem] py-[6rem] text-center"
    >
      <div class="text-lg font-semibold text-strong">
        {{ running ? '正在采集测试数据' : '测试已停止' }}
      </div>
      <div class="text-sm text-secondary">{{ waitingNote }}</div>
      <div v-if="running" class="w-full max-w-[28rem] pt-[.8rem]">
        <n-progress
          type="line"
          :percentage="waitingProgress"
          :show-indicator="false"
          :height="5"
          :border-radius="4"
        />
      </div>
    </section>

    <!-- 性能趋势(安静控制条 + 2×2 图表网格) + 时段明细 -->
    <template v-else>
      <section class="flex flex-col gap-[1.2rem]">
        <!-- 趋势控制条: 整合阶段切换与安静的拐点摘要，去掉高亮装饰横幅 -->
        <div class="rounded-[.8rem] bg-fill-1 px-[2rem] py-[1.2rem]">
          <div class="flex flex-wrap items-center justify-between gap-[1rem]">
            <div class="flex min-w-0 flex-wrap items-baseline gap-x-[1.2rem] gap-y-[.4rem]">
              <span class="text-sm font-semibold text-strong">性能趋势</span>
              <span v-if="resultNote" class="text-xs text-secondary tabular-nums">
                {{ resultNote[0] }}：{{ resultNote[1] }}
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
                class="!w-[17rem]"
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

          <div
            v-if="showStagePills"
            class="mt-[1rem] flex flex-wrap items-center gap-[.5rem] border-t border-line pt-[1rem]"
          >
            <button
              v-for="row in observedRows"
              :key="row.index"
              type="button"
              class="bench-stage-tab cursor-pointer rounded-[.5rem] border-0 px-[.9rem] py-[.35rem] text-xs tabular-nums transition-colors"
              :class="
                row.index === selectedIndex
                  ? 'bench-stage-tab--active font-medium'
                  : 'bg-fill-4 text-secondary hover:text-strong'
              "
              @click="emit('select-stage', row.index)"
            >
              {{ formatStageName(config, row) }}
            </button>
          </div>
        </div>

        <!-- 2×2 图表网格 -->
        <div
          class="grid grid-cols-1 gap-[1.2rem]"
          :class="configCollapsed ? 'lg:grid-cols-2' : 'xl:grid-cols-2'"
        >
          <!-- 图 1: 首 Token 延迟 -->
          <div class="flex flex-col gap-[1rem] rounded-[.8rem] bg-fill-1 p-[2rem]">
            <div class="flex flex-wrap items-center justify-between gap-[1rem]">
              <span class="text-sm font-semibold text-strong">首 Token 延迟</span>
              <div class="flex flex-wrap items-center gap-x-[1.4rem] gap-y-[.4rem] tabular-nums">
                <span
                  v-for="pct in BENCHMARK_PERCENTILES"
                  :key="pct"
                  class="inline-flex items-center gap-[.45rem] text-xs"
                >
                  <i
                    class="inline-block w-[1rem]"
                    :style="{
                      borderTop: `2px ${latencyLegendStyles[pct].style} ${latencyLegendStyles[pct].color}`,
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
              empty-text="非流式输出不采集首 Token 延迟"
              @select="(idx) => emit('select-stage', idx)"
            />
          </div>

          <!-- 图 2: 输出吞吐量 -->
          <div class="flex flex-col gap-[1rem] rounded-[.8rem] bg-fill-1 p-[2rem]">
            <div class="flex flex-wrap items-baseline justify-between gap-[1rem]">
              <span class="text-sm font-semibold text-strong">输出吞吐量</span>
              <div class="flex items-baseline gap-[.4rem] tabular-nums">
                <span class="text-xl font-semibold leading-tight text-strong">
                  {{ formatNumber(selectedRow?.tps, 1) }}
                </span>
                <span class="text-xs text-secondary">tok/s</span>
              </div>
            </div>
            <BenchmarkChart
              :rows="observedRows"
              :series="throughputSeries"
              unit="tok/s"
              :selected-index="selectedIndex"
              empty-text="等待时段结果"
              @select="(idx) => emit('select-stage', idx)"
            />
          </div>

          <!-- 图 3: 平均生成速度 -->
          <div class="flex flex-col gap-[1rem] rounded-[.8rem] bg-fill-1 p-[2rem]">
            <div class="flex flex-wrap items-baseline justify-between gap-[1rem]">
              <span class="text-sm font-semibold text-strong">平均生成速度</span>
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
              @select="(idx) => emit('select-stage', idx)"
            />
          </div>

          <!-- 图 4: 对话并发数 -->
          <div class="flex flex-col gap-[1rem] rounded-[.8rem] bg-fill-1 p-[2rem]">
            <div class="flex flex-wrap items-baseline justify-between gap-[1rem]">
              <span class="text-sm font-semibold text-strong">对话并发数</span>
              <div class="flex items-baseline gap-[.4rem] tabular-nums">
                <span class="text-xl font-semibold leading-tight text-strong">
                  {{ formatNumber(selectedRow?.concurrency) }}
                </span>
                <span class="text-xs text-secondary">个会话</span>
              </div>
            </div>
            <BenchmarkChart
              :rows="observedRows"
              :series="concurrencySeries"
              unit="个"
              bars
              :selected-index="selectedIndex"
              empty-text="等待时段结果"
              @select="(idx) => emit('select-stage', idx)"
            />
          </div>
        </div>
      </section>

      <!-- 时段明细表 -->
      <section class="flex flex-col gap-[1.2rem] rounded-[.8rem] bg-fill-1 p-[2rem]">
        <div class="flex flex-wrap items-center justify-between gap-[1rem]">
          <div class="flex flex-wrap items-center gap-[1.2rem]">
            <span class="text-sm font-semibold text-strong">时段明细</span>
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
            已完成 {{ observedRows.length }} / {{ totalStageCount }}{{ resultUnit }}
          </span>
        </div>

        <slot name="stage-table" />
      </section>
    </template>

    <!-- 底部可折叠「测试详情」与统计口径(无框清晰键值对) -->
    <section class="rounded-[.8rem] bg-fill-1 px-[2rem] py-[1.6rem]">
      <button
        type="button"
        class="flex w-full cursor-pointer items-center justify-between border-0 bg-transparent p-0 text-left text-sm font-semibold text-strong"
        :aria-expanded="detailsOpen"
        @click="detailsOpen = !detailsOpen"
      >
        <span class="inline-flex items-center gap-[.6rem]">
          <n-icon :size="15" class="text-icon transition-transform duration-200" :class="{ 'rotate-90': detailsOpen }">
            <ChevronForwardOutline />
          </n-icon>
          <span>测试详情</span>
        </span>
        <span class="text-xs font-normal text-secondary">参数快照与统计口径</span>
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
            <dd class="m-0 mt-[.35rem] text-sm font-medium text-strong tabular-nums">
              {{ item.value }}
            </dd>
          </div>
        </dl>

        <div class="border-t border-line pt-[1.4rem]">
          <div class="mb-[.8rem] text-xs font-semibold text-strong">统计口径说明</div>
          <ul class="m-0 flex flex-col gap-[.6rem] pl-[1.6rem] text-xs leading-relaxed text-secondary">
            <li v-if="isAgent" class="text-default">{{ AGENT_BENCHMARK_DEFINITION }}</li>
            <li v-for="(item, idx) in BENCHMARK_DEFINITIONS" :key="idx">{{ item }}</li>
          </ul>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped lang="scss">
.bench-stage-tab--active {
  color: var(--c-primary-text);
  background: var(--c-primary-tint);
}
</style>
