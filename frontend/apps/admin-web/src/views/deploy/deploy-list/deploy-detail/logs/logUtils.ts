import type { DeployLogItem, EngineCrashLog } from '@/api/deployment'
import { NODE_STEP_LABEL } from '../useStore'

/**
 * 日志区纯函数:时间线增量合并、首屏分页决策、tail-log 容器名拼接与控制台窗口合并。
 * 对接文档 §3(升序分页 + since 含等值按 id 去重)与 §4(容器名规则、窗口模型去重前插)。
 */

/** 行步骤标题:词表映射(文档 §4);step=start 按 extra.action 细化启动/重启(文档 §7) */
export function stepTitle(step: string, extra: Record<string, unknown> | null): string {
  if (step === 'start') return extra?.action === 'restart' ? '重启' : '启动'
  return NODE_STEP_LABEL[step] ?? step
}

/** 行节点展示名:extra.node_hostname > extra.node_ip > node_id 短 hash(文档 §7);编排事件(无 node)为 null */
export function nodeDisplayName(
  item: Pick<DeployLogItem, 'node_id' | 'extra'>,
): string | null {
  const hostname = item.extra?.node_hostname
  if (typeof hostname === 'string' && hostname) return hostname
  const ip = item.extra?.node_ip
  if (typeof ip === 'string' && ip) return ip
  return item.node_id ? item.node_id.slice(0, 8) : null
}

/** 增量合并:按行 id 去重追加(since 含等值会带回本地最后一条);maxLogs 超限时截尾,防跟随轮询长会话无界增长 */
export function mergeLogsById(
  existing: DeployLogItem[],
  incoming: DeployLogItem[],
  maxLogs?: number,
): DeployLogItem[] {
  const seen = new Set(existing.map((item) => item.id))
  const fresh = incoming.filter((item) => !seen.has(item.id))
  const merged = fresh.length ? [...existing, ...fresh] : existing
  if (maxLogs === undefined || merged.length <= maxLogs) return merged
  return merged.slice(merged.length - maxLogs)
}

/** 首屏分页决策:拉 page=1 探 total;超一页则跳末页取最新一段(日志只看最近) */
export function firstLoadPage(total: number, pageSize: number): number {
  if (total <= pageSize) return 1
  return Math.ceil(total / pageSize)
}

/** tail-log 容器名:`llmpod-<deployment_id 前 8 位>-<instance_id>`(文档 §1 不变量) */
export function containerNameFor(deploymentId: string, instanceId: string): string {
  return `llmpod-${deploymentId.slice(0, 8)}-${instanceId}`
}

/** 日志行 n-tag 配色类型 */
export type LogTagType = 'default' | 'info' | 'warning' | 'error'

/**
 * 日志行 tag 配色:crash_log 强制 warning(后端该步骤 level 常为 info,但崩溃日志需警示色);
 * 其余按级别映射,未知默认 default。
 */
export function logTagType(step: string, level: string): LogTagType {
  if (step === 'crash_log') return 'warning'
  switch (level) {
    case 'debug':
      return 'default'
    case 'info':
      return 'info'
    case 'warn':
      return 'warning'
    case 'error':
      return 'error'
    default:
      return 'default'
  }
}

/** 提取崩溃日志(仅 step=crash_log 且 extra.engine_log 为非 null 对象;正文与堆栈全空视为无效返回 null) */
export function extractCrashLog(
  item: Pick<DeployLogItem, 'step' | 'extra'>,
): EngineCrashLog | null {
  if (item.step !== 'crash_log') return null
  const extra = item.extra
  if (!extra || typeof extra !== 'object') return null
  const raw = extra.engine_log
  if (!raw || typeof raw !== 'object') return null
  const record = raw as Record<string, unknown>
  const tail = typeof record.tail === 'string' ? record.tail : ''
  const traceback = typeof record.traceback === 'string' ? record.traceback : null
  const lines =
    typeof record.lines === 'number' && Number.isFinite(record.lines) ? record.lines : null
  const truncated = record.truncated === true
  const hasTail = tail.trim().length > 0
  const hasTraceback = typeof traceback === 'string' && traceback.trim().length > 0
  if (!hasTail && !hasTraceback) return null
  return { tail, traceback, lines, truncated }
}

