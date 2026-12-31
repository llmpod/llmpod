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
  EDIT_RESTART_RUNNING_TIMEOUT_MS,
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
  applyGeneratedCommandForImageChange,
  applyManualCommandInput,
  applyOptimisticCreating,
  buildKvSelectOptions,
  canEditDeploymentPermission,
  collectExcludedSuggestionFlags,
  createEditDraft,
  editActionLabel,
  editSubmitLabel,
  evaluateEditDraft,
  isDeploymentEditable,
  isNodeUnavailableError,
  isVersionConflictError,
  nextEditRowId,
  PERM_DEPLOYMENT_READ,
  PERM_DEPLOYMENT_UPDATE,
  resolveEditImage,
  restoreOriginalCommand,
  restoreOriginalImageDefaults,
  syncContextToCommand,
  syncGpuUtilToCommand,
  syncKvToCommand,
} from '@/views/deploy/deploy-list/edit-drawer/editDeployment'
import {
  buildEditArgNameSuggestions,
  buildEditArgValueSuggestions,
  parseParamSuggestions,
} from '@/views/deploy/deploy-list/shared/paramSuggestions'
import { useStore as useListStore } from '@/views/deploy/deploy-list/useStore'

const BASE_COMMAND =
  'vllm serve --model {model_path} --served-model-name {served_model_name} --host 0.0.0.0 --port {port} --tensor-parallel-size {tp} --gpu-memory-utilization 0.85 --max-model-len 16384 --dtype auto --enforce-eager --max-num-seqs 16'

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
    image: 'registry.example.invalid/llmpod/vllm:0.9.5',
    image_editable: true,
    supports_context: true,
    max_model_len: 16384,
    kv_cache_dtype: '',
    kv_options: {
      '': '默认',
      fp8_e4m3: 'FP8 E4M3',
      fp8_e5m2: 'FP8 E5M2',
    },
    kv_args: {
      '': [],
      fp8_e4m3: ['--kv-cache-dtype', 'fp8_e4m3'],
      fp8_e5m2: ['--kv-cache-dtype', 'fp8_e5m2'],
    },
    gpu_memory_utilization: 0.85,
    memory_utilization_flag: '--gpu-memory-utilization',
    managed_args: {
      '--model': '{model_path}',
      '--served-model-name': '{served_model_name}',
      '--host': '0.0.0.0',
      '--port': '{port}',
      '--tensor-parallel-size': '{tp}',
    },
    inherited_args: ['--dtype'],
    args: {
      '--dtype': 'auto',
      '--enforce-eager': null,
      '--max-num-seqs': '16',
    },
    env: {
      APP_LOG_LEVEL: 'WARN',
      OLD_SETTING: '1',
    },
    command: BASE_COMMAND,
    command_override: false,
    protected_flags: ['--model', '--port', '--tensor-parallel-size'],
    param_suggestions: [
      { name: '--model', default: '{model_path}', hint: '模型路径(受保护)' },
      { name: '--max-model-len', default: 8192, hint: '专用上下文' },
      { name: '--gpu-memory-utilization', default: 0.9, hint: '显存占比' },
      { name: '--dtype', choices: ['auto', 'half', 'bfloat16'], hint: '推理精度' },
      { name: '--enable-prefix-caching', default: null, hint: '开启前缀缓存' },
      { name: '--swap-space', default: 4, hint: 'CPU 交换空间' },
      { name: '--attention-backend', choices: ['FLASH_ATTN', 'XFORMERS'], hint: '注意力后端' },
    ],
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

describe('editDeployment 权限、入口文案与状态矩阵', () => {
  it('权限解析:超管/未下发 permissions 放行;含 permissions 时须同时具备 read 与 update', () => {
    expect(canEditDeploymentPermission(null)).toBe(true)
    expect(canEditDeploymentPermission({ is_superuser: true, permissions: [] })).toBe(true)
    expect(canEditDeploymentPermission({ is_superuser: false })).toBe(true)
    expect(
      canEditDeploymentPermission({ is_superuser: false, permissions: [PERM_DEPLOYMENT_READ] }),
    ).toBe(false)
    expect(
      canEditDeploymentPermission({ is_superuser: false, permissions: [PERM_DEPLOYMENT_UPDATE] }),
    ).toBe(false)
    expect(
      canEditDeploymentPermission({
        is_superuser: false,
        permissions: [PERM_DEPLOYMENT_READ, PERM_DEPLOYMENT_UPDATE],
      }),
    ).toBe(true)
  })

  it('可编辑性:开放 running/stopped/failed;SCALING/STOPPING 仅拦截 running 态;保留 stop_pending 拦截', () => {
    expect(isDeploymentEditable({ status: 'running', phase: 'RUNNING', stop_pending: false })).toBe(true)
    expect(isDeploymentEditable({ status: 'stopped', phase: 'STOPPED', stop_pending: false })).toBe(true)
    expect(isDeploymentEditable({ status: 'failed', phase: 'FAILED', stop_pending: false })).toBe(true)
    // 后端在停止完成后可能保留 phase=STOPPING(或历史 SCALING),已停止/失败态仍应开放编辑入口
    expect(isDeploymentEditable({ status: 'stopped', phase: 'STOPPING', stop_pending: false })).toBe(true)
    expect(isDeploymentEditable({ status: 'failed', phase: 'STOPPING', stop_pending: false })).toBe(true)
    expect(isDeploymentEditable({ status: 'stopped', phase: 'SCALING', stop_pending: false })).toBe(true)

    expect(isDeploymentEditable({ status: 'running', phase: 'SCALING', stop_pending: false })).toBe(false)
    expect(isDeploymentEditable({ status: 'running', phase: 'STOPPING', stop_pending: false })).toBe(false)
    expect(isDeploymentEditable({ status: 'running', stop_pending: true })).toBe(false)
    expect(isDeploymentEditable({ status: 'stopped', phase: 'STOPPING', stop_pending: true })).toBe(false)
    expect(isDeploymentEditable({ status: 'failed', phase: 'STOPPING', stop_pending: true })).toBe(false)
    expect(isDeploymentEditable({ status: 'creating', stop_pending: false })).toBe(false)
    expect(isDeploymentEditable({ status: 'deleting', stop_pending: false })).toBe(false)
  })

  it('入口文案与提交文案对齐操作矩阵', () => {
    expect(editActionLabel('running', 'list')).toBe('编辑部署')
    expect(editActionLabel('stopped', 'list')).toBe('编辑部署')
    expect(editActionLabel('failed', 'list')).toBe('编辑部署')
    expect(editActionLabel('running', 'detail')).toBe('编辑部署')
    expect(editActionLabel('stopped', 'detail')).toBe('编辑部署')
    expect(editActionLabel('failed', 'detail')).toBe('修改配置并重试')

    expect(editSubmitLabel('running')).toBe('保存并重启')
    expect(editSubmitLabel('stopped')).toBe('保存并启动')
    expect(editSubmitLabel('failed')).toBe('保存并重试')
    expect(EDIT_RESTART_RUNNING_TIMEOUT_MS).toBe(120_000)
  })
})

