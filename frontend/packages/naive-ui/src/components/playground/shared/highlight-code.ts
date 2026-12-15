import type { PlaygroundCodeLanguage } from '../types'

export type CodeTokenKind = 'plain' | 'comment' | 'string' | 'keyword' | 'number' | 'fn' | 'attr'

export interface CodeToken {
  kind: CodeTokenKind
  text: string
}

/**
 * 各语言的单遍词法正则(按优先级顺序匹配,避免关键词误伤字符串与注释内部):
 * 分组统一约定:
 * - comment: 注释
 * - key: JSON 属性键("model":) 或 CLI 参数(-H / -X / -d / -F) / 环境变量($VAR)
 * - string: 单双引号或反引号字符串
 * - keyword: 语言关键字 / curl 命令
 * - number: 数字与布尔/空值字面量
 * - fn: 函数/方法调用名或 HTTP 方法 / 类名
 */
const LANGUAGE_PATTERNS: Record<PlaygroundCodeLanguage, RegExp> = {
  js: /(?<comment>\/\/[^\n]*)|(?<key>"(?:\\.|[^"\\])*"(?=\s*:))|(?<string>`(?:\\.|[^`\\])*`|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(?<keyword>\b(?:import|from|export|const|let|var|await|async|for|of|in|if|else|while|break|return|new|try|catch)\b)|(?<number>\b(?:true|false|null|undefined|\d+(?:\.\d+)?)\b)|(?<fn>\b(?:OpenAI|Anthropic|FormData|TextDecoder|Promise|fetch|console|process|setTimeout|JSON)\b|\b[A-Za-z_$][\w$]*(?=\s*\())/g,
  json: /(?<key>"(?:\\.|[^"\\])*"(?=\s*:))|(?<string>"(?:\\.|[^"\\])*")|(?<number>\b(?:true|false|null|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\b)/g,
  python: /(?<comment>#[^\n]*)|(?<key>"(?:\\.|[^"\\])*"(?=\s*:))|(?<string>[fFrR]?"(?:\\.|[^"\\])*"|[fFrR]?'(?:\\.|[^'\\])*')|(?<keyword>\b(?:import|from|as|with|for|in|if|elif|else|while|break|return|def|class|and|or|not)\b)|(?<number>\b(?:True|False|None|\d+(?:\.\d+)?)\b)|(?<fn>\b(?:OpenAI|print|open)\b|\b[A-Za-z_]\w*(?=\s*\())/g,
  bash: /(?<comment>(?:^|\n)[ \t]*#[^\n]*)|(?<key>(?<!\S)-[A-Za-z-]+|\$[A-Z_][A-Z0-9_]*|"(?:\\.|[^"\\])*"(?=\s*:))|(?<string>"(?:\\.|[^"\\])*"|'(?:[^']|'\\'')*')|(?<keyword>\bcurl\b)|(?<fn>\b(?:POST|GET|PUT|DELETE|PATCH)\b)|(?<number>\b(?:true|false|null|\d+(?:\.\d+)?)\b)/g,
}

/** 拆解单段连续文本为带语义类型的 token 列表(不产生 HTML,可直接由 Vue 模板安全渲染)。 */
export function tokenizeCode(code: string, lang: PlaygroundCodeLanguage = 'js'): CodeToken[] {
  const source = LANGUAGE_PATTERNS[lang] ?? LANGUAGE_PATTERNS.js
  const regex = new RegExp(source.source, source.flags)
  const tokens: CodeToken[] = []
  let cursor = 0

  for (const match of code.matchAll(regex)) {
    const index = match.index ?? 0
    if (index > cursor) {
      tokens.push({ kind: 'plain', text: code.slice(cursor, index) })
    }
    const groups = match.groups ?? {}
    let kind: CodeTokenKind = 'plain'
    if (groups.comment !== undefined) kind = 'comment'
    else if (groups.key !== undefined) kind = 'attr'
    else if (groups.string !== undefined) kind = 'string'
    else if (groups.keyword !== undefined) kind = 'keyword'
    else if (groups.number !== undefined) kind = 'number'
    else if (groups.fn !== undefined) kind = 'fn'

    tokens.push({ kind, text: match[0] })
    cursor = index + match[0].length
  }

  if (cursor < code.length) {
    tokens.push({ kind: 'plain', text: code.slice(cursor) })
  }

  return tokens
}

/**
 * 将 token 流按换行符切分为逐行 token 数组,便于同时渲染行号与语法高亮。
 * 跨行 token(如 cURL 中以单引号包裹的多行 JSON)会被拆分到对应行内继续高亮。
 */
export function tokenizeCodeLines(
  code: string,
  lang: PlaygroundCodeLanguage = 'js',
): CodeToken[][] {
  // 对 bash 多行单引号 JSON 体做二次内部高亮,让 cURL 的 -d '{...}' 同样具备键值/字符串/数字色彩
  const rawTokens = tokenizeCode(code, lang)
  const expanded: CodeToken[] = []

  for (const token of rawTokens) {
    if (
      lang === 'bash' &&
      token.kind === 'string' &&
      token.text.startsWith("'{") &&
      token.text.endsWith("}'")
    ) {
      expanded.push({ kind: 'plain', text: "'" })
      expanded.push(...tokenizeCode(token.text.slice(1, -1), 'js'))
      expanded.push({ kind: 'plain', text: "'" })
    } else {
      expanded.push(token)
    }
  }

  const lines: CodeToken[][] = [[]]
  for (const token of expanded) {
    const parts = token.text.split('\n')
    parts.forEach((part, idx) => {
      if (idx > 0) lines.push([])
      if (part.length > 0) {
        lines[lines.length - 1].push({ kind: token.kind, text: part })
      }
    })
  }
  return lines
}
