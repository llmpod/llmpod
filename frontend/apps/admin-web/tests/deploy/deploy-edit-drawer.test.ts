// @vitest-environment happy-dom
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('vue-router', async () => {
  const { reactive } = await import('vue')
  const route = reactive({ query: {} as Record<string, unknown> })
  const router = { push: vi.fn(), replace: vi.fn() }
  return {
    useRoute: () => route,
    useRouter: () => router,
  }
})
vi.mock('@vue-flow/core', async () => {
  const { ref } = await import('vue')
  return {
    VueFlow: {
      name: 'VueFlow',
      props: ['nodes', 'edges'],
      template:
        '<div><template v-for="n in nodes" :key="n.id"><slot :name="`node-${n.type}`" v-bind="n" /></template><slot /></div>',
    },
    Handle: { name: 'Handle', template: '<div />' },
    Position: { Left: 'left', Right: 'right', Top: 'top', Bottom: 'bottom' },
    useVueFlow: () => ({
      fitView: vi.fn(),
      onNodeClick: vi.fn(),
      onPaneClick: vi.fn(),
    }),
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
  getDeploymentEditConfig: vi.fn(),
  getDeploymentNodeSummary: vi.fn(),
  inspectDeploymentEdit: vi.fn(),
  listDeploymentLogs: vi.fn(),
  listDeployments: vi.fn(),
  startDeployment: vi.fn(),
  stopDeployment: vi.fn(),
  submitDeploymentEdit: vi.fn(),
}))
vi.mock('@/api/topology', () => ({ getClusterTopology: vi.fn() }))
vi.mock('@/api/tail-log', () => ({ tailContainerLog: vi.fn() }))
vi.mock('@/api/model', () => ({ listModels: vi.fn() }))
vi.mock('@/api/inference-image', () => ({ listInferenceImages: vi.fn() }))
vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useConfirm: vi.fn(),
    useDialog: vi.fn(),
    message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
  }
})

import { HttpError } from '@repo/http-client'
import { message } from '@repo/hooks'
import {
  getDeployment,
  getDeploymentEditConfig,
  getDeploymentNodeSummary,
  inspectDeploymentEdit,
  listDeploymentLogs,
  listDeployments,
  submitDeploymentEdit,
  type DeploymentEditConfigOut,
  type DeploymentEditInspectOut,
  type ModelDeploymentOut,
} from '@/api/deployment'
import { listInferenceImages } from '@/api/inference-image'
import { listModels } from '@/api/model'
import { getClusterTopology } from '@/api/topology'
import { useAuthStore } from '@/store/auth'
import DeployList from '@/views/deploy/deploy-list/DeployList.vue'
import DeployDetailView from '@/views/deploy/deploy-list/deploy-detail/index.vue'
import DeployEditDrawer from '@/views/deploy/deploy-list/edit-drawer/DeployEditDrawer.vue'
import {
  applyOptimisticCreating,
  buildInspectSummary,
  buildKvSelectOptions,
  canEditDeploymentPermission,
  createEditDraft,
  editActionLabel,
  editSubmitLabel,
  evaluateEditDraft,
  formatGb,
  isDeploymentEditable,
  isVersionConflictError,
  nextEditRowId,
  PERM_DEPLOYMENT_READ,
  PERM_DEPLOYMENT_UPDATE,
} from '@/views/deploy/deploy-list/edit-drawer/editDeployment'
import { useStore as useListStore } from '@/views/deploy/deploy-list/useStore'

function makeRecord(overrides: Partial<ModelDeploymentOut> = {}): ModelDeploymentOut {
  return {
    deployment_id: 'dep-1',
    cluster_id: 1,
    name: 'qwen-prod',
    model_id: 7,
    engine: 'vllm',
    status: 'stopped',
    api_endpoint: null,
    last_error: null,
    phase: 'STOPPED',
    version: 3,
    stop_pending: false,
    spec: { topology: { tp: 2, pp: 1, replicas: 2, nnodes: 1, max_model_len: 16384 } },
    created_at: '2026-12-01T08:00:00Z',
    updated_at: '2026-12-28T08:00:00Z',
    ...overrides,
  }
}

function makeEditConfig(overrides: Partial<DeploymentEditConfigOut> = {}): DeploymentEditConfigOut {
  return {
    version: 3,
    supports_context: true,
    max_model_len: 16384,
    kv_cache_dtype: '',
    kv_options: {
      '': '默认',
      fp8_e4m3: 'FP8 E4M3',
      fp8_e5m2: 'FP8 E5M2',
    },
    gpu_memory_utilization: 0.85,
    args: {
      '--enforce-eager': null,
      '--max-num-seqs': '16',
    },
    env: {
      APP_LOG_LEVEL: 'WARN',
      OLD_SETTING: '1',
    },
    ...overrides,
  }
}

function makeInspectResult(
  overrides: Partial<DeploymentEditInspectOut> = {},
): DeploymentEditInspectOut {
  return {
    kv_cache_gb: 4.5,
    required_vram_gb: { 'GPU-aaa': 18.25 },
    reserved_vram_gb: { 'GPU-aaa': 20.4 },
    reserved_ram_gb: {},
    warnings: [],
    ...overrides,
  }
}

