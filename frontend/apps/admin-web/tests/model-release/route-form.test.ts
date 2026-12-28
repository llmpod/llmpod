// @vitest-environment happy-dom
import { nextTick } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { NSelect } from 'naive-ui'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/publish', () => ({
  listPublishes: vi.fn(),
  listMarketModels: vi.fn(),
  createRoute: vi.fn(),
  unpublishRoute: vi.fn(),
  republishRoute: vi.fn(),
  updateRoute: vi.fn(),
  deleteRoute: vi.fn(),
  upsertBinding: vi.fn(),
  removeBinding: vi.fn(),
  updateBinding: vi.fn(),
  disableBinding: vi.fn(),
  enableBinding: vi.fn(),
}))
vi.mock('@/api/endpoint', () => ({
  listEndpoints: vi.fn(),
  createEndpoints: vi.fn(),
  fetchUpstreamModels: vi.fn(),
  testEndpoint: vi.fn(),
  updateEndpoint: vi.fn(),
  deleteEndpoint: vi.fn(),
}))
vi.mock('@/views/model-release/components/endpoint/EndpointForm.vue', () => ({ default: {} }))
vi.mock('@repo/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@repo/hooks')>()
  return {
    ...actual,
    useDialog: vi.fn(),
    message: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
  }
})

import { createRoute, updateRoute, type PublishData, type RouteData } from '@/api/publish'
import { listEndpoints } from '@/api/endpoint'
import { message } from '@repo/hooks'
import RouteForm from '@/views/model-release/components/release/RouteForm.vue'

function makeRoute(overrides: Partial<RouteData> = {}): RouteData {
  return {
    id: 1,
    name: 'gpt-4o',
    status: 'published',
    origin: 'manual',
    model_type: 'llm',
    description: null,
    context_length: null,
    tags: [],
    input_price_per_mtok: null,
    output_price_per_mtok: null,
    cached_input_price_per_mtok: null,
    failover_enabled: true,
    failover_max_retries: 3,
    created_at: '',
    updated_at: '',
    ...overrides,
  }
}

function makePublish(overrides: Partial<PublishData> = {}): PublishData {
  return { route: makeRoute(), bindings: [], ...overrides }
}

type TabKey = 'basic' | 'pricing' | 'routing'

async function mountForm() {
  const wrapper = mount(RouteForm, { attachTo: document.body })
  await flushPromises()
  return wrapper
}

function panel(wrapper: VueWrapper, tab: TabKey): HTMLElement {
  const el = wrapper.element.querySelector<HTMLElement>(`[data-tab-panel="${tab}"]`)
  expect(el, `面板 ${tab}`).toBeTruthy()
  return el!
}

function tabEl(wrapper: VueWrapper, label: string): HTMLElement {
  const tab = [...wrapper.element.querySelectorAll<HTMLElement>('[role="tab"]')].find((el) =>
    el.textContent?.includes(label),
  )
  expect(tab, `Tab ${label}`).toBeTruthy()
  return tab!
}

function tabByKey(wrapper: VueWrapper, key: TabKey): HTMLElement {
  const tab = wrapper.element.querySelector<HTMLElement>(`[role="tab"][data-tab="${key}"]`)
  expect(tab, `Tab ${key}`).toBeTruthy()
  return tab!
}

async function switchTab(wrapper: VueWrapper, label: string) {
  tabEl(wrapper, label).click()
  await nextTick()
  await flushPromises()
}

function inputByPlaceholder(container: ParentNode, placeholder: string, index = 0): HTMLInputElement {
  const inputs = [
    ...container.querySelectorAll<HTMLInputElement>(`input[placeholder="${placeholder}"]`),
  ]
  expect(inputs[index], `输入框 ${placeholder}`).toBeTruthy()
  return inputs[index]
}

async function setInput(input: HTMLInputElement, value: string) {
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  await flushPromises()
}

async function confirm(wrapper: VueWrapper, dialogClose = vi.fn()) {
  const vm = wrapper.vm as unknown as { onConfirm: (close: () => void) => Promise<void> }
  await vm.onConfirm(dialogClose)
  await flushPromises()
  return dialogClose
}

function nameInput(wrapper: VueWrapper): HTMLInputElement {
  return inputByPlaceholder(panel(wrapper, 'basic'), '输入或选择模型名')
}

function findButton(container: ParentNode, pattern: RegExp): HTMLButtonElement {
  const button = [...container.querySelectorAll<HTMLButtonElement>('button')].find((el) =>
    pattern.test(el.textContent ?? ''),
  )
  expect(button, `按钮 ${pattern}`).toBeTruthy()
  return button!
}

