<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { formatGrouped, maxOf } from '@/analytics/format'

const props = defineProps<{
  labels: string[]
  today: number[]
  yesterday: number[]
}>()

const containerRef = ref<HTMLElement>()
const width = ref(720)
const height = 300
const hoveredIndex = ref<number | null>(null)

let resizeObserver: ResizeObserver | undefined
onMounted(() => {
  const el = containerRef.value
  if (!el) return
  if (el.clientWidth > 0) width.value = el.clientWidth
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver((entries) => {
      const nextWidth = Math.round(entries[0]?.contentRect.width ?? el.clientWidth)
      if (nextWidth > 0) width.value = nextWidth
    })
    resizeObserver.observe(el)
  }
})
onUnmounted(() => resizeObserver?.disconnect())

const PAD = { top: 36, right: 16, bottom: 28, left: 48 }

function niceStep(rawMax: number, tickCount = 4): number {
  if (rawMax <= 0) return 1
  const rough = rawMax / tickCount
  const mag = 10 ** Math.floor(Math.log10(rough))
  const norm = rough / mag
  const step = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10
  return step * mag
}

/** Catmull-Rom 样条转平滑三次贝塞尔 SVG 路径(对齐 ECharts smooth: true 且不超调底线)。 */
function buildSmoothPath(points: Array<{ x: number; y: number }>, minY: number, maxY: number): string {
  if (points.length === 0) return ''
  if (points.length === 1) return `M${points[0]!.x.toFixed(1)},${points[0]!.y.toFixed(1)}`
  const clampY = (y: number) => Math.min(maxY, Math.max(minY, y))
  let d = `M${points[0]!.x.toFixed(1)},${points[0]!.y.toFixed(1)}`
  for (let i = 0; i < points.length - 1; i += 1) {
    const p0 = points[Math.max(0, i - 1)]!
    const p1 = points[i]!
    const p2 = points[i + 1]!
    const p3 = points[Math.min(points.length - 1, i + 2)]!
    const cp1x = p1.x + (p2.x - p0.x) / 6
    const cp1y = clampY(p1.y + (p2.y - p0.y) / 6)
    const cp2x = p2.x - (p3.x - p1.x) / 6
    const cp2y = clampY(p2.y - (p3.y - p1.y) / 6)
    d += ` C${cp1x.toFixed(1)},${cp1y.toFixed(1)} ${cp2x.toFixed(1)},${cp2y.toFixed(1)} ${p2.x.toFixed(1)},${p2.y.toFixed(1)}`
  }
  return d
}

const layout = computed(() => {
  const plotW = Math.max(120, width.value - PAD.left - PAD.right)
  const plotH = height - PAD.top - PAD.bottom
  const bottomY = PAD.top + plotH
  const axisMax = Math.max(maxOf(props.today), maxOf(props.yesterday))
  const step = niceStep(axisMax, 4)
  const yMax = Math.max(step * 4, axisMax === 0 ? 4 : Math.ceil(axisMax / step) * step)

  const ticks: Array<{ value: number; label: string; y: number }> = []
  for (let v = 0; v <= yMax + 1e-9; v += step) {
    const val = Math.round(v)
    ticks.push({
      value: val,
      label: formatGrouped(val, axisMax),
      y: bottomY - (val / yMax) * plotH,
    })
  }

  const count = props.labels.length
  const xStep = count > 1 ? plotW / (count - 1) : 0
  const toPoint = (val: number, idx: number) => ({
    x: PAD.left + xStep * idx,
    y: bottomY - (yMax > 0 ? (val / yMax) * plotH : 0),
  })
  const todayPts = props.today.map(toPoint)
  const yesterdayPts = props.yesterday.map(toPoint)

  // 根据容器宽度自动计算不重叠的 X 轴刻度步长
  const maxLabels = Math.max(3, Math.floor(plotW / 56))
  const labelStride = Math.max(1, Math.ceil(count / maxLabels))
  const xTicks = props.labels
    .map((label, idx) => ({ idx, label, x: PAD.left + xStep * idx }))
    .filter(({ idx }) => idx % labelStride === 0 || idx === count - 1)

  return {
    plotW,
    plotH,
    bottomY,
    xStep,
    ticks,
    xTicks,
    todayPts,
    yesterdayPts,
    todayPath: buildSmoothPath(todayPts, PAD.top, bottomY),
    yesterdayPath: buildSmoothPath(yesterdayPts, PAD.top, bottomY),
  }
})