describe('editDeployment 镜像名、四类启动参数行与增量 diff', () => {
  it('首次回填区分 managed/memory_utilization/inherited/custom 行,未改动不回传默认值与只读项', () => {
    const baseline = makeEditConfig({ version: 0, max_model_len: null })
    const draft = createEditDraft(baseline, 'vllm')

    expect(draft.args.filter((r) => r.kind === 'managed').map((r) => r.name)).toContain('--model')
    expect(draft.args.find((r) => r.kind === 'memory_utilization')?.name).toBe('--gpu-memory-utilization')
    expect(draft.args.filter((r) => r.kind === 'inherited').map((r) => r.name)).toEqual(['--dtype'])
    expect(draft.args.filter((r) => r.kind === 'custom').map((r) => r.name)).toEqual([
      '--enforce-eager',
      '--max-num-seqs',
    ])

    expect(evaluateEditDraft(baseline, draft, 'vllm')).toMatchObject({
      valid: true,
      hasChanges: false,
      payload: { version: 0 },
    })

    // gpu_memory_utilization 为 null 时不另建显存占比行
    const noMemDraft = createEditDraft(makeEditConfig({ gpu_memory_utilization: null }), 'vllm')
    expect(noMemDraft.args.some((r) => r.kind === 'memory_utilization')).toBe(false)
  })

  it('镜像名:未改动不提交;修改仓库/名称/标签提交完整串;清空提交空串恢复自动选择;锁定不可提交', () => {
    const baseline = makeEditConfig({ image: 'reg.io/a/vllm:1.0', image_editable: true })
    const draft = createEditDraft(baseline, 'vllm')
    expect(evaluateEditDraft(baseline, draft, 'vllm').payload.image).toBeUndefined()

    draft.image = 'other.io/b/vllm:2.0'
    expect(evaluateEditDraft(baseline, draft, 'vllm').payload).toEqual({
      version: 3,
      image: 'other.io/b/vllm:2.0',
    })

    // 清空恢复自动选择
    draft.image = ''
    expect(evaluateEditDraft(baseline, draft, 'vllm').payload).toEqual({
      version: 3,
      image: '',
    })

    // image_editable=false 时不提交
    const lockedBase = makeEditConfig({ image: 'reg.io/a/vllm:1.0', image_editable: false })
    const lockedDraft = createEditDraft(lockedBase, 'vllm')
    lockedDraft.image = 'other.io/b/vllm:2.0'
    expect(evaluateEditDraft(lockedBase, lockedDraft, 'vllm').hasChanges).toBe(false)
  })

  it('resolveEditImage 四级回填优先级及多硬件变体不盲选首个候选', () => {
    const entries = [
      {
        id: 'vllm-single',
        engine: 'vllm',
        arch: 'nvidia',
        gpu_model: ['*'],
        driver: '>=550',
        engine_version: '0.9.5',
        image: 'reg.example.invalid/vllm:0.9.5',
        default: true,
        notes: '',
      },
      {
        id: 'vllm-nv',
        engine: 'vllm',
        arch: 'nvidia',
        gpu_model: ['*'],
        driver: '>=550',
        engine_version: '0.10.0',
        image: 'reg.example.invalid/vllm-cuda:0.10.0',
        default: true,
        notes: '',
      },
      {
        id: 'vllm-cann',
        engine: 'vllm',
        arch: 'cann',
        gpu_model: ['*910B*'],
        driver: null,
        engine_version: '0.10.0',
        image: 'reg.example.invalid/vllm-ascend:0.10.0',
        default: false,
        notes: '',
      },
      {
        id: 'vllm-nv-old',
        engine: 'vllm',
        arch: 'nvidia',
        gpu_model: ['*A100*'],
        driver: '>=530,<570',
        engine_version: '0.11.0',
        image: 'reg.example.invalid/vllm-cuda121:0.11.0',
        default: false,
        notes: '',
      },
      {
        id: 'vllm-nv-new',
        engine: 'vllm',
        arch: 'nvidia',
        gpu_model: ['*H100*'],
        driver: '>=570',
        engine_version: '0.11.0',
        image: 'reg.example.invalid/vllm-cuda128:0.11.0',
        default: true,
        notes: '',
      },
    ]

    // 优先级 1: 编辑接口返回的完整镜像名最优先
    expect(
      resolveEditImage({
        config: { image: 'reg/from-edit:1', engine: 'vllm' },
        record: makeRecord({ spec: { image: 'reg/from-spec:3', image_tag: '0.9.5' } as never }),
        instances: [{ spec: { resolved_image: 'reg/from-inst:2' } }],
        imageEntries: entries,
      }),
    ).toBe('reg/from-edit:1')

    // 优先级 2: 实例 spec.resolved_image 优先于部署 spec.image
    expect(
      resolveEditImage({
        config: { image: null, engine: 'vllm' },
        record: makeRecord({ spec: { image: 'reg/from-spec:3', image_tag: '0.9.5' } as never }),
        instances: [{ spec: { resolved_image: 'reg/from-inst:2' } }],
        imageEntries: entries,
      }),
    ).toBe('reg/from-inst:2')

    // 异构多实例 resolved_image 不一致时不强取第一个实例,回落到后续优先级
    expect(
      resolveEditImage({
        config: { image: null, engine: 'vllm' },
        record: makeRecord({ spec: { image: 'reg/from-spec:3', image_tag: '0.9.5' } as never }),
        instances: [
          { spec: { resolved_image: 'reg/vllm-cuda:1' } },
          { spec: { resolved_image: 'reg/vllm-ascend:1' } },
        ],
        imageEntries: entries,
      }),
    ).toBe('reg/from-spec:3')

    // 优先级 3: 部署配置 spec.image 优先于目录 image_tag 反查
    expect(
      resolveEditImage({
        config: { image: '', engine: 'vllm' },
        record: makeRecord({ spec: { image: 'reg/from-spec:3', image_tag: '0.9.5' } as never }),
        instances: [],
        imageEntries: entries,
      }),
    ).toBe('reg/from-spec:3')

    // 优先级 4(单变体): 按 spec.image_tag 唯一匹配引擎镜像目录
    expect(
      resolveEditImage({
        config: { image: null, engine: 'vllm' },
        record: makeRecord({ spec: { image: null, image_tag: '0.9.5' } as never }),
        instances: [],
        imageEntries: entries,
      }),
    ).toBe('reg.example.invalid/vllm:0.9.5')

    // 优先级 4(多硬件变体且无单一架构上下文): 避免盲选第一个候选,返回 null
    expect(
      resolveEditImage({
        config: { image: null, engine: 'vllm' },
        record: makeRecord({ spec: { image: null, image_tag: '0.10.0' } as never }),
        instances: [],
        imageEntries: entries,
      }),
    ).toBeNull()

    // 多硬件变体存在明确单一架构(replicas.engines[].gpu_arch)且该架构下镜像唯一 → 可精确消歧
    expect(
      resolveEditImage({
        config: { image: null, engine: 'vllm' },
        record: makeRecord({ spec: { image: null, image_tag: '0.10.0' } as never }),
        instances: [],
        replicas: [{ engines: [{ gpu_arch: 'cann' } as never] }],
        imageEntries: entries,
      }),
    ).toBe('reg.example.invalid/vllm-ascend:0.10.0')

    // 同架构下仍有多个不同镜像变体(如不同 GPU 型号/驱动) → 依然不盲选第一个,返回 null
    expect(
      resolveEditImage({
        config: { image: null, engine: 'vllm' },
        record: makeRecord({ spec: { image: null, image_tag: '0.11.0' } as never }),
        instances: [],
        replicas: [{ engines: [{ gpu_arch: 'nvidia' } as never] }],
        imageEntries: entries,
      }),
    ).toBeNull()
  })

  it('例一:只调整显存占比并增加无值开关,仅输出增量字段且不回传默认值/只读项/command', () => {
    const baseline = makeEditConfig({
      version: 3,
      gpu_memory_utilization: 0.85,
      inherited_args: ['--dtype'],
      args: { '--dtype': 'auto' },
    })
    const draft = createEditDraft(baseline, 'vllm')
    draft.gpu_memory_utilization = 0.8
    draft.args.push({
      id: nextEditRowId(),
      kind: 'custom',
      name: '--enforce-eager',
      value: '',
    })

    const res = evaluateEditDraft(baseline, draft, 'vllm')
    expect(res.valid).toBe(true)
    expect(res.hasChanges).toBe(true)
    expect(res.payload).toEqual({
      version: 3,
      gpu_memory_utilization: 0.8,
      set_args: { '--enforce-eager': null },
    })
    expect(res.payload).not.toHaveProperty('command')
  })

  it('引擎默认行 inherited_args(string[]):遍历 args 取值并按数组标识默认项,不产生伪下标行或重复校验错误', () => {
    // 复现真实后端响应契约:inherited_args 为默认参数名数组,实际值在 args 中
    const realConfig = makeEditConfig({
      version: 3,
      managed_args: {
        '--model': '{model_path}',
        '--served-model-name': '{served_model_name}',
        '--host': '0.0.0.0',
        '--port': '{port}',
        '--tensor-parallel-size': '{tp}',
      },
      gpu_memory_utilization: 0.85,
      memory_utilization_flag: '--gpu-memory-utilization',
      inherited_args: ['--hf-overrides', '--max-num-seqs', '--compilation-config'],
      args: {
        '--hf-overrides': '{"architectures": ["Qwen2ForCausalLM"]}',
        '--max-num-seqs': '64',
        '--compilation-config': '{"cudagraph_mode": "FULL_DECODE_ONLY"}',
        '--enforce-eager': null,
        '--dtype': 'auto',
      },
      command:
        `vllm serve --model {model_path} --served-model-name {served_model_name} --host 0.0.0.0 --port {port} --tensor-parallel-size {tp} --gpu-memory-utilization 0.85 --hf-overrides '{"architectures": ["Qwen2ForCausalLM"]}' --max-num-seqs 64 --compilation-config '{"cudagraph_mode": "FULL_DECODE_ONLY"}' --enforce-eager --dtype auto`,
    })

    const draft = createEditDraft(realConfig, 'vllm')
    // 5 managed + 1 memory_utilization + 3 inherited + 2 custom = 11 项(绝无数组下标 0/1/2 伪行)
    expect(draft.args).toHaveLength(11)
    expect(draft.args.some((r) => /^\d+$/.test(r.name))).toBe(false)
    expect(draft.args.filter((r) => r.kind === 'inherited').map((r) => [r.name, r.value])).toEqual([
      ['--hf-overrides', '{"architectures": ["Qwen2ForCausalLM"]}'],
      ['--max-num-seqs', '64'],
      ['--compilation-config', '{"cudagraph_mode": "FULL_DECODE_ONLY"}'],
    ])
    expect(draft.args.filter((r) => r.kind === 'custom').map((r) => r.name)).toEqual([
      '--enforce-eager',
      '--dtype',
    ])

    // 初始 0 校验错误且未改动
    const initEval = evaluateEditDraft(realConfig, draft, 'vllm')
    expect(initEval.valid).toBe(true)
    expect(initEval.errors).toEqual([])
    expect(initEval.hasChanges).toBe(false)

    // 单独修改引擎默认参数 --max-num-seqs → 校验通过,仅提交该参数
    const maxSeqsRow = draft.args.find((r) => r.kind === 'inherited' && r.name === '--max-num-seqs')!
    maxSeqsRow.value = '32'
    maxSeqsRow.userOverridden = true
    const changedEval = evaluateEditDraft(realConfig, draft, 'vllm')
    expect(changedEval.valid).toBe(true)
    expect(changedEval.payload).toEqual({
      version: 3,
      set_args: { '--max-num-seqs': '32' },
    })

    // 改回原值 64 → 无改动不回传
    maxSeqsRow.value = '64'
    maxSeqsRow.userOverridden = false
    expect(evaluateEditDraft(realConfig, draft, 'vllm').hasChanges).toBe(false)

    // 手改完整启动命令后反向解析仍正确识别 inherited_args 中的三项为引擎默认行
    applyManualCommandInput(
      draft,
      realConfig,
      'vllm',
      `vllm serve --model {model_path} --served-model-name {served_model_name} --host 0.0.0.0 --port {port} --tensor-parallel-size {tp} --gpu-memory-utilization 0.85 --hf-overrides '{"architectures": ["Qwen2ForCausalLM"]}' --max-num-seqs 128 --compilation-config '{"cudagraph_mode": "FULL_DECODE_ONLY"}' --enforce-eager`,
    )
    expect(draft.args.filter((r) => r.kind === 'inherited').map((r) => [r.name, r.value])).toEqual([
      ['--hf-overrides', '{"architectures": ["Qwen2ForCausalLM"]}'],
      ['--max-num-seqs', '128'],
      ['--compilation-config', '{"cudagraph_mode": "FULL_DECODE_ONLY"}'],
    ])
    expect(evaluateEditDraft(realConfig, draft, 'vllm').valid).toBe(true)

    // 新增 custom 行手输与 inherited 重名的 --max_num_seqs(_/- 等价) → 报错但仍为 custom 行(可修改/可删除)
    const baseline = makeEditConfig()
    const dupDraft = createEditDraft(baseline, 'vllm')
    const dupRow = { id: nextEditRowId(), kind: 'custom' as const, name: '--dtype', value: 'bfloat16' }
    dupDraft.args.push(dupRow)
    const dupEval = evaluateEditDraft(baseline, dupDraft, 'vllm')
    expect(dupEval.valid).toBe(false)
    expect(dupEval.argRowErrors[dupRow.id]).toContain('重复')
    expect(dupRow.kind).toBe('custom')
  })

  it('KV 精度保留不在 kv_options 中的历史值,未改动不提交;环境变量空串保留、删除提交 null', () => {
    const baseline = makeEditConfig({
      kv_cache_dtype: 'legacy_fp8',
      kv_options: { fp8_e4m3: 'FP8 E4M3' },
      env: { A: '1', B: '2' },
    })
    expect(buildKvSelectOptions(baseline)[0]).toMatchObject({ value: 'legacy_fp8', legacy: true })

    const draft = createEditDraft(baseline, 'vllm')
    draft.env[0]!.value = ''
    draft.env.splice(1, 1) // 删除 B
    const res = evaluateEditDraft(baseline, draft, 'vllm')
    expect(res.valid).toBe(true)
    expect(res.payload).toEqual({
      version: 3,
      env: { A: '', B: null },
    })
  })
})

