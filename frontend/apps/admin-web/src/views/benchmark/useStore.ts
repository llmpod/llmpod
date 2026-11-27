import { ref } from 'vue'
import type { SelectOption, TagProps } from 'naive-ui'

export type BenchmarkMode = 'ramp' | 'fixed' | 'agent'
export type BenchmarkModelId = 'quickstart-chat' | 'long-context-chat'
export type PrefixCacheMode = 'reuse' | 'vary'
export type ThinkingEffort = 'low' | 'medium' | 'high'
export type BenchmarkStatus = '待开始' | '已完成' | '已停止'
export type BenchmarkTableView = 'performance' | 'requests'
export type BenchmarkTab = 'test' | 'history'
export type BenchmarkPercentile = 50 | 90 | 95 | 99

export interface BenchmarkConfig {
  model: BenchmarkModelId
  mode: BenchmarkMode
  context: number
  output: number
  stream: boolean
  start: number
  step: number
  max: number
  stageTime: number
  concurrency: number
  duration: number
  sessions: number
  sessionConcurrency: number
  tools: boolean
  toolCalls: number
  toolOutput: number
  turns: number
  prefixMode: PrefixCacheMode
  thinking: boolean
  effort: ThinkingEffort
}

export interface BenchmarkModelProfile {
  id: BenchmarkModelId
  optionLabel: string
  source: string
  detailLabel: string
  fields: ReadonlyArray<readonly [string, string]>
  details: ReadonlyArray<readonly [string, string | null]>
}

export interface LatencySample {
  ms: number
  count: number
}

export interface GenerationSample {
  outputTokens: number
  generationMs: number
  count: number
}

export interface BenchmarkStageRow {
  index: number
  label: string
  round: number
  toolExecutions: number
  from: number
  to: number
  concurrency: number
  seconds: number
  actualInput: number
  actualOutput: number
  reasoningTokens: number
  requests: number
  failed: number
  succeeded: number
  success: number
  tps: number
  ttft50: number | null
  ttft90: number | null
  ttft95: number | null
  ttft99: number | null
  latencySamples: LatencySample[]
  tpot: number | null
  total: number
  reqps: number
  generationSamples: GenerationSample[]
  speed: number | null
}

export interface BenchmarkSummary {
  requests: number
  succeeded: number
  inputTokens: number
  outputTokens: number
  seconds: number
  outputThroughput: number | null
  ttft95: number | null
  meanInput: number | null
  meanOutput: number | null
  meanResponseMs: number | null
}

export interface BenchmarkHistoryRecord {
  id: string
  config: BenchmarkConfig
  progress: number
  status: Exclude<BenchmarkStatus, '待开始'>
  time: string
}

export interface BenchmarkHistoryRow {
  id: string
  record: BenchmarkHistoryRecord
  model: BenchmarkModelId
  mode: BenchmarkMode
  modeLabel: string
  streamLabel: string
  concurrencyText: string
  durationText: string
  requestsText: string
  successRateText: string
  throughputText: string
  ttft95Text: string
  status: Exclude<BenchmarkStatus, '待开始'>
  time: string
}

export interface PlanningStage {
  index: number
  value: number
}

export interface PlanningSummary {
  stats: Array<[string, string]>
  stages: PlanningStage[]
  caption: string
}

export interface AgentLoadEstimate {
  turns: number
  toolCalls: number
  thinking: boolean
  requestsPerSession: number
  plannedRequests: number
  plannedTools: number
  input: number
  cacheScale: number
  thinkingScale: number
}

export interface DetailSnapshotItem {
  label: string
  value: string
  wide?: boolean
}

export const BENCHMARK_STORAGE_KEY = 'llmpod:admin:benchmark-config'

export const BENCHMARK_PERCENTILES: readonly BenchmarkPercentile[] = [50, 90, 95, 99]

export const MODE_NAMES: Record<BenchmarkMode, string> = {
  ramp: '阶梯压力测试',
  fixed: '固定并发测试',
  agent: 'Coding Agent 测试',
}

export interface BenchmarkModeTagConfig {
  label: string
  type?: TagProps['type']
  color?: TagProps['color']
}

/** 测试类型标签配色: 三种类型区分色相,全走主题语义或明暗自适应设计 token */
export const MODE_TAG_MAP: Record<BenchmarkMode, BenchmarkModeTagConfig> = {
  ramp: {
    label: MODE_NAMES.ramp,
    type: 'info',
  },
  fixed: {
    label: MODE_NAMES.fixed,
    color: {
      color: 'var(--c-tag-teal)',
      textColor: 'var(--c-accent-teal)',
    },
  },
  agent: {
    label: MODE_NAMES.agent,
    type: 'warning',
  },
}

