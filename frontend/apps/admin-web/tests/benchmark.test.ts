// @vitest-environment happy-dom
import { defineComponent, h, nextTick, reactive } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { HttpError } from '@repo/http-client'

const mockRoute = reactive<{ query: Record<string, string | undefined>; name: string }>({
  query: {},
  name: 'benchmark',
})
const mockReplace = vi.fn(async ({ query }: { query: Record<string, string | undefined> }) => {
  Object.keys(mockRoute.query).forEach((key) => {
    delete mockRoute.query[key]
  })
  Object.assign(mockRoute.query, query)
})

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return {
    ...actual,
    useRoute: () => mockRoute,
    useRouter: () => ({ replace: mockReplace }),
  }
})

vi.mock('@/api/benchmark', () => ({
  listBenchmarkModels: vi.fn(),
  createBenchmarkRun: vi.fn(),
  listBenchmarkRuns: vi.fn(),
  getBenchmarkRun: vi.fn(),
  getBenchmarkRunIntervals: vi.fn(),
  stopBenchmarkRun: vi.fn(),
  deleteBenchmarkRun: vi.fn(),
  getBenchmarkRunReport: vi.fn(),
}))

vi.mock('@/views/benchmark/reportExport', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/views/benchmark/reportExport')>()
  return {
    ...actual,
    triggerReportDownload: vi.fn(() => 'quickstart-chat-ramp-benchmark-101.html'),
  }
})

vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useConfirm: vi.fn(),
    useDialog: vi.fn(),
    message: {
      success: vi.fn(),
      error: vi.fn(),
      info: vi.fn(),
      warning: vi.fn(),
    },
  }
})

vi.mock('@/analytics/charts', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/analytics/charts')>()
  return {
    ...actual,
    ensureEcharts: vi.fn(),
  }
})

import { NInputNumber } from 'naive-ui'
import { ConfirmCancelError, DEFAULT_BRAND_CONFIG, message, useBrand, useConfirm, useDialog } from '@repo/hooks'
import { ensureEcharts } from '@/analytics/charts'
import {
  createBenchmarkRun,
  deleteBenchmarkRun,
  getBenchmarkRun,
  getBenchmarkRunIntervals,
  getBenchmarkRunReport,
  listBenchmarkModels,
  listBenchmarkRuns,
  stopBenchmarkRun,
  type BenchmarkIntervalData,
  type BenchmarkModelSnapshot,
  type BenchmarkReportData,
  type BenchmarkRunData,
  type BenchmarkRunSummary,
} from '@/api/benchmark'
import { allMenus } from '@/layouts/menus'
import { routes } from '@/router/routes'
import { PUBLIC_MENUS, useAuthStore } from '@/store/auth'
import {
  buildReportHtml,
  resolveReportBrandLogo,
  triggerReportDownload,
} from '@/views/benchmark/reportExport'
import BenchmarkChart, {
  buildBenchmarkChartOption,
} from '@/views/benchmark/components/BenchmarkChart.vue'
import BenchmarkReady, {
  buildYAxisTicks,
  computeRampStageDelta,
  formatAxisTick,
  niceAxisCeil4,
  shouldShowAxisDetail,
} from '@/views/benchmark/components/BenchmarkReady.vue'
import BenchmarkEndpointDetailModal from '@/views/benchmark/components/BenchmarkEndpointDetailModal.vue'
import BenchmarkReport from '@/views/benchmark/components/BenchmarkReport.vue'
import { useController } from '@/views/benchmark/useController'
import {
  agentLoad,
  BENCHMARK_POLL_INTERVAL_MS,
  BENCHMARK_STORAGE_KEY,
  BOUND_ENDPOINTS_DETAIL_LABEL,
  buildBoundEndpointGroups,
  buildConfigPlanPreview,
  buildCreateRunPayload,
  buildDetailSnapshot,
  buildModelOptions,
  buildModelProfile,
  buildPlanningSummary,
  buildResultNote,
  buildStageRows,
  computeAfterSequence,
  DEFAULT_BENCHMARK_CONFIG,
  filterBoundEndpointGroups,
  formatDateTime,
  formatDuration,
  formatHistoryRow,
  formatPercent,
  HEALTH_STATUS_LABELS,
  intervalToStageRow,
  isModelBenchmarkable,
  mergeIntervals,
  MODE_TAG_MAP,
  normalizeSavedConfig,
  pickDefaultModelId,
  resetBenchmarkStore,
  runToFormConfig,
  stagesFor,
  useStore,
  validateBenchmarkConfig,
  type BenchmarkConfig,
} from '@/views/benchmark/useStore'

// === Fixtures（对齐 Apifox OpenAPI 契约） ===

function makeLocalModel(overrides: Partial<BenchmarkModelSnapshot> = {}): BenchmarkModelSnapshot {
  return {
    route_id: 6,
    name: 'quickstart-chat',
    model_type: 'llm',
    description: null,
    tags: [],
    source: 'local',
    context_length: 32768,
    failover_enabled: true,
    failover_max_retries: 2,
    executable_context: 32768,
    context_source: '发布配置与部署运行时配置',
    bindings: [
      {
        endpoint_id: 11,
        name: 'quickstart-vllm-ep',
        protocol: 'openai',
        upstream_type: 'local',
        binding_enabled: true,
        endpoint_enabled: true,
        benchmarkable: true,
        weight: 100,
        priority: 1,
        health_status: 'healthy',
        engine_type: 'vllm',
        served_model: 'Qwen2.5-7B-Instruct',
        context_window: 32768,
        runtime_context: 32768,
        provider_name: null,
        capabilities: ['tools'],
        deployment_id: 'dep-3',
      },
    ],
    deployments: [
      {
        deployment_id: 'dep-3',
        name: 'quickstart-vllm',
        status: 'running',
        engine: 'vllm',
        cluster_id: 1,
        cluster_name: '推理集群 A',
        ready_replicas: 2,
        total_replicas: 2,
        tp: 1,
        pp: 1,
        ep: 1,
        max_model_len: 32768,
        image: 'vllm/vllm-openai',
        image_tag: 'v0.6.4',
        gpu_models: [{ name: 'NVIDIA L40S', count: 2 }],
        vram_per_gpu_gb: [48],
        allocated_vram_gb: 96,
        node_hostnames: ['gpu-node-01', 'gpu-node-02'],
        endpoint_ids: [11],
        quantization: 'AWQ',
        weight_format: 'safetensors',
        size_gb: 4.7,
        native_context: 131072,
      },
    ],
    gateway: {
      upstream_ttfb_timeout_seconds: 60,
      upstream_nonstream_timeout_seconds: 120,
      upstream_failure_threshold: 3,
      upstream_cooldown_seconds: 30,
      affinity_enabled: true,
    },
    ...overrides,
  }
}

function makeExternalModel(
  overrides: Partial<BenchmarkModelSnapshot> = {},
): BenchmarkModelSnapshot {
  return {
    route_id: 9,
    name: 'cloud-anthropic-only',
    model_type: 'llm',
    description: null,
    tags: ['思考'],
    source: 'external',
    context_length: 128000,
    failover_enabled: false,
    failover_max_retries: 0,
    executable_context: null,
    context_source: '未登记',
    bindings: [
      {
        endpoint_id: 21,
        name: 'claude-upstream',
        protocol: 'anthropic',
        upstream_type: 'external',
        binding_enabled: true,
        endpoint_enabled: true,
        benchmarkable: false,
        weight: 100,
        priority: 0,
        health_status: 'healthy',
        engine_type: null,
        served_model: 'claude-3-7',
        context_window: 128000,
        runtime_context: null,
        provider_name: '云服务',
        capabilities: ['工具调用'],
        deployment_id: null,
      },
    ],
    deployments: [],
    gateway: null,
    ...overrides,
  }
}

function makeSummary(overrides: Partial<BenchmarkRunSummary> = {}): BenchmarkRunSummary {
  return {
    requests: 120,
    succeeded: 118,
    failed: 2,
    cancelled: 0,
    inflight: 0,
    success_rate: 118 / 120,
    input_tokens: 1184000,
    output_tokens: 52000,
    cached_tokens: 120000,
    input_tokens_known: 118,
    output_tokens_known: 118,
    cached_tokens_known: 118,
    usage_estimated: 0,
    avg_input_tokens: 10033.9,
    avg_output_tokens: 440.7,
    cached_token_rate: 0.1014,
    elapsed_seconds: 120,
    ttft_ms: { p50: 180, p90: 260, p95: 310, p99: 420 },
    avg_generation_speed: 48.6,
    output_throughput: 433.3,
    mean_total_ms: 9400,
    active_conversations_peak: 8,
    failures: [],
    landing: {
      by_endpoint: [{ endpoint_id: 11, endpoint_name: 'quickstart-vllm-ep', requests: 120 }],
      failover_requests: 0,
      unmatched_requests: 0,
    },
    progress: 100,
    client_limited: false,
    ...overrides,
  }
}

function makeInterval(
  sequence: number,
  overrides: Partial<BenchmarkIntervalData> = {},
): BenchmarkIntervalData {
  return {
    sequence,
    revision: 1,
    start_ms: sequence * 30_000,
    end_ms: (sequence + 1) * 30_000,
    stage_index: sequence,
    target_concurrency: 4 + sequence * 4,
    active_conversations_peak: 4 + sequence * 4,
    stats: {
      requests: 30,
      succeeded: 30,
      failed: 0,
      cancelled: 0,
      input_tokens: 300_900,
      output_tokens: 13_200,
      input_tokens_known: 30,
      output_tokens_known: 30,
      usage_estimated: 0,
      avg_input_tokens: 10_030,
      avg_output_tokens: 440,
      ttft_ms: { p50: 170 + sequence * 20, p90: 240 + sequence * 25, p95: 290 + sequence * 30, p99: 380 + sequence * 35 },
      avg_generation_speed: 50 - sequence * 3,
      output_throughput: 440 + sequence * 120,
      mean_total_ms: 8800 + sequence * 400,
      success_rate: 1,
    },
    ...overrides,
  }
}

function makeRun(overrides: Partial<BenchmarkRunData> = {}): BenchmarkRunData {
  return {
    id: 101,
    mode: 'ramp',
    status: 'completed',
    created_by_user_id: 1,
    created_by_username: 'admin',
    config: {
      model_id: 6,
      mode: 'ramp',
      input_tokens: 10000,
      max_output_tokens: 512,
      stream: true,
      ramp: { start: 4, step: 4, max: 32, stage_seconds: 30 },
    },
    model_snapshot: makeLocalModel(),
    statistics_version: 'v1',
    planned_duration_seconds: 240,
    planned_requests: null,
    summary: makeSummary(),
    timeline: [makeInterval(0), makeInterval(1)],
    error_kind: null,
    error_message: null,
    executor_info: {
      hostname: 'bench-worker-1',
      pid: 4210,
      version: '1.0.0',
      pool_size: 72,
      loop_lag_max_ms: 4.2,
      loop_lag_p99_ms: 1.5,
    },
    started_at: '2026-11-27T02:00:00Z',
    finished_at: '2026-11-27T02:04:00Z',
    created_at: '2026-11-27T01:59:58Z',
    updated_at: '2026-11-27T02:04:00Z',
    heartbeat_at: '2026-11-27T02:04:00Z',
    ...overrides,
  }
}

function makeReport(overrides: Partial<BenchmarkReportData> = {}): BenchmarkReportData {
  const run = overrides.run ?? makeRun()
  return {
    run,
    intervals: [makeInterval(0), makeInterval(1)],
    definitions: [
      { name: '首 Token 延迟 TTFT', definition: '从发出请求到收到首个流式片段的耗时，非流式为 null。' },
      { name: '输出吞吐量', definition: '成功请求输出 Token 合计除以统计时长。' },
    ],
    incomplete: false,
    incomplete_reason: null,
    ...overrides,
  }
}

