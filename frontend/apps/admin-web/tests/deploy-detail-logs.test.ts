// @vitest-environment happy-dom
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))
vi.mock('@/api/deployment', () => ({
  listDeploymentLogs: vi.fn(),
}))
vi.mock('@/api/tail-log', () => ({
  tailContainerLog: vi.fn(),
}))
vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useDialog: vi.fn(),
    copyToClipboard: vi.fn(),
    message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  }
})
const { virtualListScrollTo } = vi.hoisted(() => ({ virtualListScrollTo: vi.fn() }))
// n-virtual-list 依赖 ResizeObserver 测量视口(happy-dom 下高度为 0 → 视口窗口恒空),
// 以全量渲染插槽的桩替代(对齐 VueFlow 桩惯例):文本断言照常,不测虚拟窗口本身
vi.mock('naive-ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('naive-ui')>()
  return {
    ...actual,
    NVirtualList: {
      name: 'NVirtualList',
      props: ['items', 'itemSize', 'itemResizable', 'keyField', 'paddingTop', 'paddingBottom'],
      methods: {
        scrollTo(options: unknown) {
          virtualListScrollTo(options)
        },
      },
      template:
        '<div><template v-for="(item, index) in items" :key="item[keyField]"><slot :item="item" :index="index" /></template></div>',
    },
  }
})
vi.mock('@/views/deploy/components/deploy-list/useStore', async (importOriginal) => {
  const actual = await importOriginal<
    typeof import('@/views/deploy/components/deploy-list/useStore')
  >()
  return actual
})

import { listDeploymentLogs, type DeployLogItem, type EngineCrashLog } from '@/api/deployment'
import { tailContainerLog } from '@/api/tail-log'
import type { DeploymentInstance } from '@/api/deployment'
import { copyToClipboard, message, useDialog } from '@repo/hooks'
import ContainerConsole from '@/views/deploy/components/deploy-list/deploy-detail/logs/ContainerConsole.vue'
import CrashLogDialog from '@/views/deploy/components/deploy-list/deploy-detail/logs/CrashLogDialog.vue'
import LogTimeline from '@/views/deploy/components/deploy-list/deploy-detail/logs/LogTimeline.vue'
import {
  buildDisplayRows,
  buildStaticDisplayRows,
  buildTimelineRows,
  containerNameFor,
  extractConsoleSelectionText,
  extractCrashLog,
  findConsoleMatchIndices,
  firstLoadPage,
  formatAbsoluteTime,
  formatRelativeTime,
  highlightAnsiHtml,
  htmlToPlainText,
  isSameSecond,
  logTagType,
  mergeConsoleLines,
  mergeLogsById,
  nodeDisplayName,
  normalizeConsoleSelection,
  resolveCrashContainerName,
  shiftConsoleSelectionPoint,
  splitLogTextToLines,
  stepTitle,
} from '@/views/deploy/components/deploy-list/deploy-detail/logs/logUtils'

function makeLog(overrides: Partial<DeployLogItem> = {}): DeployLogItem {
  return {
    id: 1,
    deployment_id: 'd1',
    node_id: 'node-01',
    task_id: null,
    step: 'pull_image',
    level: 'info',
    status: 'running',
    message: '镜像拉取中',
    extra: null,
    created_at: '2025-06-01T08:30:00Z',
    ...overrides,
  }
}

function makeInstance(overrides: Partial<DeploymentInstance> = {}): DeploymentInstance {
  return {
    instance_id: 'i0',
    deployment_id: 'd1',
    role: 'full',
    rank: 0,
    assigned_node: 'node-01',
    status: 'READY',
    container_id: 'c1',
    endpoint: null,
    last_error: null,
    started_at: null,
    ready_at: null,
    stopped_at: null,
    ...overrides,
  } as DeploymentInstance
}

