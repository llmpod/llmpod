import { isHttpError } from '@repo/http-client'
import type { UserInfoData } from '@/api/auth'
import type {
  DeploymentEditConfigOut,
  DeploymentEditInspectOut,
  DeploymentEditInspectPayload,
  DeploymentEditSubmitOut,
  DeploymentStatus,
  ModelDeploymentOut,
} from '@/api/deployment'
import { PLATFORM_PLACEHOLDERS } from '../create-wizard/commandTemplate'

/** 读取编辑部署配置所需权限码 */
export const PERM_DEPLOYMENT_READ = 'platform:model_deployment:read'
/** 编辑部署预检与提交所需权限码 */
export const PERM_DEPLOYMENT_UPDATE = 'platform:model_deployment:update'

/** 自动预检防抖时长(毫秒):停止修改 350ms 后自动调用 POST /edit/inspect */
export const EDIT_INSPECT_DEBOUNCE_MS = 350

/** 显存占比步长 */
export const GPU_UTIL_STEP = 0.05

/** 最大上下文快捷选项(1K 按 1024 tokens 换算) */
export const MAX_MODEL_LEN_PRESETS = [
  { label: '4K', value: 4 * 1024 },
  { label: '8K', value: 8 * 1024 },
  { label: '16K', value: 16 * 1024 },
  { label: '32K', value: 32 * 1024 },
  { label: '64K', value: 64 * 1024 },
  { label: '128K', value: 128 * 1024 },
] as const

/** 启动参数名校验正则(保留前导 - 或 --) */
const ARG_NAME_REGEX = /^--?[a-zA-Z0-9][a-zA-Z0-9_.-]*$/

/** 环境变量名校验正则 */
const ENV_NAME_REGEX = /^[A-Za-z_][A-Za-z0-9_]*$/

/** 禁止增改或删除的受保护环境变量全集 */
export const PROTECTED_ENV_NAMES = new Set<string>([
  // 设备可见性
  'CUDA_VISIBLE_DEVICES',
  'NVIDIA_VISIBLE_DEVICES',
  'HIP_VISIBLE_DEVICES',
  'ROCR_VISIBLE_DEVICES',
  'ASCEND_VISIBLE_DEVICES',
  'ASCEND_RT_VISIBLE_DEVICES',
  'GPU_DEVICE_ORDINAL',
  // 分布式通信
  'RANK',
  'LOCAL_RANK',
  'WORLD_SIZE',
  'MASTER_ADDR',
  'MASTER_PORT',
  'NCCL_SOCKET_IFNAME',
  'GLOO_SOCKET_IFNAME',
  // 引擎运行环境
  'VLLM_HOST_IP',
  'VLLM_PORT',
  'VLLM_USE_V1',
])

/** 受保护的环境变量前缀(llama.cpp 平台参数映射) */
export const PROTECTED_ENV_PREFIXES = ['LLAMA_ARG_'] as const

/** 须走「最大上下文长度」专用字段的引擎参数(规范名,_ 与 - 等价) */
const DEDICATED_CONTEXT_ARGS = new Set<string>([
  '--max-model-len',
  '--context-length',
  '--ctx-size',
])

/** 须走「KV 缓存精度」专用字段的引擎参数(规范名) */
const DEDICATED_KV_ARGS = new Set<string>([
  '--kv-cache-dtype',
  '--cache-type-k',
  '-ctk',
  '--cache-type-v',
  '-ctv',
])

/** 须走「显存占比」专用字段的引擎参数(规范名) */
const DEDICATED_GPU_UTIL_ARGS = new Set<string>([
  '--gpu-memory-utilization',
  '--mem-fraction-static',
])

/** 明确受平台托管或禁止原地编辑的启动参数(规范名);引擎额外保护项由预检进一步校验 */
const PLATFORM_MANAGED_ARGS = new Set<string>([
  '--model',
  '--model-path',
  '--served-model-name',
  '--host',
  '--port',
  '--tensor-parallel-size',
  '--pipeline-parallel-size',
  '--data-parallel-size',
  '--tp-size',
  '--pp-size',
  '--tp',
  '--pp',
  '--nnodes',
  '--node-rank',
  '--master-addr',
  '--master-port',
  '--kv-cache-memory-bytes',
  '--cpu-offload-gb',
  '--kv-offloading-size',
])