/** 崩溃日志容器名:extra.container_name > extra.instance_id 拼容器名 > message 正则提取 > '—' */
export function resolveCrashContainerName(
  item: Pick<DeployLogItem, 'deployment_id' | 'message' | 'extra'>,
): string {
  const extra = item.extra
  const containerName = extra?.container_name
  if (typeof containerName === 'string' && containerName) return containerName
  const instanceId = extra?.instance_id
  if (typeof instanceId === 'string' && instanceId) {
    return containerNameFor(item.deployment_id, instanceId)
  }
  if (typeof item.message === 'string') {
    const matched = item.message.match(/容器\s*([^\s）)]+)/)
    if (matched?.[1]) return matched[1]
  }
  return '—'
}

/**
 * 静态日志文本切行:空串返回 [];\r\n 与 \r 归一化为 \n 后按 \n 切分;
 * 以 \n 结尾时移除切分出的末尾空串,保留中间空行与每行原始前导空格。
 */
export function splitLogTextToLines(text: string): string[] {
  if (!text) return []
  const normalized = text.replace(/\r\n/g, '\n').replace(/\r/g, '\n')
  const lines = normalized.split('\n')
  if (lines.length > 1 && lines[lines.length - 1] === '') {
    lines.pop()
  }
  return lines
}

/**
 * 控制台窗口合并:重发更大 lines 后整段重取,与已收行按内容去重、保序前插。
 * 返回 null 表示无新增(全部重复);新行可能夹在中间(历史更早 + 跟随的新行),按新流顺序整体重排:
 * 取新流中第一个未出现行的位置切分,前段前插、后段追加,保证与 docker 时间序一致。
 */
export function mergeConsoleLines(existing: string[], incoming: string[]): string[] | null {
  if (!incoming.length) return null
  const seen = new Set(existing)
  if (!incoming.some((line) => !seen.has(line))) return null
  // 常态:新流 = [更早历史..., 已有窗口开头..., (可能的新跟随行) ];首个已见行即历史/重叠分界
  let splitAt = incoming.findIndex((line) => seen.has(line))
  if (splitAt < 0) splitAt = incoming.length
  const earlier = incoming.slice(0, splitAt)
  // 重叠段之后可能还有跟随新行:按顺序过滤掉已见行
  const freshRest = incoming.slice(splitAt).filter((line) => !seen.has(line))
  return [...earlier, ...existing, ...freshRest]
}

/** 将 ansi_up 输出的 HTML 还原为可见纯文本(去标签 + 反转义 HTML 实体,与 DOM textContent 一一对应) */
export function htmlToPlainText(html: string): string {
  return html
    .replace(/<[^>]*>/g, '')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#x27;/g, "'")
    .replace(/&amp;/g, '&')
}

function escapeHtmlText(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#x27;')
}

/** 在控制台行列表中大小写不敏感查找命中行下标(0 基) */
export function findConsoleMatchIndices(
  lines: ReadonlyArray<{ text: string }>,
  keyword: string,
): number[] {
  const query = keyword.trim().toLowerCase()
  if (!query) return []
  const matched: number[] = []
  for (let index = 0; index < lines.length; index += 1) {
    if (lines[index]!.text.toLowerCase().includes(query)) {
      matched.push(index)
    }
  }
  return matched
}

/**
 * 在 ansi_up 输出的 HTML 中仅对可见文本节点做关键词高亮(不破坏 <span style> 标签与 HTML 实体)。
 * 注意:跨 ANSI 颜色切换边界拆开的关键词不做跨标签拼接,保留原始配色且保证 100% XSS 安全。
 */
export function highlightAnsiHtml(html: string, keyword: string): string {
  const query = keyword.trim()
  if (!query || !html) return html
  const lowerQuery = query.toLowerCase()
  const queryLen = lowerQuery.length

  return html.replace(/(<[^>]*>)|([^<]+)/g, (_full, tag?: string, textNode?: string) => {
    if (tag) return tag
    if (!textNode) return ''
    const plain = htmlToPlainText(textNode)
    const lowerPlain = plain.toLowerCase()
    if (!lowerPlain.includes(lowerQuery)) return textNode

    let out = ''
    let cursor = 0
    while (cursor < plain.length) {
      const hitAt = lowerPlain.indexOf(lowerQuery, cursor)
      if (hitAt === -1) {
        out += escapeHtmlText(plain.slice(cursor))
        break
      }
      if (hitAt > cursor) {
        out += escapeHtmlText(plain.slice(cursor, hitAt))
      }
      out += `<mark class="console-search-hit">${escapeHtmlText(plain.slice(hitAt, hitAt + queryLen))}</mark>`
      cursor = hitAt + queryLen
    }
    return out
  })
}

