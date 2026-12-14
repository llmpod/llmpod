import { request } from './request'

/** 基准测试记录 ID（后端为整数，类型兼容字符串以防扩展） */
export type BenchmarkRunId = number | string

/** 基准测试模式 */
export type BenchmarkMode = 'ramp' | 'fixed' | 'agent'

/** 基准测试后端运行状态 */
export type BenchmarkRunStatus =
  | 'queued'
  | 'running'
  | 'stopping'
  | 'stopped'
  | 'completed'
  | 'failed'

/** 模型来源 */
export type BenchmarkModelSource = 'local' | 'external' | 'mixed'

/** Agent 前缀缓存模式 */
export type PrefixCacheMode = 'reuse' | 'vary'

/** Agent 思考强度 */
export type ThinkingEffort = 'low' | 'medium' | 'high'

/** 路由绑定端点快照 */
export interface BenchmarkBindingSnapshot {
  endpoint_id: number
  name: string
  protocol: 'openai' | 'anthropic' | string
  upstream_type: 'local' | 'external' | string
  binding_enabled: boolean
  endpoint_enabled: boolean
  /** 绑定启用 且 端点启用 且 protocol == "openai" */
  benchmarkable: boolean
  weight: number
  priority: number
  health_status: 'healthy' | 'degraded' | 'down' | string
  engine_type: string | null
  served_model: string | null
  context_window: number | null
  runtime_context: number | null
  provider_name: string | null
  capabilities: string[]
  deployment_id: string | null
}

/** GPU 型号与数量 */
export interface BenchmarkGpuModelItem {
  name: string
  count: number
}

/** 本地部署卡快照（部署级汇总） */
export interface BenchmarkDeploymentSnapshot {
  deployment_id: string
  name: string
  status: string
  engine: string | null
  cluster_id: number | null
  cluster_name: string | null
  ready_replicas: number
  total_replicas: number
  tp: number | null
  pp: number | null
  ep: number | null
  max_model_len: number | null
  image: string | null
  image_tag: string | null
  gpu_models: BenchmarkGpuModelItem[]
  vram_per_gpu_gb: number[]
  allocated_vram_gb: number | null
  node_hostnames: string[]
  endpoint_ids: number[]
  quantization: string | null
  weight_format: string | null
  size_gb: number | null
  native_context: number | null
}

/** 网关对上游的超时与熔断策略快照 */
export interface BenchmarkGatewaySnapshot {
  upstream_ttfb_timeout_seconds: number | null
  upstream_nonstream_timeout_seconds: number | null
  upstream_failure_threshold: number | null
  upstream_cooldown_seconds: number | null
  affinity_enabled: boolean
}

/** 模型目录项 & run 冻结的模型快照（同一结构） */
export interface BenchmarkModelSnapshot {
  route_id: number
  name: string
  model_type: string
  description: string | null
  tags: string[]
  source: BenchmarkModelSource
  context_length: number | null
  failover_enabled: boolean
  failover_max_retries: number
  /** 可信上下文上限（创建时校验依据；未登记为 null） */
  executable_context: number | null
  /** 上限依据中文说明 */
  context_source: string
  bindings: BenchmarkBindingSnapshot[]
  deployments: BenchmarkDeploymentSnapshot[]
  gateway: BenchmarkGatewaySnapshot | null
}

/** 固定并发模式分支参数 */
export interface BenchmarkFixedConfigPayload {
  concurrency: number
  duration_seconds: number
}

/** 阶梯压力模式分支参数 */
export interface BenchmarkRampConfigPayload {
  start: number
  step: number
  max: number
  stage_seconds: number
}

/** Agent 工具配置 */
export interface BenchmarkAgentToolsPayload {
  enabled: boolean
  round_trips: number
  result_tokens: number
}

/** Agent 思考配置 */
export interface BenchmarkAgentThinkingPayload {
  enabled: boolean
  effort: ThinkingEffort
}

/** Agent 模式分支参数 */
export interface BenchmarkAgentConfigPayload {
  sessions: number
  concurrency: number
  turns: number
  tools: BenchmarkAgentToolsPayload
  prefix_cache: PrefixCacheMode
  thinking: BenchmarkAgentThinkingPayload
}

/** 创建基准测试请求体（仅允许传与 mode 对应的单一分支） */
export interface CreateBenchmarkRunPayload {
  model_id: number
  mode: BenchmarkMode
  input_tokens: number
  max_output_tokens: number
  stream: boolean
  fixed?: BenchmarkFixedConfigPayload
  ramp?: BenchmarkRampConfigPayload
  agent?: BenchmarkAgentConfigPayload
}

/** 执行器发压客户端超时配置（由服务端按当前配置填入并随 run 冻结） */
export interface BenchmarkExecutorTimeouts {
  connect_seconds: number
  read_seconds: number
  request_seconds: number
  pool_size: number
}

/** 负载构造参数（构造器版本与随机种子入快照） */
export interface BenchmarkLoadgenSpec {
  generator_version: string
  seed: number
  token_estimate: string
}

