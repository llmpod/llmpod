import { ref } from 'vue'
import type { SelectOption, TagProps } from 'naive-ui'
import type { TableRequestContext } from '@repo/hooks'
import {
  createBenchmarkRun,
  deleteBenchmarkRun,
  getBenchmarkRun,
  getBenchmarkRunIntervals,
  getBenchmarkRunReport,
  listBenchmarkModels,
  listBenchmarkRuns,
  stopBenchmarkRun,
  type BenchmarkBindingSnapshot,
  type BenchmarkDefinitionItem,
  type BenchmarkDeploymentSnapshot,
  type BenchmarkFailureBucket,
  type BenchmarkIntervalData,
  type BenchmarkLanding,
  type BenchmarkMode,
  type BenchmarkModelSnapshot,
  type BenchmarkModelSource,
  type BenchmarkReportData,
  type BenchmarkRequestOptions,
  type BenchmarkRunData,
  type BenchmarkRunDetailData,
  type BenchmarkRunId,
  type BenchmarkRunStatus,
  type BenchmarkRunSummary,
  type CreateBenchmarkRunOptions,
  type CreateBenchmarkRunPayload,
  type PrefixCacheMode,
  type ThinkingEffort,
} from '@/api/benchmark'

export type {
  BenchmarkBindingSnapshot,
  BenchmarkDefinitionItem,
  BenchmarkDeploymentSnapshot,
  BenchmarkFailureBucket,
  BenchmarkIntervalData,
  BenchmarkLanding,
  BenchmarkMode,
  BenchmarkModelSnapshot,
  BenchmarkModelSource,
  BenchmarkReportData,
  BenchmarkRunData,
  BenchmarkRunDetailData,
  BenchmarkRunId,
  BenchmarkRunStatus,
  BenchmarkRunSummary,
  CreateBenchmarkRunPayload,
  PrefixCacheMode,
  ThinkingEffort,
}

export type BenchmarkUiStatus = 'idle' | BenchmarkRunStatus
export type BenchmarkTableView = 'performance' | 'requests'
export type BenchmarkTab = 'test' | 'history'
export type BenchmarkPercentile = 50 | 90 | 95 | 99

export interface BenchmarkConfig {
  modelId: number | null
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
  routeId: number
  name: string
  source: string
  sourceType: BenchmarkModelSource
  benchmarkable: boolean
  benchmarkableCount: number
  totalBindings: number
  detailLabel: string
  fields: ReadonlyArray<readonly [string, string]>
  details: ReadonlyArray<readonly [string, string | null]>
}

export interface BenchmarkStageRow {
  index: number
  sequence: number
  revision: number
  stageIndex: number | null
  targetConcurrency: number | null
  from: number
  to: number
  seconds: number
  concurrency: number | null
  requests: number
  succeeded: number
  failed: number
  cancelled: number
  /** 成功率（0–100 百分数）；无有效样本为 null */
  success: number | null
  actualInput: number | null
  actualOutput: number | null
  inputTokens: number | null
  outputTokens: number | null
  inputTokensKnown: number
  outputTokensKnown: number
  usageEstimated: number
  tps: number | null
  ttft50: number | null
  ttft90: number | null
  ttft95: number | null
  ttft99: number | null
  total: number | null
  speed: number | null
}

export interface BenchmarkHistoryRow {
  id: BenchmarkRunId
  run: BenchmarkRunData
  model: string
  mode: BenchmarkMode
  modeLabel: string
  streamLabel: string
  concurrencyText: string
  durationText: string
  requestsText: string
  successRateValue: number | null
  successRateText: string
  throughputText: string
  ttft95Text: string
  status: BenchmarkRunStatus
  time: string
  createdAtText: string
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
}

export interface DetailSnapshotItem {
  label: string
  value: string
  wide?: boolean
}

export type BoundEndpointHealthTone = 'ok' | 'warn' | 'down' | 'muted'
export type BoundEndpointFilter = 'all' | 'benchmarkable' | 'abnormal'

export interface BoundEndpointProtocolItem {
  endpointId: number
  protocol: string
  protocolLabel: string
  healthStatus: string
  healthLabel: string
  healthTone: BoundEndpointHealthTone
  pillTone: BoundEndpointHealthTone
  pillStatusLabel: string
  benchmarkable: boolean
  bindingEnabled: boolean
  endpointEnabled: boolean
  enabled: boolean
  abnormal: boolean
  statusText: string
  weight: number
  priority: number
  engineType: string | null
  servedModel: string | null
  contextWindow: number | null
  runtimeContext: number | null
  capabilities: readonly string[]
}

export interface BoundEndpointGroup {
  key: string
  name: string
  upstreamType: string
  sourceLabel: string
  providerName: string | null
  servedModel: string | null
  deploymentId: string | null
  deploymentName: string | null
  uniformRouting: boolean
  weight: number | null
  priority: number | null
  benchmarkableCount: number
  healthyCount: number
  abnormalCount: number
  protocols: BoundEndpointProtocolItem[]
}

export interface BoundEndpointsSummary {
  totalBindings: number
  groupCount: number
  benchmarkableCount: number
  healthyCount: number
  abnormalCount: number
  hasMixedSources: boolean
  hasVariedRouting: boolean
  groups: BoundEndpointGroup[]
}

export interface BenchmarkModeTagConfig {
  label: string
  type?: TagProps['type']
  color?: TagProps['color']
}

export interface BenchmarkStatusMeta {
  label: string
  type: NonNullable<TagProps['type']>
}

export const BENCHMARK_STORAGE_KEY = 'llmpod:admin:benchmark-config'

/** 创建 run 时为聊天模板预留的上下文余量（见接口文档 4.2 #5） */
export const CONTEXT_TEMPLATE_MARGIN = 48

/** 运行期轮询间隔（毫秒，与后端落库周期 2s 对齐） */
export const BENCHMARK_POLL_INTERVAL_MS = 2000

export const BENCHMARK_PERCENTILES: readonly BenchmarkPercentile[] = [50, 90, 95, 99]

export const TERMINAL_RUN_STATUSES: ReadonlySet<BenchmarkRunStatus> = new Set([
  'completed',
  'stopped',
  'failed',
])

export const ACTIVE_RUN_STATUSES: ReadonlySet<BenchmarkRunStatus> = new Set([
  'queued',
  'running',
  'stopping',
])

export function isTerminalStatus(status: BenchmarkUiStatus): status is 'completed' | 'stopped' | 'failed' {
  return status !== 'idle' && TERMINAL_RUN_STATUSES.has(status)
}

export function isActiveStatus(status: BenchmarkUiStatus): status is 'queued' | 'running' | 'stopping' {
  return status !== 'idle' && ACTIVE_RUN_STATUSES.has(status)
}

export const RUN_STATUS_MAP: Record<BenchmarkUiStatus, BenchmarkStatusMeta> = {
  idle: { label: '待开始', type: 'default' },
  queued: { label: '排队中', type: 'info' },
  running: { label: '测试中', type: 'info' },
  stopping: { label: '停止中', type: 'warning' },
  stopped: { label: '已停止', type: 'warning' },
  completed: { label: '已完成', type: 'success' },
  failed: { label: '异常中断', type: 'error' },
}

