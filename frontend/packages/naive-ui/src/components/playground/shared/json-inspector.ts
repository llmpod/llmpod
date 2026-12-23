import type { CodeToken } from './highlight-code'

/** JSON 展示格式:美化多行 / 压缩单行。 */
export type JsonFormatMode = 'pretty' | 'compact'

/** 超过该行数自动切换为定高虚拟滚动,确保万行级完整向量 JSON 不卡顿。 */
export const JSON_VIRTUAL_LINE_THRESHOLD = 400

/** 虚拟滚动每行固定高度(rem,与 CSS line-height/height 保持一致)。 */
export const JSON_LINE_HEIGHT_REM = 2.2

/** 虚拟滚动可视区上下缓冲行数。 */
export const JSON_VIRTUAL_OVERSCAN = 20

/** 单行长度超过该阈值时跳过逐 token 细粒度拆分,避免超大单行生成海量 DOM 节点。 */
export const JSON_MAX_TOKENIZE_LINE_LENGTH = 8000

/** 默认视口高度兜底(用于无布局测量环境如 happy-dom)。 */
export const JSON_DEFAULT_VIEWPORT_HEIGHT_PX = 600

/** 纯标量数组超过该元素行数时默认可折叠(避免 1024 维向量数组一屏全是孤立数字)。 */
export const JSON_FOLD_ARRAY_LINE_THRESHOLD = 16

/** 单行 JSON 字符串值超过该字符数时默认可折叠(避免超长 base64 / 超长段落铺满全屏)。 */
export const JSON_FOLD_STRING_CHAR_THRESHOLD = 280

/** 抽屉桌面端自动宽度上限(兼顾阅读与左侧上下文保留,仍支持手动拖拽拉宽至视口 92%)。 */
export const JSON_DRAWER_MAX_AUTO_WIDTH = 780

export interface VirtualLineWindow {
  startIndex: number
  endIndex: number
  offsetTopPx: number
  totalHeightPx: number
}

/** 可折叠的长负载区域(仅影响屏幕显示密度,复制始终输出 100% 完整原始 JSON)。 */
export interface JsonFoldableRegion {
  id: string
  kind: 'array' | 'string'
  /** 0-based 起始行 */
  startLine: number
  /** 0-based 结束行(含闭括号;单行字符串等于 startLine) */
  endLine: number
  /** 缩进文本 */
  indent: string
  /** 去掉前导缩进后的字段前缀(如 `"embedding": `) */
  prefixBody: string
  /** 折叠态精简预览(如 `[ -0.0089, -0.0398, …` 或 `"QPsRvIZy…"`) */
  preview: string
  /** 规模摘要(如 `共 1,024 项` / `共 5,464 字符`) */
  summary: string
  /** 收尾符号(如 `],` / `]` / `,` / `""`) */
  closingSuffix: string
}

/** 经折叠过滤后的单行视图模型。 */
export interface DisplayJsonRow {
  /** 对应完整原始 JSON 中的 1-based 真实行号 */
  lineNumber: number
  /** 前导空白缩进(用于自动换行悬挂缩进对齐) */
  indent: string
  /** 去掉前导空白后的正文 */
  body: string
  /** 若该行是可折叠区域的起始行,附带折叠元数据 */
  fold?: {
    id: string
    kind: 'array' | 'string'
    collapsed: boolean
    prefixBody: string
    preview: string
    summary: string
    closingSuffix: string
  }
}

/** 安全序列化完整原始 JSON 载荷(绝不截断字段或数组元素)。 */
export function serializeJsonPayload(payload: unknown, mode: JsonFormatMode = 'pretty'): string {
  if (payload === null || payload === undefined) return '{}'
  try {
    const serialized =
      mode === 'compact' ? JSON.stringify(payload) : JSON.stringify(payload, null, 2)
    return serialized ?? '{}'
  } catch {
    return '{}'
  }
}

