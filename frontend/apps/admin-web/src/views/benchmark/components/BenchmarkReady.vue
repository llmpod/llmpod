<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronForwardOutline } from '@vicons/ionicons5'
import {
  agentLoad,
  buildPlanningSummary,
  formatCompactToken,
  formatDuration,
  formatNumber,
  MODE_NAMES,
  MODE_TAG_MAP,
  MODEL_PROFILES,
  validateBenchmarkConfig,
  type BenchmarkConfig,
} from '../useStore'

const props = defineProps<{
  config: BenchmarkConfig
  running: boolean
}>()

const emit = defineEmits<{
  preview: []
}>()

const detailOpen = ref(false)

watch(
  () => props.config.model,
  () => {
    detailOpen.value = false
  },
)

const profile = computed(() => MODEL_PROFILES[props.config.model])
const modeLabel = computed(() => MODE_NAMES[props.config.mode])
const modeTag = computed(() => MODE_TAG_MAP[props.config.mode])
const validationError = computed(() => validateBenchmarkConfig(props.config))
const plan = computed(() => buildPlanningSummary(props.config))
const agentEstimate = computed(() => agentLoad(props.config))

// === 阶梯压力 SVG 负载曲线数据 ===
const SVG_W = 760
const SVG_H = 228
const PAD_L = 42
const PAD_R = 16
const PAD_T = 24
const PAD_B = 34
const PLOT_H = SVG_H - PAD_T - PAD_B

function niceCeil(value: number): number {
  const raw = Math.max(2, value * 1.12)
  const magnitude = Math.pow(10, Math.floor(Math.log10(raw / 2)))
  const stepUnit = [1, 1.5, 2, 2.5, 4, 5, 7.5, 10].find((step) => step >= raw / 2 / magnitude) ?? 10
  return stepUnit * magnitude * 2
}

function formatPreviewToken(tokens: number): string {
  if (tokens >= 1000) {
    const k = tokens / 1000
    return `${Number.isInteger(k) ? k : k.toFixed(1)}K`
  }
  return String(tokens)
}

const rampMaxAxis = computed(() => {
  const stages = plan.value?.stages ?? []
  const peak = stages[stages.length - 1]?.value || 1
  return niceCeil(peak)
})

const rampBars = computed(() => {
  const stages = plan.value?.stages ?? []
  if (!stages.length) return []
  const count = Math.min(8, stages.length)
  const pickedList = Array.from({ length: count }, (_, idx) =>
    stages[Math.round((idx * (stages.length - 1)) / Math.max(1, count - 1))]!,
  )
  const maxAxis = rampMaxAxis.value
  const plotW = SVG_W - PAD_L - PAD_R
  const stepW = plotW / count
  const barW = Math.min(58, Math.max(18, stepW * 0.54))

  return pickedList.map((stage, idx) => {
    const height = Math.max(10, (stage.value / maxAxis) * PLOT_H)
    const centerX = PAD_L + stepW * (idx + 0.5)
    return {
      index: stage.index,
      value: stage.value,
      isPeak: idx === count - 1,
      x: centerX - barW / 2,
      y: PAD_T + PLOT_H - height,
      width: barW,
      height,
      centerX,
    }
  })
})

const rampAxisTicks = computed(() => {
  const maxAxis = rampMaxAxis.value
  return [0, 0.5, 1].map((ratio) => ({
    value: Math.round(maxAxis * ratio),
    y: PAD_T + PLOT_H * (1 - ratio),
    isBase: ratio === 0,
  }))
})

// === 固定并发 SVG 时间线刻度 ===
const fixedSlots = computed(() => {
  const stepSec = props.config.duration / 8
  const plotW = SVG_W - PAD_L - PAD_R
  const slotW = plotW / 8
  const barW = Math.max(18, slotW - 10)
  const barH = PLOT_H * 0.58
  return Array.from({ length: 8 }, (_, idx) => ({
    idx,
    x: PAD_L + slotW * idx + (slotW - barW) / 2,
    y: PAD_T + PLOT_H - barH,
    width: barW,
    height: barH,
    centerX: PAD_L + slotW * (idx + 0.5),
    endLabel: formatDuration(Math.round(stepSec * (idx + 1))),
  }))
})

