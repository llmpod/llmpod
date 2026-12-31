// @unocss-include
/**
 * 推理启动参数补全(param_suggestions)共享模块:
 * 新建部署第三步与管理端编辑部署抽屉共用同一套候选解析、过滤、包含匹配与下拉渲染逻辑。
 * 顶部 @unocss-include 确保 render 中使用的 UnoCSS 工具类被正确提取。
 */
import { h, type VNode, type VNodeChild } from 'vue'

/** 参数名规范化(_ 与 - 等价,保留前导 - / --) */
export function canonicalFlagName(name: string): string {
  return name.trim().replace(/_/g, '-')
}

/** 结构化参数推荐项 */
export interface ParsedParamSuggestion {
  name: string
  canonicalName: string
  hint: string
  choices: string[]
  defaultValue: string
  /** 展开后的候选值列表:优先 choices,否则非空 default,均无为空数组(表示只填参数名) */
  values: string[]
}

/** 通用 AutoComplete 选项(兼容 naive-ui AutoComplete 索引签名与既有单测断言形状) */
export type ArgSuggestionOption = {
  label: string
  value: string
  render?: (info: { node: VNode; selected: boolean }) => VNodeChild
}

/** 编辑抽屉分栏补全选项:额外携带拆分好的参数名与值,选中后分别写入名称框和值框 */
export type SplitArgSuggestionOption = ArgSuggestionOption & {
  flagName: string
  argValue: string
}

/**
 * 解析后端下发的自由结构 param_suggestions({ name, hint, default, choices }):
 * name 缺失或空白的项跳过;choices 有值时逐值展开,否则取非空 default,都没有则 values 为空。
 */
export function parseParamSuggestions(
  suggestions: Record<string, unknown>[] | null | undefined,
): ParsedParamSuggestion[] {
  if (!suggestions?.length) return []
  const result: ParsedParamSuggestion[] = []
  for (const raw of suggestions) {
    const name = typeof raw.name === 'string' ? raw.name.trim() : ''
    if (!name) continue
    const hint = typeof raw.hint === 'string' && raw.hint.trim() ? raw.hint.trim() : ''
    const rawChoices = Array.isArray(raw.choices) ? raw.choices : []
    const choices = rawChoices
      .map((choice) => (choice === null || choice === undefined ? '' : String(choice).trim()))
      .filter(Boolean)
    const defaultValue =
      raw.default === null || raw.default === undefined ? '' : String(raw.default).trim()
    const values = choices.length ? choices : defaultValue ? [defaultValue] : []
    result.push({
      name,
      canonicalName: canonicalFlagName(name),
      hint,
      choices,
      defaultValue,
      values,
    })
  }
  return result
}

/** 构造带右侧 hint 的 AutoComplete 下拉渲染函数(基于原 node 重建以保留样式与点击行为) */
function createHintRender(hint: string): (info: { node: VNode; selected: boolean }) => VNodeChild {
  return (info) =>
    h(info.node.type as string, info.node.props, [
      info.node.children as VNodeChild,
      h('span', { class: 'z-1 ml-auto text-small text-secondary shrink-0 pl-[1rem]' }, hint),
    ])
}

/** 按排除集合过滤候选(统一 _ 和 -);返回剩余候选列表 */
export function filterParsedSuggestions(
  parsed: ParsedParamSuggestion[],
  excludedFlags?: Iterable<string>,
): ParsedParamSuggestion[] {
  if (!excludedFlags) return parsed
  const excluded = new Set<string>()
  for (const flag of excludedFlags) {
    const canon = canonicalFlagName(flag)
    if (canon) excluded.add(canon)
  }
  if (!excluded.size) return parsed
  return parsed.filter((item) => !excluded.has(item.canonicalName))
}