function mountController() {
  let controller!: ReturnType<typeof useController>
  const Host = defineComponent({
    setup() {
      controller = useController()
      return () => h('div')
    },
  })
  const wrapper = mount(Host)
  return { wrapper, controller }
}

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  localStorage.clear()
  useBrand().setBrandConfig({ ...DEFAULT_BRAND_CONFIG })
  resetBenchmarkStore()
  Object.keys(mockRoute.query).forEach((key) => {
    delete mockRoute.query[key]
  })

  vi.mocked(listBenchmarkModels).mockResolvedValue([makeLocalModel(), makeExternalModel()])
  vi.mocked(listBenchmarkRuns).mockResolvedValue({
    items: [makeRun()],
    total: 1,
    page: 1,
    page_size: 20,
    total_pages: 1,
  })
  vi.mocked(getBenchmarkRunReport).mockResolvedValue(makeReport())
  vi.mocked(useConfirm).mockResolvedValue(undefined)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('管理端菜单、路由与权限注册', () => {
  it('左侧菜单将「基准测试」合并在「开发者工具」分组中，不再新增独立分组', () => {
    expect(allMenus.some((item) => item.label === '基准测试')).toBe(false)
    const devToolsGroup = allMenus.find((item) => item.key === 'dev-tools')
    expect(devToolsGroup).toBeDefined()
    expect(devToolsGroup?.label).toBe('开发者工具')
    const benchmarkItem = devToolsGroup?.children?.find((item) => item.name === 'benchmark')
    expect(benchmarkItem?.label).toBe('基准测试')
  })

  it('路由表已注册 /admin/benchmark，且走后端菜单权限控制（不再挂 PUBLIC_MENUS 白名单）', () => {
    const childRoutes = routes[0]?.children ?? []
    expect(childRoutes.some((item) => item.name === 'benchmark' && item.path === 'benchmark')).toBe(
      true,
    )
    expect(PUBLIC_MENUS.has('benchmark')).toBe(false)

    const auth = useAuthStore()
    expect(auth.hasMenu('benchmark')).toBe(false)

    auth.menus = { '/admin/benchmark': { enabled: true } }
    expect(auth.hasMenu('benchmark')).toBe(true)

    auth.menus = { '/admin/benchmark': { enabled: false } }
    expect(auth.hasMenu('benchmark')).toBe(false)
  })
})