// === Agent 多轮上下文增长预览(按每轮预估输入 Token 绘柱) ===
const agentTurnBars = computed(() => {
  if (props.config.mode !== 'agent') return []
  const count = Math.min(10, props.config.turns)
  const rounds = Array.from({ length: count }, (_, idx) => {
    const roundIdx = Math.round((idx * (props.config.turns - 1)) / Math.max(1, count - 1))
    const estimate = agentLoad(props.config, roundIdx)
    return { round: roundIdx + 1, tokens: Math.round(estimate.input) }
  })
  const peak = Math.max(1, ...rounds.map((item) => item.tokens))
  const maxAxis = niceCeil(peak)
  const plotW = SVG_W - PAD_L - PAD_R
  const stepW = plotW / count
  const barW = Math.min(54, Math.max(16, stepW * 0.52))

  return rounds.map((item, idx) => {
    const height = Math.max(12, (item.tokens / maxAxis) * PLOT_H)
    const centerX = PAD_L + stepW * (idx + 0.5)
    return {
      round: item.round,
      tokens: item.tokens,
      label: formatPreviewToken(item.tokens),
      isLast: idx === count - 1,
      x: centerX - barW / 2,
      y: PAD_T + PLOT_H - height,
      width: barW,
      height,
      centerX,
    }
  })
})

const metricsFooter = computed(() => [
  {
    label: '首 Token 延迟',
    detail: props.config.stream ? 'P50 / P90 / P95 / P99' : '非流式不采集',
    disabled: !props.config.stream,
    dotClass: 'bench-dot--blue',
  },
  {
    label: '平均生成速度',
    detail: !props.config.stream
      ? '非流式不采集'
      : props.config.output < 2
        ? '输出不足 2 Token 不采集'
        : 'tok/s',
    disabled: !props.config.stream || props.config.output < 2,
    dotClass: 'bench-dot--primary',
  },
  {
    label: '输出吞吐量',
    detail: 'tok/s',
    disabled: false,
    dotClass: 'bench-dot--teal',
  },
  {
    label: '对话并发峰值',
    detail: '各时段峰值',
    disabled: false,
    dotClass: 'bench-dot--warning',
  },
])
</script>