/** 计算文本 UTF-8 字节长度并格式化为人类可读体积标签。 */
export function formatJsonByteSize(text: string): string {
  let bytes: number
  if (typeof TextEncoder !== 'undefined') {
    bytes = new TextEncoder().encode(text).byteLength
  } else {
    bytes = text.length
  }
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

/** 计算行号槽所需最小字符位数(供 CSS calc 随万行级行数自适应扩宽,防止行号与正文重叠)。 */
export function computeJsonGutterDigits(lineCount: number): number {
  const safeCount = Number.isFinite(lineCount) && lineCount > 0 ? Math.floor(lineCount) : 1
  return Math.max(2, String(safeCount).length)
}

/** 取前 N 行与截断单行长度后的样本用于估算抽屉初始宽度(不改动实际展示内容)。 */
export function sampleLinesForDrawerWidth(
  lines: readonly string[],
  maxSampleLines = 120,
  maxLineChars = 110,
): string[] {
  const count = Math.min(lines.length, maxSampleLines)
  const samples = new Array<string>(count)
  for (let i = 0; i < count; i += 1) {
    const line = lines[i]
    samples[i] = line.length > maxLineChars ? line.slice(0, maxLineChars) : line
  }
  return samples
}

/** 计算定高虚拟列表当前需要挂载的行区间与偏移量。 */
export function computeVirtualLineWindow(params: {
  totalLines: number
  scrollTop: number
  viewportHeight: number
  lineHeightPx: number
  overscan?: number
}): VirtualLineWindow {
  const totalLines = Math.max(0, Math.floor(params.totalLines))
  const lineHeightPx =
    Number.isFinite(params.lineHeightPx) && params.lineHeightPx > 0 ? params.lineHeightPx : 22
  if (totalLines === 0) {
    return { startIndex: 0, endIndex: 0, offsetTopPx: 0, totalHeightPx: 0 }
  }

  const viewportHeight =
    Number.isFinite(params.viewportHeight) && params.viewportHeight > 0
      ? params.viewportHeight
      : JSON_DEFAULT_VIEWPORT_HEIGHT_PX
  const overscan = Math.max(0, Math.floor(params.overscan ?? JSON_VIRTUAL_OVERSCAN))
  const totalHeightPx = totalLines * lineHeightPx
  const maxScrollTop = Math.max(0, totalHeightPx - viewportHeight)
  const safeScrollTop = Math.min(maxScrollTop, Math.max(0, params.scrollTop || 0))

  const rawStart = Math.floor(safeScrollTop / lineHeightPx)
  const visibleCount = Math.max(1, Math.ceil(viewportHeight / lineHeightPx))
  const startIndex = Math.max(0, rawStart - overscan)
  const endIndex = Math.min(totalLines, rawStart + visibleCount + overscan)

  return {
    startIndex,
    endIndex,
    offsetTopPx: startIndex * lineHeightPx,
    totalHeightPx,
  }
}

/** 拆分单行的前导空白缩进与正文内容。 */
export function splitLeadingIndent(line: string): { indent: string; body: string } {
  const len = line.length
  let idx = 0
  while (idx < len && (line.charCodeAt(idx) === 32 || line.charCodeAt(idx) === 9)) {
    idx += 1
  }
  return idx === 0 ? { indent: '', body: line } : { indent: line.slice(0, idx), body: line.slice(idx) }
}

/** 扫描从 startQuote 开始的 JSON 双引号字符串,返回闭合引号的下一个索引;未闭合返回 -1。 */
function scanJsonStringEnd(line: string, startQuote: number): number {
  const len = line.length
  let index = startQuote + 1
  while (index < len) {
    const ch = line.charCodeAt(index)
    if (ch === 92 /* \ */) {
      index += 2
      continue
    }
    if (ch === 34 /* " */) {
      return index + 1
    }
    index += 1
  }
  return -1
}

/** 检测格式化单行是否为 `"key": "超长字符串"[,]` 并返回拆分片段。 */
function parseLongKeyStringLine(line: string): {
  indent: string
  prefixBody: string
  rawValue: string
  closingSuffix: string
} | null {
  const len = line.length
  let cursor = 0
  while (cursor < len && (line[cursor] === ' ' || line[cursor] === '\t')) cursor += 1
  if (cursor >= len || line[cursor] !== '"') return null

  const keyEnd = scanJsonStringEnd(line, cursor)
  if (keyEnd < 0) return null

  let sep = keyEnd
  while (sep < len && (line[sep] === ' ' || line[sep] === '\t')) sep += 1
  if (sep >= len || line[sep] !== ':') return null
  sep += 1
  while (sep < len && (line[sep] === ' ' || line[sep] === '\t')) sep += 1
  if (sep >= len || line[sep] !== '"') return null

  const valEnd = scanJsonStringEnd(line, sep)
  if (valEnd < 0) return null

  let tail = valEnd
  while (tail < len && (line[tail] === ' ' || line[tail] === '\t')) tail += 1
  let hasComma = false
  if (tail < len && line[tail] === ',') {
    hasComma = true
    tail += 1
  }
  while (tail < len && (line[tail] === ' ' || line[tail] === '\t')) tail += 1
  if (tail !== len) return null

  const rawValue = line.slice(sep + 1, valEnd - 1)
  return {
    indent: line.slice(0, cursor),
    prefixBody: line.slice(cursor, sep),
    rawValue,
    closingSuffix: hasComma ? ',' : '',
  }
}

/**
 * 扫描美化后的 JSON 行列表,识别需要支持折叠的超长负载节点:
 * 1. 纯标量多行大数组(如 >16 维的向量浮点数组),保留 data/results 等对象数组骨架展开;
 * 2. 超长单行字符串值(如 >280 字符的 base64 向量或超长文档文本)。
 */
export function detectFoldableRegions(lines: readonly string[]): JsonFoldableRegion[] {
  const regions: JsonFoldableRegion[] = []
  interface ArrayFrame {
    startLine: number
    indent: string
    prefixBody: string
    hasNested: boolean
  }
  const stack: ArrayFrame[] = []

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i]
    const trimmed = line.trim()

    // 闭合数组行
    if (trimmed === ']' || trimmed === '],') {
      const frame = stack.pop()
      if (frame) {
        const itemCount = i - frame.startLine - 1
        if (!frame.hasNested && itemCount > JSON_FOLD_ARRAY_LINE_THRESHOLD) {
          const sample1 = lines[frame.startLine + 1]?.trim().replace(/,$/, '') ?? ''
          const sample2 = lines[frame.startLine + 2]?.trim().replace(/,$/, '') ?? ''
          const previewItems = [sample1, sample2].filter(Boolean).join(', ')
          regions.push({
            id: `arr-${frame.startLine}`,
            kind: 'array',
            startLine: frame.startLine,
            endLine: i,
            indent: frame.indent,
            prefixBody: `${frame.prefixBody}[`,
            preview: previewItems ? `${previewItems}, …` : '…',
            summary: `共 ${itemCount.toLocaleString()} 项`,
            closingSuffix: trimmed,
          })
        }
      }
      continue
    }

    // 开启多行数组行(如 `"embedding": [` 或 `[`)
    if (trimmed === '[' || trimmed.endsWith(': [')) {
      for (const active of stack) active.hasNested = true
      const { indent, body } = splitLeadingIndent(line)
      const prefixBody = body.endsWith('[') ? body.slice(0, -1) : ''
      stack.push({
        startLine: i,
        indent,
        prefixBody,
        hasNested: false,
      })
      continue
    }

    // 数组内出现对象开始符 -> 属于对象数组(如 data / results),不纳入纯标量折叠
    if (stack.length > 0 && (trimmed === '{' || trimmed.endsWith(': {'))) {
      for (const active of stack) active.hasNested = true
      continue
    }

    // 超长单行字符串值(如 base64 向量或超长候选文档)
    if (line.length > JSON_FOLD_STRING_CHAR_THRESHOLD) {
      const parsed = parseLongKeyStringLine(line)
      if (parsed && parsed.rawValue.length > JSON_FOLD_STRING_CHAR_THRESHOLD) {
        const previewChars = parsed.rawValue.slice(0, 28)
        regions.push({
          id: `str-${i}`,
          kind: 'string',
          startLine: i,
          endLine: i,
          indent: parsed.indent,
          prefixBody: parsed.prefixBody,
          preview: `"${previewChars}…"`,
          summary: `共 ${parsed.rawValue.length.toLocaleString()} 字符`,
          closingSuffix: parsed.closingSuffix,
        })
      }
    }
  }

  return regions.sort((a, b) => a.startLine - b.startLine)
}

