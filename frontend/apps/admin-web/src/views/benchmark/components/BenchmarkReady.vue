<script lang="ts">
import { formatNumber } from '../useStore'

/** 生成严格能被 4 整除的纵轴上限，保证 0 / 25% / 50% / 75% / 100% 刻度全部为等距整数 */
export function niceAxisCeil4(value: number): number {
  const safe = Math.max(4, value * 1.12)
  const quarter = safe / 4
  const magnitude = Math.pow(10, Math.floor(Math.log10(quarter)))
  const step =
    [1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((unit) => unit * magnitude >= quarter) ?? 10
  const quarterInt = Math.max(1, Math.ceil(step * magnitude))
  return quarterInt * 4
}

/** 纵轴刻度格式化：大数值自动紧凑显示为 K / M，防止窄纵轴溢出或换行 */
export function formatAxisTick(value: number, compact = false): string {
  if (value >= 1_000_000) {
    const m = value / 1_000_000
    return `${Number.isInteger(m) ? m : m.toFixed(1)}M`
  }
  if (value >= 10_000 || (compact && value >= 1000)) {
    const k = value / 1000
    return `${Number.isInteger(k) ? k : k.toFixed(1)}K`
  }
  return formatNumber(value)
}

export function buildYAxisTicks(maxVal: number, compact = false): string[] {
  const useCompact = compact || maxVal >= 10_000
  return [1, 0.75, 0.5, 0.25, 0].map((ratio) => formatAxisTick(Math.round(maxVal * ratio), useCompact))
}

/** 密集横轴刻度抽样策略：始终显示首尾，避让倒数第二项以防与末级峰值标签相撞 */
export function shouldShowAxisDetail(idx: number, total: number): boolean {
  if (total <= 6) return true
  if (idx === 0 || idx === total - 1) return true
  if (idx === total - 2) return false
  return idx % 2 === 0
}

/** 按真实上一级计算阶梯增量（即使超过 10 级触发抽样预览，也不会误按相邻抽样柱作差） */
export function computeRampStageDelta(
  stageIndex: number,
  stageValue: number,
  start: number,
  step: number,
): number {
  if (stageIndex <= 0) return 0
  const prevActual = start + (stageIndex - 1) * step
  return Math.max(0, stageValue - prevActual)
}
</script>

<script setup lang="ts">
import { computed, ref, watch, type Component } from 'vue'
import {
  AlertCircleOutline,
  CheckmarkCircleOutline,
  ChevronForwardOutline,
  FlashOutline,
  InformationCircleOutline,
  LayersOutline,
  RefreshOutline,
  RepeatOutline,
  SpeedometerOutline,
  TimeOutline,
} from '@vicons/ionicons5'
import {
  agentLoad,
  buildModelProfile,
  buildPlanningSummary,
  CONTEXT_TEMPLATE_MARGIN,
  formatCompactToken,
  formatDuration,
  HEALTH_STATUS_LABELS,
  MODE_NAMES,
  MODE_TAG_MAP,
  PROTOCOL_LABELS,
  validateBenchmarkConfig,
  type BenchmarkConfig,
  type BenchmarkModelSnapshot,
} from '../useStore'

const props = withDefaults(
  defineProps<{
    config: BenchmarkConfig
    model: BenchmarkModelSnapshot | null
    modelsLoading: boolean
    modelsError: string
    configCollapsed?: boolean
  }>(),
  {
    configCollapsed: false,
  },
)

const emit = defineEmits<{
  'retry-models': []
  'toggle-config': []
}>()

const detailOpen = ref(false)
const showAllBindings = ref(false)
const gatewayDetailOpen = ref(false)
const activePreviewIndex = ref<number | null>(null)

watch(
  () => props.model?.route_id,
  () => {
    detailOpen.value = false
    showAllBindings.value = false
  },
)

watch(
  () => [props.config.mode, props.config.start, props.config.step, props.config.max, props.config.duration, props.config.turns],
  () => {
    activePreviewIndex.value = null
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
  const remaining = limit != null ? limit - required : null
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
    remaining,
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

const gatewayCompactDigest = computed(() => {
  const model = props.model
  if (!model) return ''
  const parts: string[] = []
  const gw = model.gateway
  if (gw && (gw.upstream_ttfb_timeout_seconds != null || gw.upstream_nonstream_timeout_seconds != null)) {
    parts.push(`超时 ${gw.upstream_ttfb_timeout_seconds ?? '—'}s/${gw.upstream_nonstream_timeout_seconds ?? '—'}s`)
  }
  parts.push(model.failover_enabled ? `故障切换最多 ${model.failover_max_retries} 次` : '故障切换关闭')
  return parts.join(' · ')
})

const bindingsPreview = computed(() => {
  const list = props.model?.bindings ?? []
  const maxVisible = 4
  const visibleList = showAllBindings.value ? list : list.slice(0, maxVisible)
  const items = visibleList.map((binding) => {
    const protocol = PROTOCOL_LABELS[binding.protocol] ?? binding.protocol
    const healthLabel = HEALTH_STATUS_LABELS[binding.health_status] ?? binding.health_status
    const healthTone: 'ok' | 'warn' | 'down' =
      binding.health_status === 'healthy'
        ? 'ok'
        : binding.health_status === 'degraded'
          ? 'warn'
          : 'down'
    const statusText = binding.benchmarkable
      ? '可压测'
      : !binding.binding_enabled || !binding.endpoint_enabled
        ? '已停用'
        : '非 OpenAI'
    const providerText = binding.provider_name || binding.served_model || null
    return {
      id: binding.endpoint_id,
      name: binding.name,
      providerText,
      benchmarkable: binding.benchmarkable,
      statusText,
      healthLabel,
      healthTone,
      protocol,
      weight: binding.weight,
      priority: binding.priority,
    }
  })
  return {
    items,
    totalCount: list.length,
    hasOverflow: list.length > maxVisible,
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

/** 将类似 "13 分钟" / "128 个" / "150 次" 拆分为数字主体与尾随单位，保持原数据驱动 */
function splitMetricValue(raw: string): { main: string; unit: string; numeric: boolean } {
  const match = /^([\d,]+(?:\.\d+)?)\s+(.+)$/.exec(raw.trim())
  if (match) {
    return { main: match[1]!, unit: match[2]!, numeric: true }
  }
  return { main: raw, unit: '', numeric: false }
}

interface ReadyKpiItem {
  label: string
  main: string
  unit: string
  numeric: boolean
  hint: string
  icon: Component
}

const kpiCards = computed<ReadyKpiItem[]>(() => {
  const summary = plan.value
  if (!summary) return []
  const cfg = props.config
  const streamText = cfg.stream ? '流式输出' : '非流式输出'

  return summary.stats.map(([label, rawValue], idx) => {
    const parsed = splitMetricValue(rawValue)
    let hint = ''
    let icon: Component = LayersOutline

    if (cfg.mode === 'ramp') {
      if (idx === 0) {
        icon = TimeOutline
        hint = `每级 ${formatDuration(cfg.stageTime)}`
      } else if (idx === 1) {
        icon = LayersOutline
        hint = `起始 ${formatNumber(cfg.start)} · 每级 +${formatNumber(cfg.step)}`
      } else {
        icon = FlashOutline
        hint = `${streamText} · 输出上限 ${formatCompactToken(cfg.output)}`
      }
    } else if (cfg.mode === 'fixed') {
      if (idx === 0) {
        icon = TimeOutline
        hint = `持续采样 · 输入 ${formatCompactToken(cfg.context)}`
      } else if (idx === 1) {
        icon = FlashOutline
        hint = `恒定并发会话数`
      } else {
        icon = SpeedometerOutline
        hint = `最大输出 ${formatCompactToken(cfg.output)} Token`
      }
    } else {
      if (idx === 0) {
        icon = SpeedometerOutline
        hint = `每会话 ${agentEstimate.value.requestsPerSession} 次请求`
      } else if (idx === 1) {
        icon = LayersOutline
        hint = cfg.tools ? `含 ${formatNumber(agentEstimate.value.plannedTools)} 次工具调用` : '未启用工具调用'
      } else if (idx === 2) {
        icon = FlashOutline
        hint = `同时在途会话上限`
      } else {
        icon = RepeatOutline
        hint = `${streamText} · 初始 ${formatCompactToken(cfg.context)}`
      }
    }

    return {
      label,
      main: parsed.main,
      unit: parsed.unit,
      numeric: parsed.numeric,
      hint,
      icon,
    }
  })
})

function formatPreviewToken(tokens: number): string {
  if (tokens >= 1000) {
    const k = tokens / 1000
    return `${Number.isInteger(k) ? k : k.toFixed(1)}K`
  }
  return String(tokens)
}

// === 1) 阶梯压力预览数据 ===
const rampAxisMax = computed(() => {
  const stages = plan.value?.stages ?? []
  const peak = Math.max(1, stages[stages.length - 1]?.value ?? 1)
  return niceAxisCeil4(peak)
})

const rampYTicks = computed(() => buildYAxisTicks(rampAxisMax.value))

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
  const maxAxis = rampAxisMax.value
  const stageSec = props.config.stageTime
  const heights = pickedList.map((stage) =>
    Math.min(100, Math.max(4, (stage.value / maxAxis) * 100)),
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
      idx,
      stageIndex: stage.index,
      value: stage.value,
      deltaFromPrev: computeRampStageDelta(
        stage.index,
        stage.value,
        props.config.start,
        props.config.step,
      ),
      isFirst: idx === 0,
      isPeak: idx === pickedList.length - 1,
      heightPct: Number(heightPct.toFixed(2)),
      riserPct: Number(riserPct.toFixed(2)),
      fillAlpha: Number((0.08 + ratio * 0.16).toFixed(3)),
      startSec,
      endSec,
      timeRangeText: `${startSec}–${endSec}s`,
      showTimeTick: shouldShowAxisDetail(idx, pickedList.length),
    }
  })
})

// === 2) 固定并发预览数据 ===
const fixedAxisMax = computed(() => {
  const conc = Number.isFinite(props.config.concurrency) && props.config.concurrency > 0 ? props.config.concurrency : 1
  return niceAxisCeil4(conc)
})

const fixedYTicks = computed(() => buildYAxisTicks(fixedAxisMax.value))

const fixedSlots = computed(() => {
  const duration =
    Number.isFinite(props.config.duration) && props.config.duration > 0 ? props.config.duration : 1
  const count = Math.min(8, Math.max(1, Math.ceil(duration / 10)))
  const stepSec = duration / count
  const heightPct = Math.min(100, Math.max(10, (props.config.concurrency / fixedAxisMax.value) * 100))
  return Array.from({ length: count }, (_, idx) => {
    const startSec = Math.round(stepSec * idx)
    const endSec = Math.round(stepSec * (idx + 1))
    return {
      idx,
      heightPct: Number(heightPct.toFixed(2)),
      startLabel: formatDuration(startSec),
      endLabel: formatDuration(endSec),
      rangeLabel: `${startSec}–${endSec}s`,
      showTick: shouldShowAxisDetail(idx, count),
    }
  })
})

// === 3) Agent 多轮上下文增长预览数据 ===
const agentRoundsRaw = computed(() => {
  if (
    props.config.mode !== 'agent' ||
    !Number.isFinite(props.config.turns) ||
    props.config.turns < 1
  ) {
    return []
  }
  const turns = Math.floor(props.config.turns)
  const count = Math.min(10, turns)
  return Array.from({ length: count }, (_, idx) => {
    const roundIdx = Math.round((idx * (turns - 1)) / Math.max(1, count - 1))
    const estimate = agentLoad(props.config, roundIdx)
    const tokens = Number.isFinite(estimate.input) ? Math.round(estimate.input) : 0
    return { round: roundIdx + 1, tokens }
  })
})

const agentAxisMax = computed(() => {
  const peak = Math.max(1, ...agentRoundsRaw.value.map((item) => item.tokens))
  return niceAxisCeil4(peak)
})

const agentYTicks = computed(() => buildYAxisTicks(agentAxisMax.value, true))

const agentTurnBars = computed(() => {
  const list = agentRoundsRaw.value
  const maxAxis = agentAxisMax.value
  return list.map((item, idx) => {
    const heightPct = Math.min(100, Math.max(8, (item.tokens / maxAxis) * 100))
    return {
      idx,
      round: item.round,
      tokens: item.tokens,
      label: formatPreviewToken(item.tokens),
      isLast: idx === list.length - 1,
      heightPct: Number(heightPct.toFixed(2)),
      showTick: shouldShowAxisDetail(idx, list.length),
    }
  })
})

const metricsFooter = computed(() => [
  {
    label: '首 Token 延迟',
    unit: 'ms',
    detail: props.config.stream ? 'P50/P90/P95/P99' : '非流式不采集',
    definition: '从发出请求到收到首个流式输出片段的耗时（TTFT），按分位统计 P50/P90/P95/P99。',
    disabled: !props.config.stream,
    dotClass: 'bench-dot--warning',
  },
  {
    label: '输出吞吐量',
    unit: 'tok/s',
    detail: '系统总输出速率',
    definition: '统计窗口内所有成功请求生成的输出 Token 总量除以统计时长，衡量整体产出能力。',
    disabled: false,
    dotClass: 'bench-dot--primary',
  },
  {
    label: '平均生成速度',
    unit: 'tok/s',
    detail: !props.config.stream
      ? '非流式不采集'
      : props.config.output < 2
        ? '输出不足 2 Token 不采集'
        : '单请求解码速率',
    definition: '单条流式请求在首 Token 之后每秒生成的平均 Token 数（输出至少 2 Token 时统计）。',
    disabled: !props.config.stream || props.config.output < 2,
    dotClass: 'bench-dot--blue',
  },
  {
    label: '对话并发峰值',
    unit: '个会话',
    detail: '各时段峰值',
    definition: '每个采样时间窗口内同时处于进行中的对话/请求数量峰值，用于对照目标并发计划。',
    disabled: false,
    dotClass: 'bench-dot--teal',
  },
])

function formatHealthTagType(tone: 'ok' | 'warn' | 'down'): 'success' | 'warning' | 'error' {
  if (tone === 'ok') return 'success'
  if (tone === 'warn') return 'warning'
  return 'error'
}
</script>

<template>
  <div class="bench-ready flex flex-1 flex-col gap-[.85rem]">
    <!-- 模型目录加载态 / 失败态 / 空态（支持在配置栏收起时直接恢复展开） -->
    <div
      v-if="!profile"
      class="flex flex-1 flex-col rounded-[1rem] border border-line-strong bg-fill-1"
    >
      <header
        v-if="configCollapsed"
        class="hidden items-center border-b border-line px-[1.8rem] py-[1rem] lg:flex"
      >
        <n-button
          quaternary
          size="small"
          aria-label="展开配置面板"
          @click="emit('toggle-config')"
        >
          <template #icon>
            <n-icon :size="15"><ChevronForwardOutline /></n-icon>
          </template>
          展开配置
        </n-button>
      </header>

      <div
        v-if="modelsLoading"
        class="flex flex-1 flex-col items-center justify-center gap-[1.2rem] px-[2.4rem] py-[6rem]"
      >
        <n-spin size="medium" />
        <span class="text-xs text-default">正在加载可压测模型目录…</span>
      </div>

      <div
        v-else-if="modelsError"
        class="flex flex-1 flex-col items-center justify-center gap-[1.2rem] px-[2.4rem] py-[6rem] text-center"
      >
        <n-icon :size="28" class="text-error-text">
          <AlertCircleOutline />
        </n-icon>
        <div class="text-sm font-semibold text-strong">模型目录加载失败</div>
        <div class="max-w-[40rem] text-xs leading-relaxed text-default">{{ modelsError }}</div>
        <n-button size="small" @click="emit('retry-models')">
          <template #icon>
            <n-icon :size="14"><RefreshOutline /></n-icon>
          </template>
          重新加载
        </n-button>
      </div>

      <div
        v-else
        class="flex flex-1 flex-col items-center justify-center gap-[1rem] px-[2.4rem] py-[6rem] text-center"
      >
        <n-icon :size="28" class="text-icon">
          <LayersOutline />
        </n-icon>
        <div class="text-sm font-semibold text-strong">暂无已发布的文本模型</div>
        <div class="max-w-[40rem] text-xs leading-relaxed text-default">
          请先在「发布中心」发布文本模型并绑定可用的 OpenAI 协议端点。
        </div>
        <n-button size="small" @click="emit('retry-models')">
          <template #icon>
            <n-icon :size="14"><RefreshOutline /></n-icon>
          </template>
          刷新目录
        </n-button>
      </div>
    </div>

    <template v-else>
      <!-- 模块 1：模型信息与测试状态 -->
      <section class="overflow-hidden rounded-[1rem] border border-line-strong bg-fill-1">
        <header class="flex flex-wrap items-center justify-between gap-[1rem] border-b border-line px-[1.8rem] py-[1.1rem]">
          <div class="flex min-w-0 flex-wrap items-center gap-[.9rem]">
            <template v-if="configCollapsed">
              <n-button
                quaternary
                size="small"
                class="!hidden lg:!inline-flex"
                aria-label="展开配置面板"
                @click="emit('toggle-config')"
              >
                <template #icon>
                  <n-icon :size="15"><ChevronForwardOutline /></n-icon>
                </template>
                展开配置
              </n-button>
              <span class="hidden h-[1.5rem] w-[.1rem] bg-line-strong lg:inline-block" />
            </template>

            <h2 class="m-0 min-w-0 break-words text-[1.9rem] font-semibold leading-tight tracking-tight text-strong">
              {{ profile.name }}
            </h2>

            <div class="flex flex-wrap items-center gap-[.55rem]">
              <n-tag size="small" :bordered="false" :type="sourceTagType">
                {{ profile.source }}
              </n-tag>
              <n-tag size="small" :bordered="false" :type="modeTag.type" :color="modeTag.color">
                {{ modeLabel }}
              </n-tag>
              <n-tag v-if="!profile.benchmarkable" size="small" :bordered="false" type="warning">
                <template #icon>
                  <n-icon :size="13"><AlertCircleOutline /></n-icon>
                </template>
                不可压测
              </n-tag>
              <n-tag v-else size="small" :bordered="false">
                <template #icon>
                  <span class="inline-block h-[.6rem] w-[.6rem] rounded-full bg-success" />
                </template>
                待开始
              </n-tag>
            </div>
          </div>

          <button
            type="button"
            class="bench-secondary-btn inline-flex h-[3rem] shrink-0 cursor-pointer items-center gap-[.45rem] rounded-[.6rem] border border-line-strong bg-fill-1 px-[1rem] text-xs font-medium text-default transition-colors hover:bg-fill-4 hover:text-strong"
            :aria-expanded="detailOpen"
            @click="detailOpen = !detailOpen"
          >
            <n-icon :size="14" class="transition-transform duration-200" :class="{ 'rotate-90': detailOpen }">
              <ChevronForwardOutline />
            </n-icon>
            <span>{{ profile.detailLabel }}</span>
          </button>
        </header>

        <!-- 模型核心规格：xl(1280px+)起单行铺开并按内容自然分配空间，避免 1440px 折成两行 -->
        <div class="px-[1.8rem] py-[.95rem]">
          <dl class="m-0 grid grid-cols-2 gap-x-[1.6rem] gap-y-[.9rem] sm:grid-cols-3 xl:flex xl:flex-nowrap xl:items-start xl:justify-between xl:gap-x-[2rem]">
            <div v-for="[label, value] in profile.fields" :key="label" class="min-w-0">
              <dt class="text-xs text-secondary">{{ label }}</dt>
              <dd
                class="m-0 mt-[.2rem] truncate text-[1.3rem] font-medium leading-snug text-strong tabular-nums"
                :title="value"
              >
                {{ value }}
              </dd>
            </div>
          </dl>

          <!-- 可展开部署 / 模型详情 -->
          <div
            v-if="detailOpen"
            class="mt-[1.2rem] rounded-[.8rem] border border-line bg-fill-2 px-[1.4rem] py-[1.2rem]"
          >
            <dl class="m-0 grid grid-cols-2 gap-x-[1.8rem] gap-y-[1rem] sm:grid-cols-3 lg:grid-cols-4">
              <div v-for="[label, value] in profile.details" :key="label" class="min-w-0">
                <dt class="text-xs text-secondary">{{ label }}</dt>
                <dd
                  class="m-0 mt-[.25rem] break-all text-xs leading-relaxed text-default tabular-nums"
                  :title="value ?? '—'"
                >
                  {{ value ?? '—' }}
                </dd>
              </div>
            </dl>
          </div>
        </div>
      </section>

      <!-- 模块 2：本次测试计划（KPI 核心指标 + 交互式压力阶梯图） -->
      <section class="flex flex-1 flex-col rounded-[1rem] border border-line-strong bg-fill-1 px-[1.8rem] py-[1.15rem]">
        <div class="flex flex-wrap items-center justify-between gap-[.8rem]">
          <div class="flex flex-wrap items-center gap-[.8rem]">
            <h3 class="m-0 text-sm font-semibold text-strong">本次测试计划</h3>
            <n-tag
              v-if="contextLimitExceeded && !planError"
              size="small"
              type="error"
              :bordered="false"
            >
              <template #icon>
                <n-icon :size="13"><AlertCircleOutline /></n-icon>
              </template>
              超出上下文上限
            </n-tag>
          </div>
          <span v-if="plan?.caption" class="text-xs text-default tabular-nums">
            {{ plan.caption }}
          </span>
          <span
            v-else-if="config.mode === 'agent' && !planError"
            class="text-xs text-default tabular-nums"
          >
            每会话 {{ agentEstimate.requestsPerSession }} 次模型请求
            <template v-if="config.tools">
              · 计划 {{ formatNumber(agentEstimate.plannedTools) }} 次工具调用
            </template>
          </span>
        </div>

        <template v-if="planError">
          <n-alert type="error" :bordered="false" class="mt-[1.2rem]">
            {{ planError }}
          </n-alert>
          <div class="mt-[1.2rem] flex min-h-[14rem] flex-1 flex-col items-center justify-center gap-[.8rem] rounded-[.8rem] border border-dashed border-line-strong bg-fill-2 px-[2rem] py-[2.4rem] text-center">
            <n-icon :size="22" class="text-icon"><AlertCircleOutline /></n-icon>
            <div class="text-xs font-medium text-default">修正左侧配置参数后将自动生成压力阶梯预览</div>
          </div>
        </template>

        <template v-else-if="plan">
          <!-- KPI 核心指标区块（紧凑双行结构，兼顾高辨识度与单屏空间效率） -->
          <div
            class="mt-[1rem] grid grid-cols-1 gap-[1rem]"
            :class="kpiCards.length === 4 ? 'sm:grid-cols-2 xl:grid-cols-4' : 'sm:grid-cols-3'"
          >
            <div
              v-for="item in kpiCards"
              :key="item.label"
              class="flex flex-col justify-between rounded-[.8rem] border border-line bg-fill-2 px-[1.4rem] py-[1rem]"
            >
              <div class="flex items-center justify-between gap-[.6rem]">
                <span class="text-xs font-medium text-default">{{ item.label }}</span>
                <n-icon :size="14" class="shrink-0 text-icon">
                  <component :is="item.icon" />
                </n-icon>
              </div>
              <div class="mt-[.55rem] flex flex-wrap items-baseline justify-between gap-x-[.8rem] gap-y-[.25rem] tabular-nums">
                <div class="flex items-baseline gap-[.45rem]">
                  <span
                    :class="
                      item.numeric
                        ? 'text-[2.4rem] font-semibold leading-none tracking-tight text-strong'
                        : 'text-[1.8rem] font-semibold leading-tight text-strong'
                    "
                  >
                    {{ item.main }}
                  </span>
                  <span v-if="item.unit" class="text-xs font-medium text-secondary">
                    {{ item.unit }}
                  </span>
                </div>
                <span class="truncate text-xs text-secondary" :title="item.hint">
                  {{ item.hint }}
                </span>
              </div>
            </div>
          </div>

          <!-- 负载计划可视化容器（随桌面剩余高度弹性舒展，大屏默认一屏完整呈现） -->
          <div class="mt-[1.2rem] flex flex-1 flex-col rounded-[.8rem] border border-line bg-fill-2 px-[1.4rem] py-[1.1rem]">
            <div class="mb-[.8rem] flex flex-wrap items-center justify-between gap-[.8rem]">
              <div class="flex flex-wrap items-center gap-[.7rem]">
                <span class="text-xs font-semibold text-strong">
                  {{
                    config.mode === 'ramp'
                      ? '计划并发阶梯'
                      : config.mode === 'fixed'
                        ? '采样窗口并发分布'
                        : '各轮次预估输入上下文'
                  }}
                </span>
                <span class="rounded-[.4rem] border border-line bg-fill-1 px-[.6rem] py-[.1rem] text-xs text-secondary">
                  计划预览 · 非实测数据
                </span>
              </div>
              <span class="text-xs text-secondary tabular-nums">
                {{
                  config.mode === 'agent'
                    ? `初始 ${formatCompactToken(config.context)} · 单位：Token`
                    : '单位：并发会话数 · 悬浮查看阶段详情'
                }}
              </span>
            </div>

            <Transition name="bench-mode-fade" mode="out-in" :duration="160">
              <!-- 1) 阶梯压力：Y 轴与绘图区严格同高对齐，X 轴置于其下方 -->
              <div
                v-if="config.mode === 'ramp' && rampSteps.length"
                key="ramp"
                class="flex flex-1 flex-col justify-center"
                role="img"
                aria-label="计划并发阶梯，非实测数据"
              >
                <div class="flex min-h-[10.5rem] max-h-[20rem] flex-1 gap-[1rem]">
                  <!-- Y 轴刻度：仅对齐绘图区，0 刻度与底边线精确齐平 -->
                  <div class="flex w-[3.8rem] shrink-0 flex-col justify-between pt-[1.8rem] text-right text-xs leading-none whitespace-nowrap text-secondary tabular-nums">
                    <span v-for="(tick, idx) in rampYTicks" :key="`y-ramp-${idx}`">{{ tick }}</span>
                  </div>

                  <!-- 绘图区 -->
                  <div class="relative flex min-w-0 flex-1 pt-[1.8rem]">
                    <!-- 4 档轻量辅助网格线 -->
                    <div class="pointer-events-none absolute inset-x-0 bottom-0 top-[1.8rem] flex flex-col justify-between">
                      <div
                        v-for="lineIdx in 5"
                        :key="`grid-ramp-${lineIdx}`"
                        class="w-full"
                        :class="lineIdx === 5 ? 'border-b border-line-strong' : 'border-t border-dashed border-line'"
                      />
                    </div>

                    <!-- 阶梯列 -->
                    <div class="relative z-[1] grid h-full w-full flex-1 auto-cols-fr grid-flow-col">
                      <n-tooltip
                        v-for="step in rampSteps"
                        :key="step.stageIndex"
                        trigger="hover"
                        placement="top"
                      >
                        <template #trigger>
                          <div
                            tabindex="0"
                            class="bench-preview-col relative flex h-full min-w-0 cursor-pointer items-end outline-none"
                            :class="{ 'bench-preview-col--active': activePreviewIndex === step.idx }"
                            :aria-label="`第 ${step.stageIndex + 1} 级，并发 ${step.value} 个，时间 ${step.startSec} 到 ${step.endSec} 秒`"
                            @mouseenter="activePreviewIndex = step.idx"
                            @mouseleave="activePreviewIndex = null"
                            @focus="activePreviewIndex = step.idx"
                            @blur="activePreviewIndex = null"
                          >
                            <div
                              class="bench-stair-step relative w-full"
                              :class="{
                                'bench-stair-step--next': !step.isFirst,
                                'bench-stair-step--active': activePreviewIndex === step.idx,
                                'bench-stair-step--peak': step.isPeak,
                              }"
                              :style="{
                                height: `${step.heightPct}%`,
                                '--bench-step-alpha': String(step.fillAlpha),
                              }"
                            >
                              <span
                                class="pointer-events-none absolute inset-x-0 bottom-[calc(100%+.35rem)] text-center text-xs leading-none tabular-nums transition-colors"
                                :class="
                                  activePreviewIndex === step.idx || step.isPeak
                                    ? 'font-semibold text-[var(--c-primary-text)]'
                                    : 'font-medium text-default'
                                "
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
                        </template>
                        <div class="flex min-w-[15rem] flex-col gap-[.35rem] text-xs tabular-nums">
                          <div class="flex items-center justify-between gap-[1rem] font-semibold">
                            <span>第 {{ step.stageIndex + 1 }} 级</span>
                            <span v-if="step.isPeak" class="text-[var(--c-primary-text)]">峰值阶段</span>
                          </div>
                          <div class="flex items-center justify-between gap-[1.2rem]">
                            <span class="opacity-75">目标并发</span>
                            <span class="font-semibold">{{ formatNumber(step.value) }} 个会话</span>
                          </div>
                          <div class="flex items-center justify-between gap-[1.2rem]">
                            <span class="opacity-75">时间区间</span>
                            <span>{{ step.startSec }}–{{ step.endSec }} 秒</span>
                          </div>
                          <div class="flex items-center justify-between gap-[1.2rem]">
                            <span class="opacity-75">单级时长</span>
                            <span>{{ formatDuration(config.stageTime) }}</span>
                          </div>
                          <div
                            v-if="step.deltaFromPrev > 0"
                            class="flex items-center justify-between gap-[1.2rem]"
                          >
                            <span class="opacity-75">较上一级</span>
                            <span>+{{ formatNumber(step.deltaFromPrev) }} 并发</span>
                          </div>
                        </div>
                      </n-tooltip>
                    </div>
                  </div>
                </div>

                <!-- X 轴刻度：左缩进 4.8rem(Y 轴 3.8 + 间距 1.0) 与绘图区严格对齐 -->
                <div class="flex w-full shrink-0 pl-[4.8rem]">
                  <div
                    v-for="step in rampSteps"
                    :key="`axis-${step.stageIndex}`"
                    class="bench-stair-tick relative flex min-w-0 flex-1 flex-col items-center pt-[.55rem]"
                    :class="{
                      'bench-stair-tick--last': step.isPeak,
                      'bench-stair-tick--active': activePreviewIndex === step.idx,
                    }"
                  >
                    <span
                      class="truncate text-xs leading-tight tabular-nums"
                      :class="
                        activePreviewIndex === step.idx
                          ? 'font-semibold text-[var(--c-primary-text)]'
                          : 'text-default'
                      "
                    >
                      {{ rampSteps.length > 7 && !step.showTimeTick ? `L${step.stageIndex + 1}` : `第 ${step.stageIndex + 1} 级` }}
                    </span>
                    <span
                      v-if="step.showTimeTick"
                      class="mt-[.15rem] truncate text-xs leading-tight text-secondary tabular-nums"
                    >
                      {{ step.timeRangeText }}
                    </span>
                  </div>
                </div>
              </div>

              <!-- 2) 固定并发：Y 轴与绘图区同高对齐 + 交互 Tooltip -->
              <div
                v-else-if="config.mode === 'fixed' && fixedSlots.length"
                key="fixed"
                class="flex flex-1 flex-col justify-center"
                role="img"
                aria-label="固定并发采样窗口分布，非实测数据"
              >
                <div class="flex min-h-[10.5rem] max-h-[20rem] flex-1 gap-[1rem]">
                  <div class="flex w-[3.8rem] shrink-0 flex-col justify-between pt-[1.8rem] text-right text-xs leading-none whitespace-nowrap text-secondary tabular-nums">
                    <span v-for="(tick, idx) in fixedYTicks" :key="`y-fixed-${idx}`">{{ tick }}</span>
                  </div>
                  <div class="relative flex min-w-0 flex-1 pt-[1.8rem]">
                    <div class="pointer-events-none absolute inset-x-0 bottom-0 top-[1.8rem] flex flex-col justify-between">
                      <div
                        v-for="lineIdx in 5"
                        :key="`grid-fixed-${lineIdx}`"
                        class="w-full"
                        :class="lineIdx === 5 ? 'border-b border-line-strong' : 'border-t border-dashed border-line'"
                      />
                    </div>
                    <div class="relative z-[1] grid h-full w-full flex-1 auto-cols-fr grid-flow-col gap-[1rem] px-[.8rem]">
                      <n-tooltip
                        v-for="slot in fixedSlots"
                        :key="slot.idx"
                        trigger="hover"
                        placement="top"
                      >
                        <template #trigger>
                          <div
                            tabindex="0"
                            class="bench-preview-col flex h-full min-w-0 cursor-pointer items-end justify-center outline-none"
                            :class="{ 'bench-preview-col--active': activePreviewIndex === slot.idx }"
                            @mouseenter="activePreviewIndex = slot.idx"
                            @mouseleave="activePreviewIndex = null"
                            @focus="activePreviewIndex = slot.idx"
                            @blur="activePreviewIndex = null"
                          >
                            <div
                              class="bench-fixed-bar relative w-full max-w-[6.4rem] rounded-t-[.4rem]"
                              :class="{ 'bench-fixed-bar--active': activePreviewIndex === slot.idx }"
                              :style="{ height: `${slot.heightPct}%` }"
                            >
                              <span
                                v-if="slot.idx === 0 || activePreviewIndex === slot.idx"
                                class="pointer-events-none absolute inset-x-0 bottom-[calc(100%+.35rem)] text-center text-xs font-semibold leading-none text-accent-teal tabular-nums"
                              >
                                {{ config.concurrency }}
                              </span>
                            </div>
                          </div>
                        </template>
                        <div class="flex min-w-[14rem] flex-col gap-[.35rem] text-xs tabular-nums">
                          <div class="font-semibold">采样窗口 {{ slot.idx + 1 }}</div>
                          <div class="flex items-center justify-between gap-[1.2rem]">
                            <span class="opacity-75">目标并发</span>
                            <span class="font-semibold">{{ formatNumber(config.concurrency) }} 个会话</span>
                          </div>
                          <div class="flex items-center justify-between gap-[1.2rem]">
                            <span class="opacity-75">时间区间</span>
                            <span>{{ slot.rangeLabel }}</span>
                          </div>
                          <div class="flex items-center justify-between gap-[1.2rem]">
                            <span class="opacity-75">输出方式</span>
                            <span>{{ config.stream ? '流式输出' : '非流式输出' }}</span>
                          </div>
                        </div>
                      </n-tooltip>
                    </div>
                  </div>
                </div>
                <div class="grid w-full shrink-0 auto-cols-fr grid-flow-col gap-[1rem] pl-[5.6rem] pr-[.8rem]">
                  <div
                    v-for="slot in fixedSlots"
                    :key="`axis-fixed-${slot.idx}`"
                    class="flex min-w-0 flex-col items-center pt-[.55rem]"
                  >
                    <span
                      v-if="slot.showTick"
                      class="truncate text-xs leading-tight text-secondary tabular-nums"
                    >
                      {{ slot.endLabel }}
                    </span>
                  </div>
                </div>
              </div>

              <!-- 3) Agent 多轮上下文增长预览 -->
              <div
                v-else-if="config.mode === 'agent' && agentTurnBars.length"
                key="agent"
                class="flex flex-1 flex-col justify-center"
                role="img"
                aria-label="Coding Agent 各轮预估上下文长度，非实测数据"
              >
                <div class="flex min-h-[10.5rem] max-h-[20rem] flex-1 gap-[1rem]">
                  <div class="flex w-[4.4rem] shrink-0 flex-col justify-between pt-[1.8rem] text-right text-xs leading-none whitespace-nowrap text-secondary tabular-nums">
                    <span v-for="(tick, idx) in agentYTicks" :key="`y-agent-${idx}`">{{ tick }}</span>
                  </div>
                  <div class="relative flex min-w-0 flex-1 pt-[1.8rem]">
                    <div class="pointer-events-none absolute inset-x-0 bottom-0 top-[1.8rem] flex flex-col justify-between">
                      <div
                        v-for="lineIdx in 5"
                        :key="`grid-agent-${lineIdx}`"
                        class="w-full"
                        :class="lineIdx === 5 ? 'border-b border-line-strong' : 'border-t border-dashed border-line'"
                      />
                    </div>
                    <div class="relative z-[1] grid h-full w-full flex-1 auto-cols-fr grid-flow-col gap-[.8rem] px-[.6rem]">
                      <n-tooltip
                        v-for="bar in agentTurnBars"
                        :key="bar.round"
                        trigger="hover"
                        placement="top"
                      >
                        <template #trigger>
                          <div
                            tabindex="0"
                            class="bench-preview-col flex h-full min-w-0 cursor-pointer items-end justify-center outline-none"
                            :class="{ 'bench-preview-col--active': activePreviewIndex === bar.idx }"
                            @mouseenter="activePreviewIndex = bar.idx"
                            @mouseleave="activePreviewIndex = null"
                            @focus="activePreviewIndex = bar.idx"
                            @blur="activePreviewIndex = null"
                          >
                            <div
                              class="bench-agent-bar relative w-full max-w-[5.2rem] rounded-t-[.4rem]"
                              :class="{
                                'bench-agent-bar--peak': bar.isLast,
                                'bench-agent-bar--active': activePreviewIndex === bar.idx,
                              }"
                              :style="{ height: `${bar.heightPct}%` }"
                            >
                              <span
                                class="pointer-events-none absolute inset-x-0 bottom-[calc(100%+.35rem)] text-center text-xs leading-none tabular-nums"
                                :class="
                                  bar.isLast || activePreviewIndex === bar.idx
                                    ? 'font-semibold text-[var(--c-primary-text)]'
                                    : 'font-medium text-default'
                                "
                              >
                                {{ bar.label }}
                              </span>
                            </div>
                          </div>
                        </template>
                        <div class="flex min-w-[15rem] flex-col gap-[.35rem] text-xs tabular-nums">
                          <div class="font-semibold">第 {{ bar.round }} 轮对话</div>
                          <div class="flex items-center justify-between gap-[1.2rem]">
                            <span class="opacity-75">预估输入上下文</span>
                            <span class="font-semibold">{{ formatNumber(bar.tokens) }} Token</span>
                          </div>
                          <div class="flex items-center justify-between gap-[1.2rem]">
                            <span class="opacity-75">并发会话数</span>
                            <span>{{ formatNumber(config.sessionConcurrency) }} 个</span>
                          </div>
                          <div v-if="config.tools" class="flex items-center justify-between gap-[1.2rem]">
                            <span class="opacity-75">每轮工具往返</span>
                            <span>{{ formatNumber(config.toolCalls) }} 次</span>
                          </div>
                        </div>
                      </n-tooltip>
                    </div>
                  </div>
                </div>
                <div class="grid w-full shrink-0 auto-cols-fr grid-flow-col gap-[.8rem] pl-[6rem] pr-[.6rem]">
                  <div
                    v-for="bar in agentTurnBars"
                    :key="`axis-agent-${bar.round}`"
                    class="flex min-w-0 flex-col items-center pt-[.55rem]"
                  >
                    <span
                      v-if="bar.showTick"
                      class="truncate text-xs leading-tight text-secondary tabular-nums"
                    >
                      第 {{ bar.round }} 轮
                    </span>
                  </div>
                </div>
              </div>
            </Transition>
          </div>
        </template>
      </section>

      <!-- 模块 3 & 4：拆分为独立的「请求预算」与「路由与端点策略」模块 -->
      <div class="grid grid-cols-1 gap-[1rem] xl:grid-cols-12">
        <!-- 独立模块：请求预算 -->
        <section class="flex flex-col gap-[.75rem] rounded-[1rem] border border-line-strong bg-fill-1 px-[1.6rem] py-[1.1rem] xl:col-span-5">
          <div class="flex flex-wrap items-center justify-between gap-[.6rem]">
            <h3 class="m-0 text-sm font-semibold text-strong">请求预算</h3>
            <n-tag
              v-if="contextBudget.exceeded"
              size="small"
              type="error"
              :bordered="false"
            >
              <template #icon>
                <n-icon :size="13"><AlertCircleOutline /></n-icon>
              </template>
              已超限 · {{ contextBudget.ratioText }}
            </n-tag>
            <n-tag
              v-else-if="contextBudget.limit != null"
              size="small"
              type="info"
              :bordered="false"
            >
              上下文利用率 {{ contextBudget.ratioText }}
            </n-tag>
            <n-tag v-else size="small" :bordered="false">
              未登记上限
            </n-tag>
          </div>

          <!-- Token 总量与上限数字 -->
          <div class="flex flex-wrap items-baseline justify-between gap-[.6rem] tabular-nums">
            <div class="flex items-baseline gap-[.45rem]">
              <span
                class="text-lg font-semibold leading-tight"
                :class="contextBudget.exceeded ? 'text-error-text' : 'text-strong'"
              >
                {{ formatNumber(contextBudget.required) }}
              </span>
              <span class="text-xs text-secondary">
                <template v-if="contextBudget.limit != null">
                  / {{ formatNumber(contextBudget.limit) }} Token
                </template>
                <template v-else>
                  Token（单次请求规划）
                </template>
              </span>
            </div>
            <span
              v-if="contextBudget.remaining != null"
              class="text-xs font-medium"
              :class="contextBudget.exceeded ? 'text-error-text' : 'text-success-text'"
            >
              {{
                contextBudget.exceeded
                  ? `超出 ${formatNumber(Math.abs(contextBudget.remaining))} Token`
                  : `剩余 ${formatNumber(contextBudget.remaining)} Token`
              }}
            </span>
          </div>

          <!-- 分段进度条（附带数字图例，不依赖颜色单一表达） -->
          <div
            class="flex h-[.75rem] w-full overflow-hidden rounded-full bg-fill-4"
            role="progressbar"
            :aria-valuenow="contextBudget.ratio != null ? Math.round(Math.min(100, contextBudget.ratio * 100)) : 0"
            aria-valuemin="0"
            aria-valuemax="100"
            :aria-label="`单次请求上下文利用率 ${contextBudget.ratioText}`"
          >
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

          <!-- 预算构成横排紧凑摘要 + 上限依据 -->
          <dl class="m-0 grid grid-cols-3 gap-[.8rem] text-xs tabular-nums">
            <div class="flex flex-col gap-[.2rem]">
              <dt class="inline-flex items-center gap-[.45rem] text-secondary">
                <i class="bench-budget-bar--input inline-block h-[.6rem] w-[.6rem] shrink-0 rounded-[.2rem]" />
                <span>目标输入</span>
              </dt>
              <dd class="m-0 font-medium text-strong">{{ formatNumber(contextBudget.input) }}</dd>
            </div>
            <div class="flex flex-col gap-[.2rem]">
              <dt class="inline-flex items-center gap-[.45rem] text-secondary">
                <i class="bench-budget-bar--output inline-block h-[.6rem] w-[.6rem] shrink-0 rounded-[.2rem]" />
                <span>最大输出</span>
              </dt>
              <dd class="m-0 font-medium text-strong">{{ formatNumber(contextBudget.output) }}</dd>
            </div>
            <div class="flex flex-col gap-[.2rem]">
              <dt class="inline-flex items-center gap-[.45rem] text-secondary">
                <i class="bench-budget-bar--margin inline-block h-[.6rem] w-[.6rem] shrink-0 rounded-[.2rem]" />
                <span>模板余量</span>
              </dt>
              <dd class="m-0 font-medium text-strong">{{ CONTEXT_TEMPLATE_MARGIN }}</dd>
            </div>
          </dl>

          <div class="mt-auto flex items-center justify-between gap-[1rem] border-t border-line pt-[.8rem] text-xs">
            <span class="shrink-0 text-secondary">上限依据</span>
            <span class="truncate text-right text-default" :title="contextBudget.source">
              {{ contextBudget.source }}
            </span>
          </div>
        </section>

        <!-- 独立模块：路由与端点策略 -->
        <section class="flex flex-col gap-[.75rem] rounded-[1rem] border border-line-strong bg-fill-1 px-[1.6rem] py-[1.1rem] xl:col-span-7">
          <div class="flex flex-wrap items-center justify-between gap-[.6rem]">
            <h3 class="m-0 text-sm font-semibold text-strong">路由与端点策略</h3>
            <n-tag
              size="small"
              :bordered="false"
              :type="profile.benchmarkable ? 'success' : 'warning'"
            >
              <template #icon>
                <n-icon :size="13">
                  <CheckmarkCircleOutline v-if="profile.benchmarkable" />
                  <AlertCircleOutline v-else />
                </n-icon>
              </template>
              可压测端点 {{ profile.benchmarkableCount }} / {{ profile.totalBindings }}
            </n-tag>
          </div>

          <!-- 轻量分隔线端点列表（不逐行套厚重卡片，状态同时显示语义色与文字） -->
          <div v-if="bindingsPreview.items.length" class="flex flex-col">
            <div class="divide-y divide-line border-y border-line">
              <div
                v-for="ep in bindingsPreview.items"
                :key="ep.id"
                class="flex flex-wrap items-center justify-between gap-x-[1rem] gap-y-[.4rem] py-[.65rem]"
              >
                <div class="flex min-w-0 flex-1 flex-col gap-[.15rem]">
                  <div class="flex min-w-0 flex-wrap items-center gap-[.6rem]">
                    <span class="truncate text-xs font-semibold text-strong" :title="ep.name">
                      {{ ep.name }}
                    </span>
                    <span
                      v-if="ep.providerText"
                      class="truncate text-xs text-secondary"
                      :title="ep.providerText"
                    >
                      {{ ep.providerText }}
                    </span>
                  </div>
                  <div class="flex flex-wrap items-center gap-x-[.9rem] gap-y-[.15rem] text-xs text-secondary tabular-nums">
                    <span>{{ ep.protocol }}</span>
                    <span>权重 {{ ep.weight }}</span>
                    <span>优先级 {{ ep.priority }}</span>
                  </div>
                </div>

                <div class="flex shrink-0 items-center gap-[.5rem]">
                  <n-tag
                    size="tiny"
                    :bordered="false"
                    :type="formatHealthTagType(ep.healthTone)"
                  >
                    <template #icon>
                      <span
                        class="inline-block h-[.5rem] w-[.5rem] rounded-full"
                        :class="`bench-health--${ep.healthTone}`"
                      />
                    </template>
                    {{ ep.healthLabel }}
                  </n-tag>
                  <n-tag
                    size="tiny"
                    :bordered="false"
                    :type="ep.benchmarkable ? 'info' : 'default'"
                  >
                    {{ ep.statusText }}
                  </n-tag>
                </div>
              </div>
            </div>

            <div v-if="bindingsPreview.hasOverflow" class="mt-[.55rem] flex justify-end">
              <button
                type="button"
                class="bench-link-btn cursor-pointer border-0 bg-transparent px-[.4rem] py-[.15rem] text-xs font-medium text-[var(--c-primary-text)] transition-opacity hover:opacity-80"
                @click="showAllBindings = !showAllBindings"
              >
                {{
                  showAllBindings
                    ? '收起部分端点'
                    : `展开全部 ${bindingsPreview.totalCount} 个端点（隐藏 ${bindingsPreview.overflowCount} 个）`
                }}
              </button>
            </div>
          </div>

          <div
            v-else
            class="flex items-center justify-center rounded-[.8rem] border border-dashed border-line-strong bg-fill-2 px-[1.4rem] py-[1.8rem] text-xs text-secondary"
          >
            当前模型暂未绑定路由端点
          </div>

          <!-- 可折叠网关超时与容错策略 -->
          <div class="mt-auto border-t border-line pt-[.8rem]">
            <button
              type="button"
              class="bench-gateway-toggle flex w-full cursor-pointer items-center justify-between gap-[1rem] rounded-[.5rem] border-0 bg-transparent px-0 py-[.15rem] text-left text-xs transition-colors"
              :aria-expanded="gatewayDetailOpen"
              @click="gatewayDetailOpen = !gatewayDetailOpen"
            >
              <span class="inline-flex items-center gap-[.45rem] font-medium text-default">
                <n-icon :size="14" class="text-icon transition-transform duration-200" :class="{ 'rotate-90': gatewayDetailOpen }">
                  <ChevronForwardOutline />
                </n-icon>
                <span>网关超时与容错策略</span>
              </span>
              <span class="truncate text-secondary tabular-nums">{{ gatewayCompactDigest }}</span>
            </button>

            <dl
              v-if="gatewayDetailOpen"
              class="m-0 mt-[.8rem] grid grid-cols-1 gap-x-[1.6rem] gap-y-[.6rem] rounded-[.6rem] border border-line bg-fill-2 px-[1.2rem] py-[.9rem] sm:grid-cols-2"
            >
              <div
                v-for="item in gatewaySummaryItems"
                :key="item.label"
                class="flex items-baseline justify-between gap-[.8rem] text-xs"
              >
                <dt class="shrink-0 text-secondary">{{ item.label }}</dt>
                <dd class="m-0 truncate font-medium text-strong tabular-nums" :title="item.value">
                  {{ item.value }}
                </dd>
              </div>
            </dl>
          </div>
        </section>
      </div>

      <!-- 模块 5：独立采集指标带（xl 起单行收口，保留单位、统计口径 Tooltip 与图例配色一致） -->
      <section class="rounded-[1rem] border border-line-strong bg-fill-1 px-[1.4rem] py-[.85rem]">
        <div class="flex flex-col gap-[.7rem] xl:flex-row xl:items-center xl:gap-[1.2rem]">
          <div class="flex shrink-0 items-center justify-between gap-[.6rem] xl:flex-col xl:items-start xl:gap-[.15rem]">
            <h3 class="m-0 text-xs font-semibold text-strong">采集指标</h3>
            <span class="text-xs text-secondary">待开始</span>
          </div>

          <div class="grid flex-1 grid-cols-1 gap-[.7rem] sm:grid-cols-2 xl:grid-cols-4">
            <div
              v-for="item in metricsFooter"
              :key="item.label"
              class="flex items-center justify-between gap-[.4rem] rounded-[.6rem] border border-line bg-fill-2 px-[.85rem] py-[.55rem]"
              :class="{ 'opacity-65': item.disabled }"
            >
              <div class="flex min-w-0 flex-col gap-[.15rem]">
                <span class="inline-flex min-w-0 items-center gap-[.45rem] text-xs font-semibold text-strong">
                  <i class="inline-block h-[.6rem] w-[.6rem] shrink-0 rounded-full" :class="item.dotClass" />
                  <span class="truncate" :class="{ 'line-through text-secondary': item.disabled }">
                    {{ item.label }}
                  </span>
                </span>
                <span class="truncate text-xs text-secondary tabular-nums" :title="item.detail">
                  {{ item.detail }}
                </span>
              </div>

              <div class="flex shrink-0 items-center gap-[.25rem]">
                <span class="rounded-[.4rem] border border-line bg-fill-1 px-[.45rem] py-[.1rem] text-xs text-secondary tabular-nums">
                  {{ item.unit }}
                </span>
                <n-tooltip trigger="hover" placement="top">
                  <template #trigger>
                    <button
                      type="button"
                      class="bench-info-trigger inline-flex h-[1.8rem] w-[1.8rem] shrink-0 cursor-help items-center justify-center rounded-[.4rem] border-0 bg-transparent text-icon transition-colors hover:bg-fill-4 hover:text-strong"
                      :aria-label="`${item.label}统计口径说明`"
                    >
                      <n-icon :size="13"><InformationCircleOutline /></n-icon>
                    </button>
                  </template>
                  <div class="max-w-[26rem] text-xs leading-relaxed">{{ item.definition }}</div>
                </n-tooltip>
              </div>
            </div>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.bench-secondary-btn:focus-visible,