describe('benchmark useStore 纯函数与契约映射', () => {
  it('模型快照判定、默认选型、下拉选项与画像构造正确', () => {
    const local = makeLocalModel()
    const ext = makeExternalModel()
    expect(isModelBenchmarkable(local)).toBe(true)
    expect(isModelBenchmarkable(ext)).toBe(false)
    expect(pickDefaultModelId([ext, local], null)).toBe(6)
    expect(pickDefaultModelId([ext, local], 9)).toBe(9)
    expect(pickDefaultModelId([ext, local], 999)).toBe(6)

    const options = buildModelOptions([local, ext])
    expect(options[0]).toEqual({ label: 'quickstart-chat（本地）', value: 6 })
    expect(options[1]).toEqual({ label: 'cloud-anthropic-only（外部 · 不可压测）', value: 9 })

    const localProfile = buildModelProfile(local)
    expect(localProfile.source).toBe('本地部署')
    expect(localProfile.fields.find(([k]) => k === 'GPU 配置')?.[1]).toBe('NVIDIA L40S × 2')
    expect(localProfile.details.some(([k, v]) => k === '流式首字节超时' && v === '60 秒')).toBe(true)

    const extProfile = buildModelProfile(ext)
    expect(extProfile.source).toBe('外部服务')
    expect(extProfile.benchmarkable).toBe(false)
    expect(extProfile.fields.find(([k]) => k === '可执行上下文')?.[1]).toBe('未登记')

    // stopped 端点健康态文案兜底为「已停止」
    expect(HEALTH_STATUS_LABELS.stopped).toBe('已停止')
    const stoppedBindingModel = makeLocalModel({
      bindings: [{ ...local.bindings[0]!, health_status: 'stopped' }],
    })
    const stoppedProfile = buildModelProfile(stoppedBindingModel)
    expect(stoppedProfile.details.find(([k]) => k === '绑定端点')?.[1]).toContain('已停止')
    expect(stoppedProfile.details.find(([k]) => k === '绑定端点')?.[1]).not.toContain('stopped')
  })

  it('validateBenchmarkConfig 放行任意正整数大数值，保留基础逻辑校验、不可压测模型与上下文容量 +48 余量校验', () => {
    const local = makeLocalModel({ executable_context: 2048, context_source: '部署运行时配置' })
    const unbenchmarkable = makeExternalModel()
    const validBase: BenchmarkConfig = {
      ...DEFAULT_BENCHMARK_CONFIG,
      modelId: 6,
      context: 1000,
      output: 512,
    }

    expect(validateBenchmarkConfig(validBase, local)).toBe('')
    // 精确等于 executable_context (1488 + 512 + 48 = 2048) 放行，超 1 个 token 拦截
    expect(validateBenchmarkConfig({ ...validBase, context: 1488, output: 512 }, local)).toBe('')
    expect(validateBenchmarkConfig({ ...validBase, context: 1489, output: 512 }, local)).toContain(
      '2,048',
    )
    // executable_context 为 null 时跳过上限校验，且不再受 128K / 16K 硬编码上限限制
    const unlimitedLocal = makeLocalModel({ executable_context: null })
    expect(
      validateBenchmarkConfig({ ...validBase, context: 256000, output: 32000 }, unlimitedLocal),
    ).toBe('')

    // 三类模式均放行超过旧上限（128 / 600 / 3600 / 1000 / 20 / 8 / 16000）的任意正整数
    expect(
      validateBenchmarkConfig(
        { ...validBase, mode: 'ramp', start: 256, step: 256, max: 1024, stageTime: 1800 },
        unlimitedLocal,
      ),
    ).toBe('')
    expect(
      validateBenchmarkConfig(
        { ...validBase, mode: 'fixed', concurrency: 512, duration: 86400 },
        unlimitedLocal,
      ),
    ).toBe('')
    expect(
      validateBenchmarkConfig(
        {
          ...validBase,
          mode: 'agent',
          sessions: 5000,
          sessionConcurrency: 512,
          turns: 100,
          tools: true,
          toolCalls: 20,
          toolOutput: 32000,
        },
        unlimitedLocal,
      ),
    ).toBe('')

    // 无可压测端点与基础逻辑校验（正整数、最高并发 >= 起始并发、并发会话数 <= 总会话数）仍生效
    expect(validateBenchmarkConfig({ ...validBase, modelId: 9 }, unbenchmarkable)).toContain(
      'OpenAI 协议端点',
    )
    expect(validateBenchmarkConfig({ ...validBase, modelId: null })).toContain('测试模型')
    expect(validateBenchmarkConfig({ ...validBase, context: 0 }, unlimitedLocal)).toContain(
      '大于 0 的整数',
    )
    expect(validateBenchmarkConfig({ ...validBase, context: 1.5 }, unlimitedLocal)).toContain(
      '大于 0 的整数',
    )
    expect(validateBenchmarkConfig({ ...validBase, output: -1 }, unlimitedLocal)).toContain(
      '大于 0 的整数',
    )
    expect(validateBenchmarkConfig({ ...validBase, start: 16, max: 8 }, unlimitedLocal)).toContain(
      '最高并发不能小于起始并发',
    )
    expect(validateBenchmarkConfig({ ...validBase, step: 0 }, unlimitedLocal)).toContain(
      '大于 0 的整数',
    )
    expect(
      validateBenchmarkConfig({ ...validBase, mode: 'fixed', duration: 0 }, unlimitedLocal),
    ).toContain('大于 0 的整数')
    expect(
      validateBenchmarkConfig(
        { ...validBase, mode: 'agent', sessions: 4, sessionConcurrency: 6 },
        unlimitedLocal,
      ),
    ).toContain('不超过总会话数')
    expect(
      validateBenchmarkConfig(
        { ...validBase, mode: 'agent', tools: true, toolCalls: 0 },
        unlimitedLocal,
      ),
    ).toContain('大于 0 的整数')
    expect(
      validateBenchmarkConfig(
        { ...validBase, mode: 'agent', tools: true, toolOutput: 0 },
        unlimitedLocal,
      ),
    ).toContain('大于 0 的整数')
  })

  it('buildCreateRunPayload 严格只传当前 mode 对应分支，runToFormConfig 可完整还原', () => {
    const fixedPayload = buildCreateRunPayload({
      ...DEFAULT_BENCHMARK_CONFIG,
      modelId: 6,
      mode: 'fixed',
      concurrency: 8,
      duration: 180,
    })
    expect(fixedPayload).toEqual({
      model_id: 6,
      mode: 'fixed',
      input_tokens: 10000,
      max_output_tokens: 512,
      stream: true,
      fixed: { concurrency: 8, duration_seconds: 180 },
    })
    expect('ramp' in fixedPayload).toBe(false)
    expect('agent' in fixedPayload).toBe(false)

    const rampPayload = buildCreateRunPayload({
      ...DEFAULT_BENCHMARK_CONFIG,
      modelId: 6,
      mode: 'ramp',
      start: 4,
      step: 6,
      max: 17,
      stageTime: 45,
    })
    expect(rampPayload.ramp).toEqual({ start: 4, step: 6, max: 17, stage_seconds: 45 })
    expect('fixed' in rampPayload).toBe(false)
    expect('agent' in rampPayload).toBe(false)

    const agentPayload = buildCreateRunPayload({
      ...DEFAULT_BENCHMARK_CONFIG,
      modelId: 6,
      mode: 'agent',
      sessions: 12,
      sessionConcurrency: 3,
      turns: 4,
      tools: true,
      toolCalls: 2,
      toolOutput: 800,
      prefixMode: 'vary',
      thinking: true,
      effort: 'high',
    })
    expect(agentPayload.agent).toEqual({
      sessions: 12,
      concurrency: 3,
      turns: 4,
      tools: { enabled: true, round_trips: 2, result_tokens: 800 },
      prefix_cache: 'vary',
      thinking: { enabled: true, effort: 'high' },
    })
    expect('fixed' in agentPayload).toBe(false)
    expect('ramp' in agentPayload).toBe(false)

    const agentRun = makeRun({
      mode: 'agent',
      config: agentPayload,
    })
    const restored = runToFormConfig(agentRun)
    expect(restored.modelId).toBe(6)
    expect(restored.mode).toBe('agent')
    expect(restored.sessions).toBe(12)
    expect(restored.sessionConcurrency).toBe(3)
    expect(restored.prefixMode).toBe('vary')
    expect(restored.thinking).toBe(true)
    expect(restored.effort).toBe('high')
  })

  it('normalizeSavedConfig 兼容旧模式名与旧字符串 model 字段，放行大数值配置并拦截非法值', () => {
    const legacy = normalizeSavedConfig({ model: 'quickstart-chat', mode: 'soak', concurrency: 4, duration: 180 })
    expect(legacy?.mode).toBe('fixed')
    expect(legacy?.modelId).toBeNull()
    expect(legacy?.concurrency).toBe(4)
    expect(normalizeSavedConfig({ mode: 'basic', modelId: 6 })?.modelId).toBe(6)
    const largeConfig = normalizeSavedConfig({
      mode: 'ramp',
      context: 256000,
      output: 32000,
      start: 64,
      step: 64,
      max: 1024,
      stageTime: 1200,
    })
    expect(largeConfig?.max).toBe(1024)
    expect(largeConfig?.stageTime).toBe(1200)
    expect(largeConfig?.context).toBe(256000)
    expect(normalizeSavedConfig({ context: -10 })).toBeNull()
    expect(normalizeSavedConfig(null)).toBeNull()
  })

  it('增量窗口游标 computeAfterSequence、按 (sequence, revision) 合并与空窗 null 保持正确', () => {
    expect(computeAfterSequence([])).toBe(-1)
    expect(computeAfterSequence([makeInterval(0)])).toBe(-1)
    expect(computeAfterSequence([makeInterval(0), makeInterval(1)])).toBe(0)
    expect(computeAfterSequence([makeInterval(0), makeInterval(1), makeInterval(2)])).toBe(1)

    const initial = [makeInterval(0, { revision: 2 }), makeInterval(1, { revision: 1 })]
    const same = mergeIntervals(initial, [makeInterval(1, { revision: 1 })])
    expect(same.changed).toBe(false)
    expect(same.intervals).toBe(initial)

    const updated = mergeIntervals(initial, [
      makeInterval(1, { revision: 2 }),
      makeInterval(2, { revision: 1 }),
    ])
    expect(updated.changed).toBe(true)
    expect(updated.intervals.map((item) => `${item.sequence}:${item.revision}`)).toEqual([
      '0:2',
      '1:2',
      '2:1',
    ])

    // 空窗口（无结束请求）：null 保持为 null，绝不伪造 0
    const emptyWindow = makeInterval(3, {
      active_conversations_peak: null,
      stats: {
        requests: 0,
        succeeded: 0,
        failed: 0,
        cancelled: 0,
        input_tokens: null,
        output_tokens: null,
        input_tokens_known: 0,
        output_tokens_known: 0,
        usage_estimated: 0,
        avg_input_tokens: null,
        avg_output_tokens: null,
        ttft_ms: null,
        avg_generation_speed: null,
        output_throughput: null,
        mean_total_ms: null,
        success_rate: null,
      },
    })
    const row = intervalToStageRow(emptyWindow, 3)
    expect(row.concurrency).toBeNull()
    expect(row.ttft95).toBeNull()
    expect(row.speed).toBeNull()
    expect(row.tps).toBeNull()
    expect(row.success).toBeNull()
    expect(row.requests).toBe(0)
  })

  it('只有运行中的流式请求使用到达指标，非流式和终态都保留结算吞吐', () => {
    const run = makeRun({ statistics_version: 'v3', status: 'running' })
    const window = makeInterval(0, { end_ms: 8100 })
    window.stats.live_output_tokens = 81
    window.stats.live_ttft_ms = { p50: 11, p90: 22, p95: 33, p99: 44 }
    window.stats.live_avg_generation_speed = 9
    window.stats.success_rate = null
    expect(buildStageRows(run, [window])[0]).toMatchObject({
      ttft50: 11, ttft90: 22, ttft95: 33, ttft99: 44, speed: 9, tps: 10, success: null,
    })
    expect(buildStageRows({ ...run, status: 'stopping' }, [window])[0]?.speed).toBe(9)
    const closed = { ...window, end_ms: 10000, stats: { ...window.stats, live_output_tokens: 120 } }
    const merged = mergeIntervals([window], [closed])
    expect(buildStageRows(run, merged.intervals)[0]).toMatchObject({ to: 10, tps: 12 })
    expect(buildStageRows(run, [{ ...window, end_ms: 0 }])[0]?.tps).toBeNull()
    expect(buildStageRows({ ...run, statistics_version: 'v2' }, [window])[0]).toMatchObject({
      ttft95: 290, speed: 50, tps: 10,
    })
    for (const status of ['completed', 'stopped', 'failed'] as const) {
      expect(buildStageRows({ ...run, status }, [window])[0]).toEqual(intervalToStageRow(window, 0))
    }
    const nonStream = { ...run, config: { ...run.config, stream: false } }
    expect(buildStageRows(nonStream, [window])[0]).toMatchObject({
      ttft95: null, speed: null, tps: 440, total: 8800,
    })
    window.stats.live_output_tokens = 0
    window.stats.live_ttft_ms = null
    window.stats.live_avg_generation_speed = null
    expect(buildStageRows(run, [window])[0]).toMatchObject({ ttft95: null, speed: null, tps: 0 })
  })

  it('计划计算、结果备注、详情快照、格式化与 9 列历史行映射准确', () => {
    expect(stagesFor({ ...DEFAULT_BENCHMARK_CONFIG, start: 4, step: 6, max: 17 })).toEqual([
      4, 10, 16, 17,
    ])
    const agentConfig: BenchmarkConfig = {
      ...DEFAULT_BENCHMARK_CONFIG,
      modelId: 6,
      mode: 'agent',
      sessions: 10,
      sessionConcurrency: 2,
      turns: 5,
      tools: true,
      toolCalls: 2,
    }
    const load = agentLoad(agentConfig)
    expect(load.plannedRequests).toBe(150)
    expect(load.plannedTools).toBe(100)
    expect(buildPlanningSummary(agentConfig)?.stats[0]).toEqual([
      '计划模型请求',
      '150 次',
    ])
    // 上下文超过模型上限时，计划预览仍正常产出，由左侧配置栏承担超限提示
    expect(
      buildPlanningSummary({ ...DEFAULT_BENCHMARK_CONFIG, modelId: 6, context: 10000, output: 512 }),
    ).not.toBeNull()
    expect(buildConfigPlanPreview(agentConfig, makeLocalModel()).agentFormula).toBe(
      '10 会话 × 5 轮 × (2 + 1) 次',
    )

    // 极大阶梯数与极大时长走 O(1) 采样预览，不暴涨数组且起止值准确
    const hugeRamp: BenchmarkConfig = {
      ...DEFAULT_BENCHMARK_CONFIG,
      modelId: 6,
      mode: 'ramp',
      start: 1,
      step: 1,
      max: 1_000_000,
      stageTime: 30,
    }
    const hugeSummary = buildPlanningSummary(hugeRamp)
    expect(hugeSummary?.stages).toHaveLength(10)
    expect(hugeSummary?.stages[0]).toEqual({ index: 0, value: 1 })
    expect(hugeSummary?.stages[9]).toEqual({ index: 999_999, value: 1_000_000 })
    expect(hugeSummary?.stats[1]).toEqual(['压力阶段', '1,000,000 级'])
    const hugePreview = buildConfigPlanPreview(hugeRamp, makeLocalModel({ executable_context: null }))
    expect(hugePreview.error).toBe('')
    expect(hugePreview.loadText).toBe('并发 1 → 2 → 3 → 4 → … → 1000000')

    const hugeFixedPreview = buildConfigPlanPreview(
      { ...DEFAULT_BENCHMARK_CONFIG, modelId: 6, mode: 'fixed', concurrency: 512, duration: 10_000_000 },
      makeLocalModel({ executable_context: null }),
    )
    expect(hugeFixedPreview.error).toBe('')
    expect(hugeFixedPreview.loadText).toBe('固定 512 并发')

    expect(formatPercent(null)).toBe('—')
    expect(formatPercent(0.985)).toBe('98.5%')
    expect(formatDuration(null)).toBe('—')
    expect(formatDuration(240)).toBe('4 分钟')
    expect(formatDateTime(null)).toBe('—')
    expect(formatDateTime('2026-11-27T02:04:00Z')).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/)

    const run = makeRun()
    const rows = [makeInterval(0), makeInterval(1)].map(intervalToStageRow)
    const note = buildResultNote(run, rows)
    expect(note?.[0]).toBe('最后两级变化')
    expect(note?.[1]).toContain('并发 4 → 8')

    const snapshot = buildDetailSnapshot(run, rows)
    expect(snapshot.some((item) => item.label === '统计口径版本' && item.value === 'v1')).toBe(true)
    expect(snapshot.some((item) => item.label === '流式首字节超时' && item.value === '60 秒')).toBe(
      true,
    )
    // 绑定端点已由独立聚合区块展示，不再塞入 4 列键值网格
    expect(snapshot.some((item) => item.label === BOUND_ENDPOINTS_DETAIL_LABEL)).toBe(false)

    // 列表 9 列映射（含 queued summary=null 边界）
    const completedRow = formatHistoryRow(run)
    expect(completedRow.model).toBe('quickstart-chat')
    expect(completedRow.concurrencyText).toBe('4 → 32')
    expect(completedRow.durationText).toBe('2 分钟')
    expect(completedRow.requestsText).toBe('120')
    expect(completedRow.successRateText).toBe('98.3%')
    expect(completedRow.throughputText).toBe('433.3')
    expect(completedRow.ttft95Text).toBe('310 ms')

    const queuedRow = formatHistoryRow(
      makeRun({ status: 'queued', summary: null, finished_at: null }),
    )
    expect(queuedRow.durationText).toBe('—')
    expect(queuedRow.requestsText).toBe('—')
    expect(queuedRow.successRateText).toBe('—')
    expect(queuedRow.ttft95Text).toBe('—')
    expect(queuedRow.time).toBe('—')

    // 三种测试类型标签区分色相
    const modeKeys = [
      MODE_TAG_MAP.ramp.type ?? MODE_TAG_MAP.ramp.color?.textColor,
      MODE_TAG_MAP.fixed.type ?? MODE_TAG_MAP.fixed.color?.textColor,
      MODE_TAG_MAP.agent.type ?? MODE_TAG_MAP.agent.color?.textColor,
    ]
    expect(new Set(modeKeys).size).toBe(3)
  })

  it('useStore requestHistory 透传分页参数与 signal，写操作触发 subscribe 通知', async () => {
    const store = useStore()
    const controller = new AbortController()
    const res = await store.requestHistory({ page: 2, pageSize: 10 }, { signal: controller.signal })
    expect(listBenchmarkRuns).toHaveBeenCalledWith(
      { page: 2, page_size: 10 },
      { signal: controller.signal },
    )
    expect(res.total).toBe(1)
    expect(res.data[0]?.id).toBe(101)

    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(createBenchmarkRun).mockResolvedValue(makeRun({ id: 102, status: 'queued' }))
    vi.mocked(stopBenchmarkRun).mockResolvedValue(makeRun({ id: 102, status: 'stopped' }))
    vi.mocked(deleteBenchmarkRun).mockResolvedValue(undefined)

    await store.createRun({
      model_id: 6,
      mode: 'fixed',
      input_tokens: 1000,
      max_output_tokens: 256,
      stream: true,
      fixed: { concurrency: 2, duration_seconds: 60 },
    })
    await store.stopRun(102)
    await store.deleteRun(102)
    expect(listener).toHaveBeenCalledTimes(3)

    unsubscribe()
    await store.deleteRun(102)
    expect(listener).toHaveBeenCalledTimes(3)
  })

  it('buildBoundEndpointGroups 按目标聚合多副本多协议并稳定排序，filterBoundEndpointGroups 准确按状态与关键词筛选', () => {
    const baseBinding = makeLocalModel().bindings[0]!
    const summary = buildBoundEndpointGroups(
      [
        {
          ...baseBinding,
          endpoint_id: 21,
          name: 'qwen3-5-4b-fp8-asy0·副本1',
          protocol: 'anthropic',
          benchmarkable: false,
          health_status: 'healthy',
          weight: 100,
          priority: 0,
        },
        {
          ...baseBinding,
          endpoint_id: 22,
          name: 'qwen3-5-4b-fp8-asy0·副本1',
          protocol: 'openai',
          benchmarkable: true,
          health_status: 'healthy',
          weight: 100,
          priority: 0,
        },
        {
          ...baseBinding,
          endpoint_id: 23,
          name: 'qwen3-5-4b-fp8-asy0·副本2',
          protocol: 'openai',
          benchmarkable: true,
          health_status: 'degraded',
          weight: 80,
          priority: 1,
        },
        {
          ...baseBinding,
          endpoint_id: 24,
          name: 'qwen3-5-4b-fp8-asy0·副本2',
          protocol: 'anthropic',
          benchmarkable: false,
          binding_enabled: false,
          health_status: 'healthy',
          weight: 80,
          priority: 1,
        },
        {
          ...baseBinding,
          endpoint_id: 25,
          name: 'qwen3-5-4b-fp8-asy0·副本1',
          upstream_type: 'external',
          provider_name: 'CloudVendor',
          deployment_id: null,
          protocol: 'openai',
          benchmarkable: true,
          health_status: 'stopped',
          weight: 50,
          priority: 2,
        },
      ],
      makeLocalModel().deployments,
    )

    // 同部署同名副本聚合，不同来源/供应商的同名端点不误合并
    expect(summary.totalBindings).toBe(5)
    expect(summary.groupCount).toBe(3)
    expect(summary.benchmarkableCount).toBe(3)
    expect(summary.healthyCount).toBe(2)
    expect(summary.abnormalCount).toBe(3)
    expect(summary.healthyCount + summary.abnormalCount).toBe(summary.totalBindings)
    expect(summary.hasMixedSources).toBe(true)
    expect(summary.hasVariedRouting).toBe(true)

    // 组内协议按「可压测优先 → OpenAI 优先」稳定排序
    expect(summary.groups[0]?.protocols.map((proto) => proto.protocol)).toEqual([
      'openai',
      'anthropic',
    ])
    expect(summary.groups[0]?.protocols[0]?.pillStatusLabel).toBe('健康 · 可压测')
    expect(summary.groups[0]?.protocols[1]?.pillStatusLabel).toBe('健康')
    expect(summary.groups[1]?.protocols[0]?.pillStatusLabel).toBe('降级 · 可压测')
    expect(summary.groups[1]?.protocols[1]?.pillStatusLabel).toBe('已停用')
    expect(summary.groups[2]?.protocols[0]?.pillStatusLabel).toBe('已停止 · 可压测')

    // 状态筛选
    const benchmarkableOnly = filterBoundEndpointGroups(summary.groups, 'benchmarkable')
    expect(benchmarkableOnly).toHaveLength(3)
    expect(benchmarkableOnly.every((group) => group.protocols.every((proto) => proto.benchmarkable))).toBe(true)

    const abnormalOnly = filterBoundEndpointGroups(summary.groups, 'abnormal')
    expect(abnormalOnly).toHaveLength(2)
    expect(abnormalOnly[0]?.name).toBe('qwen3-5-4b-fp8-asy0·副本2')
    expect(abnormalOnly[0]?.protocols).toHaveLength(2)

    // 关键词筛选：按目标名命中保留整组协议；按协议命中仅保留对应协议
    const byName = filterBoundEndpointGroups(summary.groups, 'all', '副本2')
    expect(byName).toHaveLength(1)
    expect(byName[0]?.protocols).toHaveLength(2)

    const byProtocol = filterBoundEndpointGroups(summary.groups, 'all', 'anthropic')
    expect(byProtocol).toHaveLength(2)
    expect(byProtocol.every((group) => group.protocols.every((proto) => proto.protocol === 'anthropic'))).toBe(true)
  })
})

