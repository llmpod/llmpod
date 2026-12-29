import type { UserInfoData } from '@/api/auth'
import type { DeleteNodeOptions, NodeCleanupReport, NodeData, NodeDeleteData } from '@/api/node'
import {
  isUdockerNode,
  resolveControlState,
  type NodeControlState,
} from './useStore'

/** 注销节点所需权限码 */
export const PERM_NODE_DELETE = 'platform:node:delete'
/** 删除模型或清理全部节点数据额外所需权限码 */
export const PERM_MODEL_DELETE = 'platform:model:delete'

/** 节点安装方式（按 capabilities 是否包含 udocker 区分） */
export type NodeInstaller = 'docker' | 'udocker'

/** 注销操作模式 */
export type DecommissionMode = 'normal' | 'cleanup_partial' | 'cleanup_all' | 'force'

/** 单项操作可用性判定 */
export interface CapabilityGate {
  allowed: boolean
  reason: string | null
}

/** 当前用户的注销权限集合 */
export interface DecommissionPermissions {
  canDeleteNode: boolean
  canDeleteModel: boolean
}

/** 注销前置分析状态（由最新节点详情 + 用户权限派生） */
export interface DecommissionState {
  installer: NodeInstaller
  controlState: NodeControlState
  capabilities: string[]
  udockerDeployments: string[]
  normal: CapabilityGate
  deleteModels: CapabilityGate
  deleteImages: CapabilityGate
  deleteAll: CapabilityGate
  force: CapabilityGate
}

/** 用户在注销弹窗内选择的操作与清理选项 */
export interface DecommissionSelection {
  mode: DecommissionMode
  deleteModels: boolean
  deleteImages: boolean
}

/** 注销回执的结构化摘要 */
export interface DecommissionResultSummary {
  deleted: boolean
  cleaned: boolean
  severity: 'success' | 'warning' | 'error'
  headline: string
  requestedCleanup: boolean
  requestedForce: boolean
  needsVerification: boolean
  missingCleanupReceipt: boolean
  cleanupAllZero: boolean
  cleanup: NodeCleanupReport | null
  deletedDeployments: string[]
  notices: string[]
}

/**
 * 解析当前用户对节点注销的权限：
 * - 超管直接放行；
 * - 若用户信息包含 permissions 数组，则按精确权限码校验；
 * - 若后端 /auth/me 未下发 permissions，前端不误拦（由后端接口最终校验并在 403 时保留提示）。
 */
export function resolveDecommissionPermissions(
  userInfo?: Pick<UserInfoData, 'is_superuser' | 'permissions'> | null,
): DecommissionPermissions {
  if (!userInfo || userInfo.is_superuser) {
    return { canDeleteNode: true, canDeleteModel: true }
  }
  if (!Array.isArray(userInfo.permissions)) {
    return { canDeleteNode: true, canDeleteModel: true }
  }
  return {
    canDeleteNode: userInfo.permissions.includes(PERM_NODE_DELETE),
    canDeleteModel: userInfo.permissions.includes(PERM_MODEL_DELETE),
  }
}

/**
 * 分析节点注销前置条件：
 * - 按 control_online 判断控制连接（在线/断开/未知），维护或已排空节点也可能断开控制连接；
 * - 按 capabilities 中是否包含 udocker 区分安装方式；
 * - 旧节点缺少对应能力（docker_cleanup / udocker_uninstall / udocker_cleanup / udocker_purge）时禁选且不得下发清理参数；
 * - udocker 在线注销需要 udocker_uninstall 且须先解除 udocker_deployments 列出的全部关联部署（含已停止部署）。
 */