function formItemByLabel(container: ParentNode, label: string): HTMLElement {
  const item = [...container.querySelectorAll<HTMLElement>('.n-form-item')].find((el) =>
    el.querySelector('.n-form-item-label')?.textContent?.includes(label),
  )
  expect(item, `表单项 ${label}`).toBeTruthy()
  return item!
}

function modelTypeSelect(wrapper: VueWrapper) {
  const select = wrapper.findAllComponents(NSelect).find((comp) =>
    (comp.props('options') as Array<{ value?: string }> | undefined)?.some(
      (option) => option.value === 'image',
    ),
  )
  expect(select, '模型类型下拉框').toBeTruthy()
  return select!
}

function expectOptionalLabel(item: HTMLElement, title: string) {
  expect(item.querySelector('.n-form-item-label__asterisk'), `${title} 不渲染必填星标`).toBeNull()
  const labelEl = item.querySelector('.n-form-item-label')
  expect(labelEl?.textContent, `${title} 标签`).toContain(title)
  expect(
    [...(labelEl?.querySelectorAll<HTMLElement>('.text-tertiary') ?? [])].some(
      (el) => el.textContent === '选填',
    ),
    `${title} 带淡灰选填标识`,
  ).toBe(true)
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(listEndpoints).mockResolvedValue([])
  vi.mocked(createRoute).mockResolvedValue(makePublish())
  vi.mocked(updateRoute).mockResolvedValue(makeRoute())
})

describe('RouteForm Tabs 布局', () => {
  it('默认激活基础信息 Tab，3 个分段胶囊 Tab 标题完整，必填项对外模型名在首 Tab', async () => {
    const wrapper = await mountForm()

    expect(wrapper.element.querySelector('[role="tablist"]')).toBeTruthy()
    const tabs = [...wrapper.element.querySelectorAll<HTMLElement>('[role="tab"]')]
    expect(tabs).toHaveLength(3)
    expect(tabs.map((tab) => tab.dataset.tab)).toEqual(['basic', 'pricing', 'routing'])
    expect(tabs.map((tab) => tab.textContent?.trim())).toEqual(['基础信息', '计费定价', '容灾配置'])
    expect(tabs.map((tab) => tab.getAttribute('aria-selected'))).toEqual(['true', 'false', 'false'])
    expect(tabByKey(wrapper, 'basic').className).toContain('route-form__tab--active')
    expect(tabByKey(wrapper, 'pricing').className).not.toContain('route-form__tab--active')

    expect(panel(wrapper, 'basic').style.display).toBe('flex')
    expect(panel(wrapper, 'pricing').style.display).toBe('none')
    expect(panel(wrapper, 'routing').style.display).toBe('none')

    const basic = panel(wrapper, 'basic')
    expect(basic.textContent).toContain('对外模型名')
    expect(basic.querySelector('input[placeholder="输入或选择模型名"]')).toBeTruthy()

    wrapper.unmount()
  })

  it('仅在首屏填写对外模型名，不切 Tab 直接 onConfirm 即可创建成功', async () => {
    const wrapper = await mountForm()

    await setInput(nameInput(wrapper), 'gpt-4o')
    const close = await confirm(wrapper)

    expect(createRoute).toHaveBeenCalledTimes(1)
    expect(createRoute.mock.calls[0][0]).toMatchObject({ name: 'gpt-4o', model_type: 'llm' })
    expect(message.success).toHaveBeenCalled()
    expect(close).toHaveBeenCalled()
    expect(wrapper.element.querySelectorAll('[data-tab-error="true"]')).toHaveLength(0)

    wrapper.unmount()
  })

  it('编辑模式（传入含 id 的 initial）默认激活计费定价 Tab，新建模式仍激活基础信息 Tab', async () => {
    const createWrapper = await mountForm()
    expect(tabByKey(createWrapper, 'basic').getAttribute('aria-selected')).toBe('true')
    expect(tabByKey(createWrapper, 'pricing').getAttribute('aria-selected')).toBe('false')
    expect(panel(createWrapper, 'basic').style.display).toBe('flex')
    expect(panel(createWrapper, 'pricing').style.display).toBe('none')
    createWrapper.unmount()

    const editWrapper = mount(RouteForm, {
      props: { initial: makeRoute() },
      attachTo: document.body,
    })
    await flushPromises()

    expect(tabByKey(editWrapper, 'pricing').getAttribute('aria-selected')).toBe('true')
    expect(tabByKey(editWrapper, 'basic').getAttribute('aria-selected')).toBe('false')
    expect(tabByKey(editWrapper, 'routing').getAttribute('aria-selected')).toBe('false')
    expect(panel(editWrapper, 'pricing').style.display).toBe('flex')
    expect(panel(editWrapper, 'basic').style.display).toBe('none')
    expect(panel(editWrapper, 'routing').style.display).toBe('none')

    editWrapper.unmount()
  })
})