describe('benchmark reportExport 报告构建', () => {
  it('直接消费 GET /report 数据源，包含告警、失败归因、端点落点、后端统计口径与 XSS 转义', () => {
    const report = makeReport({
      run: makeRun({
        model_snapshot: makeLocalModel({ name: '<script>alert(1)</script>' }),
        summary: makeSummary({
          client_limited: true,
          failures: [
            {
              error_kind: 'http_status',
              http_status: 504,
              count: 2,
              last_detail: 'upstream_timeout',
            },
          ],
        }),
      }),
      incomplete: true,
      incomplete_reason: '控制平面重启导致中断',
    })
    const html = buildReportHtml(report, '#1261a8')
    expect(html).toContain('基准测试报告')
    expect(html).toContain('120 次')
    expect(html).toContain('客户端发压受限提示')
    expect(html).toContain('数据不完整')
    expect(html).toContain('失败归因')
    expect(html).toContain('upstream_timeout')
    expect(html).toContain('端点落点分布')
    expect(html).toContain('首 Token 延迟 TTFT')
    expect(html).toContain('<svg ')
    expect(html).not.toContain('<script>alert(1)</script>')
    expect(html).toContain('&lt;script&gt;alert(1)&lt;/script&gt;')
  })

  it('HTML 报告将绑定端点从详情网格拆为独立端点卡片网格，支持多副本合并、空态与 XSS 转义', () => {
    const baseBinding = makeLocalModel().bindings[0]!
    const multiReplicaReport = makeReport({
      run: makeRun({
        model_snapshot: makeLocalModel({
          bindings: [
            {
              ...baseBinding,
              endpoint_id: 31,
              name: 'qwen3-5-4b-fp8-asy0·副本1',
              protocol: 'anthropic',
              benchmarkable: false,
            },
            {
              ...baseBinding,
              endpoint_id: 32,
              name: 'qwen3-5-4b-fp8-asy0·副本1',
              protocol: 'openai',
              benchmarkable: true,
            },
            {
              ...baseBinding,
              endpoint_id: 33,
              name: '<img src=x onerror=alert(1)>·副本2',
              protocol: 'openai',
              benchmarkable: true,
              health_status: 'degraded',
            },
          ],
        }),
      }),
    })
    const html = buildReportHtml(multiReplicaReport, '#1261a8')
    expect(html).toContain('<h2>绑定端点</h2>')
    expect(html).toContain('class="ep-grid"')
    expect(html.match(/class="ep-card"/g)).toHaveLength(2)
    expect(html).toContain('2 个端点 · 可压测 2 / 3 · 异常 1')
    expect(html).not.toContain('<div class="field-label">绑定端点</div>')
    expect(html).not.toContain('<img src=x onerror=alert(1)>')
    expect(html).toContain('&lt;img src=x onerror=alert(1)&gt;·副本2')

    const emptyBindingsHtml = buildReportHtml(
      makeReport({
        run: makeRun({
          model_snapshot: makeLocalModel({ bindings: [] }),
        }),
      }),
    )
    expect(emptyBindingsHtml).toContain('暂无绑定端点快照')
  })

  it('未配置品牌 logo 时渲染产品默认 SVG 标与默认品牌名，配置图片/Emoji/品牌名时按类型渲染并做 XSS 转义', () => {
    const report = makeReport()

    // 默认未配置：渲染内联默认产品 SVG + 默认名称 + SVG favicon
    const defaultHtml = buildReportHtml(report, '#1261a8')
    expect(defaultHtml).toContain('class="brand-logo-svg"')
    expect(defaultHtml).toContain('fill="#0473F6"')
    expect(defaultHtml).toContain('<title>LLMPod 基准测试报告 - quickstart-chat</title>')
    expect(defaultHtml).toContain('<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,')
    expect(defaultHtml).not.toContain('class="brand-logo-img"')

    // 图片 URL（含协议相对）+ 自定义平台名
    const expectedImgUrl = `${window.location.protocol}//cdn.example.com/logo.png`
    const imgHtml = buildReportHtml(report, '#1261a8', {
      platformName: 'Acme AI',
      logo: '//cdn.example.com/logo.png',
    })
    expect(imgHtml).toContain(
      `<img class="brand-logo-img" src="${expectedImgUrl}" alt="Acme AI" />`,
    )
    expect(imgHtml).toContain('<title>Acme AI 基准测试报告 - quickstart-chat</title>')
    expect(imgHtml).toContain('<span>Acme AI / 基准测试报告 #101</span>')
    expect(imgHtml).toContain(`<link rel="icon" href="${expectedImgUrl}" />`)
    expect(imgHtml).not.toContain('class="brand-logo-svg"')

    // data:image 保留原样并推断 favicon MIME
    const dataUri = 'data:image/png;base64,iVBORw0KGgo='
    const dataUriHtml = buildReportHtml(report, '#1261a8', {
      platformName: 'Acme AI',
      logo: dataUri,
    })
    expect(dataUriHtml).toContain(`src="${dataUri}"`)
    expect(dataUriHtml).toContain(`<link rel="icon" type="image/png" href="${dataUri}" />`)

    // Emoji logo 走文本分支并生成 SVG favicon
    const emojiHtml = buildReportHtml(report, '#1261a8', {
      platformName: 'Acme AI',
      logo: '  🚀  ',
    })
    expect(emojiHtml).toContain('<span class="brand-logo-text" aria-hidden="true">🚀</span>')
    expect(emojiHtml).not.toContain('class="brand-logo-img"')
    expect(emojiHtml).not.toContain('class="brand-logo-svg"')
    expect(emojiHtml).toContain(encodeURIComponent('🚀'))

    // XSS 防御：恶意属性闭合与标签全部转义
    const xssHtml = buildReportHtml(report, '#1261a8', {
      platformName: '<img src=x onerror=alert(1)>',
      logo: 'https://cdn.example.com/a.png" onerror="alert(1)',
    })
    expect(xssHtml).not.toContain('" onerror="alert(1)')
    expect(xssHtml).toContain('&quot; onerror=&quot;alert(1)')
    expect(xssHtml).not.toContain('<img src=x onerror=alert(1)>')
    expect(xssHtml).toContain('&lt;img src=x onerror=alert(1)&gt;')
  })

  it('resolveReportBrandLogo 同源图片转内嵌 data:image，跨域/Emoji/失败分支安全回落', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    try {
      // 空串、Emoji、data:image、跨域 URL 均不触发 fetch
      expect(await resolveReportBrandLogo('')).toBe('')
      expect(await resolveReportBrandLogo('  🚀  ')).toBe('🚀')
      expect(await resolveReportBrandLogo('data:image/png;base64,QUJD')).toBe(
        'data:image/png;base64,QUJD',
      )
      expect(await resolveReportBrandLogo('https://cdn.example.com/logo.png')).toBe(
        'https://cdn.example.com/logo.png',
      )
      expect(await resolveReportBrandLogo('//cdn.example.com/logo.png')).toBe(
        `${window.location.protocol}//cdn.example.com/logo.png`,
      )
      expect(fetchSpy).not.toHaveBeenCalled()

      // 同源相对路径：fetch 返回合法 image/* 时转为内嵌 data:image
      const pngBlob = new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' })
      fetchSpy.mockResolvedValueOnce({
        ok: true,
        blob: async () => pngBlob,
      } as Response)
      const inlined = await resolveReportBrandLogo('/assets/brand-logo.png')
      expect(fetchSpy).toHaveBeenCalledWith(
        `${window.location.origin}/assets/brand-logo.png`,
        expect.any(Object),
      )
      expect(inlined).toMatch(/^data:image\/png;base64,/)

      // 同源返回非图片（如 SPA fallback text/html）或请求异常时回落绝对 URL，不抛错
      fetchSpy.mockResolvedValueOnce({
        ok: true,
        blob: async () => new Blob(['<html></html>'], { type: 'text/html' }),
      } as Response)
      expect(await resolveReportBrandLogo('/missing.png')).toBe(
        `${window.location.origin}/missing.png`,
      )

      fetchSpy.mockRejectedValueOnce(new Error('network error'))
      expect(await resolveReportBrandLogo('/offline.png')).toBe(
        `${window.location.origin}/offline.png`,
      )
    } finally {
      fetchSpy.mockRestore()
    }
  })
})