export const FAILURE_KIND_LABELS: Record<string, string> = {
  http_status: '网关非 2xx 响应',
  timeout: '执行器超时',
  connect: '网关连接失败',
  protocol: '协议/流中断',
  tool_protocol: '工具调用协议异常',
  context_limit: '超出上下文上限',
  executor_error: '执行器内部错误',
}

export const RUN_ERROR_KIND_LABELS: Record<string, string> = {
  executor_lost: '控制平面重启导致中断',
  executor_hung: '执行器心跳超时卡死',
  executor_error: '执行器内部错误',
}

export const MODEL_SOURCE_LABELS: Record<BenchmarkModelSource, string> = {
  local: '本地部署',
  external: '外部服务',
  mixed: '混合部署',
}

export const MODEL_SOURCE_SHORT: Record<BenchmarkModelSource, string> = {
  local: '本地',
  external: '外部',
  mixed: '混合',
}

export const PROTOCOL_LABELS: Record<string, string> = {
  openai: 'OpenAI 兼容',
  anthropic: 'Anthropic',
}

export const HEALTH_STATUS_LABELS: Record<string, string> = {
  healthy: '健康',
  degraded: '降级',
  down: '不可用',
  stopped: '已停止',
}

export const MODE_NAMES: Record<BenchmarkMode, string> = {
  ramp: '阶梯压力测试',
  fixed: '固定并发测试',
  agent: 'Coding Agent 测试',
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

export const MODE_OPTIONS: SelectOption[] = [
  { label: MODE_NAMES.ramp, value: 'ramp' },
  { label: MODE_NAMES.fixed, value: 'fixed' },
  { label: MODE_NAMES.agent, value: 'agent' },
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
  modelId: null,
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

// === 基础格式化函数（不可测值 null 一律显示 '—'，不显示假零） ===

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

export function formatPercent(rate0to1: number | null | undefined, digits = 1): string {
  if (rate0to1 == null || !Number.isFinite(rate0to1)) return '—'
  return `${formatNumber(rate0to1 * 100, digits)}%`
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return '—'
  if (seconds < 60) {
    return `${formatNumber(seconds, seconds % 1 ? 1 : 0)} 秒`
  }
  return `${formatNumber(seconds / 60, seconds % 60 ? 1 : 0)} 分钟`
}

/** ISO8601（UTC）→ 本地时区 YYYY-MM-DD HH:mm:ss；空值 '—'，非法原样返回 */
export function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const pad = (n: number) => String(n).padStart(2, '0')
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  )
}

export function formatTimeRange(row: Pick<BenchmarkStageRow, 'from' | 'to'>): string {
  const fromText = formatNumber(row.from, row.from % 1 ? 1 : 0)
  const toText = formatNumber(row.to, row.to % 1 ? 1 : 0)
  return `${fromText}–${toText} 秒`
}

export function formatStageName(
  mode: BenchmarkMode,
  row: Pick<BenchmarkStageRow, 'stageIndex' | 'targetConcurrency' | 'from' | 'to'>,
): string {
  if (mode === 'ramp') {
    if (row.stageIndex != null && row.targetConcurrency != null) {
      return `并发 ${row.targetConcurrency}`
    }
    return `排空 ${formatTimeRange(row)}`
  }
  return formatTimeRange(row)
}

export function formatStageRangeLabel(
  mode: BenchmarkMode,
  row: Pick<BenchmarkStageRow, 'stageIndex' | 'targetConcurrency' | 'from' | 'to'>,
): string {
  if (mode === 'ramp') {
    if (row.stageIndex != null && row.targetConcurrency != null) {
      return `并发 ${row.targetConcurrency} · ${formatTimeRange(row)}`
    }
    return `排空 · ${formatTimeRange(row)}`
  }
  return formatTimeRange(row)
}

export function failureKindLabel(kind: string): string {
  return FAILURE_KIND_LABELS[kind] ?? kind
}

export function runErrorKindLabel(kind: string | null | undefined): string {
  if (!kind) return '执行异常'
  return RUN_ERROR_KIND_LABELS[kind] ?? kind
}

export function successRateToneClass(rate: number | null): string {
  if (rate == null) return 'text-secondary'
  if (rate >= 99) return 'text-success-text'
  if (rate >= 95) return 'text-warning-text'
  return 'text-error-text'
}

// === 模型快照解析与展示画像 ===

/** 判断模型是否至少存在一个可压测（启用且 openai 协议）的绑定端点 */
export function isModelBenchmarkable(snapshot: BenchmarkModelSnapshot | null | undefined): boolean {
  return Boolean(snapshot?.bindings?.some((binding) => binding.benchmarkable))
}

/** 选出默认模型 ID：优先沿用有效偏好，其次首个可压测模型，再回退首个模型 */
export function pickDefaultModelId(
  models: readonly BenchmarkModelSnapshot[],
  preferredId?: number | null,
): number | null {
  if (preferredId != null && models.some((item) => item.route_id === preferredId)) {
    return preferredId
  }
  const firstBenchmarkable = models.find((item) => isModelBenchmarkable(item))
  return firstBenchmarkable?.route_id ?? models[0]?.route_id ?? null
}

/** 构造模型下拉选项 */
export function buildModelOptions(models: readonly BenchmarkModelSnapshot[]): SelectOption[] {
  return models.map((item) => {
    const sourceShort = MODEL_SOURCE_SHORT[item.source] ?? item.source
    const suffix = isModelBenchmarkable(item) ? sourceShort : `${sourceShort} · 不可压测`
    return {
      label: `${item.name}（${suffix}）`,
      value: item.route_id,
    }
  })
}

function joinUnique(values: Array<string | null | undefined>, separator = ' / '): string | null {
  const unique = Array.from(
    new Set(values.map((item) => item?.trim()).filter((item): item is string => Boolean(item))),
  )
  return unique.length ? unique.join(separator) : null
}

function summarizeGpuModels(deployments: readonly BenchmarkDeploymentSnapshot[]): string | null {
  const counts = new Map<string, number>()
  for (const dep of deployments) {
    for (const gpu of dep.gpu_models ?? []) {
      counts.set(gpu.name, (counts.get(gpu.name) ?? 0) + gpu.count)
    }
  }
  if (!counts.size) return null
  return Array.from(counts.entries())
    .map(([name, count]) => `${name} × ${count}`)
    .join('、')
}

function summarizeParallelism(deployments: readonly BenchmarkDeploymentSnapshot[]): string | null {
  const first = deployments[0]
  if (!first) return null
  if (first.tp == null && first.pp == null && first.ep == null) return null
  return `TP ${first.tp ?? '—'} / PP ${first.pp ?? '—'} / EP ${first.ep ?? '—'}`
}

function buildGatewayDetails(
  snapshot: BenchmarkModelSnapshot,
): Array<readonly [string, string | null]> {
  const gw = snapshot.gateway
  if (!gw) return []
  const items: Array<readonly [string, string | null]> = [
    [
      '流式首字节超时',
      gw.upstream_ttfb_timeout_seconds != null ? `${gw.upstream_ttfb_timeout_seconds} 秒` : null,
    ],
    [
      '非流式总超时',
      gw.upstream_nonstream_timeout_seconds != null
        ? `${gw.upstream_nonstream_timeout_seconds} 秒`
        : null,
    ],
    [
      '上游熔断策略',
      gw.upstream_failure_threshold != null || gw.upstream_cooldown_seconds != null
        ? `连续失败 ${gw.upstream_failure_threshold ?? '—'} 次冷却 ${gw.upstream_cooldown_seconds ?? '—'} 秒`
        : null,
    ],
    ['会话亲和', gw.affinity_enabled ? '开启' : '关闭'],
  ]
  return items
}