/** 控制台跨屏选区端点:index 为行下标(0 基),offset 为行内可见纯文本字符偏移 */
export interface ConsoleSelectionPoint {
  index: number
  offset: number
}

/** 归一化后的跨屏选区范围(start 恒在 end 之前) */
export interface ConsoleSelectionRange {
  start: ConsoleSelectionPoint
  end: ConsoleSelectionPoint
}

/** 归一化控制台选区:按 (index, offset) 升序排列;空选区或零长度折叠选区返回 null */
export function normalizeConsoleSelection(
  anchor: ConsoleSelectionPoint | null,
  focus: ConsoleSelectionPoint | null,
): ConsoleSelectionRange | null {
  if (!anchor || !focus) return null
  if (anchor.index === focus.index && anchor.offset === focus.offset) return null
  const forward =
    anchor.index < focus.index || (anchor.index === focus.index && anchor.offset <= focus.offset)
  return forward ? { start: anchor, end: focus } : { start: focus, end: anchor }
}

/** 按跨屏选区范围从控制台行列表提取可见纯文本(跨虚拟列表卸载行仍完整保留中间段) */
export function extractConsoleSelectionText(
  lines: ReadonlyArray<{ text: string }>,
  range: ConsoleSelectionRange | null,
): string {
  if (!range || !lines.length) return ''
  const maxIndex = lines.length - 1
  const startIndex = Math.max(0, Math.min(maxIndex, range.start.index))
  const endIndex = Math.max(0, Math.min(maxIndex, range.end.index))
  if (endIndex < startIndex) return ''

  const startText = lines[startIndex]!.text
  const startOffset =
    startIndex === range.start.index
      ? Math.max(0, Math.min(startText.length, range.start.offset))
      : 0
  const endText = lines[endIndex]!.text
  const endOffset =
    endIndex === range.end.index
      ? Math.max(0, Math.min(endText.length, range.end.offset))
      : endText.length

  if (startIndex === endIndex) {
    return startText.slice(startOffset, Math.max(startOffset, endOffset))
  }

  const parts: string[] = [startText.slice(startOffset)]
  for (let index = startIndex + 1; index < endIndex; index += 1) {
    parts.push(lines[index]!.text)
  }
  parts.push(endText.slice(0, endOffset))
  return parts.join('\n')
}

/** 窗口前插历史(+delta)或超限截头(-delta)时平移选区端点下标,越界时夹紧到首尾边界 */
export function shiftConsoleSelectionPoint(
  point: ConsoleSelectionPoint | null,
  delta: number,
  totalLines: number,
  lineLengthOf: (index: number) => number,
): ConsoleSelectionPoint | null {
  if (!point || totalLines <= 0) return null
  const nextIndex = point.index + delta
  if (nextIndex < 0) return { index: 0, offset: 0 }
  if (nextIndex >= totalLines) {
    const lastIndex = totalLines - 1
    return { index: lastIndex, offset: lineLengthOf(lastIndex) }
  }
  return {
    index: nextIndex,
    offset: Math.max(0, Math.min(lineLengthOf(nextIndex), point.offset)),
  }
}

/** 时间线行:普通日志行 */
export type LogRow = {
  kind: 'log'
  item: DeployLogItem
}

/** 时间线行:静默间隔分组(相邻两条间隔 > GROUP_GAP_MINUTES 时插入) */
export type GroupRow = {
  kind: 'group'
  /** 分组起始时间(后一条):与前一条同天 HH:mm,跨天 MM-DD HH:mm */
  label: string
  /** 相对前一条的间隔描述 */
  gapText: string
}

export type TimelineRow = LogRow | GroupRow

/** 相邻两条日志间隔超过该分钟数时,在时间线中插入分组 */
export const GROUP_GAP_MINUTES = 10

const pad2 = (n: number) => String(n).padStart(2, '0')

/** 判断给定时间是否落在 now 对应本地日期的前一天(自然日) */
function isYesterday(d: Date, now: number): boolean {
  const nowDate = new Date(now)
  const yesterday = new Date(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate() - 1)
  return (
    d.getFullYear() === yesterday.getFullYear() &&
    d.getMonth() === yesterday.getMonth() &&
    d.getDate() === yesterday.getDate()
  )
}