export const EFFORT_LABELS: Record<ThinkingEffort, string> = {
  low: '低',
  medium: '中',
  high: '高',
}

export const CONTEXT_PRESETS: readonly number[] = [1000, 10000, 20000, 32000, 64000]
export const OUTPUT_PRESETS: readonly number[] = [256, 512, 1000, 2000]

/** 字段结构对齐 LLMPod 发布、端点、部署、模型及集群拓扑接口; 当前为前端演示模型画像 */
export const MODEL_PROFILES: Record<BenchmarkModelId, BenchmarkModelProfile> = {
  'quickstart-chat': {
    id: 'quickstart-chat',
    optionLabel: 'quickstart-chat（本地）',
    source: '本地部署',
    detailLabel: '查看部署详情',
    fields: [
      ['推理引擎', 'vLLM'],
      ['GPU 配置', 'NVIDIA L40S × 2'],
      ['部署上下文', '32,768 Token'],
      ['就绪副本', '2 / 2'],
      ['单副本并行', 'TP 1 / PP 1 / EP 1'],
      ['量化方式', 'AWQ'],
    ],
    details: [
      ['部署名称', 'quickstart-vllm'],
      ['所属集群', '推理集群 A'],
      ['运行节点', 'gpu-node-01、gpu-node-02'],
      ['单卡显存', '48 GB'],
      ['模型原生上下文', '131,072 Token'],
      ['权重格式 / 大小', 'safetensors / 4.7 GB'],
      ['容器镜像', 'vllm/vllm-openai'],
      ['镜像版本', null],
    ],
  },
  'long-context-chat': {
    id: 'long-context-chat',
    optionLabel: 'long-context-chat（外部）',
    source: '外部服务',
    detailLabel: '查看模型详情',
    fields: [
      ['供应商', '云服务'],
      ['上游模型', 'long-context-v1'],
      ['最大上下文（登记）', '128,000 Token'],
      ['接入协议', 'OpenAI 兼容'],
      ['模型类型', '文本生成'],
      ['能力标签', '思考 / 工具调用'],
    ],
    details: [
      ['发布状态', '已发布'],
      ['端点名称', '长上下文服务'],
      ['上下文来源', '网关发布配置'],
    ],
  },
}

export const MODEL_OPTIONS: SelectOption[] = Object.values(MODEL_PROFILES).map((profile) => ({
  label: profile.optionLabel,
  value: profile.id,
}))

export const MODE_OPTIONS: SelectOption[] = [
  { label: MODE_NAMES.ramp, value: 'ramp' },
  { label: MODE_NAMES.fixed, value: 'fixed' },
  { label: MODE_NAMES.agent, value: 'agent' },
]

export const HISTORY_MODE_FILTER_OPTIONS: SelectOption[] = [
  { label: '全部类型', value: '' },
  ...MODE_OPTIONS,
]

export const PREFIX_MODE_OPTIONS: SelectOption[] = [
  { label: '命中式 · 复用前缀', value: 'reuse' },
  { label: '非命中式 · 更换前缀', value: 'vary' },
]

export const EFFORT_OPTIONS: SelectOption[] = [
  { label: EFFORT_LABELS.low, value: 'low' },
  { label: EFFORT_LABELS.medium, value: 'medium' },
  { label: EFFORT_LABELS.high, value: 'high' },
]

export const DEFAULT_BENCHMARK_CONFIG: BenchmarkConfig = {
  model: 'quickstart-chat',
  mode: 'ramp',
  context: 10000,
  output: 512,
  stream: true,
  start: 4,
  step: 4,
  max: 32,
  stageTime: 30,
  concurrency: 1,
  duration: 120,
  sessions: 10,
  sessionConcurrency: 2,
  tools: true,
  toolCalls: 2,
  toolOutput: 1000,
  turns: 5,
  prefixMode: 'reuse',
  thinking: false,
  effort: 'medium',
}

export const AGENT_BENCHMARK_DEFINITION =
  '总会话数决定工作量，并发会话数仅限制同时运行的会话。每轮按固定脚本串行执行工具往返，N 次工具往返对应 N + 1 次模型请求，工具调用另计。计划总量不含重试，提前停止时实际请求数会减少。指标按单次模型请求统计。'

