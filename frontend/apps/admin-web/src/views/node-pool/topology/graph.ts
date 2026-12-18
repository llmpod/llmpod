import type { Edge, Node } from '@vue-flow/core'
import type {
  AggregateNodeData,
  ClusterGraphData,
  ClusterNodeData,
  DeployNodeData,
  EngineNodeData,
  FlowDeploy,
  FlowGpu,
  FlowModel,
  FlowNode,
  GpuNodeData,
  NodeNodeData,
} from './useStore'

/** 视图模式:compact=聚合主干;detail=实体铺开 */
export type ViewMode = 'compact' | 'detail'

/** 画布节点类型:6 类实体 + 聚合块 */
export type GraphNodeType = 'cluster' | 'node' | 'gpu' | 'deploy' | 'engine' | 'model' | 'aggregate'

/** 右上角图例筛选项(ECharts 交互:默认全部显示,点击置灰隐藏对应类别) */
export type LegendFilterKey = 'online' | 'busy' | 'warning' | 'offline' | 'inference'

export interface LegendFilterOption {
  key: LegendFilterKey
  label: string
  /** 指示器样式:圆点或线条 */
  kind: 'dot' | 'line'
  /** UnoCSS 背景色类 */
  colorClass: string
}

export const LEGEND_FILTER_OPTIONS: readonly LegendFilterOption[] = [
  { key: 'online', label: '在线/运行', kind: 'dot', colorClass: 'bg-success' },
  { key: 'busy', label: '繁忙', kind: 'dot', colorClass: 'bg-info' },
  { key: 'warning', label: '维护/部署中', kind: 'dot', colorClass: 'bg-warning' },
  { key: 'offline', label: '离线/停止', kind: 'dot', colorClass: 'bg-error' },
  { key: 'inference', label: '推理链路', kind: 'line', colorClass: 'bg-primary' },
]

const STATUS_LEGEND_KEYS: readonly LegendFilterKey[] = ['online', 'busy', 'warning', 'offline']

function nodeFilterKey(status: FlowNode['status']): LegendFilterKey | null {
  if (status === 'online') return 'online'
  if (status === 'busy') return 'busy'
  if (status === 'maintenance') return 'warning'
  if (status === 'offline') return 'offline'
  return null
}

function gpuFilterKey(status: FlowGpu['status']): LegendFilterKey | null {
  if (status === 'online') return 'online'
  if (status === 'stale') return 'warning'
  if (status === 'offline') return 'offline'
  return null
}

function deployFilterKey(status: FlowDeploy['status']): LegendFilterKey | null {
  if (status === 'running') return 'online'
  if (status === 'deploying') return 'warning'
  if (status === 'stopped') return 'offline'
  return null
}

export interface FilteredGraphResult {
  /** 过滤后的集群图数据(隐藏被置灰类别,保留可见实体与必要链路上下文) */
  data: ClusterGraphData
  /** 直接可见的图节点 id(用于区分仅作链路上下文带入的节点并弱化展示);无状态隐藏时为 null */
  directMatchIds: Set<string> | null
  /** 是否隐藏推理链路连线(edge-flow) */
  hideInferenceEdges: boolean
  /** 隐藏筛选后无任何剩余实体 */
  isEmpty: boolean
}

/**
 * 按右上角图例隐藏集合过滤集群图数据(纯函数,ECharts 风格):
 * - hiddenFilters 为空表示全部展示;
 * - 隐藏状态类(online/busy/warning/offline)时剔除对应实体,同时为保留的下游实体补齐上游链路节点避免断链;
 * - 隐藏 inference 时仅隐藏推理链路动画连线(edge-flow),不影响实体展示。
 */
export function filterGraphData(
  data: ClusterGraphData,
  hiddenFilters: readonly LegendFilterKey[],
): FilteredGraphResult {
  if (!hiddenFilters.length) {
    return { data, directMatchIds: null, hideInferenceEdges: false, isEmpty: false }
  }

  const hiddenSet = new Set(hiddenFilters)
  const hideInferenceEdges = hiddenSet.has('inference')
  const hasStatusHidden = STATUS_LEGEND_KEYS.some((key) => hiddenSet.has(key))

  if (!hasStatusHidden) {
    return { data, directMatchIds: null, hideInferenceEdges, isEmpty: false }
  }

  const gpuByUuid = new Map(data.gpus.map((gpu) => [gpu.uuid, gpu]))
  const keptNodeIds = new Set<string>()
  const keptGpuUuids = new Set<string>()
  const keptDeployIds = new Set<string>()
  const directMatchIds = new Set<string>()

  for (const deploy of data.deploys) {
    const key = deployFilterKey(deploy.status)
    if (key && hiddenSet.has(key)) continue
    keptDeployIds.add(deploy.id)
    directMatchIds.add(`deploy-${deploy.id}`)
    for (const gpuUuid of deploy.gpuUuids) {
      const gpu = gpuByUuid.get(gpuUuid)
      if (!gpu) continue
      keptGpuUuids.add(gpu.uuid)
      keptNodeIds.add(gpu.nodeId)
    }
  }

  for (const gpu of data.gpus) {
    const key = gpuFilterKey(gpu.status)
    if (key && hiddenSet.has(key)) continue
    keptGpuUuids.add(gpu.uuid)
    directMatchIds.add(`gpu-${gpu.uuid}`)
    keptNodeIds.add(gpu.nodeId)
  }

  for (const nodeItem of data.nodes) {
    const key = nodeFilterKey(nodeItem.status)
    if (key && hiddenSet.has(key)) continue
    keptNodeIds.add(nodeItem.id)
    directMatchIds.add(`node-${nodeItem.id}`)
  }

  const nodes = data.nodes.filter((item) => keptNodeIds.has(item.id))
  const gpus = data.gpus.filter((item) => keptGpuUuids.has(item.uuid))
  const deploys = data.deploys.filter((item) => keptDeployIds.has(item.id))
  const engines = data.engines.filter((item) => deploys.some((deploy) => deploy.engineKey === item.key))
  const models = data.models.filter((item) => deploys.some((deploy) => deploy.modelId === item.id))
  const isEmpty = nodes.length === 0 && gpus.length === 0 && deploys.length === 0

  return {
    data: { cluster: data.cluster, nodes, gpus, deploys, engines, models },
    directMatchIds,
    hideInferenceEdges,
    isEmpty,
  }
}