describe('RouteForm 跨 Tab 校验与红点错误提示', () => {
  it('场景一：计费定价非法时阻止提交并在计费定价 Tab 标红点，修复后红点消失且可提交', async () => {
    const wrapper = await mountForm()

    await switchTab(wrapper, '计费定价')
    expect(panel(wrapper, 'pricing').style.display).toBe('flex')
    expect(tabEl(wrapper, '计费定价').getAttribute('aria-selected')).toBe('true')
    const pricing = panel(wrapper, 'pricing')
    expect(pricing.textContent).toContain('语言模型')
    expect(pricing.textContent).toContain('按每百万 Token 计费，留空则不计费')
    await setInput(inputByPlaceholder(pricing, '留空免费'), 'abc')

    await switchTab(wrapper, '基础信息')
    await setInput(nameInput(wrapper), 'gpt-4o')
    await confirm(wrapper)

    expect(createRoute).not.toHaveBeenCalled()
    expect(tabEl(wrapper, '计费定价').querySelector('[data-tab-error="true"]')).toBeTruthy()
    expect(tabEl(wrapper, '基础信息').querySelector('[data-tab-error="true"]')).toBeNull()

    await switchTab(wrapper, '计费定价')
    await setInput(inputByPlaceholder(panel(wrapper, 'pricing'), '留空免费'), '2.5')
    expect(tabEl(wrapper, '计费定价').querySelector('[data-tab-error="true"]')).toBeNull()

    await confirm(wrapper)
    expect(createRoute).toHaveBeenCalledTimes(1)
    expect(createRoute.mock.calls[0][0]).toMatchObject({ name: 'gpt-4o', input_price_per_mtok: '2.5' })

    wrapper.unmount()
  })

  it('场景二：基础信息模型名留空，切到计费定价直接 onConfirm 时基础信息 Tab 标红点并自动切到基础信息 Tab', async () => {
    const wrapper = await mountForm()

    await switchTab(wrapper, '计费定价')
    expect(tabEl(wrapper, '计费定价').getAttribute('aria-selected')).toBe('true')
    await confirm(wrapper)

    expect(createRoute).not.toHaveBeenCalled()
    expect(tabEl(wrapper, '基础信息').querySelector('[data-tab-error="true"]')).toBeTruthy()
    expect(tabEl(wrapper, '计费定价').querySelector('[data-tab-error="true"]')).toBeNull()
    // 自动聚焦切换到首个含错字段所在的 Tab,避免用户留在无错页看不到报错
    expect(tabEl(wrapper, '基础信息').getAttribute('aria-selected')).toBe('true')
    expect(panel(wrapper, 'basic').style.display).toBe('flex')

    wrapper.unmount()
  })

  it('切换 model_type 清理旧计费字段红点，图片分档非法时在计费定价 Tab 标红点', async () => {
    const wrapper = await mountForm()

    await setInput(nameInput(wrapper), 'flux-pro')
    await switchTab(wrapper, '计费定价')
    await setInput(inputByPlaceholder(panel(wrapper, 'pricing'), '留空免费'), 'abc')
    await confirm(wrapper)
    expect(tabEl(wrapper, '计费定价').querySelector('[data-tab-error="true"]')).toBeTruthy()

    await switchTab(wrapper, '基础信息')
    const modelTypeSelect = wrapper.findAllComponents(NSelect).find((comp) =>
      (comp.props('options') as Array<{ value?: string }> | undefined)?.some(
        (option) => option.value === 'image',
      ),
    )
    expect(modelTypeSelect).toBeTruthy()
    modelTypeSelect!.vm.$emit('update:value', 'image')
    await nextTick()
    await flushPromises()

    expect(wrapper.element.querySelectorAll('[data-tab-error="true"]')).toHaveLength(0)

    await switchTab(wrapper, '计费定价')
    const pricing = panel(wrapper, 'pricing')
    expect(pricing.textContent).toContain('图像生成')
    expect(pricing.textContent).toContain('当前为免费模式')
    const addButton = findButton(pricing, /添加.*档位/)
    addButton.click()
    await nextTick()
    await flushPromises()
    expect(panel(wrapper, 'pricing').textContent).toContain('长边上限')

    await confirm(wrapper)
    expect(createRoute).not.toHaveBeenCalled()
    expect(tabEl(wrapper, '计费定价').querySelector('[data-tab-error="true"]')).toBeTruthy()

    wrapper.unmount()
  })
})

