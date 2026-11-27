<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { formatNumber, formatTimeRange, type BenchmarkStageRow } from '../useStore'

export type ChartSeriesKey =
  | 'ttft50'
  | 'ttft90'
  | 'ttft95'
  | 'ttft99'
  | 'speed'
  | 'tps'
  | 'concurrency'

export type ChartColorToken = 'primary' | 'blue' | 'teal' | 'warning'

export interface BenchmarkChartSeries {
  key: ChartSeriesKey
  label: string
  colorToken: ChartColorToken
  dash?: string
}

let chartInstanceCounter = 0

const props = withDefaults(
  defineProps<{
    rows: readonly BenchmarkStageRow[]
    series: readonly BenchmarkChartSeries[]
    unit: string
    selectedIndex: number
    emptyText: string
    bars?: boolean
  }>(),
  {
    bars: false,
  },
)

const emit = defineEmits<{
  select: [index: number]
}>()

const COLOR_MAP: Record<ChartColorToken, string> = {
  primary: 'var(--c-primary-text)',
  blue: 'var(--c-accent-blue)',
  teal: 'var(--c-accent-teal)',
  warning: 'rgb(var(--n-warning-color))',
}

const HEIGHT = 200
const MARGIN_LEFT = 46
const MARGIN_RIGHT = 14
const MARGIN_TOP = 18
const MARGIN_BOTTOM = 32

const chartUid = `bench-chart-${++chartInstanceCounter}`
const hostRef = ref<HTMLElement | null>(null)
const chartWidth = ref(480)
const hoveredIndex = ref<number | null>(null)

let resizeObserver: ResizeObserver | null = null

onMounted(() => {
  if (!hostRef.value) return
  chartWidth.value = Math.max(220, hostRef.value.clientWidth || 480)
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver((entries) => {
      const nextWidth = entries[0]?.contentRect.width
      if (nextWidth && nextWidth > 0) {
        chartWidth.value = Math.max(220, Math.round(nextWidth))
      }
    })
    resizeObserver.observe(hostRef.value)
  }
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null
})

const validValues = computed(() =>
  props.rows
    .flatMap((row) => props.series.map((item) => row[item.key]))
    .filter((value): value is number => value != null),
)

const hasData = computed(() => validValues.value.length > 0)

const tickStep = computed(() => {
  const rawMax = Math.max(1, ...validValues.value) * 1.14
  const magnitude = Math.pow(10, Math.floor(Math.log10(rawMax / 4)))
  const baseStep =
    [1, 1.5, 2, 2.5, 4, 5, 7.5, 10].find((step) => step >= rawMax / 4 / magnitude) ?? 10
  return baseStep * magnitude
})

const maxY = computed(() => tickStep.value * 4)
const endSeconds = computed(() => props.rows[props.rows.length - 1]?.to || 1)
const plotBottom = HEIGHT - MARGIN_BOTTOM

function mapX(seconds: number): number {
  return MARGIN_LEFT + ((chartWidth.value - MARGIN_LEFT - MARGIN_RIGHT) * seconds) / endSeconds.value
}

function mapY(value: number): number {
  return plotBottom - (value / maxY.value) * (plotBottom - MARGIN_TOP)
}

function formatAxisNumber(value: number): string {
  if (value >= 10000) {
    return `${formatNumber(value / 1000, value % 1000 ? 1 : 0)}K`
  }
  return formatNumber(value, value > 0 && value < 10 && value % 1 ? 1 : 0)
}

const yTicks = computed(() =>
  Array.from({ length: 5 }, (_, index) => {
    const value = tickStep.value * index
    return {
      index,
      value,
      y: mapY(value),
      label: formatAxisNumber(value),
    }
  }),
)

const xTicks = computed(() => {
  const count = chartWidth.value < 320 ? 3 : 4
  return Array.from({ length: count + 1 }, (_, index) => {
    const value = (endSeconds.value * index) / count
    const anchor = index === 0 ? 'start' : index === count ? 'end' : 'middle'
    return {
      x: mapX(value),
      anchor,
      label: formatAxisNumber(value),
    }
  })
})

const activeRow = computed(() => props.rows[props.selectedIndex])
const selectionBand = computed(() => {
  const row = activeRow.value
  if (!row) return null
  const x = mapX(row.from)
  const width = Math.max(2, mapX(row.to) - x)
  return {
    x,
    width,
    centerX: mapX((row.from + row.to) / 2),
  }
})

const gradientDefs = computed(() => {
  if (props.bars || props.series.length !== 1) return []
  const item = props.series[0]!
  return [
    {
      id: `${chartUid}-grad-${item.key}`,
      key: item.key,
      colorToken: item.colorToken,
    },
  ]
})

