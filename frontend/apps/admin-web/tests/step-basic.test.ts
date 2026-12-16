// @vitest-environment happy-dom
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { NSelect, NTooltip } from 'naive-ui'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/cluster', () => ({ listClusters: vi.fn() }))
vi.mock('@/api/deployment', async (importOriginal) => ({
  // normalizedTopology 是纯函数,直接用真实实现(拓扑双写归一取数)
  ...(await importOriginal<typeof import('@/api/deployment')>()),
  inspectDeployment: vi.fn(),
}))
vi.mock('@/api/inference-image', () => ({
  listInferenceEngines: vi.fn(),
  listInferenceImages: vi.fn(),
}))
vi.mock('@/api/model', () => ({ listModels: vi.fn() }))
vi.mock('@/api/topology', () => ({ getClusterTopology: vi.fn() }))
vi.mock('@/views/deploy/components/deploy-list/useStore', () => ({ useStore: vi.fn() }))

import { inspectDeployment } from '@/api/deployment'
import { listInferenceEngines, listInferenceImages } from '@/api/inference-image'
import type { InspectDeploymentResult } from '@/api/deployment'
import type { ImageEntryOut } from '@/api/inference-image'
import { useStore as useDeployListStore } from '@/views/deploy/components/deploy-list/useStore'
import { useWizardStore } from '@/views/deploy/components/deploy-list/create-wizard/useStore'
import StepBasic from '@/views/deploy/components/deploy-list/create-wizard/steps/StepBasic.vue'

const store = useWizardStore()

function makeInspect(overrides: Partial<InspectDeploymentResult> = {}): InspectDeploymentResult {
  return {
    deployable: true,
    issues: [],
    recommended_cluster_id: 3,
    cross_node: false,
    recommendation: {
      engine: 'vllm',
      image: 'reg/vllm:0.9.5',
      topology: { tp: 1, pp: 1, replicas: 1, nnodes: 1, max_model_len: 8192 },
      vram_per_gpu_gb: 40,
    },
    cluster_gpus: [],
    node_support: [],
    recommended_placement: null,
    resolved: null,
    ...overrides,
  } as InspectDeploymentResult
}

function makeImageEntry(overrides: Partial<ImageEntryOut> = {}): ImageEntryOut {
  return {
    id: 'img-1',
    engine: 'vllm',
    arch: 'nvidia',
    gpu_model: ['*'],
    driver: null,
    engine_version: '0.9.5',
    image: 'reg/vllm:0.9.5',
    default: false,
    notes: '',
    ...overrides,
  } as ImageEntryOut
}

function nameInput(): HTMLInputElement {
  const input = [...document.querySelectorAll<HTMLInputElement>('input')].find((item) =>
    item.placeholder.includes('默认按模型名自动生成'),
  )
  expect(input, '部署名称输入框').toBeTruthy()
  return input!
}

function summaryText(): string {
  return document.querySelector('.deploy-cluster-summary')?.textContent ?? ''
}

/** Step1 是否渲染镜像地址输入框(输入框已移到 Step3「高级参数」,此处恒为 false) */
function hasImageInput(): boolean {
  return [...document.querySelectorAll<HTMLInputElement>('input')].some((item) =>
    item.placeholder.includes('vllm-ascend'),
  )
}

async function settle() {
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(useDeployListStore).mockReturnValue({ createDeploy: vi.fn() } as unknown as ReturnType<typeof useDeployListStore>)
  store.reset()
  // 预置:模型选项/集群选项/引擎字典(选定模型会按 model_id 重拉字典 → mock 同源返回)
  store.modelOptions.value = [{ label: 'Qwen2.5-7B', value: 7, raw: {} }] as typeof store.modelOptions.value
  store.clusterOptions.value = [{ label: 'gpu-shared(2节点)', value: 3, raw: {} }] as typeof store.clusterOptions.value
  const engines = [
    { engine: 'vllm', display_name: 'vLLM', deployable: true },
  ] as unknown as typeof store.engines.value
  store.engines.value = engines
  vi.mocked(listInferenceEngines).mockResolvedValue(engines)
  vi.mocked(inspectDeployment).mockResolvedValue(makeInspect())
  vi.mocked(listInferenceImages).mockResolvedValue([
    makeImageEntry({ engine_version: '0.9.5', image: 'reg/vllm:0.9.5' }),
    makeImageEntry({ id: 'img-2', engine_version: '0.9.4', image: 'reg/vllm:0.9.4', default: true }),
  ])
})