function findButton(label: string, exact = false): HTMLButtonElement | undefined {
  return [...document.body.querySelectorAll('button')].find((btn) => {
    const text = (btn.textContent ?? '').trim()
    return exact ? text === label : text.includes(label)
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  const auth = useAuthStore()
  auth.userInfo = {
    id: 1,
    username: 'admin',
    is_superuser: true,
  }
  vi.mocked(getDeploymentEditConfig).mockResolvedValue(makeEditConfig())
  vi.mocked(inspectDeploymentEdit).mockResolvedValue(makeInspectResult())
  vi.mocked(submitDeploymentEdit).mockResolvedValue({
    deployment_id: 'dep-1',
    status: 'creating',
    phase: 'PENDING',
  })
  vi.mocked(listDeployments).mockResolvedValue({
    items: [makeRecord()],
    total: 1,
    page: 1,
    page_size: 10,
    total_pages: 1,
  })
  vi.mocked(getDeployment).mockResolvedValue({
    deployment: makeRecord(),
    instances: [],
    endpoints: [],
  })
  vi.mocked(getDeploymentNodeSummary).mockResolvedValue([])
  vi.mocked(listDeploymentLogs).mockResolvedValue({
    items: [],
    total: 0,
    page: 1,
    page_size: 500,
    total_pages: 1,
  })
  vi.mocked(listModels).mockResolvedValue({
    items: [{ id: 7, name: 'Qwen2.5-7B' }],
  } as never)
  vi.mocked(listInferenceImages).mockResolvedValue([])
  vi.mocked(getClusterTopology).mockResolvedValue({
    cluster: { id: 1, name: 'c1', type: 'docker', status: 'active' },
    nodes: [],
    gpus: [],
    deployments: [],
    engines: [],
    models: [],
  } as never)
})

afterEach(() => {
  vi.useRealTimers()
  setActivePinia(undefined)
  document.body.innerHTML = ''
})

// ==================== 纯函数测试 ====================

describe('editDeployment 权限、入口文案与状态判定', () => {
  it('权限解析:超管/未下发 permissions 放行;含 permissions 时须同时具备 read 与 update', () => {
    expect(canEditDeploymentPermission(null)).toBe(true)
    expect(canEditDeploymentPermission({ is_superuser: true, permissions: [] })).toBe(true)
    expect(canEditDeploymentPermission({ is_superuser: false })).toBe(true)
    expect(
      canEditDeploymentPermission({
        is_superuser: false,
        permissions: [PERM_DEPLOYMENT_READ],
      }),
    ).toBe(false)
    expect(
      canEditDeploymentPermission({
        is_superuser: false,
        permissions: [PERM_DEPLOYMENT_UPDATE],
      }),
    ).toBe(false)
    expect(
      canEditDeploymentPermission({
        is_superuser: false,
        permissions: [PERM_DEPLOYMENT_READ, PERM_DEPLOYMENT_UPDATE],
      }),
    ).toBe(true)
  })

  it('可编辑性:仅 stopped/failed 且 stop_pending!==true 可编辑', () => {
    expect(isDeploymentEditable({ status: 'stopped', stop_pending: false })).toBe(true)
    expect(isDeploymentEditable({ status: 'failed', stop_pending: false })).toBe(true)
    expect(isDeploymentEditable({ status: 'stopped', stop_pending: true })).toBe(false)
    expect(isDeploymentEditable({ status: 'failed', stop_pending: true })).toBe(false)
    expect(isDeploymentEditable({ status: 'running', stop_pending: false })).toBe(false)
    expect(isDeploymentEditable({ status: 'creating', stop_pending: false })).toBe(false)
    expect(isDeploymentEditable({ status: 'deleting', stop_pending: false })).toBe(false)
  })

  it('入口文案与提交文案严格对齐状态矩阵', () => {
    expect(editActionLabel('stopped', 'list')).toBe('编辑部署')
    expect(editActionLabel('failed', 'list')).toBe('编辑部署')
    expect(editActionLabel('stopped', 'detail')).toBe('编辑部署')
    expect(editActionLabel('failed', 'detail')).toBe('修改配置并重试')

    expect(editSubmitLabel('stopped', false)).toBe('保存并启动')
    expect(editSubmitLabel('failed', false)).toBe('保存并重试')
    expect(editSubmitLabel('stopped', true)).toBe('强制部署')
    expect(editSubmitLabel('failed', true)).toBe('强制部署')
  })
})

describe('editDeployment 草稿校验与增量 diff', () => {
  it('首次回填、未修改或改回原值 → hasChanges=false;支持 version=0 原样回传', () => {
    const baseline = makeEditConfig({ version: 0, max_model_len: null })
    const draft = createEditDraft(baseline)
    expect(evaluateEditDraft(baseline, draft, 'vllm')).toMatchObject({
      valid: true,
      hasChanges: false,
      payload: { version: 0 },
    })

    // 修改后再改回原值
    draft.max_model_len = 8192
    expect(evaluateEditDraft(baseline, draft, 'vllm').hasChanges).toBe(true)
    draft.max_model_len = null
    expect(evaluateEditDraft(baseline, draft, 'vllm').hasChanges).toBe(false)
  })

  it('完整增量示例对齐对接文档:只传改动字段,不回传 GET /edit 只读字段', () => {
    const baseline = makeEditConfig({
      version: 3,
      max_model_len: 16384,
      args: { '--enforce-eager': null, '--max-num-seqs': '16' },
      env: { APP_LOG_LEVEL: 'WARN', OLD_SETTING: '1' },
    })
    const draft = createEditDraft(baseline)
    draft.max_model_len = 8192
    // 删除 --enforce-eager,修改 --max-num-seqs 为 "32",新增 --enable-prefix-caching 无值开关
    draft.args = [
      { id: nextEditRowId(), name: '--max-num-seqs', value: '32' },
      { id: nextEditRowId(), name: '--enable-prefix-caching', value: '' },
    ]
    // 修改 APP_LOG_LEVEL 为 INFO,删除 OLD_SETTING
    draft.env = [{ id: nextEditRowId(), name: 'APP_LOG_LEVEL', value: 'INFO', revealed: false }]

    const result = evaluateEditDraft(baseline, draft, 'vllm')
    expect(result.valid).toBe(true)
    expect(result.hasChanges).toBe(true)
    expect(result.payload).toEqual({
      version: 3,
      max_model_len: 8192,
      set_args: {
        '--max-num-seqs': '32',
        '--enable-prefix-caching': null,
      },
      remove_args: ['--enforce-eager'],
      env: {
        APP_LOG_LEVEL: 'INFO',
        OLD_SETTING: null,
      },
    })
    // 确保不含只读字段
    expect(result.payload).not.toHaveProperty('supports_context')
    expect(result.payload).not.toHaveProperty('kv_options')
    expect(result.payload).not.toHaveProperty('args')
    expect(result.payload).not.toHaveProperty('kv_cache_dtype')
    expect(result.payload).not.toHaveProperty('gpu_memory_utilization')
  })

  it('最大上下文长度:设定后不能清空,必须为正整数', () => {
    const baseline = makeEditConfig({ max_model_len: 8192 })
    const draft = createEditDraft(baseline)
    draft.max_model_len = null
    expect(evaluateEditDraft(baseline, draft).fieldErrors.max_model_len).toContain('不能清空')

    draft.max_model_len = 0
    expect(evaluateEditDraft(baseline, draft).fieldErrors.max_model_len).toContain('正整数')

    draft.max_model_len = 4096.5
    expect(evaluateEditDraft(baseline, draft).fieldErrors.max_model_len).toContain('正整数')
  })

  it('KV 精度:历史旧值不在选项中时保留展示且未改动不提交;无空串键时不可传空串', () => {
    const baseline = makeEditConfig({
      kv_cache_dtype: 'legacy_fp8',
      kv_options: { fp8_e4m3: 'FP8 E4M3', fp8_e5m2: 'FP8 E5M2' },
    })
    const options = buildKvSelectOptions(baseline)
    expect(options[0]).toMatchObject({ value: 'legacy_fp8', legacy: true })

    const draft = createEditDraft(baseline)
    expect(draft.kv_cache_dtype).toBe('legacy_fp8')
    const untouched = evaluateEditDraft(baseline, draft)
    expect(untouched.valid).toBe(true)
    expect(untouched.hasChanges).toBe(false)

    // 选项不含 "" 时不允许提交 ""
    draft.kv_cache_dtype = ''
    expect(evaluateEditDraft(baseline, draft).fieldErrors.kv_cache_dtype).toBeTruthy()

    // 改选合法键时正常提交
    draft.kv_cache_dtype = 'fp8_e4m3'
    const changed = evaluateEditDraft(baseline, draft)
    expect(changed.valid).toBe(true)
    expect(changed.payload.kv_cache_dtype).toBe('fp8_e4m3')
  })

  it('显存占比:校验 (0, 1] 范围,消除 0.05 步进浮点噪声;baseline 为 null 时不可改', () => {
    const baseline = makeEditConfig({ gpu_memory_utilization: 0.8 })
    const draft = createEditDraft(baseline)
    draft.gpu_memory_utilization = 0
    expect(evaluateEditDraft(baseline, draft).fieldErrors.gpu_memory_utilization).toContain('大于 0')

    draft.gpu_memory_utilization = 1.05
    expect(evaluateEditDraft(baseline, draft).fieldErrors.gpu_memory_utilization).toContain('不超过 1')

    // 0.95 在前端放行,设备具体上限(如 0.9/0.8)交给后端预检校验
    draft.gpu_memory_utilization = 0.8 + 0.05
    const stepResult = evaluateEditDraft(baseline, draft)
    expect(stepResult.valid).toBe(true)
    expect(stepResult.payload.gpu_memory_utilization).toBe(0.85)

    // llama.cpp 等返回 null 时不可改
    const locked = makeEditConfig({ gpu_memory_utilization: null })
    const lockedDraft = createEditDraft(locked)
    lockedDraft.gpu_memory_utilization = 0.7
    expect(evaluateEditDraft(locked, lockedDraft).payload.gpu_memory_utilization).toBeUndefined()
  })

  it('启动参数:改名删旧增新、_ 与 - 等价去重、值前缀/占位符/空字符与受管参数校验', () => {
    const baseline = makeEditConfig({
      args: { '--old-flag': '1', '--max_num_seqs': '16' },
    })
    const draft = createEditDraft(baseline)
    // 改名 --old-flag -> --new-flag,保留值原样(不 trim);--max_num_seqs 改为等价拼法 --max-num-seqs
    draft.args[0]!.name = '  --new-flag  '
    draft.args[0]!.value = '  keep spaces  '
    draft.args[1]!.name = '--max-num-seqs'
    draft.args[1]!.value = '32'
    const renamed = evaluateEditDraft(baseline, draft, 'vllm')
    expect(renamed.valid).toBe(true)
    expect(renamed.payload.remove_args).toEqual(['--old-flag'])
    expect(renamed.payload.set_args).toEqual({
      '--new-flag': '  keep spaces  ',
      '--max-num-seqs': '32',
    })

    // 重复参数(_ 与 - 等价)
    draft.args.push({ id: nextEditRowId(), name: '--max_num_seqs', value: '64' })
    expect(evaluateEditDraft(baseline, draft, 'vllm').valid).toBe(false)

    // 值以 - 开头 / 含平台占位符 / 命中专用字段或平台托管参数
    const badDraft = createEditDraft(baseline)
    badDraft.args.push(
      { id: nextEditRowId(), name: '--custom-a', value: '-bad' },
      { id: nextEditRowId(), name: '--custom-b', value: '{port}' },
      { id: nextEditRowId(), name: '--max-model-len', value: '4096' },
      { id: nextEditRowId(), name: '--tensor-parallel-size', value: '2' },
    )
    const badEval = evaluateEditDraft(baseline, badDraft, 'vllm')
    expect(badEval.valid).toBe(false)
    expect(Object.values(badEval.argRowErrors).some((m) => m.includes('不能以 - 开头'))).toBe(true)
    expect(Object.values(badEval.argRowErrors).some((m) => m.includes('平台占位符'))).toBe(true)
    expect(Object.values(badEval.argRowErrors).some((m) => m.includes('专用字段'))).toBe(true)
    expect(Object.values(badEval.argRowErrors).some((m) => m.includes('平台托管'))).toBe(true)
  })

  it('环境变量:空串保留变量、改名删旧增新、禁止受保护变量(含 LLAMA_ARG_*)', () => {
    const baseline = makeEditConfig({ env: { A: '1', B: '2' } })
    const draft = createEditDraft(baseline)
    // A 留空(设为空串), B 改名为 C
    draft.env[0]!.value = ''
    draft.env[1]!.name = 'C'
    draft.env[1]!.value = '  raw  '
    const res = evaluateEditDraft(baseline, draft)
    expect(res.valid).toBe(true)
    expect(res.payload.env).toEqual({
      A: '',
      B: null,
      C: '  raw  ',
    })

    // 受保护变量禁止增改
    draft.env.push(
      { id: nextEditRowId(), name: 'CUDA_VISIBLE_DEVICES', value: '0', revealed: false },
      { id: nextEditRowId(), name: 'LLAMA_ARG_THREADS', value: '8', revealed: false },
      { id: nextEditRowId(), name: 'VLLM_USE_V1', value: '1', revealed: false },
    )
    const protectedRes = evaluateEditDraft(baseline, draft)
    expect(protectedRes.valid).toBe(false)
    expect(Object.values(protectedRes.envRowErrors)).toHaveLength(3)
    expect(Object.values(protectedRes.envRowErrors).every((m) => m.includes('受平台保护'))).toBe(true)
  })

  it('buildInspectSummary:保留两位小数、支持 GPU/CPU/双空重调度与标量 required_vram_gb', () => {
    const baseline = makeEditConfig({ max_model_len: null, gpu_memory_utilization: 0.8 })
    const summary = buildInspectSummary(
      baseline,
      { version: 3, max_model_len: 8192, gpu_memory_utilization: 0.85 },
      {
        kv_cache_gb: 3.1,
        required_vram_gb: 19.5,
        reserved_vram_gb: { 'GPU-01': 18 },
        reserved_ram_gb: { 'node-01': 32.5 },
        warnings: ['显存预算可能不足'],
      },
    )
    expect(formatGb(3.1)).toBe('3.10 GB')
    expect(summary.changedSpecs).toEqual([
      { label: '最大上下文', before: '引擎默认', after: '8192' },
      { label: '显存占比', before: '0.8', after: '0.85' },
    ])
    expect(summary.showKvCache).toBe(true)
    expect(summary.kvCacheText).toBe('3.10 GB')
    expect(summary.gpuRows).toEqual([
      {
        uuid: 'GPU-01',
        requiredGb: 19.5,
        requiredText: '19.50 GB',
        reservedGb: 18,
        reservedText: '18.00 GB',
        overReserved: true,
      },
    ])
    expect(summary.cpuRows).toEqual([
      { nodeId: 'node-01', reservedRamGb: 32.5, reservedRamText: '32.50 GB' },
    ])
    expect(summary.rescheduleOnSubmit).toBe(false)
    expect(summary.warnings).toEqual(['显存预算可能不足'])

    // 两份预留表均为空 → 提示重新调度
    const emptySummary = buildInspectSummary(
      makeEditConfig({ supports_context: false }),
      { version: 3, set_args: { '--foo': '1' } },
      { reserved_vram_gb: {}, reserved_ram_gb: {}, warnings: [] },
    )
    expect(emptySummary.showKvCache).toBe(false)
    expect(emptySummary.rescheduleOnSubmit).toBe(true)
  })

  it('isVersionConflictError:区分版本冲突与停止中/节点离线等非版本 409', () => {
    expect(
      isVersionConflictError(
        new HttpError({ type: 'http', status: 409, code: 'VERSION_CONFLICT', message: 'conflict' }),
      ),
    ).toBe(true)
    expect(
      isVersionConflictError(
        new HttpError({ type: 'http', status: 409, message: '部署配置版本已变更，请刷新' }),
      ),
    ).toBe(true)
    expect(
      isVersionConflictError(
        new HttpError({ type: 'http', status: 409, message: '停止尚未完成，无法编辑' }),
      ),
    ).toBe(false)
    expect(
      isVersionConflictError(
        new HttpError({ type: 'http', status: 409, message: '原节点离线，无法继续' }),
      ),
    ).toBe(false)
  })

  it('applyOptimisticCreating:将记录临时置为 creating 并清空上轮 last_error', () => {
    const failed = makeRecord({ status: 'failed', last_error: 'OOM', stop_pending: true })
    const next = applyOptimisticCreating(failed, { deployment_id: 'dep-1', status: 'creating' })
    expect(next.status).toBe('creating')
    expect(next.last_error).toBeNull()
    expect(next.stop_pending).toBe(false)
  })
})

// ==================== 编辑抽屉交互状态机测试 ====================

describe('DeployEditDrawer 加载、防抖预检、过期丢弃与提交流程', () => {
  async function mountEditDrawer(record: ModelDeploymentOut = makeRecord()) {
    const wrapper = mount(DeployEditDrawer, {
      props: { show: true, record },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(getDeploymentEditConfig).toHaveBeenCalledWith(record.deployment_id, expect.any(AbortSignal)))
    await nextTick()
    return wrapper
  }

  it('打开抽屉回显摘要与上次失败原因,分组显示条目数,环境变量值默认遮蔽且可切换查看', async () => {
    const wrapper = await mountEditDrawer(
      makeRecord({ status: 'failed', last_error: 'CUDA out of memory' }),
    )
    const text = document.body.textContent ?? ''
    expect(text).toContain('qwen-prod')
    expect(text).toContain('vllm')
    expect(text).toContain('2 份')
    expect(text).toContain('原算力')
    expect(text).toContain('CUDA out of memory')
    expect(text).toContain('启动参数')
    expect(text).toContain('2 项')
    expect(text).toContain('环境变量')

    // 首次回填不发起预检且不能提交
    expect(inspectDeploymentEdit).not.toHaveBeenCalled()
    expect(findButton('保存并重试')?.disabled).toBe(true)

    // 进入编辑时启动参数与环境变量均默认展开,环境变量值默认遮蔽为 password,点击眼睛按钮切换为 text
    expect(document.body.textContent).toContain('添加启动参数')
    expect(document.body.textContent).toContain('添加环境变量')
    const pwdInputs = [...document.body.querySelectorAll('input[type="password"]')]
    expect(pwdInputs.length).toBeGreaterThanOrEqual(2)
    const revealBtn = document.body.querySelector('button[aria-label="查看环境变量值"]') as HTMLButtonElement
    revealBtn.click()
    await nextTick()
    expect(document.body.querySelectorAll('input[type="password"]').length).toBe(pwdInputs.length - 1)
    wrapper.unmount()
  })

  it('GET /edit 失败时显示原因并支持点击「重新加载」', async () => {
    vi.mocked(getDeploymentEditConfig)
      .mockRejectedValueOnce(new HttpError({ type: 'http', status: 500, message: '服务暂不可用' }))
      .mockResolvedValueOnce(makeEditConfig())

    const wrapper = await mountEditDrawer()
    await vi.waitFor(() => expect(document.body.textContent).toContain('服务暂不可用'))

    findButton('重新加载')!.click()
    await vi.waitFor(() => expect(getDeploymentEditConfig).toHaveBeenCalledTimes(2))
    await vi.waitFor(() => expect(document.body.textContent).toContain('最大上下文长度'))
    wrapper.unmount()
  })

  it('350ms 防抖与过期预检丢弃:16K→32K(慢且带警告)→8K(通过),丢弃旧警告可直接提交 force=false', async () => {
    vi.useFakeTimers()
    let resolve32k!: (value: DeploymentEditInspectOut) => void
    let resolve8k!: (value: DeploymentEditInspectOut) => void
    vi.mocked(inspectDeploymentEdit)
      .mockImplementationOnce(
        () =>
          new Promise<DeploymentEditInspectOut>((resolve) => {
            resolve32k = resolve
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise<DeploymentEditInspectOut>((resolve) => {
            resolve8k = resolve
          }),
      )

    const wrapper = await mountEditDrawer(makeRecord({ status: 'stopped' }))

    // 1. 16K -> 32K: 349ms 内不发请求,满 350ms 发出第一次预检
    findButton('32K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(349)
    expect(inspectDeploymentEdit).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(inspectDeploymentEdit).toHaveBeenCalledTimes(1)
    expect(inspectDeploymentEdit).toHaveBeenLastCalledWith(
      'dep-1',
      { version: 3, max_model_len: 32768 },
      expect.any(AbortSignal),
    )

    // 2. 32K 未返回前改为 8K: 取消第一次请求并重新计时 350ms
    const firstSignal = vi.mocked(inspectDeploymentEdit).mock.calls[0]![2] as AbortSignal
    findButton('8K', true)!.click()
    await nextTick()
    expect(firstSignal.aborted).toBe(true)

    await vi.advanceTimersByTimeAsync(350)
    expect(inspectDeploymentEdit).toHaveBeenCalledTimes(2)
    expect(inspectDeploymentEdit).toHaveBeenLastCalledWith(
      'dep-1',
      { version: 3, max_model_len: 8192 },
      expect.any(AbortSignal),
    )

    // 3. 8K 先返回无警告,随后 32K 迟到返回警告 → 必须丢弃 32K 旧警告!
    resolve8k(makeInspectResult({ warnings: [] }))
    await nextTick()
    await nextTick()
    resolve32k(makeInspectResult({ warnings: ['32K 显存严重不足'] }))
    await nextTick()
    await nextTick()

    expect(document.body.textContent).not.toContain('32K 显存严重不足')
    const saveBtn = findButton('保存并启动', true)!
    expect(saveBtn.disabled).toBe(false)

    // 4. 点击「保存并启动」直接提交 force=false,不弹确认窗
    const listener = vi.fn()
    const unsubscribe = useListStore().subscribe(listener)
    saveBtn.click()
    await vi.waitFor(() =>
      expect(submitDeploymentEdit).toHaveBeenCalledWith('dep-1', {
        version: 3,
        max_model_len: 8192,
        force: false,
      }),
    )
    expect(document.body.textContent).not.toContain('确认强制部署')
    expect(message.success).toHaveBeenCalledWith('已提交修改，正在重新部署')
    expect(listener).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('submitted')).toHaveLength(1)
    expect(wrapper.emitted('update:show')?.pop()).toEqual([false])

    unsubscribe()
    wrapper.unmount()
  })

  it('预检返回警告:不自动弹窗;点「强制部署」弹窗并锁抽屉,「返回修改」保留草稿,弹窗「强制部署」发 force=true', async () => {
    vi.useFakeTimers()
    vi.mocked(inspectDeploymentEdit).mockResolvedValue(
      makeInspectResult({ warnings: ['超出模型默认上下文上限'] }),
    )
    const wrapper = await mountEditDrawer(makeRecord({ status: 'failed' }))

    findButton('64K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(document.body.textContent).toContain('超出模型默认上下文上限'))

    // 自动预检结束只在抽屉内更新结果,不自动弹出「确认强制部署」
    expect(document.body.textContent).not.toContain('确认强制部署')

    // 点击抽屉主按钮「强制部署」→ 打开确认弹窗且尚未提交
    const drawerForceBtn = findButton('强制部署', true)!
    drawerForceBtn.click()
    await nextTick()
    expect(document.body.textContent).toContain('确认强制部署')
    expect(document.body.textContent).toContain('强制部署可能导致引擎启动失败')
    expect(submitDeploymentEdit).not.toHaveBeenCalled()

    // 确认弹窗打开期间底层抽屉被锁定(取消按钮、快捷按钮禁用)
    expect(findButton('取消', true)?.disabled).toBe(true)
    expect(findButton('32K', true)?.disabled).toBe(true)

    // 点击「返回修改」:关闭弹窗,保留草稿和预检结果,不发起提交
    findButton('返回修改', true)!.click()
    await nextTick()
    expect(submitDeploymentEdit).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain('超出模型默认上下文上限')
    expect(findButton('取消', true)?.disabled).toBe(false)

    // 再次点击抽屉「强制部署」→ 点击弹窗内「强制部署」→ 发出 force=true
    findButton('强制部署', true)!.click()
    await nextTick()
    const forceButtons = [...document.body.querySelectorAll('button')].filter(
      (btn) => (btn.textContent ?? '').trim() === '强制部署',
    )
    forceButtons[forceButtons.length - 1]!.click()

    await vi.waitFor(() =>
      expect(submitDeploymentEdit).toHaveBeenCalledWith('dep-1', {
        version: 3,
        max_model_len: 65536,
        force: true,
      }),
    )
    expect(message.success).toHaveBeenCalledWith('已提交修改，正在重新部署')
    wrapper.unmount()
  })

  it('提交失败保留草稿并清空可提交预检,点击「重新预检」不自动提交', async () => {
    vi.useFakeTimers()
    vi.mocked(submitDeploymentEdit).mockRejectedValueOnce(
      new HttpError({ type: 'http', status: 409, message: '原节点离线，无法继续' }),
    )
    const wrapper = await mountEditDrawer(makeRecord({ status: 'stopped' }))

    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(findButton('保存并启动', true)?.disabled).toBe(false))

    findButton('保存并启动', true)!.click()
    await vi.waitFor(() => expect(document.body.textContent).toContain('原节点离线，无法继续'))
    // 抽屉不关闭,提交按钮变为禁用(预检结果已清空)
    expect(wrapper.emitted('update:show')).toBeUndefined()
    expect(findButton('保存并启动', true)?.disabled).toBe(true)

    // 点击「重新预检」:发起 inspect 但不会自动再次 submit
    findButton('重新预检', true)!.click()
    await vi.waitFor(() => expect(inspectDeploymentEdit).toHaveBeenCalledTimes(2))
    await nextTick()
    expect(submitDeploymentEdit).toHaveBeenCalledTimes(1)
    expect(findButton('保存并启动', true)?.disabled).toBe(false)
    wrapper.unmount()
  })

  it('版本冲突:禁用旧版本重试与提交,点击「重新加载最新配置」拉取新 version', async () => {
    vi.useFakeTimers()
    vi.mocked(inspectDeploymentEdit).mockRejectedValueOnce(
      new HttpError({
        type: 'http',
        status: 409,
        code: 'VERSION_CONFLICT',
        message: '配置版本冲突，请刷新后重试',
      }),
    )
    vi.mocked(getDeploymentEditConfig)
      .mockResolvedValueOnce(makeEditConfig({ version: 3 }))
      .mockResolvedValueOnce(makeEditConfig({ version: 4 }))

    const wrapper = await mountEditDrawer()
    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(document.body.textContent).toContain('配置版本冲突'))

    // 不允许用旧版本点击「重新预检」或提交
    expect(findButton('重新预检', true)).toBeUndefined()
    expect(findButton('保存并启动', true)?.disabled).toBe(true)

    // 修改草稿也不会用旧 version=3 继续自动发预检
    findButton('32K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(500)
    expect(inspectDeploymentEdit).toHaveBeenCalledTimes(1)

    // 点击「重新加载最新配置」拉取 version=4
    findButton('重新加载最新配置', true)!.click()
    await vi.waitFor(() => expect(getDeploymentEditConfig).toHaveBeenCalledTimes(2))
    await nextTick()

    // 重新修改后使用最新 version=4 预检
    vi.mocked(inspectDeploymentEdit).mockResolvedValueOnce(makeInspectResult())
    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    expect(inspectDeploymentEdit).toHaveBeenLastCalledWith(
      'dep-1',
      { version: 4, max_model_len: 8192 },
      expect.any(AbortSignal),
    )
    wrapper.unmount()
  })

  it('未在确认或提交中点击「取消」:中止进行中预检并关闭抽屉,不再弹窗', async () => {
    vi.useFakeTimers()
    vi.mocked(inspectDeploymentEdit).mockReturnValueOnce(new Promise(() => {}))
    const wrapper = await mountEditDrawer()

    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    expect(inspectDeploymentEdit).toHaveBeenCalledTimes(1)
    const signal = vi.mocked(inspectDeploymentEdit).mock.calls[0]![2] as AbortSignal
    expect(signal.aborted).toBe(false)

    findButton('取消', true)!.click()
    await nextTick()
    expect(signal.aborted).toBe(true)
    expect(wrapper.emitted('update:show')?.pop()).toEqual([false])
    expect(document.body.textContent).not.toContain('确认强制部署')
    wrapper.unmount()
  })
})

// ==================== 列表与详情入口联动测试 ====================

describe('DeployList 与 DeployDetailView 编辑入口与提交后流转', () => {
  it('列表行操作:stopped/failed 显示「编辑部署」且保留「启动」;stop_pending=true 与 running 隐藏「编辑部署」', async () => {
    vi.mocked(listDeployments).mockResolvedValue({
      items: [
        makeRecord({ deployment_id: 'd-stop', name: 'dep-stopped', status: 'stopped', stop_pending: false }),
        makeRecord({ deployment_id: 'd-fail', name: 'dep-failed', status: 'failed', stop_pending: false }),
        makeRecord({ deployment_id: 'd-pend', name: 'dep-pending', status: 'stopped', stop_pending: true }),
        makeRecord({ deployment_id: 'd-run', name: 'dep-running', status: 'running', stop_pending: false }),
      ],
      total: 4,
      page: 1,
      page_size: 10,
      total_pages: 1,
    })

    const wrapper = mount(DeployList, { attachTo: document.body })
    await vi.waitFor(() => expect(document.body.textContent).toContain('dep-running'))

    const rowActions = (name: string) => {
      const tr = [...document.body.querySelectorAll('tbody tr')].find((r) =>
        r.textContent?.includes(name),
      )!
      return [...tr.querySelectorAll('td:last-child button')].map((b) => (b.textContent ?? '').trim())
    }

    expect(rowActions('dep-stopped')).toContain('启动')
    expect(rowActions('dep-stopped')).toContain('编辑部署')
    expect(rowActions('dep-failed')).toContain('启动')
    expect(rowActions('dep-failed')).toContain('编辑部署')
    expect(rowActions('dep-pending')).not.toContain('编辑部署')
    expect(rowActions('dep-running')).not.toContain('编辑部署')

    wrapper.unmount()
  })

  it('缺少 platform:model_deployment:update 权限时隐藏编辑入口', async () => {
    const auth = useAuthStore()
    auth.userInfo = {
      id: 2,
      username: 'viewer',
      is_superuser: false,
      permissions: [PERM_DEPLOYMENT_READ],
    }

    const wrapper = mount(DeployDetailView, {
      props: { record: makeRecord({ status: 'failed' }) },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(getDeployment).toHaveBeenCalled())
    await nextTick()

    expect(findButton('修改配置并重试')).toBeUndefined()
    expect(findButton('编辑部署')).toBeUndefined()
    wrapper.unmount()
  })

  it('列表打开编辑抽屉并提交成功:刷新列表并进入原部署详情(乐观 creating 且清除 last_error)', async () => {
    vi.useFakeTimers()
    const failedRow = makeRecord({
      deployment_id: 'd-fail',
      name: 'dep-failed',
      status: 'failed',
      last_error: '旧失败原因',
    })
    vi.mocked(listDeployments).mockResolvedValue({
      items: [failedRow],
      total: 1,
      page: 1,
      page_size: 10,
      total_pages: 1,
    })
    vi.mocked(getDeployment).mockReturnValue(new Promise(() => {}) as never)
    vi.mocked(submitDeploymentEdit).mockResolvedValue({
      deployment_id: 'd-fail',
      status: 'creating',
    })

    const wrapper = mount(DeployList, { attachTo: document.body })
    await vi.waitFor(() => expect(document.body.textContent).toContain('dep-failed'))

    // 点击列表行「编辑部署」
    findButton('编辑部署', true)!.click()
    await vi.waitFor(() => expect(getDeploymentEditConfig).toHaveBeenCalledWith('d-fail', expect.any(AbortSignal)))
    await nextTick()

    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(findButton('保存并重试', true)?.disabled).toBe(false))

    findButton('保存并重试', true)!.click()
    await vi.waitFor(() => expect(submitDeploymentEdit).toHaveBeenCalledTimes(1))
    await vi.waitFor(() => expect(document.body.textContent).toContain('部署详情-dep-failed'))
    // 列表已刷新(首刷 + 提交后 notify 刷新)
    expect(listDeployments).toHaveBeenCalledTimes(2)
    // 进入详情后乐观展示 creating(部署中)并清除上轮 last_error
    expect(document.body.textContent).toContain('部署中')
    expect(document.body.textContent).not.toContain('旧失败原因')

    wrapper.unmount()
  })

  it('详情页 failed 显示「修改配置并重试」,提交后留在详情、乐观置 creating、清 last_error 并切 3s 轮询', async () => {
    vi.useFakeTimers()
    const failedRec = makeRecord({
      deployment_id: 'dep-1',
      status: 'failed',
      last_error: '上次启动 OOM',
    })
    vi.mocked(getDeployment).mockResolvedValue({
      deployment: failedRec,
      instances: [],
      endpoints: [],
    })

    const wrapper = mount(DeployDetailView, {
      props: { record: failedRec },
      attachTo: document.body,
    })
    await vi.advanceTimersByTimeAsync(0)
    await vi.waitFor(() => expect(document.body.textContent).toContain('上次启动 OOM'))

    const editBtn = findButton('修改配置并重试', true)!
    expect(editBtn).toBeTruthy()
    editBtn.click()
    await vi.waitFor(() => expect(getDeploymentEditConfig).toHaveBeenCalledTimes(1))
    await nextTick()

    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(findButton('保存并重试', true)?.disabled).toBe(false))

    // 提交成功后留在详情,先不返回下一轮 getDeployment,断言乐观态生效
    vi.mocked(getDeployment).mockResolvedValue({
      deployment: makeRecord({ status: 'creating', phase: 'START_HEAD', last_error: null }),
      instances: [],
      endpoints: [],
    })
    findButton('保存并重试', true)!.click()
    await vi.waitFor(() => expect(submitDeploymentEdit).toHaveBeenCalledTimes(1))
    await nextTick()
    await nextTick()

    expect(document.body.textContent).toContain('部署详情-qwen-prod')
    expect(document.body.textContent).toContain('部署中')
    expect(document.body.textContent).not.toContain('上次启动 OOM')

    // 3s 后沿用详情轮询拉取最新进度(原 failed 态为 10s)
    const callsBeforePoll = vi.mocked(getDeployment).mock.calls.length
    await vi.advanceTimersByTimeAsync(3000)
    expect(vi.mocked(getDeployment).mock.calls.length).toBeGreaterThan(callsBeforePoll)

    wrapper.unmount()
  })
})
