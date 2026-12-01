<script lang="ts">
import { chartAxisColors, cssRgb, cssVar, escapeHtml, primaryColor } from '@repo/hooks'
import type { ChartOption } from '@/analytics/charts'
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

export interface BenchmarkChartPalette {
  primary: string
  blue: string
  teal: string
  warning: string
  axisColor: string
  splitColor: string
  baselineColor: string
  tertiary: string
  fill1: string
  strong: string
  secondary: string
  borderColor: string
  selectionFill: string
  selectionLine: string
}

export interface BuildBenchmarkChartOptionParams {
  rows: readonly BenchmarkStageRow[]
  series: readonly BenchmarkChartSeries[]
  unit: string
  selectedIndex: number
  bars: boolean
  palette?: BenchmarkChartPalette
}

const MAX_DOT_ROWS = 24

function formatAxisNumber(value: number): string {
  if (value >= 10000) {
    return `${formatNumber(value / 1000, value % 1000 ? 1 : 0)}K`
  }
  return formatNumber(value, value > 0 && value < 10 && value % 1 ? 1 : 0)
}

function formatAxisSecond(value: number): string {
  return `${formatNumber(value, value % 1 ? 1 : 0)}s`
}

function dashToLineType(dash?: string): 'solid' | 'dashed' | 'dotted' {
  if (!dash) return 'solid'
  if (dash.startsWith('3')) return 'dotted'
  return 'dashed'
}

/** 将 hex / rgb() / rgba() 转为指定透明度 rgba()，用于折线面积渐变 */
export function withAlpha(color: string, alpha: number): string {
  const trimmed = color.trim()
  const hexMatch = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(trimmed)
  if (hexMatch) {
    const hex = hexMatch[1]!
    const full =
      hex.length === 3
        ? hex
            .split('')
            .map((ch) => ch + ch)
            .join('')
        : hex
    const r = Number.parseInt(full.slice(0, 2), 16)
    const g = Number.parseInt(full.slice(2, 4), 16)
    const b = Number.parseInt(full.slice(4, 6), 16)
    return `rgba(${r}, ${g}, ${b}, ${alpha})`
  }
  const rgbMatch = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/i.exec(trimmed)
  if (rgbMatch) {
    return `rgba(${rgbMatch[1]}, ${rgbMatch[2]}, ${rgbMatch[3]}, ${alpha})`
  }
  return trimmed
}

export function readBenchmarkChartPalette(): BenchmarkChartPalette {
  const { axisColor, splitColor } = chartAxisColors()
  const primary = cssVar('--c-primary-text', primaryColor())
  return {
    primary,
    blue: cssVar('--c-accent-blue', '#447ffe'),
    teal: cssVar('--c-accent-teal', '#27bab0'),
    warning: cssRgb('--n-warning-color', '#e88915'),
    axisColor,
    splitColor,
    baselineColor: cssVar('--c-line-strong', '#e9e9e9'),
    tertiary: cssVar('--c-tertiary', '#c7c7c7'),
    fill1: cssVar('--c-fill-1', '#ffffff'),
    strong: cssVar('--c-strong', '#000000'),
    secondary: cssVar('--c-secondary', '#a8a8a8'),
    borderColor: cssVar('--c-line-strong', '#e9e9e9'),
    selectionFill: cssVar('--c-primary-tint', withAlpha(primary, 0.06)),
    selectionLine: cssVar('--c-primary-edge', withAlpha(primary, 0.34)),
  }
}

function resolveSeriesColor(token: ChartColorToken, palette: BenchmarkChartPalette): string {
  return palette[token]
}