describe('StepBasic 部署名称自动生成(c0f07d9)', () => {
  it('挂载时已有模型(quick-setup 预填):按模型名生成 slug + 4 位后缀', async () => {
    store.form.modelId = 7
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await settle()

    expect(nameInput().value).toMatch(/^qwen2-5-7b-[a-z0-9]{4}$/)
    wrapper.unmount()
  })

  it('用户手输名称后,模型选项迟到不覆盖手输', async () => {
    // 选项迟到:挂载时为空,modelId 已有
    store.form.modelId = 7
    store.modelOptions.value = []
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await settle()
    expect(nameInput().value).toBe('')

    // 用户先输入
    const input = nameInput()
    input.value = 'my-custom-deploy'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    await settle()

    // 选项迟到补齐:不覆盖手输
    store.modelOptions.value = [{ label: 'Qwen2.5-7B', value: 7, raw: {} }] as typeof store.modelOptions.value
    await settle()
    expect(nameInput().value).toBe('my-custom-deploy')
    wrapper.unmount()
  })

  it('名称为空时,模型选项迟到自动补齐', async () => {
    store.form.modelId = 7
    store.modelOptions.value = []
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await settle()

    store.modelOptions.value = [{ label: 'Qwen2.5-7B', value: 7, raw: {} }] as typeof store.modelOptions.value
    await settle()
    expect(nameInput().value).toMatch(/^qwen2-5-7b-[a-z0-9]{4}$/)
    wrapper.unmount()
  })
})

describe('StepBasic 推荐回填与镜像版本联动(f8cac24)', () => {
  it('推荐回填集群/引擎,validate 后写回 store.form;最大上下文不再回填(移至 Step2)', async () => {
    store.form.modelId = 7
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await settle()

    // validate 通过(名称自动生成 + 集群推荐回填)并同步 store.form
    const validate = (wrapper.vm as unknown as { validate: () => Promise<boolean> }).validate
    await vi.waitFor(() => expect(summaryText()).toContain('集群规模'))
    // 镜像自动预填不再展示在概要里,以 store.autoImage(自动值基线)为准
    await vi.waitFor(() => expect(store.autoImage.value).toBe('reg/vllm:0.9.5'))

    const ok = await validate()
    expect(ok).toBe(true)
    expect(store.form.clusterId).toBe(3)
    // 最大上下文在 Step2 编辑:Step1 不回填,保持默认 8K
    expect(store.form.maxModelLen).toBe(8 * 1024)
    expect(store.form.name).toMatch(/^qwen2-5-7b-/)
    // 推荐预检只按模型请求,不再携带上下文
    expect(vi.mocked(inspectDeployment).mock.calls[0][0]).toEqual({ model_id: 7 })
    wrapper.unmount()
  })

  it('镜像版本默认回填:recommendation.image 精确匹配优先', async () => {
    store.form.modelId = 7
    const wrapper = mount(StepBasic, { attachTo: document.body })
    // 镜像目录加载完成才回填版本(推荐镜像命中 0.9.5 变体)
    await vi.waitFor(() => expect(store.imageEntries.value.length).toBeGreaterThan(0))
    const validate = (wrapper.vm as unknown as { validate: () => Promise<boolean> }).validate
    expect(await validate()).toBe(true)
    expect(store.form.imageTag).toBe('0.9.5')
    wrapper.unmount()
  })

  it('镜像版本回退:无精确匹配时取 catalog 默认版本', async () => {
    vi.mocked(listInferenceImages).mockResolvedValue([
      makeImageEntry({ id: 'img-2', engine_version: '0.9.4', image: 'reg/vllm:0.9.4', default: true }),
    ])
    store.form.modelId = 7
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await vi.waitFor(() => expect(store.imageEntries.value.length).toBeGreaterThan(0))
    const validate = (wrapper.vm as unknown as { validate: () => Promise<boolean> }).validate
    expect(await validate()).toBe(true)
    expect(store.form.imageTag).toBe('0.9.4')
    wrapper.unmount()
  })

  it('无模型/推荐时镜像版本禁用,占位提示先选模型与引擎', async () => {
    // 全新表单:无 modelId,无 inspect 推荐
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await settle()
    expect(document.body.textContent).toContain('请先选择模型与引擎')
    wrapper.unmount()
  })

  it('必填校验:缺模型与集群时 validate 返回 false 且不写回', async () => {
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await settle()
    const validate = (wrapper.vm as unknown as { validate: () => Promise<boolean> }).validate
    const ok = await validate()
    expect(ok).toBe(false)
    expect(store.form.modelId).toBeNull()
    expect(store.form.clusterId).toBeNull()
    wrapper.unmount()
  })

  it('副本数/最大上下文表单项已移除,validate 写回保留 store 既有值', async () => {
    store.form.modelId = 7
    store.form.replicas = 2
    store.form.maxModelLen = 4096
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await settle()
    await vi.waitFor(() => expect(summaryText()).toContain('集群规模'))

    // 两个输入不再渲染,概要提示引导到「选择算力」
    expect(document.body.textContent).not.toContain('留空按模型默认上下文')
    expect(document.body.textContent).toContain('在下一步「选择算力」中确定')

    // 未注册表单项的字段经 params 原样回传,store 既有值不丢
    const validate = (wrapper.vm as unknown as { validate: () => Promise<boolean> }).validate
    expect(await validate()).toBe(true)
    expect(store.form.replicas).toBe(2)
    expect(store.form.maxModelLen).toBe(4096)
    wrapper.unmount()
  })
})

