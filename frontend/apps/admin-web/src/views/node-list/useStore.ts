import type { HttpRequestMeta } from '@repo/http-client'
import type { TableRequestContext } from '@repo/hooks'
import {
  listNodes,
  getNode,
  updateNode,
  deleteNode,
  upgradeNode,
  type DeleteNodeOptions,
  type NodeCleanupReport,
  type NodeData,
  type NodeDeleteData,
  type NodeNetworkMode,
  type NodeRuntime,
  type NodeStatus,
  type NodeTunnelStatus,
  type NodeUpgradeItem,
  type NodeVersionStatus,
} from '@/api/node'
import { listGpus, type GpuData, type GpuRuntime, type GpuStatus } from '@/api/gpu'

export type {
  DeleteNodeOptions,
  NodeCleanupReport,
  NodeData,
  NodeDeleteData,
  NodeNetworkMode,
  NodeRuntime,
  NodeStatus,
  NodeTunnelStatus,
  NodeUpgradeItem,
  NodeVersionStatus,
  GpuData,
  GpuRuntime,
  GpuStatus,
}

/** 节点控制连接三态（对应 control_online: true | false | null） */
export type NodeControlState = 'online' | 'offline' | 'unknown'

/** 列表行:节点 + 该节点的 GPU 列表(由 GPU 接口按 node_id 聚合) */
export type ComputeNode = NodeData & { gpus: GpuData[] }

/** 状态文案与标签类型映射(供表格渲染) */
export const nodeStatusMap: Record<
  NodeStatus,
  { label: string; type: 'success' | 'warning' | 'error' | 'info' | 'default' }
> = {
  online: { label: '在线', type: 'success' },
  offline: { label: '离线', type: 'error' },
  maintenance: { label: '维护', type: 'warning' },
  busy: { label: '繁忙', type: 'info' },
  drained: { label: '已排空', type: 'default' },
}

/** 接入模式文案与标签类型映射（旧节点缺省按直连处理） */
export const networkModeMap: Record<
  NodeNetworkMode,
  { label: string; type: 'default' | 'info' }
> = {
  direct: { label: '直连', type: 'default' },
  tunnel: { label: '隧道', type: 'info' },
}

/** 控制连接状态文案与标签类型映射（true=在线 | false=断开 | null=未知） */
export const controlStateMap: Record<
  NodeControlState,
  { label: string; type: 'success' | 'error' | 'default' }
> = {
  online: { label: '在线', type: 'success' },
  offline: { label: '断开', type: 'error' },
  unknown: { label: '未知', type: 'default' },
}

/** 数据隧道状态文案与标签类型映射（仅隧道节点适用；缺少状态按未知处理） */
export const tunnelStateMap: Record<
  NodeTunnelStatus,
  { label: string; type: 'success' | 'error' | 'warning' }
> = {
  online: { label: '在线', type: 'success' },
  offline: { label: '断开', type: 'error' },
  unknown: { label: '未知', type: 'warning' },
}

/** 解析节点接入模式：旧节点缺少 network_mode 时按直连（direct）处理 */
export function resolveNetworkMode(node: Pick<NodeData, 'network_mode'>): NodeNetworkMode {
  return node.network_mode === 'tunnel' ? 'tunnel' : 'direct'
}

/** 区分安装方式：按 capabilities 是否包含 udocker 判断 */
export function isUdockerNode(node: Pick<NodeData, 'capabilities'>): boolean {
  return Array.isArray(node.capabilities) && node.capabilities.includes('udocker')
}

/** 解析控制连接三态：true=online, false=offline, null/undefined=unknown */
export function resolveControlState(controlOnline: boolean | null | undefined): NodeControlState {
  if (controlOnline === true) return 'online'
  if (controlOnline === false) return 'offline'
  return 'unknown'
}

