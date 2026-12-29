// @vitest-environment happy-dom
import { mount } from '@vue/test-utils'
import { h, nextTick } from 'vue'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import LmLayout from '../../src/components/layout/LmLayout.vue'
import type { LayoutMenuGroup } from '../../src/components/layout/types'

const testMenus: LayoutMenuGroup[] = [
  {
    label: '监控',
    key: 'monitor',
    children: [
      { label: '总览大屏', name: 'page-a' },
      { label: '调用统计', name: 'page-b', disabled: true },
    ],
  },
]

function createTestRouter(): Router {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/a', name: 'page-a', component: { template: '<div />' } },
      { path: '/b', name: 'page-b', component: { template: '<div />' } },
      { path: '/config', name: 'config', component: { template: '<div />' } },
    ],
  })
}

function mountLayout(props: Record<string, unknown> = {}, router = createTestRouter()) {
  const wrapper = mount(LmLayout, {
    props: { title: 't', ...props },
    global: { plugins: [router] },
  })
  return { wrapper, router }
}

describe('LmLayout 左上角标题溢出兼容', () => {
  it('标题 span 带 title 属性与 truncate 截断类,悬浮显示完整值', () => {
    const { wrapper } = mountLayout({ title: '某超长平台名称有限公司私有化推理集群', menus: [] })
    const span = wrapper.find('span.truncate')
    expect(span.exists()).toBe(true)
    expect(span.attributes('title')).toBe('某超长平台名称有限公司私有化推理集群')
    expect(span.classes()).toContain('min-w-0')
    expect(span.classes()).toContain('whitespace-nowrap')
    wrapper.unmount()
  })

  it('title prop 变化后悬浮 title 响应式跟随', async () => {
    const { wrapper } = mountLayout({ title: '旧名称', menus: [] })
    const span = wrapper.find('span.truncate')
    expect(span.attributes('title')).toBe('旧名称')

    await wrapper.setProps({ title: '新平台名称' })
    expect(span.attributes('title')).toBe('新平台名称')
    expect(span.text()).toBe('新平台名称')

    await nextTick()
    wrapper.unmount()
  })
})

describe('LmLayout 菜单显示设置入口', () => {
  it('未传 menuSettingTo 时不渲染设置按钮', () => {
    const { wrapper } = mountLayout({ menus: testMenus })
    expect(wrapper.find('[aria-label="菜单显示设置"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('传 menuSettingTo 后点击齿轮:跳转到目标路由(设置页菜单子 tab)', async () => {
    const { wrapper, router } = mountLayout({
      menus: testMenus,
      menuSettingTo: { name: 'config', query: { tab: 'menu' } },
    })
    await wrapper.find('[aria-label="菜单显示设置"]').trigger('click')
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('config'))
    expect(router.currentRoute.value.query.tab).toBe('menu')
    wrapper.unmount()
  })
})

describe('LmLayout 菜单置灰(可见性开关下线)', () => {
  it('disabled 菜单项仍渲染但带禁用态样式', () => {
    const { wrapper } = mountLayout({ menus: testMenus })
    expect(wrapper.text()).toContain('总览大屏')
    expect(wrapper.text()).toContain('调用统计')
    const disabledItems = wrapper.findAll('.n-menu-item-content--disabled')
    expect(disabledItems).toHaveLength(1)
    expect(disabledItems[0].text()).toBe('调用统计')
    // 禁用菜单项根节点不带 tabindex=0,启用项带 tabindex=0
    expect(wrapper.find('[data-menu-key="page-b"]').attributes('tabindex')).toBeUndefined()
    expect(wrapper.find('[data-menu-key="page-a"]').attributes('tabindex')).toBe('0')
    wrapper.unmount()
  })

  it('侧栏菜单置于独立滚动容器 .lm-sider-scroll 内,折叠态开启即时 hover 浮层并在 DOM 渲染分组标题', async () => {
    const { wrapper } = mountLayout({ menus: testMenus, collapsed: true })
    expect(wrapper.find('.lm-sider-scroll').exists()).toBe(true)
    expect(wrapper.find('[data-menu-key="monitor"]').attributes('aria-label')).toBe('监控')

    const menuComp = wrapper.findComponent({ name: 'Menu' })
    const dropdownProps = menuComp.props('dropdownProps') as {
      trigger: string
      delay: number
      renderOption: (info: { node: ReturnType<typeof h>; option: { key: string } }) => ReturnType<typeof h>
    }
    expect(dropdownProps.trigger).toBe('hover')
    expect(dropdownProps.delay).toBe(50)

    // 真实悬停折叠态分组容器(.n-submenu 为 NDropdown 触发根节点):验证 teleport 到 body 的浮层顶部包含分组名标题「监控」
    await wrapper.find('.n-submenu').trigger('mouseenter')
    await vi.waitFor(
      () => {
        const header = document.body.querySelector('.lm-collapsed-dropdown-header')
        expect(header?.textContent).toBe('监控')
      },
      { timeout: 1000 },
    )
    wrapper.unmount()
  })

  it('点击 disabled 菜单项不跳转,点击正常项可跳转', async () => {
    const { wrapper, router } = mountLayout({ menus: testMenus })
    const items = wrapper.findAll('.n-menu-item-content')
    // 第 1 项 disabled:点击后路由不变化
    await items[1].trigger('click')
    expect(router.currentRoute.value.path).toBe('/')
    // 第 2 项正常:点击后跳转对应路由
    await items[0].trigger('click')
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('page-a'))
    wrapper.unmount()
  })
})