<template>
  <div class="bench-ready flex flex-1 flex-col rounded-[.8rem] bg-fill-1">
    <!-- 顶部栏: 目标模型 + 模式 + 状态 + 轻量操作 -->
    <header class="flex flex-wrap items-center justify-between gap-[1.2rem] border-b border-line px-[2.4rem] py-[1.4rem]">
      <div class="flex min-w-0 flex-wrap items-center gap-[.8rem]">
        <h2 class="m-0 truncate text-lg font-semibold leading-snug text-strong">
          {{ profile.id }}
        </h2>
        <n-tag size="small" :bordered="false" :type="profile.source === '本地部署' ? 'primary' : 'info'">
          {{ profile.source }}
        </n-tag>
        <n-tag size="small" :bordered="false" :type="modeTag.type" :color="modeTag.color">
          {{ modeLabel }}
        </n-tag>
        <n-tag size="small" :bordered="false">待开始</n-tag>
      </div>

      <div class="flex items-center gap-[.8rem]">
        <button
          type="button"
          class="inline-flex cursor-pointer items-center gap-[.4rem] border-0 bg-transparent px-[.6rem] py-[.3rem] text-xs text-secondary transition-colors hover:text-strong"
          :aria-expanded="detailOpen"
          @click="detailOpen = !detailOpen"
        >
          <n-icon :size="14" class="transition-transform duration-200" :class="{ 'rotate-90': detailOpen }">
            <ChevronForwardOutline />
          </n-icon>
          <span>{{ profile.detailLabel }}</span>
        </button>
        <n-button
          size="small"
          :disabled="Boolean(validationError) || running"
          @click="emit('preview')"
        >
          查看报告
        </n-button>
      </div>
    </header>

    <!-- 模型硬件规格: 干净无框网格排版 -->
    <section class="border-b border-line px-[2.4rem] py-[1.6rem]">
      <dl class="m-0 grid grid-cols-2 gap-x-[2.4rem] gap-y-[1.4rem] sm:grid-cols-3 xl:grid-cols-6">
        <div v-for="[label, value] in profile.fields" :key="label" class="min-w-0">
          <dt class="text-xs text-secondary">{{ label }}</dt>
          <dd class="m-0 mt-[.35rem] truncate text-sm font-medium text-strong tabular-nums">
            {{ value }}
          </dd>
        </div>
      </dl>

      <dl
        v-if="detailOpen"
        class="m-0 mt-[1.6rem] grid grid-cols-2 gap-x-[2.4rem] gap-y-[1.2rem] border-t border-dashed border-line-strong pt-[1.4rem] sm:grid-cols-4"
      >
        <div v-for="[label, value] in profile.details" :key="label" class="min-w-0">
          <dt class="text-xs text-secondary">{{ label }}</dt>
          <dd class="m-0 mt-[.3rem] truncate text-xs text-default tabular-nums">
            {{ value ?? '未提供' }}
          </dd>
        </div>
      </dl>
    </section>

    <!-- 主体计划区: 弹性填充大屏剩余高度 -->
    <section class="flex flex-1 flex-col px-[2.4rem] py-[2rem]">
      <div class="flex flex-wrap items-baseline justify-between gap-[1rem]">
        <span class="text-sm font-semibold text-strong">本次测试计划</span>
        <span v-if="plan?.caption" class="text-xs text-secondary tabular-nums">
          {{ plan.caption }}
        </span>
        <span
          v-else-if="config.mode === 'agent'"
          class="text-xs text-secondary tabular-nums"
        >
          每会话 {{ agentEstimate.requestsPerSession }} 次模型请求
          <template v-if="config.tools">
            · 计划 {{ formatNumber(agentEstimate.plannedTools) }} 次工具调用
          </template>
        </span>
      </div>

      <n-alert v-if="validationError" type="error" :bordered="false" class="mt-[1.4rem]">
        {{ validationError }}
      </n-alert>

      <template v-else-if="plan">
        <!-- 横向无框指标带(以竖向细线分隔，摒弃套娃小卡) -->
        <div
          class="mt-[1.6rem] grid grid-cols-2 gap-y-[1.4rem] border-y border-line py-[1.6rem]"
          :class="plan.stats.length === 4 ? 'sm:grid-cols-4 sm:divide-x sm:divide-line' : 'sm:grid-cols-3 sm:divide-x sm:divide-line'"
        >
          <div
            v-for="([label, value], idx) in plan.stats"
            :key="label"
            :class="idx > 0 ? 'sm:pl-[2rem]' : ''"
          >
            <div class="text-xs text-secondary">{{ label }}</div>
            <div class="mt-[.45rem] text-[2.2rem] font-semibold leading-tight text-strong tabular-nums">
              {{ value }}
            </div>
          </div>
        </div>

        <!-- 负载计划可视化(随大屏高度自然舒展，保持克制矢量图表风格) -->
        <div class="mt-[2rem] flex flex-1 flex-col justify-between gap-[1rem]">
          <div class="flex items-center justify-between text-xs text-secondary">
            <span>
              {{
                config.mode === 'ramp'
                  ? '计划并发阶梯'
                  : config.mode === 'fixed'
                    ? '采样窗口并发分布'
                    : '各轮次预估输入上下文'
              }}
            </span>
            <span class="tabular-nums text-tertiary">
              {{
                config.mode === 'agent'
                  ? `初始 ${formatCompactToken(config.context)} · 单位 Token`
                  : '单位：并发会话数'
              }}
            </span>
          </div>

          <!-- 负载模式切换平滑淡入淡出 -->
          <Transition name="bench-mode-fade" mode="out-in" :duration="160">
            <!-- 1) 阶梯压力 SVG -->
            <div
              v-if="config.mode === 'ramp' && rampBars.length"
              key="ramp"
              class="flex flex-1 items-center"
            >
              <svg
                :viewBox="`0 0 ${SVG_W} ${SVG_H}`"
                class="bench-ready-svg block w-full"
                role="img"
                aria-label="计划并发数，非实测数据"
              >
                <g v-for="tick in rampAxisTicks" :key="tick.value">
                  <line
                    :x1="PAD_L"
                    :x2="SVG_W - PAD_R"
                    :y1="tick.y"
                    :y2="tick.y"
                    :class="tick.isBase ? 'bench-axis-base' : 'bench-axis-grid'"
                    :stroke-dasharray="tick.isBase ? undefined : '3 3'"
                  />
                  <text
                    :x="PAD_L - 8"
                    :y="tick.y + 4"
                    text-anchor="end"
                    class="bench-svg-label"
                  >
                    {{ tick.value }}
                  </text>
                </g>

                <g v-for="bar in rampBars" :key="bar.index">
                  <rect
                    :x="bar.x"
                    :y="bar.y"
                    :width="bar.width"
                    :height="bar.height"
                    rx="3"
                    :class="bar.isPeak ? 'bench-bar-peak' : 'bench-bar-step'"
                  />
                  <text
                    :x="bar.centerX"
                    :y="bar.y - 6"
                    text-anchor="middle"
                    :class="bar.isPeak ? 'bench-svg-val--peak' : 'bench-svg-val'"
                  >
                    {{ bar.value }}
                  </text>
                  <text
                    :x="bar.centerX"
                    :y="SVG_H - 12"
                    text-anchor="middle"
                    class="bench-svg-label"
                  >
                    第 {{ bar.index + 1 }} 级
                  </text>
                </g>
              </svg>
            </div>

            <!-- 2) 固定并发 SVG -->
            <div
              v-else-if="config.mode === 'fixed'"
              key="fixed"
              class="flex flex-1 items-center"
            >
              <svg
                :viewBox="`0 0 ${SVG_W} ${SVG_H}`"
                class="bench-ready-svg block w-full"
                role="img"
                aria-label="固定并发采样窗口分布"
              >
                <line
                  :x1="PAD_L"
                  :x2="SVG_W - PAD_R"
                  :y1="PAD_T + PLOT_H"
                  :y2="PAD_T + PLOT_H"
                  class="bench-axis-base"
                />
                <line
                  :x1="PAD_L"
                  :x2="SVG_W - PAD_R"
                  :y1="PAD_T + PLOT_H * 0.42"
                  :y2="PAD_T + PLOT_H * 0.42"
                  class="bench-axis-grid"
                  stroke-dasharray="3 3"
                />
                <text
                  :x="PAD_L - 8"
                  :y="PAD_T + PLOT_H * 0.42 + 4"
                  text-anchor="end"
                  class="bench-svg-label"
                >
                  {{ config.concurrency }}
                </text>
                <text
                  :x="PAD_L - 8"
                  :y="PAD_T + PLOT_H + 4"
                  text-anchor="end"
                  class="bench-svg-label"
                >
                  0
                </text>

                <g v-for="slot in fixedSlots" :key="slot.idx">
                  <rect
                    :x="slot.x"
                    :y="slot.y"
                    :width="slot.width"
                    :height="slot.height"
                    rx="3"
                    class="bench-bar-teal"
                  />
                  <text
                    :x="slot.centerX"
                    :y="SVG_H - 12"
                    text-anchor="middle"
                    class="bench-svg-label"
                  >
                    {{ slot.endLabel }}
                  </text>
                </g>
              </svg>
            </div>

            <!-- 3) Agent 多轮上下文增长 SVG -->
            <div
              v-else-if="config.mode === 'agent' && agentTurnBars.length"
              key="agent"
              class="flex flex-1 items-center"
            >
              <svg
                :viewBox="`0 0 ${SVG_W} ${SVG_H}`"
                class="bench-ready-svg block w-full"
                role="img"
                aria-label="Coding Agent 各轮预估上下文长度"
              >
                <line
                  :x1="PAD_L"
                  :x2="SVG_W - PAD_R"
                  :y1="PAD_T + PLOT_H"
                  :y2="PAD_T + PLOT_H"
                  class="bench-axis-base"
                />
                <line
                  :x1="PAD_L"
                  :x2="SVG_W - PAD_R"
                  :y1="PAD_T + PLOT_H * 0.5"
                  :y2="PAD_T + PLOT_H * 0.5"
                  class="bench-axis-grid"
                  stroke-dasharray="3 3"
                />
                <g v-for="bar in agentTurnBars" :key="bar.round">
                  <rect
                    :x="bar.x"
                    :y="bar.y"
                    :width="bar.width"
                    :height="bar.height"
                    rx="3"
                    :class="bar.isLast ? 'bench-bar-peak' : 'bench-bar-step'"
                  />
                  <text
                    :x="bar.centerX"
                    :y="bar.y - 6"
                    text-anchor="middle"
                    :class="bar.isLast ? 'bench-svg-val--peak' : 'bench-svg-val'"
                  >
                    {{ bar.label }}
                  </text>
                  <text
                    :x="bar.centerX"
                    :y="SVG_H - 12"
                    text-anchor="middle"
                    class="bench-svg-label"
                  >
                    第 {{ bar.round }} 轮
                  </text>
                </g>
              </svg>
            </div>
          </Transition>
        </div>
      </template>
    </section>

    <!-- 底部安静指标栏: 单行收口，无套娃小卡 -->
    <footer class="mt-auto flex flex-wrap items-center justify-between gap-x-[2rem] gap-y-[.8rem] border-t border-line px-[2.4rem] py-[1.4rem] text-xs">
      <span class="font-medium text-secondary">采集指标</span>
      <div class="flex flex-wrap items-center gap-x-[2rem] gap-y-[.6rem]">
        <span
          v-for="item in metricsFooter"
          :key="item.label"
          class="inline-flex items-center gap-[.6rem]"
          :class="item.disabled ? 'text-tertiary' : 'text-default'"
        >
          <i class="inline-block h-[.6rem] w-[.6rem] rounded-full" :class="item.dotClass" />
          <span :class="{ 'line-through': item.disabled }">{{ item.label }}</span>
          <span class="text-secondary">{{ item.detail }}</span>
        </span>
      </div>
    </footer>
  </div>