describe('RouteForm 胶囊能力标签与容灾设置卡片', () => {
  it('能力标签胶囊点击选中/取消，选中态带高亮类与勾选图标并随提交写入 tags', async () => {
    const wrapper = await mountForm()
    const basic = panel(wrapper, 'basic')

    const tag = basic.querySelector<HTMLButtonElement>('button[data-tag="视觉"]')
    expect(tag).toBeTruthy()
    expect(tag!.getAttribute('aria-pressed')).toBe('false')
    expect(tag!.className).not.toContain('route-form__tag--active')
    expect(tag!.querySelector('svg')).toBeNull()

    tag!.click()
    await nextTick()
    await flushPromises()
    const selected = basic.querySelector<HTMLButtonElement>('button[data-tag="视觉"]')!
    expect(selected.getAttribute('aria-pressed')).toBe('true')
    expect(selected.className).toContain('route-form__tag--active')
    expect(selected.querySelector('svg')).toBeTruthy()

    selected.click()
    await nextTick()
    await flushPromises()
    const deselected = basic.querySelector<HTMLButtonElement>('button[data-tag="视觉"]')!
    expect(deselected.getAttribute('aria-pressed')).toBe('false')
    expect(deselected.className).not.toContain('route-form__tag--active')
    expect(deselected.querySelector('svg')).toBeNull()

    deselected.click()
    await nextTick()
    await flushPromises()
    await setInput(nameInput(wrapper), 'vision-model')
    await confirm(wrapper)
    expect(createRoute).toHaveBeenCalledTimes(1)
    expect(createRoute.mock.calls[0][0]).toMatchObject({ tags: ['视觉'] })

    wrapper.unmount()
  })

  it('容灾设置卡片开关切换联动禁用「最大切换次数」输入框并降噪整行', async () => {
    const wrapper = await mountForm()
    await switchTab(wrapper, '容灾配置')

    const routing = panel(wrapper, 'routing')
    expect(routing.textContent).toContain('失败自动切换')
    expect(routing.textContent).toContain('最大切换次数')

    const switchEl = routing.querySelector<HTMLElement>('.n-switch')
    expect(switchEl).toBeTruthy()
    expect(routing.querySelector<HTMLInputElement>('input')?.disabled).toBe(false)
    expect(routing.querySelector('[aria-disabled="true"]')).toBeNull()

    switchEl!.click()
    await nextTick()
    await flushPromises()
    expect(routing.querySelector<HTMLElement>('.n-switch')?.getAttribute('aria-checked')).toBe('false')
    expect(routing.querySelector<HTMLInputElement>('input')?.disabled).toBe(true)
    const dimmedRow = routing.querySelector<HTMLElement>('[aria-disabled="true"]')
    expect(dimmedRow).toBeTruthy()
    expect(dimmedRow!.className).toContain('opacity-55')

    routing.querySelector<HTMLElement>('.n-switch')!.click()
    await nextTick()
    await flushPromises()
    expect(routing.querySelector<HTMLElement>('.n-switch')?.getAttribute('aria-checked')).toBe('true')
    expect(routing.querySelector<HTMLInputElement>('input')?.disabled).toBe(false)
    expect(routing.querySelector('[aria-disabled="true"]')).toBeNull()

    wrapper.unmount()
  })
})

