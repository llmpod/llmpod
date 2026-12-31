// @vitest-environment happy-dom
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('vue-router', async () => {
  const { reactive } = await import('vue')
  const route = reactive({ name: 'deploy', query: {} as Record<string, unknown> })
  const router = { push: vi.fn(), replace: vi.fn() }
  return { useRoute: () => route, useRouter: () => router }
})

vi.mock('@vue-flow/core', async () => {
  const { ref } = await import('vue')
  return {
    VueFlow: { name: 'VueFlow', props: ['nodes', 'edges'], template: '<div />' },
    Handle: { name: 'Handle', template: '<div />' },
    Position: { Left: 'left', Right: 'right', Top: 'top', Bottom: 'bottom' },
    useVueFlow: () => ({ fitView: vi.fn(), onNodeClick: vi.fn(), onPaneClick: vi.fn() }),
    useNodesInitialized: () => ref(true),
  }
})
vi.mock('@vue-flow/background', () => ({ Background: { template: '<div />' } }))
vi.mock('@vue-flow/controls', () => ({ Controls: { template: '<div />' } }))
vi.mock('@vue-flow/minimap', () => ({ MiniMap: { template: '<div />' } }))

vi.mock('@/api/deployment', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/deployment')>()),
  createDeployment: vi.fn(),
  deleteDeployment: vi.fn(),
  getDeployment: vi.fn(),
  getDeploymentNodeSummary: vi.fn(),
  listDeploymentLogs: vi.fn(),
  listDeployments: vi.fn(),
  startDeployment: vi.fn(),
  stopDeployment: vi.fn(),
}))
vi.mock('@/api/tail-log', () => ({ tailContainerLog: vi.fn() }))
vi.mock('@/api/model', () => ({ listModels: vi.fn() }))
vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useConfirm: vi.fn(),
    useDialog: vi.fn(),
    message: { success: vi.fn(), error: vi.fn() },
  }
})

import { listDeployments } from '@/api/deployment'
import type { ModelDeploymentOut } from '@/api/deployment'
import DeployList from '@/views/deploy/deploy-list/DeployList.vue'

function makeRow(overrides: Partial<ModelDeploymentOut> = {}): ModelDeploymentOut {
  return {
    deployment_id: 'd1',
    cluster_id: 1,
    name: 'dep-alpha',
    model_id: 1,
    engine: 'vllm',
    status: 'running',
    api_endpoint: null,
    last_error: null,
    phase: 'RUNNING',
    version: 1,
    spec: { topology: { tp: 1, pp: 1, replicas: 1, nnodes: 1, max_model_len: 8192 } },
    created_at: '2025-01-01T08:30:00Z',
    updated_at: '2025-01-01T08:30:00Z',
    ...overrides,
  } as ModelDeploymentOut
}

const headerTexts = (): string[] =>
  [...document.body.querySelectorAll('thead th')].map((th) => th.textContent?.trim() ?? '')

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  vi.mocked(listDeployments).mockResolvedValue({
    items: [makeRow()],
    total: 1,
    page: 1,
    page_size: 10,
    total_pages: 1,
  })
})

afterEach(() => {
  localStorage.clear()
  document.body.innerHTML = ''
})

describe('DeployList 工具栏刷新与列设置', () => {
  it('展示刷新按钮，点击后重新请求部署列表', async () => {
    const wrapper = mount(DeployList, { attachTo: document.body })
    await vi.waitFor(() => expect(document.body.textContent).toContain('dep-alpha'))
    expect(listDeployments).toHaveBeenCalledTimes(1)

    const refreshBtn = document.body.querySelector<HTMLButtonElement>('button[title="刷新"]')
    expect(refreshBtn).toBeTruthy()
    refreshBtn!.click()

    await vi.waitFor(() => expect(listDeployments).toHaveBeenCalledTimes(2))
    wrapper.unmount()
  })

  it('列设置锁定「部署名」主列，可切换隐藏其它列并持久化到独立 storageKey，支持重置', async () => {
    const wrapper = mount(DeployList, { attachTo: document.body })
    await vi.waitFor(() => expect(document.body.textContent).toContain('dep-alpha'))

    expect(headerTexts()).toContain('部署名')
    expect(headerTexts()).toContain('引擎')

    const columnBtn = document.body.querySelector<HTMLButtonElement>('button[title="列设置"]')
    expect(columnBtn).toBeTruthy()
    columnBtn!.click()
    await nextTick()

    // 列设置面板中「部署名」锁定禁用，其余业务列可勾选切换
    const checkboxes = [...document.body.querySelectorAll<HTMLElement>('.n-checkbox')]
    const nameCheckbox = checkboxes.find((el) => el.textContent?.trim() === '部署名')
    const engineCheckbox = checkboxes.find((el) => el.textContent?.trim() === '引擎')
    expect(nameCheckbox).toBeTruthy()
    expect(engineCheckbox).toBeTruthy()
    expect(nameCheckbox!.classList.contains('n-checkbox--disabled')).toBe(true)
    expect(engineCheckbox!.classList.contains('n-checkbox--disabled')).toBe(false)

    // 取消勾选「引擎」后表头隐藏，并写入独立 key(不污染 deploy 路由下模型管理的默认 key)
    engineCheckbox!.click()
    await vi.waitFor(() => expect(headerTexts()).not.toContain('引擎'))
    expect(headerTexts()).toContain('部署名')

    const persisted = JSON.parse(localStorage.getItem('llmpod:admin:deploy:list') || '{}') as Record<
      string,
      { visible: boolean }
    >
    expect(persisted.engine?.visible).toBe(false)
    expect(localStorage.getItem('llmpod:columns:admin:deploy')).toBeNull()

    // 点击「重置」恢复全部列并清理持久化偏好
    const resetBtn = [...document.body.querySelectorAll('button')].find(
      (btn) => btn.textContent?.trim() === '重置',
    )
    expect(resetBtn).toBeTruthy()
    resetBtn!.click()

    await vi.waitFor(() => expect(headerTexts()).toContain('引擎'))
    expect(localStorage.getItem('llmpod:admin:deploy:list')).toBeNull()

    wrapper.unmount()
  })
})
