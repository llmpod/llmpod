import type { HttpRequestMeta } from '@repo/http-client'
import { request } from './request'

/** 节点状态：online=在线 | offline=离线 | maintenance=维护 | busy=繁忙 | drained=已排空 */
export type NodeStatus = 'online' | 'offline' | 'maintenance' | 'busy' | 'drained'

/** 推理接入模式：direct=直连 | tunnel=隧道 */
export type NodeNetworkMode = 'direct' | 'tunnel'

/** 节点安装方式：docker | udocker | auto（交互自动选择） */
export type NodeDeployer = 'docker' | 'udocker' | 'auto'

/** 数据隧道状态：online=在线 | offline=断开 | unknown=未知 */
export type NodeTunnelStatus = 'online' | 'offline' | 'unknown'

/** 节点版本状态（比对基准是 manager 版本，后端已比较，前端只管渲染四态）：ok=同版 | outdated=落后 | newer=超前 | unknown=未上报 */
export type NodeVersionStatus = 'ok' | 'outdated' | 'newer' | 'unknown'

/** 节点实时资源使用摘要（对应后端 NodeRuntimeOut；数据来自 Manager 心跳缓冲，非 DB） */
export interface NodeRuntime {
  /** CPU 使用率 0-100 */
  cpu_percent: number
  /** 已用内存 GB（总量读节点静态字段 memory_gb） */
  memory_used_gb: number
  /** 内存使用率 0-100 */
  memory_percent: number
  /** 根分区总量 GB */
  disk_total_gb: number
  /** 根分区已用 GB */
  disk_used_gb: number
  /** 根分区使用率 0-100 */
  disk_percent: number
  /** GPU 数量 */
  gpu_count: number
  /** 全部 GPU 核心利用率均值 0-100 */
  gpu_utilization: number
  /** 全部 GPU 已用显存求和 GB */
  used_vram_gb: number
  /** 全部 GPU 显存总量求和 GB */
  total_vram_gb: number
}

/** 节点信息（对应后端 NodeDetailOut） */
export interface NodeData {
  /** 节点ID（Manager 分配的 UUID） */
  id: string
  /** 所属集群ID */
  cluster_id: number
  /** 推理接入模式：direct | tunnel（旧节点可能缺失，缺省按 direct 直连处理） */
  network_mode?: NodeNetworkMode | null
  /** 节点主机名 */
  hostname: string
  /** 节点 IP 地址 */
  ip: string
  /** 持有 ip 的物理网卡名（多机分布式通信 SOCKET_IFNAME 注入用；空=节点未上报） */
  net_ifname?: string | null
  /** 备注（可空） */
  remark: string | null
  status: NodeStatus
  /** 最近一次心跳时间（可空） */
  last_heartbeat_at: string | null
  /** CPU 核数（可空） */
  cpu_cores: number | null
  /** CPU 架构，如 x86_64 / arm64（可空） */
  cpu_arch: string | null
  /** 内存总量 GB（可空） */
  memory_gb: number | null
  /** 节点上报的能力标签列表（如 docker_cleanup / udocker / udocker_uninstall / udocker_cleanup / udocker_purge） */
  capabilities?: string[] | null
  /** 允许该节点使用的能力标签列表 */
  allowed_capabilities?: string[] | null
  created_at: string
  updated_at: string
  /** 所属集群名（派生字段，无关联时为 null） */
  cluster_name: string | null
  /** 节点详情中的 udocker 关联部署 ID 列表（含已停止部署） */
  udocker_deployments?: string[] | null
  /** 节点控制 WebSocket 是否已连接：true=在线 | false=断开 | null=未知 */
  control_online?: boolean | null
  /** 最近一次升级结果说明（由节点升级回传装配） */
  upgrade_message?: string | null
  /** 数据隧道状态：online | offline | unknown（直连为空/不涉及） */
  tunnel_status?: NodeTunnelStatus | null
  /** 数据隧道地址配置或协议协商错误及处理建议 */
  tunnel_error?: string | null
  /** 网关最后观测数据隧道状态的 Unix 时间戳（秒） */
  tunnel_observed_at?: number | null
  /** 节点运行的 llmpod 版本（null = 未上报/存量节点） */
  version: string | null
  /** 版本状态（比对基准是 manager 版本，前端不比较，直接渲染） */
  version_status: NodeVersionStatus
  /** 实时资源使用摘要（在线节点为对象，离线节点为 null，勿当 0 用） */
  runtime: NodeRuntime | null
}

