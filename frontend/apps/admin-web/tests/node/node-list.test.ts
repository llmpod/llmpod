import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/node', () => ({
  listNodes: vi.fn(),
  getNode: vi.fn(),
  updateNode: vi.fn(),
  deleteNode: vi.fn(),
  upgradeNode: vi.fn(),
}))
vi.mock('@/api/gpu', () => ({ listGpus: vi.fn() }))

import { deleteNode, getNode, listNodes, updateNode, upgradeNode } from '@/api/node'
import { listGpus } from '@/api/gpu'
import {
  buildMaintenanceConfirmText,
  buildUpgradeConfirmText,
  formatDateTime,
  formatGbPair,
  formatPercent,
  gpuStatusMap,
  gpuSummary,
  isUdockerNode,
  nodeStatusMap,
  progressColor,
  resolveControlState,
  resolveNetworkMode,
  resolveTunnelState,
  useStore,
} from '@/views/node-list/useStore'

const store = useStore()

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(listNodes).mockResolvedValue({
    items: [
      {
        id: 'n1',
        hostname: 'gpu-01',
        ip: '10.0.0.1',
        status: 'online',
        memory_gb: 64,
        runtime: {
          cpu_percent: 12.3,
          memory_used_gb: 45.6,
          memory_percent: 62.1,
          disk_total_gb: 500,
          disk_used_gb: 120,
          disk_percent: 55,
          gpu_count: 2,
          gpu_utilization: 88,
          used_vram_gb: 40.2,
          total_vram_gb: 80,
        },
      },
      { id: 'n2', hostname: 'cpu-01', ip: '10.0.0.2', status: 'offline', runtime: null },
    ],
    total: 2,
    page: 1,
    page_size: 20,
    total_pages: 1,
  } as Awaited<ReturnType<typeof listNodes>>)
  vi.mocked(listGpus).mockResolvedValue({
    items: [
      {
        id: 2,
        uuid: 'g2',
        node_id: 'n1',
        index: 1,
        name: 'A100',
        total_vram_gb: 80,
        driver_version: '570',
        status: 'online',
        runtime: {
          used_vram_gb: 40.2,
          memory_utilization: 50.1,
          utilization: 88.6,
          temperature: 72,
          fan_speed: 60,
          power_draw_w: 300.5,
          power_limit_w: 400,
          sm_clock_mhz: 1410,
          mem_clock_mhz: 1215,
          process_count: 3,
        },
      },
      { id: 1, uuid: 'g1', node_id: 'n1', index: 0, name: 'A100', total_vram_gb: 80, driver_version: '570', status: 'online', runtime: null },
    ],
    total: 2,
    page: 1,
    page_size: 100,
    total_pages: 1,
  } as Awaited<ReturnType<typeof listGpus>>)
})

