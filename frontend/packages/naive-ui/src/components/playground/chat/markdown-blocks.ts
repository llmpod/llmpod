import DOMPurify from 'dompurify'
import { Marked, type Token, type Tokens, type TokensList } from 'marked'
import { tokenizeCodeLines, type CodeToken } from '../shared/highlight-code'
import type { PlaygroundCodeLanguage } from '../types'

// 组件库内共享单一只读实例,避免每条消息重复构造词法/语法规则表,也不污染全局 marked 配置
const sharedMarked = new Marked({ gfm: true, breaks: true })

// 模块级注册一次:消毒后链接统一新窗口打开(hook 在属性过滤之后执行,不会被清除)
if (typeof window !== 'undefined') {
  DOMPurify.addHook('afterSanitizeAttributes', (node) => {
    if (node.tagName === 'A' && node.getAttribute('href')) {
      node.setAttribute('target', '_blank')
      node.setAttribute('rel', 'noopener noreferrer')
    }
  })
}

export interface MarkdownCodeBlock {
  type: 'code'
  raw: string
  /** 原始围栏语言标识(用于顶栏标签展示,如 ts / python / bash) */
  lang: string
  /** 代码原文(一键复制用) */
  code: string
  /** 逐行词法高亮结果 */
  lines: CodeToken[][]
}

export interface MarkdownHtmlBlock {
  type: 'html'
  raw: string
  /** DOMPurify 消毒后的安全 HTML */
  html: string
}

export type MarkdownBlock = MarkdownCodeBlock | MarkdownHtmlBlock

const LANG_ALIAS_MAP: Record<string, PlaygroundCodeLanguage> = {
  js: 'js',
  javascript: 'js',
  jsx: 'js',
  ts: 'js',
  typescript: 'js',
  tsx: 'js',
  mjs: 'js',
  cjs: 'js',
  json: 'json',
  jsonc: 'json',
  py: 'python',
  python: 'python',
  python3: 'python',
  sh: 'bash',
  bash: 'bash',
  shell: 'bash',
  zsh: 'bash',
  curl: 'bash',
}

/** 映射 Markdown 代码围栏语言名到轻量词法高亮器支持的语言;未支持语言返回 null(按纯文本展示)。 */
export function normalizeCodeLang(rawLang?: string): PlaygroundCodeLanguage | null {
  if (!rawLang) return null
  const normalized = rawLang.trim().toLowerCase().split(/\s+/)[0] ?? ''
  return LANG_ALIAS_MAP[normalized] ?? null
}

/** 统计行首 ``` / ~~~ 围栏数量(零数组分配扫描),奇数表示代码块未闭合。 */
export function completeUnclosedFence(text: string): string {
  const fenceRe = /^[ \t]*(?:```|~~~)/gm
  let fenceCount = 0
  while (fenceRe.exec(text) !== null) fenceCount += 1
  return fenceCount % 2 === 1 ? `${text}\n\`\`\`` : text
}

function buildCodeLines(code: string, lang: string): CodeToken[][] {
  const highlightLang = normalizeCodeLang(lang)
  if (highlightLang) return tokenizeCodeLines(code, highlightLang)
  return code.split('\n').map((line) => (line.length > 0 ? [{ kind: 'plain', text: line }] : []))
}

function parseTokenToHtml(token: Token, links: TokensList['links']): string {
  const slice = [token] as TokensList
  slice.links = links
  const rawHtml = sharedMarked.parser(slice)
  if (!rawHtml) return ''
  return DOMPurify.sanitize(rawHtml)
}

/**
 * 将 Markdown 拆分为顶层渲染块(普通 HTML 块 + 独立代码块),并复用未变化的先前块实例:
 * - 流式输出期间,前面已闭合的段落/代码块保持同一对象引用与 DOM 节点,用户划词选中不会被后续 chunk 打断;
 * - 避免每次 SSE 增量都对全文重复 marked.parse + DOMPurify.sanitize + 语法高亮。
 */
export function parseMarkdownBlocks(
  source: string,
  streaming = false,
  prevBlocks?: readonly MarkdownBlock[],
): MarkdownBlock[] {
  if (!source) return []
  const text = streaming ? completeUnclosedFence(source) : source
  const tokens = sharedMarked.lexer(text)
  const hasLinks = Object.keys(tokens.links).length > 0
  const blocks: MarkdownBlock[] = []

  for (const token of tokens) {
    if (token.type === 'space' || token.type === 'def') continue
    const blockIndex = blocks.length
    const prev = !hasLinks ? prevBlocks?.[blockIndex] : undefined
    if (prev && prev.raw === token.raw) {
      blocks.push(prev)
      continue
    }

    if (token.type === 'code') {
      const codeToken = token as Tokens.Code
      const lang = (codeToken.lang ?? '').trim().split(/\s+/)[0] ?? ''
      blocks.push({
        type: 'code',
        raw: codeToken.raw,
        lang,
        code: codeToken.text,
        lines: buildCodeLines(codeToken.text, lang),
      })
      continue
    }

    const html = parseTokenToHtml(token, tokens.links)
    if (html) {
      blocks.push({
        type: 'html',
        raw: token.raw,
        html,
      })
    }
  }

  return blocks
}