/** 启动参数草稿行 */
export interface EditArgRow {
  id: number
  name: string
  /** 空字符串表示无值开关(提交时转为 null),非空字符串原样保留 */
  value: string
}

/** 环境变量草稿行 */
export interface EditEnvRow {
  id: number
  name: string
  /** 原样保留;空字符串表示保留变量并设为空字符串 */
  value: string
  /** 是否明文查看变量值(默认 false 遮蔽) */
  revealed: boolean
}

/** 编辑部署草稿状态 */
export interface EditDeploymentDraft {
  max_model_len: number | null
  kv_cache_dtype: string | null
  gpu_memory_utilization: number | null
  args: EditArgRow[]
  env: EditEnvRow[]
}

/** KV 缓存精度下拉选项 */
export interface KvSelectOption {
  label: string
  value: string
  legacy?: boolean
}

/** 草稿校验与增量 diff 评估结果 */
export interface EditDraftEvaluation {
  valid: boolean
  hasChanges: boolean
  errors: string[]
  fieldErrors: {
    max_model_len?: string
    kv_cache_dtype?: string
    gpu_memory_utilization?: string
  }
  argRowErrors: Record<number, string>
  envRowErrors: Record<number, string>
  removedProtectedErrors: string[]
  argsChanged: boolean
  envChanged: boolean
  payload: DeploymentEditInspectPayload
  /** 与 payload 严格对应的稳定签名,用于核对提交前改动与最新预检一致 */
  signature: string
}

/** 预检摘要:变更对比项 */
export interface InspectSpecChange {
  label: string
  before: string
  after: string
}

/** 预检摘要:GPU 显存对照行 */
export interface InspectGpuVramRow {
  uuid: string
  requiredGb: number | null
  requiredText: string
  reservedGb: number | null
  reservedText: string
  overReserved: boolean
}

/** 预检摘要:CPU 预留内存行 */
export interface InspectCpuRamRow {
  nodeId: string
  reservedRamGb: number
  reservedRamText: string
}

/** 预检结果视图模型 */
export interface EditInspectSummary {
  changedSpecs: InspectSpecChange[]
  showKvCache: boolean
  kvCacheText: string
  gpuRows: InspectGpuVramRow[]
  cpuRows: InspectCpuRamRow[]
  rescheduleOnSubmit: boolean
  warnings: string[]
}

let rowIdSeed = 1
/** 生成草稿行唯一 id(稳定用于 v-for key 与行级报错映射) */
export function nextEditRowId(): number {
  const id = rowIdSeed
  rowIdSeed += 1
  return id
}

/**
 * 解析当前用户是否具备编辑部署权限:
 * - 超管直接放行;
 * - 若用户信息含 permissions 数组,须同时包含 platform:model_deployment:read 与 platform:model_deployment:update;
 * - 若 /auth/me 未下发 permissions 数组,前端不误拦(后端接口最终校验并在 403 时提示)。
 */
export function canEditDeploymentPermission(
  userInfo?: Pick<UserInfoData, 'is_superuser' | 'permissions'> | null,
): boolean {
  if (!userInfo || userInfo.is_superuser) return true
  if (!Array.isArray(userInfo.permissions)) return true
  return (
    userInfo.permissions.includes(PERM_DEPLOYMENT_READ) &&
    userInfo.permissions.includes(PERM_DEPLOYMENT_UPDATE)
  )
}

/**
 * 判断部署是否提供编辑入口:
 * 仅 stopped / failed 且 stop_pending !== true 且具备编辑权限时可用。
 */
export function isDeploymentEditable(
  record: Pick<ModelDeploymentOut, 'status' | 'stop_pending'> | null | undefined,
  userInfo?: Pick<UserInfoData, 'is_superuser' | 'permissions'> | null,
): boolean {
  if (!record) return false
  if (record.status !== 'stopped' && record.status !== 'failed') return false
  if (record.stop_pending === true) return false
  return canEditDeploymentPermission(userInfo)
}

/** 列表/详情编辑入口按钮文案 */
export function editActionLabel(
  status: DeploymentStatus | string | undefined,
  context: 'list' | 'detail',
): string {
  if (context === 'detail' && status === 'failed') return '修改配置并重试'
  return '编辑部署'
}