function onPointerMove(event: PointerEvent) {
  const el = containerRef.value
  const count = props.labels.length
  if (!el || count === 0) return
  const rect = el.getBoundingClientRect()
  const relX = event.clientX - rect.left - PAD.left
  if (relX < -8 || relX > layout.value.plotW + 8) {
    hoveredIndex.value = null
    return
  }
  const idx =
    count > 1 ? Math.round((relX / layout.value.plotW) * (count - 1)) : 0
  hoveredIndex.value = Math.min(count - 1, Math.max(0, idx))
}

const activePoint = computed(() => {
  const idx = hoveredIndex.value
  if (idx === null || idx >= props.labels.length) return null
  return {
    idx,
    label: props.labels[idx]!,
    todayVal: props.today[idx] ?? 0,
    yesterdayVal: props.yesterday[idx] ?? 0,
    x: layout.value.todayPts[idx]?.x ?? PAD.left,
    todayY: layout.value.todayPts[idx]?.y ?? layout.value.bottomY,
    yesterdayY: layout.value.yesterdayPts[idx]?.y ?? layout.value.bottomY,
  }
})

const tooltipStyle = computed(() => {
  const pt = activePoint.value
  if (!pt) return {}
  const placeLeft = pt.x > width.value - 150
  return {
    left: `${placeLeft ? Math.max(8, pt.x - 136) : Math.min(width.value - 136, pt.x + 12)}px`,
    top: `${Math.max(PAD.top, Math.min(pt.todayY, pt.yesterdayY) - 12)}px`,
  }
})
</script>

<template>
  <div
    ref="containerRef"
    class="mini-line-chart"
    @pointermove="onPointerMove"
    @pointerleave="hoveredIndex = null"
  >
    <!-- 右上角图例(与原 ECharts legend 位置与样式一致) -->
    <div class="mini-line-chart__legend">
      <span class="mini-line-chart__legend-item">
        <span class="mini-line-chart__swatch mini-line-chart__swatch--today" />
        今日
      </span>
      <span class="mini-line-chart__legend-item">
        <span class="mini-line-chart__swatch mini-line-chart__swatch--yesterday" />
        昨日同期
      </span>
    </div>

    <svg
      :width="width"
      :height="height"
      :viewBox="`0 0 ${width} ${height}`"
      class="mini-line-chart__svg"
      role="img"
      aria-label="调用趋势双线图"
    >
      <!-- 水平虚线网格 + Y 轴刻度 -->
      <g v-for="tick in layout.ticks" :key="tick.value">
        <line
          :x1="PAD.left"
          :x2="width - PAD.right"
          :y1="tick.y"
          :y2="tick.y"
          class="mini-line-chart__grid"
          :stroke-dasharray="tick.value === 0 ? undefined : '4 4'"
        />
        <text :x="PAD.left - 8" :y="tick.y + 4" text-anchor="end" class="mini-line-chart__axis">
          {{ tick.label }}
        </text>
      </g>

      <!-- X 轴刻度 -->
      <text
        v-for="tick in layout.xTicks"
        :key="tick.idx"
        :x="tick.x"
        :y="height - 8"
        text-anchor="middle"
        class="mini-line-chart__axis"
      >
        {{ tick.label }}
      </text>

      <!-- 昨日同期虚线 -->
      <path
        v-if="layout.yesterdayPath"
        :d="layout.yesterdayPath"
        fill="none"
        class="mini-line-chart__line-yesterday"
      />
      <!-- 今日主色实线 -->
      <path
        v-if="layout.todayPath"
        :d="layout.todayPath"
        fill="none"
        class="mini-line-chart__line-today"
      />

      <!-- 悬浮标尺与焦点圆点 -->
      <g v-if="activePoint">
        <line
          :x1="activePoint.x"
          :x2="activePoint.x"
          :y1="PAD.top"
          :y2="layout.bottomY"
          class="mini-line-chart__crosshair"
        />
        <circle :cx="activePoint.x" :cy="activePoint.yesterdayY" r="3.5" class="mini-line-chart__dot-yesterday" />
        <circle :cx="activePoint.x" :cy="activePoint.todayY" r="4" class="mini-line-chart__dot-today" />
      </g>
    </svg>

    <div v-if="activePoint" class="mini-line-chart__tooltip" :style="tooltipStyle">
      <div class="mini-line-chart__tooltip-title">{{ activePoint.label }}</div>
      <div class="mini-line-chart__tooltip-row">
        <span class="mini-line-chart__badge mini-line-chart__badge--today" />
        <span>今日</span>
        <strong class="ml-auto tabular-nums">{{ activePoint.todayVal.toLocaleString('zh-CN') }}</strong>
      </div>
      <div class="mini-line-chart__tooltip-row">
        <span class="mini-line-chart__badge mini-line-chart__badge--yesterday" />
        <span>昨日同期</span>
        <strong class="ml-auto tabular-nums">{{ activePoint.yesterdayVal.toLocaleString('zh-CN') }}</strong>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mini-line-chart {
  position: relative;
  width: 100%;
  height: 30rem;
  user-select: none;
}

