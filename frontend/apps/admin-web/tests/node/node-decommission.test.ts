// @vitest-environment happy-dom
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { HttpError } from '@repo/http-client'

const { getDetailMock, removeMock, forceRemoveMock, closeMock, notifyMock } = vi.hoisted(() => ({
  getDetailMock: vi.fn(),
  removeMock: vi.fn(),
  forceRemoveMock: vi.fn(),
  closeMock: vi.fn(),
  notifyMock: vi.fn(),
}))

vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useDialogClose: () => closeMock,
  }
})

vi.mock('@/views/node-list/useStore', async (importOriginal) => {
  const orig = await importOriginal<typeof import('@/views/node-list/useStore')>()
  return {
    ...orig,
    notify: (...args: unknown[]) => notifyMock(...args),
    useStore: () => ({
      getDetail: getDetailMock,
      remove: removeMock,
      forceRemove: forceRemoveMock,
    }),
  }
})

import type { NodeData } from '@/api/node'
import { useAuthStore } from '@/store/auth'
import {
  PERM_MODEL_DELETE,
  PERM_NODE_DELETE,
  analyzeDecommissionState,
  buildDeleteNodeOptions,
  resolveDecommissionPermissions,
  summarizeDecommissionResult,
  validateDecommissionSelection,
} from '@/views/node-list/decommission'
import NodeDecommissionDialog from '@/views/node-list/components/NodeDecommissionDialog.vue'