/** 相对时间(基于已解析的时间戳,零 new Date(iso) 重复开销):刚刚 / N 秒前 / N 分钟前 / N 小时前 / 昨天 HH:mm / MM-DD HH:mm */
export function formatRelativeTimeFromTs(ts: number, rawIso: string, now: number): string {
  if (Number.isNaN(ts)) return rawIso
  const diff = now - ts
  if (diff < 5000) return '刚刚'
  if (diff < 60000) return `${Math.floor(diff / 1000)} 秒前`
  if (diff < 3600000) return `${Math.floor(diff / 60000)} 分钟前`
  if (diff < 86400000) return `${Math.floor(diff / 3600000)} 小时前`
  const d = new Date(ts)
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
  return isYesterday(d, now) ? `昨天 ${hm}` : `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm}`
}

/** 相对时间:刚刚 / N 秒前 / N 分钟前 / N 小时前 / 昨天 HH:mm / MM-DD HH:mm;未来按刚刚;非法原样 */
export function formatRelativeTime(iso: string, now: number): string {
  return formatRelativeTimeFromTs(Date.parse(iso), iso, now)
}

/** 绝对时间:YYYY-MM-DD HH:mm:ss;非法原样 */
export function formatAbsoluteTime(iso: string): string {
  const ts = Date.parse(iso)
  if (Number.isNaN(ts)) return iso
  return formatAbsoluteTimeFromTs(ts)
}