describe('参数补全:候选生成、过滤、按名或值匹配与值框可选值', () => {
  it('排除 protected_flags、平台管理项、专用字段和其他行已有参数(统一 _ 与 -),按名或值包含匹配', () => {
    const baseline = makeEditConfig()
    const draft = createEditDraft(baseline, 'vllm')
    const newRow = { id: nextEditRowId(), kind: 'custom' as const, name: '', value: '' }
    draft.args.push(newRow)

    const parsed = parseParamSuggestions(baseline.param_suggestions)
    const excluded = collectExcludedSuggestionFlags(baseline, draft, newRow.id, 'vllm')

    // 聚焦(空输入):排除了 --model(protected)、--max-model-len(专用)、--gpu-memory-utilization(专用)、--dtype(inherited 已有)
    const allOpts = buildEditArgNameSuggestions(parsed, '', excluded)
    expect(allOpts.map((o) => o.label)).toEqual([
      '--enable-prefix-caching',
      '--swap-space 4',
      '--attention-backend FLASH_ATTN',
      '--attention-backend XFORMERS',
    ])
    // choices 逐值展开且携带分栏写入字段
    expect(allOpts[2]).toMatchObject({
      flagName: '--attention-backend',
      argValue: 'FLASH_ATTN',
    })
    expect(allOpts[0]).toMatchObject({
      flagName: '--enable-prefix-caching',
      argValue: '',
    })

    // 按值不区分大小写包含匹配
    const byVal = buildEditArgNameSuggestions(parsed, 'xformers', excluded)
    expect(byVal.map((o) => o.label)).toEqual(['--attention-backend XFORMERS'])

    // 值框可选值(保留手输;当前值等于某选项时仍返回全量便于切换)
    expect(buildEditArgValueSuggestions(parsed, '--attention_backend', '').map((o) => o.value)).toEqual([
      'FLASH_ATTN',
      'XFORMERS',
    ])
    expect(
      buildEditArgValueSuggestions(parsed, '--attention-backend', 'FLASH_ATTN').map((o) => o.value),
    ).toEqual(['FLASH_ATTN', 'XFORMERS'])
    expect(
      buildEditArgValueSuggestions(parsed, '--attention-backend', 'xfo').map((o) => o.value),
    ).toEqual(['XFORMERS'])
  })
})