export const BENCHMARK_DEFINITIONS: readonly string[] = [
  '每张图使用相同的时间轴；图上方的数字均对应当前选中的时段。首 Token 延迟、生成速度按该时段完成的有效请求统计。',
  '首 Token 延迟：从发送请求到收到第一个生成片段，包含思考内容。P50、P90、P95、P99 分别表示 50%、90%、95%、99% 的样本不超过该耗时。测试记录中的 P95 合并全程已完成时段的有效请求样本计算。',
  '平均生成速度：先计算每个成功请求的（输出 Token 数 − 1）÷ 首个至最后一个 Token 的时间，再取算术平均。非流式或输出不足两个 Token 时不统计。',
  '输出吞吐量：该时段成功请求的输出 Token 合计 ÷ 时段长度。对话并发数为该时段同时活跃会话数的峰值。',
  '全程汇总包含全部已完成时段；单请求平均输入、输出和响应耗时按成功请求数加权计算，不随时段选择变化。',
  '总请求次数包含成功和失败的模型请求，不含工具执行次数。Token 总量按已完成时段的成功请求累计：输入包含重复发送的上下文和工具返回，输出包含思考内容。',
  '最大输出是单次模型请求的上限，Think 开启时包含思考 Token，实际输出可能提前结束。',
]

export function formatCompactToken(value: number): string {
  return value >= 1000 && value % 1000 === 0 ? `${value / 1000}K` : String(value)
}

export function formatNumber(value: number | null | undefined, digits = 0): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return value.toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
}

export function formatDuration(seconds: number): string {
  if (seconds < 60) {
    return `${formatNumber(seconds, seconds % 1 ? 1 : 0)} 秒`
  }
  return `${formatNumber(seconds / 60, seconds % 60 ? 1 : 0)} 分钟`
}

export function formatTimeRange(row: Pick<BenchmarkStageRow, 'from' | 'to'>): string {
  const fromText = formatNumber(row.from, row.from % 1 ? 1 : 0)
  const toText = formatNumber(row.to, row.to % 1 ? 1 : 0)
  return `${fromText}–${toText} 秒`
}

export function formatStageName(
  config: BenchmarkConfig,
  row: Pick<BenchmarkStageRow, 'round' | 'concurrency' | 'from' | 'to'>,
): string {
  if (config.mode === 'agent') return `第 ${row.round} 轮`
  if (config.mode === 'ramp') return `并发 ${row.concurrency}`
  return formatTimeRange(row)
}

export function stagesFor(config: BenchmarkConfig): number[] {
  if (config.mode === 'agent') {
    return Array.from({ length: config.turns }, () => config.sessionConcurrency)
  }
  if (config.mode !== 'ramp') {
    return Array.from({ length: 8 }, () => config.concurrency)
  }
  const stages: number[] = []
  for (let current = config.start; current < config.max; current += config.step) {
    stages.push(current)
  }
  stages.push(config.max)
  return stages
}

export function agentLoad(config: BenchmarkConfig, roundIndex = 0): AgentLoadEstimate {
  const active = config.mode === 'agent'
  const turns = active ? config.turns : 1
  const toolCalls = active && config.tools ? config.toolCalls : 0
  const thinking = active && config.thinking
  const toolTokens = toolCalls ? toolCalls * config.toolOutput : 0
  const historyTokens = active
    ? roundIndex * (config.output * 0.8 * (toolCalls + 1) + toolTokens) + toolTokens / 2
    : 0
  const requestsPerSession = turns * (toolCalls + 1)
  const thinkingScaleMap: Record<ThinkingEffort, number> = {
    low: 1.12,
    medium: 1.35,
    high: 1.7,
  }
  return {
    turns,
    toolCalls,
    thinking,
    requestsPerSession,
    plannedRequests: active ? config.sessions * requestsPerSession : 0,
    plannedTools: active ? config.sessions * turns * toolCalls : 0,
    input: config.context + historyTokens + (toolCalls ? 256 : 0),
    cacheScale: active && config.prefixMode === 'reuse' && roundIndex > 0 ? 0.6 : 1,
    thinkingScale: thinking ? thinkingScaleMap[config.effort] : 1,
  }
}

