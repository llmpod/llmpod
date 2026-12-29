// @vitest-environment happy-dom
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { createBootstrapTokenMock, listClustersMock, listNodesMock, closeMock, messageMock } =
  vi.hoisted(() => ({
    createBootstrapTokenMock: vi.fn(),
    listClustersMock: vi.fn(),
    listNodesMock: vi.fn(),
    closeMock: vi.fn(),
    messageMock: { success: vi.fn(), warning: vi.fn(), error: vi.fn(), info: vi.fn() },
  }))

vi.mock('@/api/node', () => ({
  createBootstrapToken: (...args: unknown[]) => createBootstrapTokenMock(...args),
  listNodes: (...args: unknown[]) => listNodesMock(...args),
  buildRegisterCommand: (pool: string) => `mock-cmd ${pool}`,
}))

vi.mock('@/api/cluster', () => ({
  listClusters: (...args: unknown[]) => listClustersMock(...args),
}))

vi.mock('@/api/quick-setup', () => ({
  isSetupMock: () => false,
}))

vi.mock('@/views/node-pool/PoolForm.vue', () => ({ default: {} }))
vi.mock('@/views/quick-setup/ClusterCreate.vue', () => ({ default: {} }))

vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useDialog: vi.fn(),
    useDialogClose: () => closeMock,
    copyToClipboard: vi.fn(() => Promise.resolve()),
    message: messageMock,
  }
})

const quickSetupCluster = vi.hoisted(() => ({ value: { id: 9, name: 'default', type: 'docker' } }))
vi.mock('@/views/quick-setup/useStore', async () => {
  const { computed, ref } = await import('vue')
  const cluster = ref(quickSetupCluster.value)
  const clusters = ref([quickSetupCluster.value])
  const nodes = ref([])
  const onlineNodes = computed(() => [])
  return {
    useStore: () => ({
      cluster,
      clusters,
      nodes,
      onlineNodes,
      switchCluster: vi.fn(),
    }),
  }
})

import {
  BOOTSTRAP_TTL_DEFAULT,
  buildQuickSetupBootstrapPayload,
  buildRegisterBootstrapPayload,
  isValidIpv4,
  type RegisterFormValues,
} from '@/views/node-list/registerHelper'
import NodeRegisterModal from '@/views/node-list/components/NodeRegisterModal.vue'
import StepNodes from '@/views/quick-setup/steps/StepNodes.vue'