describe('LmLayout 移动端抽屉导航(useBreakpoint 驱动)', () => {
  const originalMatchMedia = window.matchMedia

  function mockMatchMedia(matches: boolean) {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: (query: string) => ({
        matches: query === '(max-width: 767px)' && matches,
        media: query,
        onchange: null,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
        addListener: () => undefined,
        removeListener: () => undefined,
        dispatchEvent: () => true,
      }),
    })
  }

  afterEach(() => {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: originalMatchMedia,
    })
  })

  it('窄屏(≤767)渲染汉堡按钮,点击展开抽屉侧栏', async () => {
    mockMatchMedia(true)
    const { wrapper } = mountLayout({ menus: testMenus })
    // 旧实现 onMounted 后需等一帧渲染;useBreakpoint 迁移后首帧即正确,两阶段均覆盖
    await nextTick()
    const burger = wrapper.find('[aria-label="打开菜单"]')
    expect(burger.exists()).toBe(true)
    await burger.trigger('click')
    // 遮罩仅在 isMobile && drawerOpen 时渲染,钉住「点击展开抽屉」路径
    expect(wrapper.find('.lm-layout-mask').exists()).toBe(true)
    wrapper.unmount()
  })

  it('宽屏(>767)不渲染汉堡按钮且侧栏不带 inert', () => {
    mockMatchMedia(false)
    const { wrapper } = mountLayout({ menus: testMenus })
    expect(wrapper.find('[aria-label="打开菜单"]').exists()).toBe(false)
    expect(wrapper.find('.n-layout-sider').attributes('inert')).toBeUndefined()
    wrapper.unmount()
  })

  it('窄屏抽屉收起时侧栏带 inert 隔离键盘焦点,展开后移除;移动端顶栏插槽仅窄屏渲染', async () => {
    mockMatchMedia(true)
    const router = createTestRouter()
    const wrapper = mount(LmLayout, {
      props: { title: 't', menus: testMenus },
      slots: {
        'mobile-header-extra': () => h('button', { class: 'mobile-search-btn' }, '搜索'),
      },
      global: { plugins: [router] },
    })
    await nextTick()

    expect(wrapper.find('.mobile-search-btn').exists()).toBe(true)
    expect(wrapper.find('.n-layout-sider').attributes('inert')).toBeDefined()
    expect(wrapper.find('.n-layout-sider').attributes('aria-hidden')).toBe('true')

    await wrapper.find('[aria-label="打开菜单"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.n-layout-sider').attributes('inert')).toBeUndefined()
    expect(wrapper.find('.n-layout-sider').attributes('aria-hidden')).toBeUndefined()

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(wrapper.find('.n-layout-sider').attributes('inert')).toBeDefined()
    expect(wrapper.find('.n-layout-sider').attributes('aria-hidden')).toBe('true')
    wrapper.unmount()

    mockMatchMedia(false)
    const desktopWrapper = mount(LmLayout, {
      props: { title: 't', menus: testMenus },
      slots: {
        'mobile-header-extra': () => h('button', { class: 'mobile-search-btn' }, '搜索'),
      },
      global: { plugins: [createTestRouter()] },
    })
    expect(desktopWrapper.find('.mobile-search-btn').exists()).toBe(false)
    desktopWrapper.unmount()
  })

  it('窄屏展开抽屉后点击「菜单显示设置」:跳转到目标页并自动收起抽屉(已在目标页也收起)', async () => {
    mockMatchMedia(true)
    const { wrapper, router } = mountLayout({
      menus: testMenus,
      menuSettingTo: { name: 'config', query: { tab: 'menu' } },
    })
    await nextTick()

    await wrapper.find('[aria-label="打开菜单"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-layout-mask').exists()).toBe(true)

    await wrapper.find('[aria-label="菜单显示设置"]').trigger('click')
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('config'))
    expect(router.currentRoute.value.query.tab).toBe('menu')
    expect(wrapper.find('.lm-layout-mask').exists()).toBe(false)
    expect(wrapper.find('.n-layout-sider').attributes('inert')).toBeDefined()

    // 已在目标页时再次展开并点击设置入口,抽屉同样立即收起
    await wrapper.find('[aria-label="打开菜单"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-layout-mask').exists()).toBe(true)

    await wrapper.find('[aria-label="菜单显示设置"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-layout-mask').exists()).toBe(false)
    expect(wrapper.find('.n-layout-sider').attributes('inert')).toBeDefined()
    wrapper.unmount()
  })

  it('窄屏抽屉展开期间路由变化(如搜索跳页或后退)自动收起抽屉', async () => {
    mockMatchMedia(true)
    const { wrapper, router } = mountLayout({ menus: testMenus })
    await nextTick()

    await wrapper.find('[aria-label="打开菜单"]').trigger('click')
    await nextTick()
    expect(wrapper.find('.lm-layout-mask').exists()).toBe(true)

    await router.push({ name: 'page-a' })
    await nextTick()
    expect(wrapper.find('.lm-layout-mask').exists()).toBe(false)
    expect(wrapper.find('.n-layout-sider').attributes('inert')).toBeDefined()
    wrapper.unmount()
  })
})