describe('StepBasic 镜像地址自动预填(输入框已移至 Step3 高级参数)', () => {
  it('按预检解析结果自动预填,记自动值基线;Step1 不再渲染镜像地址与「将使用镜像」', async () => {
    store.form.modelId = 7
    const wrapper = mount(StepBasic, { attachTo: document.body })
    // 预填 = 推荐镜像(resolved 缺失时的兜底),同时记为自动值基线
    await vi.waitFor(() => expect(store.autoImage.value).toBe('reg/vllm:0.9.5'))
    expect(hasImageInput()).toBe(false)
    expect(summaryText()).not.toContain('将使用镜像')

    // 预填值随 validate 写回 store,供 Step3「高级参数」回显
    const validate = (wrapper.vm as unknown as { validate: () => Promise<boolean> }).validate
    expect(await validate()).toBe(true)
    expect(store.form.image).toBe('reg/vllm:0.9.5')
    wrapper.unmount()
  })

  it('手选镜像版本后,Step1 期间的基础预检不得让后续 inspect 带上旧推荐 image', async () => {
    store.form.modelId = 7
    vi.mocked(inspectDeployment)
      // 选模型即推荐:推荐镜像地址不在 catalog 里 → 版本回填到 catalog 默认版本 0.9.4
      // (等价于用户手选了与推荐不同的镜像版本)
      .mockResolvedValueOnce(
        makeInspect({
          recommendation: { ...makeInspect().recommendation, image: 'reg/vllm:9.9.9' },
        }),
      )
      // Step1→2 基础预检:后端按已选版本 0.9.4 解析出实际镜像
      .mockResolvedValueOnce(
        makeInspect({
          recommendation: { ...makeInspect().recommendation, image: 'reg/vllm:0.9.4' },
        }),
      )
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await vi.waitFor(() => expect(store.autoImage.value).toBe('reg/vllm:9.9.9'))
    await vi.waitFor(() => expect(store.imageEntries.value.length).toBeGreaterThan(0))
    await settle()

    // Step1 写回表单:镜像地址=推荐值(autoImage 同值),镜像版本=catalog 默认 0.9.4
    const validate = (wrapper.vm as unknown as { validate: () => Promise<boolean> }).validate
    expect(await validate()).toBe(true)
    expect(store.form.imageTag).toBe('0.9.4')
    expect(store.imageOverride.value).toBe('')

    // controller.next() 在切步前 await 基础预检 → 此刻 StepBasic 仍挂载,预填 watch 仍在生效
    await store.loadInspect()
    await settle()

    expect(vi.mocked(inspectDeployment).mock.calls.at(-1)?.[0].image_tag).toBe('0.9.4')
    // 预检解析出手选版本的实际镜像后,自动基线跟随:旧推荐值不得被当成用户手改(否则 image 盖掉 image_tag)
    expect(store.form.image).toBe('reg/vllm:0.9.4')
    expect(store.imageOverride.value).toBe('')
    wrapper.unmount()
  })

  it('手填地址不被迟到的推荐覆盖,validate 写回手填值', async () => {
    store.form.modelId = 7
    // 集群先手动选定:本用例只验证「迟到不覆盖」,不依赖推荐回填
    store.form.clusterId = 3
    // 用户在 Step3 高级参数里手填过地址(autoImage 为空 → 判定为手改)
    store.form.image = 'xxx.io/xxa/vllm-ascend:0.313'
    // 预检迟到:首次推荐请求失败(store.inspect 仍为空 → 无自动预填)
    vi.mocked(inspectDeployment).mockRejectedValueOnce(new Error('pending'))
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await settle()

    // 推荐迟到补齐:不覆盖手填值(自动值基线仍为空 → 未发生预填)
    store.inspect.value = makeInspect()
    await settle()
    expect(store.autoImage.value).toBe('')

    const validate = (wrapper.vm as unknown as { validate: () => Promise<boolean> }).validate
    expect(await validate()).toBe(true)
    expect(store.form.image).toBe('xxx.io/xxa/vllm-ascend:0.313')
    wrapper.unmount()
  })
})