const linePaths = computed(() => {
  if (props.bars) return []
  const isSingle = props.series.length === 1
  return props.series.map((item) => {
    let path = ''
    let areaPath = ''
    let segmentStartX: number | null = null
    let lastPointX: number | null = null
    let previousValid = false
    const points: Array<{ cx: number; cy: number; rowIndex: number }> = []

    const closeAreaSegment = () => {
      if (segmentStartX != null && lastPointX != null) {
        areaPath += ` L ${lastPointX},${plotBottom} L ${segmentStartX},${plotBottom} Z`
      }
      segmentStartX = null
      lastPointX = null
    }

    props.rows.forEach((row, rowIndex) => {
      const value = row[item.key]
      if (value == null) {
        if (previousValid) closeAreaSegment()
        previousValid = false
        return
      }
      const cx = mapX((row.from + row.to) / 2)
      const cy = mapY(value)
      path += `${previousValid ? ' L ' : ' M '}${cx},${cy}`
      if (!previousValid) {
        segmentStartX = cx
        areaPath += ` M ${cx},${cy}`
      } else {
        areaPath += ` L ${cx},${cy}`
      }
      lastPointX = cx
      previousValid = true
      points.push({ cx, cy, rowIndex })
    })

    if (previousValid) closeAreaSegment()

    const showArea = points.length >= 2 && isSingle
    return {
      key: item.key,
      colorToken: item.colorToken,
      color: COLOR_MAP[item.colorToken],
      dash: item.dash,
      path,
      areaPath: showArea ? areaPath : '',
      gradientId: showArea ? `${chartUid}-grad-${item.key}` : '',
      points,
    }
  })
})

const barRects = computed(() => {
  if (!props.bars) return []
  const item = props.series[0]
  if (!item) return []
  const color = COLOR_MAP[item.colorToken]
  const baseline = mapY(0)
  return props.rows
    .map((row, rowIndex) => {
      const value = row[item.key]
      if (value == null) return null
      const topY = mapY(value)
      const bandStart = mapX(row.from)
      const bandWidth = Math.max(2, mapX(row.to) - bandStart)
      const pad = Math.min(8, Math.max(2, bandWidth * 0.18))
      const width = Math.max(1, bandWidth - pad * 2)
      return {
        rowIndex,
        x: bandStart + (bandWidth - width) / 2,
        y: topY,
        width,
        height: Math.max(0, baseline - topY),
        color,
      }
    })
    .filter((entry): entry is NonNullable<typeof entry> => entry !== null)
})

const hitBands = computed(() =>
  props.rows.map((row, rowIndex) => ({
    rowIndex,
    x: mapX(row.from),
    width: Math.max(2, mapX(row.to) - mapX(row.from)),
    centerX: mapX((row.from + row.to) / 2),
  })),
)

const hoveredInfo = computed(() => {
  if (hoveredIndex.value == null) return null
  const row = props.rows[hoveredIndex.value]
  const band = hitBands.value[hoveredIndex.value]
  if (!row || !band) return null
  const digits = props.unit === 'tok/s' ? 1 : 0
  const leftPercent = Math.min(76, Math.max(24, (band.centerX / chartWidth.value) * 100))
  return {
    title: formatTimeRange(row),
    leftPercent,
    readings: props.series.map((item) => {
      const val = row[item.key]
      return {
        label: item.label,
        color: COLOR_MAP[item.colorToken],
        valueText: val == null ? '—' : `${formatNumber(val, digits)} ${props.unit}`,
      }
    }),
  }
})

const ariaLabel = computed(() => {
  const names = props.series.map((item) => item.label).join('、')
  return `${names}，横轴为测试经过时间，单位秒；纵轴单位 ${props.unit}`
})
</script>

