<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronForwardOutline, RefreshOutline } from '@vicons/ionicons5'
import {
  agentLoad,
  buildModelProfile,
  buildPlanningSummary,
  CONTEXT_TEMPLATE_MARGIN,
  formatCompactToken,
  formatDuration,
  formatNumber,
  HEALTH_STATUS_LABELS,
  MODE_NAMES,
  MODE_TAG_MAP,
  PROTOCOL_LABELS,
  validateBenchmarkConfig,
  type BenchmarkConfig,
  type BenchmarkModelSnapshot,
} from '../useStore'

const props = defineProps<{
  config: BenchmarkConfig
  model: BenchmarkModelSnapshot | null
  modelsLoading: boolean
  modelsError: string
}>()

const emit = defineEmits<{
  'retry-models': []
}>()

const detailOpen = ref(false)

watch(
  () => props.model?.route_id,
  () => {
    detailOpen.value = false
  },
)

const profile = computed(() => (props.model ? buildModelProfile(props.model) : null))
const modeLabel = computed(() => MODE_NAMES[props.config.mode])
const modeTag = computed(() => MODE_TAG_MAP[props.config.mode])
const planError = computed(() =>
  validateBenchmarkConfig(props.config, undefined, { allowEmptyModel: true }),
)
const contextBudget = computed(() => {
  const input = Math.max(0, props.config.context || 0)
  const output = Math.max(0, props.config.output || 0)
  const required = input + output + CONTEXT_TEMPLATE_MARGIN
  const limit = props.model?.executable_context ?? null
  const exceeded = limit != null && required > limit
  const ratio = limit != null && limit > 0 ? required / limit : null
  const denominator = limit != null && limit > 0 ? Math.max(limit, required) : Math.max(1, required)
  const inputPct = Math.min(100, (input / denominator) * 100)
  const outputPct = Math.min(100 - inputPct, (output / denominator) * 100)
  const marginPct = Math.min(100 - inputPct - outputPct, (CONTEXT_TEMPLATE_MARGIN / denominator) * 100)
  return {
    input,
    output,
    required,
    limit,
    exceeded,
    ratio,
    ratioText: ratio == null ? '未登记上限' : `${formatNumber(ratio * 100, ratio * 100 >= 100 ? 0 : 1)}%`,
    inputPct,
    outputPct,
    marginPct,
    source: props.model?.context_source || '未登记',
  }
})

const gatewaySummaryItems = computed(() => {
  const model = props.model
  if (!model) return []
  const gw = model.gateway
  const timeoutText =
    gw && (gw.upstream_ttfb_timeout_seconds != null || gw.upstream_nonstream_timeout_seconds != null)
      ? `${gw.upstream_ttfb_timeout_seconds ?? '—'}s / ${gw.upstream_nonstream_timeout_seconds ?? '—'}s`
      : '—'
  const circuitText =
    gw && (gw.upstream_failure_threshold != null || gw.upstream_cooldown_seconds != null)
      ? `失败 ${gw.upstream_failure_threshold ?? '—'} 次冷却 ${gw.upstream_cooldown_seconds ?? '—'}s`
      : '—'
  const failoverText = model.failover_enabled
    ? `开启（最多 ${model.failover_max_retries} 次）`
    : '关闭'
  const affinityText = gw ? (gw.affinity_enabled ? '开启' : '关闭') : '—'
  return [
    { label: '首字节 / 非流式超时', value: timeoutText },
    { label: '上游熔断', value: circuitText },
    { label: '故障切换', value: failoverText },
    { label: '会话亲和', value: affinityText },
  ]
})