describe('StepBasic 镜像版本架构标签(第 9/11 点:AMD rocm 专属配色与原值文案)', () => {
  it('rocm 架构标签显示原值 rocm 且保留专属配色,nvidia/cann 保留原值', async () => {
    vi.mocked(listInferenceImages).mockResolvedValue([
      makeImageEntry({
        id: 'img-nv',
        arch: 'nvidia',
        driver: '>=580',
        engine_version: '0.9.5',
        image: 'reg/vllm:0.9.5',
      }),
      makeImageEntry({
        id: 'img-cann',
        arch: 'cann',
        gpu_model: ['*310P*'],
        driver: '>=25.2',
        engine_version: '0.9.5',
        image: 'reg/vllm-ascend:0.9.5',
      }),
      makeImageEntry({
        id: 'img-rocm',
        arch: 'rocm',
        gpu_model: ['*R9700*'],
        driver: null,
        engine_version: '0.9.5',
        image: 'reg/vllm-rocm:0.9.5',
      }),
    ])
    store.form.modelId = 7
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await vi.waitFor(() => expect(document.body.textContent).toContain('rocm'))
    expect(document.body.textContent).not.toContain('AMD(rocm)')

    const tags = [...document.querySelectorAll<HTMLSpanElement>('.deploy-image-version > span')]
    const rocmTag = tags.find((el) => el.textContent === 'rocm')
    const nvidiaTag = tags.find((el) => el.textContent === 'nvidia')
    const cannTag = tags.find((el) => el.textContent === 'cann')

    expect(rocmTag).toBeTruthy()
    expect(rocmTag?.getAttribute('style')).toContain('--n-error-color')
    expect(nvidiaTag?.getAttribute('style')).toContain('--n-success-color')
    expect(cannTag?.getAttribute('style')).toContain('--n-warning-color')
    wrapper.unmount()
  })

  it('rocm 缺省驱动要求悬浮展示为 * 而非「不限」(第 12 点)', async () => {
    vi.mocked(listInferenceImages).mockResolvedValue([
      makeImageEntry({
        id: 'img-nv',
        arch: 'nvidia',
        driver: '>=580',
        engine_version: '0.9.5',
        image: 'reg/vllm:0.9.5',
      }),
      makeImageEntry({
        id: 'img-cann',
        arch: 'cann',
        gpu_model: ['*310P*'],
        driver: '>=25.2',
        engine_version: '0.9.5',
        image: 'reg/vllm-ascend:0.9.5',
      }),
      makeImageEntry({
        id: 'img-rocm',
        arch: 'rocm',
        gpu_model: ['*R9700*'],
        driver: null,
        engine_version: '0.9.5',
        image: 'reg/vllm-rocm:0.9.5',
      }),
    ])
    store.form.modelId = 7
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await vi.waitFor(() => expect(wrapper.findComponent(NTooltip).exists()).toBe(true))

    const tooltip = wrapper.findComponent(NTooltip)
    const contentWrapper = mount({
      render: () => tooltip.vm.$slots.default?.(),
    })
    const rows = contentWrapper
      .findAll('.tabular-nums')
      .map((row) => row.findAll('span').map((span) => span.text()))

    expect(rows).toEqual([
      ['nvidia', '≥580'],
      ['cann 310P', '≥25.2'],
      ['rocm R9700', '*'],
    ])
    expect(contentWrapper.text()).not.toContain('不限')
    contentWrapper.unmount()
    wrapper.unmount()
  })
})