describe('benchmark useController 交互编排、2 秒增量轮询与错误处理', () => {
  it('优先使用详情内的完整快照，长请求跨越多个窗口后仍能接收早期修正', async () => {
    vi.useFakeTimers()
    const run = makeRun({ status: 'running', statistics_version: 'v3', timeline: [] })
    const first = makeInterval(0, { end_ms: 8100 })
    Object.assign(first.stats, {
      requests: 0, succeeded: 0, success_rate: null, output_throughput: 0, output_tokens: 0,
      live_output_tokens: 81, live_ttft_ms: { p95: 105 }, live_avg_generation_speed: 9,
    })
    const closed = { ...first, end_ms: 10000, stats: { ...first.stats, live_output_tokens: 110 } }
    const amended = { ...closed, revision: 2, stats: { ...closed.stats, output_tokens: 92 } }
    const tail = makeInterval(1, { start_ms: 10000, end_ms: 10300 })
    vi.mocked(createBenchmarkRun).mockResolvedValue(run)
    vi.mocked(getBenchmarkRun)
      .mockResolvedValueOnce({ ...run, intervals: [first] })
      .mockResolvedValueOnce({ ...run, intervals: [closed, tail] })
      .mockResolvedValueOnce({ ...run, intervals: [amended, tail] })
    const { wrapper, controller } = mountController()
    await flushPromises()
    await controller.startOrStopTest()
    await vi.advanceTimersByTimeAsync(BENCHMARK_POLL_INTERVAL_MS)
    expect(controller.observedRows.value[0]).toMatchObject({
      requests: 0, success: null, to: 8.1, tps: 10, ttft95: 105, speed: 9,
    })
    await vi.advanceTimersByTimeAsync(BENCHMARK_POLL_INTERVAL_MS)
    expect(controller.observedRows.value[0]).toMatchObject({ to: 10, tps: 11 })
    await vi.advanceTimersByTimeAsync(BENCHMARK_POLL_INTERVAL_MS)
    expect(controller.observedRows.value[0]).toMatchObject({ outputTokens: 92, tps: 11 })
    expect(getBenchmarkRunIntervals).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('挂载拉取模型目录并选中默认可压测模型；启动 → 2 秒增量轮询 → 终态拉取完整报告', async () => {
    vi.useFakeTimers()
    const queuedRun = makeRun({ id: 201, status: 'queued', summary: null, timeline: [] })
    const runningRun1 = makeRun({
      id: 201,
      status: 'running',
      summary: makeSummary({ progress: 30 }),
    })
    const runningRun2 = makeRun({
      id: 201,
      status: 'running',
      summary: makeSummary({ progress: 65 }),
    })
    const completedRun = makeRun({
      id: 201,
      status: 'completed',
      summary: makeSummary({ progress: 100 }),
    })
    const finalReport = makeReport({ run: completedRun })

    vi.mocked(createBenchmarkRun).mockResolvedValue(queuedRun)
    vi.mocked(getBenchmarkRun)
      .mockResolvedValueOnce(runningRun1)
      .mockResolvedValueOnce(runningRun2)
      .mockResolvedValueOnce(completedRun)
    vi.mocked(getBenchmarkRunIntervals)
      .mockResolvedValueOnce([makeInterval(0, { revision: 1 })])
      .mockResolvedValueOnce([makeInterval(0, { revision: 2 }), makeInterval(1, { revision: 1 })])
      .mockResolvedValueOnce([makeInterval(1, { revision: 2 })])
    vi.mocked(getBenchmarkRunReport).mockResolvedValue(finalReport)

    const { wrapper, controller } = mountController()
    await flushPromises()

    expect(controller.formModel.modelId).toBe(6)
    expect(controller.hasRun.value).toBe(false)

    // 非正整数拦截，不发请求
    controller.formModel.context = 0
    await controller.startOrStopTest()
    expect(createBenchmarkRun).not.toHaveBeenCalled()
    expect(message.error).toHaveBeenCalledWith('上下文长度请输入大于 0 的整数。')

    // 恢复合法参数并启动
    controller.formModel.context = 10000
    await controller.startOrStopTest()
    expect(createBenchmarkRun).toHaveBeenCalledTimes(1)
    const [payload, opts] = vi.mocked(createBenchmarkRun).mock.calls[0]!
    expect(payload.model_id).toBe(6)
    expect(payload.mode).toBe('ramp')
    expect('fixed' in payload).toBe(false)
    expect(opts?.idempotencyKey).toBeTruthy()
    expect((opts?.idempotencyKey ?? '').length).toBeLessThanOrEqual(64)
    expect(controller.running.value).toBe(true)
    expect(controller.configCollapsed.value).toBe(true)

    // 第 1 次轮询（after_sequence = -1）
    await vi.advanceTimersByTimeAsync(BENCHMARK_POLL_INTERVAL_MS)
    expect(getBenchmarkRunIntervals).toHaveBeenNthCalledWith(1, 201, -1, expect.any(Object))
    expect(controller.observedRows.value).toHaveLength(1)
    expect(controller.progress.value).toBe(30)

    // 第 2 次轮询（仅 1 个未关闭尾窗，after_sequence 仍为 -1）
    await vi.advanceTimersByTimeAsync(BENCHMARK_POLL_INTERVAL_MS)
    expect(getBenchmarkRunIntervals).toHaveBeenNthCalledWith(2, 201, -1, expect.any(Object))
    expect(controller.observedRows.value).toHaveLength(2)

    // 第 3 次轮询（window 0 已关闭，after_sequence 推进为 0；状态进入 completed 触发终态 /report）
    await vi.advanceTimersByTimeAsync(BENCHMARK_POLL_INTERVAL_MS)
    expect(getBenchmarkRunIntervals).toHaveBeenNthCalledWith(3, 201, 0, expect.any(Object))
    expect(getBenchmarkRunReport).toHaveBeenCalledWith(201, expect.any(Object))
    expect(controller.running.value).toBe(false)
    expect(controller.status.value).toBe('completed')
    expect(controller.reportDefinitions.value).toHaveLength(2)
    expect(message.success).toHaveBeenCalledWith('基准测试已完成')
    expect(localStorage.getItem(BENCHMARK_STORAGE_KEY)).toContain('"modelId":6')

    wrapper.unmount()
  })

  it('停止测试区分 queued→stopped 与 running→stopping→stopped 两条状态机路径', async () => {
    vi.useFakeTimers()
    const runningRun = makeRun({
      id: 301,
      status: 'running',
      summary: makeSummary({ progress: 40 }),
    })
    const stoppingRun = makeRun({
      id: 301,
      status: 'stopping',
      summary: makeSummary({ progress: 40 }),
    })
    const stoppedRun = makeRun({
      id: 301,
      status: 'stopped',
      summary: makeSummary({ progress: 40, cancelled: 3 }),
    })
    vi.mocked(createBenchmarkRun).mockResolvedValue(runningRun)
    vi.mocked(stopBenchmarkRun).mockResolvedValue(stoppingRun)
    vi.mocked(getBenchmarkRun).mockResolvedValue(stoppedRun)
    vi.mocked(getBenchmarkRunIntervals).mockResolvedValue([makeInterval(0)])
    vi.mocked(getBenchmarkRunReport).mockResolvedValue(makeReport({ run: stoppedRun }))

    const { wrapper, controller } = mountController()
    await flushPromises()

    await controller.startOrStopTest()
    expect(controller.status.value).toBe('running')

    // 点击停止：服务端返回 stopping，继续轮询直至 stopped
    await controller.startOrStopTest()
    expect(stopBenchmarkRun).toHaveBeenCalledWith(301)
    expect(controller.status.value).toBe('stopping')
    expect(controller.stopping.value).toBe(true)

    await vi.advanceTimersByTimeAsync(BENCHMARK_POLL_INTERVAL_MS)
    expect(controller.status.value).toBe('stopped')
    expect(controller.running.value).toBe(false)
    expect(message.info).toHaveBeenCalledWith('已停止基准测试')

    wrapper.unmount()
  })

  it('挂载检测到进行中的 run 时自动恢复监控；错误码 CONFLICT/VALIDATION_ERROR/403 正确分支', async () => {
    const activeRun = makeRun({
      id: 401,
      status: 'running',
      summary: makeSummary({ progress: 50 }),
    })
    vi.mocked(listBenchmarkRuns).mockResolvedValueOnce({
      items: [activeRun],
      total: 1,
      page: 1,
      page_size: 20,
      total_pages: 1,
    }).mockResolvedValue({
      items: [activeRun],
      total: 1,
      page: 1,
      page_size: 1,
      total_pages: 1,
    })
    vi.mocked(getBenchmarkRunReport).mockResolvedValue(makeReport({ run: activeRun }))

    const { wrapper, controller } = mountController()
    await flushPromises()
    expect(controller.currentRun.value?.id).toBe(401)
    expect(controller.running.value).toBe(true)
    wrapper.unmount()

    // CONFLICT / 403 错误分支验证
    vi.clearAllMocks()
    vi.mocked(listBenchmarkModels).mockResolvedValue([makeLocalModel()])
    vi.mocked(listBenchmarkRuns).mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 20,
      total_pages: 0,
    })
    const { wrapper: wrapper2, controller: controller2 } = mountController()
    await flushPromises()

    vi.mocked(createBenchmarkRun).mockRejectedValueOnce(
      new HttpError({ type: 'http', status: 409, code: 'CONFLICT', message: '已有基准测试正在运行' }),
    )
    await controller2.startOrStopTest()
    expect(controller2.formError.value).toBe('已有基准测试正在运行')
    expect(message.error).toHaveBeenCalledWith('已有基准测试正在运行')
    expect(controller2.starting.value).toBe(false)

    // 403 已由 http 中间件统一弹窗，controller 不重复弹
    vi.mocked(message.error).mockClear()
    vi.mocked(createBenchmarkRun).mockRejectedValueOnce(
      new HttpError({ type: 'http', status: 403, code: 'PERMISSION_DENIED', message: '无权限' }),
    )
    await controller2.startOrStopTest()
    expect(message.error).not.toHaveBeenCalled()

    wrapper2.unmount()
  })

  it('历史查看、重测（含模型已下线提醒）、终态删除（含取消确认）、下载报告成功与失败分支', async () => {
    const { wrapper, controller } = mountController()
    await flushPromises()

    // 查看历史报告
    const completedRun = makeRun({ id: 501, status: 'completed' })
    vi.mocked(getBenchmarkRunReport).mockResolvedValue(makeReport({ run: completedRun }))
    await controller.openRun(501)
    expect(controller.hasRun.value).toBe(true)
    expect(controller.currentRun.value?.id).toBe(501)
    expect(controller.reportDefinitions.value).toHaveLength(2)

    // 切换时段与表格视图
    controller.selectStage(0)
    expect(controller.activeStageIndex.value).toBe(0)
    controller.setTableView('requests')
    expect(controller.tableView.value).toBe('requests')
    controller.toggleConfigCollapsed()
    expect(controller.configCollapsed.value).toBe(false)

    // 下载报告成功（携带品牌信息中的 logo 与平台名） & 失败
    useBrand().setBrandConfig({
      platformName: 'Acme AI',
      logo: 'https://cdn.example.com/acme-logo.png',
    })
    await controller.downloadCurrentReport()
    expect(triggerReportDownload).toHaveBeenCalledTimes(1)
    expect(triggerReportDownload).toHaveBeenLastCalledWith(
      expect.objectContaining({ run: expect.objectContaining({ id: 501 }) }),
      expect.any(String),
      {
        platformName: 'Acme AI',
        logo: 'https://cdn.example.com/acme-logo.png',
      },
    )
    expect(message.success).toHaveBeenCalledWith('基准测试报告已下载')
    expect(controller.downloading.value).toBe(false)

    vi.mocked(triggerReportDownload).mockImplementationOnce(() => {
      throw new Error('disk full')
    })
    await controller.downloadCurrentReport()
    expect(message.error).toHaveBeenCalledWith('disk full')
    expect(controller.downloading.value).toBe(false)

    // 删除非终态被拒
    await controller.deleteHistoryRun(formatHistoryRow(makeRun({ id: 502, status: 'running' })))
    expect(useConfirm).not.toHaveBeenCalled()
    expect(message.warning).toHaveBeenCalledWith('请先停止再删除')

    // 删除终态：取消确认不调用接口
    vi.mocked(useConfirm).mockRejectedValueOnce(new ConfirmCancelError())
    await controller.deleteHistoryRun(formatHistoryRow(completedRun))
    expect(deleteBenchmarkRun).not.toHaveBeenCalled()

    // 删除终态：确认后调用 delete 接口并清空当前打开的同 ID 报告
    vi.mocked(useConfirm).mockResolvedValueOnce(undefined)
    vi.mocked(deleteBenchmarkRun).mockResolvedValueOnce(undefined)
    await controller.deleteHistoryRun(formatHistoryRow(completedRun))
    expect(deleteBenchmarkRun).toHaveBeenCalledWith(501)
    expect(controller.hasRun.value).toBe(false)
    expect(message.success).toHaveBeenCalledWith('已删除测试记录')

    // 重测：原模型已下线时恢复参数并提示重新确认模型
    const offlineModelRun = makeRun({
      id: 503,
      mode: 'fixed',
      config: {
        model_id: 999,
        mode: 'fixed',
        input_tokens: 4096,
        max_output_tokens: 256,
        stream: false,
        fixed: { concurrency: 6, duration_seconds: 90 },
      },
      model_snapshot: makeLocalModel({ route_id: 999, name: 'deleted-model' }),
    })
    controller.restoreRunConfig(offlineModelRun)
    expect(controller.formModel.mode).toBe('fixed')
    expect(controller.formModel.concurrency).toBe(6)
    expect(controller.formModel.modelId).toBe(6)
    expect(message.warning).toHaveBeenCalledWith(
      '原测试模型已下线或不可用，已恢复测试参数，请确认目标模型',
    )

    // 切页签同步路由
    controller.activeTab.value = 'history'
    expect(mockReplace).toHaveBeenCalledWith({ query: { tab: 'history' } })

    wrapper.unmount()
  })

  it('三类模式下全部数值输入框均不设置 min/max 截断限制', async () => {
    let controller!: ReturnType<typeof useController>
    const Host = defineComponent({
      setup() {
        controller = useController()
        return () => h(controller.ConfigForm)
      },
    })
    const wrapper = mount(Host)
    await flushPromises()

    const assertNoMinMax = (expectedCount: number) => {
      const inputs = wrapper.findAllComponents(NInputNumber)
      expect(inputs).toHaveLength(expectedCount)
      for (const input of inputs) {
        expect(input.props('min')).toBeUndefined()
        expect(input.props('max')).toBeUndefined()
      }
    }

    // ramp: 上下文、最大输出 + 起始并发/每级增加/最高并发/每级时长 = 6
    assertNoMinMax(6)

    // fixed: 上下文、最大输出 + 并发数/持续时间 = 4
    controller.formModel.mode = 'fixed'
    await nextTick()
    assertNoMinMax(4)

    // agent: 高级设置默认折叠(「高级设置」+ 箭头朝右 + 弱提示),点击展开后切换为「收起」且箭头朝下
    controller.formModel.mode = 'agent'
    await nextTick()
    const advancedToggle = wrapper.find('.bench-advanced-toggle')
    expect(advancedToggle.text()).toBe('高级设置')
    expect(advancedToggle.attributes('aria-expanded')).toBe('false')
    expect(advancedToggle.find('.n-icon').classes()).toContain('-rotate-90')
    expect(wrapper.text()).toContain('缓存 / 工具 / 思考')

    await advancedToggle.trigger('click')
    await nextTick()
    expect(controller.advancedOpen.value).toBe(true)
    expect(advancedToggle.text()).toBe('收起')
    expect(advancedToggle.attributes('aria-expanded')).toBe('true')
    expect(advancedToggle.find('.n-icon').classes()).not.toContain('-rotate-90')
    expect(wrapper.text()).not.toContain('缓存 / 工具 / 思考')

    // agent(展开高级设置且开启工具): 上下文、最大输出 + 总会话数/并发会话数/轮数/工具次数/工具返回长度 = 7
    controller.formModel.tools = true
    await nextTick()
    assertNoMinMax(7)

    wrapper.unmount()
  })
})