describe('RouteForm 必填与选填标识', () => {
  it('必填项对外模型名与模型类型均渲染红色必填星标，模型类型不可清空', async () => {
    const wrapper = await mountForm()
    const basic = panel(wrapper, 'basic')

    for (const label of ['对外模型名', '模型类型']) {
      const item = formItemByLabel(basic, label)
      const asterisk = item.querySelector('.n-form-item-label__asterisk')
      expect(asterisk, `${label} 必填星标`).toBeTruthy()
      expect(asterisk!.textContent?.trim()).toBe('*')
    }

    expect(modelTypeSelect(wrapper).props('clearable')).toBe(false)

    wrapper.unmount()
  })

  it('非必填项不渲染必填星标且带选填标识，仅挂载供应商全宽标签', async () => {
    const wrapper = await mountForm()
    const basic = panel(wrapper, 'basic')

    for (const label of ['最大上下文', '挂载供应商', '能力标签', '模型描述']) {
      expectOptionalLabel(formItemByLabel(basic, label), label)
    }

    const fullLabelItems = basic.querySelectorAll<HTMLElement>('.route-form__item--full-label')
    expect(fullLabelItems).toHaveLength(1)
    expect(fullLabelItems[0].querySelector('.n-form-item-label')?.textContent).toContain('挂载供应商')
    expect(
      formItemByLabel(basic, '对外模型名').classList.contains('route-form__item--full-label'),
    ).toBe(false)

    await switchTab(wrapper, '计费定价')
    const pricing = panel(wrapper, 'pricing')
    expect(pricing.textContent).toContain('均为选填')
    for (const label of ['输入单价', '输出单价', '缓存命中单价']) {
      expectOptionalLabel(formItemByLabel(pricing, label), label)
    }

    modelTypeSelect(wrapper).vm.$emit('update:value', 'stt')
    await nextTick()
    await flushPromises()
    expectOptionalLabel(formItemByLabel(panel(wrapper, 'pricing'), '识别单价'), '识别单价')

    wrapper.unmount()
  })

  it('image 模型添加档位后，图片分档表头单价带红色必填星号、长边上限带选填', async () => {
    const wrapper = await mountForm()
    await setInput(nameInput(wrapper), 'flux-pro')
    await switchTab(wrapper, '计费定价')

    modelTypeSelect(wrapper).vm.$emit('update:value', 'image')
    await nextTick()
    await flushPromises()

    const pricing = panel(wrapper, 'pricing')
    findButton(pricing, /添加.*档位/).click()
    await nextTick()
    await flushPromises()

    const header = [...pricing.querySelectorAll<HTMLElement>('div.grid')].find(
      (el) => el.children.length === 4 && el.children[0]?.textContent?.trim() === '档位',
    )
    expect(header, '图片分档表头').toBeTruthy()

    const edgeHeader = [...header!.children].find((el) => el.textContent?.includes('长边上限'))
    expect(edgeHeader, '长边上限列头').toBeTruthy()
    expect(edgeHeader!.textContent).toContain('选填')
    expect(edgeHeader!.querySelector('.n-form-item-label__asterisk')).toBeNull()
    expect(
      [...edgeHeader!.querySelectorAll<HTMLElement>('.text-tertiary')].some(
        (el) => el.textContent === '选填',
      ),
    ).toBe(true)

    const priceHeader = [...header!.children].find((el) => el.textContent?.includes('单价'))
    expect(priceHeader, '单价列头').toBeTruthy()
    const star = priceHeader!.querySelector<HTMLElement>('.text-error')
    expect(star).toBeTruthy()
    expect(star!.textContent).toBe('*')
    expect(star!.className).toContain('mr-[.25rem]')
    expect(priceHeader!.textContent).toContain('单价')

    wrapper.unmount()
  })

  it('image 模式下图片分档定价空态卡片与档位卡片外框均包含 w-full 撑满宽度', async () => {
    const wrapper = await mountForm()
    await switchTab(wrapper, '计费定价')

    modelTypeSelect(wrapper).vm.$emit('update:value', 'image')
    await nextTick()
    await flushPromises()

    const pricing = panel(wrapper, 'pricing')
    const emptyItem = formItemByLabel(pricing, '图片分档定价')
    expect(emptyItem.textContent).toContain('当前为免费模式')
    const emptyCard = [...emptyItem.querySelectorAll<HTMLElement>('div')].find((el) =>
      el.classList.contains('border-line-strong') && !el.classList.contains('border-dashed'),
    )
    expect(emptyCard, '空态外框卡片').toBeTruthy()
    expect(emptyCard!.classList.contains('w-full')).toBe(true)
    const dashedBox = emptyItem.querySelector<HTMLElement>('.border-dashed')
    expect(dashedBox, '空态虚线框').toBeTruthy()
    expect(dashedBox!.classList.contains('w-full')).toBe(true)

    findButton(emptyItem, /添加.*档位/).click()
    await nextTick()
    await flushPromises()

    const tierItem = formItemByLabel(panel(wrapper, 'pricing'), '图片分档定价')
    const header = [...tierItem.querySelectorAll<HTMLElement>('div.grid')].find(
      (el) => el.children.length === 4 && el.children[0]?.textContent?.trim() === '档位',
    )
    expect(header, '图片分档表头').toBeTruthy()
    const tierCard = header!.parentElement
    expect(tierCard, '档位外框卡片').toBeTruthy()
    expect(tierCard!.classList.contains('w-full')).toBe(true)

    wrapper.unmount()
  })
})
