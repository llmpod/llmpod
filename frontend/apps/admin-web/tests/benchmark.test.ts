// @vitest-environment happy-dom
import { defineComponent, h, nextTick, reactive } from 'vue'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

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

vi.mock('@/views/benchmark/reportExport', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/views/benchmark/reportExport')>()
  return {
    ...actual,
    triggerReportDownload: vi.fn(() => 'quickstart-chat-ramp-benchmark-1.html'),
  }
})

vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    message: {
      success: vi.fn(),
      error: vi.fn(),
      info: vi.fn(),
      warning: vi.fn(),
    },
  }
})

import { message } from '@repo/hooks'
import { allMenus } from '@/layouts/menus'
import { routes } from '@/router/routes'
import { PUBLIC_MENUS, useAuthStore } from '@/store/auth'
import { buildReportHtml, triggerReportDownload } from '@/views/benchmark/reportExport'
import BenchmarkChart from '@/views/benchmark/components/BenchmarkChart.vue'
import { useController } from '@/views/benchmark/useController'
import {
  agentLoad,
  BENCHMARK_STORAGE_KEY,
  buildConfigPlanPreview,
  buildDetailSnapshot,
  buildPlanningSummary,
  buildResultNote,
  DEFAULT_BENCHMARK_CONFIG,
  formatDuration,
  formatHistoryRow,
  latencyPercentile,
  makeBenchmarkRows,
  meanRequestSpeed,
  MODE_TAG_MAP,
  normalizeSavedConfig,
  resetBenchmarkStore,
  stagesFor,
  summarizeRows,
  useStore,
  validateBenchmarkConfig,
  type BenchmarkConfig,
} from '@/views/benchmark/useStore'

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
  resetBenchmarkStore()
  Object.keys(mockRoute.query).forEach((key) => {
    delete mockRoute.query[key]
  })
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

  it('路由表已注册 /admin/benchmark，且 PUBLIC_MENUS 放行 benchmark', () => {
    const childRoutes = routes[0]?.children ?? []
    expect(childRoutes.some((item) => item.name === 'benchmark' && item.path === 'benchmark')).toBe(
      true,
    )
    expect(PUBLIC_MENUS.has('benchmark')).toBe(true)
    const auth = useAuthStore()
    expect(auth.hasMenu('benchmark')).toBe(true)
  })
})