export function validateBenchmarkConfig(config: Partial<BenchmarkConfig>): string {
  if (
    !config.mode ||
    !Object.hasOwn(MODE_NAMES, config.mode) ||
    !config.model ||
    !Object.hasOwn(MODEL_PROFILES, config.model)
  ) {
    return '请选择有效的模型与测试类型。'
  }
  if (typeof config.stream !== 'boolean') return '请选择有效的输出方式。'
  if (
    typeof config.context !== 'number' ||
    !Number.isInteger(config.context) ||
    config.context < 1 ||
    config.context > 128000
  ) {
    return '上下文长度请输入 1–128,000 的整数。'
  }
  if (
    typeof config.output !== 'number' ||
    !Number.isInteger(config.output) ||
    config.output < 1 ||
    config.output > 16000
  ) {
    return '输出上限请输入 1–16,000 的整数。'
  }

  if (config.mode === 'agent') {
    if (
      typeof config.sessions !== 'number' ||
      !Number.isInteger(config.sessions) ||
      config.sessions < 1 ||
      config.sessions > 1000
    ) {
      return '总会话数请输入 1–1,000 的整数。'
    }
    if (
      typeof config.sessionConcurrency !== 'number' ||
      !Number.isInteger(config.sessionConcurrency) ||
      config.sessionConcurrency < 1 ||
      config.sessionConcurrency > 128 ||
      config.sessionConcurrency > config.sessions
    ) {
      return '并发会话数须为正整数，不超过总会话数和 128。'
    }
    if (
      typeof config.turns !== 'number' ||
      !Number.isInteger(config.turns) ||
      config.turns < 1 ||
      config.turns > 20
    ) {
      return '每会话对话轮数请输入 1–20 的整数。'
    }
    if (typeof config.tools !== 'boolean' || typeof config.thinking !== 'boolean') {
      return '请选择有效的 Agent 参数。'
    }
    if (
      config.tools &&
      (typeof config.toolCalls !== 'number' ||
        !Number.isInteger(config.toolCalls) ||
        config.toolCalls < 1 ||
        config.toolCalls > 8)
    ) {
      return '每轮工具往返次数请输入 1–8 的整数。'
    }
    if (
      config.tools &&
      (typeof config.toolOutput !== 'number' ||
        !Number.isInteger(config.toolOutput) ||
        config.toolOutput < 1 ||
        config.toolOutput > 16000)
    ) {
      return '工具返回长度请输入 1–16,000 的整数。'
    }
    if (config.turns > 1 && config.prefixMode !== 'reuse' && config.prefixMode !== 'vary') {
      return '请选择有效的前缀缓存模式。'
    }
    if (config.thinking && (!config.effort || !Object.hasOwn(EFFORT_LABELS, config.effort))) {
      return '请选择有效的思考等级。'
    }
    return ''
  }

  const values =
    config.mode === 'ramp'
      ? [config.start, config.step, config.max, config.stageTime]
      : [config.concurrency, config.duration]
  if (values.some((item) => typeof item !== 'number' || !Number.isInteger(item) || item <= 0)) {
    return '并发和时长请输入大于 0 的整数。'
  }
  if (config.mode === 'ramp' && (config.max as number) < (config.start as number)) {
    return '最高并发不能小于起始并发。'
  }
  const peakConcurrency = config.mode === 'ramp' ? (config.max as number) : (config.concurrency as number)
  if (peakConcurrency > 128) return '最高支持 128 并发。'
  if (config.mode === 'ramp' && (config.step as number) > 128) return '每级增加不能超过 128。'
  if (config.mode === 'ramp' && (config.stageTime as number) > 600) {
    return '每级时长不能超过 600 秒。'
  }
  if (config.mode === 'fixed' && (config.duration as number) > 3600) {
    return '持续时间不能超过 3,600 秒。'
  }
  return ''
}

export function normalizeSavedConfig(incoming: unknown): BenchmarkConfig | null {
  if (!incoming || typeof incoming !== 'object') return null
  const raw = incoming as Record<string, unknown>
  const rawMode = raw.mode
  const normalizedMode =
    rawMode === 'basic' || rawMode === 'soak' ? 'fixed' : rawMode
  const candidate = {
    ...DEFAULT_BENCHMARK_CONFIG,
    ...raw,
    mode: normalizedMode,
  } as BenchmarkConfig
  return validateBenchmarkConfig(candidate) ? null : candidate
}

export function buildPlanningSummary(config: BenchmarkConfig): PlanningSummary | null {
  if (validateBenchmarkConfig(config)) return null
  if (config.mode === 'agent') {
    const load = agentLoad(config)
    return {
      stats: [
        ['计划模型请求', `${formatNumber(load.plannedRequests)} 次`],
        ['总会话数', `${config.sessions} 个`],
        ['并发会话数', `${config.sessionConcurrency} 个`],
        ['每会话轮数', `${config.turns} 轮`],
      ],
      stages: [],
      caption: '',
    }
  }
  if (config.mode === 'fixed') {
    return {
      stats: [
        ['计划时长', formatDuration(config.duration)],
        ['固定并发', `${config.concurrency} 个`],
        ['请求方式', config.stream ? '流式输出' : '非流式输出'],
      ],
      stages: [],
      caption: '',
    }
  }
  const stages = stagesFor(config)
  return {
    stats: [
      ['计划时长', formatDuration(stages.length * config.stageTime)],
      ['压力阶段', `${stages.length} 级`],
      ['最高并发', `${config.max} 个`],
    ],
    stages: stages.map((value, index) => ({ index, value })),
    caption: `每级 ${formatDuration(config.stageTime)} · 并发 ${config.start} → ${config.max}${stages.length > 8 ? ' · 图中展示关键阶段' : ''}`,
  }
}