function makeNode(overrides: Partial<NodeData> = {}): NodeData {
  return {
    id: 'n1',
    cluster_id: 1,
    network_mode: 'direct',
    hostname: 'gpu-01',
    ip: '192.0.2.10',
    remark: null,
    status: 'online',
    last_heartbeat_at: '2026-12-29T10:00:00Z',
    cpu_cores: 16,
    cpu_arch: 'x86_64',
    memory_gb: 64,
    capabilities: ['docker', 'docker_cleanup'],
    allowed_capabilities: [],
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-29T10:00:00Z',
    cluster_name: '默认集群',
    udocker_deployments: [],
    control_online: true,
    upgrade_message: null,
    tunnel_status: null,
    tunnel_error: null,
    tunnel_observed_at: null,
    version: '26.12.1',
    version_status: 'ok',
    runtime: null,
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  getDetailMock.mockResolvedValue(makeNode())
  removeMock.mockResolvedValue({
    id: 'n1',
    deleted: true,
    notified: true,
    cleaned: true,
    cleanup: null,
    deleted_deployments: [],
  })
  forceRemoveMock.mockResolvedValue({
    id: 'n1',
    deleted: true,
    notified: false,
    cleaned: false,
    cleanup: null,
    deleted_deployments: ['dep-a', 'dep-b'],
  })
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('decommission 纯逻辑规则引擎', () => {
  it('Docker 控制在线且具备 docker_cleanup：允许普通注销、删模型、删镜像、清理全部，禁用强制移除', () => {
    const state = analyzeDecommissionState(makeNode({ control_online: true, capabilities: ['docker', 'docker_cleanup'] }))
    expect(state.installer).toBe('docker')
    expect(state.controlState).toBe('online')
    expect(state.normal.allowed).toBe(true)
    expect(state.deleteModels.allowed).toBe(true)
    expect(state.deleteImages.allowed).toBe(true)
    expect(state.deleteAll.allowed).toBe(true)
    expect(state.force.allowed).toBe(false)
  })

  it('旧 Docker 节点缺少 docker_cleanup 能力：禁选清理且 buildDeleteNodeOptions 不得下发清理参数', () => {
    const state = analyzeDecommissionState(makeNode({ control_online: true, capabilities: ['docker'] }))
    expect(state.normal.allowed).toBe(true)
    expect(state.deleteModels.allowed).toBe(false)
    expect(state.deleteImages.allowed).toBe(false)
    expect(state.deleteAll.allowed).toBe(false)
    expect(
      buildDeleteNodeOptions({ mode: 'cleanup_partial', deleteModels: true, deleteImages: true }, state),
    ).toBeUndefined()
    expect(
      buildDeleteNodeOptions({ mode: 'cleanup_all', deleteModels: false, deleteImages: false }, state),
    ).toBeUndefined()
  })

  it('udocker 控制在线：校验 udocker_uninstall、udocker_deployments（含已停止部署）、udocker_cleanup 与 udocker_purge', () => {
    // 缺 udocker_uninstall：在线注销全部阻断
    const noUninstall = analyzeDecommissionState(
      makeNode({ control_online: true, capabilities: ['udocker', 'udocker_cleanup', 'udocker_purge'] }),
    )
    expect(noUninstall.installer).toBe('udocker')
    expect(noUninstall.normal.allowed).toBe(false)
    expect(noUninstall.normal.reason).toContain('udocker_uninstall')

    // 有关联部署：全部在线注销阻断
    const withDeps = analyzeDecommissionState(
      makeNode({
        control_online: true,
        capabilities: ['udocker', 'udocker_uninstall', 'udocker_cleanup', 'udocker_purge'],
        udocker_deployments: ['dep-stopped-1'],
      }),
    )
    expect(withDeps.normal.allowed).toBe(false)
    expect(withDeps.normal.reason).toContain('关联部署')

    // 仅具备 udocker_uninstall + udocker_cleanup（缺 udocker_purge）：允许删模型/镜像，不允许清理全部
    const noPurge = analyzeDecommissionState(
      makeNode({
        control_online: true,
        capabilities: ['udocker', 'udocker_uninstall', 'udocker_cleanup'],
        udocker_deployments: [],
      }),
    )
    expect(noPurge.normal.allowed).toBe(true)
    expect(noPurge.deleteModels.allowed).toBe(true)
    expect(noPurge.deleteImages.allowed).toBe(true)
    expect(noPurge.deleteAll.allowed).toBe(false)
    expect(noPurge.deleteAll.reason).toContain('udocker_purge')
  })

  it('控制离线（即使节点状态为 maintenance 或 drained）：仅此时可用强制移除，不可下发清理参数', () => {
    const maintOffline = analyzeDecommissionState(
      makeNode({ status: 'maintenance', control_online: false, capabilities: ['docker', 'docker_cleanup'] }),
    )
    expect(maintOffline.controlState).toBe('offline')
    expect(maintOffline.force.allowed).toBe(true)
    expect(maintOffline.deleteModels.allowed).toBe(false)
    expect(maintOffline.deleteAll.allowed).toBe(false)
    expect(
      buildDeleteNodeOptions({ mode: 'force', deleteModels: true, deleteImages: true }, maintOffline),
    ).toEqual({ force: true })

    const drainedOffline = analyzeDecommissionState(makeNode({ status: 'drained', control_online: false }))
    expect(drainedOffline.force.allowed).toBe(true)
  })

  it('控制连接未知（control_online=null）：不可清理也不可强制移除', () => {
    const unknown = analyzeDecommissionState(makeNode({ control_online: null }))
    expect(unknown.controlState).toBe('unknown')
    expect(unknown.force.allowed).toBe(false)
    expect(unknown.deleteModels.allowed).toBe(false)
    expect(unknown.deleteImages.allowed).toBe(false)
    expect(unknown.deleteAll.allowed).toBe(false)
  })

  it('权限控制：platform:node:delete 与 platform:model:delete（删镜像不要求 model:delete，删模型和清理全部要求）', () => {
    const onlyNodeDelete = resolveDecommissionPermissions({
      is_superuser: false,
      permissions: [PERM_NODE_DELETE],
    })
    const state = analyzeDecommissionState(makeNode(), onlyNodeDelete)
    expect(state.normal.allowed).toBe(true)
    expect(state.deleteImages.allowed).toBe(true)
    expect(state.deleteModels.allowed).toBe(false)
    expect(state.deleteModels.reason).toContain(PERM_MODEL_DELETE)
    expect(state.deleteAll.allowed).toBe(false)
    expect(state.deleteAll.reason).toContain(PERM_MODEL_DELETE)

    const noDelete = resolveDecommissionPermissions({
      is_superuser: false,
      permissions: [PERM_MODEL_DELETE],
    })
    const blocked = analyzeDecommissionState(makeNode(), noDelete)
    expect(blocked.normal.allowed).toBe(false)
    expect(blocked.force.allowed).toBe(false)
  })

  it('buildDeleteNodeOptions 与 validateDecommissionSelection 互斥规则', () => {
    const state = analyzeDecommissionState(makeNode())
    expect(
      validateDecommissionSelection({ mode: 'cleanup_partial', deleteModels: false, deleteImages: false }, state),
    ).toContain('至少选择')
    expect(
      buildDeleteNodeOptions({ mode: 'cleanup_partial', deleteModels: true, deleteImages: false }, state),
    ).toEqual({ delete_models: true })
    expect(
      buildDeleteNodeOptions({ mode: 'cleanup_partial', deleteModels: true, deleteImages: true }, state),
    ).toEqual({ delete_models: true, delete_images: true })
    expect(
      buildDeleteNodeOptions({ mode: 'cleanup_all', deleteModels: true, deleteImages: true }, state),
    ).toEqual({ delete_all: true })
    expect(
      buildDeleteNodeOptions({ mode: 'normal', deleteModels: true, deleteImages: true }, state),
    ).toBeUndefined()
  })

  it('summarizeDecommissionResult 完整区分 deleted/cleaned/cleanup/四项全零/缺失回执/保留项与警告/强制移除', () => {
    // 1. 请求清理但四项全零
    const allZero = summarizeDecommissionResult(
      {
        id: 'n1',
        deleted: true,
        notified: true,
        cleaned: true,
        cleanup: {
          models_removed: 0,
          models_retained: 0,
          images_removed: 0,
          images_retained: 0,
          warnings: [],
        },
        deleted_deployments: [],
      },
      { delete_all: true },
    )
    expect(allZero.severity).toBe('success')
    expect(allZero.cleanupAllZero).toBe(true)
    expect(allZero.notices.join('')).toContain('未找到已登记的可清理数据')

    // 2. 请求清理但缺少 cleanup 回执 + cleaned=false
    const missing = summarizeDecommissionResult(
      {
        id: 'n1',
        deleted: true,
        notified: true,
        cleaned: false,
        cleanup: null,
        deleted_deployments: [],
      },
      { delete_models: true },
    )
    expect(missing.severity).toBe('warning')
    expect(missing.missingCleanupReceipt).toBe(true)
    expect(missing.needsVerification).toBe(true)
    expect(missing.notices.join('')).toContain('cleaned=false')
    expect(missing.notices.join('')).toContain('未收到节点返回的清理回执')

    // 3. 有保留项与警告
    const withWarnings = summarizeDecommissionResult(
      {
        id: 'n1',
        deleted: true,
        notified: true,
        cleaned: true,
        cleanup: {
          models_removed: 1,
          models_retained: 2,
          images_removed: 3,
          images_retained: 1,
          warnings: ['共享模型目录已跳过'],
        },
        deleted_deployments: [],
      },
      { delete_models: true, delete_images: true },
    )
    expect(withWarnings.severity).toBe('warning')
    expect(withWarnings.needsVerification).toBe(true)
    expect(withWarnings.notices.join('')).toContain('保留模型 2 个')
    expect(withWarnings.notices.join('')).toContain('1 条告警')

    // 4. deleted=false 绝不报成功
    const notDeleted = summarizeDecommissionResult({
      id: 'n1',
      deleted: false,
      notified: false,
      cleaned: false,
      cleanup: null,
      deleted_deployments: [],
    })
    expect(notDeleted.severity).toBe('error')
    expect(notDeleted.deleted).toBe(false)

    // 5. 强制移除列出受影响部署
    const forced = summarizeDecommissionResult(
      {
        id: 'n1',
        deleted: true,
        notified: false,
        cleaned: false,
        cleanup: null,
        deleted_deployments: ['dep-a', 'dep-b'],
      },
      { force: true },
    )
    expect(forced.deletedDeployments).toEqual(['dep-a', 'dep-b'])
    expect(forced.notices.join('')).toContain('7 天内无法重新接入')
    expect(forced.notices.join('')).toContain('原有模型记录已保留')
  })
})

describe('NodeDecommissionDialog 交互流程', () => {
  function findButton(label: string): HTMLButtonElement | undefined {
    return Array.from(document.body.querySelectorAll('button')).find((btn) =>
      (btn.textContent ?? '').includes(label),
    )
  }

  /** Naive UI n-checkbox 渲染为 role="checkbox" 元素，最后一个即底部不可恢复确认框 */
  async function clickConfirmCheckbox(wrapper: ReturnType<typeof mount>): Promise<void> {
    const boxes = wrapper.findAll('[role="checkbox"]')
    expect(boxes.length).toBeGreaterThan(0)
    await boxes[boxes.length - 1].trigger('click')
    await flushPromises()
  }

  it('打开弹窗立即重新拉取最新节点详情，切换清理范围时重置确认复选框，提交清理全部只传 delete_all=true', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const authStore = useAuthStore()
    authStore.userInfo = {
      user_id: 1,
      username: 'admin',
      tenant_id: 0,
      role_ids: [1],
      access_domain: 'platform',
      is_superuser: true,
    }
    const onDeleted = vi.fn()
    removeMock.mockResolvedValue({
      id: 'n1',
      deleted: true,
      notified: true,
      cleaned: true,
      cleanup: {
        models_removed: 2,
        models_retained: 1,
        images_removed: 1,
        images_retained: 0,
        warnings: ['保留用户导入模型'],
      },
      deleted_deployments: [],
    })

    const wrapper = mount(NodeDecommissionDialog, {
      props: { nodeId: 'n1', onDeleted },
      global: { plugins: [pinia] },
      attachTo: document.body,
    })
    await flushPromises()
    // 注销前重新获取节点详情
    expect(getDetailMock).toHaveBeenCalledWith('n1')

    // 勾选清理全部模式
    const allRadio = wrapper.find('input[type="radio"][value="cleanup_all"]')
    expect(allRadio.exists()).toBe(true)
    await allRadio.setValue(true)

    // 未勾选不可恢复确认前，确认注销按钮禁用
    expect(findButton('确认注销')!.disabled).toBe(true)

    // 勾选底部不可恢复确认复选框
    await clickConfirmCheckbox(wrapper)
    expect(findButton('确认注销')!.disabled).toBe(false)

    // 切回普通注销 → 确认复选框自动重置为未勾选
    await wrapper.find('input[type="radio"][value="normal"]').setValue(true)
    await flushPromises()
    expect(findButton('确认注销')!.disabled).toBe(true)

    // 再切回清理全部并勾选确认后提交
    await allRadio.setValue(true)
    await flushPromises()
    await clickConfirmCheckbox(wrapper)

    findButton('确认注销')!.click()
    await flushPromises()

    expect(removeMock).toHaveBeenCalledWith('n1', { delete_all: true }, { silentError: true })
    expect(onDeleted).toHaveBeenCalledTimes(1)
    const text = document.body.textContent ?? ''
    expect(text).toContain('已删除模型：2')
    expect(text).toContain('保留模型：1')
    expect(text).toContain('已删除推理镜像：1')
    expect(text).toContain('保留用户导入模型')
    wrapper.unmount()
  })

  it('收到 409 时保留后端原因，不报告注销成功且不触发 onDeleted', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const onDeleted = vi.fn()
    removeMock.mockRejectedValue(
      new HttpError({
        type: 'http',
        status: 409,
        message: '节点仍存在 2 个未停止的推理实例',
      }),
    )

    const wrapper = mount(NodeDecommissionDialog, {
      props: { nodeId: 'n1', onDeleted },
      global: { plugins: [pinia] },
      attachTo: document.body,
    })
    await flushPromises()

    await clickConfirmCheckbox(wrapper)
    findButton('确认注销')!.click()
    await flushPromises()

    const text = document.body.textContent ?? ''
    expect(text).toContain('节点仍存在 2 个未停止的推理实例')
    expect(text).not.toContain('节点已注销')
    expect(onDeleted).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('请求超时后自动重新调用 getDetail 核实节点状态', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const onDeleted = vi.fn()
    removeMock.mockRejectedValue(
      new HttpError({
        type: 'timeout',
        message: '请求超时',
      }),
    )
    getDetailMock
      .mockResolvedValueOnce(makeNode({ capabilities: ['udocker', 'udocker_uninstall'] }))
      .mockRejectedValueOnce(new HttpError({ type: 'http', status: 404, message: 'not found' }))

    const wrapper = mount(NodeDecommissionDialog, {
      props: { nodeId: 'n1', onDeleted },
      global: { plugins: [pinia] },
      attachTo: document.body,
    })
    await flushPromises()

    await clickConfirmCheckbox(wrapper)
    findButton('确认注销')!.click()
    await flushPromises()

    expect(getDetailMock).toHaveBeenCalledTimes(2)
    expect(document.body.textContent).toContain('核实结果：管理端节点记录已删除')
    expect(notifyMock).toHaveBeenCalledTimes(1)
    expect(onDeleted).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})