/**
 * 解析数据隧道状态：直连不涉及数据隧道，返回 null；
 * 隧道节点按 tunnel_status 返回 online | offline | unknown，缺少状态按 unknown 处理。
 */
export function resolveTunnelState(
  node: Pick<NodeData, 'network_mode' | 'tunnel_status'>,
): NodeTunnelStatus | null {
  if (resolveNetworkMode(node) !== 'tunnel') return null
  if (node.tunnel_status === 'online' || node.tunnel_status === 'offline') return node.tunnel_status
  return 'unknown'
}

/** Unix 秒级时间戳格式化为 YYYY-MM-DD HH:mm；空值显示 — */
export function formatUnixTimestamp(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return '—'
  return formatDateTime(new Date(seconds * 1000).toISOString())
}

/** 构造维护模式二次确认文案（隧道节点补充网关停收与 15 秒中断说明） */
export function buildMaintenanceConfirmText(
  node: Pick<NodeData, 'hostname' | 'network_mode'>,
  entering: boolean,
): string {
  if (!entering) {
    return `确定将节点「${node.hostname}」退出维护模式吗？退出后节点恢复参与调度。`
  }
  if (resolveNetworkMode(node) === 'tunnel') {
    return `确定将隧道节点「${node.hostname}」切换为维护模式吗？维护期间节点将停止调度新任务；网关检测到维护后将停止接收新请求，最多等待 15 秒后中断未完成的推理。`
  }
  return `确定将节点「${node.hostname}」切换为维护模式吗？维护期间节点将停止调度新任务。`
}

/** 构造升级节点二次确认文案（区分隧道中断风险，并提示结果口径与回滚重试） */
export function buildUpgradeConfirmText(
  node: Pick<NodeData, 'hostname' | 'network_mode'>,
): string {
  const interruptTip =
    resolveNetworkMode(node) === 'tunnel'
      ? '升级期间节点可能短暂离线，隧道推理会中断。'
      : '升级期间节点可能短暂离线，如经隧道接入则推理会中断。'
  return `确定将节点「${node.hostname}」升级到与管理端一致的版本吗？${interruptTip}升级结果以版本状态、升级说明和系统审计为准；若发生回滚，同一版本需手动重试。`
}

/** GPU 状态文案与标签类型映射(供 GPU 抽屉/弹窗渲染) */
export const gpuStatusMap: Record<
  GpuStatus,
  { label: string; type: 'success' | 'warning' | 'error' }
> = {
  online: { label: '在线', type: 'success' },
  stale: { label: '心跳过期', type: 'warning' },
  offline: { label: '离线', type: 'error' },
}

/** 节点版本状态文案与标签类型映射(比对基准是 manager 版本,后端已比较,前端只渲染四态) */
export const nodeVersionStatusMap: Record<
  NodeVersionStatus,
  { label: string; type: 'success' | 'warning' | 'info' | 'default' }
> = {
  ok: { label: '同版本', type: 'success' },
  outdated: { label: '可升级', type: 'warning' },
  newer: { label: '超前', type: 'info' },
  unknown: { label: '未上报', type: 'default' },
}