describe('StepBasic 手动切换推理引擎', () => {
  it('选完模型自动填充后,手动切换其它推理引擎立即清旧版本且不得渲染报错,并可校验通过进入下一步', async () => {
    const engines = [
      { engine: 'vllm', display_name: 'vLLM', deployable: true },
      { engine: 'sglang', display_name: 'SGLang', deployable: true },
    ] as unknown as typeof store.engines.value
    store.engines.value = engines
    vi.mocked(listInferenceEngines).mockResolvedValue(engines)

    let resolveSglang!: (entries: ImageEntryOut[]) => void
    vi.mocked(listInferenceImages).mockImplementation(({ engine }) => {
      if (engine === 'sglang') {
        return new Promise<ImageEntryOut[]>((resolve) => {
          resolveSglang = resolve
        })
      }
      return Promise.resolve([
        makeImageEntry({ engine: 'vllm', engine_version: '0.9.5', image: 'reg/vllm:0.9.5', default: true }),
      ])
    })

    const errors: unknown[] = []
    store.form.modelId = 7
    const wrapper = mount(StepBasic, {
      attachTo: document.body,
      global: {
        config: {
          errorHandler: (err) => {
            errors.push(err)
          },
        },
      },
    })

    // 等待模型推荐回填 vLLM 与 vLLM 镜像版本 0.9.5
    await vi.waitFor(() => expect(store.imageEntries.value[0]?.engine_version).toBe('0.9.5'))
    await settle()

    // 找到「推理引擎」与「镜像版本」下拉(0=模型, 1=推理引擎, 2=镜像版本, 3=目标集群)
    const selects = wrapper.findAllComponents(NSelect)
    expect(selects.length).toBeGreaterThanOrEqual(4)
    const engineSelect = selects[1]
    const imageTagSelect = selects[2]
    expect(engineSelect.props('value')).toBe('vllm')
    expect(imageTagSelect.props('value')).toBe('0.9.5')

    // 手动切换到 sglang:加载期间应立即清掉旧引擎版本与旧目录,不得报错
    engineSelect.vm.$emit('update:value', 'sglang')
    await settle()
    expect(imageTagSelect.props('value')).toBeNull()
    expect(store.imageEntries.value).toEqual([])
    expect(errors).toEqual([])

    // 新引擎目录返回后自动回填新引擎默认版本 0.4.6,校验通过可进入下一步
    resolveSglang([
      makeImageEntry({
        id: 'sg-1',
        engine: 'sglang',
        engine_version: '0.4.6',
        image: 'reg/sglang:0.4.6',
        default: true,
      }),
    ])
    await vi.waitFor(() => expect(store.imageEntries.value[0]?.engine_version).toBe('0.4.6'))
    await settle()

    expect(errors).toEqual([])
    const validate = (wrapper.vm as unknown as { validate: () => Promise<boolean> }).validate
    expect(await validate()).toBe(true)
    expect(store.form.engine).toBe('sglang')
    expect(store.form.imageTag).toBe('0.4.6')
    wrapper.unmount()
  })

  it('切换到无目录或目录加载失败的引擎时,镜像版本置空且仍可校验通过', async () => {
    const engines = [
      { engine: 'vllm', display_name: 'vLLM', deployable: true },
      { engine: 'llamacpp', display_name: 'llama.cpp', deployable: true },
    ] as unknown as typeof store.engines.value
    store.engines.value = engines
    vi.mocked(listInferenceEngines).mockResolvedValue(engines)
    vi.mocked(listInferenceImages).mockImplementation(async ({ engine }) => {
      if (engine === 'llamacpp') throw new Error('catalog failed')
      return [
        makeImageEntry({ engine: 'vllm', engine_version: '0.9.5', image: 'reg/vllm:0.9.5', default: true }),
      ]
    })

    const errors: unknown[] = []
    store.form.modelId = 7
    const wrapper = mount(StepBasic, {
      attachTo: document.body,
      global: {
        config: {
          errorHandler: (err) => {
            errors.push(err)
          },
        },
      },
    })
    await vi.waitFor(() => expect(store.imageEntries.value[0]?.engine_version).toBe('0.9.5'))
    await settle()

    const engineSelect = wrapper.findAllComponents(NSelect)[1]
    engineSelect.vm.$emit('update:value', 'llamacpp')
    await vi.waitFor(() => expect(store.imageEntriesLoading.value).toBe(false))
    await settle()

    expect(errors).toEqual([])
    const validate = (wrapper.vm as unknown as { validate: () => Promise<boolean> }).validate
    expect(await validate()).toBe(true)
    expect(store.form.engine).toBe('llamacpp')
    expect(store.form.imageTag).toBeNull()
    wrapper.unmount()
  })

  it('已选镜像版本不在下拉选项中(naive-ui fallbackOption 缺 archs/drivers)时安全渲染不报错', async () => {
    const errors: unknown[] = []
    // 模拟回退或历史残留值不在当前 imageVersionOptions 中,naive-ui 会用 { label, value } 调用 renderLabel
    store.form.engine = 'vllm'
    store.form.imageTag = 'legacy-0.1.0'
    const wrapper = mount(StepBasic, {
      attachTo: document.body,
      global: {
        config: {
          errorHandler: (err) => {
            errors.push(err)
          },
        },
      },
    })
    await settle()

    expect(errors).toEqual([])
    expect(document.body.textContent).toContain('legacy-0.1.0')
    wrapper.unmount()
  })

  it('Step2 点「上一步」回退重挂载 StepBasic:不得重拉推荐覆盖用户手选的引擎、镜像版本与集群', async () => {
    const engines = [
      { engine: 'vllm', display_name: 'vLLM', deployable: true },
      { engine: 'sglang', display_name: 'SGLang', deployable: true },
    ] as unknown as typeof store.engines.value
    store.engines.value = engines
    store.clusterOptions.value = [
      { label: 'gpu-shared(2节点)', value: 3, raw: {} },
      { label: 'gpu-extra(4节点)', value: 5, raw: {} },
    ] as typeof store.clusterOptions.value
    vi.mocked(listInferenceEngines).mockResolvedValue(engines)
    vi.mocked(listInferenceImages).mockImplementation(async ({ engine }) =>
      engine === 'sglang'
        ? [makeImageEntry({ id: 'sg-1', engine: 'sglang', engine_version: '0.4.7', image: 'reg/sglang:0.4.7', default: true })]
        : [makeImageEntry({ engine: 'vllm', engine_version: '0.9.5', image: 'reg/vllm:0.9.5', default: true })],
    )

    // 首次进入 Step1:选模型自动回填 vLLM + 集群 3
    store.form.modelId = 7
    const first = mount(StepBasic, { attachTo: document.body })
    await vi.waitFor(() => expect(store.imageEntries.value[0]?.engine_version).toBe('0.9.5'))
    await settle()

    // 用户手动改选 SGLang + 集群 5 并推进到 Step2(validate + 卸载 StepBasic)
    const selects = first.findAllComponents(NSelect)
    selects[1].vm.$emit('update:value', 'sglang')
    await vi.waitFor(() => expect(store.imageEntries.value[0]?.engine_version).toBe('0.4.7'))
    selects[3].vm.$emit('update:value', 5)
    await settle()
    expect(await (first.vm as unknown as { validate: () => Promise<boolean> }).validate()).toBe(true)
    first.unmount()

    // 模拟 Step2 点「上一步」重挂载 StepBasic:不得重拉推荐覆盖用户手选
    vi.mocked(inspectDeployment).mockClear()
    const remounted = mount(StepBasic, { attachTo: document.body })
    await settle()
    expect(inspectDeployment).not.toHaveBeenCalled()
    const remountedSelects = remounted.findAllComponents(NSelect)
    expect(remountedSelects[1].props('value')).toBe('sglang')
    expect(remountedSelects[2].props('value')).toBe('0.4.7')
    expect(remountedSelects[3].props('value')).toBe(5)
    remounted.unmount()
  })

  it('quick-setup 预填目标集群挂载 Step1:推荐回填引擎但保留预填集群,切换模型后按新模型覆盖', async () => {
    store.modelOptions.value = [
      { label: 'Qwen2.5-7B', value: 7, raw: {} },
      { label: 'Qwen3-32B', value: 8, raw: {} },
    ] as typeof store.modelOptions.value
    store.clusterOptions.value = [
      { label: 'gpu-shared(2节点)', value: 3, raw: {} },
      { label: 'quick-cluster(1节点)', value: 9, raw: {} },
    ] as typeof store.clusterOptions.value
    store.form.modelId = 7
    store.form.clusterId = 9
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await vi.waitFor(() => expect(store.imageEntries.value.length).toBeGreaterThan(0))
    await settle()

    const selects = wrapper.findAllComponents(NSelect)
    expect(selects[1].props('value')).toBe('vllm')
    // 预填的集群 9 不被推荐集群 3 覆盖
    expect(selects[3].props('value')).toBe(9)

    // 用户主动切换模型 7 → 8:按新模型推荐回填集群 3
    selects[0].vm.$emit('update:value', 8)
    await vi.waitFor(() => expect(selects[3].props('value')).toBe(3))
    wrapper.unmount()
  })
})