/**
 * 引擎推荐参数(param_suggestions) → 单栏 AutoComplete 选项(新建第三步与通用场景):
 * label/value 为纯参数行(`--flag value` 或 `--flag`),hint 仅在下拉右侧展示不参与填充。
 * 可选按 excludedFlags 排除受保护/已有参数,并按参数名或值做不区分大小写包含匹配。
 */
export function paramSuggestionOptions(
  suggestions: Record<string, unknown>[] | null | undefined,
  filter?: {
    excludedFlags?: Iterable<string>
    keyword?: string
  },
): ArgSuggestionOption[] {
  const parsed = filterParsedSuggestions(parseParamSuggestions(suggestions), filter?.excludedFlags)
  const keyword = (filter?.keyword ?? '').trim().toLowerCase()
  const options: ArgSuggestionOption[] = []

  for (const item of parsed) {
    const render = item.hint ? createHintRender(item.hint) : undefined
    const entries = item.values.length
      ? item.values.map((val) => ({ line: `${item.name} ${val}`, val }))
      : [{ line: item.name, val: '' }]

    for (const entry of entries) {
      if (
        keyword &&
        !item.name.toLowerCase().includes(keyword) &&
        !entry.val.toLowerCase().includes(keyword) &&
        !entry.line.toLowerCase().includes(keyword)
      ) {
        continue
      }
      options.push({
        label: entry.line,
        value: entry.line,
        ...(render ? { render } : {}),
      })
    }
  }
  return options
}

/**
 * 编辑抽屉参数名框 AutoComplete 候选:
 * - 聚焦即展示(空关键词出全部过滤后候选);
 * - 输入后按参数名或值不区分大小写包含匹配;
 * - choices 逐值展开,无选项用 default,均无只填参数名;
 * - hint 仅在下拉内展示;
 * - 每项附带 flagName/argValue 供选中后分栏写入。
 */
export function buildEditArgNameSuggestions(
  parsed: ParsedParamSuggestion[],
  keyword: string,
  excludedFlags?: Iterable<string>,
): SplitArgSuggestionOption[] {
  const filtered = filterParsedSuggestions(parsed, excludedFlags)
  const normalizedKeyword = keyword.trim().toLowerCase()
  const options: SplitArgSuggestionOption[] = []

  for (const item of filtered) {
    const render = item.hint ? createHintRender(item.hint) : undefined
    const entries = item.values.length
      ? item.values.map((val) => ({ label: `${item.name} ${val}`, val }))
      : [{ label: item.name, val: '' }]

    for (const entry of entries) {
      if (
        normalizedKeyword &&
        !item.name.toLowerCase().includes(normalizedKeyword) &&
        !entry.val.toLowerCase().includes(normalizedKeyword) &&
        !entry.label.toLowerCase().includes(normalizedKeyword)
      ) {
        continue
      }
      options.push({
        label: entry.label,
        value: entry.label,
        flagName: item.name,
        argValue: entry.val,
        ...(render ? { render } : {}),
      })
    }
  }
  return options
}

/**
 * 编辑抽屉参数值框 AutoComplete 候选:
 * 根据当前行参数名(统一 _ 和 -)查找对应 choices / default 候选值;
 * 当输入为空或正好等于已有候选值时展示全部可选值(便于直接切换),否则按不区分大小写包含匹配;
 * 始终保留手输自由度。
 */
export function buildEditArgValueSuggestions(
  parsed: ParsedParamSuggestion[],
  flagName: string,
  currentValue: string,
): ArgSuggestionOption[] {
  const canon = canonicalFlagName(flagName)
  if (!canon) return []
  const matched = parsed.find((item) => item.canonicalName === canon)
  if (!matched || !matched.values.length) return []

  const keyword = currentValue.trim().toLowerCase()
  const isExactChoice = matched.values.some((val) => val.toLowerCase() === keyword)
  const list =
    !keyword || isExactChoice
      ? matched.values
      : matched.values.filter((val) => val.toLowerCase().includes(keyword))

  return list.map((val) => ({ label: val, value: val }))
}