/** 冻结在 run 内的完整配置（请求体字段 + 服务端补充 timeouts / loadgen） */
export interface BenchmarkRunConfig {
  model_id?: number
  mode?: BenchmarkMode
  input_tokens: number
  max_output_tokens: number
  stream: boolean
  fixed?: BenchmarkFixedConfigPayload | null
  ramp?: BenchmarkRampConfigPayload | null
  agent?: BenchmarkAgentConfigPayload | null
  timeouts?: BenchmarkExecutorTimeouts | null
  loadgen?: BenchmarkLoadgenSpec | null
}

/** 首 Token 延迟分位数（毫秒） */
export interface BenchmarkTtftMs {
  p50: number | null
  p90: number | null
  p95: number | null
  p99: number | null
}

/** 请求失败分类 */
export type BenchmarkFailureKind =
  | 'http_status'
  | 'timeout'
  | 'connect'
  | 'protocol'
  | 'tool_protocol'
  | 'context_limit'
  | 'executor_error'
  | string

/** 失败按类别聚合项 */
export interface BenchmarkFailureBucket {
  error_kind: BenchmarkFailureKind
  http_status: number | null
  count: number
  last_detail: string | null
}

/** 端点落点分布项 */
export interface BenchmarkLandingEndpoint {
  endpoint_id: number
  endpoint_name: string
  requests: number
}

/** 实际落点与故障切换分布 */
export interface BenchmarkLanding {
  by_endpoint: BenchmarkLandingEndpoint[]
  failover_requests: number
  unmatched_requests: number
}

/** 全程汇总（运行期每 ~2s 刷新，终态定稿） */
export interface BenchmarkRunSummary {
  /** succeeded + failed（不含 cancelled） */
  requests: number
  succeeded: number
  failed: number
  cancelled: number
  inflight: number
  /** 0–1；无样本为 null */
  success_rate: number | null
  input_tokens: number | null
  output_tokens: number | null
  cached_tokens: number | null
  input_tokens_known: number
  output_tokens_known: number
  cached_tokens_known: number
  usage_estimated: number
  avg_input_tokens: number | null
  avg_output_tokens: number | null
  /** 0–1；无已知数据为 null */
  cached_token_rate: number | null
  elapsed_seconds: number | null
  live_output_tokens?: number | null
  live_ttft_ms?: BenchmarkTtftMs | null
  ttft_ms: BenchmarkTtftMs | null
  avg_generation_speed: number | null
  output_throughput: number | null
  mean_total_ms: number | null
  active_conversations_peak: number | null
  failures: BenchmarkFailureBucket[]
  landing: BenchmarkLanding | null
  /** 0–100 整数，后端计算 */
  progress: number
  /** 发压端事件循环是否饱和 */
  client_limited: boolean
}

/** 单个时间窗口的统计聚合 */
export interface BenchmarkIntervalStats {
  /** 流式内容到达口径，v2 提供输出量，v3 起同时提供首 Token 延迟和生成速度。 */
  live_output_tokens?: number
  live_ttft_ms?: BenchmarkTtftMs | null
  live_avg_generation_speed?: number | null
  requests: number
  succeeded: number
  failed: number
  cancelled: number
  input_tokens: number | null
  output_tokens: number | null
  input_tokens_known: number
  output_tokens_known: number
  usage_estimated: number
  avg_input_tokens: number | null
  avg_output_tokens: number | null
  ttft_ms: BenchmarkTtftMs | null
  avg_generation_speed: number | null
  output_throughput: number | null
  mean_total_ms: number | null
  /** 0–1；无样本为 null */
  success_rate: number | null
}

/** 时间窗口对象 */
export interface BenchmarkIntervalData {
  sequence: number
  revision: number
  start_ms: number
  end_ms: number
  stage_index: number | null
  target_concurrency: number | null
  active_conversations_peak: number | null
  stats: BenchmarkIntervalStats
}

/** run 级别异常分类（仅 failed 状态） */
export type BenchmarkRunErrorKind = 'executor_lost' | 'executor_hung' | 'executor_error' | string

/** 执行器元信息（对齐后端 ExecutorInfo） */
export interface BenchmarkExecutorInfo {
  hostname: string
  pid: number
  version: string
  pool_size: number
  loop_lag_max_ms?: number
  loop_lag_p99_ms?: number | null
}

/** 基准测试记录对象（列表项 / 详情 / 创建 / 停止返回） */
export interface BenchmarkRunData {
  id: BenchmarkRunId
  mode: BenchmarkMode
  status: BenchmarkRunStatus
  created_by_user_id: number | null
  created_by_username: string | null
  config: BenchmarkRunConfig
  model_snapshot: BenchmarkModelSnapshot
  statistics_version: string
  planned_duration_seconds: number | null
  planned_requests: number | null
  /** 未起跑（queued）时为 null */
  summary: BenchmarkRunSummary | null
  timeline?: BenchmarkIntervalData[]
  error_kind: BenchmarkRunErrorKind | null
  error_message: string | null
  executor_info: BenchmarkExecutorInfo | null
  started_at: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
  heartbeat_at: string | null
}