/** 按当前折叠集合构建用于渲染的可见行数组(保留完整 JSON 中的真实行号)。 */
export function buildDisplayJsonRows(
  lines: readonly string[],
  regions: readonly JsonFoldableRegion[],
  collapsedIds: ReadonlySet<string>,
): DisplayJsonRow[] {
  if (lines.length === 0) return []
  const regionByStart = new Map<number, JsonFoldableRegion>()
  for (const region of regions) {
    regionByStart.set(region.startLine, region)
  }

  const rows: DisplayJsonRow[] = []
  let idx = 0
  while (idx < lines.length) {
    const region = regionByStart.get(idx)
    if (region) {
      const collapsed = collapsedIds.has(region.id)
      const { indent, body } = splitLeadingIndent(lines[idx])
      rows.push({
        lineNumber: idx + 1,
        indent,
        body,
        fold: {
          id: region.id,
          kind: region.kind,
          collapsed,
          prefixBody: region.prefixBody,
          preview: region.preview,
          summary: region.summary,
          closingSuffix: region.closingSuffix,
        },
      })
      idx = collapsed ? region.endLine + 1 : idx + 1
      continue
    }
    const { indent, body } = splitLeadingIndent(lines[idx])
    rows.push({
      lineNumber: idx + 1,
      indent,
      body,
    })
    idx += 1
  }
  return rows
}