/** 详情面板选中态:节点类型 + 原始记录 */
export interface PanelSelection {
  type: GraphNodeType
  record: unknown
}

/** 列 x 坐标(flow 坐标系):详细模式 6 列;简洁模式 node/gpu 折叠为 aggregate */
const COLUMN_X = { cluster: 0, node: 260, gpu: 520, deploy: 780, engine: 1040, model: 1300 }
const COMPACT_X = { cluster: 0, aggregate: 260, deploy: 520, engine: 780, model: 1040 }
const ROW_GAP = 140
/** 节点卡含 CPU/内存占用条(约 18rem 高),行距需大于卡高,否则相邻卡边框重叠 */
const NODE_ROW_GAP = 200

/** 列内纵向均布并整体垂直居中 */
function columnY(index: number, total: number, gap = ROW_GAP): number {
  return (index - (total - 1) / 2) * gap
}

/** 文本稳定序(UTF-16 码元比较,与 locale 无关,跨轮询确定性) */
function byText(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0
}

function entityNode(
  id: string,
  type: GraphNodeType,
  x: number,
  y: number,
  record: unknown,
  detail: boolean,
  className?: string,
): Node {
  return className
    ? { id, type, position: { x, y }, data: { record, detail }, class: className }
    : { id, type, position: { x, y }, data: { record, detail } }
}

/** 静态结构线 / 推理链路线(颜色由 index.vue 的 .edge-static/.edge-flow 样式控制) */
function edge(source: string, target: string, animated: boolean): Edge {
  return {
    id: `e-${source}-${target}`,
    source,
    target,
    animated,
    class: animated ? 'edge-flow' : 'edge-static',
  }
}

export interface BuiltGraph {
  nodes: Node[]
  edges: Edge[]
}

