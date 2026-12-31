import { isHttpError } from '@repo/http-client'
import type { UserInfoData } from '@/api/auth'
import type {
  DeploymentEditConfigOut,
  DeploymentEditInspectPayload,
  DeploymentEditSubmitOut,
  DeploymentInstance,
  DeploymentReplica,
  DeploymentStatus,
  ModelDeploymentOut,
} from '@/api/deployment'
import type { ImageEntryOut } from '@/api/inference-image'
import {
  commandPlaceholderIssues,
  entryPrefix,
  hasShellSyntax,
  isCustomEntry,
  matchesStandardEngineEntry,
  parseCommandFlags,
  patchFlagGroupInCommand,
  PLATFORM_PLACEHOLDERS,
  tokenizeWithSpans,
} from '../create-wizard/commandTemplate'
import { canonicalFlagName } from '../shared/paramSuggestions'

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
export const DEDICATED_CONTEXT_ARGS = new Set<string>([
  '--max-model-len',
  '--context-length',
  '--ctx-size',
])

/** 须走「KV 缓存精度」专用字段的引擎参数(规范名) */
export const DEDICATED_KV_ARGS = new Set<string>([
  '--kv-cache-dtype',
  '--cache-type-k',
  '-ctk',
  '--cache-type-v',
  '-ctv',
])

/** 须走「显存占比」专用字段的引擎参数(规范名) */
export const DEDICATED_GPU_UTIL_ARGS = new Set<string>([
  '--gpu-memory-utilization',
  '--mem-fraction-static',
])