function makeCrashLog(overrides: Partial<DeployLogItem> = {}): DeployLogItem {
  return makeLog({
    step: 'crash_log',
    level: 'info',
    message: '引擎崩溃现场日志（容器 llmpod-d1-i0）',
    extra: {
      container_name: 'llmpod-d1-i0',
      engine_log: {
        tail: 'line-1\nline-2\n',
        traceback: 'Traceback (most recent call last):\nValueError: boom',
        lines: 2,
        truncated: false,
      },
    },
    ...overrides,
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(copyToClipboard).mockResolvedValue(undefined)
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('logUtils 纯函数', () => {
  it('mergeLogsById:按 id 去重追加(since 含等值带回本地最后一条);无新行返回原数组', () => {
    const a = makeLog({ id: 1 })
    const b = makeLog({ id: 2, message: '第二条' })
    const merged = mergeLogsById([a], [a, b])
    expect(merged.map((item) => item.id)).toEqual([1, 2])

    // 全重复:返回原引用
    const again = mergeLogsById(merged, [a, b])
    expect(again).toBe(merged)
  })

  it('mergeLogsById:maxLogs 超限截尾保最新;未超限返回原引用;全重复超限也截', () => {
    const range = (start: number, end: number) =>
      Array.from({ length: end - start + 1 }, (_, index) => makeLog({ id: start + index }))

    // 未超限且无新行:返回原引用
    const two = range(1, 2)
    expect(mergeLogsById(two, [makeLog({ id: 2 })], 5)).toBe(two)

    // 新增后超限:截掉最旧,保留最新 maxLogs 条
    const merged = mergeLogsById(range(1, 4), [makeLog({ id: 5 })], 4)
    expect(merged.map((item) => item.id)).toEqual([2, 3, 4, 5])

    // 全重复但 existing 已超限:同样截尾
    expect(mergeLogsById(range(1, 5), [makeLog({ id: 5 })], 3).map((item) => item.id)).toEqual([
      3, 4, 5,
    ])
  })

  it('firstLoadPage:不超一页停在第 1 页;超页跳末页', () => {
    expect(firstLoadPage(500, 500)).toBe(1)
    expect(firstLoadPage(1200, 500)).toBe(3)
    expect(firstLoadPage(501, 500)).toBe(2)
  })

  it('containerNameFor:llmpod-<部署 ID 前 8 位>-<实例 ID>', () => {
    expect(containerNameFor('a1b2c3d4-9999', 'inst-xxxx')).toBe('llmpod-a1b2c3d4-inst-xxxx')
  })

  it('mergeConsoleLines:更早历史前插 + 跟随新行追加;全重复返回 null', () => {
    // 重放窗口 [x,y,a,b,c] + 跟随新行 d
    expect(mergeConsoleLines(['a', 'b', 'c'], ['x', 'y', 'a', 'b', 'c', 'd'])).toEqual([
      'x',
      'y',
      'a',
      'b',
      'c',
      'd',
    ])
    // 同窗口重连只带来新行
    expect(mergeConsoleLines(['a', 'b'], ['a', 'b', 'e'])).toEqual(['a', 'b', 'e'])
    // 全重复
    expect(mergeConsoleLines(['a'], ['a'])).toBeNull()
    // 空(existing 空)
    expect(mergeConsoleLines([], ['a', 'b'])).toEqual(['a', 'b'])
  })

  it('htmlToPlainText:剥除 ansi_up HTML 标签并反转义实体,不二次反转义 &amp;lt;', () => {
    expect(
      htmlToPlainText(
        '<span style="color:rgb(0,187,0)">INFO</span>: a &lt; b &amp;&amp; c &gt; &quot;d&quot; &#x27;e&#x27; &amp;lt;',
      ),
    ).toBe('INFO: a < b && c > "d" \'e\' &lt;')
  })

  it('findConsoleMatchIndices & highlightAnsiHtml:大小写不敏感匹配并安全高亮 ANSI HTML', () => {
    const rows = [{ text: 'INFO ready' }, { text: 'ERROR: <oom>' }, { text: 'warn error' }]
    expect(findConsoleMatchIndices(rows, 'error')).toEqual([1, 2])
    expect(findConsoleMatchIndices(rows, '  ')).toEqual([])

    const colored = '<span style="color:rgb(255,0,0)">ERROR</span>: a &lt;error&gt;'
    const highlighted = highlightAnsiHtml(colored, 'error')
    expect(highlighted).toBe(
      '<span style="color:rgb(255,0,0)"><mark class="console-search-hit">ERROR</mark></span>: a &lt;<mark class="console-search-hit">error</mark>&gt;',
    )
    // 标签内属性(color)不受关键词误伤
    expect(highlightAnsiHtml('<span style="color:red">ok</span>', 'color')).toBe(
      '<span style="color:red">ok</span>',
    )
  })

  it('normalizeConsoleSelection & extractConsoleSelectionText:正反向归一化与跨屏文本提取', () => {
    expect(normalizeConsoleSelection(null, { index: 1, offset: 0 })).toBeNull()
    expect(normalizeConsoleSelection({ index: 2, offset: 3 }, { index: 2, offset: 3 })).toBeNull()

    // 反向框选自动归一为 start <= end
    const backward = normalizeConsoleSelection({ index: 3, offset: 4 }, { index: 1, offset: 2 })
    expect(backward).toEqual({
      start: { index: 1, offset: 2 },
      end: { index: 3, offset: 4 },
    })

    const lines = [
      { text: 'line-000' },
      { text: 'line-001' },
      { text: 'line-002' },
      { text: 'line-003' },
      { text: 'line-004' },
    ]
    // 跨多行提取(首行截起点,中间行完整保留,末行截终点)
    expect(extractConsoleSelectionText(lines, backward)).toBe('ne-001\nline-002\nline')

    // 单行局部提取
    const singleLine = normalizeConsoleSelection({ index: 2, offset: 5 }, { index: 2, offset: 8 })
    expect(extractConsoleSelectionText(lines, singleLine)).toBe('002')
  })

  it('shiftConsoleSelectionPoint:历史前插与超限截头时平移下标并夹紧边界', () => {
    const lenOf = () => 10
    expect(shiftConsoleSelectionPoint({ index: 5, offset: 4 }, 10, 30, lenOf)).toEqual({
      index: 15,
      offset: 4,
    })
    // 超限截头导致原起点落到 <0 时夹紧到首行起点
    expect(shiftConsoleSelectionPoint({ index: 3, offset: 4 }, -5, 30, lenOf)).toEqual({
      index: 0,
      offset: 0,
    })
    // 越过末行时夹紧到末行末尾
    expect(shiftConsoleSelectionPoint({ index: 25, offset: 4 }, 10, 30, lenOf)).toEqual({
      index: 29,
      offset: 10,
    })
  })

  it('stepTitle:文档 §4 词表映射;start 按 extra.action 细化;未知原样', () => {
    expect(stepTitle('queued', null)).toBe('排队中')
    expect(stepTitle('head_health_check', null)).toBe('主节点健康检查')
    expect(stepTitle('worker_health_check', null)).toBe('工作节点健康检查')
    expect(stepTitle('finalize', null)).toBe('生成端点')
    expect(stepTitle('running', null)).toBe('就绪')
    expect(stepTitle('start', { action: 'start' })).toBe('启动')
    expect(stepTitle('start', { action: 'restart' })).toBe('重启')
    expect(stepTitle('start', null)).toBe('启动')
    expect(stepTitle('stop', null)).toBe('停止')
    expect(stepTitle('wait_ready', null)).toBe('等待就绪')
    expect(stepTitle('unknown-step', null)).toBe('unknown-step')
  })

  it('nodeDisplayName:hostname > ip > node_id 短 hash;编排事件(无 node)为 null', () => {
    expect(
      nodeDisplayName({
        node_id: 'node-abcdefgh',
        extra: { node_hostname: 'host-01', node_ip: '10.0.1.1' },
      }),
    ).toBe('host-01')
    expect(nodeDisplayName({ node_id: 'node-abcdefgh', extra: { node_ip: '10.0.1.1' } })).toBe(
      '10.0.1.1',
    )
    expect(nodeDisplayName({ node_id: 'node-abcdefgh', extra: null })).toBe('node-abc')
    expect(nodeDisplayName({ node_id: null, extra: null })).toBeNull()
    expect(nodeDisplayName({ node_id: null, extra: { node_hostname: 'host-01' } })).toBe(
      'host-01',
    )
  })

  it('formatRelativeTime:相对时间区间边界;未来按刚刚;非法原样', () => {
    const now = new Date('2026-08-20T12:00:00').getTime()
    // 刚刚:diff < 5s
    expect(formatRelativeTime(new Date(now - 4000).toISOString(), now)).toBe('刚刚')
    // 30 秒前
    expect(formatRelativeTime(new Date(now - 30000).toISOString(), now)).toBe('30 秒前')
    // 15 分钟前
    expect(formatRelativeTime(new Date(now - 15 * 60000).toISOString(), now)).toBe('15 分钟前')
    // 3 小时前
    expect(formatRelativeTime(new Date(now - 3 * 3600000).toISOString(), now)).toBe('3 小时前')
    // 昨天(自然日)
    expect(formatRelativeTime('2026-08-19T08:30:00', now)).toBe('昨天 08:30')
    // 更早
    expect(formatRelativeTime('2026-08-10T09:05:00', now)).toBe('08-10 09:05')
    // 未来按刚刚
    expect(formatRelativeTime(new Date(now + 10000).toISOString(), now)).toBe('刚刚')
    // 非法原样
    expect(formatRelativeTime('not-a-date', now)).toBe('not-a-date')
  })

  it('formatRelativeTime:阈值分界(秒/分/时/天)与前天自然日', () => {
    const now = new Date('2026-08-20T12:00:00').getTime()
    const at = (diff: number) => new Date(now - diff).toISOString()
    // 秒分界:diff=4999 仍「刚刚」,5000 起进入「N 秒前」
    expect(formatRelativeTime(at(4999), now)).toBe('刚刚')
    expect(formatRelativeTime(at(5000), now)).toBe('5 秒前')
    // 分分界:59999 仍 59 秒前,60000 起 1 分钟前
    expect(formatRelativeTime(at(59_999), now)).toBe('59 秒前')
    expect(formatRelativeTime(at(60_000), now)).toBe('1 分钟前')
    // 时分界:3599999 仍 59 分钟前,3600000 起 1 小时前
    expect(formatRelativeTime(at(3_599_999), now)).toBe('59 分钟前')
    expect(formatRelativeTime(at(3_600_000), now)).toBe('1 小时前')
    // 天分界:86399999 仍 23 小时前;86400000 整 24h 进入「昨天/更早」分支(不再出现 N 小时前)
    expect(formatRelativeTime(at(86_399_999), now)).toBe('23 小时前')
    expect(formatRelativeTime(at(86_400_000), now)).not.toBe('24 小时前')
    // 24-48h 但属前天自然日:应走「更早」分支返回 MM-DD HH:mm,而非「昨天」
    expect(formatRelativeTime('2026-08-18T23:00:00', now)).toBe('08-18 23:00')
  })

  it('formatAbsoluteTime:YYYY-MM-DD HH:mm:ss;非法原样', () => {
    expect(formatAbsoluteTime('2026-08-20T12:34:56')).toMatch(
      /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/,
    )
    // 精确值:月/日补零(本地 getter 拼期望,参照 formatAbsoluteTime)
    const d = new Date('2026-01-05T03:04:05')
    const pad = (n: number) => String(n).padStart(2, '0')
    const expectText = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
    expect(formatAbsoluteTime('2026-01-05T03:04:05')).toBe(expectText)
    expect(formatAbsoluteTime('not-a-date')).toBe('not-a-date')
  })

  it('isSameSecond:同秒 true、跨秒 false、非法 false', () => {
    expect(isSameSecond('2026-08-20T12:00:00.100Z', '2026-08-20T12:00:00.900Z')).toBe(true)
    expect(isSameSecond('2026-08-20T12:00:00Z', '2026-08-20T12:00:01Z')).toBe(false)
    expect(isSameSecond('not-a-date', '2026-08-20T12:00:00Z')).toBe(false)
    expect(isSameSecond('2026-08-20T12:00:00Z', 'not-a-date')).toBe(false)
  })

  it('buildTimelineRows:相邻 >10 分钟插分组;空数组/单条不插', () => {
    // 相邻 9 分钟不插 group
    const close = buildTimelineRows([
      makeLog({ id: 1, created_at: '2026-08-20T12:00:00Z' }),
      makeLog({ id: 2, created_at: '2026-08-20T12:09:00Z' }),
    ])
    expect(close).toHaveLength(2)
    expect(close.every((row) => row.kind === 'log')).toBe(true)

    // 恰好 10 分钟(等值)不插 group:严格大于才分组
    const exact = buildTimelineRows([
      makeLog({ id: 1, created_at: '2026-08-20T12:00:00Z' }),
      makeLog({ id: 2, created_at: '2026-08-20T12:10:00Z' }),
    ])
    expect(exact).toHaveLength(2)
    expect(exact.every((row) => row.kind === 'log')).toBe(true)

    // 11 分钟插入 group 且 gapText === '11 分钟后'
    const gapped = buildTimelineRows([
      makeLog({ id: 1, created_at: '2026-08-20T12:00:00Z' }),
      makeLog({ id: 2, created_at: '2026-08-20T12:11:00Z' }),
    ])
    expect(gapped).toHaveLength(3)
    const groupRow = gapped[1]
    expect(groupRow?.kind).toBe('group')
    if (groupRow?.kind === 'group') {
      expect(groupRow.gapText).toBe('11 分钟后')
    }

    // 同秒爆发 8 条 + 20 分钟后 1 条只插一条 group
    const burst = [
      ...Array.from({ length: 8 }, (_, index) =>
        makeLog({ id: index + 1, created_at: '2026-08-20T12:00:00Z' }),
      ),
      makeLog({ id: 9, created_at: '2026-08-20T12:20:00Z' }),
    ]
    expect(buildTimelineRows(burst).filter((row) => row.kind === 'group')).toHaveLength(1)

    // 空数组/单条不插
    expect(buildTimelineRows([])).toHaveLength(0)
    expect(buildTimelineRows([makeLog()])).toHaveLength(1)
  })

  it('buildTimelineRows:跨天 group 的 label 为 MM-DD HH:mm', () => {
    const rows = buildTimelineRows([
      makeLog({ id: 1, created_at: '2026-08-20T23:00:00' }),
      makeLog({ id: 2, created_at: '2026-08-21T00:00:00' }),
    ])
    expect(rows).toHaveLength(3)
    const group = rows[1]
    expect(group?.kind).toBe('group')
    if (group?.kind === 'group') {
      expect(group.label).toBe('08-21 00:00')
    }
  })

  it('buildTimelineRows:gapText 整小时不带分钟/非整小时带分钟', () => {
    // <24h 整小时
    const whole = buildTimelineRows([
      makeLog({ id: 1, created_at: '2026-08-20T12:00:00' }),
      makeLog({ id: 2, created_at: '2026-08-20T14:00:00' }),
    ])
    const wholeGroup = whole[1]
    expect(wholeGroup?.kind).toBe('group')
    if (wholeGroup?.kind === 'group') {
      expect(wholeGroup.gapText).toBe('2 小时后')
    }

    // <24h 非整小时
    const partial = buildTimelineRows([
      makeLog({ id: 1, created_at: '2026-08-20T12:00:00' }),
      makeLog({ id: 2, created_at: '2026-08-20T14:15:00' }),
    ])
    const partialGroup = partial[1]
    expect(partialGroup?.kind).toBe('group')
    if (partialGroup?.kind === 'group') {
      expect(partialGroup.gapText).toBe('2 小时 15 分钟后')
    }
  })

  it('buildDisplayRows:同秒折叠 ·、group 行保留、行内文本全部预计算', () => {
    const now = new Date('2026-08-20T12:30:00').getTime()
    const at = (diff: number) => new Date(now - diff).toISOString()
    const firstIso = at(1_230_000)
    const rows = buildDisplayRows(
      [
        makeLog({
          id: 1,
          created_at: firstIso,
          step: 'pull_image',
          extra: { node_hostname: 'host-01' },
        }),
        // 与前一条同秒(仅晚 10ms),时间列折叠
        makeLog({ id: 2, created_at: at(1_229_990), message: '同秒' }),
        // 与前一条恰隔 20 分钟,插分组行
        makeLog({ id: 3, created_at: at(29_990) }),
      ],
      now,
    )
    expect(rows).toHaveLength(4)

    // 第一条 log:相对时间预计算 + 绝对时间 title + tag/节点文本
    const first = rows[0]
    expect(first?.kind).toBe('log')
    if (first?.kind === 'log') {
      expect(first.key).toBe(1)
      expect(first.timeText).toBe('20 分钟前')
      expect(first.timeTitle).toBe(formatAbsoluteTime(firstIso))
      expect(first.tagText).toBe(stepTitle('pull_image', first.item.extra))
      expect(first.nodeText).toBe('host-01')
    }

    // 同秒第二条折叠为 ·
    expect(rows[1]?.kind === 'log' && rows[1].timeText).toBe('·')

    // 分组行
    const group = rows[2]
    expect(group?.kind).toBe('group')
    if (group?.kind === 'group') {
      expect(group.key).toContain('group')
      expect(group.gapText).toBe('20 分钟后')
    }

    // 分组后的新 log:与前一条 log 不同秒,不折叠
    expect(rows[3]?.kind === 'log' && rows[3].timeText).not.toBe('·')
  })

  it('stepTitle:crash_log 映射为崩溃日志', () => {
    expect(stepTitle('crash_log', null)).toBe('崩溃日志')
  })

  it('logTagType:crash_log 强制 warning;其余按级别映射,未知默认 default', () => {
    expect(logTagType('crash_log', 'info')).toBe('warning')
    expect(logTagType('crash_log', 'error')).toBe('warning')
    expect(logTagType('pull_image', 'debug')).toBe('default')
    expect(logTagType('pull_image', 'info')).toBe('info')
    expect(logTagType('pull_image', 'warn')).toBe('warning')
    expect(logTagType('pull_image', 'error')).toBe('error')
    expect(logTagType('pull_image', 'unknown')).toBe('default')
  })

  it('extractCrashLog:仅 crash_log 且 engine_log 有效时返回规范化结果', () => {
    expect(
      extractCrashLog({
        step: 'crash_log',
        extra: {
          engine_log: {
            tail: 'line-1\nline-2',
            traceback: 'Traceback...',
            lines: 2,
            truncated: true,
          },
        },
      }),
    ).toEqual({
      tail: 'line-1\nline-2',
      traceback: 'Traceback...',
      lines: 2,
      truncated: true,
    })

    // 仅 tail(非法 lines 归一为 null,traceback 缺省为 null)
    expect(
      extractCrashLog({
        step: 'crash_log',
        extra: { engine_log: { tail: 'only tail', traceback: null, lines: 'bad' } },
      }),
    ).toEqual({ tail: 'only tail', traceback: null, lines: null, truncated: false })

    // 仅 traceback
    expect(
      extractCrashLog({
        step: 'crash_log',
        extra: { engine_log: { tail: '', traceback: 'stack here', lines: Number.NaN } },
      }),
    ).toEqual({ tail: '', traceback: 'stack here', lines: null, truncated: false })

    // 空内容(正文与堆栈全空白)-> null
    expect(
      extractCrashLog({
        step: 'crash_log',
        extra: { engine_log: { tail: '  \n ', traceback: '   ' } },
      }),
    ).toBeNull()
    // 非 crash_log / extra 无效 / engine_log 非对象 -> null
    expect(
      extractCrashLog({ step: 'pull_image', extra: { engine_log: { tail: 'x' } } }),
    ).toBeNull()
    expect(extractCrashLog({ step: 'crash_log', extra: null })).toBeNull()
    expect(extractCrashLog({ step: 'crash_log', extra: { engine_log: null } })).toBeNull()
    expect(extractCrashLog({ step: 'crash_log', extra: { engine_log: 'raw' } })).toBeNull()
  })

  it('resolveCrashContainerName:container_name > instance_id 拼接 > message 正则 > —', () => {
    expect(
      resolveCrashContainerName({
        deployment_id: 'd1b2c3d4',
        message: '容器 llmpod-from-message',
        extra: { container_name: 'explicit-container' },
      }),
    ).toBe('explicit-container')
    expect(
      resolveCrashContainerName({
        deployment_id: 'd1b2c3d4',
        message: '引擎崩溃现场日志（容器 llmpod-xxx）',
        extra: { instance_id: 'i0' },
      }),
    ).toBe(containerNameFor('d1b2c3d4', 'i0'))
    expect(
      resolveCrashContainerName({
        deployment_id: 'd1b2c3d4',
        message: '引擎崩溃现场日志（容器 llmpod-xxx）',
        extra: null,
      }),
    ).toBe('llmpod-xxx')
    expect(
      resolveCrashContainerName({
        deployment_id: 'd1b2c3d4',
        message: '容器 llmpod-ascii) 后续',
        extra: {},
      }),
    ).toBe('llmpod-ascii')
    expect(
      resolveCrashContainerName({ deployment_id: 'd1', message: '未识别目标', extra: {} }),
    ).toBe('—')
    expect(
      resolveCrashContainerName({ deployment_id: 'd1', message: null, extra: null }),
    ).toBe('—')
  })

  it('splitLogTextToLines:空串/换行归一化/去末尾空行/保留缩进与中间空行', () => {
    expect(splitLogTextToLines('')).toEqual([])
    expect(splitLogTextToLines('a\nb\n')).toEqual(['a', 'b'])
    expect(splitLogTextToLines('a\r\nb\rc')).toEqual(['a', 'b', 'c'])
    expect(splitLogTextToLines('a\n\nb\n')).toEqual(['a', '', 'b'])
    expect(splitLogTextToLines('  indented\n    more')).toEqual(['  indented', '    more'])
    expect(splitLogTextToLines('\n')).toEqual([''])
  })

  it('buildStaticDisplayRows:预计算 crash_log 的 tagType 与 crashLog', () => {
    const rows = buildStaticDisplayRows([
      makeCrashLog({ id: 1 }),
      makeLog({ id: 2, step: 'pull_image', level: 'warn' }),
    ])
    const crashRow = rows[0]
    expect(crashRow?.kind).toBe('log')
    if (crashRow?.kind === 'log') {
      expect(crashRow.tagText).toBe('崩溃日志')
      expect(crashRow.tagType).toBe('warning')
      expect(crashRow.crashLog?.tail).toContain('line-1')
    }
    const normalRow = rows[1]
    expect(normalRow?.kind).toBe('log')
    if (normalRow?.kind === 'log') {
      expect(normalRow.tagType).toBe('warning')
      expect(normalRow.crashLog).toBeNull()
    }
  })
})

describe('LogTimeline 时间线', () => {
  function mockPage(items: DeployLogItem[], total = items.length, totalPages = 1) {
    return { items, total, page: 1, page_size: 500, total_pages: totalPages }
  }

  it('首屏 page=1 探 total;超一页跳末页拿最新一段', async () => {
    const probe = mockPage([], 1200, 3)
    const lastPage = mockPage(
      [makeLog({ id: 1198 }), makeLog({ id: 1199 }), makeLog({ id: 1200 })],
      1200,
      3,
    )
    vi.mocked(listDeploymentLogs)
      .mockResolvedValueOnce(probe)
      .mockResolvedValueOnce(lastPage)
    const wrapper = mount(LogTimeline, {
      props: { deploymentId: 'd1', status: 'stopped' },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(document.body.textContent).toContain('镜像拉取中'))
    expect(listDeploymentLogs).toHaveBeenCalledTimes(2)
    expect(vi.mocked(listDeploymentLogs).mock.calls[0]![1]).toMatchObject({ page: 1, page_size: 500 })
    expect(vi.mocked(listDeploymentLogs).mock.calls[1]![1]).toMatchObject({ page: 3, page_size: 500 })
    wrapper.unmount()
  })

  it('creating 状态 5s 增量:since=本地最后一条 created_at;终态不轮询', async () => {
    vi.useFakeTimers()
    try {
      vi.mocked(listDeploymentLogs).mockResolvedValue(
        mockPage([makeLog({ id: 1, created_at: '2025-06-01T08:30:00Z' })]),
      )
      const wrapper = mount(LogTimeline, {
        props: { deploymentId: 'd1', status: 'creating' },
        attachTo: document.body,
      })
      await vi.advanceTimersByTimeAsync(0)
      expect(listDeploymentLogs).toHaveBeenCalledTimes(1)

      // creating:5s 后增量,带 since
      await vi.advanceTimersByTimeAsync(5000)
      expect(listDeploymentLogs).toHaveBeenCalledTimes(2)
      expect(vi.mocked(listDeploymentLogs).mock.calls[1]![1]).toMatchObject({
        since: '2025-06-01T08:30:00Z',
        page_size: 500,
      })

      // 终态:轮询停止
      await wrapper.setProps({ status: 'stopped' })
      await vi.advanceTimersByTimeAsync(20000)
      expect(listDeploymentLogs).toHaveBeenCalledTimes(2)
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('nodeId 入口(物理节点卡片):首屏与增量均带 node_id 过滤', async () => {
    vi.useFakeTimers()
    try {
      vi.mocked(listDeploymentLogs).mockResolvedValue(
        mockPage([makeLog({ id: 1, created_at: '2025-06-01T08:30:00Z' })]),
      )
      const wrapper = mount(LogTimeline, {
        props: { deploymentId: 'd1', status: 'creating', nodeId: 'node-01' },
        attachTo: document.body,
      })
      await vi.advanceTimersByTimeAsync(0)
      expect(vi.mocked(listDeploymentLogs).mock.calls[0]![1]).toMatchObject({
        node_id: 'node-01',
      })
      await vi.advanceTimersByTimeAsync(5000)
      expect(vi.mocked(listDeploymentLogs).mock.calls[1]![1]).toMatchObject({
        node_id: 'node-01',
        since: '2025-06-01T08:30:00Z',
      })
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('时间列:同秒合并为 ·;跨 10 分钟插入分组行;悬浮 title 给完整时间', async () => {
    vi.mocked(listDeploymentLogs).mockResolvedValue(
      mockPage([
        makeLog({ id: 1, created_at: '2026-08-20T10:00:01.100Z', message: '第一条' }),
        makeLog({ id: 2, created_at: '2026-08-20T10:00:01.900Z', message: '同秒第二条' }),
        makeLog({ id: 3, created_at: '2026-08-20T10:20:05.000Z', message: '二十分钟后' }),
      ]),
    )
    const wrapper = mount(LogTimeline, {
      props: { deploymentId: 'd1', status: 'stopped' },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(document.body.textContent).toContain('二十分钟后'))

    // 分组行:含间隔文案
    expect(document.body.textContent).toContain('20 分钟后')

    // 时间列:第一行是相对时间文本,第二行同秒合并
    const timeSpans = [...document.body.querySelectorAll('span[title]')].filter((el) =>
      /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test((el as HTMLElement).title ?? ''),
    )
    const texts = timeSpans.map((el) => (el.textContent ?? '').trim())
    expect(timeSpans).toHaveLength(3)
    expect(texts[0]).not.toBe('·')
    expect(texts[1]).toBe('·')
    expect(texts[2]).not.toBe('·')

    wrapper.unmount()
  })
})

describe('LogTimeline 崩溃日志', () => {
  function mockPage(items: DeployLogItem[]) {
    return { items, total: items.length, page: 1, page_size: 500, total_pages: 1 }
  }

  it('crash_log 显示中文标签「崩溃日志」与 warning 配色', async () => {
    vi.mocked(listDeploymentLogs).mockResolvedValue(
      mockPage([makeCrashLog({ id: 1, created_at: '2025-06-01T08:30:00Z' })]),
    )
    const wrapper = mount(LogTimeline, {
      props: { deploymentId: 'd1', status: 'stopped' },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(document.body.textContent).toContain('崩溃日志'))
    const tag = [...document.body.querySelectorAll('.n-tag')].find(
      (el) => el.textContent?.trim() === '崩溃日志',
    )
    expect(tag).toBeTruthy()
    // Naive UI Tag 的 type 通过内联 CSS 变量着色(非 class),断言组件 type 与配色变量
    const tagComponent = wrapper.findAllComponents({ name: 'Tag' })[0]!
    expect(tagComponent.props('type')).toBe('warning')
    expect(tagComponent.element.getAttribute('style')).toContain('--n-color')
    wrapper.unmount()
  })

  it('有效 engine_log 显示「查看日志」;点击经 useDialog 打开 CrashLogDialog 并支持全屏切换', async () => {
    const setProps = vi.fn()
    vi.mocked(useDialog).mockReturnValue({ close: vi.fn(), confirm: vi.fn(), setProps })
    const crashLogItem = makeCrashLog({ id: 1, created_at: '2025-06-01T08:30:00Z' })
    vi.mocked(listDeploymentLogs).mockResolvedValue(mockPage([crashLogItem]))
    const wrapper = mount(LogTimeline, {
      props: { deploymentId: 'd1', status: 'stopped' },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(document.body.textContent).toContain('查看日志'))
    const viewBtn = [...document.body.querySelectorAll('button')].find((btn) =>
      btn.textContent?.includes('查看日志'),
    )
    expect(viewBtn).toBeTruthy()
    viewBtn!.click()
    await vi.waitFor(() => expect(useDialog).toHaveBeenCalledTimes(1))

    const options = vi.mocked(useDialog).mock.calls[0]![0]
    expect(options.title).toBe('引擎崩溃日志')
    expect(options.component).toBe(CrashLogDialog)
    expect(options.btn).toBe(false)
    expect(options.props).toMatchObject({
      logItem: crashLogItem,
      fullscreen: false,
    })
    expect(options.props?.engineLog).toEqual(extractCrashLog(crashLogItem))
    expect(options.dialogProps).toMatchObject({
      style: { width: '92rem', maxWidth: 'calc(100vw - 3.2rem)' },
      draggable: true,
      class: 'crash-log-dialog',
    })

    // 触发全屏切换:reactive dialogProps 更新 + setProps 同步 fullscreen
    const onToggleFullscreen = options.props?.onToggleFullscreen as () => void
    onToggleFullscreen()
    await nextTick()
    expect(options.dialogProps).toMatchObject({
      draggable: false,
      class: 'crash-log-dialog crash-log-dialog--fullscreen',
    })
    expect(options.dialogProps?.style).toMatchObject({
      width: '100vw',
      maxWidth: '100vw',
      height: '100vh',
      maxHeight: '100vh',
      top: '0',
      left: '0',
      margin: '0',
      borderRadius: '0',
    })
    expect(setProps).toHaveBeenCalledWith({ fullscreen: true })

    // 再次切换退出全屏
    onToggleFullscreen()
    await nextTick()
    expect(options.dialogProps).toMatchObject({
      draggable: true,
      class: 'crash-log-dialog',
    })
    expect(options.dialogProps?.style).toMatchObject({
      width: '92rem',
      maxWidth: 'calc(100vw - 3.2rem)',
    })
    expect(setProps).toHaveBeenLastCalledWith({ fullscreen: false })
    wrapper.unmount()
  })

  it('无效/空 engine_log 不显示「查看日志」', async () => {
    const emptyLog = makeCrashLog({
      id: 1,
      extra: { container_name: 'c1', engine_log: { tail: '   ', traceback: '  ' } },
    })
    const noExtraLog = makeCrashLog({ id: 2, extra: null })
    vi.mocked(listDeploymentLogs).mockResolvedValue(mockPage([emptyLog, noExtraLog]))
    const wrapper = mount(LogTimeline, {
      props: { deploymentId: 'd1', status: 'stopped' },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(document.body.textContent).toContain('崩溃日志'))
    expect(document.body.textContent).not.toContain('查看日志')
    wrapper.unmount()
  })
})

describe('CrashLogDialog 崩溃日志详情', () => {
  function mountCrashDialog(
    overrides: {
      logItem?: Partial<DeployLogItem>
      engineLog?: Partial<EngineCrashLog>
      fullscreen?: boolean
      onToggleFullscreen?: () => void
    } = {},
  ) {
    const logItem = makeCrashLog(overrides.logItem)
    const engineLog: EngineCrashLog = {
      tail: 'INFO boot\nERROR cuda oom\nINFO recovered\n',
      traceback: null,
      lines: 3,
      truncated: false,
      ...overrides.engineLog,
    }
    return mount(CrashLogDialog, {
      props: {
        logItem,
        engineLog,
        fullscreen: overrides.fullscreen ?? false,
        onToggleFullscreen: overrides.onToggleFullscreen,
      },
      attachTo: document.body,
    })
  }

  it('元信息展示容器名/采集时间/有效行数;lines 为空时不展示有效行数', async () => {
    const wrapper = mountCrashDialog({
      logItem: {
        created_at: '2026-01-05T03:04:05',
        extra: { container_name: 'llmpod-abc:i/1', engine_log: {} },
      },
      engineLog: { lines: 12 },
    })
    await nextTick()
    const text = document.body.textContent ?? ''
    expect(text).toContain('容器名称')
    expect(text).toContain('llmpod-abc:i/1')
    expect(text).toContain('采集时间')
    expect(text).toContain(formatAbsoluteTime('2026-01-05T03:04:05'))
    expect(text).toContain('有效行数')
    expect(text).toContain('12 行')
    wrapper.unmount()

    const noLines = mountCrashDialog({ engineLog: { lines: null } })
    await nextTick()
    expect(document.body.textContent).not.toContain('有效行数')
    noLines.unmount()
  })

  it('默认选中日志正文并在挂载后滚动到底部,保留前导缩进', async () => {
    const wrapper = mountCrashDialog({
      engineLog: {
        tail: '  INFO line-1\n    INFO line-2\n',
        traceback: 'Traceback: boom',
      },
    })
    await vi.waitFor(() =>
      expect(virtualListScrollTo).toHaveBeenCalledWith({ position: 'bottom', behavior: 'auto' }),
    )
    const row = wrapper.find('[data-crash-line="0"]')
    expect(row.text()).toContain('INFO line-1')
    expect(row.element.innerHTML).toContain('  INFO line-1')
    expect(row.classes()).toContain('whitespace-pre-wrap')
    const tailBtn = wrapper.findAll('button').find((btn) => btn.text().includes('日志正文'))!
    expect(tailBtn.classes()).toContain('crash-log-tab--active')
    wrapper.unmount()
  })

  it('traceback 存在时可切换到异常堆栈并滚到顶部;为空时隐藏该 Tab', async () => {
    const wrapper = mountCrashDialog({
      engineLog: {
        tail: 'INFO tail line\n',
        traceback: 'Traceback (most recent call last):\nValueError: boom',
      },
    })
    await vi.waitFor(() =>
      expect(virtualListScrollTo).toHaveBeenCalledWith({ position: 'bottom', behavior: 'auto' }),
    )
    const tbBtn = wrapper.findAll('button').find((btn) => btn.text().includes('异常堆栈'))!
    expect(tbBtn).toBeTruthy()
    virtualListScrollTo.mockClear()
    await tbBtn.trigger('click')
    await vi.waitFor(() =>
      expect(virtualListScrollTo).toHaveBeenCalledWith({ position: 'top', behavior: 'auto' }),
    )
    expect(wrapper.text()).toContain('ValueError: boom')
    expect(wrapper.text()).not.toContain('INFO tail line')
    wrapper.unmount()

    // traceback 为空或纯空白时隐藏 Tab
    const noTb = mountCrashDialog({ engineLog: { traceback: '   ' } })
    await nextTick()
    expect(noTb.findAll('button').some((btn) => btn.text().includes('异常堆栈'))).toBe(false)
    noTb.unmount()
  })

  it('tail 为空而 traceback 非空时默认选中异常堆栈', async () => {
    const wrapper = mountCrashDialog({
      engineLog: { tail: '', traceback: 'Traceback: only stack' },
    })
    await nextTick()
    expect(wrapper.find('[data-crash-line="0"]').text()).toContain('Traceback: only stack')
    // 仅 traceback 有效时隐藏「日志正文」Tab,不展示空白 Tab
    expect(wrapper.findAll('button').some((btn) => btn.text().includes('日志正文'))).toBe(false)
    wrapper.unmount()
  })

  it('无日志内容时复制/下载按钮禁用', async () => {
    const wrapper = mountCrashDialog({ engineLog: { tail: '', traceback: '' } })
    await nextTick()
    const copyBtn = wrapper.findAll('button').find((btn) => btn.text().includes('复制'))!
    const downloadBtn = wrapper.findAll('button').find((btn) => btn.text().includes('下载'))!
    expect((copyBtn.element as HTMLButtonElement).disabled).toBe(true)
    expect((downloadBtn.element as HTMLButtonElement).disabled).toBe(true)
    wrapper.unmount()
  })

  it('切换 Tab 时存在搜索命中则定位第一处命中', async () => {
    const wrapper = mountCrashDialog({
      engineLog: {
        tail: 'INFO boom\nERROR boom\n',
        traceback: 'ValueError: other\nTraceback: boom',
      },
    })
    await nextTick()
    const searchInput = wrapper.find<HTMLInputElement>('.console-search-input')
    await searchInput.setValue('boom')
    await vi.waitFor(() => expect(wrapper.text()).toContain('1 / 2'))
    virtualListScrollTo.mockClear()
    const tbBtn = wrapper.findAll('button').find((btn) => btn.text().includes('异常堆栈'))!
    await tbBtn.trigger('click')
    await vi.waitFor(() => expect(virtualListScrollTo).toHaveBeenCalledWith({ index: 1 }))
    wrapper.unmount()
  })

  it('关键词搜索高亮、命中计数与仅看匹配;无命中展示空态', async () => {
    const wrapper = mountCrashDialog({
      engineLog: {
        tail: 'INFO booting\nERROR cuda oom\nerror retry failed\n',
        traceback: null,
      },
    })
    await nextTick()
    const searchInput = wrapper.find<HTMLInputElement>('.console-search-input')
    await searchInput.setValue('error')
    await vi.waitFor(() => expect(wrapper.text()).toContain('1 / 2'))
    expect(wrapper.findAll('mark.console-search-hit')).toHaveLength(2)

    // 下一处匹配
    const nextBtn = wrapper.find('button[aria-label="下一处匹配"]')
    await nextBtn.trigger('click')
    expect(wrapper.text()).toContain('2 / 2')

    // 仅看匹配只保留命中行
    const onlyBtn = wrapper.findAll('button').find((btn) => btn.text().includes('仅看匹配'))!
    await onlyBtn.trigger('click')
    await nextTick()
    expect(wrapper.findAll('[data-crash-line]')).toHaveLength(2)
    expect(wrapper.text()).not.toContain('INFO booting')

    // 无命中关键词 -> 仅看匹配空态
    await searchInput.setValue('no-such-token')
    await vi.waitFor(() => expect(wrapper.text()).toContain('0 / 0'))
    await vi.waitFor(() =>
      expect(wrapper.text()).toContain('未找到包含「no-such-token」的日志'),
    )
    wrapper.unmount()
  })

  it('兼容 ANSI 转义:纯文本用于搜索,高亮不破坏着色', async () => {
    const wrapper = mountCrashDialog({
      engineLog: { tail: '\u001b[31mERROR\u001b[0m cuda oom\n', traceback: null },
    })
    await nextTick()
    expect(wrapper.find('[data-crash-line="0"]').text()).toContain('ERROR cuda oom')
    const searchInput = wrapper.find<HTMLInputElement>('.console-search-input')
    await searchInput.setValue('error')
    await vi.waitFor(() => expect(wrapper.text()).toContain('1 / 1'))
    expect(wrapper.findAll('mark.console-search-hit')).toHaveLength(1)
    wrapper.unmount()
  })

  it('自动换行默认开启,切换为不换行使用 whitespace-pre', async () => {
    const wrapper = mountCrashDialog({
      engineLog: { tail: '    indented line\n', traceback: null },
    })
    await nextTick()
    expect(wrapper.find('[data-crash-line="0"]').classes()).toContain('whitespace-pre-wrap')
    const wrapBtn = wrapper.findAll('button').find((btn) => btn.text().includes('自动换行'))!
    await wrapBtn.trigger('click')
    expect(wrapper.text()).toContain('不换行')
    expect(wrapper.find('[data-crash-line="0"]').classes()).toContain('whitespace-pre')
    wrapper.unmount()
  })

  it('复制当前激活 Tab 纯文本,成功切换「已复制」1.5s 后复位;失败提示手动复制', async () => {
    vi.useFakeTimers()
    try {
      const wrapper = mountCrashDialog({
        engineLog: { tail: 'line-1\nline-2\n', traceback: null },
      })
      await nextTick()
      const findCopyBtn = () =>
        wrapper
          .findAll('button')
          .find((btn) => btn.text().includes('复制') || btn.text().includes('已复制'))!
      await findCopyBtn().trigger('click')
      await vi.advanceTimersByTimeAsync(0)
      expect(copyToClipboard).toHaveBeenCalledWith('line-1\nline-2')
      expect(findCopyBtn().text()).toContain('已复制')

      await vi.advanceTimersByTimeAsync(1500)
      expect(findCopyBtn().text()).not.toContain('已复制')

      vi.mocked(copyToClipboard).mockRejectedValueOnce(new Error('denied'))
      await findCopyBtn().trigger('click')
      await vi.advanceTimersByTimeAsync(0)
      expect(message.error).toHaveBeenCalledWith('复制失败，请手动复制')
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('下载当前激活 Tab 为 .log 文件(文件名净化非法字符;堆栈 Tab 用 traceback)', async () => {
    const createObjectURL = vi.fn(() => 'blob:mock')
    const revokeObjectURL = vi.fn()
    const originalCreate = URL.createObjectURL
    const originalRevoke = URL.revokeObjectURL
    Object.defineProperty(URL, 'createObjectURL', {
      value: createObjectURL,
      configurable: true,
      writable: true,
    })
    Object.defineProperty(URL, 'revokeObjectURL', {
      value: revokeObjectURL,
      configurable: true,
      writable: true,
    })
    let downloadName = ''
    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function (this: HTMLAnchorElement) {
        downloadName = this.download
      })
    try {
      const wrapper = mountCrashDialog({
        logItem: { extra: { container_name: 'llmpod:a/b', engine_log: {} } },
        engineLog: { tail: 'tail-content', traceback: 'traceback-content' },
      })
      await nextTick()
      const findDownloadBtn = () =>
        wrapper.findAll('button').find((btn) => btn.text().includes('下载'))!
      await findDownloadBtn().trigger('click')
      expect(createObjectURL).toHaveBeenCalledTimes(1)
      expect(downloadName).toBe('llmpod-a-b-crash.log')
      const blob = createObjectURL.mock.calls[0]![0] as Blob
      await expect(blob.text()).resolves.toBe('tail-content')
      expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock')

      // 切到异常堆栈后下载 -> traceback 文件名与内容
      const tbBtn = wrapper.findAll('button').find((btn) => btn.text().includes('异常堆栈'))!
      await tbBtn.trigger('click')
      await nextTick()
      await findDownloadBtn().trigger('click')
      expect(downloadName).toBe('llmpod-a-b-traceback.log')
      const traceBlob = createObjectURL.mock.calls[1]![0] as Blob
      await expect(traceBlob.text()).resolves.toBe('traceback-content')
      wrapper.unmount()
    } finally {
      clickSpy.mockRestore()
      Object.defineProperty(URL, 'createObjectURL', {
        value: originalCreate,
        configurable: true,
        writable: true,
      })
      Object.defineProperty(URL, 'revokeObjectURL', {
        value: originalRevoke,
        configurable: true,
        writable: true,
      })
    }
  })

  it('全屏切换:触发回调,fullscreen 态按钮文案与布局类切换', async () => {
    const onToggleFullscreen = vi.fn()
    const wrapper = mountCrashDialog({
      engineLog: { tail: 'line-1\n', traceback: null },
      onToggleFullscreen,
    })
    await nextTick()
    const findFullBtn = () =>
      wrapper
        .findAll('button')
        .find((btn) => btn.text().includes('全屏') || btn.text().includes('退出全屏'))!
    expect(findFullBtn().text()).toContain('全屏')
    await findFullBtn().trigger('click')
    expect(onToggleFullscreen).toHaveBeenCalledTimes(1)

    await wrapper.setProps({ fullscreen: true })
    expect(findFullBtn().text()).toContain('退出全屏')
    expect(wrapper.classes()).toContain('h-full')
    const virtualList = wrapper.findComponent({ name: 'NVirtualList' })
    expect(virtualList.classes()).toContain('flex-1')
    expect(virtualList.classes()).toContain('min-h-0')
    await findFullBtn().trigger('click')
    expect(onToggleFullscreen).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('truncated 为 true 时显示截断提示,否则隐藏', async () => {
    const shown = mountCrashDialog({ engineLog: { truncated: true } })
    await nextTick()
    expect(document.body.textContent).toContain('日志内容已截断，仅保留部分现场日志。')
    shown.unmount()

    const hidden = mountCrashDialog({ engineLog: { truncated: false } })
    await nextTick()
    expect(document.body.textContent).not.toContain('日志内容已截断，仅保留部分现场日志。')
    hidden.unmount()
  })

  it('虚拟列表 padding 必须为数字;不发起任何额外接口请求', async () => {
    const wrapper = mountCrashDialog({ engineLog: { tail: 'line-1\nline-2\n' } })
    await nextTick()
    const virtualList = wrapper.findComponent({ name: 'NVirtualList' })
    expect(virtualList.exists()).toBe(true)
    expect(Number.isFinite(virtualList.props('paddingTop') as number)).toBe(true)
    expect(Number.isFinite(virtualList.props('paddingBottom') as number)).toBe(true)
    expect(virtualList.props('paddingTop')).toBe(6)
    expect(virtualList.props('paddingBottom')).toBe(6)
    expect(listDeploymentLogs).not.toHaveBeenCalled()
    expect(tailContainerLog).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

describe('ContainerConsole 容器 stdout', () => {
  /** 捕获开流参数;返回手动推帧的句柄(模拟常连接) */
  function captureStream() {
    let captured: {
      nodeId: string
      containerName: string
      lines: number
      signal: AbortSignal
      onFrame: (frame: { event: string; data?: string; message?: string }) => void
    } | null = null
    vi.mocked(tailContainerLog).mockImplementation(async (options) => {
      captured = options as never
      return new Promise<void>(() => {})
    })
    return () => captured
  }

  it('挂载自动开流:容器名拼接 + 默认 200 行;data 帧行渲染', async () => {
    const getStream = captureStream()
    const wrapper = mount(ContainerConsole, {
      props: {
        deploymentId: 'a1b2c3d4-9999',
        instances: [makeInstance(), makeInstance({ instance_id: 'i1', rank: 1 })],
      },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(1))
    const stream = getStream()!
    expect(stream.nodeId).toBe('node-01')
    expect(stream.containerName).toBe('llmpod-a1b2c3d4-i0')
    expect(stream.lines).toBe(200)

    stream.onFrame({ event: 'data', data: 'INFO engine started' })
    await vi.waitFor(() => expect(document.body.textContent).toContain('INFO engine started'))
    wrapper.unmount()
  })

  it('initialInstanceId 定位:弹窗打开即追踪指定实例(而非首个)', async () => {
    const getStream = captureStream()
    const wrapper = mount(ContainerConsole, {
      props: {
        deploymentId: 'd1',
        instances: [makeInstance(), makeInstance({ instance_id: 'i1', rank: 1 })],
        initialInstanceId: 'i1',
      },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(1))
    expect(getStream()!.containerName).toBe('llmpod-d1-i1')
    wrapper.unmount()
  })

  it('待调度实例不可选;卸载必须 abort(全局单流)', async () => {
    const getStream = captureStream()
    const wrapper = mount(ContainerConsole, {
      props: {
        deploymentId: 'd1',
        instances: [
          makeInstance({ instance_id: 'i9', rank: 9, assigned_node: null }),
          makeInstance(),
        ],
      },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(1))
    // 跳过无节点实例,选了 i0
    expect(getStream()!.containerName).toBe('llmpod-d1-i0')

    const signal = getStream()!.signal
    wrapper.unmount()
    expect(signal.aborted).toBe(true)
  })

  it('end 帧置「已结束」;重连按钮重开流', async () => {
    const getStream = captureStream()
    const wrapper = mount(ContainerConsole, {
      props: { deploymentId: 'd1', instances: [makeInstance()] },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(1))
    getStream()!.onFrame({ event: 'end' })
    await vi.waitFor(() => expect(document.body.textContent).toContain('流已结束'))

    const reconnect = [...document.body.querySelectorAll('button')].find((btn) =>
      btn.textContent?.includes('重连'),
    )!
    reconnect.click()
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(2))
    wrapper.unmount()
  })

  it('error 帧:状态与错误信息展示', async () => {
    const getStream = captureStream()
    const wrapper = mount(ContainerConsole, {
      props: { deploymentId: 'd1', instances: [makeInstance()] },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(1))
    getStream()!.onFrame({ event: 'error', message: '容器不存在' })
    await vi.waitFor(() => expect(document.body.textContent).toContain('容器不存在'))
    wrapper.unmount()
  })

  it('虚拟列表 padding 属性必须传数字:rem 字符串毒化滚动窗口计算导致弹窗空白', async () => {
    const getStream = captureStream()
    const wrapper = mount(ContainerConsole, {
      props: { deploymentId: 'd1', instances: [makeInstance()] },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(1))
    getStream()!.onFrame({ event: 'data', data: 'line-1' })
    await vi.waitFor(() => expect(document.body.textContent).toContain('line-1'))

    const virtualList = wrapper.findComponent({ name: 'NVirtualList' })
    expect(virtualList.exists()).toBe(true)
    // vueuc startIndex = getBound(scrollTop - depx(paddingTop)):seemly depx() 只认数字/px,
    // rem 字符串得 NaN → getBound(NaN) 恒返回 N/2(二分首次探测命中 else 分支),
    // 渲染窗口钉死列表中部与真实滚动脱钩 → 行数超过一屏后弹窗恒空白(回归防线:必须数字)
    expect(Number.isFinite(virtualList.props('paddingTop') as number)).toBe(true)
    expect(Number.isFinite(virtualList.props('paddingBottom') as number)).toBe(true)
    wrapper.unmount()
  })

  it('程序性 scroll 事件不解除跟随;用户上滚才解除并挂角标,贴底自动恢复', async () => {
    const getStream = captureStream()
    const wrapper = mount(ContainerConsole, {
      props: { deploymentId: 'd1', instances: [makeInstance()] },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(1))
    const stream = getStream()!
    stream.onFrame({ event: 'data', data: 'line-1' })
    await vi.waitFor(() => expect(document.body.textContent).toContain('line-1'))

    const virtualList = wrapper.findComponent({ name: 'NVirtualList' })
    // 程序滚动/行高测量锚定也会派发 scroll:距底很远(e.g. 5000-100-400)不应解除跟随
    Object.defineProperty(virtualList.element, 'scrollHeight', { value: 5000, configurable: true })
    Object.defineProperty(virtualList.element, 'scrollTop', { value: 100, configurable: true })
    Object.defineProperty(virtualList.element, 'clientHeight', { value: 400, configurable: true })
    await virtualList.trigger('scroll')
    stream.onFrame({ event: 'data', data: 'line-2' })
    await vi.waitFor(() => expect(document.body.textContent).toContain('line-2'))
    expect(document.body.textContent).not.toContain('条新日志')

    // 用户上滚(deltaY<0)解除跟随:后续新行只计角标不自动滚
    await virtualList.trigger('wheel', { deltaY: -120 })
    stream.onFrame({ event: 'data', data: 'line-3' })
    await vi.waitFor(() => expect(document.body.textContent).toContain('1 条新日志'))

    // 用户滚回底部:scroll 距底 <30px(happy-dom 下 0-0-0)恢复跟随并清角标
    Object.defineProperty(virtualList.element, 'scrollHeight', { value: 0, configurable: true })
    Object.defineProperty(virtualList.element, 'scrollTop', { value: 0, configurable: true })
    await virtualList.trigger('scroll')
    stream.onFrame({ event: 'data', data: 'line-4' })
    await vi.waitFor(() => expect(document.body.textContent).toContain('line-4'))
    expect(document.body.textContent).not.toContain('条新日志')
    wrapper.unmount()
  })

  it('跟随超限截头:行数封顶 4000,丢弃最旧、保留最新一段', async () => {
    const getStream = captureStream()
    const wrapper = mount(ContainerConsole, {
      props: { deploymentId: 'd1', instances: [makeInstance()] },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(1))
    const stream = getStream()!
    const total = 4000 + 5
    for (let index = 1; index <= total; index += 1) {
      stream.onFrame({ event: 'data', data: `line-${String(index).padStart(4, '0')}` })
    }
    await vi.waitFor(() => expect(document.body.textContent).toContain('line-4005'))

    // 封顶 4000 行,最旧 5 行被丢弃,窗口起点变为 line-0006
    expect(document.body.textContent).toContain('已收 4000 行')
    expect(document.body.textContent).not.toContain('line-0005')
    expect(document.body.textContent).toContain('line-0006')
    wrapper.unmount()
  })

  it('跨屏选中与复制:支持拖拽滚屏选区、Shift+Click 跨行扩展与 Ctrl+A 全选复制(自动剥除 ANSI)', async () => {
    const getStream = captureStream()
    const wrapper = mount(ContainerConsole, {
      props: { deploymentId: 'd1', instances: [makeInstance()] },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(1))
    const stream = getStream()!
    for (let index = 0; index < 10; index += 1) {
      stream.onFrame({
        event: 'data',
        data: `\u001b[32mINFO\u001b[0m row-${index}`,
      })
    }
    await vi.waitFor(() => expect(document.body.textContent).toContain('INFO row-9'))

    const row1 = wrapper.find('[data-line-index="1"]')
    const row6 = wrapper.find('[data-line-index="6"]')
    const row8 = wrapper.find('[data-line-index="8"]')

    // 1) 在第 1 行按下鼠标,模拟滚屏后拖拽到第 6 行释放
    await row1.trigger('mousedown', { button: 0, clientX: 0, clientY: 10 })
    const virtualList = wrapper.findComponent({ name: 'NVirtualList' })
    await virtualList.trigger('scroll')
    row6.element.dispatchEvent(
      new MouseEvent('mousemove', { bubbles: true, clientX: 200, clientY: 120 }),
    )
    window.dispatchEvent(new MouseEvent('mouseup'))
    await nextTick()

    expect(wrapper.find('[data-line-index="1"]').attributes('data-selected')).toBe('true')
    expect(wrapper.find('[data-line-index="4"]').attributes('data-selected')).toBe('true')
    expect(wrapper.find('[data-line-index="6"]').attributes('data-selected')).toBe('true')
    expect(wrapper.find('[data-line-index="7"]').attributes('data-selected')).toBeUndefined()

    const copyData = new Map<string, string>()
    const copyEvent = new Event('copy', { bubbles: true, cancelable: true }) as ClipboardEvent
    Object.defineProperty(copyEvent, 'clipboardData', {
      value: {
        setData: (type: string, val: string) => copyData.set(type, val),
      },
    })
    row6.element.dispatchEvent(copyEvent)
    expect(copyEvent.defaultPrevented).toBe(true)
    expect(copyData.get('text/plain')).toBe(
      ['INFO row-1', 'INFO row-2', 'INFO row-3', 'INFO row-4', 'INFO row-5', 'INFO row-6'].join(
        '\n',
      ),
    )

    // 2) Shift+Click 跨行扩展到第 8 行
    await row8.trigger('mousedown', { button: 0, shiftKey: true, clientX: 200, clientY: 160 })
    window.dispatchEvent(new MouseEvent('mouseup'))
    row8.element.dispatchEvent(copyEvent)
    expect(copyData.get('text/plain')).toBe(
      [
        'INFO row-1',
        'INFO row-2',
        'INFO row-3',
        'INFO row-4',
        'INFO row-5',
        'INFO row-6',
        'INFO row-7',
        'INFO row-8',
      ].join('\n'),
    )

    // 3) Ctrl+A 全选全部 10 行并复制
    await row1.trigger('keydown', { key: 'a', ctrlKey: true })
    row1.element.dispatchEvent(copyEvent)
    expect(copyData.get('text/plain')).toBe(
      Array.from({ length: 10 }, (_, idx) => `INFO row-${idx}`).join('\n'),
    )

    wrapper.unmount()
  })

  it('页内搜索、仅看匹配、跳转暂停跟随、换行切换与 Ctrl+F 聚焦', async () => {
    const getStream = captureStream()
    const wrapper = mount(ContainerConsole, {
      props: { deploymentId: 'd1', instances: [makeInstance()] },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(tailContainerLog).toHaveBeenCalledTimes(1))
    const stream = getStream()!
    stream.onFrame({ event: 'data', data: 'INFO booting' })
    stream.onFrame({ event: 'data', data: 'ERROR cuda oom' })
    stream.onFrame({ event: 'data', data: 'INFO recovered' })
    stream.onFrame({ event: 'data', data: 'error retry failed' })
    await vi.waitFor(() => expect(document.body.textContent).toContain('error retry failed'))

    // 输入搜索词:统计 1 / 2 并高亮命中词
    const searchInput = wrapper.find<HTMLInputElement>('.console-search-input')
    await searchInput.setValue('error')
    await vi.waitFor(() => expect(wrapper.text()).toContain('1 / 2'))
    expect(wrapper.findAll('mark.console-search-hit')).toHaveLength(2)

    // 跳转到命中行后自动解除贴底跟随:新到达的日志计入未读角标
    stream.onFrame({ event: 'data', data: 'INFO after-search' })
    await vi.waitFor(() => expect(wrapper.text()).toContain('1 条新日志'))

    // 开启「仅看匹配」只保留命中行
    const onlyBtn = wrapper.findAll('button').find((btn) => btn.text().includes('仅看匹配'))!
    await onlyBtn.trigger('click')
    await vi.waitFor(() => expect(wrapper.findAll('[data-line-index]')).toHaveLength(2))
    expect(wrapper.text()).not.toContain('INFO booting')

    // 切换不换行
    const wrapBtn = wrapper.findAll('button').find((btn) => btn.text().includes('自动换行'))!
    await wrapBtn.trigger('click')
    expect(wrapper.text()).toContain('不换行')
    expect(wrapper.find('[data-line-index="0"]').classes()).toContain('whitespace-pre')

    // Ctrl+F 聚焦到日志搜索输入框(事件从日志行冒泡至 consoleWrapRef)
    const firstRow = wrapper.find('[data-line-index="0"]')
    await firstRow.trigger('keydown', { key: 'f', ctrlKey: true })
    expect(document.activeElement).toBe(searchInput.element)

    wrapper.unmount()
  })
})