describe('benchmark useStore 纯函数与数据行为', () => {
  it('validateBenchmarkConfig 覆盖三类模式的合法与非法边界', () => {
    expect(validateBenchmarkConfig(DEFAULT_BENCHMARK_CONFIG)).toBe('')
    expect(validateBenchmarkConfig({ ...DEFAULT_BENCHMARK_CONFIG, context: 0 })).toContain(
      '1–128,000',
    )
    expect(validateBenchmarkConfig({ ...DEFAULT_BENCHMARK_CONFIG, output: 20000 })).toContain(
      '1–16,000',
    )
    expect(validateBenchmarkConfig({ ...DEFAULT_BENCHMARK_CONFIG, start: 16, max: 8 })).toContain(
      '最高并发不能小于起始并发',
    )
    expect(validateBenchmarkConfig({ ...DEFAULT_BENCHMARK_CONFIG, max: 256 })).toContain('128')
    expect(validateBenchmarkConfig({ ...DEFAULT_BENCHMARK_CONFIG, stageTime: 700 })).toContain(
      '600 秒',
    )
    expect(
      validateBenchmarkConfig({ ...DEFAULT_BENCHMARK_CONFIG, mode: 'fixed', duration: 4000 }),
    ).toContain('3,600 秒')
    expect(
      validateBenchmarkConfig({
        ...DEFAULT_BENCHMARK_CONFIG,
        mode: 'agent',
        sessions: 4,
        sessionConcurrency: 6,
      }),
    ).toContain('不超过总会话数和 128')
    expect(
      validateBenchmarkConfig({
        ...DEFAULT_BENCHMARK_CONFIG,
        mode: 'agent',
        tools: true,
        toolCalls: 9,
      }),
    ).toContain('1–8')
  })

  it('normalizeSavedConfig 兼容旧模式名并拦截非法持久化数据', () => {
    expect(normalizeSavedConfig({ mode: 'basic', concurrency: 4, duration: 180 })?.mode).toBe(
      'fixed',
    )
    expect(normalizeSavedConfig({ mode: 'soak', concurrency: 4, duration: 180 })?.mode).toBe(
      'fixed',
    )
    expect(normalizeSavedConfig({ context: -10 })).toBeNull()
    expect(normalizeSavedConfig(null)).toBeNull()
  })

  it('默认阶梯测试模拟指标与汇总数值准确，非流式/单 token 边界正确置空', () => {
    const rows = makeBenchmarkRows(DEFAULT_BENCHMARK_CONFIG)
    expect(rows).toHaveLength(8)
    const summary = summarizeRows(rows)
    expect(summary.requests).toBe(289)
    expect(summary.succeeded).toBe(289)
    expect(summary.inputTokens).toBe(2897196)
    expect(summary.outputTokens).toBe(117807)
    expect(summary.ttft95).toBe(770)
    expect(summary.outputThroughput).toBeCloseTo(490.86, 1)
    expect(formatDuration(summary.seconds)).toBe('4 分钟')

    const nonStreamRows = makeBenchmarkRows({ ...DEFAULT_BENCHMARK_CONFIG, stream: false })
    expect(nonStreamRows[0]?.ttft50).toBeNull()
    expect(nonStreamRows[0]?.speed).toBeNull()

    const singleTokenRows = makeBenchmarkRows({ ...DEFAULT_BENCHMARK_CONFIG, output: 1 })
    expect(singleTokenRows[0]?.ttft95).not.toBeNull()
    expect(singleTokenRows[0]?.speed).toBeNull()
  })

  it('计划计算、分位数、速度均值、结果备注与快照输出正确', () => {
    expect(stagesFor(DEFAULT_BENCHMARK_CONFIG)).toEqual([4, 8, 12, 16, 20, 24, 28, 32])
    const agentConfig: BenchmarkConfig = {
      ...DEFAULT_BENCHMARK_CONFIG,
      mode: 'agent',
      sessions: 10,
      sessionConcurrency: 2,
      turns: 5,
      tools: true,
      toolCalls: 2,
      thinking: true,
      effort: 'high',
    }
    const load = agentLoad(agentConfig)
    expect(load.plannedRequests).toBe(150)
    expect(load.plannedTools).toBe(100)
    expect(buildPlanningSummary(agentConfig)?.stats[0]).toEqual(['计划模型请求', '150 次'])
    expect(buildConfigPlanPreview(agentConfig).agentFormula).toBe('10 会话 × 5 轮 × (2 + 1) 次')

    expect(
      latencyPercentile(
        [
          { ms: 100, count: 5 },
          { ms: 200, count: 5 },
        ],
        90,
      ),
    ).toBe(200)
    expect(
      meanRequestSpeed([{ outputTokens: 11, generationMs: 1000, count: 2 }]),
    ).toBeCloseTo(10, 4)

    const rampRows = makeBenchmarkRows(DEFAULT_BENCHMARK_CONFIG)
    const note = buildResultNote(DEFAULT_BENCHMARK_CONFIG, rampRows)
    expect(note?.[0]).toBe('最后两级变化')
    expect(note?.[1]).toContain('并发 28 → 32')

    const snapshot = buildDetailSnapshot(
      agentConfig,
      makeBenchmarkRows(agentConfig),
      makeBenchmarkRows(agentConfig)[0],
      '已完成',
      5,
    )
    expect(snapshot.some((item) => item.label === '平均思考 / 正文输出')).toBe(true)
  })

  it('useStore requestHistory(含筛选与分页)、prependHistory 与 subscribe 通知联动', async () => {
    const store = useStore()
    const initial = await store.requestHistory()
    expect(initial.total).toBe(3)
    expect(initial.data[0]?.concurrencyText).toBe('4 → 32')
    expect(initial.data[0]?.mode).toBe('ramp')
    expect(initial.data[1]?.mode).toBe('fixed')

    // 三种测试类型分别配置不同颜色的标签样式
    const modeKeys = [
      MODE_TAG_MAP.ramp.type ?? MODE_TAG_MAP.ramp.color?.textColor,
      MODE_TAG_MAP.fixed.type ?? MODE_TAG_MAP.fixed.color?.textColor,
      MODE_TAG_MAP.agent.type ?? MODE_TAG_MAP.agent.color?.textColor,
    ]
    expect(new Set(modeKeys).size).toBe(3)

    // 按测试类型与关键字过滤
    const fixedOnly = await store.requestHistory({ mode: 'fixed' })
    expect(fixedOnly.total).toBe(2)
    expect(fixedOnly.data.every((row) => row.record.config.mode === 'fixed')).toBe(true)

    const keywordOnly = await store.requestHistory({ keyword: '阶梯' })
    expect(keywordOnly.total).toBe(1)

    // 分页切片
    const paged = await store.requestHistory({ page: 2, pageSize: 2 })
    expect(paged.total).toBe(3)
    expect(paged.data).toHaveLength(1)

    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    const created = store.prependHistory({
      config: { ...DEFAULT_BENCHMARK_CONFIG, mode: 'fixed', concurrency: 6, duration: 180 },
      progress: 100,
      status: '已完成',
      time: '今天 15:00',
    })
    expect(listener).toHaveBeenCalledTimes(1)
    expect(formatHistoryRow(created).concurrencyText).toBe('6')

    const next = await store.requestHistory()
    expect(next.total).toBe(4)
    expect(next.data[0]?.id).toBe(created.id)

    unsubscribe()
    store.prependHistory({
      config: DEFAULT_BENCHMARK_CONFIG,
      progress: 50,
      status: '已停止',
      time: '今天 15:05',
    })
    expect(listener).toHaveBeenCalledTimes(1)
  })
})