/** 根据后端模型快照构造展示画像（目录预览、报告页与导出共用） */
export function buildModelProfile(snapshot: BenchmarkModelSnapshot): BenchmarkModelProfile {
  const bindings = snapshot.bindings ?? []
  const deployments = snapshot.deployments ?? []
  const benchmarkableBindings = bindings.filter((item) => item.benchmarkable)
  const benchmarkableCount = benchmarkableBindings.length
  const sourceLabel = MODEL_SOURCE_LABELS[snapshot.source] ?? snapshot.source
  const executableContextText =
    snapshot.executable_context != null
      ? `${formatNumber(snapshot.executable_context)} Token`
      : '未登记'
  const failoverText = snapshot.failover_enabled
    ? `开启（最多 ${snapshot.failover_max_retries} 次）`
    : '关闭'
  const endpointSummary = joinUnique(
    bindings.map((item) => {
      const protocol = PROTOCOL_LABELS[item.protocol] ?? item.protocol
      const health = HEALTH_STATUS_LABELS[item.health_status] ?? item.health_status
      return `${item.name}（${protocol} · ${health}）`
    }),
    '、',
  )

  if (deployments.length > 0) {
    const readySum = deployments.reduce((sum, dep) => sum + dep.ready_replicas, 0)
    const totalSum = deployments.reduce((sum, dep) => sum + dep.total_replicas, 0)
    const vramPerGpu = Array.from(
      new Set(deployments.flatMap((dep) => dep.vram_per_gpu_gb ?? []).filter((v) => v != null)),
    )
    const allocatedList = deployments
      .map((dep) => dep.allocated_vram_gb)
      .filter((v): v is number => v != null && Number.isFinite(v))
    const allocatedSum = allocatedList.length
      ? allocatedList.reduce((sum, val) => sum + val, 0)
      : null
    const nativeContexts = Array.from(
      new Set(
        deployments
          .map((dep) => dep.native_context)
          .filter((v): v is number => v != null && Number.isFinite(v)),
      ),
    )
    const weightInfo = joinUnique(
      deployments.map((dep) => {
        if (!dep.weight_format && dep.size_gb == null) return null
        const sizeText =
          dep.size_gb != null ? `${formatNumber(dep.size_gb, dep.size_gb % 1 ? 1 : 0)} GB` : null
        return [dep.weight_format, sizeText].filter(Boolean).join(' / ')
      }),
      '、',
    )

    const fields: Array<readonly [string, string]> = [
      ['推理引擎', joinUnique(deployments.map((dep) => dep.engine)) ?? '—'],
      ['GPU 配置', summarizeGpuModels(deployments) ?? '—'],
      ['可执行上下文', executableContextText],
      ['就绪副本', `${readySum} / ${totalSum}`],
      ['单副本并行', summarizeParallelism(deployments) ?? '—'],
      ['量化方式', joinUnique(deployments.map((dep) => dep.quantization)) ?? '—'],
    ]

    const details: Array<readonly [string, string | null]> = [
      ['部署名称', joinUnique(deployments.map((dep) => dep.name), '、')],
      ['所属集群', joinUnique(deployments.map((dep) => dep.cluster_name), '、')],
      [
        '运行节点',
        joinUnique(
          deployments.flatMap((dep) => dep.node_hostnames ?? []),
          '、',
        ),
      ],
      [
        '单卡显存',
        vramPerGpu.length
          ? vramPerGpu.map((v) => `${formatNumber(v, v % 1 ? 1 : 0)} GB`).join(' / ')
          : null,
      ],
      [
        '显存分配合计',
        allocatedSum != null
          ? `${formatNumber(allocatedSum, allocatedSum % 1 ? 1 : 0)} GB`
          : null,
      ],
      [
        '模型原生上下文',
        nativeContexts.length
          ? nativeContexts.map((v) => `${formatNumber(v)} Token`).join(' / ')
          : null,
      ],
      ['权重格式 / 大小', weightInfo],
      ['容器镜像', joinUnique(deployments.map((dep) => dep.image), '、')],
      ['镜像版本', joinUnique(deployments.map((dep) => dep.image_tag), '、')],
      ['上下文来源', snapshot.context_source || null],
      ['可压测端点', `${benchmarkableCount} / ${bindings.length}`],
      ['绑定端点', endpointSummary],
      ['故障切换', failoverText],
      ...buildGatewayDetails(snapshot),
    ]

    return {
      routeId: snapshot.route_id,
      name: snapshot.name,
      source: sourceLabel,
      sourceType: snapshot.source,
      benchmarkable: benchmarkableCount > 0,
      benchmarkableCount,
      totalBindings: bindings.length,
      detailLabel: '查看部署详情',
      fields,
      details,
    }
  }

  const refBindings = benchmarkableBindings.length ? benchmarkableBindings : bindings
  const capabilities = joinUnique(
    [...refBindings.flatMap((item) => item.capabilities ?? []), ...(snapshot.tags ?? [])],
    ' / ',
  )
  const fields: Array<readonly [string, string]> = [
    ['供应商', joinUnique(refBindings.map((item) => item.provider_name)) ?? '—'],
    ['上游模型', joinUnique(refBindings.map((item) => item.served_model)) ?? '—'],
    ['可执行上下文', executableContextText],
    [
      '接入协议',
      joinUnique(refBindings.map((item) => PROTOCOL_LABELS[item.protocol] ?? item.protocol)) ?? '—',
    ],
    ['可压测端点', `${benchmarkableCount} / ${bindings.length}`],
    ['登记能力标签', capabilities ?? '—'],
  ]

  const details: Array<readonly [string, string | null]> = [
    ['上下文来源', snapshot.context_source || null],
    [
      '发布上下文',
      snapshot.context_length != null ? `${formatNumber(snapshot.context_length)} Token` : null,
    ],
    ['绑定端点', endpointSummary],
    ['故障切换', failoverText],
    ...buildGatewayDetails(snapshot),
  ]

  return {
    routeId: snapshot.route_id,
    name: snapshot.name,
    source: sourceLabel,
    sourceType: snapshot.source,
    benchmarkable: benchmarkableCount > 0,
    benchmarkableCount,
    totalBindings: bindings.length,
    detailLabel: '查看模型详情',
    fields,
    details,
  }
}

export const BOUND_ENDPOINTS_DETAIL_LABEL = '绑定端点'

const PROTOCOL_SORT_ORDER: Record<string, number> = {
  openai: 0,
  anthropic: 1,
}

const UPSTREAM_TYPE_LABELS: Record<string, string> = {
  local: '本地',
  external: '外部',
}

function resolveHealthTone(healthStatus: string): BoundEndpointHealthTone {
  if (healthStatus === 'healthy') return 'ok'
  if (healthStatus === 'degraded') return 'warn'
  if (healthStatus === 'stopped') return 'muted'
  return 'down'
}