/** 抽屉主提交按钮文案 */
export function editSubmitLabel(
  status: DeploymentStatus | string | undefined,
  hasWarnings: boolean,
): string {
  if (hasWarnings) return '强制部署'
  return status === 'failed' ? '保存并重试' : '保存并启动'
}

/** 参数名规范化(_ 与 - 等价,保留前导 - / --) */
export function canonicalArgName(name: string): string {
  return name.trim().replace(/_/g, '-')
}

/** 环境变量名是否受平台保护 */
export function isProtectedEnvName(name: string): boolean {
  if (PROTECTED_ENV_NAMES.has(name)) return true
  return PROTECTED_ENV_PREFIXES.some((prefix) => name.startsWith(prefix))
}

/** 显存占比是否可编辑(GET /edit 返回数值时可改,null 不可改) */
export function isGpuUtilEditable(config: DeploymentEditConfigOut | null | undefined): boolean {
  return (
    typeof config?.gpu_memory_utilization === 'number' &&
    Number.isFinite(config.gpu_memory_utilization)
  )
}

/** KV 缓存精度是否可编辑(kv_options 非空对象时可改) */
export function isKvDtypeEditable(config: DeploymentEditConfigOut | null | undefined): boolean {
  return Boolean(config?.kv_options && Object.keys(config.kv_options).length > 0)
}

/** 归一化基准 KV 精度值(当 kv_options 含空串键且后端返回 null 时对齐为空串默认项) */
export function normalizeBaselineKvValue(config: DeploymentEditConfigOut): string | null {
  const options = config.kv_options ?? {}
  if (config.kv_cache_dtype === null || config.kv_cache_dtype === undefined) {
    return Object.prototype.hasOwnProperty.call(options, '') ? '' : null
  }
  return config.kv_cache_dtype
}

/**
 * 构建 KV 精度下拉选项:
 * 旧部署当前值不在 kv_options 中时,保留该历史值作为首项展示,未改动时不提交该字段。
 */
export function buildKvSelectOptions(config: DeploymentEditConfigOut): KvSelectOption[] {
  const optionsMap = config.kv_options ?? {}
  const list: KvSelectOption[] = Object.entries(optionsMap).map(([value, label]) => ({
    label: label || (value === '' ? '默认' : value),
    value,
  }))
  const current = normalizeBaselineKvValue(config)
  if (current !== null && !Object.prototype.hasOwnProperty.call(optionsMap, current)) {
    list.unshift({
      label: `${current}（当前值）`,
      value: current,
      legacy: true,
    })
  }
  return list
}

/** 根据 GET /edit 响应构造独立编辑草稿 */
export function createEditDraft(config: DeploymentEditConfigOut): EditDeploymentDraft {
  return {
    max_model_len: config.max_model_len ?? null,
    kv_cache_dtype: normalizeBaselineKvValue(config),
    gpu_memory_utilization: isGpuUtilEditable(config) ? config.gpu_memory_utilization : null,
    args: Object.entries(config.args ?? {}).map(([name, value]) => ({
      id: nextEditRowId(),
      name,
      value: value === null || value === undefined ? '' : String(value),
    })),
    env: Object.entries(config.env ?? {}).map(([name, value]) => ({
      id: nextEditRowId(),
      name,
      value: value === null || value === undefined ? '' : String(value),
      revealed: false,
    })),
  }
}

/** 检查变动过的启动参数是否命中专用字段或平台托管项 */
function restrictedArgError(canonicalName: string, rawName: string, engine?: string): string | null {
  if (
    DEDICATED_CONTEXT_ARGS.has(canonicalName) ||
    (canonicalName === '-c' && engine === 'llamacpp')
  ) {
    return `参数「${rawName}」对应最大上下文长度，请使用上方的专用字段修改`
  }
  if (DEDICATED_KV_ARGS.has(canonicalName)) {
    return `参数「${rawName}」对应 KV 缓存精度，请使用上方的专用字段修改`
  }
  if (DEDICATED_GPU_UTIL_ARGS.has(canonicalName)) {
    return `参数「${rawName}」对应显存占比，请使用上方的专用字段修改`
  }
  if (PLATFORM_MANAGED_ARGS.has(canonicalName)) {
    return `参数「${rawName}」为平台托管或禁止编辑项，不能通过启动参数修改`
  }
  return null
}