.mini-line-chart__legend {
  position: absolute;
  top: 2px;
  right: 8px;
  display: flex;
  align-items: center;
  gap: 14px;
  font-size: 12px;
  color: var(--c-secondary);
  pointer-events: none;
}

.mini-line-chart__legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.mini-line-chart__swatch {
  width: 14px;
  height: 0;
  border-top-width: 2px;
}

.mini-line-chart__swatch--today {
  border-top-style: solid;
  border-top-color: var(--c-primary);
}

.mini-line-chart__swatch--yesterday {
  border-top-style: dashed;
  border-top-color: var(--c-secondary);
}

.mini-line-chart__svg {
  display: block;
  width: 100%;
  height: 100%;
}

.mini-line-chart__grid {
  stroke: var(--c-line);
  stroke-width: 1;
}

.mini-line-chart__axis {
  fill: var(--c-secondary);
  font-size: 12px;
}

.mini-line-chart__line-today {
  stroke: var(--c-primary);
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.mini-line-chart__line-yesterday {
  stroke: var(--c-secondary);
  stroke-width: 2;
  stroke-dasharray: 5 4;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.mini-line-chart__crosshair {
  stroke: var(--c-line-strong);
  stroke-width: 1;
  stroke-dasharray: 3 3;
}

.mini-line-chart__dot-today {
  fill: var(--c-primary);
  stroke: var(--c-fill-1);
  stroke-width: 1.5;
}

.mini-line-chart__dot-yesterday {
  fill: var(--c-secondary);
  stroke: var(--c-fill-1);
  stroke-width: 1.5;
}

.mini-line-chart__tooltip {
  position: absolute;
  pointer-events: none;
  z-index: 10;
  min-width: 124px;
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.12);
  font-size: 12px;
  color: var(--c-default);
}

.mini-line-chart__tooltip-title {
  font-weight: 600;
  color: var(--c-strong);
  margin-bottom: 4px;
}

.mini-line-chart__tooltip-row {
  display: flex;
  align-items: center;
  gap: 6px;
  line-height: 1.6;
}

.mini-line-chart__badge {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}

.mini-line-chart__badge--today {
  background: var(--c-primary);
}

.mini-line-chart__badge--yesterday {
  background: var(--c-secondary);
}
</style>