/** 将同一目标（如多副本中的同副本多协议绑定）聚合为结构化分组，供报告详情页与 HTML 导出共用 */
export function buildBoundEndpointGroups(
  bindings: readonly BenchmarkBindingSnapshot[] | null | undefined,
  deployments: readonly BenchmarkDeploymentSnapshot[] | null | undefined = [],
): BoundEndpointsSummary {
  const list = bindings ?? []
  const deploymentNames = new Map<string, string>()
  for (const dep of deployments ?? []) {
    if (dep.deployment_id && dep.name) {
      deploymentNames.set(dep.deployment_id, dep.name)
    }
  }

  const groupMap = new Map<
    string,
    {
      key: string
      name: string
      upstreamType: string
      sourceLabel: string
      providerName: string | null
      servedModel: string | null
      deploymentId: string | null
      deploymentName: string | null
      protocols: BoundEndpointProtocolItem[]
    }
  >()

  const upstreamTypes = new Set<string>()
  const routingKeys = new Set<string>()
  let benchmarkableCount = 0
  let healthyCount = 0
  let abnormalCount = 0

  for (const binding of list) {
    const enabled = binding.binding_enabled && binding.endpoint_enabled
    const healthLabel = HEALTH_STATUS_LABELS[binding.health_status] ?? binding.health_status
    const healthTone = resolveHealthTone(binding.health_status)
    const abnormal = !enabled || binding.health_status !== 'healthy'
    const pillTone: BoundEndpointHealthTone = !enabled
      ? healthTone === 'down'
        ? 'down'
        : 'muted'
      : healthTone
    const statusText = binding.benchmarkable
      ? '可压测'
      : !enabled
        ? '已停用'
        : '非 OpenAI'
    const pillStatusLabel = !enabled
      ? binding.health_status === 'healthy'
        ? '已停用'
        : `${healthLabel} · 已停用`
      : binding.benchmarkable
        ? `${healthLabel} · 可压测`
        : healthLabel

    if (binding.benchmarkable) benchmarkableCount += 1
    if (abnormal) {
      abnormalCount += 1
    } else {
      healthyCount += 1
    }

    upstreamTypes.add(binding.upstream_type)
    routingKeys.add(`${binding.weight}:${binding.priority}`)

    const protocolItem: BoundEndpointProtocolItem = {
      endpointId: binding.endpoint_id,
      protocol: binding.protocol,
      protocolLabel: PROTOCOL_LABELS[binding.protocol] ?? binding.protocol,
      healthStatus: binding.health_status,
      healthLabel,
      healthTone,
      pillTone,
      pillStatusLabel,
      benchmarkable: binding.benchmarkable,
      bindingEnabled: binding.binding_enabled,
      endpointEnabled: binding.endpoint_enabled,
      enabled,
      abnormal,
      statusText,
      weight: binding.weight,
      priority: binding.priority,
      engineType: binding.engine_type,
      servedModel: binding.served_model,
      contextWindow: binding.context_window,
      runtimeContext: binding.runtime_context,
      capabilities: binding.capabilities ?? [],
    }

    const groupKey = [
      binding.upstream_type,
      binding.deployment_id ?? '',
      binding.provider_name ?? '',
      binding.name,
    ].join('::')

    const existing = groupMap.get(groupKey)
    if (existing) {
      existing.protocols.push(protocolItem)
      if (!existing.servedModel && binding.served_model) {
        existing.servedModel = binding.served_model
      }
    } else {
      groupMap.set(groupKey, {
        key: groupKey,
        name: binding.name,
        upstreamType: binding.upstream_type,
        sourceLabel: UPSTREAM_TYPE_LABELS[binding.upstream_type] ?? binding.upstream_type,
        providerName: binding.provider_name,
        servedModel: binding.served_model,
        deploymentId: binding.deployment_id,
        deploymentName: binding.deployment_id
          ? (deploymentNames.get(binding.deployment_id) ?? null)
          : null,
        protocols: [protocolItem],
      })
    }
  }

  const groups: BoundEndpointGroup[] = Array.from(groupMap.values()).map((entry) => {
    const sortedProtocols = [...entry.protocols].sort((left, right) => {
      if (left.benchmarkable !== right.benchmarkable) {
        return Number(right.benchmarkable) - Number(left.benchmarkable)
      }
      const orderDiff =
        (PROTOCOL_SORT_ORDER[left.protocol] ?? 99) - (PROTOCOL_SORT_ORDER[right.protocol] ?? 99)
      if (orderDiff !== 0) return orderDiff
      const labelDiff = left.protocol.localeCompare(right.protocol)
      if (labelDiff !== 0) return labelDiff
      return left.endpointId - right.endpointId
    })

    const firstProto = sortedProtocols[0]
    const uniformRouting =
      firstProto != null &&
      sortedProtocols.every(
        (proto) => proto.weight === firstProto.weight && proto.priority === firstProto.priority,
      )

    let groupBenchmarkable = 0
    let groupHealthy = 0
    let groupAbnormal = 0
    for (const proto of sortedProtocols) {
      if (proto.benchmarkable) groupBenchmarkable += 1
      if (proto.abnormal) {
        groupAbnormal += 1
      } else {
        groupHealthy += 1
      }
    }

    return {
      key: entry.key,
      name: entry.name,
      upstreamType: entry.upstreamType,
      sourceLabel: entry.sourceLabel,
      providerName: entry.providerName,
      servedModel: entry.servedModel,
      deploymentId: entry.deploymentId,
      deploymentName: entry.deploymentName,
      uniformRouting,
      weight: uniformRouting && firstProto ? firstProto.weight : null,
      priority: uniformRouting && firstProto ? firstProto.priority : null,
      benchmarkableCount: groupBenchmarkable,
      healthyCount: groupHealthy,
      abnormalCount: groupAbnormal,
      protocols: sortedProtocols,
    }
  })

  return {
    totalBindings: list.length,
    groupCount: groups.length,
    benchmarkableCount,
    healthyCount,
    abnormalCount,
    hasMixedSources: upstreamTypes.size > 1,
    hasVariedRouting: routingKeys.size > 1,
    groups,
  }
}

/** 按状态筛选与关键词过滤聚合后的绑定端点组（组名命中时保留组内已筛协议，仅协议命中时保留命中协议） */
export function filterBoundEndpointGroups(
  groups: readonly BoundEndpointGroup[],
  filter: BoundEndpointFilter = 'all',
  keyword = '',
): BoundEndpointGroup[] {
  const normalizedKeyword = keyword.trim().toLowerCase()
  const matched: BoundEndpointGroup[] = []

  for (const group of groups) {
    const byStatus = group.protocols.filter((proto) => {
      if (filter === 'benchmarkable') return proto.benchmarkable
      if (filter === 'abnormal') return proto.abnormal
      return true
    })
    if (!byStatus.length) continue

    if (!normalizedKeyword) {
      matched.push({ ...group, protocols: byStatus })
      continue
    }

    const groupHaystack = [
      group.name,
      group.sourceLabel,
      group.providerName,
      group.servedModel,
      group.deploymentName,
    ]
      .filter(Boolean)
      .join(' ')
      .toLowerCase()

    if (groupHaystack.includes(normalizedKeyword)) {
      matched.push({ ...group, protocols: byStatus })
      continue
    }

    const byKeyword = byStatus.filter((proto) => {
      const protoHaystack = [
        proto.protocol,
        proto.protocolLabel,
        proto.healthStatus,
        proto.healthLabel,
        proto.statusText,
        proto.pillStatusLabel,
        proto.servedModel,
        proto.engineType,
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      return protoHaystack.includes(normalizedKeyword)
    })

    if (byKeyword.length) {
      matched.push({ ...group, protocols: byKeyword })
    }
  }

  return matched
}

// === 计划估算与配置校验 ===

const MAX_ENUMERATED_STAGES = 10_000
const MAX_PREVIEW_RAMP_STAGES = 10

function isPositiveInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 1
}