/** 单条详情返回（附带 intervals，与 timeline 同源） */
export interface BenchmarkRunDetailData extends BenchmarkRunData {
  intervals?: BenchmarkIntervalData[]
}

/** 记录列表分页响应 */
export interface BenchmarkRunPageData {
  items: BenchmarkRunData[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

/** 记录列表查询参数 */
export interface ListBenchmarkRunsParams {
  /** 页码，从 1 起 */
  page?: number
  /** 每页条数，默认 20，最大 100 */
  page_size?: number
}

/** 统计口径说明项（后端下发，前端直接展示） */
export interface BenchmarkDefinitionItem {
  name: string
  definition: string
}

/** 完整报告响应（页面与导出共用的同一份数据源） */
export interface BenchmarkReportData {
  run: BenchmarkRunData
  intervals: BenchmarkIntervalData[]
  definitions: BenchmarkDefinitionItem[]
  incomplete: boolean
  incomplete_reason: string | null
}

/** 创建接口可选项 */
export interface CreateBenchmarkRunOptions {
  /** 幂等键（≤ 64 字符），用于防止重复点击触发重复发压 */
  idempotencyKey?: string
  signal?: AbortSignal
}

/** 轮询 / 静默请求可选项 */
export interface BenchmarkRequestOptions {
  signal?: AbortSignal
  silentError?: boolean
}

/** 获取可压测的已发布文本模型目录（GET /api/v1/admin/benchmarks/models） */
export function listBenchmarkModels(
  options?: BenchmarkRequestOptions,
): Promise<BenchmarkModelSnapshot[]> {
  return request({
    url: '/admin/benchmarks/models',
    method: 'GET',
    signal: options?.signal,
    meta: options?.silentError ? { silentError: true } : undefined,
  })
}

/** 创建一次基准测试（POST /api/v1/admin/benchmarks/runs） */
export function createBenchmarkRun(
  data: CreateBenchmarkRunPayload,
  options?: CreateBenchmarkRunOptions,
): Promise<BenchmarkRunData> {
  return request({
    url: '/admin/benchmarks/runs',
    method: 'POST',
    data,
    signal: options?.signal,
    headers: options?.idempotencyKey ? { 'Idempotency-Key': options.idempotencyKey } : undefined,
    meta: { silentError: true },
  })
}

/** 分页查询基准测试记录列表（GET /api/v1/admin/benchmarks/runs） */
export function listBenchmarkRuns(
  params: ListBenchmarkRunsParams = {},
  options?: BenchmarkRequestOptions,
): Promise<BenchmarkRunPageData> {
  return request({
    url: '/admin/benchmarks/runs',
    method: 'GET',
    params,
    signal: options?.signal,
    meta: options?.silentError ? { silentError: true, showLoading: false } : undefined,
  })
}

/** 查询单条基准测试详情（GET /api/v1/admin/benchmarks/runs/{run_id}） */
export function getBenchmarkRun(
  runId: BenchmarkRunId,
  options?: BenchmarkRequestOptions,
): Promise<BenchmarkRunDetailData> {
  return request({
    url: `/admin/benchmarks/runs/${runId}`,
    method: 'GET',
    signal: options?.signal,
    meta: options?.silentError ? { silentError: true, showLoading: false } : undefined,
  })
}

/** 增量获取基准测试时间窗口（GET /api/v1/admin/benchmarks/runs/{run_id}/intervals） */
export function getBenchmarkRunIntervals(
  runId: BenchmarkRunId,
  afterSequence = -1,
  options?: BenchmarkRequestOptions,
): Promise<BenchmarkIntervalData[]> {
  return request({
    url: `/admin/benchmarks/runs/${runId}/intervals`,
    method: 'GET',
    params: { after_sequence: afterSequence },
    signal: options?.signal,
    meta: options?.silentError ? { silentError: true, showLoading: false } : undefined,
  })
}

/** 停止基准测试（幂等，POST /api/v1/admin/benchmarks/runs/{run_id}/stop） */
export function stopBenchmarkRun(runId: BenchmarkRunId): Promise<BenchmarkRunData> {
  return request({
    url: `/admin/benchmarks/runs/${runId}/stop`,
    method: 'POST',
    meta: { silentError: true },
  })
}

/** 删除终态基准测试记录（幂等，POST /api/v1/admin/benchmarks/runs/{run_id}/delete） */
export function deleteBenchmarkRun(runId: BenchmarkRunId): Promise<unknown> {
  return request({
    url: `/admin/benchmarks/runs/${runId}/delete`,
    method: 'POST',
    meta: { silentError: true },
  })
}

/** 获取完整基准测试报告（GET /api/v1/admin/benchmarks/runs/{run_id}/report） */
export function getBenchmarkRunReport(
  runId: BenchmarkRunId,
  options?: BenchmarkRequestOptions,
): Promise<BenchmarkReportData> {
  return request({
    url: `/admin/benchmarks/runs/${runId}/report`,
    method: 'GET',
    signal: options?.signal,
    meta: options?.silentError ? { silentError: true, showLoading: false } : undefined,
  })
}