export function buildConfigPlanPreview(config: BenchmarkConfig): {
  error: string
  loadText: string
  durationNote: string
  agentPlannedRequests: number
  agentFormula: string
} {
  const error = validateBenchmarkConfig(config)
  if (error) {
    return {
      error,
      loadText: error,
      durationNote: '',
      agentPlannedRequests: 0,
      agentFormula: '',
    }
  }
  if (config.mode === 'agent') {
    const load = agentLoad(config)
    const multiplier = load.toolCalls ? `(${load.toolCalls} + 1)` : '1'
    return {
      error: '',
      loadText: '',
      durationNote: '',
      agentPlannedRequests: load.plannedRequests,
      agentFormula: `${config.sessions} 会话 × ${config.turns} 轮 × ${multiplier} 次`,
    }
  }
  const stages = stagesFor(config)
  const path =
    stages.length > 9
      ? `${stages.slice(0, 4).join(' → ')} → … → ${stages[stages.length - 1]}`
      : stages.join(' → ')
  return {
    error: '',
    loadText: config.mode === 'ramp' ? `并发 ${path}` : `固定 ${config.concurrency} 并发`,
    durationNote:
      config.mode === 'ramp'
        ? `${stages.length} 个阶段 · ${formatDuration(stages.length * config.stageTime)}`
        : `持续 ${formatDuration(config.duration)}`,
    agentPlannedRequests: 0,
    agentFormula: '',
  }
}

export function meanRequestSpeed(samples: readonly GenerationSample[]): number | null {
  let weightedSpeed = 0
  let totalCount = 0
  for (const sample of samples) {
    if (sample.outputTokens < 2 || sample.generationMs <= 0 || sample.count <= 0) continue
    weightedSpeed += (((sample.outputTokens - 1) * 1000) / sample.generationMs) * sample.count
    totalCount += sample.count
  }
  return totalCount ? weightedSpeed / totalCount : null
}

export function latencyPercentile(
  samples: readonly LatencySample[],
  percentile: number,
): number | null {
  const sorted = samples
    .filter(
      (sample) =>
        Number.isFinite(sample.ms) &&
        sample.ms >= 0 &&
        Number.isInteger(sample.count) &&
        sample.count > 0,
    )
    .sort((left, right) => left.ms - right.ms)
  const totalCount = sorted.reduce((sum, sample) => sum + sample.count, 0)
  if (!totalCount) return null
  const rank = Math.ceil((totalCount * percentile) / 100)
  let cumulative = 0
  for (const sample of sorted) {
    cumulative += sample.count
    if (cumulative >= rank) return sample.ms
  }
  return null
}