describe('LmLayout 减弱动效与切页滚动复位', () => {
  const originalMatchMedia = window.matchMedia
  const originalStartViewTransition = document.startViewTransition

  afterEach(() => {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: originalMatchMedia,
    })
    Object.defineProperty(document, 'startViewTransition', {
      configurable: true,
      value: originalStartViewTransition,
    })
  })

  it('prefers-reduced-motion:reduce 时切换主题直接生效,不调用 startViewTransition', async () => {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: (query: string) => ({
        matches: query === '(prefers-reduced-motion: reduce)',
        media: query,
        onchange: null,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
        addListener: () => undefined,
        removeListener: () => undefined,
        dispatchEvent: () => true,
      }),
    })
    const startViewTransition = vi.fn()
    Object.defineProperty(document, 'startViewTransition', {
      configurable: true,
      value: startViewTransition,
    })

    const { wrapper } = mountLayout({ menus: testMenus })
    const toggleBtn = wrapper.find('.lm-theme-toggle')
    expect(toggleBtn.exists()).toBe(true)
    await toggleBtn.trigger('click')
    expect(startViewTransition).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('路由切换时将 n-layout-content 滚动位置复位至顶部', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', name: 'home', component: { render: () => h('div', { class: 'home-p' }, 'h') } },
        { path: '/next', name: 'next', component: { render: () => h('div', { class: 'next-p' }, 'n') } },
      ],
    })
    await router.push('/')
    await router.isReady()

    const wrapper = mount(LmLayout, {
      props: { title: 't', menus: testMenus },
      global: { plugins: [router], stubs: { transition: false } },
    })

    const contentComp = wrapper.findComponent({ name: 'LayoutContent' })
    const scrollToSpy = vi.spyOn(
      contentComp.vm as unknown as { scrollTo: (opts: { top: number; left: number }) => void },
      'scrollTo',
    )

    await router.push('/next')
    await vi.waitFor(() => expect(wrapper.find('.next-p').exists()).toBe(true))
    expect(scrollToSpy).toHaveBeenCalledWith({ top: 0, left: 0 })
    wrapper.unmount()
  })
})