describe('BenchmarkChart ECharts 选项构建与过渡期性能控制', () => {
  it('bars=true 构建高亮柱体并保留 null 空槽；折线图构建渐变面积、多线虚线、选中引导线与 >24 窗口圆点收敛', () => {
    const barRows = [
      intervalToStageRow(makeInterval(0), 0),
      intervalToStageRow(makeInterval(1, { active_conversations_peak: null }), 1),
      intervalToStageRow(makeInterval(2), 2),
    ]
    const barOpt = buildBenchmarkChartOption({
      rows: barRows,
      series: [{ key: 'concurrency', label: '对话并发峰值', colorToken: 'teal' }],
      unit: '个',
      selectedIndex: 2,
      bars: true,
    }) as {
      animation: boolean
      series: Array<{ type: string; data: Array<null | { value: number; itemStyle: { opacity: number } }> }>
    }
    expect(barOpt.animation).toBe(false)
    expect(barOpt.series[0]?.type).toBe('bar')
    expect(barOpt.series[0]?.data[1]).toBeNull()
    expect(barOpt.series[0]?.data[0]?.itemStyle.opacity).toBeLessThan(0.6)
    expect(barOpt.series[0]?.data[2]?.itemStyle.opacity).toBeGreaterThan(0.85)

    // 单折线：包含面积渐变、选中引导线、选中空心环
    const shortRows = [intervalToStageRow(makeInterval(0), 0), intervalToStageRow(makeInterval(1), 1)]
    const singleLineOpt = buildBenchmarkChartOption({
      rows: shortRows,
      series: [{ key: 'tps', label: '输出吞吐量', colorToken: 'primary' }],
      unit: 'tok/s',
      selectedIndex: 1,
      bars: false,
    }) as {
      series: Array<{
        type: string
        connectNulls: boolean
        areaStyle?: unknown
        markLine?: { data: Array<{ xAxis: number }> }
        data: Array<{ value: number; symbolSize: number }>
      }>
    }
    expect(singleLineOpt.series[0]?.type).toBe('line')
    expect(singleLineOpt.series[0]?.connectNulls).toBe(false)
    expect(singleLineOpt.series[0]?.areaStyle).toBeDefined()
    expect(singleLineOpt.series[0]?.markLine?.data).toEqual([{ xAxis: 1 }])
    expect(singleLineOpt.series[0]?.data[0]?.symbolSize).toBe(5)
    expect(singleLineOpt.series[0]?.data[1]?.symbolSize).toBe(8)

    // 超过 24 个时间窗口：非选中点 symbolSize 收敛为 0，仅选中点保留 8px 空心环
    const longRows = Array.from({ length: 40 }, (_, index) =>
      intervalToStageRow(makeInterval(index), index),
    )
    const multiLineOpt = buildBenchmarkChartOption({
      rows: longRows,
      series: [
        { key: 'ttft50', label: 'P50', colorToken: 'blue' },
        { key: 'ttft90', label: 'P90', colorToken: 'teal', dash: '5 3' },
        { key: 'ttft99', label: 'P99', colorToken: 'warning', dash: '3 3' },
      ],
      unit: 'ms',
      selectedIndex: 10,
      bars: false,
    }) as {
      series: Array<{
        lineStyle: { type: string }
        areaStyle?: unknown
        data: Array<{ symbolSize: number }>
      }>
    }
    expect(multiLineOpt.series[0]?.areaStyle).toBeUndefined()
    expect(multiLineOpt.series[1]?.lineStyle.type).toBe('dashed')
    expect(multiLineOpt.series[2]?.lineStyle.type).toBe('dotted')
    expect(multiLineOpt.series[0]?.data[0]?.symbolSize).toBe(0)
    expect(multiLineOpt.series[0]?.data[10]?.symbolSize).toBe(8)
  })

  it('transitioning 期间冻结 ECharts resize 与 setOption，过渡结束统一补齐 1 次；支持画布点击与键盘切换，空态不初始化实例', async () => {
    const rows = [intervalToStageRow(makeInterval(0), 0), intervalToStageRow(makeInterval(1), 1)]
    const zrHandlers = new Map<string, (ev: { offsetX: number; offsetY: number }) => void>()
    const mockChart = {
      setOption: vi.fn(),
      resize: vi.fn(),
      dispose: vi.fn(),
      containPixel: vi.fn(() => true),
      convertFromPixel: vi.fn(() => [1, 100]),
      getZr: () => ({
        on: (event: string, handler: (ev: { offsetX: number; offsetY: number }) => void) => {
          zrHandlers.set(event, handler)
        },
        setCursorStyle: vi.fn(),
      }),
    }
    const initMock = vi.fn(() => mockChart)
    vi.mocked(ensureEcharts).mockResolvedValue({ init: initMock } as unknown as Awaited<
      ReturnType<typeof ensureEcharts>
    >)

    const rafQueue: FrameRequestCallback[] = []
    const originalRaf = globalThis.requestAnimationFrame
    const originalCaf = globalThis.cancelAnimationFrame
    const originalRo = globalThis.ResizeObserver
    let roCallback: ResizeObserverCallback | null = null
    const roDisconnect = vi.fn()

    globalThis.requestAnimationFrame = vi.fn((cb: FrameRequestCallback) => {
      rafQueue.push(cb)
      return rafQueue.length
    })
    globalThis.cancelAnimationFrame = vi.fn()
    globalThis.ResizeObserver = class {
      constructor(cb: ResizeObserverCallback) {
        roCallback = cb
      }
      observe() {}
      unobserve() {}
      disconnect() {
        roDisconnect()
      }
    } as unknown as typeof ResizeObserver

    try {
      // 空态直接渲染提示，不实例化 ECharts
      const emptyWrapper = mount(BenchmarkChart, {
        props: {
          rows: [],
          series: [{ key: 'speed', label: '平均生成速度', colorToken: 'blue' }],
          unit: 'tok/s',
          selectedIndex: 0,
          emptyText: '非流式输出不采集生成速度',
        },
      })
      await flushPromises()
      expect(emptyWrapper.text()).toContain('非流式输出不采集生成速度')
      expect(initMock).not.toHaveBeenCalled()
      emptyWrapper.unmount()

      const wrapper = mount(BenchmarkChart, {
        props: {
          rows,
          series: [{ key: 'tps', label: '输出吞吐量', colorToken: 'primary' }],
          unit: 'tok/s',
          selectedIndex: 0,
          emptyText: '等待有效输出样本',
          transitioning: false,
        },
      })
      await flushPromises()
      expect(initMock).toHaveBeenCalledTimes(1)
      expect(mockChart.setOption).toHaveBeenCalledTimes(1)

      // 点击画布空白处通过 ZRender + convertFromPixel 选中时段；键盘右方向键切换下一时段
      zrHandlers.get('click')?.({ offsetX: 180, offsetY: 80 })
      await wrapper.find('.bench-chart-canvas').trigger('keydown.right')
      expect(wrapper.emitted('select')).toEqual([[1], [1]])

      // 进入面板平滑过渡期：多次 ResizeObserver 回调均被冻结，不触发 chart.resize()
      await wrapper.setProps({ transitioning: true })
      expect(wrapper.find('.bench-chart-canvas').classes()).toContain('bench-chart-canvas--transitioning')
      const fireResize = () => roCallback?.([] as ResizeObserverEntry[], {} as ResizeObserver)
      fireResize()
      fireResize()
      fireResize()
      expect(mockChart.resize).not.toHaveBeenCalled()
      expect(rafQueue).toHaveLength(0)

      // 过渡结束：撤销拉伸类并合并补齐 1 次 resize
      await wrapper.setProps({ transitioning: false })
      expect(wrapper.find('.bench-chart-canvas').classes()).not.toContain('bench-chart-canvas--transitioning')
      expect(rafQueue).toHaveLength(1)
      rafQueue.shift()!(16)
      expect(mockChart.resize).toHaveBeenCalledTimes(1)

      wrapper.unmount()
      expect(roDisconnect).toHaveBeenCalledTimes(1)
      expect(mockChart.dispose).toHaveBeenCalledTimes(1)
    } finally {
      globalThis.requestAnimationFrame = originalRaf
      globalThis.cancelAnimationFrame = originalCaf
      globalThis.ResizeObserver = originalRo
    }
  })
})