export function makeBenchmarkRows(config: BenchmarkConfig): BenchmarkStageRow[] {
  const isAgent = config.mode === 'agent'
  const jitterSamples = [1, 1.015, 0.992, 1.008, 0.987, 1.003, 0.996, 1.01]
  const reasoningShareMap: Record<ThinkingEffort, number> = {
    low: 0.2,
    medium: 0.45,
    high: 0.65,
  }
  const stages = stagesFor(config)
  let elapsed = 0

  return stages.map((concurrency, stageIndex) => {
    const load = agentLoad(config, stageIndex)
    const factor =
      (1 + Math.max(0, load.input / 10000 - 1) * 0.18) *
      (config.model === 'long-context-chat' ? 1.2 : 1)
    const jitter = config.mode === 'ramp' ? 1 : jitterSamples[stageIndex % jitterSamples.length]!
    const firstToken = Math.round(
      (165 + 795 * Math.pow(concurrency / 32, 2.6)) *
        factor *
        jitter *
        load.cacheScale *
        load.thinkingScale,
    )
    const anchorTtft50 = Math.round(firstToken * 0.62)
    const anchorTtft90 = Math.round(firstToken * 0.88)
    const anchorTtft95 = firstToken
    const anchorTtft99 = Math.round(firstToken * (1.28 + concurrency / 320))
    const decodeTime =
      ((18.6 + 22 * Math.pow(concurrency / 28, 1.8)) *
        Math.sqrt(factor) *
        Math.sqrt(load.thinkingScale)) /
      jitter
    const actualInput = Math.round(load.input + 24 + (stageIndex % 3))
    const actualOutput = Math.min(
      config.output,
      Math.max(
        1,
        Math.round(config.output * (0.76 + (stageIndex % 3) * 0.04) * Math.sqrt(load.thinkingScale)),
      ),
    )
    const reasoningTokens = load.thinking
      ? Math.round(actualOutput * reasoningShareMap[config.effort])
      : 0
    const total = Math.round(firstToken + (actualOutput - 1) * decodeTime)
    const seconds = isAgent
      ? (Math.ceil(config.sessions / concurrency) * (load.toolCalls + 1) * Math.max(total, 1)) /
        1000
      : config.mode === 'ramp'
        ? config.stageTime
        : config.duration / 8
    const requests = isAgent
      ? config.sessions * (load.toolCalls + 1)
      : Math.max(1, Math.round(((concurrency * seconds * 1000) / Math.max(total, 1)) * 0.92))
    const failed = Math.round(requests * Math.min(0.15, Math.max(0, (concurrency - 20) / 1500)))
    const succeeded = requests - failed

    const anchors: Array<[number, number]> = [
      [0, firstToken * 0.3],
      [50, anchorTtft50],
      [90, anchorTtft90],
      [95, anchorTtft95],
      [99, anchorTtft99],
      [100, anchorTtft99 * 1.08],
    ]
    const latencySamples: LatencySample[] = config.stream
      ? Array.from({ length: 100 }, (_, bucketIndex) => {
          const pct = bucketIndex + 1
          const upperIndex = anchors.findIndex(([rank]) => rank >= pct)
          const [lowPct, lowMs] = anchors[upperIndex - 1]!
          const [highPct, highMs] = anchors[upperIndex]!
          return {
            ms: Math.round(lowMs + ((highMs - lowMs) * (pct - lowPct)) / (highPct - lowPct)),
            count:
              Math.floor((succeeded * pct) / 100) - Math.floor((succeeded * bucketIndex) / 100),
          }
        }).filter((sample) => sample.count > 0)
      : []

    const ttft50 = latencyPercentile(latencySamples, 50)
    const ttft90 = latencyPercentile(latencySamples, 90)
    const ttft95 = latencyPercentile(latencySamples, 95)
    const ttft99 = latencyPercentile(latencySamples, 99)

    const tpot = config.stream && actualOutput > 1 ? decodeTime : null
    const generationSamples: GenerationSample[] =
      tpot == null
        ? []
        : [0.88, 0.95, 1, 1.07, 1.18].map((scale, bucketIndex) => ({
            outputTokens: actualOutput,
            generationMs: (actualOutput - 1) * tpot * scale,
            count: Math.floor(succeeded / 5) + (bucketIndex < succeeded % 5 ? 1 : 0),
          }))

    const from = elapsed
    elapsed += seconds

    return {
      index: stageIndex,
      label: isAgent
        ? String(stageIndex + 1)
        : config.mode === 'ramp'
          ? String(concurrency)
          : String(elapsed),
      round: stageIndex + 1,
      toolExecutions: isAgent ? config.sessions * load.toolCalls : 0,
      from,
      to: elapsed,
      concurrency,
      seconds,
      actualInput,
      actualOutput,
      reasoningTokens,
      requests,
      failed,
      succeeded,
      success: (succeeded / requests) * 100,
      tps: (succeeded * actualOutput) / seconds,
      ttft50,
      ttft90,
      ttft95,
      ttft99,
      latencySamples,
      tpot,
      total,
      reqps: succeeded / seconds,
      generationSamples,
      speed: meanRequestSpeed(generationSamples),
    }
  })
}

export function rowsForProgress(config: BenchmarkConfig, progress = 100): BenchmarkStageRow[] {
  const rows = makeBenchmarkRows(config)
  return rows.slice(0, Math.floor((rows.length * progress) / 100))
}

export function summarizeRows(rows: readonly BenchmarkStageRow[]): BenchmarkSummary {
  let requests = 0
  let succeeded = 0
  let inputTokens = 0
  let outputTokens = 0
  let responseMs = 0
  let seconds = 0

  for (const row of rows) {
    requests += row.requests
    succeeded += row.succeeded
    inputTokens += row.succeeded * row.actualInput
    outputTokens += row.succeeded * row.actualOutput
    responseMs += row.succeeded * row.total
    seconds += row.seconds
  }

  return {
    requests,
    succeeded,
    inputTokens,
    outputTokens,
    seconds,
    outputThroughput: seconds ? outputTokens / seconds : null,
    ttft95: latencyPercentile(
      rows.flatMap((row) => row.latencySamples),
      95,
    ),
    meanInput: succeeded ? inputTokens / succeeded : null,
    meanOutput: succeeded ? outputTokens / succeeded : null,
    meanResponseMs: succeeded ? responseMs / succeeded : null,
  }
}