describe('启动参数与完整启动命令双向联动与换镜像默认项更新', () => {
  it('自动模式改参数即时更新命令预览并保留引号,但不固化模板(提交仍为增量模式)', () => {
    const cmdWithJson = `${BASE_COMMAND} --compilation-config '{"cudagraph_mode": "FULL"}'`
    const baseline = makeEditConfig({ command: cmdWithJson })
    const draft = createEditDraft(baseline, 'vllm')

    draft.max_model_len = 32768
    syncContextToCommand(draft, baseline, 'vllm')
    draft.gpu_memory_utilization = 0.8
    syncGpuUtilToCommand(draft, baseline, 'vllm')
    draft.kv_cache_dtype = 'fp8_e4m3'
    syncKvToCommand(draft, baseline, 'vllm')

    expect(draft.commandMode).toBe('auto')
    expect(draft.command).toContain('--max-model-len 32768')
    expect(draft.command).toContain('--gpu-memory-utilization 0.8')
    expect(draft.command).toContain('--kv-cache-dtype fp8_e4m3')
    expect(draft.command).toContain(`--compilation-config '{"cudagraph_mode": "FULL"}'`)

    // 仅修改参数不固化模板:提交增量字段而非 command
    const evalRes = evaluateEditDraft(baseline, draft, 'vllm')
    expect(evalRes.payload.command).toBeUndefined()
    expect(evalRes.payload).toMatchObject({
      version: 3,
      max_model_len: 32768,
      gpu_memory_utilization: 0.8,
      kv_cache_dtype: 'fp8_e4m3',
    })
  })

  it('手改标准命令反向识别 --k v、--k=v、无值开关与 JSON,重复参数只展示末值并保留原文,提交仅传 command', () => {
    const baseline = makeEditConfig()
    const draft = createEditDraft(baseline, 'vllm')

    const manualCmd = `vllm serve --model {model_path} --served-model-name {served_model_name} --host 0.0.0.0 --port {port} --tensor-parallel-size 4 --gpu_memory_utilization=0.75 --max-model-len 8192 --kv-cache-dtype fp8_e4m3 --dtype half --dtype bfloat16 --enable-chunked-prefill --compilation-config '{"a": 1}'`
    applyManualCommandInput(draft, baseline, 'vllm', manualCmd)

    expect(draft.commandMode).toBe('manual')
    // 原文保持不变(包括重复 --dtype),绝不靠表单重建原始命令
    expect(draft.command).toBe(manualCmd)
    // 反向回填显存占比、上下文、KV、只读项、默认行(末值 bfloat16)、无值开关与 JSON
    expect(draft.gpu_memory_utilization).toBe(0.75)
    expect(draft.max_model_len).toBe(8192)
    expect(draft.kv_cache_dtype).toBe('fp8_e4m3')
    expect(draft.args.find((r) => r.kind === 'managed' && r.name === '--tensor-parallel-size')?.value).toBe('4')
    expect(draft.args.find((r) => r.kind === 'inherited' && r.name === '--dtype')?.value).toBe('bfloat16')
    expect(draft.args.find((r) => r.kind === 'custom' && r.name === '--enable-chunked-prefill')?.value).toBe('')
    expect(draft.args.find((r) => r.kind === 'custom' && r.name === '--compilation-config')?.value).toBe('{"a": 1}')

    // 手改命令同时改镜像和环境变量:最终只提交 command + image + env,与增量参数字段互斥
    draft.image = 'registry.example.invalid/llmpod/vllm:1.0.0'
    draft.env[0]!.value = 'DEBUG'
    const evalRes = evaluateEditDraft(baseline, draft, 'vllm')
    expect(evalRes.valid).toBe(true)
    expect(evalRes.payload).toEqual({
      version: 3,
      image: 'registry.example.invalid/llmpod/vllm:1.0.0',
      command: manualCmd,
      env: { APP_LOG_LEVEL: 'DEBUG' },
    })
    expect(evalRes.payload).not.toHaveProperty('set_args')
    expect(evalRes.payload).not.toHaveProperty('remove_args')
    expect(evalRes.payload).not.toHaveProperty('gpu_memory_utilization')
    expect(evalRes.payload).not.toHaveProperty('max_model_len')
    expect(evalRes.payload).not.toHaveProperty('kv_cache_dtype')
  })

  it('手改完整命令后再通过表单逐行调整:写回同一条命令且最终只提交 command', () => {
    const baseline = makeEditConfig()
    const draft = createEditDraft(baseline, 'vllm')

    const manualCmd =
      'vllm serve --model {model_path} --port {port} --gpu-memory-utilization 0.85 --max-model-len 16384 --dtype half'
    applyManualCommandInput(draft, baseline, 'vllm', manualCmd)
    expect(draft.commandMode).toBe('manual')

    // 后续在表单中调整显存占比与上下文:即时写回同一条命令,且 commandMode 维持 manual
    draft.gpu_memory_utilization = 0.8
    syncGpuUtilToCommand(draft, baseline, 'vllm')
    draft.max_model_len = 8192
    syncContextToCommand(draft, baseline, 'vllm')

    expect(draft.commandMode).toBe('manual')
    expect(draft.command).toContain('--gpu-memory-utilization 0.8')
    expect(draft.command).toContain('--max-model-len 8192')
    expect(draft.command).toContain('--dtype half')

    const res = evaluateEditDraft(baseline, draft, 'vllm')
    expect(res.valid).toBe(true)
    expect(res.payload).toEqual({
      version: 3,
      command: draft.command,
    })
    expect(res.payload).not.toHaveProperty('gpu_memory_utilization')
    expect(res.payload).not.toHaveProperty('max_model_len')
  })

  it('自定义入口、Shell、引号不配对停用逐行映射并保留原文;缺 {port} 或多机 vLLM 缺 {headless} 拦截', () => {
    const baseline = makeEditConfig()
    const draft = createEditDraft(baseline, 'vllm')

    // 自定义入口
    applyManualCommandInput(draft, baseline, 'vllm', 'python3 -m custom.server --port {port}')
    expect(evaluateEditDraft(baseline, draft, 'vllm', 1).commandLockReason).toContain('自定义入口')
    expect(evaluateEditDraft(baseline, draft, 'vllm', 1).valid).toBe(true)

    // Shell 语法
    applyManualCommandInput(draft, baseline, 'vllm', 'source env.sh && vllm serve --port {port}')
    expect(evaluateEditDraft(baseline, draft, 'vllm', 1).commandLockReason).toContain('Shell')
    expect(evaluateEditDraft(baseline, draft, 'vllm', 1).valid).toBe(true)

    // 引号不配对 → 停用映射且阻止提交
    applyManualCommandInput(draft, baseline, 'vllm', 'vllm serve --port {port} --name "unclosed')
    const quoteEval = evaluateEditDraft(baseline, draft, 'vllm', 1)
    expect(quoteEval.commandLockReason).toContain('引号不配对')
    expect(quoteEval.valid).toBe(false)

    // 缺少 {port} / 多机缺少 {headless}
    applyManualCommandInput(draft, baseline, 'vllm', 'vllm serve --model {model_path}')
    expect(evaluateEditDraft(baseline, draft, 'vllm', 1).fieldErrors.command).toContain('{port}')

    applyManualCommandInput(draft, baseline, 'vllm', 'vllm serve --model {model_path} --port {port}')
    expect(evaluateEditDraft(baseline, draft, 'vllm', 2).fieldErrors.command).toContain('{headless}')
  })

  it('换镜像后预检 generated_command 仅更新自动模式下未改动默认项,保留用户覆盖,切回原镜像恢复原默认值', () => {
    const baseline = makeEditConfig({
      image: 'reg/vllm:0.8',
      inherited_args: ['--dtype', '--trust-remote-code'],
      args: {
        '--dtype': 'auto',
        '--trust-remote-code': null,
        '--max-num-seqs': '16',
      },
      command:
        'vllm serve --model {model_path} --port {port} --gpu-memory-utilization 0.85 --max-model-len 16384 --dtype auto --trust-remote-code --max-num-seqs 16',
    })
    const draft = createEditDraft(baseline, 'vllm')
    // 用户覆盖 --dtype 为 half
    const dtypeRow = draft.args.find((r) => r.kind === 'inherited' && r.name === '--dtype')!
    dtypeRow.value = 'half'
    dtypeRow.userOverridden = true
    draft.image = 'reg/vllm:0.9'

    // 新镜像 generated_command 把 --dtype 默认改成 bfloat16、移除了 --trust-remote-code、新增默认 --attention-backend FLASH_ATTN
    applyGeneratedCommandForImageChange(
      draft,
      baseline,
      'vllm',
      'vllm serve --model {model_path} --port {port} --gpu-memory-utilization 0.85 --max-model-len 16384 --dtype bfloat16 --attention-backend FLASH_ATTN',
    )

    // 保留用户覆盖值 --dtype=half;未改动的 --trust-remote-code 被移除;新镜像默认 --attention-backend 加入;用户 custom 参数保留
    expect(draft.args.find((r) => r.name === '--dtype')?.value).toBe('half')
    expect(draft.args.some((r) => r.name === '--trust-remote-code')).toBe(false)
    expect(draft.args.find((r) => r.kind === 'inherited' && r.name === '--attention-backend')?.value).toBe('FLASH_ATTN')
    expect(draft.args.find((r) => r.kind === 'custom' && r.name === '--max-num-seqs')?.value).toBe('16')
    expect(draft.command).toContain('--dtype half')
    expect(draft.command).toContain('--attention-backend FLASH_ATTN')

    // 未改动的新镜像默认项不会混入 set_args
    const evalAfterSwitch = evaluateEditDraft(baseline, draft, 'vllm')
    expect(evalAfterSwitch.payload).toEqual({
      version: 3,
      image: 'reg/vllm:0.9',
      set_args: { '--dtype': 'half' },
    })

    // 切回原镜像:恢复原镜像默认 --trust-remote-code,移除新镜像默认 --attention-backend,仍保留用户覆盖的 --dtype=half
    draft.image = 'reg/vllm:0.8'
    restoreOriginalImageDefaults(draft, baseline, 'vllm')
    expect(draft.args.some((r) => r.name === '--trust-remote-code')).toBe(true)
    expect(draft.args.some((r) => r.name === '--attention-backend')).toBe(false)
    expect(draft.args.find((r) => r.name === '--dtype')?.value).toBe('half')
  })

  it('恢复原命令与清空自定义命令区分:command_override=true 清空提交 command: "",恢复原命令回到未改态', () => {
    const baseline = makeEditConfig({
      command_override: true,
      command: 'vllm serve --model {model_path} --port {port} --dtype half',
    })
    const draft = createEditDraft(baseline, 'vllm')

    // 清空自定义命令
    applyManualCommandInput(draft, baseline, 'vllm', '')
    expect(draft.commandMode).toBe('cleared')
    expect(evaluateEditDraft(baseline, draft, 'vllm').payload).toEqual({
      version: 3,
      command: '',
    })

    // 点击恢复原命令:恢复到 baseline.command 且不提交 command: ""
    restoreOriginalCommand(draft, baseline, 'vllm')
    expect(draft.command).toBe(baseline.command)
    expect(evaluateEditDraft(baseline, draft, 'vllm').hasChanges).toBe(false)
  })

  it('错误识别:区分原节点不可用、版本冲突与普通失败', () => {
    expect(
      isNodeUnavailableError(
        new HttpError({ type: 'http', status: 409, message: '原节点已离线或不在当前集群，无法原地编辑' }),
      ),
    ).toBe(true)
    expect(
      isVersionConflictError(
        new HttpError({ type: 'http', status: 409, message: '原节点已离线或不在当前集群，无法原地编辑' }),
      ),
    ).toBe(false)
    expect(
      isVersionConflictError(
        new HttpError({ type: 'http', status: 409, code: 'VERSION_CONFLICT', message: 'conflict' }),
      ),
    ).toBe(true)

    const failed = makeRecord({ status: 'failed', last_error: 'OOM', stop_pending: true })
    expect(applyOptimisticCreating(failed, { deployment_id: 'dep-1', status: 'creating' })).toMatchObject({
      status: 'creating',
      last_error: null,
      stop_pending: false,
    })
  })
})

