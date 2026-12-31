// @vitest-environment happy-dom
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('vue-router', async () => {
  const { reactive } = await import('vue')
  const route = reactive({ name: 'quick-setup', query: {} as Record<string, unknown> })
  const router = {
    back: vi.fn(),
    replace: vi.fn(),
    options: { history: { state: { back: '/deploy' } } },
  }
  return { useRoute: () => route, useRouter: () => router }
})

vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    message: { error: vi.fn(), success: vi.fn(), warning: vi.fn(), info: vi.fn() },
    useConfirm: vi.fn(() => Promise.resolve()),
    useDialog: vi.fn(),
  }
})

vi.mock('@/store/auth', () => ({
  useAuthStore: () => ({
    firstMenuName: vi.fn(() => 'dashboard'),
    hasMenu: vi.fn(() => true),
  }),
}))

vi.mock('@/api/quick-setup', () => ({
  QUICK_SETUP_SKIP_KEY: 'llmpod:quick-setup:skipped',
  QUICK_SETUP_DONE_KEY: 'llmpod:quick-setup:done',
  isSetupMock: vi.fn(() => false),
  markClusterCreated: vi.fn(),
  uploadModel: vi.fn(),
}))

vi.mock('@/api/cluster', () => ({
  listClusters: vi.fn(),
  createCluster: vi.fn(),
}))

vi.mock('@/api/node', () => ({
  listNodes: vi.fn(),
  buildRegisterCommand: vi.fn(() => 'curl -s http://example.invalid | sh'),
  createBootstrapToken: vi.fn(() => Promise.resolve({ command: 'cmd', expires_at: null })),
}))

vi.mock('@/api/model', () => ({
  listModels: vi.fn(),
}))

vi.mock('@/api/deployment', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/deployment')>()),
  getDeployment: vi.fn(),
  createDeployment: vi.fn(),
  inspectDeployment: vi.fn(),
}))

vi.mock('@/api/inference-image', () => ({
  listInferenceEngines: vi.fn(() => Promise.resolve([])),
  listInferenceImages: vi.fn(() => Promise.resolve([])),
}))

vi.mock('@/api/topology', () => ({
  getClusterTopology: vi.fn(),
}))

vi.mock('@/views/model-management/add-model/AddModelDialog.vue', () => ({ default: { template: '<div />' } }))

// StepDeploy 内嵌的 3 个步骤组件用轻量桩替代,聚焦验证外层 quick-setup 与 StepDeploy 的双层 Transition
vi.mock('@/views/deploy/deploy-list/create-wizard/steps/StepBasic.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      name: 'StepBasicStub',
      setup(_, { expose }) {
        expose({ validate: () => Promise.resolve(true), canNext: true })
      },
      render: () => h('div', { 'data-testid': 'inner-basic' }, '内嵌第一步-基本信息'),
    }),
  }
})

vi.mock('@/views/deploy/deploy-list/create-wizard/steps/StepGpuSelect.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      name: 'StepGpuSelectStub',
      setup(_, { expose }) {
        expose({ validate: () => Promise.resolve(true), canNext: true })
      },
      render: () => h('div', { 'data-testid': 'inner-gpu' }, '内嵌第二步-选择算力'),
    }),
  }
})

vi.mock('@/views/deploy/deploy-list/create-wizard/steps/StepConfirm.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      name: 'StepConfirmStub',
      setup(_, { expose }) {
        expose({ validate: () => Promise.resolve(true), canNext: true })
      },
      render: () => h('div', { 'data-testid': 'inner-confirm' }, '内嵌第三步-确认部署'),
    }),
  }
})

import { listClusters } from '@/api/cluster'
import { listNodes } from '@/api/node'
import { listModels } from '@/api/model'
import { getClusterTopology } from '@/api/topology'
import { createDeployment, inspectDeployment } from '@/api/deployment'
import { isSetupMock } from '@/api/quick-setup'
import { useWizardStore } from '@/views/deploy/deploy-list/create-wizard/useStore'
import { useStore as useQuickStore } from '@/views/quick-setup/useStore'
import QuickSetup from '@/views/quick-setup/index.vue'