export function buildStepChangeText(
  config: BenchmarkConfig,
  rows: readonly BenchmarkStageRow[],
  percentile: BenchmarkPercentile = 95,
): string {
  const current = rows[rows.length - 1]
  const previous = rows[rows.length - 2]
  if (!current || !previous) return ''
  const throughputDelta = (current.tps / previous.tps - 1) * 100
  const ttftKey = `ttft${percentile}` as const
  const currentLatency = config.stream ? (current[ttftKey] ?? current.total) : current.total
  const previousLatency = config.stream ? (previous[ttftKey] ?? previous.total) : previous.total
  const latencyDelta = (currentLatency / previousLatency - 1) * 100
  const latencyLabel = config.stream ? `首 Token 延迟 P${percentile}` : '平均完整响应耗时'
  return `并发 ${previous.concurrency} → ${current.concurrency}：吞吐${throughputDelta >= 0 ? '提升 ' : '下降 '}${formatNumber(Math.abs(throughputDelta), 1)}%，${latencyLabel} ${latencyDelta >= 0 ? '增加 ' : '减少 '}${formatNumber(Math.abs(latencyDelta), 1)}%`
}

export function buildResultNote(
  config: BenchmarkConfig,
  rows: readonly BenchmarkStageRow[],
  percentile: BenchmarkPercentile = 95,
): [string, string] | null {
  if (!rows.length) return null
  if (config.mode === 'agent') {
    const requests = rows.reduce((sum, row) => sum + row.requests, 0)
    const tools = rows.reduce((sum, row) => sum + row.toolExecutions, 0)
    return [
      '实际模型请求',
      `${formatNumber(requests)} / ${formatNumber(agentLoad(config).plannedRequests)} 次${config.tools ? `，工具调用 ${formatNumber(tools)} 次` : ''}`,
    ]
  }
  if (config.mode === 'ramp') {
    return rows.length > 1 ? ['最后两级变化', buildStepChangeText(config, rows, percentile)] : null
  }
  const values = rows.map((row) => row.tps)
  const text =
    values.length > 1
      ? `${formatNumber(Math.min(...values), 1)}–${formatNumber(Math.max(...values), 1)} tok/s`
      : `${formatNumber(values[0], 1)} tok/s`
  return ['输出吞吐范围', text]
}

export function buildDetailSnapshot(
  config: BenchmarkConfig,
  rows: readonly BenchmarkStageRow[],
  selectedRow: BenchmarkStageRow | undefined,
  status: BenchmarkStatus,
  totalStageCount: number,
): DetailSnapshotItem[] {
  const profile = MODEL_PROFILES[config.model]
  const isAgent = config.mode === 'agent'
  const resultUnit = isAgent ? ' 轮对话' : config.mode === 'ramp' ? ' 个阶段' : ' 个时间段'
  const items: DetailSnapshotItem[] = [
    { label: '模型', value: config.model },
    { label: '模型来源', value: profile.source },
    {
      label: '初始输入 / 单次最大输出',
      value: `${formatNumber(config.context)} / ${formatNumber(config.output)} Token`,
    },
    { label: '输出方式', value: config.stream ? '流式输出' : '非流式输出' },
    ...profile.fields.map(([label, value]) => ({ label, value })),
    ...profile.details.map(([label, value]) => ({ label, value: value ?? '未提供' })),
  ]

  if (isAgent) {
    const load = agentLoad(config)
    items.push(
      { label: '会话总量 / 并发', value: `${config.sessions} 个 / ${config.sessionConcurrency} 个` },
      {
        label: '工具使用',
        value: config.tools
          ? `每轮 ${config.toolCalls} 次，每次返回 ${formatNumber(config.toolOutput)} Token`
          : '关闭',
      },
      { label: '对话轮数', value: `${load.turns} 轮 / 会话` },
      {
        label: '前缀缓存',
        value:
          config.turns > 1
            ? config.prefixMode === 'reuse'
              ? '复用前缀 · 预期命中'
              : '更换前缀 · 预期不命中'
            : '未指定',
      },
      {
        label: 'Think',
        value: config.thinking ? `开启 · ${EFFORT_LABELS[config.effort]}等级` : '关闭',
      },
      {
        label: '计划模型请求',
        value: `${formatNumber(load.plannedRequests)} 次（每会话 ${load.requestsPerSession} 次）`,
      },
      { label: '计划工具调用', value: `${formatNumber(load.plannedTools)} 次` },
      { label: '实际缓存命中', value: '未采集' },
    )
    if (config.thinking) {
      items.push({
        label: '平均思考 / 正文输出',
        value: selectedRow
          ? `${formatNumber(selectedRow.reasoningTokens)} / ${formatNumber(selectedRow.actualOutput - selectedRow.reasoningTokens)} Token`
          : '—',
      })
    }
  } else {
    items.push(
      {
        label: '压力设置',
        value:
          config.mode === 'ramp'
            ? `${config.start} 起始，每级增加 ${config.step}，最高 ${config.max}`
            : `固定 ${config.concurrency} 并发`,
      },
      {
        label: '计划时长',
        value:
          config.mode === 'ramp'
            ? `${totalStageCount} 阶段 × ${formatDuration(config.stageTime)}`
            : formatDuration(config.duration),
      },
    )
  }

  if (status === '已停止') {
    items.push({ label: '报告范围', value: `仅含已完成的 ${rows.length}${resultUnit}` })
  }

  const note = buildResultNote(config, rows)
  if (note) {
    items.push({ label: note[0], value: note[1], wide: true })
  }

  return items
}