const bindingsPreview = computed(() => {
  const list = props.model?.bindings ?? []
  const maxVisible = 4
  const items = list.slice(0, maxVisible).map((binding) => {
    const protocol = PROTOCOL_LABELS[binding.protocol] ?? binding.protocol
    const healthLabel = HEALTH_STATUS_LABELS[binding.health_status] ?? binding.health_status
    const healthClass =
      binding.health_status === 'healthy'
        ? 'bench-health--ok'
        : binding.health_status === 'degraded'
          ? 'bench-health--warn'
          : 'bench-health--down'
    const statusText = binding.benchmarkable
      ? '可压测'
      : !binding.binding_enabled || !binding.endpoint_enabled
        ? '已停用'
        : '非 OpenAI'
    return {
      id: binding.endpoint_id,
      name: binding.name,
      benchmarkable: binding.benchmarkable,
      statusText,
      healthLabel,
      healthClass,
      meta: `${protocol} · 权重 ${binding.weight} · 优先级 ${binding.priority}`,
    }
  })
  return {
    items,
    overflowCount: Math.max(0, list.length - maxVisible),
  }
})

const contextLimitExceeded = computed(() => contextBudget.value.exceeded)
const plan = computed(() => buildPlanningSummary(props.config))
const agentEstimate = computed(() => agentLoad(props.config))

const sourceTagType = computed<'primary' | 'info' | 'warning'>(() => {
  if (!profile.value) return 'info'
  if (profile.value.sourceType === 'local') return 'primary'
  if (profile.value.sourceType === 'mixed') return 'warning'
  return 'info'
})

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

// === 阶梯压力 CSS Flex 阶梯数据（100% 铺满容器宽度，不随宽屏等比缩窄） ===
const rampSteps = computed(() => {
  const stages = plan.value?.stages ?? []
  if (!stages.length) return []
  const count = Math.min(10, stages.length)
  const pickedList =
    stages.length <= 10
      ? stages
      : Array.from({ length: count }, (_, idx) =>
          stages[Math.round((idx * (stages.length - 1)) / Math.max(1, count - 1))]!,
        )
  const peak = Math.max(1, pickedList[pickedList.length - 1]?.value ?? 1)
  const minPct = pickedList.length === 1 ? 56 : 14
  const stageSec = props.config.stageTime

  const heights = pickedList.map((stage) =>
    pickedList.length === 1 ? minPct : minPct + (stage.value / peak) * (100 - minPct),
  )

  return pickedList.map((stage, idx) => {
    const heightPct = heights[idx]!
    const prevHeightPct = idx > 0 ? heights[idx - 1]! : 0
    const riserPct =
      idx > 0 && heightPct > prevHeightPct
        ? ((heightPct - prevHeightPct) / heightPct) * 100
        : 0
    const ratio = pickedList.length === 1 ? 1 : idx / (pickedList.length - 1)
    const startSec = stage.index * stageSec
    const endSec = (stage.index + 1) * stageSec
    return {
      index: stage.index,
      value: stage.value,
      isFirst: idx === 0,
      isPeak: idx === pickedList.length - 1,
      heightPct: Number(heightPct.toFixed(2)),
      riserPct: Number(riserPct.toFixed(2)),
      fillAlpha: Number((0.06 + ratio * 0.16).toFixed(3)),
      timeRangeText: `${startSec}–${endSec}s`,
    }
  })
})