describe('benchmark reportExport 报告构建', () => {
  it('生成包含汇总、模型、矢量图表、配置、口径和两张明细表的完整 HTML，并对特殊字符转义', () => {
    const html = buildReportHtml(
      {
        id: 'test-1',
        config: { ...DEFAULT_BENCHMARK_CONFIG },
        progress: 100,
        status: '已完成',
        time: '<script>alert(1)</script>',
      },
      '#1261a8',
    )
    expect(html).toContain('基准测试报告')
    expect(html).toContain('289 次')
    expect(html).toContain('时段明细 / 性能指标')
    expect(html).toContain('时段明细 / 请求用量')
    expect(html).toContain('<svg ')
    expect(html).not.toContain('<script>alert(1)</script>')
    expect(html).toContain('&lt;script&gt;alert(1)&lt;/script&gt;')
  })

  it('配置非法时抛出错误', () => {
    expect(() =>
      buildReportHtml({
        id: 'bad',
        config: { ...DEFAULT_BENCHMARK_CONFIG, context: 0 },
        progress: 100,
        status: '已完成',
        time: '今天',
      }),
    ).toThrow('1–128,000')
  })
})

describe('benchmark useController 交互编排', () => {
  it('校验失败阻止启动并弹错；合法启动折叠配置并定时推进直至自动完成入库', async () => {
    vi.useFakeTimers()
    const { wrapper, controller } = mountController()

    controller.formModel.context = 0
    controller.startOrStopTest()
    expect(controller.running.value).toBe(false)
    expect(controller.hasRun.value).toBe(false)
    expect(message.error).toHaveBeenCalledWith('上下文长度请输入 1–128,000 的整数。')

    controller.formModel.context = 10000
    controller.startOrStopTest()
    expect(controller.running.value).toBe(true)
    expect(controller.hasRun.value).toBe(true)
    expect(controller.configCollapsed.value).toBe(true)

    // 推进 20 次 × 220ms 至 100% 完成
    vi.advanceTimersByTime(220 * 20)
    await nextTick()

    expect(controller.running.value).toBe(false)
    expect(controller.status.value).toBe('已完成')
    expect(controller.progress.value).toBe(100)
    expect(controller.observedRows.value).toHaveLength(8)
    expect(controller.historyRecords.value).toHaveLength(4)
    expect(message.success).toHaveBeenCalledWith('基准测试已完成')
    expect(localStorage.getItem(BENCHMARK_STORAGE_KEY)).toContain('"context":10000')

    wrapper.unmount()
  })

  it('运行中途点击停止：标记为已停止、保留已完成时段并写入历史', async () => {
    vi.useFakeTimers()
    const { wrapper, controller } = mountController()

    controller.startOrStopTest()
    vi.advanceTimersByTime(220 * 5) // 25% -> 8 个阶段中完成 2 个
    controller.startOrStopTest()
    await nextTick()

    expect(controller.running.value).toBe(false)
    expect(controller.status.value).toBe('已停止')
    expect(controller.progress.value).toBe(25)
    expect(controller.observedRows.value).toHaveLength(2)
    expect(controller.historyRecords.value[0]?.status).toBe('已停止')
    expect(message.info).toHaveBeenCalledWith('已停止基准测试')

    wrapper.unmount()
  })

  it('查看报告、历史恢复重测、切换时段/表格视图、新建测试与高级设置折叠联动', async () => {
    const { wrapper, controller } = mountController()

    controller.formModel.mode = 'agent'
    await nextTick()
    controller.advancedOpen.value = true
    controller.formModel.mode = 'fixed'
    await nextTick()
    expect(controller.advancedOpen.value).toBe(false)

    // 查看报告: 不新增历史记录
    controller.previewExample()
    expect(controller.hasRun.value).toBe(true)
    expect(controller.configCollapsed.value).toBe(true)
    expect(controller.historyRecords.value).toHaveLength(3)

    // 切换时段与明细表视图
    controller.selectStage(2)
    expect(controller.activeStageIndex.value).toBe(2)
    controller.selectStage(999)
    expect(controller.activeStageIndex.value).toBe(2)
    controller.setTableView('requests')
    expect(controller.tableView.value).toBe('requests')

    // 展开/收起配置
    controller.toggleConfigCollapsed()
    expect(controller.configCollapsed.value).toBe(false)

    // 切历史页签并验证类型筛选、点击重测
    controller.activeTab.value = 'history'
    expect(mockReplace).toHaveBeenCalledWith({ query: { tab: 'history' } })
    controller.onHistoryModeChange('fixed')
    expect(controller.historyParam.mode).toBe('fixed')
    controller.onHistoryModeChange(null)
    expect(controller.historyParam.mode).toBe('')
    const secondRecord = controller.historyRecords.value[1]!
    controller.restoreRecord(secondRecord, true)
    expect(controller.hasRun.value).toBe(false)
    expect(controller.configCollapsed.value).toBe(false)
    expect(controller.formModel.mode).toBe('fixed')
    expect(controller.formModel.concurrency).toBe(1)
    expect(message.success).toHaveBeenCalledWith('已恢复配置')

    // 重置与新建测试
    controller.resetConfig()
    expect(controller.formModel.mode).toBe('ramp')
    controller.createNewTest()
    expect(controller.hasRun.value).toBe(false)

    wrapper.unmount()
  })

  it('下载报告成功与失败错误分支均正确提示且不崩溃', () => {
    const { wrapper, controller } = mountController()
    controller.previewExample()

    controller.downloadCurrentReport()
    expect(triggerReportDownload).toHaveBeenCalledTimes(1)
    expect(message.success).toHaveBeenCalledWith('基准测试报告已下载')
    expect(controller.downloading.value).toBe(false)

    vi.mocked(triggerReportDownload).mockImplementationOnce(() => {
      throw new Error('disk full')
    })
    controller.downloadCurrentReport()
    expect(message.error).toHaveBeenCalledWith('报告生成失败，请重试')
    expect(controller.downloading.value).toBe(false)

    wrapper.unmount()
  })
})