function countRampStages(start: number, step: number, max: number): number {
  if (!isPositiveInt(start) || !isPositiveInt(step) || !isPositiveInt(max) || max < start) {
    return 0
  }
  if (start === max) return 1
  return Math.ceil((max - start) / step) + 1
}

function rampStageValue(
  start: number,
  step: number,
  max: number,
  stageIndex: number,
  stageCount: number,
): number {
  return stageIndex >= stageCount - 1 ? max : start + stageIndex * step
}

export function stagesFor(config: BenchmarkConfig): number[] {
  if (config.mode === 'agent') {
    if (!isPositiveInt(config.turns)) return []
    const count = Math.min(config.turns, MAX_ENUMERATED_STAGES)
    return Array.from({ length: count }, () => config.sessionConcurrency)
  }
  if (config.mode !== 'ramp') {
    if (!isPositiveInt(config.duration)) return []
    const count = Math.min(Math.max(1, Math.ceil(config.duration / 10)), MAX_ENUMERATED_STAGES)
    return Array.from({ length: count }, () => config.concurrency)
  }
  const total = countRampStages(config.start, config.step, config.max)
  if (!total) return []
  if (total <= MAX_ENUMERATED_STAGES) {
    return Array.from({ length: total }, (_, idx) =>
      rampStageValue(config.start, config.step, config.max, idx, total),
    )
  }
  return Array.from({ length: MAX_ENUMERATED_STAGES }, (_, idx) => {
    const stageIndex = Math.round((idx * (total - 1)) / (MAX_ENUMERATED_STAGES - 1))
    return rampStageValue(config.start, config.step, config.max, stageIndex, total)
  })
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
  return {
    turns,
    toolCalls,
    thinking,
    requestsPerSession,
    plannedRequests: active ? config.sessions * requestsPerSession : 0,
    plannedTools: active ? config.sessions * turns * toolCalls : 0,
    input: config.context + historyTokens + (toolCalls ? 256 : 0),
  }
}

export interface ValidateConfigOptions {
  allowEmptyModel?: boolean
}