it('模型类别晚到时重新过滤目录并保留仍可用的手选版本', async () => {
  store.form.modelId = 7
  const wrapper = mount(StepBasic, { attachTo: document.body })
  await vi.waitFor(() => expect(store.imageEntries.value.length).toBe(2))
  await settle()
  const select = wrapper.findAllComponents(NSelect)[2]
  select.vm.$emit('update:value', '0.9.4')
  await settle()
  expect(select.props('value')).toBe('0.9.4')
  store.modelOptions.value = [
    { label: 'Qwen2.5-7B', value: 7, raw: { model_type: 'llm' } },
  ] as typeof store.modelOptions.value
  await vi.waitFor(() => expect(listInferenceImages).toHaveBeenCalledTimes(2))
  await settle()
  expect(select.props('value')).toBe('0.9.4')
  expect(listInferenceImages).toHaveBeenNthCalledWith(1, { engine: 'vllm', model_id: 7 })
  wrapper.unmount()
})

it('候选卡需要不同镜像时不锁定目录默认版本', async () => {
  store.form.modelId = 7
  const result = makeInspect()
  result.recommendation.image = ''
  vi.mocked(inspectDeployment).mockResolvedValue(result)
  const wrapper = mount(StepBasic, { attachTo: document.body })
  await vi.waitFor(() => expect(store.imageEntries.value.length).toBe(2))
  await settle()
  expect(wrapper.findAllComponents(NSelect)[2].props('value')).toBeNull()
  wrapper.unmount()
})