/** 节点分页数据（GET /api/v1/admin/nodes） */
export interface NodePageData {
  items: NodeData[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

/** 列出节点查询参数 */
export interface ListNodesParams {
  /** 集群ID */
  cluster_id?: number
  /** 节点状态，不传则列出全部 */
  status?: NodeStatus
  /** 页码，从1开始 */
  page?: number
  /** 每页条数，最大100 */
  page_size?: number
}

/** 列出节点（GET /api/v1/admin/nodes）；meta 可选，静默轮询传 { silentError: true } 抑制统一错误提示 */
export function listNodes(
  params: ListNodesParams,
  signal?: AbortSignal,
  meta?: HttpRequestMeta,
): Promise<NodePageData> {
  return request({ url: '/admin/nodes', method: 'GET', params, signal, meta })
}

/** 获取节点详情（GET /api/v1/admin/nodes/{node_id}） */
export function getNode(nodeId: string): Promise<NodeData> {
  return request({ url: `/admin/nodes/${nodeId}`, method: 'GET' })
}

/** 更新节点请求体：均为可选，不传则不修改（硬件信息由节点上报，不可手改） */
export interface UpdateNodePayload {
  /** 节点备注 */
  remark?: string
  /** 节点状态调度 */
  status?: NodeStatus
}

/** 更新节点（POST /api/v1/admin/nodes/{node_id}/update） */
export function updateNode(nodeId: string, data: UpdateNodePayload): Promise<NodeData> {
  return request({ url: `/admin/nodes/${nodeId}/update`, method: 'POST', data })
}

/** 注销数据清理回执（对应后端 NodeCleanupReport） */
export interface NodeCleanupReport {
  /** 已删除的模型副本数 */
  models_removed: number
  /** 已保留的模型副本数 */
  models_retained: number
  /** 已删除的推理镜像数 */
  images_removed: number
  /** 已保留的推理镜像数 */
  images_retained: number
  /** 清理过程中的告警信息 */
  warnings: string[]
}

/**
 * 注销回执（对应后端 NodeDeleteData）。
 * deleted 表示管理端记录是否已删除；cleaned=false 表示机器上的卸载未确认；
 * 请求清理时 cleanup 返回模型/镜像删除与保留计数及 warnings。
 */
export interface NodeDeleteData {
  /** 节点ID */
  id: string
  /** 管理端节点记录是否已删除 */
  deleted: boolean
  /** 是否向在线节点下发过自清理通知（强制移除恒为 false） */
  notified: boolean
  /** udocker 已回执卸载成功或 Docker 节点已断开控制连接（false 表示机器侧卸载未确认） */
  cleaned: boolean
  /** 勾选数据清理时节点返回的实际结果（缺失/null 表示未收到清理回执） */
  cleanup?: NodeCleanupReport | null
  /** 本次连带删除的部署ID；普通注销恒为空数组 */
  deleted_deployments: string[]
}

/** 注销节点查询参数：普通注销不传清理参数；force 与清理参数互斥；delete_all 单独传 */
export interface DeleteNodeOptions {
  /** 强制移除：仅控制离线时可用，单独传 force=true；级联删除该节点上的部署 */
  force?: boolean
  /** 删除当前节点下载且可确认归属的模型副本（需控制在线 + docker_cleanup/udocker_cleanup + platform:model:delete） */
  delete_models?: boolean
  /** 删除当前节点拉取且未使用的推理镜像（需控制在线 + docker_cleanup/udocker_cleanup） */
  delete_images?: boolean
  /** 清理全部节点数据，已包含模型和推理镜像（只传 delete_all=true；需控制在线 + docker_cleanup/udocker_purge + platform:model:delete） */
  delete_all?: boolean
}

/** 普通/udocker 卸载最长等待 45s，前端超时留余量到 60s */
export const DELETE_NODE_TIMEOUT_MS = 60_000
/** 含数据清理时后端最长等待 150s，前端超时留余量到 165s */
export const DELETE_NODE_CLEANUP_TIMEOUT_MS = 165_000

/**
 * 注销节点（POST /api/v1/admin/nodes/{node_id}/delete）。
 * 参数均为查询参数：
 * - 普通注销：不传清理参数，保留模型和推理镜像；
 * - force=true：仅控制离线时可用，单独传 force=true；
 * - delete_all=true：只传 delete_all=true（已包含模型和推理镜像）；
 * - delete_models=true / delete_images=true：可单独或同时授权。
 */
export function deleteNode(
  nodeId: string,
  options?: DeleteNodeOptions,
  meta?: HttpRequestMeta,
): Promise<NodeDeleteData> {
  let params: Record<string, boolean> | undefined
  let hasCleanup = false
  if (options?.force) {
    params = { force: true }
  } else if (options?.delete_all) {
    params = { delete_all: true }
    hasCleanup = true
  } else {
    const next: Record<string, boolean> = {}
    if (options?.delete_models) {
      next.delete_models = true
      hasCleanup = true
    }
    if (options?.delete_images) {
      next.delete_images = true
      hasCleanup = true
    }
    if (Object.keys(next).length > 0) params = next
  }
  return request({
    url: `/admin/nodes/${nodeId}/delete`,
    method: 'POST',
    params,
    timeout: hasCleanup ? DELETE_NODE_CLEANUP_TIMEOUT_MS : DELETE_NODE_TIMEOUT_MS,
    ...(meta ? { meta } : {}),
  })
}

/** 节点升级下发结果（POST /api/v1/admin/nodes/{node_id}/upgrade） */
export interface NodeUpgradeItem {
  /** 节点ID */
  id: string
  /** 升级指令是否已下发（true 仅代表送达，不代表升级完成） */
  dispatched: boolean
  /** 未下发原因（中文可直接展示，如「节点不在线」；下发成功时为 null） */
  reason: string | null
}

/**
 * 下发节点升级（POST /api/v1/admin/nodes/{node_id}/upgrade，无 body）。
 * 返回只代表指令送达：完成信号 = 列表 version_status 翻 ok（镜像预载 <30s，需拉取则分钟级），
 * 节点 status 全程 online 无「升级中」态；节点侧失败（拉取失败/回滚/存量节点不支持）只在审计页。
 */
export function upgradeNode(nodeId: string): Promise<NodeUpgradeItem> {
  return request({ url: `/admin/nodes/${nodeId}/upgrade`, method: 'POST' })
}

/** 签发节点引导令牌请求体（POST /api/v1/admin/nodes/bootstrap-token）；传参原则：未修改的字段不传，空值传 null 不传空串 */
export interface BootstrapTokenPayload {
  /** 目标集群 ID（必填，须存在且 active，否则 404） */
  cluster_id: number
  /** 安装方式：docker | udocker | auto（提交 auto 允许首次安装时在终端选择 Docker 或 udocker；不传则沿用旧版 Docker 流程） */
  deployer?: NodeDeployer
  /** 推理接入模式：direct（直连，默认）| tunnel（隧道） */
  network_mode?: NodeNetworkMode
  /** 允许在交互安装时选择/切换直连或隧道 */
  allow_mode_switch?: boolean
  /** 令牌有效期（秒），后端 clamp 到 [60, 86400]，缺省 28800（8h） */
  ttl?: number
  /** 节点间互通的 IPv4 地址；交互安装可在终端选择，无人值守安装必填；多机部署即使使用隧道也需要节点互通 */
  node_ip?: string
  /** 节点容器名（仅适用于 Docker；缺省 llmpod-node，同机多节点时才需要改） */
  container_name?: string
  /** 节点数据卷（仅适用于 Docker；docker 具名卷或宿主绝对路径，缺省 llmpod-node-data） */
  data_volume?: string
  /** 宿主侧模型目录（仅适用于 Docker；留空与 Manager 配置对齐） */
  model_host_dir?: string
  /** 额外挂载列表（仅适用于 Docker；每条 src:dst[:mode]，最多 16 条不可重复） */
  extra_mounts?: string[]
  /** 节点镜像 ref（仅适用于 Docker；缺省使用管理端当前版本） */
  image?: string
}

/** 签发结果（对应后端 BootstrapTokenData） */
export interface BootstrapTokenData {
  /** 回显目标集群 ID */
  cluster_id: number | null
  /** 短期 HMAC 引导令牌（已拼进 command，一般无需单独展示） */
  token: string | null
  /** 令牌过期时间（ISO8601 UTC，展示需转本地时区） */
  expires_at: string | null
  /** 后端拼好的完整可粘贴 curl 命令（目标机器 shell 直接执行，前端只展示/复制，不自行拼接） */
  command: string | null
}

/**
 * 签发节点引导令牌（POST /api/v1/admin/nodes/bootstrap-token）。
 * 返回的 command 引导脚本可重复执行（幂等：同名容器先删再起，node_id 存数据卷身份不变）；
 * 令牌有效期内可重复使用（可引导多台机器）。
 */
export function createBootstrapToken(data: BootstrapTokenPayload): Promise<BootstrapTokenData> {
  return request({ url: '/admin/nodes/bootstrap-token', method: 'POST', data })
}

/** 生成节点注册演示命令(仅 quick-setup 向导 mock 模式(VITE_USE_SETUP_MOCK=true,无后端)兜底;真实命令一律走 bootstrap-token 接口由后端拼接) */
export function buildRegisterCommand(pool: string): string {
  return [
    `curl -fsSL 'https://api.ai-platform.com/agent/install.sh' | sudo bash -s -- \\`,
    `  --server=api.ai-platform.com:8443 \\`,
    `  --pool=${pool} \\`,
    `  --token=$(uuidgen)`,
  ].join('\n')
}