function formatAbsoluteTimeFromTs(ts: number): string {
  const d = new Date(ts)
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`
}

/** 同秒判断:按秒(截断毫秒)比较;任一非法返回 false */
export function isSameSecond(aIso: string, bIso: string): boolean {
  const a = Date.parse(aIso)
  const b = Date.parse(bIso)
  if (Number.isNaN(a) || Number.isNaN(b)) return false
  return Math.floor(a / 1000) === Math.floor(b / 1000)
}

/** 分组时间标签:与前一条同天 HH:mm,跨天 MM-DD HH:mm */
function groupLabel(prevDate: Date, curDate: Date): string {
  const hm = `${pad2(curDate.getHours())}:${pad2(curDate.getMinutes())}`
  const sameDay =
    prevDate.getFullYear() === curDate.getFullYear() &&
    prevDate.getMonth() === curDate.getMonth() &&
    prevDate.getDate() === curDate.getDate()
  return sameDay ? hm : `${pad2(curDate.getMonth() + 1)}-${pad2(curDate.getDate())} ${hm}`
}

/** 间隔描述:N 分钟后 / N 小时 N 分钟后(整小时不带分钟) / N 天前 */
function describeGap(diff: number): string {
  const minutes = Math.floor(diff / 60000)
  if (minutes < 60) return `${minutes} 分钟后`
  if (diff < 86400000) {
    const hours = Math.floor(diff / 3600000)
    const restMinutes = Math.floor((diff % 3600000) / 60000)
    return restMinutes === 0 ? `${hours} 小时后` : `${hours} 小时 ${restMinutes} 分钟后`
  }
  return `${Math.floor(diff / 86400000)} 天前`
}

/** 时间线分组:相邻两条 created_at 差 > GROUP_GAP_MINUTES 分钟时,在后一条之前插入分组行 */
export function buildTimelineRows(logs: DeployLogItem[]): TimelineRow[] {
  const rows: TimelineRow[] = []
  let prevTs = Number.NaN
  for (let i = 0; i < logs.length; i++) {
    const cur = logs[i]!
    const curTs = Date.parse(cur.created_at)
    if (i > 0 && !Number.isNaN(prevTs) && !Number.isNaN(curTs)) {
      const diff = curTs - prevTs
      if (diff > GROUP_GAP_MINUTES * 60000) {
        rows.push({ kind: 'group', label: groupLabel(new Date(prevTs), new Date(curTs)), gapText: describeGap(diff) })
      }
    }
    rows.push({ kind: 'log', item: cur })
    prevTs = curTs
  }
  return rows
}

/** 静态渲染行(与 now 无关,仅随 logs 变更单遍构造;每条日志仅解析 1 次 Date.parse) */
export type StaticDisplayRow =
  | {
      key: string | number
      kind: 'log'
      item: DeployLogItem
      /** 已解析的毫秒时间戳(非法为 NaN) */
      ts: number
      /** 与上一行同秒时折叠为居中圆点 · */
      folded: boolean
      /** 悬浮完整时间(静态不变) */
      timeTitle: string
      /** 步骤 tag 文本 */
      tagText: string
      /** 步骤 tag 配色(crash_log 强制 warning) */
      tagType: LogTagType
      /** 崩溃日志内容(仅 step=crash_log 且 engine_log 有效时非空) */
      crashLog: EngineCrashLog | null
      /** 节点展示名;编排事件(无 node)为 null */
      nodeText: string | null
    }
  | { key: string | number; kind: 'group'; label: string; gapText: string }

/**
 * 构建静态渲染行(单遍 O(N),每条日志仅执行 1 次 Date.parse):
 * 30s 相对时间心跳不再全量重建 5000 行对象数组,仅由虚拟列表视口内 ~25 行按 item.ts 实时格式化。
 */
export function buildStaticDisplayRows(logs: DeployLogItem[]): StaticDisplayRow[] {
  const out: StaticDisplayRow[] = []
  let prevTs = Number.NaN
  let prevWasLog = false
  for (let i = 0; i < logs.length; i += 1) {
    const cur = logs[i]!
    const curTs = Date.parse(cur.created_at)
    let insertedGroup = false
    if (i > 0 && !Number.isNaN(prevTs) && !Number.isNaN(curTs)) {
      const diff = curTs - prevTs
      if (diff > GROUP_GAP_MINUTES * 60000) {
        out.push({
          key: `group-${out.length}`,
          kind: 'group',
          label: groupLabel(new Date(prevTs), new Date(curTs)),
          gapText: describeGap(diff),
        })
        insertedGroup = true
      }
    }
    const folded =
      !insertedGroup &&
      prevWasLog &&
      !Number.isNaN(prevTs) &&
      !Number.isNaN(curTs) &&
      Math.floor(prevTs / 1000) === Math.floor(curTs / 1000)
    out.push({
      key: cur.id,
      kind: 'log',
      item: cur,
      ts: curTs,
      folded,
      timeTitle: Number.isNaN(curTs) ? cur.created_at : formatAbsoluteTimeFromTs(curTs),
      tagText: stepTitle(cur.step, cur.extra),
      tagType: logTagType(cur.step, cur.level),
      crashLog: extractCrashLog(cur),
      nodeText: nodeDisplayName(cur),
    })
    prevTs = curTs
    prevWasLog = true
  }
  return out
}

/** 渲染行(n-virtual-list 的 items, keyField="key"):时间列/tag/节点文本全部预计算,渲染时只读字段零函数调用 */
export type DisplayRow =
  | {
      key: string | number
      kind: 'log'
      item: DeployLogItem
      /** 相对时间;与上一行(须为 log 行)同秒折叠为 · */
      timeText: string
      /** 悬浮完整时间 */
      timeTitle: string
      /** 步骤 tag 文本 */
      tagText: string
      /** 步骤 tag 配色 */
      tagType: LogTagType
      /** 崩溃日志内容(仅 step=crash_log 且 engine_log 有效时非空) */
      crashLog: EngineCrashLog | null
      /** 节点展示名;编排事件(无 node)为 null */
      nodeText: string | null
    }
  | { key: string | number; kind: 'group'; label: string; gapText: string }

/**
 * 构建渲染行(兼容旧调用方与单测):复用 buildStaticDisplayRows 单遍解析,消除每行 6 次重复 new Date。
 */
export function buildDisplayRows(logs: DeployLogItem[], now: number): DisplayRow[] {
  const staticRows = buildStaticDisplayRows(logs)
  const out = new Array<DisplayRow>(staticRows.length)
  for (let i = 0; i < staticRows.length; i += 1) {
    const row = staticRows[i]!
    if (row.kind === 'group') {
      out[i] = row
    } else {
      out[i] = {
        key: row.key,
        kind: 'log',
        item: row.item,
        timeText: row.folded ? '·' : formatRelativeTimeFromTs(row.ts, row.item.created_at, now),
        timeTitle: row.timeTitle,
        tagText: row.tagText,
        tagType: row.tagType,
        crashLog: row.crashLog,
        nodeText: row.nodeText,
      }
    }
  }
  return out
}
