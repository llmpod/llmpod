// @vitest-environment happy-dom
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { getDetailMock, toggleMaintenanceMock, upgradeMock, confirmMock, dialogMock, messageMock } =
  vi.hoisted(() => ({
    getDetailMock: vi.fn(),
    toggleMaintenanceMock: vi.fn(),
    upgradeMock: vi.fn(),
    confirmMock: vi.fn(),
    dialogMock: vi.fn(),
    messageMock: { success: vi.fn(), warning: vi.fn(), error: vi.fn(), info: vi.fn() },
  }))

vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useConfirm: (...args: unknown[]) => confirmMock(...args),
    useDialog: (...args: unknown[]) => dialogMock(...args),
    message: messageMock,
  }
})

vi.mock('@/views/node-list/components/NodeDecommissionDialog.vue', () => ({
  default: { name: 'NodeDecommissionDialogStub' },
}))

vi.mock('@/views/node-list/useStore', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/views/node-list/useStore')>()
  return {
    ...actual,
    useStore: () => ({
      getDetail: getDetailMock,
      toggleMaintenance: toggleMaintenanceMock,
      upgrade: upgradeMock,
      remove: vi.fn(),
      forceRemove: vi.fn(),
    }),
  }
})

import type { NodeData } from '@/api/node'
import NodeDetailDrawer from '@/views/node-list/components/NodeDetailDrawer.vue'
import NodeDecommissionDialog from '@/views/node-list/components/NodeDecommissionDialog.vue'
import type { ComputeNode } from '@/views/node-list/useStore'

function makeNode(overrides: Partial<NodeData> = {}): NodeData {
  return {
    id: 'n1',
    cluster_id: 1,
    network_mode: 'direct',
    hostname: 'gpu-01',
    ip: '192.0.2.1',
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

async function openDrawer(overrides: Partial<NodeData> = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const node = makeNode(overrides)
  getDetailMock.mockResolvedValue(node)
  const wrapper = mount(NodeDetailDrawer, {
    props: { show: false, node: node as ComputeNode },
    global: { plugins: [pinia] },
    attachTo: document.body,
  })
  await wrapper.setProps({ show: true })
  await flushPromises()
  return wrapper
}

function findButton(label: string): HTMLButtonElement | undefined {
  return Array.from(document.body.querySelectorAll('button')).find((btn) =>
    (btn.textContent ?? '').includes(label),
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  confirmMock.mockResolvedValue(undefined)
  toggleMaintenanceMock.mockResolvedValue('maintenance')
  upgradeMock.mockResolvedValue({ id: 'n1', dispatched: true, reason: null })
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('NodeDetailDrawer 连接状态、维护、升级与注销入口', () => {
  it('区分展示节点状态、安装方式、接入模式、控制连接与隧道状态/错误（直连不展示数据隧道）', async () => {
    const directWrapper = await openDrawer({
      network_mode: null,
      control_online: true,
      tunnel_status: null,
      capabilities: ['docker'],
    })
    const directText = document.body.textContent ?? ''
    expect(directText).toContain('直连')
    expect(directText).toContain('Docker')
    expect(directText).toContain('控制连接')
    expect(directText).not.toContain('数据隧道')
    directWrapper.unmount()

    const tunnelWrapper = await openDrawer({
      network_mode: 'tunnel',
      control_online: true,
      tunnel_status: 'offline',
      tunnel_error: '网关隧道握手失败：请核对隧道地址',
      capabilities: ['udocker', 'udocker_uninstall'],
      upgrade_message: '已回滚到 26.12.0',
    })
    const tunnelText = document.body.textContent ?? ''
    expect(tunnelText).toContain('隧道')
    expect(tunnelText).toContain('udocker')
    expect(tunnelText).toContain('数据隧道')
    expect(tunnelText).toContain('断开')
    expect(tunnelText).toContain('网关隧道握手失败：请核对隧道地址')
    expect(tunnelText).toContain('已回滚到 26.12.0')
    tunnelWrapper.unmount()
  })

  it('隧道节点进入维护确认提示停收新请求并最多等待 15 秒中断未完成推理', async () => {
    const wrapper = await openDrawer({ status: 'online', network_mode: 'tunnel' })
    findButton('维护模式')!.click()
    await flushPromises()

    expect(confirmMock).toHaveBeenCalledTimes(1)
    const content = (confirmMock.mock.calls[0][0] as { content: string }).content
    expect(content).toContain('停止接收新请求')
    expect(content).toContain('15 秒')
    expect(toggleMaintenanceMock).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('升级确认说明短暂离线/隧道中断/结果口径与回滚重试；未下发时展示后端 reason', async () => {
    upgradeMock.mockResolvedValueOnce({ id: 'n1', dispatched: false, reason: '当前正在回滚保护期' })
    const wrapper = await openDrawer({
      status: 'online',
      network_mode: 'tunnel',
      version_status: 'outdated',
    })
    findButton('升级')!.click()
    await flushPromises()

    const content = (confirmMock.mock.calls[0][0] as { content: string }).content
    expect(content).toContain('短暂离线')
    expect(content).toContain('隧道推理会中断')
    expect(content).toContain('手动重试')
    expect(messageMock.warning).toHaveBeenCalledWith('当前正在回滚保护期')
    wrapper.unmount()
  })

  it('强制移除不是独立按钮；点击「注销节点」通过 useDialog 打开 NodeDecommissionDialog', async () => {
    const wrapper = await openDrawer({ status: 'offline', control_online: false })
    expect(findButton('注销节点')).toBeTruthy()
    expect(findButton('强制移除')).toBeUndefined()

    findButton('注销节点')!.click()
    await flushPromises()

    expect(dialogMock).toHaveBeenCalledTimes(1)
    const options = dialogMock.mock.calls[0][0] as {
      title: string
      component: unknown
      props: { nodeId: string; onDeleted: () => void }
    }
    expect(options.title).toBe('注销节点')
    expect(options.component).toBe(NodeDecommissionDialog)
    expect(options.props.nodeId).toBe('n1')
    wrapper.unmount()
  })
})