export function buildBenchmarkChartOption(params: BuildBenchmarkChartOptionParams): ChartOption {
  const { rows, series, unit, selectedIndex, bars } = params
  const palette = params.palette ?? readBenchmarkChartPalette()
  const digits = unit === 'tok/s' ? 1 : 0
  const showAllDots = rows.length <= MAX_DOT_ROWS
  const isSingleLine = !bars && series.length === 1
  const hasSelected = selectedIndex >= 0 && selectedIndex < rows.length
  const xLabels = rows.map((row) => formatAxisSecond(row.to))

  const echartsSeries = series.map((item, seriesIdx) => {
    const color = resolveSeriesColor(item.colorToken, palette)
    if (bars) {
      return {
        name: item.label,
        type: 'bar',
        barMaxWidth: 28,
        data: rows.map((row, rowIdx) => {
          const value = row[item.key]
          if (value == null) return null
          return {
            value,
            itemStyle: {
              color,
              opacity: rowIdx === selectedIndex ? 0.92 : 0.45,
              borderRadius: [3, 3, 0, 0],
            },
          }
        }),
        emphasis: {
          itemStyle: {
            opacity: 0.78,
          },
        },
      }
    }

    const lineType = dashToLineType(item.dash)
    const seriesConfig: Record<string, unknown> = {
      name: item.label,
      type: 'line',
      connectNulls: false,
      showSymbol: true,
      symbol: 'circle',
      lineStyle: {
        color,
        width: 2,
        type: lineType,
      },
      itemStyle: {
        color,
      },
      emphasis: {
        scale: true,
      },
      data: rows.map((row, rowIdx) => {
        const value = row[item.key]
        if (value == null) return null
        if (rowIdx === selectedIndex) {
          return {
            value,
            symbolSize: 8,
            itemStyle: {
              color: palette.fill1,
              borderColor: color,
              borderWidth: 2.2,
            },
          }
        }
        return {
          value,
          symbolSize: showAllDots ? 5 : 0,
          itemStyle: {
            color,
            borderColor: palette.fill1,
            borderWidth: 1.2,
          },
        }
      }),
    }

    if (isSingleLine) {
      seriesConfig.areaStyle = {
        color: {
          type: 'linear',
          x: 0,
          y: 0,
          x2: 0,
          y2: 1,
          colorStops: [
            { offset: 0, color: withAlpha(color, 0.15) },
            { offset: 1, color: withAlpha(color, 0) },
          ],
        },
      }
    }

    if (seriesIdx === 0 && hasSelected) {
      seriesConfig.markLine = {
        silent: true,
        symbol: ['none', 'none'],
        animation: false,
        label: { show: false },
        lineStyle: {
          color: palette.selectionLine,
          width: 1,
          type: 'dashed',
        },
        data: [{ xAxis: selectedIndex }],
      }
    }

    return seriesConfig
  })

  return {
    animation: false,
    grid: {
      left: 8,
      right: 12,
      top: 28,
      bottom: 4,
      containLabel: true,
    },
    tooltip: {
      trigger: 'axis',
      confine: true,
      backgroundColor: palette.fill1,
      borderColor: palette.borderColor,
      borderWidth: 1,
      padding: [10, 12],
      extraCssText: 'box-shadow: 0 4px 16px rgba(0, 0, 0, 0.08); border-radius: 6px;',
      textStyle: {
        color: palette.strong,
        fontSize: 12,
      },
      axisPointer: bars
        ? {
            type: 'shadow',
            shadowStyle: { color: palette.selectionFill },
          }
        : {
            type: 'line',
            lineStyle: { color: palette.selectionLine, width: 1, type: 'dashed' },
          },
      formatter: (rawParams: unknown) => {
        const list = Array.isArray(rawParams) ? rawParams : [rawParams]
        const first = list[0] as { dataIndex?: number } | undefined
        const idx = typeof first?.dataIndex === 'number' ? first.dataIndex : -1
        const row = rows[idx]
        if (!row) return ''
        const timeRange = formatTimeRange(row)
        const stageHeading =
          row.targetConcurrency != null
            ? `并发 ${formatNumber(row.targetConcurrency)} · ${timeRange}`
            : timeRange
        const title = escapeHtml(stageHeading)
        const lines = series
          .map((item) => {
            const val = row[item.key]
            const valText = val == null ? '—' : `${formatNumber(val, digits)} ${unit}`
            const dotColor = escapeHtml(resolveSeriesColor(item.colorToken, palette))
            return (
              '<div style="display:flex;align-items:center;justify-content:space-between;gap:14px;margin-top:4px;font-variant-numeric:tabular-nums">' +
              `<span style="display:inline-flex;align-items:center;gap:6px;color:${escapeHtml(palette.secondary)}">` +
              `<i style="display:inline-block;width:6px;height:6px;border-radius:50%;background:${dotColor}"></i>` +
              `${escapeHtml(item.label)}</span>` +
              `<strong style="font-weight:600;color:${escapeHtml(palette.strong)}">${escapeHtml(valText)}</strong>` +
              '</div>'
            )
          })
          .join('')
        const metaLine =
          row.requests > 0
            ? `<div style="margin-top:6px;padding-top:5px;border-top:1px solid ${escapeHtml(palette.splitColor)};display:flex;align-items:center;justify-content:space-between;gap:14px;color:${escapeHtml(palette.secondary)};font-size:11px;font-variant-numeric:tabular-nums">` +
              `<span>窗口请求</span><span>${escapeHtml(formatNumber(row.requests))} 次</span></div>`
            : ''
        return `<div style="font-weight:600;margin-bottom:4px;font-variant-numeric:tabular-nums">${title}</div>${lines}${metaLine}`
      },
    },
    xAxis: {
      type: 'category',
      data: xLabels,
      boundaryGap: bars ? true : rows.length <= 1,
      axisTick: { show: false },
      axisLine: { lineStyle: { color: palette.baselineColor } },
      axisLabel: {
        color: palette.axisColor,
        fontSize: 11,
        hideOverlap: true,
      },
    },
    yAxis: {
      type: 'value',
      name: unit,
      nameGap: 10,
      nameTextStyle: {
        color: palette.tertiary,
        fontSize: 11,
        align: 'left',
      },
      min: 0,
      splitNumber: 4,
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: {
        color: palette.axisColor,
        fontSize: 11,
        formatter: formatAxisNumber,
      },
      splitLine: {
        lineStyle: {
          color: palette.splitColor,
          type: 'dashed',
        },
      },
    },
    series: echartsSeries,
  }
}
</script>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type * as echarts from 'echarts/core'
import { AlertCircleOutline, StatsChartOutline } from '@vicons/ionicons5'
import { useTheme } from '@repo/hooks'
import { ensureEcharts } from '@/analytics/charts'