describe('LmLayout 菜单乐观高亮(懒 chunk 下载期即时反馈)', () => {
  /** 局部菜单:两项均可点击(共享 testMenus 的 page-b 带 disabled,不会触发导航) */
  const clickableMenus: LayoutMenuGroup[] = [
    {
      label: '监控',
      key: 'monitor',
      children: [
        { label: '总览大屏', name: 'page-a' },
        { label: '调用统计', name: 'page-b' },
      ],
    },
  ]

  /** gated 懒组件:release 前导航 pending,模拟慢网 chunk 下载;page-a 为已就绪对照路由 */
  function createLazyRouter() {
    let release!: (value: unknown) => void
    const gate = new Promise((resolve) => {
      release = resolve
    })
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/a', name: 'page-a', component: { template: '<div />' } },
        {
          path: '/b',
          name: 'page-b',
          component: () => gate.then(() => ({ template: '<div>lazy-b</div>' })),
        },
      ],
    })
    return { router, releaseLazy: (value?: unknown) => release(value) }
  }

  /** 按文本定位菜单项(不依赖 DOM 顺序)并点击 */
  async function clickMenuItem(wrapper: ReturnType<typeof mountLayout>['wrapper'], text: string) {
    const item = wrapper.findAll('.n-menu-item-content').find(node => node.text() === text)
    expect(item, `菜单项「${text}」应存在`).toBeDefined()
    await item!.trigger('click')
  }

  it('点击菜单瞬间高亮先行(乐观更新),不等懒组件就绪', async () => {
    const { router, releaseLazy } = createLazyRouter()
    const { wrapper } = mountLayout({ menus: clickableMenus }, router)
    // 当前在 /,无高亮;点击调用统计(page-b 懒路由,chunk 未就绪)
    await clickMenuItem(wrapper, '调用统计')
    // push 未 resolve(route.name 未变),但菜单已高亮目标项(naive 内部渲染链跨 tick,waitFor 轮询)
    expect(router.currentRoute.value.name).toBeUndefined()
    await vi.waitFor(() => {
      const selected = wrapper.findAll('.n-menu-item-content--selected')
      expect(selected).toHaveLength(1)
      expect(selected[0].text()).toBe('调用统计')
    })
    // chunk 就绪后导航完成:高亮与真实路由一致
    releaseLazy()
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('page-b'))
    await nextTick()
    await vi.waitFor(() => {
      const selectedAfter = wrapper.findAll('.n-menu-item-content--selected')
      expect(selectedAfter).toHaveLength(1)
      expect(selectedAfter[0].text()).toBe('调用统计')
    })
    wrapper.unmount()
  })

  it('懒组件加载失败(导航 reject):高亮回退到真实路由', async () => {
    let rejectLazy!: (reason: unknown) => void
    const gate = new Promise((_resolve, reject) => {
      rejectLazy = reject
    })
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/b', name: 'page-b', component: () => gate },
      ],
    })
    const { wrapper } = mountLayout({ menus: clickableMenus }, router)
    await clickMenuItem(wrapper, '调用统计')
    // 先确认乐观高亮已生效
    await vi.waitFor(() => {
      expect(wrapper.findAll('.n-menu-item-content--selected')).toHaveLength(1)
    })
    rejectLazy(new Error('chunk load error'))
    await vi.waitFor(() => {
      expect(wrapper.findAll('.n-menu-item-content--selected')).toHaveLength(0)
    })
    wrapper.unmount()
    // push 的 rejection 已被组件内捕获,这里补一次微任务冲洗防 unhandled rejection
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
})

