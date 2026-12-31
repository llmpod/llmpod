/**
 * 启动命令模板工具(纯函数)。
 *
 * - 新建向导第三步:单向从参数区按 flag 名写入命令,手改命令不反写参数行。
 * - 管理端编辑部署抽屉:支持标准命令的双向即时同步(修改参数行局部更新命令并保留无关项与引号;
 *   手改标准命令反向解析回填参数行),遇到自定义入口/Shell/引号不配对时停用逐行映射保留原文。
 */
import { canonicalFlagName } from '../shared/paramSuggestions'

/** 平台托管占位符:由平台在部署期逐实例回填,参数区一律不写入(只能留在用户命令里) */
export const PLATFORM_PLACEHOLDERS = [
  '{model_path}',
  '{served_model_name}',
  '{port}',
  '{tp}',
  '{pp}',
  '{total_gpus}',
  '{nnodes}',
  '{node_rank}',
  '{master_addr}',
  '{master_port}',
  '{headless}',
  '{management_port}',
  '{metrics_port}',
  '{device_ids}',
  '{model_path_json}',
  '{served_model_name_json}',
] as const

/** 就绪探活用它分配服务端口:命令里必须保留,否则后端拒绝创建(422) */
export const PORT_PLACEHOLDER = '{port}'
/** vLLM 多机 worker 分片标记:多机命令里必须保留,否则后端拒绝创建(422) */
export const HEADLESS_PLACEHOLDER = '{headless}'