/** 构建增量请求的稳定签名(键名与数组排序后序列化,用于提交前一致性核对) */
export function serializeEditPayload(payload: DeploymentEditInspectPayload): string {
  const ordered: Record<string, unknown> = { version: payload.version }
  if (payload.max_model_len !== undefined) ordered.max_model_len = payload.max_model_len
  if (payload.kv_cache_dtype !== undefined) ordered.kv_cache_dtype = payload.kv_cache_dtype
  if (payload.gpu_memory_utilization !== undefined) {
    ordered.gpu_memory_utilization = payload.gpu_memory_utilization
  }
  if (payload.set_args !== undefined) {
    ordered.set_args = Object.fromEntries(
      Object.entries(payload.set_args).sort(([a], [b]) => a.localeCompare(b)),
    )
  }
  if (payload.remove_args !== undefined) {
    ordered.remove_args = [...payload.remove_args].sort((a, b) => a.localeCompare(b))
  }
  if (payload.env !== undefined) {
    ordered.env = Object.fromEntries(
      Object.entries(payload.env).sort(([a], [b]) => a.localeCompare(b)),
    )
  }
  return JSON.stringify(ordered)
}

/**
 * 校验编辑草稿并计算相对基准配置的最小增量请求:
 * - 未做修改或全部改回原值 → hasChanges=false;
 * - 任一输入非法 → valid=false 并给出具体字段/行级错误;
 * - 只输出本次变化的六个增量字段与原 version,不回传 GET /edit 原始只读字段。
 */