describe('LmLayout 路由懒 chunk 预取(默认 hover 按需预热,可选空闲串行预取)', () => {
  /** 测试环境无 requestIdleCallback:显式置空钉住 setTimeout 兜底路径;restore 恢复 */
  function stubNoIdleCallback() {
    const original = (window as { requestIdleCallback?: unknown }).requestIdleCallback
    Object.defineProperty(window, 'requestIdleCallback', { configurable: true, value: undefined })
    return () => {
      if (original === undefined) {
        delete (window as { requestIdleCallback?: unknown }).requestIdleCallback
      } else {
        Object.defineProperty(window, 'requestIdleCallback', { configurable: true, value: original })
      }
    }
  }

  function stubConnection(connection: { saveData?: boolean; effectiveType?: string } | undefined) {
    const original = (navigator as Navigator & { connection?: unknown }).connection
    Object.defineProperty(navigator, 'connection', { configurable: true, value: connection })
    return () => {
      Object.defineProperty(navigator, 'connection', { configurable: true, value: original })
    }
  }

  it('默认不开启空闲全量预取,鼠标悬停菜单项时按需预取并写回路由记录', async () => {
    const restore = stubNoIdleCallback()
    try {
      const loaderA = vi.fn(() => Promise.resolve({ template: '<div>a</div>' }))
      const loaderB = vi.fn(() => Promise.resolve({ template: '<div>b</div>' }))
      const router = createRouter({
        history: createMemoryHistory(),
        routes: [
          { path: '/', component: { template: '<div />' } },
          { path: '/a', name: 'page-a', component: loaderA },
          { path: '/b', name: 'page-b', component: loaderB },
        ],
      })
      const { wrapper } = mountLayout({ menus: testMenus }, router)
      // 默认 idlePrefetch=false:空闲期不盲拉所有路由
      await new Promise((resolve) => setTimeout(resolve, 550))
      expect(loaderA).not.toHaveBeenCalled()
      expect(loaderB).not.toHaveBeenCalled()

      // 悬停未禁用的 page-a 菜单项:立即按需预热并写回路由记录
      const itemA = wrapper.find('[data-menu-key="page-a"]')
      expect(itemA.exists()).toBe(true)
      await itemA.trigger('pointerover')
      await vi.waitFor(() => expect(loaderA).toHaveBeenCalledTimes(1))
      const recordA = router.resolve({ name: 'page-a' }).matched[0]
      expect(typeof recordA.components.default).not.toBe('function')

      // 悬停已禁用的 page-b 菜单项:不触发预取
      const itemB = wrapper.find('[data-menu-key="page-b"]')
      await itemB.trigger('pointerover')
      await new Promise((resolve) => setTimeout(resolve, 20))
      expect(loaderB).not.toHaveBeenCalled()
      wrapper.unmount()
    } finally {
      restore()
    }
  })

  it('显式开启 idlePrefetch 后按可见菜单串行预取,跳过无权限/禁用路由并静默忽略失败', async () => {
    const restore = stubNoIdleCallback()
    try {
      const order: string[] = []
      const gated = (tag: string) => {
        let release!: () => void
        const gate = new Promise<void>((resolve) => {
          release = resolve
        })
        const loader = () => {
          order.push(`start:${tag}`)
          return gate.then(() => {
            order.push(`end:${tag}`)
            return { template: `<div>${tag}</div>` }
          })
        }
        return { loader, release }
      }
      const first = gated('first')
      const second = gated('second')
      const failed = vi.fn(() => Promise.reject(new Error('network offline')))
      const disabledLoader = vi.fn(() => Promise.resolve({ template: '<div>disabled</div>' }))
      const hiddenLoader = vi.fn(() => Promise.resolve({ template: '<div>secret</div>' }))
      const menus: LayoutMenuGroup[] = [
        {
          label: '组',
          key: 'g',
          children: [
            { label: '一', name: 'first' },
            { label: '二', name: 'second' },
            { label: '三', name: 'failed' },
            { label: '禁用', name: 'disabled', disabled: true },
          ],
        },
      ]
      const router = createRouter({
        history: createMemoryHistory(),
        routes: [
          { path: '/', component: { template: '<div />' } },
          { path: '/first', name: 'first', component: first.loader },
          { path: '/second', name: 'second', component: second.loader },
          { path: '/failed', name: 'failed', component: failed },
          { path: '/disabled', name: 'disabled', component: disabledLoader },
          { path: '/secret', name: 'secret', component: hiddenLoader },
        ],
      })
      const { wrapper } = mountLayout({ menus, idlePrefetch: true }, router)
      await new Promise((resolve) => setTimeout(resolve, 550))
      expect(order).toEqual(['start:first'])
      first.release()
      await new Promise((resolve) => setTimeout(resolve, 20))
      second.release()
      await vi.waitFor(() => expect(failed).toHaveBeenCalledTimes(1))
      expect(order).toEqual(['start:first', 'end:first', 'start:second', 'end:second'])
      expect(disabledLoader).not.toHaveBeenCalled()
      expect(hiddenLoader).not.toHaveBeenCalled()
      wrapper.unmount()
      await new Promise((resolve) => setTimeout(resolve, 10))
    } finally {
      restore()
    }
  })

  it('saveData 或 2g 弱网跳过空闲预取,但菜单悬停/聚焦意图仍可即时预热', async () => {
    const restoreIdle = stubNoIdleCallback()
    const restoreConn = stubConnection({ saveData: true, effectiveType: '4g' })
    try {
      const loaderA = vi.fn(() => Promise.resolve({ template: '<div>a</div>' }))
      const loaderB = vi.fn(() => Promise.resolve({ template: '<div>b</div>' }))
      const router = createRouter({
        history: createMemoryHistory(),
        routes: [
          { path: '/', component: { template: '<div />' } },
          { path: '/a', name: 'page-a', component: loaderA },
          { path: '/b', name: 'page-b', component: loaderB },
        ],
      })
      const { wrapper } = mountLayout({ menus: testMenus, idlePrefetch: true }, router)
      await new Promise((resolve) => setTimeout(resolve, 550))
      // saveData=true:空闲预取跳过
      expect(loaderA).not.toHaveBeenCalled()

      // 悬停启用菜单项:即时预热
      const itemA = wrapper.find('[data-menu-key="page-a"]')
      await itemA.trigger('pointerover')
      await vi.waitFor(() => expect(loaderA).toHaveBeenCalledTimes(1))

      // 悬停禁用菜单项:不预热
      const itemB = wrapper.find('[data-menu-key="page-b"]')
      await itemB.trigger('pointerover')
      await new Promise((resolve) => setTimeout(resolve, 20))
      expect(loaderB).not.toHaveBeenCalled()

      wrapper.unmount()
    } finally {
      restoreConn()
      restoreIdle()
    }
  })
})

