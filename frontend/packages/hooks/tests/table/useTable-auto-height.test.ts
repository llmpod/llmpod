// @vitest-environment happy-dom
import { h, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { LmTable as NaiveLmTable } from '@repo/naive-ui'
import { useTable } from '../../src/components/table/useTable'

interface Row {
  id: number
  name: string
}

/** 挂载 useTable 并渲染其短名 LmTable,返回读取内层 NaiveLmTable 透传 maxHeight 的函数 */
async function mountTable(
  options: Parameters<typeof useTable>[0],
  tableAttrs?: Record<string, unknown>,
) {
  let api!: ReturnType<typeof useTable<Row>>
  const wrapper = mount(
    {
      setup() {
        api = useTable<Row>(options) as ReturnType<typeof useTable<Row>>
        return () => h('div', [h(api.LmTable, tableAttrs)])
      },
    },
    { attachTo: document.body },
  )
  await nextTick()
  const inner = wrapper.findComponent(NaiveLmTable)
  const attrOf = () => (inner.vm.$attrs as Record<string, unknown>)['maxHeight']
  return { wrapper, attrOf }
}

describe('useTable LmTable 视口自适应 max-height', () => {
  it('未显式传 maxHeight 时,内层表格拿到 calc(100vh - Npx) 形式的自适应高度', async () => {
    const { wrapper, attrOf } = await mountTable({
      request: async () => ({ data: [], total: 0 }),
      columns: [],
    })
    // happy-dom 无真实布局,只断言形态:calc 表达式已生成并透传
    expect(attrOf()).toMatch(/^calc\(100vh - \d+px\)$/)
    wrapper.unmount()
  })

  it('显式传 maxHeight 时原样透传,不启用自适应(向导/弹窗定高场景)', async () => {
    const { wrapper, attrOf } = await mountTable(
      { request: async () => ({ data: [], total: 0 }), columns: [] },
      { maxHeight: 320 },
    )
    expect(attrOf()).toBe(320)
    wrapper.unmount()
  })

  it('maxHeight 为 0 是合法显式值,同样原样透传', async () => {
    const { wrapper, attrOf } = await mountTable(
      { request: async () => ({ data: [], total: 0 }), columns: [] },
      { maxHeight: 0 },
    )
    expect(attrOf()).toBe(0)
    wrapper.unmount()
  })

  it('config.tableProps.maxHeight 与模板显式值并存时,模板优先', async () => {
    const { wrapper, attrOf } = await mountTable(
      {
        request: async () => ({ data: [], total: 0 }),
        columns: [],
        config: { tableProps: { maxHeight: 555 } },
      },
      { maxHeight: 333 },
    )
    expect(attrOf()).toBe(333)
    wrapper.unmount()
  })

  it('仅 config.tableProps.maxHeight 时使用它,不启用自适应', async () => {
    const { wrapper, attrOf } = await mountTable({
      request: async () => ({ data: [], total: 0 }),
      columns: [],
      config: { tableProps: { maxHeight: 555 } },
    })
    expect(attrOf()).toBe(555)
    wrapper.unmount()
  })

  it('n-tabs animated 过渡期间 .n-tabs-pane-wrapper 锁死内联高度时,不把动画多余高度算进底部占位', async () => {
    const scroller = document.createElement('div')
    scroller.style.overflowY = 'auto'
    Object.defineProperty(scroller, 'clientHeight', { value: 1000, configurable: true })
    scroller.getBoundingClientRect = () =>
      ({ top: 64, bottom: 1064, left: 0, right: 1200, width: 1200, height: 1000 }) as DOMRect

    const pageRoot = document.createElement('div')
    pageRoot.getBoundingClientRect = () =>
      ({ top: 80, bottom: 1234, left: 0, right: 1200, width: 1200, height: 1154 }) as DOMRect

    const paneWrapper = document.createElement('div')
    paneWrapper.className = 'n-tabs-pane-wrapper'
    // 模拟 Naive UI onAnimationEnter 期间锁死的高度(比当前 tab 内容多出 600px)
    paneWrapper.style.height = '1100px'
    paneWrapper.style.maxHeight = '1100px'
    paneWrapper.getBoundingClientRect = () =>
      ({ top: 134, bottom: 1234, left: 0, right: 1200, width: 1200, height: 1100 }) as DOMRect

    const pane = document.createElement('div')
    pane.className = 'n-tab-pane'
    pane.getBoundingClientRect = () =>
      ({ top: 134, bottom: 634, left: 0, right: 1200, width: 1200, height: 500 }) as DOMRect

    const host = document.createElement('div')
    host.getBoundingClientRect = () =>
      ({ top: 204, bottom: 580, left: 0, right: 1200, width: 1200, height: 376 }) as DOMRect

    // 页脚被临时顶出可视区底(top: 1234 > contentBottom: 1000),自身高度 40px
    const footer = document.createElement('footer')
    footer.getBoundingClientRect = () =>
      ({ top: 1234, bottom: 1274, left: 0, right: 1200, width: 1200, height: 40 }) as DOMRect

    pane.appendChild(host)
    paneWrapper.appendChild(pane)
    pageRoot.appendChild(paneWrapper)
    scroller.appendChild(pageRoot)
    scroller.appendChild(footer)
    document.body.appendChild(scroller)

    const origInnerHeight = window.innerHeight
    Object.defineProperty(window, 'innerHeight', { value: 1080, configurable: true })

    let api!: ReturnType<typeof useTable<Row>>
    const wrapper = mount(
      {
        setup() {
          api = useTable<Row>({
            request: async () => ({ data: [], total: 0 }),
            columns: [],
          }) as ReturnType<typeof useTable<Row>>
          return () => h(api.LmTable)
        },
      },
      { attachTo: host },
    )
    // 让根表格元素及 VTU 注入的 <div data-v-app> 包装层 rect 对齐 host(底到 pane 差 54px 分页占位)
    const tableRect = () =>
      ({ top: 204, bottom: 580, left: 0, right: 1200, width: 1200, height: 376 }) as DOMRect
    const rootEl = wrapper.element as HTMLElement
    rootEl.getBoundingClientRect = tableRect
    if (rootEl.parentElement && rootEl.parentElement !== host) {
      rootEl.parentElement.getBoundingClientRect = tableRect
    }
    window.dispatchEvent(new Event('resize'))
    await new Promise((resolve) => window.requestAnimationFrame(() => resolve(undefined)))
    await nextTick()

    const inner = wrapper.findComponent(NaiveLmTable)
    const maxHeight = String((inner.vm.$attrs as Record<string, unknown>)['maxHeight'])
    // 可用高度应为 1000 - (204 - 64) - 54(pane 底部占位) - 40(页脚) = 766px -> calc(100vh - 334px),
    // 绝不会把 paneWrapper 锁死的 600px 计入而塌缩到保底 240px(calc(100vh - 860px))
    expect(maxHeight).toBe('calc(100vh - 334px)')

    wrapper.unmount()
    scroller.remove()
    Object.defineProperty(window, 'innerHeight', { value: origInnerHeight, configurable: true })
  })

  it('显式配置 config.tableProps.maxHeight 时不挂载全局 transitionend 与 ResizeObserver 测量', async () => {
    const addListenerSpy = vi.spyOn(document, 'addEventListener')
    const { wrapper, attrOf } = await mountTable({
      request: async () => ({ data: [], total: 0 }),
      columns: [],
      config: { tableProps: { maxHeight: 'none' } },
    })

    expect(attrOf()).toBe('none')
    expect(
      addListenerSpy.mock.calls.some(([eventName]) => eventName === 'transitionend'),
    ).toBe(false)

    wrapper.unmount()
    addListenerSpy.mockRestore()
  })

  it('忽略非布局属性(如按钮 hover background-color)的 transitionend,不触发强制回流测量', async () => {
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame')
    const { wrapper } = await mountTable({
      request: async () => ({ data: [], total: 0 }),
      columns: [],
    })
    rafSpy.mockClear()
    const btn = document.createElement('button')
    document.body.appendChild(btn)
    const colorEvt = new Event('transitionend', { bubbles: true }) as TransitionEvent
    Object.defineProperty(colorEvt, 'propertyName', { value: 'background-color' })
    btn.dispatchEvent(colorEvt)
    expect(rafSpy).not.toHaveBeenCalled()

    // 非祖先兄弟节点的 transform 同样忽略
    const siblingEvt = new Event('transitionend', { bubbles: true }) as TransitionEvent
    Object.defineProperty(siblingEvt, 'propertyName', { value: 'transform' })
    btn.dispatchEvent(siblingEvt)
    expect(rafSpy).not.toHaveBeenCalled()

    btn.remove()
    wrapper.unmount()
    rafSpy.mockRestore()
  })
})