describe('StepBasic 切换模型异步竞态与未选模型边界', () => {
  it('未选模型时手动切换推理引擎,镜像版本仍保持禁用且提示先选模型与引擎', async () => {
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await settle()
    const selects = wrapper.findAllComponents(NSelect)
    selects[1].vm.$emit('update:value', 'vllm')
    await settle()

    expect(listInferenceImages).not.toHaveBeenCalled()
    expect(selects[2].props('disabled')).toBe(true)
    expect(selects[2].props('placeholder')).toBe('请先选择模型与引擎')
    wrapper.unmount()
  })

  it('同引擎切换模型(留空推荐 → 具体推荐,目录命中缓存):等待新推荐到达并回填新版本', async () => {
    store.modelOptions.value = [
      { label: 'Model-A', value: 103, raw: { model_type: 'llm' } },
      { label: 'Model-B', value: 101, raw: { model_type: 'llm' } },
    ] as typeof store.modelOptions.value
    let resolveModel101!: (result: InspectDeploymentResult) => void
    vi.mocked(inspectDeployment).mockImplementation(({ model_id }) => {
      if (model_id === 101) {
        return new Promise<InspectDeploymentResult>((resolve) => {
          resolveModel101 = resolve
        })
      }
      const result = makeInspect()
      result.recommendation.image = ''
      return Promise.resolve(result)
    })

    store.form.modelId = 103
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await vi.waitFor(() => expect(store.imageEntries.value.length).toBe(2))
    await settle()
    const selects = wrapper.findAllComponents(NSelect)
    expect(selects[2].props('value')).toBeNull()

    // 同引擎同类别切换模型:目录命中缓存且新推荐晚到,必须等 101 推荐返回后回填 0.9.5(不得读到 103 的旧空串)
    selects[0].vm.$emit('update:value', 101)
    await settle()
    resolveModel101(makeInspect())
    await vi.waitFor(() => expect(selects[2].props('value')).toBe('0.9.5'))
    expect(listInferenceImages).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('同引擎切换模型(具体推荐 → 延迟返回的留空推荐):不得提前锁定目录默认版本', async () => {
    store.modelOptions.value = [
      { label: 'Model-B', value: 101, raw: { model_type: 'llm' } },
      { label: 'Model-A', value: 103, raw: { model_type: 'llm' } },
    ] as typeof store.modelOptions.value
    let resolveSlow!: (result: InspectDeploymentResult) => void
    vi.mocked(inspectDeployment).mockImplementation(({ model_id }) => {
      if (model_id === 103) {
        return new Promise<InspectDeploymentResult>((resolve) => {
          resolveSlow = resolve
        })
      }
      return Promise.resolve(makeInspect())
    })

    store.form.modelId = 101
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await vi.waitFor(() => expect(wrapper.findAllComponents(NSelect)[2].props('value')).toBe('0.9.5'))
    await settle()

    const selects = wrapper.findAllComponents(NSelect)
    selects[0].vm.$emit('update:value', 103)
    await settle()
    // 新模型推荐尚未返回时应已清空旧版本,且不得提前套用目录默认项
    expect(selects[2].props('value')).toBeNull()

    const emptyRec = makeInspect()
    emptyRec.recommendation.image = ''
    resolveSlow(emptyRec)
    await vi.waitFor(() => expect(store.recommendedModelId.value).toBe(103))
    await settle()
    expect(selects[2].props('value')).toBeNull()
    wrapper.unmount()
  })

  it('跨引擎切换模型:等待新推荐确定引擎后再拉镜像目录,不在旧引擎上白发一次请求', async () => {
    const engines = [
      { engine: 'vllm', display_name: 'vLLM', deployable: true },
      { engine: 'sglang', display_name: 'SGLang', deployable: true },
    ] as unknown as typeof store.engines.value
    store.engines.value = engines
    store.modelOptions.value = [
      { label: 'FLUX', value: 102, raw: { model_type: 'image' } },
      { label: 'Qwen', value: 103, raw: { model_type: 'llm' } },
    ] as typeof store.modelOptions.value
    vi.mocked(listInferenceEngines).mockResolvedValue(engines)
    vi.mocked(inspectDeployment).mockImplementation(async ({ model_id }) => {
      const result = makeInspect()
      result.recommendation.engine = model_id === 102 ? 'sglang' : 'vllm'
      result.recommendation.image = model_id === 102 ? 'reg/sglang:0.5.0' : 'reg/vllm:0.9.5'
      return result
    })
    vi.mocked(listInferenceImages).mockImplementation(async ({ engine }) =>
      engine === 'sglang'
        ? [makeImageEntry({ id: 'sg-1', engine: 'sglang', engine_version: '0.5.0', image: 'reg/sglang:0.5.0', default: true })]
        : [makeImageEntry({ engine: 'vllm', engine_version: '0.9.5', image: 'reg/vllm:0.9.5', default: true })],
    )

    store.form.modelId = 102
    const wrapper = mount(StepBasic, { attachTo: document.body })
    await vi.waitFor(() => expect(wrapper.findAllComponents(NSelect)[2].props('value')).toBe('0.5.0'))
    await settle()

    vi.mocked(listInferenceImages).mockClear()
    const selects = wrapper.findAllComponents(NSelect)
    selects[0].vm.$emit('update:value', 103)
    await vi.waitFor(() => expect(selects[2].props('value')).toBe('0.9.5'))
    await settle()

    expect(listInferenceImages).toHaveBeenCalledTimes(1)
    expect(listInferenceImages).toHaveBeenCalledWith({ engine: 'vllm', model_type: 'llm' })
    wrapper.unmount()
  })
})