export function validateBenchmarkConfig(
  config: Partial<BenchmarkConfig>,
  selectedModel?: BenchmarkModelSnapshot | null,
  options?: ValidateConfigOptions,
): string {
  if (!config.mode || !Object.hasOwn(MODE_NAMES, config.mode)) {
    return '请选择有效的测试类型。'
  }
  if (!options?.allowEmptyModel) {
    if (typeof config.modelId !== 'number' || !Number.isInteger(config.modelId) || config.modelId < 1) {
      return '请选择有效的测试模型。'
    }
    if (selectedModel && !isModelBenchmarkable(selectedModel)) {
      return '当前模型没有可压测的 OpenAI 协议端点，无法开始测试。'
    }
  }
  if (typeof config.stream !== 'boolean') return '请选择有效的输出方式。'
  if (!isPositiveInt(config.context)) {
    return '上下文长度请输入大于 0 的整数。'
  }
  if (!isPositiveInt(config.output)) {
    return '输出上限请输入大于 0 的整数。'
  }

  if (selectedModel && selectedModel.executable_context != null) {
    const requiredTokens = config.context + config.output + CONTEXT_TEMPLATE_MARGIN
    if (requiredTokens > selectedModel.executable_context) {
      return `输入与输出上限加 ${CONTEXT_TEMPLATE_MARGIN} 模板余量（${formatNumber(requiredTokens)}）超过可执行上下文上限 ${formatNumber(selectedModel.executable_context)}（${selectedModel.context_source}）。`
    }
  }

  if (config.mode === 'agent') {
    if (!isPositiveInt(config.sessions)) {
      return '总会话数请输入大于 0 的整数。'
    }
    if (!isPositiveInt(config.sessionConcurrency) || config.sessionConcurrency > config.sessions) {
      return '并发会话数须为正整数，且不超过总会话数。'
    }
    if (!isPositiveInt(config.turns)) {
      return '每会话对话轮数请输入大于 0 的整数。'
    }
    if (typeof config.tools !== 'boolean' || typeof config.thinking !== 'boolean') {
      return '请选择有效的 Agent 参数。'
    }
    if (config.tools && !isPositiveInt(config.toolCalls)) {
      return '每轮工具往返次数请输入大于 0 的整数。'
    }
    if (config.tools && !isPositiveInt(config.toolOutput)) {
      return '工具返回长度请输入大于 0 的整数。'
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
  if (values.some((item) => !isPositiveInt(item))) {
    return '并发和时长请输入大于 0 的整数。'
  }
  if (config.mode === 'ramp' && (config.max as number) < (config.start as number)) {
    return '最高并发不能小于起始并发。'
  }
  return ''
}

export function normalizeSavedConfig(incoming: unknown): BenchmarkConfig | null {
  if (!incoming || typeof incoming !== 'object') return null
  const raw = incoming as Record<string, unknown>
  const rawMode = raw.mode
  const normalizedMode = rawMode === 'basic' || rawMode === 'soak' ? 'fixed' : rawMode
  const rawModelId = raw.modelId
  const normalizedModelId =
    typeof rawModelId === 'number' && Number.isInteger(rawModelId) && rawModelId >= 1
      ? rawModelId
      : null
  const picked: Record<string, unknown> = { ...DEFAULT_BENCHMARK_CONFIG }
  for (const key of Object.keys(DEFAULT_BENCHMARK_CONFIG)) {
    if (key in raw) picked[key] = raw[key]
  }
  picked.modelId = normalizedModelId
  picked.mode = normalizedMode
  const candidate = picked as unknown as BenchmarkConfig
  return validateBenchmarkConfig(candidate, undefined, { allowEmptyModel: true }) ? null : candidate
}

/** 构造 POST /runs 请求体：仅附带与 mode 对应的单一分支 */
export function buildCreateRunPayload(config: BenchmarkConfig): CreateBenchmarkRunPayload {
  if (config.modelId == null || !Number.isInteger(config.modelId) || config.modelId < 1) {
    throw new Error('请选择有效的测试模型。')
  }
  const base = {
    model_id: config.modelId,
    mode: config.mode,
    input_tokens: config.context,
    max_output_tokens: config.output,
    stream: config.stream,
  }
  if (config.mode === 'fixed') {
    return {
      ...base,
      fixed: {
        concurrency: config.concurrency,
        duration_seconds: config.duration,
      },
    }
  }
  if (config.mode === 'ramp') {
    return {
      ...base,
      ramp: {
        start: config.start,
        step: config.step,
        max: config.max,
        stage_seconds: config.stageTime,
      },
    }
  }
  return {
    ...base,
    agent: {
      sessions: config.sessions,
      concurrency: config.sessionConcurrency,
      turns: config.turns,
      tools: {
        enabled: config.tools,
        round_trips: config.toolCalls,
        result_tokens: config.toolOutput,
      },
      prefix_cache: config.prefixMode,
      thinking: {
        enabled: config.thinking,
        effort: config.effort,
      },
    },
  }
}

/** 从后端 run 冻结配置还原前端表单配置 */
export function runToFormConfig(run: BenchmarkRunData): BenchmarkConfig {
  const cfg = run.config
  const next: BenchmarkConfig = {
    ...DEFAULT_BENCHMARK_CONFIG,
    modelId: cfg.model_id ?? run.model_snapshot.route_id ?? null,
    mode: run.mode,
    context: cfg.input_tokens ?? DEFAULT_BENCHMARK_CONFIG.context,
    output: cfg.max_output_tokens ?? DEFAULT_BENCHMARK_CONFIG.output,
    stream: typeof cfg.stream === 'boolean' ? cfg.stream : DEFAULT_BENCHMARK_CONFIG.stream,
  }
  if (cfg.fixed) {
    next.concurrency = cfg.fixed.concurrency
    next.duration = cfg.fixed.duration_seconds
  }
  if (cfg.ramp) {
    next.start = cfg.ramp.start
    next.step = cfg.ramp.step
    next.max = cfg.ramp.max
    next.stageTime = cfg.ramp.stage_seconds
  }
  if (cfg.agent) {
    next.sessions = cfg.agent.sessions
    next.sessionConcurrency = cfg.agent.concurrency
    next.turns = cfg.agent.turns
    next.tools = cfg.agent.tools?.enabled ?? DEFAULT_BENCHMARK_CONFIG.tools
    next.toolCalls = cfg.agent.tools?.round_trips ?? DEFAULT_BENCHMARK_CONFIG.toolCalls
    next.toolOutput = cfg.agent.tools?.result_tokens ?? DEFAULT_BENCHMARK_CONFIG.toolOutput
    next.prefixMode = cfg.agent.prefix_cache ?? DEFAULT_BENCHMARK_CONFIG.prefixMode
    next.thinking = cfg.agent.thinking?.enabled ?? DEFAULT_BENCHMARK_CONFIG.thinking
    next.effort = cfg.agent.thinking?.effort ?? DEFAULT_BENCHMARK_CONFIG.effort
  }
  return next
}

/** 生成幂等键（保证 ≤ 64 字符） */
export function generateIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `bench-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`
}

export function buildPlanningSummary(config: BenchmarkConfig): PlanningSummary | null {
  // 计划预览仅依赖模式/并发/时长等数值本身是否可计算，不受模型可压测或上下文上限阻断
  if (validateBenchmarkConfig(config, undefined, { allowEmptyModel: true })) return null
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
  const stageCount = countRampStages(config.start, config.step, config.max)
  const sampledCount = Math.min(MAX_PREVIEW_RAMP_STAGES, stageCount)
  const sampledStages: PlanningStage[] =
    stageCount <= MAX_PREVIEW_RAMP_STAGES
      ? Array.from({ length: stageCount }, (_, index) => ({
          index,
          value: rampStageValue(config.start, config.step, config.max, index, stageCount),
        }))
      : Array.from({ length: sampledCount }, (_, idx) => {
          const index = Math.round((idx * (stageCount - 1)) / Math.max(1, sampledCount - 1))
          return {
            index,
            value: rampStageValue(config.start, config.step, config.max, index, stageCount),
          }
        })
  return {
    stats: [
      ['计划时长', formatDuration(stageCount * config.stageTime)],
      ['压力阶段', `${formatNumber(stageCount)} 级`],
      ['最高并发', `${formatNumber(config.max)} 个`],
    ],
    stages: sampledStages,
    caption: `每级 ${formatDuration(config.stageTime)} · 并发 ${formatNumber(config.start)} → ${formatNumber(config.max)}${stageCount > MAX_PREVIEW_RAMP_STAGES ? ' · 图中展示关键阶段' : ''}`,
  }
}

export function buildConfigPlanPreview(
  config: BenchmarkConfig,
  selectedModel?: BenchmarkModelSnapshot | null,
): {
  error: string
  loadText: string
  durationNote: string
  agentPlannedRequests: number
  agentFormula: string
} {
  const error = validateBenchmarkConfig(config, selectedModel)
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
  if (config.mode === 'fixed') {
    return {
      error: '',
      loadText: `固定 ${formatNumber(config.concurrency)} 并发`,
      durationNote: `持续 ${formatDuration(config.duration)}`,
      agentPlannedRequests: 0,
      agentFormula: '',
    }
  }
  const stageCount = countRampStages(config.start, config.step, config.max)
  const path =
    stageCount > 9
      ? `${[0, 1, 2, 3]
          .map((idx) => rampStageValue(config.start, config.step, config.max, idx, stageCount))
          .join(' → ')} → … → ${config.max}`
      : Array.from({ length: stageCount }, (_, idx) =>
          rampStageValue(config.start, config.step, config.max, idx, stageCount),
        ).join(' → ')
  return {
    error: '',
    loadText: `并发 ${path}`,
    durationNote: `${formatNumber(stageCount)} 个阶段 · ${formatDuration(stageCount * config.stageTime)}`,
    agentPlannedRequests: 0,
    agentFormula: '',
  }
}

// === 时间窗口增量合并与行映射 ===

/** 计算轮询游标 after_sequence：传最后一个已关闭窗口的序号，不足 2 窗传 -1 */
export function computeAfterSequence(intervals: readonly BenchmarkIntervalData[]): number {
  if (intervals.length < 2) return -1
  return intervals[intervals.length - 2]!.sequence
}

/** 按 (sequence, revision) 合并窗口增量；无实质变化时保留原数组引用避免无意义重绘 */
export function mergeIntervals(
  existing: readonly BenchmarkIntervalData[],
  incoming: readonly BenchmarkIntervalData[],
): { intervals: BenchmarkIntervalData[]; changed: boolean } {
  if (!incoming.length) {
    return { intervals: existing as BenchmarkIntervalData[], changed: false }
  }
  const bySeq = new Map<number, BenchmarkIntervalData>()
  for (const item of existing) {
    bySeq.set(item.sequence, item)
  }
  let changed = false
  for (const item of incoming) {
    const prev = bySeq.get(item.sequence)
    // 旧执行器封窗时可能只更新了终点，没有递增 revision。
    if (!prev || prev.revision !== item.revision || prev.end_ms !== item.end_ms) {
      bySeq.set(item.sequence, item)
      changed = true
    }
  }
  if (!changed) {
    return { intervals: existing as BenchmarkIntervalData[], changed: false }
  }
  const sorted = Array.from(bySeq.values()).sort((left, right) => left.sequence - right.sequence)
  return { intervals: sorted, changed: true }
}

export function liveMetricsMode(run: BenchmarkRunData): 'stream' | 'throughput' | null {
  if (!run.config.stream || !isActiveStatus(run.status)) return null
  if (run.statistics_version === 'v3') return 'stream'
  return run.statistics_version === 'v2' ? 'throughput' : null
}

/** 导出与终态报告使用成功请求的统计值。 */
export function intervalToStageRow(
  interval: BenchmarkIntervalData,
  index: number,
): BenchmarkStageRow {
  return stageRow(interval, index, null)
}

export function buildStageRows(run: BenchmarkRunData, intervals: readonly BenchmarkIntervalData[]) {
  const live = liveMetricsMode(run)
  return intervals.map((interval, index) => stageRow(interval, index, live, run.config.stream))
}

function stageRow(
  interval: BenchmarkIntervalData,
  index: number,
  live: ReturnType<typeof liveMetricsMode>,
  stream = true,
): BenchmarkStageRow {
  const stats = interval.stats
  const from = interval.start_ms / 1000
  const to = interval.end_ms / 1000
  const seconds = Math.max(0, (interval.end_ms - interval.start_ms) / 1000)
  const ttft = !stream ? null : live === 'stream' ? stats.live_ttft_ms : stats.ttft_ms
  const speed = !stream ? null : live === 'stream' ? stats.live_avg_generation_speed : stats.avg_generation_speed
  const tps = live && stats.live_output_tokens != null
    ? (seconds > 0 ? stats.live_output_tokens / seconds : null)
    : stats.output_throughput
  return {
    index,
    sequence: interval.sequence,
    revision: interval.revision,
    stageIndex: interval.stage_index,
    targetConcurrency: interval.target_concurrency,
    from,
    to,
    seconds,
    concurrency: interval.active_conversations_peak,
    requests: stats.requests,
    succeeded: stats.succeeded,
    failed: stats.failed,
    cancelled: stats.cancelled,
    success: stats.success_rate != null ? stats.success_rate * 100 : null,
    actualInput: stats.avg_input_tokens,
    actualOutput: stats.avg_output_tokens,
    inputTokens: stats.input_tokens,
    outputTokens: stats.output_tokens,
    inputTokensKnown: stats.input_tokens_known,
    outputTokensKnown: stats.output_tokens_known,
    usageEstimated: stats.usage_estimated,
    tps,
    ttft50: ttft?.p50 ?? null,
    ttft90: ttft?.p90 ?? null,
    ttft95: ttft?.p95 ?? null,
    ttft99: ttft?.p99 ?? null,
    total: stats.mean_total_ms,
    speed: speed ?? null,
  }
}

export function buildStepChangeText(
  stream: boolean,
  rows: readonly BenchmarkStageRow[],
  percentile: BenchmarkPercentile = 95,
): string {
  const stageRows = rows.filter((row) => row.stageIndex != null)
  const current = stageRows[stageRows.length - 1]
  const previous = stageRows[stageRows.length - 2]
  if (!current || !previous) return ''
  if (current.tps == null || previous.tps == null || previous.tps <= 0) return ''
  const ttftKey = `ttft${percentile}` as const
  const currentLatency = stream ? (current[ttftKey] ?? current.total) : current.total
  const previousLatency = stream ? (previous[ttftKey] ?? previous.total) : previous.total
  if (currentLatency == null || previousLatency == null || previousLatency <= 0) return ''
  const throughputDelta = (current.tps / previous.tps - 1) * 100
  const latencyDelta = (currentLatency / previousLatency - 1) * 100
  const latencyLabel = stream && current[ttftKey] != null ? `首 Token 延迟 P${percentile}` : '平均完整响应耗时'
  const prevConc = previous.targetConcurrency ?? previous.concurrency
  const currConc = current.targetConcurrency ?? current.concurrency
  return `并发 ${formatNumber(prevConc)} → ${formatNumber(currConc)}：吞吐${throughputDelta >= 0 ? '提升 ' : '下降 '}${formatNumber(Math.abs(throughputDelta), 1)}%，${latencyLabel} ${latencyDelta >= 0 ? '增加 ' : '减少 '}${formatNumber(Math.abs(latencyDelta), 1)}%`
}

export function buildResultNote(
  run: BenchmarkRunData | null,
  rows: readonly BenchmarkStageRow[],
  percentile: BenchmarkPercentile = 95,
): [string, string] | null {
  if (!run || !rows.length) return null
  if (run.mode === 'agent') {
    const actual = run.summary?.requests ?? rows.reduce((sum, row) => sum + row.requests, 0)
    const planned = run.planned_requests
    return [
      '实际模型请求',
      planned != null
        ? `${formatNumber(actual)} / ${formatNumber(planned)} 次`
        : `${formatNumber(actual)} 次`,
    ]
  }
  if (run.mode === 'ramp') {
    const text = buildStepChangeText(run.config.stream, rows, percentile)
    return text ? ['最后两级变化', text] : null
  }
  const values = rows.map((row) => row.tps).filter((val): val is number => val != null)
  if (!values.length) return null
  const text =
    values.length > 1
      ? `${formatNumber(Math.min(...values), 1)}–${formatNumber(Math.max(...values), 1)} tok/s`
      : `${formatNumber(values[0], 1)} tok/s`
  return ['输出吞吐范围', text]
}

export function buildDetailSnapshot(
  run: BenchmarkRunData,
  rows: readonly BenchmarkStageRow[],
): DetailSnapshotItem[] {
  const profile = buildModelProfile(run.model_snapshot)
  const cfg = run.config
  const summary = run.summary
  const items: DetailSnapshotItem[] = [
    { label: '模型', value: run.model_snapshot.name },
    { label: '模型来源', value: profile.source },
    { label: '创建人', value: run.created_by_username ?? '—' },
    { label: '统计口径版本', value: run.statistics_version || '—' },
    { label: '开始时间', value: formatDateTime(run.started_at) },
    { label: '结束时间', value: formatDateTime(run.finished_at) },
    {
      label: '目标输入 / 单次最大输出',
      value: `${formatNumber(cfg.input_tokens)} / ${formatNumber(cfg.max_output_tokens)} Token`,
    },
    { label: '输出方式', value: cfg.stream ? '流式输出' : '非流式输出' },
  ]

  if (run.mode === 'agent' && cfg.agent) {
    const agent = cfg.agent
    items.push(
      { label: '会话总量 / 并发', value: `${agent.sessions} 个 / ${agent.concurrency} 个` },
      { label: '每会话轮数', value: `${agent.turns} 轮` },
      {
        label: '工具往返',
        value: agent.tools?.enabled
          ? `每轮 ${agent.tools.round_trips} 次，每次返回 ${formatNumber(agent.tools.result_tokens)} Token`
          : '关闭',
      },
      {
        label: '前缀缓存策略',
        value:
          agent.turns > 1
            ? agent.prefix_cache === 'reuse'
              ? '复用前缀（reuse）'
              : '更换前缀（vary）'
            : '单轮不适用',
      },
      {
        label: 'Think 思考模式',
        value: agent.thinking?.enabled
          ? `开启 · ${EFFORT_LABELS[agent.thinking.effort] ?? agent.thinking.effort}等级`
          : '关闭',
      },
      {
        label: '计划模型请求',
        value: run.planned_requests != null ? `${formatNumber(run.planned_requests)} 次` : '—',
      },
    )
  } else if (run.mode === 'ramp' && cfg.ramp) {
    items.push(
      {
        label: '压力阶梯',
        value: `${cfg.ramp.start} 起始，每级 +${cfg.ramp.step}，最高 ${cfg.ramp.max}`,
      },
      { label: '每级时长', value: formatDuration(cfg.ramp.stage_seconds) },
      { label: '计划总时长', value: formatDuration(run.planned_duration_seconds) },
    )
  } else if (run.mode === 'fixed' && cfg.fixed) {
    items.push(
      { label: '固定并发', value: `${cfg.fixed.concurrency} 个` },
      { label: '计划时长', value: formatDuration(run.planned_duration_seconds ?? cfg.fixed.duration_seconds) },
    )
  }

  if (summary) {
    items.push(
      {
        label: '全程对话并发峰值',
        value:
          summary.active_conversations_peak != null
            ? `${formatNumber(summary.active_conversations_peak)} 个`
            : '—',
      },
      {
        label: '全程平均生成速度',
        value:
          summary.avg_generation_speed != null
            ? `${formatNumber(summary.avg_generation_speed, 1)} tok/s`
            : '—',
      },
      {
        label: '缓存命中 Token / 命中率',
        value:
          summary.cached_tokens != null || summary.cached_token_rate != null
            ? `${formatNumber(summary.cached_tokens)} Token（${formatPercent(summary.cached_token_rate)}）`
            : '—',
      },
      {
        label: '请求分布（成/败/取消）',
        value: `${formatNumber(summary.succeeded)} / ${formatNumber(summary.failed)} / ${formatNumber(summary.cancelled)}`,
      },
    )
    if (summary.usage_estimated > 0) {
      items.push({
        label: '估算用量请求数',
        value: `${formatNumber(summary.usage_estimated)} 次`,
      })
    }
  }

  items.push(
    ...profile.fields.map(([label, value]) => ({ label, value })),
    ...profile.details
      .filter(([label]) => label !== BOUND_ENDPOINTS_DETAIL_LABEL)
      .map(([label, value]) => ({ label, value: value ?? '—' })),
  )

  if (run.executor_info) {
    const parts = [
      run.executor_info.hostname ? `主机 ${run.executor_info.hostname}` : null,
      run.executor_info.pid != null ? `PID ${run.executor_info.pid}` : null,
      run.executor_info.version ? `v${run.executor_info.version}` : null,
    ].filter(Boolean)
    if (parts.length) {
      items.push({ label: '执行器信息', value: parts.join(' · ') })
    }
  }

  const note = buildResultNote(run, rows)
  if (note) {
    items.push({ label: note[0], value: note[1], wide: true })
  }

  return items
}

/** 列表行映射（严格对齐接口文档第 6 节的 9 列口径） */
export function formatHistoryRow(run: BenchmarkRunData): BenchmarkHistoryRow {
  const cfg = run.config
  const summary = run.summary
  let concurrencyText = '—'
  if (run.mode === 'fixed' && cfg.fixed) {
    concurrencyText = String(cfg.fixed.concurrency)
  } else if (run.mode === 'ramp' && cfg.ramp) {
    concurrencyText = `${cfg.ramp.start} → ${cfg.ramp.max}`
  } else if (run.mode === 'agent' && cfg.agent) {
    concurrencyText = String(cfg.agent.concurrency)
  }

  return {
    id: run.id,
    run,
    model: run.model_snapshot.name,
    mode: run.mode,
    modeLabel: MODE_NAMES[run.mode] ?? run.mode,
    streamLabel: cfg.stream ? '流式' : '非流式',
    concurrencyText,
    durationText: formatDuration(summary?.elapsed_seconds),
    requestsText: summary ? formatNumber(summary.requests) : '—',
    successRateValue: summary?.success_rate != null ? summary.success_rate * 100 : null,
    successRateText: formatPercent(summary?.success_rate),
    throughputText: formatNumber(summary?.output_throughput, 1),
    ttft95Text:
      summary?.ttft_ms?.p95 == null ? '—' : `${formatNumber(summary.ttft_ms.p95)} ms`,
    status: run.status,
    time: formatDateTime(run.finished_at),
    createdAtText: formatDateTime(run.created_at),
  }
}

// === 模块级共享状态与变更订阅 ===

const models = ref<BenchmarkModelSnapshot[]>([])
const modelsLoading = ref(false)
const modelsError = ref('')
const listeners = new Set<() => void>()

function notify(): void {
  listeners.forEach((listener) => listener())
}

/** 单测复位用：清空模型缓存与加载状态 */
export function resetBenchmarkStore(): void {
  models.value = []
  modelsLoading.value = false
  modelsError.value = ''
}

export interface HistoryQueryParams {
  page?: number
  pageSize?: number
}

export function useStore() {
  const loadModels = async (signal?: AbortSignal): Promise<BenchmarkModelSnapshot[]> => {
    modelsLoading.value = true
    modelsError.value = ''
    try {
      const list = await listBenchmarkModels({ signal, silentError: true })
      models.value = Array.isArray(list) ? list : []
      return models.value
    } catch (error) {
      const msg = error instanceof Error && error.message ? error.message : '加载模型目录失败'
      modelsError.value = msg
      throw error
    } finally {
      modelsLoading.value = false
    }
  }

  const requestHistory = async (
    params: HistoryQueryParams = {},
    ctx?: TableRequestContext,
  ): Promise<{ data: BenchmarkHistoryRow[]; total: number }> => {
    const res = await listBenchmarkRuns(
      {
        page: params.page ?? 1,
        page_size: params.pageSize ?? 20,
      },
      { signal: ctx?.signal },
    )
    const items = Array.isArray(res?.items) ? res.items : []
    return {
      data: items.map(formatHistoryRow),
      total: res?.total ?? items.length,
    }
  }

  const fetchLatestRun = async (signal?: AbortSignal): Promise<BenchmarkRunData | null> => {
    const res = await listBenchmarkRuns({ page: 1, page_size: 1 }, { signal, silentError: true })
    return res?.items?.[0] ?? null
  }

  const createRun = async (
    payload: CreateBenchmarkRunPayload,
    options?: CreateBenchmarkRunOptions,
  ): Promise<BenchmarkRunData> => {
    const created = await createBenchmarkRun(payload, options)
    notify()
    return created
  }

  const fetchRunDetail = (
    runId: BenchmarkRunId,
    options?: BenchmarkRequestOptions,
  ): Promise<BenchmarkRunDetailData> => getBenchmarkRun(runId, options)

  const fetchRunIntervals = (
    runId: BenchmarkRunId,
    afterSequence = -1,
    options?: BenchmarkRequestOptions,
  ): Promise<BenchmarkIntervalData[]> => getBenchmarkRunIntervals(runId, afterSequence, options)

  const stopRun = async (runId: BenchmarkRunId): Promise<BenchmarkRunData> => {
    const updated = await stopBenchmarkRun(runId)
    notify()
    return updated
  }

  const deleteRun = async (runId: BenchmarkRunId): Promise<void> => {
    await deleteBenchmarkRun(runId)
    notify()
  }

  const fetchRunReport = (
    runId: BenchmarkRunId,
    options?: BenchmarkRequestOptions,
  ): Promise<BenchmarkReportData> => getBenchmarkRunReport(runId, options)

  const notifyHistory = (): void => {
    notify()
  }

  const subscribe = (listener: () => void): (() => void) => {
    listeners.add(listener)
    return () => {
      listeners.delete(listener)
    }
  }

  return {
    models,
    modelsLoading,
    modelsError,
    loadModels,
    requestHistory,
    fetchLatestRun,
    createRun,
    fetchRunDetail,
    fetchRunIntervals,
    stopRun,
    deleteRun,
    fetchRunReport,
    notifyHistory,
    subscribe,
  }
}