describe('LmLayout 首屏入场过渡(appear)', () => {
  async function createReadyRouter() {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        {
          path: '/',
          name: 'home',
          component: { render: () => h('div', { class: 'home-page' }, 'home') },
        },
        {
          path: '/next',
          name: 'next',
          component: { render: () => h('div', { class: 'next-page' }, 'next') },
        },
      ],
    })
    await router.push('/')
    await router.isReady()
    return router
  }

  it('默认路由出口启用 appear 并绑定首屏入场类名,不覆盖路由切换 name', async () => {
    // 保留默认 transition-stub 校验声明属性(与路由切换 name 分离)
    const stubRouter = await createReadyRouter()
    const stubWrapper = mount(LmLayout, {
      props: { title: 't', menus: testMenus },
      global: { plugins: [stubRouter] },
    })
    const transitionStub = stubWrapper.find('transition-stub[name="lm-page"]')
    expect(transitionStub.exists()).toBe(true)
    expect(transitionStub.attributes('appear')).toBe('true')
    expect(transitionStub.attributes('appearfromclass')).toBe('lm-page-appear-from')
    expect(transitionStub.attributes('appearactiveclass')).toBe('lm-page-appear-active')
    stubWrapper.unmount()

    // 关闭 transition stub 验证真实首屏挂载时首页根节点确实挂上 appear 过渡类
    const realRouter = await createReadyRouter()
    const realWrapper = mount(LmLayout, {
      props: { title: 't', menus: testMenus },
      global: {
        plugins: [realRouter],
        stubs: { transition: false },
      },
    })
    const homeEl = realWrapper.find('.home-page')
    expect(homeEl.exists()).toBe(true)
    expect(homeEl.classes()).toContain('lm-page-appear-from')
    expect(homeEl.classes()).toContain('lm-page-appear-active')

    // 后续路由切换(mode="out-in")经离场帧后仍可正常渲染目标页
    await realRouter.push('/next')
    await vi.waitFor(() => {
      expect(realWrapper.find('.next-page').exists()).toBe(true)
    })
    realWrapper.unmount()
  })
})