/** 明确受平台托管或禁止原地编辑的启动参数(规范名);后端 protected_flags 与 managed_args 会进一步合并 */
export const PLATFORM_MANAGED_ARGS = new Set<string>([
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

/** 启动参数行类型:平台管理只读 / 显存占比专用行 / 引擎默认行 / 用户普通参数行 */
export type EditArgRowKind = 'managed' | 'memory_utilization' | 'inherited' | 'custom'

/**
 * 完整启动命令编辑模式:
 * - auto: 平台自动模板模式(仅改参数行时保持增量提交,不固化 command)
 * - override_baseline: 原部署已启用 command_override=true 且本次未改命令或参数
 * - manual: 用户手改完整命令(或基于 command_override=true 调整参数),最终仅提交 command
 * - cleared: 仅 command_override=true 时用户主动清空命令,最终提交 command: ""
 */
export type EditCommandMode = 'auto' | 'override_baseline' | 'manual' | 'cleared'

/** 启动参数草稿行 */
export interface EditArgRow {
  id: number
  kind: EditArgRowKind
  name: string
  /** 空字符串表示无值开关(提交时转为 null),非空字符串原样保留 */
  value: string
  /** 仅 inherited 行:进入抽屉时的初始值(用于判定是否相对基线发生改动) */
  baselineValue?: string | null
  /** 仅 inherited 行:当前生效的引擎默认值(换镜像时随 generated_command 更新) */
  defaultValue?: string | null
  /** 仅 inherited 行:用户是否主动覆盖过该默认行(为 true 时换镜像不覆写) */
  userOverridden?: boolean
}

/** 环境变量草稿行(直接明文展示,不遮蔽) */
export interface EditEnvRow {
  id: number
  name: string
  /** 原样保留;空字符串表示保留变量并设为空字符串 */
  value: string
}

/** 编辑部署草稿状态 */
export interface EditDeploymentDraft {
  /** 完整镜像名(空串表示恢复自动选择) */
  image: string
  max_model_len: number | null
  kv_cache_dtype: string | null
  gpu_memory_utilization: number | null
  /** 显存占比对应的启动参数名(如 --gpu-memory-utilization) */
  memory_utilization_flag: string | null
  args: EditArgRow[]
  env: EditEnvRow[]
  /** 完整启动命令原文(保留占位符和 JSON 引号;多实例无统一模板时允许为空) */
  command: string
  commandMode: EditCommandMode
  /** 换镜像后最近一次采纳的预检 generated_command(未换镜像或切回原镜像为 null) */
  mirrorAutoCommand: string | null
}

/** KV 缓存精度下拉选项 */
export interface KvSelectOption {
  label: string
  value: string
  legacy?: boolean
}

/** 草稿校验与增量/命令 diff 评估结果 */
export interface EditDraftEvaluation {
  valid: boolean
  hasChanges: boolean
  errors: string[]
  fieldErrors: {
    image?: string
    max_model_len?: string
    kv_cache_dtype?: string
    gpu_memory_utilization?: string
    command?: string
  }
  argRowErrors: Record<number, string>
  envRowErrors: Record<number, string>
  removedProtectedErrors: string[]
  argsChanged: boolean
  envChanged: boolean
  /** 当前完整启动命令是否停用逐行映射(空串非停用,非空为原因说明) */
  commandLockReason: string
  payload: DeploymentEditInspectPayload
  /** 与 payload 严格对应的稳定签名,用于核对提交前改动与最新预检一致 */
  signature: string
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
 * - 允许状态:running / stopped / failed;
 * - 禁止状态:启动中(creating)、删除中(deleting)、stop_pending=true;
 * - SCALING / STOPPING 阶段拦截仅针对运行中的部署(已停止/失败终态后端可能保留历史 STOPPING 阶段值);
 * - 且须具备平台部署读+写权限。
 */
export function isDeploymentEditable(
  record: Pick<ModelDeploymentOut, 'status' | 'stop_pending'> & { phase?: string | null } | null | undefined,
  userInfo?: Pick<UserInfoData, 'is_superuser' | 'permissions'> | null,
): boolean {
  if (!record) return false
  if (record.stop_pending === true) return false
  if (record.status !== 'running' && record.status !== 'stopped' && record.status !== 'failed') {
    return false
  }
  if (record.status === 'running' && (record.phase === 'SCALING' || record.phase === 'STOPPING')) {
    return false
  }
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

/** 抽屉主提交按钮文案(对齐操作矩阵:running→保存并重启,stopped→保存并启动,failed→保存并重试) */
export function editSubmitLabel(status: DeploymentStatus | string | undefined): string {
  if (status === 'running') return '保存并重启'
  if (status === 'failed') return '保存并重试'
  return '保存并启动'
}

/** 参数名规范化(_ 与 - 等价,保留前导 - / --) */
export function canonicalArgName(name: string): string {
  return canonicalFlagName(name)
}

/** 环境变量名是否受平台保护 */
export function isProtectedEnvName(name: string): boolean {
  if (PROTECTED_ENV_NAMES.has(name)) return true
  return PROTECTED_ENV_PREFIXES.some((prefix) => name.startsWith(prefix))
}

/** 镜像名是否允许编辑(后端未返回 image_editable 时默认可编辑,显式 false 时锁定) */
export function isImageEditable(config: DeploymentEditConfigOut | null | undefined): boolean {
  return config?.image_editable !== false
}

/** 镜像名回填上下文 */
export interface ResolveEditImageInput {
  config: Pick<DeploymentEditConfigOut, 'image' | 'engine'>
  record?: Pick<ModelDeploymentOut, 'engine' | 'spec'> | null
  instances?: Array<Pick<DeploymentInstance, 'spec'>> | null
  replicas?: Array<Pick<DeploymentReplica, 'engines'>> | null
  imageEntries?: ImageEntryOut[] | null
}

/** 尝试从部署配置或副本层提取明确且唯一的硬件架构(多架构异构部署返回 null) */
function inferSingleDeployArch(
  spec: ModelDeploymentOut['spec'] | null | undefined,
  replicas: Array<Pick<DeploymentReplica, 'engines'>> | null | undefined,
): string | null {
  if (
    spec?.offload_preference === 'cpu_only' ||
    (spec?.allow_cpu && !spec?.gpu_selector?.gpu_uuids?.length)
  ) {
    return 'cpu'
  }
  const archs = new Set<string>()
  for (const replica of replicas ?? []) {
    for (const eng of replica.engines ?? []) {
      const arch = eng.gpu_arch?.trim().toLowerCase()
      if (arch) archs.add(arch)
    }
  }
  return archs.size === 1 ? [...archs][0]! : null
}

/**
 * 编辑部署镜像名 4 级回填(结果同时作为表单初始值与变更比较基准):
 * 1. 编辑接口返回的完整镜像名(config.image);
 * 2. 实例的 spec.resolved_image(所有已解析实例须一致,异构多镜像时不以首实例覆盖其余实例);
 * 3. 部署配置的 spec.image;
 * 4. 根据 spec.image_tag 从对应引擎镜像目录反查完整镜像名:
 *    存在多个不同镜像名的硬件变体时,仅在明确单一架构下镜像唯一时回填,绝不盲选第一个候选镜像。
 */
export function resolveEditImage(input: ResolveEditImageInput): string | null {
  // 1. 编辑接口返回的完整镜像名
  const fromEdit = input.config.image?.trim()
  if (fromEdit) return fromEdit

  // 2. 实例的 spec.resolved_image
  const resolvedImages = new Set<string>()
  for (const inst of input.instances ?? []) {
    const img = inst?.spec?.resolved_image?.trim()
    if (img) resolvedImages.add(img)
  }
  if (resolvedImages.size === 1) {
    return [...resolvedImages][0]!
  }

  // 3. 部署配置的 spec.image
  const fromSpec = input.record?.spec?.image?.trim()
  if (fromSpec) return fromSpec

  // 4. 根据 spec.image_tag 从对应引擎镜像目录反查
  const tag = input.record?.spec?.image_tag?.trim()
  if (!tag) return null
  const entries = input.imageEntries ?? []
  if (!entries.length) return null

  const targetEngine = (input.config.engine ?? input.record?.engine ?? '').trim().toLowerCase()
  const matched = entries.filter((entry) => {
    if (entry.engine_version !== tag) return false
    if (!entry.image?.trim()) return false
    if (targetEngine && entry.engine && entry.engine.trim().toLowerCase() !== targetEngine) {
      return false
    }
    return true
  })
  if (!matched.length) return null

  const uniqueAll = new Set(matched.map((entry) => entry.image.trim()))
  if (uniqueAll.size === 1) return [...uniqueAll][0]!

  // 多硬件变体保护:仅当能按唯一架构消歧且该架构下镜像唯一时回填,避免盲选第一个候选
  const knownArch = inferSingleDeployArch(input.record?.spec, input.replicas)
  if (knownArch) {
    const archMatched = matched.filter(
      (entry) => entry.arch.trim().toLowerCase() === knownArch,
    )
    const uniqueByArch = new Set(archMatched.map((entry) => entry.image.trim()))
    if (uniqueByArch.size === 1) return [...uniqueByArch][0]!
  }

  return null
}

/** 显存占比是否可编辑(GET /edit 返回有限数值时在启动参数中建行,null 不另建行) */
export function isGpuUtilEditable(config: DeploymentEditConfigOut | null | undefined): boolean {
  return (
    typeof config?.gpu_memory_utilization === 'number' &&
    Number.isFinite(config.gpu_memory_utilization)
  )
}

/** 解析显存占比在启动参数中的 flag 名称 */
export function resolveMemoryUtilizationFlag(
  config: DeploymentEditConfigOut | null | undefined,
  engine?: string,
): string | null {
  const fromApi = config?.memory_utilization_flag?.trim()
  if (fromApi) return fromApi
  if (!isGpuUtilEditable(config)) return null
  const normEngine = (engine ?? config?.engine ?? '').trim().toLowerCase()
  if (normEngine === 'sglang') return '--mem-fraction-static'
  if (normEngine === 'llamacpp' || normEngine === 'llama.cpp') return null
  return '--gpu-memory-utilization'
}

/** 解析当前引擎使用的上下文 flag 名 */
export function resolveContextFlag(engine?: string, command?: string): string {
  if (command) {
    const flags = parseCommandFlags(command) ?? []
    for (const item of flags) {
      if (isDedicatedContextArg(item.canonicalName, engine)) return item.rawName
    }
  }
  const normEngine = (engine ?? '').trim().toLowerCase()
  if (normEngine === 'sglang') return '--context-length'
  if (normEngine === 'llamacpp' || normEngine === 'llama.cpp') return '--ctx-size'
  return '--max-model-len'
}

/** 是否为最大上下文长度专用参数 */
export function isDedicatedContextArg(canonicalName: string, engine?: string): boolean {
  if (DEDICATED_CONTEXT_ARGS.has(canonicalName)) return true
  const normEngine = (engine ?? '').trim().toLowerCase()
  return canonicalName === '-c' && (normEngine === 'llamacpp' || normEngine === 'llama.cpp')
}

/** 是否为显存占比专用参数 */
export function isDedicatedGpuUtilArg(
  canonicalName: string,
  memoryFlag?: string | null,
): boolean {
  if (DEDICATED_GPU_UTIL_ARGS.has(canonicalName)) return true
  return Boolean(memoryFlag && canonicalArgName(memoryFlag) === canonicalName)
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
 * 旧部署当前值(或手改命令反向识别出的当前值)不在 kv_options 中时,保留该值作为首项展示,未改动时不提交该字段。
 */
export function buildKvSelectOptions(
  config: DeploymentEditConfigOut,
  currentValue?: string | null,
): KvSelectOption[] {
  const optionsMap = config.kv_options ?? {}
  const list: KvSelectOption[] = Object.entries(optionsMap).map(([value, label]) => ({
    label: label || (value === '' ? '默认' : value),
    value,
  }))
  const target = currentValue !== undefined ? currentValue : normalizeBaselineKvValue(config)
  if (target !== null && !Object.prototype.hasOwnProperty.call(optionsMap, target)) {
    list.unshift({
      label: `${target}（当前值）`,
      value: target,
      legacy: true,
    })
  }
  return list
}

/** 汇总需排除出普通参数补全/校验的受保护与平台管理 flag 规范名集合 */
export function collectProtectedArgCanons(
  config: DeploymentEditConfigOut | null | undefined,
): Set<string> {
  const set = new Set<string>(PLATFORM_MANAGED_ARGS)
  for (const flag of config?.protected_flags ?? []) {
    const canon = canonicalArgName(flag)
    if (canon) set.add(canon)
  }
  for (const key of Object.keys(config?.managed_args ?? {})) {
    const canon = canonicalArgName(key)
    if (canon) set.add(canon)
  }
  return set
}

/**
 * 收集编辑抽屉中某一行参数名补全需排除的所有参数规范名:
 * 排除 protected_flags、平台管理项(managed_args + PLATFORM_MANAGED_ARGS)、
 * 专用字段(上下文/KV/显存占比)以及除当前行以外其他行已有的参数。
 */
export function collectExcludedSuggestionFlags(
  baseline: DeploymentEditConfigOut,
  draft: EditDeploymentDraft,
  currentRowId: number,
  engine?: string,
): Set<string> {
  const excluded = collectProtectedArgCanons(baseline)
  for (const flag of DEDICATED_CONTEXT_ARGS) excluded.add(flag)
  if ((engine ?? baseline.engine ?? '').trim().toLowerCase() === 'llamacpp') {
    excluded.add('-c')
  }
  for (const flag of DEDICATED_KV_ARGS) excluded.add(flag)
  for (const flag of DEDICATED_GPU_UTIL_ARGS) excluded.add(flag)
  if (draft.memory_utilization_flag) {
    excluded.add(canonicalArgName(draft.memory_utilization_flag))
  }
  for (const row of draft.args) {
    if (row.id === currentRowId) continue
    const canon = canonicalArgName(row.name)
    if (canon) excluded.add(canon)
  }
  return excluded
}

/** 将参数原始值转为输入框字符串(null/undefined → 空串) */
function argValToString(val: string | null | undefined): string {
  return val === null || val === undefined ? '' : String(val)
}

/** 将输入框字符串转为参数逻辑值(空串 → null 无值开关) */
function stringToArgVal(val: string): string | null {
  return val === '' ? null : val
}

/** 构造启动参数基准映射(区分 inherited 默认项覆盖与纯 custom 普通项) */
function splitBaselineArgs(config: DeploymentEditConfigOut, memFlag: string | null) {
  const managedCanon = new Set<string>()
  for (const key of Object.keys(config.managed_args ?? {})) {
    managedCanon.add(canonicalArgName(key))
  }
  const memCanon = memFlag ? canonicalArgName(memFlag) : null

  const inheritedByCanon = new Map<string, { rawName: string; value: string | null }>()
  for (const [rawName, rawVal] of Object.entries(config.inherited_args ?? {})) {
    const canon = canonicalArgName(rawName)
    if (!canon || managedCanon.has(canon) || canon === memCanon) continue
    inheritedByCanon.set(canon, {
      rawName,
      value: rawVal === null || rawVal === undefined ? null : String(rawVal),
    })
  }

  const customByCanon = new Map<string, { rawName: string; value: string | null }>()
  const inheritedOverrideByCanon = new Map<string, { rawName: string; value: string | null }>()
  for (const [rawName, rawVal] of Object.entries(config.args ?? {})) {
    const canon = canonicalArgName(rawName)
    if (!canon || managedCanon.has(canon) || canon === memCanon) continue
    const normalized = rawVal === null || rawVal === undefined ? null : String(rawVal)
    if (inheritedByCanon.has(canon)) {
      inheritedOverrideByCanon.set(canon, { rawName, value: normalized })
    } else {
      customByCanon.set(canon, { rawName, value: normalized })
    }
  }

  return { managedCanon, memCanon, inheritedByCanon, inheritedOverrideByCanon, customByCanon }
}

/** 根据 GET /edit 响应构造独立编辑草稿 */
export function createEditDraft(
  config: DeploymentEditConfigOut,
  engine?: string,
): EditDeploymentDraft {
  const memEditable = isGpuUtilEditable(config)
  const memFlag = memEditable ? resolveMemoryUtilizationFlag(config, engine) : null
  const { inheritedByCanon, inheritedOverrideByCanon, customByCanon } = splitBaselineArgs(
    config,
    memFlag,
  )

  const rows: EditArgRow[] = []
  const seenCanon = new Set<string>()

  // 1. 平台管理只读行(两格灰底只读,不可删)
  for (const [name, val] of Object.entries(config.managed_args ?? {})) {
    const canon = canonicalArgName(name)
    if (!canon || seenCanon.has(canon)) continue
    seenCanon.add(canon)
    rows.push({
      id: nextEditRowId(),
      kind: 'managed',
      name,
      value: argValToString(val),
    })
  }

  // 2. 显存占比专用行(放在启动参数中;gpu_memory_utilization 为空时不另建行)
  if (memEditable && memFlag) {
    const canon = canonicalArgName(memFlag)
    seenCanon.add(canon)
    rows.push({
      id: nextEditRowId(),
      kind: 'memory_utilization',
      name: memFlag,
      value: String(config.gpu_memory_utilization),
    })
  }

  // 3. 引擎默认行(锁定名称,可改值,不可删除)
  for (const [canon, entry] of inheritedByCanon.entries()) {
    if (seenCanon.has(canon)) continue
    seenCanon.add(canon)
    const override = inheritedOverrideByCanon.get(canon)
    const effectiveVal = override ? override.value : entry.value
    rows.push({
      id: nextEditRowId(),
      kind: 'inherited',
      name: override?.rawName ?? entry.rawName,
      value: argValToString(effectiveVal),
      baselineValue: effectiveVal,
      defaultValue: entry.value,
      userOverridden: Boolean(override && override.value !== entry.value),
    })
  }

  // 4. 其他普通可编辑启动参数(可增删改名,空值表示无值开关)
  for (const [canon, entry] of customByCanon.entries()) {
    if (seenCanon.has(canon)) continue
    seenCanon.add(canon)
    rows.push({
      id: nextEditRowId(),
      kind: 'custom',
      name: entry.rawName,
      value: argValToString(entry.value),
    })
  }

  return {
    image: config.image ?? '',
    max_model_len: config.max_model_len ?? null,
    kv_cache_dtype: normalizeBaselineKvValue(config),
    gpu_memory_utilization: memEditable ? config.gpu_memory_utilization : null,
    memory_utilization_flag: memFlag,
    args: rows,
    env: Object.entries(config.env ?? {}).map(([name, value]) => ({
      id: nextEditRowId(),
      name,
      value: argValToString(value),
    })),
    command: config.command ?? '',
    commandMode: config.command_override === true ? 'override_baseline' : 'auto',
    mirrorAutoCommand: null,
  }
}

/**
 * 判定当前完整启动命令是否允许与表单参数行做双向逐行映射:
 * 返回空串表示可双向映射,非空串为停用逐行映射的简短原因。
 */
export function getCommandMappingLockReason(
  command: string,
  commandMode: EditCommandMode,
  engine: string | null | undefined,
  baseline: DeploymentEditConfigOut,
  mirrorAutoCommand: string | null = null,
): string {
  const trimmed = command.trim()
  if (commandMode === 'cleared') {
    return '已清空自定义命令，保存后将恢复平台自动生成'
  }
  if (!trimmed) {
    // 多实例无统一模板(初始 command 为空)时允许为空,表单参数走增量模式不锁
    if (!(baseline.command ?? '').trim() && commandMode === 'auto') {
      return ''
    }
    return '启动命令为空，请填写完整命令或点击「恢复原命令」'
  }
  if (!tokenizeWithSpans(trimmed)) {
    return '命令引号不配对，已停用逐行映射'
  }
  if (hasShellSyntax(trimmed)) {
    return '命令含 Shell 语法，已停用逐行映射'
  }
  // 原部署本身是 command_override=true 时,不把其旧自定义命令当成默认入口白名单,
  // 只认引擎标准入口(避免将后端无法逐项处理的自定义命令当成可拆分模板)
  const autoBase =
    baseline.command_override === true
      ? ''
      : (mirrorAutoCommand ?? baseline.command ?? '')
  if (autoBase) {
    if (isCustomEntry(trimmed, engine, autoBase)) {
      return '自定义入口命令，已停用逐行映射'
    }
  } else if (!matchesStandardEngineEntry(trimmed, engine)) {
    return '自定义入口命令，已停用逐行映射'
  }
  if (parseCommandFlags(trimmed) === null) {
    return '命令结构暂不支持逐行映射，请直接在命令中编辑'
  }
  return ''
}

/**
 * 表单修改参数后正向同步完整启动命令:
 * - 仅修改自动模式参数时不改变 commandMode(仍走增量提交,不固化模板);
 * - 原部署为 command_override=true 时,改参数会切入 manual 写回并提交 command;
 * - 命令为空(如多实例无统一模板)或已停用逐行映射时原样保留命令。
 */
export function syncCommandFromFormPatch(
  draft: EditDeploymentDraft,
  baseline: DeploymentEditConfigOut,
  engine: string | null | undefined,
  relatedFlags: string[],
  replacementTokens: string[],
): void {
  if (draft.commandMode === 'override_baseline') {
    draft.commandMode = 'manual'
  }
  if (!draft.command.trim()) return
  const lockReason = getCommandMappingLockReason(
    draft.command,
    draft.commandMode,
    engine,
    baseline,
    draft.mirrorAutoCommand,
  )
  if (lockReason) return
  draft.command = patchFlagGroupInCommand(draft.command, replacementTokens, relatedFlags)
}

/** 正向同步上下文长度变更到完整启动命令 */
export function syncContextToCommand(
  draft: EditDeploymentDraft,
  baseline: DeploymentEditConfigOut,
  engine: string | null | undefined,
): void {
  const related = [...DEDICATED_CONTEXT_ARGS]
  const normEngine = (engine ?? '').trim().toLowerCase()
  if (normEngine === 'llamacpp' || normEngine === 'llama.cpp') related.push('-c')
  const val = draft.max_model_len
  if (typeof val === 'number' && Number.isInteger(val) && val > 0) {
    const flag = resolveContextFlag(engine ?? undefined, draft.command)
    syncCommandFromFormPatch(draft, baseline, engine, related, [flag, String(val)])
  } else if (val === null) {
    syncCommandFromFormPatch(draft, baseline, engine, related, [])
  }
}

/** 正向同步 KV 缓存精度变更到完整启动命令 */
export function syncKvToCommand(
  draft: EditDeploymentDraft,
  baseline: DeploymentEditConfigOut,
  engine: string | null | undefined,
): void {
  const normEngine = (engine ?? '').trim().toLowerCase()
  const val = draft.kv_cache_dtype
  if (normEngine === 'llamacpp' || normEngine === 'llama.cpp') {
    const related = ['--cache-type-k', '-ctk', '--cache-type-v', '-ctv']
    if (val && val.trim()) {
      syncCommandFromFormPatch(draft, baseline, engine, related, [
        '--cache-type-k',
        val,
        '--cache-type-v',
        val,
      ])
    } else {
      syncCommandFromFormPatch(draft, baseline, engine, related, [])
    }
    return
  }
  const related = ['--kv-cache-dtype']
  if (val && val.trim()) {
    syncCommandFromFormPatch(draft, baseline, engine, related, ['--kv-cache-dtype', val])
  } else {
    syncCommandFromFormPatch(draft, baseline, engine, related, [])
  }
}

/** 正向同步显存占比变更到完整启动命令 */
export function syncGpuUtilToCommand(
  draft: EditDeploymentDraft,
  baseline: DeploymentEditConfigOut,
  engine: string | null | undefined,
): void {
  const flag = draft.memory_utilization_flag
  if (!flag) return
  const related = [flag]
  const val = draft.gpu_memory_utilization
  if (typeof val === 'number' && Number.isFinite(val) && val > 0 && val <= 1) {
    const normalized = Number(val.toPrecision(12))
    syncCommandFromFormPatch(draft, baseline, engine, related, [flag, String(normalized)])
  } else if (val === null) {
    syncCommandFromFormPatch(draft, baseline, engine, related, [])
  }
}

/**
 * 手改完整启动命令后反向解析并回填表单(显存占比、上下文、KV、只读项、默认行与普通参数):
 * - 完整保留 draft.command 原文,不靠表单重建原始命令;
 * - 重复同名参数在表单中仅展示末值;
 * - 自定义入口 / Shell / 引号不配对时停用逐行映射,保留原文不动表单;
 * - command_override=true 时清空命令切入 cleared(提交 command: "")。
 */
export function applyManualCommandInput(
  draft: EditDeploymentDraft,
  baseline: DeploymentEditConfigOut,
  engine: string | null | undefined,
  nextCommand: string,
): void {
  draft.command = nextCommand
  const trimmed = nextCommand.trim()
  const baselineCmd = baseline.command ?? ''

  if (baseline.command_override === true && trimmed === '') {
    draft.commandMode = 'cleared'
    return
  }

  if (baseline.command_override === true && nextCommand === baselineCmd) {
    draft.commandMode = 'override_baseline'
  } else {
    draft.commandMode = 'manual'
  }

  const lockReason = getCommandMappingLockReason(
    nextCommand,
    draft.commandMode,
    engine,
    baseline,
    draft.mirrorAutoCommand,
  )
  if (lockReason) return

  const flags = parseCommandFlags(nextCommand)
  if (!flags) return

  // 重复同名参数只展示末值,同时保留首次出现顺序减少行跳动
  const order: string[] = []
  const lastByCanon = new Map<string, { rawName: string; value: string | null }>()
  for (const item of flags) {
    if (!lastByCanon.has(item.canonicalName)) order.push(item.canonicalName)
    lastByCanon.set(item.canonicalName, { rawName: item.rawName, value: item.value })
  }

  const normEngine = (engine ?? baseline.engine ?? '').trim().toLowerCase()
  const protectedCanons = collectProtectedArgCanons(baseline)
  const memFlag = draft.memory_utilization_flag ?? resolveMemoryUtilizationFlag(baseline, normEngine)
  const baselineManagedCanons = new Set(
    Object.keys(baseline.managed_args ?? {}).map(canonicalArgName),
  )
  const baselineInheritedMap = new Map<string, { rawName: string; value: string | null }>()
  for (const [k, v] of Object.entries(baseline.inherited_args ?? {})) {
    baselineInheritedMap.set(canonicalArgName(k), {
      rawName: k,
      value: v === null || v === undefined ? null : String(v),
    })
  }
  const existingRowByCanon = new Map<string, EditArgRow>()
  for (const row of draft.args) {
    const canon = canonicalArgName(row.name)
    if (canon && !existingRowByCanon.has(canon)) existingRowByCanon.set(canon, row)
  }

  // 1. 回填最大上下文长度
  if (baseline.supports_context) {
    let foundContext: string | null | undefined
    for (const canon of order) {
      if (isDedicatedContextArg(canon, normEngine)) {
        foundContext = lastByCanon.get(canon)?.value
      }
    }
    if (foundContext === undefined) {
      draft.max_model_len = null
    } else if (foundContext !== null && /^\d+$/.test(foundContext.trim())) {
      const parsedInt = Number(foundContext.trim())
      if (Number.isSafeInteger(parsedInt) && parsedInt > 0) {
        draft.max_model_len = parsedInt
      }
    }
  }

  // 2. 回填 KV 缓存精度
  if (isKvDtypeEditable(baseline)) {
    let foundKv: string | null | undefined
    if (normEngine === 'llamacpp' || normEngine === 'llama.cpp') {
      const kVal = lastByCanon.get('--cache-type-k')?.value ?? lastByCanon.get('-ctk')?.value
      const vVal = lastByCanon.get('--cache-type-v')?.value ?? lastByCanon.get('-ctv')?.value
      if (kVal !== undefined && kVal !== null) foundKv = kVal
      else if (vVal !== undefined && vVal !== null) foundKv = vVal
    } else {
      const kvEntry = lastByCanon.get('--kv-cache-dtype')
      if (kvEntry && kvEntry.value !== null) foundKv = kvEntry.value
    }
    if (foundKv !== undefined) {
      draft.kv_cache_dtype = foundKv
    } else {
      draft.kv_cache_dtype = Object.prototype.hasOwnProperty.call(baseline.kv_options ?? {}, '')
        ? ''
        : null
    }
  }

  // 3. 回填显存占比
  let foundMemFlagRaw: string | null = memFlag
  let foundMemVal: string | null | undefined
  for (const canon of order) {
    if (isDedicatedGpuUtilArg(canon, memFlag)) {
      const entry = lastByCanon.get(canon)!
      foundMemFlagRaw = entry.rawName
      foundMemVal = entry.value
    }
  }
  if (foundMemVal !== undefined) {
    if (foundMemVal !== null && foundMemVal.trim() !== '') {
      const num = Number(foundMemVal.trim())
      if (Number.isFinite(num)) {
        draft.gpu_memory_utilization = Number(num.toPrecision(12))
      }
    }
    if (foundMemFlagRaw && !draft.memory_utilization_flag) {
      draft.memory_utilization_flag = foundMemFlagRaw
    }
  } else if (draft.memory_utilization_flag) {
    draft.gpu_memory_utilization = null
  }

  // 4. 组装启动参数行(保留只读项/显存占比/默认行/普通参数顺序与既有行 id)
  const managedRows: EditArgRow[] = []
  const inheritedRows: EditArgRow[] = []
  const customRows: EditArgRow[] = []
  const placedCanons = new Set<string>()

  // 保留命令中仍存在的 managed 项(若 baseline.managed_args 某项原本就不在 baseline.command 中,例如位置参数模型,也保留)
  const baselineCmdFlagCanons = new Set(
    (parseCommandFlags(baselineCmd) ?? []).map((f) => f.canonicalName),
  )
  for (const [rawName, baseVal] of Object.entries(baseline.managed_args ?? {})) {
    const canon = canonicalArgName(rawName)
    if (!canon || placedCanons.has(canon)) continue
    const inCmd = lastByCanon.get(canon)
    if (inCmd) {
      placedCanons.add(canon)
      const prev = existingRowByCanon.get(canon)
      managedRows.push({
        id: prev?.id ?? nextEditRowId(),
        kind: 'managed',
        name: inCmd.rawName,
        value: argValToString(inCmd.value),
      })
    } else if (!baselineCmdFlagCanons.has(canon)) {
      placedCanons.add(canon)
      const prev = existingRowByCanon.get(canon)
      managedRows.push({
        id: prev?.id ?? nextEditRowId(),
        kind: 'managed',
        name: rawName,
        value: argValToString(baseVal),
      })
    }
  }

  // 显存占比行
  let memRow: EditArgRow | null = null
  const activeMemFlag = draft.memory_utilization_flag
  if (activeMemFlag) {
    const memCanon = canonicalArgName(activeMemFlag)
    placedCanons.add(memCanon)
    const prev = existingRowByCanon.get(memCanon)
    memRow = {
      id: prev?.id ?? nextEditRowId(),
      kind: 'memory_utilization',
      name: activeMemFlag,
      value: draft.gpu_memory_utilization === null ? '' : String(draft.gpu_memory_utilization),
    }
  }

  // 遍历命令中的全部 flag 分类填充
  for (const canon of order) {
    if (placedCanons.has(canon)) continue
    if (baseline.supports_context && isDedicatedContextArg(canon, normEngine)) continue
    if (isKvDtypeEditable(baseline) && DEDICATED_KV_ARGS.has(canon)) continue
    if (isDedicatedGpuUtilArg(canon, activeMemFlag)) continue

    const entry = lastByCanon.get(canon)!
    const prev = existingRowByCanon.get(canon)

    if (protectedCanons.has(canon) || baselineManagedCanons.has(canon)) {
      placedCanons.add(canon)
      managedRows.push({
        id: prev?.id ?? nextEditRowId(),
        kind: 'managed',
        name: entry.rawName,
        value: argValToString(entry.value),
      })
      continue
    }

    const baseInherited = baselineInheritedMap.get(canon)
    if (baseInherited) {
      placedCanons.add(canon)
      const defaultVal = prev?.kind === 'inherited' ? prev.defaultValue : baseInherited.value
      const baselineVal = prev?.kind === 'inherited' ? prev.baselineValue : baseInherited.value
      inheritedRows.push({
        id: prev?.id ?? nextEditRowId(),
        kind: 'inherited',
        name: entry.rawName,
        value: argValToString(entry.value),
        baselineValue: baselineVal,
        defaultValue: defaultVal,
        userOverridden: entry.value !== defaultVal,
      })
      continue
    }

    placedCanons.add(canon)
    customRows.push({
      id: prev?.id ?? nextEditRowId(),
      kind: 'custom',
      name: entry.rawName,
      value: argValToString(entry.value),
    })
  }

  draft.args = [
    ...managedRows,
    ...(memRow ? [memRow] : []),
    ...inheritedRows,
    ...customRows,
  ]

  // 若非 command_override 部署、未换镜像、且用户把命令逐字改回初始 baseline.command,恢复 auto 模式
  if (
    baseline.command_override !== true &&
    draft.mirrorAutoCommand === null &&
    nextCommand === baselineCmd
  ) {
    draft.commandMode = 'auto'
  }
}

/**
 * 将当前草稿中的用户参数覆盖(上下文/KV/显存占比/已覆盖默认行/普通参数增改删)重新投影到指定底板命令上:
 * 用于换镜像采纳 generated_command 或切回原镜像恢复原默认值时重建预览命令。
 */
function projectUserOverridesOntoCommand(
  baseCommand: string,
  draft: EditDeploymentDraft,
  baseline: DeploymentEditConfigOut,
  engine: string | null | undefined,
): string {
  if (!baseCommand.trim()) return ''
  let cmd = baseCommand
  const normEngine = (engine ?? baseline.engine ?? '').trim().toLowerCase()

  // 上下文
  if (baseline.supports_context && draft.max_model_len !== (baseline.max_model_len ?? null)) {
    const related = [...DEDICATED_CONTEXT_ARGS]
    if (normEngine === 'llamacpp' || normEngine === 'llama.cpp') related.push('-c')
    if (draft.max_model_len !== null && Number.isInteger(draft.max_model_len) && draft.max_model_len > 0) {
      const flag = resolveContextFlag(normEngine, cmd)
      cmd = patchFlagGroupInCommand(cmd, [flag, String(draft.max_model_len)], related)
    }
  }

  // KV 精度
  if (isKvDtypeEditable(baseline) && draft.kv_cache_dtype !== normalizeBaselineKvValue(baseline)) {
    if (normEngine === 'llamacpp' || normEngine === 'llama.cpp') {
      const related = ['--cache-type-k', '-ctk', '--cache-type-v', '-ctv']
      cmd = patchFlagGroupInCommand(
        cmd,
        draft.kv_cache_dtype ? ['--cache-type-k', draft.kv_cache_dtype, '--cache-type-v', draft.kv_cache_dtype] : [],
        related,
      )
    } else {
      cmd = patchFlagGroupInCommand(
        cmd,
        draft.kv_cache_dtype ? ['--kv-cache-dtype', draft.kv_cache_dtype] : [],
        ['--kv-cache-dtype'],
      )
    }
  }

  // 显存占比
  if (
    isGpuUtilEditable(baseline) &&
    draft.memory_utilization_flag &&
    draft.gpu_memory_utilization !== null &&
    Math.abs(draft.gpu_memory_utilization - (baseline.gpu_memory_utilization as number)) >= 1e-9
  ) {
    cmd = patchFlagGroupInCommand(
      cmd,
      [draft.memory_utilization_flag, String(Number(draft.gpu_memory_utilization.toPrecision(12)))],
      [draft.memory_utilization_flag],
    )
  }

  // 用户覆盖过的 inherited 行
  for (const row of draft.args) {
    if (row.kind !== 'inherited' || !row.userOverridden) continue
    const val = stringToArgVal(row.value)
    cmd = patchFlagGroupInCommand(
      cmd,
      val === null ? [row.name] : [row.name, val],
      [row.name],
    )
  }

  // custom 行的增改删
  const { customByCanon } = splitBaselineArgs(baseline, draft.memory_utilization_flag)
  const currentCustomCanons = new Set<string>()
  for (const row of draft.args) {
    if (row.kind !== 'custom') continue
    const trimmedName = row.name.trim()
    if (!ARG_NAME_REGEX.test(trimmedName)) continue
    const canon = canonicalArgName(trimmedName)
    currentCustomCanons.add(canon)
    const val = stringToArgVal(row.value)
    cmd = patchFlagGroupInCommand(
      cmd,
      val === null ? [trimmedName] : [trimmedName, val],
      [trimmedName],
    )
  }
  for (const [canon, baseEntry] of customByCanon.entries()) {
    if (!currentCustomCanons.has(canon)) {
      cmd = patchFlagGroupInCommand(cmd, [], [baseEntry.rawName])
    }
  }

  return cmd
}

/**
 * 换镜像后应用预检返回的 generated_command:
 * - 仅在自动模式(commandMode === 'auto')且镜像确实发生变化时生效;
 * - 仅更新未改动的默认项(inherited)与平台管理项(managed);
 * - 完整保留用户覆盖值、自定义参数与手写命令。
 */
export function applyGeneratedCommandForImageChange(
  draft: EditDeploymentDraft,
  baseline: DeploymentEditConfigOut,
  engine: string | null | undefined,
  generatedCommand: string | null | undefined,
): void {
  if (draft.commandMode !== 'auto') return
  const baseImage = (baseline.image ?? '').trim()
  if (draft.image.trim() === baseImage) return
  const nextCmd = (generatedCommand ?? '').trim()
  if (!nextCmd) return
  if (hasShellSyntax(nextCmd) || !tokenizeWithSpans(nextCmd)) return
  const parsedFlags = parseCommandFlags(nextCmd)
  if (!parsedFlags) return

  draft.mirrorAutoCommand = nextCmd

  const normEngine = (engine ?? baseline.engine ?? '').trim().toLowerCase()
  const protectedCanons = collectProtectedArgCanons(baseline)
  const memFlag = draft.memory_utilization_flag

  const newOrder: string[] = []
  const newFlagMap = new Map<string, { rawName: string; value: string | null }>()
  for (const item of parsedFlags) {
    if (!newFlagMap.has(item.canonicalName)) newOrder.push(item.canonicalName)
    newFlagMap.set(item.canonicalName, { rawName: item.rawName, value: item.value })
  }

  const existingByCanon = new Map<string, EditArgRow>()
  for (const row of draft.args) {
    const canon = canonicalArgName(row.name)
    if (canon) existingByCanon.set(canon, row)
  }
  const existingCustomCanons = new Set(
    draft.args
      .filter((row) => row.kind === 'custom')
      .map((row) => canonicalArgName(row.name))
      .filter(Boolean),
  )

  // 1. 平台管理只读行:沿用原管理行并用新命令值刷新
  const nextManaged: EditArgRow[] = []
  const handled = new Set<string>()
  for (const row of draft.args) {
    if (row.kind !== 'managed') continue
    const canon = canonicalArgName(row.name)
    handled.add(canon)
    const fresh = newFlagMap.get(canon)
    nextManaged.push(
      fresh
        ? { ...row, name: fresh.rawName, value: argValToString(fresh.value) }
        : row,
    )
  }

  // 2. 显存占比行保持不动
  const memRow = draft.args.find((row) => row.kind === 'memory_utilization') ?? null
  if (memRow) handled.add(canonicalArgName(memRow.name))

  // 3. inherited 默认行:用户覆盖的保留用户值;未改动的按新镜像更新或移除;新镜像新增的默认项加入
  const nextInherited: EditArgRow[] = []
  for (const row of draft.args) {
    if (row.kind !== 'inherited') continue
    const canon = canonicalArgName(row.name)
    handled.add(canon)
    const fresh = newFlagMap.get(canon)
    if (row.userOverridden) {
      // 保留用户覆盖值,仅刷新该行对应的最新镜像默认值
      nextInherited.push({
        ...row,
        defaultValue: fresh ? fresh.value : undefined,
      })
    } else if (fresh) {
      nextInherited.push({
        ...row,
        name: fresh.rawName,
        value: argValToString(fresh.value),
        defaultValue: fresh.value,
      })
    }
    // 未覆盖且新镜像已不再包含该默认项 → 自动移除
  }

  for (const canon of newOrder) {
    if (handled.has(canon) || existingCustomCanons.has(canon)) continue
    if (isDedicatedContextArg(canon, normEngine)) continue
    if (DEDICATED_KV_ARGS.has(canon)) continue
    if (isDedicatedGpuUtilArg(canon, memFlag)) continue
    const fresh = newFlagMap.get(canon)!
    if (protectedCanons.has(canon)) {
      const prev = existingByCanon.get(canon)
      nextManaged.push({
        id: prev?.id ?? nextEditRowId(),
        kind: 'managed',
        name: fresh.rawName,
        value: argValToString(fresh.value),
      })
    } else {
      nextInherited.push({
        id: nextEditRowId(),
        kind: 'inherited',
        name: fresh.rawName,
        value: argValToString(fresh.value),
        baselineValue: fresh.value,
        defaultValue: fresh.value,
        userOverridden: false,
      })
    }
  }

  // 4. 用户 custom 行全部原样保留
  const customRows = draft.args.filter((row) => row.kind === 'custom')

  draft.args = [
    ...nextManaged,
    ...(memRow ? [memRow] : []),
    ...nextInherited,
    ...customRows,
  ]

  draft.command = projectUserOverridesOntoCommand(nextCmd, draft, baseline, engine)
}

/**
 * 切回原镜像时恢复原镜像的默认项(保留用户覆盖值、自定义参数与手写命令)
 */
export function restoreOriginalImageDefaults(
  draft: EditDeploymentDraft,
  baseline: DeploymentEditConfigOut,
  engine: string | null | undefined,
): void {
  if (draft.mirrorAutoCommand === null) return
  draft.mirrorAutoCommand = null
  if (draft.commandMode !== 'auto') return

  const { inheritedByCanon, inheritedOverrideByCanon } = splitBaselineArgs(
    baseline,
    draft.memory_utilization_flag,
  )

  const overriddenInheritedByCanon = new Map<string, EditArgRow>()
  for (const row of draft.args) {
    if (row.kind === 'inherited' && row.userOverridden) {
      overriddenInheritedByCanon.set(canonicalArgName(row.name), row)
    }
  }
  const existingRowByCanon = new Map<string, EditArgRow>()
  for (const row of draft.args) {
    const canon = canonicalArgName(row.name)
    if (canon) existingRowByCanon.set(canon, row)
  }

  const nextManaged: EditArgRow[] = Object.entries(baseline.managed_args ?? {}).map(
    ([name, val]) => {
      const prev = existingRowByCanon.get(canonicalArgName(name))
      return {
        id: prev?.id ?? nextEditRowId(),
        kind: 'managed',
        name,
        value: argValToString(val),
      }
    },
  )

  const memRow = draft.args.find((row) => row.kind === 'memory_utilization') ?? null

  const nextInherited: EditArgRow[] = []
  for (const [canon, entry] of inheritedByCanon.entries()) {
    const userRow = overriddenInheritedByCanon.get(canon)
    const prev = existingRowByCanon.get(canon)
    const initOverride = inheritedOverrideByCanon.get(canon)
    const initBaselineVal = initOverride ? initOverride.value : entry.value
    if (userRow) {
      const curVal = stringToArgVal(userRow.value)
      nextInherited.push({
        ...userRow,
        baselineValue: initBaselineVal,
        defaultValue: entry.value,
        userOverridden: curVal !== entry.value,
      })
    } else {
      nextInherited.push({
        id: prev?.id ?? nextEditRowId(),
        kind: 'inherited',
        name: initOverride?.rawName ?? entry.rawName,
        value: argValToString(initBaselineVal),
        baselineValue: initBaselineVal,
        defaultValue: entry.value,
        userOverridden: Boolean(initOverride && initOverride.value !== entry.value),
      })
    }
  }

  const customRows = draft.args.filter((row) => row.kind === 'custom')
  draft.args = [
    ...nextManaged,
    ...(memRow ? [memRow] : []),
    ...nextInherited,
    ...customRows,
  ]

  draft.command = projectUserOverridesOntoCommand(
    baseline.command ?? '',
    draft,
    baseline,
    engine,
  )
}

/**
 * 恢复原命令:把命令与命令相关参数(上下文/KV/显存占比/启动参数行)恢复到进入抽屉时的原始基线,
 * 保留镜像名与环境变量草稿;与「清空自定义命令(command: "")」区分开。
 */
export function restoreOriginalCommand(
  draft: EditDeploymentDraft,
  baseline: DeploymentEditConfigOut,
  engine?: string,
): void {
  const fresh = createEditDraft(baseline, engine)
  draft.max_model_len = fresh.max_model_len
  draft.kv_cache_dtype = fresh.kv_cache_dtype
  draft.gpu_memory_utilization = fresh.gpu_memory_utilization
  draft.memory_utilization_flag = fresh.memory_utilization_flag
  draft.args = fresh.args
  draft.command = fresh.command
  draft.commandMode = fresh.commandMode
  draft.mirrorAutoCommand = null
}

/** 检查普通启动参数是否命中专用字段、平台托管项或后端 protected_flags */
function restrictedArgError(
  canonicalName: string,
  rawName: string,
  baseline: DeploymentEditConfigOut,
  memoryFlag: string | null,
  engine?: string,
): string | null {
  if (isDedicatedContextArg(canonicalName, engine)) {
    return `参数「${rawName}」对应最大上下文长度，请使用上方的专用字段修改`
  }
  if (DEDICATED_KV_ARGS.has(canonicalName)) {
    return `参数「${rawName}」对应 KV 缓存精度，请使用上方的专用字段修改`
  }
  if (isDedicatedGpuUtilArg(canonicalName, memoryFlag)) {
    return `参数「${rawName}」对应显存占比，请使用显存占比参数行修改`
  }
  const protectedCanons = collectProtectedArgCanons(baseline)
  if (protectedCanons.has(canonicalName)) {
    return `参数「${rawName}」为平台管理或受保护项，不能通过普通启动参数修改`
  }
  return null
}

/** 构建增量/命令请求的稳定签名(键名与数组排序后序列化,用于提交前一致性核对) */
export function serializeEditPayload(payload: DeploymentEditInspectPayload): string {
  const ordered: Record<string, unknown> = { version: payload.version }
  if (payload.image !== undefined) ordered.image = payload.image
  if (payload.command !== undefined) ordered.command = payload.command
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
 * 校验编辑草稿并计算相对基准配置的最小请求负载:
 * - 未做修改或全部改回原值 → hasChanges=false;
 * - 任一输入非法 → valid=false 并给出字段/行级错误;
 * - 增量模式:输出 image/max_model_len/kv_cache_dtype/gpu_memory_utilization/set_args/remove_args/env,不传 command;
 * - 命令模式(manual/cleared):输出 command(以及改动过的 image/env),与 set_args/remove_args/显存占比/上下文/KV 严格互斥;
 * - 不回传只读字段(managed_args)和未改动的引擎默认项(inherited_args)。
 */
export function evaluateEditDraft(
  baseline: DeploymentEditConfigOut,
  draft: EditDeploymentDraft,
  engine?: string,
  nnodes?: number | null,
): EditDraftEvaluation {
  const fieldErrors: EditDraftEvaluation['fieldErrors'] = {}
  const argRowErrors: Record<number, string> = {}
  const envRowErrors: Record<number, string> = {}
  const removedProtectedErrors: string[] = []
  const errors: string[] = []

  const effectiveEngine = engine ?? baseline.engine
  const effectiveNnodes = nnodes ?? baseline.nnodes ?? 1
  const payload: DeploymentEditInspectPayload = {
    version: baseline.version,
  }

  const commandLockReason = getCommandMappingLockReason(
    draft.command,
    draft.commandMode,
    effectiveEngine,
    baseline,
    draft.mirrorAutoCommand,
  )

  // 1. 镜像名(增量模式与命令模式均可同传;未改动或 image_editable=false 不提交)
  if (isImageEditable(baseline)) {
    const baseImage = (baseline.image ?? '').trim()
    const rawDraftImage = draft.image
    if (rawDraftImage.includes('\0') || /[\r\n]/.test(rawDraftImage)) {
      fieldErrors.image = '镜像名不能包含换行或空字符'
      errors.push(fieldErrors.image)
    } else {
      const trimmedImage = rawDraftImage.trim()
      if (trimmedImage !== baseImage) {
        payload.image = trimmedImage
      }
    }
  }

  // 2. 环境变量(增量模式与命令模式均可同传)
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
      if (!envRowErrors[existingRowId]) envRowErrors[existingRowId] = dupMsg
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

  let argsChanged = false

  // 3. 命令模式 vs 增量模式(严格互斥)
  if (draft.commandMode === 'cleared') {
    // 仅当 command_override=true 清空自定义命令时提交 command: ""
    if (baseline.command_override === true) {
      payload.command = ''
      argsChanged = true
    }
  } else if (draft.commandMode === 'manual') {
    const trimmedCmd = draft.command.trim()
    const baseCmd = (baseline.command ?? '').trim()
    if (!trimmedCmd) {
      fieldErrors.command = '完整启动命令不能为空，请填写命令或点击「恢复原命令」'
      errors.push(fieldErrors.command)
    } else if (!tokenizeWithSpans(trimmedCmd)) {
      fieldErrors.command = '完整启动命令引号不配对，请检查单引号或双引号'
      errors.push(fieldErrors.command)
    } else {
      const placeholderIssues = commandPlaceholderIssues(
        trimmedCmd,
        effectiveNnodes,
        effectiveEngine,
      )
      if (placeholderIssues.length) {
        fieldErrors.command = placeholderIssues[0]
        errors.push(...placeholderIssues)
      }
    }

    // 逐行映射启用时,校验用户在表单中手输的显存占比与自定义行重名/非法输入
    if (!commandLockReason) {
      if (
        draft.memory_utilization_flag &&
        draft.gpu_memory_utilization !== null &&
        (!Number.isFinite(draft.gpu_memory_utilization) ||
          draft.gpu_memory_utilization <= 0 ||
          draft.gpu_memory_utilization > 1)
      ) {
        fieldErrors.gpu_memory_utilization = '显存占比必须大于 0 且不超过 1'
        errors.push(fieldErrors.gpu_memory_utilization)
      }

      const seenArgCanon = new Map<string, EditArgRow>()
      for (const row of draft.args) {
        if (row.kind === 'managed' || row.kind === 'memory_utilization') {
          const canon = canonicalArgName(row.name)
          if (canon) seenArgCanon.set(canon, row)
          continue
        }
        const trimmedName = row.name.trim()
        if (!trimmedName) {
          argRowErrors[row.id] = '启动参数名不能为空'
          errors.push(argRowErrors[row.id])
          continue
        }
        if (!ARG_NAME_REGEX.test(trimmedName)) {
          argRowErrors[row.id] = `启动参数名「${trimmedName}」格式无效，须以 - 或 -- 开头`
          errors.push(argRowErrors[row.id])
          continue
        }
        const canon = canonicalArgName(trimmedName)
        const existed = seenArgCanon.get(canon)
        if (existed) {
          const dupMsg = `启动参数名「${trimmedName}」重复（_ 与 - 等价）`
          argRowErrors[row.id] = dupMsg
          if (existed.kind === 'custom' && !argRowErrors[existed.id]) {
            argRowErrors[existed.id] = dupMsg
          }
          errors.push(dupMsg)
          continue
        }
        seenArgCanon.set(canon, row)
      }
    }

    if (trimmedCmd && trimmedCmd !== baseCmd) {
      payload.command = trimmedCmd
      argsChanged = true
    }
  } else {
    // 增量模式(auto 或 override_baseline 未改命令)
    // 3.1 最大上下文长度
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

    // 3.2 KV 缓存精度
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

    // 3.3 显存占比(位于启动参数内)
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
        payload.gpu_memory_utilization = Number(draftUtil.toPrecision(12))
      }
    }

    // 3.4 启动参数(区分 managed / memory_utilization / inherited / custom)
    const { customByCanon } = splitBaselineArgs(baseline, draft.memory_utilization_flag)
    const seenArgCanon = new Map<string, EditArgRow>()
    const setArgs: Record<string, string | null> = {}
    const removeArgs: string[] = []

    // 先登记只读行、显存占比行和默认行,保证手输重名 custom 行时明确报错在 custom 行且不锁定它
    for (const row of draft.args) {
      if (row.kind === 'custom') continue
      const canon = canonicalArgName(row.name)
      if (canon && !seenArgCanon.has(canon)) {
        seenArgCanon.set(canon, row)
      }
    }

    const seenCustomCanons = new Set<string>()
    for (const row of draft.args) {
      if (row.kind === 'managed' || row.kind === 'memory_utilization') {
        continue
      }

      if (row.kind === 'inherited') {
        const trimmedName = row.name.trim()
        const normalizedVal = stringToArgVal(row.value)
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
          const hitPlaceholder = PLATFORM_PLACEHOLDERS.find((token) =>
            normalizedVal.includes(token),
          )
          if (hitPlaceholder) {
            argRowErrors[row.id] = `启动参数「${trimmedName}」的值不能包含平台占位符 ${hitPlaceholder}`
            errors.push(argRowErrors[row.id])
            continue
          }
        }
        // 仅回传相对基线发生改动的默认行;换镜像自动刷新出的未改动默认行绝不回传
        const isUnchangedFromBaseline = normalizedVal === (row.baselineValue ?? null)
        const isMirrorDefaultUnmodified =
          draft.mirrorAutoCommand !== null &&
          !row.userOverridden &&
          normalizedVal === (row.defaultValue ?? null)
        if (!isUnchangedFromBaseline && !isMirrorDefaultUnmodified) {
          setArgs[trimmedName] = normalizedVal
        }
        continue
      }

      // kind === 'custom'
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
      const existed = seenArgCanon.get(canon)
      if (existed) {
        const dupMsg = `启动参数名「${trimmedName}」在组内重复（_ 与 - 等价）`
        argRowErrors[row.id] = dupMsg
        if (existed.kind === 'custom' && !argRowErrors[existed.id]) {
          argRowErrors[existed.id] = dupMsg
        }
        errors.push(dupMsg)
        continue
      }
      seenArgCanon.set(canon, row)
      seenCustomCanons.add(canon)

      const normalizedVal = stringToArgVal(row.value)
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
        const hitPlaceholder = PLATFORM_PLACEHOLDERS.find((token) =>
          normalizedVal.includes(token),
        )
        if (hitPlaceholder) {
          argRowErrors[row.id] = `启动参数「${trimmedName}」的值不能包含平台占位符 ${hitPlaceholder}`
          errors.push(argRowErrors[row.id])
          continue
        }
      }

      const baseEntry = customByCanon.get(canon)
      const unchanged =
        baseEntry !== undefined &&
        baseEntry.rawName === trimmedName &&
        baseEntry.value === normalizedVal
      if (!unchanged) {
        const restricted = restrictedArgError(
          canon,
          trimmedName,
          baseline,
          draft.memory_utilization_flag,
          effectiveEngine,
        )
        if (restricted) {
          argRowErrors[row.id] = restricted
          errors.push(restricted)
          continue
        }
        setArgs[trimmedName] = normalizedVal
      }
    }

    for (const [canon, baseEntry] of customByCanon.entries()) {
      if (!seenCustomCanons.has(canon)) {
        const restricted = restrictedArgError(
          canon,
          baseEntry.rawName,
          baseline,
          draft.memory_utilization_flag,
          effectiveEngine,
        )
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
    argsChanged =
      payload.set_args !== undefined ||
      payload.remove_args !== undefined ||
      payload.gpu_memory_utilization !== undefined
  }

  const envChanged = payload.env !== undefined
  const hasChanges =
    payload.image !== undefined ||
    payload.command !== undefined ||
    payload.max_model_len !== undefined ||
    payload.kv_cache_dtype !== undefined ||
    payload.gpu_memory_utilization !== undefined ||
    payload.set_args !== undefined ||
    payload.remove_args !== undefined ||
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
    commandLockReason,
    payload,
    signature: serializeEditPayload(payload),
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
 * 判定错误是否属于原节点离线/不在当前集群等硬性不可原地编辑错误:
 * 此类限制不可强制绕过,需保留草稿、禁止提交并给出简短提示。
 */
export function isNodeUnavailableError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  const candidate = error as { message?: string }
  const msg = typeof candidate.message === 'string' ? candidate.message : ''
  return /原节点已离线|原节点离线|节点已离线|节点离线|不在当前集群|无法原地编辑|node.*offline|node.*unavailable/i.test(
    msg,
  )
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
    if (/停止|节点|设备|显存|卡|占用|副本|状态|命令|参数|环境变量|离线|集群/i.test(msg)) {
      return false
    }
    return true
  }
  return false
}

/** 提取可读错误文案 */
export function extractEditErrorMessage(error: unknown, fallback: string): string {
  if (isHttpError(error) && error.message) return error.message
  if (error instanceof Error && error.message) return error.message
  if (
    typeof error === 'object' &&
    error !== null &&
    typeof (error as { message?: unknown }).message === 'string'
  ) {
    const msg = (error as { message: string }).message.trim()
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

/** 供测试和外层复用的前缀判定导出 */
export { entryPrefix }