/** 由集群数据 + 视图模式 + 可选隐藏图例组装 Vue Flow 节点与连线(纯函数) */
export function buildGraph(
  rawData: ClusterGraphData,
  mode: ViewMode,
  hiddenFilters: readonly LegendFilterKey[] = [],
): BuiltGraph {
  const filtered = filterGraphData(rawData, hiddenFilters)
  if (filtered.isEmpty) return { nodes: [], edges: [] }

  const { data, directMatchIds, hideInferenceEdges } = filtered
  const contextClass = (id: string) =>
    directMatchIds && !directMatchIds.has(id) ? 'node-context' : undefined
  const flowNodes: Node[] = []
  const flowEdges: Edge[] = []
  const pushEdge = (source: string, target: string, animated: boolean) => {
    if (animated && hideInferenceEdges) return
    flowEdges.push(edge(source, target, animated))
  }
  const clusterId = `cluster-${data.cluster.id}`
  const detail = mode === 'detail'

  // 各列按自然键稳定排序:y 落位依赖数组下标,接口返回顺序逐轮抖动会让相同 id 跳行,
  // 轮询刷新时打断浏览;排序后同集合同落位,只有实体增减才移动
  const nodeList = [...data.nodes].sort((a, b) => byText(a.hostname, b.hostname) || byText(a.id, b.id))
  const gpuList = [...data.gpus].sort((a, b) => byText(a.nodeId, b.nodeId) || a.id - b.id)
  const deployList = [...data.deploys].sort((a, b) => byText(a.name, b.name) || byText(a.id, b.id))
  const engineList = [...data.engines].sort((a, b) => byText(a.key, b.key))
  const modelList = [...data.models].sort((a, b) => byText(a.name, b.name) || a.id - b.id)

  const engineOf = (deploy: FlowDeploy) => engineList.find((item) => item.key === deploy.engineKey)
  const modelOf = (deploy: FlowDeploy) => modelList.find((item) => item.id === deploy.modelId)
  const gpusOfNode = (nodeId: string) => gpuList.filter((item) => item.nodeId === nodeId)
  const hostOfGpu = (gpu: FlowGpu) =>
    nodeList.find((item) => item.id === gpu.nodeId)?.hostname ?? `#${gpu.nodeId}`

  // 集群列(始终展示聚合统计)
  const clusterRecord: ClusterNodeData = {
    ...data.cluster,
    nodeCount: nodeList.length,
    gpuTotal: gpuList.length,
  }
  flowNodes.push(entityNode(clusterId, 'cluster', detail ? COLUMN_X.cluster : COMPACT_X.cluster, 0, clusterRecord, detail))

  if (!detail) {
    // 简洁模式:节点/GPU 折叠为聚合块
    const aggregateRecord: AggregateNodeData = {
      nodeCount: nodeList.length,
      gpuTotal: gpuList.length,
      onlineNodes: nodeList.filter((item) => item.status === 'online').length,
    }
    const aggregateId = `aggregate-${data.cluster.id}`
    flowNodes.push(entityNode(aggregateId, 'aggregate', COMPACT_X.aggregate, 0, aggregateRecord, false))
    pushEdge(clusterId, aggregateId, false)
    for (const deploy of deployList) {
      pushEdge(aggregateId, `deploy-${deploy.id}`, deploy.status === 'running')
    }
  } else {
    // 详细模式:节点、GPU 全部铺开(GPU 图节点按 uuid 寻址,与部署 gpuUuids 对应)
    const allGpuUuids = new Set(gpuList.map((item) => item.uuid))
    nodeList.forEach((nodeItem, index) => {
      const nodeGpus = gpusOfNode(nodeItem.id)
      const gpuUuidSet = new Set(nodeGpus.map((item) => item.uuid))
      const nodeDeploys = deployList.filter((deploy) => deploy.gpuUuids.some((uuid) => gpuUuidSet.has(uuid)))
      const nodeRecord: NodeNodeData = {
        ...nodeItem,
        gpus: nodeGpus,
        deployCount: nodeDeploys.length,
        deployNames: nodeDeploys.map((deploy) => deploy.name),
        // 承载副本:各部署副本摘要中落点含本节点的份(副本N · 部署名);后端 seq 为 0 基,展示 +1
        replicaRefs: nodeDeploys.flatMap((deploy) =>
          deploy.replicaSummaries
            .filter((summary) => summary.nodeIds.includes(nodeItem.id))
            .map((summary) => `副本${summary.seq + 1} · ${deploy.name}`),
        ),
      }
      const id = `node-${nodeItem.id}`
      flowNodes.push(
        entityNode(
          id,
          'node',
          COLUMN_X.node,
          columnY(index, nodeList.length, NODE_ROW_GAP),
          nodeRecord,
          true,
          contextClass(id),
        ),
      )
      pushEdge(clusterId, id, false)
    })
    gpuList.forEach((gpu, index) => {
      const gpuRecord: GpuNodeData = { ...gpu, nodeHost: hostOfGpu(gpu) }
      const id = `gpu-${gpu.uuid}`
      flowNodes.push(
        entityNode(id, 'gpu', COLUMN_X.gpu, columnY(index, gpuList.length), gpuRecord, true, contextClass(id)),
      )
      pushEdge(`node-${gpu.nodeId}`, id, false)
    })
    for (const deploy of deployList) {
      for (const gpuUuid of deploy.gpuUuids) {
        if (!allGpuUuids.has(gpuUuid)) continue
        pushEdge(`gpu-${gpuUuid}`, `deploy-${deploy.id}`, deploy.status === 'running')
      }
    }
  }

  // 部署/引擎/模型列(两种模式一致,running 部署链路流动画)
  const deployX = detail ? COLUMN_X.deploy : COMPACT_X.deploy
  const engineX = detail ? COLUMN_X.engine : COMPACT_X.engine
  const modelX = detail ? COLUMN_X.model : COMPACT_X.model

  deployList.forEach((deploy, index) => {
    const engine = engineOf(deploy)
    const model = modelOf(deploy)
    const deployRecord: DeployNodeData = {
      ...deploy,
      engineName: engine ? `${engine.name} ${engine.version}`.replace(' --', '') : '--',
      modelName: model?.name ?? '--',
    }
    const id = `deploy-${deploy.id}`
    flowNodes.push(
      entityNode(id, 'deploy', deployX, columnY(index, deployList.length), deployRecord, detail, contextClass(id)),
    )
    if (engine) pushEdge(id, `engine-${engine.key}`, deploy.status === 'running')
    if (model) pushEdge(id, `model-${deploy.modelId}`, deploy.status === 'running')
  })
  engineList.forEach((engine, index) => {
    const engineRecord: EngineNodeData = {
      ...engine,
      deployCount: deployList.filter((deploy) => deploy.engineKey === engine.key).length,
    }
    flowNodes.push(entityNode(`engine-${engine.key}`, 'engine', engineX, columnY(index, engineList.length), engineRecord, detail))
  })
  modelList.forEach((model: FlowModel, index) => {
    flowNodes.push(entityNode(`model-${model.id}`, 'model', modelX, columnY(index, modelList.length), { ...model }, detail))
  })

  return { nodes: flowNodes, edges: flowEdges }
}