/** shell 运算符(管道/重定向/逻辑连接/命令分隔/命令替换):命中即整条命令交给 bash -c,参数区不做解析与写入 */
const SHELL_OPERATOR = /[|><;`]|&&|\|\||\$\(/

/** Python 解释器可执行名(支持带版本号与路径前缀) */
const PYTHON_BIN_REGEX = /^python3?(?:\.\d+)*$/

/** Python 解释器在 -m 之前可能出现的不带值短开关 */
const PYTHON_PRE_MODULE_FLAGS = new Set(['-u', '-O', '-OO', '-B', '-E', '-s', '-S', '-I', '-q'])

/** 带原文位置偏移的命令 token */
export interface CommandToken {
  /** 去除引号与转义后的逻辑值 */
  value: string
  /** 原始命令文本中的切片 */
  raw: string
  /** 起始字符下标(含) */
  start: number
  /** 结束字符下标(不含) */
  end: number
}

/** 从命令解析出的单条参数记录 */
export interface ParsedCommandFlag {
  /** 原始参数名(如 --max_num_seqs / --dtype) */
  rawName: string
  /** 规范参数名(_ 与 - 等价) */
  canonicalName: string
  /** 参数值;null 表示无值开关 */
  value: string | null
  /** 是否以 --key=value 形式书写 */
  inlineEquals: boolean
}

/** 提取命令路径的末段可执行名 */
function commandBasename(token: string): string {
  const normalized = token.replace(/\\/g, '/')
  const idx = normalized.lastIndexOf('/')
  return idx >= 0 ? normalized.slice(idx + 1) : normalized
}

/** 命令是否含 shell 运算符(命中时镜像入口不再沿用,也不再做参数区解析) */
export function hasShellSyntax(command: string): boolean {
  return SHELL_OPERATOR.test(command)
}

/**
 * 按空白拆分并尊重单/双引号,同时记录每个 token 在原文中的字符范围 [start, end):
 * - 双引号内反斜杠转义下一字符;
 * - 引号外反斜杠转义下一字符;
 * - 单引号内按字面值保留;
 * - 引号不配对返回 null(调用方据此停用逐行解析与写入)。
 */
export function tokenizeWithSpans(command: string): CommandToken[] | null {
  const tokens: CommandToken[] = []
  let current = ''
  let started = false
  let tokenStart = 0
  let quote: '"' | "'" | null = null

  for (let index = 0; index < command.length; index++) {
    const char = command[index]
    if (quote) {
      if (char === '\\' && quote === '"' && index + 1 < command.length) {
        current += command[++index]
        continue
      }
      if (char === quote) {
        quote = null
        continue
      }
      current += char
      continue
    }
    if (char === '\\' && index + 1 < command.length) {
      if (!started) {
        started = true
        tokenStart = index
      }
      current += command[++index]
      continue
    }
    if (char === '"' || char === "'") {
      if (!started) {
        started = true
        tokenStart = index
      }
      quote = char
      continue
    }
    if (/\s/.test(char)) {
      if (started) {
        tokens.push({
          value: current,
          raw: command.slice(tokenStart, index),
          start: tokenStart,
          end: index,
        })
        current = ''
        started = false
      }
      continue
    }
    if (!started) {
      started = true
      tokenStart = index
    }
    current += char
  }

  if (quote) return null
  if (started) {
    tokens.push({
      value: current,
      raw: command.slice(tokenStart, command.length),
      start: tokenStart,
      end: command.length,
    })
  }
  return tokens
}

/**
 * 按空白拆分并尊重单/双引号,返回去引号后的纯 token 数组。
 * 引号不配对返回 null(调用方据此禁用解析)。
 */
export function tokenize(command: string): string[] | null {
  const spans = tokenizeWithSpans(command)
  return spans ? spans.map((item) => item.value) : null
}

/** flag token 判定:`--flag` / `-f` 算 flag,单 `-`、`--` 与负数值(`-0.5`)不算 */
export function isFlagToken(token: string): boolean {
  if (token.length < 2 || !token.startsWith('-')) return false
  if (token === '--') return false
  if (token[1] === '-') return true
  return /^-[A-Za-z]/.test(token)
}

/** flag 的名称部分(`--k=v` → `--k`) */
export function flagName(token: string): string {
  const separator = token.indexOf('=')
  return separator > 0 ? token.slice(0, separator) : token
}

/**
 * 识别 Python 模块入口(`python3 [-u] -m <module>`):
 * 命中时返回 `{ moduleName, endIndex }`(endIndex 为模块名之后的下一个 token 下标);
 * 未命中返回 null。
 */
function parsePythonModuleEntry(tokens: string[]): { moduleName: string; endIndex: number } | null {
  if (!tokens.length) return null
  const bin = commandBasename(tokens[0]).toLowerCase()
  if (!PYTHON_BIN_REGEX.test(bin)) return null
  let index = 1
  while (index < tokens.length && PYTHON_PRE_MODULE_FLAGS.has(tokens[index])) {
    index += 1
  }
  if (tokens[index] !== '-m') return null
  const moduleName = tokens[index + 1]
  if (!moduleName || isFlagToken(moduleName) || moduleName === '--') return null
  return { moduleName, endIndex: index + 2 }
}

/**
 * 定位命令中「入口部分」结束后的下标(即启动参数 flag 开始扫描的位置):
 * - Python 模块入口(`python3 [-u] -m <module> ...`):跳过解释器、-m 与模块名,不把 -m 误判为业务参数;
 * - 普通入口(`vllm serve [model_pos] --flag ...` / `/opt/run vllm serve --flag ...`):取首个 flag 之前。
 */
export function findEntryEndIndex(tokens: string[]): number {
  const pyMod = parsePythonModuleEntry(tokens)
  if (pyMod) return pyMod.endIndex
  for (let index = 0; index < tokens.length; index++) {
    if (isFlagToken(tokens[index]) || tokens[index] === '--') return index
  }
  return tokens.length
}

/** 命令入口前缀(Python 模块入口包含 -m <module>,其余取首个 flag 之前;用于判定是否改掉了默认入口) */
export function entryPrefix(command: string): string {
  const tokens = tokenize(command) ?? []
  if (!tokens.length) return ''
  return tokens.slice(0, findEntryEndIndex(tokens)).join(' ')
}

/** 归一化引擎标识(兼容 vllm_omni / vllm-omni / llama.cpp 等写法) */
function normalizeEngineKey(engine: string | null | undefined): string {
  return (engine ?? '').trim().toLowerCase().replace(/_/g, '-')
}

/** 是否为 vLLM 家族引擎(vllm / vllm-omni) */
export function isVllmFamilyEngine(engine: string | null | undefined): boolean {
  const norm = normalizeEngineKey(engine)
  return norm === 'vllm' || norm === 'vllm-omni'
}

/**
 * 校验命令是否命中指定引擎的标准内置入口(vLLM / vLLM-Omni / SGLang / llama.cpp),
 * 正确处理 Python 模块入口与可执行入口,避免把后端无法逐项处理的自定义命令当成可拆分模板。
 */
export function matchesStandardEngineEntry(
  command: string,
  engine: string | null | undefined,
): boolean {
  const tokens = tokenize(command)
  if (!tokens || !tokens.length) return false
  const normEngine = normalizeEngineKey(engine)
  if (!normEngine) return false

  // 1. Python 模块入口:精确校验模块名,拒绝 python3 -m other_mod / python3 script.py / python3 -c ...
  const pyMod = parsePythonModuleEntry(tokens)
  if (pyMod) {
    const mod = pyMod.moduleName
    const next = tokens[pyMod.endIndex]
    // 模块名后若紧跟非 flag 位置参数(如自定义子命令),不属于标准模板
    if (next !== undefined && !isFlagToken(next) && next !== HEADLESS_PLACEHOLDER) {
      return false
    }
    if (normEngine === 'vllm') {
      return mod === 'vllm' || mod.startsWith('vllm.') || mod === 'vllm_omni' || mod.startsWith('vllm_omni.')
    }
    if (normEngine === 'vllm-omni') {
      return mod === 'vllm_omni' || mod.startsWith('vllm_omni.') || mod === 'vllm' || mod.startsWith('vllm.')
    }
    if (normEngine === 'sglang') {
      return mod === 'sglang.launch_server' || mod.startsWith('sglang.launch_server.')
    }
    return false
  }

  // python/python3 非 -m 形式(如 python3 custom.py / python3 -c "...")一律视为自定义入口
  const bin = commandBasename(tokens[0]).toLowerCase()
  if (PYTHON_BIN_REGEX.test(bin)) return false

  // 2. 可执行入口
  if (normEngine === 'vllm' || normEngine === 'vllm-omni') {
    let argsStart = -1
    if ((bin === 'vllm' || bin === 'vllm-omni') && tokens[1] === 'serve') {
      argsStart = 2
    } else if (bin === 'vllm' && tokens[1] === 'omni' && tokens[2] === 'serve') {
      argsStart = 3
    }
    if (argsStart < 0) return false
    // vllm serve / vllm-omni serve 允许 0 或 1 个位置参数(如 {model_path}),多于 1 个位置参数非标准
    let positional = 0
    for (let i = argsStart; i < tokens.length; i++) {
      if (isFlagToken(tokens[i]) || tokens[i] === HEADLESS_PLACEHOLDER) break
      if (tokens[i] === '--') return false
      positional += 1
      if (positional > 1) return false
    }
    return true
  }

  if (normEngine === 'sglang') {
    if (bin !== 'sglang' || tokens[1] !== 'serve') return false
    const next = tokens[2]
    return next === undefined || isFlagToken(next)
  }

  if (normEngine === 'llamacpp' || normEngine === 'llama.cpp' || normEngine === 'llama-cpp') {
    if (bin !== 'llama-server') return false
    const next = tokens[1]
    return next === undefined || isFlagToken(next)
  }

  return false
}

/**
 * 命令入口是否已改成别的程序(如 `myvllm xxxx`、`python3 -m custom_mod`、`bash -lc ...`)。
 * 判定:命中引擎内置标准入口,或与平台自动生成命令的入口前缀一致(如镜像自定义 wrapper entrypoint),
 * 即视为保留默认入口;否则为自定义入口(参数区停用逐行映射)。
 */
export function isCustomEntry(
  command: string,
  engine: string | null | undefined,
  platformCommand = '',
): boolean {
  const prefix = entryPrefix(command)
  if (!prefix) return false
  if (matchesStandardEngineEntry(command, engine)) return false
  const platformPrefix = entryPrefix(platformCommand)
  return !platformPrefix || prefix !== platformPrefix
}

/** 命令缺必需占位符等阻断项(非空即必须拦住提交,否则后端 422) */
export function commandPlaceholderIssues(
  command: string,
  nnodes: number | null | undefined,
  engine: string | null | undefined,
): string[] {
  const issues: string[] = []
  if (!command.includes(PORT_PLACEHOLDER)) {
    issues.push(
      `启动命令缺少 ${PORT_PLACEHOLDER} 占位符:平台按节点分配服务端口并据此探活,提交会被拒绝`,
    )
  }
  if ((nnodes ?? 1) > 1 && isVllmFamilyEngine(engine) && !command.includes(HEADLESS_PLACEHOLDER)) {
    issues.push(
      `多机 vLLM 命令缺少 ${HEADLESS_PLACEHOLDER} 占位符:worker 分片靠它注入 --headless,提交会被拒绝`,
    )
  }
  return issues
}

/**
 * 从标准启动命令解析出所有 flag 参数列表(按命令中出现顺序,支持 --key value、--key=value、
 * 无值开关和带引号的 JSON 值)。
 * - 自动跳过入口(含 python3 -m <module> 与 vllm serve 位置参数)与独立 {headless} 占位符;
 * - 引号不配对或含裸 `--` 分隔符时返回 null(由调用方停用逐行映射)。
 */
export function parseCommandFlags(command: string): ParsedCommandFlag[] | null {
  const spans = tokenizeWithSpans(command)
  if (!spans) return null
  const values = spans.map((item) => item.value)
  const start = findEntryEndIndex(values)
  const parsed: ParsedCommandFlag[] = []

  for (let index = start; index < values.length; index++) {
    const token = values[index]
    if (token === HEADLESS_PLACEHOLDER) continue
    if (token === '--') return null
    if (!isFlagToken(token)) continue

    const eqIndex = token.indexOf('=')
    if (eqIndex > 0) {
      const rawName = token.slice(0, eqIndex)
      const val = token.slice(eqIndex + 1)
      parsed.push({
        rawName,
        canonicalName: canonicalFlagName(rawName),
        value: val,
        inlineEquals: true,
      })
      continue
    }

    const next = values[index + 1]
    if (
      next !== undefined &&
      !isFlagToken(next) &&
      next !== '--' &&
      next !== HEADLESS_PLACEHOLDER
    ) {
      parsed.push({
        rawName: token,
        canonicalName: canonicalFlagName(token),
        value: next,
        inlineEquals: false,
      })
      index += 1
    } else {
      parsed.push({
        rawName: token,
        canonicalName: canonicalFlagName(token),
        value: null,
        inlineEquals: false,
      })
    }
  }
  return parsed
}

/** 单个 token 是否含平台托管占位符 */
function tokenHasPlaceholder(token: string): boolean {
  return PLATFORM_PLACEHOLDERS.some((placeholder) => token.includes(placeholder))
}

/** token 组里是否含平台托管占位符(参数区写入守卫:占位符只能留在用户命令里) */
function hasPlaceholder(tokens: string[]): boolean {
  return tokens.some(tokenHasPlaceholder)
}

/** token 不加引号就保不住完整性:空串、值内含空白/引号/反斜杠,或以注释符 # 开头(拼回后会被当注释吃掉) */
function tokenNeedsQuote(token: string): boolean {
  return token === '' || /[\s"'\\]/.test(token) || token.startsWith('#')
}

/**
 * token 拼回命令文本时的引号规则:不含空白/引号/反斜杠且不以 # 开头的 token(含裸占位符如
 * {model_path}/{port}/{headless} 及 $VAR)原样保留;含空白或引号的复合值(如带
 * {model_path_json}/{served_model_name_json} 或 --compilation-config 的 JSON 配置)
 * 整体包成单引号(值内单引号按 POSIX 写成 '\''),避免编辑往返中丢引号被拆碎。
 */
export function quoteToken(token: string): string {
  if (!tokenNeedsQuote(token)) return token
  return `'${token.replaceAll("'", "'\\''")}'`
}

/**
 * 按 flag 整组写入命令(新建向导第三步复用):
 * 1) 先移除 relatedFlags 的全部既有出现(`--k v` / `--k=v`,同 flag 多次只保留一个);
 * 2) 再把 group 插回首个被移除出现的位置,无命中则追加到末尾(保持原有顺序);
 * 3) group 为空 = 纯删除(如删掉一条参数行);
 * 4) 重拼时对需要引号的 token 恢复引号(quoteToken),值不在编辑往返中丢引号被拆碎。
 * 命令不可解析(引号不配对)或 group 含平台占位符时原样返回。
 */
export function writeFlagGroup(command: string, group: string[], relatedFlags: string[]): string {
  if (hasPlaceholder(group)) return command
  const tokens = tokenize(command)
  if (!tokens) return command
  const related = new Set(relatedFlags)
  const start = findEntryEndIndex(tokens)
  const out: string[] = tokens.slice(0, start)
  let inserted = false
  for (let index = start; index < tokens.length; index++) {
    const token = tokens[index]
    if (isFlagToken(token) && related.has(flagName(token))) {
      // `--k=v` 的值内联在 token 里;`--k v` 需连值一起吃掉,但不能吞掉独立平台占位符({headless})
      if (token.indexOf('=') < 0) {
        while (
          index + 1 < tokens.length &&
          !isFlagToken(tokens[index + 1]) &&
          tokens[index + 1] !== HEADLESS_PLACEHOLDER
        ) {
          index++
        }
      }
      if (!inserted) {
        out.push(...group)
        inserted = true
      }
      continue
    }
    out.push(token)
  }
  if (!inserted) out.push(...group)
  return out.map(quoteToken).join(' ')
}

/**
 * 按规范参数名(_ 与 - 等价)局部更新/删除命令中的 flag,严格保留所有无关项的原文、原始引号与换行:
 * - 命中首次出现时在原字符位置替换(group 为空则删除该片段及单侧多余空白);
 * - 若命令中存在同一参数多次出现,后续重复出现一并移除以防覆盖新值;
 * - 未命中且 group 非空时追加到命令末尾;
 * - 跳过命令入口(含 python3 -m <module> 的 -m);
 * - 命令引号不配对或 group 含平台占位符时原样返回。
 */
export function patchFlagGroupInCommand(
  command: string,
  group: string[],
  relatedFlags: string[],
): string {
  if (hasPlaceholder(group)) return command
  const spans = tokenizeWithSpans(command)
  if (!spans || !spans.length) return command

  const related = new Set(relatedFlags.map(canonicalFlagName).filter(Boolean))
  if (!related.size) return command

  const values = spans.map((item) => item.value)
  const start = findEntryEndIndex(values)
  const matches: Array<{ start: number; end: number }> = []

  for (let index = start; index < spans.length; index++) {
    const token = spans[index]
    if (token.value === '--') break
    if (!isFlagToken(token.value)) continue
    const canon = canonicalFlagName(flagName(token.value))
    if (!related.has(canon)) continue

    let end = token.end
    if (token.value.indexOf('=') < 0) {
      let nextIdx = index + 1
      while (
        nextIdx < spans.length &&
        !isFlagToken(spans[nextIdx].value) &&
        spans[nextIdx].value !== '--' &&
        spans[nextIdx].value !== HEADLESS_PLACEHOLDER
      ) {
        end = spans[nextIdx].end
        nextIdx += 1
      }
      index = nextIdx - 1
    }
    matches.push({ start: token.start, end })
  }

  const formattedGroup = group.map(quoteToken).join(' ')

  if (!matches.length) {
    if (!formattedGroup) return command
    const trimmedRight = command.replace(/\s+$/, '')
    return trimmedRight ? `${trimmedRight} ${formattedGroup}` : formattedGroup
  }

  // 从后往前应用片段替换/删除,保证前面片段的字符下标始终准确
  let result = command
  for (let i = matches.length - 1; i >= 0; i--) {
    const span = matches[i]
    const replacement = i === 0 ? formattedGroup : ''
    if (replacement) {
      result = result.slice(0, span.start) + replacement + result.slice(span.end)
    } else {
      // 删除片段并清理紧邻的一侧多余空白(尽量保留换行结构)
      let delStart = span.start
      let delEnd = span.end
      if (delStart > 0 && /[ \t]/.test(result[delStart - 1])) {
        while (delStart > 0 && /[ \t]/.test(result[delStart - 1])) delStart -= 1
      } else if (delEnd < result.length && /[ \t]/.test(result[delEnd])) {
        while (delEnd < result.length && /[ \t]/.test(result[delEnd])) delEnd += 1
      }
      result = result.slice(0, delStart) + result.slice(delEnd)
    }
  }
  return result.trim()
}