/** 判断超长单行是否为单个 `"key": "超长字符串"[,] ` 形态(如 base64 向量/长文档),实现 O(n) 极速高亮。 */
function tokenizeOversizedKeyStringLine(line: string): CodeToken[] | null {
  const parsed = parseLongKeyStringLine(line)
  if (!parsed) return null
  const tokens: CodeToken[] = []
  if (parsed.indent) tokens.push({ kind: 'plain', text: parsed.indent })
  const colonIdx = parsed.prefixBody.indexOf(':')
  if (colonIdx > 0) {
    tokens.push({ kind: 'attr', text: parsed.prefixBody.slice(0, colonIdx) })
    tokens.push({ kind: 'plain', text: parsed.prefixBody.slice(colonIdx) })
  } else if (parsed.prefixBody) {
    tokens.push({ kind: 'plain', text: parsed.prefixBody })
  }
  tokens.push({ kind: 'string', text: `"${parsed.rawValue}"` })
  if (parsed.closingSuffix) tokens.push({ kind: 'plain', text: parsed.closingSuffix })
  return tokens
}

function isIdentChar(ch: number): boolean {
  return (
    (ch >= 48 && ch <= 57) ||
    (ch >= 65 && ch <= 90) ||
    (ch >= 97 && ch <= 122) ||
    ch === 95 ||
    ch === 36
  )
}

function isDigit(ch: number): boolean {
  return ch >= 48 && ch <= 57
}