/** ISO8601 时间格式化为 YYYY-MM-DD HH:mm;空值显示 — */
export function formatDateTime(value: string | null): string {
  if (!value) return '—'
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return value
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 百分比文案:四舍五入取整 + %,如 12% */
export function formatPercent(value: number): string {
  return `${Math.round(value)}%`
}

/** GB 用量对文案:used/totalGB,如 45.6/64GB;total 缺失显示 — */
export function formatGbPair(used: number, total: number | null): string {
  return `${used}/${total ?? '—'}GB`
}

/** 进度条颜色:<=80 绿色(success),>80 黄色(warning),>90 红色(error) */
export function progressColor(percent: number): string {
  if (percent > 90) return 'bg-error'
  if (percent > 80) return 'bg-warning'
  return 'bg-success'
}

/** 节点 GPU 汇总(表格 GPU/显存/驱动列);无 GPU 时各字段为 — */
export interface GpuSummary {
  /** 型号 × 数量,如 A100 × 4 */
  label: string
  /** 全部 GPU 显存之和(含离线卡),如 60GB */
  vram: string
  /** 驱动版本,未安装显示"未安装" */
  driver: string
}

/** 由节点 GPU 列表推导汇总信息(型号/驱动取首卡,显存为全部 GPU 之和含离线卡) */
export function gpuSummary(gpus: GpuData[]): GpuSummary {
  const first = gpus[0]
  if (!first) return { label: '—', vram: '—', driver: '—' }
  const totalVram = Number(
    gpus
      .reduce((sum, gpu) => sum + (Number.isFinite(gpu.total_vram_gb) ? gpu.total_vram_gb : 0), 0)
      .toFixed(2),
  )
  return {
    label: `${first.name} × ${gpus.length}`,
    vram: `${totalVram}GB`,
    driver: first.driver_version ?? '未安装',
  }
}

/** 变更监听器:写操作完成后触发,供表格 refresh 联动 */
const listeners = new Set<() => void>()
export function notify(): void {
  listeners.forEach((fn) => fn())
}

/**
 * 节点数据 store:列表请求、详情、维护模式切换、升级、注销均走此单例,
 * 数据来源于 /api/v1/admin/nodes 与 /api/v1/admin/gpus 接口。
 */
export function useStore() {
  /**
   * GPU 全量结果缓存(node_id → 该节点 GPU,已按 index 升序)。
   * 列表里 GPU 型号/显存/驱动/单卡指标都来自 `/admin/gpus`,而接口只支持单个 node_id 过滤,
   * 没有批量 node_ids —— 按页逐个节点拉反而把 1 个请求拆成 N 个,更贵。
   * 故静默轮询默认复用本缓存(只拉节点),由调用方按节奏决定何时全量补拉一次。
   */
  const gpuByNode = new Map<string, GpuData[]>()
  /**
   * 最近一次带 GPU 全量的请求覆盖到的节点 ID。
   * 不能只看 gpuByNode 有没有键:节点本身可能就没有 GPU(纯 CPU 节点),
   * 那种「缓存里没有」不是缺数据,不该触发补拉。
   */
  const gpuCoveredNodes = new Set<string>()

  /**
   * 分页 + 关键字请求(供 useTable.request);keyword 后端不支持,仅过滤当前页。
   * options.silentError:静默轮询用,失败不弹统一错误提示,由下一次手动刷新兜底提示。
   * options.includeGpus:是否顺带全量拉 GPU(默认 true);静默轮询传 false 复用 gpuByNode 缓存。
   */
  const request = async (
    params: {
      page: number
      pageSize: number
      keyword?: string
    },
    ctx?: TableRequestContext,
    options?: { silentError?: boolean, includeGpus?: boolean },
  ) => {
    // useTable 按 config.request.pageSizeField 透传,运行时为 page_size
    const pageSize = (params as { page_size?: number }).page_size ?? params.pageSize
    const meta = options?.silentError ? { silentError: true } : undefined
    const includeGpus = options?.includeGpus ?? true
    // GPU 按节点聚合:一次拉全量 GPU(上限 100),按 node_id 分组挂到节点行上;
    // 复用缓存时这一路整个不发,本轮只付节点接口的流量
    const [nodePage, gpuPage] = await Promise.all([
      listNodes({ page: params.page, page_size: pageSize }, ctx?.signal, meta),
      includeGpus
        ? listGpus({ page: 1, page_size: 100 }, ctx?.signal, meta)
        : Promise.resolve(null),
    ])
    if (gpuPage) {
      // 全量结果整体重建缓存(不做增量合并):节点被注销、GPU 换卡时靠它收敛
      gpuByNode.clear()
      gpuCoveredNodes.clear()
      for (const gpu of gpuPage.items) {
        const list = gpuByNode.get(gpu.node_id)
        if (list) list.push(gpu)
        else gpuByNode.set(gpu.node_id, [gpu])
      }
      for (const list of gpuByNode.values()) list.sort((a, b) => a.index - b.index)
      for (const node of nodePage.items) gpuCoveredNodes.add(node.id)
    }
    let items: ComputeNode[] = nodePage.items.map((node) => ({
      ...node,
      gpus: gpuByNode.get(node.id) ?? [],
    }))
    const keyword = (params.keyword ?? '').trim().toLowerCase()
    if (keyword) {
      items = items.filter(
        (r) => r.hostname.toLowerCase().includes(keyword) || r.ip.includes(keyword),
      )
    }
    // 当前页是否存在「上一轮全量没覆盖过」的节点(新注册、或翻到未加载过的页):
    // 缓存模式下这些行先按无 GPU 渲染,调用方据此刻即补拉一轮,不必等下一个补拉周期
    const missingGpus = !gpuPage && nodePage.items.some((node) => !gpuCoveredNodes.has(node.id))
    return { data: items, total: nodePage.total, missingGpus }
  }

  /** 节点详情(GET /api/v1/admin/nodes/{node_id}) */
  const getDetail = (id: string): Promise<NodeData> => {
    return getNode(id)
  }

  /** 节点 GPU 列表(GET /api/v1/admin/gpus?node_id=,按卡序号排序) */
  const listNodeGpus = async (nodeId: string): Promise<GpuData[]> => {
    const result = await listGpus({ node_id: nodeId, page: 1, page_size: 100 })
    return result.items.sort((a, b) => a.index - b.index)
  }

  /** 维护模式切换:online ↔ maintenance,返回切换后状态 */
  const toggleMaintenance = async (node: NodeData): Promise<NodeStatus> => {
    const next: NodeStatus = node.status === 'maintenance' ? 'online' : 'maintenance'
    await updateNode(node.id, { status: next })
    notify()
    return next
  }

  /**
   * 注销节点（支持普通注销与清理数据参数，或传入 meta 如 silentError）。
   * 仅在回执 deleted !== false 时触发列表刷新通知。
   */
  const remove = async (
    id: string,
    options?: DeleteNodeOptions,
    meta?: HttpRequestMeta,
  ): Promise<NodeDeleteData> => {
    const result =
      options === undefined && meta === undefined
        ? await deleteNode(id)
        : await deleteNode(id, options, meta)
    if (result?.deleted !== false) notify()
    return result
  }

  /**
   * 强制移除节点（仅控制离线时可用，单独传 force=true）。
   * 级联删除该节点上有实例的部署（含多机分片），原节点身份 7 天内无法重新接入。
   */
  const forceRemove = async (id: string, meta?: HttpRequestMeta): Promise<NodeDeleteData> => {
    const result =
      meta === undefined
        ? await deleteNode(id, { force: true })
        : await deleteNode(id, { force: true }, meta)
    if (result?.deleted !== false) notify()
    return result
  }

  /**
   * 下发节点升级(节点侧自判,重复触发安全)。
   * 返回只代表指令送达:version_status 要等节点真正换版后才翻 ok(镜像预载 <30s,需拉取则分钟级),
   * 期间节点 status 全程 online 无「升级中」态,故此处不 notify —— 列表由静默轮询自动带出最新版本状态。
   */
  const upgrade = (id: string): Promise<NodeUpgradeItem> => {
    return upgradeNode(id)
  }

  /** 订阅数据变更;返回取消订阅函数 */
  const subscribe = (fn: () => void): (() => void) => {
    listeners.add(fn)
    return () => {
      listeners.delete(fn)
    }
  }

  return {
    request,
    getDetail,
    listNodeGpus,
    toggleMaintenance,
    remove,
    forceRemove,
    upgrade,
    subscribe,
  }
}
