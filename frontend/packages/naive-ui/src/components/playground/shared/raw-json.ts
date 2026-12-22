/** 原始请求 JSON 校验与解析结果。 */
export type RawJsonParseResult =
  | { ok: true; payload: Record<string, unknown> | null }
  | { ok: false; error: string }

/**
 * 解析「高级：原始请求 JSON」输入:
 * - 空白串视为未覆盖表单,返回 `{ ok: true, payload: null }`;
 * - 非法 JSON 或非普通对象(数组/原始值/null)返回 `{ ok: false, error }`.
 */
export function parseRawJsonPayload(rawText: string): RawJsonParseResult {
  const trimmed = rawText.trim()
  if (!trimmed) return { ok: true, payload: null }
  try {
    const parsed: unknown = JSON.parse(trimmed)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { ok: false, error: '请求体必须是 JSON 对象' }
    }
    return { ok: true, payload: parsed as Record<string, unknown> }
  } catch (error) {
    const message = error instanceof Error ? error.message : 'JSON 格式错误'
    return { ok: false, error: message }
  }
}