const props = withDefaults(
  defineProps<{
    rows: readonly BenchmarkStageRow[]
    series: readonly BenchmarkChartSeries[]
    unit: string
    selectedIndex: number
    emptyText: string
    bars?: boolean
    /** 加载态（例如等待数据落库或重新拉取时） */
    loading?: boolean
    /** 错误态提示文本 */
    errorText?: string
    /** 父级面板正在做平滑过渡时暂停 ECharts resize/重绘，由 CSS 纹理平滑缩放承接，结束后统一高清重排 */
    transitioning?: boolean
  }>(),
  {
    bars: false,
    loading: false,
    errorText: '',
    transitioning: false,
  },
)

const emit = defineEmits<{
  select: [index: number]
}>()

const { darkMode, themeConfig } = useTheme()

const canvasRef = ref<HTMLElement | null>(null)
let chart: echarts.ECharts | null = null
let boundEl: HTMLElement | null = null
let resizeObserver: ResizeObserver | null = null
let resizeRafId: number | null = null
let pendingResize = false
let pendingRender = false
let disposed = false

const hasData = computed(() =>
  props.rows.some((row) => props.series.some((item) => row[item.key] != null)),
)

const ariaLabel = computed(() => {
  const names = props.series.map((item) => item.label).join('、')
  return `${names}，横轴为测试经过时间，单位秒；纵轴单位 ${props.unit}`
})

function cancelScheduledResize(): void {
  if (resizeRafId === null) return
  if (typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(resizeRafId)
  } else {
    clearTimeout(resizeRafId)
  }
  resizeRafId = null
}

function scheduleResize(): void {
  if (!chart || disposed) return
  if (props.transitioning) {
    pendingResize = true
    return
  }
  if (resizeRafId !== null) return
  const schedule =
    typeof requestAnimationFrame === 'function'
      ? requestAnimationFrame
      : (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0) as unknown as number
  resizeRafId = schedule(() => {
    resizeRafId = null
    if (!disposed && !props.transitioning) {
      chart?.resize()
    }
  })
}

function disposeChart(): void {
  cancelScheduledResize()
  resizeObserver?.disconnect()
  resizeObserver = null
  chart?.dispose()
  chart = null
  boundEl = null
  pendingResize = false
}

