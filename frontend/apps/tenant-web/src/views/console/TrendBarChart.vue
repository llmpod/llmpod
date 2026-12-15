<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'

const props = defineProps<{
  labels: string[]
  values: number[]
}>()

const containerRef = ref<HTMLElement>()
const width = ref(640)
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

const PAD = { top: 28, right: 16, bottom: 28, left: 48 }

function niceStep(rawMax: number, tickCount = 4): number {
  if (rawMax <= 0) return 1
  const rough = rawMax / tickCount
  const mag = 10 ** Math.floor(Math.log10(rough))
  const norm = rough / mag
  const step = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10
  return step * mag
}

function formatY(value: number): string {
  return value >= 10_000 ? `${value / 10_000}万` : String(value)
}

const layout = computed(() => {
  const plotW = Math.max(120, width.value - PAD.left - PAD.right)
  const plotH = height - PAD.top - PAD.bottom
  const count = props.labels.length
  const maxVal = props.values.reduce((m, v) => (v > m ? v : m), 0)
  const step = niceStep(maxVal, 4)
  const yMax = Math.max(step * 4, maxVal === 0 ? 4 : Math.ceil(maxVal / step) * step)
  const ticks: Array<{ value: number; label: string; y: number }> = []
  for (let v = 0; v <= yMax + 1e-9; v += step) {
    const val = Math.round(v)
    ticks.push({
      value: val,
      label: formatY(val),
      y: PAD.top + plotH - (val / yMax) * plotH,
    })
  }
  const slotW = count > 0 ? plotW / count : plotW
  const barW = Math.min(32, Math.max(8, slotW * 0.45))
  const bars = props.labels.map((label, idx) => {
    const value = props.values[idx] ?? 0
    const cx = PAD.left + slotW * (idx + 0.5)
    const barH = yMax > 0 ? (value / yMax) * plotH : 0
    return {
      idx,
      label,
      value,
      cx,
      x: cx - barW / 2,
      y: PAD.top + plotH - barH,
      w: barW,
      h: barH,
      slotX: PAD.left + slotW * idx,
      slotW,
    }
  })
  return { plotW, plotH, ticks, bars }
})

const activeBar = computed(() =>
  hoveredIndex.value !== null ? (layout.value.bars[hoveredIndex.value] ?? null) : null,
)

const tooltipStyle = computed(() => {
  const bar = activeBar.value
  if (!bar) return {}
  const left = Math.min(Math.max(bar.cx, 72), width.value - 72)
  return {
    left: `${left}px`,
    top: `${Math.max(8, bar.y - 44)}px`,
  }
})
</script>

<template>
  <div ref="containerRef" class="mini-bar-chart" @mouseleave="hoveredIndex = null">
    <svg
      :width="width"
      :height="height"
      :viewBox="`0 0 ${width} ${height}`"
      class="mini-bar-chart__svg"
      role="img"
      aria-label="近7日调用趋势柱状图"
    >
      <!-- 水平虚线网格 + Y 轴刻度 -->
      <g v-for="tick in layout.ticks" :key="tick.value">
        <line
          :x1="PAD.left"
          :x2="width - PAD.right"
          :y1="tick.y"
          :y2="tick.y"
          class="mini-bar-chart__grid"
          :stroke-dasharray="tick.value === 0 ? undefined : '4 4'"
        />
        <text :x="PAD.left - 8" :y="tick.y + 4" text-anchor="end" class="mini-bar-chart__axis">
          {{ tick.label }}
        </text>
      </g>

      <!-- 柱子与交互热区 -->
      <g v-for="bar in layout.bars" :key="bar.idx">
        <rect
          v-if="hoveredIndex === bar.idx"
          :x="bar.slotX"
          :y="PAD.top"
          :width="bar.slotW"
          :height="layout.plotH"
          class="mini-bar-chart__hover-band"
        />
        <rect
          :x="bar.x"
          :y="bar.y"
          :width="bar.w"
          :height="Math.max(0, bar.h)"
          rx="3"
          ry="3"
          class="mini-bar-chart__bar"
          :class="{ 'mini-bar-chart__bar--active': hoveredIndex === bar.idx }"
        />
        <text :x="bar.cx" :y="bar.y - 6" text-anchor="middle" class="mini-bar-chart__val">
          {{ bar.value }}
        </text>
        <text :x="bar.cx" :y="height - 8" text-anchor="middle" class="mini-bar-chart__axis">
          {{ bar.label }}
        </text>
        <rect
          :x="bar.slotX"
          :y="PAD.top"
          :width="bar.slotW"
          :height="layout.plotH"
          fill="transparent"
          class="cursor-pointer"
          @mouseenter="hoveredIndex = bar.idx"
        />
      </g>
    </svg>

    <div v-if="activeBar" class="mini-bar-chart__tooltip" :style="tooltipStyle">
      <div class="mini-bar-chart__tooltip-title">{{ activeBar.label }}</div>
      <div class="mini-bar-chart__tooltip-row">
        <span class="mini-bar-chart__dot" />
        <span>调用量</span>
        <strong class="tabular-nums">{{ activeBar.value.toLocaleString('zh-CN') }}</strong>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mini-bar-chart {
  position: relative;
  width: 100%;
  height: 300px;
  user-select: none;
}

.mini-bar-chart__svg {
  display: block;
  width: 100%;
  height: 100%;
}

.mini-bar-chart__grid {
  stroke: var(--c-line);
  stroke-width: 1;
}

.mini-bar-chart__axis {
  fill: var(--c-secondary);
  font-size: 12px;
}

.mini-bar-chart__val {
  fill: var(--c-secondary);
  font-size: 11px;
}

.mini-bar-chart__hover-band {
  fill: var(--c-fill-2);
}

.mini-bar-chart__bar {
  fill: var(--c-primary);
  transition: opacity 0.15s ease;
}

.mini-bar-chart__bar--active {
  opacity: 0.85;
}

.mini-bar-chart__tooltip {
  position: absolute;
  transform: translateX(-50%);
  pointer-events: none;
  z-index: 10;
  padding: 6px 10px;
  border-radius: 6px;
  background: var(--c-fill-1);
  border: 1px solid var(--c-line-strong);
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.12);
  font-size: 12px;
  color: var(--c-default);
  white-space: nowrap;
}

.mini-bar-chart__tooltip-title {
  font-weight: 600;
  color: var(--c-strong);
  margin-bottom: 2px;
}

.mini-bar-chart__tooltip-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.mini-bar-chart__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--c-primary);
}
</style>