export function evaluateEditDraft(
  baseline: DeploymentEditConfigOut,
  draft: EditDeploymentDraft,
  engine?: string,
): EditDraftEvaluation {
  const fieldErrors: EditDraftEvaluation['fieldErrors'] = {}
  const argRowErrors: Record<number, string> = {}
  const envRowErrors: Record<number, string> = {}
  const removedProtectedErrors: string[] = []
  const errors: string[] = []

  const payload: DeploymentEditInspectPayload = {
    version: baseline.version,
  }

  // 1. 最大上下文长度
  if (baseline.supports_context) {
    const draftLen = draft.max_model_len
    const baseLen = baseline.max_model_len ?? null
    if (draftLen === null || draftLen === undefined) {
      if (baseLen !== null) {
        fieldErrors.max_model_len = '最大上下文长度设定后不能清空，请输入正整数'
        errors.push(fieldErrors.max_model_len)
      }
    } else if (
      typeof draftLen !== 'number' ||
      !Number.isFinite(draftLen) ||
      !Number.isInteger(draftLen) ||
      draftLen <= 0
    ) {
      fieldErrors.max_model_len = '最大上下文长度必须为正整数'
      errors.push(fieldErrors.max_model_len)
    } else if (draftLen !== baseLen) {
      payload.max_model_len = draftLen
    }
  }

  // 2. KV 缓存精度
  if (isKvDtypeEditable(baseline)) {
    const baseKv = normalizeBaselineKvValue(baseline)
    const draftKv = draft.kv_cache_dtype
    if (draftKv !== baseKv) {
      if (
        draftKv === null ||
        draftKv === undefined ||
        !Object.prototype.hasOwnProperty.call(baseline.kv_options, draftKv)
      ) {
        fieldErrors.kv_cache_dtype = '请选择有效的 KV 缓存精度选项'
        errors.push(fieldErrors.kv_cache_dtype)
      } else {
        payload.kv_cache_dtype = draftKv
      }
    }
  }

  // 3. 显存占比
  if (isGpuUtilEditable(baseline)) {
    const baseUtil = baseline.gpu_memory_utilization as number
    const draftUtil = draft.gpu_memory_utilization
    if (draftUtil === null || draftUtil === undefined) {
      fieldErrors.gpu_memory_utilization = '显存占比不能为空，请输入大于 0 且不超过 1 的小数'
      errors.push(fieldErrors.gpu_memory_utilization)
    } else if (
      typeof draftUtil !== 'number' ||
      !Number.isFinite(draftUtil) ||
      draftUtil <= 0 ||
      draftUtil > 1
    ) {
      fieldErrors.gpu_memory_utilization = '显存占比必须大于 0 且不超过 1'
      errors.push(fieldErrors.gpu_memory_utilization)
    } else if (Math.abs(draftUtil - baseUtil) >= 1e-9) {
      // 消除 0.05 步进产生的浮点尾数噪声(如 0.8 + 0.05 = 0.8500000000000001)
      payload.gpu_memory_utilization = Number(draftUtil.toPrecision(12))
    }
  }

  // 4. 启动参数(set_args / remove_args)
  const baseArgsByCanon = new Map<string, { rawName: string; value: string | null }>()
  for (const [rawName, rawVal] of Object.entries(baseline.args ?? {})) {
    baseArgsByCanon.set(canonicalArgName(rawName), {
      rawName,
      value: rawVal === null || rawVal === undefined ? null : String(rawVal),
    })
  }

  const seenArgCanon = new Map<string, number>()
  const setArgs: Record<string, string | null> = {}
  const removeArgs: string[] = []

  for (const row of draft.args) {
    const trimmedName = row.name.trim()
    if (!trimmedName) {
      argRowErrors[row.id] = '启动参数名不能为空'
      errors.push(argRowErrors[row.id])
      continue
    }
    if (!ARG_NAME_REGEX.test(trimmedName)) {
      argRowErrors[row.id] = `启动参数名「${trimmedName}」格式无效，须以 - 或 -- 开头且仅含字母、数字、_、.、-`
      errors.push(argRowErrors[row.id])
      continue
    }

    const canon = canonicalArgName(trimmedName)
    const existingRowId = seenArgCanon.get(canon)
    if (existingRowId !== undefined) {
      const dupMsg = `启动参数名「${trimmedName}」在组内重复（_ 与 - 等价）`
      argRowErrors[row.id] = dupMsg
      if (!argRowErrors[existingRowId]) {
        argRowErrors[existingRowId] = dupMsg
      }
      errors.push(dupMsg)
      continue
    }
    seenArgCanon.set(canon, row.id)

    // 值保留原样;空串映射为 null(无值开关)
    const normalizedVal: string | null = row.value === '' ? null : row.value
    if (normalizedVal !== null) {
      if (normalizedVal.startsWith('-')) {
        argRowErrors[row.id] = `启动参数「${trimmedName}」的值不能以 - 开头`
        errors.push(argRowErrors[row.id])
        continue
      }
      if (normalizedVal.includes('\0')) {
        argRowErrors[row.id] = `启动参数「${trimmedName}」的值不能包含空字符`
        errors.push(argRowErrors[row.id])
        continue
      }
      const hitPlaceholder = PLATFORM_PLACEHOLDERS.find((token) => normalizedVal.includes(token))
      if (hitPlaceholder) {
        argRowErrors[row.id] = `启动参数「${trimmedName}」的值不能包含平台占位符 ${hitPlaceholder}`
        errors.push(argRowErrors[row.id])
        continue
      }
    }

    const baseEntry = baseArgsByCanon.get(canon)
    const unchanged =
      baseEntry !== undefined &&
      baseEntry.rawName === trimmedName &&
      baseEntry.value === normalizedVal
    if (!unchanged) {
      const restricted = restrictedArgError(canon, trimmedName, engine)
      if (restricted) {
        argRowErrors[row.id] = restricted
        errors.push(restricted)
        continue
      }
      setArgs[trimmedName] = normalizedVal
    }
  }

  for (const [canon, baseEntry] of baseArgsByCanon.entries()) {
    if (!seenArgCanon.has(canon)) {
      const restricted = restrictedArgError(canon, baseEntry.rawName, engine)
      if (restricted) {
        removedProtectedErrors.push(restricted)
        errors.push(restricted)
      } else {
        removeArgs.push(baseEntry.rawName)
      }
    }
  }

  if (Object.keys(setArgs).length > 0) payload.set_args = setArgs
  if (removeArgs.length > 0) payload.remove_args = removeArgs

  // 5. 环境变量(env 增量)
  const baseEnv = baseline.env ?? {}
  const seenEnvNames = new Map<string, number>()
  const envDiff: Record<string, string | null> = {}

  for (const row of draft.env) {
    const trimmedName = row.name.trim()
    if (!trimmedName) {
      envRowErrors[row.id] = '环境变量名不能为空'
      errors.push(envRowErrors[row.id])
      continue
    }
    if (!ENV_NAME_REGEX.test(trimmedName)) {
      envRowErrors[row.id] = `环境变量名「${trimmedName}」格式无效，须以字母或下划线开头且仅含字母、数字、下划线`
      errors.push(envRowErrors[row.id])
      continue
    }
    const existingRowId = seenEnvNames.get(trimmedName)
    if (existingRowId !== undefined) {
      const dupMsg = `环境变量名「${trimmedName}」在组内重复`
      envRowErrors[row.id] = dupMsg
      if (!envRowErrors[existingRowId]) {
        envRowErrors[existingRowId] = dupMsg
      }
      errors.push(dupMsg)
      continue
    }
    seenEnvNames.set(trimmedName, row.id)

    if (row.value.includes('\0')) {
      envRowErrors[row.id] = `环境变量「${trimmedName}」的值不能包含空字符`
      errors.push(envRowErrors[row.id])
      continue
    }

    const inBase = Object.prototype.hasOwnProperty.call(baseEnv, trimmedName)
    const unchanged = inBase && baseEnv[trimmedName] === row.value
    if (!unchanged) {
      if (isProtectedEnvName(trimmedName)) {
        envRowErrors[row.id] = `环境变量「${trimmedName}」受平台保护，禁止增改或删除`
        errors.push(envRowErrors[row.id])
        continue
      }
      envDiff[trimmedName] = row.value
    }
  }

  for (const baseKey of Object.keys(baseEnv)) {
    if (!seenEnvNames.has(baseKey)) {
      if (isProtectedEnvName(baseKey)) {
        const msg = `环境变量「${baseKey}」受平台保护，禁止增改或删除`
        removedProtectedErrors.push(msg)
        errors.push(msg)
      } else {
        envDiff[baseKey] = null
      }
    }
  }

  if (Object.keys(envDiff).length > 0) payload.env = envDiff

  const argsChanged = payload.set_args !== undefined || payload.remove_args !== undefined
  const envChanged = payload.env !== undefined
  const hasChanges =
    payload.max_model_len !== undefined ||
    payload.kv_cache_dtype !== undefined ||
    payload.gpu_memory_utilization !== undefined ||
    argsChanged ||
    envChanged

  return {
    valid: errors.length === 0,
    hasChanges,
    errors,
    fieldErrors,
    argRowErrors,
    envRowErrors,
    removedProtectedErrors,
    argsChanged,
    envChanged,
    payload,
    signature: serializeEditPayload(payload),
  }
}