describe('BenchmarkChart 柱状图与折线图渲染', () => {
  it('bars=true 时渲染 8 根带青色填充类与有效高度的柱体 rect', () => {
    const rows = makeBenchmarkRows(DEFAULT_BENCHMARK_CONFIG)
    const wrapper = mount(BenchmarkChart, {
      props: {
        rows,
        series: [{ key: 'concurrency', label: '对话并发峰值', colorToken: 'teal' }],
        unit: '个',
        bars: true,
        selectedIndex: 7,
        emptyText: '等待时段结果',
      },
    })
    const bars = wrapper.findAll('svg rect.bench-fill--teal')
    expect(bars).toHaveLength(8)
    expect(bars[7]?.classes()).toContain('bench-bar--active')
    expect(bars[7]?.attributes('opacity')).toBeUndefined()
    expect(Number(bars[7]?.attributes('height'))).toBeGreaterThan(0)
    wrapper.unmount()
  })

  it('折线图渲染渐变面积与高亮空心点，无有效样本时渲染空态提示', () => {
    const rows = makeBenchmarkRows(DEFAULT_BENCHMARK_CONFIG)
    const lineWrapper = mount(BenchmarkChart, {
      props: {
        rows,
        series: [{ key: 'tps', label: '输出吞吐量', colorToken: 'primary' }],
        unit: 'tok/s',
        selectedIndex: 3,
        emptyText: '等待时段结果',
      },
    })
    expect(lineWrapper.findAll('svg path.bench-series-line')).toHaveLength(1)
    expect(lineWrapper.findAll('svg path.bench-series-area')).toHaveLength(1)
    expect(lineWrapper.findAll('svg circle.bench-point-ring')).toHaveLength(1)
    expect(lineWrapper.findAll('svg circle.bench-point-halo')).toHaveLength(1)
    lineWrapper.unmount()

    const emptyWrapper = mount(BenchmarkChart, {
      props: {
        rows: [],
        series: [{ key: 'speed', label: '平均生成速度', colorToken: 'blue' }],
        unit: 'tok/s',
        selectedIndex: 0,
        emptyText: '非流式输出不采集生成速度',
      },
    })
    expect(emptyWrapper.text()).toContain('非流式输出不采集生成速度')
    expect(emptyWrapper.find('svg[role="img"]').exists()).toBe(false)
    emptyWrapper.unmount()
  })
})