function makeForm(overrides: Partial<RegisterFormValues> = {}): RegisterFormValues {
  return {
    cluster_id: 3,
    network_mode: 'direct',
    ttl: BOOTSTRAP_TTL_DEFAULT,
    node_ip: '',
    container_name: '',
    data_volume: '',
    image: '',
    model_host_dir: '',
    mounts: [],
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  listClustersMock.mockResolvedValue({
    items: [{ id: 3, name: 'prod', node_count: 1, gpu_count: 2 }],
    total: 1,
    page: 1,
    page_size: 100,
    total_pages: 1,
  })
  listNodesMock.mockResolvedValue({
    items: [],
    total: 0,
    page: 1,
    page_size: 20,
    total_pages: 0,
  })
  createBootstrapTokenMock.mockResolvedValue({
    cluster_id: 3,
    token: 'tok-1',
    expires_at: new Date(Date.now() + 3600_000).toISOString(),
    command: 'curl -fsSL https://example.invalid/install.sh | bash -s -- --deployer=auto',
  })
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('registerHelper 引导令牌参数与 IPv4 校验', () => {
  it('buildRegisterBootstrapPayload 始终传 cluster_id、deployer=auto、allow_mode_switch=true 与 network_mode', () => {
    expect(buildRegisterBootstrapPayload(makeForm())).toEqual({
      cluster_id: 3,
      deployer: 'auto',
      allow_mode_switch: true,
      network_mode: 'direct',
    })

    expect(
      buildRegisterBootstrapPayload(
        makeForm({
          network_mode: 'tunnel',
          ttl: 3600,
          node_ip: '192.0.2.10',
          container_name: 'llmpod-node-2',
          data_volume: '/data/node',
          image: 'registry.example.invalid/llmpod:26.12',
          model_host_dir: '/data/models',
          mounts: [{ src: '/usr/local/dcmi', dst: '/usr/local/dcmi', mode: 'ro' }],
        }),
      ),
    ).toEqual({
      cluster_id: 3,
      deployer: 'auto',
      allow_mode_switch: true,
      network_mode: 'tunnel',
      ttl: 3600,
      node_ip: '192.0.2.10',
      container_name: 'llmpod-node-2',
      data_volume: '/data/node',
      image: 'registry.example.invalid/llmpod:26.12',
      model_host_dir: '/data/models',
      extra_mounts: ['/usr/local/dcmi:/usr/local/dcmi:ro'],
    })
  })

  it('buildQuickSetupBootstrapPayload 始终携带 deployer=auto 与 allow_mode_switch=true', () => {
    expect(buildQuickSetupBootstrapPayload(9)).toEqual({
      cluster_id: 9,
      deployer: 'auto',
      allow_mode_switch: true,
      network_mode: 'direct',
    })
    expect(buildQuickSetupBootstrapPayload(9, 'tunnel')).toEqual({
      cluster_id: 9,
      deployer: 'auto',
      allow_mode_switch: true,
      network_mode: 'tunnel',
    })
  })

  it('isValidIpv4 仅放行合法 IPv4，拒绝 IPv6、超界段与前导零', () => {
    expect(isValidIpv4('192.0.2.1')).toBe(true)
    expect(isValidIpv4('0.0.0.0')).toBe(true)
    expect(isValidIpv4('255.255.255.255')).toBe(true)
    expect(isValidIpv4('2001:db8::1')).toBe(false)
    expect(isValidIpv4('192.0.2.256')).toBe(false)
    expect(isValidIpv4('192.0.2.01')).toBe(false)
    expect(isValidIpv4('not-an-ip')).toBe(false)
  })
})

describe('NodeRegisterModal 签发引导命令与超时排障', () => {
  it('默认直连提交 deployer=auto、allow_mode_switch=true，原样展示 command；超时区分 Docker 与 udocker 排障命令', async () => {
    vi.useFakeTimers()
    try {
      const wrapper = mount(NodeRegisterModal, { attachTo: document.body })
      await flushPromises()

      // 切换到隧道模式并点生成
      const tunnelRadio = wrapper.find('input[type="radio"][value="tunnel"]')
      expect(tunnelRadio.exists()).toBe(true)
      await tunnelRadio.setValue(true)

      const generateBtn = Array.from(document.body.querySelectorAll('button')).find((b) =>
        (b.textContent ?? '').includes('生成引导命令'),
      )
      expect(generateBtn).toBeTruthy()
      generateBtn!.click()
      await flushPromises()

      expect(createBootstrapTokenMock).toHaveBeenCalledWith({
        cluster_id: 3,
        deployer: 'auto',
        allow_mode_switch: true,
        network_mode: 'tunnel',
      })

      // 原样展示后端返回的 command
      expect(document.body.textContent).toContain(
        'curl -fsSL https://example.invalid/install.sh | bash -s -- --deployer=auto',
      )

      // 推进超过 120s 轮询超时，检查 Docker 与 udocker 排障命令区分展示
      await vi.advanceTimersByTimeAsync(126_000)
      await flushPromises()

      const timeoutText = document.body.textContent ?? ''
      expect(timeoutText).toContain('docker logs llmpod-node')
      expect(timeoutText).toContain('bin/llmpod-node doctor')
      expect(timeoutText).toContain('bin/llmpod-node logs')
      wrapper.unmount()
    }
    finally {
      vi.useRealTimers()
    }
  })
})

describe('quick-setup StepNodes 引导命令签发', () => {
  it('首次加载传 cluster_id + deployer=auto + allow_mode_switch=true + network_mode=direct，切隧道后重新签发并原样展示 command', async () => {
    const wrapper = mount(StepNodes, { attachTo: document.body })
    await flushPromises()

    expect(createBootstrapTokenMock).toHaveBeenCalledWith({
      cluster_id: 9,
      deployer: 'auto',
      allow_mode_switch: true,
      network_mode: 'direct',
    })
    expect(document.body.textContent).toContain(
      'curl -fsSL https://example.invalid/install.sh | bash -s -- --deployer=auto',
    )

    createBootstrapTokenMock.mockResolvedValueOnce({
      cluster_id: 9,
      token: 'tok-2',
      expires_at: null,
      command: 'curl -fsSL https://example.invalid/install.sh | bash -s -- --network-mode=tunnel',
    })

    const tunnelRadio = wrapper.find('input[type="radio"][value="tunnel"]')
    expect(tunnelRadio.exists()).toBe(true)
    await tunnelRadio.setValue(true)
    await flushPromises()

    expect(createBootstrapTokenMock).toHaveBeenLastCalledWith({
      cluster_id: 9,
      deployer: 'auto',
      allow_mode_switch: true,
      network_mode: 'tunnel',
    })
    expect(document.body.textContent).toContain('--network-mode=tunnel')
    wrapper.unmount()
  })
})