.bench-link-btn:focus-visible,
.bench-gateway-toggle:focus-visible,
.bench-info-trigger:focus-visible,
.bench-preview-col:focus-visible {
  outline: 0.2rem solid var(--c-primary-edge);
  outline-offset: 0.1rem;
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
  border-top: 0.2rem solid var(--c-primary-text);
  transition: height 0.18s ease, background-color 0.15s ease;
}
.bench-stair-step--next {
  border-left: 1px dashed var(--c-line-strong);
}
.bench-stair-step--active {
  background: rgba(var(--n-primary-color), 0.28);
}

.bench-stair-riser-bar {
  position: absolute;
  top: -0.2rem;
  left: -0.1rem;
  width: 0.2rem;
  background: var(--c-primary-text);
  pointer-events: none;
}

.bench-stair-tick::before {
  content: "";
  position: absolute;
  top: 0;
  left: 0;
  width: 1px;
  height: 0.45rem;
  background: var(--c-line-strong);
}

.bench-stair-tick--last::after {
  content: "";
  position: absolute;
  top: 0;
  right: 0;
  width: 1px;
  height: 0.45rem;
  background: var(--c-line-strong);
}

.bench-fixed-bar {
  position: relative;
  border-top: 0.2rem solid var(--c-accent-teal);
  transition: height 0.18s ease;
}
.bench-fixed-bar::before {
  content: "";
  position: absolute;
  inset: 0;
  border-top-left-radius: 0.3rem;
  border-top-right-radius: 0.3rem;
  background: var(--c-accent-teal);
  opacity: 0.24;
  transition: opacity 0.15s ease;
  pointer-events: none;
}
.bench-fixed-bar--active::before {
  opacity: 0.42;
}

.bench-agent-bar {
  background: rgba(var(--n-primary-color), 0.2);
  border-top: 0.2rem solid var(--c-primary-text);
  transition: height 0.18s ease, background-color 0.15s ease;
}
.bench-agent-bar--peak {
  background: rgba(var(--n-primary-color), 0.34);
}
.bench-agent-bar--active {
  background: rgba(var(--n-primary-color), 0.46);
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

@media (prefers-reduced-motion: reduce) {
  .bench-stair-step,
  .bench-fixed-bar,
  .bench-agent-bar,
  .bench-mode-fade-enter-active,
  .bench-mode-fade-leave-active {
    transition: none !important;
  }
}
</style>