// === 固定并发 SVG 时间线刻度 ===
const fixedSlots = computed(() => {
  const duration =
    Number.isFinite(props.config.duration) && props.config.duration > 0 ? props.config.duration : 1
  const count = Math.min(8, Math.max(1, Math.ceil(duration / 10)))
  const stepSec = duration / count
  const plotW = SVG_W - PAD_L - PAD_R
  const slotW = plotW / count
  const barW = Math.max(18, slotW - 10)
  const barH = PLOT_H * 0.58
  return Array.from({ length: count }, (_, idx) => ({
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
  if (
    props.config.mode !== 'agent' ||
    !Number.isFinite(props.config.turns) ||
    props.config.turns < 1
  ) {
    return []
  }
  const turns = Math.floor(props.config.turns)
  const count = Math.min(10, turns)
  const rounds = Array.from({ length: count }, (_, idx) => {
    const roundIdx = Math.round((idx * (turns - 1)) / Math.max(1, count - 1))
    const estimate = agentLoad(props.config, roundIdx)
    const tokens = Number.isFinite(estimate.input) ? Math.round(estimate.input) : 0
    return { round: roundIdx + 1, tokens }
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
    <!-- 模型目录加载态 / 失败态 / 空态 -->
    <div
      v-if="modelsLoading && !profile"
      class="flex flex-1 flex-col items-center justify-center gap-[1.2rem] px-[2.4rem] py-[6rem]"
    >
      <n-spin size="medium" />
      <span class="text-xs text-secondary">正在加载可压测模型目录…</span>
    </div>

    <div
      v-else-if="modelsError && !profile"
      class="flex flex-1 flex-col items-center justify-center gap-[1.2rem] px-[2.4rem] py-[6rem] text-center"
    >
      <div class="text-sm font-medium text-strong">模型目录加载失败</div>
      <div class="max-w-[40rem] text-xs text-secondary">{{ modelsError }}</div>
      <n-button size="small" @click="emit('retry-models')">
        <template #icon>
          <n-icon :size="14"><RefreshOutline /></n-icon>
        </template>
        重新加载
      </n-button>
    </div>

    <div
      v-else-if="!profile"
      class="flex flex-1 flex-col items-center justify-center gap-[1rem] px-[2.4rem] py-[6rem] text-center"
    >
      <div class="text-sm font-medium text-strong">暂无已发布的文本模型</div>
      <div class="text-xs text-secondary">请先在「发布中心」发布文本模型并绑定可用 OpenAI 协议端点。</div>
      <n-button size="small" @click="emit('retry-models')">
        <template #icon>
          <n-icon :size="14"><RefreshOutline /></n-icon>
        </template>
        刷新目录
      </n-button>
    </div>

    <template v-else>
      <!-- 顶部栏: 目标模型 + 来源 + 模式 + 状态 -->
      <header class="flex flex-wrap items-center justify-between gap-[1.2rem] border-b border-line px-[2.4rem] py-[1.4rem]">
        <div class="flex min-w-0 flex-wrap items-center gap-[.8rem]">
          <h2 class="m-0 truncate text-lg font-semibold leading-snug text-strong">
            {{ profile.name }}
          </h2>
          <n-tag size="small" :bordered="false" :type="sourceTagType">
            {{ profile.source }}
          </n-tag>
          <n-tag size="small" :bordered="false" :type="modeTag.type" :color="modeTag.color">
            {{ modeLabel }}
          </n-tag>
          <n-tag v-if="!profile.benchmarkable" size="small" :bordered="false" type="warning">
            不可压测
          </n-tag>
          <n-tag v-else size="small" :bordered="false">待开始</n-tag>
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
        </div>
      </header>

      <!-- 模型快照规格: 宽屏下按内容自然分配列宽，避免长 GPU 型号被等分列截断 -->
      <section class="border-b border-line px-[2.4rem] py-[1.6rem]">
        <dl class="m-0 grid grid-cols-2 gap-x-[2.4rem] gap-y-[1.4rem] sm:grid-cols-3 xl:flex xl:flex-wrap xl:items-start xl:justify-between">
          <div v-for="[label, value] in profile.fields" :key="label" class="min-w-0">
            <dt class="text-xs text-secondary">{{ label }}</dt>
            <dd class="m-0 mt-[.35rem] truncate text-sm font-medium text-strong tabular-nums" :title="value">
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
            <dd
              class="m-0 mt-[.3rem] truncate text-xs text-default tabular-nums"
              :title="value ?? '—'"
            >
              {{ value ?? '—' }}
            </dd>
          </div>
        </dl>
      </section>

      <!-- 主体计划区: 弹性填充大屏剩余高度 -->
      <section class="flex flex-1 flex-col px-[2.4rem] py-[2rem]">
        <div class="flex flex-wrap items-center justify-between gap-[1rem]">
          <div class="flex flex-wrap items-center gap-[.8rem]">
            <span class="text-sm font-semibold text-strong">本次测试计划</span>
            <n-tag
              v-if="contextLimitExceeded && !planError"
              size="small"
              type="error"
              :bordered="false"
            >
              超出上下文上限
            </n-tag>
          </div>
          <span v-if="plan?.caption" class="text-xs text-secondary tabular-nums">
            {{ plan.caption }}
          </span>
          <span
            v-else-if="config.mode === 'agent' && !planError"
            class="text-xs text-secondary tabular-nums"
          >
            每会话 {{ agentEstimate.requestsPerSession }} 次模型请求
            <template v-if="config.tools">
              · 计划 {{ formatNumber(agentEstimate.plannedTools) }} 次工具调用
            </template>
          </span>
        </div>

        <n-alert v-if="planError" type="error" :bordered="false" class="mt-[1.4rem]">
          {{ planError }}
        </n-alert>

        <template v-else-if="plan">
          <!-- 横向无框指标带 -->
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
              <div class="mt-[.45rem] text-2xl font-semibold leading-tight text-strong tabular-nums">
                {{ value }}
              </div>
            </div>
          </div>

          <!-- 负载计划可视化（占满中部弹性空间，在 16rem–24rem 区间平滑舒展，保证底栏摘要紧贴页脚） -->
          <div class="mt-[1.8rem] flex flex-1 flex-col gap-[1rem]">
            <div class="flex shrink-0 items-center justify-between text-xs text-secondary">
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

            <Transition name="bench-mode-fade" mode="out-in" :duration="160">
              <!-- 1) 阶梯压力：全宽 CSS Flex 连续阶梯（宽屏零左右留白、随视口在 16rem–24rem 区间舒展） -->
              <div
                v-if="config.mode === 'ramp' && rampSteps.length"
                key="ramp"
                class="flex flex-1 flex-col justify-center"
                role="img"
                aria-label="计划并发阶梯，非实测数据"
              >
                <div class="bench-stair-canvas grid min-h-[16rem] max-h-[24rem] w-full flex-1 auto-cols-fr grid-flow-col border-b border-line-strong pt-[2.4rem]">
                  <div
                    v-for="step in rampSteps"
                    :key="step.index"
                    class="relative flex h-full min-w-0 items-end"
                  >
                    <div
                      class="bench-stair-step relative w-full"
                      :class="{ 'bench-stair-step--next': !step.isFirst }"
                      :style="{
                        height: `${step.heightPct}%`,
                        '--bench-step-alpha': String(step.fillAlpha),
                      }"
                    >
                      <span
                        class="pointer-events-none absolute inset-x-0 bottom-[calc(100%+.5rem)] text-center text-xs leading-none tabular-nums"
                        :class="step.isPeak ? 'font-semibold text-primary' : 'font-medium text-default'"
                      >
                        {{ step.value }}
                      </span>
                      <span
                        v-if="step.riserPct > 0"
                        class="bench-stair-riser-bar"
                        :style="{ height: `calc(${step.riserPct}% + .2rem)` }"
                      />
                    </div>
                  </div>
                </div>

                <div class="flex w-full shrink-0">
                  <div
                    v-for="step in rampSteps"
                    :key="`axis-${step.index}`"
                    class="bench-stair-tick relative flex min-w-0 flex-1 flex-col items-center pt-[.7rem]"
                    :class="{ 'bench-stair-tick--last': step.isPeak }"
                  >
                    <span class="truncate text-xs leading-tight text-secondary tabular-nums">
                      第 {{ step.index + 1 }} 级
                    </span>
                    <span class="mt-[.15rem] truncate text-xs leading-tight text-tertiary tabular-nums">
                      {{ step.timeRangeText }}
                    </span>
                  </div>
                </div>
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
                    class="bench-svg-label text-xs"
                  >
                    {{ config.concurrency }}
                  </text>
                  <text
                    :x="PAD_L - 8"
                    :y="PAD_T + PLOT_H + 4"
                    text-anchor="end"
                    class="bench-svg-label text-xs"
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
                      class="bench-svg-label text-xs"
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
                      class="text-xs"
                      :class="bar.isLast ? 'bench-svg-val--peak' : 'bench-svg-val'"
                    >
                      {{ bar.label }}
                    </text>
                    <text
                      :x="bar.centerX"
                      :y="SVG_H - 12"
                      text-anchor="middle"
                      class="bench-svg-label text-xs"
                    >
                      第 {{ bar.round }} 轮
                    </text>
                  </g>
                </svg>
              </div>
            </Transition>
          </div>

          <!-- 上下文容量预算、网关策略与路由绑定端点：紧贴底栏，消除大屏底部空白 -->
          <div class="mt-[2rem] flex shrink-0 flex-col gap-[1.6rem] border-t border-line pt-[1.8rem]">
            <div class="grid grid-cols-1 gap-x-[3.2rem] gap-y-[1.6rem] xl:grid-cols-2">
              <!-- 上下文容量预算条 -->
              <div class="flex flex-col gap-[.8rem]">
                <div class="flex flex-wrap items-baseline justify-between gap-[.8rem]">
                  <span class="text-xs font-medium text-strong">单次请求上下文预算</span>
                  <span
                    class="text-xs tabular-nums"
                    :class="contextBudget.exceeded ? 'font-medium text-error-text' : 'text-secondary'"
                  >
                    {{ formatNumber(contextBudget.required) }}
                    <template v-if="contextBudget.limit != null">
                      / {{ formatNumber(contextBudget.limit) }} Token（{{ contextBudget.ratioText }}）
                    </template>
                    <template v-else>
                      Token（{{ contextBudget.ratioText }}）
                    </template>
                  </span>
                </div>

                <div class="flex h-[.7rem] w-full overflow-hidden rounded-full bg-fill-3">
                  <template v-if="contextBudget.exceeded">
                    <div class="bench-budget-bar--error h-full w-full" />
                  </template>
                  <template v-else>
                    <div
                      class="bench-budget-bar--input h-full transition-all duration-200"
                      :style="{ width: `${contextBudget.inputPct}%` }"
                    />
                    <div
                      class="bench-budget-bar--output h-full transition-all duration-200"
                      :style="{ width: `${contextBudget.outputPct}%` }"
                    />
                    <div
                      class="bench-budget-bar--margin h-full transition-all duration-200"
                      :style="{ width: `${contextBudget.marginPct}%` }"
                    />
                  </template>
                </div>

                <div class="flex flex-wrap items-center justify-between gap-x-[1.2rem] gap-y-[.4rem] text-xs text-secondary tabular-nums">
                  <span>
                    输入 {{ formatNumber(contextBudget.input) }} + 输出 {{ formatNumber(contextBudget.output) }} + 模板余量 {{ CONTEXT_TEMPLATE_MARGIN }}
                  </span>
                  <span class="text-tertiary">上限来源：{{ contextBudget.source }}</span>
                </div>
              </div>

              <!-- 端点与网关策略摘要 -->
              <div class="flex flex-col gap-[.8rem]">
                <div class="flex items-baseline justify-between gap-[.8rem]">
                  <span class="text-xs font-medium text-strong">端点与网关策略</span>
                  <span
                    class="text-xs tabular-nums"
                    :class="profile.benchmarkable ? 'text-secondary' : 'font-medium text-warning-text'"
                  >
                    可压测端点 {{ profile.benchmarkableCount }} / {{ profile.totalBindings }}
                  </span>
                </div>

                <dl class="m-0 grid grid-cols-2 gap-x-[1.6rem] gap-y-[.6rem]">
                  <div
                    v-for="item in gatewaySummaryItems"
                    :key="item.label"
                    class="flex items-baseline justify-between gap-[.8rem] text-xs"
                  >
                    <dt class="shrink-0 text-secondary">{{ item.label }}</dt>
                    <dd class="m-0 truncate font-medium text-default tabular-nums" :title="item.value">
                      {{ item.value }}
                    </dd>
                  </div>
                </dl>
              </div>
            </div>

            <!-- 路由绑定端点明细条（直观解释可压测端点与健康态） -->
            <div v-if="bindingsPreview.items.length" class="flex flex-col gap-[.8rem] border-t border-dashed border-line pt-[1.4rem]">
              <div class="flex items-center justify-between gap-[.8rem] text-xs">
                <span class="font-medium text-strong">路由绑定端点</span>
                <span v-if="bindingsPreview.overflowCount > 0" class="text-tertiary">
                  其余 {{ bindingsPreview.overflowCount }} 个端点可展开「{{ profile.detailLabel }}」查看
                </span>
              </div>
              <div
                class="grid grid-cols-1 gap-[1rem] sm:grid-cols-2"
                :class="bindingsPreview.items.length >= 3 ? 'xl:grid-cols-4' : 'xl:grid-cols-2'"
              >
                <div
                  v-for="ep in bindingsPreview.items"
                  :key="ep.id"
                  class="flex min-w-0 flex-col gap-[.3rem] rounded-[.6rem] bg-fill-2 px-[1.2rem] py-[.9rem]"
                >
                  <div class="flex items-center justify-between gap-[.6rem]">
                    <div class="flex min-w-0 items-center gap-[.55rem]">
                      <i
                        class="inline-block h-[.65rem] w-[.65rem] shrink-0 rounded-full"
                        :class="ep.healthClass"
                        :title="ep.healthLabel"
                      />
                      <span class="truncate text-xs font-medium text-strong" :title="ep.name">
                        {{ ep.name }}
                      </span>
                    </div>
                    <n-tag
                      size="tiny"
                      :bordered="false"
                      :type="ep.benchmarkable ? 'success' : 'default'"
                    >
                      {{ ep.statusText }}
                    </n-tag>
                  </div>
                  <div class="truncate text-xs text-secondary tabular-nums" :title="ep.meta">
                    {{ ep.meta }}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </template>
      </section>

      <!-- 底部安静指标栏 -->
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
    </template>
  </div>
</template>

<style scoped lang="scss">
.bench-ready-svg {
  max-height: 24rem;
}

.bench-health--ok {
  background: rgb(var(--n-success-color));
}

.bench-health--warn {
  background: rgb(var(--n-warning-color));
}

.bench-health--down {
  background: rgb(var(--n-error-color));
}

.bench-stair-step {
  background: rgba(var(--n-primary-color), var(--bench-step-alpha, 0.12));
  border-top: .2rem solid var(--c-primary-text);
  transition: height 0.2s ease;

  &--next {
    border-left: 1px dashed var(--c-line-strong);
  }
}

.bench-stair-riser-bar {
  position: absolute;
  top: -.2rem;
  left: -.1rem;
  width: .2rem;
  background: var(--c-primary-text);
  pointer-events: none;
}

.bench-stair-tick::before {
  content: '';
  position: absolute;
  top: 0;
  left: 0;
  width: 1px;
  height: 0.45rem;
  background: var(--c-line-strong);
}

.bench-stair-tick--last::after {
  content: '';
  position: absolute;
  top: 0;
  right: 0;
  width: 1px;
  height: 0.45rem;
  background: var(--c-line-strong);
}

.bench-budget-bar--input {
  background: var(--c-primary-text);
}

.bench-budget-bar--output {
  background: var(--c-accent-teal);
}

.bench-budget-bar--margin {
  background: var(--c-line-strong);
}

.bench-budget-bar--error {
  background: rgb(var(--n-error-color));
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
  font-variant-numeric: tabular-nums;
}

.bench-svg-val {
  fill: var(--c-default);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.bench-svg-val--peak {
  fill: var(--c-primary-text);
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