function bindChartInteractions(instance: echarts.ECharts): void {
  const zr = instance.getZr()
  zr.on('click', (event: { offsetX: number; offsetY: number }) => {
    if (!props.rows.length) return
    const point = [event.offsetX, event.offsetY]
    if (!instance.containPixel('grid', point)) return
    const converted = instance.convertFromPixel({ seriesIndex: 0 }, point)
    const rawIndex = Array.isArray(converted) ? converted[0] : Number.NaN
    if (typeof rawIndex === 'number' && Number.isFinite(rawIndex)) {
      const clamped = Math.min(props.rows.length - 1, Math.max(0, Math.round(rawIndex)))
      emit('select', clamped)
    }
  })
  zr.on('mousemove', (event: { offsetX: number; offsetY: number }) => {
    const inside = instance.containPixel('grid', [event.offsetX, event.offsetY])
    zr.setCursorStyle(inside ? 'pointer' : 'default')
  })
}

async function renderChart(): Promise<void> {
  if (disposed) return
  if (props.loading || props.errorText || !hasData.value) {
    disposeChart()
    return
  }
  if (props.transitioning && chart) {
    pendingRender = true
    return
  }
  const el = canvasRef.value
  if (!el) return
  const echartsCore = await ensureEcharts().catch(() => null)
  if (!echartsCore || disposed || !hasData.value || canvasRef.value !== el) return
  if (chart && boundEl !== el) {
    disposeChart()
  }
  if (!chart) {
    chart = echartsCore.init(el)
    boundEl = el
    bindChartInteractions(chart)
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => {
        scheduleResize()
      })
      resizeObserver.observe(el)
    }
  }
  chart.setOption(
    buildBenchmarkChartOption({
      rows: props.rows,
      series: props.series,
      unit: props.unit,
      selectedIndex: props.selectedIndex,
      bars: props.bars,
    }),
    { notMerge: true, lazyUpdate: true },
  )
}

function stepSelection(delta: -1 | 1): void {
  const len = props.rows.length
  if (!len) return
  const next = Math.min(len - 1, Math.max(0, props.selectedIndex + delta))
  if (next !== props.selectedIndex) {
    emit('select', next)
  }
}

watch(
  [
    () => props.rows,
    () => props.series,
    () => props.selectedIndex,
    () => props.unit,
    () => props.bars,
    () => props.loading,
    () => props.errorText,
  ],
  () => {
    void nextTick(() => void renderChart())
  },
)

watch([darkMode, themeConfig], () => {
  void nextTick(() => void renderChart())
})

watch(
  () => props.transitioning,
  (active) => {
    if (active) return
    if (pendingRender) {
      pendingRender = false
      void nextTick(() => void renderChart())
    }
    if (pendingResize) {
      pendingResize = false
      scheduleResize()
    }
  },
)

onMounted(() => {
  void renderChart()
})

onBeforeUnmount(() => {
  disposed = true
  disposeChart()
})
</script>

<template>
  <div class="relative w-full select-none">
    <div
      v-if="loading"
      class="flex h-[22rem] flex-col items-center justify-center gap-[.8rem] rounded-[.8rem] border border-line bg-fill-2 text-xs text-secondary"
      role="status"
    >
      <n-spin size="small" />
      <span>正在加载图表数据…</span>
    </div>

    <div
      v-else-if="errorText"
      class="flex h-[22rem] flex-col items-center justify-center gap-[.6rem] rounded-[.8rem] border border-line bg-fill-2 px-[1.6rem] text-center text-xs text-error-text"
      role="alert"
    >
      <n-icon :size="18"><AlertCircleOutline /></n-icon>
      <span>{{ errorText }}</span>
    </div>

    <div
      v-else-if="!hasData"
      class="flex h-[22rem] flex-col items-center justify-center gap-[.6rem] rounded-[.8rem] border border-dashed border-line-strong bg-fill-2 px-[1.6rem] text-center text-xs text-secondary"
    >
      <n-icon :size="18" class="text-icon"><StatsChartOutline /></n-icon>
      <span>{{ emptyText }}</span>
    </div>

    <div
      v-else
      ref="canvasRef"
      class="bench-chart-canvas h-[22rem] w-full rounded-[.6rem] outline-none"
      :class="{ 'bench-chart-canvas--transitioning': transitioning }"
      tabindex="0"
      role="img"
      :aria-label="ariaLabel"
      @keydown.left.prevent="stepSelection(-1)"
      @keydown.right.prevent="stepSelection(1)"
    />
  </div>
</template>

<style scoped lang="scss">
.bench-chart-canvas:focus-visible {
  outline: .2rem solid var(--c-primary-edge);
  outline-offset: .2rem;
}

.bench-chart-canvas--transitioning {
  :deep(canvas) {
    width: 100% !important;
  }
}
</style>