export function formatHistoryRow(record: BenchmarkHistoryRecord): BenchmarkHistoryRow {
  const config = record.config
  const rows = rowsForProgress(config, record.progress)
  const totals = summarizeRows(rows)
  const concurrencyText =
    config.mode === 'agent'
      ? String(config.sessionConcurrency)
      : config.mode === 'ramp'
        ? `${config.start} → ${config.max}`
        : String(config.concurrency)
  return {
    id: record.id,
    record,
    model: config.model,
    mode: config.mode,
    modeLabel: MODE_NAMES[config.mode],
    streamLabel: config.stream ? '流式' : '非流式',
    concurrencyText,
    durationText: rows.length ? formatDuration(totals.seconds) : '—',
    requestsText: rows.length ? formatNumber(totals.requests) : '—',
    successRateText: totals.requests
      ? `${formatNumber((totals.succeeded / totals.requests) * 100, 1)}%`
      : '—',
    throughputText: formatNumber(totals.outputThroughput, 1),
    ttft95Text: totals.ttft95 == null ? '—' : `${formatNumber(totals.ttft95)} ms`,
    status: record.status,
    time: record.time,
  }
}

function createInitialHistory(): BenchmarkHistoryRecord[] {
  return [
    {
      id: 'bench-seed-1',
      config: { ...DEFAULT_BENCHMARK_CONFIG },
      progress: 100,
      status: '已完成',
      time: '今天 14:32',
    },
    {
      id: 'bench-seed-2',
      config: { ...DEFAULT_BENCHMARK_CONFIG, mode: 'fixed', concurrency: 1, duration: 120 },
      progress: 100,
      status: '已完成',
      time: '今天 14:18',
    },
    {
      id: 'bench-seed-3',
      config: { ...DEFAULT_BENCHMARK_CONFIG, mode: 'fixed', concurrency: 8, duration: 600 },
      progress: 100,
      status: '已完成',
      time: '今天 13:40',
    },
  ]
}

const historyRecords = ref<BenchmarkHistoryRecord[]>(createInitialHistory())
let nextRecordSequence = 4
const listeners = new Set<() => void>()

function notify(): void {
  listeners.forEach((listener) => listener())
}

/** 单测复位用:恢复内置历史记录并清空订阅以外的序列号 */
export function resetBenchmarkStore(): void {
  historyRecords.value = createInitialHistory()
  nextRecordSequence = 4
  notify()
}

export interface HistoryQueryParams {
  page?: number
  pageSize?: number
  mode?: '' | BenchmarkMode
  keyword?: string
}

export function useStore() {
  const requestHistory = async (params: HistoryQueryParams = {}) => {
    const modeFilter = params.mode ?? ''
    const keyword = (params.keyword ?? '').trim().toLowerCase()
    const filtered = historyRecords.value.map(formatHistoryRow).filter((row) => {
      if (modeFilter && row.record.config.mode !== modeFilter) return false
      if (
        keyword &&
        !row.model.toLowerCase().includes(keyword) &&
        !row.modeLabel.toLowerCase().includes(keyword)
      ) {
        return false
      }
      return true
    })
    const total = filtered.length
    const page = params.page ?? 1
    const pageSize = params.pageSize ?? 20
    const startIndex = (page - 1) * pageSize
    return {
      data: filtered.slice(startIndex, startIndex + pageSize),
      total,
    }
  }

  const prependHistory = (payload: {
    config: BenchmarkConfig
    progress: number
    status: Exclude<BenchmarkStatus, '待开始'>
    time: string
  }): BenchmarkHistoryRecord => {
    const record: BenchmarkHistoryRecord = {
      id: `bench-run-${nextRecordSequence++}`,
      config: { ...payload.config },
      progress: payload.progress,
      status: payload.status,
      time: payload.time,
    }
    historyRecords.value = [record, ...historyRecords.value]
    notify()
    return record
  }

  const subscribe = (listener: () => void): (() => void) => {
    listeners.add(listener)
    return () => {
      listeners.delete(listener)
    }
  }

  return {
    historyRecords,
    requestHistory,
    prependHistory,
    subscribe,
  }
}