/** 尝试在 cursor 处匹配 JSON 数字字面量(支持负号、小数与科学计数法),失败返回 -1。 */
function matchJsonNumberEnd(line: string, cursor: number): number {
  const len = line.length
  let pos = cursor
  if (pos < len && line.charCodeAt(pos) === 45 /* - */) pos += 1
  if (pos >= len || !isDigit(line.charCodeAt(pos))) return -1

  if (line.charCodeAt(pos) === 48 /* 0 */) {
    pos += 1
  } else {
    while (pos < len && isDigit(line.charCodeAt(pos))) pos += 1
  }

  if (pos < len && line.charCodeAt(pos) === 46 /* . */) {
    pos += 1
    if (pos >= len || !isDigit(line.charCodeAt(pos))) return -1
    while (pos < len && isDigit(line.charCodeAt(pos))) pos += 1
  }

  if (pos < len && (line.charCodeAt(pos) === 101 /* e */ || line.charCodeAt(pos) === 69 /* E */)) {
    pos += 1
    if (pos < len && (line.charCodeAt(pos) === 43 /* + */ || line.charCodeAt(pos) === 45 /* - */)) {
      pos += 1
    }
    if (pos >= len || !isDigit(line.charCodeAt(pos))) return -1
    while (pos < len && isDigit(line.charCodeAt(pos))) pos += 1
  }

  if (pos < len && isIdentChar(line.charCodeAt(pos))) return -1
  return pos
}

/**
 * 线性 O(n) 单行 JSON 语法高亮分词器:
 * - 完整支持负数(-0.0456)、科学计数法(-1.2e-5)、true/false/null、属性键与字符串;
 * - 无正则回溯风险;
 * - 超长单行(>8000 字符)优先走单键值对快路径,否则整行 plain 防止海量 token DOM 节点。
 */
export function tokenizeJsonLine(line: string): CodeToken[] {
  if (!line) return []
  if (line.length > JSON_MAX_TOKENIZE_LINE_LENGTH) {
    return tokenizeOversizedKeyStringLine(line) ?? [{ kind: 'plain', text: line }]
  }

  const tokens: CodeToken[] = []
  const len = line.length
  let cursor = 0
  let plainStart = 0

  const flushPlain = (end: number) => {
    if (end > plainStart) {
      tokens.push({ kind: 'plain', text: line.slice(plainStart, end) })
    }
  }

  while (cursor < len) {
    const ch = line.charCodeAt(cursor)

    if (ch === 34 /* " */) {
      const strEnd = scanJsonStringEnd(line, cursor)
      if (strEnd > 0) {
        flushPlain(cursor)
        let lookahead = strEnd
        while (
          lookahead < len &&
          (line.charCodeAt(lookahead) === 32 || line.charCodeAt(lookahead) === 9)
        ) {
          lookahead += 1
        }
        const isKey = lookahead < len && line.charCodeAt(lookahead) === 58 /* : */
        tokens.push({ kind: isKey ? 'attr' : 'string', text: line.slice(cursor, strEnd) })
        cursor = strEnd
        plainStart = cursor
        continue
      }
    }

    if (
      (ch === 45 /* - */ || isDigit(ch)) &&
      (cursor === 0 || !isIdentChar(line.charCodeAt(cursor - 1)))
    ) {
      const numEnd = matchJsonNumberEnd(line, cursor)
      if (numEnd > 0) {
        flushPlain(cursor)
        tokens.push({ kind: 'number', text: line.slice(cursor, numEnd) })
        cursor = numEnd
        plainStart = cursor
        continue
      }
    }

    if (
      (ch === 116 /* t */ || ch === 102 /* f */ || ch === 110 /* n */) &&
      (cursor === 0 || !isIdentChar(line.charCodeAt(cursor - 1)))
    ) {
      const literal =
        line.startsWith('true', cursor)
          ? 'true'
          : line.startsWith('false', cursor)
            ? 'false'
            : line.startsWith('null', cursor)
              ? 'null'
              : null
      if (literal) {
        const end = cursor + literal.length
        if (end >= len || !isIdentChar(line.charCodeAt(end))) {
          flushPlain(cursor)
          tokens.push({ kind: 'number', text: literal })
          cursor = end
          plainStart = cursor
          continue
        }
      }
    }

    cursor += 1
  }

  flushPlain(len)
  return tokens
}