// ==================== 编辑抽屉交互状态机测试 ====================

describe('DeployEditDrawer 界面结构、后台校验、运行中重启与提交流程', () => {
  async function mountEditDrawer(record: ModelDeploymentOut = makeRecord()) {
    const wrapper = mount(DeployEditDrawer, {
      props: { show: true, record },
      attachTo: document.body,
    })
    await vi.waitFor(() =>
      expect(getDeploymentEditConfig).toHaveBeenCalledWith(record.deployment_id, expect.any(AbortSignal)),
    )
    await nextTick()
    return wrapper
  }

  it('彻底移除「资源与配置预检」区块;环境变量明文直接显示无眼睛图标;无可用上下文/KV时隐藏不加解释段落', async () => {
    vi.mocked(getDeploymentEditConfig).mockResolvedValueOnce(
      makeEditConfig({
        supports_context: false,
        kv_options: {},
      }),
    )
    const wrapper = await mountEditDrawer(
      makeRecord({ status: 'failed', last_error: 'CUDA out of memory' }),
    )
    const text = document.body.textContent ?? ''
    expect(text).toContain('qwen-prod')
    expect(text).toContain('CUDA out of memory')
    expect(text).toContain('镜像名')
    expect(text).toContain('完整启动命令')
    expect(text).toContain('恢复原命令')

    // 彻底移除独立预检区
    expect(text).not.toContain('资源与配置预检')
    expect(text).not.toContain('当前未做修改')
    // 无可用上下文/KV时不加解释段落
    expect(text).not.toContain('不支持修改最大上下文')
    // 不展示常驻显存占比原值说明
    expect(text).not.toContain('原值：0.85')
    // 环境变量明文显示,无 password 输入框与眼睛图标
    expect(document.body.querySelectorAll('input[type="password"]').length).toBe(0)
    expect(document.body.querySelector('button[aria-label="查看环境变量值"]')).toBeNull()

    // 首次回填不发起预检且主按钮禁用
    expect(inspectDeploymentEdit).not.toHaveBeenCalled()
    expect(findButton('保存并重试', true)?.disabled).toBe(true)
    wrapper.unmount()
  })

  it('运行中部署:明示推理中断,点击「保存并重启」确认后带 restart_running=true 提交', async () => {
    vi.useFakeTimers()
    const runningRec = makeRecord({ status: 'running', phase: 'RUNNING' })
    vi.mocked(getDeploymentEditConfig).mockResolvedValueOnce(
      makeEditConfig({ status: 'running', phase: 'RUNNING' }),
    )
    const wrapper = await mountEditDrawer(runningRec)

    expect(document.body.textContent).toContain('推理服务会中断')

    // 改上下文触发 350ms 后台预检(预检不带 restart_running)
    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(inspectDeploymentEdit).toHaveBeenCalledTimes(1))
    expect(inspectDeploymentEdit).toHaveBeenLastCalledWith(
      'dep-1',
      { version: 3, max_model_len: 8192 },
      expect.any(AbortSignal),
    )
    expect(vi.mocked(inspectDeploymentEdit).mock.calls[0]![1]).not.toHaveProperty('restart_running')

    // 点击「保存并重启」打开确认弹窗(明示推理中断),尚未发提交
    findButton('保存并重启', true)!.click()
    await nextTick()
    expect(document.body.textContent).toContain('确认保存并重启')
    expect(submitDeploymentEdit).not.toHaveBeenCalled()

    // 点击弹窗内「保存并重启」提交 restart_running: true, force: false
    const buttons = [...document.body.querySelectorAll('button')].filter(
      (b) => (b.textContent ?? '').trim() === '保存并重启',
    )
    buttons[buttons.length - 1]!.click()

    await vi.waitFor(() =>
      expect(submitDeploymentEdit).toHaveBeenCalledWith('dep-1', {
        version: 3,
        max_model_len: 8192,
        restart_running: true,
        force: false,
      }),
    )
    expect(wrapper.emitted('submitted')).toHaveLength(1)
    wrapper.unmount()
  })

  it('运行中提交报错:保留草稿、核对最新状态、刷新列表且绝不自动重发重启请求', async () => {
    vi.useFakeTimers()
    const runningRec = makeRecord({ status: 'running', phase: 'RUNNING' })
    vi.mocked(getDeploymentEditConfig).mockResolvedValueOnce(
      makeEditConfig({ status: 'running', phase: 'RUNNING' }),
    )
    vi.mocked(submitDeploymentEdit).mockRejectedValueOnce(
      new HttpError({ type: 'timeout', message: '请求超时' }),
    )
    vi.mocked(getDeployment).mockResolvedValueOnce({
      deployment: makeRecord({ status: 'creating', phase: 'START_HEAD', version: 4 }),
      instances: [],
      endpoints: [],
    })

    const listener = vi.fn()
    const unsubscribe = useListStore().subscribe(listener)
    const wrapper = await mountEditDrawer(runningRec)

    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(findButton('保存并重启', true)?.disabled).toBe(false))

    findButton('保存并重启', true)!.click()
    await nextTick()
    const buttons = [...document.body.querySelectorAll('button')].filter(
      (b) => (b.textContent ?? '').trim() === '保存并重启',
    )
    buttons[buttons.length - 1]!.click()

    await vi.waitFor(() => expect(message.error).toHaveBeenCalledWith('请求超时'))
    // 核对最新状态并通知列表/详情刷新
    await vi.waitFor(() => expect(getDeployment).toHaveBeenCalledWith('dep-1'))
    expect(listener).toHaveBeenCalledTimes(1)
    // 绝不自动重发 POST /edit
    expect(submitDeploymentEdit).toHaveBeenCalledTimes(1)
    // 最新状态已变 creating(不可编辑)→ 顶部显示不可编辑提示,不关闭抽屉
    await nextTick()
    expect(document.body.textContent).toContain('当前部署状态不可编辑')
    expect(wrapper.emitted('update:show')).toBeUndefined()

    unsubscribe()
    wrapper.unmount()
  })

  it('原节点已离线:后台校验失败后保留草稿、禁止提交、简短提示原节点不可用且不在抽屉底部常驻错误原文', async () => {
    vi.useFakeTimers()
    vi.mocked(inspectDeploymentEdit).mockRejectedValueOnce(
      new HttpError({
        type: 'http',
        status: 409,
        message: '原节点已离线或不在当前集群，无法原地编辑',
      }),
    )

    const wrapper = await mountEditDrawer(makeRecord({ status: 'stopped' }))
    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)

    await vi.waitFor(() =>
      expect(message.error).toHaveBeenCalledWith('原节点不可用，无法原地编辑'),
    )
    expect(findButton('保存并启动', true)?.disabled).toBe(true)
    // 不把错误原文常驻在抽屉底部
    expect(document.body.textContent).not.toContain('原节点已离线或不在当前集群，无法原地编辑')
    expect(document.body.textContent).not.toContain('资源与配置预检')
    wrapper.unmount()
  })

  it('350ms 防抖与过期预检丢弃:16K→32K(慢且带警告)→8K(通过),丢弃旧警告直接提交 force=false', async () => {
    vi.useFakeTimers()
    let resolve32k!: (value: DeploymentEditInspectOut) => void
    let resolve8k!: (value: DeploymentEditInspectOut) => void
    vi.mocked(inspectDeploymentEdit)
      .mockImplementationOnce(() => new Promise((resolve) => { resolve32k = resolve }))
      .mockImplementationOnce(() => new Promise((resolve) => { resolve8k = resolve }))

    const wrapper = await mountEditDrawer(makeRecord({ status: 'stopped' }))

    findButton('32K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(349)
    expect(inspectDeploymentEdit).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(inspectDeploymentEdit).toHaveBeenCalledTimes(1)

    const firstSignal = vi.mocked(inspectDeploymentEdit).mock.calls[0]![2] as AbortSignal
    findButton('8K', true)!.click()
    await nextTick()
    expect(firstSignal.aborted).toBe(true)

    await vi.advanceTimersByTimeAsync(350)
    expect(inspectDeploymentEdit).toHaveBeenCalledTimes(2)

    resolve8k(makeInspectResult({ warnings: [] }))
    await nextTick()
    await nextTick()
    resolve32k(makeInspectResult({ warnings: ['32K 显存严重不足'] }))
    await nextTick()
    await nextTick()

    const saveBtn = findButton('保存并启动', true)!
    expect(saveBtn.disabled).toBe(false)
    saveBtn.click()
    await vi.waitFor(() =>
      expect(submitDeploymentEdit).toHaveBeenCalledWith('dep-1', {
        version: 3,
        max_model_len: 8192,
        force: false,
      }),
    )
    expect(document.body.textContent).not.toContain('确认强制部署')
    wrapper.unmount()
  })

  it('预检返回可强制警告:点击「保存并重试」弹出确认窗展示警告,确认后提交 force=true', async () => {
    vi.useFakeTimers()
    vi.mocked(inspectDeploymentEdit).mockResolvedValue(
      makeInspectResult({ warnings: ['超出模型默认上下文上限'] }),
    )
    const wrapper = await mountEditDrawer(makeRecord({ status: 'failed' }))

    findButton('64K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(findButton('保存并重试', true)?.disabled).toBe(false))

    // 不自动弹窗且抽屉内无预检区
    expect(document.body.textContent).not.toContain('确认强制部署')
    expect(document.body.textContent).not.toContain('资源与配置预检')

    findButton('保存并重试', true)!.click()
    await nextTick()
    expect(document.body.textContent).toContain('确认强制部署')
    expect(document.body.textContent).toContain('超出模型默认上下文上限')
    expect(submitDeploymentEdit).not.toHaveBeenCalled()

    // 「返回修改」保留草稿与预检态
    findButton('返回修改', true)!.click()
    await nextTick()
    expect(submitDeploymentEdit).not.toHaveBeenCalled()

    // 再次点击并确认「强制部署」
    findButton('保存并重试', true)!.click()
    await nextTick()
    findButton('强制部署', true)!.click()

    await vi.waitFor(() =>
      expect(submitDeploymentEdit).toHaveBeenCalledWith('dep-1', {
        version: 3,
        max_model_len: 65536,
        force: true,
      }),
    )
    wrapper.unmount()
  })

  it('版本冲突:禁用旧版本预检与提交,顶部展示重新加载入口拉取新版本', async () => {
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
    await vi.waitFor(() => expect(document.body.textContent).toContain('重新加载最新配置'))

    expect(findButton('保存并启动', true)?.disabled).toBe(true)

    findButton('重新加载最新配置', true)!.click()
    await vi.waitFor(() => expect(getDeploymentEditConfig).toHaveBeenCalledTimes(2))
    await nextTick()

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

  it('点击「取消」中止在途预检并关闭抽屉', async () => {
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
    wrapper.unmount()
  })

  it('抽屉内换镜像后采纳预检 generated_command 更新未改动默认项且不重复发预检,切回原镜像恢复原默认值', async () => {
    vi.useFakeTimers()
    vi.mocked(getDeploymentEditConfig).mockResolvedValueOnce(
      makeEditConfig({
        image: 'reg/vllm:0.8',
        inherited_args: ['--dtype', '--trust-remote-code'],
        args: {
          '--dtype': 'auto',
          '--trust-remote-code': null,
          '--max-num-seqs': '16',
        },
        command:
          'vllm serve --model {model_path} --port {port} --gpu-memory-utilization 0.85 --max-model-len 16384 --dtype auto --trust-remote-code --max-num-seqs 16',
      }),
    )
    vi.mocked(inspectDeploymentEdit).mockResolvedValueOnce(
      makeInspectResult({
        generated_command:
          'vllm serve --model {model_path} --port {port} --gpu-memory-utilization 0.85 --max-model-len 16384 --dtype bfloat16 --attention-backend FLASH_ATTN',
      }),
    )

    const wrapper = await mountEditDrawer(makeRecord({ status: 'stopped' }))
    const imageInput = [...document.body.querySelectorAll('input')].find((el) =>
      el.placeholder.includes('完整镜像名'),
    ) as HTMLInputElement
    expect(imageInput).toBeTruthy()

    // 换镜像触发 350ms 后台预检
    imageInput.value = 'reg/vllm:0.9'
    imageInput.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(inspectDeploymentEdit).toHaveBeenCalledTimes(1))
    await nextTick()

    const textarea = document.body.querySelector('textarea') as HTMLTextAreaElement
    expect(textarea.value).toContain('--dtype bfloat16')
    expect(textarea.value).toContain('--attention-backend FLASH_ATTN')
    expect(textarea.value).toContain('--max-num-seqs 16')
    expect(textarea.value).not.toContain('--trust-remote-code')

    // 再推进时间,不应因为默认项更新产生二次预检循环
    await vi.advanceTimersByTimeAsync(500)
    expect(inspectDeploymentEdit).toHaveBeenCalledTimes(1)

    // 切回原镜像恢复原默认值且回到未改动态(按钮禁用)
    imageInput.value = 'reg/vllm:0.8'
    imageInput.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(textarea.value).toContain('--dtype auto')
    expect(textarea.value).toContain('--trust-remote-code')
    expect(textarea.value).not.toContain('--attention-backend')
    expect(findButton('保存并启动', true)?.disabled).toBe(true)

    wrapper.unmount()
  })

  it('编辑接口 image 为空且无实例时:按 image_tag 反查单变体镜像作为初值与比较基准,未改镜像不提交 image 字段', async () => {
    vi.useFakeTimers()
    const tagRecord = makeRecord({
      engine: 'sglang',
      status: 'stopped',
      phase: 'STOPPING',
      spec: {
        image: null,
        image_tag: '0.4.6',
        topology: { tp: 1, pp: 1, replicas: 1, nnodes: 1, max_model_len: 16384 },
      },
    })
    vi.mocked(getDeploymentEditConfig).mockResolvedValueOnce(
      makeEditConfig({ engine: 'sglang', image: null }),
    )
    vi.mocked(getDeployment).mockResolvedValueOnce({
      deployment: tagRecord,
      instances: [],
      endpoints: [],
    })
    vi.mocked(listInferenceImages).mockResolvedValueOnce([
      {
        id: 'sg-1',
        engine: 'sglang',
        arch: 'nvidia',
        gpu_model: ['*'],
        driver: '>=550',
        engine_version: '0.4.6',
        image: 'reg.example.invalid/sglang:0.4.6',
        default: true,
        notes: '',
      },
    ])

    const wrapper = await mountEditDrawer(tagRecord)
    let imageInput!: HTMLInputElement
    await vi.waitFor(() => {
      const el = [...document.body.querySelectorAll('input')].find((item) =>
        item.placeholder.includes('完整镜像名'),
      ) as HTMLInputElement | undefined
      expect(el).toBeTruthy()
      imageInput = el!
    })
    expect(imageInput.value).toBe('reg.example.invalid/sglang:0.4.6')
    // 初次打开不发预检、不可提交
    expect(inspectDeploymentEdit).not.toHaveBeenCalled()
    expect(findButton('保存并启动', true)?.disabled).toBe(true)

    // 仅调整上下文为 8K(未改镜像) → 预检与提交均不携带 image 字段
    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(inspectDeploymentEdit).toHaveBeenCalledTimes(1))
    expect(inspectDeploymentEdit).toHaveBeenLastCalledWith(
      'dep-1',
      { version: 3, max_model_len: 8192 },
      expect.any(AbortSignal),
    )

    findButton('保存并启动', true)!.click()
    await vi.waitFor(() =>
      expect(submitDeploymentEdit).toHaveBeenCalledWith('dep-1', {
        version: 3,
        max_model_len: 8192,
        force: false,
      }),
    )
    wrapper.unmount()
  })

  it('编辑接口 image 为空且镜像目录同 image_tag 有多硬件变体时:不盲选首个候选,保持镜像框为空', async () => {
    const multiVariantRecord = makeRecord({
      engine: 'llamacpp',
      status: 'stopped',
      spec: {
        image: null,
        image_tag: 'b5000',
        topology: { tp: 1, pp: 1, replicas: 1, nnodes: 1, max_model_len: 16384 },
      },
    })
    vi.mocked(getDeploymentEditConfig).mockResolvedValueOnce(
      makeEditConfig({ engine: 'llamacpp', image: null }),
    )
    vi.mocked(getDeployment).mockResolvedValueOnce({
      deployment: multiVariantRecord,
      instances: [],
      endpoints: [],
    })
    vi.mocked(listInferenceImages).mockResolvedValueOnce([
      {
        id: 'lc-nv',
        engine: 'llamacpp',
        arch: 'nvidia',
        gpu_model: ['*'],
        driver: '>=550',
        engine_version: 'b5000',
        image: 'reg.example.invalid/llama-cuda:b5000',
        default: true,
        notes: '',
      },
      {
        id: 'lc-cpu',
        engine: 'llamacpp',
        arch: 'cpu',
        gpu_model: [],
        driver: null,
        engine_version: 'b5000',
        image: 'reg.example.invalid/llama-cpu:b5000',
        default: false,
        notes: '',
      },
    ])

    const wrapper = await mountEditDrawer(multiVariantRecord)
    let imageInput!: HTMLInputElement
    await vi.waitFor(() => {
      const el = [...document.body.querySelectorAll('input')].find((item) =>
        item.placeholder.includes('完整镜像名'),
      ) as HTMLInputElement | undefined
      expect(el).toBeTruthy()
      imageInput = el!
    })
    expect(imageInput.value).toBe('')
    wrapper.unmount()
  })

  it('详情入口透传实例 resolved_image 时优先使用实例镜像且免重复拉取 getDeployment', async () => {
    vi.mocked(getDeploymentEditConfig).mockResolvedValueOnce(
      makeEditConfig({ image: null }),
    )
    const wrapper = mount(DeployEditDrawer, {
      props: {
        show: true,
        record: makeRecord({
          status: 'stopped',
          spec: { image: 'reg/from-spec:old', image_tag: '0.9.5' } as never,
        }),
        instances: [
          {
            instance_id: 'inst-1',
            deployment_id: 'dep-1',
            role: 'full',
            rank: 0,
            assigned_node: 'n1',
            status: 'STOPPED',
            container_id: null,
            endpoint: null,
            last_error: null,
            started_at: null,
            ready_at: null,
            stopped_at: null,
            spec: { resolved_image: 'reg.example.invalid/vllm-resolved:0.9.5' },
          },
        ],
      },
      attachTo: document.body,
    })
    await vi.waitFor(() => expect(getDeploymentEditConfig).toHaveBeenCalledTimes(1))
    await vi.waitFor(() => {
      const input = [...document.body.querySelectorAll('input')].find((el) =>
        el.placeholder.includes('完整镜像名'),
      ) as HTMLInputElement | undefined
      expect(input?.value).toBe('reg.example.invalid/vllm-resolved:0.9.5')
    })
    expect(getDeployment).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

// ==================== 列表与详情入口联动测试 ====================

describe('DeployList 与 DeployDetailView 编辑入口与提交后流转', () => {
  it('列表行操作:running/stopped/failed(含残留 phase=STOPPING)显示「编辑部署」;运行中扩缩容/停止中与 stop_pending 隐藏', async () => {
    vi.mocked(listDeployments).mockResolvedValue({
      items: [
        makeRecord({ deployment_id: 'd-stop', name: 'dep-stopped', status: 'stopped', phase: 'STOPPING', stop_pending: false }),
        makeRecord({ deployment_id: 'd-fail', name: 'dep-failed', status: 'failed', phase: 'STOPPING', stop_pending: false }),
        makeRecord({ deployment_id: 'd-run', name: 'dep-running', status: 'running', phase: 'RUNNING', stop_pending: false }),
        makeRecord({ deployment_id: 'd-scale', name: 'dep-scaling', status: 'running', phase: 'SCALING', stop_pending: false }),
        makeRecord({ deployment_id: 'd-stopping', name: 'dep-run-stopping', status: 'running', phase: 'STOPPING', stop_pending: false }),
        makeRecord({ deployment_id: 'd-pend', name: 'dep-pending', status: 'stopped', phase: 'STOPPING', stop_pending: true }),
      ],
      total: 6,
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

    expect(rowActions('dep-stopped')).toContain('编辑部署')
    expect(rowActions('dep-failed')).toContain('编辑部署')
    expect(rowActions('dep-running')).toContain('编辑部署')
    expect(rowActions('dep-scaling')).not.toContain('编辑部署')
    expect(rowActions('dep-run-stopping')).not.toContain('编辑部署')
    expect(rowActions('dep-pending')).not.toContain('编辑部署')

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
      props: { record: makeRecord({ status: 'running', phase: 'RUNNING' }) },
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
    expect(listDeployments).toHaveBeenCalledTimes(2)
    expect(document.body.textContent).toContain('部署中')
    expect(document.body.textContent).not.toContain('旧失败原因')

    wrapper.unmount()
  })

  it('详情页 running 显示「编辑部署」,提交后乐观置 creating 并切 3s 轮询', async () => {
    vi.useFakeTimers()
    const runningRec = makeRecord({
      deployment_id: 'dep-1',
      status: 'running',
      phase: 'RUNNING',
    })
    vi.mocked(getDeployment).mockResolvedValue({
      deployment: runningRec,
      instances: [],
      endpoints: [],
    })
    vi.mocked(getDeploymentEditConfig).mockResolvedValueOnce(
      makeEditConfig({ status: 'running', phase: 'RUNNING' }),
    )

    const wrapper = mount(DeployDetailView, {
      props: { record: runningRec },
      attachTo: document.body,
    })
    await vi.advanceTimersByTimeAsync(0)
    await vi.waitFor(() => expect(findButton('编辑部署', true)).toBeTruthy())

    findButton('编辑部署', true)!.click()
    await vi.waitFor(() => expect(getDeploymentEditConfig).toHaveBeenCalledTimes(1))
    await nextTick()

    findButton('8K', true)!.click()
    await nextTick()
    await vi.advanceTimersByTimeAsync(350)
    await vi.waitFor(() => expect(findButton('保存并重启', true)?.disabled).toBe(false))

    vi.mocked(getDeployment).mockResolvedValue({
      deployment: makeRecord({ status: 'creating', phase: 'START_HEAD', last_error: null }),
      instances: [],
      endpoints: [],
    })

    findButton('保存并重启', true)!.click()
    await nextTick()
    const confirmBtns = [...document.body.querySelectorAll('button')].filter(
      (b) => (b.textContent ?? '').trim() === '保存并重启',
    )
    confirmBtns[confirmBtns.length - 1]!.click()

    await vi.waitFor(() => expect(submitDeploymentEdit).toHaveBeenCalledTimes(1))
    await nextTick()
    await nextTick()

    expect(document.body.textContent).toContain('部署详情-qwen-prod')
    expect(document.body.textContent).toContain('部署中')

    const callsBeforePoll = vi.mocked(getDeployment).mock.calls.length
    await vi.advanceTimersByTimeAsync(3000)
    expect(vi.mocked(getDeployment).mock.calls.length).toBeGreaterThan(callsBeforePoll)

    wrapper.unmount()
  })
})