/** 资源数值格式化(GB,保留两位小数) */
export function formatGb(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '--'
  return `${value.toFixed(2)} GB`
}

/** 组装预检结果视图模型(变更对比 / KV 缓存 / GPU 显存对照 / CPU 内存 / 重新调度提示 / 警告) */
export function buildInspectSummary(
  baseline: DeploymentEditConfigOut,
  payload: DeploymentEditInspectPayload,
  result: DeploymentEditInspectOut,
): EditInspectSummary {
  const changedSpecs: InspectSpecChange[] = []
  if (payload.max_model_len !== undefined) {
    changedSpecs.push({
      label: '最大上下文',
      before: baseline.max_model_len === null ? '引擎默认' : String(baseline.max_model_len),
      after: String(payload.max_model_len),
    })
  }
  if (payload.gpu_memory_utilization !== undefined) {
    changedSpecs.push({
      label: '显存占比',
      before:
        baseline.gpu_memory_utilization === null
          ? '--'
          : String(baseline.gpu_memory_utilization),
      after: String(payload.gpu_memory_utilization),
    })
  }

  const reservedVram = result.reserved_vram_gb ?? {}
  const reservedRam = result.reserved_ram_gb ?? {}
  const requiredRaw = result.required_vram_gb

  const gpuRows: InspectGpuVramRow[] = []
  if (requiredRaw && typeof requiredRaw === 'object') {
    const uuids = new Set<string>([
      ...Object.keys(reservedVram),
      ...Object.keys(requiredRaw),
    ])
    for (const uuid of uuids) {
      const requiredGb =
        typeof requiredRaw[uuid] === 'number' && Number.isFinite(requiredRaw[uuid])
          ? requiredRaw[uuid]
          : null
      const reservedGb =
        typeof reservedVram[uuid] === 'number' && Number.isFinite(reservedVram[uuid])
          ? reservedVram[uuid]
          : null
      gpuRows.push({
        uuid,
        requiredGb,
        requiredText: formatGb(requiredGb),
        reservedGb,
        reservedText: formatGb(reservedGb),
        overReserved: requiredGb !== null && reservedGb !== null && requiredGb > reservedGb,
      })
    }
  } else {
    const scalarRequired =
      typeof requiredRaw === 'number' && Number.isFinite(requiredRaw) ? requiredRaw : null
    for (const [uuid, reservedVal] of Object.entries(reservedVram)) {
      const reservedGb =
        typeof reservedVal === 'number' && Number.isFinite(reservedVal) ? reservedVal : null
      gpuRows.push({
        uuid,
        requiredGb: scalarRequired,
        requiredText: formatGb(scalarRequired),
        reservedGb,
        reservedText: formatGb(reservedGb),
        overReserved:
          scalarRequired !== null && reservedGb !== null && scalarRequired > reservedGb,
      })
    }
  }

  const cpuRows: InspectCpuRamRow[] = Object.entries(reservedRam).map(([nodeId, val]) => ({
    nodeId,
    reservedRamGb: val,
    reservedRamText: formatGb(val),
  }))

  const rescheduleOnSubmit =
    Object.keys(reservedVram).length === 0 && Object.keys(reservedRam).length === 0

  const warnings = Array.isArray(result.warnings)
    ? result.warnings.filter((item): item is string => typeof item === 'string' && item.trim() !== '')
    : []

  return {
    changedSpecs,
    showKvCache: baseline.supports_context === true,
    kvCacheText: formatGb(result.kv_cache_gb),
    gpuRows,
    cpuRows,
    rescheduleOnSubmit,
    warnings,
  }
}