export function analyzeDecommissionState(
  node: NodeData,
  permissions: DecommissionPermissions = { canDeleteNode: true, canDeleteModel: true },
): DecommissionState {
  const installer: NodeInstaller = isUdockerNode(node) ? 'udocker' : 'docker'
  const controlState = resolveControlState(node.control_online)
  const capabilities = Array.isArray(node.capabilities) ? node.capabilities : []
  const capSet = new Set(capabilities)
  const udockerDeployments = Array.isArray(node.udocker_deployments)
    ? node.udocker_deployments.filter((item): item is string => Boolean(item))
    : []

  const deny = (reason: string): CapabilityGate => ({ allowed: false, reason })
  const allow: CapabilityGate = { allowed: true, reason: null }

  if (!permissions.canDeleteNode) {
    const noPerm = deny(`缺少节点注销权限（${PERM_NODE_DELETE}）`)
    return {
      installer,
      controlState,
      capabilities,
      udockerDeployments,
      normal: noPerm,
      deleteModels: noPerm,
      deleteImages: noPerm,
      deleteAll: noPerm,
      force: noPerm,
    }
  }

  // udocker 在线卸载前置条件
  const udockerOnlineBlocker = (): string | null => {
    if (installer !== 'udocker' || controlState !== 'online') return null
    if (!capSet.has('udocker_uninstall')) {
      return '旧版 udocker 节点缺少 udocker_uninstall 能力，暂不支持在线卸载'
    }
    if (udockerDeployments.length > 0) {
      return `存在 ${udockerDeployments.length} 个关联部署（含已停止部署），请先解除所有关联部署后再注销`
    }
    return null
  }

  const normalBlocker = udockerOnlineBlocker()
  const normal = normalBlocker ? deny(normalBlocker) : allow

  // 在线清理通用前提
  const onlineCleanupBlocker = (requiredCap: string, requireModelPerm: boolean): string | null => {
    if (requireModelPerm && !permissions.canDeleteModel) {
      return `需要模型删除权限（${PERM_MODEL_DELETE}）`
    }
    if (controlState !== 'online') {
      return '需要控制连接在线才可清理节点数据'
    }
    const udockerErr = udockerOnlineBlocker()
    if (udockerErr) return udockerErr
    if (!capSet.has(requiredCap)) {
      return `节点缺少 ${requiredCap} 能力，不得下发清理参数`
    }
    return null
  }

  const partialCap = installer === 'udocker' ? 'udocker_cleanup' : 'docker_cleanup'
  const purgeCap = installer === 'udocker' ? 'udocker_purge' : 'docker_cleanup'

  const deleteModelsErr = onlineCleanupBlocker(partialCap, true)
  const deleteImagesErr = onlineCleanupBlocker(partialCap, false)
  const deleteAllErr = onlineCleanupBlocker(purgeCap, true)

  let force: CapabilityGate
  if (controlState === 'offline') {
    force = allow
  } else if (controlState === 'online') {
    force = deny('仅控制连接离线时可用；当前控制连接在线，请走普通注销或数据清理')
  } else {
    force = deny('控制连接状态未知，请先刷新节点详情确认离线后再使用强制移除')
  }

  return {
    installer,
    controlState,
    capabilities,
    udockerDeployments,
    normal,
    deleteModels: deleteModelsErr ? deny(deleteModelsErr) : allow,
    deleteImages: deleteImagesErr ? deny(deleteImagesErr) : allow,
    deleteAll: deleteAllErr ? deny(deleteAllErr) : allow,
    force,
  }
}

/**
 * 校验当前选择是否可提交，返回不可提交原因；null 表示可以提交。
 */
export function validateDecommissionSelection(
  selection: DecommissionSelection,
  state: DecommissionState,
): string | null {
  switch (selection.mode) {
    case 'normal':
      return state.normal.allowed ? null : (state.normal.reason ?? '当前不可执行普通注销')
    case 'cleanup_partial': {
      if (!selection.deleteModels && !selection.deleteImages) {
        return '请至少选择「删除模型」或「删除推理镜像」中的一项'
      }
      if (selection.deleteModels && !state.deleteModels.allowed) {
        return state.deleteModels.reason ?? '当前不支持删除模型'
      }
      if (selection.deleteImages && !state.deleteImages.allowed) {
        return state.deleteImages.reason ?? '当前不支持删除推理镜像'
      }
      return null
    }
    case 'cleanup_all':
      return state.deleteAll.allowed ? null : (state.deleteAll.reason ?? '当前不支持清理全部节点数据')
    case 'force':
      return state.force.allowed ? null : (state.force.reason ?? '仅控制离线时可使用强制移除')
  }
}

/**
 * 按互斥与能力约束构造 POST /nodes/{id}/delete 的查询参数：
 * - 普通注销：返回 undefined（不传任何清理参数）；
 * - 删除模型/推理镜像：仅在对应能力允许时传 delete_models=true / delete_images=true；
 * - 清理全部：只传 { delete_all: true }（已包含模型和推理镜像）；
 * - 强制移除：仅控制离线时单独传 { force: true }。
 */
export function buildDeleteNodeOptions(
  selection: DecommissionSelection,
  state: DecommissionState,
): DeleteNodeOptions | undefined {
  if (selection.mode === 'force') {
    return state.force.allowed ? { force: true } : undefined
  }
  if (selection.mode === 'cleanup_all') {
    return state.deleteAll.allowed ? { delete_all: true } : undefined
  }
  if (selection.mode === 'cleanup_partial') {
    const options: DeleteNodeOptions = {}
    if (selection.deleteModels && state.deleteModels.allowed) options.delete_models = true
    if (selection.deleteImages && state.deleteImages.allowed) options.delete_images = true
    return options.delete_models || options.delete_images ? options : undefined
  }
  return undefined
}