<template>
  <div
    ref="hostRef"
    class="relative w-full select-none"
    @mouseleave="hoveredIndex = null"
  >
    <div
      v-if="hasData && hoveredInfo"
      class="bench-chart-tooltip pointer-events-none absolute top-[.2rem] z-10 rounded-[.6rem] border border-line-strong bg-fill-1 px-[1rem] py-[.7rem] text-xs"
      :style="{ left: `${hoveredInfo.leftPercent}%` }"
    >
      <div class="mb-[.4rem] font-medium text-strong tabular-nums">
        {{ hoveredInfo.title }}
      </div>
      <div class="flex flex-col gap-[.3rem]">
        <div
          v-for="item in hoveredInfo.readings"
          :key="item.label"
          class="flex items-center justify-between gap-[1.4rem] whitespace-nowrap"
        >
          <span class="flex items-center gap-[.5rem] text-secondary">
            <i
              class="inline-block h-[.6rem] w-[.6rem] rounded-full"
              :style="{ backgroundColor: item.color }"
            />
            {{ item.label }}
          </span>
          <span class="font-semibold text-strong tabular-nums">{{ item.valueText }}</span>
        </div>
      </div>
    </div>

    <div
      v-if="!hasData"
      class="flex h-[20rem] items-center justify-center rounded-[.6rem] bg-fill-2 text-xs text-secondary"
    >
      {{ emptyText }}
    </div>

    <svg
      v-else
      :width="chartWidth"
      :height="HEIGHT"
      class="block w-full overflow-visible"
      role="img"
      :aria-label="ariaLabel"
    >
      <title>{{ ariaLabel }}</title>

      <defs v-if="gradientDefs.length">
        <linearGradient
          v-for="grad in gradientDefs"
          :key="grad.id"
          :id="grad.id"
          x1="0"
          y1="0"
          x2="0"
          y2="1"
        >
          <stop
            offset="0%"
            class="bench-stop-top"
            :class="`bench-stop--${grad.colorToken}`"
          />
          <stop
            offset="100%"
            class="bench-stop-bottom"
            :class="`bench-stop--${grad.colorToken}`"
          />
        </linearGradient>
      </defs>

      <!-- 选中时段浅色带与引导线 -->
      <template v-if="selectionBand">
        <rect
          class="bench-selection-band"
          :x="selectionBand.x"
          :y="MARGIN_TOP"
          :width="selectionBand.width"
          :height="plotBottom - MARGIN_TOP"
          rx="2"
        />
        <line
          class="bench-selection-guide"
          :x1="selectionBand.centerX"
          :x2="selectionBand.centerX"
          :y1="MARGIN_TOP"
          :y2="plotBottom"
          stroke-dasharray="3 3"
        />
      </template>

      <!-- 悬停时段辅助带 -->
      <template v-if="hoveredIndex != null && hoveredIndex !== selectedIndex && hitBands[hoveredIndex]">
        <rect
          class="bench-hover-band"
          :x="hitBands[hoveredIndex]!.x"
          :y="MARGIN_TOP"
          :width="hitBands[hoveredIndex]!.width"
          :height="plotBottom - MARGIN_TOP"
          rx="2"
        />
      </template>

      <!-- 水平网格线与纵轴刻度 -->
      <g v-for="tick in yTicks" :key="tick.value">
        <line
          :class="tick.index === 0 ? 'bench-chart-baseline' : 'bench-chart-gridline'"
          :x1="MARGIN_LEFT"
          :x2="chartWidth - MARGIN_RIGHT"
          :y1="tick.y"
          :y2="tick.y"
          :stroke-dasharray="tick.index === 0 ? undefined : '3 3'"
        />
        <text
          class="bench-chart-axis"
          :x="MARGIN_LEFT - 8"
          :y="tick.y + 4"
          text-anchor="end"
        >
          {{ tick.label }}
        </text>
      </g>

      <text class="bench-chart-unit" :x="MARGIN_LEFT" :y="10">{{ unit }}</text>

      <!-- 柱状图序列: 不使用 SVG opacity 属性(避免被 UnoCSS presetAttributify 扫描为百分制 opacity) -->
      <template v-if="bars">
        <rect
          v-for="bar in barRects"
          :key="bar.rowIndex"
          :x="bar.x"
          :y="bar.y"
          :width="bar.width"
          :height="bar.height"
          :class="[
            'bench-bar',
            `bench-fill--${series[0]?.colorToken ?? 'teal'}`,
            {
              'bench-bar--active': bar.rowIndex === selectedIndex,
              'bench-bar--hover': bar.rowIndex === hoveredIndex && bar.rowIndex !== selectedIndex,
            },
          ]"
          rx="3"
        />
      </template>

      <!-- 折线图序列 -->
      <template v-else>
        <g v-for="line in linePaths" :key="line.key">
          <path
            v-if="line.areaPath && line.gradientId"
            :d="line.areaPath"
            :fill="`url(#${line.gradientId})`"
            class="bench-series-area"
          />
          <path
            class="bench-series-line"
            :class="`bench-stroke--${line.colorToken}`"
            :d="line.path"
            :stroke-dasharray="line.dash"
          />
          <template v-for="point in line.points" :key="`${line.key}-${point.rowIndex}`">
            <circle
              v-if="point.rowIndex === selectedIndex || point.rowIndex === hoveredIndex"
              :cx="point.cx"
              :cy="point.cy"
              r="6.5"
              class="bench-point-halo"
              :class="`bench-fill--${line.colorToken}`"
            />
            <circle
              v-if="point.rowIndex === selectedIndex || point.rowIndex === hoveredIndex"
              :cx="point.cx"
              :cy="point.cy"
              r="3.8"
              class="bench-point-ring"
              :class="`bench-stroke--${line.colorToken}`"
            />
            <circle
              v-else
              :cx="point.cx"
              :cy="point.cy"
              r="2.4"
              class="bench-point-dot"
              :class="`bench-fill--${line.colorToken}`"
            />
          </template>
        </g>
      </template>

      <!-- 横轴刻度与轴名 -->
      <text
        v-for="(tick, index) in xTicks"
        :key="index"
        class="bench-chart-axis"
        :x="tick.x"
        :y="plotBottom + 16"
        :text-anchor="tick.anchor"
      >
        {{ tick.label }}
      </text>
      <text
        class="bench-chart-unit"
        :x="chartWidth - MARGIN_RIGHT"
        :y="HEIGHT - 2"
        text-anchor="end"
      >
        时间 / 秒
      </text>

      <!-- 交互点击与悬停热区 -->
      <rect
        v-for="band in hitBands"
        :key="band.rowIndex"
        class="bench-hit-band cursor-pointer"
        :x="band.x"
        :y="MARGIN_TOP"
        :width="band.width"
        :height="plotBottom - MARGIN_TOP"
        tabindex="0"
        role="button"
        :aria-label="`选择时段 ${formatTimeRange(rows[band.rowIndex]!)}`"
        @mouseenter="hoveredIndex = band.rowIndex"
        @focus="hoveredIndex = band.rowIndex"
        @blur="hoveredIndex = null"
        @click="emit('select', band.rowIndex)"
        @keydown.enter.prevent="emit('select', band.rowIndex)"
        @keydown.space.prevent="emit('select', band.rowIndex)"
      />
    </svg>
  </div>