/** 模拟浏览器 200ms 过渡完成后驱动 rAF + timeout 排空 */
async function settleTransition(ms = 60): Promise<void> {
  await nextTick()
  await new Promise((resolve) => setTimeout(resolve, ms))
  await nextTick()
}

function findButton(label: string): HTMLButtonElement | undefined {
  return [...document.body.querySelectorAll('button')].find(
    (btn) => btn.textContent?.trim() === label,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  useQuickStore().reset()
  vi.mocked(isSetupMock).mockReturnValue(false)
  vi.mocked(listClusters).mockResolvedValue({
    items: [
      {
        id: 1,
        name: 'default-cluster',
        type: 'docker',
        description: null,
        status: 'active',
        spec: {},
        created_at: '',
        updated_at: '',
        node_count: 1,
        online_node_count: 1,
        gpu_count: 1,
      },
    ],
    total: 1,
    page: 1,
    page_size: 100,
    total_pages: 1,
  })
  vi.mocked(listNodes).mockResolvedValue({
    items: [
      {
        id: 'node-1',
        hostname: 'gpu-01',
        ip: '192.0.2.10',
        status: 'online',
        cpu_cores: 8,
        memory_gb: 32,
      },
    ],
    total: 1,
    page: 1,
    page_size: 100,
    total_pages: 1,
  } as Awaited<ReturnType<typeof listNodes>>)
  vi.mocked(listModels).mockResolvedValue({
    items: [
      {
        id: 7,
        name: 'Qwen2.5-7B',
        source: 'huggingface',
        source_url: 'Qwen/Qwen2.5-7B',
        model_type: 'llm',
        format: 'safetensors',
        size_gb: 14,
        updated_at: '2026-01-01T00:00:00Z',
      },
    ],
    total: 1,
    page: 1,
    page_size: 10,
    total_pages: 1,
  } as Awaited<ReturnType<typeof listModels>>)
  vi.mocked(getClusterTopology).mockResolvedValue({
    cluster: { id: 1, name: 'default-cluster', type: 'docker' },
    nodes: [{ id: 'node-1', hostname: 'gpu-01', status: 'online' }],
    gpus: [{ uuid: 'gpu-0', node_id: 'node-1', index: 0, name: 'A100', arch: 'nvidia', status: 'online', memory_gb: 80 }],
    deployments: [],
  } as unknown as Awaited<ReturnType<typeof getClusterTopology>>)
  vi.mocked(inspectDeployment).mockResolvedValue({
    deployable: true,
    issues: [],
    warnings: [],
    recommended_cluster_id: 1,
    cross_node: false,
    recommendation: {
      engine: 'vllm',
      image: null,
      topology: { tp: 1, pp: 1, replicas: 1, nnodes: 1, max_model_len: 8192 },
      vram_per_gpu_gb: 16,
    },
    cluster_gpus: [],
    node_support: [],
    recommended_placement: { gpu_uuids: ['gpu-0'] },
    resolved: null,
  } as unknown as Awaited<ReturnType<typeof inspectDeployment>>)
  vi.mocked(createDeployment).mockResolvedValue({
    deployment_id: 'dep-1',
    name: 'qwen-deploy',
    status: 'creating',
  } as Awaited<ReturnType<typeof createDeployment>>)
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('QuickSetup 外层 Transition 步骤往返切换', () => {
  it('第 3 步(StepDeploy)内嵌回退并离开回到第 2 步后，继续回退到第 1 步和前进到第 3/4 步均不空白', async () => {
    const quickStore = useQuickStore()
    const wizard = useWizardStore()
    const wrapper = mount(QuickSetup, {
      attachTo: document.body,
      global: { stubs: { transition: false } },
    })

    // 第 1 步(添加节点)就绪
    await vi.waitFor(() => expect(document.body.textContent).toContain('gpu-01'))

    // 1 → 2(上传模型)
    findButton('下一步')!.click()
    await vi.waitFor(() => expect(document.body.textContent).toContain('添加更多模型'))

    // 2 → 3(一键部署,内嵌第 1 步)
    findButton('下一步')!.click()
    await vi.waitFor(() => expect(document.body.textContent).toContain('内嵌第一步-基本信息'))

    // 内嵌 1 → 2 → 3 → 2 → 1
    findButton('下一步')!.click()
    await vi.waitFor(() => expect(document.body.textContent).toContain('内嵌第二步-选择算力'))

    findButton('下一步')!.click()
    await vi.waitFor(() => expect(document.body.textContent).toContain('内嵌第三步-确认部署'))

    // 内嵌第 3 步点「上一步」回到内嵌第 2 步
    findButton('上一步')!.click()
    await vi.waitFor(() => expect(document.body.textContent).toContain('内嵌第二步-选择算力'))

    // 继续回退:内嵌 2 → 内嵌 1 → 外层第 2 步(StepModel)
    findButton('上一步')!.click()
    await vi.waitFor(() => expect(document.body.textContent).toContain('内嵌第一步-基本信息'))

    findButton('上一步')!.click()
    await settleTransition()
    expect(quickStore.currentStep.value).toBe(2)
    // 核心回归:外层 Transition 不得卡在 isLeaving=true 导致页面空白
    await vi.waitFor(() => expect(document.body.textContent).toContain('添加更多模型'))

    // 再回退到第 1 步
    findButton('上一步')!.click()
    await settleTransition()
    expect(quickStore.currentStep.value).toBe(1)
    await vi.waitFor(() => expect(document.body.textContent).toContain('注册节点'))

    // 再前进到第 2 步 → 第 3 步
    findButton('下一步')!.click()
    await settleTransition()
    expect(quickStore.currentStep.value).toBe(2)
    await vi.waitFor(() => expect(document.body.textContent).toContain('添加更多模型'))

    findButton('下一步')!.click()
    await settleTransition()
    expect(quickStore.currentStep.value).toBe(3)
    await vi.waitFor(() => expect(document.body.textContent).toContain('内嵌第一步-基本信息'))

    // 从第 3 步直达第 4 步(完成发布)也不得卡住
    wizard.goToStep(3)
    await settleTransition()
    quickStore.goToStep(4)
    await settleTransition()
    expect(quickStore.currentStep.value).toBe(4)
    await vi.waitFor(() => expect(document.body.textContent).toContain('一键部署完成'))

    wrapper.unmount()
  })

  it('mock 模式下从第 2 步(StepModel v-else)前进到第 3 步再回退到第 2/1 步均不空白', async () => {
    vi.mocked(isSetupMock).mockReturnValue(true)
    const quickStore = useQuickStore()
    const wrapper = mount(QuickSetup, {
      attachTo: document.body,
      global: { stubs: { transition: false } },
    })

    await vi.waitFor(() => expect(document.body.textContent).toContain('注册节点'))
    quickStore.nodes.value = [
      { id: 'n-mock', hostname: 'demo-node', ip: '192.0.2.10', status: 'online', hardware: '8C / 32G' },
    ]
    quickStore.model.value = { id: 'm-1', name: 'demo.gguf', sizeText: '1.0 GB' }
    await nextTick()

    // 1 → 2(mock 分支)
    findButton('下一步')!.click()
    await vi.waitFor(() => expect(document.body.textContent).toContain('demo.gguf'))

    // 2 → 3(StepModel mock 分支离场不能卡住外层 Transition)
    findButton('下一步')!.click()
    await settleTransition()
    expect(quickStore.currentStep.value).toBe(3)
    await vi.waitFor(() => expect(document.body.textContent).toContain('内嵌第一步-基本信息'))

    // 3 → 2 → 1
    findButton('上一步')!.click()
    await settleTransition()
    expect(quickStore.currentStep.value).toBe(2)
    await vi.waitFor(() => expect(document.body.textContent).toContain('demo.gguf'))

    findButton('上一步')!.click()
    await settleTransition()
    expect(quickStore.currentStep.value).toBe(1)
    await vi.waitFor(() => expect(document.body.textContent).toContain('注册节点'))

    wrapper.unmount()
  })
})