/** 生成当前注销范围的不可恢复确认文案（每次切换清理范围时重新勾选确认） */
export function describeIrreversibleScope(
  selection: DecommissionSelection,
  state: DecommissionState,
  hostname: string,
): string {
  if (selection.mode === 'force') {
    return `我已确认强制移除离线节点「${hostname}」，将级联删除该节点有实例的全部部署（含其他节点上的多机分片），原节点身份 7 天内无法重新接入，且需人工清理原机器，此操作不可恢复。`
  }
  if (selection.mode === 'cleanup_all') {
    return state.installer === 'udocker'
      ? `我已确认注销 udocker 节点「${hostname}」并清理全部节点数据（含节点程序、运行环境、身份、本次安装的配置/日志/状态/工具及空目录、本节点独占模型与未使用推理镜像），此操作不可恢复。`
      : `我已确认注销 Docker 节点「${hostname}」并清理全部节点数据（含节点容器、托管推理容器、空闲专用具名数据卷、本节点独占模型与未使用推理镜像），此操作不可恢复。`
  }
  if (selection.mode === 'cleanup_partial') {
    const targets: string[] = []
    if (selection.deleteModels) targets.push('本节点独占下载的模型副本')
    if (selection.deleteImages) targets.push('本节点拉取且未使用的推理镜像')
    const targetText = targets.length ? `并删除${targets.join('与')}` : ''
    return `我已确认注销节点「${hostname}」${targetText}，清理后不可恢复。`
  }
  return state.installer === 'udocker'
    ? `我已确认普通注销 udocker 节点「${hostname}」（卸载节点程序、运行环境和身份，保留模型和推理镜像），此操作不可恢复。`
    : `我已确认普通注销 Docker 节点「${hostname}」（移除节点容器、托管推理容器和空闲专用具名数据卷，保留模型和推理镜像），此操作不可恢复。`
}

/**
 * 汇总注销回执：
 * - deleted=false 不得报告注销成功；
 * - cleaned=false 提示机器侧卸载未确认；
 * - 请求清理时按 cleanup 的 models_removed/models_retained/images_removed/images_retained/warnings 说明；
 * - 缺少回执、有保留项或警告时提示核实；
 * - 四项计数均为 0 时说明未找到已登记的可清理数据。
 */
export function summarizeDecommissionResult(
  result: NodeDeleteData,
  requestedOptions?: DeleteNodeOptions,
): DecommissionResultSummary {
  const deleted = result.deleted === true
  const cleaned = result.cleaned === true
  const requestedForce = Boolean(requestedOptions?.force)
  const requestedCleanup = Boolean(
    requestedOptions?.delete_models ||
      requestedOptions?.delete_images ||
      requestedOptions?.delete_all,
  )
  const cleanup = result.cleanup ?? null
  const deletedDeployments = Array.isArray(result.deleted_deployments)
    ? result.deleted_deployments
    : []

  const missingCleanupReceipt = requestedCleanup && cleanup === null
  const cleanupAllZero =
    cleanup !== null &&
    cleanup.models_removed === 0 &&
    cleanup.models_retained === 0 &&
    cleanup.images_removed === 0 &&
    cleanup.images_retained === 0

  const hasRetained =
    cleanup !== null && (cleanup.models_retained > 0 || cleanup.images_retained > 0)
  const hasWarnings = cleanup !== null && (cleanup.warnings?.length ?? 0) > 0

  const notices: string[] = []
  if (!deleted) {
    notices.push('管理端节点记录尚未删除，请核实节点状态后重试。')
  }
  if (requestedForce) {
    if (deletedDeployments.length > 0) {
      notices.push(`已级联删除 ${deletedDeployments.length} 个关联部署（含其他节点上的多机分片）。`)
    }
    notices.push('原节点身份 7 天内无法重新接入，原机器上的容器、程序与数据需人工清理。')
    notices.push('从该节点导入的原有模型记录已保留。')
  } else if (!cleaned) {
    notices.push('机器上的卸载尚未收到确认（cleaned=false），请登录目标机器核实是否已完成卸载。')
  }

  if (missingCleanupReceipt) {
    notices.push('已请求清理节点数据，但未收到节点返回的清理回执，请登录目标机器核实实际清理结果。')
  } else if (cleanup) {
    if (cleanupAllZero) {
      notices.push('未找到已登记的可清理数据（模型与推理镜像删除数和保留数均为 0）。')
    }
    if (hasRetained) {
      notices.push(
        `存在保留项（保留模型 ${cleanup.models_retained} 个、保留推理镜像 ${cleanup.images_retained} 个），如导入模型、共享或归属不明数据，请按需核实。`,
      )
    }
    if (hasWarnings) {
      notices.push(`清理过程返回 ${cleanup.warnings.length} 条告警，请查看下方明细并登录机器核实。`)
    }
  }

  const needsVerification =
    !deleted || requestedForce || !cleaned || missingCleanupReceipt || hasRetained || hasWarnings

  let severity: 'success' | 'warning' | 'error'
  let headline: string
  if (!deleted) {
    severity = 'error'
    headline = '注销未完成：管理端记录未删除'
  } else if (requestedForce) {
    severity = 'warning'
    headline = '节点已强制移除（原机器需人工清理）'
  } else if (needsVerification) {
    severity = 'warning'
    headline = '管理端记录已删除，但存在需核实事项'
  } else {
    severity = 'success'
    headline = requestedCleanup ? '节点已注销并完成数据清理' : '节点已注销'
  }

  return {
    deleted,
    cleaned,
    severity,
    headline,
    requestedCleanup,
    requestedForce,
    needsVerification,
    missingCleanupReceipt,
    cleanupAllZero,
    cleanup,
    deletedDeployments,
    notices,
  }
}