</template>

<style scoped lang="scss">
.bench-chart-tooltip {
  transform: translateX(-50%);
  box-shadow: 0 0.4rem 1.4rem rgba(0, 0, 0, 0.08);
}

.bench-chart-gridline {
  stroke: var(--c-line);
  stroke-width: 1;
}

.bench-chart-baseline {
  stroke: var(--c-line-strong);
  stroke-width: 1;
}

.bench-chart-axis {
  fill: var(--c-secondary);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.bench-chart-unit {
  fill: var(--c-tertiary);
  font-size: 11px;
}

.bench-selection-band {
  fill: rgba(var(--n-primary-color), 0.06);
  transition:
    x 0.16s ease,
    width 0.16s ease;
}

.bench-selection-guide {
  stroke: rgba(var(--n-primary-color), 0.34);
  stroke-width: 1;
  transition:
    x1 0.16s ease,
    x2 0.16s ease;
}

.bench-hover-band {
  fill: rgba(var(--n-primary-color), 0.03);
}

.bench-hit-band {
  fill: transparent;
}

.bench-series-area {
  pointer-events: none;
}

.bench-series-line {
  fill: none;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.bench-point-dot {
  stroke: var(--c-fill-1);
  stroke-width: 1.2;
}

.bench-point-ring {
  fill: var(--c-fill-1);
  stroke-width: 2.2;
}

.bench-point-halo {
  fill-opacity: 0.12;
}

.bench-bar {
  fill-opacity: 0.42;
  transition: fill-opacity 0.16s ease;
}

.bench-bar--hover {
  fill-opacity: 0.65;
}

.bench-bar--active {
  fill-opacity: 0.9;
}

.bench-stop-top {
  stop-opacity: 0.12;
}

.bench-stop-bottom {
  stop-opacity: 0;
}

.bench-stop--primary {
  stop-color: var(--c-primary-text);
}

.bench-stop--blue {
  stop-color: var(--c-accent-blue);
}

.bench-stop--teal {
  stop-color: var(--c-accent-teal);
}

.bench-stop--warning {
  stop-color: rgb(var(--n-warning-color));
}

.bench-fill--primary {
  fill: var(--c-primary-text);
}

.bench-fill--blue {
  fill: var(--c-accent-blue);
}

.bench-fill--teal {
  fill: var(--c-accent-teal);
}

.bench-fill--warning {
  fill: rgb(var(--n-warning-color));
}

.bench-stroke--primary {
  stroke: var(--c-primary-text);
}

.bench-stroke--blue {
  stroke: var(--c-accent-blue);
}

.bench-stroke--teal {
  stroke: var(--c-accent-teal);
}

.bench-stroke--warning {
  stroke: rgb(var(--n-warning-color));
}
</style>