</template>

<style scoped lang="scss">
.bench-ready-svg {
  max-height: 34rem;
}

.bench-mode-fade-enter-active,
.bench-mode-fade-leave-active {
  transition: opacity 0.16s ease;
}

.bench-mode-fade-enter-from,
.bench-mode-fade-leave-to {
  opacity: 0;
}

.bench-axis-base {
  stroke: var(--c-line-strong);
  stroke-width: 1;
}

.bench-axis-grid {
  stroke: var(--c-line);
  stroke-width: 1;
}

.bench-svg-label {
  fill: var(--c-secondary);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.bench-svg-val {
  fill: var(--c-default);
  font-size: 11px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.bench-svg-val--peak {
  fill: var(--c-primary-text);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.bench-bar-step {
  fill: var(--c-primary-text);
  fill-opacity: 0.24;
}

.bench-bar-peak {
  fill: var(--c-primary-text);
  fill-opacity: 0.78;
}

.bench-bar-teal {
  fill: var(--c-accent-teal);
  fill-opacity: 0.42;
}

.bench-dot--primary {
  background: var(--c-primary-text);
}

.bench-dot--blue {
  background: var(--c-accent-blue);
}

.bench-dot--teal {
  background: var(--c-accent-teal);
}

.bench-dot--warning {
  background: rgb(var(--n-warning-color));
}
</style>