describe('node-list useStore', () => {
  it('request 按节点聚合 GPU(index 升序),无 GPU 节点为空数组', async () => {
    const result = await store.request({ page: 1, pageSize: 20 })
    const n1 = result.data.find((row) => row.id === 'n1')!
    expect(n1.gpus.map((gpu) => gpu.index)).toEqual([0, 1])
    const n2 = result.data.find((row) => row.id === 'n2')!
    expect(n2.gpus).toEqual([])
    expect(listNodes).toHaveBeenCalledWith({ page: 1, page_size: 20 }, undefined, undefined)
    expect(listGpus).toHaveBeenCalledWith({ page: 1, page_size: 100 }, undefined, undefined)
  })

  it('request 透传单卡 runtime 供展开行渲染:在线卡为对象,未上报卡为 null', async () => {
    const result = await store.request({ page: 1, pageSize: 20 })
    const n1 = result.data.find((row) => row.id === 'n1')!
    expect(n1.gpus.find((gpu) => gpu.index === 1)!.runtime).toMatchObject({
      utilization: 88.6,
      used_vram_gb: 40.2,
    })
    expect(n1.gpus.find((gpu) => gpu.index === 0)!.runtime).toBeNull()
  })

  it('request 透传 runtime:在线节点为对象,离线节点为 null', async () => {
    const result = await store.request({ page: 1, pageSize: 20 })
    const n1 = result.data.find((row) => row.id === 'n1')!
    expect(n1.runtime).toMatchObject({ cpu_percent: 12.3, gpu_count: 2, used_vram_gb: 40.2 })
    const n2 = result.data.find((row) => row.id === 'n2')!
    expect(n2.runtime).toBeNull()
  })

  it('keyword 仅过滤当前页(hostname/ip,大小写不敏感)', async () => {
    const result = await store.request({ page: 1, pageSize: 20, keyword: 'GPU-01' })
    expect(result.data).toHaveLength(1)
    expect(result.data[0].id).toBe('n1')
  })

  it('page_size 字段兼容,AbortSignal 透传', async () => {
    const controller = new AbortController()
    await store.request({ page: 2, pageSize: 20, page_size: 50 } as { page: number; pageSize: number }, { signal: controller.signal })
    expect(listNodes).toHaveBeenCalledWith({ page: 2, page_size: 50 }, controller.signal, undefined)
  })

  it('silentError 透传为 meta:静默轮询失败不弹统一错误提示', async () => {
    await store.request({ page: 1, pageSize: 20 }, undefined, { silentError: true })
    expect(listNodes).toHaveBeenCalledWith({ page: 1, page_size: 20 }, undefined, { silentError: true })
    expect(listGpus).toHaveBeenCalledWith({ page: 1, page_size: 100 }, undefined, { silentError: true })
  })

  it('includeGpus=false:复用上次全量 GPU 缓存,不再请求 /admin/gpus', async () => {
    // 先全量拉一次填缓存
    await store.request({ page: 1, pageSize: 20 })
    vi.mocked(listGpus).mockClear()

    const result = await store.request({ page: 1, pageSize: 20 }, undefined, { includeGpus: false })
    expect(listGpus).not.toHaveBeenCalled()
    // GPU 列/展开行的数据照旧可取:来自缓存而非空数组
    expect(result.data.find((row) => row.id === 'n1')!.gpus.map((gpu) => gpu.index)).toEqual([0, 1])
    expect(result.missingGpus).toBe(false)
  })

  it('includeGpus=false 且当前页有未缓存节点:标记 missingGpus 供调用方补拉', async () => {
    await store.request({ page: 1, pageSize: 20 })
    vi.mocked(listNodes).mockResolvedValue({
      items: [{ id: 'n9', hostname: 'gpu-09', ip: '10.0.0.9', status: 'online', runtime: null }],
      total: 1,
      page: 1,
      page_size: 20,
      total_pages: 1,
    } as Awaited<ReturnType<typeof listNodes>>)

    const result = await store.request({ page: 1, pageSize: 20 }, undefined, { includeGpus: false })
    // 缓存模式下新节点先按无 GPU 渲染,调用方据 missingGpus 下一轮立刻补拉
    expect(result.missingGpus).toBe(true)
    expect(result.data[0].gpus).toEqual([])
  })

  it('listNodeGpus 按 index 排序', async () => {
    const gpus = await store.listNodeGpus('n1')
    expect(gpus.map((gpu) => gpu.index)).toEqual([0, 1])
    expect(listGpus).toHaveBeenCalledWith({ node_id: 'n1', page: 1, page_size: 100 })
  })

  it('toggleMaintenance:online↔maintenance 互切并 notify', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(updateNode).mockResolvedValue({ id: 'n1' } as Awaited<ReturnType<typeof updateNode>>)

    const next = await store.toggleMaintenance({ id: 'n1', status: 'online' } as Parameters<typeof store.toggleMaintenance>[0])
    expect(next).toBe('maintenance')
    expect(updateNode).toHaveBeenCalledWith('n1', { status: 'maintenance' })

    await store.toggleMaintenance({ id: 'n1', status: 'maintenance' } as Parameters<typeof store.toggleMaintenance>[0])
    expect(updateNode).toHaveBeenLastCalledWith('n1', { status: 'online' })
    expect(listener).toHaveBeenCalledTimes(2)
    unsubscribe()
  })

  it('remove/getDetail 透传,remove 后 notify', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    const receipt = {
      id: 'n1',
      deleted: true,
      notified: true,
      cleaned: true,
      deleted_deployments: [],
    }
    vi.mocked(deleteNode).mockResolvedValue(receipt)
    // 普通注销不带 force:行为与旧接口一致,不级联删部署
    expect(await store.remove('n1')).toEqual(receipt)
    expect(deleteNode).toHaveBeenCalledWith('n1')
    expect(listener).toHaveBeenCalledTimes(1)

    vi.mocked(getNode).mockResolvedValue({ id: 'n1' } as Awaited<ReturnType<typeof getNode>>)
    expect(await store.getDetail('n1')).toMatchObject({ id: 'n1' })
    unsubscribe()
  })

  it('forceRemove 带 force=true 并回传连带删除的部署,完成后 notify', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    const receipt = {
      id: 'n2',
      deleted: true,
      notified: false,
      cleaned: false,
      deleted_deployments: ['dep-a', 'dep-b'],
    }
    vi.mocked(deleteNode).mockResolvedValue(receipt)

    expect(await store.forceRemove('n2')).toEqual(receipt)
    expect(deleteNode).toHaveBeenCalledWith('n2', { force: true })
    expect(listener).toHaveBeenCalledTimes(1)
    unsubscribe()
  })

  it('upgrade 透传 upgradeNode 且不 notify(版本状态靠轮询带出,无「升级中」态可推)', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(upgradeNode).mockResolvedValue({ id: 'n1', dispatched: false, reason: '节点不在线' })

    const result = await store.upgrade('n1')
    expect(upgradeNode).toHaveBeenCalledWith('n1')
    // reason 原样返回,由调用侧直接展示
    expect(result).toEqual({ id: 'n1', dispatched: false, reason: '节点不在线' })
    expect(listener).not.toHaveBeenCalled()
    unsubscribe()
  })

  it('gpuSummary:空列表回退 —,显存为全部 GPU 之和(含离线卡且修正浮点尾差)', () => {
    expect(gpuSummary([])).toEqual({ label: '—', vram: '—', driver: '—' })
    const summary = gpuSummary([
      { name: 'A100', total_vram_gb: 80, driver_version: '570', status: 'online' },
      { name: 'A100', total_vram_gb: 80, driver_version: '570', status: 'online' },
    ] as Parameters<typeof gpuSummary>[0])
    expect(summary).toEqual({ label: 'A100 × 2', vram: '160GB', driver: '570' })

    // 混合在线 + 离线卡:40 + 10 + 10 = 60GB
    const mixed = gpuSummary([
      { name: 'NVIDIA A100-SXM4-40GB', total_vram_gb: 40, driver_version: '595.84', status: 'online' },
      { name: 'NVIDIA GeForce RTX 3080', total_vram_gb: 10, driver_version: '595.84', status: 'offline' },
      { name: 'NVIDIA GeForce RTX 3080', total_vram_gb: 10, driver_version: '595.84', status: 'offline' },
    ] as Parameters<typeof gpuSummary>[0])
    expect(mixed).toEqual({ label: 'NVIDIA A100-SXM4-40GB × 3', vram: '60GB', driver: '595.84' })

    // 非整数显存求和不出现 IEEE 754 尾差(31.86 * 3 = 95.58000000000001 → 95.58GB)
    const fractional = gpuSummary([
      { name: 'Radeon', total_vram_gb: 31.86, driver_version: null, status: 'online' },
      { name: 'Radeon', total_vram_gb: 31.86, driver_version: null, status: 'online' },
      { name: 'Radeon', total_vram_gb: 31.86, driver_version: null, status: 'offline' },
    ] as Parameters<typeof gpuSummary>[0])
    expect(fractional.vram).toBe('95.58GB')

    const noDriver = gpuSummary([{ name: 'L4', total_vram_gb: 24, driver_version: null }] as Parameters<typeof gpuSummary>[0])
    expect(noDriver.driver).toBe('未安装')
  })

  it('formatPercent/formatGbPair:百分比取整、GB 用量对与空值回退', () => {
    expect(formatPercent(12.3)).toBe('12%')
    expect(formatPercent(62.5)).toBe('63%')
    expect(formatGbPair(45.6, 64)).toBe('45.6/64GB')
    expect(formatGbPair(120, 500)).toBe('120/500GB')
    expect(formatGbPair(10, null)).toBe('10/—GB')
  })

  it('progressColor:负载分级变色', () => {
    expect(progressColor(0)).toBe('bg-success')
    expect(progressColor(80)).toBe('bg-success')
    expect(progressColor(81)).toBe('bg-warning')
    expect(progressColor(90)).toBe('bg-warning')
    expect(progressColor(91)).toBe('bg-error')
    expect(progressColor(100)).toBe('bg-error')
  })

  it('formatDateTime 三分支,状态映射齐全', () => {
    expect(formatDateTime(null)).toBe('—')
    expect(formatDateTime('bad')).toBe('bad')
    expect(formatDateTime(new Date(2025, 0, 2, 3, 4).toISOString())).toBe('2025-01-02 03:04')
    expect(Object.keys(nodeStatusMap).sort()).toEqual(['busy', 'drained', 'maintenance', 'offline', 'online'])
    expect(gpuStatusMap.stale).toEqual({ label: '心跳过期', type: 'warning' })
  })

  it('接入模式、安装方式、控制连接与数据隧道独立解析（旧节点缺接入模式按直连，控制在线时隧道仍可断开）', () => {
    expect(resolveNetworkMode({})).toBe('direct')
    expect(resolveNetworkMode({ network_mode: null })).toBe('direct')
    expect(resolveNetworkMode({ network_mode: 'direct' })).toBe('direct')
    expect(resolveNetworkMode({ network_mode: 'tunnel' })).toBe('tunnel')

    expect(isUdockerNode({ capabilities: ['docker'] })).toBe(false)
    expect(isUdockerNode({ capabilities: ['udocker', 'udocker_uninstall'] })).toBe(true)

    expect(resolveControlState(true)).toBe('online')
    expect(resolveControlState(false)).toBe('offline')
    expect(resolveControlState(null)).toBe('unknown')
    expect(resolveControlState(undefined)).toBe('unknown')

    // 直连不涉及数据隧道
    expect(resolveTunnelState({ network_mode: 'direct', tunnel_status: 'offline' })).toBeNull()
    expect(resolveTunnelState({ network_mode: null, tunnel_status: null })).toBeNull()
    // 隧道按状态解析，缺失按未知处理
    expect(resolveTunnelState({ network_mode: 'tunnel', tunnel_status: 'online' })).toBe('online')
    expect(resolveTunnelState({ network_mode: 'tunnel', tunnel_status: 'offline' })).toBe('offline')
    expect(resolveTunnelState({ network_mode: 'tunnel', tunnel_status: 'unknown' })).toBe('unknown')
    expect(resolveTunnelState({ network_mode: 'tunnel', tunnel_status: null })).toBe('unknown')
  })

  it('维护与升级确认文案区分隧道影响与回滚重试说明', () => {
    const tunnelMaint = buildMaintenanceConfirmText({ hostname: 't1', network_mode: 'tunnel' }, true)
    expect(tunnelMaint).toContain('停止接收新请求')
    expect(tunnelMaint).toContain('15 秒')

    const directMaint = buildMaintenanceConfirmText({ hostname: 'd1', network_mode: 'direct' }, true)
    expect(directMaint).not.toContain('15 秒')

    const upgradeText = buildUpgradeConfirmText({ hostname: 't1', network_mode: 'tunnel' })
    expect(upgradeText).toContain('短暂离线')
    expect(upgradeText).toContain('隧道推理会中断')
    expect(upgradeText).toContain('手动重试')
  })

  it('remove 支持清理选项与 deleted=false 不触发 notify', async () => {
    const listener = vi.fn()
    const unsubscribe = store.subscribe(listener)
    vi.mocked(deleteNode).mockResolvedValueOnce({
      id: 'n1',
      deleted: false,
      notified: false,
      cleaned: false,
      deleted_deployments: [],
    })
    await store.remove('n1', { delete_models: true }, { silentError: true })
    expect(deleteNode).toHaveBeenCalledWith('n1', { delete_models: true }, { silentError: true })
    expect(listener).not.toHaveBeenCalled()
    unsubscribe()
  })
})
