import type { BootstrapTokenPayload, NodeNetworkMode } from '@/api/node'

/** 令牌默认有效期（秒）：8 小时 */
export const BOOTSTRAP_TTL_DEFAULT = 28800

/** 默认推理接入模式：直连 */
export const DEFAULT_NETWORK_MODE: NodeNetworkMode = 'direct'

/** 额外挂载上限（后端限制 16 条） */
export const MAX_MOUNTS = 16

/** 接入模式选项（NodeRegisterModal 与 quick-setup StepNodes 共用） */
export const NETWORK_MODE_OPTIONS: { label: string; value: NodeNetworkMode }[] = [
  { label: '直连（默认）', value: 'direct' },
  { label: '隧道', value: 'tunnel' },
]

/** 接入模式说明（简洁交代网络前提与终端切换/重连语义） */
export const NETWORK_MODE_HINTS: Record<NodeNetworkMode, string> = {
  direct:
    '直连要求网关能访问节点推理引擎端口；首次安装可在终端选择 Docker 或 udocker 并切换接入模式，已有节点重连沿用原模式。',
  tunnel:
    '隧道由节点主动连接网关，无需网关反向访问引擎端口；多机部署即使使用隧道也需要节点间互通。首次安装可在终端选择 Docker 或 udocker 并切换接入模式，已有节点重连沿用原模式。',
}

/** 额外挂载行：src 宿主目录/具名卷 + dst 容器内绝对路径 + mode（ro/rw/z，空=不指定） */
export interface MountRow {
  src: string
  dst: string
  mode: string
}

/** 注册节点表单值 */
export interface RegisterFormValues {
  cluster_id: number | null
  network_mode: NodeNetworkMode
  ttl: number
  node_ip: string
  container_name: string
  data_volume: string
  image: string
  model_host_dir: string
  mounts: MountRow[]
}

/** 严格 IPv4 校验（逐段 0-255）；空串放行（交互安装可在终端选择，无人值守安装必填） */
export function isValidIpv4(value: string): boolean {
  if (!/^(\d{1,3})(\.\d{1,3}){3}$/.test(value)) return false
  return value.split('.').every((seg) => {
    if (seg.length > 1 && seg.startsWith('0')) return false
    const num = Number(seg)
    return num >= 0 && num <= 255
  })
}

/** docker 具名卷（同容器名规则）或宿主绝对路径（路径段仅 [A-Za-z0-9._-]，拒 .. 段与裸 /） */
export function isValidVolumeOrPath(value: string): boolean {
  if (/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$/.test(value)) return true
  if (!value.startsWith('/') || value === '/') return false
  if (!/^[A-Za-z0-9._/-]+$/.test(value)) return false
  return value.split('/').slice(1).every((seg) => seg !== '' && seg !== '..')
}

/** 绝对路径（容器内目录/宿主侧目录通用；段仅 [A-Za-z0-9._-]，拒 .. 段，允许可选尾斜杠） */
export function isValidAbsPath(value: string): boolean {
  if (!/^\/[A-Za-z0-9._-]+(\/[A-Za-z0-9._-]+)*\/?$/.test(value)) return false
  return value
    .replace(/\/+$/, '')
    .split('/')
    .slice(1)
    .every((seg) => seg !== '..')
}

/** 镜像 ref 全形态（registry/repo:tag@digest，不含 +） */
export function isValidImageRef(value: string): boolean {
  return /^[a-zA-Z0-9][a-zA-Z0-9._/:@-]{0,255}$/.test(value)
}

/**
 * 构造快速向导签发引导令牌请求体：
 * 始终携带 cluster_id、deployer=auto、allow_mode_switch=true 与当前选择的 network_mode，
 * 避免仅传 cluster_id 回落到旧版 Docker 安装流程。
 */
export function buildQuickSetupBootstrapPayload(
  clusterId: number,
  networkMode: NodeNetworkMode = DEFAULT_NETWORK_MODE,
): BootstrapTokenPayload {
  return {
    cluster_id: clusterId,
    deployer: 'auto',
    allow_mode_switch: true,
    network_mode: networkMode,
  }
}

/**
 * 构造注册节点弹窗签发引导令牌请求体：
 * 始终携带 cluster_id、deployer=auto、allow_mode_switch=true 与 network_mode；
 * 可选高级字段仅在用户输入非空/非默认值时附加，保持返回命令干净。
 */
export function buildRegisterBootstrapPayload(model: RegisterFormValues): BootstrapTokenPayload {
  const mounts = model.mounts
    .filter((row) => row.src.trim() && row.dst.trim())
    .map((row) =>
      row.mode
        ? `${row.src.trim()}:${row.dst.trim()}:${row.mode}`
        : `${row.src.trim()}:${row.dst.trim()}`,
    )
  return {
    cluster_id: model.cluster_id!,
    deployer: 'auto',
    allow_mode_switch: true,
    network_mode: model.network_mode,
    ...(model.ttl !== BOOTSTRAP_TTL_DEFAULT && { ttl: model.ttl }),
    ...(model.node_ip.trim() && { node_ip: model.node_ip.trim() }),
    ...(model.container_name.trim() && { container_name: model.container_name.trim() }),
    ...(model.data_volume.trim() && { data_volume: model.data_volume.trim() }),
    ...(model.image.trim() && { image: model.image.trim() }),
    ...(model.model_host_dir.trim() && { model_host_dir: model.model_host_dir.trim() }),
    ...(mounts.length > 0 && { extra_mounts: mounts }),
  }
}