describe('BenchmarkReport 顶部参数摘要与性能趋势标题渲染', () => {
  const reportStubs = {
    BenchmarkChart: true,
    BenchmarkStagePerfTable: true,
    BenchmarkStageUsageTable: true,
  }

  it('流式汇总卡使用到达量和全程首 Token 分位，定稿或非流式时不显示实时估算', async () => {
    const run = makeRun({
      status: 'running',
      statistics_version: 'v3',
      summary: makeSummary({
        elapsed_seconds: 8.1,
        live_output_tokens: 81,
        live_ttft_ms: { p50: 12, p90: 24, p95: 127, p99: 134 },
      }),
    })
    const wrapper = mount(BenchmarkReport, {
      props: {
        run, running: true, stopping: false, configCollapsed: true, progress: 5,
        reportTime: '', observedRows: buildStageRows(run, [makeInterval(0)]),
        selectedIndex: 0, tableView: 'performance', downloading: false,
        definitions: [], incomplete: false, incompleteReason: null,
      },
      global: { stubs: reportStubs },
    })
    expect(wrapper.text()).toContain('已接收约 81 Token')
    expect(wrapper.text()).toContain('10.0')
    expect(wrapper.text()).toContain('127')
    expect(wrapper.text()).toContain('生成速度和吞吐量为实时估算')
    await wrapper.setProps({ run: { ...run, status: 'completed' }, running: false })
    expect(wrapper.text()).not.toContain('已接收约')
    expect(wrapper.text()).toContain('433.3')
    expect(wrapper.text()).toContain('310')
    const nonStream = { ...run, config: { ...run.config, stream: false } }
    await wrapper.setProps({
      run: nonStream, running: true, observedRows: buildStageRows(nonStream, [makeInterval(0)]),
    })
    expect(wrapper.text()).toContain('不采集首 Token 延迟和生成速度')
    expect(wrapper.text()).not.toContain('实时估算')
    expect(wrapper.text()).not.toContain('已接收约')
    wrapper.unmount()
  })

  it('运行参数与时间独立于顶部标题行展示，性能趋势标题不附带结果描述', () => {
    const run = makeRun()
    const observedRows = [makeInterval(0), makeInterval(1)].map(intervalToStageRow)
    const wrapper = mount(BenchmarkReport, {
      props: {
        run,
        running: false,
        stopping: false,
        configCollapsed: true,
        progress: 100,
        reportTime: '2026-11-27 10:04:00',
        observedRows,
        selectedIndex: 1,
        tableView: 'performance',
        downloading: false,
        definitions: [],
        incomplete: false,
        incompleteReason: null,
      },
      global: { stubs: reportStubs },
    })

    const headerChildren = wrapper.findAll('header > div')
    expect(headerChildren).toHaveLength(2)

    const titleRowText = headerChildren[0]!.text()
    expect(titleRowText).toContain('quickstart-chat')
    expect(titleRowText).not.toContain('10K / 512 Token')
    expect(titleRowText).not.toContain('2026-11-27 10:04:00')

    const metaBarText = headerChildren[1]!.text()
    expect(metaBarText).toContain('输入 / 输出')
    expect(metaBarText).toContain('10K / 512 Token')
    expect(metaBarText).toContain('输出方式')
    expect(metaBarText).toContain('流式')
    expect(metaBarText).toContain('并发阶梯')
    expect(metaBarText).toContain('4 → 32')
    expect(metaBarText).toContain('完成时间')
    expect(metaBarText).toContain('2026-11-27 10:04:00')

    // 性能趋势标题栏不展示 buildResultNote 拼接的「最后两级变化：...」
    expect(wrapper.text()).toContain('性能趋势')
    expect(wrapper.text()).not.toContain('最后两级变化')
    wrapper.unmount()
  })

  it('fixed / agent 模式在独立摘要条正确映射负载参数与开始/创建时间标签', () => {
    const fixedRun = makeRun({
      mode: 'fixed',
      status: 'running',
      finished_at: null,
      started_at: '2026-11-27T02:00:00Z',
      config: {
        model_id: 6,
        mode: 'fixed',
        input_tokens: 4000,
        max_output_tokens: 256,
        stream: false,
        fixed: { concurrency: 8, duration_seconds: 120 },
      },
    })
    const fixedRows = [makeInterval(0), makeInterval(1)].map(intervalToStageRow)
    const fixedWrapper = mount(BenchmarkReport, {
      props: {
        run: fixedRun,
        running: true,
        stopping: false,
        configCollapsed: false,
        progress: 50,
        reportTime: '2026-11-27 10:00:00',
        observedRows: fixedRows,
        selectedIndex: 0,
        tableView: 'performance',
        downloading: false,
        definitions: [],
        incomplete: false,
        incompleteReason: null,
      },
      global: { stubs: reportStubs },
    })

    const fixedMeta = fixedWrapper.findAll('header > div')[1]!.text()
    expect(fixedMeta).toContain('4K / 256 Token')
    expect(fixedMeta).toContain('非流式')
    expect(fixedMeta).toContain('固定并发')
    expect(fixedMeta).toContain('8 个')
    expect(fixedMeta).toContain('开始时间')
    expect(fixedMeta).toContain('2026-11-27 10:00:00')
    expect(fixedWrapper.text()).not.toContain('输出吞吐范围')
    fixedWrapper.unmount()

    const agentRun = makeRun({
      mode: 'agent',
      status: 'queued',
      finished_at: null,
      started_at: null,
      planned_requests: 150,
      config: {
        model_id: 6,
        mode: 'agent',
        input_tokens: 10000,
        max_output_tokens: 512,
        stream: true,
        agent: {
          sessions: 10,
          concurrency: 2,
          turns: 5,
          tools: { enabled: true, round_trips: 2, result_tokens: 1000 },
          prefix_cache: 'reuse',
          thinking: { enabled: false, effort: 'medium' },
        },
      },
    })
    const agentWrapper = mount(BenchmarkReport, {
      props: {
        run: agentRun,
        running: true,
        stopping: false,
        configCollapsed: true,
        progress: 0,
        reportTime: '2026-11-27 09:59:58',
        observedRows: fixedRows,
        selectedIndex: 0,
        tableView: 'performance',
        downloading: false,
        definitions: [],
        incomplete: false,
        incompleteReason: null,
      },
      global: { stubs: reportStubs },
    })

    const agentMeta = agentWrapper.findAll('header > div')[1]!.text()
    expect(agentMeta).toContain('会话规模')
    expect(agentMeta).toContain('10 会话 × 5 轮')
    expect(agentMeta).toContain('创建时间')
    expect(agentMeta).toContain('2026-11-27 09:59:58')
    expect(agentWrapper.text()).not.toContain('实际模型请求')
    agentWrapper.unmount()
  })

  it('按运行状态区分数据采集状态徽章，并渲染各图表口径说明入口', () => {
    const observedRows = [makeInterval(0), makeInterval(1)].map(intervalToStageRow)

    const runningWrapper = mount(BenchmarkReport, {
      props: {
        run: makeRun({ status: 'running' }),
        running: true,
        stopping: false,
        configCollapsed: true,
        progress: 45,
        reportTime: '2026-11-27 10:00:00',
        observedRows,
        selectedIndex: 1,
        tableView: 'performance',
        downloading: false,
        definitions: [],
        incomplete: false,
        incompleteReason: null,
      },
      global: { stubs: reportStubs },
    })
    expect(runningWrapper.text()).toContain('采集中 · 每 2 秒更新')
    expect(runningWrapper.find('[aria-label="首 Token 延迟统计口径"]').exists()).toBe(true)
    expect(runningWrapper.find('[aria-label="输出吞吐量统计口径"]').exists()).toBe(true)
    runningWrapper.unmount()

    const doneWrapper = mount(BenchmarkReport, {
      props: {
        run: makeRun({ status: 'completed' }),
        running: false,
        stopping: false,
        configCollapsed: true,
        progress: 100,
        reportTime: '2026-11-27 10:04:00',
        observedRows,
        selectedIndex: 1,
        tableView: 'performance',
        downloading: false,
        definitions: [],
        incomplete: false,
        incompleteReason: null,
      },
      global: { stubs: reportStubs },
    })
    expect(doneWrapper.text()).toContain('采集完成')
    doneWrapper.unmount()
  })

  it('测试详情以独立子区块聚合展示多副本绑定端点，并支持多端点折叠展开、筛选与切任务重置', async () => {
    const baseBinding = makeLocalModel().bindings[0]!
    const bindings = Array.from({ length: 8 }, (_, idx) => {
      const replica = idx + 1
      const name = `qwen3-5-4b-fp8-asy0·副本${replica}`
      return [
        {
          ...baseBinding,
          endpoint_id: replica * 10 + 1,
          name,
          protocol: 'anthropic',
          benchmarkable: false,
          health_status: replica === 8 ? 'degraded' : 'healthy',
        },
        {
          ...baseBinding,
          endpoint_id: replica * 10 + 2,
          name,
          protocol: 'openai',
          benchmarkable: true,
          health_status: 'healthy',
        },
      ]
    }).flat()

    const run = makeRun({
      id: 501,
      model_snapshot: makeLocalModel({ bindings }),
    })
    const observedRows = [makeInterval(0), makeInterval(1)].map(intervalToStageRow)
    const wrapper = mount(BenchmarkReport, {
      props: {
        run,
        running: false,
        stopping: false,
        configCollapsed: true,
        progress: 100,
        reportTime: '2026-11-27 10:04:00',
        observedRows,
        selectedIndex: 1,
        tableView: 'performance',
        downloading: false,
        definitions: [],
        incomplete: false,
        incompleteReason: null,
      },
      global: { stubs: reportStubs },
    })

    // 展开测试详情
    await wrapper.find('.bench-details-toggle').trigger('click')
    await nextTick()

    // 键值网格中不再出现纯文本「绑定端点」，改为单端点卡片网格（16 个绑定聚合为 8 张卡片，默认展示前 6 张）
    const dlLabels = wrapper.findAll('dl dt').map((node) => node.text())
    expect(dlLabels).not.toContain('绑定端点')
    expect(wrapper.findAll('.bench-ep-card')).toHaveLength(6)
    expect(wrapper.text()).toContain('8 个端点')
    expect(wrapper.text()).toContain('可压测 8 / 16')
    expect(wrapper.text()).toContain('qwen3-5-4b-fp8-asy0·副本1')
    expect(wrapper.text()).toContain('qwen3-5-4b-fp8-asy0·副本6')
    expect(wrapper.text()).not.toContain('qwen3-5-4b-fp8-asy0·副本7')

    // 展开全部后显示全部 8 张卡片
    const expandBtn = wrapper.find('.bench-ep-link-btn')
    expect(expandBtn.text()).toContain('展开全部 8 个端点（隐藏 2 个）')
    await expandBtn.trigger('click')
    await nextTick()
    expect(wrapper.findAll('.bench-ep-card')).toHaveLength(8)
    expect(wrapper.text()).toContain('qwen3-5-4b-fp8-asy0·副本7')
    expect(wrapper.text()).toContain('qwen3-5-4b-fp8-asy0·副本8')
    expect(wrapper.find('.bench-ep-link-btn').text()).toBe('收起部分端点')

    // 通过原生分段控件切换「异常」筛选，仅展示降级的副本 8 卡片
    const abnormalRadio = wrapper.find('input[type="radio"][value="abnormal"]')
    expect(abnormalRadio.exists()).toBe(true)
    await abnormalRadio.setValue(true)
    await nextTick()
    expect(wrapper.findAll('.bench-ep-card')).toHaveLength(1)
    expect(wrapper.text()).toContain('qwen3-5-4b-fp8-asy0·副本8')
    expect(wrapper.text()).not.toContain('qwen3-5-4b-fp8-asy0·副本1')

    // 点击筛选后的副本 8 卡片：通过 useDialog 打开详情弹窗，并透传该端点的完整协议组与关联部署
    await wrapper.find('.bench-ep-card').trigger('click')
    expect(useDialog).toHaveBeenCalledTimes(1)
    const dialogOpts = vi.mocked(useDialog).mock.calls[0]![0]
    expect(dialogOpts.title).toBe('绑定端点详情')
    expect(dialogOpts.component).toBe(BenchmarkEndpointDetailModal)
    expect(dialogOpts.btn).toBe(false)
    const modalProps = dialogOpts.props as {
      group: { name: string; protocols: Array<{ protocol: string }> }
      deployment: { deployment_id: string } | null
    }
    expect(modalProps.group.name).toBe('qwen3-5-4b-fp8-asy0·副本8')
    expect(modalProps.group.protocols).toHaveLength(2)
    expect(modalProps.deployment?.deployment_id).toBe(run.model_snapshot.deployments[0]?.deployment_id)

    // 切换 run.id 后详情收起且端点展开/筛选状态自动重置
    await wrapper.setProps({ run: { ...run, id: 502 } })
    await nextTick()
    await wrapper.find('.bench-details-toggle').trigger('click')
    await nextTick()
    expect(wrapper.findAll('.bench-ep-card')).toHaveLength(6)
    expect(wrapper.text()).toContain('qwen3-5-4b-fp8-asy0·副本1')
    expect(wrapper.text()).not.toContain('qwen3-5-4b-fp8-asy0·副本7')

    wrapper.unmount()
  })

  it('BenchmarkEndpointDetailModal 完整展示基础信息、关联部署、命中请求与各协议绑定明细', () => {
    const model = makeLocalModel()
    const baseBinding = model.bindings[0]!
    const grouped = buildBoundEndpointGroups(
      [
        {
          ...baseBinding,
          endpoint_id: 91,
          name: 'qwen3-5-4b-fp8-asy0·副本1',
          protocol: 'openai',
          benchmarkable: true,
          health_status: 'healthy',
          weight: 100,
          priority: 1,
          capabilities: ['chat', 'tools'],
        },
        {
          ...baseBinding,
          endpoint_id: 92,
          name: 'qwen3-5-4b-fp8-asy0·副本1',
          protocol: 'anthropic',
          benchmarkable: false,
          binding_enabled: false,
          endpoint_enabled: true,
          health_status: 'degraded',
          weight: 50,
          priority: 2,
          capabilities: [],
        },
      ],
      model.deployments,
    )
    const wrapper = mount(BenchmarkEndpointDetailModal, {
      props: {
        group: grouped.groups[0]!,
        deployment: model.deployments[0] ?? null,
        landingMap: new Map([[91, 88]]),
      },
    })
    const text = wrapper.text()
    expect(text).toContain('qwen3-5-4b-fp8-asy0·副本1')
    expect(text).toContain('本地部署')
    expect(text).toContain('88 次')
    expect(text).toContain('协议绑定（2）')
    expect(text).toContain('#91')
    expect(text).toContain('#92')
    expect(text).toContain('OpenAI 兼容')
    expect(text).toContain('Anthropic')
    expect(text).toContain('路由绑定已停用')
    expect(text).toContain('100 / 1')
    expect(text).toContain('50 / 2')
    expect(text).toContain('chat · tools')
    wrapper.unmount()
  })
})