/** 判定错误是否属于取消请求(AbortController 中止) */
export function isCanceledError(error: unknown): boolean {
  if (isHttpError(error)) return error.type === 'cancel'
  if (typeof error === 'object' && error !== null) {
    const candidate = error as { name?: string; code?: string; type?: string }
    return (
      candidate.type === 'cancel' ||
      candidate.name === 'AbortError' ||
      candidate.name === 'CanceledError' ||
      candidate.code === 'ERR_CANCELED'
    )
  }
  return false
}

/**
 * 判定接口错误是否为乐观锁版本冲突:
 * - error.code 含 version(如 VERSION_CONFLICT);
 * - error.message 含版本冲突/失效/乐观锁相关语义;
 * - HTTP 409 且非明确的停止/节点/设备/占用/参数类冲突文案。
 */
export function isVersionConflictError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  const candidate = error as { status?: number; code?: string | number; message?: string }
  const codeText = candidate.code !== undefined ? String(candidate.code) : ''
  const msg = typeof candidate.message === 'string' ? candidate.message : ''

  if (/version/i.test(codeText)) return true
  if (/版本冲突|版本已|旧版本|乐观锁|version\s*conflict|stale\s*version|concurrent\s*modif/i.test(msg)) {
    return true
  }
  if (candidate.status === 409) {
    if (/停止|节点|设备|显存|卡|占用|副本|状态|命令|参数|环境变量/i.test(msg)) return false
    return true
  }
  return false
}

/** 提取可读错误文案 */
export function extractEditErrorMessage(error: unknown, fallback: string): string {
  if (isHttpError(error) && error.message) return error.message
  if (error instanceof Error && error.message) return error.message
  if (typeof error === 'object' && error !== null && typeof (error as { message?: unknown }).message === 'string') {
    const msg = ((error as { message: string }).message).trim()
    if (msg) return msg
  }
  return fallback
}

/**
 * 编辑提交成功后的乐观记录更新:
 * 立即将当前记录临时标为 creating 并清除上轮 last_error,随后沿用详情轮询跟踪实际启动结果。
 */
export function applyOptimisticCreating(
  record: ModelDeploymentOut,
  submitOut?: Partial<DeploymentEditSubmitOut> | null,
): ModelDeploymentOut {
  return {
    ...record,
    status: submitOut?.status ?? 'creating',
    phase: submitOut?.phase ?? 'PENDING',
    last_error: null,
    stop_pending: false,
    ...(typeof submitOut?.version === 'number' ? { version: submitOut.version } : {}),
  }
}