describe('Benchmark UI 改造：配置分组、准备态模块与图表状态覆盖', () => {
  it('配置表单按三组结构渲染，且桌面折叠与移动端视图切换状态联动正确', async () => {
    let controller!: ReturnType<typeof useController>
    const Host = defineComponent({
      setup() {
        controller = useController()
        return () => h(controller.ConfigForm)
      },
    })
    const wrapper = mount(Host)
    await flushPromises()

    expect(wrapper.text()).toContain('模型配置')
    expect(wrapper.text()).toContain('测试模式')
    expect(wrapper.text()).toContain('压力测试参数')

    // 准备态亦支持收起/展开配置面板，适配中等宽度屏幕
    expect(controller.configCollapsed.value).toBe(false)
    controller.toggleConfigCollapsed()
    expect(controller.configCollapsed.value).toBe(true)
    controller.toggleConfigCollapsed()
    expect(controller.configCollapsed.value).toBe(false)

    // 移动端视图切换：手动切换与打开报告/新建测试联动
    expect(controller.mobilePane.value).toBe('config')
    controller.setMobilePane('workspace')
    expect(controller.mobilePane.value).toBe('workspace')
    controller.createNewTest()
    expect(controller.mobilePane.value).toBe('config')

    await controller.openRun(101)
    expect(controller.mobilePane.value).toBe('workspace')

    // Agent 模式分组标题切换为「会话测试参数」
    controller.formModel.mode = 'agent'
    await nextTick()
    expect(wrapper.text()).toContain('会话测试参数')

    wrapper.unmount()
  })

  it('BenchmarkReady 呈现独立 KPI、请求预算、带文字健康态的路由端点与采集指标，并覆盖加载/错误/空态', async () => {
    // 加载态 / 失败态 / 空态
    const loadingWrapper = mount(BenchmarkReady, {
      props: {
        config: { ...DEFAULT_BENCHMARK_CONFIG, modelId: 6 },
        model: null,
        modelsLoading: true,
        modelsError: '',
      },
    })
    expect(loadingWrapper.text()).toContain('正在加载可压测模型目录')
    loadingWrapper.unmount()

    const errorWrapper = mount(BenchmarkReady, {
      props: {
        config: { ...DEFAULT_BENCHMARK_CONFIG, modelId: 6 },
        model: null,
        modelsLoading: false,
        modelsError: '网络异常',
      },
    })
    expect(errorWrapper.text()).toContain('模型目录加载失败')
    expect(errorWrapper.text()).toContain('网络异常')
    errorWrapper.unmount()

    // 完整准备态：验证独立模块、状态文字与网关折叠交互
    const localModel = makeLocalModel()
    const readyWrapper = mount(BenchmarkReady, {
      props: {
        config: { ...DEFAULT_BENCHMARK_CONFIG, modelId: 6, stream: false },
        model: localModel,
        modelsLoading: false,
        modelsError: '',
        configCollapsed: true,
      },
    })
    const text = readyWrapper.text()
    expect(text).toContain('quickstart-chat')
    expect(text).toContain('计划时长')
    expect(text).toContain('压力阶段')
    expect(text).toContain('最高并发')
    expect(text).toContain('请求预算')
    expect(text).toContain('剩余')
    expect(text).toContain('路由与端点策略')
    expect(text).toContain('健康')
    expect(text).toContain('可压测')
    expect(text).toContain('采集指标')
    expect(text).toContain('非流式不采集')

    // 展开网关策略
    const gatewayBtn = readyWrapper.find('.bench-gateway-toggle')
    expect(gatewayBtn.exists()).toBe(true)
    await gatewayBtn.trigger('click')
    expect(readyWrapper.text()).toContain('首字节 / 非流式超时')
    expect(readyWrapper.text()).toContain('60s / 120s')

    // 展开配置按钮触发 toggle-config
    await readyWrapper.find('[aria-label="展开配置面板"]').trigger('click')
    expect(readyWrapper.emitted('toggle-config')).toHaveLength(1)

    readyWrapper.unmount()
  })

  it('BenchmarkChart 支持加载态与错误态，Tooltip 包含并发目标与窗口请求数', async () => {
    const rows = [intervalToStageRow(makeInterval(0), 0), intervalToStageRow(makeInterval(1), 1)]
    const opt = buildBenchmarkChartOption({
      rows,
      series: [{ key: 'tps', label: '输出吞吐量', colorToken: 'primary' }],
      unit: 'tok/s',
      selectedIndex: 0,
      bars: false,
    }) as { tooltip: { formatter: (params: unknown) => string } }

    const html = opt.tooltip.formatter([{ dataIndex: 0 }])
    expect(html).toContain('并发 4')
    expect(html).toContain('0–30 秒')
    expect(html).toContain('30 次')

    const initMock = vi.fn()
    vi.mocked(ensureEcharts).mockResolvedValue({ init: initMock } as unknown as Awaited<
      ReturnType<typeof ensureEcharts>
    >)

    const loadingChart = mount(BenchmarkChart, {
      props: {
        rows,
        series: [{ key: 'tps', label: '输出吞吐量', colorToken: 'primary' }],
        unit: 'tok/s',
        selectedIndex: 0,
        emptyText: '暂无数据',
        loading: true,
      },
    })
    await flushPromises()
    expect(loadingChart.text()).toContain('正在加载图表数据')
    expect(initMock).not.toHaveBeenCalled()
    loadingChart.unmount()

    const errorChart = mount(BenchmarkChart, {
      props: {
        rows,
        series: [{ key: 'tps', label: '输出吞吐量', colorToken: 'primary' }],
        unit: 'tok/s',
        selectedIndex: 0,
        emptyText: '暂无数据',
        errorText: '图表数据拉取失败',
      },
    })
    await flushPromises()
    expect(errorChart.find('[role="alert"]').text()).toContain('图表数据拉取失败')
    expect(initMock).not.toHaveBeenCalled()
    errorChart.unmount()
  })

  it('预览图纵轴刻度严格四等分且大数自动紧凑，抽样阶梯按真实上一级算增量，空/加载态收起配置可恢复', async () => {
    // 小数值上限严格可被 4 整除，消除 6/5/3/2/0 不等距刻度
    expect(niceAxisCeil4(5)).toBe(8)
    expect(buildYAxisTicks(niceAxisCeil4(5))).toEqual(['8', '6', '4', '2', '0'])
    expect(niceAxisCeil4(8)).toBe(12)
    expect(buildYAxisTicks(niceAxisCeil4(8))).toEqual(['12', '9', '6', '3', '0'])

    // 大数值自动紧凑化（K / M），防止窄纵轴溢出
    expect(formatAxisTick(12000)).toBe('12K')
    expect(buildYAxisTicks(niceAxisCeil4(10000))).toEqual(['12K', '9K', '6K', '3K', '0'])
    expect(buildYAxisTicks(niceAxisCeil4(1_000_000))).toEqual(['1.2M', '900K', '600K', '300K', '0'])

    // 抽样超 10 级时（10 / +10 / 128 共 13 级），第 4 级（index=3, val=40）真实增量应为 +10，末级尾差为 +8
    expect(computeRampStageDelta(0, 10, 10, 10)).toBe(0)
    expect(computeRampStageDelta(3, 40, 10, 10)).toBe(10)
    expect(computeRampStageDelta(12, 128, 10, 10)).toBe(8)

    // 偶数阶段抽样避让倒数第二项，防止与末级峰值标签紧邻碰撞
    expect(shouldShowAxisDetail(6, 8)).toBe(false)
    expect(shouldShowAxisDetail(7, 8)).toBe(true)
    expect(shouldShowAxisDetail(8, 10)).toBe(false)
    expect(shouldShowAxisDetail(9, 10)).toBe(true)

    // 模型加载中/空态且配置面板已收起时，仍提供「展开配置」入口
    const emptyCollapsed = mount(BenchmarkReady, {
      props: {
        config: { ...DEFAULT_BENCHMARK_CONFIG, modelId: null },
        model: null,
        modelsLoading: false,
        modelsError: '',
        configCollapsed: true,
      },
    })
    const expandBtn = emptyCollapsed.find('[aria-label="展开配置面板"]')
    expect(expandBtn.exists()).toBe(true)
    await expandBtn.trigger('click')
    expect(emptyCollapsed.emitted('toggle-config')).toHaveLength(1)
    emptyCollapsed.unmount()
  })
})
